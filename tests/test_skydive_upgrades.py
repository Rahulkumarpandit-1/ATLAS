"""Tests for Skydive-style upgrades: web research parser, UIA lookup, and screen verification."""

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
        monkeypatch.setattr(computer_use, "ground_target_gemini", fake_vision)
        monkeypatch.setattr(computer_use, "screen_fingerprint", lambda: b"\x01" * 32)
        monkeypatch.setattr(computer_use, "click_at", lambda x, y, **kw: {"ok": True, "clicked": {"x": x, "y": y}})
        monkeypatch.setattr(computer_use, "verify_screen_changed", lambda before, wait_s=0.25: True)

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
