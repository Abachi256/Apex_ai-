import math
from typing import Any, Dict, List, Optional, Tuple


def compute_atr(bars: List[Dict[str, Any]], period: int = 14) -> Optional[float]:
    if len(bars) < period + 1:
        return None
    trs: List[float] = []
    for i in range(1, len(bars)):
        h = float(bars[i]["high"])
        l = float(bars[i]["low"])
        pc = float(bars[i - 1]["close"])
        tr = max(h - l, abs(h - pc), abs(l - pc))
        trs.append(tr)
    if len(trs) < period:
        return None
    atr = sum(trs[:period]) / period
    for tr in trs[period:]:
        atr = (atr * (period - 1) + tr) / period
    return atr


def compute_adx(bars: List[Dict[str, Any]], period: int = 14) -> Optional[float]:
    if len(bars) < period * 2 + 1:
        return None
    trs, plus_dm, minus_dm = [], [], []
    for i in range(1, len(bars)):
        h = float(bars[i]["high"])
        l = float(bars[i]["low"])
        ph = float(bars[i - 1]["high"])
        pl = float(bars[i - 1]["low"])
        pc = float(bars[i - 1]["close"])
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
        up = h - ph
        dn = pl - l
        plus_dm.append(up if (up > dn and up > 0) else 0.0)
        minus_dm.append(dn if (dn > up and dn > 0) else 0.0)

    sm_tr = sum(trs[:period])
    sm_p = sum(plus_dm[:period])
    sm_m = sum(minus_dm[:period])
    dx_list: List[float] = []
    for i in range(period, len(trs)):
        sm_tr = sm_tr - (sm_tr / period) + trs[i]
        sm_p = sm_p - (sm_p / period) + plus_dm[i]
        sm_m = sm_m - (sm_m / period) + minus_dm[i]
        if sm_tr <= 0:
            continue
        pdi = 100.0 * (sm_p / sm_tr)
        mdi = 100.0 * (sm_m / sm_tr)
        denom = pdi + mdi
        if denom > 0:
            dx_list.append(100.0 * abs(pdi - mdi) / denom)
    if not dx_list:
        return None
    if len(dx_list) < period:
        return sum(dx_list) / len(dx_list)
    adx = sum(dx_list[:period]) / period
    for dx in dx_list[period:]:
        adx = (adx * (period - 1) + dx) / period
    return adx


def find_swings(bars: List[Dict[str, Any]], left: int = 2, right: int = 2) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    highs: List[Dict[str, Any]] = []
    lows: List[Dict[str, Any]] = []
    if len(bars) < left + right + 1:
        return highs, lows
    for i in range(left, len(bars) - right):
        hi = float(bars[i]["high"])
        lo = float(bars[i]["low"])
        if all(hi > float(bars[j]["high"]) for j in range(i - left, i + right + 1) if j != i):
            highs.append({"index": i, "price": hi, "time": bars[i]["time"]})
        if all(lo < float(bars[j]["low"]) for j in range(i - left, i + right + 1) if j != i):
            lows.append({"index": i, "price": lo, "time": bars[i]["time"]})
    return highs, lows


