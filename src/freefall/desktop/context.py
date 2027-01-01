"""On-demand Context Intelligence Engine for ATLAS (zero new dependencies).

Collects fresh desktop, browser-tab, and task-continuity context ONLY when
needed, with short TTL caching (default 1.5 s) so local routing stays < 5 ms
and avoids continuous polling.

Never collects password-manager contents or sends secrets to cloud models.
"""

from __future__ import annotations

import ctypes
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from ..tools import windows_ops
from ..tools.windows_ops import WindowEntry

DEFAULT_CACHE_TTL_S = 1.5
RECENT_TARGET_TTL_S = 120.0
_SKIP_TITLES = frozenset({"Program Manager", "ATLAS Pill"})

_BROWSER_SUFFIXES: tuple[tuple[str, str], ...] = (
    (" - Google Chrome", "chrome"),
    (" — Mozilla Firefox", "firefox"),
    (" - Mozilla Firefox", "firefox"),
    (" - Microsoft Edge", "edge"),
    (" - Brave", "brave"),
)

_SITE_HINTS: tuple[tuple[str, str], ...] = (
    ("youtube", "youtube"),
    ("whatsapp", "whatsapp"),
    ("github", "github"),
    ("gmail", "gmail"),
    ("google search", "google"),
    ("reddit", "reddit"),
    ("netflix", "netflix"),
    ("spotify", "spotify"),
)

_MEDIA_SITES = frozenset({"youtube", "spotify", "netflix"})
_MEDIA_APPS = frozenset({"spotify", "vlc", "media player", "youtube", "mpv", "mpc-hc", "mpc-be", "potplayer"})
_MEDIA_EXES = frozenset(
    {
        "vlc.exe",
        "spotify.exe",
        "mpv.exe",
        "mpc-hc64.exe",
        "mpc-hc.exe",
        "mpc-be64.exe",
        "potplayermini64.exe",
        "potplayer.exe",
        "wmplayer.exe",
        "microsoft.media.player.exe",
    }
)


@dataclass(frozen=True)
class BrowserContext:
    browser: str
    tab_title: str
    site: str
    is_media_site: bool
    hwnd: int


@dataclass(frozen=True)
class RecentTarget:
    kind: str  # "media" | "browser_tab" | "window" | "file" | "app"
    label: str
    app_name: str = ""
    hwnd: int = 0
    state: str = ""  # e.g. "playing" | "paused" | "open"
    ts: float = field(default_factory=time.monotonic)

    def is_fresh(self, *, ttl_s: float = RECENT_TARGET_TTL_S, now: float | None = None) -> bool:
        t = time.monotonic() if now is None else now
        return (t - self.ts) <= ttl_s


@dataclass(frozen=True)
class DesktopContext:
    ts: float
    foreground_hwnd: int
    foreground_title: str
    active_app: str
    browser: BrowserContext | None
    windows: tuple[WindowEntry, ...]
    media_windows: tuple[WindowEntry, ...]
    recent_target: RecentTarget | None
    active_exe: str = ""

    @property
    def is_browser_active(self) -> bool:
        return self.browser is not None

    @property
    def is_media_active(self) -> bool:
        if self.browser is not None and self.browser.is_media_site:
            return True
        if self.active_exe in _MEDIA_EXES:
            return True
        low = self.foreground_title.casefold()
        return any(m in low for m in _MEDIA_APPS)

    def compact_summary(self, *, max_windows: int = 10) -> str:
        """Compact untrusted-safe context summary for LLM system prompt injection."""
        parts: list[str] = []
        if self.foreground_title:
            exe_tag = f" [exe={self.active_exe}]" if self.active_exe else ""
            parts.append(f"Active window: {self.foreground_title[:80]}{exe_tag}")
        if self.browser is not None:
            parts.append(f"Browser: {self.browser.browser} | Site: {self.browser.site or 'web'} | Tab: {self.browser.tab_title[:70]}")
        if self.recent_target is not None:
            parts.append(f"Last target: {self.recent_target.kind}={self.recent_target.label[:60]}")
        titles = [
            f"{w.title[:40]} ({w.exe_name})" if w.exe_name else w.title[:45]
            for w in self.windows[:max_windows]
        ]
        if titles:
            parts.append("Open windows: " + " | ".join(titles))
        return "\n".join(parts)


def parse_browser_title(title: str, hwnd: int = 0) -> BrowserContext | None:
    """Extract browser name, active tab title, and site hint from a window title."""
    raw = (title or "").strip()
    if not raw:
        return None
    for suffix, browser in _BROWSER_SUFFIXES:
        if raw.endswith(suffix):
            tab = raw[: -len(suffix)].strip()
            low_tab = tab.casefold()
            site = ""
            for needle, canonical in _SITE_HINTS:
                if needle in low_tab:
                    site = canonical
                    break
            return BrowserContext(
                browser=browser,
                tab_title=tab,
                site=site,
                is_media_site=site in _MEDIA_SITES,
                hwnd=hwnd,
            )
    return None


