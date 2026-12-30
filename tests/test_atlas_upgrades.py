"""Tests for ATLAS upgrades: web research parser, UIA lookup, and screen verification."""

from __future__ import annotations

import asyncio
import sys

import pytest

from freefall.config import Config
from freefall.desktop import computer_use, uia_fast
from freefall.desktop.agent import AgentCore
from freefall.memory import MemoryStore
from freefall.tasks.state import TaskExecution, TaskState
from freefall.tools import web_research


def test_parse_ddg_lite_strips_html_and_unwraps_urls():
    sample = """
    <a class="result-link" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fsikkim">Sikkim Trip <b>Guide</b></a>
    <td class="result-snippet">Plan 5 days in Gangtok.<script>alert(1)</script> Best time Oct-May.</td>
    """
    items = web_research.parse_ddg_lite(sample, max_results=5)
    assert len(items) == 1
    assert items[0]["title"] == "Sikkim Trip Guide"
    assert items[0]["url"] == "https://example.com/sikkim"
    assert "alert" not in items[0]["snippet"]
    assert "Gangtok" in items[0]["snippet"]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_screen_fingerprint_and_verify_changed():
    fp = computer_use.screen_fingerprint()
    assert isinstance(fp, bytes)
    assert len(fp) in (0, 32)
    if fp:
        assert computer_use.verify_screen_changed(b"\x00" * 32, wait_s=0.05) is True


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_uia_find_empty_target_returns_false():
    res = uia_fast.find_uia_element("   ")
    assert res["found"] is False


def test_agent_prefers_uia_over_vision_and_reports_screen_changed(monkeypatch):
    mem = MemoryStore(":memory:")
    try:
        vision_called = []

        def fake_uia(target, timeout_s=4.0):
            return {"ok": True, "found": True, "source": "uia", "label": "Continue", "control": "Button", "x": 640.0, "y": 480.0, "confidence": 0.98, "uia_ms": 12.0}

        async def fake_vision(target, key, model=""):
            vision_called.append(target)
            return {"ok": False, "found": False}

        monkeypatch.setattr(uia_fast, "find_uia_element", fake_uia)
        monkeypatch.setattr(uia_fast, "element_state_at", lambda x, y, timeout_s=2.0: {"ok": True, "found": False})
        monkeypatch.setattr(computer_use, "ground_target_gemini", fake_vision)
        monkeypatch.setattr(computer_use, "capture_region_gray", lambda x, y, radius=90: object())
        monkeypatch.setattr(computer_use, "click_at", lambda x, y, **kw: {"ok": True, "clicked": {"x": x, "y": y}})
        monkeypatch.setattr(computer_use, "verify_region_changed", lambda before, x, y, **kw: (True, 18.4))

        agent = AgentCore(mem, Config(), allow_desktop_control=True)
        t = TaskExecution(task_id=1, description="click continue")
        t.transition(TaskState.PLANNING)
        t.transition(TaskState.EXECUTING)

        res = asyncio.run(agent._execute_tool(t, "click_on_screen", {"target": "Continue"}))
        assert res["ok"] is True
        assert res["grounded"]["source"] == "uia"
        assert res["screen_changed"] is True
        assert vision_called == []
    finally:
        mem.close()


def test_agent_opens_at_most_one_browser_tab_per_run(monkeypatch):
    mem = MemoryStore(":memory:")
    try:
        opened_urls = []
        monkeypatch.setattr("freefall.tools.windows_ops.search_web_browser", lambda q, browser="chrome": (opened_urls.append(q) or f"https://google.com/search?q={q}"))
        step = 0

        async def fake_llm(messages, tools):
            nonlocal step
            step += 1
            if step == 1:
                return {
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "tool_calls": [
                                    {"id": "c1", "type": "function", "function": {"name": "search_web", "arguments": '{"query": "Sikkim trip 5 days"}'}},
                                    {"id": "c2", "type": "function", "function": {"name": "search_web", "arguments": '{"query": "Sikkim travel itinerary"}'}},
                                ],
                            }
                        }
                    ]
                }
            return {"choices": [{"message": {"role": "assistant", "content": "Here is your 5-day Sikkim plan."}}]}

        agent = AgentCore(mem, Config(), groq_chat_fn=fake_llm)
        t = TaskExecution(task_id=2, description="sikkim")
        t.transition(TaskState.PLANNING)
        reply, _ = asyncio.run(agent.run("plan a Sikkim trip", t))
        assert opened_urls == ["Sikkim trip 5 days"]
        assert "Sikkim" in reply
    finally:
        mem.close()


