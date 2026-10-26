@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

rem Runs the Whisper voice front end using the .venv interpreter.
rem Pass through args like:  start-listen.cmd --device 3

if not exist ".venv\Scripts\python.exe" (
  echo.
  echo [ERROR] .venv not found.
  echo Double click install-deps.cmd first.
  echo.
  pause
  exit /b 1
)

echo Starting Whisper voice front end ...
echo First run downloads the speech model, it can take a few minutes.
echo.
".venv\Scripts\python.exe" "%~dp0listen.py" %*

echo.
pause
