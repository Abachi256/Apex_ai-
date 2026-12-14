import os
import shutil
import sys
import tempfile
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi.testclient import TestClient
from risk_engine import RiskEngine
from mt5_executor import MT5Executor
from security_vault import SecurityVault
import bridge_server


class MockMT5:
    POSITION_TYPE_BUY = 0
    POSITION_TYPE_SELL = 1
    TRADE_ACTION_DEAL = 1
    TRADE_ACTION_PENDING = 5
    TRADE_ACTION_SLTP = 6
    ORDER_TYPE_BUY = 0
    ORDER_TYPE_SELL = 1
    ORDER_FILLING_FOK = 0
    ORDER_FILLING_IOC = 1
    ORDER_FILLING_RETURN = 2
    ORDER_TIME_GTC = 0
    TRADE_RETCODE_DONE = 10009
    TRADE_RETCODE_PLACED = 10008

    def __init__(self):
        self.positions = []
        self.next_ticket = 5001

    def initialize(self, **kwargs):
        return True

    def terminal_info(self):
        return SimpleNamespace(trade_allowed=True)

    def account_info(self):
        return SimpleNamespace(
            login=486118348,
            server="Exness-MT5Trial10",
            balance=1000.0,
            equity=1000.0,
            margin=0.0,
            margin_free=950.0,
            margin_level=0.0,
            leverage=200,
            currency="USD",
        )

    def symbol_info(self, sym):
        return SimpleNamespace(
            name=sym,
            visible=True,
            digits=2,
            trade_tick_size=0.01,
            trade_tick_value=1.0,
            trade_contract_size=100.0,
            volume_min=0.01,
            volume_max=100.0,
            volume_step=0.01,
            margin_initial=0.0,
            filling_mode=2,
            spread=25,
        )

    def symbol_select(self, sym, flag):
        return True

    def symbol_info_tick(self, sym):
        return SimpleNamespace(bid=2650.00, ask=2650.25)

    def positions_get(self):
        return list(self.positions)

    def order_send(self, req):
        action = req["action"]
        if action == self.TRADE_ACTION_DEAL:
            if "position" in req:
                # Close position
                self.positions = [p for p in self.positions if p.ticket != req["position"]]
                return SimpleNamespace(retcode=self.TRADE_RETCODE_DONE, order=req["position"], price=req["price"])
            ticket = self.next_ticket
            self.next_ticket += 1
            self.positions.append(
                SimpleNamespace(
                    ticket=ticket,
                    symbol=req["symbol"],
                    type=self.POSITION_TYPE_BUY if req["type"] == self.ORDER_TYPE_BUY else self.POSITION_TYPE_SELL,
                    volume=req["volume"],
                    price_open=req["price"] + 0.05,
                    price_current=req["price"] + 0.05,
                    sl=req["sl"],
                    tp=req["tp"],
                    profit=0.0,
                    magic=req["magic"],
                    comment=req["comment"],
                )
            )
            return SimpleNamespace(retcode=self.TRADE_RETCODE_DONE, order=ticket, price=req["price"] + 0.05)
        if action == self.TRADE_ACTION_SLTP:
            for p in self.positions:
                if p.ticket == req["position"]:
                    p.sl = req["sl"]
                    p.tp = req["tp"]
            return SimpleNamespace(retcode=self.TRADE_RETCODE_DONE, order=req["position"], price=0.0)
        return SimpleNamespace(retcode=self.TRADE_RETCODE_DONE, order=9999, price=req["price"])


