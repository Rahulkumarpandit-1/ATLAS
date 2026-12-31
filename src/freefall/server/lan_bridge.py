"""Authenticated opt-in LAN companion bridge for Android (Phase 5b).

Security model:
- STRICTLY OFF by default — never exposes an unauthenticated listener.
- Every pairing request requires a valid single-use 6-digit code AND explicit
  Windows host approval in `PairingRegistry`.
- Every command/status/cancel call requires a valid paired device bearer token
  verified via constant-time SHA-256 hash comparison.
- Designed strictly for local Wi-Fi companion communication (never internet).
"""

from __future__ import annotations

import datetime
import hashlib
import ipaddress
from pathlib import Path
from typing import Any

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from ..server.pairing import PairingError, PairingRegistry


def ensure_lan_tls_cert(cert_dir: str | Path, *, host_ip: str = "127.0.0.1") -> tuple[Path, Path, str]:
    """Ensure a local self-signed ECDSA P-256 TLS cert exists for LAN HTTPS.

    Uses already-pinned `cryptography` (zero new deps). Returns
    `(cert_path, key_path, leaf_sha256_hex)` so the Android companion app can
    pin the exact SHA-256 fingerprint via `AtlasLanClient`.
    """
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    out = Path(cert_dir)
    out.mkdir(parents=True, exist_ok=True)
    cert_path = out / "lan_cert.pem"
    key_path = out / "lan_key.pem"
    if cert_path.is_file() and key_path.is_file():
        cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
        fp = hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest()
        return cert_path, key_path, fp

    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.datetime.now(datetime.timezone.utc)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "ATLAS Local LAN Bridge")])
    san_entries: list[x509.GeneralName] = [
        x509.DNSName("localhost"),
        x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
    ]
    try:
        ip = ipaddress.ip_address(host_ip.strip())
        if ip != ipaddress.ip_address("127.0.0.1"):
            san_entries.append(x509.IPAddress(ip))
    except ValueError:
        pass
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=365))
        .add_extension(x509.SubjectAlternativeName(san_entries), critical=False)
        .sign(key, hashes.SHA256())
    )
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    fp = hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest()
    return cert_path, key_path, fp


def _extract_bearer(request: Request) -> str:
    auth = (request.headers.get("authorization") or "").strip()
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return (request.headers.get("x-atlas-device-token") or "").strip()


def create_lan_bridge_app(service: Any, pairing: PairingRegistry) -> Starlette:
    """Create a token-authenticated Starlette bridge app for paired Android devices."""

    def _auth_device(request: Request):
        device_id = (request.headers.get("x-atlas-device-id") or "").strip()
        token = _extract_bearer(request)
        if not device_id or not token:
            return None
        if not pairing.verify_token(device_id, token):
            return None
        return next((d for d in pairing.list_devices() if d.device_id == device_id), None)

    async def ping(_request: Request) -> JSONResponse:
        return JSONResponse({"service": "atlas-lan-bridge", "version": "1", "pairing_required": True})

    async def pair_request(request: Request) -> JSONResponse:
        try:
            body = await request.json()
            req = pairing.request_pairing(
                code=str(body.get("code", "")),
                device_name=str(body.get("device_name", "")),
                platform=str(body.get("platform", "android")),
            )
            return JSONResponse({"request": req.to_dict(), "status": "waiting_host_approval"}, status_code=202)
        except (PairingError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def status(request: Request) -> JSONResponse:
        dev = _auth_device(request)
        if dev is None:
            return JSONResponse({"error": "unauthorized device"}, status_code=401)
        st = service.status()
        # Never leak keys, host paths, or ephemeral browser tokens to remote devices.
        return JSONResponse(
            {
                "device_id": dev.device_id,
                "assistant_state": st["assistant_state"],
                "active_task_id": st["active_task_id"],
                "allow_desktop_control": st["allow_desktop_control"],
                "provider": st["provider"],
            }
        )

    async def command(request: Request) -> JSONResponse:
        dev = _auth_device(request)
        if dev is None:
            return JSONResponse({"error": "unauthorized device"}, status_code=401)
        try:
            body = await request.json()
            text = str(body.get("text", "")).strip()
            if not text:
                return JSONResponse({"error": "command text cannot be empty"}, status_code=400)
            result = await service.submit_command(text)
            return JSONResponse(result)
        except (ValueError, RuntimeError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def cancel(request: Request) -> JSONResponse:
        dev = _auth_device(request)
        if dev is None:
            return JSONResponse({"error": "unauthorized device"}, status_code=401)
        cancelled = service.cancel_active_task_only(f"Cancelled from {dev.device_name}")
        return JSONResponse({"cancelled": cancelled})

    async def alerts(request: Request) -> JSONResponse:
        dev = _auth_device(request)
        if dev is None:
            return JSONResponse({"error": "unauthorized device"}, status_code=401)
        health = service.check_health()
        return JSONResponse(
            {
                "ok": health["ok"],
                "disks": health["disks"],
                "pending_approval": health["pending_approval"],
                "alerts": health["alerts"],
            }
        )

    async def approval(request: Request) -> JSONResponse:
        dev = _auth_device(request)
        if dev is None:
            return JSONResponse({"error": "unauthorized device"}, status_code=401)
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "invalid JSON body"}, status_code=400)
        if "approved" not in body or not isinstance(body["approved"], bool):
            return JSONResponse({"error": "boolean 'approved' field is required"}, status_code=400)
        resolved = service.resolve_approval(bool(body["approved"]))
        if resolved is None:
            return JSONResponse({"error": "no pending approval"}, status_code=404)
        return JSONResponse({"resolved": resolved, "by_device": dev.device_name})

    routes = [
        Route("/lan/ping", ping, methods=["GET"]),
        Route("/lan/pair", pair_request, methods=["POST"]),
        Route("/lan/status", status, methods=["GET"]),
        Route("/lan/command", command, methods=["POST"]),
        Route("/lan/cancel", cancel, methods=["POST"]),
        Route("/lan/alerts", alerts, methods=["GET"]),
        Route("/lan/approval", approval, methods=["POST"]),
    ]
    return Starlette(routes=routes)
