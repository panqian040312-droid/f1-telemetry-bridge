@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion
cd /d "%~dp0"

rem Run the bridge hidden in the notification area (no console window).
rem Needs pythonw.exe - it sits next to python.exe and starts without a console.

set "PYW="
where pythonw >nul 2>nul
if !errorlevel! equ 0 set "PYW=pythonw"
if not defined PYW (
  where pyw >nul 2>nul
  if !errorlevel! equ 0 set "PYW=pyw"
)

if not defined PYW (
  echo.
  echo [ERROR] pythonw.exe not found, cannot run in the background.
  echo Falling back to the normal launcher with a console window.
  echo.
  pause
  call "%~dp0start-bridge.cmd"
  exit /b 0
)

rem Record driving data unless --record was passed explicitly.
set "ARG=--tray %*"
if "!ARG:--record=!"=="!ARG!" set "ARG=!ARG! --record"

start "" !PYW! "%~dp0bridge.py" !ARG!
exit /b 0
