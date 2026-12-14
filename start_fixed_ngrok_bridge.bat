@echo off
cd /d "%~dp0"
title Apex AI - Fixed URL MT5 Bridge (ngrok Static Domain)
echo =========================================================
echo   Apex AI - Fixed Permanent URL MT5 Bridge Launcher
echo =========================================================
echo.
echo [1/3] Checking Python ^& installing packages...
python -m pip install --quiet --upgrade pyngrok
python -m pip install --quiet MetaTrader5 fastapi uvicorn pydantic

echo [2/3] Starting local MT5 Bridge on http://127.0.0.1:8000 ...
start "Apex MT5 Bridge Server" cmd /k "cd /d "%~dp0" && python bridge_server.py"
timeout /t 3 /nobreak >nul

echo [3/3] Starting Fixed Public HTTPS URL (ngrok)...
python ngrok_runner.py
pause
