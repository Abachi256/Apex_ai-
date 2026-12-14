import asyncio
import json
import math
import time
from collections import deque
from datetime import datetime, timezone
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple

TIMEFRAMES: Dict[str, int] = {
    "M1": 60,
    "M5": 300,
    "M15": 900,
    "H1": 3600,
    "H4": 14400,
}

CRYPTO_SYMBOLS = {"BTCUSD", "ETHUSD", "SOLUSD"}
FX_GOLD_SYMBOLS = {"XAUUSD", "EURUSD", "GBPUSD", "USDJPY"}
ALL_SYMBOLS = ["BTCUSD", "ETHUSD", "SOLUSD", "XAUUSD", "EURUSD", "GBPUSD", "USDJPY"]

BINANCE_MAP = {
    "BTCUSD": "BTCUSDT",
    "ETHUSD": "ETHUSDT",
    "SOLUSD": "SOLUSDT",
}


def is_fx_market_closed(now_ts: Optional[float] = None) -> bool:
    """Forex & spot Gold close Friday 22:00 UTC and reopen Sunday 22:00 UTC."""
    dt = datetime.fromtimestamp(now_ts or time.time(), tz=timezone.utc)
    wd = dt.weekday()  # Mon=0 .. Sun=6
    hm = dt.hour * 60 + dt.minute
    if wd == 5:
        return True
    if wd == 4 and hm >= 22 * 60:
        return True
    if wd == 6 and hm < 22 * 60:
        return True
    return False


