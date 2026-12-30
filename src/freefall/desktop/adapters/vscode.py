"""VS Code / Antigravity IDE adapter (workspace, active file, visible UIA text/errors)."""

from __future__ import annotations

import asyncio
from typing import Any

from .. import uia_fast
from ..context import DesktopContext
from .base import AppObservation

_IDE_EXES = frozenset({"code.exe", "antigravity.exe", "antigravity ide.exe", "cursor.exe", "windsurf.exe"})


def parse_ide_title(title: str) -> dict[str, str]:
    """Extract workspace and active file hints from VS Code / Antigravity window titles."""
    parts = [p.strip() for p in (title or "").split(" - ") if p.strip()]
    out: dict[str, str] = {}
    if len(parts) >= 3:
        out["active_file"] = parts[0]
        out["workspace"] = parts[1]
        out["ide"] = parts[-1]
    elif len(parts) == 2:
        out["workspace"] = parts[0]
        out["ide"] = parts[1]
    return out


class VSCodeAdapter:
    """Reads workspace/file identity and visible editor/terminal/problems text via UIA."""

    name = "vscode"

    def matches(self, ctx: DesktopContext) -> bool:
        if ctx.active_exe in _IDE_EXES:
            return True
        low = ctx.foreground_title.casefold()
        return "visual studio code" in low or "antigravity ide" in low

    def capabilities(self) -> tuple[str, ...]:
        return ("workspace_title", "active_file", "uia_text", "uia_controls", "vision_action", "keyboard")

    async def observe(self, ctx: DesktopContext, *, include_controls: bool = False) -> AppObservation:
        meta = parse_ide_title(ctx.foreground_title)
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
            metadata=meta,
        )

    async def read_text(self, ctx: DesktopContext, *, max_chars: int = 2400) -> dict[str, Any]:
        res = await asyncio.to_thread(uia_fast.read_window_text, ctx.foreground_hwnd, max_chars=max_chars)
        meta = parse_ide_title(ctx.foreground_title)
        res.setdefault("adapter", self.name)
        res.setdefault("source", "uia_ide")
        res.setdefault("title", ctx.foreground_title)
        res["metadata"] = meta
        return res