def test_uia_diff_element_state_and_format():
    changed, note = uia_fast.diff_element_state(
        {"found": True, "label": "Mute", "toggle": "Off", "selected": None},
        {"found": True, "label": "Unmute", "toggle": "On", "selected": None},
    )
    assert changed is True
    assert "Mute" in note and "Unmute" in note and "Off" in note and "On" in note

    unchanged, note2 = uia_fast.diff_element_state(
        {"found": True, "label": "Mute", "toggle": "Off", "selected": None},
        {"found": True, "label": "Mute", "toggle": "Off", "selected": None},
    )
    assert unchanged is False
    assert "unchanged" in note2

    block = uia_fast.format_elements_block(
        [{"id": 14, "control": "Button", "label": "Mute", "x": 238.4, "y": 1012.2, "toggle": "Off", "selected": None}]
    )
    assert block == '[14] Button "Mute" (toggle=Off) @ (238,1012)'


def test_mean_patch_diff_detects_real_change_only():
    from PIL import Image

    a = Image.new("L", (40, 40), color=30)
    b = Image.new("L", (40, 40), color=30)
    c = Image.new("L", (40, 40), color=85)
    assert computer_use.mean_patch_diff(a, b) == 0.0
    assert computer_use.mean_patch_diff(a, c) == 55.0


def test_act_on_screen_discord_mic_uses_uia_id_and_verifies_toggle(monkeypatch):
    mem = MemoryStore(":memory:")
    try:
        clicks = []
        states = iter(
            [
                {"ok": True, "found": True, "label": "Mute", "control": "Button", "toggle": "Off", "selected": None},
                {"ok": True, "found": True, "label": "Unmute", "control": "Button", "toggle": "On", "selected": None},
            ]
        )

        async def fake_act(goal, api_key, *, elements_text="", model="", pregrabbed=None):
            assert "discord" in goal.casefold()
            assert '[14] Button "Mute"' in elements_text
            return {
                "ok": True,
                "found": True,
                "element_id": 14,
                "action": "click",
                "x": 100.0,
                "y": 100.0,
                "label": "Mute",
                "confidence": 0.97,
                "risky": False,
                "reason": "Microphone mute button in voice panel",
                "capture_ms": 40.0,
                "vision_ms": 800.0,
            }

        monkeypatch.setenv("GEMINI_API_KEY", "dummy-gem")
        monkeypatch.setattr(computer_use, "act_on_screen_gemini", fake_act)
        monkeypatch.setattr(uia_fast, "element_state_at", lambda x, y, timeout_s=2.0: next(states))
        monkeypatch.setattr(computer_use, "capture_region_gray", lambda x, y, radius=90: object())
        monkeypatch.setattr(computer_use, "click_at", lambda x, y, **kw: (clicks.append((x, y)) or {"ok": True}))
        monkeypatch.setattr(computer_use, "verify_region_changed", lambda before, x, y, **kw: (True, 12.0))

        agent = AgentCore(mem, Config(), allow_desktop_control=True)
        agent._last_ui_elements = {
            14: {"id": 14, "control": "Button", "label": "Mute", "x": 238.0, "y": 1012.0, "toggle": "Off", "selected": None}
        }
        agent._last_ui_text = uia_fast.format_elements_block(list(agent._last_ui_elements.values()))
        t = TaskExecution(task_id=3, description="turn off discord mic")
        t.transition(TaskState.PLANNING)
        t.transition(TaskState.EXECUTING)

        res = asyncio.run(agent._execute_tool(t, "act_on_screen", {"goal": "turn off the discord current channel joined mic"}))
        assert res["ok"] is True
        # Used exact UIA coords (238, 1012), not approximate Vision fallback (100, 100).
        assert clicks == [(238.0, 1012.0)]
        assert res["grounded"]["source"] == "vision+uia"
        assert res["uia_state_changed"] is True
        assert res["screen_changed"] is True
        # UI cache cleared so multi-step modals (e.g. Share Your Screen -> Screens -> Go Live) re-scan!
        assert agent._last_ui_elements == {}
    finally:
        mem.close()


