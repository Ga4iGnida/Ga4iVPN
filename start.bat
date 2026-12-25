@echo off
setlocal
cd /d "%~dp0"
set "PY=%LocalAppData%\Programs\Python\Python312\python.exe"
if not exist "%PY%" set "PY=python.exe"
echo Ga4iVPN - Starting desktop client...
"%PY%" launcher.py
if errorlevel 1 pause