def detect_structure(bars: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Detect market trend, BOS, CHoCH, Order Blocks, Fair Value Gaps, and Liquidity Sweeps."""
    highs, lows = find_swings(bars, left=2, right=2)
    if len(highs) < 2 or len(lows) < 2:
        highs, lows = find_swings(bars, left=1, right=1)
    trend = "RANGING"
    bos: Optional[Dict[str, Any]] = None
    choch: Optional[Dict[str, Any]] = None

    if len(highs) >= 2 and len(lows) >= 2:
        h1, h2 = highs[-2], highs[-1]
        l1, l2 = lows[-2], lows[-1]
        if h2["price"] > h1["price"] and l2["price"] > l1["price"]:
            trend = "BULLISH"
        elif h2["price"] < h1["price"] and l2["price"] < l1["price"]:
            trend = "BEARISH"

    last_close = float(bars[-1]["close"])
    # Check recent closes against last confirmed swing high/low
    if highs:
        last_sh = highs[-1]
        for i in range(last_sh["index"] + 1, len(bars)):
            if float(bars[i]["close"]) > last_sh["price"]:
                evt = {"direction": "BULLISH", "level": last_sh["price"], "break_index": i, "time": bars[i]["time"]}
                if trend == "BEARISH":
                    choch = evt
                else:
                    bos = evt
                trend = "BULLISH"
                break

    if lows:
        last_sl = lows[-1]
        for i in range(last_sl["index"] + 1, len(bars)):
            if float(bars[i]["close"]) < last_sl["price"]:
                evt = {"direction": "BEARISH", "level": last_sl["price"], "break_index": i, "time": bars[i]["time"]}
                if trend == "BULLISH" and choch is None:
                    choch = evt
                elif bos is None:
                    bos = evt
                if choch and choch["direction"] == "BEARISH":
                    trend = "BEARISH"
                elif bos and bos["direction"] == "BEARISH":
                    trend = "BEARISH"
                break

    # Detect Fair Value Gaps (last 30 bars)
    fvgs: List[Dict[str, Any]] = []
    start_fvg = max(2, len(bars) - 30)
    for i in range(start_fvg, len(bars)):
        c0, c2 = bars[i - 2], bars[i]
        if float(c0["high"]) < float(c2["low"]):
            fvgs.append({
                "type": "BULLISH_FVG",
                "bottom": float(c0["high"]),
                "top": float(c2["low"]),
                "mid": (float(c0["high"]) + float(c2["low"])) / 2.0,
                "time": c2["time"],
            })
        elif float(c0["low"]) > float(c2["high"]):
            fvgs.append({
                "type": "BEARISH_FVG",
                "top": float(c0["low"]),
                "bottom": float(c2["high"]),
                "mid": (float(c0["low"]) + float(c2["high"])) / 2.0,
                "time": c2["time"],
            })

    # Detect Order Blocks (last opposing candle before displacement)
    order_blocks: List[Dict[str, Any]] = []
    atr = compute_atr(bars) or 0.0
    start_ob = max(1, len(bars) - 30)
    for i in range(start_ob, len(bars) - 1):
        c_prev = bars[i]
        c_next = bars[i + 1]
        body_next = abs(float(c_next["close"]) - float(c_next["open"]))
        is_disp = atr > 0 and body_next >= 0.8 * atr
        if not is_disp:
            continue
        if float(c_prev["close"]) < float(c_prev["open"]) and float(c_next["close"]) > float(c_next["open"]):
            order_blocks.append({
                "type": "BULLISH_OB",
                "low": float(c_prev["low"]),
                "high": float(c_prev["high"]),
                "mid": (float(c_prev["low"]) + float(c_prev["high"])) / 2.0,
                "time": c_prev["time"],
            })
        elif float(c_prev["close"]) > float(c_prev["open"]) and float(c_next["close"]) < float(c_next["open"]):
            order_blocks.append({
                "type": "BEARISH_OB",
                "low": float(c_prev["low"]),
                "high": float(c_prev["high"]),
                "mid": (float(c_prev["low"]) + float(c_prev["high"])) / 2.0,
                "time": c_prev["time"],
            })

    # Detect Liquidity Sweeps (wick beyond swing high/low, close back inside)
    sweeps: List[Dict[str, Any]] = []
    recent_bars = bars[-10:]
    if highs:
        ref_h = highs[-1]["price"]
        for b in recent_bars:
            if float(b["high"]) > ref_h and float(b["close"]) < ref_h:
                sweeps.append({"type": "BEARISH_SWEEP", "level": ref_h, "time": b["time"]})
                break
    if lows:
        ref_l = lows[-1]["price"]
        for b in recent_bars:
            if float(b["low"]) < ref_l and float(b["close"]) > ref_l:
                sweeps.append({"type": "BULLISH_SWEEP", "level": ref_l, "time": b["time"]})
                break

    return {
        "trend": trend,
        "last_close": last_close,
        "swing_highs": highs[-3:],
        "swing_lows": lows[-3:],
        "bos": bos,
        "choch": choch,
        "order_blocks": order_blocks[-3:],
        "fvgs": fvgs[-3:],
        "liquidity_sweeps": sweeps,
        "atr": atr,
        "adx": compute_adx(bars),
    }


def analyze_mtf_smc(
    symbol: str,
    candles_by_tf: Dict[str, List[Dict[str, Any]]],
    feed_status: Dict[str, Any],
    historical_win_prob: Optional[float] = None,
    min_confidence: int = 65,
    min_rr: float = 1.5,
) -> Dict[str, Any]:
    """
    Multi-timeframe Smart Money Concepts analyzer.
    - Never fabricates prices or signals when data is stale, closed, or insufficient.
    - Separates Setup Confidence (structural evidence score) from Historical Win Probability.
    - Returns genuine WAIT / NO TRADE when evidence is insufficient.
    """
    sym = symbol.upper()
    base_resp: Dict[str, Any] = {
        "symbol": sym,
        "decision": "WAIT",
        "direction": None,
        "entry": None,
        "sl": None,
        "tp": None,
        "rr": None,
        "setup_confidence": 0,
        "win_probability": historical_win_prob,
        "win_probability_status": (
            f"Backtest verified ({historical_win_prob:.1f}%)"
            if historical_win_prob is not None
            else "UNVALIDATED_RUN_BACKTEST"
        ),
        "reasons": [],
        "htf_bias": "UNKNOWN",
        "ltf_structure": {},
    }

    if not feed_status.get("tradeable", False):
        base_resp["reasons"].append(f"Market feed not tradeable: {feed_status.get('reason', 'DISCONNECTED')}")
        return base_resp

    # Choose HTF (H4 or H1) and LTF (M15 or M5)
    htf_tf = "H4" if len(candles_by_tf.get("H4", [])) >= 30 else "H1"
    ltf_tf = "M15" if len(candles_by_tf.get("M15", [])) >= 30 else "M5"
    htf_bars = candles_by_tf.get(htf_tf, [])
    ltf_bars = candles_by_tf.get(ltf_tf, [])

    if len(htf_bars) < 30 or len(ltf_bars) < 30:
        base_resp["reasons"].append(
            f"Insufficient candle history ({htf_tf}={len(htf_bars)}, {ltf_tf}={len(ltf_bars)}; need >=30 bars)"
        )
        return base_resp

    htf = detect_structure(htf_bars)
    ltf = detect_structure(ltf_bars)
    base_resp["htf_bias"] = htf["trend"]
    base_resp["ltf_structure"] = {
        "timeframe": ltf_tf,
        "htf_timeframe": htf_tf,
        "trend": ltf["trend"],
        "bos": ltf["bos"],
        "choch": ltf["choch"],
        "order_blocks_count": len(ltf["order_blocks"]),
        "fvgs_count": len(ltf["fvgs"]),
        "liquidity_sweeps": ltf["liquidity_sweeps"],
        "atr": ltf["atr"],
        "adx": ltf["adx"],
    }

    atr = ltf["atr"] or 0.0
    if atr <= 0:
        base_resp["reasons"].append("ATR is zero; flat or invalid candle range")
        return base_resp

    spread = float(feed_status.get("spread") or 0.0)
    if spread > 0.35 * atr:
        base_resp["reasons"].append(f"Spread ({spread}) exceeds 35% of {ltf_tf} ATR ({atr:.4f})")
        return base_resp

    # Determine candidate direction from HTF + LTF alignment
    if htf["trend"] == "RANGING" or ltf["trend"] == "RANGING":
        base_resp["reasons"].append(f"No clear directional structure (HTF={htf['trend']}, LTF={ltf['trend']})")
        return base_resp

    if htf["trend"] != ltf["trend"]:
        base_resp["reasons"].append(f"HTF/LTF conflict ({htf_tf}={htf['trend']} vs {ltf_tf}={ltf['trend']})")
        return base_resp

    direction = "BUY" if htf["trend"] == "BULLISH" else "SELL"
    score = 0
    reasons: List[str] = []

    # 1. HTF + LTF alignment (+25)
    score += 25
    reasons.append(f"{htf_tf} & {ltf_tf} aligned {htf['trend']}")

    # 2. BOS or CHoCH on LTF (+25)
    if ltf["bos"] and ((direction == "BUY" and ltf["bos"]["direction"] == "BULLISH") or (direction == "SELL" and ltf["bos"]["direction"] == "BEARISH")):
        score += 25
        reasons.append(f"{ltf_tf} BOS confirmed at {ltf['bos']['level']:.5g}")
    elif ltf["choch"] and ((direction == "BUY" and ltf["choch"]["direction"] == "BULLISH") or (direction == "SELL" and ltf["choch"]["direction"] == "BEARISH")):
        score += 25
        reasons.append(f"{ltf_tf} CHoCH reversal confirmed at {ltf['choch']['level']:.5g}")

    # 3. Order Block or FVG confluence (+20)
    matching_ob = [ob for ob in ltf["order_blocks"] if (direction == "BUY" and ob["type"] == "BULLISH_OB") or (direction == "SELL" and ob["type"] == "BEARISH_OB")]
    matching_fvg = [f for f in ltf["fvgs"] if (direction == "BUY" and f["type"] == "BULLISH_FVG") or (direction == "SELL" and f["type"] == "BEARISH_FVG")]
    if matching_ob:
        score += 12
        reasons.append(f"Active {matching_ob[-1]['type']} zone")
    if matching_fvg:
        score += 10
        reasons.append(f"Active {matching_fvg[-1]['type']} imbalance")

    # 4. Liquidity sweep (+15)
    matching_sweep = [s for s in ltf["liquidity_sweeps"] if (direction == "BUY" and s["type"] == "BULLISH_SWEEP") or (direction == "SELL" and s["type"] == "BEARISH_SWEEP")]
    if matching_sweep:
        score += 15
        reasons.append(f"Liquidity sweep at {matching_sweep[-1]['level']:.5g}")

    # 5. ADX trend strength (+15 if >= 20)
    adx = ltf["adx"]
    if adx is not None and adx >= 20.0:
        score += 15
        reasons.append(f"ADX({adx:.1f}) confirms trend momentum")
    elif adx is not None and adx < 16.0:
        score -= 10
        reasons.append(f"Weak ADX({adx:.1f}) reduces confidence")

    # Smart Order Type & Zone-Specific Entry (MARKET vs LIMIT pullback zone vs STOP breakout)
    live_px = float(feed_status.get("ask") if direction == "BUY" else feed_status.get("bid"))
    order_type = f"MARKET {direction}"
    entry = live_px
    zone_reason = "Immediate market execution at live price"

    if direction == "BUY":
        zone_candidates = [ob["mid"] for ob in matching_ob if ob["mid"] < live_px - 0.35 * atr] + [
            f["mid"] for f in matching_fvg if f["mid"] < live_px - 0.35 * atr
        ]
        if zone_candidates and (live_px - max(zone_candidates)) > 0.8 * atr:
            entry = max(zone_candidates)
            order_type = "BUY LIMIT"
            zone_reason = f"BUY LIMIT at pullback OB/FVG zone ({entry:.5g} < live {live_px:.5g})"
        elif ltf["swing_highs"] and live_px < ltf["swing_highs"][-1]["price"] - 0.25 * atr and (ltf["swing_highs"][-1]["price"] - live_px) < 1.2 * atr:
            entry = ltf["swing_highs"][-1]["price"] + 0.1 * atr
            order_type = "BUY STOP"
            zone_reason = f"BUY STOP above structure breakout ({entry:.5g} > live {live_px:.5g})"

        struct_low = ltf["swing_lows"][-1]["price"] if ltf["swing_lows"] else (entry - 1.5 * atr)
        sl = min(struct_low - 0.3 * atr, entry - 1.0 * atr)
        risk = max(entry - sl, atr * 0.5)
        tp = entry + max(2.0 * risk, 2.5 * atr)
        if ltf["swing_highs"] and ltf["swing_highs"][-1]["price"] > entry + 1.6 * risk:
            tp = ltf["swing_highs"][-1]["price"]
    else:
        zone_candidates = [ob["mid"] for ob in matching_ob if ob["mid"] > live_px + 0.35 * atr] + [
            f["mid"] for f in matching_fvg if f["mid"] > live_px + 0.35 * atr
        ]
        if zone_candidates and (min(zone_candidates) - live_px) > 0.8 * atr:
            entry = min(zone_candidates)
            order_type = "SELL LIMIT"
            zone_reason = f"SELL LIMIT at pullback OB/FVG zone ({entry:.5g} > live {live_px:.5g})"
        elif ltf["swing_lows"] and live_px > ltf["swing_lows"][-1]["price"] + 0.25 * atr and (live_px - ltf["swing_lows"][-1]["price"]) < 1.2 * atr:
            entry = ltf["swing_lows"][-1]["price"] - 0.1 * atr
            order_type = "SELL STOP"
            zone_reason = f"SELL STOP below structure breakout ({entry:.5g} < live {live_px:.5g})"

        struct_high = ltf["swing_highs"][-1]["price"] if ltf["swing_highs"] else (entry + 1.5 * atr)
        sl = max(struct_high + 0.3 * atr, entry + 1.0 * atr)
        risk = max(sl - entry, atr * 0.5)
        tp = entry - max(2.0 * risk, 2.5 * atr)
        if ltf["swing_lows"] and ltf["swing_lows"][-1]["price"] < entry - 1.6 * risk:
            tp = ltf["swing_lows"][-1]["price"]
    reasons.append(zone_reason)

    rr = round(abs(tp - entry) / risk, 2) if risk > 0 else 0.0
    if rr >= 2.0:
        score += 5

    score = max(0, min(100, score))
    base_resp["setup_confidence"] = score
    base_resp["reasons"] = reasons

    if score < min_confidence:
        base_resp["reasons"].append(f"WAIT: Setup confidence {score}% < {min_confidence}% threshold")
        return base_resp

    if rr < min_rr:
        base_resp["reasons"].append(f"WAIT: Risk-to-Reward {rr} < {min_rr} minimum")
        return base_resp

    digits = 2 if entry > 50 else 5
    base_resp["decision"] = direction
    base_resp["direction"] = direction
    base_resp["order_type"] = order_type
    base_resp["entry"] = round(entry, digits)
    base_resp["sl"] = round(sl, digits)
    base_resp["tp"] = round(tp, digits)
    base_resp["rr"] = rr
    return base_resp
