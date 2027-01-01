"""Tests for universal media-player timeline seek & playback controls (VLC, YouTube, mpv, MPC, generic)."""

from __future__ import annotations

import asyncio

from freefall.desktop import computer_use
from freefall.desktop.context import ContextEngine
from freefall.desktop.intent import resolve_intent
from freefall.desktop.media_control import (
    detect_player_profile,
    format_hhmmss,
    parse_duration_seconds,
    parse_media_command,
    plan_relative_seek_steps,
)
from freefall.desktop.service import DesktopService
from freefall.tools.windows_ops import WindowEntry


def test_parse_duration_and_media_commands():
    assert parse_duration_seconds("8min") == 480
    assert parse_duration_seconds("5 minutes") == 300
    assert parse_duration_seconds("1 hour 20 min 30 sec") == 4830
    assert parse_duration_seconds("1:20:00") == 4800
    assert parse_duration_seconds("2:30") == 150
    assert parse_duration_seconds("half a minute") == 30
    assert parse_duration_seconds("back") is None
    assert parse_duration_seconds("youtube") is None

    c_abs = parse_media_command("skip the video to 8min on timeline")
    assert c_abs is not None and c_abs.action == "seek_absolute" and c_abs.seconds == 480

    c_fwd = parse_media_command("skip 5min after from current")
    assert c_fwd is not None and c_fwd.action == "seek_relative" and c_fwd.seconds == 300

    c_back = parse_media_command("skip 2 min before")
    assert c_back is not None and c_back.action == "seek_relative" and c_back.seconds == -120

    c_rew = parse_media_command("rewind 30 seconds")
    assert c_rew is not None and c_rew.action == "seek_relative" and c_rew.seconds == -30

    assert parse_media_command("speed up").action == "speed_up"
    assert parse_media_command("slow down").action == "speed_down"
    assert parse_media_command("fullscreen").action == "fullscreen"
    assert parse_media_command("toggle subtitles").action == "subtitle"
    # Browser nav & site nav must NEVER be hijacked.
    assert parse_media_command("go back") is None
    assert parse_media_command("go to youtube") is None


def test_player_profiles_and_greedy_seek_decomposition():
    vlc = detect_player_profile(exe_name="vlc.exe", title="Movie.mkv - VLC media player")
    assert vlc.name == "vlc" and vlc.goto_combo == "ctrl+t"
    steps_5m, ach_5m = plan_relative_seek_steps(vlc, 300)
    assert steps_5m == ["ctrl+alt+right"] and ach_5m == 300
    steps_5m30, ach_5m30 = plan_relative_seek_steps(vlc, 330)
    assert steps_5m30 == ["ctrl+alt+right", "alt+right", "alt+right", "alt+right"] and ach_5m30 == 330
    steps_back, ach_back = plan_relative_seek_steps(vlc, -70)
    assert steps_back == ["ctrl+left", "alt+left"] and ach_back == -70

    yt = detect_player_profile(site="youtube", title="Cool Video - YouTube")
    assert yt.name == "youtube"
    yt_steps, yt_ach = plan_relative_seek_steps(yt, 25)
    assert yt_steps == ["l", "l", "right"] and yt_ach == 25

    mpv = detect_player_profile(exe_name="mpv.exe", title="lecture.mp4 - mpv")
    assert mpv.name == "mpv"
    mpc = detect_player_profile(exe_name="mpc-hc64.exe", title="clip.mp4")
    assert mpc.name == "mpc" and mpc.goto_combo == "ctrl+g"
    gen = detect_player_profile(exe_name="unknownplayer.exe", title="Video")
    assert gen.name == "generic"
    assert format_hhmmss(480) == "00:08:00"


