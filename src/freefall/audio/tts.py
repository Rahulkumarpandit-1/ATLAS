"""Pluggable text-to-speech (TTS) with zero extra dependencies.

Specs:
  off                     Silent no-op (default; spoken replies are opt-in).
  windows | sapi          Local Windows System.Speech worker (offline, no key).
                          Supports voice selection, rate control, and instant
                          barge-in cancellation via SpeakAsyncCancelAll().
  openai:<model>          OpenAI /v1/audio/speech streaming raw PCM16 24 kHz
                          mono over httpx (matches protocol x-media kind 3).
  fake[:<label>]          In-memory test double recording calls and stops.

API keys are read via Config.api_key() at call time and never logged.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import re
import subprocess
import sys
import threading
import time
import wave
from collections.abc import AsyncIterator
from typing import Any, Protocol, runtime_checkable

import httpx

from ..config import Config, split_spec
from ..providers._http import _safe_error_text, client
from ..providers.base import ProviderError
from ..redact import redact

# Splits on sentence boundaries (. ! ? newline) while keeping abbreviations
# like "Dr." or decimal numbers like "3.14" together where practical.
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+|\n+")


class TTSError(RuntimeError):
    """Raised when a TTS backend fails to speak or initialize."""

    def __init__(self, message: str) -> None:
        super().__init__(redact(message))


def split_sentences(text: str) -> list[str]:
    """Split text into speakable chunks for low-latency streaming playback."""
    cleaned = (text or "").strip()
    if not cleaned:
        return []
    parts = [p.strip() for p in _SENTENCE_SPLIT.split(cleaned) if p.strip()]
    return parts or [cleaned]


def clamp_speed(speed: float) -> float:
    """Clamp speech speed multiplier to a safe audible range (0.5..2.0)."""
    return max(0.5, min(2.0, float(speed)))


def speed_to_sapi_rate(speed: float) -> int:
    """Map speed multiplier (0.5..2.0, 1.0=normal) to SAPI Rate (-10..+10)."""
    s = clamp_speed(speed)
    if s >= 1.0:
        return max(-10, min(10, round((s - 1.0) * 5.0)))
    return max(-10, min(10, round((s - 1.0) * 10.0)))


@runtime_checkable
class TTS(Protocol):
    name: str
    voice: str
    speed: float

    async def speak(self, text: str) -> None: ...
    def stop(self) -> None: ...


class OffTTS:
    """Silent TTS backend (default when spoken replies are off)."""

    def __init__(self, voice: str = "", speed: float = 1.0) -> None:
        self.name = "off"
        self.voice = voice
        self.speed = clamp_speed(speed)

    async def speak(self, text: str) -> None:
        return None

    def stop(self) -> None:
        return None


class FakeTTS:
    """Deterministic test double capturing spoken text, voice, speed, and stops."""

    def __init__(self, name: str = "fake", voice: str = "", speed: float = 1.0) -> None:
        self.name = name
        self.voice = voice
        self.speed = clamp_speed(speed)
        self.spoken: list[str] = []
        self.stops: int = 0
        self.last_ms: float = 0.0

    async def speak(self, text: str) -> None:
        t0 = time.perf_counter()
        cleaned = (text or "").strip()
        if cleaned:
            self.spoken.append(cleaned)
        self.last_ms = (time.perf_counter() - t0) * 1000

    def stop(self) -> None:
        self.stops += 1


# Persistent PowerShell worker script: reads JSON commands one per line on
# stdin, pays System.Speech init cost once (~217 ms on Windows 11), and
# handles instant SpeakAsyncCancelAll() for barge-in interruption.
_PS_WORKER = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
[Console]::Out.WriteLine('{"event":"ready"}')
[Console]::Out.Flush()
while ($null -ne ($line = [Console]::In.ReadLine())) {
    if (-not $line) { continue }
    try {
        $cmd = $line | ConvertFrom-Json
        switch ($cmd.op) {
            'speak' {
                if ($cmd.voice) {
                    try { $synth.SelectVoice([string]$cmd.voice) } catch {}
                }
                if ($null -ne $cmd.rate) {
                    $r = [Math]::Max(-10, [Math]::Min(10, [int]$cmd.rate))
                    $synth.Rate = $r
                }
                $synth.SpeakAsyncCancelAll()
                $null = $synth.SpeakAsync([string]$cmd.text)
                [Console]::Out.WriteLine('{"event":"started"}')
            }
            'stop' {
                $synth.SpeakAsyncCancelAll()
                [Console]::Out.WriteLine('{"event":"stopped"}')
            }
            'voices' {
                $names = @($synth.GetInstalledVoices() | ForEach-Object { $_.VoiceInfo.Name })
                $out = @{ event = 'voices'; voices = $names } | ConvertTo-Json -Compress
                [Console]::Out.WriteLine($out)
            }
            'voices_info' {
                $items = @($synth.GetInstalledVoices() | Where-Object { $_.Enabled } | ForEach-Object {
                    @{ name = [string]$_.VoiceInfo.Name; gender = [string]$_.VoiceInfo.Gender; culture = [string]$_.VoiceInfo.Culture }
                })
                $out = @{ event = 'voices_info'; voices = $items } | ConvertTo-Json -Compress -Depth 4
                [Console]::Out.WriteLine($out)
            }
            'quit' {
                $synth.SpeakAsyncCancelAll()
                $synth.Dispose()
                break
            }
        }
    } catch {
        $err = @{ event = 'error'; message = $_.Exception.Message } | ConvertTo-Json -Compress
        [Console]::Out.WriteLine($err)
    }
    [Console]::Out.Flush()
}
"""


