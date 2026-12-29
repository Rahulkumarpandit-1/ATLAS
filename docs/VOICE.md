# Voice Pipeline

## Existing Brain Pipeline (`src/freefall/audio/`)

- **VAD (`vad.py`)**: Pure-Python `EnergyVAD` with adaptive noise floor, 90 ms start trigger, 500 ms silence hangover, and **noise escape** (steady noise 10 dB below peak for 750 ms closes utterance).
- **Early STT (`early.py`)**: Begins transcribing during the VAD hangover pause (`stt_early = "auto"` enables it for local STT).
- **STT Adapters (`stt.py`)**:
  - Cloud: `openai:<model>`, `groq:<model>`, `gemini:<model>`, `deepseek:asr`, `openai-compatible:<model>`
  - Local server: `whisper-local` (literal loopback `127.0.0.1`/`::1` only, no redirects, no proxies)
  - On-device ONNX (`local_speech.py`, requires `local-stt` extra, **Python 3.12–3.13**): `parakeet:v3` (670 MB), `canary:180m-flash` (580 MB), `whisper:small` (250 MB), `whisper:turbo` (1.1 GB)
  - Test: `fake:<text>`
- **Intent Pipeline (`voice.py`)**: Periodic partial transcripts (`partial_every_s = 1.0`), early `addressed_to_agent` + `intent_complete` check via decider, final confirmation.
- **TTS**: **macOS only** (`AVSpeechSynthesizer` in `app/Sources/FreefallClient/Speech.swift`).

## Implemented in Phase 2 & Desktop Integration
- **Skydive-style hands-free voice loop (`src/freefall/audio/handsfree.py`)** — reuses Freefall's own `EnergyVAD` (`hangover_ms=650`, `noise_escape_ms=750`, echo guard). Press **`Ctrl+Alt+Space`** (or click **Mic**) **ONCE** to start continuous listening: automatic end-of-speech transcribes and executes with **zero second press**, shows replies in the floating top-center pill, and **automatically resumes listening** for your next command until you press **`Ctrl+Alt+Space`** / **Stop**.
- **Browser-agnostic Windows Mic (`src/freefall/audio/recorder.py`)** — explicit opt-in 16 kHz mono PCM16 via pinned `sounddevice==0.5.6`, mic device picker (flags Bluetooth HFP earbuds), `en`/`hi`/`auto` language lock, and `-48 dBFS` silence gate. Works in **Firefox, Chrome, and Edge**.
- **Groq Whisper STT auto-selected** (`groq:whisper-large-v3-turbo`) when `GROQ_API_KEY` is in Windows Credential Manager or env, with fallback to OpenAI or Gemini STT.
- **Modular TTS (`src/freefall/audio/tts.py`)** — zero extra dependencies:
  - `off` (default silent no-op).
  - `windows` / `sapi`: persistent `System.Speech` worker (`warmup()` hides cold `5,237.6 ms` startup; warm dispatch **`8.5 ms`**, barge-in `stop()` **`16.0 ms`**, configurable voice & speed `0.5–2.0×`).
  - `openai:<model>`: streaming `/v1/audio/speech` PCM16 24 kHz mono over pooled `httpx` (matches protocol `x-media` kind `3`).
  - `fake`: deterministic test double.
  - `split_sentences()` helper for low-latency streaming playback.
- **Windows mic verified**: installed pinned `sounddevice==0.5.6` (`freefall[voice]`); detected `Headset (OnePlus Nord Buds 3r)`.

## Remaining Gaps (Phase 2b / Phase 3)

1. **Windows Rust client audio I/O**: `clients/windows` still sends frames only (`audio_in` kind `2`).
2. **Sample rate alignment**: Protocol `x-media` specifies **24 kHz PCM16 mono** for `audio_in`/`voice_out`; `local_speech.py` and `whisper-local` use **16 kHz**. Add explicit low-overhead resampling and measure latency.
3. **Wake-word activation (optional)**: Opt-in only, clear privacy mic indicator, never forces continuous recording.
4. **Local STT benchmark**: Measure `parakeet:v3` / `whisper-local` vs. cloud STT on Windows 11.
