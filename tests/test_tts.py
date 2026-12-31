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
