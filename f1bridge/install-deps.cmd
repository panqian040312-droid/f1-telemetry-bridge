@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

rem Install faster-whisper + sounddevice + numpy into .venv.
rem Uses uv when available (about 30 seconds instead of looking hung for minutes),
rem and a China mirror, because plain PyPI is slow from here.

set "MIRROR=https://pypi.tuna.tsinghua.edu.cn/simple"

set "UV="
where uv >nul 2>nul && set "UV=uv"
if not defined UV (
  if exist "E:\Programs\Python312\Scripts\uv.exe" set "UV=E:\Programs\Python312\Scripts\uv.exe"
)

set "PY="
where python >nul 2>nul && set "PY=python"
if not defined PY (
  py -3 -c "import sys" >nul 2>nul && set "PY=py -3"
)

echo ============================================================
if defined UV (
  echo  Installer: uv  ^(fast^)
) else (
  echo  Installer: pip ^(slower, please wait^)
)
echo  Mirror: %MIRROR%
echo ============================================================
echo.

if not exist ".venv\Scripts\python.exe" (
  echo [1/3] creating .venv ...
  if defined UV (
    "%UV%" venv ".venv"
  ) else (
    %PY% -m venv .venv
  )
  if errorlevel 1 (
    echo [ERROR] could not create .venv
    pause
    exit /b 1
  )
) else (
  echo [1/3] .venv already exists
)

echo [2/3] installing packages ...
if defined UV (
  "%UV%" pip install --python ".venv\Scripts\python.exe" faster-whisper sounddevice numpy sherpa-onnx --index-url %MIRROR%
) else (
  ".venv\Scripts\python.exe" -m pip install -U pip
  ".venv\Scripts\python.exe" -m pip install faster-whisper sounddevice numpy sherpa-onnx -i %MIRROR%
)
if errorlevel 1 (
  echo.
  echo [ERROR] install failed. Check network, then run this script again.
  pause
  exit /b 1
)

echo [3/3] verifying ...
".venv\Scripts\python.exe" -c "import numpy, sounddevice, faster_whisper; print('all imports ok')"
if errorlevel 1 (
  echo [ERROR] verification failed
  pause
  exit /b 1
)

echo.
echo ============================================================
echo  Done. Next:
echo    1. list microphones  .venv\Scripts\python listen.py --list-devices
echo    2. test the mic      .venv\Scripts\python listen.py --mic-test --device N
echo    3. wake word test    .venv\Scripts\python listen.py --test-stt
echo    4. run everything    start-all.cmd
echo ============================================================
pause
