"""Backend orchestration service for the local ATLAS desktop UI.

Wires together real ATLAS modules with zero mockups:
- MemoryStore (short-term context + SQLite preferences & approved notes)
- TaskExecution (8-state task lifecycle + cancellation + history)
- TTS (off / Windows System.Speech / fake)
- Windows Credential Manager (never returns secret values to the UI)
- Deterministic Windows tools (list_windows, switch_window, list_directory)
- ATLAS dry-run brain execution for natural-language tasks
"""

from __future__ import annotations

import asyncio
import os
import re
import secrets
import shutil
import socket
import sys
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .. import credentials_win
from ..audio.handsfree import HandsFreeVoiceLoop
from ..audio.recorder import Recorder, SoundDeviceRecorder, list_input_devices
from ..audio.stt import make_stt
from ..audio.tts import TTS, GeminiTTS, WindowsSystemSpeechTTS, clamp_speed, make_tts
from ..audio.utterance import clean_transcript
from ..audio.vad import rms_dbfs
from ..config import Config, load_config
from ..memory import MemoryError, MemoryStore
from ..redact import redact
from ..server.pairing import PairingRegistry
from ..tasks.state import TaskExecution, TaskState
from ..tools import windows_ops
from ..typed_text import scrub as scrub_typed
from . import computer_use
from .agent import DEFAULT_GROQ_MODEL, AgentCore, PendingApproval
from . import safety_probe
from .context import ContextEngine
from .context_watcher import ContextWatcher
from .cooldowns import CooldownStore
from .draw_overlay import get_draw_overlay
from .early_exec import EarlyExecStats
from .intent import resolve_intent
from .live_voice import DEFAULT_LIVE_MODEL, GeminiLiveVoiceSession
from .media_control import (
    detect_player_profile,
    format_hhmmss,
    format_human_duration,
    parse_media_command,
    plan_relative_seek_steps,
)
from .native_capture import NativeCaptureBridge
from .override_watch import OverrideWatcher
from .watchdog import SystemWatchdog
from .patterns import (
    ACTIVE_CONTEXT_RE as _ACTIVE_CONTEXT_RE,
    APPROVAL_STT_PROMPT as _APPROVAL_STT_PROMPT,
    ATLAS_SELF_CHECK_RE as _ATLAS_SELF_CHECK_RE,
    BATTERY_RE as _BATTERY_RE,
    CANCEL_TASK_RE as _CANCEL_TASK_RE,
    CLOSE_ATLAS_RE as _CLOSE_ATLAS_RE,
    CLOSE_WIN_RE as _CLOSE_WIN_RE,
    DESCRIPTIVE_SWITCH_RE as _DESCRIPTIVE_SWITCH_RE,
    DIRECT_SCREEN_ACTION_RE as _DIRECT_SCREEN_ACTION_RE,
    EXISTING_OPEN_RE as _EXISTING_OPEN_RE,
    GREETING_RE as _GREETING_RE,
    INTERRUPT_STT_PROMPT as _INTERRUPT_STT_PROMPT,
    KNOWN_TARGET_APPS as _KNOWN_TARGET_APPS,
    LEADING_WAKE_PREFIX_RE as _LEADING_WAKE_PREFIX_RE,
    LIST_DIR_RE as _LIST_DIR_RE,
    LIST_WINDOWS_RE as _LIST_WINDOWS_RE,
    MEDIA_NAV_RE as _MEDIA_NAV_RE,
    MEDIA_PAUSE_RE as _MEDIA_PAUSE_RE,
    OPEN_APP_RE as _OPEN_APP_RE,
    OPEN_FULL_REPLY_RE as _OPEN_FULL_REPLY_RE,
    OTHER_WINDOW_RE as _OTHER_WINDOW_RE,
    PLAY_YOUTUBE_RE as _PLAY_YOUTUBE_RE,
    REMEMBER_RE as _REMEMBER_RE,
    SEARCH_CURRENT_TAB_RE as _SEARCH_CURRENT_TAB_RE,
    SEARCH_RE as _SEARCH_RE,
    STT_VOCAB_PROMPT,
    SWITCH_RE as _SWITCH_RE,
    TAKE_SCREENSHOT_RE as _TAKE_SCREENSHOT_RE,
    TIME_DATE_RE as _TIME_DATE_RE,
    TTS_CHANGE_VOICE_RE as _TTS_CHANGE_VOICE_RE,
    TTS_INFO_RE as _TTS_INFO_RE,
    TTS_SPEED_RE as _TTS_SPEED_RE,
    TTS_START_SPEAK_RE as _TTS_START_SPEAK_RE,
    TTS_STOP_SPEAK_RE as _TTS_STOP_SPEAK_RE,
    VOICE_SLEEP_RE as _VOICE_SLEEP_RE,
    VOICE_WAKE_RE as _VOICE_WAKE_RE,
    WAKE_STT_PROMPT as _WAKE_STT_PROMPT,
    WINDOW_STATE_RE as _WINDOW_STATE_RE,
    YOUTUBE_SEARCH_RE as _YOUTUBE_SEARCH_RE,
    parse_voice_approval,
    repair_command_transcript,
)

# Env vars managed in the Settings panel (names only; values never sent to UI).
MANAGED_KEYS = (
    "GEMINI_API_KEY",
    "GROQ_API_KEY",
    "OPENAI_API_KEY",
    "OPENROUTER_API_KEY",
    "ANTHROPIC_API_KEY",
    "DEEPSEEK_API_KEY",
)

SUPPORTED_PROVIDERS = (
    f"groq-agent:{DEFAULT_GROQ_MODEL}",
    "groq-agent:openai/gpt-oss-120b",
    "groq-agent:openai/gpt-oss-20b",
    "gemini:gemini-3.1-flash-lite",
    "openrouter:anthropic/claude-haiku-5.5",
    "openai:gpt-6-luna",
    "fake:demo",
)

ALLOWED_MODES = ("dry-run", "background")


def find_windows_client() -> Path | None:
    """Locate the compiled native Rust `freefall-windows.exe` binary if present."""
    if sys.platform != "win32":
        return None
    candidates: list[Path] = []
    if explicit := os.environ.get("FREEFALL_WINDOWS_BIN"):
        candidates.append(Path(explicit))
    if cargo_target := os.environ.get("CARGO_TARGET_DIR"):
        candidates.append(Path(cargo_target) / "release" / "freefall-windows.exe")
        candidates.append(Path(cargo_target) / "debug" / "freefall-windows.exe")
    repo_root = Path(__file__).resolve().parents[3]
    candidates.append(repo_root / "clients" / "target" / "release" / "freefall-windows.exe")
    if on_path := shutil.which("freefall-windows"):
        candidates.append(Path(on_path))
    for path in candidates:
        if path.is_file():
            return path
    return None


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def summarize_native_output(stdout: str, stderr: str, returncode: int, *, mode: str = "dry-run") -> tuple[bool, str]:
    """Extract a clean, honest user-facing summary from `freefall-windows` stdout/stderr."""
    says: list[str] = []
    ok_count = 0
    fail_lines: list[str] = []
    for raw in stdout.splitlines():
        line = raw.strip()
        if line.startswith("say: "):
            says.append(line[5:].strip())
        elif " ok=true" in line:
            ok_count += 1
        elif " ok=false" in line:
            fail_lines.append(line)
    if returncode != 0:
        err = (stderr.strip() or "\n".join(fail_lines) or stdout.strip() or f"exit code {returncode}")[-500:]
        return False, redact(err)
    if says:
        return True, scrub_typed(redact(" ".join(says)))
    if fail_lines:
        return False, scrub_typed(redact(fail_lines[-1]))
    if ok_count:
        if mode == "dry-run":
            return (
                True,
                f"[DRY-RUN — nothing was clicked, typed, or launched] Planned {ok_count} command(s) via native Windows client.",
            )
        return True, f"Executed {ok_count} command(s) in {mode} mode via native Windows client."
    tail = [ln.strip() for ln in stdout.splitlines() if ln.strip()]
    return True, scrub_typed(redact(tail[-1] if tail else "Completed."))

@dataclass
class ChatMessage:
    role: str  # user | assistant | system
    text: str
    ts: float = field(default_factory=time.time)
    task_id: int | None = None
    source: str = "local"  # local | brain | error

    def to_dict(self) -> dict[str, Any]:
        return {
            "role": self.role,
            "text": scrub_typed(redact(self.text)),
            "ts": self.ts,
            "task_id": self.task_id,
            "source": self.source,
        }


