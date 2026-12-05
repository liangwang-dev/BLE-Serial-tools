@echo off
setlocal
cd /d "%~dp0"
title Link Studio - Portable Build

set "PYTHON=py -3"
py -3 -c "import sys; raise SystemExit(sys.version_info < (3, 10))" >nul 2>&1
if errorlevel 1 (
    python -c "import sys; raise SystemExit(sys.version_info < (3, 10))" >nul 2>&1
    if errorlevel 1 (
        echo [ERROR] Python 3.10 or newer was not found.
        echo Please install Python from:
        echo https://www.python.org/downloads/
        start "" "https://www.python.org/downloads/"
        pause
        exit /b 1
    )
    set "PYTHON=python"
)

if not exist ".venv\Scripts\python.exe" (
    echo [1/3] Creating the build environment...
    %PYTHON% -m venv .venv
    if errorlevel 1 goto failed
) else (
    echo [1/3] Checking the build environment...
)
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 goto failed

echo [2/3] Building a portable single-file executable...
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --clean --onefile --windowed --name "LinkStudio" --distpath "dist" --workpath "build" --specpath "build" --paths "%CD%" --add-data "%CD%\resources;resources" --icon "%CD%\resources\app.ico" --collect-all bleak app\main.py
if errorlevel 1 goto failed

echo [3/3] Build complete: dist\LinkStudio.exe
echo Send LinkStudio.exe to another Windows PC. Python is not required.
if exist "dist\LinkStudio.exe" start "" "dist\LinkStudio.exe"
pause
exit /b 0

:failed
echo.
echo [ERROR] Build failed. Check the messages above.
pause
exit /b 1
