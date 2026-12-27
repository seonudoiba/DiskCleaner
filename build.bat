@echo off
rem Builds Disk Cleaner from source (needs Rust and the Visual Studio C++ Build Tools).
rem   dist\DiskCleaner.exe                   one file you can copy anywhere
rem   dist\DiskCleaner-windows-x64.zip       the same exe with README and LICENSE, zipped
rem Pass --no-pause to run it without waiting for a key at the end.
cd /d "%~dp0"
where cargo >nul 2>nul || (echo Rust is not installed. Get it from https://rustup.rs & goto :fail)
cargo build --release --manifest-path src-tauri\Cargo.toml || goto :fail
if not exist dist mkdir dist
copy /y src-tauri\target\release\DiskCleaner.exe dist\DiskCleaner.exe >nul || goto :fail
set STAGE=dist\zip\DiskCleaner
if exist dist\zip rmdir /s /q dist\zip
mkdir "%STAGE%"
copy /y dist\DiskCleaner.exe "%STAGE%\" >nul
copy /y README.md "%STAGE%\README.md" >nul
copy /y LICENSE "%STAGE%\LICENSE.txt" >nul
if exist dist\DiskCleaner-windows-x64.zip del dist\DiskCleaner-windows-x64.zip
powershell -NoProfile -Command "Compress-Archive -Path 'dist\zip\DiskCleaner' -DestinationPath 'dist\DiskCleaner-windows-x64.zip'" || goto :fail
rmdir /s /q dist\zip
echo.
echo Done:
echo   %~dp0dist\DiskCleaner.exe
echo   %~dp0dist\DiskCleaner-windows-x64.zip
if /i not "%~1"=="--no-pause" (explorer "%~dp0dist" & pause)
exit /b 0
:fail
echo Build failed. See the messages above.
if /i not "%~1"=="--no-pause" pause
exit /b 1
