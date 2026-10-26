@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

rem ================================================================
rem  Pick which wheel button triggers the voice assistant.
rem  Writes ptt.txt; start-all.cmd reads it automatically.
rem  No JoyToKey, no F13, no keyboard mapping needed.
rem ================================================================

set "PY="
where python >nul 2>nul
if %errorlevel% equ 0 set "PY=python"
if not defined PY (
  py -3 -c "import sys" >nul 2>nul
  if %errorlevel% equ 0 set "PY=py -3"
)
if not defined PY (
  echo [X] No working Python found.
  pause
  exit /b 1
)

echo.
echo ============================================================
echo   PICK THE TALK BUTTON
echo ------------------------------------------------------------
echo   1. Press one button on your wheel (a spare one, e.g. S1).
echo   2. It gets written to ptt.txt.
echo   3. Restart: stop-all.cmd  then  start-all.cmd
echo.
echo   Press Ctrl+C here to cancel.
echo ============================================================
echo.

rem -u: without it, Python block-buffers when the output is piped and you
rem see nothing until it exits - looks like the script is broken.
%PY% -u "%~dp0wheel.py" --pick

echo.
echo ------------------------------------------------------------
if not exist "ptt.txt" goto nosave
set /p BTN=<ptt.txt
echo   saved: button %BTN%
goto saved
:nosave
echo   nothing saved.
:saved
echo.
echo   now restart the services:
echo     double click  stop-all.cmd
echo     double click  start-all.cmd
echo ------------------------------------------------------------
echo.
pause
