"""Instant hardware override watcher: physical mouse move & double-Esc stop.

Matches Skydive's safety ergonomics with zero new dependencies:
- Double-tapping `Escape` within 550 ms immediately triggers `on_override("double_esc")`.
- Moving the physical mouse >= 90 px while automated control is marked active
  immediately triggers `on_override("mouse_move")`.
- Ignores ATLAS's own programmatic cursor moves via `note_programmatic_move()`.
"""

from __future__ import annotations

import ctypes
import math
import sys
import threading
import time
from collections.abc import Callable

VK_ESCAPE = 0x1B


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class OverrideWatcher:
    """Monitors double-Esc and physical mouse grab during automated actions."""

    def __init__(
        self,
        *,
        on_override: Callable[[str], None],
        is_acting: Callable[[], bool],
        poll_s: float = 0.05,
        mouse_threshold_px: float = 90.0,
        double_esc_window_s: float = 0.55,
    ) -> None:
        self._on_override = on_override
        self._is_acting = is_acting
        self._poll_s = max(0.02, float(poll_s))
        self._mouse_threshold_px = float(mouse_threshold_px)
        self._double_esc_window_s = float(double_esc_window_s)
        self._running = False
        self._thread: threading.Thread | None = None
        self._ignore_mouse_until = 0.0
        self._last_pos: tuple[int, int] | None = None
        self._esc_down = False
        self._user32 = ctypes.WinDLL("user32", use_last_error=True) if sys.platform == "win32" else None
        self._last_esc_ts = 0.0

    def start(self) -> None:
        if sys.platform != "win32" or self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, name="atlas-override-watch", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._running = False

    def note_programmatic_move(self, *, grace_s: float = 0.45) -> None:
        """Temporarily suppress mouse-move detection during ATLAS's own click/drag."""
        self._ignore_mouse_until = time.monotonic() + max(0.1, float(grace_s))
        self._last_pos = self._cursor_pos()

    def _cursor_pos(self) -> tuple[int, int] | None:
        if self._user32 is None:
            return None
        try:
            pt = _POINT()
            if self._user32.GetCursorPos(ctypes.byref(pt)):
                return int(pt.x), int(pt.y)
        except Exception:
            pass
        return None

    def _check_double_esc(self, esc_now: bool, now: float) -> bool:
        rising = esc_now and not self._esc_down
        self._esc_down = esc_now
        if rising:
            if (now - self._last_esc_ts) <= self._double_esc_window_s:
                self._last_esc_ts = 0.0
                return True
            self._last_esc_ts = now
        return False

    def _check_mouse_moved(self, pos: tuple[int, int] | None, now: float, acting: bool) -> bool:
        if not acting or pos is None or now < self._ignore_mouse_until:
            self._last_pos = pos
            return False
        if self._last_pos is None:
            self._last_pos = pos
            return False
        dist = math.hypot(pos[0] - self._last_pos[0], pos[1] - self._last_pos[1])
        self._last_pos = pos
        return dist >= self._mouse_threshold_px

    def _fire(self, reason: str) -> None:
        try:
            self._on_override(reason)
        except Exception:
            pass

    def _loop(self) -> None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        while self._running:
            now = time.monotonic()
            acting = bool(self._is_acting())
            esc_now = bool(user32.GetAsyncKeyState(VK_ESCAPE) & 0x8000)
            if self._check_double_esc(esc_now, now):
                self._fire("double_esc")
            pos = self._cursor_pos() if acting else None
            if self._check_mouse_moved(pos, now, acting):
                self._fire("mouse_move")
            time.sleep(self._poll_s)
