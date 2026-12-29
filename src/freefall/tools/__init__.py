"""Deterministic low-cost OS tools with explicit risk classification."""

from .windows_ops import (
    FileReadResult,
    InstalledApp,
    KNOWN_SITES,
    RiskLevel,
    WindowEntry,
    create_directory,
    list_directory,
    list_installed_apps,
    list_windows,
    open_app,
    open_url,
    read_text_file,
    resolve_site_url,
    search_web_browser,
    switch_window,
)

__all__ = [
    "FileReadResult",
    "InstalledApp",
    "KNOWN_SITES",
    "RiskLevel",
    "WindowEntry",
    "create_directory",
    "list_directory",
    "list_installed_apps",
    "list_windows",
    "open_app",
    "open_url",
    "read_text_file",
    "resolve_site_url",
    "search_web_browser",
    "switch_window",
]