def test_vlc_absolute_and_relative_seek_execute_via_service(tmp_path, monkeypatch):
    vlc_win = WindowEntry(hwnd=42, pid=100, title="Lecture.mp4 - VLC media player", exe_name="vlc.exe")
    chrome_win = WindowEntry(hwnd=99, pid=200, title="Google - Google Chrome", exe_name="chrome.exe")
    eng = ContextEngine(list_windows_fn=lambda: [chrome_win, vlc_win], foreground_hwnd_fn=lambda: 99)

    svc = DesktopService(
        memory_path=tmp_path / "memory.sqlite",
        pairing_path=tmp_path / "pairing.sqlite",
        stt_spec="fake:test",
        tts_spec="fake:test",
        use_credentials_vault=False,
        context_engine=eng,
    )
    svc.allow_desktop_control = True

    actions: list[tuple] = []
    monkeypatch.setattr("freefall.desktop.service.windows_ops.switch_window", lambda **kw: actions.append(("focus", kw.get("hwnd"))))
    monkeypatch.setattr(computer_use, "press_combo", lambda combo: actions.append(("combo", combo)))
    monkeypatch.setattr(computer_use, "type_text", lambda text, press_enter=False: actions.append(("type", text, press_enter)))

    try:
        # Even though Chrome is focused, single open VLC window is targeted automatically!
        r_abs = asyncio.run(svc.submit_command("skip the video to 8min on timeline"))
        assert r_abs["task"]["state"] == "COMPLETED"
        assert "00:08:00" in r_abs["reply"] and "VLC" in r_abs["reply"]
        assert ("focus", 42) in actions
        assert ("combo", "ctrl+t") in actions
        assert ("type", "00:08:00", True) in actions

        actions.clear()
        r_rel = asyncio.run(svc.submit_command("skip 5min after from current"))
        assert r_rel["task"]["state"] == "COMPLETED"
        assert "5m" in r_rel["reply"] and "VLC" in r_rel["reply"]
        assert ("combo", "ctrl+alt+right") in actions

        # Follow-up backward skip stays on VLC via recent_target!
        actions.clear()
        r_back = asyncio.run(svc.submit_command("skip 1 min before"))
        assert r_back["task"]["state"] == "COMPLETED"
        assert ("combo", "ctrl+left") in actions

        # Browser back still resolves to browser_back (NOT hijacked).
        ctx_chrome = eng.snapshot(force=True)
        res_nav = resolve_intent("go back", ctx_chrome)
        assert res_nav is not None and res_nav.intent == "browser_back"
    finally:
        svc.close()


def test_browser_cdp_exact_seek_and_control_gate(tmp_path, monkeypatch):
    yt_win = WindowEntry(hwnd=77, pid=300, title="Indila - YouTube - Google Chrome", exe_name="chrome.exe")
    eng = ContextEngine(list_windows_fn=lambda: [yt_win], foreground_hwnd_fn=lambda: 77)
    svc = DesktopService(
        memory_path=tmp_path / "memory.sqlite",
        pairing_path=tmp_path / "pairing.sqlite",
        stt_spec="fake:test",
        tts_spec="fake:test",
        use_credentials_vault=False,
        context_engine=eng,
    )
    # Control OFF -> CDP exact DOM seek still works!
    svc.allow_desktop_control = False
    from freefall.desktop import cdp

    fake_tab = cdp.CDPTab(tab_id="1", title="Indila - YouTube", url="https://www.youtube.com/watch?v=abc", ws_url="ws://127.0.0.1:9222/1")
    monkeypatch.setattr(cdp, "list_tabs", lambda **kw: [fake_tab])

    async def _fake_seek(_ws, *, absolute_s=None, delta_s=None):
        return {"ok": True, "found": True, "before": 60.0, "after": 480.0 if absolute_s else 120.0, "duration": 600.0, "title": "Indila - YouTube"}

    monkeypatch.setattr(cdp, "seek_media", _fake_seek)
    try:
        r = asyncio.run(svc.submit_command("skip the video to 8 min"))
        assert r["task"]["state"] == "COMPLETED"
        assert "00:08:00 / 00:10:00" in r["reply"]
        assert "browser DOM" in r["reply"]
    finally:
        svc.close()
