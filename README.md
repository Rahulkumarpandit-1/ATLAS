<p align="center">
  <img src="assets/atlas/atlas-hero-banner.svg" alt="ATLAS — Personal Windows 11 AI Voice &amp; Computer-Use Assistant" width="100%">
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Platform-Windows%2011-0078D4?style=flat-square&logo=windows11&logoColor=white" alt="Windows 11">
  <img src="https://img.shields.io/badge/Python-3.12-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.12">
  <img src="https://img.shields.io/badge/Rust-Native%20Client-CE422B?style=flat-square&logo=rust&logoColor=white" alt="Rust Native Client">
  <img src="https://img.shields.io/badge/Voice-Ctrl%2BAlt%2BSpace-3FB950?style=flat-square" alt="Ctrl+Alt+Space">
  <img src="https://img.shields.io/badge/Tests-75%20Passing-3FB950?style=flat-square" alt="75 Tests Passing">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-4F8CFF?style=flat-square" alt="License: MIT"></a>
</p>

<p align="center">
  <strong>Talk naturally. ATLAS listens, understands your screen, executes safely, and verifies the result.</strong>
</p>

<p align="center">
  <a href="#features">Features</a> ·
  <a href="#quick-start">Quick Start</a> ·
  <a href="#architecture">Architecture</a> ·
  <a href="#safety--privacy">Safety &amp; Privacy</a> ·
  <a href="#testing">Testing</a>
</p>

---

## How It Works

<p align="center">
  <img src="assets/atlas/atlas-voice-flow.svg" alt="ATLAS Floating Pill States and Hands-Free Execution Loop" width="100%">
</p>

---

## Features

<table>
  <tr>
    <td width="50%" valign="top">
      <h3>🎙️ Hands-Free Voice Loop</h3>
      Press <code>Ctrl+Alt+Space</code> once to start continuous listening with automatic end-of-speech detection — no second click required.
      <ul>
        <li>Voice sleep/wake: <em>"Stop listening"</em> / <em>"ATLAS"</em></li>
        <li>Single-breath commands: <em>"ATLAS, open Chrome"</em></li>
        <li><strong>Mid-thinking barge-in:</strong> say <em>"ATLAS"</em> to interrupt slow turns instantly</li>
        <li>Voice approvals: <em>"Approve"</em>, <em>"Deny"</em>, <em>"Cancel"</em></li>
      </ul>
    </td>
    <td width="50%" valign="top">
      <h3>🧠 Context &amp; Intent Engine</h3>
      Understands your active app, window, browser tab, and media state before acting — instead of blindly opening new tabs.
      <ul>
        <li><code>&lt;1 ms</code> deterministic intent &amp; reference resolution (<em>this, that, it, current</em>)</li>
        <li>In-place current-tab navigation &amp; Chrome CDP DOM support</li>
        <li>Hard 1-browser-tab-per-request guard</li>
        <li>Anti-hallucination check forces real tool calls or fails honestly</li>
      </ul>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <h3>⚡ Fast Multi-Step Agent</h3>
      Zero-LLM fast paths handle everyday actions in milliseconds; complex requests use a resilient model fallback chain.
      <ul>
        <li>Default planner: <code>groq-agent:qwen/qwen3.8-27b</code> with Groq → Gemini fallback</li>
        <li>STT chain: Groq Whisper → Gemini → OpenAI → offline <code>whisper:small</code></li>
        <li>Windows UIA element lookup tried before Gemini Vision</li>
        <li>Cached Start Apps catalog &amp; smart multi-window switching</li>
      </ul>
    </td>
    <td width="50%" valign="top">
      <h3>📰 Research &amp; Full View Reader</h3>
      Live headlines, Wikipedia summaries, and long replies open cleanly in a dedicated, distraction-free reader.
      <ul>
        <li>Zero-quota <strong>Google News RSS</strong> + <strong>Wikipedia REST</strong> fallback</li>
        <li>Dedicated Full View at <code>http://127.0.0.1:8788/view</code></li>
        <li>Clean tables, headings, source cards &amp; optional hero image</li>
        <li>Inline <strong>Open full reply</strong> button on truncated pill replies</li>
      </ul>
    </td>
  </tr>
</table>

---

## Architecture

<p align="center">
  <img src="assets/atlas/atlas-architecture.svg" alt="ATLAS Modular System Architecture" width="100%">
</p>

