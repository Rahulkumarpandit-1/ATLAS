"""Tests for Skydive-style hands-free VAD voice loop (no hardware mic needed)."""

from __future__ import annotations

import asyncio
import math
import struct

from freefall.audio.handsfree import HandsFreeVoiceLoop


def _tone_pcm(freq: float, ms: int, *, amp: int = 8000, rate: int = 16000) -> bytes:
    n = rate * ms // 1000
    samples = [int(amp * math.sin(2.0 * math.pi * freq * i / rate)) for i in range(n)]
    return struct.pack(f"<{n}h", *samples)


def _silence_pcm(ms: int, *, rate: int = 16000) -> bytes:
    return b"\x00\x00" * (rate * ms // 1000)


class _DummyStream:
    def __init__(self):
        self.closed = False

    def stop(self):
        pass

    def close(self):
        self.closed = True


def test_handsfree_auto_endpoints_two_turns_without_repressing():
    seen_utterances: list[bytes] = []
    states: list[tuple[str, str]] = []

    async def on_utterance(pcm: bytes, rate: int) -> str:
        seen_utterances.append(pcm)
        return f"Done turn {len(seen_utterances)}"

    async def scenario():
        loop = asyncio.get_running_loop()
        hf = HandsFreeVoiceLoop(
            on_utterance=on_utterance,
            on_state=lambda s, t: states.append((s, t)),
            hangover_ms=200,
        )
        push_ref = {}

        def factory(push):
            push_ref["push"] = push
            return _DummyStream()

        hf.start(loop, stream_factory=factory)
        push = push_ref["push"]

        # Turn 1: silence -> speech -> silence (triggers auto-endpoint!)
        for _ in range(4):
            push(_silence_pcm(30))
        for _ in range(15):
            push(_tone_pcm(440, 30))
        for _ in range(12):
            push(_silence_pcm(30))

        await asyncio.sleep(1.2)
        assert len(seen_utterances) == 1

        # Turn 2: automatically resumes listening with NO second start() call!
        for _ in range(15):
            push(_tone_pcm(520, 30))
        for _ in range(12):
            push(_silence_pcm(30))

        await asyncio.sleep(1.2)
        assert len(seen_utterances) == 2
        hf.stop()

    asyncio.run(scenario())
    state_names = [s for s, _ in states]
    assert "listening" in state_names
    assert "speech" in state_names
    assert "thinking" in state_names
    assert "ok" in state_names
    assert state_names[-1] == "stopped"


def test_handsfree_resolves_approval_by_voice_mid_turn():
    approved_ev: asyncio.Event | None = None
    decisions: list[bool] = []

    async def on_utterance(pcm: bytes, rate: int) -> str:
        assert approved_ev is not None
        await asyncio.wait_for(approved_ev.wait(), timeout=3.0)
        return "Closed after voice approval."

    async def on_approval(pcm: bytes, rate: int) -> None:
        assert approved_ev is not None
        decisions.append(True)
        approved_ev.set()

    async def scenario():
        nonlocal approved_ev
        approved_ev = asyncio.Event()
        loop = asyncio.get_running_loop()
        waiting_flag = {"on": False}

        async def wrapped_turn(pcm: bytes, rate: int) -> str:
            waiting_flag["on"] = True
            try:
                return await on_utterance(pcm, rate)
            finally:
                waiting_flag["on"] = False

        hf = HandsFreeVoiceLoop(
            on_utterance=wrapped_turn,
            is_waiting_approval=lambda: waiting_flag["on"],
            on_approval_utterance=on_approval,
            hangover_ms=200,
        )
        push_ref = {}
        hf.start(loop, stream_factory=lambda push: (push_ref.setdefault("push", push), _DummyStream())[1])
        push = push_ref["push"]

        # Turn 1 enters approval wait.
        for _ in range(18):
            push(_tone_pcm(440, 30))
        for _ in range(12):
            push(_silence_pcm(30))
        await asyncio.sleep(0.35)
        assert waiting_flag["on"] is True

        # Second short utterance while waiting resolves approval via voice!
        for _ in range(12):
            push(_tone_pcm(600, 30))
        for _ in range(12):
            push(_silence_pcm(30))
        await asyncio.sleep(0.6)
        assert decisions == [True]
        assert waiting_flag["on"] is False
        hf.stop()

    asyncio.run(scenario())


def test_handsfree_interrupt_while_thinking_cancels_turn_and_unlocks():
    cancelled_events: list[str] = []
    seen_turns: list[int] = []

    async def on_utterance(pcm: bytes, rate: int) -> str:
        n = len(seen_turns) + 1
        seen_turns.append(n)
        if n == 1:
            try:
                await asyncio.sleep(10.0)
            except asyncio.CancelledError:
                cancelled_events.append("turn1_cancelled")
                raise
            return "too late"
        return "second turn ok"

    async def scenario():
        loop = asyncio.get_running_loop()
        interrupted = asyncio.Event()
        hf: HandsFreeVoiceLoop

        async def on_interrupt(pcm: bytes, rate: int) -> None:
            assert hf.interrupt_turn() is True
            interrupted.set()

        hf = HandsFreeVoiceLoop(
            on_utterance=on_utterance,
            is_waiting_approval=lambda: hf.is_busy,
            on_approval_utterance=on_interrupt,
            hangover_ms=200,
        )
        push_ref = {}
        hf.start(loop, stream_factory=lambda push: (push_ref.setdefault("push", push), _DummyStream())[1])
        push = push_ref["push"]

        # Turn 1 gets stuck "thinking".
        for _ in range(18):
            push(_tone_pcm(440, 30))
        for _ in range(12):
            push(_silence_pcm(30))
        await asyncio.sleep(0.2)
        assert hf.is_busy is True
        assert seen_turns == [1]

        # User says "ATLAS" mid-thinking -> cancels turn 1 and immediately unlocks mic!
        for _ in range(12):
            push(_tone_pcm(600, 30))
        for _ in range(12):
            push(_silence_pcm(30))
        await asyncio.wait_for(interrupted.wait(), timeout=2.0)
        await asyncio.sleep(0.05)
        assert cancelled_events == ["turn1_cancelled"]
        assert hf.is_busy is False

        # Turn 2 is immediately accepted without waiting 10 s for turn 1.
        for _ in range(18):
            push(_tone_pcm(520, 30))
        for _ in range(12):
            push(_silence_pcm(30))
        await asyncio.sleep(0.6)
        assert seen_turns == [1, 2]
        hf.stop()

    asyncio.run(scenario())
