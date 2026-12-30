"""Tests for Google News RSS, Chrome CDP guards, SystemTray, and authenticated LAN bridge."""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from freefall.desktop import cdp, tray
from freefall.desktop.service import DesktopService
from freefall.server.lan_bridge import create_lan_bridge_app
from freefall.tools import web_research


def test_parse_rss_items_strips_html_and_ignores_bad_urls():
    xml = """<?xml version="1.0"?>
    <rss><channel>
      <item>
        <title>&lt;b&gt;India News&lt;/b&gt; Today</title>
        <link>https://news.example.com/1</link>
        <description>&lt;a href="x"&gt;Top story&lt;/a&gt; update.</description>
        <pubDate>Mon, 28 Dec 2026 10:00:00 GMT</pubDate>
      </item>
      <item>
        <title>Bad Scheme</title>
        <link>javascript:alert(1)</link>
        <description>ignored</description>
      </item>
    </channel></rss>"""
    items = web_research.parse_rss_items(xml, max_results=5)
    assert len(items) == 1
    assert items[0]["title"] == "India News Today"
    assert items[0]["url"] == "https://news.example.com/1"
    assert items[0]["snippet"] == "Top story update."


def test_cdp_loopback_guard_and_media_tab_filter():
    assert cdp._is_loopback_ws("ws://127.0.0.1:9222/devtools/page/1") is True
    assert cdp._is_loopback_ws("ws://localhost:9222/devtools/page/1") is True
    assert cdp._is_loopback_ws("ws://192.168.1.50:9222/devtools/page/1") is False
    assert cdp._is_loopback_ws("wss://evil.example.com/ws") is False

    with pytest.raises(ValueError, match="non-loopback"):
        import asyncio

        asyncio.run(cdp.eval_js("ws://evil.example.com:9222/x", "1+1"))

    t_yt = cdp.CDPTab("1", "Song - YouTube", "https://www.youtube.com/watch?v=abc", "ws://127.0.0.1:9222/devtools/page/1")
    t_gh = cdp.CDPTab("2", "GitHub", "https://github.com", "ws://127.0.0.1:9222/devtools/page/2")
    assert cdp.find_media_tabs([t_yt, t_gh]) == [t_yt]


def test_lan_bridge_full_pairing_auth_command_and_revoke(tmp_path):
    svc = DesktopService(
        memory_path=tmp_path / "memory.sqlite",
        pairing_path=tmp_path / "pairing.sqlite",
        stt_spec="off",
        tts_spec="off",
        use_credentials_vault=False,
    )
    app = create_lan_bridge_app(svc, svc.pairing)
    client = TestClient(app)
    try:
        assert client.get("/lan/ping").json()["pairing_required"] is True
        assert client.get("/lan/status").status_code == 401
        assert client.post("/lan/command", json={"text": "hi"}).status_code == 401

        code, _exp = svc.pairing.create_pairing_code()
        pair_resp = client.post("/lan/pair", json={"code": code, "device_name": "Pixel Test", "platform": "android"})
        assert pair_resp.status_code == 202
        req_id = pair_resp.json()["request"]["request_id"]

        device, token = svc.pairing.approve_request(req_id)
        headers = {"Authorization": f"Bearer {token}", "X-Atlas-Device-Id": device.device_id}

        st = client.get("/lan/status", headers=headers)
        assert st.status_code == 200
        body = st.json()
        assert body["device_id"] == device.device_id
        assert "keys" not in body

        cmd = client.post("/lan/command", headers=headers, json={"text": "hi"})
        assert cmd.status_code == 200
        assert "ready" in cmd.json()["reply"].lower()

        canc = client.post("/lan/cancel", headers=headers)
        assert canc.status_code == 200

        # Instant revocation blocks further calls.
        assert svc.pairing.revoke_device(device.device_id) is True
        assert client.get("/lan/status", headers=headers).status_code == 401
    finally:
        svc.close()


def test_system_tray_construction():
    t = tray.SystemTray(
        on_open=lambda: None,
        on_toggle_voice=lambda: None,
        on_toggle_control=lambda: None,
        on_exit=lambda: None,
    )
    assert t._tooltip.startswith("ATLAS")