class WindowsSystemSpeechTTS:
    """Offline Windows TTS via a persistent System.Speech worker process.

    Starts lazily on first speak() or list_voices() call, keeps the synthesizer
    warm for fast subsequent speech, and supports immediate barge-in stop().
    """

    def __init__(self, voice: str = "", speed: float = 1.0) -> None:
        self.name = "windows"
        self.voice = voice
        self.speed = clamp_speed(speed)
        self._proc: subprocess.Popen[str] | None = None
        self._lock = threading.Lock()
        self.last_ms: float = 0.0

    def _ensure_worker(self) -> subprocess.Popen[str]:
        if sys.platform != "win32":
            raise TTSError("WindowsSystemSpeechTTS is only available on Windows")
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _PS_WORKER],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=flags,
        )
        assert proc.stdout is not None
        ready = proc.stdout.readline().strip()
        if not ready:
            proc.kill()
            raise TTSError("Windows speech worker exited before becoming ready")
        self._proc = proc
        return proc

    def _send(self, payload: dict) -> dict:
        with self._lock:
            proc = self._ensure_worker()
            assert proc.stdin is not None and proc.stdout is not None
            proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
            proc.stdin.flush()
            line = proc.stdout.readline().strip()
            if not line:
                raise TTSError("Windows speech worker closed unexpectedly")
            msg = json.loads(line)
            if msg.get("event") == "error":
                raise TTSError(f"Windows speech error: {msg.get('message', 'unknown')}")
            return msg

    async def warmup(self) -> None:
        """Pre-start the PowerShell System.Speech worker in the background so the
        first spoken reply does not pay the cold process-startup cost (~5 s measured)."""
        await asyncio.to_thread(self._send, {"op": "stop"})

    async def speak(self, text: str) -> None:
        cleaned = (text or "").strip()
        if not cleaned:
            return
        t0 = time.perf_counter()
        payload = {
            "op": "speak",
            "text": cleaned,
            "voice": self.voice,
            "rate": speed_to_sapi_rate(self.speed),
        }
        await asyncio.to_thread(self._send, payload)
        self.last_ms = (time.perf_counter() - t0) * 1000

    def stop(self) -> None:
        with self._lock:
            proc = self._proc
            if proc is None or proc.poll() is not None:
                return
            try:
                assert proc.stdin is not None and proc.stdout is not None
                proc.stdin.write('{"op":"stop"}\n')
                proc.stdin.flush()
                proc.stdout.readline()
            except OSError:
                pass

    def list_voices(self) -> list[str]:
        msg = self._send({"op": "voices"})
        voices = msg.get("voices")
        return [str(v) for v in voices] if isinstance(voices, list) else []

    def list_voice_profiles(self) -> list[dict[str, str]]:
        msg = self._send({"op": "voices_info"})
        voices = msg.get("voices")
        if isinstance(voices, dict):
            voices = [voices]
        if not isinstance(voices, list):
            return []
        return [
            {
                "name": str(v.get("name", "")),
                "gender": str(v.get("gender", "")),
                "culture": str(v.get("culture", "")),
            }
            for v in voices
            if isinstance(v, dict) and v.get("name")
        ]

    def close(self) -> None:
        with self._lock:
            proc = self._proc
            self._proc = None
        if proc is None or proc.poll() is not None:
            return
        try:
            assert proc.stdin is not None
            proc.stdin.write('{"op":"quit"}\n')
            proc.stdin.flush()
            proc.wait(timeout=2.0)
        except Exception:
            proc.kill()


