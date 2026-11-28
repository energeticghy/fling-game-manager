@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

set ISCC="%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe"
if not exist %ISCC% set ISCC="C:\Program Files (x86)\Inno Setup 6\ISCC.exe"
if not exist %ISCC% (
    echo [错误] 没有找到 Inno Setup 6 的 ISCC.exe
    echo         安装：winget install JRSoftware.InnoSetup
    pause
    exit /b 1
)

if not exist "dist\FlingGameManager\FlingGameManager.exe" (
    echo [提示] 还没打包 exe，先运行 build_exe.bat
    pause
    exit /b 1
)

echo 正在生成安装包...
%ISCC% /Qp installer\FlingGameManager.iss
if errorlevel 1 (
    echo [错误] 安装包生成失败
    pause
    exit /b 1
)

echo.
echo 完成：dist\installer\FlingGameManager-Setup-v2.0.0.exe
pause
