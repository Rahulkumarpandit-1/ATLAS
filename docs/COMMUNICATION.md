# Cross-Device Communication (Phase 5 Design)

## Current State
The WebSocket server (`src/freefall/server/__init__.py`) is **loopback-only** (`ws://127.0.0.1:8765/v1/session`) with:
- Per-launch HMAC-SHA256 owner proof (`FREEFALL_OWNER_TOKEN`, nonce-protected, token never crosses socket).
- Windows control channel on loopback TCP with random per-run token in `~/.freefall/control-<port>.json`.
- Rust `tungstenite` compiled **without TLS**.

## Implemented in Phase 5a (`src/freefall/server/pairing.py`)
- Thread-safe `PairingRegistry` (SQLite, zero new dependencies; server remains loopback-only by default):
  - Cryptographically random, single-use 6-digit pairing code (`PAIRING_CODE_TTL_S = 300 s`, lockout after `MAX_CODE_ATTEMPTS = 5` failed tries).
  - Mandatory explicit host approval (`approve_request`) before issuing a 32-byte random device token.
  - **Only SHA-256 hashes** are stored on disk (never plaintext tokens); constant-time comparisons via `hmac.compare_digest`.
  - Immediate permanent revocation (`revoke_device`), `last_seen` tracking, and `to_dict()` strips all token/hash fields.
- Tested in `tests/test_pairing.py` (3/3 passed).

## Remaining Phase 5 Work (Pending TLS & Android Client)

1. **Transport**: Keep loopback `ws://` as default for local desktop. Add an **opt-in** LAN listener using **TLS (`wss://`)** with a locally generated pinned certificate. Never expose directly to the public internet.
2. **Explicit Pairing**:
   - User enables pairing in Windows Settings.
   - Windows displays a short one-time pairing code / QR payload containing LAN endpoint + cert fingerprint.
   - Android sends pairing request; **Windows user must explicitly approve**.
   - Windows issues a unique revocable device token (stored in Windows Credential Manager / encrypted registry & Android Keystore).
3. **Device Management**: List paired devices, last-seen status, and one-click revoke.
4. **Reliability**: Heartbeat ping/pong, automatic reconnection with exponential backoff, idempotent command IDs, task state resync, and remote task cancellation.
5. **Safety parity**: Remote requests from Android go through the exact same `SafetyGate` and Windows confirmation flow (with high-risk approvals clearly marked and never bypassed).