_EXE_APP_NAMES: dict[str, str] = {
    "chrome.exe": "chrome",
    "firefox.exe": "firefox",
    "msedge.exe": "edge",
    "brave.exe": "brave",
    "discord.exe": "discord",
    "code.exe": "visual studio code",
    "antigravity.exe": "antigravity ide",
    "antigravity ide.exe": "antigravity ide",
    "explorer.exe": "file explorer",
    "notepad.exe": "notepad",
    "spotify.exe": "spotify",
    "vlc.exe": "vlc",
    "mpv.exe": "mpv",
    "mpc-hc64.exe": "mpc-hc",
    "mpc-hc.exe": "mpc-hc",
    "mpc-be64.exe": "mpc-be",
    "potplayermini64.exe": "potplayer",
    "potplayer.exe": "potplayer",
    "wmplayer.exe": "windows media player",
    "microsoft.media.player.exe": "media player",
    "whatsapp.exe": "whatsapp",
    "obs64.exe": "obs",
    "slack.exe": "slack",
}


def infer_app_name(title: str, exe_name: str = "") -> str:
    """Infer a canonical app name, trusting process `exe_name` ahead of window titles."""
    exe = (exe_name or "").strip().casefold()
    if exe in _EXE_APP_NAMES:
        return _EXE_APP_NAMES[exe]
    raw = (title or "").strip()
    if not raw:
        return exe[:-4] if exe.endswith(".exe") else exe
    b = parse_browser_title(raw)
    if b is not None:
        return b.browser
    low = raw.casefold()
    for known in ("antigravity ide", "visual studio code", "whatsapp", "notepad", "file explorer", "spotify", "vlc"):
        if known in low:
            return known
    if exe.endswith(".exe"):
        return exe[:-4]
    if " - " in raw:
        return raw.rsplit(" - ", 1)[-1].strip().casefold()
    return raw.casefold()[:40]


def _default_foreground_hwnd() -> int:
    if sys.platform != "win32":
        return 0
    try:
        return int(ctypes.WinDLL("user32", use_last_error=True).GetForegroundWindow())
    except Exception:
        return 0


class ContextEngine:
    """Cached, on-demand desktop/browser/task context collector."""

    def __init__(
        self,
        *,
        list_windows_fn: Callable[[], list[WindowEntry]] | None = None,
        foreground_hwnd_fn: Callable[[], int] | None = None,
        cache_ttl_s: float = DEFAULT_CACHE_TTL_S,
        recent_ttl_s: float = RECENT_TARGET_TTL_S,
    ) -> None:
        self._list_windows_fn = list_windows_fn or windows_ops.list_windows
        self._foreground_hwnd_fn = foreground_hwnd_fn or _default_foreground_hwnd
        self.cache_ttl_s = max(0.0, float(cache_ttl_s))
        self.recent_ttl_s = max(1.0, float(recent_ttl_s))
        self._cache: DesktopContext | None = None
        self._recent_target: RecentTarget | None = None

    def invalidate(self) -> None:
        """Force the next snapshot() call to re-observe live window state."""
        self._cache = None

    def record_target(self, kind: str, label: str, *, app_name: str = "", hwnd: int = 0, state: str = "") -> RecentTarget:
        """Remember the most recent acted-on target for short-term continuity."""
        rt = RecentTarget(kind=kind, label=label, app_name=app_name, hwnd=hwnd, state=state, ts=time.monotonic())
        self._recent_target = rt
        self._cache = None
        return rt

    def get_recent_target(self, *, now: float | None = None) -> RecentTarget | None:
        if self._recent_target is None:
            return None
        if not self._recent_target.is_fresh(ttl_s=self.recent_ttl_s, now=now):
            self._recent_target = None
            return None
        return self._recent_target

    def snapshot(self, *, force: bool = False) -> DesktopContext:
        """Return a fresh or cached DesktopContext snapshot (never continuous polling)."""
        now = time.monotonic()
        if not force and self._cache is not None and (now - self._cache.ts) <= self.cache_ttl_s:
            return self._cache
        try:
            raw_wins = self._list_windows_fn()
        except Exception:
            raw_wins = []
        wins = tuple(w for w in raw_wins if w.title and w.title not in _SKIP_TITLES)
        fg_hwnd = self._foreground_hwnd_fn()
        fg_win = next((w for w in wins if w.hwnd == fg_hwnd), None)
        fg_title = fg_win.title if fg_win is not None else ""
        fg_exe = (fg_win.exe_name if fg_win is not None else "").casefold()
        browser = parse_browser_title(fg_title, hwnd=fg_hwnd) if fg_title else None
        active_app = infer_app_name(fg_title, exe_name=fg_exe)

        media_wins: list[WindowEntry] = []
        for w in wins:
            b = parse_browser_title(w.title, hwnd=w.hwnd)
            low = w.title.casefold()
            if (
                (b is not None and b.is_media_site)
                or (w.exe_name or "").casefold() in _MEDIA_EXES
                or any(m in low for m in _MEDIA_APPS)
            ):
                media_wins.append(w)

        ctx = DesktopContext(
            ts=now,
            foreground_hwnd=fg_hwnd,
            foreground_title=fg_title,
            active_app=active_app,
            browser=browser,
            windows=wins,
            media_windows=tuple(media_wins),
            recent_target=self.get_recent_target(now=now),
            active_exe=fg_exe,
        )
        self._cache = ctx
        return ctx