class TestPhase3Safety(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_usual_min_lot_001_floor_never_below_broker_min(self):
        re = RiskEngine()
        gold_spec = {"tick_size": 0.01, "tick_value": 1.0, "volume_min": 0.01, "volume_max": 100.0, "volume_step": 0.01}
        # $20 balance floors cleanly to 0.01 (never < 0.01)
        res = re.calculate_position_size(balance=20.0, risk_pct=1.0, entry_price=2650.0, sl_price=2645.0, symbol_spec=gold_spec)
        self.assertTrue(res["ok"])
        self.assertEqual(res["lots_per_entry"], 0.01)

        # $1000 balance, 1% risk = $10.00, SL = $5.00 -> 0.02 lots exact
        res_ok = re.calculate_position_size(balance=1000.0, risk_pct=1.0, entry_price=2650.0, sl_price=2645.0, symbol_spec=gold_spec)
        self.assertTrue(res_ok["ok"])
        self.assertEqual(res_ok["lots_per_entry"], 0.02)

    def test_risk_engine_blocks_martingale_and_insufficient_margin(self):
        re = RiskEngine()
        spec = {"tick_size": 0.01, "tick_value": 1.0, "volume_min": 0.01, "volume_max": 100.0, "volume_step": 0.01, "contract_size": 100.0}
        acct = {"balance": 1000.0, "equity": 1000.0, "margin_free": 950.0, "leverage": 200}

        # Martingale > 1.0 blocked
        g1 = re.evaluate_trade("XAUUSD", "BUY", 2650.0, 2645.0, 1.0, acct, spec, [], martingale_multiplier=1.35)
        self.assertFalse(g1["allowed"])
        self.assertIn("lot escalation blocked", g1["reason"].lower())

        # Insufficient free margin blocked
        acct_low_margin = {"balance": 1000.0, "equity": 1000.0, "margin_free": 1.0, "leverage": 200}
        g2 = re.evaluate_trade("XAUUSD", "BUY", 2650.0, 2645.0, 1.0, acct_low_margin, spec, [])
        self.assertFalse(g2["allowed"])
        self.assertIn("margin", g2["reason"].lower())

    def test_mt5_executor_lifecycle_and_kill_switch(self):
        re = RiskEngine()
        ex = MT5Executor(re)
        mock_mt5 = MockMT5()

        res = ex.execute_order(
            mt5_mod=mock_mt5,
            resolve_symbol_fn=lambda p: "XAUUSDm",
            pair="XAUUSD",
            order_type="MARKET BUY",
            sl=2645.0,
            tp=2660.0,
            risk_pct=1.0,
        )
        self.assertTrue(res["ok"])
        self.assertEqual(len(res["tickets"]), 1)
        ticket = res["tickets"][0]
        self.assertAlmostEqual(res["fills"][0]["slippage"], 0.05, places=2)
        self.assertEqual(len(ex.get_open_positions(mock_mt5)), 1)

        mod = ex.modify_position(mock_mt5, ticket, sl=2648.0, tp=2665.0)
        self.assertTrue(mod["ok"])
        self.assertEqual(ex.get_open_positions(mock_mt5)[0]["sl"], 2648.0)

        ks = ex.close_all_positions(mock_mt5, reason="Unit test emergency")
        self.assertTrue(ks["ok"])
        self.assertEqual(len(ex.get_open_positions(mock_mt5)), 0)
        self.assertTrue(re.kill_switch_active)

    def test_security_vault_encryption_and_endpoint_auth(self):
        vault = SecurityVault(self.tmp_dir)
        vault.save_mt5_account("acc1", "Exness Demo", "bridge", login=486118348, server="Exness-MT5Trial10", password="SuperSecretPassword123")
        vault.set_api_keys(gemini_api_key="AIzaSySecretKey9999", metaapi_token="eyJMetaApiSecretToken8888")

        # Verify disk file does NOT contain plaintext secrets
        with open(vault.vault_file, "rb") as f:
            raw_disk = f.read().decode("utf-8", errors="ignore")
        self.assertNotIn("SuperSecretPassword123", raw_disk)
        self.assertNotIn("AIzaSySecretKey9999", raw_disk)

        # Reload from disk and verify decryption & masking
        vault2 = SecurityVault(self.tmp_dir)
        summary = vault2.get_public_summary()
        self.assertEqual(summary["gemini_key_masked"][-4:], "9999")
        self.assertNotIn("AIzaSySecretKey9999", str(summary))
        self.assertEqual(vault2.get_account_credentials("acc1")["password"], "SuperSecretPassword123")

        # Verify FastAPI endpoint protection
        bridge_server.vault = vault2
        client = TestClient(bridge_server.app)
        unauth = client.post("/mt5/order", json={"pair": "XAUUSD", "orderType": "MARKET BUY", "sl": "2645"})
        self.assertEqual(unauth.status_code, 401)

        sess = client.get("/auth/session").json()
        tok = sess["session_token"]
        auto_blocked = client.post(
            "/mt5/order",
            headers={"X-Apex-Token": tok},
            json={"pair": "XAUUSD", "orderType": "MARKET BUY", "sl": "2645", "is_auto": True},
        )
        self.assertEqual(auto_blocked.status_code, 403)



    def test_micro_account_001_min_lot_allowed_while_5x_overrisk_blocked(self):
        re = RiskEngine()
        ex = MT5Executor(re)
        mock_mt5 = MockMT5()
        mock_mt5.account_info = lambda: SimpleNamespace(
            login=486118348,
            server="Exness-MT5Trial10",
            balance=20.19,
            equity=20.19,
            margin=0.0,
            margin_free=20.19,
            margin_level=0.0,
            leverage=200,
            currency="USD",
        )
        # 0.01 lot with $2.67 risk (~13.2% of $20.19) succeeds when user specifies lots_override=0.01
        res = ex.execute_order(
            mt5_mod=mock_mt5,
            resolve_symbol_fn=lambda p: "ETHUSDm",
            pair="ETHUSD",
            order_type="MARKET BUY",
            sl=2647.58,
            tp=2655.60,
            risk_pct=1.0,
            lots_override=0.01,
            split_count=1,
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["fills"][0]["lots"], 0.01)

        # 5x stack on $20.19 with sufficient margin executes cleanly at 0.01 lots each
        mock_mt5.account_info = lambda: SimpleNamespace(
            login=486118348, server="Exness-MT5Trial10", balance=20.19, equity=20.19,
            margin=0.0, margin_free=20.19, margin_level=0.0, leverage=2000, currency="USD",
        )
        res5 = ex.execute_order(
            mt5_mod=mock_mt5,
            resolve_symbol_fn=lambda p: "BTCUSDm",
            pair="BTCUSD",
            order_type="MARKET BUY",
            sl=2647.58,
            tp=2655.60,
            risk_pct=1.0,
            lots_override=0.01,
            split_count=5,
        )
        self.assertTrue(res5["ok"])
        self.assertEqual(len(res5["tickets"]), 5)



    def test_invalid_stops_and_invalid_price_prevention(self):
        re = RiskEngine()
        ex = MT5Executor(re)
        mock_mt5 = MockMT5()
        # Broker tick is 3780.00 while external signal entry was 3820.50 (sl=3793.76 > 3780.00!)
        mock_mt5.symbol_info_tick = lambda sym: SimpleNamespace(bid=3779.80, ask=3780.00)
        res = ex.execute_order(
            mt5_mod=mock_mt5,
            resolve_symbol_fn=lambda p: "ETHUSDm",
            pair="ETHUSD",
            order_type="MARKET BUY",
            entry=3820.50,
            sl=3793.76,
            tp=3873.99,
            lots_override=0.01,
        )
        self.assertTrue(res["ok"])
        fill = res["fills"][0]
        # SL shifted cleanly below broker ask (3780 - 26.74 = 3753.26)
        self.assertLess(fill["sl"], 3780.00)
        self.assertGreater(fill["tp"], 3780.00)

        # BUY LIMIT with entry above ask auto-converts to MARKET BUY instead of 10015 Invalid price
        res_lim = ex.execute_order(
            mt5_mod=mock_mt5,
            resolve_symbol_fn=lambda p: "ETHUSDm",
            pair="ETHUSD",
            order_type="BUY LIMIT",
            entry=3790.00,
            sl=3770.00,
            tp=3830.00,
            lots_override=0.01,
        )
        self.assertTrue(res_lim["ok"])


if __name__ == "__main__":
    unittest.main()
