@echo off
setlocal
cd /d "%~dp0"
title Apex AI Trading Terminal

echo ==================================================
echo   Apex AI Trading Terminal - Windows Desktop
echo ==================================================

python --version >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Python 3 is not installed or not in PATH.
    echo Install Python 3.11+ from https://www.python.org/downloads/ and check "Add Python to PATH".
    pause
    exit /b 1
)

python -c "import fastapi, uvicorn, websockets, MetaTrader5" >nul 2>&1
if errorlevel 1 (
    echo [SETUP] Installing required packages...
    python -m pip install --upgrade pip
    python -m pip install -r requirements.txt
)

echo [START] Starting Apex AI Backend on http://127.0.0.1:8000 ...
start "" /B cmd /c "timeout /t 2 >nul && (start msedge --app=http://127.0.0.1:8000 2>nul || start chrome --app=http://127.0.0.1:8000 2>nul || start http://127.0.0.1:8000)"
python -m uvicorn bridge_server:app --host 127.0.0.1 --port 8000
pause