class DesktopService:
    """Stateful coordinator backing the loopback desktop HTTP/WS API."""

    def __init__(
        self,
        *,
        memory_path: str | Path | None = None,
        pairing_path: str | Path | None = None,
        config: Config | None = None,
        tts_spec: str | None = None,
        stt_spec: str | None = None,
        recorder: Recorder | None = None,
        use_credentials_vault: bool | None = None,
        windows_client_bin: Path | None = None,
        context_engine: ContextEngine | None = None,
    ) -> None:
        self.cfg = config or load_config()
        data_dir = Path(self.cfg.data_dir).expanduser()
        if memory_path is None:
            data_dir.mkdir(parents=True, exist_ok=True)
            memory_path = data_dir / "memory.sqlite"
        if pairing_path is None:
            data_dir.mkdir(parents=True, exist_ok=True)
            pairing_path = data_dir / "pairing.sqlite"
        self.memory = MemoryStore(memory_path)
        self.pairing = PairingRegistry(pairing_path)
        self.use_vault = (sys.platform == "win32") if use_credentials_vault is None else use_credentials_vault
        self.windows_client_bin = find_windows_client() if windows_client_bin is None else windows_client_bin
        self.native_capture = NativeCaptureBridge(self.windows_client_bin)
        self.early_stats = EarlyExecStats()
        self.mode: str = "dry-run"
        self.target_app: str = ""
        self.server_port: int = 8788
        self._prefs_path: Path = data_dir / "desktop_prefs.json"
        prefs = self._load_prefs()
        self.allow_desktop_control: bool = bool(prefs.get("allow_desktop_control", False))

        self.provider: str = "fake:demo"
        if self.cfg.api_key("groq") or self._vault_has("GROQ_API_KEY"):
            self.provider = f"groq-agent:{DEFAULT_GROQ_MODEL}"
        elif self.cfg.api_key("gemini") or self._vault_has("GEMINI_API_KEY"):
            self.provider = "gemini:gemini-3.1-flash-lite"

        self.stt_spec: str = stt_spec if stt_spec is not None else self._pick_default_stt()
        self.last_stt_used: str = self.stt_spec
        cooldown_dir = Path(memory_path).parent if str(memory_path) != ":memory:" else data_dir
        self._cooldowns = CooldownStore(cooldown_dir / "provider_cooldowns.json")
        self.watchdog = SystemWatchdog()
        self._stt_cooldowns: dict[str, float] = {}
        self.stt_language: str = self.cfg.stt_language or "en"
        self.mic_device: int | None = None
        self.hotkey_status: str = "off"
        self.handsfree_state: str = "stopped"
        self.handsfree_text: str = ""
        self.voice_paused: bool = False
        self._shutdown_cb: Any = None
        self._recorder: Recorder = recorder if recorder is not None else SoundDeviceRecorder()
        self._handsfree: HandsFreeVoiceLoop | None = None
        self._live_voice: GeminiLiveVoiceSession | None = None
        self.live_voice_state: str = "stopped"
        self.live_voice_text: str = ""
        self._handsfree_listener: Any = None
        self._overlay_listener: Any = None
        self._pending_approval: PendingApproval | None = None
        self.context: ContextEngine = context_engine if context_engine is not None else ContextEngine()
        self.context_watcher = ContextWatcher(self.context)
        self._live_acting: bool = False
        self.override_watcher = OverrideWatcher(
            on_override=self._handle_hardware_override,
            is_acting=lambda: bool(self.agent._acting or self._live_acting),
        )
        self.last_intent_log: dict[str, Any] | None = None
        self.agent = AgentCore(
            self.memory,
            self.cfg,
            groq_model=DEFAULT_GROQ_MODEL,
            request_approval=self._wait_for_approval,
            on_control_required=self._notify_control_required,
            on_progress=None,  # Keep pill clean & fast — no step-by-step spam.
            on_voice_settings=self.apply_voice_settings,
            context_engine=self.context,
            cooldown_store=self._cooldowns,
            context_watcher=self.context_watcher,
            override_watcher=self.override_watcher,
        )
        self._last_overlay_status: dict[str, Any] = {"visible": False, "state": "idle", "text": ""}
        self._last_full_view: dict[str, Any] | None = None
        # Pre-warm Start Apps cache so "open whatsapp" responds in milliseconds (not 4.8 s),
        # and warm the resident UIA worker so interactive screen control is instant.
        windows_ops.warm_app_catalog()
        if sys.platform == "win32":
            import threading
            from . import uia_fast

            threading.Thread(target=uia_fast.warm_uia_worker, name="atlas-uia-warm", daemon=True).start()
            threading.Thread(target=computer_use.warm_screen_capture, name="atlas-mss-warm", daemon=True).start()
            # Pre-warm DNS/TLS cleanly using a short-lived sync client (never share AsyncClient across loops).
            if self.stt_spec != "off" and not self.stt_spec.startswith("fake:"):
                def _warm_dns_tls() -> None:
                    try:
                        import httpx

                        with httpx.Client(timeout=httpx.Timeout(3.0)) as c:
                            for url in ("https://api.groq.com", "https://generativelanguage.googleapis.com"):
                                try:
                                    c.head(url)
                                except Exception:
                                    pass
                    except Exception:
                        pass

                threading.Thread(target=_warm_dns_tls, name="atlas-http-warm", daemon=True).start()
            # Pre-warm downloaded offline STT (e.g. whisper:small) in background so 429 fallbacks
            # skip the 24s cold ONNX load. Never runs for test fake/off services.
            if self.stt_spec != "off" and not self.stt_spec.startswith("fake:"):
                def _warm_local_stt() -> None:
                    try:
                        from ..audio import local_speech

                        local_spec = local_speech.downloaded()
                        if local_spec:
                            local_speech.preload(local_spec)
                    except Exception:
                        pass

                threading.Thread(target=_warm_local_stt, name="atlas-stt-warm", daemon=True).start()

        saved_tts_spec = str(prefs.get("tts_spec", "") or "").strip()
        if tts_spec is not None:
            self.tts_spec = tts_spec
        elif saved_tts_spec:
            self.tts_spec = saved_tts_spec
        else:
            # Instant local Windows TTS (~8.5 ms warm) by default so speech NEVER lags
            # 3.5-7.4 s behind result text; Gemini Neural remains selectable in Settings.
            self.tts_spec = "windows" if sys.platform == "win32" else "off"
        self.tts_enabled: bool = bool(prefs.get("tts_enabled", False))
        saved_voice = str(prefs.get("tts_voice", "") or "")
        if self.tts_spec.startswith("gemini:") and (not saved_voice or "microsoft " in saved_voice.casefold()):
            self.tts_voice = "aoede"
        elif self.tts_spec in ("windows", "sapi") and saved_voice.casefold() in {v["name"] for v in GeminiTTS.VOICES}:
            self.tts_voice = "Microsoft Zira Desktop"
        else:
            self.tts_voice = saved_voice
        try:
            self.tts_speed: float = clamp_speed(float(prefs.get("tts_speed", 1.0)))
        except (TypeError, ValueError):
            self.tts_speed = 1.0
        self._tts: TTS = self._build_tts(self.tts_spec, voice=self.tts_voice, speed=self.tts_speed)
        # Pre-warm Windows System.Speech worker in background so first reply speaks in ~8.5 ms (not 5.2 s cold).
        if (
            sys.platform == "win32"
            and self.stt_spec != "off"
            and not self.stt_spec.startswith("fake:")
            and isinstance(self._tts, WindowsSystemSpeechTTS)
        ):
            import threading

            def _warm_tts() -> None:
                try:
                    self._tts._send({"op": "stop"})  # type: ignore[union-attr]
                except Exception:
                    pass

            threading.Thread(target=_warm_tts, name="atlas-tts-warm", daemon=True).start()
        self._voice_profiles_cache: list[dict[str, str]] | None = None

        self._next_task_id = 1
        self._tasks: dict[int, TaskExecution] = {}
        self._task_order: deque[int] = deque(maxlen=50)
        self._active_task_id: int | None = None
        self._active_job: asyncio.Task[None] | None = None
        self._speak_task: asyncio.Task[None] | None = None
        self._closing: bool = False
        self._messages: deque[ChatMessage] = deque(maxlen=200)
        self._last_error: str = ""

    def _load_prefs(self) -> dict[str, Any]:
        if not self.use_vault:
            return {}
        try:
            import json

            if self._prefs_path.is_file():
                data = json.loads(self._prefs_path.read_text(encoding="utf-8"))
                return data if isinstance(data, dict) else {}
        except Exception:
            pass
        return {}

    def _build_tts(self, spec: str, *, voice: str = "", speed: float = 1.0) -> TTS:
        fallback: TTS | None = None
        if spec.startswith("gemini:") and sys.platform == "win32":
            male_names = {v["name"] for v in GeminiTTS.VOICES if v["gender"] == "Male"}
            fb_voice = "Microsoft David Desktop" if (voice or "").strip().casefold() in male_names else "Microsoft Zira Desktop"
            fallback = WindowsSystemSpeechTTS(voice=fb_voice, speed=speed)
        if spec.startswith("gemini:"):
            self.hydrate_vault_keys()
        return make_tts(spec, self.cfg, voice=voice, speed=speed, fallback=fallback, cooldown_store=self._cooldowns)

    def _save_prefs(self) -> None:
        if not self.use_vault:
            return
        try:
            import json

            self._prefs_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "allow_desktop_control": self.allow_desktop_control,
                "tts_spec": self.tts_spec,
                "tts_enabled": self.tts_enabled,
                "tts_voice": self.tts_voice,
                "tts_speed": self.tts_speed,
            }
            self._prefs_path.write_text(json.dumps(payload), encoding="utf-8")
        except Exception:
            pass

    def _load_control_pref(self) -> bool:
        return bool(self._load_prefs().get("allow_desktop_control", False))

    def _save_control_pref(self) -> None:
        self._save_prefs()

    def _pick_default_stt(self) -> str:
        if os.environ.get("GROQ_API_KEY") or self._vault_has("GROQ_API_KEY"):
            # Full whisper-large-v3 is more accurate and had live 504 ms latency vs turbo 429.
            return "groq:whisper-large-v3"
        if os.environ.get("OPENAI_API_KEY") or self._vault_has("OPENAI_API_KEY"):
            return "openai:gpt-4o-mini-transcribe"
        if os.environ.get("GEMINI_API_KEY") or self._vault_has("GEMINI_API_KEY"):
            return "gemini:gemini-3.1-flash-lite"
        return "off"

    # ---- Voice input (explicit click-to-talk, works in every browser) ----
    def start_mic(self) -> dict[str, Any]:
        if self.stt_spec == "off":
            raise RuntimeError("No STT key configured. Add GROQ_API_KEY, OPENAI_API_KEY, or GEMINI_API_KEY in Settings.")
        self.stop_speaking()  # barge-in
        self._recorder.start()
        return {"listening": True, "stt": self.stt_spec}

    def _stt_candidates(self, *, cloud_only: bool = False, allow_warm_local: bool = False) -> list[str]:
        if self.stt_spec.startswith("fake:"):
            return [self.stt_spec]
        ordered: list[str] = [self.stt_spec]
        if os.environ.get("GROQ_API_KEY") or self._vault_has("GROQ_API_KEY"):
            # Full whisper-large-v3 first (best accuracy + measured 504 ms), then turbo.
            for m in ("groq:whisper-large-v3", "groq:whisper-large-v3-turbo"):
                if m not in ordered:
                    ordered.append(m)
        if os.environ.get("GEMINI_API_KEY") or self._vault_has("GEMINI_API_KEY"):
            for gm in ("gemini:gemini-3.1-flash-lite", "gemini:gemini-3-flash-preview", "gemini:gemini-flash-lite-latest"):
                if gm not in ordered:
                    ordered.append(gm)
        if os.environ.get("OPENAI_API_KEY") or self._vault_has("OPENAI_API_KEY"):
            if "openai:gpt-4o-mini-transcribe" not in ordered:
                ordered.append("openai:gpt-4o-mini-transcribe")
        if not cloud_only or allow_warm_local:
            try:
                from ..audio import local_speech

                if not cloud_only:
                    local_spec = local_speech.downloaded()
                    if local_spec and local_spec not in ordered:
                        ordered.append(local_spec)
                elif allow_warm_local and local_speech._model is not None:
                    warm_spec = local_speech._model.spec
                    if warm_spec and warm_spec not in ordered:
                        ordered.append(warm_spec)
            except Exception:
                pass
        now = time.monotonic()
        active = [
            s
            for s in ordered
            if s.startswith(("whisper:", "parakeet:", "canary:"))
            or (self._stt_cooldowns.get(s, 0.0) <= now and not self._cooldowns.is_cooling(f"stt:{s}"))
        ]
        if active:
            return active
        if cloud_only and allow_warm_local:
            return ordered[-1:]
        cloud = [s for s in ordered if not s.startswith(("whisper:", "parakeet:", "canary:"))]
        return cloud[:1] if (cloud_only and cloud) else ordered[-1:]

    def set_shutdown_callback(self, cb: Any) -> None:
        self._shutdown_cb = cb

    async def _transcribe_with_fallback(
        self,
        pcm: bytes,
        rate: int,
        *,
        prompt: str | None = None,
        cloud_only: bool = False,
        allow_warm_local: bool = False,
        per_provider_timeout_s: float | None = None,
    ) -> tuple[str, str, float]:
        self.hydrate_vault_keys()
        self.cfg.stt_language = "" if self.stt_language == "auto" else self.stt_language
        from ..audio.stt import normalize_pcm_gain

        # Boost quiet laptop array mics safely so short commands like "open chrome" transcribe accurately.
        if not self.stt_spec.startswith("fake:"):
            pcm = normalize_pcm_gain(pcm)
        last_exc: Exception | None = None
        for spec in self._stt_candidates(cloud_only=cloud_only, allow_warm_local=allow_warm_local):
            is_local = spec.startswith(("whisper:", "parakeet:", "canary:"))
            if prompt is None and not self.voice_paused:
                self._emit_overlay(
                    "thinking",
                    "Working (offline)…" if is_local else "Working…",
                    force=True,
                )
            stt = make_stt(spec, self.cfg)
            if hasattr(stt, "prompt") and getattr(stt, "vendor", "") in ("groq", "openai"):
                stt.prompt = prompt if prompt is not None else STT_VOCAB_PROMPT
            t0 = time.perf_counter()
            effective_timeout = per_provider_timeout_s if per_provider_timeout_s is not None else (6.0 if not is_local else None)
            try:
                coro = stt.transcribe(pcm, rate)
                raw_text = (
                    await asyncio.wait_for(coro, timeout=effective_timeout)
                    if effective_timeout is not None
                    else await coro
                )
                ms = round((time.perf_counter() - t0) * 1000, 1)
                self.last_stt_used = spec
                return raw_text, spec, ms
            except Exception as exc:
                msg = str(exc)
                if isinstance(exc, asyncio.TimeoutError) or "429" in msg or "503" in msg:
                    cooldown = 300.0
                    low = msg.lower()
                    if isinstance(exc, asyncio.TimeoutError):
                        cooldown = 45.0
                    elif "requests per day" in low or "rpd" in low:
                        cooldown = 1800.0
                    elif m := re.search(r"try again in\s+(?:(\d+)h)?(?:(\d+)m)?(?:([\d.]+)s)?", msg, re.I):
                        if any(m.groups()):
                            cooldown = max(
                                30.0,
                                min(3600.0, float(m.group(1) or 0) * 3600 + float(m.group(2) or 0) * 60 + float(m.group(3) or 0)),
                            )
                    # Never cool down local offline models — they have no API quota!
                    if not is_local:
                        self._stt_cooldowns[spec] = time.monotonic() + cooldown
                        self._cooldowns.set(f"stt:{spec}", cooldown)
                    last_exc = exc
                    continue
                raise
        raise last_exc or RuntimeError("All STT providers hit rate limits.")

    async def transcribe_pcm(self, pcm: bytes, rate: int, *, submit: bool = True) -> dict[str, Any]:
        """Transcribe raw PCM16 audio via configured STT with 429 fallback and optionally execute."""
        if len(pcm) < 3200:
            return {"transcript": "", "stt": self.stt_spec, "stt_ms": 0.0, "skipped": "too_short"}
        level_db = rms_dbfs(pcm)
        min_db = -40.0 if self.voice_paused else -42.0
        if level_db < min_db:
            return {"transcript": "", "stt": self.stt_spec, "stt_ms": 0.0, "skipped": "silence", "rms_db": round(level_db, 1)}
        prompt = _WAKE_STT_PROMPT if self.voice_paused else None
        raw_text, used_spec, stt_ms = await self._transcribe_with_fallback(pcm, rate, prompt=prompt)
        transcript = repair_command_transcript(clean_transcript(raw_text))
        out: dict[str, Any] = {"transcript": transcript, "stt": used_spec, "stt_ms": stt_ms}
        if not transcript:
            if not self.voice_paused:
                self._emit_overlay("listening", "Didn't catch that — say again?", force=True)
            out["skipped"] = "unclear"
            return out
        if submit and transcript:
            # Strip leading "ATLAS, ..." wake prefix so "ATLAS, open Chrome" executes immediately
            # instead of treating "ATLAS" as a standalone wake turn.
            if (wm := _LEADING_WAKE_PREFIX_RE.match(transcript)) is not None:
                stripped = (wm.group(1) or wm.group(2) or "").strip()
                if stripped and not stripped.casefold().startswith(("wake up", "start listening")):
                    self.voice_paused = False
                    transcript = stripped
            if self._pending_approval is not None:
                decision = parse_voice_approval(transcript)
                if decision is not None:
                    resolved = self.resolve_approval(decision)
                    out["approval"] = resolved
                    return out
            if self._has_active_task() and _CANCEL_TASK_RE.match(transcript):
                cancelled = self.cancel_active_task_only("Cancelled by voice command")
                out["cancelled"] = cancelled
                self._emit_overlay("ok", "Cancelled ongoing task — speak next command.", force=True)
                return out
            if self.voice_paused:
                if _CLOSE_ATLAS_RE.match(transcript):
                    out["command"] = await self.submit_command(transcript)
                    return out
                if _VOICE_WAKE_RE.match(transcript):
                    self.voice_paused = False
                    self._emit_overlay("listening", "Listening… speak naturally (Ctrl+Alt+Space to stop)", force=True)
                    out["woke"] = True
                    return out
                # Keep amber Paused pill visible and clear about what wake word to use.
                self._emit_overlay("paused", "Paused — say 'ATLAS' or 'Start' (Ctrl+Alt+Space to exit mic)", force=True)
                out["skipped"] = "paused"
                return out
            short_cmd = transcript if len(transcript) <= 52 else transcript[:51].rstrip() + "…"
            self._emit_overlay("thinking", f"“{short_cmd}”", force=True)
            out["command"] = await self.submit_command(transcript)
        return out

    def _has_active_task(self) -> bool:
        if self._active_task_id is None:
            return False
        task = self._tasks.get(self._active_task_id)
        return task is not None and not task.is_terminal

    def _cleanup_stale_active_task(self) -> None:
        if self._active_task_id is None:
            return
        cur = self._tasks.get(self._active_task_id)
        if cur is None or cur.is_terminal:
            return
        orphaned_approval = cur.state == TaskState.WAITING_FOR_APPROVAL and self._pending_approval is None
        timed_out = False
        try:
            cur.check_timeout()
        except Exception:
            timed_out = True
        if orphaned_approval or timed_out:
            self.cancel_active_task_only("Auto-cancelled stale task")

    def cancel_active_task_only(self, reason: str = "Cancelled by user") -> dict[str, Any] | None:
        """Cancel the ongoing task (and any pending approval) while keeping hands-free listening live."""
        self.stop_speaking()
        if self._pending_approval is not None:
            pending, self._pending_approval = self._pending_approval, None
            if hasattr(pending, "approved"):
                pending.approved = False
            if hasattr(pending, "event"):
                pending.event.set()
        if self._active_job and not self._active_job.done():
            self._active_job.cancel()
        if self._handsfree is not None:
            self._handsfree.interrupt_turn()
        if self._active_task_id is None:
            return None
        task = self._tasks.get(self._active_task_id)
        if task and not task.is_terminal:
            task.cancel(reason)
            self._messages.append(ChatMessage("system", f"Task #{task.task_id} cancelled.", task_id=task.task_id))
            self._emit_overlay("ok", f"Cancelled task #{task.task_id}.", force=True)
            return task.to_dict()
        return None

    @staticmethod
    def _extract_command_during_approval(transcript: str) -> str:
        """Return a clear NEW command spoken during a pending approval, or '' otherwise.

        Fail-safe: hedged/ambiguous phrases and short approval-like replies ('yes', 'maybe',
        'wait', 'close it', 'do it') return '' so the approval prompt stays put.
        """
        raw = (transcript or "").strip()
        if not raw:
            return ""
        candidate = raw
        if (wm := _LEADING_WAKE_PREFIX_RE.match(raw)) is not None:
            inner = (wm.group(1) or wm.group(2) or "").strip()
            if inner:
                candidate = inner
        candidate = candidate.strip().rstrip(".!").strip()
        if not candidate:
            return ""
        low = candidate.casefold()
        # Reject short fillers, hedging, or ambiguous words referencing the pending prompt.
        if re.search(r"\b(?:maybe|perhaps|might|not\s+sure|unsure|dunno|idk|hmm|uh+|um+|wait|hold\s+on|or)\b", low):
            return ""
        if low in ("close it", "close that", "shut it", "do it", "do that", "press it", "send it", "delete it"):
            return ""
        # Match explicit non-ambiguous commands (safe navigation/media/system/app/search/window).
        if (
            _SWITCH_RE.match(candidate)
            or _OTHER_WINDOW_RE.match(candidate)
            or _DESCRIPTIVE_SWITCH_RE.match(candidate)
            or _EXISTING_OPEN_RE.match(candidate)
            or _OPEN_APP_RE.match(candidate)
            or _LIST_WINDOWS_RE.match(candidate)
            or _MEDIA_PAUSE_RE.match(candidate)
            or _MEDIA_NAV_RE.match(candidate)
            or _PLAY_YOUTUBE_RE.match(candidate)
            or _SEARCH_CURRENT_TAB_RE.match(candidate)
            or _SEARCH_RE.match(candidate)
            or _TIME_DATE_RE.match(candidate)
            or _BATTERY_RE.match(candidate)
            or _ACTIVE_CONTEXT_RE.match(candidate)
            or _WINDOW_STATE_RE.match(candidate)
            or _TAKE_SCREENSHOT_RE.match(candidate)
            or _TTS_STOP_SPEAK_RE.match(candidate)
            or _TTS_START_SPEAK_RE.match(candidate)
            or _TTS_CHANGE_VOICE_RE.match(candidate)
            or _TTS_SPEED_RE.match(candidate)
            or _VOICE_SLEEP_RE.match(candidate)
            or parse_media_command(candidate) is not None
        ):
            return candidate
        return ""

    async def _handle_voice_approval(self, pcm: bytes, rate: int) -> None:
        if len(pcm) < 3200 or rms_dbfs(pcm) < -42.0:
            return
        pending = self._pending_approval
        prompt = _APPROVAL_STT_PROMPT if pending is not None else _INTERRUPT_STT_PROMPT
        try:
            # Fast path for barge-in/approval: NEVER stall 24s cold-loading CPU whisper:small,
            # but allow an already-warm offline model as fallback when cloud STT hits 429.
            raw_text, _spec, _ms = await asyncio.wait_for(
                self._transcribe_with_fallback(
                    pcm,
                    rate,
                    prompt=prompt,
                    cloud_only=True,
                    allow_warm_local=True,
                    per_provider_timeout_s=3.5,
                ),
                timeout=7.5,
            )
        except Exception as exc:
            if pending is not None and self._pending_approval is pending:
                self._emit_overlay("approval", f"Voice check failed ({str(exc)[:60]}) — click Approve/Deny")
            return
        transcript = clean_transcript(raw_text)
        if not transcript:
            return
        if pending is not None and self._pending_approval is pending:
            decision = parse_voice_approval(transcript)
            if decision is not None:
                self.resolve_approval(decision)
                return
            # If the user spoke a clear NEW command (e.g. "Switch to Chrome"), safely
            # cancel/deny the stale pending approval (NEVER run it!) and execute the new command.
            new_cmd = self._extract_command_during_approval(transcript)
            if new_cmd:
                self.cancel_active_task_only("Superseded by new voice command")
                self.voice_paused = False
                self._emit_overlay("thinking", f"Cancelled pending — running: {new_cmd}", force=True)
                if self._handsfree is not None and self._handsfree.active:
                    async def _run_replacement() -> str:
                        res = await self.submit_command(new_cmd)
                        return str(res.get("reply") or "")
                    self._handsfree.replace_turn(_run_replacement)
                else:
                    self.start_command_async(new_cmd)
                return
            short = transcript[:32]
            self._emit_overlay("approval", f"Heard {short!r} — say yes/do it or no/cancel ({pending.summary})")
            return
        is_thinking = self._has_active_task() or (self._handsfree is not None and self._handsfree.is_busy)
        if not is_thinking:
            return
        stripped = ""
        if (wm := _LEADING_WAKE_PREFIX_RE.match(transcript)) is not None:
            candidate = (wm.group(1) or wm.group(2) or "").strip()
            if candidate and not candidate.casefold().startswith(("wake up", "start listening")):
                stripped = candidate
        if stripped and not _CANCEL_TASK_RE.match(stripped) and not _VOICE_WAKE_RE.match(stripped):
            self.cancel_active_task_only("Interrupted by voice")
            self.voice_paused = False
            self._emit_overlay("thinking", f"Interrupted — running: {stripped}", force=True)
            if self._handsfree is not None and self._handsfree.active:
                async def _run_followup() -> str:
                    res = await self.submit_command(stripped)
                    return str(res.get("reply") or "")
                self._handsfree.replace_turn(_run_followup)
            else:
                self.start_command_async(stripped)
            return
        if _CANCEL_TASK_RE.match(transcript) or _VOICE_WAKE_RE.match(transcript) or _LEADING_WAKE_PREFIX_RE.match(transcript):
            self.cancel_active_task_only("Interrupted by voice")
            self.voice_paused = False
            self._emit_overlay("listening", "Interrupted — listening for your command…", force=True)

    def start_handsfree(self, loop: asyncio.AbstractEventLoop, on_state: Any = None) -> dict[str, Any]:
        """Start continuous hands-free voice loop (explicit opt-in)."""
        if self.stt_spec == "off":
            raise RuntimeError("No STT key configured. Add GROQ_API_KEY, OPENAI_API_KEY, or GEMINI_API_KEY in Settings.")
        self.stop_live_voice()
        self.stop_speaking()  # barge-in
        self._recorder.cancel()
        if self._handsfree is not None and self._handsfree.active:
            return {"handsfree": True, "state": self.handsfree_state}
        self._handsfree_listener = on_state

        def _handle_state(state: str, text: str) -> None:
            self.handsfree_state = state
            self.handsfree_text = text
            if self._handsfree_listener is not None:
                self._handsfree_listener(state, text)

        async def _on_utterance(pcm: bytes, rate: int) -> str:
            res = await self.transcribe_pcm(pcm, rate, submit=True)
            if res.get("skipped") or res.get("woke"):
                return ""
            if not res.get("transcript"):
                return ""
            if self.voice_paused:
                return ""
            return str((res.get("command") or {}).get("reply") or res["transcript"])

        hf = HandsFreeVoiceLoop(
            on_utterance=_on_utterance,
            on_state=_handle_state,
            on_barge_in=self.stop_speaking,
            is_waiting_approval=lambda: (
                self._pending_approval is not None
                or self._has_active_task()
                or not self.voice_paused
            ),
            on_approval_utterance=self._handle_voice_approval,
            is_paused=lambda: self.voice_paused,
            device=self.mic_device,
            hangover_ms=820,
        )
        hf.start(loop)
        self._handsfree = hf
        return {"handsfree": True, "stt": self.stt_spec}

    def stop_handsfree(self) -> dict[str, Any]:
        self.stop_speaking()
        if self._handsfree is not None:
            self._handsfree.stop()
            self._handsfree = None
        self.voice_paused = False
        self.handsfree_state = "stopped"
        self.handsfree_text = ""
        return {"handsfree": False}

    @property
    def handsfree_active(self) -> bool:
        return self._handsfree is not None and self._handsfree.active

    @property
    def live_voice_active(self) -> bool:
        return self._live_voice is not None and self._live_voice.active

    def _handle_hardware_override(self, reason: str) -> None:
        """Instant Skydive-style override on physical mouse grab or double-Esc."""
        label = "Paused (mouse moved)" if reason == "mouse_move" else "Stopped (Esc×2)"
        self.stop_speaking()
        self.cancel_active_task_only(label)
        try:
            get_draw_overlay().clear()
        except Exception:
            pass
        self._emit_overlay("paused", f"{label} — speak or click to resume", force=True)

    async def handle_live_direct_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        """Execute a direct Gemini 4 Live action in ONE hop with full safety gates."""

        label = str(args.get("label") or args.get("title") or args.get("name") or "")
        verdict = await safety_probe.probe_action_with_monitor(name, args, label=label)
        if verdict.denied:
            return {"ok": False, "error": verdict.reason}

        # Read-only & visual highlight actions work even with Desktop Control OFF.
        if name == "observe_controls":
            ctx = await asyncio.to_thread(self.context.snapshot)
            if computer_use.is_sensitive_title(ctx.foreground_title):
                return {"ok": False, "error": "Sensitive window active — skipped UI inspection."}
            await self.agent._refresh_ui_snapshot(ctx.foreground_hwnd, timeout_s=1.0)
            return {
                "ok": True,
                "window": ctx.foreground_title,
                "controls": self.agent._last_ui_text[:2800] or "(no interactive controls found)",
            }

        if name == "highlight_target":
            from ..capture.displays_win import list_displays

            displays = await asyncio.to_thread(list_displays)
            if not displays:
                return {"ok": False, "error": "no display detected"}
            d = displays[0]
            px = d.x + float(args.get("x", 0)) / 1000.0 * d.width_pt
            py = d.y + float(args.get("y", 0)) / 1000.0 * d.height_pt
            get_draw_overlay().highlight_point(px, py, label=label[:40], duration_s=2.2, color="#38bdf8")
            return {"ok": True, "highlighted": {"x": round(px, 1), "y": round(py, 1), "label": label}}

        if name == "open_app":
            app = await asyncio.to_thread(windows_ops.open_app, str(args.get("name", "")))
            self.context.invalidate()
            return {"ok": True, "opened_app": app.name}

        if name == "switch_window":
            win = await asyncio.to_thread(windows_ops.switch_window, str(args.get("title", "")))
            self.context.invalidate()
            self.context_watcher.invalidate()
            return {"ok": True, "focused_window": win.title}

        if name == "batch_actions":
            raw_steps = args.get("steps") or []
            if not isinstance(raw_steps, list) or not raw_steps:
                return {"ok": False, "error": "steps must be a non-empty list"}
            results: list[dict[str, Any]] = []
            for step in raw_steps[:5]:
                if not isinstance(step, dict):
                    return {"ok": False, "error": "invalid step object", "completed": results}
                sub_tool = str(step.get("tool") or "").strip()
                sub_args = step.get("args") or {}
                if sub_tool == "batch_actions":
                    return {"ok": False, "error": "nested batch_actions not allowed", "completed": results}
                sub_res = await self.handle_live_direct_tool(sub_tool, dict(sub_args))
                results.append({"tool": sub_tool, "result": sub_res})
                if not sub_res.get("ok"):
                    return {"ok": False, "stopped_at": sub_tool, "error": sub_res.get("error", "failed"), "completed": results}
            return {"ok": True, "count": len(results), "completed": results}

        # All mutating desktop inputs require Desktop Control ON.
        if not self.allow_desktop_control:
            msg = "Desktop Control is OFF — enable it on the pill to click or type."
            self._notify_control_required(f"Enable Desktop Control for {name}")
            return {"ok": False, "error": msg}

        if verdict.needs_approval:
            task = self._new_task(verdict.reason or f"Live action: {name}")
            task.transition(TaskState.WAITING_FOR_APPROVAL, verdict.reason)
            approved = await self._wait_for_approval(task, name, verdict.reason, args)
            if not approved:
                task.fail("Denied by user")
                return {"ok": False, "error": "denied by user"}
            task.complete("Approved")

        self.override_watcher.note_programmatic_move(grace_s=0.55)
        self._live_acting = True
        try:
            if name == "click_element_id":
                eid = int(args.get("element_id", -1))
                el = self.agent._last_ui_elements.get(eid)
                if not el:
                    return {"ok": False, "error": f"Element [{eid}] not found — call observe_controls first."}
                x, y = float(el["x"]), float(el["y"])
                el_label = str(el.get("label") or label)
                el_verdict = safety_probe.probe_action(name, args, label=el_label)
                if el_verdict.denied:
                    return {"ok": False, "error": el_verdict.reason}
                if el_verdict.needs_approval:
                    task = self._new_task(el_verdict.reason)
                    task.transition(TaskState.WAITING_FOR_APPROVAL, el_verdict.reason)
                    approved = await self._wait_for_approval(task, name, el_verdict.reason, args)
                    if not approved:
                        task.fail("Denied by user")
                        return {"ok": False, "error": "denied by user"}
                    task.complete("Approved")
                get_draw_overlay().clear()
                before_patch = await asyncio.to_thread(computer_use.capture_region_gray, x, y)
                res = await asyncio.to_thread(
                    computer_use.click_at,
                    x,
                    y,
                    button=str(args.get("button") or "left"),
                    double=bool(args.get("double", False)),
                )
                changed, _delta = await asyncio.to_thread(computer_use.verify_region_changed, before_patch, x, y)
                get_draw_overlay().highlight_point(x, y, duration_s=0.5)
                res["screen_changed"] = changed
                res["label"] = el_label
                return res

            if name == "click_at":
                from ..capture.displays_win import list_displays

                displays = await asyncio.to_thread(list_displays)
                if not displays:
                    return {"ok": False, "error": "no display detected"}
                d = displays[0]
                x = d.x + float(args.get("x", 0)) / 1000.0 * d.width_pt
                y = d.y + float(args.get("y", 0)) / 1000.0 * d.height_pt
                get_draw_overlay().clear()
                before_patch = await asyncio.to_thread(computer_use.capture_region_gray, x, y)
                res = await asyncio.to_thread(
                    computer_use.click_at,
                    x,
                    y,
                    button=str(args.get("button") or "left"),
                    double=bool(args.get("double", False)),
                )
                changed, _delta = await asyncio.to_thread(computer_use.verify_region_changed, before_patch, x, y)
                get_draw_overlay().highlight_point(x, y, duration_s=0.5)
                res["screen_changed"] = changed
                return res

            if name == "type_into_field":
                if "x" in args and "y" in args and args["x"] is not None and args["y"] is not None:
                    from ..capture.displays_win import list_displays

                    displays = await asyncio.to_thread(list_displays)
                    if displays:
                        d = displays[0]
                        px = d.x + float(args["x"]) / 1000.0 * d.width_pt
                        py = d.y + float(args["y"]) / 1000.0 * d.height_pt
                        get_draw_overlay().clear()
                        await asyncio.to_thread(computer_use.click_at, px, py)
                        get_draw_overlay().highlight_point(px, py, duration_s=0.45)
                return await asyncio.to_thread(
                    computer_use.type_text,
                    str(args.get("text", "")),
                    press_enter=bool(args.get("press_enter", False)),
                )

            if name == "press_key":
                return await asyncio.to_thread(computer_use.press_combo, str(args.get("combo", "")))

            if name == "scroll_screen":
                return await asyncio.to_thread(
                    computer_use.scroll_screen,
                    str(args.get("direction", "down")),
                    int(args.get("amount", 6) or 6),
                )
        finally:
            self._live_acting = False
        return {"ok": False, "error": f"unsupported live tool: {name}"}

    def start_live_voice(
        self,
        loop: asyncio.AbstractEventLoop,
        on_state: Any = None,
        *,
        model: str = DEFAULT_LIVE_MODEL,
        play_audio: bool = True,
        enable_vision: bool = True,
    ) -> dict[str, Any]:
        """Start opt-in real-time Gemini 4 Live full-duplex voice + live screen vision mode."""
        self.hydrate_vault_keys()
        api_key = os.environ.get("GEMINI_API_KEY") or self.cfg.api_key("gemini")
        if not api_key:
            raise RuntimeError("GEMINI_API_KEY is required for Gemini Live streaming voice.")
        self.stop_handsfree()
        self.stop_speaking()
        self._recorder.cancel()
        if self._live_voice is not None and self._live_voice.active:
            return {"live": True, "model": self._live_voice.model, "vision": self._live_voice.vision_enabled, "state": self.live_voice_state}
        self._handsfree_listener = on_state

        def _handle_live_state(state: str, text: str) -> None:
            self.live_voice_state = state
            self.live_voice_text = text
            if self._handsfree_listener is not None:
                self._handsfree_listener(state, text)

        lv = GeminiLiveVoiceSession(
            api_key=api_key,
            execute_command=self.submit_command,
            resolve_approval=self.resolve_approval,
            direct_tool=self.handle_live_direct_tool,
            capture_frame=self.native_capture.grab_frame_safe,
            on_state=_handle_live_state,
            model=model,
            device=self.mic_device,
            play_audio=play_audio,
            enable_vision=enable_vision,
        )
        lv.start(loop)
        self._live_voice = lv
        return {"live": True, "model": model, "vision": enable_vision, "capture": self.native_capture.status()}

    def stop_live_voice(self) -> dict[str, Any]:
        if self._live_voice is not None:
            self._live_voice.stop()
            self._live_voice = None
        self.live_voice_state = "stopped"
        self.live_voice_text = ""
        return {"live": False}

    def cancel_mic(self) -> dict[str, Any]:
        self._recorder.cancel()
        self.stop_handsfree()
        self.stop_live_voice()
        return {"listening": False, "handsfree": False, "live": False}

    def set_overlay_listener(self, listener: Any) -> None:
        self._overlay_listener = listener

    def _emit_overlay(self, state: str, text: str, *, force: bool = False) -> None:
        self._last_overlay_status = {"visible": state != "hide" and state != "stopped", "state": state, "text": text}
        listener = self._overlay_listener
        if listener is not None:
            try:
                listener(state, text, force)
            except TypeError:
                listener(state, text)
            except Exception:
                pass

    def _notify_control_required(self, summary: str) -> None:
        self._emit_overlay("control_off", summary)

    async def _wait_for_approval(self, task: TaskExecution, tool_name: str, summary: str, args: dict[str, Any]) -> bool:
        ev = asyncio.Event()
        pending = PendingApproval(task_id=task.task_id, tool_name=tool_name, summary=summary, args=args, event=ev)
        self._pending_approval = pending
        self._emit_overlay("approval", f"Approve? {summary} (say yes/do it or no/cancel)")
        try:
            await asyncio.wait_for(ev.wait(), timeout=120.0)
            return pending.approved
        except asyncio.TimeoutError:
            return False
        finally:
            if self._pending_approval is pending:
                self._pending_approval = None
                self._emit_overlay("thinking", "Continuing…" if pending.approved else "Action denied")

    def resolve_approval(self, approved: bool) -> dict[str, Any] | None:
        pending = self._pending_approval
        if pending is None:
            return None
        pending.approved = bool(approved)
        pending.event.set()
        return {"task_id": pending.task_id, "approved": pending.approved, "summary": pending.summary}

    def list_microphones(self) -> list[dict[str, Any]]:
        return list_input_devices()

    async def stop_mic_and_transcribe(self, *, submit: bool = False) -> dict[str, Any]:
        pcm = self._recorder.stop()
        if len(pcm) < 3200:  # < 100 ms at 16 kHz PCM16
            return {"listening": False, "transcript": "", "stt": self.stt_spec, "stt_ms": 0.0, "skipped": "too_short"}
        # Silence gate: stops Groq Whisper hallucinating "Thank you." on silence/noise.
        level_db = rms_dbfs(pcm)
        if level_db < -42.0:
            return {
                "listening": False,
                "transcript": "",
                "stt": self.stt_spec,
                "stt_ms": 0.0,
                "skipped": "silence",
                "rms_db": round(level_db, 1),
            }
        raw_text, used_spec, stt_ms = await self._transcribe_with_fallback(pcm, self._recorder.rate)
        transcript = clean_transcript(raw_text)
        result: dict[str, Any] = {
            "listening": False,
            "transcript": transcript,
            "stt": used_spec,
            "stt_ms": stt_ms,
        }
        if submit and transcript:
            result["command"] = await self.submit_command(transcript)
        return result

    # ---- Credentials (never expose values) ----
    def _vault_has(self, name: str) -> bool:
        if not self.use_vault:
            return False
        try:
            return credentials_win.has_secret(name)
        except Exception:
            return False

    def _vault_get(self, name: str) -> str | None:
        if not self.use_vault:
            return None
        try:
            return credentials_win.get_secret(name)
        except Exception:
            return None

    def key_statuses(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for name in MANAGED_KEYS:
            in_env = bool(os.environ.get(name))
            in_vault = self._vault_has(name)
            out.append(
                {
                    "name": name,
                    "configured": in_env or in_vault,
                    "source": "env" if in_env else ("vault" if in_vault else "missing"),
                }
            )
        return out

    def set_key(self, name: str, value: str) -> dict[str, Any]:
        clean_name = (name or "").strip().upper()
        if clean_name not in MANAGED_KEYS:
            raise ValueError(f"unsupported key name {name!r}; allowed: {', '.join(MANAGED_KEYS)}")
        if not self.use_vault:
            raise RuntimeError("Windows Credential Manager is unavailable in this environment")
        credentials_win.set_secret(clean_name, value)
        # Export into this process environment only so providers pick it up immediately.
        os.environ[clean_name] = value
        return {"name": clean_name, "configured": True, "source": "vault"}

    def delete_key(self, name: str) -> dict[str, Any]:
        clean_name = (name or "").strip().upper()
        if clean_name not in MANAGED_KEYS:
            raise ValueError(f"unsupported key name {name!r}")
        removed = False
        if self.use_vault:
            removed = credentials_win.delete_secret(clean_name)
        return {"name": clean_name, "removed": removed, "configured": bool(os.environ.get(clean_name))}

    def hydrate_vault_keys(self) -> None:
        """Load missing keys from Windows Credential Manager into this process env."""
        if not self.use_vault:
            return
        for name in MANAGED_KEYS:
            if not os.environ.get(name):
                val = self._vault_get(name)
                if val:
                    os.environ[name] = val

    # ---- Status & Settings ----
    def status(self) -> dict[str, Any]:
        active = self._tasks.get(self._active_task_id) if self._active_task_id is not None else None
        native = self.windows_client_bin is not None and self.windows_client_bin.is_file()
        return {
            "platform": sys.platform,
            "assistant_state": active.state.value if active and not active.is_terminal else TaskState.IDLE.value,
            "mode": self.mode,
            "allowed_modes": list(ALLOWED_MODES),
            "target_app": self.target_app,
            "windows_backend": {
                "kind": "native-rust" if native else "python-mss",
                "available": native,
                "path": str(self.windows_client_bin) if native else "",
                "password_manager_blackout": native,
            },
            "native_capture": self.native_capture.status(),
            "early_exec": self.early_stats.to_dict(),
            "provider": self.provider,
            "providers": list(SUPPORTED_PROVIDERS),
            "allow_desktop_control": self.allow_desktop_control,
            "stt": {
                "backend": self.stt_spec,
                "language": self.stt_language,
                "mic_device": self.mic_device,
                "hotkey": self.hotkey_status,
                "listening": self._recorder.active or self.handsfree_active or self.live_voice_active,
                "handsfree": self.handsfree_active,
                "handsfree_state": self.handsfree_state,
                "handsfree_text": self.handsfree_text,
                "live": self.live_voice_active,
                "live_state": self.live_voice_state,
                "live_text": self.live_voice_text,
                "live_model": DEFAULT_LIVE_MODEL,
                "live_stats": self._live_voice.stats() if self._live_voice is not None else None,
            },
            "pending_approval": (
                {
                    "task_id": self._pending_approval.task_id,
                    "tool_name": self._pending_approval.tool_name,
                    "summary": self._pending_approval.summary,
                }
                if self._pending_approval is not None
                else None
            ),
            "tts": {
                "backend": self.tts_spec,
                "enabled": self.tts_enabled,
                "voice": self.tts_voice,
                "speed": self.tts_speed,
            },
            "active_task_id": active.task_id if active and not active.is_terminal else None,
            "memory_count": len(self.memory.list()),
            "last_intent": self.last_intent_log,
            "last_error": redact(self._last_error) if self._last_error else "",
            "recent_failures": list(self.agent.recent_failures[-5:]),
            "open_alerts": len(self.watchdog.list_alerts(only_open=True)),
            "keys": self.key_statuses(),
        }

    def check_health(self) -> dict[str, Any]:
        pending = (
            {
                "task_id": self._pending_approval.task_id,
                "tool_name": self._pending_approval.tool_name,
                "summary": self._pending_approval.summary,
            }
            if self._pending_approval is not None
            else None
        )
        return self.watchdog.check_health(
            pending_approval=pending,
            active_cooldowns=self._cooldowns.active(),
            last_error=self._last_error,
        )

    def update_settings(self, data: dict[str, Any]) -> dict[str, Any]:
        if "provider" in data:
            prov = str(data["provider"]).strip()
            if not prov or ":" not in prov:
                raise ValueError("provider must look like 'vendor:model' (e.g. fake:demo)")
            self.provider = prov
            if prov.startswith("groq-agent:"):
                self.agent.groq_model = prov.split(":", 1)[1]
        if "stt_language" in data:
            lang = str(data["stt_language"]).strip().lower() or "auto"
            self.stt_language = lang
            self.cfg.stt_language = "" if lang == "auto" else lang
        if "mic_device" in data:
            val = data["mic_device"]
            self.mic_device = None if val in (None, "", "default") else int(val)
            self._recorder.set_device(self.mic_device)
            if self._handsfree is not None:
                self._handsfree.set_device(self.mic_device)
        if "mode" in data:
            mode = str(data["mode"]).strip().lower()
            if mode not in ALLOWED_MODES:
                raise ValueError(f"unsupported mode {mode!r}; allowed: {', '.join(ALLOWED_MODES)} (drive requires consent dialog)")
            self.mode = mode
        if "target_app" in data:
            self.target_app = str(data["target_app"]).strip()
        if "allow_desktop_control" in data:
            self.allow_desktop_control = bool(data["allow_desktop_control"])
            self.agent.allow_desktop_control = self.allow_desktop_control
            self._save_control_pref()
        if self.mode == "background" and not self.target_app:
            self.mode = "dry-run"
            raise ValueError("background mode requires a target app (e.g. notepad or CalculatorApp)")
        prefs_dirty = False
        if "tts_enabled" in data:
            self.tts_enabled = bool(data["tts_enabled"])
            prefs_dirty = True
            if not self.tts_enabled:
                self.stop_speaking()
        if "tts_voice" in data:
            self.tts_voice = str(data["tts_voice"]).strip()
            self._tts.voice = self.tts_voice
            prefs_dirty = True
        if "tts_speed" in data:
            self.tts_speed = clamp_speed(float(data["tts_speed"]))
            self._tts.speed = self.tts_speed
            prefs_dirty = True
        if prefs_dirty:
            self._save_prefs()
        if "tts_spec" in data:
            spec = str(data["tts_spec"]).strip() or "off"
            old = self._tts
            if spec.startswith("gemini:") and "microsoft " in self.tts_voice.casefold():
                self.tts_voice = "aoede"
            elif spec in ("windows", "sapi") and self.tts_voice.casefold() in {v["name"] for v in GeminiTTS.VOICES}:
                self.tts_voice = ""
            self._tts = self._build_tts(spec, voice=self.tts_voice, speed=self.tts_speed)
            self.tts_spec = spec
            self._voice_profiles_cache = None
            self._save_prefs()
            if isinstance(old, (WindowsSystemSpeechTTS, GeminiTTS)):
                old.close()
        return self.status()

    # ---- TTS ----
    def list_voices(self) -> list[str]:
        if isinstance(self._tts, (WindowsSystemSpeechTTS, GeminiTTS)):
            return self._tts.list_voices()
        if self._tts.voice:
            return [self._tts.voice]
        return []

    def _get_voice_profiles(self) -> list[dict[str, str]]:
        if self._voice_profiles_cache is not None:
            return self._voice_profiles_cache
        if isinstance(self._tts, (WindowsSystemSpeechTTS, GeminiTTS)):
            profiles = self._tts.list_voice_profiles()
            self._voice_profiles_cache = profiles
            return profiles
        if self._tts.voice:
            return [{"name": self._tts.voice, "gender": "", "culture": ""}]
        return []

    def select_voice_by_hint(self, hint: str) -> tuple[str | None, list[dict[str, str]]]:
        """Match a natural voice hint ('female', 'male', 'zira', 'david', etc.) against installed voices."""
        clean = (hint or "").strip().casefold()
        profiles = self._get_voice_profiles()
        if not clean or not profiles:
            return None, profiles
        want_female = bool(re.search(r"\b(?:female|woman|girl|lady|she|her)\b", clean))
        want_male = not want_female and bool(re.search(r"\b(?:male|man|boy|guy|he|him)\b", clean))
        if want_female:
            match = next((p for p in profiles if "female" in p.get("gender", "").casefold()), None)
            if match is None:
                match = next((p for p in profiles if any(n in p["name"].casefold() for n in ("zira", "aria", "jenny", "ava", "hazel", "susan"))), None)
            if match:
                return match["name"], profiles
        if want_male:
            match = next((p for p in profiles if p.get("gender", "").casefold() == "male"), None)
            if match is None:
                match = next((p for p in profiles if any(n in p["name"].casefold() for n in ("david", "mark", "george", "guy"))), None)
            if match:
                return match["name"], profiles
        exact = next((p for p in profiles if p["name"].casefold() == clean), None)
        if exact:
            return exact["name"], profiles
        partial = next((p for p in profiles if clean in p["name"].casefold()), None)
        if partial:
            return partial["name"], profiles
        return None, profiles

    async def apply_voice_settings(self, args: dict[str, Any]) -> dict[str, Any]:
        """Apply ATLAS's own voice/TTS preferences safely (never touches Windows Narrator or permissions)."""
        changed: list[str] = []
        if "tts_voice" in args and str(args["tts_voice"] or "").strip():
            hint = str(args["tts_voice"]).strip()
            matched, profiles = await asyncio.to_thread(self.select_voice_by_hint, hint)
            if not matched:
                available = ", ".join(p["name"] for p in profiles) or "none installed"
                return {"ok": False, "error": f"No voice matching '{hint}'. Installed voices: {available}."}
            self.tts_voice = matched
            self._tts.voice = matched
            changed.append(f"voice={matched}")
            # Switching voice implies the user wants to hear ATLAS in that voice.
            if "tts_enabled" not in args:
                self.tts_enabled = True
                changed.append("speech=on")
        if "tts_speed" in args and args["tts_speed"] is not None:
            self.tts_speed = clamp_speed(float(args["tts_speed"]))
            self._tts.speed = self.tts_speed
            changed.append(f"speed={self.tts_speed:.1f}x")
        if "tts_enabled" in args and args["tts_enabled"] is not None:
            self.tts_enabled = bool(args["tts_enabled"])
            changed.append(f"speech={'on' if self.tts_enabled else 'off'}")
            if not self.tts_enabled:
                self.stop_speaking()
        if changed:
            self._save_prefs()
        speak_now = str(args.get("speak_now") or "").strip()
        if speak_now and self.tts_enabled and not self.live_voice_active:
            # Let _finish_reply speak the final line instead of overlapping here.
            self.stop_speaking()
        return {
            "ok": True,
            "tts_enabled": self.tts_enabled,
            "tts_voice": self.tts_voice or "system default",
            "tts_speed": self.tts_speed,
            "changed": changed,
        }

    async def speak(self, text: str) -> None:
        cleaned = (text or "").strip()
        if not cleaned or self.live_voice_active:
            return
        self._tts.stop()
        await self._tts.speak(cleaned)

    def stop_speaking(self) -> None:
        task, self._speak_task = self._speak_task, None
        if task is not None and not task.done():
            task.cancel()
        self._tts.stop()

    # ---- Messages & Tasks ----
    def messages(self) -> list[dict[str, Any]]:
        return [m.to_dict() for m in self._messages]

    def clear_messages(self) -> int:
        n = len(self._messages)
        self._messages.clear()
        self.memory.clear_short_term()
        return n

    def tasks(self) -> list[dict[str, Any]]:
        return [self._tasks[tid].to_dict() for tid in reversed(self._task_order) if tid in self._tasks]

    def clear_completed_tasks(self) -> int:
        keep: list[int] = []
        removed = 0
        for tid in self._task_order:
            t = self._tasks.get(tid)
            if t and t.is_terminal:
                self._tasks.pop(tid, None)
                removed += 1
            elif t:
                keep.append(tid)
        self._task_order = deque(keep, maxlen=50)
        return removed

    def _new_task(self, description: str) -> TaskExecution:
        tid = self._next_task_id
        self._next_task_id += 1
        task = TaskExecution(task_id=tid, description=description)
        self._tasks[tid] = task
        self._task_order.append(tid)
        self._active_task_id = tid
        return task

    def cancel_active(self, reason: str = "Cancelled by user") -> dict[str, Any] | None:
        self.stop_speaking()
        self.stop_handsfree()
        if self._pending_approval is not None:
            self._pending_approval.approved = False
            self._pending_approval.event.set()
        if self._active_job and not self._active_job.done():
            self._active_job.cancel()
        if self._active_task_id is None:
            return None
        task = self._tasks.get(self._active_task_id)
        if task and not task.is_terminal:
            task.cancel(reason)
            self._messages.append(ChatMessage("system", f"Task #{task.task_id} cancelled.", task_id=task.task_id))
            return task.to_dict()
        return None

    async def submit_command(self, text: str) -> dict[str, Any]:
        cleaned = (text or "").strip()
        if not cleaned:
            raise ValueError("command cannot be empty")
        # Always silence any ongoing reply as soon as a new command arrives.
        self.stop_speaking()
        self._cleanup_stale_active_task()
        if self._has_active_task() and _CANCEL_TASK_RE.match(cleaned):
            cancelled = self.cancel_active_task_only("Cancelled by user")
            msg = f"Cancelled task #{cancelled['task_id']}." if cancelled else "No active task to cancel."
            return {"task": cancelled, "reply": msg}
        if self._active_task_id is not None:
            cur = self._tasks.get(self._active_task_id)
            if cur and not cur.is_terminal:
                raise RuntimeError(f"task #{cur.task_id} is still running; cancel it first")

        self._last_error = ""
        task = self._new_task(cleaned)
        self._messages.append(ChatMessage("user", cleaned, task_id=task.task_id))
        try:
            self.memory.add_short_term("user", cleaned)
        except MemoryError:
            pass

        task.transition(TaskState.PLANNING, "analyzing request")
        # Fast path 1: zero-latency deterministic local commands.
        try:
            handled = await self._try_local_command(cleaned, task)
        except asyncio.CancelledError:
            if self._pending_approval is not None and self._pending_approval.task_id == task.task_id:
                self._pending_approval = None
            raise
        except Exception as exc:
            err = redact(str(exc))
            self._last_error = err
            if self._pending_approval is not None and self._pending_approval.task_id == task.task_id:
                self._pending_approval = None
            if not task.is_terminal:
                task.fail(err)
            self._finish_reply(task, f"Error: {err}", "error")
            return {"task": task.to_dict(), "reply": f"Error: {err}"}
        if handled is not None:
            reply, source = handled
            self._finish_reply(task, reply, source)
            return {"task": task.to_dict(), "reply": reply}

        # Fast path 2: warm multi-step tool-calling agent (Groq ~320-410 ms + on-demand Gemini Vision + optional Desktop Control).
        if self.provider.startswith("groq-agent:") and self.mode == "dry-run":
            self.hydrate_vault_keys()
            self.agent.groq_model = self.provider.split(":", 1)[1]
            self.agent.allow_desktop_control = self.allow_desktop_control
            if self.agent.available():
                try:
                    reply, metrics = await self.agent.run(cleaned, task)
                except asyncio.CancelledError:
                    if self._pending_approval is not None and self._pending_approval.task_id == task.task_id:
                        self._pending_approval = None
                    raise
                except Exception as exc:
                    err = redact(str(exc))
                    self._last_error = err
                    if self._pending_approval is not None and self._pending_approval.task_id == task.task_id:
                        self._pending_approval = None
                    if not task.is_terminal:
                        task.fail(err)
                    self._finish_reply(task, f"Error: {err}", "error")
                    return {"task": task.to_dict(), "reply": f"Error: {err}"}
                source = f"agent ({metrics.get('model', '')} · {metrics.get('total_ms', 0):.0f} ms)"
                self._finish_reply(task, reply, source)
                return {"task": task.to_dict(), "reply": reply, "metrics": metrics}

        # Fallback: native Freefall Rust client (`freefall-windows.exe`) or Python dry-run CLI.
        try:
            reply = await self._run_brain_dry_run(cleaned, task)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            err = redact(str(exc))
            self._last_error = err
            if not task.is_terminal:
                task.fail(err)
            self._finish_reply(task, f"Error: {err}", "error")
            return {"task": task.to_dict(), "reply": f"Error: {err}"}
        self._finish_reply(task, reply, "brain")
        return {"task": task.to_dict(), "reply": reply}

    def start_command_async(self, text: str) -> dict[str, Any]:
        """Launch submit_command on the event loop so the UI stays non-blocking during approvals/vision."""
        cleaned = (text or "").strip()
        if not cleaned:
            raise ValueError("command cannot be empty")
        self._cleanup_stale_active_task()
        if self._has_active_task() and _CANCEL_TASK_RE.match(cleaned):
            self.cancel_active_task_only("Cancelled by user")
            return {"accepted": True, "cancelled": True}
        if self._active_task_id is not None:
            cur = self._tasks.get(self._active_task_id)
            if cur and not cur.is_terminal:
                raise RuntimeError(f"task #{cur.task_id} is still running; cancel it first")

        async def _runner() -> None:
            try:
                await self.submit_command(cleaned)
            except asyncio.CancelledError:
                pass
            except Exception as exc:
                self._last_error = redact(str(exc))
                if self._active_task_id is not None:
                    t = self._tasks.get(self._active_task_id)
                    if t and not t.is_terminal:
                        t.fail(self._last_error)
                        self._messages.append(ChatMessage("assistant", f"Error: {self._last_error}", task_id=t.task_id, source="error"))

        self._active_job = asyncio.get_running_loop().create_task(_runner())
        return {"accepted": True}

    def latest_full_view(self) -> dict[str, Any]:
        """Return the latest structured assistant reply (with optional research cards/image) for /view."""
        if self._last_full_view is not None:
            return dict(self._last_full_view)
        last_assistant = next((m for m in reversed(self._messages) if m.role == "assistant"), None)
        last_user = next((m for m in reversed(self._messages) if m.role == "user"), None)
        if last_assistant is None:
            return {
                "prompt": "",
                "reply": "No replies yet. Press Ctrl+Alt+Space and ask ATLAS anything — news, trip plans, or research.",
                "source": "idle",
                "ts": time.time(),
                "task_id": None,
                "research": None,
                "image_url": "",
            }
        return {
            "prompt": scrub_typed(redact(last_user.text)) if last_user else "",
            "reply": scrub_typed(redact(last_assistant.text)),
            "source": last_assistant.source,
            "ts": last_assistant.ts,
            "task_id": last_assistant.task_id,
            "research": None,
            "image_url": "",
        }

    def _finish_reply(self, task: TaskExecution, reply: str, source: str) -> None:
        self._messages.append(ChatMessage("assistant", reply, task_id=task.task_id, source=source))
        # Preserve the latest substantive reply (skip overwriting it with "Opened full view.").
        if task.description and not _OPEN_FULL_REPLY_RE.match(task.description):
            research = self.agent.last_research if source.startswith("agent") else None
            image_url = str((research or {}).get("image_url") or "")
            self._last_full_view = {
                "prompt": scrub_typed(redact(task.description)),
                "reply": scrub_typed(redact(reply)),
                "source": source,
                "ts": time.time(),
                "task_id": task.task_id,
                "research": research,
                "image_url": image_url,
            }
        try:
            self.memory.add_short_term("assistant", reply)
        except MemoryError:
            pass
        if self.tts_enabled and reply and not self.live_voice_active and not self._closing:
            # Cancel any previous in-flight speech before starting the new reply
            # so two voices never talk over each other.
            self.stop_speaking()
            try:
                loop = asyncio.get_running_loop()
                self._speak_task = loop.create_task(self._safe_speak(reply))
            except RuntimeError:
                pass

    async def _safe_speak(self, text: str) -> None:
        my_task = asyncio.current_task()
        try:
            await self.speak(text)
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            self._last_error = f"TTS error: {exc}"
        finally:
            if self._speak_task is my_task:
                self._speak_task = None

    async def _execute_resolved_intent(self, resolved: Any, ctx: Any, task: TaskExecution) -> tuple[str, str] | None:
        intent = resolved.intent
        if resolved.confidence == "ambiguous":
            msg = f"Multiple matching targets are open ({resolved.target_label}). Which one did you mean?"
            task.complete(msg)
            return msg, "context"
        if resolved.confidence == "unsupported":
            msg = f"Cannot do that right now: {resolved.reason}."
            task.complete(msg)
            return msg, "context"

        if intent in ("media_resume", "media_pause"):
            desired = "playing" if intent == "media_resume" else "paused"
            verb = "Resumed" if intent == "media_resume" else "Paused"
            # Prefer exact Chrome CDP DOM control when available (verifies real paused state!).
            from . import cdp

            task.transition(TaskState.EXECUTING, f"{verb.lower()} {resolved.target_label}")
            task.add_action(intent, f"{verb} {resolved.target_label}")
            task.start_action(intent)
            used_cdp = False
            try:
                tabs = await asyncio.to_thread(cdp.list_tabs)
                media_tabs = cdp.find_media_tabs(tabs)
                if media_tabs:
                    cdp_res = await cdp.set_media_playing(media_tabs[0].ws_url, playing=(intent == "media_resume"))
                    if cdp_res.get("ok"):
                        used_cdp = True
                        verified_state = "playing" if not cdp_res.get("paused") else "paused"
                        self.context.record_target("media", cdp_res.get("title") or resolved.target_label, app_name="chrome", state=verified_state)
            except Exception:
                used_cdp = False
            if not used_cdp:
                if resolved.target_hwnd and resolved.target_hwnd != ctx.foreground_hwnd and len(ctx.media_windows) == 1:
                    try:
                        await asyncio.to_thread(windows_ops.switch_window, hwnd=resolved.target_hwnd)
                    except Exception:
                        pass
                await asyncio.to_thread(windows_ops.media_control, "play_pause")
                self.context.record_target(
                    "media",
                    resolved.target_label,
                    app_name=ctx.active_app,
                    hwnd=resolved.target_hwnd or ctx.foreground_hwnd,
                    state=desired,
                )
            task.mark_completed(intent)
            via = " (verified via browser DOM)" if used_cdp else ""
            label = f"{verb} {resolved.target_label}{via}." if resolved.target_label else f"{verb} playback{via}."
            task.complete(label)
            return label, "context"

        if intent.startswith("media_"):
            from . import cdp

            params = dict(resolved.params or {})
            action = str(params.get("action") or intent.removeprefix("media_"))
            secs = int(params.get("seconds") or 0)
            exe_name = str(params.get("exe_name") or "")
            site = str(params.get("site") or "")
            profile = detect_player_profile(exe_name=exe_name, title=resolved.target_label, site=site)

            # For browser players, prefer exact verified Chrome CDP DOM seek when available!
            if action in ("seek_absolute", "seek_relative") and profile.name in ("youtube", "generic"):
                try:
                    tabs = await asyncio.to_thread(cdp.list_tabs)
                except Exception:
                    tabs = []
                media_tabs = cdp.find_media_tabs(tabs)
                if media_tabs:
                    cdp_res = await cdp.seek_media(
                        media_tabs[0].ws_url,
                        absolute_s=secs if action == "seek_absolute" else None,
                        delta_s=secs if action == "seek_relative" else None,
                    )
                    if cdp_res.get("ok"):
                        after_s = int(round(float(cdp_res.get("after", 0))))
                        dur_s = int(round(float(cdp_res.get("duration", 0))))
                        ts_txt = f"{format_hhmmss(after_s)} / {format_hhmmss(dur_s)}" if dur_s > 0 else format_hhmmss(after_s)
                        msg = f"Seeked to {ts_txt} in {media_tabs[0].title[:50]} (verified via browser DOM)."
                        task.transition(TaskState.EXECUTING, msg)
                        task.add_action(intent, msg)
                        task.start_action(intent)
                        self.context.record_target("media", media_tabs[0].title, app_name="chrome", state="playing")
                        task.mark_completed(intent)
                        task.complete(msg)
                        return msg, "context"

            # OS-level volume/mute fallbacks don't even require Desktop Control ON.
            if action in ("mute", "volume_up", "volume_down") and profile.name == "generic":
                os_act = {"mute": "mute", "volume_up": "volume_up", "volume_down": "volume_down"}[action]
                task.transition(TaskState.EXECUTING, f"{action} via OS media key")
                task.add_action(intent, f"{action} via OS media key")
                task.start_action(intent)
                await asyncio.to_thread(windows_ops.media_control, os_act)
                task.mark_completed(intent)
                msg = f"Sent {action.replace('_', ' ')}."
                task.complete(msg)
                return msg, "context"

            if not self.allow_desktop_control:
                msg = f"Enable Desktop Control on the pill to control {profile.name.upper()} timeline/playback."
                self._notify_control_required(f"Enable Desktop Control for {profile.name.upper()} {action.replace('_', ' ')}")
                task.complete(msg)
                return msg, "context"

            task.transition(TaskState.EXECUTING, f"{action} on {resolved.target_label} ({profile.name})")
            task.add_action(intent, f"{action} on {resolved.target_label}")
            task.start_action(intent)

            # Focus the target player window cleanly if it isn't foreground right now.
            if resolved.target_hwnd and resolved.target_hwnd != ctx.foreground_hwnd:
                try:
                    await asyncio.to_thread(windows_ops.switch_window, hwnd=resolved.target_hwnd)
                    await asyncio.sleep(0.18)
                except Exception:
                    pass

            if action == "seek_absolute":
                if not profile.goto_combo:
                    msg = (
                        f"{profile.name.upper()} doesn't expose a direct Go-To-Time shortcut without Chrome CDP. "
                        "Try a relative skip like 'skip 2 min forward' or 'rewind 30 seconds'."
                    )
                    task.mark_failed(intent, "no goto_combo")
                    task.complete(msg)
                    return msg, "context"
                ts = format_hhmmss(secs)
                await asyncio.to_thread(computer_use.press_combo, profile.goto_combo)
                await asyncio.sleep(0.24)
                await asyncio.to_thread(computer_use.type_text, ts, press_enter=True)
                msg = f"Jumped {profile.name.upper()} to {ts} ({profile.goto_combo} -> {ts})."
            elif action == "seek_relative":
                combos, achieved = plan_relative_seek_steps(profile, secs)
                if not combos:
                    msg = f"No jump needed for {secs}s in {profile.name.upper()}."
                else:
                    for combo in combos:
                        await asyncio.to_thread(computer_use.press_combo, combo)
                        await asyncio.sleep(0.06)
                    direction = "forward" if secs > 0 else "back"
                    msg = (
                        f"Skipped {direction} {format_human_duration(achieved)} in {profile.name.upper()} "
                        f"({len(combos)} shortcut step{'s' if len(combos) != 1 else ''})."
                    )
                    if abs(achieved - secs) >= 5:
                        msg += f" (Requested {format_human_duration(secs)}; capped to safe key steps.)"
            else:
                combo = (profile.combos or {}).get(action, "")
                if not combo:
                    msg = f"'{action.replace('_', ' ')}' isn't mapped for {profile.name.upper()}."
                    task.mark_failed(intent, "unmapped action")
                    task.complete(msg)
                    return msg, "context"
                await asyncio.to_thread(computer_use.press_combo, combo)
                msg = f"Sent {action.replace('_', ' ')} ({combo}) to {profile.name.upper()}."

            self.context.record_target(
                "media",
                resolved.target_label,
                app_name=profile.name,
                hwnd=resolved.target_hwnd or ctx.foreground_hwnd,
                state="active",
            )
            task.mark_completed(intent)
            task.complete(msg)
            return msg, "context"

        if intent == "window_close_current":
            summary = f"Close window: {resolved.target_label}"
            task.transition(TaskState.WAITING_FOR_APPROVAL, summary)
            task.add_action("win_close", summary)
            approved = await self._wait_for_approval(task, "close_app", summary, {"hwnd": resolved.target_hwnd})
            if not approved:
                task.transition(TaskState.EXECUTING, "user denied close")
                task.mark_failed("win_close", "denied by user")
                task.complete("Cancelled closing window.")
                return "Cancelled.", "context"
            task.transition(TaskState.EXECUTING, summary)
            task.start_action("win_close")
            await asyncio.to_thread(windows_ops.close_window, hwnd=resolved.target_hwnd)
            self.context.invalidate()
            task.mark_completed("win_close")
            task.complete(f"Closed {resolved.target_label}")
            return f"Closed {resolved.target_label}.", "context"

        if intent in ("browser_back", "browser_forward", "browser_refresh", "browser_close_tab", "browser_scroll"):
            from . import cdp

            # Prefer verified loopback Chrome CDP for back/forward/refresh (works even if Control is OFF!).
            if intent in ("browser_back", "browser_forward", "browser_refresh"):
                try:
                    tabs = await asyncio.to_thread(cdp.list_tabs)
                except Exception:
                    tabs = []
                if tabs:
                    t0 = tabs[0]
                    try:
                        if intent == "browser_back":
                            cdp_res = await cdp.go_history(t0.ws_url, delta=-1)
                            msg = "Went back in browser (verified via browser DOM)."
                        elif intent == "browser_forward":
                            cdp_res = await cdp.go_history(t0.ws_url, delta=1)
                            msg = "Went forward in browser (verified via browser DOM)."
                        else:
                            cdp_res = await cdp.reload_tab(t0.ws_url)
                            msg = "Refreshed the page (verified via browser DOM)."
                        if cdp_res.get("ok"):
                            task.transition(TaskState.EXECUTING, f"{intent} via CDP on {t0.title}")
                            task.add_action(intent, msg)
                            task.start_action(intent)
                            self.context.invalidate()
                            task.mark_completed(intent)
                            task.complete(msg)
                            return msg, "context"
                    except Exception:
                        pass
            if resolved.requires_control and not self.allow_desktop_control:
                msg = "Enable Desktop Control on the pill to control this browser tab."
                self._notify_control_required(f"Enable Desktop Control for {intent.replace('_', ' ')}")
                task.complete(msg)
                return msg, "context"
            action_added = False
            if resolved.requires_approval:
                summary = f"Close browser tab: {resolved.target_label}"
                task.transition(TaskState.WAITING_FOR_APPROVAL, summary)
                task.add_action(intent, summary)
                action_added = True
                approved = await self._wait_for_approval(task, intent, summary, dict(resolved.params or {}))
                if not approved:
                    task.transition(TaskState.EXECUTING, "user denied")
                    task.mark_failed(intent, "denied by user")
                    task.complete("Cancelled closing tab.")
                    return "Cancelled closing tab.", "context"
            if task.state != TaskState.EXECUTING:
                task.transition(TaskState.EXECUTING, f"{intent} on {resolved.target_label}")
            if not action_added:
                task.add_action(intent, f"{intent.replace('_', ' ')}: {resolved.target_label}")
            task.start_action(intent)
            before_fp = await asyncio.to_thread(computer_use.screen_fingerprint)
            params = resolved.params or {}
            if intent == "browser_scroll":
                await asyncio.to_thread(
                    computer_use.scroll_screen,
                    str(params.get("direction", "down")),
                    int(params.get("amount", 6)),
                )
            else:
                await asyncio.to_thread(computer_use.press_combo, str(params.get("combo", "")))
            changed = await asyncio.to_thread(computer_use.verify_screen_changed, before_fp, wait_s=0.2)
            self.context.invalidate()
            task.mark_completed(intent)
            friendly = {
                "browser_back": "Went back in browser.",
                "browser_forward": "Went forward in browser.",
                "browser_refresh": "Refreshed the page.",
                "browser_close_tab": f"Closed tab: {resolved.target_label}.",
                "browser_scroll": f"Scrolled {params.get('direction', 'down')}.",
            }[intent]
            if changed is False:
                friendly += " (Note: screen looked unchanged.)"
            task.complete(friendly)
            return friendly, "context"

        return None

    async def _try_local_command(self, text: str, task: TaskExecution) -> tuple[str, str] | None:
        if m := _OTHER_WINDOW_RE.match(text):
            q = (m.group(1) or "").strip()
            # Phonetic normalization for "anti-gravity" -> "antigravity"
            if re.sub(r"[^a-z0-9]+", "", q.casefold()) == "antigravity":
                q = "antigravity"
            try:
                win = await asyncio.to_thread(windows_ops.switch_other_window, q)
            except LookupError as exc:
                task.transition(TaskState.EXECUTING, "switching to another window")
                task.add_action("win_other", f"Switch to other window '{q}'")
                task.start_action("win_other")
                task.mark_failed("win_other", str(exc))
                task.fail(str(exc))
                return f"Could not switch: {exc}", "error"
            task.transition(TaskState.EXECUTING, f"switching to {win.title}")
            task.add_action("win_other", f"Switch to {win.title}")
            task.start_action("win_other")
            task.mark_completed("win_other")
            task.complete(f"Switched to {win.title}")
            return f"Switched to {win.title}.", "local"

        if _GREETING_RE.match(text):
            task.transition(TaskState.EXECUTING, "greeting")
            task.add_action("greet", "Reply to greeting")
            task.start_action("greet")
            task.mark_completed("greet")
            reply = "Hey! I'm ready — what would you like to do?"
            task.complete(reply)
            return reply, "local"

        if _TIME_DATE_RE.match(text):
            task.transition(TaskState.EXECUTING, "reading system clock")
            task.add_action("sys_time", "Read current date/time")
            task.start_action("sys_time")
            now_str = time.strftime("%I:%M %p, %A %d %B %Y").lstrip("0")
            task.mark_completed("sys_time")
            reply = f"It's {now_str}."
            task.complete(reply)
            return reply, "local"

        if _BATTERY_RE.match(text):
            task.transition(TaskState.EXECUTING, "checking battery status")
            task.add_action("sys_battery", "Read battery level")
            task.start_action("sys_battery")
            reply = "Battery status is only available on Windows laptops."
            if sys.platform == "win32":
                import ctypes

                class _POWER_STATUS(ctypes.Structure):
                    _fields_ = [
                        ("ACLineStatus", ctypes.c_ubyte),
                        ("BatteryFlag", ctypes.c_ubyte),
                        ("BatteryLifePercent", ctypes.c_ubyte),
                        ("SystemStatusFlag", ctypes.c_ubyte),
                        ("BatteryLifeTime", ctypes.c_ulong),
                        ("BatteryFullLifeTime", ctypes.c_ulong),
                    ]

                st = _POWER_STATUS()
                if ctypes.WinDLL("kernel32", use_last_error=True).GetSystemPowerStatus(ctypes.byref(st)):
                    pct = int(st.BatteryLifePercent)
                    charging = int(st.ACLineStatus) == 1
                    if pct <= 100:
                        reply = f"Battery is at {pct}% ({'charging' if charging else 'on battery'})."
                    else:
                        reply = "Connected to AC power." if charging else "Running on battery."
            task.mark_completed("sys_battery")
            task.complete(reply)
            return reply, "local"

        if _ACTIVE_CONTEXT_RE.match(text):
            task.transition(TaskState.EXECUTING, "reading active context")
            task.add_action("ctx_read", "Check active app/window/tab")
            task.start_action("ctx_read")
            ctx = await asyncio.to_thread(self.context.snapshot)
            if ctx.browser is not None:
                reply = f"Active: {ctx.browser.browser} — tab '{ctx.browser.tab_title[:70]}'."
            elif ctx.foreground_title:
                reply = f"Active window: {ctx.foreground_title[:80]}."
            else:
                reply = "No active window detected."
            task.mark_completed("ctx_read")
            task.complete(reply)
            return reply, "local"

        if m := _WINDOW_STATE_RE.match(text):
            verb = m.group(1).casefold()
            if verb == "maximise":
                verb = "maximize"
            task.transition(TaskState.EXECUTING, f"{verb} window")
            task.add_action("win_state", f"{verb.title()} foreground window")
            task.start_action("win_state")
            ok = False
            if sys.platform == "win32":
                import ctypes

                user32 = ctypes.WinDLL("user32", use_last_error=True)
                fg = int(user32.GetForegroundWindow())
                if fg:
                    sw_cmd = {"minimize": 6, "maximize": 3, "restore": 9}[verb]
                    user32.ShowWindow(fg, sw_cmd)
                    ok = True
            if ok:
                task.mark_completed("win_state")
                reply = f"{verb.title()}d the window."
                task.complete(reply)
                return reply, "local"
            task.mark_failed("win_state", "no foreground window")
            task.fail("No foreground window to change.")
            return "Could not find an active window.", "error"

        if _OPEN_FULL_REPLY_RE.match(text):
            task.transition(TaskState.EXECUTING, "opening full view in Chrome")
            task.add_action("open_reply", "Open full view in Chrome")
            task.start_action("open_reply")
            await asyncio.to_thread(windows_ops.open_url, f"http://127.0.0.1:{self.server_port}/view", browser="chrome")
            task.mark_completed("open_reply")
            task.complete("Opened full view in Chrome.")
            return "Opened full view in Chrome.", "local"

        if _ATLAS_SELF_CHECK_RE.match(text):
            task.transition(TaskState.EXECUTING, "opening ATLAS dashboard and checking status")
            task.add_action("self_check", "Open ATLAS dashboard & check health")
            task.start_action("self_check")
            await asyncio.to_thread(windows_ops.open_url, f"http://127.0.0.1:{self.server_port}/", browser="chrome")
            st = self.status()
            err = st["last_error"] or "none"
            summary = (
                f"Everything looks healthy — backend: {st['windows_backend']['kind']}, "
                f"control: {'ON' if st['allow_desktop_control'] else 'OFF'}, "
                f"STT: {self.last_stt_used}, last error: {err}."
            )
            task.mark_completed("self_check")
            task.complete(summary)
            return summary, "local"

        if _CLOSE_ATLAS_RE.match(text):
            task.transition(TaskState.WAITING_FOR_APPROVAL, "confirm closing ATLAS")
            task.add_action("exit_atlas", "Close ATLAS completely")
            approved = await self._wait_for_approval(task, "exit_atlas", "Close ATLAS completely", {})
            if not approved:
                task.transition(TaskState.EXECUTING, "user denied exit")
                task.mark_failed("exit_atlas", "denied by user")
                task.complete("Kept ATLAS running.")
                return "Cancelled — ATLAS is still running.", "local"
            task.transition(TaskState.EXECUTING, "closing ATLAS")
            task.start_action("exit_atlas")
            task.mark_completed("exit_atlas")
            task.complete("Closing ATLAS")
            self._closing = True
            self.stop_speaking()
            if self._shutdown_cb is not None:
                self._shutdown_cb()
            return "Goodbye — closing ATLAS.", "local"

        if _VOICE_SLEEP_RE.match(text):
            self.voice_paused = True
            self.stop_speaking()
            self._emit_overlay("paused", "Paused — say 'ATLAS' or 'Start' (Ctrl+Alt+Space to exit mic)")
            task.transition(TaskState.EXECUTING, "pausing voice listener")
            task.add_action("voice_pause", "Pause listening")
            task.start_action("voice_pause")
            task.mark_completed("voice_pause")
            task.complete("Paused listening")
            return "Paused — say 'ATLAS' or 'Start' to wake me.", "local"

        if _VOICE_WAKE_RE.match(text):
            self.voice_paused = False
            self._emit_overlay("listening", "Listening… speak naturally (Ctrl+Alt+Space to stop)", force=True)
            task.transition(TaskState.EXECUTING, "resuming voice listener")
            task.add_action("voice_wake", "Resume listening")
            task.start_action("voice_wake")
            task.mark_completed("voice_wake")
            task.complete("Listening resumed")
            return "I'm listening — how can I help?", "local"

        if _TTS_STOP_SPEAK_RE.match(text):
            task.transition(TaskState.EXECUTING, "muting ATLAS speech")
            task.add_action("tts_off", "Stop speaking & mute TTS")
            task.start_action("tts_off")
            await self.apply_voice_settings({"tts_enabled": False})
            task.mark_completed("tts_off")
            task.complete("Speech muted")
            return "Okay, I stopped speaking. Say 'turn on your voice' anytime to hear me again.", "local"

        if _TTS_START_SPEAK_RE.match(text):
            task.transition(TaskState.EXECUTING, "enabling ATLAS speech")
            task.add_action("tts_on", "Enable TTS speech")
            task.start_action("tts_on")
            await self.apply_voice_settings({"tts_enabled": True})
            task.mark_completed("tts_on")
            voice_label = self.tts_voice or "the default voice"
            msg = f"Yes, I can speak now using {voice_label}. How can I help?"
            task.complete(msg)
            return msg, "local"

        if m := _TTS_CHANGE_VOICE_RE.match(text):
            hint = (m.group(1) or m.group(2) or "").strip()
            task.transition(TaskState.EXECUTING, f"changing ATLAS voice to '{hint}'")
            task.add_action("tts_voice", f"Set ATLAS voice to '{hint}'")
            task.start_action("tts_voice")
            res = await self.apply_voice_settings({"tts_voice": hint, "tts_enabled": True})
            if not res.get("ok"):
                err = str(res.get("error") or f"Could not match voice '{hint}'")
                task.mark_failed("tts_voice", err)
                task.fail(err)
                return err, "error"
            task.mark_completed("tts_voice")
            msg = f"Switched my voice to {res['tts_voice']}. Can you hear me clearly?"
            task.complete(msg)
            return msg, "local"

        if m := _TTS_SPEED_RE.match(text):
            low = text.casefold()
            if "normal" in low or "reset" in low:
                new_speed = 1.0
            elif any(w in low for w in ("faster", "quicker", "speed up")):
                new_speed = clamp_speed(self.tts_speed + 0.2)
            else:
                new_speed = clamp_speed(self.tts_speed - 0.2)
            task.transition(TaskState.EXECUTING, f"setting speech speed to {new_speed:.1f}x")
            task.add_action("tts_speed", f"Set speech speed to {new_speed:.1f}x")
            task.start_action("tts_speed")
            await self.apply_voice_settings({"tts_speed": new_speed, "tts_enabled": True})
            task.mark_completed("tts_speed")
            msg = f"Set my speaking speed to {new_speed:.1f}x."
            task.complete(msg)
            return msg, "local"

        if _TTS_INFO_RE.match(text):
            task.transition(TaskState.EXECUTING, "listing ATLAS voices")
            task.add_action("tts_info", "Inspect available voices")
            task.start_action("tts_info")
            profiles = await asyncio.to_thread(self._get_voice_profiles)
            names = ", ".join(f"{p['name']} ({p['gender']})" if p.get("gender") else p["name"] for p in profiles) or "none installed"
            cur = self.tts_voice or "system default"
            state = "ON" if self.tts_enabled else "OFF"
            msg = f"Speech is {state}, voice: {cur}, speed: {self.tts_speed:.1f}x. Available: {names}."
            task.mark_completed("tts_info")
            task.complete(msg)
            return msg, "local"

        if m := _EXISTING_OPEN_RE.match(text):
            q = m.group(1).strip()
            norm_q = re.sub(r"[^a-z0-9]+", "", q.casefold())
            try:
                wins = await asyncio.to_thread(windows_ops.list_windows)
                match = next((w for w in wins if norm_q and norm_q in re.sub(r"[^a-z0-9]+", "", w.title.casefold())), None)
            except Exception:
                match = None
            if match is not None:
                task.transition(TaskState.EXECUTING, f"focusing '{match.title}'")
                task.add_action("win_focus", f"Switch to '{match.title}'")
                task.start_action("win_focus")
                await asyncio.to_thread(windows_ops.switch_window, hwnd=match.hwnd)
                task.mark_completed("win_focus")
                task.complete(f"Focused '{match.title}'")
                return f"Focused {match.title}.", "local"

        if m := _CLOSE_WIN_RE.match(text):
            q = m.group(1).strip()
            low_q = q.casefold()
            # Skip generic "tab"/"this"/"song" phrases so browser/media tools handle them.
            if low_q not in ("tab", "this", "it", "song", "music", "video", "atlas") and len(q.split()) <= 3:
                norm_q = re.sub(r"[^a-z0-9]+", "", low_q)
                try:
                    wins = await asyncio.to_thread(windows_ops.list_windows)
                    matches = [w for w in wins if norm_q and norm_q in re.sub(r"[^a-z0-9]+", "", w.title.casefold())]
                except Exception:
                    matches = []
                if matches:
                    target = matches[0]
                    if len(matches) > 1 and sys.platform == "win32":
                        import ctypes

                        fg = int(ctypes.WinDLL("user32", use_last_error=True).GetForegroundWindow())
                        target = next((w for w in matches if w.hwnd == fg), matches[0])
                    summary = f"Close window: {target.title}"
                    task.transition(TaskState.WAITING_FOR_APPROVAL, summary)
                    task.add_action("win_close", summary)
                    approved = await self._wait_for_approval(task, "close_app", summary, {"title": target.title})
                    if not approved:
                        task.transition(TaskState.EXECUTING, "user denied close")
                        task.mark_failed("win_close", "denied by user")
                        task.complete("Cancelled closing window.")
                        return "Cancelled.", "local"
                    task.transition(TaskState.EXECUTING, summary)
                    task.start_action("win_close")
                    await asyncio.to_thread(windows_ops.close_window, hwnd=target.hwnd)
                    task.mark_completed("win_close")
                    task.complete(f"Closed {target.title}")
                    return f"Closed {target.title}.", "local"

        if m := _REMEMBER_RE.match(text):
            key, val = m.group(1).strip(), m.group(2).strip()
            task.transition(TaskState.EXECUTING, "saving user preference")
            task.add_action("mem_save", f"Save preference '{key}'")
            task.start_action("mem_save")
            try:
                entry = self.memory.upsert("preference", key, val)
            except MemoryError as exc:
                task.mark_failed("mem_save", str(exc))
                task.fail(str(exc))
                return f"Could not save memory: {exc}", "error"
            task.mark_completed("mem_save")
            task.complete(f"Saved preference '{entry.key}'")
            return f"Remembered {entry.key}: {entry.value}", "local"

        if _MEDIA_PAUSE_RE.match(text):
            task.transition(TaskState.EXECUTING, "toggling media playback")
            task.add_action("media_ctrl", "Pause/resume media")
            task.start_action("media_ctrl")
            await asyncio.to_thread(windows_ops.media_control, "play_pause")
            task.mark_completed("media_ctrl")
            task.complete("Toggled media playback")
            return "Paused/resumed playback.", "local"

        if m := _MEDIA_NAV_RE.match(text):
            low = text.strip().lower().rstrip(".!?")
            steps = 1
            if "next" in low or low.startswith("skip"):
                act, label = "next", "Skipped to next track."
            elif "prev" in low:
                act, label = "prev", "Went to previous track."
            elif "mute" in low:
                act, label = "mute", "Toggled mute."
            elif "up" in low or low == "louder":
                act, label, steps = "volume_up", "Turned volume up.", 4
            else:
                act, label, steps = "volume_down", "Turned volume down.", 4
            task.transition(TaskState.EXECUTING, f"media {act}")
            task.add_action("media_ctrl", f"Media {act}")
            task.start_action("media_ctrl")
            await asyncio.to_thread(windows_ops.media_control, act, steps=steps)
            task.mark_completed("media_ctrl")
            task.complete(label)
            return label, "local"

        # Context-aware intent & reference resolution BEFORE literal regexes like _PLAY_YOUTUBE_RE.
        # Fixes "Play the current video." searching YouTube for "the current video"!
        ctx = await asyncio.to_thread(self.context.snapshot)
        resolved = resolve_intent(text, ctx)
        if resolved is not None:
            self.last_intent_log = resolved.to_log_dict()
            handled_intent = await self._execute_resolved_intent(resolved, ctx, task)
            if handled_intent is not None:
                return handled_intent

        if m := _SEARCH_CURRENT_TAB_RE.match(text):
            raw_q = (m.group(1) or m.group(2) or "").strip()
            if ctx.is_browser_active and raw_q:
                import urllib.parse
                from . import cdp

                clean_q = windows_ops.clean_youtube_query(raw_q)
                if ctx.browser and ctx.browser.site == "youtube":
                    url = f"https://www.youtube.com/results?search_query={urllib.parse.quote_plus(clean_q)}"
                    label = f"Searched YouTube in current tab for '{clean_q}'."
                else:
                    url = f"https://www.google.com/search?q={urllib.parse.quote_plus(clean_q)}"
                    label = f"Searched in current tab for '{clean_q}'."
                # Try verified loopback Chrome CDP first (works in-place even with Control OFF).
                try:
                    tabs = await asyncio.to_thread(cdp.list_tabs)
                except Exception:
                    tabs = []
                if tabs:
                    try:
                        cdp_res = await cdp.navigate_tab(tabs[0].ws_url, url)
                        if cdp_res.get("ok"):
                            msg = f"{label} (verified via browser DOM)"
                            task.transition(TaskState.EXECUTING, f"CDP navigating current tab to {clean_q}")
                            task.add_action("cur_tab_search", msg)
                            task.start_action("cur_tab_search")
                            self.context.invalidate()
                            task.mark_completed("cur_tab_search")
                            task.complete(msg)
                            return msg, "context"
                    except Exception:
                        pass
                if self.allow_desktop_control:
                    task.transition(TaskState.EXECUTING, f"navigating current tab to {clean_q}")
                    task.add_action("cur_tab_search", label)
                    task.start_action("cur_tab_search")
                    nav = await asyncio.to_thread(computer_use.navigate_current_tab, url)
                    self.context.invalidate()
                    task.mark_completed("cur_tab_search")
                    if nav.get("screen_changed") is False:
                        label += " (Note: screen looked unchanged.)"
                    task.complete(label)
                    return label, "context"

        if m := _PLAY_YOUTUBE_RE.match(text):
            raw_q = m.group(1).strip()
            low_q = raw_q.casefold()
            # Safety guard: never search YouTube literally for "the current song" / "the next song" / "chrome tab".
            if not any(
                tok in low_q
                for tok in (
                    "current song",
                    "current video",
                    "this song",
                    "this video",
                    "same song",
                    "next song",
                    "previous song",
                    "prev song",
                    "chrome tab",
                    "browser tab",
                    "crone tap",
                )
            ):
                task.transition(TaskState.EXECUTING, f"playing '{raw_q}' on YouTube")
                task.add_action("yt_play", f"Play '{raw_q}' on YouTube")
                task.start_action("yt_play")
                cleaned_q, url = await asyncio.to_thread(windows_ops.play_youtube, raw_q, browser="chrome")
                self.context.record_target("media", cleaned_q, app_name="chrome", state="playing")
                task.mark_completed("yt_play")
                task.complete(f"Playing '{cleaned_q}' on YouTube")
                return f"Playing '{cleaned_q}' in Chrome.", "local"

        if m := _YOUTUBE_SEARCH_RE.match(text):
            q, browser = m.group(1).strip(), (m.group(2) or "chrome").strip()
            task.transition(TaskState.EXECUTING, f"searching YouTube for '{q}'")
            task.add_action("yt_search", f"Search YouTube '{q}'")
            task.start_action("yt_search")
            url = await asyncio.to_thread(windows_ops.search_youtube, q, browser=browser)
            task.mark_completed("yt_search")
            task.complete(f"Opened YouTube search for '{q}'")
            return f"Opened YouTube search for '{windows_ops.clean_youtube_query(q)}' in Chrome.", "local"

        if m := _SEARCH_RE.match(text):
            q, browser = m.group(1).strip(), (m.group(2) or "chrome").strip()
            task.transition(TaskState.EXECUTING, f"searching web for '{q}'")
            task.add_action("web_search", f"Search '{q}'")
            task.start_action("web_search")
            url = await asyncio.to_thread(windows_ops.search_web_browser, q, browser=browser)
            task.mark_completed("web_search")
            task.complete(f"Opened search for '{q}'")
            return f"Opened search for '{q}' ({url}).", "local"

        if m := _OPEN_APP_RE.match(text):
            query = m.group(1).strip()
            browser = (m.group(2) or "").strip()
            # 1. Known site or URL ("open youtube", "open youtube on chrome", "open github.com")
            if site_url := windows_ops.resolve_site_url(query):
                task.transition(TaskState.EXECUTING, f"opening {site_url}")
                task.add_action("url_open", f"Open {site_url}")
                task.start_action("url_open")
                opened = await asyncio.to_thread(windows_ops.open_url, site_url, browser=browser)
                label = f"{query} in {browser}" if browser else query
                task.mark_completed("url_open")
                task.complete(f"Opened {label}")
                return f"Opened {label} ({opened}).", "local"
            # 2. Only try installed Start Apps for short app-like phrases (1-4 words, no task connectors).
            words = query.casefold().split()
            if not browser and 1 <= len(words) <= 4 and not any(w in words for w in ("and", "then", "to", "my", "on", "in")):
                try:
                    app = await asyncio.to_thread(windows_ops.open_app, query)
                except LookupError:
                    # Not an installed app — stay in PLANNING and forward cleanly to the AI planner.
                    return None
                except ValueError as exc:
                    task.transition(TaskState.EXECUTING, f"launching '{query}'")
                    task.add_action("app_open", f"Open app '{query}'")
                    task.start_action("app_open")
                    task.mark_failed("app_open", str(exc))
                    task.fail(str(exc))
                    return f"Could not open app: {exc}", "error"
                task.transition(TaskState.EXECUTING, f"launching '{query}'")
                task.add_action("app_open", f"Open app '{query}'")
                task.start_action("app_open")
                task.mark_completed("app_open")
                task.complete(f"Opened {app.name}")
                return f"Opened {app.name}.", "local"
            # Compound or conversational request -> let the AI planner handle it.
            return None

        if m := _TAKE_SCREENSHOT_RE.match(text):
            open_after = bool(m.group(1))
            task.transition(TaskState.EXECUTING, "capturing screenshot")
            task.add_action("screenshot", "Save PNG screenshot")
            task.start_action("screenshot")
            res = await asyncio.to_thread(computer_use.save_screenshot, open_after=open_after)
            if not res.get("ok"):
                err = str(res.get("error") or "screenshot failed")
                task.mark_failed("screenshot", err)
                task.fail(err)
                return f"Could not take screenshot: {err}", "error"
            task.mark_completed("screenshot")
            msg = (
                f"Saved screenshot: {res['filename']} "
                f"({res['width']}×{res['height']}, {res['size_kb']} KB) in Pictures\\Screenshots."
            )
            task.complete(msg)
            return msg, f"local ({res['capture_ms']:.0f} ms)"

        if _LIST_WINDOWS_RE.match(text):
            task.transition(TaskState.EXECUTING, "listing open windows")
            task.add_action("win_list", "List visible windows")
            task.start_action("win_list")
            wins = await asyncio.to_thread(windows_ops.list_windows)
            task.mark_completed("win_list")
            summary = "\n".join(f"- {w.title}" for w in wins[:15]) or "No visible windows found."
            task.complete(f"Found {len(wins)} window(s)")
            return f"Open windows ({len(wins)}):\n{summary}", "local"

        if m := _SWITCH_RE.match(text):
            raw_q = m.group(1).strip()
            query = windows_ops.clean_window_query(raw_q)
            # Never hijack descriptive/in-app targets like "tab in which song is playing"
            # or "dark mode" — let the universal Vision+UIA layer handle them!
            if not _DESCRIPTIVE_SWITCH_RE.search(raw_q) and len(query.split()) <= 3:
                try:
                    win = await asyncio.to_thread(windows_ops.switch_window, query)
                except (ValueError, LookupError):
                    win = None
                if win is not None:
                    task.transition(TaskState.EXECUTING, f"switching to '{query}'")
                    task.add_action("win_switch", f"Focus window '{query}'")
                    task.start_action("win_switch")
                    task.mark_completed("win_switch")
                    task.complete(f"Switched to {win.title}")
                    return f"Switched to window: {win.title}", "local"

        if m := _LIST_DIR_RE.match(text):
            path_arg = m.group(1).strip().strip('"').strip("'")
            task.transition(TaskState.EXECUTING, f"listing '{path_arg}'")
            task.add_action("dir_list", f"List directory '{path_arg}'")
            task.start_action("dir_list")
            try:
                entries = await asyncio.to_thread(windows_ops.list_directory, path_arg)
            except OSError as exc:
                task.mark_failed("dir_list", str(exc))
                task.fail(str(exc))
                return f"Could not list directory: {exc}", "error"
            task.mark_completed("dir_list")
            body = "\n".join(f"- [{e['kind']}] {e['name']}" for e in entries[:25]) or "(empty)"
            task.complete(f"Listed {len(entries)} item(s)")
            return f"Contents of {path_arg} ({len(entries)}):\n{body}", "local"

        # Fast path 3: Direct 1-call Vision+UIA screen action (skips extra Groq text-LLM hop!).
        if _DIRECT_SCREEN_ACTION_RE.match(text):
            direct = await self._try_direct_screen_action(text, ctx, task)
            if direct is not None:
                return direct

        return None

    async def _try_direct_screen_action(self, text: str, ctx: Any, task: TaskExecution) -> tuple[str, str] | None:
        """Execute unmistakable single-control UI actions in 1 Vision+UIA call (0 text-LLM hops)."""
        if not self.allow_desktop_control:
            msg = "Enable Desktop Control on the pill to click controls inside apps."
            self._notify_control_required(f"Enable Desktop Control to: {text[:60]}")
            task.complete(msg)
            return msg, "context"
        self.hydrate_vault_keys()
        gem_key = self.agent._gemini_key()
        if not gem_key:
            return None  # Fall through cleanly to AgentCore if no Vision key.

        low = text.casefold()
        target_hwnd = ctx.foreground_hwnd
        # Focus named app window first if mentioned and not already focused.
        for phrase, needle in _KNOWN_TARGET_APPS:
            if phrase in low:
                match = next((w for w in ctx.windows if needle in w.title.casefold()), None)
                if match is not None:
                    target_hwnd = match.hwnd
                    if match.hwnd != ctx.foreground_hwnd:
                        await asyncio.to_thread(windows_ops.switch_window, hwnd=match.hwnd)
                        await asyncio.sleep(0.18)
                        self.context.invalidate()
                break

        # Run screenshot capture + bounded 1.0 s UIA lookup IN PARALLEL to cut ~200-1000 ms!
        pregrab, _ = await asyncio.gather(
            computer_use.pregrab_safe_screen(),
            self.agent._refresh_ui_snapshot(target_hwnd, timeout_s=1.0),
        )
        plan = await computer_use.act_on_screen_gemini(
            text,
            gem_key,
            elements_text=self.agent._last_ui_text,
            model=self.agent.vision_model,
            pregrabbed=pregrab,
        )
        if plan.get("blocked") == "password_manager":
            msg = str(plan.get("error") or "Blocked screenshot capture on sensitive window.")
            task.fail(msg)
            return msg, "error"
        if not plan.get("ok") or not plan.get("found"):
            # Do not silently fake success or stall; let caller report honestly.
            err = str(plan.get("reason") or plan.get("error") or "Could not find matching control on screen.")
            task.fail(err)
            return f"Could not perform action: {err}", "error"

        el_id = plan.get("element_id")
        if el_id is not None and el_id in self.agent._last_ui_elements:
            el = self.agent._last_ui_elements[el_id]
            grounded = {
                "ok": True,
                "found": True,
                "source": "vision+uia",
                "label": str(el.get("label") or plan["label"]),
                "x": el["x"],
                "y": el["y"],
                "confidence": plan.get("confidence", 0.95),
                "risky": bool(plan.get("risky")) or computer_use.is_risky_label(str(el.get("label", ""))),
            }
        else:
            grounded = {
                "ok": True,
                "found": True,
                "source": "vision",
                "label": plan["label"],
                "x": plan["x"],
                "y": plan["y"],
                "confidence": plan.get("confidence", 0.85),
                "risky": bool(plan.get("risky")),
            }

        task.transition(TaskState.EXECUTING, f"Clicking '{grounded['label']}'")
        task.add_action("direct_ui", f"Click '{grounded['label']}' ({grounded['source']})")
        task.start_action("direct_ui")
        btn = "right" if plan.get("action") == "right_click" else "left"
        dbl = plan.get("action") == "double_click"
        res = await self.agent._click_and_verify(task, "act_on_screen", grounded, button=btn, double=dbl, args={"goal": text})
        self.agent._last_ui_elements = {}
        self.agent._last_ui_text = ""
        if not res.get("ok"):
            err = str(res.get("error") or "action failed")
            task.mark_failed("direct_ui", err)
            task.fail(err)
            return f"Cancelled: {err}" if "denied" in err.lower() else f"Failed: {err}", "error"

        task.mark_completed("direct_ui")
        short_label = grounded["label"][:70]
        if res.get("screen_changed") is False:
            reply = f"Clicked '{short_label}', but nothing changed on screen."
        elif "tab" in text.casefold():
            reply = f"Switched to '{short_label}'."
        else:
            reply = f"Clicked '{short_label}'."
        task.complete(reply)
        return reply, f"direct-vision ({grounded['source']} · {plan.get('vision_ms', 0):.0f} ms)"

    async def _run_brain_dry_run(self, text: str, task: TaskExecution) -> str:
        """Run via native Rust `freefall-windows.exe` (WGC + UIA + password-manager
        blackout) when available, falling back to Python CLI dry-run otherwise."""
        if self.windows_client_bin is not None and self.windows_client_bin.is_file():
            return await self._run_native_windows_client(text, task)

        if self.mode != "dry-run":
            err = "background mode requires the compiled native freefall-windows.exe client"
            task.fail(err)
            return err

        task.transition(TaskState.EXECUTING, f"running dry-run with {self.provider}")
        task.add_action("brain_run", f"Dry-run via {self.provider}")
        task.start_action("brain_run")

        cmd = [
            sys.executable,
            "-m",
            "freefall.cli",
            "run",
            "--dry-run",
            "--provider",
            self.provider,
            "--decider",
            "local",
            "--max-turns",
            "1",
            "--text",
            text,
        ]
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=60.0)
        except asyncio.CancelledError:
            task.mark_failed("brain_run", "cancelled")
            task.cancel("Cancelled by user")
            raise
        except asyncio.TimeoutError:
            task.mark_failed("brain_run", "timed out after 60s")
            task.fail("brain dry-run timed out after 60s")
            return "Task timed out after 60 seconds."
        except Exception as exc:
            err = redact(str(exc))
            task.mark_failed("brain_run", err)
            task.fail(err)
            return f"Error running ATLAS brain: {err}"

        stdout = stdout_b.decode("utf-8", errors="replace")
        stderr = stderr_b.decode("utf-8", errors="replace")
        if proc.returncode != 0:
            err = redact((stderr.strip() or stdout.strip() or f"exit code {proc.returncode}")[-400:])
            task.mark_failed("brain_run", err)
            task.fail(err)
            return f"Dry-run failed: {err}"

        result_line = ""
        for line in stdout.splitlines():
            if "] result: " in line:
                result_line = line.split("] result: ", 1)[1].strip()
        if not result_line:
            lines = [ln.strip() for ln in stdout.splitlines() if ln.strip()]
            result_line = lines[-1] if lines else "Dry-run completed."
        task.transition(TaskState.VERIFYING, "summarizing dry-run output")
        task.mark_completed("brain_run")
        safe_result = scrub_typed(redact(result_line))
        task.complete(safe_result)
        return safe_result

    async def _run_native_windows_client(self, text: str, task: TaskExecution, *, fake: bool = False) -> str:
        """Execute a task through an owner-authenticated ephemeral brain + `freefall-windows.exe`."""
        assert self.windows_client_bin is not None
        label = f"native {self.mode} via {self.provider}"
        task.transition(TaskState.EXECUTING, label)
        task.add_action("native_win_run", f"Run freefall-windows ({self.mode})")
        task.start_action("native_win_run")

        port = _pick_free_port()
        brain_url = f"ws://127.0.0.1:{port}/v1/session"
        owner_token = secrets.token_hex(32)
        brain_env = dict(os.environ)
        brain_env["FREEFALL_OWNER_TOKEN"] = owner_token
        client_env = dict(os.environ)
        client_env["FREEFALL_OWNER_TOKEN"] = owner_token
        client_env["FREEFALL_OWNER_BRAIN"] = brain_url

        brain_cmd = [
            sys.executable,
            "-m",
            "freefall.cli",
            "serve",
            "--port",
            str(port),
            "--provider",
            self.provider,
            "--decider",
            "local",
        ]
        client_cmd = [
            str(self.windows_client_bin),
            "--brain",
            brain_url,
            "--mode",
            self.mode,
            "--seconds",
            "45",
            "--yes",
            "--text",
            text,
        ]
        if fake:
            client_cmd.append("--fake")
        if self.target_app:
            client_cmd.extend(["--private", self.target_app])

        brain_proc = None
        try:
            brain_proc = await asyncio.create_subprocess_exec(
                *brain_cmd,
                env=brain_env,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            # Wait up to 8s for loopback brain port to accept connections.
            for _ in range(40):
                if brain_proc.returncode is not None:
                    raise RuntimeError("ephemeral ATLAS brain exited before listening")
                try:
                    reader, writer = await asyncio.open_connection("127.0.0.1", port)
                    writer.close()
                    await writer.wait_closed()
                    break
                except OSError:
                    await asyncio.sleep(0.2)
            else:
                raise RuntimeError("ephemeral ATLAS brain timed out waiting to listen")

            client_proc = await asyncio.create_subprocess_exec(
                *client_cmd,
                env=client_env,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout_b, stderr_b = await asyncio.wait_for(client_proc.communicate(), timeout=60.0)
            stdout = stdout_b.decode("utf-8", errors="replace")
            stderr = stderr_b.decode("utf-8", errors="replace")
            ok, summary = summarize_native_output(stdout, stderr, client_proc.returncode or 0, mode=self.mode)
            if not ok:
                task.mark_failed("native_win_run", summary)
                task.fail(summary)
                return f"Native client failed: {summary}"
            task.transition(TaskState.VERIFYING, "verifying native client result")
            task.mark_completed("native_win_run")
            task.complete(summary)
            return summary
        except asyncio.CancelledError:
            task.mark_failed("native_win_run", "cancelled")
            task.cancel("Cancelled by user")
            raise
        except Exception as exc:
            err = redact(str(exc))
            task.mark_failed("native_win_run", err)
            task.fail(err)
            return f"Error running native Windows client: {err}"
        finally:
            if brain_proc is not None and brain_proc.returncode is None:
                brain_proc.terminate()
                try:
                    await asyncio.wait_for(brain_proc.wait(), timeout=3.0)
                except asyncio.TimeoutError:
                    brain_proc.kill()

    def close(self) -> None:
        self._closing = True
        self.stop_speaking()
        self.stop_handsfree()
        self.stop_live_voice()
        self.override_watcher.stop()
        self.context_watcher.stop()
        try:
            get_draw_overlay().stop()
        except Exception:
            pass
        self._recorder.cancel()
        if sys.platform == "win32":
            from . import uia_fast

            uia_fast.shutdown_uia_worker()
        if isinstance(self._tts, (WindowsSystemSpeechTTS, GeminiTTS)):
            self._tts.close()
        self.pairing.close()
        self.memory.close()
