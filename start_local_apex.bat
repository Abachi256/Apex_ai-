@echo off
cd /d "%~dp0"
title Apex AI - Direct Local MT5 Bridge (No Tunnel Needed)
echo =========================================================
echo   Apex AI - Direct 1-Click Local MT5 Launcher
echo =========================================================
echo.
echo [1/2] Checking Python ^& MT5 packages...
python -m pip install --quiet MetaTrader5 fastapi uvicorn pydantic

echo [2/2] Starting Apex AI + MT5 Bridge at http://127.0.0.1:8000 ...
start "" "http://127.0.0.1:8000"
python bridge_server.py
pause
