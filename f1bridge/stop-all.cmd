@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion
cd /d "%~dp0"

rem ================================================================
rem  Ask sup.py to shut everything down, then make sure it happened.
rem  The flag file lets it stop children in a clean order
rem  (bridge flushes its recording file first).
rem ================================================================

echo.
echo   stopping F1 services ...
echo.

if not exist "run" mkdir "run"

if not exist "run\sup.pid" (
  echo   nothing was running under sup.pid
  echo.
  goto report
)

echo. > "run\stop.flag"

rem give it up to 12s (it waits a few seconds for children to die)
set /a LEFT=12
:wait
if not exist "run\sup.pid" goto settled
set /a LEFT-=1
if !LEFT! leq 0 goto force
ping -n 2 127.0.0.1 >nul
goto wait

:force
echo   supervisor did not exit in 12s - killing the process tree
set /p SUPPID=<"run\sup.pid"
taskkill /PID !SUPPID! /T /F >nul 2>nul
del "run\sup.pid" >nul 2>nul
del "run\status.txt" >nul 2>nul

:settled
rem the supervisor removes its pid file a split second after the children
rem are killed - a port can still show LISTENING for a moment. let it settle.
ping -n 3 127.0.0.1 >nul

:report
echo.
call :port_state 8098
call :port_state 8765
echo.
echo ------------------------------------------------------------
echo   :8765 is the telemetry bridge. If it is still up, that copy
echo   was NOT started by sup (you probably launched it yourself
echo   earlier), and sup never kills processes it did not start.
echo   To stop it: right click the tray icon -^> Quit.
echo ------------------------------------------------------------
echo.
echo done. You can close this window.
ping -n 4 127.0.0.1 >nul
exit /b 0

rem ------------------------------------------------------------------
:port_state
setlocal
set "PTS=%~1"
set /a TRY=3
:ps_loop
netstat -ano | findstr /C:":%PTS% " | findstr /C:"LISTENING" >nul
if %errorlevel% neq 0 (
  echo   :%PTS%  free
  endlocal & exit /b 0
)
set /a TRY-=1
if %TRY% leq 0 (
  echo   :%PTS%  STILL LISTENING - check Task Manager
  endlocal & exit /b 0
)
ping -n 2 127.0.0.1 >nul
goto ps_loop