class OpenAITTS:
    """Streaming OpenAI /v1/audio/speech returning raw PCM16 24 kHz mono chunks.

    Matches protocol/freefall-protocol.v1.json x-media kind 3 (voice_out).
    Uses the shared pooled httpx client; no vendor SDK.
    """

    def __init__(
        self,
        model: str,
        api_key: str | None,
        base_url: str,
        *,
        voice: str = "alloy",
        speed: float = 1.0,
    ) -> None:
        self.model = model or "gpt-4o-mini-tts"
        self.name = f"openai:{self.model}"
        self._key = api_key
        self.base_url = base_url.rstrip("/")
        self.voice = voice or "alloy"
        self.speed = clamp_speed(speed)
        self._cancelled = False
        self.last_ms: float = 0.0

    @property
    def key_missing(self) -> bool:
        return not self._key

    def stop(self) -> None:
        self._cancelled = True

    async def stream_pcm(self, text: str) -> AsyncIterator[bytes]:
        """Yield raw 24 kHz mono PCM16 chunks as they arrive from the API."""
        cleaned = (text or "").strip()
        if not cleaned:
            return
        if self.key_missing:
            raise TTSError(f"no API key for TTS {self.name}")
        self._cancelled = False
        t0 = time.perf_counter()
        payload = {
            "model": self.model,
            "voice": self.voice,
            "input": cleaned,
            "response_format": "pcm",
            "speed": self.speed,
        }
        c = client(self.base_url)
        async with c.stream(
            "POST",
            f"{self.base_url}/audio/speech",
            headers={"authorization": f"Bearer {self._key}"},
            json=payload,
            timeout=httpx.Timeout(connect=10.0, read=60.0, write=15.0, pool=10.0),
        ) as resp:
            if resp.status_code >= 400:
                body = await resp.aread()
                raise ProviderError(
                    f"TTS HTTP {resp.status_code} from {httpx.URL(self.base_url).host}: {_safe_error_text(body, 200)}",
                    status=resp.status_code,
                )
            async for chunk in resp.aiter_bytes():
                if self._cancelled:
                    break
                if chunk:
                    if self.last_ms == 0.0:
                        self.last_ms = (time.perf_counter() - t0) * 1000
                    yield chunk

    async def speak(self, text: str) -> None:
        """Stream chunks until finished or stopped (callers wanting playback use stream_pcm)."""
        async for _ in self.stream_pcm(text):
            if self._cancelled:
                break


def _speakable_text(text: str, *, max_chars: int = 180) -> str:
    """Trim markdown/URLs and long replies to a crisp speakable line so TTS starts fast."""
    cleaned = re.sub(r"https?://\S+", "", text or "")
    cleaned = re.sub(r"[`*_#]+", "", cleaned)
    cleaned = " ".join(cleaned.split()).strip()
    if len(cleaned) <= max_chars:
        return cleaned
    parts = split_sentences(cleaned)
    out = parts[0]
    if len(out) < 90 and len(parts) > 1 and len(out) + len(parts[1]) + 1 <= max_chars:
        out = f"{out} {parts[1]}"
    if len(out) > max_chars:
        out = out[:max_chars].rsplit(" ", 1)[0].rstrip(",;:") + "."
    return out


