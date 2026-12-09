@echo off
chcp 936 >nul
setlocal EnableExtensions
title 登录 AI 大脑 - CodeBuddy CLI

rem ==================================================================
rem  为什么要这个窗口
rem
rem  CodeBuddy CLI 只认「账号登录态」，不认后台签发的访问密钥
rem  （ck_ 开头那种）。不管怎么配 CODEBUDDY_API_KEY，它启动时只看
rem  有没有登录过，没有就直接回 Authentication required，请求根本
rem  不发出去。所以必须在这里登录一次。
rem
rem  登录成功后凭证存进 Windows 凭据管理器，之后：
rem    - 这个 CLI 的 -p / --serve 都能直接用
rem    - 不用再往 apikey.txt 里放东西
rem
rem  F1 语音网关现在走的是直连（ai_direct.py），不需要这一步；
rem  这里登录是为了让 CLI 本身、以及 QQ 机器人那套（8099）能用。
rem ==================================================================

rem 工作目录隔离到 run\ai（空目录），不让它看见 apikey.txt 和源码
if not exist "%~dp0run\ai" mkdir "%~dp0run\ai"
cd /d "%~dp0run\ai"

rem 清掉可能干扰登录的密钥变量：只要设了 API_KEY / AUTH_TOKEN，
rem CLI 就会优先拿它去认证，登录反而不生效
set "CODEBUDDY_API_KEY="
set "CODEBUDDY_AUTH_TOKEN="

rem 中国版环境（海外版留空即可）。这台机器用的是 workbuddy 国内版
set "CODEBUDDY_INTERNET_ENVIRONMENT=internal"

rem ---- 找入口 ------------------------------------------------------
set "ENTRY=%~dp0..\..\tools\codebuddy-cli\node_modules\@tencent-ai\codebuddy-code\dist\codebuddy.js"
if not exist "%ENTRY%" set "ENTRY=E:\workbody\tools\codebuddy-cli\node_modules\@tencent-ai\codebuddy-code\dist\codebuddy.js"
if not exist "%ENTRY%" (
  echo [X] 找不到 codebuddy 入口:
  echo     %ENTRY%
  echo     请确认 E:\workbody\tools\codebuddy-cli 还在
  if not defined WB_NOPAUSE pause
  exit /b 1
)

rem ---- 找 node ------------------------------------------------------
set "NODE="
if exist "E:\Programs\Node.js\node.exe" set "NODE=E:\Programs\Node.js\node.exe"
if not defined NODE if exist "%LOCALAPPDATA%\Programs\nodejs\node.exe" set "NODE=%LOCALAPPDATA%\Programs\nodejs\node.exe"
if not defined NODE if exist "%ProgramFiles%\nodejs\node.exe" set "NODE=%ProgramFiles%\nodejs\node.exe"
if not defined NODE for /d %%D in ("%USERPROFILE%\.workbuddy\binaries\node\versions\*") do (
  if not defined NODE if exist "%%D\node.exe" set "NODE=%%D\node.exe"
)
if not defined NODE for /f "delims=" %%I in ('where node.exe 2^>nul') do if not defined NODE set "NODE=%%I"
if not defined NODE (
  echo [X] 找不到 node.exe
  if not defined WB_NOPAUSE pause
  exit /b 1
)

echo.
echo  ============================================================
echo    登录 AI 大脑
echo  ============================================================
echo    1^) 在这个窗口里输入：   /login      然后回车
echo    2^) 浏览器会弹出授权页，用你平时登录 WorkBuddy 的账号确认
echo    3^) 窗口里出现登录成功之类的提示后，输入： /exit   退出
echo.
echo    ^!^! 如果浏览器没自动弹出，看窗口里给出的网址，手动复制到浏览器
echo  ============================================================
echo.
echo  node   : %NODE%
echo  入口   : %ENTRY%
echo  环境   : %CODEBUDDY_INTERNET_ENVIRONMENT%
echo.

"%NODE%" "%ENTRY%" --model deepseek-v4.1-flash --permission-mode plan --tools "Read"

echo.
echo [CLI 已退出] 如果刚才看到登录成功的提示，这一步就算完成了。
if not defined WB_NOPAUSE pause
exit /b 0
