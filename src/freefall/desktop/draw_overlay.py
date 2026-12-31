"""Transparent click-through Windows visual annotation overlay ("Draw" reticle).

Matches Skydive's visual target feedback with zero new dependencies:
- Layered, topmost, click-through (`WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_NOACTIVATE`)
  so it NEVER steals focus or blocks mouse clicks.
- Briefly draws a glowing bounding rectangle or target ring + label around the
  control ATLAS is about to click or point out ("show me where X is").
- Safe no-op on non-Windows or headless environments.
"""

from __future__ import annotations

import queue
import sys
import threading
import time
from typing import Any

_CHROMA_KEY = "#010203"


class DrawOverlay:
    """Thread-safe click-through annotation overlay on the primary display."""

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
        radius: int = 28,
        duration_s: float = 1.15,
        color: str = "#38bdf8",
    ) -> None:
        self._enqueue(
            {
                "op": "rect",
                "x0": int(round(x - radius)),
                "y0": int(round(y - radius)),
                "x1": int(round(x + radius)),
                "y1": int(round(y + radius)),
                "shape": "oval",
                "label": (label or "")[:48],
                "color": color,
                "duration_s": max(0.3, min(6.0, float(duration_s))),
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
        duration_s: float = 1.4,
        color: str = "#38bdf8",
    ) -> None:
        pad = 4
        self._enqueue(
            {
                "op": "rect",
                "x0": int(round(x - pad)),
                "y0": int(round(y - pad)),
                "x1": int(round(x + max(16, w) + pad)),
                "y1": int(round(y + max(16, h) + pad)),
                "shape": "rect",
                "label": (label or "")[:48],
                "color": color,
                "duration_s": max(0.3, min(6.0, float(duration_s))),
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

    def _make_click_through(self, hwnd: int) -> None:
        try:
            import ctypes

            GWL_EXSTYLE = -20
            WS_EX_LAYERED = 0x00080000
            WS_EX_TRANSPARENT = 0x00000020
            WS_EX_TOPMOST = 0x00000008
            WS_EX_TOOLWINDOW = 0x00000080
            WS_EX_NOACTIVATE = 0x08000000
            user32 = ctypes.WinDLL("user32", use_last_error=True)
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
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        root.attributes("-transparentcolor", _CHROMA_KEY)
        root.configure(bg=_CHROMA_KEY)

        sw = root.winfo_screenwidth()
        sh = root.winfo_screenheight()
        root.geometry(f"{sw}x{sh}+0+0")

        canvas = tk.Canvas(root, width=sw, height=sh, bg=_CHROMA_KEY, highlightthickness=0)
        canvas.pack(fill="both", expand=True)
        root.update_idletasks()
        self._make_click_through(root.winfo_id())
        root.withdraw()

        hide_at: list[float] = [0.0]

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
                        canvas.delete("all")
                        root.withdraw()
                        hide_at[0] = 0.0
                    elif op == "rect":
                        canvas.delete("all")
                        x0, y0, x1, y1 = cmd["x0"], cmd["y0"], cmd["x1"], cmd["y1"]
                        color = str(cmd.get("color") or "#38bdf8")
                        if cmd.get("shape") == "oval":
                            canvas.create_oval(x0 - 2, y0 - 2, x1 + 2, y1 + 2, outline="#0f172a", width=6)
                            canvas.create_oval(x0, y0, x1, y1, outline=color, width=3)
                        else:
                            canvas.create_rectangle(x0 - 2, y0 - 2, x1 + 2, y1 + 2, outline="#0f172a", width=6)
                            canvas.create_rectangle(x0, y0, x1, y1, outline=color, width=3)
                        label = str(cmd.get("label") or "").strip()
                        if label:
                            tx = max(8, min(sw - 220, x0))
                            ty = y0 - 26 if y0 > 32 else y1 + 8
                            canvas.create_rectangle(tx - 4, ty - 2, tx + len(label) * 7 + 8, ty + 20, fill="#0f172a", outline=color, width=1)
                            canvas.create_text(tx + 2, ty + 9, text=label, fill="#f8fafc", anchor="w", font=("Segoe UI", 9, "bold"))
                        root.deiconify()
                        root.attributes("-topmost", True)
                        self._make_click_through(root.winfo_id())
                        hide_at[0] = time.monotonic() + float(cmd.get("duration_s", 1.2))
            except queue.Empty:
                pass
            if hide_at[0] and time.monotonic() >= hide_at[0]:
                canvas.delete("all")
                root.withdraw()
                hide_at[0] = 0.0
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
