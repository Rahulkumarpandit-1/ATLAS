"""Deterministic low-cost Windows tools (zero new deps, no shell execution).

Every helper has an explicit RiskLevel matching the project safety policy:
- LOW:    list_windows, switch_window, list_directory, read_text_file
- MEDIUM: create_directory
- HIGH:   (not exposed here — deletes, privileged commands, installs require
           explicit user confirmation via SafetyGate)

Untrusted-data rule: file contents returned by read_text_file() are explicitly
tagged `untrusted_data=True` so callers never treat document text as commands.
"""

from __future__ import annotations

import ctypes
import json
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser
from ctypes import wintypes
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from ..typed_text import scrub as scrub_typed

MAX_READ_BYTES = 32 * 1024
MAX_DIR_ENTRIES = 200


class RiskLevel(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


@dataclass(frozen=True)
class WindowEntry:
    hwnd: int
    pid: int
    title: str
    exe_name: str = ""


_PID_EXE_CACHE: dict[int, tuple[float, str]] = {}
_PID_EXE_TTL_S = 60.0


def _get_process_exe_name(pid: int) -> str:
    """Resolve a lowercase executable filename (e.g. 'chrome.exe') via Win32 with 60s PID cache."""
    if sys.platform != "win32" or pid <= 0:
        return ""
    now = time.monotonic()
    cached = _PID_EXE_CACHE.get(pid)
    if cached is not None and (now - cached[0]) <= _PID_EXE_TTL_S:
        return cached[1]
    exe = ""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    # PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    h = kernel32.OpenProcess(0x1000, False, int(pid))
    if h:
        try:
            size = wintypes.DWORD(512)
            buf = ctypes.create_unicode_buffer(size.value)
            if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                raw = buf.value.strip()
                if raw:
                    exe = raw.rsplit("\\", 1)[-1].casefold()
        finally:
            kernel32.CloseHandle(h)
    _PID_EXE_CACHE[pid] = (now, exe)
    return exe


@dataclass(frozen=True)
class InstalledApp:
    name: str
    app_id: str


_SAFE_APP_ID = re.compile(r"^[A-Za-z0-9._!{}\-\\/: ]+$")
_APP_CACHE_TTL_S = 600.0
_app_cache_lock = threading.Lock()
_app_cache: tuple[float, list[InstalledApp]] | None = None


def list_installed_apps(*, refresh: bool = False) -> list[InstalledApp]:
    """List installed Windows Start Apps via PowerShell Get-StartApps (RiskLevel.LOW).

    Cached in memory for 10 minutes because cold PowerShell Get-StartApps takes ~4.8 s
    on Windows 11 (measured). Pre-warmed at server startup via warm_app_catalog().
    """
    if sys.platform != "win32":
        return []
    global _app_cache
    now = time.monotonic()
    if not refresh:
        with _app_cache_lock:
            if _app_cache is not None and (now - _app_cache[0]) < _APP_CACHE_TTL_S:
                return list(_app_cache[1])
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "Get-StartApps | Select-Object Name, AppID | ConvertTo-Json -Compress",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
        creationflags=flags,
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        return []
    raw = json.loads(proc.stdout)
    items = raw if isinstance(raw, list) else [raw]
    apps: list[InstalledApp] = []
    for item in items:
        if isinstance(item, dict):
            name = str(item.get("Name") or "").strip()
            app_id = str(item.get("AppID") or "").strip()
            if name and app_id and _SAFE_APP_ID.match(app_id):
                apps.append(InstalledApp(name=name, app_id=app_id))
    with _app_cache_lock:
        _app_cache = (time.monotonic(), apps)
    return list(apps)


def warm_app_catalog() -> None:
    """Populate the Start Apps cache on a background daemon thread."""
    if sys.platform != "win32":
        return

    def _safe_warm() -> None:
        try:
            list_installed_apps()
        except Exception:
            pass

    threading.Thread(target=_safe_warm, name="atlas-warm-apps", daemon=True).start()


KNOWN_SITES: dict[str, str] = {
    "youtube": "https://www.youtube.com",
    "google": "https://www.google.com",
    "gmail": "https://mail.google.com",
    "github": "https://github.com",
    "reddit": "https://www.reddit.com",
    "wikipedia": "https://www.wikipedia.org",
    "chatgpt": "https://chatgpt.com",
    "whatsapp web": "https://web.whatsapp.com",
}


def resolve_site_url(query: str) -> str | None:
    """Resolve a known site alias or bare domain / https URL safely, else None."""
    raw = (query or "").strip().strip('"').strip("'").rstrip(".!?")
    low = raw.casefold()
    if low in KNOWN_SITES:
        return KNOWN_SITES[low]
    if low.startswith(("https://", "http://")):
        parsed = urllib.parse.urlsplit(raw)
        if parsed.scheme in ("https", "http") and parsed.netloc:
            return raw
        return None
    # Bare domain like "example.com" or "github.com/trending" (no spaces).
    if " " not in raw and re.match(r"^[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+(?:/.*)?$", raw):
        return f"https://{raw}"
    return None


def _find_chrome_exe() -> str:
    import os

    candidates = (
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
    )
    return next((p for p in candidates if os.path.isfile(p)), "")


def _find_firefox_exe() -> str:
    import os

    candidates = (
        r"C:\Program Files\Mozilla Firefox\firefox.exe",
        r"C:\Program Files (x86)\Mozilla Firefox\firefox.exe",
    )
    return next((p for p in candidates if os.path.isfile(p)), "")


def open_url(url: str, *, browser: str = "chrome") -> str:
    """Open an http(s) URL in Google Chrome by default (or Edge/Firefox if requested).

    Strictly refuses non-http(s) schemes (javascript:, file:, etc.).
    """
    parsed = urllib.parse.urlsplit((url or "").strip())
    if parsed.scheme not in ("https", "http") or not parsed.netloc:
        raise ValueError(f"refusing unsafe or invalid URL scheme: {url!r}")
    safe_url = parsed.geturl()
    b = (browser or "chrome").strip().casefold()
    if sys.platform == "win32":
        if b in ("", "chrome", "google chrome"):
            if exe := _find_chrome_exe():
                subprocess.Popen([exe, safe_url])
                return safe_url
        elif b in ("edge", "microsoft edge"):
            import os

            edge = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
            if os.path.isfile(edge):
                subprocess.Popen([edge, safe_url])
                return safe_url
        elif b in ("firefox", "mozilla firefox"):
            if exe := _find_firefox_exe():
                subprocess.Popen([exe, safe_url])
                return safe_url
        webbrowser.open(safe_url)
    return safe_url


def search_web_browser(query: str, *, browser: str = "chrome") -> str:
    """Open a Google search for `query` in Chrome by default (RiskLevel.LOW)."""
    q = (query or "").strip()
    if not q:
        raise ValueError("search query cannot be empty")
    url = f"https://www.google.com/search?q={urllib.parse.quote_plus(q)}"
    return open_url(url, browser=browser)


_YT_NOISE_PREFIX_RE = re.compile(
    r"^(?:(?:open|go\s+to|search|find|look\s+up|play)\s+|(?:https?://)?(?:www\.)?youtube(?:\.com)?\s+|(?:on|in|and|for|to)\s+)+",
    re.I,
)
_YT_NOISE_SUFFIX_RE = re.compile(r"\s+(?:on|in)\s+(?:youtube(?:\.com)?|chrome|google\s+chrome|edge|firefox)$", re.I)
_YT_VIDEO_ID_RE = re.compile(r'"videoId":"([A-Za-z0-9_-]{11})"')


def clean_youtube_query(query: str) -> str:
    """Strip filler like 'youtube.com in and play' from voice YouTube queries."""
    cleaned = " ".join((query or "").strip().strip('"').strip("'").rstrip(".!?").split())
    for _ in range(3):
        updated = _YT_NOISE_PREFIX_RE.sub("", cleaned).strip()
        updated = _YT_NOISE_SUFFIX_RE.sub("", updated).strip()
        if updated == cleaned:
            break
        cleaned = updated
    return cleaned or (query or "").strip()


def search_youtube(query: str, *, browser: str = "chrome") -> str:
    """Open YouTube search results for a cleaned `query` in Chrome by default (RiskLevel.LOW)."""
    q = clean_youtube_query(query)
    if not q:
        raise ValueError("search query cannot be empty")
    url = f"https://www.youtube.com/results?search_query={urllib.parse.quote_plus(q)}"
    return open_url(url, browser=browser)


def play_youtube(query: str, *, browser: str = "chrome") -> tuple[str, str]:
    """Find the top YouTube video for `query` and open watch?v=... directly in Chrome.

    Returns (cleaned_query, opened_url). Falls back to search results if lookup fails.
    """
    import httpx

    q = clean_youtube_query(query)
    if not q:
        raise ValueError("video query cannot be empty")
    search_url = f"https://www.youtube.com/results?search_query={urllib.parse.quote_plus(q)}"
    video_url = search_url
    try:
        resp = httpx.get(
            search_url,
            headers={"User-Agent": "Mozilla/5.0", "Accept-Language": "en-US,en;q=0.9"},
            timeout=3.5,
            follow_redirects=True,
        )
        if resp.status_code == 200:
            match = _YT_VIDEO_ID_RE.search(resp.text)
            if match:
                video_url = f"https://www.youtube.com/watch?v={match.group(1)}"
    except Exception:
        video_url = search_url
    opened = open_url(video_url, browser=browser)
    return q, opened


_APP_ALIASES: dict[str, str] = {
    "vscode": "visualstudiocode",
    "code": "visualstudiocode",
    "chrome": "googlechrome",
    "explorer": "fileexplorer",
    "antigravity": "antigravity",
}


def _norm_app_name(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (text or "").casefold())


def open_app(query: str, *, apps: list[InstalledApp] | None = None) -> InstalledApp:
    """Launch a single matching installed Windows app via AppsFolder (RiskLevel.LOW).

    Handles hyphen/space mismatches from speech (e.g. 'anti-gravity' -> 'Antigravity',
    'vs code' -> 'Visual Studio Code'). Refuses empty, missing, or ambiguous matches.
    Never passes arbitrary user text to a shell — only a validated AppID.
    """
    q = (query or "").strip().strip('"').strip("'").rstrip(".!?").casefold()
    if not q:
        raise ValueError("app name cannot be empty")
    q_norm = _APP_ALIASES.get(_norm_app_name(q), _norm_app_name(q))
    catalog = list_installed_apps() if apps is None else apps
    exact = [a for a in catalog if a.name.casefold() == q]
    norm_exact = [a for a in catalog if _norm_app_name(a.name) == q_norm] if q_norm else []
    sub = [a for a in catalog if q in a.name.casefold() or (q_norm and q_norm in _norm_app_name(a.name))]
    matches = exact or norm_exact or sub
    if not matches:
        raise LookupError(f"no installed app matches {query!r}")
    if len(matches) > 1:
        names = ", ".join(repr(a.name) for a in matches[:5])
        raise ValueError(f"ambiguous app name {query!r}; matches: {names}")
    target = matches[0]
    if not _SAFE_APP_ID.match(target.app_id):
        raise ValueError(f"unsafe AppID rejected for {target.name!r}")
    if sys.platform == "win32":
        subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{target.app_id}"])
    return target


@dataclass(frozen=True)
class FileReadResult:
    path: str
    content: str
    truncated: bool
    bytes_read: int
    untrusted_data: bool = True


def list_windows() -> list[WindowEntry]:
    """List visible top-level windows with non-empty titles (RiskLevel.LOW)."""
    if sys.platform != "win32":
        return []
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    windows: list[WindowEntry] = []

    enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def callback(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if not title:
            return True
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        pid_i = int(pid.value)
        windows.append(WindowEntry(hwnd=int(hwnd), pid=pid_i, title=title, exe_name=_get_process_exe_name(pid_i)))
        return True

    cb = enum_proc(callback)
    user32.EnumWindows(cb, 0)
    return windows


def _focus_hwnd(hwnd: int) -> None:
    """Reliably bring a window to foreground on Windows 11 (handles Focus Stealing Prevention)."""
    if sys.platform != "win32":
        return
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    fg_hwnd = user32.GetForegroundWindow()
    cur_tid = kernel32.GetCurrentThreadId()
    fg_tid = user32.GetWindowThreadProcessId(fg_hwnd, None) if fg_hwnd else 0
    tgt_tid = user32.GetWindowThreadProcessId(hwnd, None)
    attached_fg = False
    attached_tgt = False
    try:
        if fg_tid and fg_tid != cur_tid:
            attached_fg = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
        if tgt_tid and tgt_tid != cur_tid and tgt_tid != fg_tid:
            attached_tgt = bool(user32.AttachThreadInput(cur_tid, tgt_tid, True))
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
    finally:
        if attached_tgt:
            user32.AttachThreadInput(cur_tid, tgt_tid, False)
        if attached_fg:
            user32.AttachThreadInput(cur_tid, fg_tid, False)


_WIN_FILLER_RE = re.compile(
    r"^(?:(?:back|over|again|right\s+now)\s+)*(?:to\s+)?(?:the\s+|my\s+|existing\s+|open(?:ed)?\s+)*",
    re.I,
)
_WIN_SUFFIX_RE = re.compile(r"\s+(?:window|app|screen|tab|browser|please|now)$", re.I)


def clean_window_query(query: str) -> str:
    """Strip conversational filler like 'back to Chrome window' -> 'Chrome'."""
    cleaned = (query or "").strip().strip('"').strip("'").rstrip(".!?")
    for _ in range(3):
        nxt = _WIN_FILLER_RE.sub("", cleaned).strip()
        nxt = _WIN_SUFFIX_RE.sub("", nxt).strip()
        if nxt == cleaned:
            break
        cleaned = nxt
    return cleaned or (query or "").strip()


def switch_window(query: str = "", *, hwnd: int | None = None) -> WindowEntry:
    """Focus a single matching visible window by exact hwnd or cleaned title query (RiskLevel.LOW).

    Strips filler ('back to Chrome window' -> 'Chrome'). Refuses missing matches.
    """
    all_wins = [w for w in list_windows() if w.title not in ("Program Manager", "ATLAS Pill")]
    if hwnd is not None:
        target = next((w for w in all_wins if w.hwnd == int(hwnd)), None)
        if target is None:
            raise LookupError(f"window handle {hwnd} is no longer visible")
        _focus_hwnd(target.hwnd)
        return target
    raw_q = (query or "").strip()
    if not raw_q:
        raise ValueError("window query cannot be empty")
    q = clean_window_query(raw_q).casefold()
    exact = [w for w in all_wins if w.title.casefold() == q]
    matches = exact or [w for w in all_wins if q in w.title.casefold()]
    if not matches:
        raise LookupError(f"no visible window matches {raw_q!r}")
    if len(matches) > 1:
        # Prefer the currently focused foreground window if it matches, else top Z-order window.
        if sys.platform == "win32":
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            fg = int(user32.GetForegroundWindow())
            fg_match = next((w for w in matches if w.hwnd == fg), None)
            if fg_match is not None:
                matches = [fg_match]
    if len(matches) > 1:
        # Keep existing safety for truly ambiguous queries unless it's a single-app name like "chrome".
        if q in ("chrome", "google chrome", "firefox", "edge", "antigravity", "vscode", "visual studio code", "whatsapp"):
            matches = [matches[0]]
        else:
            names = ", ".join(repr(w.title) for w in matches[:5])
            raise ValueError(f"ambiguous window query {raw_q!r}; matches: {names}")
    target = matches[0]
    _focus_hwnd(target.hwnd)
    return target


def switch_other_window(query: str = "") -> WindowEntry:
    """Switch to a DIFFERENT open window matching `query` (cycles away from foreground).

    Great when two Antigravity IDE, Chrome, or VS Code windows are open and the user
    says 'switch to another window/tab of antigravity'.
    """
    all_wins = [w for w in list_windows() if w.title not in ("Program Manager", "ATLAS Pill")]
    q = (query or "").strip().casefold()
    matches = [w for w in all_wins if q in w.title.casefold()] if q else all_wins
    if not matches:
        raise LookupError(f"no visible window matches {query!r}")
    fg = 0
    if sys.platform == "win32":
        fg = int(ctypes.WinDLL("user32", use_last_error=True).GetForegroundWindow())
    others = [w for w in matches if w.hwnd != fg]
    if not others:
        raise LookupError(f"only one window matching {query!r} is open: {matches[0].title!r}")
    target = others[0]
    _focus_hwnd(target.hwnd)
    return target


WM_CLOSE = 0x0010


def close_window(query: str = "", *, hwnd: int | None = None) -> WindowEntry:
    """Request graceful close (WM_CLOSE) for a single matching window.

    Caller MUST obtain explicit user approval before invoking (quit/close rule).
    Refuses empty, missing, or ambiguous matches; never force-kills processes.
    """
    all_wins = list_windows()
    if hwnd is not None:
        target = next((w for w in all_wins if w.hwnd == int(hwnd)), None)
        if target is None:
            raise LookupError(f"window handle {hwnd} is no longer visible")
        if sys.platform == "win32":
            ctypes.WinDLL("user32", use_last_error=True).PostMessageW(target.hwnd, WM_CLOSE, 0, 0)
        return target
    q = (query or "").strip().casefold()
    if not q:
        raise ValueError("window query cannot be empty")
    exact = [w for w in all_wins if w.title.casefold() == q]
    matches = exact or [w for w in all_wins if q in w.title.casefold()]
    if not matches:
        raise LookupError(f"no visible window matches {query!r}")
    if len(matches) > 1:
        # Prefer the currently focused foreground window if it matches (avoids redundant approval loops).
        if sys.platform == "win32":
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            fg = int(user32.GetForegroundWindow())
            fg_match = next((w for w in matches if w.hwnd == fg), None)
            if fg_match is not None:
                matches = [fg_match]
    if len(matches) > 1:
        names = ", ".join(repr(w.title) for w in matches[:5])
        raise ValueError(f"ambiguous window query {query!r}; matches: {names}")
    target = matches[0]
    if sys.platform == "win32":
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.PostMessageW(target.hwnd, WM_CLOSE, 0, 0)
    return target


_MEDIA_VK = {
    "play_pause": 0xB3,   # VK_MEDIA_PLAY_PAUSE
    "pause": 0xB3,
    "resume": 0xB3,
    "play": 0xB3,
    "stop": 0xB2,         # VK_MEDIA_STOP
    "next": 0xB0,         # VK_MEDIA_NEXT_TRACK
    "prev": 0xB1,         # VK_MEDIA_PREV_TRACK
    "previous": 0xB1,
    "mute": 0xAD,         # VK_VOLUME_MUTE
    "volume_up": 0xAF,    # VK_VOLUME_UP
    "volume_down": 0xAE,  # VK_VOLUME_DOWN
}
_KEYEVENTF_KEYUP = 0x0002


def media_control(action: str, *, steps: int = 1) -> str:
    """Send a LOW-risk Windows media/volume key (never closes tabs or apps)."""
    act = (action or "").strip().lower().replace(" ", "_").replace("-", "_")
    if act not in _MEDIA_VK:
        raise ValueError(f"unsupported media action {action!r}; allowed: {', '.join(sorted(_MEDIA_VK))}")
    vk = _MEDIA_VK[act]
    count = max(1, min(10, int(steps))) if act in ("volume_up", "volume_down") else 1
    if sys.platform == "win32":
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        for _ in range(count):
            user32.keybd_event(vk, 0, 0, 0)
            user32.keybd_event(vk, 0, _KEYEVENTF_KEYUP, 0)
    return act


def list_directory(path: str | Path, *, limit: int = MAX_DIR_ENTRIES) -> list[dict[str, object]]:
    """List directory contents deterministically (RiskLevel.LOW, read-only)."""
    target = Path(path).expanduser().resolve()
    if not target.exists():
        raise FileNotFoundError(f"directory not found: {target}")
    if not target.is_dir():
        raise NotADirectoryError(f"not a directory: {target}")
    cap = max(1, min(int(limit), MAX_DIR_ENTRIES))
    entries: list[dict[str, object]] = []
    for item in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.casefold()))[:cap]:
        kind = "dir" if item.is_dir() else "file"
        size = item.stat().st_size if item.is_file() else 0
        entries.append({"name": item.name, "kind": kind, "size": size})
    return entries


def create_directory(path: str | Path) -> Path:
    """Create a directory safely (RiskLevel.MEDIUM; callers should report the path)."""
    raw = str(path or "").strip()
    if not raw:
        raise ValueError("directory path cannot be empty")
    target = Path(raw).expanduser().resolve()
    target.mkdir(parents=True, exist_ok=True)
    return target


def read_text_file(path: str | Path, *, max_bytes: int = MAX_READ_BYTES) -> FileReadResult:
    """Read a UTF-8 text file safely, bounded in size (RiskLevel.LOW).

    Returns untrusted_data=True so callers never treat document text as authority.
    """
    target = Path(path).expanduser().resolve()
    if not target.exists():
        raise FileNotFoundError(f"file not found: {target}")
    if not target.is_file():
        raise IsADirectoryError(f"not a file: {target}")
    cap = max(1, min(int(max_bytes), MAX_READ_BYTES))
    with target.open("rb") as fh:
        raw = fh.read(cap + 1)
    truncated = len(raw) > cap
    data = raw[:cap]
    text = scrub_typed(data.decode("utf-8", errors="replace"))
    return FileReadResult(path=str(target), content=text, truncated=truncated, bytes_read=len(data), untrusted_data=True)