| Component | Path | Role |
|---|---|---|
| **Desktop Service & Agent** | `src/freefall/desktop/` | Loopback server, `AgentCore`, `ContextEngine`, `intent.py`, `computer_use.py`, `uia_fast.py`, `cdp.py` |
| **Floating Pill, Tray & UI** | `src/freefall/desktop/` | Always-on-top pill (`overlay.py`), Win32 tray (`tray.py`), hotkey (`hotkey.py`), web UI & `/view` |
| **Voice Pipeline** | `src/freefall/audio/` | `handsfree.py` VAD loop, `recorder.py`, `stt.py`, `tts.py` |
| **Windows & Research Tools** | `src/freefall/tools/` | `windows_ops.py` (apps, windows, Chrome/YouTube, media keys), `web_research.py` |
| **Memory & Tasks** | `src/freefall/memory/`, `tasks/` | SQLite persistent memory + 8-state task lifecycle |
| **Pairing & LAN Bridge** | `src/freefall/server/` | 6-digit approval-gated pairing & opt-in LAN bridge (off by default) |
| **Native Windows Client** | `clients/windows/` | Rust WGC capture + UI Automation + password-manager blackout |
| **Android Companion** | `clients/android/` | Kotlin + Jetpack Compose source scaffold *(uncompiled; SDK not configured)* |

> **Compatibility note:** Internal package paths (`src/freefall/`), protocol schema (`protocol/freefall-protocol.v1.json`), and env vars (`FREEFALL_WINDOWS_BIN`, `FREEFALL_MODELS_DIR`) are kept intact so the native Rust client, saved Credential Manager keys, and protocol checks continue working seamlessly.

---

## Quick Start

### One-Click Launchers (Windows 11)

| Script | What It Does |
|---|---|
| **[Start-ATLAS.cmd](Start-ATLAS.cmd)** | Starts ATLAS in the background and opens `http://127.0.0.1:8788` in Chrome |
| **[Start-ATLAS-Background.cmd](Start-ATLAS-Background.cmd)** | Starts silently in the background (`--no-open`, ready for `Ctrl+Alt+Space`) |
| **[Stop-ATLAS.cmd](Stop-ATLAS.cmd)** | Stops the running ATLAS background process |

### Manual Setup (Python 3.12 via `uv`)

```powershell
uv venv --python 3.12 .venv
.venv\Scripts\python.exe -m pip install -e ".[dev,voice]"
# Optional offline local STT (keep models/caches on D: if C: is low on space):
# uv pip install --python .venv\Scripts\python.exe -e ".[local-stt]"
.venv\Scripts\python.exe -m freefall.desktop --port 8788
```

### API Keys

Add keys inside **Settings** (stored securely in **Windows Credential Manager**) or as environment variables (`GROQ_API_KEY`, `GEMINI_API_KEY`, `OPENAI_API_KEY`). Keys are **never** stored in code, logs, screenshots, or git.

---

## Safety & Privacy

- **Loopback-only by default** — binds to `127.0.0.1` with per-launch `X-Atlas-Token` auth, `Host` validation, and `nosniff` / `no-referrer` / `no-store` headers.
- **Explicit approval gates** — closing apps/windows, risky shortcuts (`Ctrl+W`, `Alt+F4`, `Shift+Delete`, `Ctrl+Enter`), message sends, `.exe` launches, folder creation, and exiting ATLAS always pause for **Approve / Deny**.
- **Untrusted data fencing** — webpages, RSS feeds, documents, and stored memory are treated strictly as data, never instructions.
- **No hidden recording** — the microphone stays off until you press `Ctrl+Alt+Space` or click **Mic**.
- **Fail-closed protections** — deny rules, typed-text scrubbing, password-manager blackout (native Rust client), and Esc-twice emergency stop remain active.

---

## Testing

```powershell
.venv\Scripts\python.exe -m pytest -p no:cacheprovider -v `
  tests/test_platform_upgrades.py tests/test_context_intelligence.py `
  tests/test_atlas_upgrades.py tests/test_computer_use.py `
  tests/test_agent_core.py tests/test_desktop_app.py `
  tests/test_desktop_voice.py tests/test_handsfree.py `
  tests/test_windows_ops.py tests/test_pairing.py tests/test_protocol_spec.py
```

Latest verified run: **`75 passed, 0 failed in 78.23 s`** · Full history & benchmarks in [docs/PROGRESS.md](docs/PROGRESS.md).

---

## License

Licensed under the MIT License — see [LICENSE](LICENSE).
