@echo off
rem ============================================================
rem  中邮网院自学习工具 启动器（自动申请管理员权限 + 环境引导）
rem  用法: 双击运行，或 run.bat selftest / run / shot / ocr
rem ============================================================
cd /d "%~dp0"

rem --- 检查管理员权限（客户端以管理员运行时，普通权限进程无法控制其窗口） ---
net session >nul 2>&1
if %errorlevel% neq 0 (
    echo 本工具需要管理员权限控制中邮网院客户端窗口，正在弹出 UAC 申请...
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -ArgumentList '%*' -Verb RunAs"
    exit /b
)

rem --- 检查 Python 环境 ---
where python >nul 2>&1
if %errorlevel% neq 0 (
    echo [错误] 未检测到 Python，请先安装 Python 3.9+ 并加入 PATH。
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo 首次运行，创建虚拟环境并安装依赖（约需几分钟）...
    python -m venv .venv || goto :err
    ".venv\Scripts\python.exe" -m pip install --upgrade pip >nul
    echo 使用清华镜像安装依赖...
    ".venv\Scripts\python.exe" -m pip install -i https://pypi.tuna.tsinghua.edu.cn/simple -r requirements.txt
    if errorlevel 1 (
        echo 镜像安装失败，改用默认源重试...
        ".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto :err
    )
)

set PYTHONIOENCODING=utf-8
".venv\Scripts\python.exe" main.py %*
echo.
echo ===== 执行结束 =====
pause
exit /b 0

:err
echo [错误] 依赖安装失败，请检查网络后重试。
pause
exit /b 1
