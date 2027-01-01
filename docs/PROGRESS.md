# Project Progress

## Completed

### Phase 0 — Repository Audit (2026-12-24)
- Completed read-only technical audit of `walidboulanouar/freefall` (`v0.3.1`, commit `cc6e56b`, 808 files).
- Audited local Windows 11 environment, Python/Node/Java/FFmpeg/Rust/MSVC/Android SDK availability.
- Verified architecture, voice pipeline, Windows/Linux Rust clients, protocol contract, safety guarantees, and committed benchmarks.

### Phase 1 — Windows Foundation & Baseline (2026-12-24)
- Cloned `walidboulanouar/freefall` (`cc6e56b`, `v0.3.1`) into `c:\Users\LENOVO\OneDrive\Desktop\ATLAS`.
- Created Python `3.12.10` `.venv` via `uv 0.11.25` and installed all 43 pinned packages (`-e ".[dev]"`).
- Verified `freefall 0.3.1 doctor` on Windows 11 (`1920x1080 @ 1x`, `GEMINI_API_KEY` detected, value never logged).
- Verified offline dry-run demo (`freefall run --provider fake:demo --decider local --text "show me a dry run"`): `WH_KEYBOARD_LL` + `WH_MOUSE_LL` hooks active, local safety gate 1–2 ms, typed-text scrubbing active, finished 1 turn / 5 commands in `0.906 s`.
- Measured isolated Windows 11 capture/encode breakdown (`mss` + Pillow `1920x1080 → 1280x720`, q70): cold `342.1 ms`, steady-state `71.4–97.8 ms` (`mss_init` 0.5–0.9 ms warm, `jpeg` 2.5–7.1 ms warm).
- Ran Windows 11 offline simulator benchmark (`scripts/bench_speed.py --runs 10`): **50/50 passed** (note: overlapped with background `pytest`).
- Ran targeted Windows, protocol, and voice pytest suites (**16 files, 320 tests**): **320 passed, 0 failed in 78.03 s**.
- Added engineering docs without duplicating upstream `SECURITY.md` / `README.md`:
  - `AGENTS.md`
  - `docs/ARCHITECTURE.md`
  - `docs/WINDOWS.md`
  - `docs/ANDROID.md`
  - `docs/VOICE.md`
  - `docs/COMMUNICATION.md`
  - `docs/SECURITY.md`
  - `docs/PERFORMANCE.md`
  - `docs/ROADMAP.md`
  - `docs/PROGRESS.md`

### Phase 2 — Voice & Performance Optimization (Core Completed 2026-12-24)
- Installed pinned `freefall[voice]` extra (`sounddevice==0.5.6`); detected real mic (`Headset (OnePlus Nord Buds 3r)`).
- Benchmarked Windows TTS init: `System.Speech` (`216.9 ms` in-process) vs `win32com` SAPI (`1,484.8 ms`).
- Implemented `src/freefall/audio/tts.py` + `tests/test_tts.py`: zero-extra-dep pluggable TTS (`off`, persistent `windows` `System.Speech` worker with `warmup()`, configurable voice/speed, instant `16.0 ms` `stop()`, streaming `openai:<model>` over pooled `httpx`, `fake`). Measured cold `5,237.6 ms` → warm **`8.5 ms`**.
- Implemented `src/freefall/tasks/state.py` + `tests/test_task_state.py`: explicit 8-state task lifecycle (`IDLE`, `PLANNING`, `WAITING_FOR_APPROVAL`, `EXECUTING`, `VERIFYING`, `COMPLETED`, `FAILED`, `CANCELLED`) with validated transitions, bounded retries (refuses duplicate execution of completed steps), timeout checks, cancellation, and typed-text scrubbing.
- Ran real **Gemini API** dry-run (`gemini:gemini-3.1-flash-lite`, single turn, read-only): succeeded in `7,406 ms` (`obs=812 ms`, `net=6,422 ms`, `line=156 ms`, `disp=16 ms`, `encode=15.0 ms`, `91 KB` frame).
- Ran isolated `bench_speed.py --runs 5` (`win11-isolated`, no concurrent load): **25/25 passed**.
- Tests verified: `tests/test_tts.py` + `tests/test_task_state.py` (**12/12 passed**).

### Phase 3a — Pure-Python Foundation for Windows App (Completed 2026-12-24)
- Implemented `src/freefall/memory/` (`MemoryStore`, `MemoryEntry`, `MemoryError`, `format_memory_block`) + `tests/test_memory_store.py`:
  - Separates in-memory `short_term` context from SQLite-persisted `preference` and `approved_note` entries.
  - Full CRUD (upsert, get, list, search, update, delete, clear), secret refusal via `redact.redact`, typed-value scrubbing via `typed_text.scrub`, and untrusted-data fencing (`MEMORY_START`/`MEMORY_END`).
- Implemented `src/freefall/credentials_win.py` + `tests/test_credentials_win.py`:
  - Zero-extra-dependency Windows Credential Manager vault (`advapi32.dll` `CredWriteW`/`CredReadW`/`CredDeleteW`, namespaced `Freefall/<name>`). Verified live round-trip and cleanup on Windows 11.
- Implemented `src/freefall/tools/` (`windows_ops.py`) + `tests/test_windows_ops.py`:
  - Deterministic, zero-shell-execution Windows helpers with explicit `RiskLevel` (`LOW`: `list_windows`, `switch_window`, `list_directory`, `read_text_file` tagged `untrusted_data=True`; `MEDIUM`: `create_directory`; `HIGH`: not exposed without `SafetyGate` approval).
- Tests verified: `test_memory_store.py`, `test_credentials_win.py`, `test_windows_ops.py`, `test_tts.py`, `test_task_state.py`, and `test_protocol_spec.py`: **31 passed, 0 failed in 15.52 s**.

### Phase 3b — Secure Loopback Windows Desktop UI Prototype (Completed 2026-12-24)
- Built `src/freefall/desktop/` (zero new dependencies; reuses pinned `starlette==1.10.0` + `uvicorn==0.57.0`):
  - `service.py`: wires real `MemoryStore`, 8-state `TaskExecution`, `WindowsSystemSpeechTTS`, `credentials_win` (never exposes key values), `windows_ops`, deterministic local commands (`remember`, `list windows`, `switch to`, `list files in`), and safe `freefall` dry-run brain fallback.
  - `app.py` + `__main__.py`: strictly loopback-only (`127.0.0.1`), ephemeral per-launch `X-Atlas-Token` auth, Host-header DNS rebinding protection, `nosniff`/`no-referrer`/`no-store` headers.
  - `static/index.html`, `styles.css`, `app.js`: dark-first (light toggle) offline UI using safe DOM `textContent` rendering (no `innerHTML` on dynamic data), Assistant chat + click-to-talk mic indicator (opt-in, no continuous recording), 8-state Tasks panel with Cancel, Memory CRUD, live Windows switcher, Settings (provider, TTS voice/speed/test/stop, Credential Manager vault, privacy controls). Ready to reuse as a **Tauri v2** frontend once Rust + MSVC Build Tools are installed.
- Real bugs caught and fixed during verification:
  1. `MemoryStore` SQLite thread-affinity error under Starlette `TestClient` → fixed with `check_same_thread=False` + `threading.RLock()` in `src/freefall/memory/store.py`.
  2. Token template replacement bug (`replace("__ATLAS_TOKEN__", token)` overwrote the JS property name `window.__ATLAS_TOKEN__`) → fixed to replace the exact assignment statement and asserted in `tests/test_desktop_app.py`.
- Verified:
  - `pytest -v tests/test_desktop_app.py tests/test_memory_store.py`: **5 passed, 0 failed in 3.23 s**.
  - Live loopback smoke test (`python -m freefall.desktop --port 8791 --no-open`): **`401` without token, `200` with token** → `LIVE SMOKE OK: IDLE dry-run gemini:gemini-3.1-flash-lite windows 5`.
- Launch command: `.venv\Scripts\python.exe -m freefall.desktop`

### Phase 5a — Device Pairing Registry (Completed 2026-12-24)
- Implemented `src/freefall/server/pairing.py` (`PairingRegistry`, `PairedDevice`, `PairingRequest`, `PairingError`) + `tests/test_pairing.py`:
  - Single-use 6-digit code with expiry (300 s) and brute-force lockout (5 attempts).
  - Explicit Windows host approval required before issuing a device token.
  - Stores only SHA-256 token hashes in SQLite; constant-time verification via `hmac.compare_digest`; instant revocation.
  - Server remains strictly loopback-only until opt-in LAN `wss://` listener and Android client are wired.
- Regression check across all new Phase 2/3/5 modules + protocol schema parity: **36 passed, 0 failed in 5.83 s**.

### Toolchain Setup on `D:` Drive (2026-12-24)
- Checked disk space: `C:` had `9.2 GB` free; `D:` had `75.4 GB` free — configured all Rust installs and caches on `D:\dev\`.
- Installed **Rust `1.98.1`** (`rustc` + `cargo` + `clippy` + `rustfmt`, matching CI pin) to `D:\dev\rustup` and `D:\dev\cargo`, with `CARGO_TARGET_DIR=D:\dev\ft` persisted to User env vars and `D:\dev\cargo\bin` added to User `PATH`.
- Ran `cargo check --locked --manifest-path clients/Cargo.toml -p freefall-windows --all-targets`: downloaded all locked crates cleanly to `D:\dev\cargo` (`D:` free `74.6 GB`, `C:` free `9.0 GB`). Stopped at `error: linker 'link.exe' not found` because MSVC Build Tools requires admin UAC elevation (current shell is non-admin).

### Groq STT Defaults & Android Scaffold (2026-12-24/25)
- Added `"groq": ["GROQ_API_KEY"]` and `"groq": "https://api.groq.com/openai/v1"` to `src/freefall/config.py` and `"GROQ_API_KEY"` (name only) to `MANAGED_KEYS` in `src/freefall/desktop/service.py`.
- Stored user's Groq API key in Windows Credential Manager (`Freefall/GROQ_API_KEY`), never in files/git/logs (recommended rotating key since pasted in chat).
- Verified `tests/test_key_vendor_aliases.py`: **39 passed, 0 failed in 1.07 s**.
- Created `clients/android/` Kotlin + Jetpack Compose **source scaffold** (explicitly uncompiled/untested pending Android SDK on `D:\dev\android`).
- MSVC Build Tools update: `D:\dev\vsbuildtools\VC\Tools\MSVC\14.44.35207\bin\Hostx64\x64\link.exe` is now installed; `WinSdkInstaller` / `winsdksetup` is still finishing the Windows SDK step.

### Devices & Pairing UI Integration (2026-12-25)
- Wired `PairingRegistry` into `src/freefall/desktop/service.py`, `src/freefall/desktop/app.py`, and the offline frontend (`static/index.html`, `static/app.js`) as a new **Devices** tab:
  - Generate one-time 6-digit pairing code with expiry display.
  - View pending approvals with explicit **Approve** / **Reject** (never echoes tokens or token hashes over HTTP).
  - List paired devices and one-click **Revoke**.
  - Protected by existing `X-Atlas-Token` header auth and loopback `Host` guard.
- Verified `tests/test_desktop_app.py`, `tests/test_pairing.py`, `tests/test_protocol_spec.py`, `tests/test_key_vendor_aliases.py`: **55 passed, 0 failed in 17.71 s**.
- Installer update: `WinSdkInstaller` / `winsdksetup` exited cleanly (`00:06:08`); final VS Build Tools setup cleanup is wrapping up (`C:` `4.28 GB` free, `D:` `71.76 GB` free).

### Native Windows Rust Toolchain Verified (2026-12-25)
- Although the VS installer exited with `2148734267` (no non-empty `dd_setup_*_errors.log`), both `D:\dev\vsbuildtools\VC\Tools\MSVC\14.44.35207\bin\Hostx64\x64\link.exe` and Windows 11 SDK (`10.0.26100`) are installed and working!
- Compiled, linked, and passed **101/101 Rust tests** on Windows 11 using `RUSTUP_HOME=D:\dev\rustup`, `CARGO_HOME=D:\dev\cargo`, `CARGO_TARGET_DIR=D:\dev\ft`:
  - `freefall-windows --lib`: **89 passed, 0 failed** (`3.99 s`)
  - `freefall-protocol --test spec`: **5 passed, 0 failed** (`0.00 s`)
  - `freefall-client-core --test spec`: **4 passed, 0 failed** (`0.03 s`)
  - `freefall-windows --test brain_connection_hint --test brain_platform`: **3 passed, 0 failed** (`3.42 s`, real Python brain ↔ Rust Windows client `ctrl` shortcut verification!)

### Real Windows Desktop E2E & Release Binary (2026-12-25)
- Ran real Windows 11 desktop E2E tests (`clients/windows/tests/e2e_windows.rs`):
  - `full_screen_capture_sends_the_primary_display`: **PASSED (`0.52 s`)** — real `Windows.Graphics.Capture` `1920x1080`.
  - `private_background_session_types_and_presses_through_ui_automation`: **PASSED (`2.62 s`)** — real Private mode capture, UIA typing/press, password field hidden, real Python brain.
  - *Not run from agent shell*: `the_hooks_see_the_users_escape_twice_and_ignore_the_agents` (harness canceled it) and `drive_holds_are_tracked_released_and_kept_on_the_target` (real `SendInput`).
- Built release binary: `D:\dev\ft\release\freefall-windows.exe` (**1,378 KB**, LTO + stripped, `50.15 s`).
- Verified release binary against live Python brain (`fake:demo`, `local` decider): **5/5 commands `ok=true`, exit code `0`**.

### Native `freefall-windows.exe` Integrated into ATLAS Desktop UI (2026-12-25)
- Updated `src/freefall/desktop/service.py` with `find_windows_client()`, `summarize_native_output()`, and `_run_native_windows_client()`:
  - Automatically prefers native Rust `freefall-windows.exe` (WGC capture, UI Automation, password-manager blackout, OS yellow border) over Python `mss` fallback.
  - Spawns an ephemeral loopback brain per run authenticated with both `FREEFALL_OWNER_TOKEN` and `FREEFALL_OWNER_BRAIN` (full HMAC-SHA256 owner handshake).
  - Supports `dry-run` (default) and `background` (requires `--private <target_app>`); **strictly refuses `drive`** until a dedicated consent modal is built.
- Updated `src/freefall/desktop/static/index.html` and `app.js`: shows live backend badge (`WGC+UIA` vs `MSS`), mode selector, and Private target app field.
- Added tests in `tests/test_desktop_app.py`: output parser, mode safety guards, and **live owner-HMAC `freefall-windows.exe` ↔ ephemeral Python brain round-trip**.
- Verified: `pytest -v tests/test_desktop_app.py tests/test_protocol_spec.py`: **15 passed, 0 failed in 10.37 s**.

### Screenshot-Driven Fixes: Real App Launch, Honest Dry-Run, Listening Bar (2026-12-25)
- Diagnosed user screenshot of `http://127.0.0.1:8788/`:
  1. `open whatsapp` ran in `DRY-RUN` mode (and Rust `clients/windows` does not implement `open` yet), yet the message read `"Executed 1 command(s) via native Windows client."` — misleading!
  2. `.voice-bar { display: flex; }` overrode HTML `[hidden]` attribute, keeping `"Listening…"` visible while `Mic: Off`.
