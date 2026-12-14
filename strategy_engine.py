import math
import re
from typing import Any, Dict, List, Optional, Tuple
from smc_engine import compute_atr, compute_adx


VALID_STYLES = {"SCALPING", "INTRADAY", "SWING"}
VALID_TYPES = {"BREAKOUT_RETEST", "TREND_FOLLOWING", "CONTINUATION", "SMC_CONFLUENCE"}
VALID_TIMEFRAMES = {"M1", "M5", "M15", "H1", "H4"}


def _ema_series(values: List[float], period: int) -> List[Optional[float]]:
    out: List[Optional[float]] = [None] * len(values)
    if len(values) < period:
        return out
    k = 2.0 / (period + 1)
    ema = sum(values[:period]) / period
    out[period - 1] = ema
    for i in range(period, len(values)):
        ema = values[i] * k + ema * (1.0 - k)
        out[i] = ema
    return out


def validate_strategy(spec: Dict[str, Any]) -> Dict[str, Any]:
    """
    Validate that a strategy specification has concrete, executable rules.
    Returns {valid, ready_for_auto_trade, errors, normalized_spec}.
    """
    errors: List[str] = []
    name = str(spec.get("name", "")).strip()
    if len(name) < 3:
        errors.append("Strategy name must be at least 3 characters.")

    style = str(spec.get("style", "")).upper().strip()
    if style not in VALID_STYLES:
        errors.append(f"Invalid style '{style}'. Must be one of {sorted(VALID_STYLES)}.")

    stype = str(spec.get("strategy_type", "")).upper().strip()
    if stype not in VALID_TYPES:
        errors.append(f"Invalid strategy_type '{stype}'. Must be one of {sorted(VALID_TYPES)}.")

    tf = str(spec.get("timeframe", "")).upper().strip()
    if tf not in VALID_TIMEFRAMES:
        errors.append(f"Invalid timeframe '{tf}'. Must be one of {sorted(VALID_TIMEFRAMES)}.")

    try:
        sl_atr = float(spec.get("sl_atr_mult", 0))
    except (TypeError, ValueError):
        sl_atr = 0.0
    if not (0.3 <= sl_atr <= 5.0):
        errors.append("sl_atr_mult must be between 0.3 and 5.0.")

    try:
        tp_rr = float(spec.get("tp_rr", 0))
    except (TypeError, ValueError):
        tp_rr = 0.0
    if not (1.2 <= tp_rr <= 10.0):
        errors.append("tp_rr (Risk:Reward) must be between 1.2 and 10.0.")

    try:
        fast_ema = int(spec.get("fast_ema", 9))
        slow_ema = int(spec.get("slow_ema", 21))
    except (TypeError, ValueError):
        fast_ema, slow_ema = 0, 0
    if fast_ema < 2 or slow_ema <= fast_ema:
        errors.append("fast_ema must be >= 2 and slow_ema must be > fast_ema.")

    try:
        min_adx = float(spec.get("min_adx", 18.0))
    except (TypeError, ValueError):
        min_adx = -1.0
    if not (0.0 <= min_adx <= 60.0):
        errors.append("min_adx must be between 0 and 60.")

    entry_rule = str(spec.get("entry_rule", "")).strip()
    if not entry_rule:
        errors.append("Missing explicit entry_rule.")

    valid = len(errors) == 0
    normalized = {
        "name": name or "Unnamed Strategy",
        "style": style,
        "strategy_type": stype,
        "timeframe": tf,
        "fast_ema": fast_ema,
        "slow_ema": slow_ema,
        "min_adx": min_adx,
        "sl_atr_mult": sl_atr,
        "tp_rr": tp_rr,
        "entry_rule": entry_rule,
    }
    return {
        "valid": valid,
        "ready_for_auto_trade": valid,
        "errors": errors,
        "spec": normalized,
    }


