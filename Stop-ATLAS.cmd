@echo off
title Stop ATLAS
powershell -NoProfile -NonInteractive -Command "Get-Process python,pythonw -ErrorAction SilentlyContinue | Where-Object { (Get-CimInstance Win32_Process -Filter \"ProcessId=$($_.Id)\").CommandLine -match 'freefall\.desktop' } | Stop-Process -Force -ErrorAction SilentlyContinue; Write-Host 'ATLAS stopped.'"
timeout /t 2 >nul
