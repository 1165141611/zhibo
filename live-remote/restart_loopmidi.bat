@echo off
chcp 65001 >nul
rem Heal loopMIDI virtual ports. Details in fix_loopmidi.py (same folder).
"C:\Users\11651\AppData\Local\Programs\Python\Python313\python.exe" "%~dp0fix_loopmidi.py"
pause
