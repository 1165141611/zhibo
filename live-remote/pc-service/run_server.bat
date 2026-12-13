@echo off
cd /d "%~dp0"
setlocal
title Live Remote Server
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" server.py
) else if defined VIRTUAL_ENV (
    "%VIRTUAL_ENV%\Scripts\python.exe" server.py
) else (
    where py.exe >nul 2>nul
    if errorlevel 1 (python server.py) else (py -3 server.py)
)
echo.
echo Server stopped. Press any key to close this window.
pause >nul
