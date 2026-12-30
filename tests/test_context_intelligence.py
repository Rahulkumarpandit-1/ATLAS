"""Evaluation & regression suite for Context Intelligence & Intent Resolution."""

from __future__ import annotations

import asyncio

from freefall.desktop.context import ContextEngine, parse_browser_title
from freefall.desktop.intent import resolve_intent
from freefall.desktop.service import DesktopService
from freefall.tools import windows_ops
from freefall.tools.windows_ops import WindowEntry


def _make_engine(windows: list[WindowEntry], fg_hwnd: int) -> ContextEngine:
    return ContextEngine(
        list_windows_fn=lambda: windows,
        foreground_hwnd_fn=lambda: fg_hwnd,
        cache_ttl_s=5.0,
    )


def test_parse_browser_title_extracts_site_and_media_flag():
    yt = parse_browser_title("(2) Star Wars Theme - YouTube - Google Chrome", hwnd=1)
    assert yt is not None
    assert yt.browser == "chrome"
    assert yt.site == "youtube"
    assert yt.is_media_site is True

    gh = parse_browser_title("ATLAS Repo - GitHub - Mozilla Firefox", hwnd=2)
    assert gh is not None
    assert gh.browser == "firefox"
    assert gh.site == "github"
    assert gh.is_media_site is False

    assert parse_browser_title("Notepad", hwnd=3) is None


def test_play_current_video_resumes_existing_instead_of_searching():
    yt_win = WindowEntry(hwnd=10, pid=1, title="Lo-Fi Beats - YouTube - Google Chrome")
    ctx = _make_engine([yt_win], fg_hwnd=10).snapshot()

    for phrase in (
        "Play the current video.",
        "Play this video",
        "Play it",
        "Resume the video",
        "Play the current song which is on crone tap.",
        "resume this song which is on youtube",
        "Play the song in Chrome",
    ):
        r = resolve_intent(phrase, ctx)
        assert r is not None, phrase
        assert r.intent == "media_resume", phrase
        assert r.confidence == "high"
        assert r.target_hwnd == 10

    # Explicit new song MUST NOT be hijacked by media_resume!
    assert resolve_intent("Play Star Wars song", ctx) is None
    assert resolve_intent("Play lofi music on YouTube", ctx) is None


def test_pause_video_and_follow_up_after_switching_apps():
    yt_win = WindowEntry(hwnd=10, pid=1, title="Lo-Fi Beats - YouTube - Google Chrome")
    ide_win = WindowEntry(hwnd=20, pid=2, title="ATLAS - Antigravity IDE")
    eng = _make_engine([yt_win, ide_win], fg_hwnd=10)

    r_pause = resolve_intent("Pause this video.", eng.snapshot())
    assert r_pause is not None and r_pause.intent == "media_pause" and r_pause.target_hwnd == 10
    eng.record_target("media", "Lo-Fi Beats - YouTube", app_name="chrome", hwnd=10, state="paused")

    # User switched to Antigravity IDE, then says "Play it."
    eng_ide = _make_engine([yt_win, ide_win], fg_hwnd=20)
    eng_ide.record_target("media", "Lo-Fi Beats - YouTube", app_name="chrome", hwnd=10, state="paused")
    r_resume = resolve_intent("Play it.", eng_ide.snapshot())
    assert r_resume is not None and r_resume.intent == "media_resume" and r_resume.target_hwnd == 10
    assert r_resume.confidence == "high"


def test_ambiguous_multiple_media_windows_asks_user():
    w1 = WindowEntry(hwnd=10, pid=1, title="Song A - YouTube - Google Chrome")
    w2 = WindowEntry(hwnd=11, pid=2, title="Spotify")
    ide = WindowEntry(hwnd=20, pid=3, title="ATLAS - Antigravity IDE")
    ctx = _make_engine([w1, w2, ide], fg_hwnd=20).snapshot()

    r = resolve_intent("Play that.", ctx)
    assert r is not None
    assert r.intent == "ambiguous_media"
    assert r.confidence == "ambiguous"


