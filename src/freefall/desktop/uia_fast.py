"""Warm persistent Windows UI Automation (UIA) worker with zero extra Python deps.

Improvements over cold PowerShell spawning:
- Keeps ONE resident `powershell.exe` process hosting `UIAutomationClient` (.NET)
  communicating over JSON-lines on stdin/stdout (typically ~20-120 ms per query
  after warmup instead of 500-1,500 ms cold spawns).
- Filters strictly to interactive ControlTypes via native C++ `OrCondition` so
  large Electron/Chromium apps (Discord, Slack, VS Code, Chrome) never truncate
  away bottom-bar or toolbar controls behind hundreds of layout Panes.
- Supports querying ANY window by `hwnd` (not just the currently focused window).
- Reads `TogglePattern` and `SelectionItemPattern` state and supports
  `element_state_at(x, y)` for real semantic post-click verification
  (e.g., confirming `"Mute"` flipped to `"Unmute"` or `toggle: "Off"` -> `"On"`).

Security: all user targets/parameters travel as JSON data on stdin and are
NEVER interpolated into PowerShell code.
"""

from __future__ import annotations

import atexit
import json
import subprocess
import sys
import threading
import time
from typing import Any

_WORKER_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[Console]::InputEncoding = [System.Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
public static class WinFg {
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
}
"@

$ctList = @(
    [System.Windows.Automation.ControlType]::Button,
    [System.Windows.Automation.ControlType]::CheckBox,
    [System.Windows.Automation.ControlType]::RadioButton,
    [System.Windows.Automation.ControlType]::TabItem,
    [System.Windows.Automation.ControlType]::MenuItem,
    [System.Windows.Automation.ControlType]::ListItem,
    [System.Windows.Automation.ControlType]::Hyperlink,
    [System.Windows.Automation.ControlType]::Edit,
    [System.Windows.Automation.ControlType]::ComboBox,
    [System.Windows.Automation.ControlType]::Slider,
    [System.Windows.Automation.ControlType]::TreeItem,
    [System.Windows.Automation.ControlType]::DataItem,
    [System.Windows.Automation.ControlType]::SplitButton
)
$conds = New-Object 'System.Windows.Automation.Condition[]' $ctList.Count
for ($i = 0; $i -lt $ctList.Count; $i++) {
    $conds[$i] = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty, $ctList[$i]
    )
}
$interactiveCond = New-Object System.Windows.Automation.OrCondition($conds)

$textTypes = @(
    [System.Windows.Automation.ControlType]::Text,
    [System.Windows.Automation.ControlType]::Document,
    [System.Windows.Automation.ControlType]::Edit,
    [System.Windows.Automation.ControlType]::ListItem,
    [System.Windows.Automation.ControlType]::StatusBar,
    [System.Windows.Automation.ControlType]::Hyperlink
)
$textConds = New-Object 'System.Windows.Automation.Condition[]' $textTypes.Count
for ($i = 0; $i -lt $textTypes.Count; $i++) {
    $textConds[$i] = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty, $textTypes[$i]
    )
}
$textCond = New-Object System.Windows.Automation.OrCondition($textConds)

function Get-ElState($el) {
    $name = ""
    $ct = ""
    $toggle = ""
    $selected = $null
    $enabled = $true
    $x = 0.0; $y = 0.0; $w = 0.0; $h = 0.0
    try { $name = ($el.Current.Name + "").Trim() } catch {}
    try { $ct = ($el.Current.ControlType.ProgrammaticName -replace '^ControlType\.', '') } catch {}
    try { $enabled = [bool]$el.Current.IsEnabled } catch {}
    try {
        $rect = $el.Current.BoundingRectangle
        if (-not $rect.IsEmpty) {
            $w = [math]::Round($rect.Width, 1)
            $h = [math]::Round($rect.Height, 1)
            $x = [math]::Round($rect.Left + $rect.Width / 2.0, 1)
            $y = [math]::Round($rect.Top + $rect.Height / 2.0, 1)
        }
    } catch {}
    try {
        $tp = $null
        if ($el.TryGetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern, [ref]$tp)) {
            $toggle = $tp.Current.ToggleState.ToString()
        }
    } catch {}
    try {
        $sp = $null
        if ($el.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$sp)) {
            $selected = [bool]$sp.Current.IsSelected
        }
    } catch {}
    return @{
        label = $(if ($name.Length -gt 120) { $name.Substring(0, 120) } else { $name })
        control = $ct
        enabled = $enabled
        toggle = $toggle
        selected = $selected
        x = $x; y = $y; w = $w; h = $h
    }
}

