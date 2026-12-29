"""Tests for Phase 5 device pairing registry (security, expiry, revocation)."""

from __future__ import annotations

import sqlite3

import pytest

from freefall.server.pairing import PairingError, PairingRegistry


def test_full_pairing_approval_verify_and_revoke(tmp_path):
    db_path = tmp_path / "pairing.sqlite"
    reg = PairingRegistry(db_path)
    try:
        code, expires_at = reg.create_pairing_code(now=100.0)
        assert len(code) == 6 and code.isdigit()
        assert expires_at > 100.0

        req = reg.request_pairing(code, "Pixel 9", "android", now=110.0)
        assert req.status == "pending_approval"
        assert len(reg.pending_requests(now=115.0)) == 1

        # Code is single-use: replaying it fails.
        with pytest.raises(PairingError, match="no active pairing code"):
            reg.request_pairing(code, "Attacker", "android", now=116.0)

        # Before approval, no devices exist.
        assert reg.list_devices() == []

        # Explicit host approval issues token once.
        device, token = reg.approve_request(req.request_id, now=120.0)
        assert device.device_name == "Pixel 9"
        assert len(token) >= 32
        assert "token" not in device.to_dict()
        assert "token_hash" not in device.to_dict()

        # Verify plaintext token is NEVER stored in SQLite.
        raw_conn = sqlite3.connect(str(db_path))
        stored = raw_conn.execute("SELECT token_hash FROM paired_devices WHERE device_id=?", (device.device_id,)).fetchone()[0]
        raw_conn.close()
        assert stored != token
        assert len(stored) == 64  # SHA-256 hex

        # Valid token succeeds and updates last_seen; wrong token fails.
        verified = reg.verify_token(device.device_id, token, now=200.0)
        assert verified is not None and verified.last_seen == 200.0
        assert reg.verify_token(device.device_id, "wrong-token", now=201.0) is None

        # Revocation immediately rejects the token.
        assert reg.revoke_device(device.device_id) is True
        assert reg.revoke_device(device.device_id) is False
        assert reg.verify_token(device.device_id, token, now=202.0) is None
        assert reg.list_devices() == []
        assert len(reg.list_devices(include_revoked=True)) == 1
    finally:
        reg.close()


def test_code_expiry_and_brute_force_lockout():
    reg = PairingRegistry(":memory:", code_ttl_s=30.0, max_attempts=3)
    try:
        code, _ = reg.create_pairing_code(now=1000.0)
        with pytest.raises(PairingError, match="expired"):
            reg.request_pairing(code, "Phone", "android", now=1031.0)

        code2, _ = reg.create_pairing_code(now=2000.0)
        wrong = "000000" if code2 != "000000" else "111111"
        for _ in range(3):
            with pytest.raises(PairingError, match="invalid pairing code"):
                reg.request_pairing(wrong, "Phone", "android", now=2001.0)

        # Even the correct code now fails because lockout wiped it.
        with pytest.raises(PairingError, match="no active pairing code"):
            reg.request_pairing(code2, "Phone", "android", now=2002.0)
    finally:
        reg.close()


def test_reject_request_issues_no_device():
    reg = PairingRegistry(":memory:")
    try:
        code, _ = reg.create_pairing_code(now=10.0)
        req = reg.request_pairing(code, "Unknown Tablet", "android", now=11.0)
        assert reg.reject_request(req.request_id) is True
        assert reg.reject_request(req.request_id) is False
        assert reg.list_devices() == []
        with pytest.raises(PairingError, match="not pending"):
            reg.approve_request(req.request_id, now=12.0)
    finally:
        reg.close()
