"""Browser adapter wrapping loopback Chrome CDP with clean UIA fallback."""

from __future__ import annotations

import asyncio
from typing import Any

from .. import cdp, uia_fast
from ..context import DesktopContext
from .base import AppObservation

_BROWSER_EXES = frozenset({"chrome.exe", "msedge.exe", "brave.exe", "firefox.exe", "opera.exe"})


class BrowserAdapter:
    """Structured browser observation using loopback CDP when available, UIA otherwise."""

    name = "browser"

    def matches(self, ctx: DesktopContext) -> bool:
        return ctx.is_browser_active or ctx.active_exe in _BROWSER_EXES

    def capabilities(self) -> tuple[str, ...]:
        return ("dom_text", "media_state", "tab_list", "in_place_navigate", "history", "uia_controls", "vision_action")

    async def observe(self, ctx: DesktopContext, *, include_controls: bool = False) -> AppObservation:
        meta: dict[str, Any] = {}
        if ctx.browser is not None:
            meta["browser"] = ctx.browser.browser
            meta["site"] = ctx.browser.site or "web"
            meta["tab"] = ctx.browser.tab_title
        tabs = await asyncio.to_thread(cdp.list_tabs)
        if tabs:
            meta["cdp"] = "connected"
            meta["url"] = tabs[0].url
            meta["open_cdp_tabs"] = len(tabs)
        else:
            meta["cdp"] = "unavailable (using window/UIA fallback)"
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
        tabs = await asyncio.to_thread(cdp.list_tabs)
        if tabs:
            data = await cdp.extract_page_text(tabs[0].ws_url, max_chars=max_chars)
            if data.get("ok"):
                data["adapter"] = self.name
                data["source"] = "cdp_dom"
                return data
        # Clean universal fallback when Chrome CDP is not enabled.
        res = await asyncio.to_thread(uia_fast.read_window_text, ctx.foreground_hwnd, max_chars=max_chars)
        res.setdefault("adapter", self.name)
        res.setdefault("source", "uia_fallback")
        res.setdefault("title", ctx.foreground_title)
        if not res.get("text"):
            res["note"] = "Structured DOM/UIA text was empty (CDP not running or accessibility inactive); use describe_screen or act_on_screen."
        return res
