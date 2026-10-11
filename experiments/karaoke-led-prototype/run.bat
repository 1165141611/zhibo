@echo off
setlocal
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
  set "PYTHON=%CD%\.venv\Scripts\python.exe"
) else (
  set "PYTHON=C:\Users\11651\AppData\Local\Programs\Python\Python313\python.exe"
)
if not defined KARAOKE_LED_PORT set "KARAOKE_LED_PORT=8770"
start "" powershell -NoProfile -WindowStyle Hidden -Command "Start-Sleep -Milliseconds 1200; Start-Process 'http://127.0.0.1:%KARAOKE_LED_PORT%/'"
"%PYTHON%" server.py