def test_full_view_route_auth_and_voice_phrases(tmp_path):
    from freefall.desktop.app import create_app
    from freefall.desktop.service import _OPEN_FULL_REPLY_RE

    for phrase in (
        "open in full view",
        "show in full view",
        "open full view",
        "show full reply",
        "open full reply",
        "expand this",
        "show details",
    ):
        assert _OPEN_FULL_REPLY_RE.match(phrase), phrase
    assert _OPEN_FULL_REPLY_RE.match("open chrome") is None

    svc = DesktopService(
        memory_path=tmp_path / "memory.sqlite",
        pairing_path=tmp_path / "pairing.sqlite",
        stt_spec="off",
        tts_spec="off",
        use_credentials_vault=False,
    )
    app = create_app(svc, api_token="fv-tok")
    client = TestClient(app, base_url="http://127.0.0.1:8788")
    try:
        assert client.get("/api/latest_view").status_code == 401
        page = client.get("/view")
        assert page.status_code == 200
        assert 'window.__ATLAS_TOKEN__ = "fv-tok";' in page.text
        assert client.get("/static/view.css").status_code == 200
        assert client.get("/static/view.js").status_code == 200

        data = client.get("/api/latest_view", headers={"X-Atlas-Token": "fv-tok"}).json()
        assert "reply" in data and "research" in data and "image_url" in data
    finally:
        svc.close()


def test_cdp_navigation_rejects_unsafe_urls_and_powers_back_refresh(tmp_path, monkeypatch):
    import asyncio
    import pytest

    from freefall.desktop import cdp
    from freefall.desktop.context import ContextEngine
    from freefall.tools.windows_ops import WindowEntry

    with pytest.raises(ValueError, match="unsafe URL scheme"):
        asyncio.run(cdp.navigate_tab("ws://127.0.0.1:9222/devtools/page/1", "javascript:alert(1)"))
    with pytest.raises(ValueError, match="unsafe URL scheme"):
        asyncio.run(cdp.navigate_tab("ws://127.0.0.1:9222/devtools/page/1", "file:///C:/Windows/win.ini"))

    fake_tab = cdp.CDPTab(tab_id="t1", title="YouTube", url="https://www.youtube.com/watch?v=1", ws_url="ws://127.0.0.1:9222/devtools/page/1")
    monkeypatch.setattr(cdp, "list_tabs", lambda port=9222, timeout_s=0.8: [fake_tab])
    calls = []

    async def fake_hist(ws_url, *, delta):
        calls.append(("hist", delta))
        return {"ok": True, "delta": delta}

    async def fake_reload(ws_url):
        calls.append(("reload", ws_url))
        return {"ok": True}

    async def fake_nav(ws_url, url):
        calls.append(("nav", url))
        return {"ok": True, "url": url}

    monkeypatch.setattr(cdp, "go_history", fake_hist)
    monkeypatch.setattr(cdp, "reload_tab", fake_reload)
    monkeypatch.setattr(cdp, "navigate_tab", fake_nav)

    chrome_win = WindowEntry(hwnd=10, pid=1, title="YouTube - Google Chrome")
    eng = ContextEngine(list_windows_fn=lambda: [chrome_win], foreground_hwnd_fn=lambda: 10)
    svc = DesktopService(
        memory_path=tmp_path / "memory.sqlite",
        pairing_path=tmp_path / "pairing.sqlite",
        stt_spec="off",
        tts_spec="off",
        use_credentials_vault=False,
        context_engine=eng,
    )
    # Works via verified Chrome CDP even while Desktop Control is OFF!
    assert svc.allow_desktop_control is False
    try:
        r_back = asyncio.run(svc.submit_command("go back"))
        r_ref = asyncio.run(svc.submit_command("refresh this page"))
        r_srch = asyncio.run(svc.submit_command("Now search the song on this current tab, Kesariya."))
        assert "verified via browser DOM" in r_back["reply"]
        assert "verified via browser DOM" in r_ref["reply"]
        assert "verified via browser DOM" in r_srch["reply"]
        assert calls[0] == ("hist", -1)
        assert calls[1][0] == "reload"
        assert calls[2] == ("nav", "https://www.youtube.com/results?search_query=Kesariya")
    finally:
        svc.close()
