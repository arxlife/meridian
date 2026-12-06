"""FastAPI application, REST endpoints, WebSocket streaming, and conditional SPA serving."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import inspect
from pathlib import Path
from typing import Any, Optional
import uuid

from fastapi import Body, FastAPI, Header, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from meridian import data_service
from meridian.adapters.tradingview import (
    WebhookAuthError,
    WebhookDuplicateError,
    WebhookRiskError,
)
from meridian.auth import AuthManager, SESSION_COOKIE_NAME
from meridian.autonomy.journal import AutonomyConfig, compute_attribution
from meridian.backtest.engine import BacktestConfig
from meridian.config import Settings
from meridian.engine import MeridianEngine
from meridian.market_data import SymbolSpec
from meridian.models import (
    AIRequest,
    AssetClass,
    Bar,
    ImpliedVolRequest,
    OptionPriceRequest,
    OptionType,
    OrderRequest,
    OrderSide,
    OrderStatus,
    OrderType,
    Position,
    WalkForwardRequest,
)
from meridian.options_service import fetch_live_option_chain, select_option_trade
from meridian.quant.black_scholes import (
    aggregate_portfolio_greeks,
    generate_option_chain,
    implied_volatility,
    price_and_greeks,
)
from meridian.risk.asset_rules import (
    get_futures_spec,
    is_occ_option_symbol,
    parse_occ_symbol,
    round_price_for_asset,
    validate_min_order_qty,
)
from meridian.strategies.builder import assist_strategy_design


class KillSwitchPayload(BaseModel):
    active: bool = True
    reason: str = "Manual emergency kill switch"


class StrategyTogglePayload(BaseModel):
    enabled: Optional[bool] = None


class StrategyParamsPayload(BaseModel):
    params: dict[str, Any]
    note: str = "Manual parameter update"


class StrategyRollbackPayload(BaseModel):
    version: int


class ActiveAdapterPayload(BaseModel):
    adapter_id: str


class NewsIngestPayload(BaseModel):
    headline: str
    body: str = ""
    source: str = "manual-feed"
    symbols: Optional[list[str]] = None


class SizePreviewPayload(BaseModel):
    symbol: str
    side: OrderSide = OrderSide.BUY


import secrets as py_secrets


class PortfolioGreeksPayload(BaseModel):
    positions: list[dict[str, Any]]


class SettingUpdateItem(BaseModel):
    key: str
    value: str
    is_secret: Optional[bool] = None
    category: Optional[str] = None
    description: Optional[str] = None


class SettingsUpdatePayload(BaseModel):
    updates: list[SettingUpdateItem]


class InstrumentCreatePayload(BaseModel):
    symbol: str
    name: Optional[str] = None
    asset_class: str = "equity"
    exchange: str = "CUSTOM"
    contract_multiplier: float = 1.0
    spread_bps: float = 2.5
    base_price: float = 100.0
    annual_vol: float = 0.25
    pair_benchmark: Optional[str] = None
    watchlist_id: Optional[str] = None
    fetch_real: bool = False


class WatchlistCreatePayload(BaseModel):
    watchlist_id: Optional[str] = None
    name: str
    category: str = "custom"  # "custom" | "paper" | "live"
    description: str = ""
    symbols: list[str] = Field(default_factory=list)


class WatchlistSymbolPayload(BaseModel):
    symbol: str


class DataFetchPayload(BaseModel):
    symbol: str
    timeframe: str = "1h"
    limit: int = Field(default=300, ge=10, le=5000)
    source: str = "auto"


class DataImportPayload(BaseModel):
    symbol: str
    timeframe: str = "1h"
    csv_text: Optional[str] = None
    bars: Optional[list[dict[str, Any]]] = None


class AITestPayload(BaseModel):
    live_prompt: bool = False


class CustomStrategyCreatePayload(BaseModel):
    name: str
    rules: dict[str, Any]
    params: dict[str, Any] = Field(default_factory=dict)
    category: str = "Custom Rule"
    description: str = ""
    timeframe: str = "1h"
    supported_assets: Optional[list[str]] = None
    source: str = "manual"
    note: str = "Initial custom strategy"


class CustomStrategyUpdatePayload(BaseModel):
    rules: Optional[dict[str, Any]] = None
    params: Optional[dict[str, Any]] = None
    name: Optional[str] = None
    category: Optional[str] = None
    description: Optional[str] = None
    timeframe: Optional[str] = None
    source: str = "manual"
    note: str = "Manual strategy revision"


class StrategyAIAssistPayload(BaseModel):
    prompt: str
    strategy_id: Optional[str] = None
    harness_id: Optional[str] = None
    backtest_summary: Optional[dict[str, Any]] = None


class PaperResetPayload(BaseModel):
    initial_capital: Optional[float] = Field(default=None, gt=0.0)
    clear_history: bool = True


class PaperBalancePayload(BaseModel):
    amount: float = Field(ge=0.0)
    mode: str = "set"  # "set" | "deposit" | "withdraw"


class ModeSwitchPayload(BaseModel):
    mode: str  # "paper" | "live"
    broker: Optional[str] = None


class SessionReviewRequestPayload(BaseModel):
    use_ai: bool = False
    harness_id: Optional[str] = None


class DataModePayload(BaseModel):
    mode: str  # "live" | "simulated"


class AccountProfilePayload(BaseModel):
    profile: str = "small_1k"
    reset_balance: bool = True
    clear_history: bool = True


class OptionSelectPayload(BaseModel):
    symbol: str = "SPY"
    side: str = "buy"
    dte_days: float = Field(default=30.0, gt=0.0, le=365.0)
    expiry: Optional[str] = None


class OptionOrderPayload(BaseModel):
    symbol: str
    side: str = "buy"
    dte_days: float = Field(default=30.0, gt=0.0, le=365.0)
    expiry: Optional[str] = None
    structure: Optional[str] = None  # "single_leg" | "vertical_debit_spread"
    occ_symbol: Optional[str] = None
    short_occ_symbol: Optional[str] = None
    qty: int = Field(default=1, ge=1)
    limit_price: Optional[float] = None


class EngineTimingPayload(BaseModel):
    bar_timeframe: Optional[str] = None
    tick_interval: Optional[float] = Field(default=None, ge=0.25, le=60.0)
    sim_time_scale: Optional[float] = Field(default=None, ge=0.01, le=3600.0)


class ReconcilePayload(BaseModel):
    brokers: Optional[list[str]] = None


class StrategyReviewRunPayload(BaseModel):
    window_days: int = Field(default=30, ge=0, le=3650)
    auto_apply: Optional[bool] = None


class ReviewSchedulePayload(BaseModel):
    enabled: Optional[bool] = None
    interval_hours: Optional[float] = Field(default=None, ge=0.25, le=720.0)
    auto_apply: Optional[bool] = None


class NotificationRulePayload(BaseModel):
    enabled: Optional[bool] = None
    notify_big_win_usd: Optional[float] = Field(default=None, ge=0.0)
    notify_big_loss_usd: Optional[float] = Field(default=None, ge=0.0)
    notify_drawdown_warn_pct: Optional[float] = Field(default=None, ge=0.001, le=0.50)
    notify_kill_switch: Optional[bool] = None
    notify_reconciliation: Optional[bool] = None
    notify_strategy_changes: Optional[bool] = None
    notify_scheduled_reviews: Optional[bool] = None
    cooldown_sec: Optional[float] = Field(default=None, ge=0.0, le=3600.0)


class BlackoutWindowPayload(BaseModel):
    title: str = Field(min_length=1, max_length=160)
    scope: str = Field(default="all")  # all | equity | options | futures | crypto | forex
    symbol: Optional[str] = None
    start_at: str
    end_at: str
    reason: str = ""


class AuthLoginPayload(BaseModel):
    password: str = ""


class BatchBenchmarkPayload(BaseModel):
    symbols: Optional[list[str]] = None
    strategy_ids: Optional[list[str]] = None
    timeframe: str = "1h"
    bars_limit: int = 340
    n_folds: int = 3
    auto_prune: bool = False
    auto_promote: bool = False
    watchlist_category: Optional[str] = None
    watchlist_id: Optional[str] = None


def _resolve_frontend_dist() -> Optional[Path]:
    candidates = [
        Path(__file__).resolve().parents[2] / "frontend" / "dist",
        Path.cwd() / "frontend" / "dist",
        Path("/app/frontend/dist"),
    ]
    for p in candidates:
        if (p / "index.html").is_file():
            return p
    return None


def create_app(
    settings: Optional[Settings] = None,
    autostart_loop: bool = True,
) -> FastAPI:
    cfg = settings or Settings.from_env()
    engine = MeridianEngine(settings=cfg)

    @asynccontextmanager
    async def lifespan(app_instance: FastAPI):
        if autostart_loop:
            await engine.start_background()
        try:
            yield
        finally:
            await engine.stop_background()
            engine.close()

    app = FastAPI(
        title="Meridian Autonomous Multi-Asset Trading System",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.state.engine = engine

    def _current_engine() -> Any:
        return getattr(app.state, "engine", engine)

    def _current_auth() -> Optional[Any]:
        return getattr(_current_engine(), "auth", None)

    _public_api_paths = frozenset(
        {
            "/api/health",
            "/api/auth/status",
            "/api/auth/login",
            "/api/auth/logout",
            "/api/webhooks/tradingview",
        }
    )

    @app.middleware("http")
    async def operator_auth_middleware(request: Request, call_next: Any) -> Response:
        if request.method != "OPTIONS":
            path = request.url.path
            norm_path = path.rstrip("/") if len(path) > 1 else path
            if path.startswith("/api/") and norm_path not in _public_api_paths:
                auth = _current_auth()
                if auth is not None and bool(getattr(auth, "enabled", False)):
                    if not auth.authenticate_request(request):
                        return JSONResponse({"detail": "Authentication required"}, status_code=401)
        return await call_next(request)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # --- Health & Engine Control ---

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        st = engine.status()
        return {
            "status": "ok",
            "headless": st.headless,
            "running": st.running,
            "autonomous_enabled": st.autonomous_enabled,
            "kill_switch_active": st.kill_switch_active,
            "active_broker": st.active_broker,
            "tick_count": st.tick_count,
            "bar_timeframe": st.bar_timeframe,
            "sim_time_scale": st.sim_time_scale,
            "bar_seconds_remaining": st.bar_seconds_remaining,
            "market_data_mode": st.market_data_mode,
            "live_quotes_count": st.live_quotes_count,
            "live_data_synced_at": st.live_data_synced_at,
            "account_profile": st.account_profile,
            "portfolio_heat_pct": st.portfolio_heat_pct,
            "reconciled_positions_count": st.reconciled_positions_count,
            "notification_channels_count": st.notification_channels_count,
            "build_sha": st.build_sha,
            "build_time": st.build_time,
        }

    # --- Operator Authentication ---

    @app.get("/api/auth/status")
    async def get_auth_status(request: Request) -> dict[str, Any]:
        auth = _current_auth()
        if auth is None:
            return {
                "enabled": False,
                "password_configured": False,
                "token_configured": False,
                "authenticated": True,
            }
        enabled = bool(getattr(auth, "enabled", False))
        password_configured = bool(getattr(auth, "password_configured", False))
        token_configured = bool(getattr(auth, "token_configured", False))
        authenticated = (
            bool(auth.authenticate_request(request))
            if hasattr(auth, "authenticate_request")
            else not enabled
        )
        return {
            "enabled": enabled,
            "password_configured": password_configured,
            "token_configured": token_configured,
            "authenticated": authenticated,
        }

    @app.post("/api/auth/login")
    async def login_auth(
        request: Request,
        response: Response,
        payload: Optional[AuthLoginPayload] = Body(default=None),
    ) -> dict[str, Any]:
        auth = _current_auth()
        if auth is None or not bool(getattr(auth, "enabled", False)):
            return {"authenticated": True, "enabled": False}

        client_ip = AuthManager.client_ip_from_request(request)
        candidate = payload.password if payload is not None else ""
        ok, detail = auth.verify_password(candidate, client_ip=client_ip)
        if not ok:
            locked = bool(auth.is_locked_out(client_ip)) if hasattr(auth, "is_locked_out") else False
            status_code = 429 if locked else 401
            raise HTTPException(
                status_code=status_code,
                detail=detail or ("Too many failed login attempts." if locked else "Invalid password."),
            )

        session_cookie = auth.issue_session_cookie()
        max_age = int(getattr(auth, "session_ttl_sec", 7 * 24 * 3600))
        response.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=session_cookie,
            max_age=max_age,
            httponly=True,
            samesite="lax",
            secure=request.url.scheme == "https",
            path="/",
        )
        return {"authenticated": True, "enabled": True}

    @app.post("/api/auth/logout")
    async def logout_auth(request: Request, response: Response) -> dict[str, Any]:
        auth = _current_auth()
        enabled = bool(getattr(auth, "enabled", False)) if auth is not None else False
        response.delete_cookie(
            key=SESSION_COOKIE_NAME,
            path="/",
            httponly=True,
            samesite="lax",
            secure=request.url.scheme == "https",
        )
        return {"authenticated": False, "enabled": enabled}

    @app.get("/api/status")
    async def get_status() -> dict[str, Any]:
        return engine.status().model_dump()

    @app.get("/api/engine/timing")
    async def get_engine_timing() -> dict[str, Any]:
        return {
            "bar_timeframe": engine.market_data.bar_timeframe,
            "tick_interval": engine.settings.tick_interval,
            "sim_time_scale": engine.market_data.sim_time_scale,
            "bar_seconds_remaining": engine.market_data.bar_seconds_remaining(),
            "market_data_mode": engine.settings.market_data_mode,
            "status": engine.status().model_dump(),
        }

    @app.put("/api/engine/timing")
    async def update_engine_timing(payload: EngineTimingPayload) -> dict[str, Any]:
        try:
            return await engine.set_engine_timing(
                bar_timeframe=payload.bar_timeframe,
                tick_interval=payload.tick_interval,
                sim_time_scale=payload.sim_time_scale,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/engine/start")
    async def start_engine() -> dict[str, Any]:
        engine.autonomous_enabled = True
        if not engine._running and autostart_loop:
            await engine.start_background()
        return engine.status().model_dump()

    @app.post("/api/engine/stop")
    async def stop_engine() -> dict[str, Any]:
        engine.autonomous_enabled = False
        return engine.status().model_dump()

    @app.post("/api/engine/step")
    async def step_engine() -> dict[str, Any]:
        return await engine.step_once()

    @app.post("/api/engine/kill-switch")
    async def set_kill_switch(payload: KillSwitchPayload) -> dict[str, Any]:
        if payload.active:
            st = engine.activate_kill_switch(payload.reason)
            await engine.ws_hub.broadcast(await engine.snapshot_payload(extra={"event": "kill_switch_activated"}))
        else:
            st = await engine.reset_kill_switch_async()
        return st.model_dump()

    # --- Market Data ---

    @app.get("/api/market/quotes")
    async def list_quotes() -> list[dict[str, Any]]:
        return [q.model_dump() for q in engine.market_data.list_quotes()]

    @app.post("/api/market/data-mode")
    async def set_market_data_mode(payload: DataModePayload) -> dict[str, Any]:
        try:
            return await engine.set_market_data_mode(payload.mode)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/market/sync-live")
    async def sync_market_live() -> dict[str, Any]:
        return await engine.sync_live_market_data(full_bars=True)

    @app.get("/api/market/bars/{symbol}")
    async def get_bars(
        symbol: str,
        limit: int = Query(default=240, ge=10, le=5000),
        timeframe: str = Query(default="1h"),
    ) -> list[dict[str, Any]]:
        bars = engine.market_data.get_bars(symbol, limit=limit, timeframe=timeframe)
        if not bars:
            raise HTTPException(status_code=404, detail=f"Symbol '{symbol}' not found")
        return [b.model_dump() for b in bars]

    # --- Dynamic Instruments & Categorized Watchlists ---

    @app.get("/api/instruments/lookup")
    async def lookup_instruments(
        query: str = Query(default=""),
        broker: str = Query(default="auto"),
    ) -> list[dict[str, Any]]:
        return await data_service.lookup_instruments(
            query=query,
            broker=broker,
            adapters=engine.adapters,
            market_data=engine.market_data,
        )

    @app.get("/api/instruments")
    async def list_instruments() -> list[dict[str, Any]]:
        return engine.db.list_instruments()

    @app.post("/api/instruments")
    async def add_instrument(payload: InstrumentCreatePayload) -> dict[str, Any]:
        sym = payload.symbol.strip().upper().replace("/", "-")
        if not sym:
            raise HTTPException(status_code=400, detail="Symbol cannot be empty")
        try:
            ac = AssetClass(payload.asset_class.lower())
        except ValueError:
            raise HTTPException(status_code=400, detail=f"Invalid asset_class '{payload.asset_class}'")

        spec = SymbolSpec(
            symbol=sym,
            asset_class=ac,
            contract_multiplier=payload.contract_multiplier,
            spread_bps=payload.spread_bps,
            base_price=payload.base_price,
            annual_vol=payload.annual_vol,
            pair_benchmark=payload.pair_benchmark,
        )
        quote = engine.market_data.add_symbol(spec, persist=True, name=payload.name or sym, exchange=payload.exchange)
        if payload.watchlist_id:
            engine.db.add_watchlist_symbol(payload.watchlist_id, sym)
        fetch_info = None
        if payload.fetch_real:
            fetch_info = await data_service.fetch_historical_bars(
                symbol=sym,
                timeframe="1h",
                limit=300,
                source="auto",
                db=engine.db,
                market_data=engine.market_data,
                adapters=engine.adapters,
            )
        return {
            "quote": quote.model_dump(),
            "fetch": fetch_info,
            "watchlists": engine.db.list_watchlists(),
        }

    @app.delete("/api/instruments/{symbol}")
    async def delete_instrument(symbol: str) -> dict[str, Any]:
        sym = symbol.strip().upper()
        removed = engine.market_data.remove_symbol(sym)
        if not removed:
            raise HTTPException(status_code=404, detail=f"Instrument '{sym}' not found")
        return {
            "removed": sym,
            "quotes": [q.model_dump() for q in engine.market_data.list_quotes()],
            "watchlists": engine.db.list_watchlists(),
        }

    @app.get("/api/watchlists")
    async def list_watchlists(category: Optional[str] = None) -> list[dict[str, Any]]:
        return engine.db.list_watchlists(category=category)

    @app.post("/api/watchlists")
    async def create_or_update_watchlist(payload: WatchlistCreatePayload) -> dict[str, Any]:
        cat = payload.category.strip().lower()
        if cat not in {"custom", "paper", "live"}:
            raise HTTPException(status_code=400, detail="category must be 'custom', 'paper', or 'live'")
        wl_id = (payload.watchlist_id or f"wl-{cat}-{uuid.uuid4().hex[:6]}").strip()
        symbols = [s.strip().upper().replace("/", "-") for s in payload.symbols if s.strip()]
        engine.db.upsert_watchlist(
            watchlist_id=wl_id,
            name=payload.name.strip() or wl_id,
            category=cat,
            description=payload.description,
        )
        for sym in symbols:
            if engine.market_data.get_quote(sym) is None:
                inferred_ac = data_service._infer_asset_class(sym)
                engine.market_data.add_symbol(
                    SymbolSpec(
                        symbol=sym,
                        asset_class=AssetClass(inferred_ac),
                        contract_multiplier=1.0,
                        spread_bps=4.0,
                        base_price=100.0,
                        annual_vol=0.35,
                    ),
                    persist=True,
                    name=sym,
                    exchange="AUTO",
                )
            engine.db.add_watchlist_symbol(wl_id, sym)
        return engine.db.get_watchlist(wl_id) or {}

    @app.delete("/api/watchlists/{watchlist_id}")
    async def delete_watchlist(watchlist_id: str) -> dict[str, Any]:
        ok = engine.db.delete_watchlist(watchlist_id)
        if not ok:
            raise HTTPException(status_code=404, detail=f"Watchlist '{watchlist_id}' not found")
        return {"deleted": watchlist_id, "watchlists": engine.db.list_watchlists()}

    @app.post("/api/watchlists/{watchlist_id}/symbols")
    async def add_symbol_to_watchlist(watchlist_id: str, payload: WatchlistSymbolPayload) -> dict[str, Any]:
        if engine.db.get_watchlist(watchlist_id) is None:
            raise HTTPException(status_code=404, detail=f"Watchlist '{watchlist_id}' not found")
        sym = payload.symbol.strip().upper().replace("/", "-")
        if not sym:
            raise HTTPException(status_code=400, detail="Symbol cannot be empty")
        if engine.market_data.get_quote(sym) is None:
            inferred_ac = data_service._infer_asset_class(sym)
            engine.market_data.add_symbol(
                SymbolSpec(
                    symbol=sym,
                    asset_class=AssetClass(inferred_ac),
                    contract_multiplier=1.0,
                    spread_bps=4.0,
                    base_price=100.0,
                    annual_vol=0.35,
                ),
                persist=True,
                name=sym,
                exchange="AUTO",
            )
        engine.db.add_watchlist_symbol(watchlist_id, sym)
        return engine.db.get_watchlist(watchlist_id) or {}

    @app.delete("/api/watchlists/{watchlist_id}/symbols/{symbol}")
    async def remove_symbol_from_watchlist(watchlist_id: str, symbol: str) -> dict[str, Any]:
        if engine.db.get_watchlist(watchlist_id) is None:
            raise HTTPException(status_code=404, detail=f"Watchlist '{watchlist_id}' not found")
        engine.db.remove_watchlist_symbol(watchlist_id, symbol.strip().upper())
        return engine.db.get_watchlist(watchlist_id) or {}

    # --- Recorded / Real Market Data Vault & Download ---

    @app.get("/api/data/datasets")
    async def list_data_datasets() -> list[dict[str, Any]]:
        return engine.db.list_datasets()

    @app.post("/api/data/fetch")
    async def fetch_market_data(payload: DataFetchPayload) -> dict[str, Any]:
        sym = payload.symbol.strip().upper().replace("/", "-")
        if not sym:
            raise HTTPException(status_code=400, detail="Symbol cannot be empty")
        if engine.market_data.get_quote(sym) is None:
            inferred_ac = data_service._infer_asset_class(sym)
            engine.market_data.add_symbol(
                SymbolSpec(
                    symbol=sym,
                    asset_class=AssetClass(inferred_ac),
                    contract_multiplier=1.0,
                    spread_bps=4.0,
                    base_price=100.0,
                    annual_vol=0.35,
                ),
                persist=True,
                name=sym,
                exchange="DATA",
            )
        try:
            summary = await data_service.fetch_historical_bars(
                symbol=sym,
                timeframe=payload.timeframe,
                limit=payload.limit,
                source=payload.source,
                db=engine.db,
                market_data=engine.market_data,
                adapters=engine.adapters,
            )
            return summary
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/data/import")
    async def import_market_data(payload: DataImportPayload) -> dict[str, Any]:
        sym = payload.symbol.strip().upper().replace("/", "-")
        tf = payload.timeframe.strip().lower()
        if payload.csv_text:
            try:
                bars = data_service.parse_ohlcv_csv(payload.csv_text, sym)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc))
        elif payload.bars:
            bars = [Bar(symbol=sym, **b) for b in payload.bars]
        else:
            raise HTTPException(status_code=400, detail="Provide csv_text or bars")
        count = engine.db.upsert_market_bars(sym, tf, bars, source="import")
        return {
            "symbol": sym,
            "timeframe": tf,
            "imported": count,
            "start_ts": bars[0].timestamp,
            "end_ts": bars[-1].timestamp,
        }

    @app.get("/api/data/download/{symbol}")
    async def download_market_data(
        symbol: str,
        timeframe: str = Query(default="1h"),
        format: str = Query(default="csv"),
        limit: int = Query(default=2000, ge=10, le=5000),
    ) -> Response:
        sym = symbol.strip().upper()
        tf = timeframe.strip().lower()
        bars = engine.db.list_market_bars(sym, tf, limit=limit)
        if not bars:
            bars = engine.market_data.get_bars(sym, limit=limit, timeframe=tf)
        if not bars:
            raise HTTPException(status_code=404, detail=f"No bars available for '{sym}' ({tf})")
        if format.strip().lower() == "json":
            return JSONResponse(
                content=[b.model_dump() for b in bars],
                headers={"Content-Disposition": f'attachment; filename="{sym}_{tf}.json"'},
            )
        csv_body = data_service.export_bars_csv(bars)
        return Response(
            content=csv_body,
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{sym}_{tf}.csv"'},
        )

    # --- Portfolio & Order Execution ---

    @app.get("/api/portfolio")
    async def get_portfolio() -> dict[str, Any]:
        adapter = engine.adapters.get()
        try:
            account = engine.apply_drawdown_baseline(await adapter.get_account())
            positions = await adapter.get_positions()
            orders = await adapter.get_orders(limit=100)
            fills = await adapter.get_fills(limit=100)
        except Exception:
            account = engine.apply_drawdown_baseline(await engine.adapters.paper.get_account())
            positions = await engine.adapters.paper.get_positions()
            orders = await engine.adapters.paper.get_orders(limit=100)
            fills = await engine.adapters.paper.get_fills(limit=100)

        return {
            "account": account.model_dump(),
            "positions": [p.model_dump() for p in positions],
            "orders": [o.model_dump() for o in orders],
            "fills": [f.model_dump() for f in fills],
            "equity_curve": engine.db.list_equity_curve(limit=240),
            "risk": {
                "max_daily_drawdown_pct": engine.settings.max_daily_drawdown_pct,
                "max_gross_leverage": engine.settings.max_gross_leverage,
                "max_open_positions": engine.settings.max_open_positions,
                "risk_per_trade_pct": engine.settings.risk_per_trade_pct,
                "kelly_fraction": engine.settings.kelly_fraction,
                "kill_switch_active": engine.kill_switch_active,
            },
        }

    @app.post("/api/risk/size-preview")
    async def preview_risk_size(payload: SizePreviewPayload) -> dict[str, Any]:
        sym = payload.symbol.upper()
        quote = engine.market_data.get_quote(sym)
        if not quote:
            raise HTTPException(status_code=404, detail=f"Unknown symbol '{sym}'")
        account = engine.apply_drawdown_baseline(await engine.adapters.get().get_account())
        sent = engine.sentiment.get_symbol_sentiment(sym)
        sizing = engine.risk.size_position(
            equity=account.equity,
            entry_price=quote.last,
            atr=quote.atr,
            side=payload.side,
            contract_multiplier=quote.contract_multiplier,
            asset_class=quote.asset_class,
            sentiment_score=sent,
            symbol=sym,
        )
        return {
            "symbol": sym,
            "side": payload.side.value,
            "entry_price": quote.last,
            "atr_qty": sizing.atr_qty,
            "kelly_qty": sizing.kelly_qty,
            "notional_cap_qty": sizing.notional_cap_qty,
            "margin_cap_qty": sizing.margin_cap_qty,
            "required_margin": sizing.required_margin,
            "tick_size": sizing.tick_size,
            "final_qty": sizing.final_qty,
            "stop_loss": sizing.stop_loss,
            "take_profit": sizing.take_profit,
            "risk_dollars": sizing.risk_dollars,
            "kelly_fraction_used": sizing.kelly_fraction_used,
            "atr_used": sizing.atr_used,
            "sentiment_score": sent,
        }

    @app.post("/api/orders")
    async def place_order(req: OrderRequest) -> dict[str, Any]:
        sym = req.symbol.upper()
        adapter = engine.adapters.get(req.broker)
        account = engine.apply_drawdown_baseline(await adapter.get_account())
        positions = await adapter.get_positions()
        quote = engine.market_data.get_quote(sym)
        is_occ = is_occ_option_symbol(sym)
        asset_class = req.asset_class or (AssetClass.OPTIONS if is_occ else engine.market_data.get_asset_class(sym))
        mult = 100.0 if (asset_class == AssetClass.OPTIONS or is_occ) else engine.market_data.get_contract_multiplier(sym)
        ref_px = quote.last if quote else (float(req.limit_price) if req.limit_price else (engine.adapters.paper._mark_price(sym) if is_occ else 100.0))
        cur_atr = quote.atr if quote else ref_px * 0.015
        sent = engine.sentiment.get_symbol_sentiment(sym)

        if req.auto_size or req.qty is None or req.qty <= 0:
            sizing = engine.risk.size_position(
                equity=account.equity,
                entry_price=ref_px,
                atr=cur_atr,
                side=req.side,
                contract_multiplier=mult,
                asset_class=asset_class,
                sentiment_score=sent,
                symbol=sym,
            )
            req.qty = sizing.final_qty
            if req.stop_loss is None:
                req.stop_loss = sizing.stop_loss
            if req.take_profit is None:
                req.take_profit = sizing.take_profit

        qty_ok, qty_msg = validate_min_order_qty(sym, asset_class, float(req.qty))
        if not qty_ok:
            raise HTTPException(status_code=400, detail=qty_msg)

        if req.limit_price is not None:
            req.limit_price = round_price_for_asset(sym, asset_class, req.limit_price)
        if req.stop_price is not None:
            req.stop_price = round_price_for_asset(sym, asset_class, req.stop_price)
        if req.stop_loss is not None:
            req.stop_loss = round_price_for_asset(sym, asset_class, req.stop_loss)
        if req.take_profit is not None:
            req.take_profit = round_price_for_asset(sym, asset_class, req.take_profit)

        notional = float(req.qty) * ref_px * mult
        comp = engine.compliance.check_order_compliance(
            symbol=sym,
            asset_class=asset_class,
            side=req.side,
            order_notional=notional,
            account=account,
            positions=positions,
            broker_id=adapter.adapter_id,
        )
        if not comp.allowed:
            raise HTTPException(status_code=400, detail=comp.reason)

        req_margin = None
        if asset_class == AssetClass.FUTURES:
            fspec = get_futures_spec(sym)
            per_ct = (
                (fspec.intraday_margin if engine.settings.futures_intraday_only_under_overnight else fspec.overnight_margin)
                if fspec
                else 250.0
            )
            req_margin = float(req.qty) * per_ct

        check = engine.risk.check_pre_trade_risk(
            account=account,
            positions=positions,
            order_notional=notional,
            side=req.side,
            symbol=sym,
            kill_switch_active=engine.kill_switch_active,
            sentiment_score=sent,
            asset_class=asset_class,
            required_margin=req_margin,
        )
        if not check.allowed:
            raise HTTPException(status_code=400, detail=check.reason)

        existing = next((p for p in positions if p.symbol.upper() == sym), None)
        is_opening_or_same = existing is None or (
            (existing.side == "long" and req.side == OrderSide.BUY)
            or (existing.side == "short" and req.side == OrderSide.SELL)
        )
        trade_id = req.trade_id or (existing.trade_id if existing else None) or f"tr-{uuid.uuid4().hex[:12]}"
        req.trade_id = trade_id
        req.asset_class = asset_class

        order = await adapter.place_order(req)
        if adapter.adapter_id != "paper" and is_opening_or_same and existing is None:
            stop_oid = None
            if req.stop_loss is not None:
                try:
                    stop_oid = await adapter.sync_stop_order(
                        sym,
                        "long" if req.side == OrderSide.BUY else "short",
                        float(req.qty),
                        req.stop_loss,
                        asset_class=asset_class,
                    )
                except Exception:
                    stop_oid = None
            now_iso = datetime.now(timezone.utc).isoformat()
            engine.db.save_position(
                Position(
                    symbol=sym,
                    asset_class=asset_class,
                    broker=adapter.adapter_id,
                    qty=float(req.qty),
                    side="long" if req.side == OrderSide.BUY else "short",
                    avg_entry_price=order.avg_fill_price or ref_px,
                    market_price=ref_px,
                    contract_multiplier=mult,
                    stop_loss=req.stop_loss,
                    take_profit=req.take_profit,
                    initial_risk_per_unit=abs(ref_px - req.stop_loss) if req.stop_loss else None,
                    high_water_mark=ref_px,
                    low_water_mark=ref_px,
                    stop_mode="initial",
                    strategy_id=req.strategy_id or "manual",
                    trade_id=trade_id,
                    broker_stop_order_id=stop_oid,
                    opened_at=now_iso,
                    updated_at=now_iso,
                )
            )

        if is_opening_or_same:
            fill_px = order.avg_fill_price or ref_px
            engine._record_trade_event_safe(
                trade_id=trade_id,
                symbol=sym,
                asset_class=asset_class.value,
                broker=adapter.adapter_id,
                strategy_id=req.strategy_id or "manual",
                event_type="order_filled" if order.status == OrderStatus.FILLED else "order_submitted",
                title=f"Manual {req.side.value.upper()} {req.qty} {sym} ({order.status.value})",
                detail=f"{req.order_type.value.upper()} order @ {fill_px:.4f} (SL {req.stop_loss}, TP {req.take_profit})",
                price=fill_px,
                qty=float(req.qty),
                stop_loss=req.stop_loss,
                take_profit=req.take_profit,
                stop_mode="initial" if req.stop_loss else None,
                r_multiple=0.0,
                order_id=order.order_id,
                signal_id=req.signal_id,
            )

        return order.model_dump()

    @app.delete("/api/orders/{order_id}")
    async def cancel_order(order_id: str, broker: Optional[str] = None) -> dict[str, Any]:
        adapter = engine.adapters.get(broker)
        try:
            order = await adapter.cancel_order(order_id)
            return order.model_dump()
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))

    @app.post("/api/positions/{symbol}/close")
    async def close_position(symbol: str, broker: Optional[str] = None) -> dict[str, Any]:
        sym = symbol.upper()
        adapter = engine.adapters.get(broker)
        positions = await adapter.get_positions()
        existing = next((p for p in positions if p.symbol.upper() == sym), None)
        order = await adapter.close_position(sym, reason="api_manual_close")
        if order is None:
            raise HTTPException(status_code=404, detail=f"No open position for {sym}")
        if adapter.adapter_id != "paper" and existing is not None:
            engine.db.delete_position(sym, adapter.adapter_id)
            if existing.trade_id:
                engine._record_trade_event_safe(
                    trade_id=existing.trade_id,
                    symbol=sym,
                    asset_class=existing.asset_class.value,
                    broker=adapter.adapter_id,
                    strategy_id=existing.strategy_id,
                    event_type="position_closed",
                    title="Manual Position Close",
                    detail=f"Closed {existing.qty} {sym} via API",
                    price=existing.market_price,
                    qty=existing.qty,
                    order_id=order.order_id,
                )
        return order.model_dump()

    # --- Strategies & Walk-Forward Lab ---

    @app.get("/api/strategies")
    async def list_strategies() -> list[dict[str, Any]]:
        return [s.model_dump() for s in engine.strategies.list_strategies()]

    @app.post("/api/strategies/{strategy_id}/toggle")
    async def toggle_strategy(strategy_id: str, payload: Optional[StrategyTogglePayload] = Body(default=None)) -> dict[str, Any]:
        try:
            info = engine.strategies.toggle(strategy_id, enabled=payload.enabled if payload else None)
            await engine.notifications.notify(
                event_type="strategy_change",
                severity="info",
                title=f"Strategy {'Enabled' if info.enabled else 'Disabled'}: {info.strategy_id}",
                message=f"{info.name} toggled to {'ENABLED' if info.enabled else 'DISABLED'}",
                key=f"toggle:{info.strategy_id}",
                metadata={"strategy_id": info.strategy_id, "enabled": info.enabled},
                bypass_cooldown=True,
            )
            return info.model_dump()
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))

    @app.put("/api/strategies/{strategy_id}/params")
    async def update_strategy_params(strategy_id: str, payload: StrategyParamsPayload) -> dict[str, Any]:
        try:
            info = engine.strategies.update_params(strategy_id, payload.params, source="manual", note=payload.note)
            return info.model_dump()
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))

    @app.get("/api/strategies/signals")
    async def list_signals(strategy_id: Optional[str] = None, limit: int = 60) -> list[dict[str, Any]]:
        sigs = engine.db.list_signals(strategy_id=strategy_id, limit=limit)
        if not sigs:
            # Generate current snapshot signals across primary symbols for immediate visibility
            out: list[dict[str, Any]] = []
            for sym in ["SPY", "NVDA", "BTC-USD", "ES"]:
                bars = engine.market_data.get_bars(sym, limit=120)
                bench = engine.market_data.get_pair_benchmark(sym)
                ctx = {"benchmark_symbol": bench, "benchmark_bars": engine.market_data.get_bars(bench, 120)} if bench else None
                for info in engine.strategies.list_strategies():
                    if strategy_id and info.strategy_id != strategy_id:
                        continue
                    strat = engine.strategies.get(info.strategy_id)
                    sig = strat.evaluate(sym, bars, context=ctx)
                    out.append(sig.model_dump())
            return out[:limit]
        return [s.model_dump() for s in sigs]

    @app.get("/api/strategies/{strategy_id}/versions")
    async def list_strategy_versions(strategy_id: str) -> list[dict[str, Any]]:
        try:
            return engine.strategies.list_versions(strategy_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))

    @app.post("/api/strategies/{strategy_id}/rollback")
    async def rollback_strategy(strategy_id: str, payload: StrategyRollbackPayload) -> dict[str, Any]:
        try:
            info = engine.strategies.rollback(strategy_id, payload.version)
            return info.model_dump()
        except (KeyError, ValueError) as exc:
            raise HTTPException(status_code=404, detail=str(exc))

    @app.post("/api/strategies/custom")
    async def create_custom_strategy(payload: CustomStrategyCreatePayload) -> dict[str, Any]:
        try:
            assets = (
                [AssetClass(a.strip().lower()) for a in payload.supported_assets]
                if payload.supported_assets
                else None
            )
            info = engine.strategies.create_custom_strategy(
                name=payload.name,
                rules=payload.rules,
                params=payload.params,
                category=payload.category,
                description=payload.description,
                timeframe=payload.timeframe,
                supported_assets=assets,
                source=payload.source,
                note=payload.note,
            )
            return info.model_dump()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.put("/api/strategies/custom/{strategy_id}")
    async def revise_custom_strategy(strategy_id: str, payload: CustomStrategyUpdatePayload) -> dict[str, Any]:
        try:
            info = engine.strategies.revise_custom_strategy(
                strategy_id=strategy_id,
                rules=payload.rules,
                params=payload.params,
                name=payload.name,
                category=payload.category,
                description=payload.description,
                timeframe=payload.timeframe,
                source=payload.source,
                note=payload.note,
            )
            return info.model_dump()
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.delete("/api/strategies/custom/{strategy_id}")
    async def delete_custom_strategy(strategy_id: str) -> dict[str, Any]:
        ok = engine.strategies.delete_custom_strategy(strategy_id)
        if not ok:
            raise HTTPException(status_code=404, detail=f"Custom strategy '{strategy_id}' not found")
        return {"deleted": strategy_id}

    @app.post("/api/strategies/ai-assist")
    async def ai_assist_strategy(payload: StrategyAIAssistPayload) -> dict[str, Any]:
        current_info = None
        if payload.strategy_id:
            try:
                current_info = engine.strategies.get(payload.strategy_id).to_info()
            except KeyError as exc:
                raise HTTPException(status_code=404, detail=str(exc))
        return await assist_strategy_design(
            prompt=payload.prompt,
            router=engine.ai,
            current_strategy=current_info,
            harness_id=payload.harness_id,
            backtest_summary=payload.backtest_summary,
        )

    # --- Backtesting Engine & Run History ---

    @app.post("/api/backtest/run")
    async def run_backtest(cfg: BacktestConfig, sync: bool = Query(default=False)) -> dict[str, Any]:
        try:
            engine.strategies.get(cfg.strategy_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))

        try:
            if sync:
                return engine.backtester.run_sync(cfg)
            return await engine.backtester.start_job(cfg)
        except (KeyError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/backtest/jobs/{job_id}")
    async def get_backtest_job(job_id: str) -> dict[str, Any]:
        job = engine.backtester.get_job(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail=f"Backtest job '{job_id}' not found")
        return job

    @app.get("/api/backtest/runs")
    async def list_backtest_runs(limit: int = Query(default=30, ge=1, le=200)) -> list[dict[str, Any]]:
        return engine.db.list_backtest_runs(limit=limit)

    @app.get("/api/backtest/runs/{run_id}")
    async def get_backtest_run(run_id: str) -> dict[str, Any]:
        run = engine.db.get_backtest_run(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail=f"Backtest run '{run_id}' not found")
        return run

    @app.get("/api/lab/runs")
    async def list_lab_runs(limit: int = 30) -> list[dict[str, Any]]:
        return engine.db.list_lab_runs(limit=limit)

    @app.post("/api/lab/run")
    async def run_lab_optimization(req: WalkForwardRequest) -> dict[str, Any]:
        bars = engine.market_data.get_bars(req.symbol, limit=340)
        if not bars:
            raise HTTPException(status_code=404, detail=f"Unknown symbol '{req.symbol}'")
        bench = engine.market_data.get_pair_benchmark(req.symbol)
        ctx = {"benchmark_symbol": bench, "benchmark_bars": engine.market_data.get_bars(bench, 340)} if bench else None
        try:
            res = engine.lab.run_walk_forward(
                strategy_id=req.strategy_id,
                symbol=req.symbol,
                bars=bars,
                n_folds=req.n_folds,
                train_ratio=req.train_ratio,
                embargo_bars=req.embargo_bars,
                auto_promote=req.auto_promote,
                initial_capital=req.initial_capital,
                context=ctx,
            )
            return res.model_dump()
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/lab/runs/{run_id}/promote")
    async def promote_lab_run(run_id: str) -> dict[str, Any]:
        try:
            res = engine.lab.promote_run(run_id)
            return res.model_dump()
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc))

    @app.post("/api/lab/benchmark")
    async def run_lab_benchmark(
        payload: Optional[BatchBenchmarkPayload] = Body(default=None),
    ) -> dict[str, Any]:
        req = payload or BatchBenchmarkPayload()
        if req.n_folds < 1:
            raise HTTPException(status_code=400, detail="n_folds must be >= 1")
        if req.bars_limit < 1:
            raise HTTPException(status_code=400, detail="bars_limit must be >= 1")

        cur_engine = _current_engine()
        kwargs: dict[str, Any] = {
            "symbols": req.symbols,
            "strategy_ids": req.strategy_ids,
            "timeframe": req.timeframe,
            "bars_limit": req.bars_limit,
            "n_folds": req.n_folds,
            "auto_prune": req.auto_prune,
            "auto_promote": req.auto_promote,
            "watchlist_category": req.watchlist_category,
            "watchlist_id": req.watchlist_id,
        }
        try:
            if hasattr(cur_engine, "run_watchlist_benchmark"):
                res = cur_engine.run_watchlist_benchmark(**kwargs)
                report = await res if inspect.isawaitable(res) else res
            else:
                wf = getattr(cur_engine, "walk_forward", None) or getattr(cur_engine, "lab", None)
                if wf is None or not hasattr(wf, "run_batch_benchmark"):
                    raise HTTPException(status_code=501, detail="Batch walk-forward benchmark is unavailable")
                fb_kwargs = dict(kwargs)
                try:
                    sig = inspect.signature(wf.run_batch_benchmark)
                    if (
                        getattr(wf, "market_data", None) is None
                        and getattr(cur_engine, "market_data", None) is not None
                        and "market_data" in sig.parameters
                    ):
                        fb_kwargs["market_data"] = cur_engine.market_data
                except (TypeError, ValueError):
                    pass
                if inspect.iscoroutinefunction(wf.run_batch_benchmark):
                    report = await wf.run_batch_benchmark(**fb_kwargs)
                else:
                    res = await asyncio.to_thread(wf.run_batch_benchmark, **fb_kwargs)
                    report = await res if inspect.isawaitable(res) else res
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

        if not isinstance(report, dict):
            raise HTTPException(status_code=500, detail="Invalid benchmark report payload")
        return {**report, "available": True}

    @app.get("/api/lab/benchmark/latest")
    async def get_latest_lab_benchmark() -> dict[str, Any]:
        cur_engine = _current_engine()
        report: Any = None
        if hasattr(cur_engine, "get_latest_benchmark"):
            res = cur_engine.get_latest_benchmark()
            report = await res if inspect.isawaitable(res) else res
        else:
            wf = getattr(cur_engine, "walk_forward", None) or getattr(cur_engine, "lab", None)
            if wf is not None and hasattr(wf, "get_last_benchmark"):
                res = wf.get_last_benchmark()
                report = await res if inspect.isawaitable(res) else res
            if report is None:
                db = getattr(cur_engine, "db", None)
                if db is not None:
                    if hasattr(db, "get_state"):
                        report = db.get_state("last_wf_benchmark")
                    elif hasattr(db, "get_engine_state"):
                        report = db.get_engine_state("last_wf_benchmark")

        if isinstance(report, dict):
            return {**report, "available": True}
        return {
            "available": False,
            "leaderboard": [],
            "pair_results": [],
            "symbols_tested": [],
            "symbols_skipped": [],
            "skipped_symbols": [],
            "failures": [],
            "pruned_strategies": [],
        }

    # --- Options & Black-Scholes Greeks ---

    @app.post("/api/options/price")
    async def options_price(req: OptionPriceRequest) -> dict[str, Any]:
        res = price_and_greeks(
            spot=req.spot,
            strike=req.strike,
            time_to_expiry=req.dte_days / 365.0,
            rate=req.rate,
            volatility=req.volatility,
            option_type=req.option_type,
            dividend_yield=req.dividend_yield,
        )
        return res.model_dump()

    @app.post("/api/options/iv")
    async def options_implied_vol(req: ImpliedVolRequest) -> dict[str, Any]:
        try:
            iv = implied_volatility(
                market_price=req.market_price,
                spot=req.spot,
                strike=req.strike,
                time_to_expiry=req.dte_days / 365.0,
                rate=req.rate,
                option_type=req.option_type,
                dividend_yield=req.dividend_yield,
            )
            greeks = price_and_greeks(
                spot=req.spot,
                strike=req.strike,
                time_to_expiry=req.dte_days / 365.0,
                rate=req.rate,
                volatility=iv,
                option_type=req.option_type,
                dividend_yield=req.dividend_yield,
            )
            return {"implied_volatility": round(iv, 6), "greeks": greeks.model_dump()}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/options/chain/{symbol}")
    async def options_chain(
        symbol: str,
        dte_days: float = Query(default=30.0, gt=0.0, le=730.0),
        rate: float = Query(default=0.045),
        base_vol: Optional[float] = Query(default=None, gt=0.0, le=3.0),
    ) -> dict[str, Any]:
        sym = symbol.upper()
        quote = engine.market_data.get_quote(sym)
        if not quote:
            raise HTTPException(status_code=404, detail=f"Symbol '{sym}' not found")
        spec = engine.market_data.get_spec(sym)
        vol = base_vol if base_vol is not None else (spec.annual_vol if spec else 0.25)
        chain = generate_option_chain(spot=quote.last, dte_days=dte_days, rate=rate, base_vol=vol)
        return {"symbol": sym, "spot": quote.last, "dte_days": dte_days, "base_vol": vol, "chain": chain}

    @app.post("/api/options/portfolio-greeks")
    async def portfolio_greeks(payload: PortfolioGreeksPayload) -> dict[str, Any]:
        return aggregate_portfolio_greeks(payload.positions)

    @app.get("/api/options/portfolio-greeks")
    async def current_portfolio_greeks() -> dict[str, Any]:
        positions = await engine.adapters.get().get_positions()
        opt_pos = []
        for p in positions:
            if p.asset_class.value != "options":
                continue
            occ = parse_occ_symbol(p.symbol)
            if occ:
                und_q = engine.market_data.get_quote(occ["underlying"])
                spec = engine.market_data.get_spec(occ["underlying"])
                opt_pos.append(
                    {
                        "spot": und_q.last if und_q else 100.0,
                        "strike": occ["strike"],
                        "dte_days": max(0.5, occ["dte_days"]),
                        "volatility": spec.annual_vol if spec else 0.25,
                        "qty": p.qty if p.side == "long" else -p.qty,
                        "contract_multiplier": p.contract_multiplier or 100.0,
                        "option_type": OptionType(occ["option_type"]),
                    }
                )
            else:
                opt_pos.append(
                    {
                        "spot": p.market_price,
                        "strike": round(p.market_price, 0),
                        "dte_days": 30.0,
                        "volatility": 0.25,
                        "qty": p.qty if p.side == "long" else -p.qty,
                        "contract_multiplier": p.contract_multiplier,
                        "option_type": OptionType.CALL,
                    }
                )
        return aggregate_portfolio_greeks(opt_pos)

    @app.get("/api/options/live-chain/{symbol}")
    async def options_live_chain(
        symbol: str,
        dte_days: float = Query(default=30.0, gt=0.0, le=365.0),
        expiry: Optional[str] = Query(default=None),
    ) -> dict[str, Any]:
        sym = symbol.upper()
        if engine.market_data.get_quote(sym) is None:
            raise HTTPException(status_code=404, detail=f"Symbol '{sym}' not found")
        return await fetch_live_option_chain(
            sym,
            engine.market_data,
            dte_days=dte_days,
            expiry=expiry,
            adapters=engine.adapters,
        )

    @app.post("/api/options/select-contract")
    async def options_select_contract(payload: OptionSelectPayload) -> dict[str, Any]:
        sym = payload.symbol.upper()
        if engine.market_data.get_quote(sym) is None:
            raise HTTPException(status_code=404, detail=f"Symbol '{sym}' not found")
        adapter = engine.adapters.get()
        account = engine.apply_drawdown_baseline(await adapter.get_account())
        chain_data = await fetch_live_option_chain(
            sym,
            engine.market_data,
            dte_days=payload.dte_days,
            expiry=payload.expiry,
            adapters=engine.adapters,
        )
        sel = select_option_trade(
            symbol=sym,
            side=payload.side,
            equity=account.equity,
            risk_dollars=account.equity * engine.settings.risk_per_trade_pct,
            chain_data=chain_data,
            settings=engine.settings,
        )
        return {"chain_source": chain_data["source"], "is_live": chain_data["is_live"], **sel}

    @app.post("/api/options/order")
    async def place_options_order(payload: OptionOrderPayload) -> dict[str, Any]:
        sym = payload.symbol.upper()
        adapter = engine.adapters.get()
        account = engine.apply_drawdown_baseline(await adapter.get_account())
        positions = await adapter.get_positions()
        chain_data = await fetch_live_option_chain(
            sym,
            engine.market_data,
            dte_days=payload.dte_days,
            expiry=payload.expiry,
            adapters=engine.adapters,
        )
        sel: Optional[dict[str, Any]] = None
        if payload.occ_symbol and payload.short_occ_symbol:
            mid = float(payload.limit_price or 1.50)
            sel = {
                "selected": True,
                "structure": "vertical_debit_spread",
                "occ_symbol": payload.occ_symbol.upper(),
                "limit_price": mid,
                "stop_loss": round(max(0.05, mid * 0.55), 2),
                "take_profit": round(mid * 1.75, 2),
                "legs": [
                    {"occ_symbol": payload.occ_symbol.upper(), "side": "buy", "qty": payload.qty, "limit_price": mid},
                    {"occ_symbol": payload.short_occ_symbol.upper(), "side": "sell", "qty": payload.qty, "limit_price": 0.50},
                ],
                "reason": f"Manual vertical spread {payload.occ_symbol}/{payload.short_occ_symbol}",
            }
        elif payload.occ_symbol:
            all_rows = list(chain_data.get("calls", [])) + list(chain_data.get("puts", []))
            match = next((r for r in all_rows if r["occ_symbol"] == payload.occ_symbol.upper()), None)
            mid = float(payload.limit_price or (match["mid"] if match else 1.50))
            sel = {
                "selected": True,
                "structure": "single_leg",
                "occ_symbol": payload.occ_symbol.upper(),
                "limit_price": mid,
                "stop_loss": round(max(0.05, mid * 0.62), 2),
                "take_profit": round(mid * 1.65, 2),
                "iv": match["iv"] if match else chain_data.get("atm_iv", 0.25),
                "reason": f"Manual OCC contract {payload.occ_symbol.upper()} @ ${mid:.2f}",
            }
        else:
            sel = select_option_trade(
                symbol=sym,
                side=payload.side,
                equity=account.equity,
                risk_dollars=account.equity * engine.settings.risk_per_trade_pct,
                chain_data=chain_data,
                settings=engine.settings,
            )

        if not sel or not sel.get("selected"):
            raise HTTPException(status_code=400, detail=(sel or {}).get("reason", "No qualifying option contract found"))

        limit_px = float(payload.limit_price or sel["limit_price"])
        notional = limit_px * 100.0 * payload.qty
        comp = engine.compliance.check_order_compliance(
            symbol=sel["occ_symbol"],
            asset_class=AssetClass.OPTIONS,
            side=OrderSide.BUY,
            order_notional=notional,
            account=account,
            positions=positions,
            broker_id=adapter.adapter_id,
        )
        if not comp.allowed:
            raise HTTPException(status_code=400, detail=comp.reason)

        check = engine.risk.check_pre_trade_risk(
            account=account,
            positions=positions,
            order_notional=notional,
            side=OrderSide.BUY,
            symbol=sel["occ_symbol"],
            kill_switch_active=engine.kill_switch_active,
            asset_class=AssetClass.OPTIONS,
        )
        if not check.allowed:
            raise HTTPException(status_code=400, detail=check.reason)

        trade_id = f"tr-{uuid.uuid4().hex[:12]}"
        if sel["structure"] == "vertical_debit_spread":
            leg_reqs = [
                OrderRequest(
                    symbol=leg["occ_symbol"],
                    side=OrderSide(leg["side"]),
                    qty=float(payload.qty),
                    order_type=OrderType.LIMIT,
                    limit_price=float(leg["limit_price"]),
                    asset_class=AssetClass.OPTIONS,
                    broker=adapter.adapter_id,
                    strategy_id="options_vol_surface",
                    trade_id=trade_id,
                    stop_loss=sel["stop_loss"] if leg["side"] == "buy" else None,
                    take_profit=sel["take_profit"] if leg["side"] == "buy" else None,
                    meta={"reason": sel["reason"], "structure": "vertical_debit_spread", "iv": chain_data.get("atm_iv")},
                )
                for leg in sel["legs"]
            ]
            orders = await adapter.place_multi_leg_order(leg_reqs, limit_price=limit_px, meta={"trade_id": trade_id})
        else:
            orders = [
                await adapter.place_order(
                    OrderRequest(
                        symbol=sel["occ_symbol"],
                        side=OrderSide.BUY,
                        qty=float(payload.qty),
                        order_type=OrderType.LIMIT,
                        limit_price=limit_px,
                        asset_class=AssetClass.OPTIONS,
                        broker=adapter.adapter_id,
                        strategy_id="options_vol_surface",
                        trade_id=trade_id,
                        stop_loss=sel["stop_loss"],
                        take_profit=sel["take_profit"],
                        meta={"reason": sel["reason"], "iv": sel.get("iv")},
                    )
                )
            ]

        engine._record_trade_event_safe(
            trade_id=trade_id,
            symbol=sel["occ_symbol"],
            asset_class="options",
            broker=adapter.adapter_id,
            strategy_id="options_vol_surface",
            event_type="order_filled" if orders[0].status == OrderStatus.FILLED else "order_submitted",
            title=f"Options Order ({sel['structure']})",
            detail=sel["reason"],
            price=limit_px,
            qty=float(payload.qty),
            stop_loss=sel["stop_loss"],
            take_profit=sel["take_profit"],
            stop_mode="initial",
            order_id=orders[0].order_id,
        )
        return {
            "trade_id": trade_id,
            "structure": sel["structure"],
            "selection": sel,
            "orders": [o.model_dump() for o in orders],
        }

    # --- Compliance, Multi-Asset Readiness, Real-Time Signaling & Trade Timelines ---

    @app.get("/api/compliance/readiness")
    async def get_compliance_readiness() -> dict[str, Any]:
        adapter = engine.adapters.get()
        try:
            acct = engine.apply_drawdown_baseline(await adapter.get_account())
            pos = await adapter.get_positions()
        except Exception:
            acct = engine.apply_drawdown_baseline(await engine.adapters.paper.get_account())
            pos = await engine.adapters.paper.get_positions()
        return engine.compliance.readiness_snapshot(
            account=acct,
            positions=pos,
            active_broker=adapter.adapter_id,
            market_data_mode=engine.settings.market_data_mode,
        )

    @app.get("/api/signals")
    async def get_signals_feed(
        symbol: Optional[str] = None,
        strategy_id: Optional[str] = None,
        asset_class: Optional[str] = None,
        status: Optional[str] = None,
        action: Optional[str] = None,
        executed: Optional[bool] = None,
        search: Optional[str] = None,
        limit: int = Query(default=120, ge=1, le=500),
    ) -> dict[str, Any]:
        rows = engine.db.query_signals(
            strategy_id=strategy_id,
            symbol=symbol,
            status=status,
            asset_class=asset_class,
            limit=limit,
        )
        if action:
            act_l = action.strip().lower()
            rows = [r for r in rows if r.action.value == act_l]
        if executed is not None:
            rows = [r for r in rows if bool(r.executed) == executed]
        if search and search.strip():
            q = search.strip().upper()
            rows = [
                r
                for r in rows
                if q in r.symbol.upper()
                or q in r.strategy_id.upper()
                or q in (r.decision_reason or "").upper()
                or q in r.reason.upper()
            ]
        return {
            "signals": [r.model_dump() for r in rows],
            "stats": engine.db.signal_stats(limit=500),
        }

    @app.get("/api/signals/stats")
    async def get_signal_stats() -> dict[str, Any]:
        return engine.db.signal_stats(limit=500)

    @app.post("/api/signals/scan")
    async def scan_signals_now() -> dict[str, Any]:
        return await engine.scan_signals_now()

    @app.get("/api/trades/timelines")
    async def get_trade_timelines(
        asset_class: Optional[str] = None,
        status: Optional[str] = None,
        search: Optional[str] = None,
        limit: int = Query(default=100, ge=1, le=500),
    ) -> dict[str, Any]:
        trades = engine.db.list_trade_timelines(
            limit=limit,
            asset_class=asset_class,
            status=status,
            search=search,
        )
        return {"trades": trades}

    @app.get("/api/trades/{trade_id}/timeline")
    async def get_trade_timeline_detail(trade_id: str) -> dict[str, Any]:
        detail = await engine.get_trade_timeline(trade_id)
        if detail is None:
            raise HTTPException(status_code=404, detail=f"Trade timeline '{trade_id}' not found")
        return detail

    # --- News & Sentiment ---

    @app.get("/api/news")
    async def list_news(symbol: Optional[str] = None, limit: int = 50) -> list[dict[str, Any]]:
        return [n.model_dump() for n in engine.sentiment.list_items(symbol=symbol, limit=limit)]

    @app.get("/api/news/sentiment")
    async def get_sentiment_summary() -> dict[str, Any]:
        return engine.sentiment.summary(engine.market_data.symbols()).model_dump()

    @app.post("/api/news/ingest")
    async def ingest_news(payload: NewsIngestPayload) -> dict[str, Any]:
        item = engine.sentiment.ingest_item(
            headline=payload.headline,
            body=payload.body,
            source=payload.source,
            symbols=payload.symbols,
        )
        return item.model_dump()

    @app.post("/api/news/sync")
    async def sync_live_news() -> dict[str, Any]:
        return await engine.sentiment.ingest_live_news(engine.market_data.symbols(), adapters=engine.adapters)

    # --- Broker Adapters & TradingView Webhooks ---

    @app.get("/api/adapters")
    async def list_adapters() -> list[dict[str, Any]]:
        return engine.adapters.list_adapters()

    @app.post("/api/adapters/active")
    async def set_active_adapter(payload: ActiveAdapterPayload) -> dict[str, Any]:
        try:
            return engine.adapters.set_active(payload.adapter_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))

    @app.get("/api/adapters/{adapter_id}/health")
    async def adapter_health(adapter_id: str) -> dict[str, Any]:
        try:
            adapter = engine.adapters.get(adapter_id)
            return await adapter.health_check()
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))

    @app.post("/api/webhooks/tradingview")
    async def tradingview_webhook(
        request: Request,
        x_meridian_signature: Optional[str] = Header(default=None),
    ) -> dict[str, Any]:
        raw_body = await request.body()
        try:
            return await engine.webhooks.handle_alert(
                raw_body=raw_body,
                signature_header=x_meridian_signature,
                kill_switch_active=engine.kill_switch_active,
            )
        except WebhookAuthError as exc:
            raise HTTPException(status_code=401, detail=str(exc))
        except WebhookDuplicateError as exc:
            raise HTTPException(status_code=409, detail=str(exc))
        except (WebhookRiskError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/webhooks/events")
    async def list_webhook_events(limit: int = 50) -> list[dict[str, Any]]:
        return engine.webhooks.list_events(limit=limit)

    # --- AI & CLI Harnesses ---

    @app.get("/api/ai/harnesses")
    async def list_ai_harnesses() -> list[dict[str, Any]]:
        return engine.ai.list_harnesses()

    @app.post("/api/ai/complete")
    async def run_ai_complete(req: AIRequest) -> dict[str, Any]:
        try:
            return await engine.run_ai(req)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))

    @app.get("/api/ai/history")
    async def list_ai_history(limit: int = 30) -> list[dict[str, Any]]:
        return engine.ai.history(limit=limit)

    @app.post("/api/ai/harnesses/test-all")
    async def test_all_ai_harnesses(payload: Optional[AITestPayload] = Body(default=None)) -> list[dict[str, Any]]:
        live = payload.live_prompt if payload else False
        return await engine.ai.test_all(live_prompt=live)

    @app.post("/api/ai/harnesses/{harness_id}/test")
    async def test_ai_harness(harness_id: str, payload: Optional[AITestPayload] = Body(default=None)) -> dict[str, Any]:
        live = payload.live_prompt if payload else False
        try:
            return await engine.ai.test_harness(harness_id, live_prompt=live)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))

    # --- Paper Account Controls, Broker/Mode Overview & Trade Desks ---

    @app.post("/api/paper/reset")
    async def reset_paper_account(payload: Optional[PaperResetPayload] = Body(default=None)) -> dict[str, Any]:
        try:
            cap = payload.initial_capital if payload else None
            clr = payload.clear_history if payload else True
            return await engine.reset_paper_account(initial_capital=cap, clear_history=clr)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/paper/balance")
    async def adjust_paper_balance(payload: PaperBalancePayload) -> dict[str, Any]:
        try:
            return await engine.adjust_paper_balance(amount=payload.amount, mode=payload.mode)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/paper/profile")
    async def apply_paper_profile(payload: AccountProfilePayload) -> dict[str, Any]:
        try:
            return await engine.apply_account_profile(
                profile=payload.profile,
                reset_balance=payload.reset_balance,
                clear_history=payload.clear_history,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/overview/accounts")
    async def overview_accounts() -> dict[str, Any]:
        return await engine.get_overview_accounts()

    @app.post("/api/mode")
    async def switch_trading_mode(payload: ModeSwitchPayload) -> dict[str, Any]:
        try:
            return await engine.switch_mode(payload.mode, broker=payload.broker)
        except (ValueError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/desks/summary")
    async def desk_summary(
        asset_class: Optional[str] = Query(default=None),
        strategy_id: Optional[str] = Query(default=None),
    ) -> dict[str, Any]:
        ac = asset_class.strip().lower() if asset_class and asset_class.lower() != "all" else None
        sid = strategy_id.strip() if strategy_id and strategy_id.lower() != "all" else None

        all_strats = [s.model_dump(mode="json") for s in engine.strategies.list_strategies()]
        if ac:
            compat_strats = [
                s for s in all_strats if ac in [str(getattr(a, "value", a)).lower() for a in s["supported_assets"]]
            ]
        else:
            compat_strats = all_strats

        all_trades = engine.db.list_trade_journal(limit=1000)
        full_attr = compute_attribution(all_trades)
        strat_perf = full_attr.get("by_strategy", {})
        for s in compat_strats:
            s["attribution"] = strat_perf.get(
                s["strategy_id"],
                {"trade_count": 0, "win_rate": 0.0, "net_pnl": 0.0, "profit_factor": 1.0, "avg_r": 0.0},
            )

        all_quotes = [q.model_dump(mode="json") for q in engine.market_data.list_quotes()]
        if ac == "options":
            # Options strategies trade underlying equities & indices cleanly
            filtered_quotes = [q for q in all_quotes if q["asset_class"] in {"equity", "options"}]
        elif ac:
            filtered_quotes = [q for q in all_quotes if q["asset_class"] == ac]
        else:
            filtered_quotes = all_quotes

        adapter = engine.adapters.get()
        try:
            positions = [p.model_dump(mode="json") for p in await adapter.get_positions()]
        except Exception:
            positions = [p.model_dump(mode="json") for p in await engine.adapters.paper.get_positions()]

        if ac:
            positions = [p for p in positions if p["asset_class"] == ac]
        if sid:
            positions = [p for p in positions if (p.get("strategy_id") or "") == sid]

        open_exposure = round(
            sum(abs(float(p["qty"]) * float(p["market_price"]) * float(p["contract_multiplier"])) for p in positions),
            2,
        )

        quote_ac_map = {q["symbol"]: q["asset_class"] for q in all_quotes}
        signals = [s.model_dump(mode="json") for s in engine.db.list_signals(strategy_id=sid, limit=120)]
        if ac:
            signals = [s for s in signals if quote_ac_map.get(s["symbol"]) == ac or (ac == "options" and quote_ac_map.get(s["symbol"]) == "equity")]

        filtered_trades = engine.db.list_trade_journal(limit=300, asset_class=ac, strategy_id=sid)
        desk_attr = compute_attribution(filtered_trades)

        return {
            "asset_class": ac or "all",
            "strategy_id": sid or "all",
            "strategies": compat_strats,
            "quotes": filtered_quotes,
            "positions": positions,
            "signals": signals[:60],
            "trades": filtered_trades[:120],
            "attribution": desk_attr,
            "open_exposure": open_exposure,
        }

    # --- Autonomy Intelligence, Self-Reflection & Trade Journal ---

    @app.get("/api/autonomy/config")
    async def get_autonomy_config() -> dict[str, Any]:
        return engine.autonomy_status()

    @app.put("/api/autonomy/config")
    async def update_autonomy_config(payload: AutonomyConfig) -> dict[str, Any]:
        return engine.update_autonomy_config(payload)

    @app.get("/api/autonomy/journal")
    async def list_autonomy_journal(
        asset_class: Optional[str] = None,
        strategy_id: Optional[str] = None,
        broker: Optional[str] = None,
        limit: int = Query(default=250, ge=1, le=2000),
    ) -> dict[str, Any]:
        ac = asset_class.lower() if asset_class and asset_class.lower() != "all" else None
        sid = strategy_id if strategy_id and strategy_id.lower() != "all" else None
        brk = broker.lower() if broker and broker.lower() != "all" else None
        trades = engine.db.list_trade_journal(limit=limit, broker=brk, asset_class=ac, strategy_id=sid)
        return {"trades": trades, "attribution": compute_attribution(trades)}

    @app.get("/api/autonomy/reviews")
    async def list_autonomy_reviews(limit: int = Query(default=50, ge=1, le=200)) -> list[dict[str, Any]]:
        return engine.db.list_session_reviews(limit=limit)

    @app.post("/api/autonomy/review")
    async def generate_autonomy_review(payload: Optional[SessionReviewRequestPayload] = Body(default=None)) -> dict[str, Any]:
        return await engine.advisor.generate_review(
            session_id=engine.session_id,
            broker=engine.adapters.active_broker,
            mode=engine.trading_mode,
            autonomy_cfg=engine.autonomy_cfg,
            use_ai=payload.use_ai if payload else False,
            harness_id=payload.harness_id if payload else None,
        )

    @app.post("/api/autonomy/reviews/{review_id}/apply")
    async def apply_autonomy_review(review_id: str) -> dict[str, Any]:
        async def _update_risk_pct(val: float) -> None:
            engine.vault.set_var("MERIDIAN_RISK_PER_TRADE_PCT", str(val), is_secret=False, category="risk")
            await engine.reload_from_vault(changed_keys={"MERIDIAN_RISK_PER_TRADE_PCT"})

        try:
            return await engine.advisor.apply_review_actions(
                review_id=review_id,
                autonomy_cfg=engine.autonomy_cfg,
                on_save_cfg=lambda c: engine.update_autonomy_config(c),
                on_update_risk_pct=_update_risk_pct,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))

    @app.get("/api/autonomy/intelligence")
    async def get_autonomy_intelligence() -> dict[str, Any]:
        return await engine.intelligence_snapshot()

    @app.get("/api/autonomy/shadow")
    async def get_autonomy_shadow(
        strategy_id: Optional[str] = Query(default=None),
        limit: int = Query(default=120, ge=1, le=500),
    ) -> dict[str, Any]:
        sid = strategy_id.strip() if strategy_id and strategy_id.strip().lower() != "all" else None
        summary = (
            engine.shadow.recovery_summary(strategy_id=sid)
            if sid is not None
            else engine.shadow.recovery_summary()
        )
        trades = (
            engine.db.list_shadow_trades(strategy_id=sid, limit=limit)
            if sid is not None
            else engine.db.list_shadow_trades(limit=limit)
        )
        return {"summary": summary, "trades": trades}

    @app.get("/api/autonomy/blackouts")
    async def list_autonomy_blackouts(
        active_only: bool = Query(default=False),
    ) -> dict[str, Any]:
        windows = (
            engine.db.list_blackout_windows(active_only=True)
            if active_only
            else engine.db.list_blackout_windows()
        )
        return {"windows": windows}

    @app.post("/api/autonomy/blackouts")
    async def create_autonomy_blackout(payload: BlackoutWindowPayload) -> dict[str, Any]:
        title = payload.title.strip()
        if not title:
            raise HTTPException(status_code=400, detail="title cannot be empty")
        scope = (payload.scope or "all").strip().lower()
        if scope not in {"all", "equity", "options", "futures", "crypto", "forex"}:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid scope '{payload.scope}'. Must be one of: all, equity, options, futures, crypto, forex",
            )
        sym = payload.symbol.strip().upper() if payload.symbol and payload.symbol.strip() else None
        start_at = payload.start_at.strip()
        end_at = payload.end_at.strip()
        if not start_at or not end_at:
            raise HTTPException(status_code=400, detail="start_at and end_at must be non-empty")
        return engine.db.save_blackout_window(
            {
                "title": title,
                "scope": scope,
                "symbol": sym,
                "start_at": start_at,
                "end_at": end_at,
                "reason": payload.reason.strip(),
            }
        )

    @app.delete("/api/autonomy/blackouts/{blackout_id}")
    async def delete_autonomy_blackout(blackout_id: str) -> dict[str, Any]:
        deleted = engine.db.delete_blackout_window(blackout_id)
        if not deleted:
            raise HTTPException(status_code=404, detail=f"Blackout window '{blackout_id}' not found")
        return {"deleted": blackout_id}

    # --- Crash Recovery & Orphan Position Reconciliation ---

    @app.get("/api/reconciliation/status")
    async def get_reconciliation_status() -> dict[str, Any]:
        return {
            "last_report": engine.reconciler.last_report,
            "adopted_count": engine.reconciler.adopted_count,
            "last_reconciled_at": engine.reconciler.last_reconciled_at,
            "reconcile_on_startup": engine.settings.reconcile_on_startup,
        }

    @app.post("/api/reconciliation/run")
    async def run_reconciliation(payload: Optional[ReconcilePayload] = Body(default=None)) -> dict[str, Any]:
        report = await engine.reconciler.reconcile_all(brokers=payload.brokers if payload else None)
        await engine.ws_hub.broadcast(await engine.snapshot_payload(extra={"event": "positions_reconciled"}))
        return report

    # --- Scheduled Strategy Performance Reviews ---

    @app.get("/api/autonomy/strategy-reviews")
    async def list_strategy_reviews(
        strategy_id: Optional[str] = Query(default=None),
        limit: int = Query(default=120, ge=1, le=500),
    ) -> dict[str, Any]:
        snapshots = engine.db.list_strategy_review_snapshots(strategy_id=strategy_id, limit=limit)
        if not snapshots:
            res = await engine.run_strategy_review(window_days=30, auto_apply=False, notify=False)
            snapshots = res["leaderboard"]
            if strategy_id:
                snapshots = [s for s in snapshots if s["strategy_id"] == strategy_id]
        latest_rev_id = snapshots[0]["review_id"] if snapshots else None
        latest_leaderboard = [s for s in snapshots if s["review_id"] == latest_rev_id] if latest_rev_id else []
        next_rev = engine._next_strategy_review_dt()
        return {
            "schedule": {
                "enabled": engine.settings.review_schedule_enabled,
                "interval_hours": engine.settings.review_interval_hours,
                "auto_apply": engine.settings.review_auto_apply,
                "last_review_at": engine._last_strategy_review_at,
                "next_review_at": next_rev.isoformat() if next_rev else None,
            },
            "latest_review_id": latest_rev_id,
            "leaderboard": latest_leaderboard,
            "snapshots": snapshots,
        }

    @app.post("/api/autonomy/strategy-reviews/run")
    async def run_strategy_reviews_now(
        payload: Optional[StrategyReviewRunPayload] = Body(default=None),
    ) -> dict[str, Any]:
        win_days = payload.window_days if payload else 30
        auto_app = payload.auto_apply if payload else None
        return await engine.run_strategy_review(window_days=win_days, auto_apply=auto_app, notify=True)

    @app.put("/api/autonomy/review-schedule")
    async def update_review_schedule(payload: ReviewSchedulePayload) -> dict[str, Any]:
        updates: list[dict[str, Any]] = []
        if payload.enabled is not None:
            updates.append(
                {
                    "key": "MERIDIAN_REVIEW_SCHEDULE_ENABLED",
                    "value": "1" if payload.enabled else "0",
                    "is_secret": False,
                    "category": "core",
                }
            )
        if payload.interval_hours is not None:
            updates.append(
                {
                    "key": "MERIDIAN_REVIEW_INTERVAL_HOURS",
                    "value": str(round(float(payload.interval_hours), 2)),
                    "is_secret": False,
                    "category": "core",
                }
            )
        if payload.auto_apply is not None:
            updates.append(
                {
                    "key": "MERIDIAN_REVIEW_AUTO_APPLY",
                    "value": "1" if payload.auto_apply else "0",
                    "is_secret": False,
                    "category": "core",
                }
            )
        if updates:
            engine.vault.set_many(updates)
            await engine.reload_from_vault(changed_keys={u["key"] for u in updates})
        next_rev = engine._next_strategy_review_dt()
        return {
            "enabled": engine.settings.review_schedule_enabled,
            "interval_hours": engine.settings.review_interval_hours,
            "auto_apply": engine.settings.review_auto_apply,
            "last_review_at": engine._last_strategy_review_at,
            "next_review_at": next_rev.isoformat() if next_rev else None,
        }

    # --- Multi-Channel Notifications & Alerts ---

    @app.get("/api/notifications/status")
    async def get_notifications_status() -> dict[str, Any]:
        engine.notifications.reload_from_vault()
        return engine.notifications.status_summary()

    @app.get("/api/notifications/history")
    async def get_notifications_history(limit: int = Query(default=100, ge=1, le=500)) -> list[dict[str, Any]]:
        return engine.notifications.history(limit=limit)

    @app.post("/api/notifications/test")
    async def send_test_notification() -> dict[str, Any]:
        return await engine.notifications.send_test_ping()

    @app.put("/api/notifications/rules")
    async def update_notification_rules(payload: NotificationRulePayload) -> dict[str, Any]:
        updates: list[dict[str, Any]] = []
        mapping: list[tuple[str, Any]] = [
            ("MERIDIAN_NOTIFICATIONS_ENABLED", payload.enabled),
            ("MERIDIAN_NOTIFY_BIG_WIN_USD", payload.notify_big_win_usd),
            ("MERIDIAN_NOTIFY_BIG_LOSS_USD", payload.notify_big_loss_usd),
            ("MERIDIAN_NOTIFY_DRAWDOWN_WARN_PCT", payload.notify_drawdown_warn_pct),
            ("MERIDIAN_NOTIFY_KILL_SWITCH", payload.notify_kill_switch),
            ("MERIDIAN_NOTIFY_RECONCILIATION", payload.notify_reconciliation),
            ("MERIDIAN_NOTIFY_STRATEGY_CHANGES", payload.notify_strategy_changes),
            ("MERIDIAN_NOTIFY_SCHEDULED_REVIEWS", payload.notify_scheduled_reviews),
        ]
        for k, val in mapping:
            if val is None:
                continue
            v_str = ("1" if val else "0") if isinstance(val, bool) else str(val)
            updates.append({"key": k, "value": v_str, "is_secret": False, "category": "notifications"})
        if payload.cooldown_sec is not None:
            engine.notifications.config.cooldown_sec = float(payload.cooldown_sec)
        if updates:
            engine.vault.set_many(updates)
            await engine.reload_from_vault(changed_keys={u["key"] for u in updates})
        return engine.notifications.status_summary()

    # --- Encrypted Settings & Credential Vault ---

    def _settings_response() -> dict[str, Any]:
        vars_list = engine.vault.list_masked()
        return {
            "variables": vars_list,
            "categories": ["core", "risk", "brokers", "ai", "notifications", "custom"],
            "vault_encrypted": True,
            "key_file": str(engine.vault.key_file),
            "custom_count": sum(1 for v in vars_list if v.get("is_custom")),
        }

    @app.get("/api/settings")
    async def get_settings() -> dict[str, Any]:
        return _settings_response()

    @app.put("/api/settings")
    async def update_settings(payload: SettingsUpdatePayload) -> dict[str, Any]:
        try:
            updates_raw = [u.model_dump() for u in payload.updates]
            changed = engine.vault.set_many(updates_raw)
            changed_keys = {u.key.strip() for u in payload.updates if not u.value.startswith("••••")}
            await engine.reload_from_vault(changed_keys=changed_keys)
            return {
                "updated_count": changed,
                **_settings_response(),
                "adapters": engine.adapters.list_adapters(),
                "harnesses": engine.ai.list_harnesses(),
            }
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.delete("/api/settings/{key}")
    async def delete_setting(key: str) -> dict[str, Any]:
        deleted = engine.vault.delete_var(key)
        if not deleted:
            raise HTTPException(status_code=404, detail=f"Setting override '{key}' not found in vault")
        await engine.reload_from_vault(changed_keys={key})
        return {
            "deleted": key,
            **_settings_response(),
            "adapters": engine.adapters.list_adapters(),
            "harnesses": engine.ai.list_harnesses(),
        }

    @app.post("/api/settings/generate-webhook-secret")
    async def generate_webhook_secret() -> dict[str, Any]:
        token = py_secrets.token_urlsafe(32)
        engine.vault.set_var("MERIDIAN_WEBHOOK_SECRET", token, is_secret=True, category="core")
        await engine.reload_from_vault(changed_keys={"MERIDIAN_WEBHOOK_SECRET"})
        return {
            "key": "MERIDIAN_WEBHOOK_SECRET",
            "generated_secret": token,
            **_settings_response(),
        }

    # --- WebSocket Stream ---

    @app.websocket("/ws")
    async def websocket_endpoint(ws: WebSocket) -> None:
        auth = _current_auth()
        if auth is not None and bool(getattr(auth, "enabled", False)) and not auth.authenticate_websocket(ws):
            await ws.accept()
            await ws.close(code=4401, reason="Authentication required")
            return
        await engine.ws_hub.connect(ws)
        try:
            initial = await engine.snapshot_payload(extra={"event": "connected"})
            await ws.send_json(initial)
            while True:
                msg = await ws.receive_text()
                if msg.strip().lower() == "ping":
                    await ws.send_json({"type": "pong"})
                elif msg.strip().lower() == "snapshot":
                    snap = await engine.snapshot_payload(extra={"event": "requested"})
                    await ws.send_json(snap)
        except WebSocketDisconnect:
            await engine.ws_hub.disconnect(ws)
        except Exception:
            await engine.ws_hub.disconnect(ws)

    # --- Conditional SPA Static Serving ---

    dist_dir = None if cfg.headless else _resolve_frontend_dist()
    if dist_dir is not None:
        assets_dir = dist_dir / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="frontend-assets")

        @app.get("/", include_in_schema=False)
        async def serve_spa_root() -> FileResponse:
            return FileResponse(str(dist_dir / "index.html"))

        @app.get("/{full_path:path}", include_in_schema=False)
        async def serve_spa_fallback(full_path: str) -> Any:
            if full_path.startswith(("api/", "ws", "docs", "openapi.json", "redoc")):
                raise HTTPException(status_code=404, detail="Not found")
            candidate = (dist_dir / full_path).resolve()
            if candidate.is_file() and str(candidate).startswith(str(dist_dir.resolve())):
                return FileResponse(str(candidate))
            return FileResponse(str(dist_dir / "index.html"))
    else:
        @app.get("/", include_in_schema=False)
        async def headless_root() -> JSONResponse:
            return JSONResponse(
                {
                    "service": "meridian",
                    "mode": "headless" if cfg.headless else "api-only",
                    "health": "/api/health",
                    "docs": "/docs",
                }
            )

    return app


app = create_app()
