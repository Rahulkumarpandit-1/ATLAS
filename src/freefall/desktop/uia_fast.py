"""Fast Windows UI Automation (UIA) element lookup with zero extra Python deps.

Queries the currently focused foreground window via Windows built-in
`UIAutomationClient` (.NET) so clicking named buttons, tabs, menu items, or
input fields takes a fraction of the time of screenshot + Vision grounding,
and uses zero cloud API quota.

Falls back cleanly (`found: False`) whenever an app is canvas-rendered or
does not expose the element via UIA — in which case `AgentCore` uses Vision.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from typing import Any

# PowerShell snippet run with -EncodedCommand or -Command; safely passes target
# via env var `ATLAS_UIA_TARGET` so user text is NEVER interpolated into code.
_UIA_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
public static class WinFg {
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
}
"@
$target = ($env:ATLAS_UIA_TARGET + "").Trim().ToLower()
if (-not $target) { Write-Output '{"found":false}'; exit 0 }
$fg = [WinFg]::GetForegroundWindow()
if ($fg -eq [IntPtr]::Zero) { Write-Output '{"found":false}'; exit 0 }
$root = [System.Windows.Automation.AutomationElement]::FromHandle($fg)
if ($null -eq $root) { Write-Output '{"found":false}'; exit 0 }
$cond = [System.Windows.Automation.Condition]::TrueCondition
$els = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond)
$exact = $null
$partial = $null
$wantedTypes = @('Button','TabItem','MenuItem','ListItem','Hyperlink','Edit','ComboBox','CheckBox','RadioButton','Text')
for ($i = 0; $i -lt [Math]::Min($els.Count, 800); $i++) {
    $el = $els.Item($i)
    try {
        $name = ($el.Current.Name + "").Trim()
        if (-not $name) { continue }
        $low = $name.ToLower()
        $ct = $el.Current.ControlType.ProgrammaticName -replace '^ControlType\.', ''
        $rect = $el.Current.BoundingRectangle
        if ($rect.IsEmpty -or $rect.Width -lt 4 -or $rect.Height -lt 4) { continue }
        if ($low -eq $target -and ($wantedTypes -contains $ct)) {
            $exact = @{found=$true; label=$name; control=$ct; x=[math]::Round($rect.Left + $rect.Width/2,1); y=[math]::Round($rect.Top + $rect.Height/2,1)}
            break
        }
        if ($null -eq $partial -and $low.Contains($target) -and ($wantedTypes -contains $ct)) {
            $partial = @{found=$true; label=$name; control=$ct; x=[math]::Round($rect.Left + $rect.Width/2,1); y=[math]::Round($rect.Top + $rect.Height/2,1)}
        }
    } catch {}
}
if ($null -ne $exact) { $exact | ConvertTo-Json -Compress }
elseif ($null -ne $partial) { $partial | ConvertTo-Json -Compress }
else { Write-Output '{"found":false}' }
"""


def find_uia_element(target: str, *, timeout_s: float = 4.0) -> dict[str, Any]:
    """Locate a visible UI element by Name in the foreground Windows window via UIA."""
    if sys.platform != "win32":
        return {"ok": False, "found": False, "error": "UIA only available on Windows"}
    q = (target or "").strip()
    if not q:
        return {"ok": False, "found": False, "error": "empty target"}
    import os

    t0 = time.perf_counter()
    env = os.environ.copy()
    env["ATLAS_UIA_TARGET"] = q
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _UIA_SCRIPT],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            env=env,
            creationflags=flags,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "found": False, "error": "UIA lookup timed out", "uia_ms": round((time.perf_counter() - t0) * 1000, 1)}
    ms = round((time.perf_counter() - t0) * 1000, 1)
    if proc.returncode != 0 or not proc.stdout.strip():
        return {"ok": False, "found": False, "uia_ms": ms}
    try:
        data = json.loads(proc.stdout.strip().splitlines()[-1])
    except ValueError:
        return {"ok": False, "found": False, "uia_ms": ms}
    if not data.get("found"):
        return {"ok": True, "found": False, "uia_ms": ms}
    return {
        "ok": True,
        "found": True,
        "source": "uia",
        "label": str(data.get("label") or q)[:120],
        "control": str(data.get("control") or ""),
        "x": float(data["x"]),
        "y": float(data["y"]),
        "confidence": 0.98,
        "uia_ms": ms,
    }
