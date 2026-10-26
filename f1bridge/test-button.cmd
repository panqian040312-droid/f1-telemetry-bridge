@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

rem ================================================================
rem  Test the talk button WITHOUT the game.
rem  Reads ptt.txt, then starts the voice assistant in button mode.
rem  Press the button, say something, listen for the answer.
rem  Ctrl+C here to stop.
rem ================================================================

if not exist "ptt.txt" (
  echo.
  echo   [X] ptt.txt not found - no talk button configured yet.
  echo       Double click pick-button.cmd first.
  echo.
  pause
  exit /b 1
)

set "BTN="
set /p BTN=<ptt.txt
if not defined BTN (
  echo   [X] ptt.txt is empty. Run pick-button.cmd again.
  pause
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  echo.
  echo   [X] .venv not found. Double click install-deps.cmd first.
  echo.
  pause
  exit /b 1
)

echo.
echo ============================================================
echo   BUTTON TEST  (no game needed)
echo ------------------------------------------------------------
echo   button     %BTN%   (from ptt.txt)
echo.
echo   What to do:
echo     1. press that button once   -^> you hear a short beep
echo     2. say something, e.g. "how much fuel"
echo     3. stop talking and wait 1 second
echo     4. it prints what it heard, then answers out loud
echo.
echo   Out of the game there is no telemetry, so the answer will
echo   be "cannot read telemetry" - that is EXPECTED. What matters
echo   is: beep -^> [heard] line -^> voice.
echo.
echo   Ctrl+C to stop.
echo ============================================================
echo.

".venv\Scripts\python.exe" -u listen.py --ptt-button %BTN%

echo.
echo [test finished]
pause
