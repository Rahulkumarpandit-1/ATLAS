# Security & Permissions (ATLAS Delta)

The authoritative upstream security guarantees live in root [SECURITY.md](../SECURITY.md). This document tracks Windows/Android-specific additions and open risks for our personal assistant build.

## Preserved Upstream Guarantees
- Disclosure before screen capture / model transmission.
- Esc-twice kill switch & user takeover pause.
- Always-ask confirmations for credentials, signatures, payments, sends, deletes, and quit/close shortcuts.
- Password field exclusion and password-manager desktop window blackout (Rust Windows client + macOS app).
- Typed-text scrubbing in logs, `tasks.sqlite` notes, and history.
- Untrusted-data fencing for memory (`MEMORY_START`/`MEMORY_END`) and earlier task history (`HISTORY_START`/`HISTORY_END`).
- Exact pinned dependencies & owner HMAC handshake.

## Open Security Risks to Remediate

| Risk | Severity | Planned Mitigation | Phase |
|---|---|---|---|
| API keys supplied only as plaintext env vars on Windows | Medium | Store via Windows Credential Manager / DPAPI; pass to brain process env only | Phase 3 |
| Loopback `control-<port>.json` relies on inherited `%USERPROFILE%` ACLs | Low–Med | Verify/set explicit user-only ACL on `~/.freefall` on Windows | Phase 1–3 |
| Python `mss` fallback (`freefall run`) lacks password-manager blackout | Medium | Prefer Rust `clients/windows` client for all real desktop automation; document limitation | Phase 1 |
| Non-elevated `WH_*_LL` hooks cannot stop input when admin window has focus | Medium | Display explicit warning in Windows UI & keep global tray/stop button | Phase 3 |
| `ws://` unencrypted / no pairing for Android | High (if exposed) | Keep loopback-only until Phase 5 adds opt-in LAN `wss://` + pinned cert + explicit pairing approval | Phase 5 |
| Untrusted external content (docs, web, memory) prompt injection | High | Never grant computer-control authority to retrieved content; always gate actions | All phases |
| Drive mode without consent UI | High | Keep Drive refused until Phase 3 ships an explicit, non-bypassable confirmation UI | Phase 3 |
