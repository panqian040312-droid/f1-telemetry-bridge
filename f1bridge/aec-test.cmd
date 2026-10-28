@echo off
rem ============================================================
rem  Echo cancellation test bench (web UI)
rem
rem  Everything is in English on purpose: .cmd files are read
rem  with the system code page (GBK), so UTF-8 Chinese turns
rem  into garbage and gets executed as commands.
rem ============================================================
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
  echo.
  echo [ERROR] .venv not found. Run install-deps.cmd first.
  echo.
  pause
  exit /b 1
)

.venv\Scripts\python.exe aec_test.py %*

echo.
echo Server stopped.
pause
