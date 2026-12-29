"""Windows Credential Manager storage using stdlib ctypes (zero new deps).

Stores API keys and paired device tokens inside the OS-protected Windows
Credential Manager (CRED_TYPE_GENERIC, CRED_PERSIST_LOCAL_MACHINE) under a
namespaced target (`Freefall/<name>`). Secret values are never logged, never
returned in repr/error messages, and never written to project files.
"""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes

TARGET_PREFIX = "Freefall/"
CRED_TYPE_GENERIC = 1
CRED_PERSIST_LOCAL_MACHINE = 2
ERROR_NOT_FOUND = 1168


class CredentialError(RuntimeError):
    """Raised when a Windows Credential Manager operation fails."""


class UnsupportedPlatformError(CredentialError):
    """Raised when called on a non-Windows platform."""


def _target_name(name: str) -> str:
    cleaned = (name or "").strip()
    if not cleaned or any(ch in cleaned for ch in ("\r", "\n", "\x00")):
        raise ValueError("credential name must be a non-empty printable string")
    return cleaned if cleaned.startswith(TARGET_PREFIX) else f"{TARGET_PREFIX}{cleaned}"


class _FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]


class _CREDENTIALW(ctypes.Structure):
    _fields_ = [
        ("Flags", wintypes.DWORD),
        ("Type", wintypes.DWORD),
        ("TargetName", wintypes.LPWSTR),
        ("Comment", wintypes.LPWSTR),
        ("LastWritten", _FILETIME),
        ("CredentialBlobSize", wintypes.DWORD),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
        ("Persist", wintypes.DWORD),
        ("AttributeCount", wintypes.DWORD),
        ("Attributes", ctypes.c_void_p),
        ("TargetAlias", wintypes.LPWSTR),
        ("UserName", wintypes.LPWSTR),
    ]


def _advapi32():
    if sys.platform != "win32":
        raise UnsupportedPlatformError("Windows Credential Manager is only available on Windows")
    lib = ctypes.WinDLL("advapi32", use_last_error=True)
    lib.CredWriteW.argtypes = [ctypes.POINTER(_CREDENTIALW), wintypes.DWORD]
    lib.CredWriteW.restype = wintypes.BOOL
    lib.CredReadW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.POINTER(_CREDENTIALW)),
    ]
    lib.CredReadW.restype = wintypes.BOOL
    lib.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
    lib.CredDeleteW.restype = wintypes.BOOL
    lib.CredFree.argtypes = [ctypes.c_void_p]
    lib.CredFree.restype = None
    return lib


def set_secret(name: str, value: str, *, username: str = "freefall") -> None:
    """Save or overwrite a secret in Windows Credential Manager."""
    if not value:
        raise ValueError("secret value must be non-empty; use delete_secret() to remove")
    target = _target_name(name)
    raw = value.encode("utf-16-le")
    blob = (ctypes.c_ubyte * len(raw)).from_buffer_copy(raw)
    cred = _CREDENTIALW()
    cred.Type = CRED_TYPE_GENERIC
    cred.TargetName = target
    cred.UserName = username
    cred.CredentialBlobSize = len(raw)
    cred.CredentialBlob = ctypes.cast(blob, ctypes.POINTER(ctypes.c_ubyte))
    cred.Persist = CRED_PERSIST_LOCAL_MACHINE
    lib = _advapi32()
    if not lib.CredWriteW(ctypes.byref(cred), 0):
        err = ctypes.get_last_error()
        raise CredentialError(f"CredWriteW failed for {target!r} (Windows error {err})")


def get_secret(name: str) -> str | None:
    """Read a secret from Windows Credential Manager, or None if missing."""
    target = _target_name(name)
    lib = _advapi32()
    ptr = ctypes.POINTER(_CREDENTIALW)()
    if not lib.CredReadW(target, CRED_TYPE_GENERIC, 0, ctypes.byref(ptr)):
        err = ctypes.get_last_error()
        if err == ERROR_NOT_FOUND:
            return None
        raise CredentialError(f"CredReadW failed for {target!r} (Windows error {err})")
    try:
        size = ptr.contents.CredentialBlobSize
        if size == 0:
            return ""
        raw = ctypes.string_at(ptr.contents.CredentialBlob, size)
        return raw.decode("utf-16-le")
    finally:
        lib.CredFree(ptr)


def has_secret(name: str) -> bool:
    """Return True if a credential entry exists without returning its value."""
    return get_secret(name) is not None


def delete_secret(name: str) -> bool:
    """Delete a secret from Windows Credential Manager. Returns True if removed."""
    target = _target_name(name)
    lib = _advapi32()
    if not lib.CredDeleteW(target, CRED_TYPE_GENERIC, 0):
        err = ctypes.get_last_error()
        if err == ERROR_NOT_FOUND:
            return False
        raise CredentialError(f"CredDeleteW failed for {target!r} (Windows error {err})")
    return True
