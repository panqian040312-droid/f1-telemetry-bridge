@echo off
setlocal
cd /d "%~dp0"

set PY=python
%PY% -c "import sys" >nul 2>nul
if errorlevel 1 (
  set PY=py -3
  %PY% -c "import sys" >nul 2>nul
  if errorlevel 1 (
    echo Python not found. Install Python 3 and try again.
    pause
    exit /b 1
  )
)

%PY% check-index.py --out index-check-result.txt %*
echo.
echo Done. Code was NOT changed. A report was saved to index-check-result.txt
pause
