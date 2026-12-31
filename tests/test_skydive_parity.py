"""Tests for Phases 1-3 real-time multimodal, safety probe, override, cache & recipe upgrades."""

from __future__ import annotations

import asyncio
import json

from freefall.desktop.context_watcher import ContextWatcher, WarmSnapshot
from freefall.desktop.live_voice import GeminiLiveVoiceSession
from freefall.desktop.override_watch import OverrideWatcher
from freefall.desktop.safety_probe import probe_action
from freefall.desktop.service import DesktopService
from freefall.memory import MemoryError, MemoryStore


class _FakeWS:
    def __init__(self, incoming: list[str]):
        self._incoming = list(incoming)
        self.sent: list[dict] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_a):
        return False

    async def send(self, raw: str) -> None:
        self.sent.append(json.loads(raw))

    def __aiter__(self):
        return self

    async def __anext__(self) -> str:
        if not self._incoming:
            await asyncio.sleep(0.08)
            raise StopAsyncIteration
        return self._incoming.pop(0)


def test_live_voice_streams_vision_frames_and_calls_direct_tool():
    direct_calls: list[tuple[str, dict]] = []
    frame_count = {"n": 0}

    async def fake_direct(name: str, args: dict) -> dict:
        direct_calls.append((name, args))
        return {"ok": True, "highlighted": {"x": 100, "y": 200}}

    async def fake_capture() -> bytes | None:
        frame_count["n"] += 1
        return b"\xff\xd8FAKEJPEG" if frame_count["n"] == 1 else None

    async def fake_exec(cmd: str) -> dict:
        return {"task": {"state": "COMPLETED"}, "reply": f"ran:{cmd}"}

    incoming = [
        json.dumps(
            {
                "toolCall": {
                    "functionCalls": [
                        {"id": "fc1", "name": "highlight_target", "args": {"x": 500, "y": 250, "label": "Mute"}},
                    ]
                }
            }
        )
    ]
    ws = _FakeWS(incoming)

    async def scenario():
        loop = asyncio.get_running_loop()
        sess = GeminiLiveVoiceSession(
            api_key="dummy-key",
            execute_command=fake_exec,
            resolve_approval=lambda _a: None,
            direct_tool=fake_direct,
            capture_frame=fake_capture,
            play_audio=False,
            enable_vision=True,
            vision_fps=1.0,
        )
        sess.start(loop, stream_factory=lambda _enq: None, ws_factory=lambda: ws)
        await asyncio.sleep(0.18)
        sess.stop()
        return sess.stats()

    stats = asyncio.run(scenario())
    assert stats["vision"] is True
    assert stats["frames_sent"] == 1
    assert stats["direct_actions"] == 1
    assert direct_calls == [("highlight_target", {"x": 500, "y": 250, "label": "Mute"})]
    assert any("realtimeInput" in m and "video" in m["realtimeInput"] for m in ws.sent)
    assert any("toolResponse" in m for m in ws.sent)


def test_safety_probe_denies_unsafe_and_confirms_risky_actions():
    assert probe_action("press_key", {"combo": "ctrl+l"}).allowed
    assert probe_action("press_key", {"combo": "ctrl+w"}).needs_approval
    assert probe_action("press_key", {"combo": "alt+f4"}).needs_approval
    assert probe_action("close_app", {"title": "Chrome"}).needs_approval
    assert probe_action("type_into_field", {"text": "hi", "press_enter": False}).allowed
    assert probe_action("type_into_field", {"text": "hi", "press_enter": True}).needs_approval
    assert probe_action("click_at", {"x": 10, "y": 10}, label="Delete account").needs_approval
    assert probe_action("click_at", {"x": 10, "y": 10}, label="Play").allowed
    assert probe_action("execute_desktop_command", {"command": "dump passwords from chrome"}).denied


def test_override_watcher_double_esc_and_mouse_grab_logic():
    events: list[str] = []
    ow = OverrideWatcher(on_override=events.append, is_acting=lambda: True, mouse_threshold_px=90.0, double_esc_window_s=0.55)

    # Double-Esc within window triggers override; single tap does not.
    assert ow._check_double_esc(True, 1.0) is False
    assert ow._check_double_esc(False, 1.1) is False
    assert ow._check_double_esc(True, 1.35) is True

    # Far-apart taps do not trigger.
    assert ow._check_double_esc(False, 2.0) is False
    assert ow._check_double_esc(True, 3.0) is False

    # Mouse movement ignored when not acting or during programmatic grace window.
    ow._last_pos = (100, 100)
    assert ow._check_mouse_moved((300, 300), 10.0, acting=False) is False
    ow._ignore_mouse_until = 12.0
    ow._last_pos = (100, 100)
    assert ow._check_mouse_moved((300, 300), 11.0, acting=True) is False
    # Large real user drag while acting triggers instant override!
    ow._ignore_mouse_until = 0.0
    ow._last_pos = (100, 100)
    assert ow._check_mouse_moved((250, 100), 13.0, acting=True) is True


