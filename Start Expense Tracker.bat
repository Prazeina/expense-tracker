@echo off
cd /d "%~dp0" || exit /b 1
if not exist ".venv\Scripts\python.exe" (
    echo Complete the Python setup in README.md first.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" start.py %*
if errorlevel 1 pause
