"""Opt-in real-time Gemini 4 Live multimodal voice + vision session for ATLAS.

Skydive-class streaming loop (zero new dependencies):
- Streams 16 kHz mono PCM16 mic chunks straight over `BidiGenerateContent`.
- Streams change-gated, blackout-safe JPEG screen frames (`<= 1 fps`) via
  `realtimeInput.video` (reusing `capture.gate.ChangeGate` + `grab_safe_screen`).
- Plays 24 kHz mono PCM16 model audio replies directly with instant barge-in.
- Exposes direct safety-gated desktop tools (`observe_controls`, `click_element_id`,
  `click_at`, `type_into_field`, `press_key`, `scroll_screen`, `switch_window`,
  `open_app`, `highlight_target`) so Gemini 4 acts in ONE round-trip instead of
  bouncing through STT -> Groq -> Vision -> TTS.
- Enforces ALL safety invariants: `allow_desktop_control`, `safety_probe.probe_action`,
  explicit Approve/Deny confirmations, password-manager blackout, redaction, and
  `override_watch` mouse/Esc yield.
- Strictly opt-in: NEVER records or captures until the user starts Live Voice.
"""

from __future__ import annotations

import asyncio
import base64
import json
import ssl
import threading
import time
from collections.abc import Awaitable, Callable
from typing import Any

import certifi
from websockets.asyncio.client import connect

from ..capture.gate import ChangeGate, encode_jpeg
from ..providers.base import ToolSpec
from ..providers.gemini_live import LiveSessionConfig, build_setup_message, build_ws_url
from ..redact import redact

DEFAULT_LIVE_MODEL = "models/gemini-4-live"
IN_RATE = 16000
OUT_RATE = 24000
CHUNK_MS = 40
DEFAULT_VISION_MAX_EDGE = 1280
DEFAULT_VISION_FPS = 1.0

LIVE_SYSTEM_PROMPT = (
    "You are ATLAS, a fast, real-time Windows 11 voice and vision assistant. "
    "You can continuously see the user's screen (when Live Vision is on) and hear them live. "
    "Speak concisely (1-2 short sentences). "
    "Act FAST using direct tools whenever possible: "
    "- To see exact buttons/IDs, call `observe_controls`. "
    "- To click a visible control or coordinate from the live video feed, call `click_element_id` or `click_at` (x,y on 0-1000 grid). "
    "- To point out something visually without clicking ('show me where X is'), call `highlight_target`. "
    "- To type, press keys, scroll, open apps, or switch windows, call those direct tools. "
    "- For web research, YouTube, files, memory, screenshots, or complex multi-step workflows, call `execute_desktop_command`. "
    "- If ATLAS asks for approval and the user clearly says yes/approve or no/deny, call `answer_approval`. "
    "Never fake success — only confirm an action if the tool returned ok=true."
)

