@echo off
chcp 65001 >nul
cd /d "%~dp0"

rem 风灵月影游戏管理器 v2.0 启动器
rem 优先直接运行 exe（无控制台、无黑框）；
rem 如果 exe 不存在（源码方式使用），则退回 pythonw main.py。

if exist "%~dp0FlingGameManager.exe" (
    start "" "%~dp0FlingGameManager.exe"
    exit /b 0
)

if exist "%~dp0main.py" (
    for /f "delims=" %%i in ('py -3 -c "import sys;print(sys.executable)" 2^>nul') do set PY=%%i
    if not defined PY for /f "delims=" %%i in ('where python 2^>nul') do if not defined PY set PY=%%i
    if not defined PY (
        echo [错误] 没有找到 Python，也没有找到 FlingGameManager.exe
        pause
        exit /b 1
    )
    set PYW=%PY:python.exe=pythonw.exe%
    if not exist "%PYW%" set PYW=%PY%
    start "" "%PYW%" "%~dp0main.py"
    exit /b 0
)

echo [错误] 目录里既没有 FlingGameManager.exe 也没有 main.py
pause
exit /b 1
