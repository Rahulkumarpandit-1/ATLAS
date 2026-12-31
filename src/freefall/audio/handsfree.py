"""Hands-free conversational voice loop for ATLAS reusing EnergyVAD.

Flow (explicit opt-in; NEVER records unless started by user):
1. User presses Ctrl+Alt+Space (or clicks Hands-Free / Mic) ONCE.
2. Floating pill shows "Listening…" continuously while the stream is open.
3. `EnergyVAD` detects speech start and automatic end-of-speech
   (~650 ms silence hangover, plus noise escape for fans/hum).
4. Utterance is automatically transcribed and executed — NO second button press!
5. Reply is shown in the pill (and spoken if TTS is enabled).
6. Loop AUTOMATICALLY returns to "Listening…" for the next command until the
   user presses Ctrl+Alt+Space / Stop to end the session.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Awaitable, Callable
from typing import Any

from .vad import EnergyVAD, rms_dbfs

MIN_UTTERANCE_BYTES = int(16000 * 2 * 0.45)  # 0.45 s at 16 kHz PCM16 (skips clicks/coughs)
MIN_APPROVAL_BYTES = int(16000 * 2 * 0.25)   # 0.25 s allows short "yes" / "no" / "deny"
MIN_WAKE_BYTES = int(16000 * 2 * 0.22)       # 0.22 s catches crisp "Start" / "ATLAS"
MIN_SPEECH_DB = -38.0
POST_REPLY_COOLDOWN_S = 0.25  # brief echo guard without eating user's next phrase


class HandsFreeVoiceLoop:
    """Continuous VAD-endpointed voice loop with automatic multi-turn resume."""

    def __init__(
        self,
        *,
        on_utterance: Callable[[bytes, int], Awaitable[str]],
        on_state: Callable[[str, str], None] | None = None,
        on_barge_in: Callable[[], None] | None = None,
        is_waiting_approval: Callable[[], bool] | None = None,
        on_approval_utterance: Callable[[bytes, int], Awaitable[None]] | None = None,
        is_paused: Callable[[], bool] | None = None,
        rate: int = 16000,
        chunk_ms: int = 30,
        hangover_ms: int = 850,
        device: int | None = None,
    ) -> None:
        self._on_utterance = on_utterance
        self._on_state = on_state
        self._on_barge_in = on_barge_in
        self._is_waiting_approval = is_waiting_approval
        self._on_approval_utterance = on_approval_utterance
        self._is_paused = is_paused
        self._rate = rate
        self._chunk_ms = chunk_ms
        self._hangover_ms = hangover_ms
        self._device = device

        self._active = False
        self._paused_until = 0.0
        self._stream = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._queue: asyncio.Queue[bytes] | None = None
        self._task: asyncio.Task[None] | None = None
        self._turn_task: asyncio.Task[None] | None = None
        self._approval_task: asyncio.Task[None] | None = None
        self._lock = threading.Lock()
        self._busy = False
        self._approval_busy = False

    @property
    def active(self) -> bool:
        return self._active

    @property
    def is_busy(self) -> bool:
        return self._busy

    def set_device(self, device: int | None) -> None:
        self._device = device

    def _emit(self, state: str, text: str) -> None:
        if self._on_state is not None:
            try:
                self._on_state(state, text)
            except Exception:
                pass

    def start(self, loop: asyncio.AbstractEventLoop, *, stream_factory: Any = None) -> None:
        """Start hands-free listening on `loop`. Never records unless explicitly called."""
        if self._active:
            return
        self._loop = loop
        self._queue = asyncio.Queue(maxsize=200)
        self._active = True
        self._paused_until = 0.0
        self._busy = False

        if stream_factory is None:
            import sounddevice as sd

            def _cb(indata, _frames, _time_info, _status) -> None:
                if not self._active or self._queue is None or self._loop is None:
                    return
                chunk = bytes(indata)
                try:
                    self._loop.call_soon_threadsafe(self._enqueue_nowait, chunk)
                except RuntimeError:
                    pass

            blocksize = self._rate * self._chunk_ms // 1000
            stream = sd.RawInputStream(
                samplerate=self._rate,
                channels=1,
                dtype="int16",
                blocksize=blocksize,
                device=self._device,
                callback=_cb,
            )
            stream.start()
            self._stream = stream
        else:
            self._stream = stream_factory(self._enqueue_from_test)

        self._emit("listening", "Listening… speak naturally (Ctrl+Alt+Space to stop)")
        self._task = loop.create_task(self._run())

    def _enqueue_from_test(self, chunk: bytes) -> None:
        if self._active and self._queue is not None and self._loop is not None:
            self._loop.call_soon_threadsafe(self._enqueue_nowait, chunk)

    def _enqueue_nowait(self, chunk: bytes) -> None:
        if self._queue is None:
            return
        if self._queue.full():
            try:
                self._queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        self._queue.put_nowait(chunk)

    def stop(self) -> None:
        if not self._active:
            return
        self._active = False
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.stop()
            except Exception:
                pass
            try:
                stream.close()
            except Exception:
                pass
        for t in (self._turn_task, self._approval_task, self._task):
            if t is not None and not t.done():
                t.cancel()
        self._turn_task = None
        self._approval_task = None
        self._task = None
        self._busy = False
        self._approval_busy = False
        self._emit("stopped", "")

    def interrupt_turn(self) -> bool:
        """Cancel the in-flight utterance turn and immediately unlock listening."""
        turn = self._turn_task
        current: asyncio.Task[Any] | None = None
        try:
            current = asyncio.current_task()
        except RuntimeError:
            pass
        cancelled = False
        if turn is not None and turn is not current and not turn.done():
            turn.cancel()
            cancelled = True
        if turn is not current:
            self._turn_task = None
            self._busy = False
            self._paused_until = 0.0
        return cancelled

    def replace_turn(self, run_coro: Callable[[], Awaitable[str]]) -> None:
        """Cancel any active turn and run `run_coro` as the tracked active turn."""
        self.interrupt_turn()
        self._busy = True
        self._paused_until = 0.0
        self._turn_task = asyncio.create_task(self._run_turn(coro_factory=run_coro))

    def _new_vad(self, *, approval: bool = False) -> EnergyVAD:
        if approval:
            return EnergyVAD(
                rate=self._rate,
                margin_db=10.0,
                min_db=-40.0,
                start_ms=100,
                hangover_ms=300,
                noise_escape_ms=450,
                max_utterance_s=3.5,
            )
        return EnergyVAD(
            rate=self._rate,
            margin_db=12.0,
            min_db=MIN_SPEECH_DB,
            start_ms=150,
            hangover_ms=self._hangover_ms,
            noise_escape_ms=1200,
            max_utterance_s=20.0,
        )

    async def _run_turn(
        self,
        pcm: bytes | None = None,
        *,
        coro_factory: Callable[[], Awaitable[str]] | None = None,
    ) -> None:
        assert self._queue is not None
        my_task = asyncio.current_task()
        try:
            if coro_factory is not None:
                reply = await coro_factory()
            else:
                assert pcm is not None
                reply = await self._on_utterance(pcm, self._rate)
            if self._active:
                paused_now = bool(self._is_paused and self._is_paused())
                if reply:
                    if reply.lstrip().startswith("Error:"):
                        self._emit("error", reply[:280])
                    else:
                        self._emit("ok", reply)
                    # Don't block/drop the user's next words after a short wake ack.
                    if reply != "I'm listening — how can I help?":
                        await asyncio.sleep(POST_REPLY_COOLDOWN_S)
                        self._paused_until = time.monotonic() + 0.2
                        while not self._queue.empty():
                            try:
                                self._queue.get_nowait()
                            except asyncio.QueueEmpty:
                                break
                if not paused_now:
                    self._emit("listening", "Listening… speak next command (Ctrl+Alt+Space to stop)")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            msg = str(exc).strip() or type(exc).__name__
            self._emit("error", msg[:280])
            self._paused_until = time.monotonic() + 0.8
            if self._is_paused and self._is_paused():
                await asyncio.sleep(1.0)
                self._emit("paused", "Paused — say 'ATLAS' or 'Start' (Ctrl+Alt+Space to exit mic)")
        finally:
            if self._turn_task is my_task:
                self._turn_task = None
                self._busy = False
                self._approval_busy = False

    async def _run_approval(self, pcm: bytes) -> None:
        assert self._on_approval_utterance is not None
        try:
            await self._on_approval_utterance(pcm, self._rate)
        except asyncio.CancelledError:
            raise
        finally:
            self._approval_busy = False

    async def _run(self) -> None:
        assert self._queue is not None
        vad = self._new_vad()
        approval_vad = self._new_vad(approval=True)
        was_waiting_approval = False
        try:
            while self._active:
                chunk = await self._queue.get()
                if not self._active:
                    break
                if self._busy:
                    waiting = bool(self._is_waiting_approval and self._is_waiting_approval())
                    if waiting and not was_waiting_approval:
                        approval_vad = self._new_vad(approval=True)
                    was_waiting_approval = waiting
                    if waiting and self._on_approval_utterance is not None and not self._approval_busy:
                        for ev in approval_vad.feed(chunk, emit_speech=False):
                            if ev.kind == "end":
                                apcm = ev.pcm
                                if len(apcm) >= MIN_APPROVAL_BYTES and rms_dbfs(apcm) >= -42.0:
                                    self._approval_busy = True
                                    self._approval_task = asyncio.create_task(self._run_approval(apcm))
                    continue
                was_waiting_approval = False
                if time.monotonic() < self._paused_until:
                    continue
                for ev in vad.feed(chunk, emit_speech=False):
                    paused = bool(self._is_paused and self._is_paused())
                    if ev.kind == "start":
                        if not paused:
                            if self._on_barge_in is not None:
                                try:
                                    self._on_barge_in()
                                except Exception:
                                    pass
                            self._emit("speech", "Hearing you…")
                    elif ev.kind == "end":
                        pcm = ev.pcm
                        min_bytes = MIN_WAKE_BYTES if paused else MIN_UTTERANCE_BYTES
                        min_db = -40.0 if paused else MIN_SPEECH_DB
                        if len(pcm) < min_bytes or rms_dbfs(pcm) < min_db:
                            if not paused:
                                self._emit("listening", "Listening… speak naturally (Ctrl+Alt+Space to stop)")
                            continue
                        self._busy = True
                        if not paused:
                            self._emit("thinking", "Transcribing…")
                        vad = self._new_vad()
                        self._turn_task = asyncio.create_task(self._run_turn(pcm))
        except asyncio.CancelledError:
            pass
