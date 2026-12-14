import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from strategy_engine import validate_strategy, compile_strategy_from_text, run_backtest, compare_strategies
from tests.test_smc_engine import make_trending_bars


class TestStrategyEngine(unittest.TestCase):
    def test_reject_vague_natural_language_strategy(self):
        res = compile_strategy_from_text("Magic Bot", "Buy when it looks good and make money fast")
        self.assertFalse(res["valid"])
        self.assertFalse(res["ready_for_auto_trade"])
        self.assertTrue(len(res["errors"]) >= 1)

    def test_compile_valid_natural_language_strategy(self):
        res = compile_strategy_from_text(
            "London Gold Breakout",
            "Intraday M15 breakout and retest strategy with 1.5x ATR stop loss and 1:2.5 RR",
        )
        self.assertTrue(res["valid"])
        self.assertTrue(res["ready_for_auto_trade"])
        self.assertEqual(res["spec"]["style"], "INTRADAY")
        self.assertEqual(res["spec"]["strategy_type"], "BREAKOUT_RETEST")
        self.assertEqual(res["spec"]["timeframe"], "M15")
        self.assertAlmostEqual(res["spec"]["tp_rr"], 2.5)

    def test_validate_rejects_unsafe_parameters(self):
        res = validate_strategy({
            "name": "Bad",
            "style": "SCALPING",
            "strategy_type": "TREND_FOLLOWING",
            "timeframe": "M5",
            "fast_ema": 21,
            "slow_ema": 9,
            "sl_atr_mult": 0.1,
            "tp_rr": 0.5,
            "entry_rule": "ema",
        })
        self.assertFalse(res["valid"])
        self.assertGreaterEqual(len(res["errors"]), 3)

    def test_realistic_backtest_with_costs_and_comparison(self):
        # Build 120 bars with an up-leg then down-leg so crossovers & continuations trigger
        up = make_trending_bars(2600.0, 1.2, count=70, base_time=1765600000, tf_sec=900)
        dn = make_trending_bars(up[-1]["close"], -1.1, count=70, base_time=up[-1]["time"] + 900, tf_sec=900)
        bars = up + dn

        cont_spec = {
            "name": "EMA Continuation",
            "style": "INTRADAY",
            "strategy_type": "CONTINUATION",
            "timeframe": "M15",
            "fast_ema": 9,
            "slow_ema": 21,
            "min_adx": 15.0,
            "sl_atr_mult": 1.5,
            "tp_rr": 2.0,
            "entry_rule": "pullback_to_fast_ema",
        }
        smc_spec = {
            "name": "SMC Confluence",
            "style": "INTRADAY",
            "strategy_type": "SMC_CONFLUENCE",
            "timeframe": "M15",
            "fast_ema": 9,
            "slow_ema": 21,
            "min_adx": 15.0,
            "sl_atr_mult": 1.5,
            "tp_rr": 2.2,
            "entry_rule": "bos_with_ob_fvg",
        }

        low_cost = run_backtest(cont_spec, bars, initial_balance=5000.0, risk_pct=1.0, spread=0.15, slippage=0.02, commission_per_lot=5.0)
        high_cost = run_backtest(cont_spec, bars, initial_balance=5000.0, risk_pct=1.0, spread=0.60, slippage=0.15, commission_per_lot=15.0)

        self.assertGreater(low_cost["total_trades"], 0)
        for key in ("win_rate_pct", "profit_factor", "expectancy_r", "max_drawdown_pct", "avg_rr", "max_consecutive_losses"):
            self.assertIn(key, low_cost)
        self.assertGreaterEqual(low_cost["net_profit_usd"], high_cost["net_profit_usd"])

        ranked = compare_strategies([cont_spec, smc_spec], bars, initial_balance=5000.0, risk_pct=1.0)
        self.assertEqual(len(ranked), 2)
        self.assertGreaterEqual(ranked[0]["profit_factor"], ranked[1]["profit_factor"])


if __name__ == "__main__":
    unittest.main()
