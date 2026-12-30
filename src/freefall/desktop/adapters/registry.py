"""Adapter registry selecting the best adapter with guaranteed generic fallback."""

from __future__ import annotations

from ..context import DesktopContext
from .base import AppAdapter
from .browser import BrowserAdapter
from .explorer import ExplorerAdapter
from .generic import GenericUIAdapter
from .vscode import VSCodeAdapter


class AdapterRegistry:
    """Resolves the best matching adapter for any active window, defaulting to GenericUIAdapter."""

    def __init__(self, adapters: tuple[AppAdapter, ...] | None = None) -> None:
        self._adapters: tuple[AppAdapter, ...] = adapters or (
            BrowserAdapter(),
            VSCodeAdapter(),
            ExplorerAdapter(),
        )
        self._fallback = GenericUIAdapter()

    def select(self, ctx: DesktopContext) -> AppAdapter:
        for adapter in self._adapters:
            if adapter.matches(ctx):
                return adapter
        return self._fallback
