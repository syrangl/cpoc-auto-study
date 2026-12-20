@echo off
rem ============================================================
rem  CPOC auto-study tool launcher (UAC elevate + venv bootstrap)
rem  usage: run.bat [selftest | selftest ops | shot | ocr | run [class name]]
rem  NOTE: keep this file ASCII-only to avoid cmd codepage issues.
rem ============================================================
cd /d "%~dp0"

rem --- require admin: client may run elevated; UIPI blocks input
rem     injection / window control from a lower-integrity process ---
net session >nul 2>&1
if %errorlevel% neq 0 (
    echo [INFO] Admin rights needed to control the client window. UAC prompt coming...
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -ArgumentList '%*' -Verb RunAs -WindowStyle Minimized"
    exit /b
)

rem --- python environment ---
where python >nul 2>&1
if %errorlevel% neq 0 (
    echo [ERROR] Python not found. Install Python 3.9+ and add it to PATH.
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo [INFO] First run: creating venv and installing dependencies...
    python -m venv .venv || goto :err
    ".venv\Scripts\python.exe" -m pip install --upgrade pip >nul
    echo [INFO] Installing deps via Tsinghua mirror...
    ".venv\Scripts\python.exe" -m pip install -i https://pypi.tuna.tsinghua.edu.cn/simple -r requirements.txt
    if errorlevel 1 (
        echo [WARN] Mirror failed, retrying with default index...
        ".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto :err
    )
)

set PYTHONIOENCODING=utf-8
if /i not "%~1"=="run" goto :oneshot
set _retry=0
:runloop
".venv\Scripts\python.exe" main.py %*
echo [BAT] run exited code=%errorlevel%
set /a _retry+=1
if %_retry% geq 30 (
    echo [BAT] restart limit reached.
    exit /b 0
)
echo [BAT] restart in 10s (attempt %_retry%)...
timeout /t 10 /nobreak >nul
goto runloop
:oneshot
".venv\Scripts\python.exe" main.py %*
echo.
echo ===== done =====
pause
exit /b 0
