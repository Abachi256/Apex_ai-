import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from smc_engine import analyze_mtf_smc, detect_structure


def make_trending_bars(start_price: float, step: float, count: int = 50, base_time: int = 1765600000, tf_sec: int = 900):
    """Generate realistic zig-zag trending OHLCV bars with clear swing highs, swing lows, OBs, and FVGs."""
    bars = []
    price = start_price
    for i in range(count):
        phase = i % 5
        if phase == 0:
            delta = step * 1.4
            uw, lw = 0.2, 0.2
        elif phase == 1:
            delta = step * 1.8
            uw, lw = 0.25, 0.15
        elif phase == 2:
            delta = step * 1.2
            uw, lw = 0.55, 0.15
        elif phase == 3:
            delta = -step * 1.1
            uw, lw = 0.15, 0.25
        else:
            delta = -step * 0.9
            uw, lw = 0.15, 0.55
        o = price
        c = price + delta
        # Ensure high/low wicks reflect direction cleanly even when step < 0
        hi = max(o, c) + abs(step) * (lw if step < 0 and phase == 4 else uw if step > 0 and phase == 2 else 0.12)
        lo = min(o, c) - abs(step) * (uw if step < 0 and phase == 2 else lw if step > 0 and phase == 4 else 0.12)
        bars.append({
            "time": base_time + i * tf_sec,
            "open": round(o, 2),
            "high": round(hi, 2),
            "low": round(lo, 2),
            "close": round(c, 2),
            "volume": 100.0 + i,
        })
        price = c
    return bars


def make_ranging_bars(center: float = 2650.0, count: int = 50, base_time: int = 1765600000):
    bars = []
    for i in range(count):
        offset = 1.5 if i % 2 == 0 else -1.5
        o = center - offset * 0.5
        c = center + offset * 0.5
        bars.append({
            "time": base_time + i * 900,
            "open": o,
            "high": center + 2.0,
            "low": center - 2.0,
            "close": c,
            "volume": 50.0,
        })
    return bars


class TestSMCEngine(unittest.TestCase):
    def test_wait_on_stale_or_disconnected_feed(self):
        res = analyze_mtf_smc(
            "XAUUSD",
            {"H4": make_trending_bars(2600, 2.0), "M15": make_trending_bars(2650, 0.8)},
            {"tradeable": False, "reason": "Feed stale (15s > 10s)"},
        )
        self.assertEqual(res["decision"], "WAIT")
        self.assertIsNone(res["entry"])
        self.assertIsNone(res["sl"])
        self.assertIsNone(res["tp"])

    def test_wait_on_insufficient_bars(self):
        res = analyze_mtf_smc(
            "XAUUSD",
            {"H4": make_trending_bars(2600, 2.0, count=10), "M15": make_trending_bars(2650, 0.8, count=10)},
            {"tradeable": True, "bid": 2660.0, "ask": 2660.3, "spread": 0.3},
        )
        self.assertEqual(res["decision"], "WAIT")
        self.assertIn("Insufficient candle history", res["reasons"][0])

    def test_bullish_mtf_smc_signal_separates_confidence_and_win_prob(self):
        h4 = make_trending_bars(2580.0, 2.5, count=50, tf_sec=14400)
        m15 = make_trending_bars(2640.0, 1.2, count=50, tf_sec=900)
        last_close = m15[-1]["close"]
        res = analyze_mtf_smc(
            "XAUUSD",
            {"H4": h4, "M15": m15},
            {"tradeable": True, "bid": last_close, "ask": last_close + 0.25, "spread": 0.25},
        )
        self.assertEqual(res["decision"], "BUY")
        self.assertGreaterEqual(res["setup_confidence"], 65)
        self.assertIsNone(res["win_probability"])
        self.assertEqual(res["win_probability_status"], "UNVALIDATED_RUN_BACKTEST")
        self.assertLess(res["sl"], res["entry"])
        self.assertGreater(res["tp"], res["entry"])
        self.assertGreaterEqual(res["rr"], 1.5)

    def test_bearish_mtf_smc_signal(self):
        h4 = make_trending_bars(2720.0, -2.5, count=50, tf_sec=14400)
        m15 = make_trending_bars(2660.0, -1.2, count=50, tf_sec=900)
        last_close = m15[-1]["close"]
        res = analyze_mtf_smc(
            "XAUUSD",
            {"H4": h4, "M15": m15},
            {"tradeable": True, "bid": last_close, "ask": last_close + 0.25, "spread": 0.25},
        )
        self.assertEqual(res["decision"], "SELL")
        self.assertGreater(res["sl"], res["entry"])
        self.assertLess(res["tp"], res["entry"])

    def test_wait_on_htf_ltf_conflict(self):
        h4 = make_trending_bars(2580.0, 2.5, count=50, tf_sec=14400)
        m15 = make_trending_bars(2660.0, -1.2, count=50, tf_sec=900)
        res = analyze_mtf_smc(
            "XAUUSD",
            {"H4": h4, "M15": m15},
            {"tradeable": True, "bid": 2630.0, "ask": 2630.2, "spread": 0.2},
        )
        self.assertEqual(res["decision"], "WAIT")
        self.assertTrue(any("conflict" in r.lower() for r in res["reasons"]))

    def test_wait_on_ranging_market_and_wide_spread(self):
        rng = make_ranging_bars()
        res_rng = analyze_mtf_smc(
            "EURUSD",
            {"H4": rng, "M15": rng},
            {"tradeable": True, "bid": 2650.0, "ask": 2650.2, "spread": 0.2},
        )
        self.assertEqual(res_rng["decision"], "WAIT")

        h4 = make_trending_bars(2580.0, 2.5, count=50, tf_sec=14400)
        m15 = make_trending_bars(2640.0, 1.2, count=50, tf_sec=900)
        res_spread = analyze_mtf_smc(
            "XAUUSD",
            {"H4": h4, "M15": m15},
            {"tradeable": True, "bid": 2660.0, "ask": 2669.0, "spread": 9.0},
        )
        self.assertEqual(res_spread["decision"], "WAIT")
        self.assertTrue(any("spread" in r.lower() for r in res_spread["reasons"]))


if __name__ == "__main__":
    unittest.main()
