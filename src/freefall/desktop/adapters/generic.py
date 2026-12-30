"""Universal fallback adapter for ANY unfamiliar Windows application (UIA + Vision)."""

from __future__ import annotations

import asyncio
from typing import Any

from .. import uia_fast
from ..context import DesktopContext
from .base import AppObservation


class GenericUIAdapter:
    """Works out-of-the-box on any Windows app with no app-specific code."""

    name = "generic_uia"

    def matches(self, ctx: DesktopContext) -> bool:
        return True

    def capabilities(self) -> tuple[str, ...]:
        return ("uia_controls", "uia_text", "vision_action", "keyboard", "mouse", "scroll")

    async def observe(self, ctx: DesktopContext, *, include_controls: bool = False) -> AppObservation:
        controls: tuple[dict[str, Any], ...] = ()
        if include_controls and ctx.foreground_hwnd:
            dump = await asyncio.to_thread(uia_fast.dump_ui_elements, ctx.foreground_hwnd, max_elements=65, timeout_s=4.0)
            if dump.get("ok"):
                controls = tuple(dump.get("elements") or ())
        return AppObservation(
            adapter=self.name,
            app_name=ctx.active_app,
            exe_name=ctx.active_exe,
            window_title=ctx.foreground_title,
            hwnd=ctx.foreground_hwnd,
            capabilities=self.capabilities(),
            controls=controls,
        )

    async def read_text(self, ctx: DesktopContext, *, max_chars: int = 2400) -> dict[str, Any]:
        """Extract visible text from the active window via warm UIA Text/Name tree."""
        res = await asyncio.to_thread(uia_fast.read_window_text, ctx.foreground_hwnd, max_chars=max_chars)
        res.setdefault("adapter", self.name)
        res.setdefault("app", ctx.active_app)
        res.setdefault("title", ctx.foreground_title)
        return res
