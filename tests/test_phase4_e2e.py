import os
import shutil
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi.testclient import TestClient
from market_data import MarketDataEngine
from risk_engine import RiskEngine
from mt5_executor import MT5Executor
from security_vault import SecurityVault
import bridge_server
from tests.test_smc_engine import make_trending_bars
from tests.test_phase3_safety import MockMT5


class TestPhase4EndToEnd(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        bridge_server.market_engine = MarketDataEngine(stale_threshold_sec=10.0, max_bars=500)
        bridge_server.risk_engine = RiskEngine()
        bridge_server.mt5_executor = MT5Executor(bridge_server.risk_engine)
        bridge_server.vault = SecurityVault(self.tmp_dir)
        self.orig_mt5 = bridge_server.mt5
        bridge_server.mt5 = MockMT5()
        self.client = TestClient(bridge_server.app)

    def tearDown(self):
        bridge_server.mt5 = self.orig_mt5
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_full_pipeline_market_smc_backtest_risk_execution_and_audit(self):
        # 1. Session & auth
        sess = self.client.get("/auth/session").json()
        tok = sess["session_token"]
        headers = {"X-Apex-Token": tok}

        # 2. Save account & API key to encrypted vault
        v_resp = self.client.post(
            "/vault/accounts",
            headers=headers,
            json={"account_id": "exness_demo", "label": "Exness Demo", "mode": "bridge", "login": 486118348, "server": "Exness-MT5Trial10", "password": "DemoPass123"},
        )
        self.assertEqual(v_resp.status_code, 200)
        self.assertEqual(len(v_resp.json()["accounts"]), 1)

        # 3. Backfill H4 & M15 trending bars + live tick for XAUUSD
        h4 = make_trending_bars(2580.0, 2.5, count=50, tf_sec=14400)
        m15 = make_trending_bars(2622.0, 1.2, count=50, tf_sec=900)
        bridge_server.market_engine.merge_historical_bars("XAUUSD", "H4", h4)
        bridge_server.market_engine.merge_historical_bars("XAUUSD", "M15", m15)
        last_px = m15[-1]["close"]
        # Use a Monday market-open timestamp for feed status or test BTCUSD for 24/7 live check
        t_resp = self.client.post(
            "/market/tick",
            json={"symbol": "BTCUSD", "bid": last_px, "ask": last_px + 0.25, "ts": time.time(), "source": "mt5", "broker_symbol": "BTCUSDm"},
        )
        self.assertEqual(t_resp.status_code, 200)
        bridge_server.market_engine.merge_historical_bars("BTCUSD", "H4", h4)
        bridge_server.market_engine.merge_historical_bars("BTCUSD", "M15", m15)

        # 4. Run MTF SMC analysis
        smc = self.client.get("/analysis/smc/BTCUSD").json()
        self.assertEqual(smc["decision"], "BUY")
        self.assertGreaterEqual(smc["setup_confidence"], 65)
        self.assertIsNone(smc["win_probability"])

        # 5. Validate strategy & run realistic backtest
        val = self.client.post(
            "/strategy/validate",
            json={"name": "BTC Continuation", "description": "Intraday M15 continuation pullback strategy with 1.5x ATR SL and 1:2 RR"},
        ).json()
        self.assertTrue(val["ready_for_auto_trade"])

        bt = self.client.post(
            "/strategy/backtest",
            json={"symbol": "BTCUSD", "timeframe": "M15", "spec": val["spec"], "initial_balance": 1000.0, "risk_pct": 1.0},
        )
        self.assertEqual(bt.status_code, 200)
        self.assertIn("profit_factor", bt.json())

        # 6. Authorize auto-trade & execute verified order
        auth_auto = self.client.post("/auth/auto-trade", headers=headers, json={"enabled": True, "max_daily_loss_pct": 3.0, "max_risk_pct": 1.0})
        self.assertEqual(auth_auto.status_code, 200)

        order = self.client.post(
            "/mt5/order",
            headers=headers,
            json={"pair": "XAUUSD", "orderType": "MARKET BUY", "sl": str(smc["sl"]), "tp": str(smc["tp"]), "risk_pct": 1.0, "is_auto": True},
        )
        self.assertEqual(order.status_code, 200)
        self.assertTrue(order.json()["ok"])

        # 7. Verify open position synced, trigger Kill Switch, verify closed & logged
        pos = self.client.get("/mt5/positions").json()["positions"]
        self.assertEqual(len(pos), 1)

        ks = self.client.post("/risk/kill-switch", headers=headers, json={"activate": True, "close_positions": True, "reason": "E2E test"}).json()
        self.assertTrue(ks["ok"])
        self.assertEqual(len(self.client.get("/mt5/positions").json()["positions"]), 0)

        logs = self.client.get("/audit/logs", headers=headers).json()
        self.assertGreaterEqual(len(logs["audit_logs"]), 3)
        self.assertGreaterEqual(len(logs["execution_logs"]), 2)


if __name__ == "__main__":
    unittest.main()
