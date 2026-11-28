@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

echo ============================================
echo   风灵月影游戏管理器 v2.0 - 打包 (PyInstaller)
echo ============================================
echo.

where python >nul 2>nul
if errorlevel 1 (
    echo [错误] 没有找到 python，请先安装 Python 3.10+ 并加入 PATH
    pause
    exit /b 1
)

python -c "import PyInstaller" >nul 2>nul
if errorlevel 1 (
    echo [提示] 安装打包依赖...
    python -m pip install --disable-pip-version-check pyinstaller requests beautifulsoup4 lxml pillow
    if errorlevel 1 (
        echo [错误] 依赖安装失败
        pause
        exit /b 1
    )
)

echo [1/3] 清理旧产物...
if exist build rmdir /s /q build
if exist dist rmdir /s /q dist

echo [2/3] 打包...
python -m PyInstaller --noconfirm --clean FlingGameManager.spec
if errorlevel 1 (
    echo [错误] 打包失败
    pause
    exit /b 1
)

echo [3/3] 复制文档...
copy /y "使用说明.txt" "dist\FlingGameManager\使用说明.txt" >nul

echo.
echo 完成：dist\FlingGameManager\FlingGameManager.exe
echo 整个 dist\FlingGameManager 目录可以拷到任意位置直接运行（便携模式）。
pause