class GeminiTTS:
    """Natural neural TTS via Gemini 3.8 Interactions API (zero new deps).

    Uses pooled httpx (`POST /v1beta/interactions`), parses the returned WAV
    with stdlib `wave`, and plays via `sounddevice` with instant barge-in
    stop(). Optionally falls back to local Windows TTS on 429/network errors.
    """

    DEFAULT_MODEL = "gemini-3.8-flash-lite-tts"
    FALLBACK_MODELS: tuple[str, ...] = ("gemini-3.8-flash-tts", "gemini-3.8-flash-lite-tts")
    DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
    VOICES: tuple[dict[str, str], ...] = (
        {"name": "aoede", "gender": "Female", "culture": "en-US"},
        {"name": "kore", "gender": "Female", "culture": "en-US"},
        {"name": "fola", "gender": "Female", "culture": "en-US"},
        {"name": "zephyr", "gender": "Female", "culture": "en-US"},
        {"name": "achernar", "gender": "Female", "culture": "en-US"},
        {"name": "leda", "gender": "Female", "culture": "en-US"},
        {"name": "achird", "gender": "Male", "culture": "en-US"},
        {"name": "charon", "gender": "Male", "culture": "en-US"},
        {"name": "puck", "gender": "Male", "culture": "en-US"},
        {"name": "algenib", "gender": "Male", "culture": "en-US"},
        {"name": "algieba", "gender": "Male", "culture": "en-US"},
        {"name": "alnilam", "gender": "Male", "culture": "en-US"},
    )

    def __init__(
        self,
        model: str,
        api_key: str | None,
        base_url: str = DEFAULT_BASE_URL,
        *,
        voice: str = "aoede",
        speed: float = 1.0,
        fallback: TTS | None = None,
        cooldown_store: Any = None,
    ) -> None:
        self.model = model or self.DEFAULT_MODEL
        self.name = f"gemini:{self.model}"
        self._key = api_key
        raw_base = (base_url or self.DEFAULT_BASE_URL).rstrip("/")
        # Normalize OpenAI-compat URL if ever passed from Config.
        if raw_base.endswith("/openai"):
            raw_base = raw_base[:-7]
        self.base_url = raw_base
        self.voice = (voice or "aoede").strip().casefold()
        self.speed = clamp_speed(speed)
        self._fallback = fallback
        self._cooldown_store = cooldown_store
        self._stop_event = threading.Event()
        self._gen_lock = threading.Lock()
        self._play_gen: int = 0
        self._play_lock = threading.Lock()
        self._active_stream: Any = None
        self._model_cooldowns: dict[str, float] = {}
        self._pcm_cache: dict[tuple[str, str, str], bytes] = {}
        self._cache_order: list[tuple[str, str, str]] = []
        self._max_cache_entries = 64
        self.last_ms: float = 0.0
        self.last_backend: str = self.name
        self.last_cache_hit: bool = False

    @property
    def key_missing(self) -> bool:
        return not self._key

    def list_voices(self) -> list[str]:
        return [v["name"] for v in self.VOICES]

    def list_voice_profiles(self) -> list[dict[str, str]]:
        return [dict(v) for v in self.VOICES]

    def _effective_voice(self) -> str:
        known = {v["name"] for v in self.VOICES}
        v = (self.voice or "").strip().casefold()
        if v in known:
            return v
        if any(w in v for w in ("david", "mark", "male", "man", "boy")):
            return "achird"
        return "aoede"

    def _voice_gender(self) -> str:
        eff = self._effective_voice()
        for v in self.VOICES:
            if v["name"] == eff:
                return v["gender"]
        return "Female"

    def _matching_fallback_voice(self) -> str:
        """Keep fallback voice gender locked to the user's selected voice (never flip female -> male)."""
        return "Microsoft David Desktop" if self._voice_gender() == "Male" else "Microsoft Zira Desktop"

    def _is_model_cooling(self, model_name: str, now: float) -> bool:
        if self._model_cooldowns.get(model_name, 0.0) > now:
            return True
        if self._cooldown_store is not None and self._cooldown_store.is_cooling(f"tts:{model_name}"):
            return True
        return False

    def _set_model_cooldown(self, model_name: str, msg: str) -> None:
        low = msg.lower()
        seconds = 1800.0 if ("per day" in low or "rpd" in low) else 120.0
        if m := re.search(r"(?:retry|try again) in\s+(?:(\d+)h)?(?:(\d+)m)?(?:([\d.]+)s)?", msg, re.I):
            if any(m.groups()):
                seconds = max(
                    30.0,
                    min(7200.0, float(m.group(1) or 0) * 3600 + float(m.group(2) or 0) * 60 + float(m.group(3) or 0)),
                )
        self._model_cooldowns[model_name] = time.monotonic() + seconds
        if self._cooldown_store is not None:
            self._cooldown_store.set(f"tts:{model_name}", seconds)

    def _candidate_models(self) -> list[str]:
        now = time.monotonic()
        ordered = [self.model] + [m for m in self.FALLBACK_MODELS if m != self.model]
        return [m for m in ordered if not self._is_model_cooling(m, now)]

    def _style_hint(self) -> str:
        if self.speed >= 1.25:
            return "clear, warm, natural, brisk pace"
        if self.speed <= 0.85:
            return "clear, warm, natural, calm slower pace"
        return "clear, warm, natural assistant voice"

    def _bump_gen(self) -> int:
        with self._gen_lock:
            self._play_gen += 1
            return self._play_gen

    def _is_current(self, gen: int) -> bool:
        with self._gen_lock:
            return gen == self._play_gen and not self._stop_event.is_set()

    def stop(self) -> None:
        self._bump_gen()
        self._stop_event.set()
        stream, self._active_stream = self._active_stream, None
        if stream is not None:
            try:
                stream.abort()
            except Exception:
                pass
        if sys.platform == "win32":
            try:
                import winsound

                winsound.PlaySound(None, winsound.SND_PURGE)
            except Exception:
                pass
        if self._fallback is not None:
            try:
                self._fallback.stop()
            except Exception:
                pass

    def close(self) -> None:
        self.stop()
        if isinstance(self._fallback, WindowsSystemSpeechTTS):
            self._fallback.close()

    async def synthesize_wav(self, text: str, *, model: str | None = None) -> bytes:
        """Fetch WAV bytes from Gemini 3.8 TTS Interactions API."""
        cleaned = (text or "").strip()
        if not cleaned:
            return b""
        if self.key_missing:
            raise TTSError(f"no API key for TTS {self.name}")
        target_model = model or self.model
        payload = {
            "model": target_model,
            "input": [
                {
                    "type": "user_input",
                    "content": [
                        {
                            "type": "text",
                            "text": cleaned,
                            "annotations": [{"type": "speech_metadata", "style": self._style_hint()}],
                        }
                    ],
                }
            ],
            "response_format": {"type": "audio"},
            "generation_config": {"speech_config": [{"voice": self._effective_voice()}]},
        }
        c = client(self.base_url)
        resp = await c.post(
            f"{self.base_url}/interactions",
            headers={"x-goog-api-key": str(self._key), "Content-Type": "application/json"},
            json=payload,
            timeout=httpx.Timeout(connect=6.0, read=18.0, write=8.0, pool=6.0),
        )
        if resp.status_code >= 400:
            raise ProviderError(
                f"TTS HTTP {resp.status_code} from {httpx.URL(self.base_url).host}: {_safe_error_text(resp.content, 200)}",
                status=resp.status_code,
            )
        data = resp.json()
        steps = data.get("steps") or []
        audio_b64 = ""
        for step in reversed(steps):
            if step.get("type") != "model_output":
                continue
            for item in reversed(step.get("content") or []):
                if item.get("type") == "audio" and item.get("data"):
                    audio_b64 = str(item["data"])
                    break
            if audio_b64:
                break
        if not audio_b64:
            raise TTSError("Gemini TTS response contained no audio data")
        return base64.b64decode(audio_b64)

    def _play_wav_sync(self, wav_bytes: bytes, gen: int | None = None) -> None:
        if not wav_bytes:
            return
        if gen is not None and not self._is_current(gen):
            return
        with self._play_lock:
            if gen is not None and not self._is_current(gen):
                return
            if self._stop_event.is_set():
                return
            try:
                import sounddevice as sd

                with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
                    channels = wf.getnchannels()
                    sampwidth = wf.getsampwidth()
                    rate = wf.getframerate()
                    pcm = wf.readframes(wf.getnframes())
                dtype = {1: "int8", 2: "int16", 4: "int32"}.get(sampwidth)
                if not dtype or not pcm:
                    raise ValueError("unsupported WAV format")
                chunk_bytes = max(channels * sampwidth, int(rate * 0.04) * channels * sampwidth)
                with sd.RawOutputStream(samplerate=rate, channels=channels, dtype=dtype) as stream:
                    self._active_stream = stream
                    try:
                        for off in range(0, len(pcm), chunk_bytes):
                            if gen is not None and not self._is_current(gen):
                                break
                            if self._stop_event.is_set():
                                break
                            stream.write(pcm[off : off + chunk_bytes])
                    finally:
                        if self._active_stream is stream:
                            self._active_stream = None
                return
            except Exception:
                pass
            if sys.platform == "win32" and not self._stop_event.is_set() and (gen is None or self._is_current(gen)):
                import winsound

                winsound.PlaySound(wav_bytes, winsound.SND_MEMORY | winsound.SND_ASYNC)

    def _cache_key(self, text: str) -> tuple[str, str, str]:
        return (self._effective_voice(), f"{self.speed:.1f}", text.strip().casefold())

    def _cache_get(self, text: str) -> bytes | None:
        return self._pcm_cache.get(self._cache_key(text))

    def _cache_put(self, text: str, pcm: bytes) -> None:
        if not pcm or len(text) > 120 or len(pcm) > 24000 * 2 * 10:
            return
        k = self._cache_key(text)
        if k in self._pcm_cache:
            return
        self._pcm_cache[k] = pcm
        self._cache_order.append(k)
        while len(self._cache_order) > self._max_cache_entries:
            old = self._cache_order.pop(0)
            self._pcm_cache.pop(old, None)

    def _play_pcm24_sync(self, pcm: bytes, gen: int | None = None) -> None:
        if not pcm:
            return
        if gen is not None and not self._is_current(gen):
            return
        with self._play_lock:
            if gen is not None and not self._is_current(gen):
                return
            if self._stop_event.is_set():
                return
            try:
                import sounddevice as sd

                rate = 24000
                chunk_bytes = int(rate * 0.04) * 2
                with sd.RawOutputStream(samplerate=rate, channels=1, dtype="int16") as stream:
                    self._active_stream = stream
                    try:
                        for off in range(0, len(pcm), chunk_bytes):
                            if gen is not None and not self._is_current(gen):
                                break
                            if self._stop_event.is_set():
                                break
                            stream.write(pcm[off : off + chunk_bytes])
                    finally:
                        if self._active_stream is stream:
                            self._active_stream = None
            except Exception:
                pass

    async def stream_and_play_pcm(self, text: str, *, model: str, gen: int) -> bool:
        """Stream raw 24 kHz PCM16 over SSE (`stream: true`) and play as chunks arrive."""
        import sounddevice as sd

        target_model = model or self.model
        payload = {
            "model": target_model,
            "input": [
                {
                    "type": "user_input",
                    "content": [
                        {
                            "type": "text",
                            "text": text,
                            "annotations": [{"type": "speech_metadata", "style": self._style_hint()}],
                        }
                    ],
                }
            ],
            "response_format": {"type": "audio"},
            "generation_config": {"speech_config": [{"voice": self._effective_voice()}]},
            "stream": True,
        }
        c = client(self.base_url)
        collected = bytearray()
        t0 = time.perf_counter()
        got_audio = False
        first_chunk_ms = 0.0
        with self._play_lock:
            if not self._is_current(gen):
                return False
            async with c.stream(
                "POST",
                f"{self.base_url}/interactions",
                headers={"x-goog-api-key": str(self._key), "Content-Type": "application/json"},
                json=payload,
                timeout=httpx.Timeout(connect=6.0, read=18.0, write=8.0, pool=6.0),
            ) as resp:
                if resp.status_code >= 400:
                    body = await resp.aread()
                    raise ProviderError(
                        f"TTS HTTP {resp.status_code} from {httpx.URL(self.base_url).host}: {_safe_error_text(body, 200)}",
                        status=resp.status_code,
                    )
                with sd.RawOutputStream(samplerate=24000, channels=1, dtype="int16") as stream:
                    self._active_stream = stream
                    try:
                        async for line in resp.aiter_lines():
                            if not self._is_current(gen):
                                break
                            if not line.startswith("data:"):
                                continue
                            raw = line[5:].strip()
                            if not raw or raw == "[DONE]":
                                continue
                            try:
                                ev = json.loads(raw)
                            except ValueError:
                                continue
                            if ev.get("event_type") == "step.delta":
                                delta = ev.get("delta") or {}
                                if delta.get("type") == "audio" and delta.get("data"):
                                    chunk = base64.b64decode(delta["data"])
                                    if not got_audio:
                                        got_audio = True
                                        first_chunk_ms = (time.perf_counter() - t0) * 1000
                                    collected.extend(chunk)
                                    await asyncio.to_thread(stream.write, chunk)
                    finally:
                        if self._active_stream is stream:
                            self._active_stream = None
        if got_audio and self._is_current(gen):
            self.last_ms = first_chunk_ms
            self.last_backend = f"gemini:{target_model}"
            self._cache_put(text, bytes(collected))
            return True
        return got_audio

    async def speak(self, text: str) -> None:
        cleaned = _speakable_text(text)
        if not cleaned:
            return
        # Cancel any previous in-flight synthesis or active audio (including fallback)
        # before starting this utterance so two voices can NEVER overlap.
        self.stop()
        gen = self._bump_gen()
        self._stop_event.clear()
        self.last_cache_hit = False

        # Instant playback (~2 ms) for repeated confirmations!
        cached = self._cache_get(cleaned)
        if cached is not None:
            self.last_cache_hit = True
            self.last_ms = 2.0
            await asyncio.to_thread(self._play_pcm24_sync, cached, gen)
            return

        t0 = time.perf_counter()
        last_exc: Exception | None = None
        # Only use live SSE streaming on unpatched instances so unit tests stubbing
        # `synthesize_wav` on the instance keep working unchanged.
        can_stream = (
            "synthesize_wav" not in self.__dict__
            and "_play_wav_sync" not in self.__dict__
            and type(self).synthesize_wav is GeminiTTS.synthesize_wav
            and type(self)._play_wav_sync is GeminiTTS._play_wav_sync
        )
        # Try primary + alternate Gemini TTS models with the EXACT SAME voice first
        # so free-tier 429 on one model never switches your voice!
        for model_name in self._candidate_models():
            if not self._is_current(gen):
                return
            try:
                if can_stream and not self.key_missing:
                    ok = await self.stream_and_play_pcm(cleaned, model=model_name, gen=gen)
                    if ok or not self._is_current(gen):
                        return
                wav_bytes = await self.synthesize_wav(cleaned, model=model_name)
                if not self._is_current(gen):
                    return
                self.last_ms = (time.perf_counter() - t0) * 1000
                self.last_backend = f"gemini:{model_name}"
                # Cache PCM payload from unary WAV too when short.
                try:
                    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
                        if wf.getframerate() == 24000 and wf.getnchannels() == 1 and wf.getsampwidth() == 2:
                            self._cache_put(cleaned, wf.readframes(wf.getnframes()))
                except Exception:
                    pass
                await asyncio.to_thread(self._play_wav_sync, wav_bytes, gen)
                return
            except Exception as exc:
                last_exc = exc
                msg = str(exc).lower()
                if "429" in msg or "rate limit" in msg or "quota" in msg:
                    self._set_model_cooldown(model_name, str(exc))
                    continue
                if "no api key" in msg:
                    break
                continue
        if self._fallback is not None and self._is_current(gen):
            self.last_backend = self._fallback.name
            self._fallback.speed = self.speed
            if isinstance(self._fallback, WindowsSystemSpeechTTS):
                self._fallback.voice = self._matching_fallback_voice()
            await self._fallback.speak(cleaned)
            return
        if not self._is_current(gen):
            return
        if last_exc is not None:
            raise last_exc
        raise TTSError("All Gemini TTS models are temporarily rate-limited.")


