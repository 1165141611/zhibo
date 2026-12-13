@echo off
setlocal
cd /d "%~dp0"
if exist ".mate-venv\Scripts\python.exe" (
    ".mate-venv\Scripts\python.exe" -X utf8 mate_monitor.py --web %*
) else if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -X utf8 mate_monitor.py --web %*
) else (
    py -3 -X utf8 mate_monitor.py --web %*
)
if errorlevel 1 pause
