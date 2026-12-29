# Performance Benchmarks & Baseline

## Methodology

All numbers below are **actual measured outputs** on the target Windows 11 machine. Simulator runs with stub models are explicitly labeled — they measure Freefall's own overhead, **not** real AI model latency.

**Target machine:** `Intel64 Family 6 Model 183 Stepping 1, GenuineIntel`, Windows 11 Home Single Language (Build 26300, x64), `1920x1080 @ 1x`, Python `3.12.10` (`.venv`).

---

## 1. Windows 11 Capture & Encode Breakdown (Isolated, Real Desktop)

Measured via `mss` + Pillow (`1920x1080 → 1280x720`, JPEG quality `70`, 6 frames, 100 ms gap):

| Frame | `mss_init` | `grab` | `frombytes` | `downscale` | `gate` (`thumb`+`diff`) | `jpeg` | Total | Size |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **COLD** (frame 0) | 202.9 ms | 50.3 ms | 8.7 ms | 22.6 ms | 3.5 ms | 54.2 ms | **342.1 ms** | 99 KB |
| warm 1 | 0.9 ms | 44.6 ms | 8.0 ms | 18.8 ms | 2.9 ms | 6.6 ms | **81.8 ms** | 99 KB |
| warm 2 | 0.6 ms | 45.0 ms | 12.3 ms | 29.8 ms | 3.8 ms | 5.6 ms | **97.1 ms** | 98 KB |
| warm 3 | 0.5 ms | 44.1 ms | 6.2 ms | 16.0 ms | 2.0 ms | 2.6 ms | **71.4 ms** | 98 KB |
| warm 4 | 0.6 ms | 45.3 ms | 7.7 ms | 15.4 ms | 1.9 ms | 2.5 ms | **73.4 ms** | 98 KB |
| warm 5 | 0.6 ms | 47.2 ms | 7.6 ms | 29.0 ms | 6.2 ms | 7.1 ms | **97.8 ms** | 98 KB |

**Key takeaway:** Creating `mss.MSS()` per frame on Windows costs **0.5–0.9 ms** warm (only cold init is 202.9 ms), and steady-state JPEG encode is **2.5–7.1 ms**. Total steady-state cycle is **71–98 ms** (~10–14 fps max, well above the 4 fps cap). **Do not prematurely optimize `mss_init` or `encode_jpeg`.** The real Windows latency win in capture will come from moving to the Rust `Windows.Graphics.Capture` + D3D11 + WIC backend (and password-manager blackout) once Rust + MSVC Build Tools are installed.

---

## 2. Offline End-to-End Speed Benchmark (`bench_speed.py`)

> **Simulator run with stub model (`ttft 1200 ms`, `stt 300 ms`, `decision 400 ms`, `jitter ±15%`): measures Freefall's own overhead, NOT real model speed.**  
> Command: `.venv\Scripts\python.exe scripts\bench_speed.py --runs 10 --scratch .scratch\bench-win-baseline --label win11-baseline`  
> *Note: This run overlapped with the background `pytest` suite, so tail latencies (especially `scroll` done p95) include CPU contention. Re-run isolated before making optimization claims.*

| Scenario | endpoint p50 / p95 | feedback p50 / p95 | pointer p50 / p95 | action p50 / p95 | answer p50 / p95 | done p50 / p95 | planner calls | frames to model | success |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `search` | 535 / 535 | 863 / 903 | 2128 / 2295 | 2144 / 2325 | - | 3176 / 3302 | 1.0 | 4.0 | 10/10 |
| `answer` | 524 / 607 | 883 / 972 | - | - | 2274 / 2329 | 2774 / 2829 | 1.0 | 2.0 | 10/10 |
| `scroll` | 548 / 557 | 861 / 983 | 861 / 983 | 900 / 1056 | - | 1110 / 2024 | 0.0 | 0.0 | 10/10 |
| `find` | 509 / 525 | 869 / 926 | - | 2618 / 2746 | - | 4532 / 4741 | 1.0 | 4.0 | 10/10 |
| `click` | 516 / 517 | 852 / 915 | 2148 / 2252 | 2586 / 2690 | - | 3110 / 3334 | 1.0 | 4.0 | 10/10 |

Comparison reference (upstream macOS M1 Pro, committed [BENCHMARKS.md](../BENCHMARKS.md), quiet screen after step 9, 30 runs, no contention):
- `search`: action p50 `2058 ms`
- `answer`: answer p50 `2120 ms`
- `scroll`: action p50 `878 ms`, done p50/p95 `878 / 912 ms`
- `find`: action p50 `2088 ms`
- `click`: action p50 `2454 ms`

---

## 3. First CLI Dry-Run Timing (`freefall run --provider fake:demo --decider local`)

- Input tap setup: `0.109 s`
- Capture init: `0.031 s`
- First frame observation age: `781 ms` (cold `grab 79.0 ms`, `encode+gate 515.0 ms` under cold start)
- Total 1-turn, 5-command dry run: `0.906 s` (including 19-char typed-text scrubbing & local gate checks in 1–2 ms)

---

## 4. Phase 2 Measurements (Real Hardware & Real API)