class MarketDataEngine:
    """
    Live streaming tick & multi-timeframe (M1, M5, M15, H1, H4) candle engine.
    - Uses MT5 broker ticks & candles for XAUUSD, Forex, and broker-validated Crypto.
    - Uses Binance WebSocket + REST backfill for 24/7 Crypto ticks.
    - Never uses PAXGUSDT as a proxy for XAUUSD.
    - Detects stale feeds, auto-reconnects, and blocks trading on stale/closed feeds.
    """

    def __init__(self, stale_threshold_sec: float = 10.0, max_bars: int = 500):
        self.stale_threshold_sec = stale_threshold_sec
        self.max_bars = max_bars
        self.ticks: Dict[str, Dict[str, Any]] = {}
        self.broker_ticks: Dict[str, Dict[str, Any]] = {}
        self.candles: Dict[str, Dict[str, Deque[Dict[str, Any]]]] = {
            sym: {tf: deque(maxlen=max_bars) for tf in TIMEFRAMES}
            for sym in ALL_SYMBOLS
        }
        self.reconnect_counts: Dict[str, int] = {"mt5": 0, "binance_ws": 0}
        self.last_errors: Dict[str, str] = {}
        self._running = False

    def ingest_tick(
        self,
        symbol: str,
        bid: float,
        ask: float,
        ts: Optional[float] = None,
        source: str = "mt5",
        broker_symbol: Optional[str] = None,
        volume: float = 1.0,
    ) -> Dict[str, Any]:
        sym = symbol.upper()
        if sym not in self.candles:
            self.candles[sym] = {tf: deque(maxlen=self.max_bars) for tf in TIMEFRAMES}

        now = float(ts if ts is not None else time.time())
        bid_f = float(bid)
        ask_f = float(ask)
        if bid_f <= 0 or ask_f <= 0 or ask_f < bid_f or math.isnan(bid_f) or math.isnan(ask_f):
            raise ValueError(f"Invalid tick for {sym}: bid={bid}, ask={ask}")

        mid = (bid_f + ask_f) / 2.0
        spread = round(ask_f - bid_f, 6)

        tick_obj = {
            "symbol": sym,
            "broker_symbol": broker_symbol or sym,
            "bid": bid_f,
            "ask": ask_f,
            "mid": mid,
            "spread": spread,
            "ts": now,
            "source": source,
        }
        self.ticks[sym] = tick_obj
        if source == "mt5":
            self.broker_ticks[sym] = tick_obj

        # Construct / update M1, M5, M15, H1, H4 candles live from tick
        for tf, sec in TIMEFRAMES.items():
            bucket = int(now // sec) * sec
            buf = self.candles[sym][tf]
            if buf and buf[-1]["time"] == bucket:
                bar = buf[-1]
                bar["high"] = max(bar["high"], mid)
                bar["low"] = min(bar["low"], mid)
                bar["close"] = mid
                bar["volume"] += volume
            else:
                buf.append(
                    {
                        "time": bucket,
                        "open": mid,
                        "high": mid,
                        "low": mid,
                        "close": mid,
                        "volume": volume,
                    }
                )
        return tick_obj

    def merge_historical_bars(self, symbol: str, tf: str, bars: List[Dict[str, Any]]) -> int:
        """Backfill or merge historical OHLCV bars without overwriting newer live ticks."""
        sym = symbol.upper()
        if tf not in TIMEFRAMES or sym not in self.candles:
            return 0
        existing = {b["time"]: b for b in self.candles[sym][tf]}
        added = 0
        for b in bars:
            t = int(b["time"])
            if t not in existing:
                added += 1
            existing[t] = {
                "time": t,
                "open": float(b["open"]),
                "high": float(b["high"]),
                "low": float(b["low"]),
                "close": float(b["close"]),
                "volume": float(b.get("volume", 0.0)),
            }
        ordered = sorted(existing.values(), key=lambda x: x["time"])[-self.max_bars :]
        self.candles[sym][tf] = deque(ordered, maxlen=self.max_bars)
        return added

    def detect_candle_gaps(self, symbol: str, tf: str) -> List[int]:
        """Return timestamps of missing candle buckets in the stored history."""
        sym = symbol.upper()
        if sym not in self.candles or tf not in TIMEFRAMES:
            return []
        buf = list(self.candles[sym][tf])
        if len(buf) < 2:
            return []
        step = TIMEFRAMES[tf]
        gaps = []
        for i in range(1, len(buf)):
            diff = buf[i]["time"] - buf[i - 1]["time"]
            if diff > step:
                missing_t = buf[i - 1]["time"] + step
                while missing_t < buf[i]["time"]:
                    gaps.append(missing_t)
                    missing_t += step
        return gaps

    def get_feed_status(self, symbol: str, now_ts: Optional[float] = None) -> Dict[str, Any]:
        sym = symbol.upper()
        now = float(now_ts if now_ts is not None else time.time())
        tick = self.ticks.get(sym)

        if sym in FX_GOLD_SYMBOLS and is_fx_market_closed(now):
            return {
                "symbol": sym,
                "status": "MARKET_CLOSED",
                "stale": True,
                "tradeable": False,
                "reason": "Forex & Gold market closed (weekend)",
                "bid": tick["bid"] if tick else None,
                "ask": tick["ask"] if tick else None,
                "spread": tick["spread"] if tick else None,
                "age_sec": round(now - tick["ts"], 2) if tick else None,
                "source": tick["source"] if tick else None,
            }

        if not tick:
            return {
                "symbol": sym,
                "status": "DISCONNECTED",
                "stale": True,
                "tradeable": False,
                "reason": f"No live ticks received for {sym}",
                "bid": None,
                "ask": None,
                "spread": None,
                "age_sec": None,
                "source": None,
            }

        age = now - tick["ts"]
        is_stale = age > self.stale_threshold_sec
        return {
            "symbol": sym,
            "status": "STALE" if is_stale else "LIVE",
            "stale": is_stale,
            "tradeable": not is_stale,
            "reason": f"Feed stale ({age:.1f}s > {self.stale_threshold_sec:.0f}s)" if is_stale else "OK",
            "bid": tick["bid"],
            "ask": tick["ask"],
            "mid": tick["mid"],
            "spread": tick["spread"],
            "age_sec": round(age, 2),
            "source": tick["source"],
            "broker_symbol": tick.get("broker_symbol"),
            "broker_validated": sym in self.broker_ticks,
        }

    def validate_against_broker(self, symbol: str, max_divergence_pct: float = 0.75) -> Tuple[bool, str]:
        """Compare active feed price against live MT5 broker tick if both exist."""
        sym = symbol.upper()
        live = self.ticks.get(sym)
        broker = self.broker_ticks.get(sym)
        if not live:
            return False, f"No live price for {sym}"
        if not broker:
            if sym in FX_GOLD_SYMBOLS:
                return False, f"{sym} requires live MT5 broker feed (no proxy allowed)"
            return True, "Crypto feed active (MT5 broker cross-check unavailable)"
        div_pct = abs(live["mid"] - broker["mid"]) / broker["mid"] * 100.0
        if div_pct > max_divergence_pct:
            return False, f"Price divergence too high: {div_pct:.2f}% vs MT5 broker"
        return True, f"Validated against MT5 ({broker['broker_symbol']}, diff {div_pct:.3f}%)"

    def get_candles(self, symbol: str, tf: str, limit: int = 120) -> Dict[str, Any]:
        sym = symbol.upper()
        if tf not in TIMEFRAMES:
            raise ValueError(f"Unsupported timeframe: {tf}")
        bars = list(self.candles.get(sym, {}).get(tf, []))[-limit:]
        status = self.get_feed_status(sym)
        return {
            "symbol": sym,
            "timeframe": tf,
            "count": len(bars),
            "status": status["status"],
            "stale": status["stale"],
            "candles": bars,
        }

    def get_health_snapshot(self) -> Dict[str, Any]:
        return {
            "symbols": {sym: self.get_feed_status(sym) for sym in ALL_SYMBOLS},
            "reconnect_counts": dict(self.reconnect_counts),
            "last_errors": dict(self.last_errors),
        }

    def sync_from_mt5(self, mt5_mod: Any, resolve_symbol_fn: Callable[[str], str], backfill_bars: int = 120) -> int:
        """Pull live broker ticks + missing M1..H4 candles from MetaTrader 5."""
        if mt5_mod is None:
            return 0
        tf_map = {
            "M1": getattr(mt5_mod, "TIMEFRAME_M1", 1),
            "M5": getattr(mt5_mod, "TIMEFRAME_M5", 5),
            "M15": getattr(mt5_mod, "TIMEFRAME_M15", 15),
            "H1": getattr(mt5_mod, "TIMEFRAME_H1", 16385),
            "H4": getattr(mt5_mod, "TIMEFRAME_H4", 16388),
        }
        updated = 0
        for sym in ALL_SYMBOLS:
            try:
                broker_sym = resolve_symbol_fn(sym)
                tick = mt5_mod.symbol_info_tick(broker_sym)
                if tick and tick.bid > 0 and tick.ask > 0:
                    self.ingest_tick(
                        sym,
                        bid=tick.bid,
                        ask=tick.ask,
                        ts=time.time(),
                        source="mt5",
                        broker_symbol=broker_sym,
                    )
                    updated += 1
                # Backfill if buffer is sparse or has gaps
                for tf_name, mt5_tf in tf_map.items():
                    buf = self.candles[sym][tf_name]
                    if len(buf) < 60 or self.detect_candle_gaps(sym, tf_name):
                        rates = mt5_mod.copy_rates_from_pos(broker_sym, mt5_tf, 0, backfill_bars)
                        if rates is not None and len(rates) > 0:
                            bars = [
                                {
                                    "time": int(r["time"]),
                                    "open": float(r["open"]),
                                    "high": float(r["high"]),
                                    "low": float(r["low"]),
                                    "close": float(r["close"]),
                                    "volume": float(r["tick_volume"]),
                                }
                                for r in rates
                            ]
                            self.merge_historical_bars(sym, tf_name, bars)
            except Exception as exc:
                self.last_errors[f"mt5_{sym}"] = str(exc)
        return updated

    async def backfill_binance_candles(self, client: Any = None) -> None:
        """Backfill M1, M5, M15, H1, H4 crypto candles from Binance REST on startup/reconnect."""
        import urllib.request

        inv_tf = {"M1": "1m", "M5": "5m", "M15": "15m", "H1": "1h", "H4": "4h"}
        for sym, b_sym in BINANCE_MAP.items():
            for tf_name, b_tf in inv_tf.items():
                try:
                    url = f"https://api.binance.com/api/v3/klines?symbol={b_sym}&interval={b_tf}&limit=120"
                    data = await asyncio.to_thread(
                        lambda u=url: json.loads(urllib.request.urlopen(u, timeout=8).read().decode("utf-8"))
                    )
                    if isinstance(data, list) and data:
                        bars = [
                            {
                                "time": int(c[0] // 1000),
                                "open": float(c[1]),
                                "high": float(c[2]),
                                "low": float(c[3]),
                                "close": float(c[4]),
                                "volume": float(c[5]),
                            }
                            for c in data
                        ]
                        self.merge_historical_bars(sym, tf_name, bars)
                except Exception as exc:
                    self.last_errors[f"binance_backfill_{sym}_{tf_name}"] = str(exc)

    async def run_binance_stream(self) -> None:
        """Auto-reconnecting Binance WebSocket stream for 24/7 crypto ticks."""
        try:
            import websockets
        except ImportError:
            self.last_errors["binance_ws"] = "websockets package not installed"
            return

        streams = "/".join(f"{b.lower()}@bookTicker" for b in BINANCE_MAP.values())
        ws_url = f"wss://stream.binance.com:9443/stream?streams={streams}"
        rev_map = {v: k for k, v in BINANCE_MAP.items()}
        backoff = 2

        while self._running:
            try:
                await self.backfill_binance_candles()
                async with websockets.connect(ws_url, ping_interval=20, ping_timeout=10) as ws:
                    backoff = 2
                    async for raw in ws:
                        if not self._running:
                            break
                        msg = json.loads(raw)
                        d = msg.get("data", {})
                        b_sym = d.get("s")
                        if b_sym in rev_map and d.get("b") and d.get("a"):
                            self.ingest_tick(
                                rev_map[b_sym],
                                bid=float(d["b"]),
                                ask=float(d["a"]),
                                ts=time.time(),
                                source="binance_ws",
                            )
            except Exception as exc:
                self.reconnect_counts["binance_ws"] += 1
                self.last_errors["binance_ws"] = str(exc)
                await asyncio.sleep(backoff)
                backoff = min(30, backoff * 2)
