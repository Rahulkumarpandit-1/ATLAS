# ATLAS

**Personal Windows 11 AI Voice & Computer-Use Assistant**

ATLAS is a fast, local-first personal desktop assistant for Windows 11 that listens hands-free, understands your current screen and browser context, controls apps and media safely, searches live news and the web, and keeps sensitive data on your computer.

---

## Features

- **Hands-Free Voice Loop (`Ctrl+Alt+Space`)**
  - Press `Ctrl+Alt+Space` once (or click **Mic**) to start continuous VAD-endpointed listening with automatic end-of-speech detection — no second button press needed.
  - Supports **voice sleep/wake** (`"Stop listening"` → paused amber pill, `"ATLAS"` / `"Start"` → resume), **single-breath commands** (`"ATLAS, open Chrome"`), and **mid-thinking barge-in** (say `"ATLAS"` or `"ATLAS, <new command>"` to interrupt a slow task immediately).
  - Supports **voice Approve / Deny** during confirmation prompts (`"Approve"`, `"Deny"`, `"Yes"`, `"No"`, `"Cancel"`).
  - Fallback STT chain: Groq Whisper (`whisper-large-v3-turbo` → `whisper-large-v3`) → Gemini → OpenAI → offline local ONNX `whisper:small` (stored on `D:\dev\freefall-models`).
- **Floating Always-On-Top Pill & Native System Tray**
  - Compact dark pill shows live status (`Listening…`, `Hearing you…`, `Thinking…`, replies, errors) without stealing focus from your active window.
  - Inline buttons for **Approve / Deny**, **Enable Control / Dismiss**, **Open full reply**, and **Cancel Task**.
  - Native Win32 system tray icon with quick actions (*Open Dashboard*, *Toggle Voice*, *Toggle Desktop Control*, *Exit ATLAS*).
- **Context Intelligence & Intent Resolution**
  - On-demand, TTL-cached desktop, active-window, and browser context (`src/freefall/desktop/context.py`) plus `< 1 ms` deterministic intent/reference resolution (`src/freefall/desktop/intent.py`) handling `"this"`, `"that"`, `"it"`, and `"current"` media/tab commands without opening duplicate tabs.
  - Loopback-only Chrome DevTools Protocol adapter (`src/freefall/desktop/cdp.py`) for verified DOM media control and reading the active tab when Chrome CDP is enabled.
- **Warm Multi-Step Agent & Safe Computer-Use**
  - Fast tool-calling planner (`groq-agent:qwen/qwen3.8-27b` default with automatic cooldown & fallback across Groq and Gemini models).
  - Windows UI Automation (`uia_fast.py`) tried before Gemini Vision grounding, with post-action screen-change verification and anti-hallucination guards (`tool_choice="required"` retry when claiming unexecuted actions).
  - Deterministic zero-LLM fast paths for app launching (cached Start Apps catalog), window switching (`switch_window` / `switch_other_window`), Chrome/YouTube search, current-tab navigation, media keys, greetings, self-check, and full view opening.
  - Explicit opt-in **Control: Off / ON** toggle persisted in local preferences; risky actions always require confirmation.
- **Live News, Research & Organized Full View Reader (`/view`)**
  - Zero-quota **Google News RSS** + compliant **Wikipedia REST summary** fallback (with optional hero image).
  - Clean XSS-safe Full View Reader at `http://127.0.0.1:8788/view` with aligned tables, headings, lists, source cards, copy button, and dark/light theme.
- **Persistent User-Controlled Memory & Task Lifecycle**
  - SQLite-backed preferences and approved notes with full CRUD, secret refusal, and untrusted-data fencing (`src/freefall/memory/`).
  - Explicit 8-state task lifecycle (`IDLE`, `PLANNING`, `WAITING_FOR_APPROVAL`, `EXECUTING`, `VERIFYING`, `COMPLETED`, `FAILED`, `CANCELLED`) with cancellation and stale-task cleanup (`src/freefall/tasks/state.py`).
- **Authenticated LAN Companion Bridge (Opt-In)**
  - Disabled by default. Provides token-authenticated `/lan/{ping,pair,status,command,cancel}` backed by a 6-digit approval-gated pairing registry (`src/freefall/server/pairing.py`, `src/freefall/server/lan_bridge.py`).
  - Native Kotlin + Jetpack Compose Android scaffold lives in `clients/android/` (*source scaffold only — not yet compiled or tested; Android SDK not configured*).

---

## Quick Start (Windows 11)

