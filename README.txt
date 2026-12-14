Apex AI Trading Terminal — Windows Desktop Setup & Startup Guide
================================================================

1. Prerequisites
   - Windows 10 / 11 with MetaTrader 5 installed and logged into your Demo account first.
   - Python 3.11+ installed (check "Add Python to PATH" during installation).

2. First-Time Startup (Desktop App)
   - Extract apex_mt5_bridge.zip to a folder on your PC (for example, C:\ApexAI\).
   - Open MetaTrader 5 and turn ON "Algo Trading" in the top toolbar (green icon).
   - Double-click: start_apex_desktop.bat
   - It automatically installs any missing packages, starts the local backend on
     http://127.0.0.1:8000, and opens Apex AI in a standalone desktop app window.

3. Demo-Account Verification Checklist (Before Live Money)
   - Go to MT5 & AI Settings -> Connect your Demo account (credentials are stored
     encrypted on disk in .apex_secure\apex_vault.enc, not in browser localStorage).
   - Verify Market Health shows LIVE ticks and M1..H4 candles.
   - Run Strategy Builder + Backtest on historical data before enabling Auto Trading.
   - Test a 0.01-lot Demo order and verify the Emergency Kill Switch closes positions.

4. Remote Phone Access (Optional)
   - To access your PC bridge from your phone, run: start_fixed_ngrok_bridge.bat
   - Or use MetaApi Cloud (Phone) mode in MT5 & AI Settings.
