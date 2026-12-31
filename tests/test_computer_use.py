"""Unit tests for ATLAS computer-use primitives and safety gates (no real clicks)."""

from __future__ import annotations

import asyncio

import pytest

from freefall.config import Config
from freefall.desktop import computer_use
from freefall.desktop.agent import AgentCore
from freefall.memory import MemoryStore
from freefall.tasks.state import TaskExecution, TaskState
from freefall.types import DisplayGeometry


def test_risky_labels_and_combos():
    assert computer_use.is_risky_label("Send message") is True
    assert computer_use.is_risky_label("Delete file") is True
    assert computer_use.is_risky_label("Pay now") is True
    assert computer_use.is_risky_label("Sign in") is True
    assert computer_use.is_risky_label("bhej do") is True
    assert computer_use.is_risky_label("Search bar in WhatsApp") is False

    assert computer_use.is_risky_combo("alt+f4") is True
    assert computer_use.is_risky_combo("ctrl+w") is True
    assert computer_use.is_risky_combo("ctrl+q") is True
    assert computer_use.is_risky_combo("shift+delete") is True
    assert computer_use.is_risky_combo("ctrl+enter") is True
    assert computer_use.is_risky_combo("ctrl+f") is False
    assert computer_use.is_risky_combo("ctrl+t") is False
    assert computer_use.is_risky_combo("ctrl+l") is False


def test_norm1000_mapping_and_clamping():
    d = DisplayGeometry(display_id=1, x=0.0, y=0.0, width_pt=1920.0, height_pt=1080.0, scale=1.0, is_main=True)
    assert computer_use.norm1000_to_screen(500, 500, d) == (960.0, 540.0)
    assert computer_use.norm1000_to_screen(-50, 1200, d) == (0.0, 1080.0)

    d2 = DisplayGeometry(display_id=2, x=-1920.0, y=0.0, width_pt=1920.0, height_pt=1080.0, scale=1.0, is_main=False)
    assert computer_use.norm1000_to_screen(500, 500, d2) == (-960.0, 540.0)


def test_find_and_executable_guard(tmp_path):
    (tmp_path / "resume_2026.pdf").write_text("pdf", encoding="utf-8")
    (tmp_path / "evil.ps1").write_text("Write-Host hi", encoding="utf-8")

    matches = computer_use.find_local_files("resume", roots=[tmp_path])
    assert len(matches) == 1 and matches[0]["name"] == "resume_2026.pdf"

    assert computer_use.is_executable_path(tmp_path / "evil.ps1") is True
    assert computer_use.is_executable_path(tmp_path / "resume_2026.pdf") is False
    with pytest.raises(ValueError, match="executable"):
        computer_use.open_local_file(tmp_path / "evil.ps1")


def test_agent_gates_desktop_control_and_risky_actions():
    mem = MemoryStore(":memory:")
    try:
        # Off by default -> blocked!
        agent_off = AgentCore(mem, Config(), allow_desktop_control=False)
        t = TaskExecution(task_id=1, description="gate")
        r = asyncio.run(agent_off._execute_tool(t, "press_key", {"combo": "ctrl+f"}))
        assert r["ok"] is False and "Desktop Control is OFF" in r["error"]

        # On, but risky shortcut / press_enter -> MUST ask approval!
        asked = []

        async def deny(task, tool, summary, args):
            asked.append((tool, summary))
            return False

        agent_on = AgentCore(mem, Config(), allow_desktop_control=True, request_approval=deny)
        t2 = TaskExecution(task_id=2, description="risky")
        t2.transition(TaskState.PLANNING)
        t2.transition(TaskState.EXECUTING)

        r2 = asyncio.run(agent_on._execute_tool(t2, "press_key", {"combo": "alt+f4"}))
        assert r2["ok"] is False and "denied" in r2["error"]

        r3 = asyncio.run(agent_on._execute_tool(t2, "type_on_screen", {"text": "hello", "press_enter": True}))
        assert r3["ok"] is False and "denied" in r3["error"]

        assert len(asked) == 2
        assert asked[0][0] == "press_key"
        assert asked[1][0] == "type_on_screen"
    finally:
        mem.close()