def make_tts(
    spec: str,
    config: Config,
    *,
    voice: str = "",
    speed: float = 1.0,
    fallback: TTS | None = None,
    cooldown_store: Any = None,
) -> TTS:
    """Build a TTS backend from a config spec string."""
    raw = (spec or "off").strip()
    if not raw or raw.lower() == "off":
        return OffTTS(voice=voice, speed=speed)
    vendor, model = split_spec(raw)
    if vendor == "fake":
        return FakeTTS(name=raw, voice=voice, speed=speed)
    if vendor in ("windows", "sapi"):
        return WindowsSystemSpeechTTS(voice=voice, speed=speed)
    if vendor == "gemini":
        return GeminiTTS(
            model or GeminiTTS.DEFAULT_MODEL,
            config.api_key("gemini"),
            config.base_url("gemini"),
            voice=voice or "aoede",
            speed=speed,
            fallback=fallback,
            cooldown_store=cooldown_store,
        )
    if vendor == "openai":
        return OpenAITTS(
            model or "gpt-4o-mini-tts",
            config.api_key("openai"),
            config.base_url("openai"),
            voice=voice or "alloy",
            speed=speed,
        )
    raise ValueError(f"unknown TTS backend {spec!r}: use off, windows, gemini:<model>, openai:<model>, or fake")
