"""Windows File Explorer adapter (active folder & visible file names via UIA)."""

from __future__ import annotations

import asyncio
import re
from typing import Any

from .. import uia_fast
from ..context import DesktopContext
from .base import AppObservation

_PATH_RE = re.compile(r"([A-Za-z]:\\[^<>\"|?*\r\n]*)")


class ExplorerAdapter:
    """Lightweight read-only File Explorer context via UIA (zero Vision calls)."""

    name = "explorer"

    def matches(self, ctx: DesktopContext) -> bool:
        return ctx.active_exe == "explorer.exe" and ctx.foreground_title not in ("", "Program Manager")

    def capabilities(self) -> tuple[str, ...]:
        return ("folder_path", "visible_entries", "uia_text", "uia_controls", "keyboard")

    async def observe(self, ctx: DesktopContext, *, include_controls: bool = False) -> AppObservation:
        text_res = await asyncio.to_thread(uia_fast.read_window_text, ctx.foreground_hwnd, max_chars=1200)
        raw_text = str(text_res.get("text") or "")
        m = _PATH_RE.search(raw_text) or _PATH_RE.search(ctx.foreground_title)
        meta: dict[str, Any] = {}
        if m:
            meta["active_folder"] = m.group(1).strip()
        controls: tuple[dict[str, Any], ...] = ()
        if include_controls and ctx.foreground_hwnd:
            dump = await asyncio.to_thread(uia_fast.dump_ui_elements, ctx.foreground_hwnd, max_elements=65, timeout_s=4.0)
            if dump.get("ok"):
                controls = tuple(dump.get("elements") or ())
        return AppObservation(
            adapter=self.name,
            app_name="file explorer",
            exe_name=ctx.active_exe,
            window_title=ctx.foreground_title,
            hwnd=ctx.foreground_hwnd,
            capabilities=self.capabilities(),
            text=raw_text[:800],
            controls=controls,
            metadata=meta,
        )

    async def read_text(self, ctx: DesktopContext, *, max_chars: int = 2400) -> dict[str, Any]:
        res = await asyncio.to_thread(uia_fast.read_window_text, ctx.foreground_hwnd, max_chars=max_chars)
        res.setdefault("adapter", self.name)
        res.setdefault("source", "uia_explorer")
        res.setdefault("title", ctx.foreground_title)
        return res
