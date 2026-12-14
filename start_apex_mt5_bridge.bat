@echo off
title Apex AI - MT5 Bridge Launcher
echo ===================================================
echo   Apex AI - 1-Click MetaTrader 5 Bridge Launcher
echo ===================================================
echo.
echo [1/4] Checking Python ^& installing MT5 bridge packages...
python -m pip install --quiet MetaTrader5 fastapi uvicorn pydantic
if errorlevel 1 (
    echo ERROR: Python not found. Install Python 3.10+ from python.org and check "Add to PATH".
    pause
    exit /b 1
)

echo [2/4] Starting local MT5 Bridge on http://127.0.0.1:8000 ...
start "Apex MT5 Bridge Server" cmd /c "python bridge_server.py"
timeout /t 3 /nobreak >nul

echo [3/4] Checking Cloudflare Tunnel (for secure HTTPS link)...
if not exist "cloudflared.exe" (
    echo Downloading cloudflared-windows-amd64.exe...
    curl -L -s -o cloudflared.exe https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe
)

echo [4/4] Opening HTTPS Tunnel...
echo Copy the https://....trycloudflare.com link printed below and paste it into:
echo   Apex AI -> Settings -> Advanced: Optional Live Execution Bridge URL
echo Keep BOTH windows open while trading!
echo.
cloudflared.exe tunnel --url http://127.0.0.1:8000
pause
