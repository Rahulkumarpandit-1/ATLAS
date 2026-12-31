"""Native Rust Windows.Graphics.Capture (WGC) frame bridge with `mss` fallback.

Reuses the compiled `clients/windows` (`freefall-windows.exe`) binary when a
loopback session delivers live WGC JPEG frames (`kind=1`, `screen_frame`), while
seamlessly falling back to `computer_use.grab_safe_screen()` (with visible
background password-manager blackout) whenever the native stream is idle/stale.

Reports honest live telemetry (`source`, `native_available`, `frames_received`,
`stale_fallbacks`, `last_frame_age_ms`) — never fabricates WGC usage.
"""

from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path
from typing import Any

from ..capture.gate import ChangeGate, encode_jpeg
from . import computer_use

DEFAULT_MAX_AGE_S = 2.0
DEFAULT_MAX_EDGE = 1280


class NativeCaptureBridge:
    """Serves the freshest blackout-safe JPEG frame (native WGC first, `mss` fallback)."""

    def __init__(self, binary_path: Path | None = None, *, max_age_s: float = DEFAULT_MAX_AGE_S) -> None:
        self._binary_path = binary_path
        self._max_age_s = max(0.3, float(max_age_s))
        self._lock = threading.Lock()
        self._last_jpeg: bytes | None = None
        self._last_ts: float = 0.0
        self._gate = ChangeGate(threshold=2.0, heartbeat_s=4.0)
        self.frames_received: int = 0
        self.frames_served_native: int = 0
        self.stale_fallbacks: int = 0
        self.last_source: str = "none"

    @property
    def native_available(self) -> bool:
        return self._binary_path is not None and self._binary_path.is_file()

    def feed_native_frame(self, jpeg_bytes: bytes, *, ts: float | None = None) -> None:
        """Accept a JPEG frame pushed by `freefall-windows.exe` over loopback WS."""
        if not jpeg_bytes or not jpeg_bytes.startswith(b"\xff\xd8"):
            return
        with self._lock:
            self._last_jpeg = bytes(jpeg_bytes)
            self._last_ts = time.monotonic() if ts is None else float(ts)
            self.frames_received += 1

    def get_fresh_native_frame(self, *, now: float | None = None) -> bytes | None:
        t = time.monotonic() if now is None else float(now)
        with self._lock:
            if self._last_jpeg is not None and (t - self._last_ts) <= self._max_age_s:
                self.frames_served_native += 1
                self.last_source = "native-wgc"
                return self._last_jpeg
        return None

    async def grab_frame_safe(self, *, max_edge: int = DEFAULT_MAX_EDGE) -> bytes | None:
        """Return latest native WGC frame if fresh, else blackout-safe change-gated `mss` JPEG."""
        # Fail closed BEFORE returning any frame if a password manager is foreground.
        if await asyncio.to_thread(computer_use.sensitive_window_active):
            return None
        native = self.get_fresh_native_frame()
        if native is not None:
            return native
        self.stale_fallbacks += 1
        from ..capture.displays_win import list_displays

        displays = await asyncio.to_thread(list_displays)
        if not displays:
            return None
        img, _masked = await asyncio.to_thread(computer_use.grab_safe_screen, displays[0], max_edge)
        keep, _changed, _score = self._gate.check(img, time.monotonic())
        if not keep:
            return None
        self.last_source = "python-mss"
        return await asyncio.to_thread(encode_jpeg, img, 65)

    def status(self) -> dict[str, Any]:
        with self._lock:
            age_ms = round((time.monotonic() - self._last_ts) * 1000.0, 1) if self._last_ts else None
            has_fresh = self._last_jpeg is not None and age_ms is not None and (age_ms / 1000.0) <= self._max_age_s
        return {
            "native_available": self.native_available,
            "binary_path": str(self._binary_path) if self._binary_path else "",
            "native_stream_active": has_fresh,
            "last_source": self.last_source,
            "frames_received": self.frames_received,
            "frames_served_native": self.frames_served_native,
            "stale_fallbacks": self.stale_fallbacks,
            "last_frame_age_ms": age_ms,
        }
