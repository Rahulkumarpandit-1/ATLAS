# Windows Implementation

## Current State (Freefall v0.3.1)

Freefall already ships two Windows code paths:
1. **Primary (recommended): Rust client** in `clients/windows/`
   - Screen capture: `Windows.Graphics.Capture` + D3D11 staging readback + WIC JPEG (`src/win/capture.rs`).
   - Password manager blackout: visible regions of 1Password, Bitwarden, KeePassXC, KeePass, Dashlane, LastPass, Proton Pass, `CredentialUIBroker`, and `Credential Manager` are masked black before JPEG encoding (`src/winlist.rs`).
   - Accessibility: `IUIAutomation` single cache request (`src/win/ax.rs`, `src/uia.rs`); password values never read or cached.
   - Background execution: UIA patterns (`Invoke`, `Toggle`, `SelectionItem`, `ExpandCollapse`, `ValuePattern.SetValue`, `SetFocus`) + posted messages (`src/background.rs`). Pointer never moves.
   - Drive execution: tagged `SendInput` with 15 ms/char pacing (`src/keys.rs`). **Currently disabled in CLI** (`clients/core/src/runner.rs:82`) because no consent UI exists yet.
   - Kill switch / takeover: `WH_KEYBOARD_LL` + `WH_MOUSE_LL` on dedicated thread (`src/win/monitor.rs`, `src/hooks.rs`).
   - Packaging: WiX 5 MSI (`clients/windows/packaging/build-msi.ps1`).
2. **CLI fallback: Python `ctypes` modules** in `src/freefall/`
   - `src/freefall/capture/backends.py` (`mss` — **no** password-manager blackout; creates a new `mss.MSS()` per frame on Windows).
   - `src/freefall/capture/displays_win.py` (`EnumDisplayMonitors`, `GetCursorPos`).
   - `src/freefall/act/windows.py` (`SendInput`, tagged with `OUR_TAG`).
   - `src/freefall/act/interrupt_win.py` (`WH_KEYBOARD_LL` + `WH_MOUSE_LL`).

## Local Development Environment (Verified 2026-12-24)

| Tool | Status | Notes |
|---|---|---|
| OS | Windows 11 Home Single Language (Build 26300, x64) | Verified |
| Display | 1920×1080 @ 1x (`id 1 main`) | Verified via `freefall doctor` |
| `uv` | `0.11.25` | Used to create `.venv` |
| `.venv` Python | **3.12.10** | Compatible with `local-stt` (`>=3.12, <3.14`) and CI |
| System `py` | `3.14.6` | Do not use for `.venv` (`onnxruntime==1.23.2` lacks 3.14 support) |
| Rust (`rustc`/`cargo`) | **`1.98.1` installed on `D:`** | `RUSTUP_HOME=D:\dev\rustup`, `CARGO_HOME=D:\dev\cargo`, `CARGO_TARGET_DIR=D:\dev\ft` (persisted in User env + PATH); matches CI pin |
| MSVC Build Tools | **Working (`14.44.35207` on `D:`)** | `D:\dev\vsbuildtools\VC\Tools\MSVC\14.44.35207\bin\Hostx64\x64\link.exe` + Win11SDK `10.0.26100` verified via `cargo test` (**101/101 passed**) |
| Disk free space | `C: ~4.3 GB` / `D: ~71.8 GB` | Keep all installs, caches, and target dirs on `D:\dev\` |
| `node` / `npm` | `v24.13.1` / `11.8.0` | Ready if using Tauri v2 frontend in Phase 3 |
| `ffmpeg` | `9.1` | Available |
| Env keys detected | `GEMINI_API_KEY` (value never logged) | Ready for Gemini provider tests when authorized |

## Desktop UI (Phase 3b + Native Rust Integration — Working Today)
- Launch: double-click [Start-ATLAS.cmd](../Start-ATLAS.cmd) or run `.venv\Scripts\python.exe -m freefall.desktop` (default `http://127.0.0.1:8787/`, optional `--port` and `--no-open`).
- Automatically detects and uses native Rust `freefall-windows.exe` (`WGC+UIA`, password-manager blackout, OS yellow border) via an ephemeral owner-HMAC-authenticated loopback brain (`FREEFALL_OWNER_TOKEN` + `FREEFALL_OWNER_BRAIN`), falling back to Python `mss` dry-run only if the exe is absent.
- Supports `dry-run` (default) and `background` (requires target app exe name); **`drive` mode remains strictly refused** pending a dedicated consent dialog.
- Frontend (`src/freefall/desktop/static/`) has zero external CDN dependencies and is structured for direct reuse inside a **Tauri v2** shell.

## Verified Real Windows Builds & E2E Tests (2026-12-25)
- **Release binary**: `D:\dev\ft\release\freefall-windows.exe` (**1,378 KB**, LTO + stripped, built in `50.15 s`).
- **Live release dry-run vs real Python brain** (`ws://127.0.0.1:8795/v1/session`, `fake:demo`, `local` decider): **5/5 commands `ok=true`, exit code `0`**.
- **Real desktop E2E (`tests/e2e_windows.rs`)**:
  - `full_screen_capture_sends_the_primary_display`: **PASSED (`0.52 s`)** — real `Windows.Graphics.Capture` `1920x1080`.
  - `private_background_session_types_and_presses_through_ui_automation`: **PASSED (`2.62 s`)** — real Private mode capture, UIA typing/press, password field hidden, real Python brain.
  - `the_hooks_see_the_users_escape_twice_and_ignore_the_agents` & `drive_holds_are_tracked_released_and_kept_on_the_target`: **not executed via agent shell** (canceled by harness; run manually in your own terminal if desired).

## Known Windows Limitations & Gaps

- **No native system tray or Drive consent dialog yet** (`freefall-windows` Rust client is still CLI-only pending MSVC/Rust).
- **No audio capture, playback, or TTS** on Windows (`clients/windows` sends frames only).
- **No DPAPI / Windows Credential Manager integration** yet (keys come from env vars).
- **Elevated window blind spot**: non-elevated `WH_*_LL` hooks cannot intercept Esc-twice when an admin window has focus.
- **29 skipped pytest tests** in `tests/conftest.py` (mainly `chatgpt` provider POSIX `os.getuid`, POSIX file mode `0700`/`0600` assertions, hard-coded `/tmp` paths, `Path.home()` vs `HOME`).
- **Two slow/timeout tests in full Windows pytest** (seen 2026-12-24): `tests/test_gate_backtracking.py::test_every_deny_pattern_stays_linear_on_adversarial_repeats` (hit 900 s guard under concurrent benchmark load) and `tests/test_gate_always_ask_everyday_and_focus.py` (`replay_now` hit 120 s `hang_guard` inside `always_ask_category`). All **320/320** targeted Windows, protocol, and voice tests passed in `78.03 s`.
- **Private mode restrictions**: `WindowsTerminal` and `ApplicationFrameHost` are refused by design; target Store apps by exe name (e.g. `Notepad`, `CalculatorApp`).
- **Max edge mismatch**: `clients/windows/src/frame.rs` caps longer edge at `1920 px`, while brain `config.py` defaults to `1280 px` — to be benchmarked in Phase 2.
- **Mac-centric CLI strings**: several messages in `src/freefall/cli.py` still say `"this Mac"` even on Windows; kept intact for now because `tests/test_voice_local.py` asserts those exact strings.