def test_control_required_callback_and_close_app_requires_approval():
    mem = MemoryStore(":memory:")
    try:
        ctrl_events: list[str] = []
        agent_off = AgentCore(
            mem,
            Config(),
            allow_desktop_control=False,
            on_control_required=ctrl_events.append,
        )
        t = TaskExecution(task_id=10, description="press")
        r = asyncio.run(agent_off._execute_tool(t, "click_on_screen", {"target": "Search"}))
        assert r["ok"] is False
        assert "Enable Control" in r["error"]
        assert len(ctrl_events) == 1 and "Enable Desktop Control" in ctrl_events[0]

        # close_app MUST be in MEDIUM_RISK_TOOLS (always asks approval via run()).
        calls = 0

        async def fake_groq(messages, tools):
            nonlocal calls
            calls += 1
            if calls == 1:
                return {
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "tool_calls": [
                                    {
                                        "id": "c1",
                                        "type": "function",
                                        "function": {"name": "close_app", "arguments": '{"title": "WhatsApp"}'},
                                    }
                                ],
                            }
                        }
                    ]
                }
            return {"choices": [{"message": {"role": "assistant", "content": "Cancelled closing WhatsApp."}}]}

        asked: list[tuple[str, str]] = []

        async def deny(task, tool, summary, args):
            asked.append((tool, summary))
            return False

        agent = AgentCore(mem, Config(), allow_desktop_control=False, request_approval=deny, groq_chat_fn=fake_groq)
        t2 = TaskExecution(task_id=11, description="close whatsapp")
        t2.transition(TaskState.PLANNING)
        reply, _metrics = asyncio.run(agent.run("close WhatsApp", t2))
        assert asked == [("close_app", "Close window: WhatsApp")]
        assert "Cancelled" in reply
    finally:
        mem.close()


def test_overlay_text_formatting_and_service_approval_notification():
    from freefall.desktop.overlay import MAX_PILL_CHARS, format_pill_text
    from freefall.desktop.service import DesktopService

    short = "I'm ready to close WhatsApp."
    assert format_pill_text(short) == short
    long_msg = "word " * 100
    clamped = format_pill_text(long_msg)
    assert len(clamped) == MAX_PILL_CHARS
    assert clamped.endswith("…")

    events: list[tuple[str, str]] = []

    async def scenario():
        svc = DesktopService(memory_path=":memory:", pairing_path=":memory:", tts_spec="off", stt_spec="off", use_credentials_vault=False)
        try:
            svc.set_overlay_listener(lambda s, t: events.append((s, t)))
            t = svc._new_task("close whatsapp")
            t.transition(TaskState.PLANNING)
            t.transition(TaskState.WAITING_FOR_APPROVAL)
            wait_task = asyncio.create_task(svc._wait_for_approval(t, "close_app", "Close window: WhatsApp", {"title": "WhatsApp"}))
            await asyncio.sleep(0.05)
            assert any(s == "approval" and "Close window: WhatsApp" in txt for s, txt in events)
            svc.resolve_approval(False)
            assert await wait_task is False
            assert events[-1][0] == "thinking"

            svc._notify_control_required("Enable Desktop Control to click")
            assert events[-1][0] == "control_off"
        finally:
            svc.close()

    asyncio.run(scenario())


def test_close_window_rejects_empty_query():
    from freefall.tools import windows_ops

    with pytest.raises(ValueError, match="empty"):
        windows_ops.close_window("   ")


def test_open_file_executable_asks_approval_and_rate_limit_fallback(tmp_path):
    import time

    exe = tmp_path / "game.exe"
    exe.write_bytes(b"MZ")
    mem = MemoryStore(":memory:")
    try:
        asked: list[tuple[str, str]] = []

        async def deny(task, tool, summary, args):
            asked.append((tool, summary))
            return False

        agent = AgentCore(mem, Config(), request_approval=deny)
        t = TaskExecution(task_id=20, description="launch exe")
        t.transition(TaskState.PLANNING)
        t.transition(TaskState.EXECUTING)
        r = asyncio.run(agent._execute_tool(t, "open_file", {"path": str(exe)}))
        assert r["ok"] is False and "denied" in r["error"]
        assert asked == [("open_file", "Launch executable: game.exe")]

        # Rate-limit cooldown skips primary model and moves to fallback.
        agent._model_cooldowns[agent.groq_model] = time.monotonic() + 60.0
        cands = agent._groq_candidates()
        assert agent.groq_model not in cands
        assert cands[0] == "openai/gpt-oss-20b"
    finally:
        mem.close()