function Get-Root($hwndNum) {
    $h = [IntPtr]::Zero
    if ($hwndNum -gt 0) { $h = [IntPtr]::new([int64]$hwndNum) }
    else { $h = [WinFg]::GetForegroundWindow() }
    if ($h -eq [IntPtr]::Zero) { return $null }
    try { return [System.Windows.Automation.AutomationElement]::FromHandle($h) } catch { return $null }
}

[Console]::Out.WriteLine('{"ready":true}')
[Console]::Out.Flush()

while ($true) {
    $line = [Console]::In.ReadLine()
    if ($null -eq $line) { break }
    $line = $line.Trim()
    if (-not $line) { continue }
    try {
        $req = $line | ConvertFrom-Json
        $op = ($req.op + "").ToLower()
        $hwndNum = 0
        if ($null -ne $req.hwnd) { $hwndNum = [int64]$req.hwnd }

        if ($op -eq "ping") {
            $resp = @{ ok = $true; pong = $true }
        }
        elseif ($op -eq "point") {
            $px = [double]$req.x
            $py = [double]$req.y
            $pt = New-Object System.Windows.Point($px, $py)
            $el = [System.Windows.Automation.AutomationElement]::FromPoint($pt)
            if ($null -eq $el) {
                $resp = @{ ok = $true; found = $false }
            } else {
                $st = Get-ElState $el
                $st.ok = $true
                $st.found = $true
                $resp = $st
            }
        }
        elseif ($op -eq "dump") {
            $maxEls = 70
            if ($null -ne $req.max_elements -and [int]$req.max_elements -gt 0) {
                $maxEls = [Math]::Min([int]$req.max_elements, 180)
            }
            $root = Get-Root $hwndNum
            if ($null -eq $root) {
                $resp = @{ ok = $true; elements = @(); window_title = ""; total_scanned = 0 }
            } else {
                $wTitle = ""
                try { $wTitle = ($root.Current.Name + "").Trim() } catch {}
                $els = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, $interactiveCond)
                $out = New-Object System.Collections.ArrayList
                $seen = @{}
                $scanCap = [Math]::Min($els.Count, 1200)
                for ($i = 0; $i -lt $scanCap; $i++) {
                    if ($out.Count -ge $maxEls) { break }
                    $el = $els.Item($i)
                    try {
                        $rect = $el.Current.BoundingRectangle
                        if ($rect.IsEmpty -or $rect.Width -lt 6 -or $rect.Height -lt 6) { continue }
                        $isOff = $false
                        try { $isOff = [bool]$el.Current.IsOffscreen } catch {}
                        if ($isOff) { continue }
                        $name = ($el.Current.Name + "").Trim()
                        if (-not $name) { continue }
                        $st = Get-ElState $el
                        if (-not $st.enabled) { continue }
                        $dedupKey = "$($st.control)|$($st.label)|$($st.x)|$($st.y)"
                        if ($seen.ContainsKey($dedupKey)) { continue }
                        $seen[$dedupKey] = $true
                        $st.id = $out.Count + 1
                        [void]$out.Add($st)
                    } catch {}
                }
                $resp = @{ ok = $true; window_title = $wTitle; total_scanned = $els.Count; elements = @($out) }
            }
        }
        elseif ($op -eq "text") {
            $maxChars = 2400
            if ($null -ne $req.max_chars -and [int]$req.max_chars -gt 0) {
                $maxChars = [Math]::Min([int]$req.max_chars, 6000)
            }
            $root = Get-Root $hwndNum
            if ($null -eq $root) {
                $resp = @{ ok = $true; window_title = ""; text = ""; truncated = $false }
            } else {
                $wTitle = ""
                try { $wTitle = ($root.Current.Name + "").Trim() } catch {}
                $els = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, $textCond)
                $sb = New-Object System.Text.StringBuilder
                $seenTxt = @{}
                $trunc = $false
                $scanCap = [Math]::Min($els.Count, 900)
                for ($i = 0; $i -lt $scanCap; $i++) {
                    $el = $els.Item($i)
                    try {
                        # Never read password fields.
                        if ([bool]$el.Current.IsPassword) { continue }
                        $isOff = $false
                        try { $isOff = [bool]$el.Current.IsOffscreen } catch {}
                        if ($isOff) { continue }
                        $val = ""
                        $tp = $null
                        if ($el.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$tp)) {
                            $val = ($tp.Current.Value + "").Trim()
                        }
                        if (-not $val) { $val = ($el.Current.Name + "").Trim() }
                        if (-not $val -or $val.Length -lt 2) { continue }
                        $norm = $val -replace '\s+', ' '
                        if ($seenTxt.ContainsKey($norm)) { continue }
                        $seenTxt[$norm] = $true
                        if ($sb.Length + $norm.Length + 1 -gt $maxChars) {
                            $trunc = $true
                            break
                        }
                        [void]$sb.AppendLine($norm)
                    } catch {}
                }
                $resp = @{ ok = $true; window_title = $wTitle; text = $sb.ToString().Trim(); truncated = $trunc }
            }
        }
        elseif ($op -eq "find") {
            $target = ($req.target + "").Trim().ToLower()
            if (-not $target) {
                $resp = @{ ok = $true; found = $false }
            } else {
                $root = Get-Root $hwndNum
                if ($null -eq $root) {
                    $resp = @{ ok = $true; found = $false }
                } else {
                    $els = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, $interactiveCond)
                    $exact = $null
                    $partial = $null
                    $scanCap = [Math]::Min($els.Count, 2000)
                    for ($i = 0; $i -lt $scanCap; $i++) {
                        $el = $els.Item($i)
                        try {
                            $name = ($el.Current.Name + "").Trim()
                            if (-not $name) { continue }
                            $rect = $el.Current.BoundingRectangle
                            if ($rect.IsEmpty -or $rect.Width -lt 4 -or $rect.Height -lt 4) { continue }
                            $isOff = $false
                            try { $isOff = [bool]$el.Current.IsOffscreen } catch {}
                            if ($isOff) { continue }
                            $low = $name.ToLower()
                            if ($low -eq $target) {
                                $exact = Get-ElState $el
                                break
                            }
                            if ($null -eq $partial -and $low.Contains($target)) {
                                $partial = Get-ElState $el
                            }
                        } catch {}
                    }
                    $pick = $(if ($null -ne $exact) { $exact } else { $partial })
                    if ($null -ne $pick) {
                        $pick.ok = $true
                        $pick.found = $true
                        $pick.confidence = $(if ($null -ne $exact) { 0.98 } else { 0.90 })
                        $resp = $pick
                    } else {
                        $resp = @{ ok = $true; found = $false; total_scanned = $els.Count }
                    }
                }
            }
        }
        elseif ($op -eq "quit") {
            [Console]::Out.WriteLine('{"ok":true,"bye":true}')
            [Console]::Out.Flush()
            break
        }
        else {
            $resp = @{ ok = $false; error = "unknown op: $op" }
        }
    } catch {
        $resp = @{ ok = $false; error = ($_.Exception.Message + "") }
    }
    $json = $resp | ConvertTo-Json -Compress -Depth 5
    [Console]::Out.WriteLine($json)
    [Console]::Out.Flush()
}
"""


class UIAWorker:
    """Thread-safe resident PowerShell UIAutomationClient worker."""

    def __init__(self) -> None:
        self._proc: subprocess.Popen[str] | None = None
        self._lock = threading.Lock()
        self._closed = False

    def _ensure_started(self) -> subprocess.Popen[str]:
        if sys.platform != "win32":
            raise RuntimeError("UIA only available on Windows")
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _WORKER_SCRIPT],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=flags,
            bufsize=1,
        )
        assert proc.stdout is not None
        ready_line = proc.stdout.readline()
        if not ready_line:
            proc.kill()
            raise RuntimeError("UIA worker exited before becoming ready")
        self._proc = proc
        return proc

    def warmup(self) -> bool:
        """Start the resident worker eagerly so first interactive click is fast."""
        if sys.platform != "win32":
            return False
        with self._lock:
            if self._closed:
                return False
            try:
                self._ensure_started()
                return True
            except Exception:
                return False

    def request(self, payload: dict[str, Any], *, timeout_s: float = 5.0) -> dict[str, Any]:
        """Send one JSON command line and read one JSON response line with timeout."""
        if sys.platform != "win32":
            return {"ok": False, "error": "UIA only available on Windows"}
        t0 = time.perf_counter()
        with self._lock:
            if self._closed:
                return {"ok": False, "error": "UIA worker is closed"}
            try:
                proc = self._ensure_started()
                assert proc.stdin is not None and proc.stdout is not None
                proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
                proc.stdin.flush()
                result: list[str] = []
                err_holder: list[Exception] = []

                def _read() -> None:
                    try:
                        assert proc.stdout is not None
                        result.append(proc.stdout.readline())
                    except Exception as exc:
                        err_holder.append(exc)

                th = threading.Thread(target=_read, daemon=True)
                th.start()
                th.join(timeout=timeout_s)
                if th.is_alive():
                    self._kill_unlocked()
                    return {"ok": False, "error": "UIA lookup timed out", "uia_ms": round((time.perf_counter() - t0) * 1000, 1)}
                if err_holder:
                    self._kill_unlocked()
                    return {"ok": False, "error": str(err_holder[0]), "uia_ms": round((time.perf_counter() - t0) * 1000, 1)}
                line = (result[0] if result else "").strip()
                if not line:
                    self._kill_unlocked()
                    return {"ok": False, "error": "UIA worker closed unexpectedly", "uia_ms": round((time.perf_counter() - t0) * 1000, 1)}
                data = json.loads(line)
                if isinstance(data, dict):
                    data["uia_ms"] = round((time.perf_counter() - t0) * 1000, 1)
                    return data
                return {"ok": False, "error": "invalid UIA response", "uia_ms": round((time.perf_counter() - t0) * 1000, 1)}
            except Exception as exc:
                self._kill_unlocked()
                return {"ok": False, "error": str(exc), "uia_ms": round((time.perf_counter() - t0) * 1000, 1)}

    def _kill_unlocked(self) -> None:
        proc, self._proc = self._proc, None
        if proc is not None:
            try:
                proc.kill()
            except Exception:
                pass
            try:
                proc.wait(timeout=1.0)
            except Exception:
                pass

    def close(self, *, permanent: bool = False) -> None:
        with self._lock:
            if permanent:
                self._closed = True
            proc, self._proc = self._proc, None
            if proc is not None:
                try:
                    if proc.stdin and proc.poll() is None:
                        proc.stdin.write('{"op":"quit"}\n')
                        proc.stdin.flush()
                except Exception:
                    pass
                try:
                    proc.terminate()
                    proc.wait(timeout=1.0)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass


_SHARED_WORKER = UIAWorker()
atexit.register(_SHARED_WORKER.close, permanent=True)


def warm_uia_worker() -> bool:
    """Pre-warm the shared resident UIA worker (safe to call from a background thread)."""
    return _SHARED_WORKER.warmup()


def shutdown_uia_worker() -> None:
    _SHARED_WORKER.close(permanent=False)


def dump_ui_elements(hwnd: int = 0, *, max_elements: int = 65, timeout_s: float = 4.0) -> dict[str, Any]:
    """Return compact interactive UI elements for the foreground (or specified) window."""
    if sys.platform != "win32":
        return {"ok": False, "elements": [], "window_title": "", "total_scanned": 0}
    res = _SHARED_WORKER.request(
        {"op": "dump", "hwnd": int(hwnd or 0), "max_elements": max(1, min(180, int(max_elements)))},
        timeout_s=timeout_s,
    )
    if not res.get("ok"):
        return {
            "ok": False,
            "elements": [],
            "window_title": "",
            "total_scanned": 0,
            "error": str(res.get("error") or "UIA dump failed"),
            "uia_ms": res.get("uia_ms", 0.0),
        }
    raw_els = res.get("elements") or []
    # PowerShell ConvertTo-Json serializes a 1-item array as a dict.
    if isinstance(raw_els, dict):
        raw_els = [raw_els]
    cleaned: list[dict[str, Any]] = []
    for idx, el in enumerate(raw_els, start=1):
        if not isinstance(el, dict):
            continue
        cleaned.append(
            {
                "id": int(el.get("id") or idx),
                "label": str(el.get("label") or "")[:120],
                "control": str(el.get("control") or ""),
                "x": float(el.get("x") or 0.0),
                "y": float(el.get("y") or 0.0),
                "w": float(el.get("w") or 0.0),
                "h": float(el.get("h") or 0.0),
                "toggle": str(el.get("toggle") or ""),
                "selected": el.get("selected"),
            }
        )
    return {
        "ok": True,
        "window_title": str(res.get("window_title") or ""),
        "total_scanned": int(res.get("total_scanned") or 0),
        "elements": cleaned,
        "uia_ms": res.get("uia_ms", 0.0),
    }


def format_elements_block(elements: list[dict[str, Any]], *, max_items: int = 55) -> str:
    """Format interactive UIA elements compactly for LLM / multimodal grounding."""
    lines: list[str] = []
    for el in elements[:max_items]:
        state_bits: list[str] = []
        if el.get("toggle"):
            state_bits.append(f"toggle={el['toggle']}")
        if el.get("selected") is True:
            state_bits.append("selected")
        st = f" ({', '.join(state_bits)})" if state_bits else ""
        lines.append(
            f"[{el['id']}] {el['control']} \"{el['label']}\"{st} @ ({int(round(el['x']))},{int(round(el['y']))})"
        )
    return "\n".join(lines)


def element_state_at(x: float, y: float, *, timeout_s: float = 2.0) -> dict[str, Any]:
    """Read live UIA label/toggle/selection state at screen coordinates (x, y)."""
    if sys.platform != "win32":
        return {"ok": False, "found": False}
    res = _SHARED_WORKER.request({"op": "point", "x": float(x), "y": float(y)}, timeout_s=timeout_s)
    if not res.get("ok") or not res.get("found"):
        return {"ok": bool(res.get("ok")), "found": False, "uia_ms": res.get("uia_ms", 0.0)}
    return {
        "ok": True,
        "found": True,
        "label": str(res.get("label") or "")[:120],
        "control": str(res.get("control") or ""),
        "toggle": str(res.get("toggle") or ""),
        "selected": res.get("selected"),
        "uia_ms": res.get("uia_ms", 0.0),
    }


def diff_element_state(before: dict[str, Any] | None, after: dict[str, Any] | None) -> tuple[bool | None, str]:
    """Compare before/after UIA element states. Returns (changed, note)."""
    if not before or not after or not before.get("found") or not after.get("found"):
        return None, ""
    changes: list[str] = []
    if before.get("label") != after.get("label") and (before.get("label") or after.get("label")):
        changes.append(f"label {before.get('label')!r} -> {after.get('label')!r}")
    if before.get("toggle") != after.get("toggle") and (before.get("toggle") or after.get("toggle")):
        changes.append(f"toggle {before.get('toggle') or 'none'} -> {after.get('toggle') or 'none'}")
    if before.get("selected") != after.get("selected"):
        changes.append(f"selected {before.get('selected')} -> {after.get('selected')}")
    if changes:
        return True, "; ".join(changes)
    return False, f"control state unchanged ({after.get('label')!r})"


def read_window_text(hwnd: int = 0, *, max_chars: int = 2400, timeout_s: float = 4.5) -> dict[str, Any]:
    """Read visible non-password text from any Windows window via the warm UIA worker.

    Marked `untrusted_data=True` so callers fence external text as data only.
    """
    if sys.platform != "win32":
        return {"ok": False, "text": "", "window_title": "", "truncated": False, "untrusted_data": True}
    res = _SHARED_WORKER.request(
        {"op": "text", "hwnd": int(hwnd or 0), "max_chars": max(200, min(6000, int(max_chars)))},
        timeout_s=timeout_s,
    )
    if not res.get("ok"):
        return {
            "ok": False,
            "text": "",
            "window_title": "",
            "truncated": False,
            "untrusted_data": True,
            "error": str(res.get("error") or "UIA text read failed"),
            "uia_ms": res.get("uia_ms", 0.0),
        }
    return {
        "ok": True,
        "window_title": str(res.get("window_title") or ""),
        "text": str(res.get("text") or ""),
        "truncated": bool(res.get("truncated")),
        "untrusted_data": True,
        "uia_ms": res.get("uia_ms", 0.0),
    }


def find_uia_element(target: str, *, hwnd: int = 0, timeout_s: float = 4.0) -> dict[str, Any]:
    """Locate a visible interactive UI element by Name using the warm resident UIA worker."""
    if sys.platform != "win32":
        return {"ok": False, "found": False, "error": "UIA only available on Windows"}
    q = (target or "").strip()
    if not q:
        return {"ok": False, "found": False, "error": "empty target"}
    res = _SHARED_WORKER.request(
        {"op": "find", "target": q, "hwnd": int(hwnd or 0)},
        timeout_s=timeout_s,
    )
    if not res.get("ok"):
        return {"ok": False, "found": False, "error": str(res.get("error") or ""), "uia_ms": res.get("uia_ms", 0.0)}
    if not res.get("found"):
        return {"ok": True, "found": False, "uia_ms": res.get("uia_ms", 0.0)}
    return {
        "ok": True,
        "found": True,
        "source": "uia",
        "label": str(res.get("label") or q)[:120],
        "control": str(res.get("control") or ""),
        "toggle": str(res.get("toggle") or ""),
        "selected": res.get("selected"),
        "x": float(res["x"]),
        "y": float(res["y"]),
        "confidence": float(res.get("confidence", 0.95)),
        "uia_ms": res.get("uia_ms", 0.0),
    }
