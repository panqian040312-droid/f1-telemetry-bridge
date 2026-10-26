@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion
cd /d "%~dp0"

rem ================================================================
rem  Background mode means no window to look at.
rem  This shows the tail of the newest log of each service.
rem ================================================================

echo.
echo ============================================================
echo   latest logs
echo ============================================================

call :show gateway
call :show voice
call :show bridge

echo.
echo ------------------------------------------------------------
echo   full files are in  logs\
echo   a voice log with no [heard] line means the mic never fired.
echo ------------------------------------------------------------
echo.
pause
exit /b 0

:show
set "KIND=%~1"
set "NEWEST="
for /f "delims=" %%f in ('dir /b /o-d "logs\%KIND%_*.log" 2^>nul') do (
  if not defined NEWEST set "NEWEST=%%f"
)
echo.
if not defined NEWEST (
  echo --- %KIND% : no log yet
  exit /b 0
)
echo --- %KIND% : %NEWEST%
echo.
powershell -NoProfile -Command "Get-Content -Path 'logs\%NEWEST%' -Tail 25 -Encoding UTF8" 2>nul
if %errorlevel% neq 0 (
  rem powershell missing / blocked: plain type fallback
  type "logs\%NEWEST%"
)
exit /b 0
