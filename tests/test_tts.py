"""Tests for the modular TTS layer (offline, no audio playback)."""

from __future__ import annotations

import asyncio
import sys

import pytest

from freefall.audio.tts import (
    FakeTTS,
    GeminiTTS,
    OffTTS,
    OpenAITTS,
    TTSError,
    WindowsSystemSpeechTTS,
    clamp_speed,
    make_tts,
    speed_to_sapi_rate,
    split_sentences,
)
from freefall.config import Config


def test_split_sentences_chunks_cleanly():
    assert split_sentences("") == []
    assert split_sentences("   ") == []
    assert split_sentences("Hello world. How are you? Ready!\nDone.") == [
        "Hello world.",
        "How are you?",
        "Ready!",
        "Done.",
    ]


def test_speed_clamping_and_sapi_rate():
    assert clamp_speed(0.1) == 0.5
    assert clamp_speed(1.0) == 1.0
    assert clamp_speed(5.0) == 2.0
    assert speed_to_sapi_rate(1.0) == 0
    assert speed_to_sapi_rate(0.5) == -5
    assert speed_to_sapi_rate(2.0) == 5


def test_make_tts_backends():
    cfg = Config()
    off = make_tts("off", cfg)
    assert isinstance(off, OffTTS)

    fake = make_tts("fake:test", cfg, voice="v1", speed=1.25)
    assert isinstance(fake, FakeTTS)
    assert fake.voice == "v1"
    assert fake.speed == 1.25

    win = make_tts("windows", cfg)
    assert isinstance(win, WindowsSystemSpeechTTS)

    oa = make_tts("openai:gpt-4o-mini-tts", cfg)
    assert isinstance(oa, OpenAITTS)

    gem = make_tts("gemini:gemini-3.8-flash-lite-tts", cfg, voice="aoede")
    assert isinstance(gem, GeminiTTS)
    assert gem.voice == "aoede"
    assert "aoede" in gem.list_voices()
    assert any(p["gender"] == "Female" for p in gem.list_voice_profiles())

    with pytest.raises(ValueError, match="unknown TTS backend"):
        make_tts("bogus:model", cfg)


def test_fake_tts_records_and_stops():
    tts = FakeTTS(voice="demo", speed=1.1)
    asyncio.run(tts.speak("Opening Chrome."))
    asyncio.run(tts.speak("   "))
    tts.stop()
    assert tts.spoken == ["Opening Chrome."]
    assert tts.stops == 1


