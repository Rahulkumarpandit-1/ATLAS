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


def test_browser_close_tab_approved_no_duplicate_action_id(tmp_path, monkeypatch):
    from freefall.desktop import computer_use
    from freefall.desktop.intent import ResolvedIntent
    from freefall.tasks.state import TaskState

    svc = DesktopService(
        memory_path=tmp_path / "memory.sqlite",
        pairing_path=tmp_path / "pairing.sqlite",
        stt_spec="fake:test",
        tts_spec="fake:test",
        use_credentials_vault=False,
    )
    svc.allow_desktop_control = True
    pressed = []
    monkeypatch.setattr(computer_use, "screen_fingerprint", lambda: None)
    monkeypatch.setattr(computer_use, "verify_screen_changed", lambda fp, wait_s=0.2: True)
    monkeypatch.setattr(computer_use, "press_combo", lambda combo: pressed.append(combo))

    async def _fake_approve(_task, _name, _summary, _args):
        return True

    svc._wait_for_approval = _fake_approve
    fake_intent = ResolvedIntent(
        intent="browser_close_tab",
        confidence="high",
        target_label="YouTube - Chrome",
        requires_control=True,
        requires_approval=True,
        params={"combo": "ctrl+w"},
    )
    monkeypatch.setattr("freefall.desktop.service.resolve_intent", lambda *a, **kw: fake_intent)
    try:
        res = asyncio.run(svc.submit_command("close this tab"))
        assert res["task"]["state"] == TaskState.COMPLETED.value
        assert "Closed tab" in res["reply"]
        assert pressed == ["ctrl+w"]
    finally:
        svc.close()


def test_local_command_exception_fails_task_cleanly_never_blocks_next(tmp_path, monkeypatch):
    svc = DesktopService(
        memory_path=tmp_path / "memory.sqlite",
        pairing_path=tmp_path / "pairing.sqlite",
        stt_spec="fake:test",
        tts_spec="fake:test",
        use_credentials_vault=False,
    )
    orig = svc._try_local_command
    calls = {"n": 0}

    async def _flaky(text, task):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ValueError("duplicate action_id 'browser_close_tab'")
        return await orig(text, task)

    monkeypatch.setattr(svc, "_try_local_command", _flaky)
    try:
        r1 = asyncio.run(svc.submit_command("close this tab"))
        assert r1["task"]["state"] == "FAILED"
        assert "duplicate action_id" in r1["reply"]
        # Next command must NOT be blocked by "task #... is still running; cancel it first"!
        r2 = asyncio.run(svc.submit_command("what time is it"))
        assert r2["task"]["state"] == "COMPLETED"
        assert "It's " in r2["reply"]
    finally:
        svc.close()


def test_voice_approval_new_command_denies_stale_and_runs_new(tmp_path, monkeypatch):
    import struct
    from freefall.desktop.agent import PendingApproval
    from freefall.tasks.state import TaskState

    svc = DesktopService(
        memory_path=tmp_path / "memory.sqlite",
        pairing_path=tmp_path / "pairing.sqlite",
        stt_spec="fake:test",
        tts_spec="fake:test",
        use_credentials_vault=False,
    )
    # 0.25s loud 16kHz PCM16 tone so RMS gate passes.
    loud_pcm = struct.pack("<" + "h" * 4000, *([12000] * 4000))
    ran = []

    async def _fake_transcribe(*_a, **_kw):
        return ("Switch to Chrome.", "fake:test", 5.0)

    monkeypatch.setattr(svc, "_transcribe_with_fallback", _fake_transcribe)
    monkeypatch.setattr(svc, "start_command_async", lambda cmd: ran.append(cmd) or {"accepted": True})

    try:
        # Pure helper safety guards: hedging & ambiguous pronouns stay put.
        assert svc._extract_command_during_approval("maybe") == ""
        assert svc._extract_command_during_approval("wait") == ""
        assert svc._extract_command_during_approval("close it") == ""
        assert svc._extract_command_during_approval("Switch to Chrome.") == "Switch to Chrome"
        assert svc._extract_command_during_approval("ATLAS open youtube") == "open youtube"

        # Active approval pending -> user says "Switch to Chrome." -> denies stale ctrl+w & runs new cmd!
        task = svc._new_task("close tab")
        task.transition(TaskState.PLANNING)
        task.transition(TaskState.WAITING_FOR_APPROVAL)
        pending = PendingApproval(
            task_id=task.task_id,
            tool_name="browser_close_tab",
            summary="Press shortcut: ctrl+w",
            args={},
            event=asyncio.Event(),
        )
        svc._pending_approval = pending
        asyncio.run(svc._handle_voice_approval(loud_pcm, 16000))

        assert pending.approved is False
        assert pending.event.is_set()
        assert task.state == TaskState.CANCELLED
        assert ran == ["Switch to Chrome"]
    finally:
        svc.close()


def test_floating_pill_auto_hide_rules():
    from freefall.desktop.overlay import (
        DEFAULT_LISTENING_HIDE_S,
        DEFAULT_LONG_REPLY_HIDE_S,
        DEFAULT_PAUSED_HIDE_S,
        DEFAULT_REPLY_HIDE_S,
        PINNED_STATES,
        resolve_auto_hide_s,
    )

    # Idle listening, replies, and paused auto-hide so the top of the screen stays clear.
    assert resolve_auto_hide_s("listening", "Listening…") == DEFAULT_LISTENING_HIDE_S
    assert resolve_auto_hide_s("paused", "Paused — say ATLAS") == DEFAULT_PAUSED_HIDE_S
    assert resolve_auto_hide_s("ok", "Switched to Chrome.") == DEFAULT_REPLY_HIDE_S
    assert resolve_auto_hide_s("ok", "Long reply truncated…") == DEFAULT_LONG_REPLY_HIDE_S
    assert resolve_auto_hide_s("error", "Oops") == 4.0
    assert resolve_auto_hide_s("listening", "Listening…", 1.5) == 1.5
    # Active speech, thinking, and pinned safety prompts NEVER auto-hide.
    assert resolve_auto_hide_s("speech", "Hearing you…") is None
    assert resolve_auto_hide_s("thinking", "Working…") is None
    assert resolve_auto_hide_s("approval", "Approve? ctrl+w", 2.0) is None
    assert resolve_auto_hide_s("control_off", "Enable control", 2.0) is None
    assert "paused" not in PINNED_STATES