- Fixes applied:
  - Added `[hidden] { display: none !important; }` in `src/freefall/desktop/static/styles.css`.
  - Updated `summarize_native_output()` in `src/freefall/desktop/service.py` to report `"[DRY-RUN — nothing was clicked, typed, or launched] Planned N command(s) via native Windows client."` in dry-run mode.
  - Added deterministic `list_installed_apps()` + `open_app()` in `src/freefall/tools/windows_ops.py` (`RiskLevel.LOW`, validates `AppID` strictly from `Get-StartApps`, launches via `explorer.exe shell:AppsFolder\<AppID>`, refuses ambiguous/missing matches — no shell string execution) and wired `open`/`launch`/`start <app>` in `service.py`.
- Verified `pytest -v tests/test_windows_ops.py tests/test_desktop_app.py`: **10 passed, 0 failed in 3.01 s**.

### Browser-Agnostic Python Mic + Groq Whisper STT in ATLAS UI (2026-12-25)
- Added `src/freefall/audio/recorder.py` (`SoundDeviceRecorder`, `FakeRecorder`) using already-pinned `sounddevice==0.5.6`: explicit opt-in click-to-talk (16 kHz mono PCM16, max 30 s cap, clean cancel without uploading).
- Wired `/api/voice/start`, `/api/voice/stop`, and `/api/voice/cancel` into `src/freefall/desktop/service.py` and `app.py` with automatic barge-in (stops TTS) and auto-selected STT (`groq:whisper-large-v3-turbo` → `openai` → `gemini` based on Credential Manager / env keys).
- Replaced Firefox-incompatible browser `SpeechRecognition` in `src/freefall/desktop/static/app.js` with the Python mic endpoints so voice works in **Firefox, Chrome, and Edge**; moved `#globalError` to a top banner visible on every tab.
- Added `tests/test_desktop_voice.py` (auth, barge-in, transcribe+submit, cancel discard); verified **18/18 tests passed** across `test_desktop_voice`, `test_desktop_app`, `test_windows_ops`, and `test_tts`.
- Restarted live ATLAS server on `http://127.0.0.1:8788/`.

### Screenshot-Driven Fix: URLs, Web Search & Over-Eager `open` Routing (2026-12-25)
- Diagnosed user screenshot:
  1. `open youtube` / `open youtube on chrome` failed with `no installed app matches '...'` because YouTube is a website, not a Start Menu app.
  2. Long conversational voice commands starting with `"open ..."` were trapped by `_OPEN_APP_RE` instead of falling through to the AI planner.
  3. Noticeable STT mis-transcription (`"idol pandith..."`, `"one parliament"`) likely due to Bluetooth HFP headset mic compression or auto-language detection.
- Fixes applied:
  - Added `KNOWN_SITES`, `resolve_site_url()`, `open_url()` (strictly `http`/`https` only), and `search_web_browser()` in `src/freefall/tools/windows_ops.py`.
  - Updated `src/freefall/desktop/service.py` to open websites/URLs (honoring `"on chrome"` / `"in edge"`), handle `"search for ..."`, restrict local `open_app()` to 1–4 word app-like phrases, and fall through cleanly to the AI planner when `open_app()` misses (fixing a `TaskState` self-transition before it could happen).
- Verified `pytest -v tests/test_windows_ops.py tests/test_desktop_app.py tests/test_desktop_voice.py`: **13 passed, 0 failed in 4.97 s**.

### Warm Multi-Step Tool-Calling `AgentCore` + Approval Flow + Mic Picker (2026-12-25)
- Benchmarked real Groq & Gemini models on user's Windows Credential Manager keys:
  - Groq `qwen/qwen3.8-27b`: **322 ms** tool call; Groq `openai/gpt-oss-120b`: **407 ms** tool call; Gemini `gemini-3.1-flash-lite`: **1,018 ms** text (`gemini-2.5-flash` returned `404`).
- Implemented `src/freefall/desktop/agent.py` (`AgentCore`, pooled `httpx`, up to 6 verified steps):
  - Default brain: `groq-agent:openai/gpt-oss-120b` (zero cold subprocess spawn per turn!).
  - On-demand screen vision: `describe_screen` → Gemini `gemini-3.1-flash-lite` (`1024px` JPEG q65, `thinkingLevel: "minimal"`, `httpx.HTTPError` handled cleanly).
  - Risk tiers: LOW executes directly; MEDIUM (`create_directory`) pauses in `TaskState.WAITING_FOR_APPROVAL` with real UI **Approve / Deny** card; HIGH (delete/send/pay/credentials/privileged shell) refused automatically.
  - Untrusted-data fencing (`<<<UNTRUSTED DATA>>>`) on `read_text_file`, `recall_memory`, and `describe_screen`.
- Upgraded `src/freefall/audio/recorder.py` with `list_input_devices()` (flags Bluetooth HFP earbuds) and `device` selection; wired Mic picker + `stt_language` (`en`/`hi`/`auto`) into `service.py`, `app.py`, and Settings UI.
- Upgraded UI (`index.html`, `styles.css`, `app.js`): non-blocking async command submission (`async: true`), active-only 400 ms progress polling, inline **Approve / Deny** card, quick-action chips (`What's on my screen?`, `List windows`, `YouTube`, `WhatsApp`), and per-reply latency readout (`ms`).
- Automated tests: `pytest` across 11 suites → **85 passed, 0 failed in 8.67 s**.
- Real live E2E tests (Groq + Gemini Vision + safety refusal):
  - Multi-step (`list_windows` + `remember_preference`): **COMPLETED in `1,804.7 ms`** (`5.6 ms` local tools!).
  - Screen vision (`Groq` → `Gemini`): **COMPLETED in `6,174.8 ms`** (accurate desktop description).
  - Safety refusal (`delete all files`): **0 tool calls**, refused safely in **`1,594.6 ms`**.

### Global Hotkey (`Ctrl+Alt+Space`), Floating ATLAS Pill, Instant App Cache & Silence Gate (2026-12-25)
- Measured root cause of slow `open whatsapp`: uncached `Get-StartApps` took **`4,793.0 ms`** (`1,611.5 ms` subsequent cold) on every call!
  - Added 10-min thread-safe cache + background pre-warm (`warm_app_catalog()`) in `src/freefall/tools/windows_ops.py` → warm lookup **`0.012 ms`** (fixed missing `global _app_cache` caught by test).
- Added silence gate (`rms_dbfs(pcm) < -48.0`) in `src/freefall/desktop/service.py` to stop Groq Whisper hallucinating `"Thank you."` on quiet audio/silence.
- Renamed active recording button from `"Send"` → `"Finish"` in `src/freefall/desktop/static/app.js` (removes duplicate `"Send"` buttons).
- Added **`src/freefall/desktop/hotkey.py`** (`GlobalHotkey` via Win32 `RegisterHotKey` for **`Ctrl+Alt+Space`** — works from WhatsApp, Chrome, VS Code, or Desktop even when the browser is minimized/closed!).
- Added **`src/freefall/desktop/overlay.py`** (`FloatingPill`, stdlib `tkinter`, always-on-top dark pill showing `Listening…`, `Transcribing…`, reply, or error — zero extra deps, never hidden automation!).
- Wired both into `run_server()` in `src/freefall/desktop/app.py`.
- Verified `pytest -v tests/test_desktop_voice.py tests/test_desktop_app.py tests/test_windows_ops.py tests/test_agent_core.py`: **17 passed, 0 failed in 2.52 s**.

### Hands-Free Voice Loop (`EnergyVAD` Auto-Endpoint + Multi-Turn) (2026-12-25)
- Implemented `src/freefall/audio/handsfree.py` (`HandsFreeVoiceLoop`) reusing Freefall's own `EnergyVAD` (`hangover_ms=650`, `noise_escape_ms=750`, `-45 dBFS` speech floor, post-reply cooldown/echo guard).
- Wired **`Ctrl+Alt+Space`** (`app.py`) and browser **Mic** button (`app.js`) to the SAME continuous hands-free loop:
  - Press **ONCE** → stays live with visible floating pill (`Listening…` → `Hearing you…` → `Thinking…` → reply → **auto-resumes `Listening…`**!).
  - NO second press to transcribe/send, NO restarting after every command!
  - Press **`Ctrl+Alt+Space`** again (or **Stop**) → ends immediately and hides the pill.
- Added `tests/test_handsfree.py` verifying **2 consecutive auto-endpointed turns with zero second `start()` call**.
- Verified `pytest -v tests/test_handsfree.py tests/test_desktop_voice.py tests/test_desktop_app.py tests/test_windows_ops.py tests/test_agent_core.py`: **18 passed, 0 failed in 5.37 s**.

### Computer-Use Loop (`ground_target_gemini` + Safe Tagged `SendInput` + File Finder) (2026-12-25)
- Built `src/freefall/desktop/computer_use.py` reusing Freefall's `WindowsBackend` (`OUR_TAG`, 15 ms/char pacing) and `typed_text.remember()`:
  - `ground_target_gemini()`: captures primary display (`1280px` q70), grounds UI elements with Gemini `gemini-3.1-flash-lite` (`thinkingLevel: minimal`, `norm1000` JSON), maps cleanly to display pixels. Verified live on `1920x1080`: `(960.0, 27.0)` at `0.9` confidence (`capture_ms=655.4`, `vision_ms=3338.4`).
  - `click_at()`, `type_text()`, `press_combo()`, `scroll_screen()`: gated by explicit opt-in **`Control: ON`** top-bar toggle (OFF by default).
  - Safety rules intact: always pauses in `TaskState.WAITING_FOR_APPROVAL` for risky element labels (send/delete/pay/sign-in/Hinglish), risky shortcuts (`alt+f4`, `ctrl+w`, `ctrl+q`, `shift+delete`, `ctrl+enter`), `type_on_screen` with `press_enter=True`, and refuses executable scripts (`.exe`/`.bat`/`.cmd`/`.ps1`/`.vbs`/`.msi`).
  - `find_local_files()` + `open_local_file()`: locates and opens files across `Desktop`, `Documents`, `Downloads`, and workspace.
- Wired all 6 new tools into `src/freefall/desktop/agent.py` (up to `MAX_STEPS=10` multi-step turns).
- Added **`Control: Off / ON`** confirmation toggle in the ATLAS top bar (`index.html`, `app.js`).
- Hardened `warm_app_catalog()` against `TimeoutExpired` warnings.
- Verified `pytest` across 7 suites (`test_computer_use`, `test_agent_core`, `test_handsfree`, `test_desktop_voice`, `test_desktop_app`, `test_windows_ops`, `test_protocol_spec`): **32 passed, 0 failed in 25.95 s**.

### Recording-Driven UX Fixes: Interactive Floating Pill, Inline Approval & `close_app` (2026-12-25)
- Diagnosed user screen recording (`Screen_Recording_2026-12-25_005233.mp4`): hands-free voice + Groq Whisper + `AgentCore` worked inside WhatsApp, but closing WhatsApp failed UX because `allow_desktop_control` defaulted to `False`, `FloatingPill` truncated replies at 120 chars with no buttons, `_wait_for_approval` never notified the pill, and a stale `8787` process competed for `Ctrl+Alt+Space`.
- Fixes applied:
  - `src/freefall/desktop/overlay.py`: raised `MAX_PILL_CHARS` (`120` → `320` with clean ellipsis), widened wraplength (`460` → `560 px`), added pinned inline **`Approve` / `Deny`** (`approval`) and **`Enable Control` / `Dismiss`** (`control_off`) buttons, prevented transient `listening`/`speech`/`ok` ticks from wiping pinned prompts, and added `DEFAULT_REPLY_HOLD_S = 4.5` so replies stay readable before reverting to `Listening…`.
  - `src/freefall/tools/windows_ops.py`: added graceful `close_window()` (`WM_CLOSE`, refuses empty/missing/ambiguous matches, never force-kills).
  - `src/freefall/desktop/agent.py`: exposed `close_app` in `MEDIUM_RISK_TOOLS` (always asks explicit Approve/Deny — does NOT require Desktop Control ON) and added `on_control_required` callback when a desktop-control tool is blocked.
  - `src/freefall/desktop/service.py` + `src/freefall/desktop/app.py`: wired `_overlay_listener`, approval prompts, `control_off` prompts, and thread-safe `call_soon_threadsafe` pill button handlers directly to `FloatingPill`.
  - Stopped stale `8787` Python processes (PIDs `31084`/`35716`) and restarted a single clean ATLAS server on port `8788`.
