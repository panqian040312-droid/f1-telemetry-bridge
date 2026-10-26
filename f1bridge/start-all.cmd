@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion
cd /d "%~dp0"

rem ================================================================
rem  ONE CLICK -> the F1 console window opens.
rem
rem  The console (panel.py) owns everything:
rem     AI gateway :8098 / telemetry bridge :8765 / voice assistant
rem  They are its child processes, so closing the window can either
rem  stop them or leave them running (it asks).
rem
rem  Needs a Python WITH tkinter. This machine has tk in
rem  E:\Programs\Python312 ; the .venv (3.13) does NOT have it.
rem  We probe for one instead of trusting PATH.
rem ================================================================

set "UI="
call :try_ui "E:\Programs\Python312\pythonw.exe"
call :try_ui "%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe"
call :try_ui "%LOCALAPPDATA%\Programs\Python\Python311\pythonw.exe"
call :try_ui "%ProgramFiles%\Python312\pythonw.exe"
call :try_ui "%ProgramFiles%\Python311\pythonw.exe"
for /f "delims=" %%i in ('where pythonw 2^>nul') do call :try_ui "%%i"

if not defined UI goto no_ui

echo.
echo   opening F1 console ...
echo.
start "" "%UI%" "%~dp0panel.py"
exit /b 0

:no_ui
echo.
echo   [X] No Python with tkinter found.
echo       Tried the usual install paths and PATH.
echo.
echo   Install the official Python from python.org (tkinter is included),
echo   or run this from a terminal to see the raw error.
echo.
pause
exit /b 0

rem ------------------------------------------------------------------
:try_ui
if defined UI exit /b 0
if not exist "%~1" exit /b 0
"%~1" -c "import tkinter" >nul 2>nul
if not errorlevel 1 set "UI=%~1"
exit /b 0
