@echo off
rem Runs Disk Cleaner with Python (no build needed).
cd /d "%~dp0"
set PY=
where py >nul 2>nul && set PY=py
if not defined PY where python >nul 2>nul && set PY=python
if not defined PY (
  echo Python was not found. Install it from https://www.python.org/downloads/windows/
  echo ^(tick "Add python.exe to PATH" during setup^), then run this file again.
  pause
  exit /b 1
)
%PY% -c "import webview" 2>nul || %PY% -m pip install -r requirements.txt
start "" %PY%w DiskCleaner.py 2>nul || %PY% DiskCleaner.py
