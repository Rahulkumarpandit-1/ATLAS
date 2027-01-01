"""Always-on-top floating pill for ATLAS on Windows (stdlib tkinter).

Shows while listening, thinking, displaying replies, or requesting inline
approval / Desktop Control activation — never steals focus from WhatsApp,
Chrome, or VS Code, and requires zero new dependencies.
"""

from __future__ import annotations

import queue
import re
import sys
import threading
import time
from collections.abc import Callable

MAX_PILL_CHARS = 320
PINNED_STATES = frozenset({"approval", "control_off"})
DEFAULT_REPLY_HOLD_S = 4.5
DEFAULT_LISTENING_HIDE_S = 2.5
DEFAULT_REPLY_HIDE_S = 4.5
DEFAULT_LONG_REPLY_HIDE_S = 8.0
DEFAULT_PAUSED_HIDE_S = 2.0


def resolve_auto_hide_s(state: str, text: str, auto_hide_s: float = 0.0) -> float | None:
    """Return auto-hide delay in seconds for a pill state (None = stay visible).

    Safety invariant: `approval`, `control_off`, `speech`, and `thinking` stay
    visible until resolved or superseded. Idle `listening`, `ok` replies, and
    `paused` auto-hide so the pill never permanently covers the top of the screen
    while the microphone continues listening invisibly in the background.
    """
    if state in PINNED_STATES or state in ("speech", "thinking"):
        return None
    if auto_hide_s > 0:
        return auto_hide_s
    if state == "listening":
        return DEFAULT_LISTENING_HIDE_S
    if state == "paused":
        return DEFAULT_PAUSED_HIDE_S
    if state == "ok":
        return DEFAULT_LONG_REPLY_HIDE_S if text.endswith("…") else DEFAULT_REPLY_HIDE_S
    if state == "error":
        return 4.0
    return None

_MD_TABLE_SEP_RE = re.compile(r"\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)+\|?")
_MD_HEADING_RE = re.compile(r"(?:^|\n)\s*#{1,6}\s*")
_MD_EMPH_RE = re.compile(r"\*\*|\*|__|`|~~")


def strip_markdown_for_pill(text: str) -> str:
    """Convert markdown replies (bold, headings, tables) into clean readable text."""
    s = (text or "").replace("\r\n", "\n")
    s = _MD_TABLE_SEP_RE.sub(" ", s)
    s = _MD_HEADING_RE.sub(" ", s)
    s = _MD_EMPH_RE.sub("", s)
    s = s.replace("|", " · ")
    s = re.sub(r"(?:\s*·\s*){2,}", " · ", s)
    return " ".join(s.split()).strip(" ·")


def format_pill_text(text: str, *, limit: int = MAX_PILL_CHARS) -> str:
    """Clean markdown and clamp pill text with an ellipsis instead of cutting mid-word."""
    cleaned = strip_markdown_for_pill(text)
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: max(1, limit - 1)].rstrip() + "…"


