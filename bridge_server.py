import asyncio
import os
import re
from contextlib import asynccontextmanager
from typing import Optional
from fastapi import Depends, FastAPI, Header, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel

from market_data import MarketDataEngine, TIMEFRAMES
from smc_engine import analyze_mtf_smc
from strategy_engine import validate_strategy, compile_strategy_from_text, run_backtest
from risk_engine import RiskEngine
from mt5_executor import MT5Executor
from security_vault import SecurityVault

try:
    import MetaTrader5 as mt5
except ImportError:
    mt5 = None

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
market_engine = MarketDataEngine(stale_threshold_sec=10.0, max_bars=500)
risk_engine = RiskEngine()
mt5_executor = MT5Executor(risk_engine)
vault = SecurityVault(storage_dir=os.path.join(BASE_DIR, ".apex_secure"))


def require_auth(x_apex_token: Optional[str] = Header(default=None)):
    if not vault.verify_token(x_apex_token):
        raise HTTPException(status_code=401, detail="Unauthorized: valid X-Apex-Token required")
    return True


def resolve_symbol(pair: str) -> str:
    if mt5 is None:
        raise HTTPException(status_code=500, detail="MetaTrader5 Python package not installed")
    clean = re.sub(r"[^A-Za-z0-9]", "", pair.upper())
    candidates = [
        clean,
        f"{clean}m",
        f"{clean}.a",
        f"{clean}c",
        f"{clean}_pro",
        f"{clean}.r",
        f"{clean}.i",
        f"{clean}.raw",
        f"{clean}.ecn",
        f"#{clean}",
    ]
    if clean == "BTCUSD":
        candidates.extend(["BTCUSDT", "BTC/USD", "BITCOIN"])
    for sym in candidates:
        info = mt5.symbol_info(sym)
        if info is not None:
            if not info.visible:
                mt5.symbol_select(sym, True)
            return sym

    all_syms = mt5.symbols_get() or []
    for s in all_syms:
        name_up = s.name.upper()
        if name_up.startswith(clean) or (clean == "BTCUSD" and "BTC" in name_up and "USD" in name_up):
            if not s.visible:
                mt5.symbol_select(s.name, True)
            return s.name

    raise HTTPException(status_code=400, detail=f"Symbol {clean} not found in MT5 Market Watch")


async def _mt5_poll_loop():
    while market_engine._running:
        try:
            if mt5 is not None and mt5.initialize():
                await asyncio.to_thread(market_engine.sync_from_mt5, mt5, resolve_symbol, 120)
        except Exception as exc:
            market_engine.last_errors["mt5_poll"] = str(exc)
        await asyncio.sleep(1.5)


@asynccontextmanager
async def lifespan(app: FastAPI):
    market_engine._running = True
    binance_task = asyncio.create_task(market_engine.run_binance_stream())
    mt5_task = asyncio.create_task(_mt5_poll_loop())
    try:
        yield
    finally:
        market_engine._running = False
        binance_task.cancel()
        mt5_task.cancel()
        await asyncio.gather(binance_task, mt5_task, return_exceptions=True)


