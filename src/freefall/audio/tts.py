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
import json
import re
import subprocess
import sys
import threading
import time
from collections.abc import AsyncIterator
from typing import Protocol, runtime_checkable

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


def make_tts(spec: str, config: Config, *, voice: str = "", speed: float = 1.0) -> TTS:
    """Build a TTS backend from a config spec string."""
    raw = (spec or "off").strip()
    if not raw or raw.lower() == "off":
        return OffTTS(voice=voice, speed=speed)
    vendor, model = split_spec(raw)
    if vendor == "fake":
        return FakeTTS(name=raw, voice=voice, speed=speed)
    if vendor in ("windows", "sapi"):
        return WindowsSystemSpeechTTS(voice=voice, speed=speed)
    if vendor == "openai":
        return OpenAITTS(
            model or "gpt-4o-mini-tts",
            config.api_key("openai"),
            config.base_url("openai"),
            voice=voice or "alloy",
            speed=speed,
        )
    raise ValueError(f"unknown TTS backend {spec!r}: use off, windows, openai:<model>, or fake")
