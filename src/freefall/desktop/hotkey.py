"""Global Windows hotkey listener (`Ctrl+Alt+Space`) using stdlib ctypes.

Works from ANY app — WhatsApp, Chrome, VS Code, Desktop — even when the browser
is minimized or closed. Uses Win32 `RegisterHotKey` on a dedicated thread with
a clean `WM_QUIT` stop; zero extra dependencies and zero keylogging.
"""

from __future__ import annotations

import ctypes
import sys
import threading
from collections.abc import Callable
from ctypes import wintypes

WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_NOREPEAT = 0x4000
VK_SPACE = 0x20
HOTKEY_ID = 0xA71A


class GlobalHotkey:
    """Registers `Ctrl+Alt+Space` globally on Windows and invokes `on_toggle`."""

    def __init__(self, on_toggle: Callable[[], None]) -> None:
        self._on_toggle = on_toggle
        self._thread: threading.Thread | None = None
        self._thread_id: int | None = None
        self._ready = threading.Event()
        self.registered: bool = False
        self.error: str = ""

    def start(self) -> bool:
        if sys.platform != "win32":
            self.error = "GlobalHotkey is Windows-only"
            return False
        if self._thread is not None and self._thread.is_alive():
            return self.registered
        self._ready.clear()
        self._thread = threading.Thread(target=self._run, name="atlas-hotkey", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=3.0)
        return self.registered

    def _run(self) -> None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
        user32.RegisterHotKey.restype = wintypes.BOOL
        user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.UnregisterHotKey.restype = wintypes.BOOL
        user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
        user32.GetMessageW.restype = ctypes.c_int
        user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        kernel32.GetCurrentThreadId.restype = wintypes.DWORD

        self._thread_id = int(kernel32.GetCurrentThreadId())
        ok = bool(user32.RegisterHotKey(None, HOTKEY_ID, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_SPACE))
        if not ok:
            self.error = f"RegisterHotKey(Ctrl+Alt+Space) failed (Windows error {ctypes.get_last_error()})"
            self.registered = False
            self._ready.set()
            return
        self.registered = True
        self._ready.set()
        msg = wintypes.MSG()
        try:
            while True:
                ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret <= 0:
                    break
                if msg.message == WM_HOTKEY and msg.wParam == HOTKEY_ID:
                    try:
                        self._on_toggle()
                    except Exception:
                        pass
        finally:
            user32.UnregisterHotKey(None, HOTKEY_ID)
            self.registered = False
            self._thread_id = None

    def stop(self) -> None:
        tid = self._thread_id
        if tid and sys.platform == "win32":
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.PostThreadMessageW(tid, WM_QUIT, 0, 0)
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._thread = None