def test_openai_tts_missing_key_refuses_cleanly(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    tts = OpenAITTS("gpt-4o-mini-tts", None, "https://api.openai.com/v1")
    assert tts.key_missing is True

    async def run():
        async for _ in tts.stream_pcm("hello"):
            pass

    with pytest.raises(TTSError, match="no API key"):
        asyncio.run(run())


def test_gemini_tts_missing_key_falls_back_cleanly(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    fb = FakeTTS(name="windows", voice="Microsoft Zira Desktop")
    tts = GeminiTTS("gemini-3.8-flash-lite-tts", None, voice="aoede", fallback=fb)
    assert tts.key_missing is True

    # Without fallback, raises TTSError cleanly.
    tts_no_fb = GeminiTTS("gemini-3.8-flash-lite-tts", None, voice="aoede")
    with pytest.raises(TTSError, match="no API key"):
        asyncio.run(tts_no_fb.speak("hello"))

    # With fallback, seamlessly speaks via fallback backend.
    asyncio.run(tts.speak("Hello ATLAS."))
    assert fb.spoken == ["Hello ATLAS."]
    assert tts.last_backend == "windows"
    assert tts._effective_voice() == "aoede"
    tts.voice = "Microsoft David Desktop"
    assert tts._effective_voice() == "achird"


def test_gemini_tts_supersedes_inflight_utterance_no_overlap(monkeypatch):
    played: list[str] = []
    started_first = asyncio.Event()
    release_first = asyncio.Event()

    fb = FakeTTS(name="windows")
    tts = GeminiTTS("gemini-3.8-flash-lite-tts", "dummy-key", voice="aoede", fallback=fb)

    async def fake_synth(text: str, *, model: str | None = None) -> bytes:
        if text == "first":
            started_first.set()
            await release_first.wait()
            return b"WAV1"
        return b"WAV2"

    def fake_play(wav_bytes: bytes, gen: int | None = None) -> None:
        if gen is None or tts._is_current(gen):
            played.append(wav_bytes.decode())

    monkeypatch.setattr(tts, "synthesize_wav", fake_synth)
    monkeypatch.setattr(tts, "_play_wav_sync", fake_play)

    async def scenario():
        t1 = asyncio.create_task(tts.speak("first"))
        await started_first.wait()
        await tts.speak("second")
        release_first.set()
        await t1

    asyncio.run(scenario())
    # Stale "first" synthesis MUST be dropped; only "second" plays!
    assert played == ["WAV2"]
    assert fb.spoken == []


def test_gemini_tts_429_stays_on_same_voice_and_matches_fallback_gender(monkeypatch):
    from freefall.providers.base import ProviderError

    tried_models: list[str] = []
    fb = FakeTTS(name="windows", voice="")
    tts = GeminiTTS("gemini-3.8-flash-lite-tts", "dummy-key", voice="aoede", fallback=fb)

    async def fail_lite(text: str, *, model: str | None = None) -> bytes:
        tried_models.append(str(model))
        if model == "gemini-3.8-flash-lite-tts":
            raise ProviderError("TTS HTTP 429: limit: 10 requests per day", status=429)
        return b"WAV_OK"

    played: list[str] = []
    monkeypatch.setattr(tts, "synthesize_wav", fail_lite)
    monkeypatch.setattr(tts, "_play_wav_sync", lambda wb, gen=None: played.append(wb.decode()))

    # 1. On 429 in flash-lite-tts, MUST switch model to flash-tts while KEEPING voice='aoede' (no fallback to David/Zira!).
    asyncio.run(tts.speak("hello"))
    assert tried_models == ["gemini-3.8-flash-lite-tts", "gemini-3.8-flash-tts"]
    assert played == ["WAV_OK"]
    assert tts.last_backend == "gemini:gemini-3.8-flash-tts"
    assert fb.spoken == []

    # 2. Next call skips cooled-down flash-lite-tts immediately (0 extra 429 round-trips).
    tried_models.clear()
    asyncio.run(tts.speak("again"))
    assert tried_models == ["gemini-3.8-flash-tts"]

    # 3. Matching Windows fallback voice locks gender (female -> Zira, male -> David).
    assert tts._matching_fallback_voice() == "Microsoft Zira Desktop"
    tts.voice = "achird"
    assert tts._matching_fallback_voice() == "Microsoft David Desktop"

    # 4. CooldownStore persists tts:<model> across restarts.
    from freefall.desktop.cooldowns import CooldownStore

    class _MemStore:
        def __init__(self):
            self.data: dict[str, float] = {}

        def is_cooling(self, key: str) -> bool:
            return key in self.data

        def set(self, key: str, seconds: float) -> None:
            self.data[key] = seconds

    store = _MemStore()
    tts2 = GeminiTTS("gemini-3.8-flash-lite-tts", "dummy-key", voice="aoede", cooldown_store=store)
    tts2._set_model_cooldown("gemini-3.8-flash-lite-tts", "Rate limit exceeded (retry in 2h10m)")
    assert "tts:gemini-3.8-flash-lite-tts" in store.data
    assert store.data["tts:gemini-3.8-flash-lite-tts"] == 7200.0  # capped at 2h
    assert tts2._candidate_models() == ["gemini-3.8-flash-tts"]


def test_gemini_tts_cache_and_speakable_trimmer(monkeypatch):
    from freefall.audio.tts import _speakable_text

    # Concise trimmer drops URLs/markdown and caps long responses.
    long_msg = "**Results** https://example.com/very/long/url " + ("word " * 80)
    trimmed = _speakable_text(long_msg)
    assert "https://" not in trimmed
    assert "**" not in trimmed
    assert len(trimmed) <= 185

    # Cache hit skips network synthesis completely (~2 ms).
    tts = GeminiTTS("gemini-3.8-flash-lite-tts", "dummy-key", voice="aoede")
    calls = {"n": 0}
    played: list[bytes] = []

    tts._cache_put("Opened Chrome.", b"\x00\x00" * 100)
    monkeypatch.setattr(tts, "_play_pcm24_sync", lambda pcm, gen=None: played.append(pcm))

    async def fail_if_called(*_a, **_kw):
        calls["n"] += 1
        raise AssertionError("network should not be called on cache hit")

    monkeypatch.setattr(tts, "stream_and_play_pcm", fail_if_called)
    monkeypatch.setattr(tts, "synthesize_wav", fail_if_called)
    asyncio.run(tts.speak("Opened Chrome."))
    assert tts.last_cache_hit is True
    assert calls["n"] == 0
    assert len(played) == 1


@pytest.mark.skipif(sys.platform != "win32", reason="Windows System.Speech only")
def test_windows_tts_lists_voices_and_closes():
    tts = WindowsSystemSpeechTTS()
    try:
        asyncio.run(tts.warmup())
        voices = tts.list_voices()
        assert isinstance(voices, list)
        assert len(voices) >= 1
        tts.stop()
    finally:
        tts.close()
