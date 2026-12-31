"""Hollow click-through Windows visual highlight overlay ("Draw" feedback).

Safety & visual guarantees (fixes fullscreen black-screen & click-blocking bug):
- NEVER creates a fullscreen window or uses Tkinter `-transparentcolor` chroma-key
  (which can render solid black on Windows 11 DWM and intercept clicks as `'tk'`).
- Draws 4 tiny 3px-thick hollow border strips (top, bottom, left, right) framing
  the target — the center `(x, y)` and the rest of the desktop stay 100% open.
- Applies `WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW |
  WS_EX_NOACTIVATE` to the TRUE top-level Win32 HWND (`GetParent(winfo_id())`).
- Safe no-op on non-Windows or headless environments.
"""

from __future__ import annotations

import queue
import sys
import threading
import time
from typing import Any


def _real_top_hwnd(user32: Any, widget_hwnd: int) -> int:
    try:
        parent = int(user32.GetParent(widget_hwnd))
        return parent if parent else int(widget_hwnd)
    except Exception:
        return int(widget_hwnd)


class DrawOverlay:
    """Thread-safe hollow border highlight overlay on the primary display."""

    def __init__(self) -> None:
        self._cmd_q: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=32)
        self._thread: threading.Thread | None = None
        self._running = False

    def start(self) -> None:
        if sys.platform != "win32" or self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._run, name="atlas-draw-overlay", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        try:
            self._cmd_q.put_nowait({"op": "quit"})
        except queue.Full:
            pass

    def highlight_point(
        self,
        x: float,
        y: float,
        *,
        label: str = "",
        radius: int = 24,
        duration_s: float = 0.65,
        color: str = "#38bdf8",
    ) -> None:
        self._enqueue(
            {
                "op": "rect",
                "x0": int(round(x - radius)),
                "y0": int(round(y - radius)),
                "x1": int(round(x + radius)),
                "y1": int(round(y + radius)),
                "label": (label or "")[:40],
                "color": color,
                "duration_s": max(0.25, min(4.0, float(duration_s))),
            }
        )

    def highlight_rect(
        self,
        x: float,
        y: float,
        w: float,
        h: float,
        *,
        label: str = "",
        duration_s: float = 0.9,
        color: str = "#38bdf8",
    ) -> None:
        pad = 3
        self._enqueue(
            {
                "op": "rect",
                "x0": int(round(x - pad)),
                "y0": int(round(y - pad)),
                "x1": int(round(x + max(16, w) + pad)),
                "y1": int(round(y + max(16, h) + pad)),
                "label": (label or "")[:40],
                "color": color,
                "duration_s": max(0.25, min(4.0, float(duration_s))),
            }
        )

    def clear(self) -> None:
        self._enqueue({"op": "clear"})

    def _enqueue(self, payload: dict[str, Any]) -> None:
        if not self._running:
            return
        try:
            self._cmd_q.put_nowait(payload)
        except queue.Full:
            try:
                self._cmd_q.get_nowait()
                self._cmd_q.put_nowait(payload)
            except queue.Empty:
                pass

    def _make_click_through(self, widget_hwnd: int) -> None:
        try:
            import ctypes

            GWL_EXSTYLE = -20
            WS_EX_LAYERED = 0x00080000
            WS_EX_TRANSPARENT = 0x00000020
            WS_EX_TOPMOST = 0x00000008
            WS_EX_TOOLWINDOW = 0x00000080
            WS_EX_NOACTIVATE = 0x08000000
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            hwnd = _real_top_hwnd(user32, widget_hwnd)
            style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            user32.SetWindowLongW(
                hwnd,
                GWL_EXSTYLE,
                style | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE,
            )
        except Exception:
            pass

    def _run(self) -> None:
        try:
            import tkinter as tk
        except Exception:
            self._running = False
            return

        root = tk.Tk()
        root.title("ATLAS Highlight")
        root.withdraw()

        bars: list[Any] = []
        for _ in range(4):
            w = tk.Toplevel(root)
            w.title("ATLAS Highlight")
            w.overrideredirect(True)
            w.attributes("-topmost", True)
            try:
                w.attributes("-alpha", 0.92)
            except Exception:
                pass
            w.withdraw()
            bars.append(w)

        sw = root.winfo_screenwidth()
        sh = root.winfo_screenheight()
        hide_at: list[float] = [0.0]
        thickness = 3

        def _hide_all() -> None:
            for b in bars:
                try:
                    b.withdraw()
                except Exception:
                    pass
            hide_at[0] = 0.0

        def _show_frame(x0: int, y0: int, x1: int, y1: int, color: str, duration_s: float) -> None:
            x0 = max(0, min(sw - 6, x0))
            y0 = max(0, min(sh - 6, y0))
            x1 = max(x0 + 8, min(sw, x1))
            y1 = max(y0 + 8, min(sh, y1))
            w = x1 - x0
            h = y1 - y0
            geoms = (
                f"{w}x{thickness}+{x0}+{y0}",                      # top edge
                f"{w}x{thickness}+{x0}+{max(0, y1 - thickness)}",  # bottom edge
                f"{thickness}x{h}+{x0}+{y0}",                      # left edge
                f"{thickness}x{h}+{max(0, x1 - thickness)}+{y0}",  # right edge
            )
            for b, g in zip(bars, geoms):
                b.configure(bg=color)
                b.geometry(g)
                b.deiconify()
                b.update_idletasks()
                self._make_click_through(b.winfo_id())
                b.attributes("-topmost", True)
            hide_at[0] = time.monotonic() + duration_s

        def _poll() -> None:
            if not self._running:
                try:
                    root.destroy()
                except Exception:
                    pass
                return
            try:
                while True:
                    cmd = self._cmd_q.get_nowait()
                    op = cmd.get("op")
                    if op == "quit":
                        self._running = False
                        root.destroy()
                        return
                    if op == "clear":
                        _hide_all()
                    elif op == "rect":
                        _show_frame(
                            int(cmd["x0"]),
                            int(cmd["y0"]),
                            int(cmd["x1"]),
                            int(cmd["y1"]),
                            str(cmd.get("color") or "#38bdf8"),
                            float(cmd.get("duration_s", 0.65)),
                        )
            except queue.Empty:
                pass
            if hide_at[0] and time.monotonic() >= hide_at[0]:
                _hide_all()
            root.after(40, _poll)

        root.after(40, _poll)
        try:
            root.mainloop()
        except Exception:
            pass
        finally:
            self._running = False


_shared_overlay: DrawOverlay | None = None


def get_draw_overlay() -> DrawOverlay:
    global _shared_overlay
    if _shared_overlay is None:
        _shared_overlay = DrawOverlay()
    return _shared_overlay
