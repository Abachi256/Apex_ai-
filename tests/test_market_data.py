import sys
import os
import time
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi.testclient import TestClient
from market_data import MarketDataEngine, BINANCE_MAP, is_fx_market_closed
import bridge_server


class TestMarketDataEngine(unittest.TestCase):
    def setUp(self):
        self.engine = MarketDataEngine(stale_threshold_sec=10.0, max_bars=500)
        # Monday 2026-12-14 10:00:00 UTC (FX market open)
        self.open_ts = datetime(2026, 12, 14, 10, 0, 0, tzinfo=timezone.utc).timestamp()

    def test_no_paxgusdt_proxy_for_gold(self):
        self.assertNotIn("XAUUSD", BINANCE_MAP)
        self.assertNotIn("PAXGUSDT", BINANCE_MAP.values())
        self.engine.ingest_tick("XAUUSD", bid=2650.10, ask=2650.40, ts=self.open_ts, source="binance_ws")
        ok, reason = self.engine.validate_against_broker("XAUUSD")
        self.assertFalse(ok)
        self.assertIn("requires live MT5 broker feed", reason)

    def test_multi_timeframe_candle_aggregation(self):
        base = self.open_ts
        self.engine.ingest_tick("XAUUSD", bid=2650.0, ask=2650.2, ts=base + 5, source="mt5", broker_symbol="XAUUSDm")
        self.engine.ingest_tick("XAUUSD", bid=2652.0, ask=2652.2, ts=base + 25, source="mt5", broker_symbol="XAUUSDm")
        self.engine.ingest_tick("XAUUSD", bid=2649.0, ask=2649.2, ts=base + 45, source="mt5", broker_symbol="XAUUSDm")
        # Next M1 bar
        self.engine.ingest_tick("XAUUSD", bid=2651.0, ask=2651.2, ts=base + 65, source="mt5", broker_symbol="XAUUSDm")

        m1 = self.engine.get_candles("XAUUSD", "M1")["candles"]
        self.assertEqual(len(m1), 2)
        self.assertAlmostEqual(m1[0]["open"], 2650.1, places=2)
        self.assertAlmostEqual(m1[0]["high"], 2652.1, places=2)
        self.assertAlmostEqual(m1[0]["low"], 2649.1, places=2)
        self.assertAlmostEqual(m1[0]["close"], 2649.1, places=2)

        for tf in ("M5", "M15", "H1", "H4"):
            bars = self.engine.get_candles("XAUUSD", tf)["candles"]
            self.assertEqual(len(bars), 1, f"Expected 1 {tf} bar")
            self.assertAlmostEqual(bars[0]["high"], 2652.1, places=2)
            self.assertAlmostEqual(bars[0]["low"], 2649.1, places=2)

    def test_stale_and_market_closed_detection(self):
        # Disconnected before any ticks
        st0 = self.engine.get_feed_status("BTCUSD", now_ts=self.open_ts)
        self.assertEqual(st0["status"], "DISCONNECTED")
        self.assertFalse(st0["tradeable"])

        # Live tick
        self.engine.ingest_tick("BTCUSD", bid=100000.0, ask=100010.0, ts=self.open_ts, source="binance_ws")
        st_live = self.engine.get_feed_status("BTCUSD", now_ts=self.open_ts + 3.0)
        self.assertEqual(st_live["status"], "LIVE")
        self.assertTrue(st_live["tradeable"])

        # Stale tick (> 10s)
        st_stale = self.engine.get_feed_status("BTCUSD", now_ts=self.open_ts + 15.0)
        self.assertEqual(st_stale["status"], "STALE")
        self.assertTrue(st_stale["stale"])
        self.assertFalse(st_stale["tradeable"])

        # Weekend FX closure: Saturday 2026-12-12 12:00 UTC
        sat_ts = datetime(2026, 12, 12, 12, 0, 0, tzinfo=timezone.utc).timestamp()
        self.assertTrue(is_fx_market_closed(sat_ts))
        st_closed = self.engine.get_feed_status("XAUUSD", now_ts=sat_ts)
        self.assertEqual(st_closed["status"], "MARKET_CLOSED")
        self.assertFalse(st_closed["tradeable"])

    def test_gap_detection_and_backfill_merge(self):
        base = int(self.open_ts // 60) * 60
        self.engine.ingest_tick("EURUSD", bid=1.0500, ask=1.0502, ts=base + 10, source="mt5")
        # Skip base+60, base+120 -> tick at base+180
        self.engine.ingest_tick("EURUSD", bid=1.0510, ask=1.0512, ts=base + 190, source="mt5")
        gaps = self.engine.detect_candle_gaps("EURUSD", "M1")
        self.assertEqual(gaps, [base + 60, base + 120])

        added = self.engine.merge_historical_bars(
            "EURUSD",
            "M1",
            [
                {"time": base + 60, "open": 1.0501, "high": 1.0505, "low": 1.0500, "close": 1.0504, "volume": 12},
                {"time": base + 120, "open": 1.0504, "high": 1.0511, "low": 1.0503, "close": 1.0510, "volume": 15},
            ],
        )
        self.assertEqual(added, 2)
        self.assertEqual(self.engine.detect_candle_gaps("EURUSD", "M1"), [])

    def test_broker_divergence_check(self):
        self.engine.ingest_tick("BTCUSD", bid=100000.0, ask=100010.0, ts=self.open_ts, source="mt5", broker_symbol="BTCUSDm")
        # Overwrite active tick with diverged price (+2%)
        self.engine.ingest_tick("BTCUSD", bid=102000.0, ask=102010.0, ts=self.open_ts + 1, source="binance_ws")
        ok, msg = self.engine.validate_against_broker("BTCUSD", max_divergence_pct=0.75)
        self.assertFalse(ok)
        self.assertIn("divergence too high", msg.lower())

    def test_fastapi_market_endpoints(self):
        bridge_server.market_engine = MarketDataEngine(stale_threshold_sec=10.0)
        client = TestClient(bridge_server.app)
        now = time.time()
        resp = client.post(
            "/market/tick",
            json={"symbol": "BTCUSD", "bid": 95000.0, "ask": 95010.0, "ts": now, "source": "mt5", "broker_symbol": "BTCUSDm"},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json()["ok"])

        health = client.get("/market/health")
        self.assertEqual(health.status_code, 200)
        self.assertEqual(health.json()["symbols"]["BTCUSD"]["status"], "LIVE")

        candles = client.get("/market/candles/BTCUSD/M15?limit=10")
        self.assertEqual(candles.status_code, 200)
        self.assertEqual(candles.json()["count"], 1)


if __name__ == "__main__":
    unittest.main()
