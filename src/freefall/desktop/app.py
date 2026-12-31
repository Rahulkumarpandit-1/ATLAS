"""Secure loopback-only Starlette app for the ATLAS Windows desktop UI.

Security model:
- Binds strictly to 127.0.0.1 (never 0.0.0.0).
- Every /api/* call requires a random per-launch `X-Atlas-Token` header so
  unrelated webpages in the user's browser cannot invoke local actions.
- Validates the Host header against loopback names only (DNS rebinding guard).
- Never returns API keys or secret values in any response.
"""

from __future__ import annotations

import asyncio
import hmac
import secrets
import sys
import webbrowser
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import uvicorn
from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route

from ..memory import MemoryError
from ..server.pairing import PairingError
from ..tools import windows_ops
from .hotkey import GlobalHotkey
from .overlay import FloatingPill
from .service import DesktopService
from .tray import SystemTray

STATIC_DIR = Path(__file__).parent / "static"
ALLOWED_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "[::1]"})


def _host_allowed(host_header: str | None) -> bool:
    if not host_header:
        return True
    raw = host_header.strip()
    if raw.startswith("["):
        end = raw.find("]")
        hostname = raw[: end + 1] if end > 0 else raw
    else:
        hostname = raw.split(":", 1)[0]
    return hostname.lower() in ALLOWED_HOSTS


