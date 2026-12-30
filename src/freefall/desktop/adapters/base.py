"""Reusable AppAdapter contract for Universal Computer Intelligence.

Any unfamiliar Windows application is handled automatically by `GenericUIAdapter`
(warm UIA + Vision fallback). Specialized adapters (`BrowserAdapter`,
`ExplorerAdapter`, `VSCodeAdapter`) enhance structured observation and
low-cost reading without coupling the core planner to fixed apps.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from ..context import DesktopContext


@dataclass(frozen=True)
class AppObservation:
    """Structured snapshot of the currently active application interface."""

    adapter: str
    app_name: str
    exe_name: str
    window_title: str
    hwnd: int
    capabilities: tuple[str, ...] = ()
    text: str = ""
    controls: tuple[dict[str, Any], ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_summary(self, *, max_text_chars: int = 1200) -> str:
        lines = [
            f"Adapter: {self.adapter} | App: {self.app_name or 'unknown'} | exe: {self.exe_name or 'unknown'}",
            f"Window: {self.window_title[:100]}",
        ]
        if self.capabilities:
            lines.append("Capabilities: " + ", ".join(self.capabilities))
        for k, v in self.metadata.items():
            if v:
                lines.append(f"{k}: {str(v)[:180]}")
        if self.text:
            snippet = self.text.strip()
            if len(snippet) > max_text_chars:
                snippet = snippet[:max_text_chars].rstrip() + "…"
            lines.append("Visible text:\n" + snippet)
        return "\n".join(lines)


class AppAdapter(Protocol):
    """Minimal adapter interface — core agent never depends on concrete implementations."""

    name: str

    def matches(self, ctx: DesktopContext) -> bool: ...

    def capabilities(self) -> tuple[str, ...]: ...

    async def observe(self, ctx: DesktopContext, *, include_controls: bool = False) -> AppObservation: ...

    async def read_text(self, ctx: DesktopContext, *, max_chars: int = 2400) -> dict[str, Any]: ...
