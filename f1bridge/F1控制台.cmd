@echo off
chcp 65001 >nul
setlocal
rem 切到本脚本所在目录 —— 不写死盘符，换机器 / 挪目录都还能用
cd /d "%~dp0"

rem ==================================================================
rem  F1 25 console launcher.
rem    - not running  -> opens the console
rem    - already open -> brings the window back (no second copy)
rem    - failed       -> says so and shows the log, instead of vanishing
rem ==================================================================

echo.
call start-all.cmd

rem wait until a live panel process exists (max ~6 seconds).
rem Just checking that the pid FILE exists is not enough: a stale file from a
rem crashed run would make us report success when nothing is running.
rem NOTE: every Windows tool here is called by full path on purpose. If Git's
rem bin folder is on PATH (this machine has it), bare "find" is Git's find and
rem it would scan the disk instead of searching text.
set /a n=0
:wait
set "PID="
if exist "run\panel.pid" set /p PID=<"run\panel.pid"
if not defined PID goto tick
%SystemRoot%\System32\tasklist.exe /FI "PID eq %PID%" /NH 2>nul | %SystemRoot%\System32\findstr.exe /C:"%PID%" >nul && goto ok
:tick
set /a n+=1
if %n% GEQ 12 goto fail
%SystemRoot%\System32\ping.exe -n 1 -w 500 127.0.0.1 >nul
goto wait

:ok
echo.
echo   console opened. Look for it in the taskbar or the tray (bottom right).
echo   X button only hides it to the tray. To really quit: tray - Exit.
ping -n 3 127.0.0.1 >nul
exit /b 0

:fail
echo.
echo   [X] console did not start.
echo.
set "LAST="
for /f "delims=" %%f in ('dir /b /o-d "logs\panel_*.log" 2^>nul') do (
    if not defined LAST set "LAST=logs\%%f"
)
if not defined LAST goto nolog
echo   latest log %LAST% :
echo   ------------------------------------------------------
more "%LAST%"
echo   ------------------------------------------------------
pause
exit /b 1

:nolog
echo   no log was created, so Python never even ran.
echo   Run start-all.cmd inside this folder to see the raw error:
echo     %~dp0
echo.
pause
exit /b 1
