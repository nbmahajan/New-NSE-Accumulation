@echo off
cd /d "%~dp0"
set "NSE_PYTHON=C:\Users\HP\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe"
if exist "%NSE_PYTHON%" (
  "%NSE_PYTHON%" app.py
) else (
  py -3 app.py
)
if errorlevel 1 (
  echo.
  echo Could not start. Ensure Python 3.10 or newer is installed, or close an already-running dashboard.
  pause
)
