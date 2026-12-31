"""Tests for SystemWatchdog alerts, remote phone Approve/Deny, and verified ui_hint learning."""

from __future__ import annotations

import asyncio

from starlette.testclient import TestClient

from freefall.config import Config
from freefall.desktop import DesktopService, computer_use, create_app, uia_fast
from freefall.desktop.agent import AgentCore
from freefall.desktop.context import ContextEngine
from freefall.desktop.watchdog import SystemWatchdog
from freefall.memory import MemoryStore
from freefall.server.lan_bridge import create_lan_bridge_app, ensure_lan_tls_cert
from freefall.tasks.state import TaskExecution, TaskState
from freefall.tools.windows_ops import WindowEntry


def test_watchdog_flags_disk_approval_and_rate_limits():
    wd = SystemWatchdog()
    res = wd.check_health(
        pending_approval={"task_id": 7, "summary": "Close Chrome tab"},
        active_cooldowns={"stt:a": 60, "stt:b": 60, "stt:c": 60},
        last_error="gsk_AbCdEfGhIjKlMnOpQrStUvWxYz012345 leaked",
        drives=(),  # keep deterministic across machines
    )
    kinds = {a["kind"] for a in res["alerts"]}
    assert "approval_7" in kinds
    assert "rate_limit_stt" in kinds
    assert "last_error" in kinds
    # Secrets MUST be scrubbed out of alerts.
    for a in res["alerts"]:
        assert "gsk_" not in a["detail"]
    first_id = res["alerts"][0]["id"]
    assert wd.acknowledge(first_id) is True
    assert all(a["id"] != first_id for a in wd.list_alerts(only_open=True))


def test_desktop_alerts_and_lan_alerts_remote_approval(tmp_path):
    svc = DesktopService(
        memory_path=tmp_path / "memory.sqlite",
        pairing_path=tmp_path / "pairing.sqlite",
        stt_spec="off",
        tts_spec="off",
        use_credentials_vault=False,
    )
    # 1. Desktop /api/alerts auth check.
    app = create_app(svc, api_token="wd-tok")
    dc = TestClient(app, base_url="http://127.0.0.1:8788")
    assert dc.get("/api/alerts").status_code == 401
    r = dc.get("/api/alerts", headers={"X-Atlas-Token": "wd-tok"})
    assert r.status_code == 200
    assert "disks" in r.json() and "alerts" in r.json()

    # 2. LAN companion /lan/alerts & /lan/approval auth + approve flow.
    code, _exp = svc.pairing.create_pairing_code()
    req = svc.pairing.request_pairing(code=code, device_name="Pixel", platform="android")
    dev, token = svc.pairing.approve_request(req.request_id)
    lan_app = create_lan_bridge_app(svc, svc.pairing)
    lc = TestClient(lan_app)
    headers = {"X-Atlas-Device-Id": dev.device_id, "Authorization": f"Bearer {token}"}

    try:
        assert lc.get("/lan/alerts").status_code == 401
        assert lc.post("/lan/approval", json={"approved": True}).status_code == 401
        ar = lc.get("/lan/alerts", headers=headers)
        assert ar.status_code == 200
        assert "alerts" in ar.json() and "disks" in ar.json()

        # No pending approval -> 404.
        assert lc.post("/lan/approval", json={"approved": True}, headers=headers).status_code == 404

        # Simulate active pending approval -> phone approves remotely!
        class _Pending:
            def __init__(self):
                self.task_id = 42
                self.tool_name = "close_app"
                self.summary = "Close Notepad"
                self.approved = False
                self.event = asyncio.Event()

        p = _Pending()
        svc._pending_approval = p
        ok_resp = lc.post("/lan/approval", json={"approved": True}, headers=headers)
        assert ok_resp.status_code == 200
        assert ok_resp.json()["resolved"]["approved"] is True
        assert p.approved is True
        assert ok_resp.json()["by_device"] == "Pixel"
    finally:
        svc._pending_approval = None
        svc.close()


def test_verified_click_auto_learns_scoped_ui_hint_and_records_failures(monkeypatch):
    mem = MemoryStore(":memory:")
    try:
        discord_win = WindowEntry(hwnd=1, pid=1, title="Discord", exe_name="discord.exe")
        eng = ContextEngine(list_windows_fn=lambda: [discord_win], foreground_hwnd_fn=lambda: 1)
        states = iter(
            [
                {"ok": True, "found": True, "label": "Mute", "toggle": "Off", "selected": None},
                {"ok": True, "found": True, "label": "Unmute", "toggle": "On", "selected": None},
            ]
        )
        monkeypatch.setattr(uia_fast, "element_state_at", lambda x, y, timeout_s=2.0: next(states))
        monkeypatch.setattr(computer_use, "capture_region_gray", lambda x, y, radius=90: object())
        monkeypatch.setattr(computer_use, "click_at", lambda x, y, **kw: {"ok": True})
        monkeypatch.setattr(computer_use, "verify_region_changed", lambda before, x, y, **kw: (True, 18.0))

        agent = AgentCore(mem, Config(), allow_desktop_control=True, context_engine=eng)
        t = TaskExecution(task_id=1, description="mute discord")
        t.transition(TaskState.PLANNING)
        t.transition(TaskState.EXECUTING)

        res = asyncio.run(
            agent._click_and_verify(t, "act_on_screen", {"label": "Mute", "x": 280.0, "y": 1033.0, "source": "vision+uia"})
        )
        assert res["uia_state_changed"] is True
        hints = mem.list_ui_hints("discord.exe")
        assert len(hints) == 1
        assert "Mute" in hints[0]["hint_key"]
        assert mem.list_ui_hints("chrome.exe") == []

        agent.record_failure("act_on_screen", "Failed with gsk_AbCdEfGhIjKlMnOpQrStUvWxYz012345", app_exe="discord.exe")
        assert len(agent.recent_failures) == 1
        assert "gsk_" not in agent.recent_failures[0]["error"]
    finally:
        mem.close()


def test_ensure_lan_tls_cert_creates_and_reuses_pinned_fingerprint(tmp_path):
    cert_path, key_path, fp1 = ensure_lan_tls_cert(tmp_path / "tls", host_ip="192.168.1.50")
    assert cert_path.is_file() and key_path.is_file()
    assert len(fp1) == 64 and all(c in "0123456789abcdef" for c in fp1)
    # Second call reuses the same cert & exact SHA-256 fingerprint for Android pinning.
    cert_path2, key_path2, fp2 = ensure_lan_tls_cert(tmp_path / "tls", host_ip="192.168.1.50")
    assert cert_path2 == cert_path and key_path2 == key_path and fp2 == fp1
