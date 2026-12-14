import time
from typing import Any, Callable, Dict, List, Optional
from risk_engine import RiskEngine


class MT5Executor:
    """
    Production MT5 execution & synchronization layer:
    - Reads account balance, equity, margin, leverage, and open positions.
    - Reads live broker contract specs for accurate risk calculation.
    - Verifies order fill, rejection, and actual fill price/slippage.
    - Supports modifying SL/TP, closing individual tickets, and emergency Close-All.
    """

    def __init__(self, risk_engine: RiskEngine):
        self.risk_engine = risk_engine
        self.execution_log: List[Dict[str, Any]] = []

    def _log(self, event: str, data: Dict[str, Any]) -> Dict[str, Any]:
        entry = {"ts": time.time(), "event": event, **data}
        self.execution_log.append(entry)
        if len(self.execution_log) > 200:
            self.execution_log = self.execution_log[-200:]
        return entry

    def get_account_state(self, mt5_mod: Any) -> Dict[str, Any]:
        if mt5_mod is None or not mt5_mod.initialize():
            raise RuntimeError("MT5 is not initialized. Log in first.")
        acct = mt5_mod.account_info()
        if acct is None:
            raise RuntimeError("Unable to read MT5 account info.")
        state = {
            "login": getattr(acct, "login", 0),
            "server": getattr(acct, "server", ""),
            "balance": float(getattr(acct, "balance", 0.0)),
            "equity": float(getattr(acct, "equity", 0.0)),
            "margin": float(getattr(acct, "margin", 0.0)),
            "margin_free": float(getattr(acct, "margin_free", 0.0)),
            "margin_level": float(getattr(acct, "margin_level", 0.0)),
            "leverage": int(getattr(acct, "leverage", 100) or 100),
            "currency": getattr(acct, "currency", "USD"),
        }
        self.risk_engine.update_equity_state(state["balance"], state["equity"])
        return state

    def get_symbol_spec(self, mt5_mod: Any, broker_symbol: str) -> Dict[str, Any]:
        info = mt5_mod.symbol_info(broker_symbol)
        if info is None:
            raise RuntimeError(f"Symbol {broker_symbol} info unavailable in MT5")
        digits = int(getattr(info, "digits", 2))
        point = float(getattr(info, "point", 10 ** (-digits)) or (10 ** (-digits)))
        stops_level = int(getattr(info, "trade_stops_level", 0) or 0)
        tick_size = float(getattr(info, "trade_tick_size", point) or point)
        return {
            "symbol": broker_symbol,
            "digits": digits,
            "point": point,
            "stops_level": stops_level,
            "min_stop_dist": max(stops_level * point, tick_size * 5, point * 10),
            "tick_size": tick_size,
            "tick_value": float(getattr(info, "trade_tick_value", 1.0) or 1.0),
            "contract_size": float(getattr(info, "trade_contract_size", 100.0) or 100.0),
            "volume_min": float(getattr(info, "volume_min", 0.01) or 0.01),
            "volume_max": float(getattr(info, "volume_max", 100.0) or 100.0),
            "volume_step": float(getattr(info, "volume_step", 0.01) or 0.01),
            "margin_initial": float(getattr(info, "margin_initial", 0.0) or 0.0),
            "filling_mode": int(getattr(info, "filling_mode", 2) or 2),
            "spread_points": int(getattr(info, "spread", 0) or 0),
        }

    def get_open_positions(self, mt5_mod: Any) -> List[Dict[str, Any]]:
        if mt5_mod is None or not mt5_mod.initialize():
            return []
        raw = mt5_mod.positions_get() or []
        out: List[Dict[str, Any]] = []
        type_buy = getattr(mt5_mod, "POSITION_TYPE_BUY", 0)
        for p in raw:
            out.append({
                "ticket": int(getattr(p, "ticket", 0)),
                "symbol": str(getattr(p, "symbol", "")),
                "direction": "BUY" if getattr(p, "type", 0) == type_buy else "SELL",
                "volume": float(getattr(p, "volume", 0.0)),
                "open_price": float(getattr(p, "price_open", 0.0)),
                "current_price": float(getattr(p, "price_current", 0.0)),
                "sl": float(getattr(p, "sl", 0.0)),
                "tp": float(getattr(p, "tp", 0.0)),
                "profit": float(getattr(p, "profit", 0.0)),
                "magic": int(getattr(p, "magic", 0)),
                "comment": str(getattr(p, "comment", "")),
            })
        return out

    def _pick_filling(self, mt5_mod: Any, filling_mode: int) -> int:
        if filling_mode & 1:
            return getattr(mt5_mod, "ORDER_FILLING_FOK", 0)
        if filling_mode & 2:
            return getattr(mt5_mod, "ORDER_FILLING_IOC", 1)
        return getattr(mt5_mod, "ORDER_FILLING_RETURN", 2)

    def execute_order(
        self,
        mt5_mod: Any,
        resolve_symbol_fn: Callable[[str], str],
        pair: str,
        order_type: str,
        sl: Optional[float] = None,
        tp: Optional[float] = None,
        entry: Optional[float] = None,
        risk_pct: float = 1.0,
        lots_override: Optional[float] = None,
        split_count: int = 1,
        martingale_multiplier: float = 1.0,
        allow_min_lot: bool = False,
    ) -> Dict[str, Any]:
        if mt5_mod is None or not mt5_mod.initialize():
            raise RuntimeError("MT5 is not initialized. Log in first.")

        term = mt5_mod.terminal_info()
        if term is not None and not getattr(term, "trade_allowed", True):
            self._log("ORDER_BLOCKED", {"pair": pair, "reason": "Algo Trading OFF in MT5"})
            raise RuntimeError("Algo Trading is OFF in MT5. Click 'Algo Trading' in MetaTrader 5 so it turns green.")

        broker_sym = resolve_symbol_fn(pair)
        tick = mt5_mod.symbol_info_tick(broker_sym)
        if tick is None:
            raise RuntimeError(f"No live tick for {broker_sym}")

        spec = self.get_symbol_spec(mt5_mod, broker_sym)
        acct = self.get_account_state(mt5_mod)
        positions = self.get_open_positions(mt5_mod)

        ot = order_type.upper()
        is_sell = "SELL" in ot
        direction = "SELL" if is_sell else "BUY"
        digits = spec["digits"]
        tick_size = spec["tick_size"]
        min_stop = spec["min_stop_dist"]

        def _snap(val: float) -> float:
            return round(round(val / tick_size) * tick_size, digits)

        is_pending = ("LIMIT" in ot or "STOP" in ot) and entry is not None and float(entry) > 0
        live_px = float(tick.bid if is_sell else tick.ask)

        # Prevent 10015 Invalid price on LIMIT/STOP orders if price already crossed entry
        if is_pending:
            ep = _snap(float(entry))
            if "BUY LIMIT" in ot and ep >= float(tick.ask) - min_stop:
                is_pending = False
                ot = "MARKET BUY"
            elif "SELL LIMIT" in ot and ep <= float(tick.bid) + min_stop:
                is_pending = False
                ot = "MARKET SELL"
            elif "BUY STOP" in ot and ep <= float(tick.ask) + min_stop:
                is_pending = False
                ot = "MARKET BUY"
            elif "SELL STOP" in ot and ep >= float(tick.bid) - min_stop:
                is_pending = False
                ot = "MARKET SELL"
            req_price = ep if is_pending else live_px
        else:
            req_price = live_px

        req_price = _snap(req_price)

        if sl is None or float(sl) <= 0:
            raise RuntimeError("Stop Loss (SL) is mandatory for safe order execution.")

        # Normalize SL & TP relative to broker live price if reference entry differs (prevents 10016 Invalid stops)
        ref_entry = float(entry) if (entry is not None and float(entry) > 0) else req_price
        sl_dist = abs(ref_entry - float(sl))
        tp_dist = abs(float(tp) - ref_entry) if (tp is not None and float(tp) > 0) else 0.0

        # For market orders where external feed price differs from broker price, preserve SL/TP distance
        if not is_pending and entry is not None and float(entry) > 0 and abs(float(entry) - req_price) > min_stop:
            norm_sl = _snap(req_price + max(sl_dist, min_stop * 2) if is_sell else req_price - max(sl_dist, min_stop * 2))
            norm_tp = _snap((req_price - max(tp_dist, min_stop * 2) if is_sell else req_price + max(tp_dist, min_stop * 2))) if tp_dist > 0 else 0.0
        else:
            if is_sell:
                norm_sl = _snap(max(float(sl), req_price + min_stop * 2))
                norm_tp = _snap(min(float(tp), req_price - min_stop * 2)) if (tp is not None and float(tp) > 0) else 0.0
            else:
                norm_sl = _snap(min(float(sl), req_price - min_stop * 2))
                norm_tp = _snap(max(float(tp), req_price + min_stop * 2)) if (tp is not None and float(tp) > 0) else 0.0

        sl = norm_sl
        tp = norm_tp if norm_tp > 0 else None

        # Run full RiskEngine gate
        use_min_lot = allow_min_lot or (lots_override is not None and lots_override >= spec["volume_min"])
        gate = self.risk_engine.evaluate_trade(
            symbol=pair,
            direction=direction,
            entry_price=req_price,
            sl_price=float(sl),
            risk_pct=risk_pct,
            account=acct,
            symbol_spec=spec,
            open_positions=positions,
            split_count=split_count,
            martingale_multiplier=martingale_multiplier,
            allow_min_lot=use_min_lot,
        )
        if not gate["allowed"]:
            self._log("RISK_REJECTED", {"pair": pair, "direction": direction, "reason": gate["reason"]})
            raise RuntimeError(gate["reason"])

        lots = max(spec["volume_min"], gate["sizing"]["lots_per_entry"])
        if lots_override is not None and lots_override > 0:
            lots = max(spec["volume_min"], min(spec["volume_max"], round(float(lots_override), 2)))

        if is_pending:
            action = getattr(mt5_mod, "TRADE_ACTION_PENDING", 5)
            if "BUY LIMIT" in ot:
                mt5_type = getattr(mt5_mod, "ORDER_TYPE_BUY_LIMIT", 2)
            elif "SELL LIMIT" in ot:
                mt5_type = getattr(mt5_mod, "ORDER_TYPE_SELL_LIMIT", 3)
            elif "BUY STOP" in ot:
                mt5_type = getattr(mt5_mod, "ORDER_TYPE_BUY_STOP", 4)
            else:
                mt5_type = getattr(mt5_mod, "ORDER_TYPE_SELL_STOP", 5)
        else:
            action = getattr(mt5_mod, "TRADE_ACTION_DEAL", 1)
            mt5_type = getattr(mt5_mod, "ORDER_TYPE_SELL", 1) if is_sell else getattr(mt5_mod, "ORDER_TYPE_BUY", 0)

        filling = self._pick_filling(mt5_mod, spec["filling_mode"])
        done_code = getattr(mt5_mod, "TRADE_RETCODE_DONE", 10009)
        placed_code = getattr(mt5_mod, "TRADE_RETCODE_PLACED", 10008)

        fills: List[Dict[str, Any]] = []
        count = max(1, min(6, int(split_count)))
        for _ in range(count):
            if not is_pending:
                fresh_tick = mt5_mod.symbol_info_tick(broker_sym)
                if fresh_tick is not None:
                    req_price = _snap(float(fresh_tick.bid if is_sell else fresh_tick.ask))
            req = {
                "action": action,
                "symbol": broker_sym,
                "volume": lots,
                "type": mt5_type,
                "price": round(req_price, digits),
                "sl": round(float(sl), digits),
                "tp": round(float(tp), digits) if tp else 0.0,
                "deviation": 30,
                "magic": 202612,
                "comment": "Apex AI",
                "type_time": getattr(mt5_mod, "ORDER_TIME_GTC", 0),
                "type_filling": filling,
            }
            res = mt5_mod.order_send(req)
            if res is None or getattr(res, "retcode", None) not in (done_code, placed_code):
                code = getattr(res, "retcode", "ERR")
                cmt = getattr(res, "comment", str(mt5_mod.last_error()))
                self._log("MT5_REJECTED", {"symbol": broker_sym, "retcode": code, "comment": cmt})
                raise RuntimeError(f"MT5 rejected ({code}): {cmt}")

            fill_price = float(getattr(res, "price", req_price) or req_price)
            slippage = round(abs(fill_price - req_price), digits)
            ticket = int(getattr(res, "order", 0))
            fill_rec = {
                "ticket": ticket,
                "symbol": broker_sym,
                "direction": direction,
                "lots": lots,
                "requested_price": round(req_price, digits),
                "fill_price": round(fill_price, digits),
                "slippage": slippage,
                "sl": round(float(sl), digits),
                "tp": round(float(tp), digits) if tp else 0.0,
            }
            fills.append(fill_rec)
            self._log("ORDER_FILLED", fill_rec)

        self.risk_engine.record_order_submitted(pair, direction)
        return {
            "ok": True,
            "symbol": broker_sym,
            "tickets": [f["ticket"] for f in fills],
            "fills": fills,
            "risk_summary": gate["sizing"],
            "projected_margin": gate["projected_margin"],
        }

    def modify_position(self, mt5_mod: Any, ticket: int, sl: Optional[float] = None, tp: Optional[float] = None) -> Dict[str, Any]:
        if mt5_mod is None or not mt5_mod.initialize():
            raise RuntimeError("MT5 not initialized")
        positions = self.get_open_positions(mt5_mod)
        target = next((p for p in positions if p["ticket"] == int(ticket)), None)
        if not target:
            raise RuntimeError(f"Position #{ticket} not found")

        spec = self.get_symbol_spec(mt5_mod, target["symbol"])
        digits = spec["digits"]
        req = {
            "action": getattr(mt5_mod, "TRADE_ACTION_SLTP", 6),
            "symbol": target["symbol"],
            "position": int(ticket),
            "sl": round(float(sl), digits) if sl is not None else target["sl"],
            "tp": round(float(tp), digits) if tp is not None else target["tp"],
        }
        res = mt5_mod.order_send(req)
        done_code = getattr(mt5_mod, "TRADE_RETCODE_DONE", 10009)
        if res is None or getattr(res, "retcode", None) != done_code:
            raise RuntimeError(f"Modify #{ticket} failed: {getattr(res, 'comment', 'ERR')}")
        self._log("POSITION_MODIFIED", {"ticket": ticket, "sl": req["sl"], "tp": req["tp"]})
        return {"ok": True, "ticket": ticket, "sl": req["sl"], "tp": req["tp"]}

    def close_position(self, mt5_mod: Any, ticket: int) -> Dict[str, Any]:
        if mt5_mod is None or not mt5_mod.initialize():
            raise RuntimeError("MT5 not initialized")
        positions = self.get_open_positions(mt5_mod)
        target = next((p for p in positions if p["ticket"] == int(ticket)), None)
        if not target:
            raise RuntimeError(f"Position #{ticket} not found")

        tick = mt5_mod.symbol_info_tick(target["symbol"])
        spec = self.get_symbol_spec(mt5_mod, target["symbol"])
        is_buy = target["direction"] == "BUY"
        close_type = getattr(mt5_mod, "ORDER_TYPE_SELL", 1) if is_buy else getattr(mt5_mod, "ORDER_TYPE_BUY", 0)
        close_price = float(tick.bid if is_buy else tick.ask)

        req = {
            "action": getattr(mt5_mod, "TRADE_ACTION_DEAL", 1),
            "symbol": target["symbol"],
            "volume": target["volume"],
            "type": close_type,
            "position": int(ticket),
            "price": round(close_price, spec["digits"]),
            "deviation": 30,
            "magic": 202612,
            "comment": "Apex Close",
            "type_filling": self._pick_filling(mt5_mod, spec["filling_mode"]),
        }
        res = mt5_mod.order_send(req)
        done_code = getattr(mt5_mod, "TRADE_RETCODE_DONE", 10009)
        if res is None or getattr(res, "retcode", None) != done_code:
            raise RuntimeError(f"Close #{ticket} failed: {getattr(res, 'comment', 'ERR')}")
        fill_price = float(getattr(res, "price", close_price) or close_price)
        self._log("POSITION_CLOSED", {"ticket": ticket, "symbol": target["symbol"], "close_price": fill_price})
        return {"ok": True, "ticket": ticket, "close_price": fill_price}

    def close_all_positions(self, mt5_mod: Any, reason: str = "Emergency Kill Switch") -> Dict[str, Any]:
        self.risk_engine.activate_kill_switch(reason)
        positions = self.get_open_positions(mt5_mod)
        closed, errors = [], []
        for p in positions:
            try:
                closed.append(self.close_position(mt5_mod, p["ticket"]))
            except Exception as exc:
                errors.append({"ticket": p["ticket"], "error": str(exc)})
        self._log("KILL_SWITCH_CLOSE_ALL", {"reason": reason, "closed_count": len(closed), "errors": errors})
        return {"ok": len(errors) == 0, "closed": closed, "errors": errors}
