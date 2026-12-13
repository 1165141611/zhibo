@echo off
chcp 65001 >nul
rem Heal loopMIDI virtual ports. Details in fix_loopmidi.py (same folder).
where py.exe >nul 2>nul
if errorlevel 1 (python "%~dp0fix_loopmidi.py") else (py -3 "%~dp0fix_loopmidi.py")
pause