LIVE_TOOLS: tuple[ToolSpec, ...] = (
    ToolSpec(
        name="observe_controls",
        description="Return numbered interactive UI controls [id] for the active window (fast, exact coordinates).",
        parameters={"type": "object", "properties": {}},
    ),
    ToolSpec(
        name="click_element_id",
        description="Click a UI control by its exact [id] from observe_controls.",
        parameters={
            "type": "object",
            "properties": {
                "element_id": {"type": "integer"},
                "label": {"type": "string"},
                "button": {"type": "string", "description": "left or right"},
                "double": {"type": "boolean"},
            },
            "required": ["element_id"],
        },
    ),
    ToolSpec(
        name="click_at",
        description="Click screen coordinates on a 0-1000 normalized grid based on the live screen video.",
        parameters={
            "type": "object",
            "properties": {
                "x": {"type": "number", "description": "0..1000 horizontal"},
                "y": {"type": "number", "description": "0..1000 vertical"},
                "label": {"type": "string", "description": "Visible name of target"},
                "button": {"type": "string"},
                "double": {"type": "boolean"},
            },
            "required": ["x", "y"],
        },
    ),
    ToolSpec(
        name="highlight_target",
        description="Draw a temporary ring/box overlay to visually point out an item on screen without clicking.",
        parameters={
            "type": "object",
            "properties": {
                "x": {"type": "number", "description": "0..1000 horizontal"},
                "y": {"type": "number", "description": "0..1000 vertical"},
                "label": {"type": "string"},
            },
            "required": ["x", "y"],
        },
    ),
    ToolSpec(
        name="type_into_field",
        description="Click/focus a field (optional 0-1000 x,y) and type text. press_enter=true asks approval.",
        parameters={
            "type": "object",
            "properties": {
                "text": {"type": "string"},
                "press_enter": {"type": "boolean"},
                "x": {"type": "number"},
                "y": {"type": "number"},
                "label": {"type": "string"},
            },
            "required": ["text"],
        },
    ),
    ToolSpec(
        name="press_key",
        description="Press a key or shortcut (e.g. 'ctrl+l', 'space', 'ctrl+tab'). Risky chords ask approval.",
        parameters={
            "type": "object",
            "properties": {"combo": {"type": "string"}},
            "required": ["combo"],
        },
    ),
    ToolSpec(
        name="scroll_screen",
        description="Scroll the active view up or down.",
        parameters={
            "type": "object",
            "properties": {
                "direction": {"type": "string", "description": "up or down"},
                "amount": {"type": "integer"},
            },
            "required": ["direction"],
        },
    ),
    ToolSpec(
        name="open_app",
        description="Launch an installed Windows app by name.",
        parameters={
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "required": ["name"],
        },
    ),
    ToolSpec(
        name="switch_window",
        description="Focus an open window matching title.",
        parameters={
            "type": "object",
            "properties": {"title": {"type": "string"}},
            "required": ["title"],
        },
    ),
    ToolSpec(
        name="batch_actions",
        description="Execute 2-5 safe direct actions in sequence in ONE round-trip (stops immediately on error or risky approval). Faster than calling tools one by one.",
        parameters={
            "type": "object",
            "properties": {
                "steps": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "tool": {"type": "string"},
                            "args": {"type": "object"},
                        },
                        "required": ["tool"],
                    },
                }
            },
            "required": ["steps"],
        },
    ),
    ToolSpec(
        name="execute_desktop_command",
        description="Run web research, YouTube, files, screenshots, memory, or multi-step workflows via ATLAS with full safety gates.",
        parameters={
            "type": "object",
            "properties": {"command": {"type": "string"}},
            "required": ["command"],
        },
    ),
    ToolSpec(
        name="answer_approval",
        description="Approve or deny a pending ATLAS confirmation when the user explicitly answers.",
        parameters={
            "type": "object",
            "properties": {"approved": {"type": "boolean"}},
            "required": ["approved"],
        },
    ),
)