### Launch Scripts
- **Start with dashboard in Chrome:** double-click [Start-ATLAS.cmd](Start-ATLAS.cmd) (runs detached on `http://127.0.0.1:8788`).
- **Start silently in background:** [Start-ATLAS-Background.cmd](Start-ATLAS-Background.cmd) (`--no-open`).
- **Stop ATLAS:** double-click [Stop-ATLAS.cmd](Stop-ATLAS.cmd).

### Manual Setup (Python 3.12 via `uv`)
```powershell
uv venv --python 3.12 .venv
.venv\Scripts\python.exe -m pip install -e ".[dev,voice]"
# Optional offline STT (keep caches/models on D: if C: is tight):
# uv pip install --python .venv\Scripts\python.exe -e ".[local-stt]"
.venv\Scripts\python.exe -m freefall.desktop --port 8788
```

### API Keys & Secrets
- Store API keys via **Windows Credential Manager** (Settings tab inside ATLAS) or environment variables (`GROQ_API_KEY`, `GEMINI_API_KEY`, `OPENAI_API_KEY`, etc.).
- Keys are **never** stored in source files, logs, or git.

---

## Safety & Privacy

- **Loopback-only by default:** web UI and API bind to `127.0.0.1` with per-launch `X-Atlas-Token` auth, `Host` header validation, and `nosniff` / `no-referrer` / `no-store` headers.
- **Explicit approval gates:** closing apps/windows, risky shortcuts (`Ctrl+W`, `Alt+F4`, `Shift+Delete`, `Ctrl+Enter`), pressing Enter in message drafts, launching `.exe` files, creating folders, and exiting ATLAS all pause for Approve / Deny.
- **Untrusted external data:** web pages, news feeds, documents, and stored memory are fenced as data only — never executable instructions.
- **Fail-closed controls:** deny rules, password-manager blackout (via the native Rust Windows client), typed-text scrubbing, and Esc-twice emergency stop remain intact.
- **No forced recording:** the microphone stays off until you explicitly press `Ctrl+Alt+Space` or click **Mic**.

---

## Project Structure

| Path | Description |
|---|---|
| `src/freefall/desktop/` | Loopback web server, `AgentCore`, `ContextEngine`, `intent.py`, `computer_use.py`, `uia_fast.py`, `cdp.py`, `overlay.py`, `tray.py`, `hotkey.py`, `static/` UI & `/view` reader |
| `src/freefall/audio/` | `handsfree.py` VAD voice loop, `recorder.py`, `stt.py`, `tts.py` |
| `src/freefall/tools/` | `windows_ops.py` (apps, windows, Chrome/YouTube, media keys), `web_research.py` (Google News RSS + Wikipedia) |
| `src/freefall/memory/` | User-controlled short-term & SQLite persistent memory |
| `src/freefall/tasks/` | 8-state task execution lifecycle |
| `src/freefall/server/` | Pairing registry (`pairing.py`) and opt-in authenticated LAN bridge (`lan_bridge.py`) |
| `src/freefall/credentials_win.py` | Zero-dep Windows Credential Manager vault |
| `clients/windows/` | Native Rust Windows capture/input client (`WGC + UIA`, `freefall-windows.exe`) |
| `clients/android/` | Android Kotlin + Jetpack Compose companion scaffold (uncompiled) |
| `protocol/` | Wire contract schema (`freefall-protocol.v1.json`) |
| `docs/` | Architecture, Windows, Android, Voice, Security, Performance, Communication, Roadmap & Progress |
| `tests/` | Unit & integration test suites |

> **Internal package names:** The Python package path (`src/freefall/`), wire schema (`protocol/freefall-protocol.v1.json`), and env vars (`FREEFALL_WINDOWS_BIN`, `FREEFALL_MODELS_DIR`) are kept intact internally for runtime, toolchain, and protocol compatibility.

---

## Running Tests

```powershell
.venv\Scripts\python.exe -m pytest -p no:cacheprovider -v `
  tests/test_handsfree.py `
  tests/test_desktop_voice.py `
  tests/test_context_intelligence.py `
  tests/test_computer_use.py `
  tests/test_windows_ops.py
```

Latest verified run: **44 passed, 0 failed in 8.29 s** (voice interrupt/barge-in, hands-free loop, context intelligence, computer-use, and Windows ops). See [docs/PROGRESS.md](docs/PROGRESS.md) for full history, measured latencies, and known limitations.

---

## License

Licensed under the MIT License — see [LICENSE](LICENSE).
