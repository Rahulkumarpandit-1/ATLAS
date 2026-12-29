"""Opt-in LAN device pairing registry with explicit Windows approval.

Zero new dependencies (stdlib sqlite3, secrets, hashlib, hmac).
The server remains loopback-only by default; this module provides the
device pairing, token-hash storage, verification, and revocation foundation
for Phase 5 LAN `wss://` companion connectivity.

Security properties:
- Short one-time 6-digit pairing code (cryptographically random via `secrets`).
- Expires after `PAIRING_CODE_TTL_S` (default 300 s) and locks out after
  `MAX_CODE_ATTEMPTS` (default 5) failed submissions.
- Pairing request ALWAYS requires explicit host approval (`approve_request`)
  before a device token is issued.
- Only SHA-256 hashes of device tokens are stored on disk — never plaintext.
- Constant-time comparison (`hmac.compare_digest`) for codes and tokens.
- Revoking a device deletes its entry immediately and permanently invalidates
  its token.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PAIRING_CODE_TTL_S = 300.0
MAX_CODE_ATTEMPTS = 5
ALLOWED_PLATFORMS = frozenset({"android", "windows", "macos", "linux"})

SCHEMA = """
CREATE TABLE IF NOT EXISTS paired_devices (
  device_id TEXT PRIMARY KEY,
  device_name TEXT NOT NULL,
  platform TEXT NOT NULL,
  token_hash TEXT NOT NULL,
  created_at REAL NOT NULL,
  last_seen REAL NOT NULL,
  revoked INTEGER NOT NULL DEFAULT 0
);
"""


class PairingError(ValueError):
    """Raised when a pairing code, request, or device operation fails."""


@dataclass(frozen=True)
class PairedDevice:
    device_id: str
    device_name: str
    platform: str
    created_at: float
    last_seen: float
    revoked: bool = False

    def to_dict(self) -> dict[str, Any]:
        # Intentionally never includes token or token_hash.
        return {
            "device_id": self.device_id,
            "device_name": self.device_name,
            "platform": self.platform,
            "created_at": self.created_at,
            "last_seen": self.last_seen,
            "revoked": self.revoked,
        }


@dataclass(frozen=True)
class PairingRequest:
    request_id: str
    device_name: str
    platform: str
    created_at: float
    expires_at: float
    status: str  # pending_approval | approved | rejected | expired

    def to_dict(self) -> dict[str, Any]:
        return {
            "request_id": self.request_id,
            "device_name": self.device_name,
            "platform": self.platform,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "status": self.status,
        }


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _clean_device_name(name: str) -> str:
    cleaned = " ".join((name or "").split())
    if not cleaned:
        raise PairingError("device name cannot be empty")
    if len(cleaned) > 80:
        raise PairingError("device name exceeds 80 characters")
    return cleaned


class PairingRegistry:
    """Thread-safe device pairing and token verification store."""

    def __init__(
        self,
        path: str | Path = ":memory:",
        *,
        code_ttl_s: float = PAIRING_CODE_TTL_S,
        max_attempts: int = MAX_CODE_ATTEMPTS,
    ) -> None:
        self._in_memory = str(path) == ":memory:"
        if not self._in_memory:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._lock = threading.RLock()
        self._db.executescript(SCHEMA)
        self._code_ttl_s = max(10.0, float(code_ttl_s))
        self._max_attempts = max(1, int(max_attempts))

        # Ephemeral pairing state (RAM only, never persisted to disk).
        self._active_code_hash: str | None = None
        self._active_code_expires: float = 0.0
        self._failed_attempts: int = 0
        self._requests: dict[str, PairingRequest] = {}

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # ---- Step 1: Host generates a one-time pairing code ----
    def create_pairing_code(self, *, now: float | None = None) -> tuple[str, float]:
        """Generate a fresh 6-digit one-time pairing code. Returns (code, expires_at)."""
        ts = time.time() if now is None else now
        code = f"{secrets.randbelow(1_000_000):06d}"
        expires_at = ts + self._code_ttl_s
        with self._lock:
            self._active_code_hash = _hash_token(code)
            self._active_code_expires = expires_at
            self._failed_attempts = 0
        return code, expires_at

    def cancel_pairing_code(self) -> None:
        with self._lock:
            self._active_code_hash = None
            self._active_code_expires = 0.0
            self._failed_attempts = 0

    # ---- Step 2: Remote device submits code + identity ----
    def request_pairing(
        self,
        code: str,
        device_name: str,
        platform: str = "android",
        *,
        now: float | None = None,
    ) -> PairingRequest:
        ts = time.time() if now is None else now
        plat = (platform or "").strip().lower()
        if plat not in ALLOWED_PLATFORMS:
            raise PairingError(f"unsupported platform {platform!r}")
        clean_name = _clean_device_name(device_name)
        candidate = (code or "").strip()

        with self._lock:
            if not self._active_code_hash:
                raise PairingError("no active pairing code")
            if ts >= self._active_code_expires:
                self.cancel_pairing_code()
                raise PairingError("pairing code expired")
            if self._failed_attempts >= self._max_attempts:
                self.cancel_pairing_code()
                raise PairingError("pairing code locked after too many failed attempts")

            if not hmac.compare_digest(_hash_token(candidate), self._active_code_hash):
                self._failed_attempts += 1
                if self._failed_attempts >= self._max_attempts:
                    self.cancel_pairing_code()
                raise PairingError("invalid pairing code")

            # Consume the code immediately (single-use).
            self.cancel_pairing_code()
            req_id = secrets.token_urlsafe(16)
            req = PairingRequest(
                request_id=req_id,
                device_name=clean_name,
                platform=plat,
                created_at=ts,
                expires_at=ts + self._code_ttl_s,
                status="pending_approval",
            )
            self._requests[req_id] = req
            return req

    def pending_requests(self, *, now: float | None = None) -> list[PairingRequest]:
        ts = time.time() if now is None else now
        with self._lock:
            active: list[PairingRequest] = []
            for req_id, req in list(self._requests.items()):
                if req.status == "pending_approval":
                    if ts >= req.expires_at:
                        self._requests[req_id] = PairingRequest(
                            req.request_id, req.device_name, req.platform, req.created_at, req.expires_at, "expired"
                        )
                    else:
                        active.append(req)
            return active

    # ---- Step 3: Explicit host approval or rejection ----
    def approve_request(self, request_id: str, *, now: float | None = None) -> tuple[PairedDevice, str]:
        """Approve a pending request, returning (device, plaintext_token_once).

        Only the SHA-256 hash of the token is stored. Caller must deliver the
        plaintext token securely to the newly paired device and never log it.
        """
        ts = time.time() if now is None else now
        with self._lock:
            req = self._requests.get(request_id)
            if req is None:
                raise PairingError("unknown pairing request")
            if req.status != "pending_approval":
                raise PairingError(f"pairing request is not pending (status={req.status})")
            if ts >= req.expires_at:
                self._requests[request_id] = PairingRequest(
                    req.request_id, req.device_name, req.platform, req.created_at, req.expires_at, "expired"
                )
                raise PairingError("pairing request expired")

            device_id = f"dev_{secrets.token_hex(12)}"
            token = secrets.token_urlsafe(32)
            token_hash = _hash_token(token)
            with self._db:
                self._db.execute(
                    "INSERT INTO paired_devices (device_id, device_name, platform, token_hash, created_at, last_seen, revoked) "
                    "VALUES (?,?,?,?,?,?,0)",
                    (device_id, req.device_name, req.platform, token_hash, ts, ts),
                )
            self._requests[request_id] = PairingRequest(
                req.request_id, req.device_name, req.platform, req.created_at, req.expires_at, "approved"
            )
            device = PairedDevice(
                device_id=device_id,
                device_name=req.device_name,
                platform=req.platform,
                created_at=ts,
                last_seen=ts,
                revoked=False,
            )
            return device, token

    def reject_request(self, request_id: str) -> bool:
        with self._lock:
            req = self._requests.get(request_id)
            if req is None or req.status != "pending_approval":
                return False
            self._requests[request_id] = PairingRequest(
                req.request_id, req.device_name, req.platform, req.created_at, req.expires_at, "rejected"
            )
            return True

    # ---- Step 4: Token verification, listing, revocation ----
    def verify_token(self, device_id: str, token: str, *, now: float | None = None) -> PairedDevice | None:
        """Verify a paired device token in constant time and update last_seen."""
        if not device_id or not token:
            return None
        ts = time.time() if now is None else now
        candidate_hash = _hash_token(token)
        with self._lock:
            row = self._db.execute(
                "SELECT device_id, device_name, platform, token_hash, created_at, last_seen, revoked "
                "FROM paired_devices WHERE device_id=?",
                (device_id,),
            ).fetchone()
            if row is None or bool(row[6]):
                return None
            if not hmac.compare_digest(candidate_hash, row[3]):
                return None
            with self._db:
                self._db.execute("UPDATE paired_devices SET last_seen=? WHERE device_id=?", (ts, device_id))
            return PairedDevice(
                device_id=row[0],
                device_name=row[1],
                platform=row[2],
                created_at=row[4],
                last_seen=ts,
                revoked=False,
            )

    def list_devices(self, *, include_revoked: bool = False) -> list[PairedDevice]:
        with self._lock:
            if include_revoked:
                rows = self._db.execute(
                    "SELECT device_id, device_name, platform, created_at, last_seen, revoked "
                    "FROM paired_devices ORDER BY created_at DESC"
                ).fetchall()
            else:
                rows = self._db.execute(
                    "SELECT device_id, device_name, platform, created_at, last_seen, revoked "
                    "FROM paired_devices WHERE revoked=0 ORDER BY created_at DESC"
                ).fetchall()
        return [
            PairedDevice(r[0], r[1], r[2], r[3], r[4], bool(r[5])) for r in rows
        ]

    def revoke_device(self, device_id: str) -> bool:
        """Permanently revoke a paired device so its token is immediately rejected."""
        with self._lock, self._db:
            cur = self._db.execute("UPDATE paired_devices SET revoked=1 WHERE device_id=? AND revoked=0", (device_id,))
            return cur.rowcount > 0
