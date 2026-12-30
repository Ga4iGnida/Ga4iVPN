@echo off
setlocal
cd /d "%~dp0.." || exit /b 1
echo Ga4iVPN - Close the old version via the tray before upgrading.
"runtime\python.exe" -I -B "core\updater.py" %*
if errorlevel 1 pause