def test_browser_actions_require_browser_context_and_approval_for_close():
    chrome = WindowEntry(hwnd=10, pid=1, title="Docs - GitHub - Google Chrome")
    notepad = WindowEntry(hwnd=20, pid=2, title="notes.txt - Notepad")

    b_ctx = _make_engine([chrome, notepad], fg_hwnd=10).snapshot()
    assert resolve_intent("Go back.", b_ctx).params == {"combo": "alt+left"}
    assert resolve_intent("Go forward.", b_ctx).params == {"combo": "alt+right"}
    assert resolve_intent("Refresh this page.", b_ctx).params == {"combo": "ctrl+r"}
    close_tab = resolve_intent("Close this tab.", b_ctx)
    assert close_tab.intent == "browser_close_tab" and close_tab.requires_approval is True
    assert resolve_intent("Scroll down.", b_ctx).params == {"direction": "down", "amount": 6}

    n_ctx = _make_engine([chrome, notepad], fg_hwnd=20).snapshot()
    assert resolve_intent("Go back.", n_ctx).confidence == "unsupported"
    assert resolve_intent("Close this tab.", n_ctx).confidence == "unsupported"
    close_win = resolve_intent("Close this window.", n_ctx)
    assert close_win.intent == "window_close_current" and close_win.requires_approval is True


def test_context_engine_caches_and_invalidates():
    calls = 0

    def list_fn():
        nonlocal calls
        calls += 1
        return [WindowEntry(hwnd=1, pid=1, title="Test")]

    eng = ContextEngine(list_windows_fn=list_fn, foreground_hwnd_fn=lambda: 1, cache_ttl_s=10.0)
    eng.snapshot()
    eng.snapshot()
    assert calls == 1
    eng.invalidate()
    eng.snapshot()
    assert calls == 2


def test_service_executes_play_current_video_without_opening_tab(tmp_path, monkeypatch):
    yt_win = WindowEntry(hwnd=10, pid=1, title="Star Wars Theme - YouTube - Google Chrome")
    eng = _make_engine([yt_win], fg_hwnd=10)
    media_calls = []
    yt_searches = []
    monkeypatch.setattr(windows_ops, "media_control", lambda action, steps=1: media_calls.append(action) or action)
    monkeypatch.setattr(windows_ops, "play_youtube", lambda q, browser="chrome": yt_searches.append(q) or (q, "https://yt"))

    svc = DesktopService(
        memory_path=tmp_path / "memory.sqlite",
        pairing_path=tmp_path / "pairing.sqlite",
        stt_spec="off",
        tts_spec="off",
        use_credentials_vault=False,
        context_engine=eng,
    )
    try:
        res = asyncio.run(svc.submit_command("Play the current video."))
        assert res["task"]["state"] == "COMPLETED"
        assert media_calls == ["play_pause"]
        assert yt_searches == []  # NEVER opened a new tab / search!
        assert svc.last_intent_log["intent"] == "media_resume"
    finally:
        svc.close()


def test_service_gates_close_tab_approval_and_reports_unchanged_screen(tmp_path, monkeypatch):
    chrome = WindowEntry(hwnd=10, pid=1, title="Docs - GitHub - Google Chrome")
    eng = _make_engine([chrome], fg_hwnd=10)
    combos = []
    monkeypatch.setattr("freefall.desktop.computer_use.screen_fingerprint", lambda: b"\x01" * 32)
    monkeypatch.setattr("freefall.desktop.computer_use.verify_screen_changed", lambda before, wait_s=0.2: False)
    monkeypatch.setattr("freefall.desktop.computer_use.press_combo", lambda c: combos.append(c) or {"ok": True})

    svc = DesktopService(
        memory_path=tmp_path / "memory.sqlite",
        pairing_path=tmp_path / "pairing.sqlite",
        stt_spec="off",
        tts_spec="off",
        use_credentials_vault=False,
        context_engine=eng,
    )
    svc.allow_desktop_control = True
    try:
        async def deny_flow():
            t = asyncio.create_task(svc.submit_command("Close this tab."))
            await asyncio.sleep(0.05)
            assert svc._pending_approval is not None
            svc.resolve_approval(False)
            return await t

        r_deny = asyncio.run(deny_flow())
        assert "Cancelled" in r_deny["reply"]
        assert combos == []

        r_ref = asyncio.run(svc.submit_command("Refresh this page."))
        assert combos == ["ctrl+r"]
        assert "unchanged" in r_ref["reply"]
    finally:
        svc.close()


