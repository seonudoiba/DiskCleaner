@echo off
rem Runs Disk Cleaner with Python (no build needed).
cd /d "%~dp0"
where py >nul 2>nul && (start "" pyw DiskCleaner.py & exit /b)
where pythonw >nul 2>nul && (start "" pythonw DiskCleaner.py & exit /b)
echo Python was not found. Install it from https://www.python.org/downloads/windows/
echo (tick "Add python.exe to PATH" during setup), then run this file again.
pause
