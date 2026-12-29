"""Explicit, opt-in push/click-to-talk PCM16 microphone recorder.

Never records continuously in the background: audio is captured strictly
between start() and stop(), capped at `max_seconds`, and discarded cleanly
on cancel(). Uses the already-pinned `sounddevice` extra (`freefall[voice]`).
"""

from __future__ import annotations

import threading
import time
from typing import Any, Protocol


def list_input_devices() -> list[dict[str, Any]]:
    """List available microphone input devices without opening any stream."""
    try:
        import sounddevice as sd
    except ImportError:
        return []
    default_in = sd.default.device[0] if isinstance(sd.default.device, (list, tuple)) else sd.default.device
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for idx, dev in enumerate(sd.query_devices()):
        if dev.get("max_input_channels", 0) <= 0:
            continue
        raw_name = " ".join(str(dev.get("name") or "").split())
        if not raw_name or raw_name in ("Input ()",):
            continue
        key = raw_name.casefold()
        if key in seen:
            continue
        seen.add(key)
        is_bt_hfp = "hands-free" in key or "bthhfenum" in key
        out.append(
            {
                "index": idx,
                "name": raw_name,
                "sample_rate": int(dev.get("default_samplerate") or 16000),
                "is_default": idx == default_in,
                "bluetooth_hfp": is_bt_hfp,
            }
        )
    return out


class Recorder(Protocol):
    @property
    def active(self) -> bool: ...
    @property
    def rate(self) -> int: ...
    def set_device(self, device: int | None) -> None: ...
    def start(self) -> None: ...
    def stop(self) -> bytes: ...
    def cancel(self) -> None: ...


class SoundDeviceRecorder:
    """Thread-safe 16 kHz mono PCM16 recorder backed by sounddevice."""

    def __init__(self, *, rate: int = 16000, max_seconds: float = 30.0, device: int | None = None) -> None:
        self._rate = rate
        self._device = device
        self._max_bytes = int(rate * 2 * max(1.0, max_seconds))
        self._lock = threading.Lock()
        self._buf = bytearray()
        self._stream = None
        self._started_at: float | None = None

    @property
    def rate(self) -> int:
        return self._rate

    @property
    def device(self) -> int | None:
        return self._device

    def set_device(self, device: int | None) -> None:
        with self._lock:
            self._device = device

    @property
    def active(self) -> bool:
        with self._lock:
            return self._stream is not None

    def start(self) -> None:
        with self._lock:
            if self._stream is not None:
                return
            try:
                import sounddevice as sd
            except ImportError as exc:
                raise RuntimeError("microphone recording needs freefall[voice] (sounddevice)") from exc
            self._buf.clear()
            self._started_at = time.monotonic()

            def _cb(indata, frames, _time_info, _status) -> None:
                with self._lock:
                    remaining = self._max_bytes - len(self._buf)
                    if remaining > 0:
                        self._buf.extend(bytes(indata)[:remaining])

            stream = sd.RawInputStream(
                samplerate=self._rate,
                channels=1,
                dtype="int16",
                device=self._device,
                callback=_cb,
            )
            stream.start()
            self._stream = stream

    def stop(self) -> bytes:
        with self._lock:
            stream = self._stream
            self._stream = None
            data = bytes(self._buf)
            self._buf.clear()
            self._started_at = None
        if stream is not None:
            try:
                stream.stop()
            finally:
                stream.close()
        return data

    def cancel(self) -> None:
        self.stop()


class FakeRecorder:
    """In-memory recorder test double (no hardware access)."""

    def __init__(self, pcm: bytes = b"\x00\x01" * 1600, rate: int = 16000) -> None:
        self._pcm = pcm
        self._rate = rate
        self._device: int | None = None
        self._active = False
        self.cancelled = False

    @property
    def rate(self) -> int:
        return self._rate

    def set_device(self, device: int | None) -> None:
        self._device = device

    @property
    def active(self) -> bool:
        return self._active

    def start(self) -> None:
        self._active = True
        self.cancelled = False

    def stop(self) -> bytes:
        if not self._active:
            return b""
        self._active = False
        return self._pcm

    def cancel(self) -> None:
        self._active = False
        self.cancelled = True
