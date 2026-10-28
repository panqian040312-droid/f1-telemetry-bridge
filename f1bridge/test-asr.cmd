@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

rem ================================================================
rem  语音测试台（网页版）—— 按住空格说话，立刻看识别结果
rem
rem  优先用 .venv 的解释器：sherpa-onnx / sounddevice / edge-tts 都装在那里。
rem  系统 Python 没有这些包，直接用会 ImportError。
rem
rem  可选参数（透传）：
rem     --engine sensevoice   强制本地引擎（默认 auto：有密钥走云端）
rem     --port 8800           换端口
rem     --no-ask              只测识别，不接问答链
rem ================================================================

set "PYEXE="
if exist ".venv\Scripts\python.exe" set "PYEXE=.venv\Scripts\python.exe"
if not defined PYEXE (
    where python >nul 2>nul && set "PYEXE=python"
)
if not defined PYEXE (
    echo 找不到 Python，也没找到 .venv。先按 start-all.cmd 的提示把环境装好。
    pause
    exit /b 1
)

echo  解释器  %PYEXE%
"%PYEXE%" asr_test.py %*
if errorlevel 1 (
    echo.
    echo 启动失败，看上面的报错。
    pause
)