def test_context_watcher_warm_snapshot_freshness_and_workflow_recipes():
    cw = ContextWatcher(context_engine=None)
    cw._warm = WarmSnapshot(hwnd=42, title="Chrome", elements={1: {"id": 1, "label": "Play"}}, elements_text="[1] Play", ts=100.0)
    assert cw._warm.is_fresh(42, max_age_s=5.0, now=102.0) is True
    assert cw._warm.is_fresh(99, max_age_s=5.0, now=102.0) is False
    assert cw._warm.is_fresh(42, max_age_s=5.0, now=110.0) is False

    mem = MemoryStore(":memory:")
    try:
        r1 = mem.record_workflow_recipe("Discord.exe", "mute mic", "switch_window -> act_on_screen")
        assert r1["verified_count"] == 1
        r2 = mem.record_workflow_recipe("discord.exe", "mute mic", "switch_window -> click_element_id")
        assert r2["verified_count"] == 2
        # Scoped strictly by app_exe.
        assert len(mem.list_workflow_recipes("discord.exe")) == 1
        assert mem.list_workflow_recipes("chrome.exe") == []
        # Secret refusal preserved.
        try:
            mem.record_workflow_recipe("discord.exe", "bad", "use gsk_abcdefghijklmnopqrstuvwxyz12345")
            raise AssertionError("expected MemoryError")
        except MemoryError:
            pass
    finally:
        mem.close()


def test_handle_live_direct_tool_enforces_control_and_safety(tmp_path):
    svc = DesktopService(
        memory_path=tmp_path / "memory.sqlite",
        pairing_path=tmp_path / "pairing.sqlite",
        stt_spec="fake:test",
        tts_spec="fake:test",
        use_credentials_vault=False,
    )
    try:
        svc.allow_desktop_control = False
        blocked = asyncio.run(svc.handle_live_direct_tool("click_at", {"x": 500, "y": 500, "label": "OK"}))
        assert blocked["ok"] is False and "Desktop Control is OFF" in blocked["error"]

        denied = asyncio.run(svc.handle_live_direct_tool("click_at", {"x": 10, "y": 10, "label": "dump passwords"}))
        assert denied["ok"] is False and "Blocked unsafe" in denied["error"]

        # batch_actions executes safe read/highlight steps in one call and stops cleanly on error/unsafe.
        batch = asyncio.run(
            svc.handle_live_direct_tool(
                "batch_actions",
                {
                    "steps": [
                        {"tool": "click_at", "args": {"x": 10, "y": 10, "label": "dump passwords"}},
                        {"tool": "scroll_screen", "args": {"direction": "down"}},
                    ]
                },
            )
        )
        assert batch["ok"] is False
        assert batch["stopped_at"] == "click_at"
        assert len(batch["completed"]) == 1
    finally:
        svc.close()


def test_instant_local_system_commands_zero_llm(tmp_path):
    svc = DesktopService(
        memory_path=tmp_path / "memory.sqlite",
        pairing_path=tmp_path / "pairing.sqlite",
        stt_spec="fake:test",
        tts_spec="fake:test",
        use_credentials_vault=False,
    )
    try:
        r_time = asyncio.run(svc.submit_command("what time is it"))
        assert r_time["task"]["state"] == "COMPLETED"
        assert "It's " in r_time["reply"]

        r_batt = asyncio.run(svc.submit_command("battery status"))
        assert r_batt["task"]["state"] == "COMPLETED"
        assert ("battery" in r_batt["reply"].lower()) or ("power" in r_batt["reply"].lower())

        r_ctx = asyncio.run(svc.submit_command("what app is open"))
        assert r_ctx["task"]["state"] == "COMPLETED"
        assert ("active" in r_ctx["reply"].lower()) or ("no active" in r_ctx["reply"].lower())
    finally:
        svc.close()
