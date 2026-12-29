# System Architecture

Freefall follows a **single Python brain + per-OS thin clients** architecture communicating over a strictly validated WebSocket wire protocol (`protocol/freefall-protocol.v1.json`).

## Existing Architecture (v0.3.1 — Preserved)

```mermaid
flowchart LR
    subgraph Clients
        MAC["macOS App (Swift)<br/>GUI + Voice + TTS + Draw"]
        WIN["Windows Client (Rust)<br/>CLI preview: WGC + UIA + SendInput"]
        LIN["Linux Client (Rust)<br/>CLI preview: X11/Wayland + AT-SPI"]
    end
    subgraph Brain["Python Brain (src/freefall)"]
        WS["server/__init__.py<br/>ws://127.0.0.1:8765/v1/session"]
        SES["server/session.py<br/>Session & media routing"]
        INST["instant.py<br/>~1 ms deterministic grammar"]
        LOOP["brain/loop.py<br/>Streaming planner loop"]
        GATE["safety/gate.py<br/>Deny + always-ask + risk score"]
        PROV["providers/<br/>12 thin HTTP/WS adapters"]
        DEC["decide/<br/>6 fast decision backends"]
        AUD["audio/<br/>VAD + early STT + local ONNX"]
        TASKS["tasks/<br/>SQLite task store + routines"]
    end
    MAC <-->|"JSON + 13B binary media"| WS
    WIN <-->|"JSON + binary frame only"| WS
    LIN <-->|"JSON + binary frame only"| WS
    WS --> SES --> INST
    SES --> LOOP --> PROV
    LOOP --> GATE --> DEC
    SES --> AUD
    SES --> TASKS
```

### Wire Protocol
- Endpoint: `/v1/session` (loopback `ws://127.0.0.1:8765/v1/session` by default).
- Text frames: JSON envelope `{type, id, session, ts, data}` with `additionalProperties: false`.
- Binary frames: 13-byte big-endian header `>BdI` (`kind:u8`, `ts:f64`, `seq:u32`):
  - `1`: `screen_frame` (JPEG, client → brain)
  - `2`: `audio_in` (PCM16 24 kHz mono, client → brain)
  - `3`: `voice_out` (PCM16 24 kHz mono, brain → client)

### Monolithic Files to Refactor Only Carefully (Not Rewritten)
- `src/freefall/brain/loop.py` (3,309 LOC)
- `src/freefall/safety/gate.py` (2,897 LOC)
- `src/freefall/cli.py` (1,973 LOC)
- `src/freefall/server/session.py` (1,833 LOC)
- `clients/windows/src/keys.rs` (1,450 LOC)

## Planned Incremental Extensions (Phases 1–5)

We extend Freefall with small, focused modules without breaking existing macOS/Linux/protocol behavior:

| Module | Phase | Responsibility |
|---|---|---|
| `src/freefall/tasks/state.py` | **Done (Phase 2)** | Explicit 8-state task lifecycle (`IDLE`, `PLANNING`, `WAITING_FOR_APPROVAL`, `EXECUTING`, `VERIFYING`, `COMPLETED`, `FAILED`, `CANCELLED`), wrapping `TaskStore` |
| `src/freefall/tools/` | **Done (Phase 3a)** | Deterministic low-cost Windows OS/file/window tools (`RiskLevel` tagged, no shell exec) |
| `src/freefall/audio/tts.py` | **Done (Phase 2)** | Pluggable TTS interface (persistent local Windows `System.Speech` default + optional streaming OpenAI) with barge-in cancellation |
| `src/freefall/memory/` | **Done (Phase 3a)** | User-controlled persistent memory (short-term RAM, SQLite preferences & approved notes) with CRUD, secret refusal, and untrusted-data fencing |
| `src/freefall/credentials_win.py` | **Done (Phase 3a)** | Windows Credential Manager storage via stdlib `ctypes` (`Freefall/<name>`) |
| Windows Desktop UI & Tray | Phase 3b | Thin UI shell (Tauri v2 recommended, or local loopback web UI prototype) over the brain + `freefall-windows` backend, Drive consent dialog |
| `clients/android/` | Phase 4 | Separate Kotlin + Jetpack Compose app (local phone actions + remote Windows companion mode) |
| `src/freefall/server/pairing.py` | Phase 5 | Opt-in LAN-only `wss://` pairing, pinned cert, revocable tokens, heartbeat/reconnect |

## Key Decisions
- **Keep Python brain** as the single source of truth for planning, providers, safety gate, memory, and MCP.
- **Keep Rust `clients/windows`** for Windows capture/UIA/hooks/input (memory-safe, already CI-tested) rather than maintaining a second Python-only `ctypes` implementation.
- **Keep protocol changes additive** so existing clients and parity tests stay green.
