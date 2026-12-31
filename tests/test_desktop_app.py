"""Tests for the loopback ATLAS desktop UI server (security, API, CRUD)."""

from __future__ import annotations

import asyncio
from pathlib import Path

from starlette.testclient import TestClient

from freefall.desktop import DesktopService, create_app
from freefall.desktop.service import find_windows_client, summarize_native_output
from freefall.tasks.state import TaskExecution, TaskState


def _make_client(tmp_path):
    svc = DesktopService(
        memory_path=tmp_path / "memory.sqlite",
        pairing_path=tmp_path / "pairing.sqlite",
        tts_spec="fake:test",
        use_credentials_vault=False,
    )
    app = create_app(svc, api_token="test-token-12345")
    return TestClient(app, base_url="http://127.0.0.1:8787"), svc, {"X-Atlas-Token": "test-token-12345"}


def test_security_guards_token_and_host(tmp_path):
    client, svc, headers = _make_client(tmp_path)
    try:
        # Missing / wrong token rejected.
        assert client.get("/api/status").status_code == 401
        assert client.get("/api/status", headers={"X-Atlas-Token": "wrong"}).status_code == 401

        # Foreign Host header rejected (DNS rebinding protection).
        assert client.get("/api/status", headers={**headers, "Host": "evil.example.com"}).status_code == 403

        # Root HTML injects ephemeral token and carries security headers.
        r = client.get("/")
        assert r.status_code == 200
        assert 'window.__ATLAS_TOKEN__ = "test-token-12345";' in r.text
        assert r.headers["x-content-type-options"] == "nosniff"
        assert r.headers["cache-control"] == "no-store"

        # Static assets served cleanly; traversal/unknown rejected.
        assert client.get("/static/styles.css").status_code == 200
        assert client.get("/static/app.js").status_code == 200
        assert client.get("/static/secret.txt").status_code == 404
    finally:
        svc.close()


def test_local_commands_memory_and_tts(tmp_path):
    client, svc, headers = _make_client(tmp_path)
    try:
        # Remember preference via natural command.
        r = client.post("/api/command", headers=headers, json={"text": "remember editor = VS Code"})
        assert r.status_code == 200
        data = r.json()
        assert data["task"]["state"] == "COMPLETED"
        assert "VS Code" in data["reply"]

        # Verify persisted in MemoryStore CRUD endpoints.
        mem = client.get("/api/memory", headers=headers).json()["entries"]
        assert len(mem) == 1
        entry_id = mem[0]["id"]
        assert client.put(f"/api/memory/{entry_id}", headers=headers, json={"value": "Cursor"}).status_code == 200
        assert client.delete(f"/api/memory/{entry_id}", headers=headers).status_code == 200
        assert client.get("/api/memory", headers=headers).json()["entries"] == []

        # Secret refusal in memory API.
        bad = client.post(
            "/api/memory",
            headers=headers,
            json={"kind": "approved_note", "key": "leak", "value": "Authorization: Bearer abcdefghijklmnop12345"},
        )
        assert bad.status_code == 400

        # Settings & fake TTS speak/stop.
        s = client.post(
            "/api/settings",
            headers=headers,
            json={"provider": "fake:demo", "tts_enabled": True, "tts_speed": 1.3},
        )
        assert s.status_code == 200
        assert s.json()["tts"]["speed"] == 1.3
        assert client.post("/api/tts/speak", headers=headers, json={"text": "Hello ATLAS."}).status_code == 200
        stops_before = svc._tts.stops
        assert client.post("/api/tts/stop", headers=headers).status_code == 200
        assert svc._tts.spoken == ["Hello ATLAS."]
        assert svc._tts.stops == stops_before + 1

        # API status never exposes key values.
        status = client.get("/api/status", headers=headers).json()
        for k in status["keys"]:
            assert set(k.keys()) == {"name", "configured", "source"}

        # Clear conversation & tasks.
        assert client.delete("/api/messages", headers=headers).status_code == 200
        assert client.delete("/api/tasks", headers=headers).status_code == 200
    finally:
        svc.close()


def test_pairing_api_approval_and_revoke(tmp_path):
    client, svc, headers = _make_client(tmp_path)
    try:
        # Unauthenticated pairing endpoints rejected.
        assert client.get("/api/pairing").status_code == 401
        assert client.post("/api/pairing/code").status_code == 401

        code = client.post("/api/pairing/code", headers=headers).json()["code"]
        assert len(code) == 6 and code.isdigit()

        req = svc.pairing.request_pairing(code, "Test Android", "android")
        listing = client.get("/api/pairing", headers=headers).json()
        assert len(listing["pending"]) == 1
        assert listing["devices"] == []

        approved = client.post(f"/api/pairing/requests/{req.request_id}/approve", headers=headers)
        assert approved.status_code == 200
        body = approved.json()
        assert "token" not in body and "token_hash" not in body["device"]
        dev_id = body["device"]["device_id"]

        assert client.delete(f"/api/pairing/devices/{dev_id}", headers=headers).status_code == 200
        assert client.get("/api/pairing", headers=headers).json()["devices"] == []
    finally:
        svc.close()


def test_native_windows_backend_guards_and_parser(tmp_path):
    ok, msg = summarize_native_output("c_1 ok=true\nsay: Done safely.\n", "", 0)
    assert ok is True and msg == "Done safely."

    ok_dry, msg_dry = summarize_native_output("c_1 ok=true\n", "", 0, mode="dry-run")
    assert ok_dry is True and "DRY-RUN" in msg_dry and "nothing was clicked" in msg_dry

    ok2, msg2 = summarize_native_output("c_1 ok=false boom\n", "", 0)
    assert ok2 is False and "boom" in msg2

    ok3, msg3 = summarize_native_output("", "fatal error", 1)
    assert ok3 is False and "fatal error" in msg3

    client, svc, headers = _make_client(tmp_path)
    try:
        # Drive mode is strictly refused without a consent modal.
        assert client.post("/api/settings", headers=headers, json={"mode": "drive"}).status_code == 400
        # Background mode requires a target app.
        assert client.post("/api/settings", headers=headers, json={"mode": "background", "target_app": ""}).status_code == 400
        assert client.post("/api/settings", headers=headers, json={"mode": "background", "target_app": "notepad"}).status_code == 200
        st = client.get("/api/status", headers=headers).json()
        assert st["mode"] == "background"
        assert st["target_app"] == "notepad"
        assert "windows_backend" in st
    finally:
        svc.close()


def test_native_windows_owner_hmac_fake_round_trip(tmp_path, monkeypatch):
    monkeypatch.setenv("CARGO_TARGET_DIR", r"D:\dev\ft")
    exe = find_windows_client()
    if exe is None:
        import pytest

        pytest.skip("freefall-windows.exe not built")
    svc = DesktopService(
        memory_path=tmp_path / "memory.sqlite",
        pairing_path=tmp_path / "pairing.sqlite",
        tts_spec="fake:test",
        use_credentials_vault=False,
        windows_client_bin=Path(exe),
    )
    svc.provider = "fake:demo"
    try:
        task = TaskExecution(task_id=1, description="show me a dry run")
        task.transition(TaskState.PLANNING)
        reply = asyncio.run(svc._run_native_windows_client("show me a dry run", task, fake=True))
        assert task.state == TaskState.COMPLETED
        assert "dry run" in reply.lower()
    finally:
        svc.close()
