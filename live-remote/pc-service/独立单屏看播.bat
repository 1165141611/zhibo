@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
if exist ".mate-venv\Scripts\python.exe" (
    ".mate-venv\Scripts\python.exe" -X utf8 mate_monitor.py --dy
) else if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -X utf8 mate_monitor.py --dy
) else (
    py -3 -X utf8 mate_monitor.py --dy
)
if errorlevel 1 pause