def test_cancel_command_and_orphaned_approval_auto_cleanup(tmp_path):
    from freefall.tasks.state import TaskState

    svc = DesktopService(
        memory_path=tmp_path / "memory.sqlite",
        pairing_path=tmp_path / "pairing.sqlite",
        stt_spec="off",
        tts_spec="off",
        use_credentials_vault=False,
    )
    try:
        # 1. Explicit "cancel" clears a live WAITING_FOR_APPROVAL task instead of raising.
        t1 = svc._new_task("close tab")
        t1.transition(TaskState.PLANNING)
        t1.transition(TaskState.WAITING_FOR_APPROVAL)
        svc._pending_approval = object()  # simulate live approval without awaiting
        res = asyncio.run(svc.submit_command("cancel task"))
        assert t1.state == TaskState.CANCELLED
        assert "Cancelled" in res["reply"]
    finally:
        svc._pending_approval = None
        svc.close()

    # 2. Orphaned WAITING_FOR_APPROVAL (no pending object) auto-clears on next command.
    svc2 = DesktopService(
        memory_path=tmp_path / "memory2.sqlite",
        pairing_path=tmp_path / "pairing2.sqlite",
        stt_spec="off",
        tts_spec="off",
        use_credentials_vault=False,
    )
    try:
        t2 = svc2._new_task("stuck task")
        t2.transition(TaskState.PLANNING)
        t2.transition(TaskState.WAITING_FOR_APPROVAL)
        r2 = asyncio.run(svc2.submit_command("hi"))
        assert t2.state == TaskState.CANCELLED
        assert r2["task"]["state"] == "COMPLETED"
    finally:
        svc2.close()


def test_play_next_song_uses_media_key_not_youtube_search(tmp_path, monkeypatch):
    media_calls = []
    yt_calls = []
    monkeypatch.setattr(windows_ops, "media_control", lambda action, steps=1: media_calls.append(action) or action)
    monkeypatch.setattr(windows_ops, "play_youtube", lambda q, browser="chrome": yt_calls.append(q) or (q, "https://yt"))

    svc = DesktopService(
        memory_path=tmp_path / "memory.sqlite",
        pairing_path=tmp_path / "pairing.sqlite",
        stt_spec="off",
        tts_spec="off",
        use_credentials_vault=False,
    )
    try:
        res = asyncio.run(svc.submit_command("Play the next song."))
        assert res["task"]["state"] == "COMPLETED"
        assert media_calls == ["next"]
        assert yt_calls == []
    finally:
        svc.close()


def test_clean_window_query_and_current_tab_in_place_search(tmp_path, monkeypatch):
    assert windows_ops.clean_window_query("back to Chrome window") == "Chrome"
    assert windows_ops.clean_window_query("the antigravity screen") == "antigravity"
    assert windows_ops.clean_window_query("back to chrome") == "chrome"

    yt_win = WindowEntry(hwnd=10, pid=1, title="Akhiyaan - YouTube - Google Chrome")
    eng = _make_engine([yt_win], fg_hwnd=10)
    navigated = []
    monkeypatch.setattr(
        "freefall.desktop.computer_use.navigate_current_tab",
        lambda url: navigated.append(url) or {"ok": True, "navigated_url": url, "current_tab": True, "screen_changed": True},
    )

    svc = DesktopService(
        memory_path=tmp_path / "memory.sqlite",
        pairing_path=tmp_path / "pairing.sqlite",
        stt_spec="off",
        tts_spec="off",
        use_credentials_vault=False,
        context_engine=eng,
    )
    svc.allow_desktop_control = True
    try:
        res = asyncio.run(svc.submit_command("Now search the song on this current tab, Akhiyaan Gulaab."))
        assert res["task"]["state"] == "COMPLETED"
        assert navigated == ["https://www.youtube.com/results?search_query=Akhiyaan+Gulaab"]
        assert "current tab" in res["reply"].lower()
    finally:
        svc.close()


def test_say_atlas_while_thinking_interrupts_active_task(tmp_path, monkeypatch):
    from freefall.tasks.state import TaskState

    events = []
    svc = DesktopService(
        memory_path=tmp_path / "memory.sqlite",
        pairing_path=tmp_path / "pairing.sqlite",
        stt_spec="fake:ATLAS",
        tts_spec="off",
        use_credentials_vault=False,
    )
    svc.set_overlay_listener(lambda s, t, force=False: events.append((s, t, force)))

    async def fake_transcribe(pcm, rate, prompt=None, **kwargs):
        return "ATLAS", "fake:ATLAS", 10.0

    monkeypatch.setattr(svc, "_transcribe_with_fallback", fake_transcribe)
    try:
        t = svc._new_task("slow thinking task")
        t.transition(TaskState.PLANNING)
        asyncio.run(svc._handle_voice_approval(b"\x00\x10" * 16000, 16000))
        assert t.state == TaskState.CANCELLED
        assert any(s == "listening" and force is True for s, _t, force in events)
    finally:
        svc.close()