def test_type_into_field_drafts_safely_and_gates_enter(monkeypatch):
    mem = MemoryStore(":memory:")
    try:
        actions: list[tuple[str, object]] = []

        async def fake_ground(target, key, model=""):
            return {"ok": True, "found": True, "x": 500.0, "y": 900.0, "label": "Message box", "confidence": 0.9, "risky": False}

        monkeypatch.setattr(computer_use, "ground_target_gemini", fake_ground)
        monkeypatch.setattr(computer_use, "click_at", lambda x, y, **kw: actions.append(("click", (x, y))))
        monkeypatch.setattr(computer_use, "type_text", lambda text, press_enter=False: (actions.append(("type", (text, press_enter))) or {"ok": True}))
        monkeypatch.setenv("GEMINI_API_KEY", "dummy-gem")

        asked: list[str] = []

        async def deny(task, tool, summary, args):
            asked.append(summary)
            return False

        agent = AgentCore(mem, Config(), allow_desktop_control=True, request_approval=deny)
        t = TaskExecution(task_id=30, description="draft chat")
        t.transition(TaskState.PLANNING)
        t.transition(TaskState.EXECUTING)

        # Draft (press_enter=False): runs directly without asking approval!
        r1 = asyncio.run(agent._execute_tool(t, "type_into_field", {"target": "message box", "text": "hey there", "press_enter": False}))
        assert r1["ok"] is True
        assert actions == [("click", (500.0, 900.0)), ("type", ("hey there", False))]
        assert asked == []

        # Sending (press_enter=True): ALWAYS asks Approve/Deny!
        r2 = asyncio.run(agent._execute_tool(t, "type_into_field", {"target": "message box", "text": "hey there", "press_enter": True}))
        assert r2["ok"] is False and "denied" in r2["error"]
        assert len(asked) == 1
    finally:
        mem.close()


def test_sanitize_messages_for_gemini_handles_unsigned_tool_calls():
    from freefall.desktop.agent import _sanitize_messages_for_gemini

    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "open antigravity"},
        {
            "role": "assistant",
            "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "open_app", "arguments": '{"name":"Antigravity"}'}}],
        },
        {"role": "tool", "tool_call_id": "c1", "content": '{"ok": true, "opened_app": "Antigravity"}'},
    ]
    clean = _sanitize_messages_for_gemini(msgs)
    assert all(not m.get("tool_calls") for m in clean)
    assert all(m.get("role") != "tool" for m in clean)
    assert any("open_app" in str(m.get("content", "")) and "Antigravity" in str(m.get("content", "")) for m in clean)


def test_parse_voice_approval_is_strict():
    from freefall.desktop.service import parse_voice_approval

    for phrase in (
        "yes", "Approve.", "approve it", "yes approve", "go ahead!", "haan", "ok",
        "yes close it", "yes approved", "okay close the tab", "yeah approve it",
        "sure go ahead", "you can close it", "go ahead and close the tab",
        "yeah go ahead and close it", "ok you can close the tab", "just do it",
        "go for it", "yes go for it", "sounds good", "sure thing", "absolutely",
        "haan band kar do", "alright do it", "yes please close it",
    ):
        assert parse_voice_approval(phrase) is True, phrase
    for phrase in (
        "no", "Deny.", "deny it", "no cancel", "cancel", "nahi", "stop",
        "no don't close it", "wait cancel that", "keep it open", "nah leave it", "yes actually no",
        "wait", "hold on", "never mind", "skip it", "forget it",
    ):
        assert parse_voice_approval(phrase) is False, phrase
    for phrase in (
        "maybe", "yes or no", "not sure", "what is this", "open chrome",
        "yes delete everything else", "should I close it?", "maybe yes",
        "wait a second",
    ):
        assert parse_voice_approval(phrase) is None, phrase


def test_agent_rejects_hallucinated_action_without_tool_call():
    mem = MemoryStore(":memory:")
    try:
        calls = 0

        async def fake_llm(messages, tools):
            nonlocal calls
            calls += 1
            return {"choices": [{"message": {"role": "assistant", "content": "Pasted the image."}}]}

        agent = AgentCore(mem, Config(), allow_desktop_control=True, groq_chat_fn=fake_llm)
        t = TaskExecution(task_id=40, description="paste image")
        t.transition(TaskState.PLANNING)
        reply, metrics = asyncio.run(agent.run("paste the current copied image", t))
        assert calls == 2  # retried once with correction prompt
        assert metrics["tool_calls"] == 0
        assert t.state == TaskState.FAILED
        assert "No action was actually executed" in reply

        # Also catches present-continuous claims like "Switching to Firefox."
        calls = 0

        async def fake_llm_ing(messages, tools):
            nonlocal calls
            calls += 1
            return {"choices": [{"message": {"role": "assistant", "content": "Switching to Firefox."}}]}

        t2 = TaskExecution(task_id=41, description="switch firefox")
        t2.transition(TaskState.PLANNING)
        agent._groq_chat_fn = fake_llm_ing
        reply2, metrics2 = asyncio.run(agent.run("Twist to Firefox.", t2))
        assert calls == 2
        assert metrics2["tool_calls"] == 0
        assert t2.state == TaskState.FAILED
        assert "No action was actually executed" in reply2
    finally:
        mem.close()


def test_pill_strips_markdown_and_tables():
    from freefall.desktop.overlay import format_pill_text

    raw = "**5-Day Sikkim Itinerary** | Day | Plan |\n|---|---|\n| **1** | Arrive in Gangtok |"
    out = format_pill_text(raw)
    assert "**" not in out
    assert "---" not in out
    assert "5-Day Sikkim Itinerary" in out
    assert "Arrive in Gangtok" in out
