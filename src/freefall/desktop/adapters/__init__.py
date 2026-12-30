"""Reusable application adapters for Universal Computer Intelligence."""

from .base import AppAdapter, AppObservation
from .browser import BrowserAdapter
from .explorer import ExplorerAdapter
from .generic import GenericUIAdapter
from .registry import AdapterRegistry
from .vscode import VSCodeAdapter, parse_ide_title

__all__ = [
    "AppAdapter",
    "AppObservation",
    "AdapterRegistry",
    "BrowserAdapter",
    "ExplorerAdapter",
    "GenericUIAdapter",
    "VSCodeAdapter",
    "parse_ide_title",
]