def test_direct_screen_action_skips_groq_and_verifies_discord_mic(tmp_path, monkeypatch):
    from freefall.desktop import computer_use, uia_fast
    from freefall.desktop.service import _DIRECT_SCREEN_ACTION_RE

    # Multi-step dialogs stay on AgentCore (NOT hijacked by single-click fast path).
    assert _DIRECT_SCREEN_ACTION_RE.match("share the entire screen") is None
    assert _DIRECT_SCREEN_ACTION_RE.match("turn off the discord current channel joined mic") is not None

    discord_win = WindowEntry(hwnd=77, pid=1, title="Admin board | CollectiveX - Discord")
    chrome_win = WindowEntry(hwnd=10, pid=2, title="YouTube - Google Chrome")
    eng = _make_engine([discord_win, chrome_win], fg_hwnd=10)

    switched = []
    clicks = []
    states = iter(
        [
            {"ok": True, "found": True, "label": "Mute", "control": "Button", "toggle": "Off", "selected": None},
            {"ok": True, "found": True, "label": "Unmute", "control": "Button", "toggle": "On", "selected": None},
        ]
    )
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-gem")
    monkeypatch.setattr(windows_ops, "switch_window", lambda title="", hwnd=0: (switched.append(hwnd) or discord_win))
    monkeypatch.setattr(
        uia_fast,
        "dump_ui_elements",
        lambda hwnd=0, max_elements=75, timeout_s=4.5: {
            "ok": True,
            "window_title": discord_win.title,
            "elements": [{"id": 35, "control": "Button", "label": "Mute", "x": 280.0, "y": 1033.0, "toggle": "Off", "selected": None}],
        },
    )

    async def fake_act(goal, api_key, *, elements_text="", model="", pregrabbed=None):
        assert "discord" in goal.casefold()
        assert '[35] Button "Mute"' in elements_text
        return {
            "ok": True,
            "found": True,
            "element_id": 35,
            "action": "click",
            "x": 10.0,
            "y": 10.0,
            "label": "Mute",
            "confidence": 0.98,
            "risky": False,
            "vision_ms": 420.0,
        }

    monkeypatch.setattr(computer_use, "act_on_screen_gemini", fake_act)
    monkeypatch.setattr(uia_fast, "element_state_at", lambda x, y, timeout_s=2.0: next(states))
    monkeypatch.setattr(computer_use, "capture_region_gray", lambda x, y, radius=90: object())
    monkeypatch.setattr(computer_use, "click_at", lambda x, y, **kw: (clicks.append((x, y)) or {"ok": True}))
    monkeypatch.setattr(computer_use, "verify_region_changed", lambda before, x, y, **kw: (True, 15.0))

    svc = DesktopService(
        memory_path=tmp_path / "memory.sqlite",
        pairing_path=tmp_path / "pairing.sqlite",
        stt_spec="off",
        tts_spec="off",
        use_credentials_vault=False,
        context_engine=eng,
    )
    svc.allow_desktop_control = True
    # Fail if Groq text planner were called!
    svc.agent._groq_chat_fn = lambda *a, **kw: (_ for _ in ()).throw(AssertionError("Groq should be skipped!"))
    try:
        res = asyncio.run(svc.submit_command("turn off the discord current channel joined mic"))
        assert res["task"]["state"] == "COMPLETED"
        assert switched == [77]
        assert clicks == [(280.0, 1033.0)]
        assert "Mute" in res["reply"] and "Unmute" in res["reply"]
    finally:
        svc.close()

    # With Control OFF, emits control_off pill without invoking Vision.
    svc2 = DesktopService(
        memory_path=tmp_path / "memory2.sqlite",
        pairing_path=tmp_path / "pairing2.sqlite",
        stt_spec="off",
        tts_spec="off",
        use_credentials_vault=False,
        context_engine=eng,
    )
    events = []
    svc2.set_overlay_listener(lambda s, t, force=False: events.append(s))
    try:
        res2 = asyncio.run(svc2.submit_command("turn off the discord current channel joined mic"))
        assert "Desktop Control" in res2["reply"]
        assert "control_off" in events
    finally:
        svc2.close()
