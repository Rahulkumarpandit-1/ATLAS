"""Event-driven background foreground-window & UIA pre-warm cache.

Eliminates cold UIA scan latency when you speak a command:
- Watches `GetForegroundWindow()` every 180 ms (virtually 0% CPU when idle).
- ONLY refreshes `ContextEngine` and warm UIA element snapshot when the active
  window handle (`hwnd`) actually changes.
- Strictly skips password managers and OS security prompts (never caches
  sensitive controls or text).
"""

from __future__ import annotations

import ctypes
import sys
import threading
import time
from dataclasses import dataclass
from typing import Any

from . import computer_use, uia_fast


@dataclass(frozen=True)
class WarmSnapshot:
    hwnd: int
    title: str
    elements: dict[int, dict[str, Any]]
    elements_text: str
    ts: float

    def is_fresh(self, hwnd: int, *, max_age_s: float = 8.0, now: float | None = None) -> bool:
        t = time.monotonic() if now is None else now
        return self.hwnd == hwnd and (t - self.ts) <= max_age_s and bool(self.elements_text)


class ContextWatcher:
    """Keeps the active non-sensitive window's UIA snapshot warm in background."""

    def __init__(self, context_engine: Any, *, poll_interval_s: float = 0.18) -> None:
        self._context = context_engine
        self._poll_s = max(0.1, float(poll_interval_s))
        self._running = False
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._last_hwnd = 0
        self._warm: WarmSnapshot | None = None
        self.refreshes: int = 0

    def start(self) -> None:
        if sys.platform != "win32" or self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, name="atlas-ctx-watcher", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._running = False

    def get_warm(self, hwnd: int, *, max_age_s: float = 8.0) -> WarmSnapshot | None:
        with self._lock:
            if self._warm is not None and self._warm.is_fresh(hwnd, max_age_s=max_age_s):
                return self._warm
        return None

    def invalidate(self) -> None:
        with self._lock:
            self._warm = None
            self._last_hwnd = 0

    def _foreground_hwnd(self) -> int:
        try:
            return int(ctypes.WinDLL("user32", use_last_error=True).GetForegroundWindow())
        except Exception:
            return 0

    def _refresh_hwnd(self, hwnd: int) -> None:
        if not hwnd:
            return
        try:
            ctx = self._context.snapshot(force=True)
            title = str(getattr(ctx, "foreground_title", "") or "")
            if not title or computer_use.is_sensitive_title(title) or title == "ATLAS Pill":
                with self._lock:
                    self._warm = None
                return
            dump = uia_fast.dump_ui_elements(hwnd, max_elements=60, timeout_s=1.0)
            if not dump.get("ok") or not dump.get("elements"):
                return
            els = dump["elements"]
            elements = {int(el["id"]): el for el in els if "id" in el}
            text = uia_fast.format_elements_block(els, max_items=55)
            with self._lock:
                self._warm = WarmSnapshot(hwnd=hwnd, title=title, elements=elements, elements_text=text, ts=time.monotonic())
                self.refreshes += 1
        except Exception:
            pass

    def _loop(self) -> None:
        while self._running:
            hwnd = self._foreground_hwnd()
            if hwnd and hwnd != self._last_hwnd:
                self._last_hwnd = hwnd
                self._refresh_hwnd(hwnd)
            time.sleep(self._poll_s)