def compile_strategy_from_text(name: str, description: str) -> Dict[str, Any]:
    """
    Parse a natural-language strategy description into an executable StrategySpec and validate it.
    Rejects vague descriptions instead of guessing unsafe defaults.
    """
    txt = (description or "").lower()
    if len(txt.strip()) < 15:
        return {
            "valid": False,
            "ready_for_auto_trade": False,
            "errors": ["Description too short. Specify style/timeframe, entry trigger (e.g. breakout retest, EMA trend, continuation), SL ATR, and R:R."],
            "spec": None,
        }

    # Detect style & timeframe
    if re.search(r"\b(scalp|scalping|m1|m5)\b", txt):
        style = "SCALPING"
        tf = "M1" if re.search(r"\bm1\b", txt) else "M5"
    elif re.search(r"\b(swing|h4)\b", txt):
        style = "SWING"
        tf = "H4"
    elif re.search(r"\b(intraday|m15|h1)\b", txt):
        style = "INTRADAY"
        tf = "H1" if re.search(r"\bh1\b", txt) else "M15"
    else:
        style = ""
        tf = ""

    # Detect strategy type
    if "breakout" in txt and "retest" in txt:
        stype = "BREAKOUT_RETEST"
        entry_rule = "breakout_above_swing_and_retest"
    elif "continuation" in txt or "pullback" in txt:
        stype = "CONTINUATION"
        entry_rule = "pullback_to_fast_ema_in_trend"
    elif "smc" in txt or "order block" in txt or "bos" in txt or "fvg" in txt:
        stype = "SMC_CONFLUENCE"
        entry_rule = "bos_with_ob_fvg_alignment"
    elif "trend" in txt or "ema" in txt or "cross" in txt:
        stype = "TREND_FOLLOWING"
        entry_rule = "fast_slow_ema_trend_adx"
    else:
        stype = ""
        entry_rule = ""

    # Extract optional R:R (e.g. "1:2", "2.5R", "rr 2")
    tp_rr = 2.0
    m_rr = re.search(r"(?:1\s*:\s*(\d+(?:\.\d+)?)|(\d+(?:\.\d+)?)\s*r\b|rr\s*(\d+(?:\.\d+)?))", txt)
    if m_rr:
        tp_rr = float(m_rr.group(1) or m_rr.group(2) or m_rr.group(3))

    sl_atr = 1.5
    m_sl = re.search(r"(\d+(?:\.\d+)?)\s*x?\s*atr", txt)
    if m_sl:
        sl_atr = float(m_sl.group(1))

    raw_spec = {
        "name": name,
        "style": style,
        "strategy_type": stype,
        "timeframe": tf,
        "fast_ema": 9,
        "slow_ema": 21,
        "min_adx": 18.0,
        "sl_atr_mult": sl_atr,
        "tp_rr": tp_rr,
        "entry_rule": entry_rule,
    }
    return validate_strategy(raw_spec)


def _generate_signal_at_bar(
    bars: List[Dict[str, Any]],
    i: int,
    spec: Dict[str, Any],
    ema_fast: List[Optional[float]],
    ema_slow: List[Optional[float]],
) -> Optional[str]:
    if i < 25 or ema_fast[i] is None or ema_slow[i] is None or ema_fast[i - 1] is None or ema_slow[i - 1] is None:
        return None

    stype = spec["strategy_type"]
    c = float(bars[i]["close"])
    prev_c = float(bars[i - 1]["close"])
    lo = float(bars[i]["low"])
    hi = float(bars[i]["high"])
    ef, es = ema_fast[i], ema_slow[i]
    ef_p, es_p = ema_fast[i - 1], ema_slow[i - 1]

    if stype == "TREND_FOLLOWING":
        # Fresh EMA crossover or aligned momentum
        if ef_p <= es_p and ef > es and c > ef:
            return "BUY"
        if ef_p >= es_p and ef < es and c < ef:
            return "SELL"
    elif stype == "CONTINUATION":
        # Trend aligned + pullback touch to fast EMA + continuation close
        if ef > es and lo <= ef and c > ef and c > prev_c:
            return "BUY"
        if ef < es and hi >= ef and c < ef and c < prev_c:
            return "SELL"
    elif stype == "BREAKOUT_RETEST":
        lookback_high = max(float(b["high"]) for b in bars[i - 12 : i - 2])
        lookback_low = min(float(b["low"]) for b in bars[i - 12 : i - 2])
        # Prior bar broke out, current bar retests near level and holds
        if prev_c > lookback_high and lo <= lookback_high * 1.0015 and c > lookback_high:
            return "BUY"
        if prev_c < lookback_low and hi >= lookback_low * 0.9985 and c < lookback_low:
            return "SELL"
    elif stype == "SMC_CONFLUENCE":
        # Displacement + FVG / swing break in direction of slow EMA
        prev_swing_h = max(float(b["high"]) for b in bars[i - 10 : i])
        prev_swing_l = min(float(b["low"]) for b in bars[i - 10 : i])
        if c > prev_swing_h and ef > es:
            return "BUY"
        if c < prev_swing_l and ef < es:
            return "SELL"
    return None


