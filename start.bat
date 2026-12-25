@echo off
setlocal
cd /d "%~dp0"
if exist "runtime\pythonw.exe" (
    start "" "%~dp0runtime\pythonw.exe" "%~dp0launcher.py" %*
    exit /b
)
set "PY=%LocalAppData%\Programs\Python\Python312\python.exe"
if not exist "%PY%" set "PY=python.exe"
echo Ga4iVPN - Starting desktop client...
"%PY%" launcher.py %*
if errorlevel 1 pause