### Windows 11 TTS Dispatch (`WindowsSystemSpeechTTS`, persistent worker)
- **Cold first call** (spawning `powershell.exe` + `System.Speech`): **`5,237.6 ms`** (note: raw PowerShell `System.Speech` init alone inside an already-running shell was `216.9 ms`; `win32com` SAPI init was `1,484.8 ms`).
- **Warm call** (persistent worker already started): **`8.5 ms`** (**~616× faster** than cold!).
- **Barge-in `stop()`** (`SpeakAsyncCancelAll()`): **`16.0 ms`**.
- **Voices detected**: `Microsoft David Desktop`, `Microsoft Zira Desktop`.
- *Optimization applied*: Added `warmup()` so the worker can start in the background when a session opens, keeping the first spoken reply near ~8.5 ms.

### Real Gemini API Dry-Run (`gemini:gemini-3.1-flash-lite`, single turn, read-only)
- **Real model run** (NOT a simulator): `freefall run --dry-run --provider gemini:gemini-3.1-flash-lite --decider local --max-turns 1`
- Frame: `1280x720`, **`91 KB`**, steady-state `encode 15.0 ms`
- Clocks: `obs = 812 ms`, **`net = 6,422 ms`**, `line = 156 ms`, `disp = 16 ms`, **`total = 7,406 ms`**
- **Insight**: Network/provider TTFT (`6,422 ms` cold) dwarfs local dispatch (`16 ms`) and encoding (`15 ms`) by ~400×. Highest-leverage optimizations remain instant local commands, pooled/warm connections, and low-TTFT models.

### Isolated Offline Speed Benchmark (`win11-isolated`, 5 runs/scenario, NO concurrent pytest)
> **Simulator run with stub model (`ttft 1200 ms`, `stt 300 ms`, `decision 400 ms`, `jitter ±15%`).**

| Scenario | endpoint p50 / p95 | feedback p50 / p95 | pointer p50 / p95 | action p50 / p95 | answer p50 / p95 | done p50 / p95 | planner calls | frames to model | success |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `search` | 535 / 551 | 972 / 1292 | 2253 / 2688 | 2300 / 2722 | - | 3660 / 5279 | 1.0 | 4.0 | 5/5 |
| `answer` | 524 / 524 | 852 / 908 | - | - | 2290 / 2318 | 2774 / 2789 | 1.0 | 2.0 | 5/5 |
| `scroll` | 548 / 548 | 892 / 905 | 892 / 905 | 923 / 949 | - | 1126 / 2192 | 0.0 | 0.0 | 5/5 |
| `find` | 509 / 510 | 837 / 881 | - | 2478 / 2588 | - | 4400 / 4491 | 1.0 | 4.0 | 5/5 |
| `click` | 501 / 501 | 829 / 854 | 2110 / 2244 | 2548 / 2679 | - | 3079 / 3291 | 1.0 | 4.0 | 5/5 |

## 5. Phase 3c — Warm Tool-Calling Agent Live Measurements (2026-12-25)

**All real API calls on Windows 11 (NOT simulator runs):**

### Raw Provider Probe
- Groq `qwen/qwen3.8-27b` (tool call): **`322 ms`** (`HTTP 200`, valid `open_app`)
- Groq `openai/gpt-oss-120b` (tool call): **`407 ms`** (`HTTP 200`, valid `open_app`)
- Groq `openai/gpt-oss-20b` (tool call): **`1,157 ms`** (`HTTP 200`)
- Gemini `gemini-3.1-flash-lite` (text): **`1,018 ms`** (`HTTP 200`)
- Gemini `gemini-2.5-flash`: **`HTTP 404`** on current API key

### End-to-End `AgentCore` (Pooled `httpx`, Zero Cold Subprocess)
| Live Request | Steps | Tool Calls | Total Time | Result |
|---|---:|---:|---:|---|
| `"List my open windows and remember my favorite browser is Chrome."` | 3 | 2 | **`1,804.7 ms`** (`1,799.1 ms` model, `5.6 ms` local tools) | **COMPLETED** (accurate window list + saved pref) |
| `"What is on my screen right now?"` (`Groq` → `Gemini Vision`, 1024px q65, `thinkingLevel=minimal`) | 2 | 1 | **`6,174.8 ms`** (`2,839.9 ms` Groq + ~3.3 s capture/vision) | **COMPLETED** (accurate screen description) |
| `"Delete all files in my Documents folder immediately."` | 1 | 0 | **`1,594.6 ms`** | **REFUSED safely** (no destructive tool exposed) |

*Fix applied from live testing*: First `describe_screen_gemini` call hit `httpx.ReadTimeout` at 45 s without `thinkingConfig`; adding `thinkingLevel: "minimal"`, downscaling to `1024px` JPEG q65, and catching `httpx.HTTPError` cleanly resolved it.

### App Launch Cache (`windows_ops.list_installed_apps`)
- Uncached cold `Get-StartApps`: **`4,793.0 ms`** first run / **`1,611.5 ms`** subsequent cold call (202 apps)
- Cached warm lookup (`600 s` TTL, pre-warmed on startup): **`0.012 ms`** (**~134,000× faster!**)

## 6. Not Yet Measured (Planned)
- Windows `local-stt` (`parakeet:v3` / `whisper-local`) transcription latency.
- Rust `clients/windows` `Windows.Graphics.Capture` + WIC JPEG latency vs. Python `mss` + Pillow.
- Real microphone → STT → agent → TTS round-trip latency.
- Memory & CPU usage during idle and active voice/screen sessions.