_DIRECT_TOOL_NAMES = frozenset(
    {
        "observe_controls",
        "click_element_id",
        "click_at",
        "highlight_target",
        "type_into_field",
        "press_key",
        "scroll_screen",
        "open_app",
        "switch_window",
        "batch_actions",
    }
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
                        outdata[: len(self._buf)] = self._buf
                        outdata[len(self._buf) :] = b"\x00" * (need - len(self._buf))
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
    """Bidirectional Gemini 4 Live voice + change-gated vision session."""

    def __init__(
        self,
        *,
        api_key: str,
        execute_command: Callable[[str], Awaitable[dict[str, Any]]],
        resolve_approval: Callable[[bool], dict[str, Any] | None],
        direct_tool: Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]] | None = None,
        capture_frame: Callable[[], Awaitable[bytes | None]] | None = None,
        on_state: Callable[[str, str], None] | None = None,
        model: str = DEFAULT_LIVE_MODEL,
        device: int | None = None,
        play_audio: bool = True,
        enable_vision: bool = True,
        vision_fps: float = DEFAULT_VISION_FPS,
    ) -> None:
        self._api_key = api_key
        self._execute_command = execute_command
        self._resolve_approval = resolve_approval
        self._direct_tool = direct_tool
        self._capture_frame = capture_frame
        self._on_state = on_state
        self._model = model
        self._device = device
        self._play_audio = play_audio
        self._enable_vision = bool(enable_vision)
        self._vision_interval_s = 1.0 / max(0.2, min(1.0, float(vision_fps)))

        self._active = False
        self._loop: asyncio.AbstractEventLoop | None = None
        self._in_queue: asyncio.Queue[bytes] | None = None
        self._in_stream: Any = None
        self._player = _AudioPlayer(OUT_RATE)
        self._task: asyncio.Task[None] | None = None
        self._last_user_text = ""
        self._last_ai_text = ""
        self.frames_sent: int = 0
        self.frames_skipped: int = 0
        self.direct_actions: int = 0

    @property
    def active(self) -> bool:
        return self._active

    @property
    def model(self) -> str:
        return self._model

    @property
    def vision_enabled(self) -> bool:
        return self._enable_vision

    def stats(self) -> dict[str, Any]:
        return {
            "active": self._active,
            "model": self._model,
            "vision": self._enable_vision,
            "frames_sent": self.frames_sent,
            "frames_skipped": self.frames_skipped,
            "direct_actions": self.direct_actions,
        }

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
        self.frames_sent = 0
        self.frames_skipped = 0
        self.direct_actions = 0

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

        label = "Live Voice + Vision active (Gemini 4)" if self._enable_vision else "Live Voice active (Gemini 4)"
        self._emit("listening", f"{label} — speak naturally")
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

    async def _default_capture_frame(self, gate: ChangeGate) -> bytes | None:
        from ..capture.displays_win import list_displays
        from . import computer_use

        if await asyncio.to_thread(computer_use.sensitive_window_active):
            return None
        displays = await asyncio.to_thread(list_displays)
        if not displays:
            return None
        img, _masked = await asyncio.to_thread(computer_use.grab_safe_screen, displays[0], DEFAULT_VISION_MAX_EDGE)
        keep, _changed, _score = gate.check(img, time.monotonic())
        if not keep:
            return None
        return await asyncio.to_thread(encode_jpeg, img, 65)

    async def _send_video_loop(self, ws: Any) -> None:
        if not self._enable_vision:
            return
        gate = ChangeGate(threshold=2.0, heartbeat_s=4.0)
        while self._active:
            t0 = time.monotonic()
            try:
                if self._capture_frame is not None:
                    jpeg = await self._capture_frame()
                else:
                    jpeg = await self._default_capture_frame(gate)
                if not self._active:
                    break
                if jpeg:
                    payload = {
                        "realtimeInput": {
                            "video": {
                                "mimeType": "image/jpeg",
                                "data": base64.b64encode(jpeg).decode("ascii"),
                            }
                        }
                    }
                    await ws.send(json.dumps(payload))
                    self.frames_sent += 1
                else:
                    self.frames_skipped += 1
            except asyncio.CancelledError:
                raise
            except Exception:
                self.frames_skipped += 1
            elapsed = time.monotonic() - t0
            wait_s = max(0.05, self._vision_interval_s - elapsed)
            await asyncio.sleep(wait_s)

    async def _handle_tool_calls(self, ws: Any, tool_call: dict[str, Any]) -> None:
        calls = tool_call.get("functionCalls") or tool_call.get("function_calls") or []
        responses: list[dict[str, Any]] = []
        for fc in calls:
            fc_id = str(fc.get("id") or "")
            name = str(fc.get("name") or "")
            args = fc.get("args") or {}
            if name in _DIRECT_TOOL_NAMES and self._direct_tool is not None:
                try:
                    out_payload = await self._direct_tool(name, dict(args))
                    self.direct_actions += 1
                except Exception as exc:
                    out_payload = {"ok": False, "error": redact(str(exc))}
            elif name == "execute_desktop_command":
                cmd = str(args.get("command") or "").strip()
                try:
                    res = await self._execute_command(cmd)
                    reply = str(res.get("reply") or "Done.")
                    state = str((res.get("task") or {}).get("state") or "COMPLETED")
                    out_payload = {"ok": state != "FAILED", "state": state, "reply": reply}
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
                max_fps=1.0,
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
                    tasks = [self._send_audio_loop(ws), self._recv_loop(ws)]
                    if self._enable_vision:
                        tasks.append(self._send_video_loop(ws))
                    await asyncio.gather(*tasks)
            else:
                url = build_ws_url() + f"?key={self._api_key}"
                ssl_ctx = ssl.create_default_context(cafile=certifi.where())
                async with connect(url, ssl=ssl_ctx, open_timeout=10.0, max_size=4 * 1024 * 1024) as ws:
                    await ws.send(json.dumps(setup_msg))
                    ack = await asyncio.wait_for(ws.recv(), timeout=10.0)
                    await self._handle_server_message(ws, ack)
                    tasks = [self._send_audio_loop(ws), self._recv_loop(ws)]
                    if self._enable_vision:
                        tasks.append(self._send_video_loop(ws))
                    await asyncio.gather(*tasks)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._emit("error", f"Live Voice stopped: {redact(str(exc))[:180]}")
        finally:
            self._active = False
            self._player.stop()
