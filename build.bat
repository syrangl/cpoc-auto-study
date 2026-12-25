@echo off
rem ============================================================
rem  Build portable Windows package for cpoc_auto
rem  Target machine needs NO Python installation: just unzip dist\cpoc_auto
rem  NOTE: keep this file ASCII-only + CRLF
rem ============================================================
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo [ERROR] .venv not found. Run run.bat once to bootstrap dependencies first.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -m pip show pyinstaller >nul 2>&1
if %errorlevel% neq 0 (
    echo [INFO] Installing pyinstaller...
    ".venv\Scripts\python.exe" -m pip install pyinstaller || goto :err
)
rem --- move previous build aside so COLLECT never has to bulk-delete ---
if exist "dist\cpoc_auto" (
    if exist "dist\cpoc_auto_prev" rmdir /s /q "dist\cpoc_auto_prev"
    move /y "dist\cpoc_auto" "dist\cpoc_auto_prev" >nul
)
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --clean --onedir --uac-admin ^
    --name cpoc_auto ^
    --collect-data rapidocr_onnxruntime ^
    --add-data "cpoc\assets\tab_x.png;cpoc\assets" ^
    --hidden-import pycaw --hidden-import psutil ^
    main.py || goto :err
copy /y config.json "dist\cpoc_auto\config.json" >nul
if not exist "dist\cpoc_auto\logs" mkdir "dist\cpoc_auto\logs"
if not exist "dist\cpoc_auto\shots" mkdir "dist\cpoc_auto\shots"
echo [INFO] Build done: dist\cpoc_auto\cpoc_auto.exe
pause
exit /b 0
:err
echo [ERROR] Build failed.
pause
exit /b 1
