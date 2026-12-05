@echo off
setlocal
cd /d "%~dp0"
title Link Studio

set "PYTHON=py -3"
py -3 -c "import sys; raise SystemExit(sys.version_info < (3, 10))" >nul 2>&1
if errorlevel 1 (
    python -c "import sys; raise SystemExit(sys.version_info < (3, 10))" >nul 2>&1
    if errorlevel 1 (
        echo [ERROR] Python 3.10 or newer was not found.
        echo Please install Python from:
        echo https://www.python.org/downloads/
        echo Enable "Add Python to PATH" during installation.
        start "" "https://www.python.org/downloads/"
        pause
        exit /b 1
    )
    set "PYTHON=python"
)

if not exist ".venv\Scripts\python.exe" (
    echo [1/2] Creating an isolated Python environment...
    %PYTHON% -m venv .venv
    if errorlevel 1 goto failed
    echo [2/2] Installing dependencies. Internet access is required on first run.
    ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt
    if errorlevel 1 goto failed
) else (
    echo Checking runtime dependencies...
    ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt
    if errorlevel 1 goto failed
)

echo Starting Link Studio...
".venv\Scripts\python.exe" -m app
if errorlevel 1 goto failed
exit /b 0

:failed
echo.
echo [ERROR] Startup failed. Check the messages above and your network connection.
pause
exit /b 1
