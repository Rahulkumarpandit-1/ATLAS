"""Loopback-only Chrome DevTools Protocol (CDP) adapter (zero new dependencies).

Reuses pinned `httpx==0.29.0` and `websockets==15.0.1`. Strictly talks to
`127.0.0.1` (never exposes remote debugging to LAN/internet).

Capabilities when Chrome is running with `--remote-debugging-port=9222`:
- List real browser tabs (`title`, `url`, `id`, `ws_url`).
- Inspect real DOM `<video>`/`<audio>` playback state (`paused`, `currentTime`, `duration`).
- Play/pause media directly inside the exact tab AND verify the resulting `paused` state.
- Extract visible text from the open page for "summarize this page" (untrusted data).
- Launch Chrome cleanly with loopback CDP using a dedicated profile directory.
"""

from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import websockets

from ..tools import windows_ops

CDP_HOST = "127.0.0.1"
CDP_PORT = 9222
CDP_BASE = f"http://{CDP_HOST}:{CDP_PORT}"


@dataclass(frozen=True)
class CDPTab:
    tab_id: str
    title: str
    url: str
    ws_url: str

    @property
    def is_youtube(self) -> bool:
        return "youtube.com/" in self.url.casefold()


def _is_loopback_ws(ws_url: str) -> bool:
    low = (ws_url or "").strip().casefold()
    return low.startswith(("ws://127.0.0.1:", "ws://localhost:", "ws://[::1]:"))


def list_tabs(*, port: int = CDP_PORT, timeout_s: float = 0.8) -> list[CDPTab]:
    """List open page tabs from loopback Chrome CDP, returning [] if unavailable."""
    try:
        resp = httpx.get(f"http://{CDP_HOST}:{port}/json/list", timeout=httpx.Timeout(timeout_s))
        if resp.status_code != 200:
            return []
        raw = resp.json()
    except (httpx.HTTPError, ValueError):
        return []
    tabs: list[CDPTab] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict) or item.get("type") != "page":
            continue
        ws = str(item.get("webSocketDebuggerUrl") or "")
        if not _is_loopback_ws(ws):
            continue
        tabs.append(
            CDPTab(
                tab_id=str(item.get("id") or ""),
                title=str(item.get("title") or "").strip(),
                url=str(item.get("url") or "").strip(),
                ws_url=ws,
            )
        )
    return tabs


def available(*, port: int = CDP_PORT) -> bool:
    return bool(list_tabs(port=port, timeout_s=0.4))


def find_media_tabs(tabs: list[CDPTab]) -> list[CDPTab]:
    return [t for t in tabs if any(h in t.url.casefold() for h in ("youtube.com/watch", "spotify.com", "netflix.com/watch"))]


async def eval_js(ws_url: str, expression: str, *, timeout_s: float = 3.0) -> Any:
    """Evaluate a JavaScript expression inside a loopback CDP tab."""
    if not _is_loopback_ws(ws_url):
        raise ValueError("refusing non-loopback CDP WebSocket URL")
    payload = {
        "id": 1,
        "method": "Runtime.evaluate",
        "params": {"expression": expression, "returnByValue": True, "awaitPromise": True},
    }
    async with websockets.connect(ws_url, open_timeout=timeout_s, close_timeout=1.0, max_size=2 * 1024 * 1024) as ws:
        await ws.send(json.dumps(payload))
        while True:
            raw = await ws.recv()
            msg = json.loads(raw)
            if msg.get("id") == 1:
                if "error" in msg:
                    raise RuntimeError(str(msg["error"]))
                result = (msg.get("result") or {}).get("result") or {}
                if result.get("subtype") == "error":
                    raise RuntimeError(str(result.get("description") or "JS error"))
                return result.get("value")


async def get_media_state(ws_url: str) -> dict[str, Any]:
    """Read real DOM `<video>`/`<audio>` playback state from a tab."""
    js = """(() => {
      const m = document.querySelector('video, audio');
      if (!m) return {found: false};
      return {
        found: true,
        paused: Boolean(m.paused),
        ended: Boolean(m.ended),
        currentTime: Number(m.currentTime || 0),
        duration: Number.isFinite(m.duration) ? Number(m.duration) : 0,
        title: String(document.title || '').slice(0, 120)
      };
    })()"""
    val = await eval_js(ws_url, js)
    return val if isinstance(val, dict) else {"found": False}


async def set_media_playing(ws_url: str, *, playing: bool) -> dict[str, Any]:
    """Play or pause the tab's real DOM media element and verify resulting state."""
    action = "await m.play();" if playing else "m.pause();"
    js = f"""(async () => {{
      const m = document.querySelector('video, audio');
      if (!m) return {{found: false, ok: false}};
      try {{ {action} }} catch (e) {{ return {{found: true, ok: false, error: String(e)}}; }}
      return {{
        found: true,
        ok: true,
        paused: Boolean(m.paused),
        currentTime: Number(m.currentTime || 0),
        title: String(document.title || '').slice(0, 120)
      }};
    }})()"""
    val = await eval_js(ws_url, js)
    return val if isinstance(val, dict) else {"found": False, "ok": False}


