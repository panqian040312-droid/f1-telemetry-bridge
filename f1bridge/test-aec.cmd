@echo off
rem ============================================================
rem  DEPRECATED - kept so old shortcuts still work.
rem  Now it just opens the web UI. Use aec-test.cmd instead.
rem
rem  English-only on purpose: cmd.exe parses .cmd files with the
rem  system code page (GBK here). UTF-8 Chinese becomes garbage
rem  and gets executed as commands. That is exactly what broke
rem  the previous version of this file.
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
pause
