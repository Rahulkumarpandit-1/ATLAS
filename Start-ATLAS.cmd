@echo off
title ATLAS — Freefall Personal Assistant
set "SCRIPT_DIR=%~dp0"
set "FREEFALL_WINDOWS_BIN=D:\dev\ft\release\freefall-windows.exe"
set "FREEFALL_MODELS_DIR=D:\dev\freefall-models"
if not exist "%SCRIPT_DIR%.venv\Scripts\pythonw.exe" (
    echo ERROR: Python virtual environment not found at .venv\Scripts\pythonw.exe
    pause
    exit /b 1
)
powershell -NoProfile -NonInteractive -Command "Get-Process python,pythonw -ErrorAction SilentlyContinue | Where-Object { (Get-CimInstance Win32_Process -Filter \"ProcessId=$($_.Id)\").CommandLine -match 'freefall\.desktop' } | Stop-Process -Force -ErrorAction SilentlyContinue"
start "" /D "%SCRIPT_DIR%" "%SCRIPT_DIR%.venv\Scripts\pythonw.exe" -m freefall.desktop --port 8788
exit /b 0
