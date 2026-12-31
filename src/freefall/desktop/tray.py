"""Zero-dependency native Windows 11 system tray icon (stdlib ctypes).

Gives ATLAS a real taskbar notification icon with obvious Pause/Exit controls:
- Double-click: Open Dashboard in Chrome
- Right-click menu:
    - Open Dashboard
    - Toggle Voice (Ctrl+Alt+Space)
    - Toggle Desktop Control
    - Exit ATLAS
"""

from __future__ import annotations

import ctypes
import sys
import threading
from collections.abc import Callable
from ctypes import wintypes

WM_DESTROY = 0x0002
WM_COMMAND = 0x0111
WM_USER = 0x0400
WM_TRAY = WM_USER + 42
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205

NIM_ADD = 0x00000000
NIM_DELETE = 0x00000002
NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004
IDI_APPLICATION = 32512

MF_STRING = 0x00000000
MF_SEPARATOR = 0x00000800
TPM_BOTTOMALIGN = 0x0020
TPM_LEFTALIGN = 0x0000

CMD_OPEN = 1001
CMD_VOICE = 1002
CMD_CONTROL = 1003
CMD_EXIT = 1004


class SystemTray:
    """Thread-safe native Windows notification-area icon for ATLAS."""

    def __init__(
        self,
        *,
        on_open: Callable[[], None],
        on_toggle_voice: Callable[[], None],
        on_toggle_control: Callable[[], None],
        on_exit: Callable[[], None],
        tooltip: str = "ATLAS — Ctrl+Alt+Space",
    ) -> None:
        self._on_open = on_open
        self._on_toggle_voice = on_toggle_voice
        self._on_toggle_control = on_toggle_control
        self._on_exit = on_exit
        self._tooltip = tooltip[:120]
        self._thread: threading.Thread | None = None
        self._hwnd: int = 0
        self._running = False

    def start(self) -> None:
        if sys.platform != "win32" or self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, name="atlas-tray", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        if sys.platform == "win32" and self._hwnd:
            try:
                ctypes.WinDLL("user32", use_last_error=True).PostMessageW(self._hwnd, 0x0010, 0, 0)
            except Exception:
                pass
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._thread = None

    def _loop(self) -> None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)

        WNDPROC = ctypes.WINFUNCTYPE(wintypes.LPARAM, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

        class WNDCLASSW(ctypes.Structure):
            _fields_ = [
                ("style", wintypes.UINT),
                ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int),
                ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HANDLE),
                ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR),
                ("lpszClassName", wintypes.LPCWSTR),
            ]

        class NOTIFYICONDATAW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("hWnd", wintypes.HWND),
                ("uID", wintypes.UINT),
                ("uFlags", wintypes.UINT),
                ("uCallbackMessage", wintypes.UINT),
                ("hIcon", wintypes.HICON),
                ("szTip", wintypes.WCHAR * 128),
            ]

        def _invoke(cb: Callable[[], None]) -> None:
            try:
                cb()
            except Exception:
                pass

        def _show_menu(hwnd: int) -> None:
            menu = user32.CreatePopupMenu()
            user32.AppendMenuW(menu, MF_STRING, CMD_OPEN, "Open ATLAS Dashboard")
            user32.AppendMenuW(menu, MF_STRING, CMD_VOICE, "Toggle Voice (Ctrl+Alt+Space)")
            user32.AppendMenuW(menu, MF_STRING, CMD_CONTROL, "Toggle Desktop Control")
            user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
            user32.AppendMenuW(menu, MF_STRING, CMD_EXIT, "Exit ATLAS")
            pt = wintypes.POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            user32.SetForegroundWindow(hwnd)
            user32.TrackPopupMenu(menu, TPM_LEFTALIGN | TPM_BOTTOMALIGN, pt.x, pt.y, 0, hwnd, None)
            user32.DestroyMenu(menu)

        user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.DefWindowProcW.restype = ctypes.c_longlong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_long

        def wnd_proc(hwnd, msg, wparam, lparam):
            if msg == WM_TRAY:
                if lparam == WM_LBUTTONDBLCLK:
                    _invoke(self._on_open)
                    return 0
                if lparam == WM_RBUTTONUP:
                    _show_menu(hwnd)
                    return 0
            elif msg == WM_COMMAND:
                cmd = wparam & 0xFFFF
                if cmd == CMD_OPEN:
                    _invoke(self._on_open)
                elif cmd == CMD_VOICE:
                    _invoke(self._on_toggle_voice)
                elif cmd == CMD_CONTROL:
                    _invoke(self._on_toggle_control)
                elif cmd == CMD_EXIT:
                    _invoke(self._on_exit)
                return 0
            elif msg == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        cb_proc = WNDPROC(wnd_proc)
        hinst = kernel32.GetModuleHandleW(None)
        cls_name = "ATLASTrayWindow"
        wc = WNDCLASSW()
        wc.lpfnWndProc = cb_proc
        wc.hInstance = hinst
        wc.lpszClassName = cls_name
        user32.RegisterClassW(ctypes.byref(wc))

        hwnd = user32.CreateWindowExW(0, cls_name, "ATLAS Tray", 0, 0, 0, 0, 0, None, None, hinst, None)
        if not hwnd:
            self._running = False
            return
        self._hwnd = int(hwnd)

        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = hwnd
        nid.uID = 1
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAY
        nid.hIcon = user32.LoadIconW(None, IDI_APPLICATION)
        nid.szTip = self._tooltip
        shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid))

        msg = wintypes.MSG()
        try:
            while self._running and user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            try:
                shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
            except Exception:
                pass
            self._hwnd = 0
            self._running = False