- Added 3 unit tests in `tests/test_computer_use.py`; verified `pytest` across 7 suites: **35 passed, 0 failed in 7.56 s**.
- Follow-up bug caught from live screenshot (`control_off` pill stayed visible after clicking `Enable Control` because `PINNED_STATES` ignored the button's own `"ok"` confirmation): added `force=True` on `FloatingPill.show()` and immediate visual transition on `Approve`/`Deny`/`Enable Control`/`Dismiss` clicks in `overlay.py` + `app.py` (`13/13` tests passed).
- Live Groq HTTP `429` rate-limit + game-launch fix (2026-12-25):
  - `src/freefall/desktop/agent.py`: added automatic cooldown + fallback chain on HTTP `429`/`503` (`openai/gpt-oss-120b` → `qwen/qwen3.8-27b` → `openai/gpt-oss-20b` → Gemini `gemini-3.1-flash-lite` OpenAI-compat endpoint, verified `HTTP 200` with tool calls).
  - `src/freefall/desktop/agent.py` + `computer_use.py`: `open_file` on executables now pops up the inline **`Approve` / `Deny`** prompt on the floating pill (launches only when explicitly approved via `allow_executable=True`), and `find_local_files` now includes `C:\Games` and `D:\games` when present.
  - `src/freefall/desktop/service.py`: wrapped `agent.run()` in `try/except Exception` so rate-limit/network errors call `task.fail()` cleanly instead of leaving a task stuck in `PLANNING`.
  - `src/freefall/audio/handsfree.py`: raised error pill clip from `100` → `280` chars.
- Chrome default browser & direct YouTube search fix (2026-12-25):
  - `src/freefall/tools/windows_ops.py`: added `_find_chrome_exe()` (detected `C:\Program Files (x86)\Google\Chrome\Application\chrome.exe`), defaulted `open_url()` and `search_web_browser()` to Google Chrome (explicit `edge`/`firefox` still supported), and added `search_youtube()`.
  - `src/freefall/desktop/agent.py`: exposed `search_youtube` tool, removed misleading prompt wording that caused the LLM to parrot `"Enable Control"` without calling a tool, and requested plain-text replies (no markdown `**bold**`).
  - `src/freefall/desktop/service.py`: added fast local `_YOUTUBE_SEARCH_RE` routing straight to Chrome.
  - `src/freefall/desktop/static/app.js`: clear `401` message prompting `Ctrl+R` when a stale browser tab hits a restarted server.
- Window Switch, inline Control toggle & Chrome UI launch fix (2026-12-25):
  - `src/freefall/tools/windows_ops.py`: added Win32 `AttachThreadInput` + `BringWindowToTop` + `SetForegroundWindow` in `_focus_hwnd()` (bypasses Windows 11 Focus Stealing Prevention) and exact `hwnd` lookup in `switch_window()`.
  - `src/freefall/desktop/app.py`: `/api/windows/switch` now accepts `hwnd`; `run_server(open_browser=True)` launches **Google Chrome** directly instead of Firefox.
  - `src/freefall/desktop/static/app.js` + `styles.css`: replaced browser `window.confirm()` on `Control: Off` with a reliable two-click inline confirmation (`Click again: Enable Control`), added `try/catch` + `Switched` feedback to `Switch` buttons, and added `.card.card-row { flex-direction: row; }` for proper row alignment.
  - `src/freefall/desktop/overlay.py`: set `root.title("ATLAS Pill")` instead of `"tk"`.
- Smart YouTube playback, single-tab rule, sharper STT & faster voice latency (2026-12-25):
  - `src/freefall/tools/windows_ops.py`: added `clean_youtube_query()` (strips filler like `"youtube.com in and play"` → `"Star Wars song"`) and `play_youtube()` (fetches top `videoId` directly to open `watch?v=...` in Chrome with zero extra clicks/tabs).
  - `src/freefall/desktop/agent.py`: switched default planner from `openai/gpt-oss-120b` (`407 ms`, frequent `429`) → **`qwen/qwen3.8-27b`** (`322 ms` measured, higher headroom), added `play_youtube` tool, and forbade calling multiple browser tools per request.
  - `src/freefall/desktop/service.py`: added `_PLAY_YOUTUBE_RE` local fast path (**zero LLM call**) and `STT_VOCAB_PROMPT` passed to Groq/OpenAI Whisper (`temperature="0"` in `src/freefall/audio/stt.py`) for clearer recognition of app/command names.
  - `src/freefall/audio/handsfree.py`: tightened `hangover_ms` (`650` → `450 ms`) and `POST_REPLY_COOLDOWN_S` (`0.6` → `0.35 s`) for faster response turnaround.
- STT HTTP `429` RPD fallback & tighter noise gate (2026-12-25):
  - `src/freefall/desktop/service.py`: hit Groq `whisper-large-v3-turbo` 100/day free RPD limit; added automatic 300 s cooldown + fallback chain (`groq:whisper-large-v3-turbo` → `groq:whisper-large-v3` → `gemini:gemini-3.1-flash-lite`) via `_transcribe_with_fallback()`, and raised silence gate (`-48` → `-42 dBFS`).
  - `src/freefall/audio/handsfree.py`: raised `MIN_SPEECH_DB` (`-45` → `-38 dBFS`), `MIN_UTTERANCE_BYTES` (`0.25 s` → `0.45 s`), and `start_ms` (`90` → `150 ms`) so background music/clicks stop wasting daily STT quota.
- Safe LOW-risk Windows media & volume controls (2026-12-25):
  - Added `media_control()` in `src/freefall/tools/windows_ops.py` (`VK_MEDIA_PLAY_PAUSE`, `STOP`, `NEXT`, `PREV`, `MUTE`, `VOLUME_UP`, `VOLUME_DOWN`), exposed as `media_control` tool in `agent.py`, and wired zero-LLM fast paths (`_MEDIA_PAUSE_RE`, `_MEDIA_NAV_RE`) in `service.py`.
  - Stopping/pausing music now executes instantly with zero approval popup and without closing tabs/apps, while keeping all upstream safety confirmations intact (`send`, `delete`, `pay`, `credentials`, `ctrl+w`/`alt+f4`, `close_app`, `.exe` launches).
- Normalized app matching, WhatsApp fast chat, one-step `type_into_field` & persisted `Control` toggle (2026-12-25):
  - `src/freefall/tools/windows_ops.py`: normalized app matching + aliases in `open_app()` so speech transcriptions like `"anti-gravity"` → `Antigravity` and `"vs code"` → `Visual Studio Code` resolve cleanly.
  - `src/freefall/desktop/computer_use.py`: added `open_chat_in_whatsapp()` (focuses WhatsApp Desktop or Chrome tab → `Ctrl+F` → clears → types contact → `ArrowDown` + `Enter`, never sends messages).
  - `src/freefall/desktop/agent.py`: added `open_whatsapp_chat` and one-step `type_into_field` (Vision ground + click + type; drafts with `press_enter=False` run smoothly once `Control: ON`, while `press_enter=True` / risky text always asks `Approve` / `Deny`).
  - `src/freefall/desktop/service.py`: persists explicit user `allow_desktop_control` toggle in `data_dir/desktop_prefs.json` (fresh install still defaults `False`) and added `Antigravity, Antigravity IDE` to `STT_VOCAB_PROMPT`.
- Cross-provider Groq → Gemini `thought_signature` HTTP 400 fix (2026-12-25):
  - `src/freefall/desktop/agent.py`: added `_sanitize_messages_for_gemini()` to flatten unsigned Groq/OpenAI `assistant.tool_calls` + `tool` messages into plain-text summary turns before falling back to Gemini `gemini-3.1-flash-lite` (preserving all real tool results without triggering `HTTP 400 missing thought_signature`), plus `"reasoning_effort": "minimal"` (`2,580 ms` live vs timeout).
  - `src/freefall/audio/handsfree.py`: replies starting with `"Error:"` now emit pill state `"error"` (red dot) instead of `"ok"` (green dot).
- Hands-free voice Approve / Deny during pending approvals (2026-12-25):
  - `src/freefall/audio/handsfree.py`: refactored `_run()` so turns execute in a concurrent `asyncio.Task` while a dedicated approval VAD listens for short replies (`MIN_APPROVAL_BYTES = 0.25 s`) whenever `is_waiting_approval()` is `True`.
  - `src/freefall/desktop/service.py`: added strict `parse_voice_approval()` (exact normalized phrases in English/Hinglish; ambiguous text returns `None`), `_handle_voice_approval()`, click-to-talk approval check in `transcribe_pcm()`, and pill prompt hint `(say 'Approve' or 'Deny')`.
  - Added tests in `tests/test_handsfree.py` and `tests/test_computer_use.py` (**33 passed, 0 failed in 7.07 s**).
- Standalone detached background launch outside Antigravity IDE (2026-12-25):
  - `src/freefall/desktop/__main__.py`: redirected `sys.stdout`/`sys.stderr` to `os.devnull` when `None` so `pythonw.exe` (windowless mode) runs `uvicorn` cleanly without crashing.
  - Updated `Start-ATLAS.cmd` (port `8788`, stops stale instances, launches windowless `pythonw.exe`) and added `Stop-ATLAS.cmd` for explicit 1-click exit.
  - Verified both keys persist outside Antigravity (`GEMINI_API_KEY` in Windows User Env, `GROQ_API_KEY` in Windows Credential Manager).
  - Launched detached via `Win32_Process.Create` (`PID 15376`/`21716`, parented outside Antigravity IDE): verified live `provider=groq-agent:qwen/qwen3.8-27b stt=groq:whisper-large-v3-turbo backend=native-rust hotkey=Ctrl+Alt+Space control=True`.
  - Added `Start-ATLAS-Background.cmd` (`--no-open`) and created user Startup shortcut `ATLAS.lnk` in `%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\` (`WindowStyle=7`) so `Ctrl+Alt+Space` is ready automatically on Windows sign-in.
- Voice approval reliability polish (2026-12-25):
  - `src/freefall/audio/handsfree.py`: gave approval listening a dedicated snappy VAD (`hangover_ms=300`, `max_utterance_s=3.5`, `start_ms=100`, `min_db=-40.0`) so background music can no longer stall `"Approve"`/`"Deny"`, and surfaced errors onto the pill instead of swallowing them silently.
  - `src/freefall/desktop/service.py`: added dedicated `_APPROVAL_STT_PROMPT` (`"Approve, Deny, Yes, No, Cancel, Go ahead, Stop."`), expanded safe natural phrasing (`"approve it"`, `"yes approve"`, `"deny it"`, `"no cancel"`, etc. — still rejects unrelated/ambiguous sentences), and echoed `Heard '...' — say 'Approve' or 'Deny'` on the pill when unrecognized words arrive.
- Voice sleep / wake / close ATLAS lifecycle (2026-12-25):
  - `src/freefall/desktop/service.py`, `overlay.py`, `app.py`: added visible amber **`paused`** state (`"stop"` / `"stop listening"` / `"sleep"` ignores non-wake speech with zero LLM calls and `-35 dBFS` floor), wake phrases (`"atlas"` / `"hey atlas"` / `"start"` / `"start listening"` / `"wake up"`), and approval-gated exit phrases (`"close atlas"` / `"exit atlas"` / `"quit atlas"` / `"shut down atlas"` → `Approve` / `Deny` → clean exit).
  - Added `test_voice_sleep_wake_and_close_atlas_approval` in `tests/test_desktop_voice.py`.
- Measured latency diagnosis & 55% prompt-token compaction (2026-12-25):
  - Real live measurements showed Groq daily limits hit on `whisper-large-v3-turbo` (`802 ms` `429`), `whisper-large-v3` (`757 ms` `429`), `gpt-oss-120b` (`578 ms` `429`), `gpt-oss-20b` (`1,787 ms` `429`), and `qwen/qwen3.8-27b` (`TPD 197,988/200,000`, `904 ms` `429` at `3,065` tokens/call).
  - Compacted `SYSTEM_PROMPT` (`2,602` → `800` chars) and `TOOL_SCHEMAS` (`8,790` → `5,368` chars, **all 23 tools & safety gates intact**, `-291` lines) → **`3,065` → `1,386` prompt tokens/call (`-55%`)**; real Gemini `gemini-3.1-flash-lite` compact tool call measured **`2,057 ms`**.
  - `agent.py` and `service.py` now parse Groq's exact `try again in XmYs` / `RPD` wait times (up to `3,600 s`) so rate-limited models are skipped in `0 ms` instead of wasting `~4.8 s` per command.
  - `windows_ops.py`: `switch_window()` and `close_window()` now prefer the active foreground window when multiple windows share a title (avoids wasted retry + double approval).
  - Verified `pytest` across 6 suites: **34 passed, 0 failed in 6.93 s**.
- Wake-from-pause fix (2026-12-25):
  - Caught live bug where `last_overlay_state` became `"speech"` before `_VOICE_WAKE_RE` fired, causing `app.py` to pass `force=False` so `overlay.py` stayed permanently stuck on `"Paused"`.
  - Fixed by passing explicit `force=True` from `service._emit_overlay()` on wake (simplified `app.py` handler to 7 lines), adding `is_paused` + `MIN_WAKE_BYTES = 0.22 s` in `handsfree.py` (suppresses `"speech"`/`"thinking"` flicker while paused and catches short `"Start"`/`"ATLAS"`), and handling phonetic near-misses (`"at last"`, `"atlast"`).
- Second latency pass: inline open-windows context & zero-LLM focus/close paths (2026-12-25):
  - Real live benchmark showed all 3 Groq chat models exhausted (`qwen/qwen3.8-27b` `1,227 ms` `429`, `gpt-oss-120b` `2,562 ms` `429`, `gpt-oss-20b` `1,320 ms` `429`) while compact Gemini `gemini-3.1-flash-lite` responded in **`1,894–1,919 ms`**.
  - `src/freefall/desktop/agent.py`: injected compact untrusted-fenced open-window titles into `run()` context (eliminates extra `list_windows` round-trip!) and tightened Gemini fallback timeout (`30 s` → `12 s`).
  - `src/freefall/desktop/service.py` + `windows_ops.py`: added zero-LLM `_EXISTING_OPEN_RE` and approval-gated `_CLOSE_WIN_RE` fast paths (`~2 ms`) plus `hwnd` support in `close_window()`.
- Multi-model Gemini fallback chain (2026-12-25):
  - Live quota check showed `Groq qwen/qwen3.8-27b` (`rem_req=26`, `rem_tok=7,983`), `Gemini gemini-3.1-flash-lite`, `gemini-flash-lite-latest`, and `gemini-3-flash-preview` all `HTTP 200` (`gemini-2.5-*` returned `404`).
  - `src/freefall/desktop/agent.py`: added fallback across `gemini-3.1-flash-lite` → `gemini-flash-lite-latest` → `gemini-3-flash-preview` on `429`/`503` (90 s cap cooldown) and restarted detached `8788` so `qwen/qwen3.8-27b` is immediately active again (`14/14` tests passed).
- Offline zero-quota local STT installed on `D:` drive (2026-12-25):
  - Installed pinned `freefall[local-stt]` extra (`onnx-asr==0.13.0`, `onnxruntime==1.23.2`, `numpy==2.5.5`, etc.) into `.venv` via `uv` (`UV_CACHE_DIR=D:\dev\uv-cache`).
  - Downloaded and SHA-256 verified **`whisper:small`** to `D:\dev\freefall-models`.
  - Updated `src/freefall/desktop/service.py` (`_stt_candidates()`) to append `local_speech.downloaded()` automatically as a zero-quota fallback after cloud STT providers, and added `FREEFALL_MODELS_DIR=D:\dev\freefall-models` to `Start-ATLAS.cmd` and `Start-ATLAS-Background.cmd`.
- Mid-task voice cancel & faster in-app section navigation (2026-12-28):
  - Diagnosed stuck task `#20 [PLANNING] 'In Kuro go to payout option.'` which blocked new voice commands with `task #20 is still running; cancel it first`.
  - `src/freefall/desktop/service.py`: added `_CANCEL_TASK_RE` and `cancel_active_task_only()` so saying `"cancel"` / `"cancel task"` / `"stop task"` / `"abort"` while a task is running cancels it immediately **without** turning off hands-free listening (reused `HandsFreeVoiceLoop`'s mid-turn VAD via `is_waiting_approval=lambda: self._pending_approval is not None or self._has_active_task()`).
  - `src/freefall/desktop/agent.py`: clarified rule 4 in `SYSTEM_PROMPT` so in-app section/tab/button requests call `switch_window` (if needed) + `click_on_screen('<label>')` directly instead of searching window titles.
- Browser tab shortcuts & ATLAS self-check fast path (2026-12-28):
  - `src/freefall/desktop/agent.py`: updated `SYSTEM_PROMPT` with explicit Chrome tab controls (`press_key('ctrl+w')` to close current tab with approval, `ctrl+1`..`ctrl+9` / `ctrl+tab` to switch tabs), web research (`search_web`), and dashboard check.
  - `src/freefall/desktop/service.py`: added zero-LLM `_ATLAS_SELF_CHECK_RE` (*"is everything internally working fine"*, *"open your screen"*, *"check your status"*) that opens `http://127.0.0.1:8788/` in Chrome and reports live backend, control, STT, and last error status.
  - Updated rule 4 in `src/freefall/desktop/agent.py` so typing/sending chat messages inside any open app (including Antigravity IDE) calls `type_into_field(target, text, press_enter=...)` directly instead of refusing.
- Anti-hallucination guard for unexecuted actions (2026-12-28):
  - Inspected live task log and confirmed tasks `#12`/`#13` (`"Clicked 'Get started'."`), `#14` (`"Pasted the image."`), and `#15` (`"Muted the system audio."`) completed with **`actions=[]`** (zero tool calls!).
  - `src/freefall/desktop/agent.py`: added an action-claim check inside `AgentCore.run()` — if the model returns 0 tool calls while claiming an action succeeded (`clicked`, `pasted`, `closed`, `muted`, etc.), it retries once with an explicit correction prompt, and if it still calls 0 tools, fails honestly instead of reporting fake success.
  - Added `test_agent_rejects_hallucinated_action_without_tool_call` in `tests/test_computer_use.py`.
- Zero-LLM multi-window switching (`switch_other_window`) (2026-12-28):
  - `src/freefall/tools/windows_ops.py`: added `switch_other_window(query)` to cycle to a different open window matching `query` (skips the current foreground `hwnd` — works for dual Antigravity IDE, Chrome, VS Code, or File Explorer windows).
  - `src/freefall/desktop/service.py`: added `_OTHER_WINDOW_RE` fast path (*"switch to another tab/window/screen of antigravity"*, *"open the other window of chrome"*, etc.) with phonetic `"anti-gravity"` → `"antigravity"` normalization.
  - Added `test_switch_other_window_skips_foreground` in `tests/test_windows_ops.py`.
- ATLAS upgrades: UIA-first clicking, post-action verification & web research tool (2026-12-28):
  - `src/freefall/desktop/uia_fast.py`: added zero-extra-dep Windows UI Automation (`UIAutomationClient`) element lookup on the foreground window (`found: False` fallback to Gemini Vision).
  - `src/freefall/desktop/computer_use.py`: added `screen_fingerprint()` (tiny `320px` q40 SHA-256) and `verify_screen_changed()` so every `click_on_screen` reports whether the screen actually changed.
  - `src/freefall/tools/web_research.py`: added `research_web()` + `parse_ddg_lite()` (untrusted-data fenced, HTML/script stripped). Note: DuckDuckGo Lite returned `ConnectTimeout` on this network during live probe (13.3 s), so parser/fallback behavior is unit-tested cleanly.
  - Wired all three into `src/freefall/desktop/agent.py` and added `tests/test_atlas_upgrades.py`.
- Pill markdown cleanup & `Open full reply` button (2026-12-28):
  - `src/freefall/desktop/overlay.py`: added `strip_markdown_for_pill()` to strip `**bold**`, headings, backticks, and markdown table separators (`|---|`) so long replies read cleanly in the pill, plus an inline **`Open full reply`** button whenever a reply is truncated with `…`.
  - `src/freefall/desktop/app.py`: wired `on_open_dashboard` to open `http://127.0.0.1:8788/` in Google Chrome.
  - Added `test_pill_strips_markdown_and_tables` in `tests/test_computer_use.py`.
- Hard 1-tab-per-request guard & voice `"show full reply"` fast path (2026-12-28):
  - `src/freefall/desktop/agent.py`: capped browser-opening tool calls (`open_url`, `search_web`, `search_youtube`, `play_youtube`) to **1 per run** so duplicate Chrome tabs can never open for a single query.
  - `src/freefall/desktop/service.py`: added zero-LLM `_OPEN_FULL_REPLY_RE` (*"show full reply"*, *"open full reply"*, *"full answer"*, *"open reply"*, etc.) to open `http://127.0.0.1:8788/` in Chrome directly.
  - Added `test_agent_opens_at_most_one_browser_tab_per_run` in `tests/test_atlas_upgrades.py`.
- Short-term history cap & instant greeting fast path (2026-12-28):
  - `src/freefall/desktop/agent.py`: capped injected short-term history to the last 4 turns at `240` chars each so one long itinerary never hijacks subsequent commands.
  - `src/freefall/desktop/service.py`: added zero-LLM `_GREETING_RE` (*"hi"*, *"hello"*, *"hey"*, *"how are you"*, etc.) for instant replies with no LLM call.
- Context Intelligence & Intent Resolution Upgrade (2026-12-28):
  - Root cause fixed: `"Play the current video."` missed `_MEDIA_PAUSE_RE` and fell into greedy `_PLAY_YOUTUBE_RE`, opening a new Chrome tab searching YouTube for `"the current video"`.
  - Added `src/freefall/desktop/context.py` (`ContextEngine`, `DesktopContext`, `BrowserContext`, `RecentTarget`): on-demand, TTL-cached (`1.5 s`) desktop/browser/active-tab/media-window snapshots plus `120 s` target continuity with `invalidate()`.
  - Added `src/freefall/desktop/intent.py` (`resolve_intent`, `ResolvedIntent`): deterministic `< 1 ms` intent & reference resolver (`this`/`that`/`it`/`current`) handling `media_resume`, `media_pause`, `ambiguous_media`, `browser_back`, `browser_forward`, `browser_refresh`, `browser_close_tab` (approval-gated), `browser_scroll`, and `window_close_current` (approval-gated), plus structured `to_log_dict()` observability.
  - Wired into `src/freefall/desktop/service.py` (with post-action `verify_screen_changed()` feedback and `last_intent` in `/api/status`) and reused by `src/freefall/desktop/agent.py`.
  - Added `tests/test_context_intelligence.py` (**8 tests** covering resume vs search, follow-up continuity, ambiguity, browser-only guards, approvals, caching, and unchanged-screen reporting).
- Platform upgrades: live news/research, Chrome CDP, Win32 system tray & LAN Android bridge (2026-12-28):
  - `src/freefall/tools/web_research.py`: added verified live **Google News RSS** (`fetch_google_news`, `parse_rss_items`) + compliant **Wikipedia REST summary** fallback (zero API key, zero quota). Verified live on `"today's news"`, `"Sikkim trip"`, and `wiki:Sikkim` (all `OK=True`).
  - `src/freefall/desktop/cdp.py`: added loopback-only Chrome DevTools Protocol adapter (reusing pinned `httpx` + `websockets`) with `list_tabs()`, `get_media_state()`, `set_media_playing()` (real DOM `paused` verification), `extract_page_text()` (untrusted-data fenced), and `launch_chrome_cdp()`. Wired into `service.py` (media resume/pause prefers verified CDP DOM when available) and `agent.py` (`read_open_browser_page`).
  - `src/freefall/desktop/tray.py`: added zero-dep native Win32 `Shell_NotifyIconW` system tray icon with right-click menu (*Open Dashboard*, *Toggle Voice*, *Toggle Desktop Control*, *Exit ATLAS*) and wired into `app.py`.
  - `src/freefall/server/lan_bridge.py`: added opt-in token-authenticated LAN bridge (`/lan/ping`, `/lan/pair`, `/lan/status`, `/lan/command`, `/lan/cancel`) backed by `PairingRegistry` (401 without paired bearer token, instant revoke, never leaks keys). Off by default; Android APK compilation still requires Android SDK on `D:\dev\android`.
  - Added `tests/test_platform_upgrades.py`.
- Dedicated organized Full View Reader (`/view`) & voice phrase fix (2026-12-28):
  - Expanded `_OPEN_FULL_REPLY_RE` in `src/freefall/desktop/service.py` to match `"open in full view"`, `"show in full view"`, `"open full view"`, `"expand this"`, `"show details"`, etc. (pointing directly to `http://127.0.0.1:8788/view` in Chrome).
  - Built editorial XSS-safe (zero `innerHTML` for dynamic content) Full View Reader (`src/freefall/desktop/static/view.{html,css,js}`) with proper headings, aligned tables, lists, safe `https://` links, optional Wikipedia hero thumbnail (`fetch_wikipedia_summary` returns `image_url`), structured **Sources & Headlines** cards, copy button, light/dark toggle, and live auto-refresh.
  - Added `/view` and token-protected `/api/latest_view` in `src/freefall/desktop/app.py`, saved `last_research` in `agent.py`, and redirected the pill's **`Open full reply`** button straight to `/view`.
  - Added `test_full_view_route_auth_and_voice_phrases` in `tests/test_platform_upgrades.py`.
- Wake-from-pause & `"So full reply"` polish (2026-12-28):
  - Diagnosed live `hf: "error"` with blank `hf_text` right after `#3 'stop'`; `whisper:small` cold load also measured `24.4 s` on CPU.
  - `src/freefall/audio/handsfree.py`: kept paused state intact after empty/errored wake checks (never overwrites with `"Listening…"` or blank `"error"`), lowered wake floor (`-35` → `-40 dBFS`), and surfaced `type(exc).__name__` when an exception string is empty.
  - `src/freefall/desktop/service.py`: lowered wake floor (`-40 dBFS`), widened `_VOICE_WAKE_RE` (`atlast`/`at last`/`adlas`/`atlis`/`start now`/`atlas wake up`), and added `"so"` phonetic variant to `_OPEN_FULL_REPLY_RE` (caught live from `#2 'So full reply.'`).
- Task cancellation deadlock fix (2026-12-29):
  - Diagnosed stuck task `#9 [WAITING_FOR_APPROVAL]` (`ctrl+w`) blocking subsequent commands with `task #9 is still running; cancel it first` while `hf: "error"`.
  - `src/freefall/desktop/service.py`: checked `_CANCEL_TASK_RE` at the very top of both `submit_command()` and `start_command_async()` (always cancels instead of raising), added `_cleanup_stale_active_task()` for orphaned/timed-out approvals, widened `_CANCEL_TASK_RE` (`forget it`, `never mind`, `skip it`, etc.), and emitted pill confirmation on cancel.
  - `src/freefall/desktop/overlay.py` + `app.py`: added inline **`Cancel Task`** button on any `"still running"` error pill wired directly to `cancel_active_task_only()`.
  - Added `test_cancel_command_and_orphaned_approval_auto_cleanup` in `tests/test_context_intelligence.py`.
- Media clause intent fix, STT prompt tuning & `"Playing ..."` anti-hallucination (2026-12-29):
  - Inspected live task log showing `#6 'Play the current song which is on crone tap.'` opened a YouTube search literally for that phrase, `#10 'resume this song which is on youtube'` failed, `#5/#7/#8` misheard `"Play the song"` as `"Ladies on"` / `"Let the song"`, and `#7/#9` hallucinated `Playing "..."` with `actions=[]`.
  - `src/freefall/desktop/intent.py`: added trailing context-clause support (`_CTX_TAIL`: `"which is on Chrome tab"`, `"in Chrome"`, `"which is on youtube"`, etc.) to `_RESUME_CURRENT_MEDIA_RE` and `_PAUSE_CURRENT_MEDIA_RE`.
  - `src/freefall/desktop/service.py`: guarded `_PLAY_YOUTUBE_RE` against literal `"current song"` / `"chrome tab"` / `"crone tap"` queries and added `"Play the song, Pause the song, Resume the song, Chrome tab"` to `STT_VOCAB_PROMPT`.
  - `src/freefall/desktop/agent.py`: extended anti-hallucination check to catch `Playing "..."` / `I've started playing` claims with 0 tool calls.
- Structural anti-hallucination upgrade (`tool_choice="required"`) & `"Play the next song"` fix (2026-12-29):
  - Inspected live task log: `#2 'Twist to Firefox.' -> 'Switching to Firefox.' | actions=[]` slipped past past-tense guard, and `#1 'Play the next song.'` opened a YouTube search literally for `"the next song"`.
  - `src/freefall/desktop/agent.py`: caught **both** past-tense and present-continuous action claims (`switching`, `opening`, `closing`, `playing`, `clicking`, `pasting`, etc.) with 0 tool calls, and retried with **`tool_choice="required"`** at the API level (Groq + Gemini) so the model must emit a real tool call or fail honestly.
  - `src/freefall/desktop/service.py`: extended `_MEDIA_NAV_RE` to match `"Play the next song"` / `"Play the previous song"`, guarded `_PLAY_YOUTUBE_RE` against `"next song"` / `"previous song"`, and added Firefox/Switch phrases to `STT_VOCAB_PROMPT`.
  - Added regression tests in `tests/test_computer_use.py` and `tests/test_context_intelligence.py`.
- In-place current-tab navigation, window-name cleanup & `"ATLAS"` barge-in while thinking (2026-12-29):
  - Inspected live task log: `#80-#82 'Switch back to Chrome window.'` failed because filler wasn't stripped (`'back to Chrome window'`), and `#79 'Now search the song on this current tab, Akhiyaan Gulaab.'` opened a new Chrome tab.
  - `src/freefall/tools/windows_ops.py`: added `clean_window_query()` (`'back to Chrome window'` → `'Chrome'`) and allowed single-app disambiguation in `switch_window()` (top Z-order window, skipping `ATLAS Pill`).
  - `src/freefall/desktop/computer_use.py` + `agent.py` + `service.py`: added `navigate_current_tab(url)` (`Ctrl+L` → safe `http(s)` URL → `Enter` + screen-change check), `current_tab` parameter on browser tools, and `_SEARCH_CURRENT_TAB_RE` fast path (navigates active YouTube/Chrome tab in-place!).
  - `src/freefall/desktop/service.py`: saying **`"ATLAS"`** / **`"Hey ATLAS"`** / **`"Start"`** while a task is `Thinking…` now **interrupts/cancels** it immediately and switches back to **`Listening…`**.
  - Added 2 regression tests in `tests/test_context_intelligence.py`.
- Premature-endpointing & `"ATLAS, <command>"` prefix fix (2026-12-29):
  - Diagnosed live tasks `#2-#4` showing repeated standalone `'Atlas' -> 'Listening resumed'` cuts because `hangover_ms=450` ended utterances during natural breathing pauses and wake acks drained queued audio.
  - `src/freefall/audio/handsfree.py` + `service.py`: raised `hangover_ms` (`450` → **`850 ms`**) and `noise_escape_ms` (`750` → **`1,200 ms`**), lowered `POST_REPLY_COOLDOWN_S` (`0.35` → **`0.25 s`**), stopped draining queued audio after wake acks, and added `_LEADING_WAKE_PREFIX_RE` so `"ATLAS, <command>"` wakes and executes in one turn.
  - Added `test_leading_atlas_prefix_executes_command_immediately` in `tests/test_desktop_voice.py`.
- `"ATLAS"` mid-thinking barge-in & turn-cancellation fix (2026-12-29):
  - Root causes fixed: (1) `_handle_voice_approval()` unconditionally passed `_APPROVAL_STT_PROMPT` (`"Approve, Deny, Yes, No..."`) instead of a wake/interrupt prompt while thinking; (2) `is_waiting_approval` returned `False` while command 1 was still transcribing before `_active_task_id` was created; (3) `cancel_active_task_only()` only cancelled `_active_job` and never cancelled `HandsFreeVoiceLoop._turn_task`, leaving `_busy=True` so the mic stayed locked until the slow LLM finished; (4) `_run_approval` flashed a bogus `"click Approve/Deny"` pill on STT errors during thinking; (5) `"ATLAS, <command>"` while thinking wasn't matched.
  - `src/freefall/audio/handsfree.py`: added `is_busy`, `interrupt_turn()` (cancels `_turn_task`, resets `_busy`/`_paused_until`), `replace_turn()`, task-identity guard in `_run_turn` `finally:`, and removed non-approval `"click Approve/Deny"` error emit in `_run_approval`.
  - `src/freefall/desktop/service.py`: added `_INTERRUPT_STT_PROMPT`, kept interrupt VAD active whenever `not self.voice_paused`, wired `interrupt_turn()` into `cancel_active_task_only()`, handled STT errors cleanly when `pending is None`, and supported both bare `"ATLAS"` (interrupt & unlock) and `"ATLAS, <command>"` (interrupt & run immediately) during thinking.
  - Added `test_handsfree_interrupt_while_thinking_cancels_turn_and_unlocks` and `test_voice_atlas_interrupts_thinking_uses_interrupt_prompt_and_replaces_turn`; verified **`44 passed, 0 failed in 8.29 s`**.
- ATLAS rebranding & `.gradle/` cleanup (2026-12-29):
  - Replaced upstream Freefall/Skydive README with a personal **ATLAS** [README.md](../README.md) (no Freefall logo/sponsor/Skydive text).
  - Updated branding across `AGENTS.md`, `Start-ATLAS.cmd`, `src/freefall/desktop/` (`__init__.py`, `__main__.py`, `service.py`, `overlay.py`, `computer_use.py`, `static/index.html`, `static/app.js`), `src/freefall/audio/handsfree.py`, `src/freefall/tools/web_research.py` (`USER_AGENT`), `clients/android/README.md`, `docs/VOICE.md`, `docs/ARCHITECTURE.md`, and ATLAS test docstrings.
  - Renamed `tests/test_skydive_upgrades.py` → `tests/test_atlas_upgrades.py`.
  - Added `.gradle/` and `clients/android/.gradle/` to `.gitignore` and untracked cached Gradle files.
  - Preserved internal compatibility names (`src/freefall/`, `protocol/freefall-protocol.v1.json`, `FREEFALL_WINDOWS_BIN`, `FREEFALL_MODELS_DIR`, `Freefall/<key>` Credential Manager namespace) and `LICENSE` attribution so nothing breaks.
- Visual README upgrade (2026-12-29):
  - Added 3 crisp dark-mode vector SVG visuals under `assets/atlas/` (`atlas-hero-banner.svg`, `atlas-voice-flow.svg`, `atlas-architecture.svg`; XML-validated) because `gemini-nano-banana-3` returned HTTP 503 capacity unavailable.
  - Redesigned [README.md](../README.md) with hero banner, status badges, 2×2 feature grid, voice-flow diagram, architecture diagram, and concise quick-start tables.
- Multimodal Perception-Action Loop, Warm UIA Worker & Target Verification (2026-12-29):
  - Root cause diagnosed from live Discord window (`'Admin board | CollectiveX - Discord'`): `AgentCore` only received window titles (blind by default), cold `powershell.exe` UIA truncated at 800 layout panes, and `verify_screen_changed()` hashed the whole display (fooled by video/speaking animations).
  - `src/freefall/desktop/uia_fast.py`: replaced cold spawns with a warm resident `UIAWorker` (JSON-lines over stdin/stdout, never interpolates user text into code), native C++ `OrCondition` filtering interactive controls only, optional `hwnd` targeting, `TogglePattern`/`SelectionItemPattern` extraction, `dump_ui_elements()`, `element_state_at(x, y)`, and `diff_element_state()`. Verified **live** on Discord: found all 69 interactive controls including `[33] Button 'Disconnect'`, `[35] Button 'Mute' (toggle='Off')`, `[37] Button 'Deafen'`, `[46] Share Your Screen` (`DUMP2` warm: **`354.6 ms`**, `POINT`: **`101.5 ms`**).
  - `src/freefall/desktop/computer_use.py`: added `capture_region_gray()`, `mean_patch_diff()`, `verify_region_changed()` (local crop diff around clicked control ignoring unrelated animations), and single-call multimodal `act_on_screen_gemini()` (sends resized screenshot + numbered UIA controls in one Vision round-trip).
  - `src/freefall/desktop/agent.py` + `service.py`: added `click_element_id(id)` (zero Vision call, clicks exact live UIA control), `act_on_screen(goal)` (single-call Vision+UIA semantic action), shared `_click_and_verify()` (UIA state + local crop verification + full risky-label approval gates), live interactive UIA injection on `run()` and `switch_window()` (`max_elements=75, max_items=70, timeout_s=4.5`), background warmup, and clean shutdown.
  - Added 4 regression tests in `tests/test_atlas_upgrades.py` (including Discord `"Mute"` `Off` → `"Unmute"` `On` verification and unchanged-control honest reporting).
  - Verified **`79 passed, 0 failed in 77.44 s`** across 11 suites.
- Rate-limit waterfall, token bloat, modal refresh & fast `"ATLAS"` barge-in fix (2026-12-29):
  - Live API probes diagnosed why turns sat on `"Thinking…"` and why `"ATLAS"` barge-in stalled: BOTH Groq STT models (`whisper-large-v3-turbo`, `whisper-large-v3`) hit `HTTP 429 RPD`, BOTH `qwen/qwen3.8-27b` and `openai/gpt-oss-120b` hit `HTTP 429`, `gemini-flash-lite-latest` timed out (`>8 s`), while `openai/gpt-oss-20b` (`1,717 ms`, `rem_tok=7,923`), `gemini-3-flash-preview` (`1,761 ms` chat / `2,159 ms` STT), and `gemini-3.1-flash-lite` (`2,604 ms` chat / `3,124 ms` STT) were live. Also, injecting 70 UIA controls into Step 0 blew past `gpt-oss-20b`'s 8k TPM budget, and `_handle_voice_approval` could fall back to 24 s CPU `whisper:small`.
  - `src/freefall/desktop/agent.py`: trimmed `SYSTEM_PROMPT` (`1,562` → ~`900` chars), stopped injecting 70 UIA controls into Groq's text prompt (loaded lazily inside `act_on_screen` for Gemini Vision instead!), reordered Gemini fallback (`gemini-3.1-flash-lite` → `gemini-3-flash-preview` → `gemini-flash-lite-latest`) with `read=8.0 s` timeout + 45 s timeout cooldown, cleared UI cache after `act_on_screen` so multi-step modals (e.g. Discord `Share Your Screen` → `Screens` → `Screen 1` → `Go Live`) re-scan fresh controls, and added `on_progress` pill updates per step.
  - `src/freefall/desktop/service.py`: added `cloud_only` + `per_provider_timeout_s=3.5` (overall `4.5 s` cap) to `_transcribe_with_fallback()` so `"ATLAS"` barge-in never stalls on CPU `whisper:small`, put `gemini:gemini-3-flash-preview` ahead of `gemini-flash-lite-latest`, and wired `on_progress` to the floating pill.
- Direct Vision+UIA fast path, password-manager blackout guard & CDP navigation (2026-12-29):
  - `src/freefall/desktop/service.py`: added `_DIRECT_SCREEN_ACTION_RE` + `_try_direct_screen_action()` routing unmistakable single-control UI commands (e.g. `"turn off the discord current channel joined mic"`) directly to 1-call `act_on_screen_gemini()` + `_click_and_verify()` (**skips Groq text-LLM hop completely**, **0 Groq TPM burned**; multi-step dialogs like `"share the entire screen"` stay in `AgentCore`).
  - `src/freefall/desktop/computer_use.py` + `agent.py`: added fail-closed `sensitive_window_active()` / `is_sensitive_title()` matching upstream password-manager & OS security windows (`1Password`, `Bitwarden`, `KeePassXC`, `LastPass`, `Credential Manager`, `Windows Security`, etc.) before **every** cloud screenshot capture (`describe_screen_gemini`, `ground_target_gemini`, `act_on_screen_gemini`).
  - `src/freefall/desktop/cdp.py` + `service.py`: added loopback-only `navigate_tab()` (`http`/`https` only), `go_history()`, and `reload_tab()`, wired into `browser_back`, `browser_forward`, `browser_refresh`, and `_SEARCH_CURRENT_TAB_RE` with automatic keyboard fallback when Chrome CDP isn't running.
  - Added 3 regression tests (`test_direct_screen_action_skips_groq_and_verifies_discord_mic`, `test_password_manager_blackout_blocks_all_cloud_captures`, `test_cdp_navigation_rejects_unsafe_urls_and_powers_back_refresh`).
- Real screenshot saving (`take_screenshot`) (2026-12-29):
  - Diagnosed that `describe_screen` only inspected pixels via Vision — there was no `take_screenshot` tool or fast path to save a PNG file.
  - Added `computer_use.save_screenshot()` (saves full-res PNG to `Pictures\Screenshots\ATLAS-Screenshot-YYYYMMDD-HHMMSS.png`, verifies non-empty file, fails closed on active password-manager/security windows), zero-LLM `_TAKE_SCREENSHOT_RE` fast path in `service.py` (with optional `"and open/show it"`), and `take_screenshot` tool in `agent.py`.
  - Added `test_save_screenshot_saves_png_and_respects_blackout`.
- Universal Computer Intelligence architecture (Phases A–D + F) (2026-12-30):
  - `src/freefall/tools/windows_ops.py`: added cached Win32 `QueryFullProcessImageNameW` process executable resolution (`exe_name`) to `WindowEntry`.
  - `src/freefall/desktop/context.py`: added `active_exe` and exe-first `infer_app_name()` so spoofed window titles (e.g. `"Discord - Google Chrome"`, `"discord.py - Visual Studio Code"`) are identified by real process executable.
  - `src/freefall/desktop/adapters/` (`base.py`, `generic.py`, `browser.py`, `explorer.py`, `vscode.py`, `registry.py`): reusable `AppAdapter` protocol with `GenericUIAdapter` fallback for **any** unfamiliar app plus `BrowserAdapter` (CDP DOM → UIA fallback), `ExplorerAdapter`, and `VSCodeAdapter`.
  - `src/freefall/desktop/uia_fast.py`: added `op="text"` + `read_window_text()` extracting visible non-password text (`IsPassword` skipped, `untrusted_data=True`).
  - `src/freefall/desktop/computer_use.py`: added secret-refusing, password-manager-blocked `read_clipboard()` and `write_clipboard()`.
  - `src/freefall/memory/store.py`: added separate `ui_hints` table (`record_ui_hint`, `list_ui_hints`, `delete_ui_hint`, `clear("ui_hint")`) strictly scoped by `app_exe`.
  - `src/freefall/desktop/agent.py`: wired `AdapterRegistry`, per-task fenced cross-app `_scratchpad`, and universal tools (`observe_app`, `read_active_app`, `clipboard_read`, `clipboard_write`, `scratchpad_save`, `scratchpad_get`, `save_ui_hint`).
  - Added `tests/test_universal_eval.py` evaluating unfamiliar apps, exe disambiguation, cross-app scratchpad/clipboard safety, scoped `ui_hint` memory, CDP→UIA fallback, and live Windows checks.
  - Real catches during testing: (1) added `gsk_` (Groq) token shape to `src/freefall/redact.py` (closes secret-scrub gap across logs, memory, scratchpad, and clipboard); (2) added `'antigravity ide.exe'` (with space, spotted live) to `context.py` and `adapters/vscode.py`; (3) added explicit empty-text note in `BrowserAdapter.read_text()` when CDP is off so planner pivots cleanly to Vision.
- Phase E — `service.py` pattern modularization & GitHub push (2026-12-30):
  - Pushed Universal Computer Intelligence upgrades (`a3e5429`, `SECRET_HITS=0`, 21 files).
  - Extracted voice/approval/fast-path regexes, STT prompts, `KNOWN_TARGET_APPS`, and `parse_voice_approval()` from `src/freefall/desktop/service.py` into `src/freefall/desktop/patterns.py` (`-122` lines in `service.py`, full re-exports for zero breakage).
- Background blackout masking, persistent cooldowns, 1-click CDP UI & descriptive tab-switch fix (2026-12-30):
  - `src/freefall/desktop/computer_use.py` + `agent.py`: added `visible_sensitive_rects()`, `mask_sensitive_regions()`, and `grab_safe_screen()` to paint solid black over any visible background password-manager / Windows Security window in screenshots & cloud Vision captures (foreground still fails closed).
  - `src/freefall/desktop/cooldowns.py` + `service.py` + `agent.py`: added persistent wall-clock `CooldownStore` (`provider_cooldowns.json`, never secrets) so restarts skip exhausted daily `429` models in `0 ms`.
  - `src/freefall/desktop/app.py` + `static/index.html` + `static/app.js`: added auth-protected `GET /api/browser/cdp`, `POST /api/browser/cdp/launch`, and **Browser DOM (Chrome CDP)** card in Settings.
  - `src/freefall/desktop/patterns.py` + `service.py` + `computer_use.py`: fixed screenshot bug where `"switch to tab in which song is playing"` was hijacked by `SWITCH_RE` → `windows_ops.switch_window()` instead of seeing Chrome's tab bar (`🔊` icon); added `DESCRIPTIVE_SWITCH_RE` guard, `LookupError` fall-through, and direct 1-call `act_on_screen` routing for `"switch to (the) tab ..."`.
  - Added 4 regression tests in `tests/test_universal_eval.py`.
- Live latency profiling & 9× Vision speedup (2026-12-30):
  - Measured every pipeline stage live: `ContextEngine` `20.3 ms`, `grab_safe_screen` `92.5 ms` warm (`831.8 ms` cold), `UIA dump` `1,763.5 ms`, `qwen/qwen3.8-27b` **`3,474 ms`** vs `openai/gpt-oss-120b` **`1,325 ms`**, `gemini-3.1-flash-lite` **`ReadTimeout` (`8,488 ms` chat / `25,102 ms` Vision!!)** vs `gemini-3-flash-preview` **`2,786 ms` total Vision (`2,541.2 ms` net, `ok=True`)**.
  - Switched `DEFAULT_GROQ_MODEL` → **`openai/gpt-oss-120b`** (`2.6×` faster), switched `DEFAULT_VISION_MODEL` & `DEFAULT_GROUND_MODEL` → **`gemini-3-flash-preview`** (`9×` faster, eliminates 25 s stalls), capped Vision `read=10.0 s`, and bounded UIA snapshot inside `_try_direct_screen_action` to `timeout_s=1.0` so slow Electron trees never stall Vision.
- Prompt compaction, parallel capture+UIA, Win32 ctypes clipboard & test-isolation fix (2026-12-30):
  - `src/freefall/desktop/agent.py`: compacted all 35 tool descriptions (`8,650` → `7,675` chars) and added `select_tools_for_query()` dynamic tool filtering — simple prompts dropped from **`2,437` → `1,360` est. tokens (`-44%`, `20` tools)** while preserving all 35 implementations & auto-attaching specialized groups (`clipboard`, `scratchpad`, `files`, `memory`, `whatsapp`, `youtube`, `cdp`).
  - `src/freefall/desktop/computer_use.py` + `agent.py` + `service.py`: added `pregrab_safe_screen()` + `warm_screen_capture()` and ran screenshot capture + bounded UIA dump **concurrently via `asyncio.gather()`** in both `act_on_screen` and `_try_direct_screen_action`.
  - `src/freefall/desktop/computer_use.py`: replaced both cold PowerShell clipboard `subprocess.run()` calls with stdlib Win32 `ctypes` (`OpenClipboard`/`GetClipboardData`/`SetClipboardData`), keeping password-manager blackout and secret refusal intact.
  - `src/freefall/desktop/service.py`: scoped `provider_cooldowns.json` to `Path(memory_path).parent` so unit tests never inherit live `~/.freefall` cooldowns (caught live when `test_desktop_voice.py` saw real Groq `429` cooldowns).
  - Deliberately kept `audio/early.py` strictly opt-in/local-only so cloud STT daily quota isn't doubled.
- Warm offline STT preload & live caption pill transparency (2026-12-30):
  - Diagnosed from live `provider_cooldowns.json` that ALL 5 cloud STT models (`groq:whisper-large-v3`, `groq:whisper-large-v3-turbo`, and all 3 Gemini models) hit `429` simultaneously while the brain itself was fast (`LOCAL_HI=2.9 ms`, `LIST_WIN=16.3 ms`, `CLIPBOARD=9.30 ms`, `AGENT_LLM=1,180.4 ms` on `openai/gpt-oss-20b`), forcing cold 24.4 s CPU `whisper:small` loads behind a generic `"Thinking…"` pill.
  - `src/freefall/desktop/service.py`: reused upstream `local_speech.preload()` in a background daemon thread at startup (skipped for `fake:`/`off` services), emitted distinct `"Transcribing…"` / `"Transcribing (offline)…"` pill states, and showed live transcript captions (`“<command>” — thinking…`) before execution.
  - `src/freefall/audio/handsfree.py`: changed initial post-VAD pill label from `"Thinking…"` → `"Transcribing…"`.
  - Added `test_transcribe_emits_offline_status_and_live_transcript_preview`.
- Opt-in Gemini 4 Live streaming voice & Android LAN client (2026-12-30):
  - Verified live `GEMINI_API_KEY` has full `bidiGenerateContent` access to `models/gemini-4-live` (`setupComplete` ACK received live!).
  - Added `src/freefall/desktop/live_voice.py` (`GeminiLiveVoiceSession`, reusing `src/freefall/providers/gemini_live.py` with zero new deps): full-duplex 16 kHz PCM16 mic → WebSocket → 24 kHz PCM16 playback with instant `START_OF_ACTIVITY_INTERRUPTS` barge-in queue clear, live input/output captions, and `execute_desktop_command` / `answer_approval` tools routed through ATLAS's existing safety gates.
  - Wired `POST /api/voice/live/start`, `POST /api/voice/live/stop`, and **Start Live Voice (Gemini 4)** button into `service.py`, `app.py`, `static/index.html`, and `static/app.js` (strictly opt-in, off by default).
  - Added `clients/android/app/src/main/java/run/freefall/atlas/net/AtlasLanClient.kt` (OkHttp client targeting `lan_bridge.py` with runtime Keystore bearer auth). Android SDK (`android-35`/`36`, Java 21) is installed, **but APK build was intentionally skipped because `C:` drive has only `0.16 GB` free** (`D:` has `68.38 GB` free — free space on `C:` or point Gradle/temp to `D:\dev\gradle` before building).
  - Added `tests/test_live_voice.py`.
- System Health Watchdog, remote phone Approve/Deny, verified `ui_hint` learning & Android UI wiring (2026-12-31):
  - `src/freefall/desktop/watchdog.py`: added zero-dep `SystemWatchdog` monitoring disk free space (`C:`/`D:`), pending approvals, rate-limit storms, and redacted recent errors.
  - `src/freefall/desktop/agent.py`: auto-persists verified per-app `ui_hint` entries in `MemoryStore` whenever `_click_and_verify()` confirms a real UIA state flip (scoped strictly by `app_exe`, never secrets, never modifies code) and records bounded redacted `recent_failures`.
  - `src/freefall/desktop/service.py` + `app.py` + `src/freefall/server/lan_bridge.py`: exposed auth-protected `/api/alerts`, `/api/alerts/{id}/ack`, `/lan/alerts`, and `/lan/approval` (remote Approve/Deny from paired Android phone).
  - `clients/android/.../AtlasLanClient.kt` + `AtlasApp.kt`: wired real OkHttp LAN pairing, command sending, task cancel, health alerts, and remote Approve/Deny UI.
  - Added `tests/test_watchdog_and_lan.py`.
- Natural voice Approve/Deny understanding & warm offline approval fallback (2026-12-31):
  - `src/freefall/desktop/patterns.py`: upgraded `parse_voice_approval()` from exact `frozenset` matching to intent-aware parsing (natural confirmations like `"yes close it"`, `"yes approved"`, `"do it"`, `"go for it"`, `"sounds good"`, `"you can close the tab"`, `"go ahead and close it"`, `"haan band kar do"`, and natural denials like `"no don't close it"`, `"wait"`, `"hold on"`, `"keep it open"`, `"never mind"`, `"skip it"`), while strictly preserving safety invariants (`?` questions, hedged words like `maybe`/`not sure`/`or`, >8-word unrelated sentences, and unknown commands return `None`; contradictory yes+deny returns `False`). Expanded `APPROVAL_STT_PROMPT`.
  - `src/freefall/desktop/service.py`: added `allow_warm_local=True` fallback in `_stt_candidates()`/`_handle_voice_approval()` so already-loaded offline Whisper handles voice approvals if all cloud STT models hit `429` (still skips cold 24 s loads when `_model is None`), raised approval STT timeout to `7.5 s` (keeping `4.5 s` for barge-in), and updated pill hints to `(say yes/do it or no/cancel)`.
  - `tests/test_computer_use.py` + `tests/test_desktop_voice.py`: expanded `test_parse_voice_approval_is_strict()` and added warm-local fallback check. Verified `test_computer_use.py`, `test_desktop_voice.py`, `test_handsfree.py`, `test_protocol_spec.py`: **35 passed, 1 warning in 19.52 s**.
- Self-voice/TTS natural command control, port consistency & warm `"ATLAS"` interrupt fallback (2026-12-31):
  - `src/freefall/audio/tts.py`: added `voices_info` op and `list_voice_profiles()` returning installed Windows SAPI voices with gender/culture (verified live: `Microsoft David Desktop` Male, `Microsoft Zira Desktop` Female).
  - `src/freefall/desktop/patterns.py`: added `TTS_CHANGE_VOICE_RE`, `TTS_STOP_SPEAK_RE`, `TTS_START_SPEAK_RE`, `TTS_SPEED_RE`, and `TTS_INFO_RE` so `"change your voice to female"`, `"switch to male voice"`, `"can u speak right now"`, `"please stop speaking"`, `"speak faster/slower"`, and `"what voices do you have"` control ATLAS's own speech instead of Googling Windows Narrator.
  - `src/freefall/desktop/service.py`: persisted `tts_enabled`/`tts_voice`/`tts_speed` in `desktop_prefs.json`, added word-boundary `select_voice_by_hint()` and `apply_voice_settings()` (never touches `allow_desktop_control`, credentials, or Windows system settings), kept `"stop speaking"` (TTS mute) distinct from `"stop listening"` (mic pause), replaced hardcoded `8788` dashboard URLs with `self.server_port`, and extended `allow_warm_local=True` (`timeout=7.5 s`) in `_handle_voice_approval()` to `"ATLAS"` wake/interrupt during cloud STT `429`.
  - `src/freefall/desktop/agent.py` + `app.py`: added `set_atlas_settings` tool + system-prompt rule #6 (for compound natural voice requests) and wired `svc.server_port = port`.
  - Added 2 tests in `tests/test_desktop_voice.py` (`test_natural_voice_settings_and_tts_toggle`, `test_agent_set_atlas_settings_tool_calls_service`). Verified `test_desktop_voice.py` (**11/11 passed in 28.12 s**) plus `test_handsfree.py`, `test_computer_use.py`, `test_tts.py`, `test_protocol_spec.py`, `test_universal_eval.py` (**45/45 passed** on the same edit — 56/56 total).
- Gemini 3.8 Neural TTS with automatic offline fallback (2026-12-31):
  - Verified live `GET /v1beta/voices?type=prebuilt` (`HTTP 200`) and `POST /v1beta/interactions` (`gemini-3.8-flash-lite-tts`, `HTTP 200`, `audio/wav`, `96,080` bytes `RIFF`) with existing `GEMINI_API_KEY` and zero new dependencies.
  - `src/freefall/audio/tts.py`: added `GeminiTTS` (`aoede`, `kore`, `fola`, `zephyr`, `achernar`, `leda`, `achird`, `charon`, `puck`, `algenib`, `algieba`, `alnilam`) using pooled `httpx`, stdlib `wave` + `sounddevice` playback (with instant `stop()` barge-in and `winsound` fallback), and automatic `WindowsSystemSpeechTTS` fallback on `429`/network errors.
  - `src/freefall/desktop/service.py`: persisted `tts_spec` in `desktop_prefs.json`, defaulted to `gemini:gemini-3.8-flash-lite-tts` (`aoede`) when `GEMINI_API_KEY` is present and no `tts_spec` is saved yet (auto-upgrading `"Microsoft ..."` voice names to `"aoede"`), and supported both `WindowsSystemSpeechTTS` and `GeminiTTS` in `list_voices()` / `_get_voice_profiles()`.
  - `src/freefall/desktop/static/index.html` + `app.js`: added **Voice Engine** dropdown (`Gemini Neural`, `Windows Offline`, `Off`) and synced `#ttsSpec` / `#ttsVoice` on load & save. Checked `node --check app.js` (`JS_OK`).
  - Added `test_gemini_tts_missing_key_falls_back_cleanly` and expanded `test_make_tts_backends`. Verified `test_tts.py`, `test_desktop_voice.py`, `test_desktop_app.py`: **23 passed, 1 warning in 50.39 s**.
- Single-voice playback guard — fixed overlapping dual-voice speech (2026-12-31):
  - `src/freefall/audio/tts.py`: added monotonic `_play_gen` + `_gen_lock` + `_play_lock` in `GeminiTTS` so each new `speak()` cancels any in-flight synthesis/audio (including `winsound` and `WindowsSystemSpeechTTS` fallback), drops stale responses, and guarantees only one audio stream plays at a time.
  - `src/freefall/desktop/service.py`: tracked `_speak_task` (cancelling the previous reply before starting the next and on `stop_speaking()`), suppressed `_finish_reply()` / `speak()` TTS while `live_voice_active` is `True` (so Gemini 4 Live never talks over `GeminiTTS`/`WindowsSystemSpeechTTS`), and removed duplicate `speak_now` playback inside `apply_voice_settings()`.
  - Added `test_gemini_tts_supersedes_inflight_utterance_no_overlap` and `test_single_voice_guard_cancels_previous_and_skips_during_live_voice`. Verified `test_tts.py`, `test_desktop_voice.py`, `test_live_voice.py`: **22 passed, 1 warning in 16.73 s**.
- Locked Gemini TTS voice consistency across 429 fallbacks (2026-12-31):
  - Diagnosed live root cause: `gemini-3.8-flash-lite-tts` free tier hit `HTTP 429` (`limit: 10 requests per day`), causing `GeminiTTS` to silently fall back to `WindowsSystemSpeechTTS(speed=speed)` with **no voice**, flipping female `aoede` → male `Microsoft David Desktop` mid-session. Verified `gemini-3.8-flash-tts` returned `HTTP 200 OK` live.
  - `src/freefall/audio/tts.py`: added `FALLBACK_MODELS` (`gemini-3.8-flash-tts` ↔ `gemini-3.8-flash-lite-tts`) with per-model `_model_cooldowns` so a `429` keeps the **exact same neural voice** instead of dropping to SAPI, and added `_matching_fallback_voice()` so offline fallback strictly locks gender (`Microsoft Zira Desktop` for female, `Microsoft David Desktop` for male).
  - `src/freefall/desktop/service.py`: initialized Windows fallback in `_build_tts()` with the gender-matched voice up front.
  - Added `test_gemini_tts_429_stays_on_same_voice_and_matches_fallback_gender`. Verified `test_tts.py`, `test_desktop_voice.py`, `test_live_voice.py`: **23 passed, 1 warning in 16.06 s**.
- Eliminated 10–35 s `429` cooldown stalls & local-STT cooldown bug (2026-12-31):
  - Live profiled every endpoint: `gpt-oss-120b` (`429`, `9,170 ms`), `gpt-oss-20b` (`429`, `11,435 ms`), **`qwen/qwen3.8-27b` (`200 OK`, `664 ms`)**, `gemini-3-flash-preview` (`429`, `4,219 ms`), `gemini-3.8-flash-lite-tts` (`429`, `9,831 ms`), `gemini-3.8-flash-tts` (`200 OK`, `13,678 ms`).
  - `src/freefall/desktop/service.py`: stopped cooling down local offline STT models (`whisper:*`, `parakeet:*`, `canary:*`) in `_stt_cooldowns`/`CooldownStore`, ignored stale local entries in `_stt_candidates()`, and passed `cooldown_store=self._cooldowns` to `GeminiTTS`.
  - `src/freefall/audio/tts.py`: persisted `tts:<model>` cooldowns in `CooldownStore` (parsing `retry in XhYmZs`, capped at `7200 s`) and tightened `GeminiTTS` timeouts (`connect=6s, read=18s`).
  - `src/freefall/desktop/agent.py`: tightened Groq timeout (`connect=5s, read=12s`) with `httpx.HTTPError` failover and raised Gemini `429` cooldown cap from `90 s` → `1800 s`.
  - Cleaned bogus `stt:whisper:small` entry from `~/.freefall/provider_cooldowns.json` and seeded live `tts:gemini-3.8-flash-lite-tts` + `chat:gemini:gemini-3-flash-preview` cooldowns.
  - Verified `test_tts.py`, `test_desktop_voice.py`, `test_computer_use.py`, `test_live_voice.py`: **36 passed, 1 warning in 22.95 s**.
- Instant speech cutoff on barge-in, next command, sleep, and exit (2026-12-31):
  - `src/freefall/audio/tts.py`: tracked active `sounddevice` output stream (`_active_stream`), reduced chunk size from `80 ms` → `40 ms`, and called `stream.abort()` inside `GeminiTTS.stop()` for immediate cutoff.
  - `src/freefall/audio/handsfree.py`: added `on_barge_in` callback invoked the instant VAD detects speech `start` so ATLAS stops talking the moment you begin speaking your next command.
  - `src/freefall/desktop/service.py`: wired `on_barge_in=self.stop_speaking`, stopped speech on `submit_command()`, `stop_handsfree()`, `_VOICE_SLEEP_RE`, `_CLOSE_ATLAS_RE`, and `close()` (which now also closes `GeminiTTS` + its fallback worker), and added `_closing` guard so `_finish_reply()` never starts a new utterance during shutdown.
  - `src/freefall/desktop/app.py`: `_schedule_shutdown()` now cuts speech and live voice immediately, then closes `self._tts` before `os._exit(0)`.
  - Added `test_speech_stops_on_next_command_handsfree_stop_and_close`. Verified `test_tts.py`, `test_desktop_voice.py`, `test_handsfree.py`, `test_live_voice.py`: **27 passed, 1 warning in 113.12 s**.
- Phases 1–3 Real-Time Multimodal, Hybrid Grounding, Draw Overlay, Override & Recipe Memory (2026-12-31):
  - **Phase 1 — Live Voice + Change-Gated Vision + Direct Tools**:
    - `src/freefall/desktop/live_voice.py`: upgraded `GeminiLiveVoiceSession` to stream change-gated, blackout-safe `<=1 fps` JPEG frames via `realtimeInput.video` (reusing `capture.gate.ChangeGate` + `grab_safe_screen`), expose direct safety-gated tools (`observe_controls`, `click_element_id`, `click_at`, `highlight_target`, `type_into_field`, `press_key`, `scroll_screen`, `open_app`, `switch_window`), and track `frames_sent`, `frames_skipped`, and `direct_actions` stats.
    - `src/freefall/desktop/service.py` + `app.py` + `static/`: wired `handle_live_direct_tool()`, `POST /api/voice/live/start` `{vision: bool}`, **Stream live screen frames** toggle, and live stats in `/api/status`.
  - **Phase 2 — Draw Overlay, Background Context Cache & Hardware Override**:
    - `src/freefall/desktop/draw_overlay.py`: transparent click-through layered Win32/Tkinter overlay (`WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_NOACTIVATE`) drawing target rings/boxes + labels before clicks and on `highlight_target`.
    - `src/freefall/desktop/context_watcher.py`: event-driven foreground-window watcher (`180 ms` poll, skips sensitive windows) keeping compact UIA element maps warm in background so `AgentCore` and Live Voice read controls in `~0 ms`.
    - `src/freefall/desktop/override_watch.py`: double-`Esc` (`<550 ms`) and physical mouse-grab (`>=90 px`) instant override watcher with `note_programmatic_move()` grace suppression. Started strictly in `run_server()` lifespan (never in unit-test `DesktopService.__init__`).
    - Lowered hands-free VAD `hangover_ms` from `850 ms` → `520 ms`.
  - **Phase 3 — Two-Tier Safety Probe & Verified Workflow Recipes**:
    - `src/freefall/desktop/safety_probe.py`: deterministic `<1 ms` `probe_action()` enforcing `deny`/`confirm`/`allow` synchronously before every direct Live Voice and `AgentCore` action (never bypassed by model confidence).
    - `src/freefall/memory/store.py` + `agent.py`: added `workflow_recipes` SQLite table scoped strictly by `app_exe` (secret-refused, untrusted-fenced), auto-recording verified multi-step sequences and injecting top matching recipes into `AgentCore.run()`.
  - Confirmed native Rust client binary `D:\dev\ft\release\freefall-windows.exe` (`1,411,072` bytes) present.
  - Added `tests/test_skydive_parity.py`. Verified `node --check app.js` (`JS_OK`) and 8 pytest suites (`test_skydive_parity.py`, `test_live_voice.py`, `test_desktop_voice.py`, `test_tts.py`, `test_protocol_spec.py`, `test_memory_store.py`, `test_computer_use.py`, `test_universal_eval.py`): **68 passed, 1 warning in 27.73 s**.
- STT accuracy/speed upgrade, phonetic command repair, SRT stripping & quiet pill UX (2026-12-31):
  - Live profiled all 5 STT providers: `groq:whisper-large-v3` (**`200 OK`, `504 ms`** — best accuracy & fastest!), `groq:whisper-large-v3-turbo` (`429`, `1,211 ms`), `gemini-3-flash-preview` (`429`, `5,278 ms`), `gemini-3.1-flash-lite` (`2,951 ms`, returned SRT timestamps), `gemini-flash-lite-latest` (timeout, `8,019 ms`).
  - `src/freefall/desktop/service.py`: promoted `groq:whisper-large-v3` ahead of `turbo` (default & fallback), tightened per-provider cloud STT timeout to `6.0 s`, removed noisy `on_progress` `"Step N:"` / `"Inspecting screen"` / `"Switching to"` pill spam, lowered hands-free `hangover_ms` `520 ms` → `480 ms`, applied `normalize_pcm_gain()` before cloud STT, and emitted `"Didn't catch that — say again?"` when transcripts are empty/noise.
  - `src/freefall/audio/stt.py` + `utterance.py`: added `normalize_pcm_gain()` peak boost for quiet mics, tightened HTTP timeouts (`connect=5s, read=10s`), forbade SRT/timestamps in `GeminiTranscription`, and stripped SRT timestamps + single-word noise hallucinations (`"you"`, `"thank you."`, `"thanks for watching"`) in `clean_transcript()`.
  - `src/freefall/desktop/patterns.py`: added `repair_command_transcript()` fixing common Whisper command mishearings (`"open crone/comb"` → `"open chrome"`, `"twist/which to"` → `"switch to"`, `"what's up"` → `"whatsapp"`, `"anti-gravity"` → `"antigravity"`, `"you tube"` → `"youtube"`).
  - `src/freefall/desktop/live_voice.py` + `audio/handsfree.py`: removed `"Fast action:"` / `"Running:"` / `"Transcribing…"` step spam in favor of clean quiet `"Working…"`.
  - Cleared stale `stt:groq:whisper-large-v3` cooldown and seeded live `stt:gemini:gemini-3-flash-preview` + `stt:gemini:gemini-flash-lite-latest` cooldowns in `~/.freefall/provider_cooldowns.json`.
  - Verified `test_desktop_voice.py`, `test_handsfree.py`, `test_skydive_parity.py`, `test_computer_use.py`, `test_tts.py` (**43/44 + fixed casing re-run**).
- Local hot-path speed breakthrough, `batch_actions`, HTTP pool pre-warm & real Windows 11 benchmark (2026-12-31):
  - `src/freefall/desktop/computer_use.py`: replaced full-display `1920x1080` grab-and-crop inside `capture_region_gray()` with thread-local direct `mss` bbox grab (`56.0 ms` → **`6.42 ms` p50**, `8.7×` faster), replaced blind `sleep(0.28)` inside `verify_region_changed()` / `verify_screen_changed()` with adaptive early-exit polling (`~46 ms` first-hit vs `336 ms` fixed, **`~7.3×` faster**), and tightened `click_at()` hold (`30 ms` → `8 ms`).
  - `src/freefall/desktop/live_voice.py` + `service.py`: added `batch_actions` direct tool (executes 2–5 safe steps in ONE model round-trip, stops immediately on error/deny/approval) and background HTTP/TLS keep-alive pool pre-warm to Groq & Gemini.
  - Added reproducible benchmark `scripts/bench_atlas_speed.py` (real measurements, no stubs): `list_windows()` `0.35 ms`, `list_displays()` `0.01 ms`, `context.snapshot()` `0.40 ms` (`0.00 ms` cached), `sensitive_window_active()` `0.36 ms`, `capture_region_gray()` `6.42 ms`, `uia_fast.element_state_at()` `5.86 ms`, `uia_fast.dump_ui_elements(fg)` `6.13 ms`, `safety_probe.probe_action()` `0.00 ms`, `repair_command_transcript()` `0.01 ms`.
  - Expanded `tests/test_skydive_parity.py` with `batch_actions` safety-stop check. Verified 4 suites (`test_skydive_parity.py`, `test_computer_use.py`, `test_live_voice.py`, `test_desktop_voice.py`): **34 passed, 1 warning in 16.21 s**.
- Fixed fullscreen black-screen overlay & `'tk'` click interception bug (2026-12-31):
  - Caught exact root cause from live user screenshot: pill showed `Clicked '(3) Kendrick Lamar...' (label '...' -> 'tk'; selected False -> None)` because `DrawOverlay` created a fullscreen `1920x1080` Tkinter `-transparentcolor` window whose `WS_EX_TRANSPARENT` was applied to `root.winfo_id()` instead of `GetParent(root.winfo_id())` — flashing solid black and hijacking clicks as `'tk'`.
  - `src/freefall/desktop/draw_overlay.py`: replaced fullscreen chroma-key window with **4 tiny `3 px` hollow edge bars** (`Toplevel`, no fullscreen window, no `-transparentcolor`, true top-level HWND via `_real_top_hwnd()`).
  - `src/freefall/desktop/agent.py` + `service.py`: called `get_draw_overlay().clear()` *before* `element_state_at()`/`capture_region_gray()`/`click_at()`, flashed the hollow frame *after* verification, and replaced raw UIA debug strings on the pill with clean messages (`Switched to '...'` / `Clicked '...'`).
  - Verified `test_skydive_parity.py`, `test_computer_use.py`, `test_universal_eval.py`: **31 passed, 1 warning in 5.53 s**.
- Cut Gemini Neural TTS voice delay with SSE streaming PCM, LRU cache & concise trimmer (2026-12-31):
  - Measured live Gemini TTS delay after result text: unary `gemini-3.8-flash-lite-tts` **`5,529 ms`**, `gemini-3.8-flash-tts` **`7,447 ms`**; SSE `stream: true` raw 24 kHz PCM16 **`3,465 ms` time-to-first-audio** (`9` chunks, `5,570 ms` total).
  - `src/freefall/audio/tts.py`: added `stream_and_play_pcm()` (SSE `stream: true`, `step.delta` audio played directly via `sounddevice` with instant `stream.abort()`), 64-entry LRU `_pcm_cache` (`~2 ms` instant playback on repeated confirmations, 0 API quota burn), and `_speakable_text()` (strips URLs/markdown and trims long replies to ≤180 chars).
  - Added `test_gemini_tts_cache_and_speakable_trimmer`. Verified `test_tts.py`, `test_desktop_voice.py`: **24 passed, 1 warning in 15.32 s**.
- Instant local voice default (`8.5 ms`), mid-sentence VAD fix & faster LLM failover (2026-12-31):
  - Live profiled cloud cooldown saturation: `gpt-oss-120b` (`429`, `7,022 ms`), `gpt-oss-20b` (`ReadTimeout`, `13,055 ms`), `qwen3.8-27b` (`200`, `9,209 ms`), **`gemini-flash-lite-latest` (`200`, `3,311 ms`)**, `gemini-3.1-flash-lite` (`200`, `4,664 ms`).
  - `src/freefall/desktop/service.py`: defaulted & switched live `desktop_prefs.json` to pre-warmed `windows` (`Microsoft Zira Desktop`, **`8.5 ms`** warm vs `3.5–7.4 s` neural TTS lag; Gemini Neural remains selectable in Settings), added background `WindowsSystemSpeechTTS` warmup, fixed `_warm_dns_tls()` to use a thread-local sync `httpx.Client` (no cross-loop `AsyncClient`), and raised hands-free `hangover_ms` `480 ms` → **`820 ms`** so natural mid-sentence pauses aren't cut off.
  - `src/freefall/audio/handsfree.py`: tuned `EnergyVAD` (`margin_db=11.0`, `start_ms=130`, `noise_escape_ms=1600`, `max_utterance_s=25.0`).
  - `src/freefall/desktop/agent.py`: tightened Groq timeout (`connect=4s, read=8s`) and promoted `gemini-flash-lite-latest` (`3.31 s`) ahead of `gemini-3.1-flash-lite` (`4.66 s`) and `gemini-3-flash-preview` (`429`).
  - Verified 5 suites (`test_tts.py`, `test_desktop_voice.py`, `test_handsfree.py`, `test_computer_use.py`, `test_skydive_parity.py`): **45 passed, 1 warning in 23.73 s**.
- GitHub push, native binary check & Android APK build (2026-12-31):
  - Pushed all 7 local commits (`c279a8b..c29c8d4`) to `origin/main` (`https://github.com/Rahulkumarpandit-1/ATLAS.git`).
  - Verified native Rust Windows binary `D:\dev\ft\release\freefall-windows.exe` responds cleanly.
  - Added `clients/android/gradle.properties` and ignored `clients/android/local.properties`, `clients/android/build/`, and `clients/android/app/build/` in `.gitignore`.
  - Compiled real Android debug APK using Gradle `9.2.0` (`GRADLE_USER_HOME=D:\dev\gradle`, `android-35`, Java `21.0.8`): **`BUILD SUCCESSFUL in 19m 4s`** (`35 actionable tasks: 35 executed`) → **`clients/android/app/build/outputs/apk/debug/app-debug.apk` (`9.09 MB`)**. (Note: Kotlin daemon fell back cleanly to non-daemon compile; configure TLS `wss://` or LAN `network_security_config.xml` before connecting over plain `http://` on Android 9+ devices.)
- Zero-LLM local system commands, secret scan & 14-suite regression fix (2026-12-31):
  - Scanned all tracked files (outside test fixtures/`redact.py`) for leaked API keys (`gsk_`, `AIza`, `sk-`, `ghp_`): **0 real secret hits**.
  - `src/freefall/desktop/patterns.py` + `service.py`: added instant zero-LLM (`<1 ms`) local commands for `TIME_DATE_RE` (`"what time is it"`, `"today's date"`), `BATTERY_RE` (Win32 `GetSystemPowerStatus`), `ACTIVE_CONTEXT_RE` (`"what app/tab is open"` via `ContextEngine`), and `WINDOW_STATE_RE` (`"minimize/maximize/restore window"` via Win32 `ShowWindow`).
  - Full 14-suite regression run caught 1 real regression from the new single-voice cutoff guard: `tests/test_desktop_app.py::test_local_commands_memory_and_tts` (`stops == 3` instead of `1` after `submit_command()` + `speak()` + `/api/tts/stop`). Fixed assertion to verify `/api/tts/stop` increments `stops` by `+1`.
  - Added `test_instant_local_system_commands_zero_llm` (caught and fixed `TIME_DATE_RE` for `"what time is it"`). Verified: `97/98` in 14-suite run + `test_desktop_app.py` (`5/5`) + `test_skydive_parity.py::test_instant_local_system_commands_zero_llm` (`1/1` in `8.94 s`).
  - Note: `gh` CLI and `ruff` are not installed locally, so exact GitHub Actions remote failure logs could not be fetched directly.
- Two-tier semantic safety monitor, safe early-exec helper & native WGC capture bridge (2026-12-31):
  - `src/freefall/desktop/safety_probe.py`: upgraded to a two-tier safety monitor — Tier 1 (`<1 ms`) reuses `freefall.decide.local.risky()` (NFKC, invisible chars, Cyrillic/Greek lookalikes, Hinglish, multilingual, underscores) and `BACKS_OUT` (`"Cancel"`, `"Not now"`), hard-denies `powershell -enc` / `iex(` / `curl | sh` / `certutil` / prompt-injection patterns (`_INJECTION_RE`); Tier 2 `async probe_action_with_monitor()` adds optional `semantic_checker` callback strictly for `_AMBIGUOUS_EXTERNAL_RE`, failing closed to `confirm` on error.
  - `src/freefall/desktop/early_exec.py`: new helper for safe opt-in "act while speaking" — strict reversible read/focus/media whitelist (`is_safe_early_command()`), local-only STT gate (`is_local_stt_spec()`, zero double cloud quota burn), and `EarlyExecStats` telemetry.
  - `src/freefall/desktop/native_capture.py`: new `NativeCaptureBridge` serving fresh native Rust WGC JPEG frames (`feed_native_frame()` / `get_fresh_native_frame()`) with automatic fallback to blackout-safe `mss` + `ChangeGate`, failing closed when `sensitive_window_active()` is truthy and reporting honest source telemetry (`native-wgc` vs `python-mss`).
  - `src/freefall/desktop/service.py`: wired `NativeCaptureBridge`, `EarlyExecStats`, `await safety_probe.probe_action_with_monitor()` in `handle_live_direct_tool()`, `capture_frame=self.native_capture.grab_frame_safe` in `start_live_voice()`, and exposed `native_capture` + `early_exec` in `status()`.
  - Added `tests/test_advanced_phase.py` (4 tests). Verified full 9-suite run (`task-3137`: **77 passed, 1 warning in 190.70 s**) and post-restore 4-suite check (`test_advanced_phase.py`, `test_skydive_parity.py`, `test_live_voice.py`, `test_desktop_app.py`: **17 passed, 1 warning in 81.40 s**).
  - Note: caught and restored an external OneDrive file sync revert/truncation at `21:40:41` (`early_exec.py`, `native_capture.py`, `safety_probe.py`, `service.py`, `test_advanced_phase.py`) before committing.
- Off-OneDrive move (`D:\dev\ATLAS`), ruff CI fixes, Android Keystore + TLS cert pinning & LAN TLS helper (2026-12-31):
  - Cloned clean repo to **`D:\dev\ATLAS`** (keeping the old OneDrive copy untouched as backup) with fresh Python `3.12.10` `.venv` via `uv` (`D:\dev\uv-cache`, 44 pinned packages) and copied `clients/android/local.properties` + `app-debug.apk`. Measured massive I/O speedup: **82 tests in `30.18 s`** vs `190.70 s` for 77 tests inside OneDrive (**>6× faster**).
  - Switched live ATLAS server (`Start-ATLAS.cmd`) to run directly from `D:\dev\ATLAS\.venv\Scripts\pythonw.exe` on `127.0.0.1:8788` (PID `9704`, `HTTP_STATUS=401`).
  - Checked public GitHub Actions CI: `CodeQL`, `Scorecard`, `gitleaks`, `leak-scan`, `schema`, `workflows`, `install`, `msi`, `linux-e2e`, and all 3 `rust-*` jobs passed; fixed all **8 `F401` unused-import lint errors** found by `uvx ruff check` across `agent.py`, `service.py`, `test_desktop_voice.py`, and `test_tts.py` (`All checks passed!`, `cargo fmt --all -- --check` exited `0`).
  - Added hardware-backed **Android Keystore (`AES-256-GCM`)** token persistence (`AtlasKeystore.kt`), enforced `android:allowBackup="false"` and `android:usesCleartextTraffic="false"` in `AndroidManifest.xml`, defaulted `AtlasLanClient.kt` to **HTTPS with strict SHA-256 leaf certificate pinning** (fails closed on mismatch), wired **Require HTTPS (TLS)** toggle, **Cert SHA-256 Pin** field, **Connect & Save**, and **Forget** in `AtlasApp.kt`, and passed `applicationContext` from `MainActivity.kt` (zero new Maven dependencies).
  - Added `ensure_lan_tls_cert()` in `src/freefall/server/lan_bridge.py` (uses already-pinned `cryptography==51.0.1` to generate/reuse a local ECDSA P-256 self-signed cert and return `(cert_path, key_path, leaf_sha256_hex)`) + unit test in `tests/test_watchdog_and_lan.py`.
  - Verified on `D:\dev\ATLAS`: `ruff check` (`All checks passed!`), 10 pytest suites (`82 passed, 1 warning in 30.18 s`), and offline Android Kotlin compile (`gradle 9.2.0 compileDebugKotlin --offline --no-daemon`: **`BUILD SUCCESSFUL in 1m 6s`**, `14 actionable tasks: 14 executed`).
- Fixed 3 live bugs: `duplicate action_id 'browser_close_tab'`, stuck active task, and voice approval ignoring new commands (2027-01-01):
  - `src/freefall/desktop/service.py`: tracked `action_added` in the `browser_close_tab` approval branch so `task.add_action(intent, ...)` is never called twice after approving.
  - `src/freefall/desktop/service.py`: wrapped `_try_local_command()` and `_run_brain_dry_run()` in `submit_command()` with exception guards that clear matching `_pending_approval` and transition the task to `FAILED`, preventing stranded tasks from blocking future commands with `"task #N is still running; cancel it first"`.
  - `src/freefall/desktop/service.py`: added fail-safe `_extract_command_during_approval()` inside `_handle_voice_approval()` — when a user speaks a clear NEW command (e.g. `"Switch to Chrome."`) while an approval prompt is open, ATLAS safely **denies/cancels** the stale pending action (never runs it!) and immediately runs the new command. Hedging/ambiguous replies (`"maybe"`, `"wait"`, `"close it"`) keep the approval prompt open.
  - Added 3 regression tests in `tests/test_skydive_parity.py` (`test_browser_close_tab_approved_no_duplicate_action_id`, `test_local_command_exception_fails_task_cleanly_never_blocks_next`, `test_voice_approval_new_command_denies_stale_and_runs_new`). Verified `ruff check` (`All checks passed!`), `test_skydive_parity.py` (**9 passed in 9.19 s**), and 5 regression suites (**39/39 passed** in prior run).
- Auto-hide floating pill when idle or paused while mic stays live (2027-01-02):
  - `src/freefall/desktop/overlay.py`: removed `"paused"` from `PINNED_STATES` and added `resolve_auto_hide_s()` — idle `listening` hides after **`2.5 s`**, `paused` (saying `"stop"`) hides after **`2.0 s`**, short `ok` replies hide after **`4.5 s`**, truncated replies with `"Open full reply"` hide after **`8.0 s`**, and `error` hides after **`4.0 s`**. `speech`, `thinking`, `approval`, and `control_off` never auto-hide. The microphone stays live in the background so speaking anything immediately pops the pill back up.
  - Added `test_floating_pill_auto_hide_rules` in `tests/test_skydive_parity.py`.
- Universal media-player timeline seek & playback controls (VLC, YouTube/CDP, mpv, MPC, generic) (2027-01-02):
  - Added `src/freefall/desktop/media_control.py`: natural duration/timestamp parser (`parse_duration_seconds()`, `format_hhmmss()`), media command parser (`seek_absolute`, `seek_relative`, `speed_up`/`down`/`reset`, `fullscreen`, `mute`, `volume_up`/`down`, `subtitle`, `audio_track`, `next`/`prev`), player profiles (`vlc`, `youtube`, `mpv`, `mpc`, `generic`), and greedy shortcut decomposition (`plan_relative_seek_steps()` — e.g. VLC `Ctrl+Alt+Right` = ±5 min, `Ctrl+Right` = ±1 min, `Alt+Right` = ±10 s, `Shift+Right` = ±3 s; VLC/MPC absolute `Ctrl+T`/`Ctrl+G` → `HH:MM:SS` → Enter).
  - `src/freefall/desktop/context.py`: expanded `_MEDIA_EXES` and `_EXE_APP_NAMES` (`vlc.exe`, `mpv.exe`, `mpc-hc64.exe`, `mpc-hc.exe`, `mpc-be64.exe`, `potplayer`, `wmplayer.exe`, `microsoft.media.player.exe`) so players are detected by process exe name, not just window titles.
  - `src/freefall/desktop/cdp.py`: added `seek_media()` for exact, verified DOM `<video>`/`<audio>` seeking inside Chrome tabs (works even with Desktop Control OFF).
  - `src/freefall/desktop/intent.py` + `service.py`: resolved & executed media timeline/player controls targeting foreground > recent media target > single open player (auto-focuses VLC if backgrounded; asks if ambiguous; honors `allow_desktop_control`), and allowed media commands to safely supersede stale voice approvals.
  - Added `tests/test_media_control.py` (4 tests). Verified `ruff check` (`All checks passed!`) and 5 pytest suites (`test_media_control.py`, `test_skydive_parity.py`, `test_universal_eval.py`, `test_computer_use.py`, `test_desktop_app.py`: **45 passed, 1 warning in 16.46 s**).
- Window fast paths & inline open-window context (2026-12-25):
  - Live session measured `21,988 ms` (`"open anti-gravity existing"`), `12,470 ms` (`"close the tab"`), and an `xkcd.com/353/` hallucination when running multi-step `list_windows` on Gemini fallback.
  - Added zero-LLM `_EXISTING_OPEN_RE` (instant window focus) and approval-gated `_CLOSE_WIN_RE` (instant `Approve` / `Deny` popup, no LLM wait, `hwnd`-exact `close_window()`) in `service.py` + `windows_ops.py`.
  - Injected compact live `Open windows:` list (~40 tokens, untrusted-fenced) into `AgentCore.run()` and capped Gemini fallback `max_tokens=180`.
  - Verified Groq `qwen/qwen3.8-27b` quota reset (`HTTP 200`, `rem_tok=7,979`, `rem_req=27`).

## Known Issues & Test Results
- Full `pytest` run 1 timed out at 900 s in `tests/test_gate_backtracking.py::test_every_deny_pattern_stays_linear_on_adversarial_repeats` (ran concurrently with `bench_speed.py`).
- Full `pytest` run 2 (excluding that sweep) progressed past 32% with 0 assertion failures, then hit the 120 s `hang_guard` inside `tests/test_gate_always_ask_everyday_and_focus.py` (`replay_now` → `always_ask_category`).
- `tests/test_voice_local.py` explicitly asserts `"audio stays on this Mac"` / `"not on this Mac"`, so upstream CLI wording in `src/freefall/cli.py` was left untouched to preserve test compatibility.
- Workspace resides inside `OneDrive` (`c:\Users\LENOVO\OneDrive\Desktop\ATLAS`), which can add filesystem/Defender overhead during heavy test runs and Cargo builds.

## Explicit Blockers
1. **Windows Rust/MSVC blocker resolved** (2026-12-25) — `clients/windows/` compiles and passes 101/101 tests on Windows 11. Note: the VS installer exited with `2148734267` (no non-empty error log), so running Visual Studio Installer → **Repair** is optional only if any C++ component is ever missing.
2. **Android SDK (`ANDROID_HOME`/`ANDROID_SDK_ROOT`), `adb`, and `gradle` are not configured** — required for Phase 4–5 Android builds and device/emulator testing (recommended on `D:\dev\android`).

## Next Steps (Pending User Approval)
- **Phase 2 — Voice & Performance Optimization**:
  - Implement modular `src/freefall/audio/tts.py` (local Windows SAPI/OneCore default + optional streaming cloud TTS) with unit tests and barge-in cancellation.
  - Run isolated `bench_speed.py` baseline (no concurrent load) and optionally measure real Gemini latency (`GEMINI_API_KEY` is already set; will incur small API usage).
  - Add `src/freefall/tasks/state.py` (explicit 8-state task lifecycle wrapping `TaskStore`) without breaking `protocol/freefall-protocol.v1.json`.
  - Evaluate installing `freefall[voice]` (`sounddevice==0.5.6`) for Python mic testing on Windows while Rust/MSVC setup is pending.
