@echo off
chcp 65001 >nul
cd /d "%~dp0"
if exist "dist\GProCopilotWin.exe" (
    start "" "dist\GProCopilotWin.exe"
) else (
    python main.py
)
