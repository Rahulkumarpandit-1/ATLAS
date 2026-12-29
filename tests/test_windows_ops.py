"""Tests for deterministic low-cost Windows tool helpers."""

from __future__ import annotations

import sys

import pytest

from freefall.tools import (
    InstalledApp,
    create_directory,
    list_directory,
    list_windows,
    open_app,
    open_url,
    read_text_file,
    resolve_site_url,
    switch_window,
)


def test_directory_and_file_helpers(tmp_path):
    sub = create_directory(tmp_path / "organized" / "docs")
    assert sub.is_dir()

    f = sub / "note.txt"
    f.write_text("hello world 1234567890", encoding="utf-8")

    entries = list_directory(tmp_path / "organized")
    assert entries == [{"name": "docs", "kind": "dir", "size": 0}]

    res = read_text_file(f, max_bytes=11)
    assert res.content == "hello world"
    assert res.truncated is True
    assert res.bytes_read == 11
    assert res.untrusted_data is True


def test_missing_and_empty_paths_fail_cleanly(tmp_path):
    with pytest.raises(ValueError):
        create_directory("")
    with pytest.raises(FileNotFoundError):
        list_directory(tmp_path / "nope")
    with pytest.raises(FileNotFoundError):
        read_text_file(tmp_path / "missing.txt")


def test_switch_window_rejects_empty_and_missing():
    with pytest.raises(ValueError):
        switch_window("   ")
    with pytest.raises(LookupError):
        switch_window("__definitely_no_such_window_9f8e7d6c__")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows EnumWindows only")
def test_list_windows_returns_entries():
    wins = list_windows()
    assert isinstance(wins, list)
    for w in wins[:5]:
        assert w.hwnd > 0
        assert w.pid > 0
        assert w.title


def test_open_app_validation_and_ambiguity(monkeypatch):
    catalog = [
        InstalledApp("WhatsApp", "5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App"),
        InstalledApp("Visual Studio Code", "Microsoft.VisualStudioCode"),
        InstalledApp("Visual Studio Installer", "Microsoft.VisualStudio.Installer"),
    ]
    with pytest.raises(ValueError):
        open_app("   ", apps=catalog)
    with pytest.raises(LookupError):
        open_app("NoSuchApp123", apps=catalog)
    with pytest.raises(ValueError, match="ambiguous"):
        open_app("Visual Studio", apps=catalog)

    launched = []
    monkeypatch.setattr("freefall.tools.windows_ops.subprocess.Popen", lambda args: launched.append(args))
    app = open_app("whatsapp", apps=catalog)
    assert app.name == "WhatsApp"
    assert launched == [["explorer.exe", "shell:AppsFolder\\5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App"]]

    # Speech hyphen/space normalization ("anti-gravity" -> "Antigravity", "vs code" -> "Visual Studio Code").
    ag_catalog = [
        InstalledApp("Antigravity", "electron.app.Antigravity"),
        InstalledApp("Antigravity IDE", "Google.AntigravityIDE"),
        InstalledApp("Visual Studio Code", "Microsoft.VisualStudioCode"),
    ]
    assert open_app("anti-gravity", apps=ag_catalog).name == "Antigravity"
    assert open_app("vs code", apps=ag_catalog).name == "Visual Studio Code"


def test_site_resolution_and_safe_url_guard():
    assert resolve_site_url("youtube") == "https://www.youtube.com"
    assert resolve_site_url("YouTube.") == "https://www.youtube.com"
    assert resolve_site_url("github.com/trending") == "https://github.com/trending"
    assert resolve_site_url("https://example.com") == "https://example.com"
    assert resolve_site_url("javascript:alert(1)") is None
    assert resolve_site_url("some random phrase") is None
    with pytest.raises(ValueError, match="unsafe"):
        open_url("javascript:alert(1)")


def test_chrome_default_and_search_youtube(monkeypatch):
    from freefall.tools import windows_ops

    launched = []
    monkeypatch.setattr(windows_ops, "_find_chrome_exe", lambda: r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe")
    monkeypatch.setattr(windows_ops.subprocess, "Popen", lambda args: launched.append(args))

    url = windows_ops.search_youtube("lofi hip hop")
    assert url == "https://www.youtube.com/results?search_query=lofi+hip+hop"
    assert launched[-1] == [
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        "https://www.youtube.com/results?search_query=lofi+hip+hop",
    ]

    windows_ops.open_url("https://github.com")
    assert launched[-1] == [
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        "https://github.com",
    ]

    assert windows_ops.clean_youtube_query("youtube.com in and play Star Wars song") == "Star Wars song"
    assert windows_ops.clean_youtube_query("open youtube and play lofi beats on chrome") == "lofi beats"
    assert windows_ops.clean_youtube_query("search for Python tutorial on youtube") == "Python tutorial"

    # STT vocabulary prompt is sent deterministically at temperature 0.
    from freefall.audio.stt import OpenAITranscription

    stt = OpenAITranscription("whisper-large-v3-turbo", "k", "https://api.groq.com/openai/v1", "groq", "en", prompt="YouTube, Chrome")
    assert stt.form() == {
        "model": "whisper-large-v3-turbo",
        "response_format": "json",
        "language": "en",
        "prompt": "YouTube, Chrome",
        "temperature": "0",
    }


def test_media_control_validation(monkeypatch):
    from freefall.tools import windows_ops

    with pytest.raises(ValueError, match="unsupported media action"):
        windows_ops.media_control("format_disk")

    monkeypatch.setattr(windows_ops.sys, "platform", "linux")
    assert windows_ops.media_control("play_pause") == "play_pause"
    assert windows_ops.media_control("mute") == "mute"
    assert windows_ops.media_control("volume_up", steps=3) == "volume_up"


def test_switch_other_window_skips_foreground(monkeypatch):
    from freefall.tools import windows_ops

    w1 = windows_ops.WindowEntry(hwnd=101, pid=1, title="MUSE - Antigravity IDE")
    w2 = windows_ops.WindowEntry(hwnd=202, pid=1, title="ATLAS - Antigravity IDE")
    focused = []
    monkeypatch.setattr(windows_ops, "list_windows", lambda: [w1, w2])
    monkeypatch.setattr(windows_ops, "_focus_hwnd", lambda hwnd: focused.append(hwnd))
    monkeypatch.setattr(windows_ops.sys, "platform", "linux")

    target = windows_ops.switch_other_window("antigravity")
    assert target.hwnd in (101, 202)
    assert focused == [target.hwnd]
