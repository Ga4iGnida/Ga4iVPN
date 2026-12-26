@echo off
setlocal
cd /d "%~dp0"
if exist "runtime\python.exe" (
  "runtime\python.exe" cli.py restore-internet
) else (
  python cli.py restore-internet
)
if errorlevel 1 (
  echo Cannot contact this installation. Exit Ga4iVPN via the tray.
  echo Restart Windows if the daemon is frozen. No permanent firewall rules are installed.
  pause
  exit /b 1
)
timeout /t 4 >nul