class FloatingPill:
    """Thread-safe minimal dark floating pill anchored top-center on Windows."""

    def __init__(
        self,
        *,
        on_approve: Callable[[], None] | None = None,
        on_deny: Callable[[], None] | None = None,
        on_enable_control: Callable[[], None] | None = None,
        on_dismiss: Callable[[], None] | None = None,
        on_open_dashboard: Callable[[], None] | None = None,
        on_cancel_task: Callable[[], None] | None = None,
    ) -> None:
        self._queue: queue.Queue[tuple[str, str, float, bool] | None] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._running = False
        self._on_approve = on_approve
        self._on_deny = on_deny
        self._on_enable_control = on_enable_control
        self._on_dismiss = on_dismiss
        self._on_open_dashboard = on_open_dashboard
        self._on_cancel_task = on_cancel_task

    def start(self) -> None:
        if sys.platform != "win32" or self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, name="atlas-pill", daemon=True)
        self._thread.start()

    def show(self, state: str, text: str, *, auto_hide_s: float = 0.0, force: bool = False) -> None:
        if not self._running:
            return
        self._queue.put((state, format_pill_text(text), auto_hide_s, force))

    def hide(self) -> None:
        if not self._running:
            return
        self._queue.put(("hide", "", 0.0, True))

    def stop(self) -> None:
        self._running = False
        self._queue.put(None)
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._thread = None

    def _loop(self) -> None:
        try:
            import tkinter as tk
        except Exception:
            self._running = False
            return

        bg = "#171a21"
        root = tk.Tk()
        root.title("ATLAS Pill")
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        root.configure(bg=bg, highlightbackground="#2d3340", highlightthickness=1)
        try:
            root.attributes("-alpha", 0.96)
        except Exception:
            pass

        outer = tk.Frame(root, bg=bg)
        outer.pack(fill="both", expand=True, padx=14, pady=9)

        top_row = tk.Frame(outer, bg=bg)
        top_row.pack(fill="x")

        dot = tk.Label(top_row, text="●", bg=bg, fg="#3fb950", font=("Segoe UI", 12, "bold"))
        dot.pack(side="left", padx=(0, 8), anchor="n")
        label = tk.Label(
            top_row,
            text="ATLAS",
            bg=bg,
            fg="#e6e9ef",
            font=("Segoe UI", 10, "bold"),
            wraplength=560,
            justify="left",
        )
        label.pack(side="left", anchor="w")

        btn_row = tk.Frame(outer, bg=bg)
        root.withdraw()

        colors = {
            "listening": "#3fb950",
            "speech": "#4f8cff",
            "thinking": "#d29922",
            "ok": "#3fb950",
            "error": "#e5534b",
            "approval": "#d29922",
            "control_off": "#4f8cff",
            "paused": "#d29922",
        }

        cur_state = "hide"
        hide_at: float | None = None
        hold_until: float = 0.0

        def _invoke(cb: Callable[[], None] | None) -> None:
            if cb is not None:
                try:
                    cb()
                except Exception:
                    pass

        def _clear_buttons() -> None:
            for child in btn_row.winfo_children():
                child.destroy()
            btn_row.pack_forget()

        def _make_btn(text: str, fg: str, bg_btn: str, active_bg: str, cmd: Callable[[], None]) -> None:
            b = tk.Button(
                btn_row,
                text=text,
                command=cmd,
                bg=bg_btn,
                fg=fg,
                activebackground=active_bg,
                activeforeground=fg,
                relief="flat",
                bd=0,
                padx=12,
                pady=4,
                font=("Segoe UI", 9, "bold"),
                cursor="hand2",
            )
            b.pack(side="left", padx=(0, 8))

        def place_top_center() -> None:
            root.update_idletasks()
            w = root.winfo_reqwidth()
            sw = root.winfo_screenwidth()
            x = max(0, (sw - w) // 2)
            root.geometry(f"+{x}+24")

        def apply_state(state: str, text: str, auto_hide_s: float, force: bool = False) -> None:
            nonlocal cur_state, hide_at, hold_until
            now = time.monotonic()

            if state == "hide":
                cur_state = "hide"
                hide_at = None
                hold_until = 0.0
                _clear_buttons()
                root.withdraw()
                return

            # Never let transient listening/speech/turn-end ticks wipe out a pinned prompt
            # unless explicitly forced (e.g. right after the user clicked an inline button).
            if not force and cur_state in PINNED_STATES and state in ("listening", "speech", "ok"):
                return
            # Hold replies briefly so immediate "Listening…" does not erase them.
            if not force and state == "listening" and now < hold_until:
                return

            cur_state = state
            dot.configure(fg=colors.get(state, "#3fb950"))
            label.configure(text=text or "ATLAS")
            _clear_buttons()

            if state == "approval":
                def _approve() -> None:
                    apply_state("thinking", "Approved — executing…", 0.0, True)
                    _invoke(self._on_approve)

                def _deny() -> None:
                    apply_state("ok", "Denied.", 2.0, True)
                    _invoke(self._on_deny)

                _make_btn("Approve", "#ffffff", "#2ea043", "#238636", _approve)
                _make_btn("Deny", "#ffffff", "#c93c37", "#a52d29", _deny)
                btn_row.pack(fill="x", padx=(20, 0), pady=(7, 0))
                hide_at = None
                hold_until = 0.0
            elif state == "control_off":
                def _enable() -> None:
                    apply_state("ok", "Desktop Control ON — speak your command.", 0.0, True)
                    _invoke(self._on_enable_control)

                _make_btn("Enable Control", "#ffffff", "#2f6feb", "#1f5bd4", _enable)
                _make_btn(
                    "Dismiss",
                    "#c9d1d9",
                    "#262b36",
                    "#323846",
                    lambda: (_invoke(self._on_dismiss), apply_state("hide", "", 0.0, True)),
                )
                btn_row.pack(fill="x", padx=(20, 0), pady=(7, 0))
                hide_at = None
                hold_until = 0.0
            elif state == "paused":
                delay = resolve_auto_hide_s(state, text, auto_hide_s)
                hide_at = (now + delay) if delay is not None else None
                hold_until = now + (delay if delay is not None else DEFAULT_PAUSED_HIDE_S)
            elif state == "ok":
                if text.endswith("…") and self._on_open_dashboard is not None:
                    _make_btn(
                        "Open full reply",
                        "#ffffff",
                        "#2f6feb",
                        "#1f5bd4",
                        lambda: _invoke(self._on_open_dashboard),
                    )
                    btn_row.pack(fill="x", padx=(20, 0), pady=(7, 0))
                delay = resolve_auto_hide_s(state, text, auto_hide_s)
                hide_at = (now + delay) if delay is not None else None
                hold_until = now + DEFAULT_REPLY_HOLD_S
            elif state == "error":
                if "still running" in text.lower() and self._on_cancel_task is not None:
                    def _cancel_now() -> None:
                        apply_state("ok", "Cancelled ongoing task.", 2.5, True)
                        _invoke(self._on_cancel_task)

                    _make_btn("Cancel Task", "#ffffff", "#c93c37", "#a52d29", _cancel_now)
                    btn_row.pack(fill="x", padx=(20, 0), pady=(7, 0))
                    hide_at = None
                    hold_until = 0.0
                else:
                    delay = resolve_auto_hide_s(state, text, auto_hide_s)
                    hide_at = (now + delay) if delay is not None else None
                    hold_until = now + 2.0
            else:
                delay = resolve_auto_hide_s(state, text, auto_hide_s)
                hide_at = (now + delay) if delay is not None else None
                if state == "speech" or state == "thinking":
                    hold_until = 0.0

            place_top_center()
            root.deiconify()
            root.lift()

        def tick() -> None:
            nonlocal cur_state, hide_at
            while True:
                try:
                    item = self._queue.get_nowait()
                except queue.Empty:
                    break
                if item is None:
                    root.destroy()
                    return
                apply_state(*item)
            if hide_at is not None and time.monotonic() >= hide_at:
                cur_state = "hide"
                hide_at = None
                _clear_buttons()
                root.withdraw()
            root.after(40, tick)

        root.after(40, tick)
        try:
            root.mainloop()
        except Exception:
            pass
        finally:
            self._running = False