def create_app(
    service: DesktopService | None = None,
    *,
    api_token: str | None = None,
    lifespan: Any = None,
) -> Starlette:
    svc = service or DesktopService()
    token = api_token or secrets.token_urlsafe(32)

    class SecurityMiddleware(BaseHTTPMiddleware):
        async def dispatch(self, request: Request, call_next):
            if not _host_allowed(request.headers.get("host")):
                return JSONResponse({"error": "invalid host header"}, status_code=403)
            if request.url.path.startswith("/api/"):
                provided = request.headers.get("x-atlas-token", "")
                if not hmac.compare_digest(provided, token):
                    return JSONResponse({"error": "unauthorized"}, status_code=401)
            resp: Response = await call_next(request)
            resp.headers["X-Content-Type-Options"] = "nosniff"
            resp.headers["Referrer-Policy"] = "no-referrer"
            resp.headers["Cache-Control"] = "no-store"
            return resp

    async def index(_request: Request) -> Response:
        html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        # Inject the ephemeral per-launch token strictly into this loopback page.
        injected = html.replace('window.__ATLAS_TOKEN__ = "__ATLAS_TOKEN__";', f'window.__ATLAS_TOKEN__ = "{token}";', 1)
        return HTMLResponse(injected)

    async def view_page(_request: Request) -> Response:
        html = (STATIC_DIR / "view.html").read_text(encoding="utf-8")
        injected = html.replace('window.__ATLAS_TOKEN__ = "__ATLAS_TOKEN__";', f'window.__ATLAS_TOKEN__ = "{token}";', 1)
        return HTMLResponse(injected)

    async def static_asset(request: Request) -> Response:
        name = request.path_params["name"]
        if name not in ("styles.css", "app.js", "view.css", "view.js"):
            return JSONResponse({"error": "not found"}, status_code=404)
        media = "text/css" if name.endswith(".css") else "application/javascript"
        return Response((STATIC_DIR / name).read_text(encoding="utf-8"), media_type=media)

    async def api_status(_request: Request) -> JSONResponse:
        return JSONResponse(svc.status())

    async def api_latest_view(_request: Request) -> JSONResponse:
        return JSONResponse(svc.latest_full_view())

    async def api_settings(request: Request) -> JSONResponse:
        try:
            body = await request.json()
            return JSONResponse(svc.update_settings(body))
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_messages(_request: Request) -> JSONResponse:
        return JSONResponse({"messages": svc.messages()})

    async def api_messages_clear(_request: Request) -> JSONResponse:
        return JSONResponse({"cleared": svc.clear_messages()})

    async def api_command(request: Request) -> JSONResponse:
        try:
            body = await request.json()
            text = str(body.get("text", ""))
            if body.get("async"):
                return JSONResponse(svc.start_command_async(text))
            result = await svc.submit_command(text)
            return JSONResponse(result)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        except RuntimeError as exc:
            return JSONResponse({"error": str(exc)}, status_code=409)

    async def api_task_approve(_request: Request) -> JSONResponse:
        res = svc.resolve_approval(True)
        return JSONResponse({"resolved": res}, status_code=200 if res else 404)

    async def api_task_deny(_request: Request) -> JSONResponse:
        res = svc.resolve_approval(False)
        return JSONResponse({"resolved": res}, status_code=200 if res else 404)

    async def api_voice_devices(_request: Request) -> JSONResponse:
        return JSONResponse({"devices": svc.list_microphones()})

    async def api_tasks(_request: Request) -> JSONResponse:
        return JSONResponse({"tasks": svc.tasks()})

    async def api_tasks_clear(_request: Request) -> JSONResponse:
        return JSONResponse({"cleared": svc.clear_completed_tasks()})

    async def api_task_cancel(_request: Request) -> JSONResponse:
        cancelled = svc.cancel_active()
        return JSONResponse({"cancelled": cancelled})

    async def api_memory_list(request: Request) -> JSONResponse:
        kind = request.query_params.get("kind") or None
        q = request.query_params.get("q") or ""
        try:
            entries = svc.memory.search(q, kind=kind) if q else svc.memory.list(kind)
            return JSONResponse({"entries": [e.to_dict() for e in entries]})
        except MemoryError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_memory_upsert(request: Request) -> JSONResponse:
        try:
            body = await request.json()
            entry = svc.memory.upsert(str(body.get("kind", "preference")), str(body.get("key", "")), str(body.get("value", "")))
            return JSONResponse({"entry": entry.to_dict()})
        except MemoryError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_memory_update(request: Request) -> JSONResponse:
        entry_id = int(request.path_params["entry_id"])
        try:
            body = await request.json()
            entry = svc.memory.update(entry_id, str(body.get("value", "")))
            if entry is None:
                return JSONResponse({"error": "not found"}, status_code=404)
            return JSONResponse({"entry": entry.to_dict()})
        except MemoryError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_memory_delete(request: Request) -> JSONResponse:
        entry_id = int(request.path_params["entry_id"])
        ok = svc.memory.delete(entry_id)
        return JSONResponse({"deleted": ok}, status_code=200 if ok else 404)

    async def api_memory_clear(request: Request) -> JSONResponse:
        kind = request.query_params.get("kind") or None
        try:
            return JSONResponse({"cleared": svc.memory.clear(kind)})
        except MemoryError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_voices(_request: Request) -> JSONResponse:
        return JSONResponse({"voices": svc.list_voices()})

    async def api_tts_speak(request: Request) -> JSONResponse:
        body = await request.json()
        await svc.speak(str(body.get("text", "")))
        return JSONResponse({"ok": True})

    async def api_tts_stop(_request: Request) -> JSONResponse:
        svc.stop_speaking()
        return JSONResponse({"ok": True})

    async def api_voice_start(_request: Request) -> JSONResponse:
        try:
            return JSONResponse(svc.start_mic())
        except RuntimeError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_voice_stop(request: Request) -> JSONResponse:
        try:
            body = await request.json() if (await request.body()) else {}
            res = await svc.stop_mic_and_transcribe(submit=bool(body.get("submit", False)))
            return JSONResponse(res)
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_voice_cancel(_request: Request) -> JSONResponse:
        return JSONResponse(svc.cancel_mic())

    async def api_voice_handsfree_start(_request: Request) -> JSONResponse:
        try:
            loop = asyncio.get_running_loop()
            on_state = getattr(app.state, "on_handsfree_state", None)
            return JSONResponse(svc.start_handsfree(loop, on_state=on_state))
        except RuntimeError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_voice_handsfree_stop(_request: Request) -> JSONResponse:
        return JSONResponse(svc.stop_handsfree())

    async def api_voice_live_start(request: Request) -> JSONResponse:
        try:
            loop = asyncio.get_running_loop()
            on_state = getattr(app.state, "on_handsfree_state", None)
            enable_vision = True
            try:
                body = await request.json()
                if isinstance(body, dict) and "vision" in body:
                    enable_vision = bool(body["vision"])
            except Exception:
                pass
            return JSONResponse(svc.start_live_voice(loop, on_state=on_state, enable_vision=enable_vision))
        except RuntimeError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_voice_live_stop(_request: Request) -> JSONResponse:
        return JSONResponse(svc.stop_live_voice())

    async def api_keys_set(request: Request) -> JSONResponse:
        try:
            body = await request.json()
            res = svc.set_key(str(body.get("name", "")), str(body.get("value", "")))
            return JSONResponse(res)
        except (ValueError, RuntimeError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_keys_delete(request: Request) -> JSONResponse:
        try:
            name = request.path_params["name"]
            return JSONResponse(svc.delete_key(name))
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_windows(_request: Request) -> JSONResponse:
        wins = [{"hwnd": w.hwnd, "pid": w.pid, "title": w.title} for w in windows_ops.list_windows()]
        return JSONResponse({"windows": wins})

    async def api_window_switch(request: Request) -> JSONResponse:
        try:
            body = await request.json()
            raw_hwnd = body.get("hwnd")
            hwnd = int(raw_hwnd) if raw_hwnd not in (None, "") else None
            win = windows_ops.switch_window(str(body.get("title", "")), hwnd=hwnd)
            return JSONResponse({"window": {"hwnd": win.hwnd, "pid": win.pid, "title": win.title}})
        except (ValueError, LookupError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_pairing_status(_request: Request) -> JSONResponse:
        return JSONResponse(
            {
                "devices": [d.to_dict() for d in svc.pairing.list_devices()],
                "pending": [r.to_dict() for r in svc.pairing.pending_requests()],
            }
        )

    async def api_pairing_code(_request: Request) -> JSONResponse:
        code, expires_at = svc.pairing.create_pairing_code()
        return JSONResponse({"code": code, "expires_at": expires_at})

    async def api_pairing_approve(request: Request) -> JSONResponse:
        req_id = request.path_params["request_id"]
        try:
            device, _token = svc.pairing.approve_request(req_id)
            # Token is intentionally NOT echoed over HTTP in the dashboard UI;
            # the Phase 5 LAN wss:// handshake delivers it directly to the device.
            return JSONResponse({"device": device.to_dict()})
        except PairingError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_pairing_reject(request: Request) -> JSONResponse:
        req_id = request.path_params["request_id"]
        ok = svc.pairing.reject_request(req_id)
        return JSONResponse({"rejected": ok}, status_code=200 if ok else 404)

    async def api_pairing_revoke(request: Request) -> JSONResponse:
        device_id = request.path_params["device_id"]
        ok = svc.pairing.revoke_device(device_id)
        return JSONResponse({"revoked": ok}, status_code=200 if ok else 404)

    async def api_cdp_status(_request: Request) -> JSONResponse:
        from . import cdp

        tabs = await asyncio.to_thread(cdp.list_tabs)
        return JSONResponse(
            {
                "available": bool(tabs),
                "port": cdp.CDP_PORT,
                "tabs": [{"title": t.title, "url": t.url} for t in tabs[:10]],
            }
        )

    async def api_cdp_launch(_request: Request) -> JSONResponse:
        from . import cdp

        res = await asyncio.to_thread(cdp.launch_chrome_cdp, url="https://www.google.com/")
        return JSONResponse(res, status_code=200 if res.get("ok") else 400)

    async def api_alerts(_request: Request) -> JSONResponse:
        return JSONResponse(svc.check_health())

    async def api_alert_ack(request: Request) -> JSONResponse:
        alert_id = int(request.path_params["alert_id"])
        ok = svc.watchdog.acknowledge(alert_id)
        return JSONResponse({"acknowledged": ok}, status_code=200 if ok else 404)

    routes = [
        Route("/", index, methods=["GET"]),
        Route("/view", view_page, methods=["GET"]),
        Route("/static/{name}", static_asset, methods=["GET"]),
        Route("/api/status", api_status, methods=["GET"]),
        Route("/api/latest_view", api_latest_view, methods=["GET"]),
        Route("/api/settings", api_settings, methods=["POST"]),
        Route("/api/messages", api_messages, methods=["GET"]),
        Route("/api/messages", api_messages_clear, methods=["DELETE"]),
        Route("/api/command", api_command, methods=["POST"]),
        Route("/api/tasks", api_tasks, methods=["GET"]),
        Route("/api/tasks", api_tasks_clear, methods=["DELETE"]),
        Route("/api/tasks/cancel", api_task_cancel, methods=["POST"]),
        Route("/api/tasks/approve", api_task_approve, methods=["POST"]),
        Route("/api/tasks/deny", api_task_deny, methods=["POST"]),
        Route("/api/memory", api_memory_list, methods=["GET"]),
        Route("/api/memory", api_memory_upsert, methods=["POST"]),
        Route("/api/memory/{entry_id:int}", api_memory_update, methods=["PUT"]),
        Route("/api/memory/{entry_id:int}", api_memory_delete, methods=["DELETE"]),
        Route("/api/memory/clear", api_memory_clear, methods=["POST"]),
        Route("/api/tts/voices", api_voices, methods=["GET"]),
        Route("/api/tts/speak", api_tts_speak, methods=["POST"]),
        Route("/api/tts/stop", api_tts_stop, methods=["POST"]),
        Route("/api/voice/start", api_voice_start, methods=["POST"]),
        Route("/api/voice/stop", api_voice_stop, methods=["POST"]),
        Route("/api/voice/cancel", api_voice_cancel, methods=["POST"]),
        Route("/api/voice/handsfree/start", api_voice_handsfree_start, methods=["POST"]),
        Route("/api/voice/handsfree/stop", api_voice_handsfree_stop, methods=["POST"]),
        Route("/api/voice/live/start", api_voice_live_start, methods=["POST"]),
        Route("/api/voice/live/stop", api_voice_live_stop, methods=["POST"]),
        Route("/api/voice/devices", api_voice_devices, methods=["GET"]),
        Route("/api/keys", api_keys_set, methods=["POST"]),
        Route("/api/keys/{name}", api_keys_delete, methods=["DELETE"]),
        Route("/api/windows", api_windows, methods=["GET"]),
        Route("/api/windows/switch", api_window_switch, methods=["POST"]),
        Route("/api/pairing", api_pairing_status, methods=["GET"]),
        Route("/api/pairing/code", api_pairing_code, methods=["POST"]),
        Route("/api/pairing/requests/{request_id}/approve", api_pairing_approve, methods=["POST"]),
        Route("/api/pairing/requests/{request_id}/reject", api_pairing_reject, methods=["POST"]),
        Route("/api/pairing/devices/{device_id}", api_pairing_revoke, methods=["DELETE"]),
        Route("/api/browser/cdp", api_cdp_status, methods=["GET"]),
        Route("/api/browser/cdp/launch", api_cdp_launch, methods=["POST"]),
        Route("/api/alerts", api_alerts, methods=["GET"]),
        Route("/api/alerts/{alert_id:int}/ack", api_alert_ack, methods=["POST"]),
    ]

    app = Starlette(routes=routes, lifespan=lifespan)
    app.add_middleware(SecurityMiddleware)
    app.state.service = svc
    app.state.api_token = token
    return app


def run_server(*, host: str = "127.0.0.1", port: int = 8787, open_browser: bool = True) -> None:
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("ATLAS desktop UI binds strictly to loopback (127.0.0.1) for security")
    svc = DesktopService()
    svc.server_port = port
    svc.hydrate_vault_keys()
    hotkey: GlobalHotkey | None = None
    loop_holder: dict[str, asyncio.AbstractEventLoop | None] = {"loop": None}

    def _run_on_loop(fn) -> None:
        loop = loop_holder["loop"]
        if loop is not None and loop.is_running():
            loop.call_soon_threadsafe(fn)

    def _on_pill_approve() -> None:
        _run_on_loop(lambda: svc.resolve_approval(True))

    def _on_pill_deny() -> None:
        _run_on_loop(lambda: svc.resolve_approval(False))

    def _on_pill_enable_control() -> None:
        def _enable() -> None:
            svc.update_settings({"allow_desktop_control": True})
            pill.show("ok", "Desktop Control ON — speak your command.", force=True)

        _run_on_loop(_enable)

    def _on_pill_open_dashboard() -> None:
        try:
            windows_ops.open_url(f"http://{host}:{port}/view", browser="chrome")
        except Exception:
            webbrowser.open(f"http://{host}:{port}/view")

    def _on_pill_cancel_task() -> None:
        _run_on_loop(lambda: svc.cancel_active_task_only("Cancelled from floating pill"))

    pill = FloatingPill(
        on_approve=_on_pill_approve,
        on_deny=_on_pill_deny,
        on_enable_control=_on_pill_enable_control,
        on_open_dashboard=_on_pill_open_dashboard,
        on_cancel_task=_on_pill_cancel_task,
    )

    def _on_hf_state(state: str, text: str, force: bool = False) -> None:
        if state == "stopped":
            pill.hide()
        elif state == "error":
            pill.show("error", text, auto_hide_s=4.0, force=force)
        else:
            pill.show(state, text, force=force)

    def _schedule_shutdown() -> None:
        import os
        import threading

        # Cut audio immediately on close so neither Gemini TTS nor SAPI keeps speaking.
        try:
            svc.stop_speaking()
        except Exception:
            pass
        try:
            svc.stop_live_voice()
        except Exception:
            pass

        def _exit_soon() -> None:
            import time

            time.sleep(0.15)
            try:
                svc.stop_speaking()
                svc.stop_handsfree()
                svc.stop_live_voice()
            except Exception:
                pass
            try:
                if hasattr(svc._tts, "close"):
                    svc._tts.close()
            except Exception:
                pass
            try:
                pill.hide()
            except Exception:
                pass
            os._exit(0)

        threading.Thread(target=_exit_soon, name="atlas-exit", daemon=True).start()

    svc.set_overlay_listener(_on_hf_state)
    svc.set_shutdown_callback(_schedule_shutdown)

    async def _handle_hotkey() -> None:
        loop = asyncio.get_running_loop()
        if not svc.handsfree_active:
            try:
                svc.start_handsfree(loop, on_state=_on_hf_state)
            except Exception as exc:
                pill.show("error", str(exc), auto_hide_s=4.0)
        else:
            svc.stop_handsfree()
            pill.hide()

    def _on_hotkey() -> None:
        loop = loop_holder["loop"]
        if loop is not None and loop.is_running():
            asyncio.run_coroutine_threadsafe(_handle_hotkey(), loop)

    def _on_tray_toggle_control() -> None:
        def _toggle() -> None:
            new_val = not svc.allow_desktop_control
            svc.update_settings({"allow_desktop_control": new_val})
            pill.show("ok", f"Desktop Control {'ON' if new_val else 'OFF'}.", auto_hide_s=2.5, force=True)

        _run_on_loop(_toggle)

    tray = SystemTray(
        on_open=_on_pill_open_dashboard,
        on_toggle_voice=_on_hotkey,
        on_toggle_control=_on_tray_toggle_control,
        on_exit=_schedule_shutdown,
    )

    @asynccontextmanager
    async def _lifespan(_app: Starlette):
        nonlocal hotkey
        loop_holder["loop"] = asyncio.get_running_loop()
        _app.state.on_handsfree_state = _on_hf_state
        if sys.platform == "win32":
            from .draw_overlay import get_draw_overlay

            pill.start()
            tray.start()
            get_draw_overlay().start()
            svc.context_watcher.start()
            svc.override_watcher.start()
            hotkey = GlobalHotkey(_on_hotkey)
            if hotkey.start():
                svc.hotkey_status = "Ctrl+Alt+Space"
            else:
                svc.hotkey_status = f"unavailable ({hotkey.error})"
        try:
            yield
        finally:
            if hotkey is not None:
                hotkey.stop()
            svc.override_watcher.stop()
            svc.context_watcher.stop()
            try:
                from .draw_overlay import get_draw_overlay

                get_draw_overlay().stop()
            except Exception:
                pass
            tray.stop()
            pill.stop()

    app = create_app(svc, lifespan=_lifespan)

    url = f"http://{host}:{port}/"
    if open_browser:
        try:
            windows_ops.open_url(url, browser="chrome")
        except Exception:
            webbrowser.open(url)
    try:
        uvicorn.run(app, host=host, port=port, log_level="warning")
    finally:
        if hotkey is not None:
            hotkey.stop()
        pill.stop()
        svc.close()
