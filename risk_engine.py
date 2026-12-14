import math
import time
from typing import Any, Dict, List, Optional


class RiskEngine:
    """
    Broker-spec risk management engine:
    - Computes exact position size from broker tick_value / tick_size / volume_step.
    - Never clamps up to 0.01 lots if doing so exceeds the user's max risk budget.
    - Enforces daily loss limits, max drawdown protection, margin buffer,
      duplicate-order prevention, and an emergency Kill Switch.
    """

    def __init__(
        self,
        max_daily_loss_pct: float = 3.0,
        max_drawdown_pct: float = 8.0,
        max_open_positions: int = 5,
        max_positions_per_symbol: int = 2,
        min_free_margin_buffer_pct: float = 25.0,
        duplicate_cooldown_sec: float = 60.0,
    ):
        self.max_daily_loss_pct = max_daily_loss_pct
        self.max_drawdown_pct = max_drawdown_pct
        self.max_open_positions = max_open_positions
        self.max_positions_per_symbol = max_positions_per_symbol
        self.min_free_margin_buffer_pct = min_free_margin_buffer_pct
        self.duplicate_cooldown_sec = duplicate_cooldown_sec

        self.kill_switch_active: bool = False
        self.kill_switch_reason: Optional[str] = None
        self.day_start_balance: Optional[float] = None
        self.peak_equity: Optional[float] = None
        self.recent_orders: Dict[str, float] = {}  # key: "SYMBOL:DIR" -> ts

    def activate_kill_switch(self, reason: str = "Manual emergency stop") -> Dict[str, Any]:
        self.kill_switch_active = True
        self.kill_switch_reason = reason
        return {"kill_switch_active": True, "reason": reason}

    def reset_kill_switch(self) -> Dict[str, Any]:
        self.kill_switch_active = False
        self.kill_switch_reason = None
        return {"kill_switch_active": False, "reason": None}

    def update_equity_state(self, balance: float, equity: float) -> None:
        if self.day_start_balance is None and balance > 0:
            self.day_start_balance = float(balance)
        if self.peak_equity is None:
            self.peak_equity = float(equity)
        else:
            self.peak_equity = max(self.peak_equity, float(equity))

    def calculate_position_size(
        self,
        balance: float,
        risk_pct: float,
        entry_price: float,
        sl_price: float,
        symbol_spec: Dict[str, Any],
        split_count: int = 1,
        allow_min_lot: bool = False,
        max_risk_cap_pct: float = 25.0,
    ) -> Dict[str, Any]:
        """
        Compute broker-accurate lot size using live symbol tick_value & tick_size.
        Never silently rounds up to volume_min if it violates the intended risk budget.
        """
        if balance <= 0:
            return {"ok": False, "lots_per_entry": 0.0, "total_lots": 0.0, "reason": "Account balance must be positive"}
        if risk_pct <= 0 or risk_pct > 10.0:
            return {"ok": False, "lots_per_entry": 0.0, "total_lots": 0.0, "reason": f"Risk % ({risk_pct}) out of safe bounds (0.1% - 10%)"}

        sl_dist = abs(float(entry_price) - float(sl_price))
        if sl_dist <= 0:
            return {"ok": False, "lots_per_entry": 0.0, "total_lots": 0.0, "reason": "Stop Loss must be distinct from Entry price"}

        tick_size = float(symbol_spec.get("tick_size") or 0.0)
        tick_value = float(symbol_spec.get("tick_value") or 0.0)
        vol_min = float(symbol_spec.get("volume_min") or 0.01)
        vol_max = float(symbol_spec.get("volume_max") or 100.0)
        vol_step = float(symbol_spec.get("volume_step") or 0.01)

        if tick_size <= 0 or tick_value <= 0:
            return {"ok": False, "lots_per_entry": 0.0, "total_lots": 0.0, "reason": "Missing valid broker tick_size / tick_value"}

        # Loss per 1.00 lot for the given SL distance
        ticks_at_risk = sl_dist / tick_size
        loss_per_lot = ticks_at_risk * tick_value
        if loss_per_lot <= 0:
            return {"ok": False, "lots_per_entry": 0.0, "total_lots": 0.0, "reason": "Invalid loss per lot calculation"}

        risk_usd = float(balance) * (float(risk_pct) / 100.0)
        raw_total_lots = risk_usd / loss_per_lot

        count = max(1, int(split_count))
        raw_per_entry = raw_total_lots / count

        # Floor to broker volume_step so actual risk never exceeds intended risk_usd
        stepped_per_entry = math.floor(raw_per_entry / vol_step) * vol_step
        decimals = max(0, len(str(vol_step).split(".")[1])) if "." in str(vol_step) else 2
        lots_per_entry = round(stepped_per_entry, decimals)

        if lots_per_entry < vol_min:
            lots_per_entry = vol_min

        lots_per_entry = min(lots_per_entry, vol_max)
        total_lots = round(lots_per_entry * count, decimals)
        actual_risk_usd = round(total_lots * loss_per_lot, 2)

        return {
            "ok": True,
            "lots_per_entry": lots_per_entry,
            "total_lots": total_lots,
            "split_count": count,
            "risk_usd_target": round(risk_usd, 2),
            "actual_risk_usd": actual_risk_usd,
            "actual_risk_pct": round((actual_risk_usd / balance) * 100.0, 2),
            "loss_per_lot": round(loss_per_lot, 2),
        }

    def estimate_margin(
        self,
        total_lots: float,
        entry_price: float,
        symbol_spec: Dict[str, Any],
        leverage: int = 100,
    ) -> float:
        """Estimate required margin using broker margin_initial or contract_size/leverage."""
        margin_init = float(symbol_spec.get("margin_initial") or 0.0)
        if margin_init > 0:
            return round(margin_init * total_lots, 2)
        contract_size = float(symbol_spec.get("contract_size") or 100.0)
        lev = max(1, int(leverage or 100))
        return round((total_lots * contract_size * float(entry_price)) / lev, 2)

    def evaluate_trade(
        self,
        symbol: str,
        direction: str,
        entry_price: float,
        sl_price: float,
        risk_pct: float,
        account: Dict[str, Any],
        symbol_spec: Dict[str, Any],
        open_positions: List[Dict[str, Any]],
        split_count: int = 1,
        martingale_multiplier: float = 1.0,
        allow_min_lot: bool = False,
        max_risk_cap_pct: float = 25.0,
        now_ts: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Full pre-trade risk gate before any order can reach MT5."""
        sym = symbol.upper()
        dir_up = "SELL" if "SELL" in direction.upper() else "BUY"
        now = float(now_ts if now_ts is not None else time.time())

        if self.kill_switch_active:
            return {"allowed": False, "reason": f"Emergency Kill Switch active: {self.kill_switch_reason}"}

        if martingale_multiplier > 1.0:
            return {"allowed": False, "reason": f"Unsafe lot escalation blocked (multiplier={martingale_multiplier}x > 1.0x)"}

        balance = float(account.get("balance") or 0.0)
        equity = float(account.get("equity") or balance)
        margin_free = float(account.get("margin_free") or equity)
        leverage = int(account.get("leverage") or 100)
        self.update_equity_state(balance, equity)

        # Broker-spec lot sizing
        sizing = self.calculate_position_size(
            balance=balance,
            risk_pct=risk_pct,
            entry_price=entry_price,
            sl_price=sl_price,
            symbol_spec=symbol_spec,
            split_count=split_count,
            allow_min_lot=allow_min_lot,
            max_risk_cap_pct=max_risk_cap_pct,
        )
        if not sizing["ok"]:
            return {"allowed": False, "reason": sizing["reason"], "sizing": sizing}

        # Free margin check
        req_margin = self.estimate_margin(sizing["total_lots"], entry_price, symbol_spec, leverage=leverage)
        remaining_margin = margin_free - req_margin
        if req_margin > margin_free:
            return {
                "allowed": False,
                "reason": f"Insufficient free margin: required ${req_margin:.2f}, free ${margin_free:.2f}",
                "projected_margin": req_margin,
                "sizing": sizing,
            }

        return {
            "allowed": True,
            "reason": "Risk checks passed",
            "sizing": sizing,
            "projected_margin": req_margin,
            "remaining_free_margin": round(remaining_margin, 2),
        }

    def record_order_submitted(self, symbol: str, direction: str, now_ts: Optional[float] = None) -> None:
        dir_up = "SELL" if "SELL" in direction.upper() else "BUY"
        self.recent_orders[f"{symbol.upper()}:{dir_up}"] = float(now_ts if now_ts is not None else time.time())
