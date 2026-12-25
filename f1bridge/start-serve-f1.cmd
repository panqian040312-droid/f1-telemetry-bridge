@echo off
setlocal

rem ---- work dir isolation: run\ai (empty) --------------------------
rem Keep the AI process cwd out of f1bridge so its Read tool cannot see
rem apikey.txt, garage.db, logs or source. All paths below are absolute.
if not exist "%~dp0run\ai" mkdir "%~dp0run\ai"
cd /d "%~dp0run\ai"
title F1 voice brain  -  codebuddy serve :8098

rem ---------------------------------------------------------------
rem  A DEDICATED codebuddy gateway for the F1 voice assistant.
rem  Uses the signed-in account in this Windows profile (~/.codebuddy).
rem  2026-12-26: verified --serve + /api/v1/runs works with login state,
rem  ~2-3 s per answer. Do NOT pass CODEBUDDY_API_KEY here: the access
rem  key from apikey.txt is only for ai_direct.py; the CLI treated it as
rem  a custom token and answered 401. apikey.txt is not needed by CLI.
rem ---------------------------------------------------------------

set "ENTRY=E:\workbody\tools\codebuddy-cli\node_modules\@tencent-ai\codebuddy-code\dist\codebuddy.js"
set "PORT=8098"
set "MODEL=deepseek-v4.1-flash"

rem Own password - the QQ bot uses wbtest-2026 on 8099, we use this on 8098.
set "GATEWAY_PASSWORD=f1voice-2026"
set "CODEBUDDY_GATEWAY_PASSWORD=%GATEWAY_PASSWORD%"

rem Force login-state auth: no API key / auth token / host MCP config.
set "CODEBUDDY_API_KEY="
set "CODEBUDDY_AUTH_TOKEN="
set "CODEBUDDY_MCP_CONFIG="

rem 2026-12-26: read-only MCP tools (mcp_tools.py) instead of plan+Read.
rem Built-in tools are ALL disabled (--tools ""), so the model can only call
rem the MCP tools listed in run\ai\mcp_f1.json (telemetry read-only).
rem Two verified requirements: CODEBUDDY_DEFER_TOOL_LOADING=0 (else MCP tools
rem hide behind ToolSearch), and NOT plan mode (Plan agent gets no MCP).
set "CODEBUDDY_DEFER_TOOL_LOADING=0"
set "MCP_CFG=%~dp0run\ai\mcp_f1.json"
python "%~dp0mcp_tools.py" --write-config "%MCP_CFG%" >nul 2>&1
set "TOOL_WHITELIST=Read only (fallback)"
set "PERMISSION_MODE=plan"
if exist "%MCP_CFG%" set "TOOL_WHITELIST=MCP f1tools only, no builtin tools"
if exist "%MCP_CFG%" set "PERMISSION_MODE=dontAsk"

rem ---- locate a working node (PATH is not trusted here) ----------
set "NODE="
call :try "E:\Programs\Node.js\node.exe"
call :try "%LOCALAPPDATA%\Programs\nodejs\node.exe"
call :try "%ProgramFiles%\nodejs\node.exe"
for /d %%d in ("%USERPROFILE%\.workbuddy\binaries\node\versions\*") do call :try "%%d\node.exe"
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
echo   auth      Windows login state (no API key)
echo   mode      %PERMISSION_MODE%
echo   tools     %TOOL_WHITELIST%
echo  ============================================================
echo.
echo  Not logged in? Run:  codebuddy   then type  /login  once.
echo  Keep this window OPEN. Then start start-all.cmd.
echo.

if exist "%MCP_CFG%" goto :with_mcp
"%NODE%" "%ENTRY%" --serve --port %PORT% --session-id f1voice --model %MODEL% ^
  --permission-mode plan --tools Read
goto :done

:with_mcp
"%NODE%" "%ENTRY%" --serve --port %PORT% --session-id f1voice --model %MODEL% ^
  --permission-mode dontAsk --tools "" --mcp-config "%MCP_CFG%" --strict-mcp-config
:done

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