async def seek_media(ws_url: str, *, absolute_s: float | None = None, delta_s: float | None = None) -> dict[str, Any]:
    """Seek a browser tab's DOM `<video>`/`<audio>` directly and verify the new timestamp."""
    if absolute_s is not None:
        expr = f"const target = {float(absolute_s):.3f};"
    elif delta_s is not None:
        expr = f"const target = Number(m.currentTime || 0) + ({float(delta_s):.3f});"
    else:
        return {"found": False, "ok": False, "error": "absolute_s or delta_s required"}
    js = f"""(() => {{
      const m = document.querySelector('video, audio');
      if (!m) return {{found: false, ok: false}};
      const before = Number(m.currentTime || 0);
      const dur = Number.isFinite(m.duration) ? Number(m.duration) : 0;
      {expr}
      const clamped = dur > 0 ? Math.max(0, Math.min(dur, target)) : Math.max(0, target);
      m.currentTime = clamped;
      return {{
        found: true,
        ok: true,
        before,
        after: Number(m.currentTime || clamped),
        duration: dur,
        title: String(document.title || '').slice(0, 120)
      }};
    }})()"""
    val = await eval_js(ws_url, js)
    return val if isinstance(val, dict) else {"found": False, "ok": False}


async def extract_page_text(ws_url: str, *, max_chars: int = 2400) -> dict[str, Any]:
    """Extract bounded visible text from a tab (marked untrusted data)."""
    cap = max(200, min(6000, int(max_chars)))
    js = f"""(() => {{
      return {{
        title: String(document.title || '').slice(0, 160),
        url: String(location.href || '').slice(0, 300),
        text: String((document.body && document.body.innerText) || '').replace(/\\s+/g, ' ').trim().slice(0, {cap})
      }};
    }})()"""
    val = await eval_js(ws_url, js)
    if not isinstance(val, dict):
        return {"ok": False, "error": "empty page result"}
    val["ok"] = True
    val["untrusted_data"] = True
    return val


async def navigate_tab(ws_url: str, url: str) -> dict[str, Any]:
    """Navigate an existing Chrome tab in-place via loopback CDP (strictly http/https only)."""
    import urllib.parse

    parsed = urllib.parse.urlsplit((url or "").strip())
    if parsed.scheme not in ("https", "http") or not parsed.netloc:
        raise ValueError(f"refusing unsafe URL scheme: {url!r}")
    safe_url = parsed.geturl()
    safe_lit = json.dumps(safe_url)
    js = f"""(() => {{ location.assign({safe_lit}); return {{ok: true, url: {safe_lit}}}; }})()"""
    val = await eval_js(ws_url, js)
    return val if isinstance(val, dict) else {"ok": False, "error": "navigate failed"}


async def go_history(ws_url: str, *, delta: int) -> dict[str, Any]:
    """Go back (`delta=-1`) or forward (`delta=1`) inside an existing tab via loopback CDP."""
    step = -1 if int(delta) < 0 else 1
    js = f"""(() => {{ history.go({step}); return {{ok: true, delta: {step}, url: String(location.href || '')}}; }})()"""
    val = await eval_js(ws_url, js)
    return val if isinstance(val, dict) else {"ok": False, "error": "history navigation failed"}


async def reload_tab(ws_url: str) -> dict[str, Any]:
    """Reload the active tab via loopback CDP."""
    js = """(() => { location.reload(); return {ok: true, url: String(location.href || '')}; })()"""
    val = await eval_js(ws_url, js)
    return val if isinstance(val, dict) else {"ok": False, "error": "reload failed"}


def launch_chrome_cdp(*, url: str = "http://127.0.0.1:8788/", port: int = CDP_PORT) -> dict[str, Any]:
    """Launch Chrome bound strictly to 127.0.0.1 CDP with a dedicated ATLAS profile."""
    if sys.platform != "win32":
        return {"ok": False, "error": "Windows Chrome launcher only"}
    exe = windows_ops._find_chrome_exe()
    if not exe:
        return {"ok": False, "error": "Google Chrome executable not found"}
    profile = Path.home() / ".freefall" / "chrome-cdp-profile"
    profile.mkdir(parents=True, exist_ok=True)
    args = [
        exe,
        f"--remote-debugging-port={int(port)}",
        f"--remote-debugging-address={CDP_HOST}",
        f"--user-data-dir={profile}",
        "--no-first-run",
        url,
    ]
    subprocess.Popen(args)
    return {"ok": True, "port": int(port), "profile": str(profile), "url": url}
