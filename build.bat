@echo off
rem Builds dist\DiskCleaner.exe (a single file you can copy anywhere).
cd /d "%~dp0"
set PY=py
where py >nul 2>nul || set PY=python
%PY% -m pip install --upgrade pyinstaller -r requirements.txt || goto :fail
%PY% -m PyInstaller --noconfirm --onefile --windowed --name DiskCleaner ^
  --icon assets\DiskCleaner.ico ^
  --add-data "ui;ui" ^
  --add-data "assets\DiskCleaner.ico;assets" ^
  DiskCleaner.py || goto :fail
echo.
echo Done: %~dp0dist\DiskCleaner.exe
explorer "%~dp0dist"
pause
exit /b 0
:fail
echo Build failed. See the messages above.
pause
exit /b 1
