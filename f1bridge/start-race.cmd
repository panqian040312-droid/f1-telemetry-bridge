@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion
cd /d "%~dp0"

rem Race mode: tray + recording + voice announcements.
rem The bridge will say lap times, fuel warnings, pit calls and RAIN warnings out loud,
rem so you can keep both hands on the wheel.

set "PYW="
where pythonw >nul 2>nul
if !errorlevel! equ 0 set "PYW=pythonw"
if not defined PYW (
  where pyw >nul 2>nul
  if !errorlevel! equ 0 set "PYW=pyw"
)
if not defined PYW (
  echo [ERROR] pythonw.exe not found.
  pause
  exit /b 1
)

set "ARG=--tray --voice %*"
if "!ARG:--record=!"=="!ARG!" set "ARG=!ARG! --record"

start "" !PYW! "%~dp0bridge.py" !ARG!
exit /b 0