def test_click_element_id_reports_unchanged_when_nothing_happened(monkeypatch):
    mem = MemoryStore(":memory:")
    try:
        monkeypatch.setattr(
            uia_fast,
            "element_state_at",
            lambda x, y, timeout_s=2.0: {"ok": True, "found": True, "label": "Mute", "toggle": "Off", "selected": None},
        )
        monkeypatch.setattr(computer_use, "capture_region_gray", lambda x, y, radius=90: object())
        monkeypatch.setattr(computer_use, "click_at", lambda x, y, **kw: {"ok": True})
        monkeypatch.setattr(computer_use, "verify_region_changed", lambda before, x, y, **kw: (False, 0.2))

        agent = AgentCore(mem, Config(), allow_desktop_control=True)
        agent._last_ui_elements = {7: {"id": 7, "control": "Button", "label": "Mute", "x": 240.0, "y": 980.0}}
        t = TaskExecution(task_id=4, description="click mute")
        t.transition(TaskState.PLANNING)
        t.transition(TaskState.EXECUTING)

        res = asyncio.run(agent._execute_tool(t, "click_element_id", {"element_id": 7}))
        assert res["ok"] is True
        assert res["screen_changed"] is False
        assert res["uia_state_changed"] is False
        assert res["region_changed"] is False
    finally:
        mem.close()


def test_password_manager_blackout_blocks_all_cloud_captures(monkeypatch):
    from freefall.desktop.agent import describe_screen_gemini

    assert computer_use.is_sensitive_title("1Password — Personal Vault") is True
    assert computer_use.is_sensitive_title("Bitwarden") is True
    assert computer_use.is_sensitive_title("KeePassXC") is True
    assert computer_use.is_sensitive_title("Credential Manager") is True
    assert computer_use.is_sensitive_title("Windows Security") is True
    assert computer_use.is_sensitive_title("Admin board | CollectiveX - Discord") is False
    assert computer_use.is_sensitive_title("Google Chrome") is False

    monkeypatch.setattr(computer_use, "sensitive_window_active", lambda: "Bitwarden — Unlocked Vault")
    monkeypatch.setattr(computer_use, "make_backend", lambda name: (_ for _ in ()).throw(AssertionError("mss must NOT run!")))

    r1 = asyncio.run(describe_screen_gemini("what is on screen?", "dummy-key"))
    r2 = asyncio.run(computer_use.ground_target_gemini("login button", "dummy-key"))
    r3 = asyncio.run(computer_use.act_on_screen_gemini("click submit", "dummy-key"))
    for r in (r1, r2, r3):
        assert r["ok"] is False
        assert r.get("blocked") == "password_manager"
        assert "Bitwarden" in r["error"]


def test_save_screenshot_saves_png_and_respects_blackout(tmp_path, monkeypatch):
    from pathlib import Path
    from PIL import Image
    from freefall.desktop.service import DesktopService

    # 1. Blackout blocks saving PNG when password manager is active.
    monkeypatch.setattr(computer_use, "sensitive_window_active", lambda: "1Password")
    blocked = computer_use.save_screenshot(output_dir=tmp_path)
    assert blocked["ok"] is False
    assert blocked["blocked"] == "password_manager"
    assert list(tmp_path.glob("*.png")) == []

    # 2. Normal capture writes a real non-empty PNG and fast path completes it.
    class _FakeBackend:
        def grab(self, display, max_edge):
            return Image.new("RGB", (1920, 1080), color=(24, 30, 40))

    monkeypatch.setattr(computer_use, "sensitive_window_active", lambda: None)
    monkeypatch.setattr(computer_use, "make_backend", lambda name: _FakeBackend())
    saved = computer_use.save_screenshot(output_dir=tmp_path)
    assert saved["ok"] is True
    assert Path(saved["path"]).is_file()
    assert Path(saved["path"]).stat().st_size > 0
    assert saved["width"] == 1920 and saved["height"] == 1080

    monkeypatch.setattr(computer_use, "save_screenshot", lambda open_after=False: {**saved, "opened": open_after})
    svc = DesktopService(
        memory_path=tmp_path / "m.sqlite",
        pairing_path=tmp_path / "p.sqlite",
        stt_spec="off",
        tts_spec="off",
        use_credentials_vault=False,
    )
    try:
        r = asyncio.run(svc.submit_command("take a screenshot"))
        assert r["task"]["state"] == "COMPLETED"
        assert "Saved screenshot:" in r["reply"]
    finally:
        svc.close()