def run_backtest(
    spec: Dict[str, Any],
    bars: List[Dict[str, Any]],
    initial_balance: float = 1000.0,
    risk_pct: float = 1.0,
    spread: float = 0.25,
    slippage: float = 0.05,
    commission_per_lot: float = 7.0,
    contract_size: float = 100.0,
) -> Dict[str, Any]:
    """
    Realistic bar-by-bar backtester incorporating spread, slippage, and commission.
    """
    val = validate_strategy(spec)
    if not val["valid"]:
        raise ValueError(f"Invalid strategy: {'; '.join(val['errors'])}")
    norm = val["spec"]

    if len(bars) < 40:
        raise ValueError("Need at least 40 historical bars to run a backtest.")

    closes = [float(b["close"]) for b in bars]
    ema_fast = _ema_series(closes, norm["fast_ema"])
    ema_slow = _ema_series(closes, norm["slow_ema"])

    balance = float(initial_balance)
    peak_equity = balance
    max_dd_pct = 0.0
    trades: List[Dict[str, Any]] = []
    open_trade: Optional[Dict[str, Any]] = None

    for i in range(25, len(bars)):
        bar = bars[i]
        hi = float(bar["high"])
        lo = float(bar["low"])
        t = bar["time"]

        # Manage open trade first (conservative: check SL before TP on same bar)
        if open_trade is not None:
            d = open_trade["direction"]
            sl = open_trade["sl"]
            tp = open_trade["tp"]
            exit_price: Optional[float] = None
            outcome = ""
            if d == "BUY":
                if lo <= sl:
                    exit_price = sl - slippage
                    outcome = "LOSS"
                elif hi >= tp:
                    exit_price = tp - slippage
                    outcome = "WIN"
            else:
                if hi + spread >= sl:
                    exit_price = sl + slippage
                    outcome = "LOSS"
                elif lo + spread <= tp:
                    exit_price = tp + slippage
                    outcome = "WIN"

            if exit_price is not None:
                lots = open_trade["lots"]
                raw_diff = (exit_price - open_trade["entry"]) if d == "BUY" else (open_trade["entry"] - exit_price)
                gross_pnl = raw_diff * contract_size * lots
                comm = commission_per_lot * lots
                net_pnl = gross_pnl - comm
                balance += net_pnl
                peak_equity = max(peak_equity, balance)
                dd = ((peak_equity - balance) / peak_equity * 100.0) if peak_equity > 0 else 0.0
                max_dd_pct = max(max_dd_pct, dd)
                r_mult = net_pnl / open_trade["risk_usd"] if open_trade["risk_usd"] > 0 else 0.0
                trades.append({
                    "direction": d,
                    "entry": round(open_trade["entry"], 5),
                    "exit": round(exit_price, 5),
                    "lots": lots,
                    "net_pnl": round(net_pnl, 2),
                    "r_multiple": round(r_mult, 2),
                    "outcome": "WIN" if net_pnl > 0 else "LOSS",
                    "exit_time": t,
                })
                open_trade = None
            continue

        # Look for new entry
        sig = _generate_signal_at_bar(bars, i, norm, ema_fast, ema_slow)
        if sig is None:
            continue

        atr = compute_atr(bars[: i + 1], period=14)
        if not atr or atr <= 0:
            continue
        adx = compute_adx(bars[: i + 1], period=14)
        if adx is not None and adx < norm["min_adx"]:
            continue

        mid = float(bar["close"])
        sl_dist = norm["sl_atr_mult"] * atr
        tp_dist = sl_dist * norm["tp_rr"]

        if sig == "BUY":
            entry = mid + (spread / 2.0) + slippage
            sl = entry - sl_dist
            tp = entry + tp_dist
        else:
            entry = mid - (spread / 2.0) - slippage
            sl = entry + sl_dist
            tp = entry - tp_dist

        risk_usd = balance * (risk_pct / 100.0)
        raw_lots = risk_usd / (sl_dist * contract_size) if (sl_dist * contract_size) > 0 else 0.0
        lots = round(math.floor(raw_lots * 100.0) / 100.0, 2)
        if lots < 0.01:
            continue  # Skip trade rather than silently violating risk budget

        open_trade = {
            "direction": sig,
            "entry": entry,
            "sl": sl,
            "tp": tp,
            "lots": lots,
            "risk_usd": sl_dist * contract_size * lots,
            "entry_time": t,
        }

    total = len(trades)
    wins = [tr for tr in trades if tr["net_pnl"] > 0]
    losses = [tr for tr in trades if tr["net_pnl"] <= 0]
    gross_win = sum(tr["net_pnl"] for tr in wins)
    gross_loss = abs(sum(tr["net_pnl"] for tr in losses))

    win_rate = round(len(wins) / total * 100.0, 2) if total else 0.0
    profit_factor = round(gross_win / gross_loss, 2) if gross_loss > 0 else (99.99 if gross_win > 0 else 0.0)
    expectancy_usd = round(sum(tr["net_pnl"] for tr in trades) / total, 2) if total else 0.0
    expectancy_r = round(sum(tr["r_multiple"] for tr in trades) / total, 2) if total else 0.0
    avg_rr = round(sum(tr["r_multiple"] for tr in wins) / len(wins), 2) if wins else 0.0

    max_consec_losses = 0
    cur_losses = 0
    for tr in trades:
        if tr["net_pnl"] <= 0:
            cur_losses += 1
            max_consec_losses = max(max_consec_losses, cur_losses)
        else:
            cur_losses = 0

    return {
        "strategy": norm["name"],
        "style": norm["style"],
        "strategy_type": norm["strategy_type"],
        "timeframe": norm["timeframe"],
        "total_trades": total,
        "wins": len(wins),
        "losses": len(losses),
        "win_rate_pct": win_rate,
        "profit_factor": profit_factor,
        "expectancy_usd": expectancy_usd,
        "expectancy_r": expectancy_r,
        "avg_rr": avg_rr,
        "max_drawdown_pct": round(max_dd_pct, 2),
        "max_consecutive_losses": max_consec_losses,
        "net_profit_usd": round(balance - initial_balance, 2),
        "ending_balance_usd": round(balance, 2),
        "costs_applied": {
            "spread": spread,
            "slippage": slippage,
            "commission_per_lot": commission_per_lot,
        },
        "recent_trades": trades[-15:],
    }


def compare_strategies(
    specs: List[Dict[str, Any]],
    bars: List[Dict[str, Any]],
    **backtest_kwargs: Any,
) -> List[Dict[str, Any]]:
    results = [run_backtest(s, bars, **backtest_kwargs) for s in specs]
    results.sort(key=lambda r: (r["profit_factor"], r["expectancy_r"], -r["max_drawdown_pct"]), reverse=True)
    return results
