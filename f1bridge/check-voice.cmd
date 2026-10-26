@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion
cd /d "%~dp0"
set "F1_LAUNCHED=1"

rem One-click test: lists speech components, speaks a test line, checks the bridge.
rem Keep this file pure ASCII - cmd mangles non-ASCII content.

set "PYEXE="
python -c "import sys" >nul 2>nul
if !errorlevel! equ 0 set "PYEXE=python"
if not defined PYEXE (
  py -3 -c "import sys" >nul 2>nul
  if !errorlevel! equ 0 set "PYEXE=py -3"
)
if not defined PYEXE (
  echo [ERROR] No working Python found. Try: python voice.py --selftest
  pause
  exit /b 1
)

echo Using: !PYEXE!
echo.
!PYEXE! voice.py --selftest %*

echo.
pause
