"""Opt-in real-time Gemini 4 Live streaming voice session for ATLAS (zero new deps).

Reuses `src/freefall/providers/gemini_live.py` (`build_ws_url`, `build_setup_message`,
`LiveSessionConfig`) and `sounddevice==0.5.6`:
- Streams 16 kHz mono PCM16 mic chunks straight over `BidiGenerateContent` WebSocket.
- Plays 24 kHz mono PCM16 model audio replies directly (clearing queue immediately on
  server `interrupted` events for instant full-duplex barge-in!).
- Shows live `inputAudioTranscription` & `outputAudioTranscription` captions on the pill.
- Delegates computer actions through `execute_desktop_command(command)` back into
  `DesktopService.submit_command()` so ALL existing safety gates, approval popups,
  password-manager blackout, `gsk_` redaction, and `AppAdapter` tools remain enforced.
- Strictly opt-in: NEVER records unless the user explicitly starts Live Voice.
"""

from __future__ import annotations

import asyncio
import base64
import json
import ssl
import threading
from collections.abc import Awaitable, Callable
from typing import Any

import certifi
from websockets.asyncio.client import connect

from ..providers.base import ToolSpec
from ..providers.gemini_live import LiveSessionConfig, build_setup_message, build_ws_url
from ..redact import redact

DEFAULT_LIVE_MODEL = "models/gemini-4-live"
IN_RATE = 16000
OUT_RATE = 24000
CHUNK_MS = 40

LIVE_SYSTEM_PROMPT = (
    "You are ATLAS, a fast, helpful personal Windows 11 voice assistant. "
    "Speak concisely and naturally (1-2 short sentences). "
    "Whenever the user asks to do ANYTHING on the computer (open an app/site, switch window/tab, "
    "search, play/pause media, click/mute/control an app like Discord or Chrome, take a screenshot, "
    "read files/screen, remember something, check news/research, or cancel a task), ALWAYS call "
    "`execute_desktop_command` with a clear command string and then briefly report the verified result. "
    "If ATLAS asks for approval and the user explicitly says yes/approve or no/deny, call `answer_approval`. "
    "Never claim an action succeeded unless the tool returned ok=true."
)

LIVE_TOOLS: tuple[ToolSpec, ...] = (
    ToolSpec(
        name="execute_desktop_command",
        description="Execute a Windows desktop, browser, media, screenshot, app-control, file, memory, or research command via ATLAS with full safety gates.",
        parameters={
            "type": "object",
            "properties": {"command": {"type": "string", "description": "Natural-language command for ATLAS to execute."}},
            "required": ["command"],
        },
    ),
    ToolSpec(
        name="answer_approval",
        description="Approve or deny a currently pending ATLAS safety confirmation when the user explicitly answers.",
        parameters={
            "type": "object",
            "properties": {"approved": {"type": "boolean"}},
            "required": ["approved"],
        },
    ),
)


class _AudioPlayer:
    """Thread-safe 24 kHz mono PCM16 output buffer with instant barge-in clear."""

    def __init__(self, rate: int = OUT_RATE) -> None:
        self._rate = rate
        self._lock = threading.Lock()
        self._buf = bytearray()
        self._stream: Any = None
        self._enabled = False

    def start(self) -> None:
        try:
            import sounddevice as sd

            def _cb(outdata, frames, _time_info, _status) -> None:
                need = frames * 2
                with self._lock:
                    if len(self._buf) >= need:
                        outdata[:] = self._buf[:need]
                        del self._buf[:need]
                    elif self._buf:
                        avail = len(self._buf)
                        outdata[:avail] = self._buf
                        outdata[avail:] = b"\x00" * (need - avail)
                        self._buf.clear()
                    else:
                        outdata[:] = b"\x00" * need

            self._stream = sd.RawOutputStream(
                samplerate=self._rate,
                channels=1,
                dtype="int16",
                blocksize=self._rate // 25,
                callback=_cb,
            )
            self._stream.start()
            self._enabled = True
        except Exception:
            self._enabled = False

    def enqueue(self, pcm: bytes) -> None:
        if not self._enabled or not pcm:
            return
        with self._lock:
            # Cap queued playback to ~12 s to prevent unbounded growth.
            if len(self._buf) > self._rate * 2 * 12:
                return
            self._buf.extend(pcm)

    def clear(self) -> None:
        with self._lock:
            self._buf.clear()

    def stop(self) -> None:
        self.clear()
        stream, self._stream = self._stream, None
        self._enabled = False
        if stream is not None:
            try:
                stream.stop()
            except Exception:
                pass
            try:
                stream.close()
            except Exception:
                pass


