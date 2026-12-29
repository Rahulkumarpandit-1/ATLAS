# Development Roadmap

Phases execute sequentially; each phase must be verified before advancing.

- **Phase 0 — Repository Audit** *(Completed 2026-12-24)*
  - Read-only inspection of `walidboulanouar/freefall` (`v0.3.1`, `cc6e56b`), local Windows toolchain audit, architecture & risk report.
- **Phase 1 — Windows Foundation & Baseline** *(In Progress)*
  - Clone repo into `ATLAS`, set up Python 3.12 `.venv` via `uv`.
  - Verify `freefall doctor`, offline dry-run demo, full Python test suite, and real Windows 11 offline `bench_speed.py` baseline.
  - Profile real Windows capture/encode cold vs. steady-state.
  - Fix high-value low-risk Windows polish issues (Mac-centric strings, Windows ACL/test checks where appropriate).
  - Document blockers (Rust + MSVC Build Tools required to compile `clients/windows`).
  - Add foundational docs (`AGENTS.md`, `docs/*.md`).
- **Phase 2 — Voice & Performance Optimization**
  - Add modular TTS (`src/freefall/audio/tts.py`, local Windows voice default + optional streaming cloud).
  - Add Windows microphone capture & push-to-talk/click-to-talk once Rust toolchain is ready (or evaluate Python/brain bridge).
  - Benchmark local STT (`parakeet:v3` / `whisper-local`) vs. cloud STT on Windows 11; tune `max_edge` (1280 vs 1920).
  - Implement barge-in interruption and measure end-to-end latency.
- **Phase 3 — Windows Desktop Application & Memory**
  - Build minimal dark-first Windows 11 desktop UI (Tauri v2 recommended) + system tray + pause/exit + startup toggle.
  - Explicit 8-state task panel & cancel button; Drive mode consent UI.
  - Windows Credential Manager / DPAPI secret storage.
  - User-controlled persistent Memory CRUD module (`src/freefall/memory/`).
- **Phase 4 — Android Application**
  - Set up Android SDK / Gradle and create `clients/android/` (Kotlin + Jetpack Compose).
  - Voice/text interface, local phone intents, settings, permissions, history.
  - Test on emulator or physical Android device.
- **Phase 5 — Cross-Device Communication**
  - Additive protocol extensions for pairing, task states, memory, TTS.
  - Opt-in LAN-only `wss://` with pinned cert, explicit Windows pairing approval, revocable tokens, heartbeat/reconnect, remote cancel.
- **Phase 6 — Final Optimization & Packaging**
  - End-to-end profiling, security audit, repeatable packaging for Windows & Android, full documentation refresh.