app = FastAPI(title="Apex AI MT5 Bridge", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class LoginReq(BaseModel):
    login: int
    server: str
    password: str
    label: Optional[str] = None
    save_to_vault: bool = True


class OrderReq(BaseModel):
    pair: str
    orderType: str = "MARKET"
    entry: Optional[str] = None
    sl: Optional[str] = None
    tp: Optional[str] = None
    lots: Optional[float] = None
    risk_pct: float = 1.0
    count: int = 1
    is_auto: bool = False
    martingale_multiplier: float = 1.0


class ModifyReq(BaseModel):
    ticket: int
    sl: Optional[float] = None
    tp: Optional[float] = None


class CloseReq(BaseModel):
    ticket: int


class KillSwitchReq(BaseModel):
    activate: bool = True
    close_positions: bool = True
    reason: str = "Manual emergency stop"


class RiskCalcReq(BaseModel):
    balance: float
    risk_pct: float
    entry_price: float
    sl_price: float
    tick_size: float = 0.01
    tick_value: float = 1.0
    volume_min: float = 0.01
    volume_max: float = 100.0
    volume_step: float = 0.01
    contract_size: float = 100.0
    leverage: int = 100
    split_count: int = 1


class VaultAccountReq(BaseModel):
    account_id: str
    label: str
    mode: str = "bridge"
    login: Optional[int] = None
    server: Optional[str] = None
    password: Optional[str] = None
    metaapi_account_id: Optional[str] = None
    metaapi_region: str = "london"
    metaapi_token: Optional[str] = None


class VaultKeysReq(BaseModel):
    gemini_api_key: Optional[str] = None
    metaapi_token: Optional[str] = None


class AutoTradeAuthReq(BaseModel):
    enabled: bool
    max_daily_loss_pct: float = 3.0
    max_risk_pct: float = 1.0


class TickReq(BaseModel):
    symbol: str
    bid: float
    ask: float
    ts: Optional[float] = None
    source: str = "mt5"
    broker_symbol: Optional[str] = None


class StrategyCompileReq(BaseModel):
    name: str
    description: Optional[str] = None
    spec: Optional[dict] = None


class BacktestReq(BaseModel):
    symbol: str
    timeframe: str = "M15"
    spec: dict
    initial_balance: float = 1000.0
    risk_pct: float = 1.0
    spread: float = 0.25
    slippage: float = 0.05
    commission_per_lot: float = 7.0
    contract_size: float = 100.0


def parse_first_num(val: Optional[str]) -> Optional[float]:
    if not val:
        return None
    m = re.search(r"-?\d+(?:\.\d+)?", str(val).replace(",", ""))
    return float(m.group(0)) if m else None


@app.get("/manifest.json")
def serve_manifest():
    mpath = os.path.join(BASE_DIR, "manifest.json")
    if os.path.exists(mpath):
        return FileResponse(mpath, media_type="application/manifest+json")
    return {"name": "Apex AI Trading Terminal", "short_name": "Apex AI"}


@app.get("/")
def serve_app():
    html_path = os.path.join(BASE_DIR, "apex_pipnex_app.html")
    if os.path.exists(html_path):
        return FileResponse(html_path, media_type="text/html")
    return {"ok": True, "message": "Apex AI MT5 Bridge is running"}


@app.get("/mt5/health")
def health():
    return {
        "ok": True,
        "mt5_installed": mt5 is not None,
        "kill_switch_active": risk_engine.kill_switch_active,
        "auto_trade_authorized": vault.auto_trade_authorized,
    }


@app.get("/auth/session")
def get_session():
    return {
        "session_token": vault.session_token,
        "vault": vault.get_public_summary(),
        "kill_switch_active": risk_engine.kill_switch_active,
    }


@app.post("/auth/auto-trade", dependencies=[Depends(require_auth)])
def set_auto_trade_auth(req: AutoTradeAuthReq):
    risk_engine.max_daily_loss_pct = req.max_daily_loss_pct
    return vault.authorize_auto_trade(req.enabled, req.max_daily_loss_pct, req.max_risk_pct)


@app.get("/vault/summary", dependencies=[Depends(require_auth)])
def get_vault_summary():
    return vault.get_public_summary()


@app.post("/vault/accounts", dependencies=[Depends(require_auth)])
def save_vault_account(req: VaultAccountReq):
    try:
        return vault.save_mt5_account(
            account_id=req.account_id,
            label=req.label,
            mode=req.mode,
            login=req.login,
            server=req.server,
            password=req.password,
            metaapi_account_id=req.metaapi_account_id,
            metaapi_region=req.metaapi_region,
            metaapi_token=req.metaapi_token,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/vault/keys", dependencies=[Depends(require_auth)])
def save_vault_keys(req: VaultKeysReq):
    return vault.set_api_keys(gemini_api_key=req.gemini_api_key, metaapi_token=req.metaapi_token)


@app.get("/audit/logs", dependencies=[Depends(require_auth)])
def get_audit_logs():
    return {"audit_logs": vault.audit_logs[-100:], "execution_logs": mt5_executor.execution_log[-100:]}


@app.get("/market/health")
def market_health():
    return market_engine.get_health_snapshot()


@app.get("/market/candles/{symbol}/{tf}")
def market_candles(symbol: str, tf: str, limit: int = 120):
    tf_up = tf.upper()
    if tf_up not in TIMEFRAMES:
        raise HTTPException(status_code=400, detail=f"Unsupported timeframe: {tf}")
    return market_engine.get_candles(symbol.upper(), tf_up, limit=max(1, min(500, limit)))


@app.post("/market/tick")
def ingest_market_tick(req: TickReq):
    try:
        tick = market_engine.ingest_tick(
            symbol=req.symbol,
            bid=req.bid,
            ask=req.ask,
            ts=req.ts,
            source=req.source,
            broker_symbol=req.broker_symbol,
        )
        return {"ok": True, "tick": tick}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/analysis/smc/{symbol}")
def smc_analysis(symbol: str, min_confidence: int = 65):
    sym = symbol.upper()
    feed = market_engine.get_feed_status(sym)
    candles_by_tf = {
        tf: market_engine.get_candles(sym, tf, limit=200)["candles"]
        for tf in ("H4", "H1", "M15", "M5")
    }
    return analyze_mtf_smc(sym, candles_by_tf, feed, min_confidence=min_confidence)


@app.post("/strategy/validate")
def strategy_validate(req: StrategyCompileReq):
    if req.spec is not None:
        return validate_strategy(req.spec)
    return compile_strategy_from_text(req.name, req.description or "")


@app.post("/strategy/backtest")
def strategy_backtest(req: BacktestReq):
    tf = req.timeframe.upper()
    if tf not in TIMEFRAMES:
        raise HTTPException(status_code=400, detail=f"Unsupported timeframe: {tf}")
    bars = market_engine.get_candles(req.symbol.upper(), tf, limit=500)["candles"]
    try:
        return run_backtest(
            req.spec,
            bars,
            initial_balance=req.initial_balance,
            risk_pct=req.risk_pct,
            spread=req.spread,
            slippage=req.slippage,
            commission_per_lot=req.commission_per_lot,
            contract_size=req.contract_size,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/risk/calculate")
def calculate_risk(req: RiskCalcReq):
    spec = req.model_dump()
    sizing = risk_engine.calculate_position_size(
        balance=req.balance,
        risk_pct=req.risk_pct,
        entry_price=req.entry_price,
        sl_price=req.sl_price,
        symbol_spec=spec,
        split_count=req.split_count,
    )
    margin = 0.0
    if sizing["ok"]:
        margin = risk_engine.estimate_margin(sizing["total_lots"], req.entry_price, spec, leverage=req.leverage)
    return {**sizing, "projected_margin": margin}


@app.post("/risk/kill-switch", dependencies=[Depends(require_auth)])
def toggle_kill_switch(req: KillSwitchReq):
    if not req.activate:
        vault.record_audit("KILL_SWITCH_RESET", {"reason": req.reason})
        return risk_engine.reset_kill_switch()
    vault.record_audit("KILL_SWITCH_ACTIVATED", {"reason": req.reason, "close_positions": req.close_positions})
    if req.close_positions and mt5 is not None and mt5.initialize():
        return mt5_executor.close_all_positions(mt5, reason=req.reason)
    return risk_engine.activate_kill_switch(req.reason)


@app.websocket("/ws/market")
async def market_websocket(websocket: WebSocket):
    await websocket.accept()
    try:
        while True:
            await websocket.send_json(market_engine.get_health_snapshot())
            await asyncio.sleep(1.0)
    except WebSocketDisconnect:
        return


@app.get("/mt5/account")
def get_account():
    try:
        acct = mt5_executor.get_account_state(mt5)
        positions = mt5_executor.get_open_positions(mt5)
        return {"connected": True, "account": acct, "positions": positions}
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/mt5/positions")
def get_positions():
    return {"positions": mt5_executor.get_open_positions(mt5)}


@app.post("/mt5/login")
def login_mt5(req: LoginReq):
    if mt5 is None:
        raise HTTPException(status_code=500, detail="MetaTrader5 Python package not installed")
    if not mt5.initialize(login=req.login, server=req.server, password=req.password):
        err = mt5.last_error()
        vault.record_audit("MT5_LOGIN_FAILED", {"login": req.login, "server": req.server, "error": str(err)})
        raise HTTPException(status_code=401, detail=f"MT5 login failed: {err}")
    acct = mt5_executor.get_account_state(mt5)
    if req.save_to_vault:
        vault.save_mt5_account(
            account_id=f"mt5_{req.login}_{req.server}",
            label=req.label or f"MT5 #{req.login}",
            mode="bridge",
            login=req.login,
            server=req.server,
            password=req.password,
        )
    vault.record_audit("MT5_LOGIN_OK", {"login": req.login, "server": req.server})
    return {"connected": True, "account": acct}


@app.post("/mt5/order", dependencies=[Depends(require_auth)])
def place_order(req: OrderReq):
    if req.is_auto and not vault.auto_trade_authorized:
        raise HTTPException(status_code=403, detail="Auto-trading requires explicit authorization in Settings.")
    try:
        sl_val = parse_first_num(req.sl)
        tp_val = parse_first_num(req.tp)
        entry_val = parse_first_num(req.entry)
        res = mt5_executor.execute_order(
            mt5_mod=mt5,
            resolve_symbol_fn=resolve_symbol,
            pair=req.pair,
            order_type=req.orderType,
            sl=sl_val,
            tp=tp_val,
            entry=entry_val,
            risk_pct=req.risk_pct,
            lots_override=req.lots,
            split_count=req.count,
            martingale_multiplier=req.martingale_multiplier,
        )
        vault.record_audit("MT5_ORDER_EXECUTED", {"pair": req.pair, "tickets": res["tickets"], "is_auto": req.is_auto})
        return res
    except RuntimeError as exc:
        vault.record_audit("MT5_ORDER_REJECTED", {"pair": req.pair, "reason": str(exc)})
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/mt5/modify", dependencies=[Depends(require_auth)])
def modify_order(req: ModifyReq):
    try:
        return mt5_executor.modify_position(mt5, req.ticket, sl=req.sl, tp=req.tp)
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/mt5/close", dependencies=[Depends(require_auth)])
def close_order(req: CloseReq):
    try:
        return mt5_executor.close_position(mt5, req.ticket)
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8000)
