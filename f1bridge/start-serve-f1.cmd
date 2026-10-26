@echo off
setlocal

rem ---- 工作目录隔离到 run\ai（空目录）--------------------------------
rem 不隔离的话 AI 进程的 cwd 就是 f1bridge，靠 Read 工具它能看见
rem apikey.txt（API 密钥）、garage.db、全部日志和源码。
rem 虽然已经限了 --tools "Read" + --permission-mode plan（改不了东西），
rem 但没理由让它看得到。
rem 它回答问题需要的信息全在 prompt 里（context.build() 生成的遥测情报），
rem 不需要读任何文件，所以空目录不影响功能。
rem 下面所有路径都是绝对的（%~dp0apikey.txt、ENTRY、settings.json），不受影响。
if not exist "%~dp0run\ai" mkdir "%~dp0run\ai"
cd /d "%~dp0run\ai"
title F1 voice brain  -  codebuddy serve :8098

rem ---------------------------------------------------------------
rem  A DEDICATED codebuddy gateway for the F1 voice assistant.
rem  Runs on its own port, with its own password, its own session id
rem  and its own API key file. It does NOT touch the QQ bot gateway
rem  on 8099 - the two can run at the same time.
rem ---------------------------------------------------------------

set "ENTRY=E:\workbody\tools\codebuddy-cli\node_modules\@tencent-ai\codebuddy-code\dist\codebuddy.js"
set "PORT=8098"
set "MODEL=deepseek-v4.1-flash"

rem Own password - the QQ bot uses wbtest-2026 on 8099, we use this on 8098.
set "GATEWAY_PASSWORD=f1voice-2026"
set "CODEBUDDY_GATEWAY_PASSWORD=%GATEWAY_PASSWORD%"

rem Own API key file. Put your key on the first line of this file.
rem It is read at runtime, so the secret never lives inside this script.
set "KEYFILE=%~dp0apikey.txt"
set "CODEBUDDY_API_KEY="
if exist "%KEYFILE%" (
  set /p CODEBUDDY_API_KEY=<"%KEYFILE%"
  if not defined CODEBUDDY_API_KEY (
    echo  [!] Key file is EMPTY: %KEYFILE%
    echo      Open it with Notepad and paste your key on the FIRST line.
    echo      Then run check-apikey.cmd to verify the format.
    echo.
    if not defined WB_NOPAUSE pause
    exit /b 1
  )
  echo  Access key : loaded from %KEYFILE%
) else (
  echo  [!] Key file not found: %KEYFILE%
  echo      Create it and put your API key on the first line.
  echo.
  if not defined WB_NOPAUSE pause
  exit /b 1
)

rem For pure question answering the model needs no file tools at all.
rem "Read" is the only one allowed, so it can never modify anything.
set "TOOL_WHITELIST=Read"
set "PERMISSION_MODE=plan"

rem ---- locate a working node (PATH is not trusted here) ----------
set "NODE="
call :try "E:\Programs\Node.js\node.exe"
call :try "%LOCALAPPDATA%\Programs\nodejs\node.exe"
call :try "%ProgramFiles%\nodejs\node.exe"
call :try "%USERPROFILE%\.workbuddy\binaries\node\versions\22.22.2-6\node.exe"
call :try "%USERPROFILE%\.workbuddy\binaries\node\versions\24.19.0\node.exe"
if not defined NODE call :trybare node
if not defined NODE (
  echo [X] No working Node.js found.
  if not defined WB_NOPAUSE pause
  exit /b 1
)

if not exist "%ENTRY%" (
  echo [X] codebuddy entry not found:
  echo     %ENTRY%
  if not defined WB_NOPAUSE pause
  exit /b 1
)

echo.
echo  Work dir   : %CD%
echo  ============================================================
echo   F1 voice brain (separate from the QQ bot)
echo   port      %PORT%
echo   model     %MODEL%
echo   password  %GATEWAY_PASSWORD%
echo   session   f1voice
echo   tools     %TOOL_WHITELIST% only
echo  ============================================================
echo.
echo  Keep this window OPEN. Then start start-all.cmd.
echo.

"%NODE%" "%ENTRY%" --serve --port %PORT% --session-id f1voice --model %MODEL% ^
  --permission-mode %PERMISSION_MODE% --tools "%TOOL_WHITELIST%"

echo.
echo [gateway exited]
if not defined WB_NOPAUSE pause
exit /b 0

:try
if exist "%~1" if not defined NODE set "NODE=%~1"
exit /b 0

:trybare
if not defined NODE for /f "delims=" %%i in ('where %~1 2^>nul') do if not defined NODE set "NODE=%%i"
exit /b 0