class GeminiLiveVoiceSession:
    """Bidirectional Gemini 4 Live voice session hooked into ATLAS desktop tools."""

    def __init__(
        self,
        *,
        api_key: str,
        execute_command: Callable[[str], Awaitable[dict[str, Any]]],
        resolve_approval: Callable[[bool], dict[str, Any] | None],
        on_state: Callable[[str, str], None] | None = None,
        model: str = DEFAULT_LIVE_MODEL,
        device: int | None = None,
        play_audio: bool = True,
    ) -> None:
        self._api_key = api_key
        self._execute_command = execute_command
        self._resolve_approval = resolve_approval
        self._on_state = on_state
        self._model = model
        self._device = device
        self._play_audio = play_audio

        self._active = False
        self._loop: asyncio.AbstractEventLoop | None = None
        self._in_queue: asyncio.Queue[bytes] | None = None
        self._in_stream: Any = None
        self._player = _AudioPlayer(OUT_RATE)
        self._task: asyncio.Task[None] | None = None
        self._last_user_text = ""
        self._last_ai_text = ""

    @property
    def active(self) -> bool:
        return self._active

    @property
    def model(self) -> str:
        return self._model

    def _emit(self, state: str, text: str) -> None:
        if self._on_state is not None:
            try:
                self._on_state(state, text)
            except Exception:
                pass

    def start(self, loop: asyncio.AbstractEventLoop, *, stream_factory: Any = None, ws_factory: Any = None) -> None:
        if self._active:
            return
        if not self._api_key:
            raise RuntimeError("GEMINI_API_KEY is required for Gemini Live streaming voice.")
        self._loop = loop
        self._in_queue = asyncio.Queue(maxsize=120)
        self._active = True
        self._last_user_text = ""
        self._last_ai_text = ""

        if self._play_audio and stream_factory is None:
            self._player.start()

        if stream_factory is None:
            import sounddevice as sd

            def _cb(indata, _frames, _time_info, _status) -> None:
                if not self._active or self._in_queue is None or self._loop is None:
                    return
                chunk = bytes(indata)
                try:
                    self._loop.call_soon_threadsafe(self._enqueue_nowait, chunk)
                except RuntimeError:
                    pass

            stream = sd.RawInputStream(
                samplerate=IN_RATE,
                channels=1,
                dtype="int16",
                blocksize=IN_RATE * CHUNK_MS // 1000,
                device=self._device,
                callback=_cb,
            )
            stream.start()
            self._in_stream = stream
        else:
            self._in_stream = stream_factory(self._enqueue_from_test)

        self._emit("listening", "Live Voice active (Gemini 4 Live) — speak naturally")
        self._task = loop.create_task(self._run(ws_factory=ws_factory))

    def _enqueue_from_test(self, chunk: bytes) -> None:
        if self._active and self._in_queue is not None and self._loop is not None:
            self._loop.call_soon_threadsafe(self._enqueue_nowait, chunk)

    def _enqueue_nowait(self, chunk: bytes) -> None:
        if self._in_queue is None:
            return
        if self._in_queue.full():
            try:
                self._in_queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        self._in_queue.put_nowait(chunk)

    def stop(self) -> None:
        if not self._active:
            return
        self._active = False
        stream, self._in_stream = self._in_stream, None
        if stream is not None:
            try:
                stream.stop()
            except Exception:
                pass
            try:
                stream.close()
            except Exception:
                pass
        self._player.stop()
        if self._task is not None and not self._task.done():
            self._task.cancel()
        self._task = None
        self._emit("stopped", "")

    async def _send_audio_loop(self, ws: Any) -> None:
        assert self._in_queue is not None
        while self._active:
            chunk = await self._in_queue.get()
            if not self._active:
                break
            payload = {
                "realtimeInput": {
                    "audio": {
                        "mimeType": f"audio/pcm;rate={IN_RATE}",
                        "data": base64.b64encode(chunk).decode("ascii"),
                    }
                }
            }
            await ws.send(json.dumps(payload))

    async def _handle_tool_calls(self, ws: Any, tool_call: dict[str, Any]) -> None:
        calls = tool_call.get("functionCalls") or tool_call.get("function_calls") or []
        responses: list[dict[str, Any]] = []
        for fc in calls:
            fc_id = str(fc.get("id") or "")
            name = str(fc.get("name") or "")
            args = fc.get("args") or {}
            if name == "execute_desktop_command":
                cmd = str(args.get("command") or "").strip()
                self._emit("thinking", f"Running: {cmd[:60]}")
                try:
                    res = await self._execute_command(cmd)
                    reply = str(res.get("reply") or "Done.")
                    state = str((res.get("task") or {}).get("state") or "COMPLETED")
                    out_payload: dict[str, Any] = {"ok": state != "FAILED", "state": state, "reply": reply}
                except Exception as exc:
                    out_payload = {"ok": False, "error": redact(str(exc))}
            elif name == "answer_approval":
                approved = bool(args.get("approved", False))
                resolved = self._resolve_approval(approved)
                out_payload = {"ok": resolved is not None, "resolved": resolved or "no pending approval"}
            else:
                out_payload = {"ok": False, "error": f"unknown tool: {name}"}
            responses.append({"id": fc_id, "name": name, "response": out_payload})
        if responses:
            await ws.send(json.dumps({"toolResponse": {"functionResponses": responses}}))

    async def _handle_server_message(self, ws: Any, raw: str | bytes) -> None:
        if isinstance(raw, (bytes, bytearray)):
            raw = raw.decode("utf-8", errors="replace")
        msg = json.loads(raw)
        if not isinstance(msg, dict):
            return

        if tc := (msg.get("toolCall") or msg.get("tool_call")):
            await self._handle_tool_calls(ws, tc)
            return

        sc = msg.get("serverContent") or msg.get("server_content")
        if not isinstance(sc, dict):
            return

        if sc.get("interrupted"):
            self._player.clear()
            self._last_ai_text = ""
            self._emit("listening", "Interrupted — listening…")
            return

        in_tr = sc.get("inputTranscription") or sc.get("input_transcription")
        if isinstance(in_tr, dict) and in_tr.get("text"):
            self._last_user_text = (self._last_user_text + str(in_tr["text"])).strip()
            self._emit("speech", f"You: {self._last_user_text[-90:]}")

        out_tr = sc.get("outputTranscription") or sc.get("output_transcription")
        if isinstance(out_tr, dict) and out_tr.get("text"):
            self._last_ai_text = (self._last_ai_text + str(out_tr["text"])).strip()
            self._emit("ok", self._last_ai_text[-240:])

        model_turn = sc.get("modelTurn") or sc.get("model_turn")
        if isinstance(model_turn, dict):
            for part in model_turn.get("parts") or []:
                if not isinstance(part, dict):
                    continue
                inline = part.get("inlineData") or part.get("inline_data")
                if isinstance(inline, dict) and inline.get("data"):
                    try:
                        self._player.enqueue(base64.b64decode(inline["data"]))
                    except Exception:
                        pass
                elif part.get("text") and not part.get("thought"):
                    self._last_ai_text = (self._last_ai_text + str(part["text"])).strip()
                    self._emit("ok", self._last_ai_text[-240:])

        if sc.get("turnComplete") or sc.get("turn_complete"):
            self._last_user_text = ""
            self._last_ai_text = ""
            self._emit("listening", "Live Voice active — speak next command")

    async def _recv_loop(self, ws: Any) -> None:
        async for raw in ws:
            if not self._active:
                break
            await self._handle_server_message(ws, raw)

    async def _run(self, *, ws_factory: Any = None) -> None:
        setup_msg = build_setup_message(
            self._model,
            LiveSessionConfig(
                response_modalities=("AUDIO",),
                output_audio_transcription=True,
                input_audio_transcription=True,
                audio_sample_rate=IN_RATE,
                activity_handling="START_OF_ACTIVITY_INTERRUPTS",
                enable_context_compression=True,
                enable_session_resumption=True,
            ),
            system_instruction=LIVE_SYSTEM_PROMPT,
            tools=LIVE_TOOLS,
        )
        try:
            if ws_factory is not None:
                async with ws_factory() as ws:
                    await ws.send(json.dumps(setup_msg))
                    await asyncio.gather(self._send_audio_loop(ws), self._recv_loop(ws))
            else:
                url = build_ws_url() + f"?key={self._api_key}"
                ssl_ctx = ssl.create_default_context(cafile=certifi.where())
                async with connect(url, ssl=ssl_ctx, open_timeout=10.0, max_size=4 * 1024 * 1024) as ws:
                    await ws.send(json.dumps(setup_msg))
                    # Wait for setupComplete before streaming mic chunks.
                    ack = await asyncio.wait_for(ws.recv(), timeout=10.0)
                    await self._handle_server_message(ws, ack)
                    await asyncio.gather(self._send_audio_loop(ws), self._recv_loop(ws))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._emit("error", f"Live Voice stopped: {redact(str(exc))[:180]}")
        finally:
            self._active = False
            self._player.stop()
