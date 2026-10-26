@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion
cd /d "%~dp0"
set "F1_LAUNCHED=1"

rem Pick a Python that actually works.
rem On this machine the "py" launcher points to E:\Python312\python.exe which
rem does not exist, so try "python" first and fall back to "py".

set "PYEXE="
python -c "import sys" >nul 2>nul
if !errorlevel! equ 0 set "PYEXE=python"
if not defined PYEXE (
  py -3 -c "import sys" >nul 2>nul
  if !errorlevel! equ 0 set "PYEXE=py -3"
)
if not defined PYEXE (
  echo.
  echo [ERROR] No working Python found.
  echo.
  echo Open a terminal in this folder and run:  python bridge.py
  echo.
  echo If that fails too, your Python install needs repair:
  echo the "py" launcher points to E:\Python312\python.exe which does not exist,
  echo while Python actually lives in E:\Programs\Python312.
  echo.
  pause
  exit /b 1
)

echo Using: !PYEXE!
echo.

rem Record driving data by default (drive.py needs it for lockup / off-track analysis).
rem Skipped if the caller already passed --record explicitly.
set "ARG=%*"
if "!ARG:--record=!"=="!ARG!" set "ARG=!ARG! --record"

!PYEXE! bridge.py !ARG!

echo.
pause
