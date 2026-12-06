"""Autonomous multi-asset trading engine orchestrator and WebSocket broadcaster."""

from __future__ import annotations

import asyncio
import logging
import math
import os
import time
import uuid
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional

import numpy as np
from fastapi import WebSocket

from meridian.adapters.base import BrokerAdapter
from meridian.adapters.registry import AdapterRegistry
from meridian.adapters.tradingview import TradingViewWebhookHandler
from meridian.ai.router import AIHarnessRouter
from meridian.auth import AuthManager
from meridian.autonomy.intelligence import (
    AICatalystVetoAdvisor,
    analyze_mtf_context,
    check_correlation_guard,
    compute_correlation_matrix,
    compute_macro_regime,
    evaluate_mtf_macro_alignment,
    evaluate_pyramid_opportunity,
    higher_timeframe_for,
    rank_relative_strength,
)
from meridian.autonomy.journal import (
    AutonomyAdvisor,
    AutonomyConfig,
    compute_attribution,
    detect_market_regime,
    regime_weight,
)
from meridian.autonomy.shadow import ShadowTracker
from meridian.backtest.engine import BacktestEngine
from meridian.config import Settings
from meridian.data_service import fetch_live_quotes_batch, sync_live_universe
from meridian.db import Database
from meridian.execution import SmartOrderExecutor, evaluate_cost_vs_edge
from meridian.lab.walk_forward import WalkForwardLab
from meridian.market_data import MarketDataHub, SUPPORTED_TIMEFRAMES
from meridian.models import (
    AIRequest,
    AccountSnapshot,
    AssetClass,
    Bar,
    EngineStatus,
    Order,
    OrderRequest,
    OrderSide,
    OrderStatus,
    OrderType,
    Position,
    SignalAction,
    StrategySignal,
)
from meridian.notifications import NotificationManager
from meridian.options_service import fetch_live_option_chain, select_option_trade
from meridian.quant.indicators import adx_proxy as calc_adx, atr as calc_atr, ema as calc_ema, supertrend as calc_supertrend
from meridian.reconciliation import PositionReconciler, build_closed_trade_record
from meridian.risk.asset_rules import (
    cme_session_status,
    get_futures_spec,
    parse_occ_symbol,
    round_price_for_asset,
    round_qty_for_asset,
    validate_min_order_qty,
)
from meridian.risk.compliance import ComplianceGuard
from meridian.risk.manager import RiskManager
from meridian.secrets import SettingsVault
from meridian.sentiment.engine import SentimentEngine
from meridian.strategies.implementations import StrategyRegistry
from meridian.streaming import MarketStreamManager

logger = logging.getLogger("meridian.engine")

ACCOUNT_PROFILES: dict[str, dict[str, Any]] = {
    "small_1k": {
        "label": "$1K Small Account",
        "initial_capital": 1_000.0,
        "vars": {
            "MERIDIAN_INITIAL_CAPITAL": "1000.0",
            "MERIDIAN_ACCOUNT_TYPE": "margin",
            "MERIDIAN_RISK_PER_TRADE_PCT": "0.015",
            "MERIDIAN_ATR_SL_MULT": "2.2",
            "MERIDIAN_ATR_TP_MULT": "4.0",
            "MERIDIAN_PARTIAL_TP_R": "1.15",
            "MERIDIAN_BREAKEVEN_TRIGGER_R": "1.0",
            "MERIDIAN_TRAILING_ATR_MULT": "1.65",
            "MERIDIAN_DYNAMIC_STOPS": "1",
            "MERIDIAN_ALLOW_FRACTIONAL_EQUITIES": "1",
            "MERIDIAN_MAX_DAILY_DRAWDOWN_PCT": "0.04",
            "MERIDIAN_MAX_GROSS_LEVERAGE": "1.5",
            "MERIDIAN_MAX_OPEN_POSITIONS": "4",
            "MERIDIAN_MAX_SYMBOL_EXPOSURE_PCT": "0.30",
            "MERIDIAN_MAX_PORTFOLIO_HEAT_PCT": "0.045",
            "MERIDIAN_MAX_CORRELATED_POSITIONS": "2",
            "MERIDIAN_MIN_ORDER_NOTIONAL": "15.0",
        },
    },
    "growth_5k": {
        "label": "$5K Growth",
        "initial_capital": 5_000.0,
        "vars": {
            "MERIDIAN_INITIAL_CAPITAL": "5000.0",
            "MERIDIAN_ACCOUNT_TYPE": "margin",
            "MERIDIAN_RISK_PER_TRADE_PCT": "0.0125",
            "MERIDIAN_ATR_SL_MULT": "2.2",
            "MERIDIAN_ATR_TP_MULT": "4.0",
            "MERIDIAN_PARTIAL_TP_R": "1.15",
            "MERIDIAN_BREAKEVEN_TRIGGER_R": "1.0",
            "MERIDIAN_TRAILING_ATR_MULT": "1.65",
            "MERIDIAN_DYNAMIC_STOPS": "1",
            "MERIDIAN_ALLOW_FRACTIONAL_EQUITIES": "1",
            "MERIDIAN_MAX_DAILY_DRAWDOWN_PCT": "0.045",
            "MERIDIAN_MAX_GROSS_LEVERAGE": "1.75",
            "MERIDIAN_MAX_OPEN_POSITIONS": "6",
            "MERIDIAN_MAX_SYMBOL_EXPOSURE_PCT": "0.25",
            "MERIDIAN_MAX_PORTFOLIO_HEAT_PCT": "0.05",
            "MERIDIAN_MAX_CORRELATED_POSITIONS": "2",
            "MERIDIAN_MIN_ORDER_NOTIONAL": "25.0",
        },
    },
    "active_25k": {
        "label": "$25K Active",
        "initial_capital": 25_000.0,
        "vars": {
            "MERIDIAN_INITIAL_CAPITAL": "25000.0",
            "MERIDIAN_ACCOUNT_TYPE": "margin",
            "MERIDIAN_RISK_PER_TRADE_PCT": "0.01",
            "MERIDIAN_ATR_SL_MULT": "2.2",
            "MERIDIAN_ATR_TP_MULT": "4.0",
            "MERIDIAN_PARTIAL_TP_R": "1.15",
            "MERIDIAN_BREAKEVEN_TRIGGER_R": "1.0",
            "MERIDIAN_TRAILING_ATR_MULT": "1.65",
            "MERIDIAN_DYNAMIC_STOPS": "1",
            "MERIDIAN_ALLOW_FRACTIONAL_EQUITIES": "1",
            "MERIDIAN_MAX_DAILY_DRAWDOWN_PCT": "0.05",
            "MERIDIAN_MAX_GROSS_LEVERAGE": "2.0",
            "MERIDIAN_MAX_OPEN_POSITIONS": "8",
            "MERIDIAN_MAX_SYMBOL_EXPOSURE_PCT": "0.25",
            "MERIDIAN_MAX_PORTFOLIO_HEAT_PCT": "0.05",
            "MERIDIAN_MAX_CORRELATED_POSITIONS": "3",
            "MERIDIAN_MIN_ORDER_NOTIONAL": "50.0",
        },
    },
    "pro_100k": {
        "label": "$100K Pro",
        "initial_capital": 100_000.0,
        "vars": {
            "MERIDIAN_INITIAL_CAPITAL": "100000.0",
            "MERIDIAN_ACCOUNT_TYPE": "margin",
            "MERIDIAN_RISK_PER_TRADE_PCT": "0.01",
            "MERIDIAN_ATR_SL_MULT": "2.2",
            "MERIDIAN_ATR_TP_MULT": "4.0",
            "MERIDIAN_PARTIAL_TP_R": "1.15",
            "MERIDIAN_BREAKEVEN_TRIGGER_R": "1.0",
            "MERIDIAN_TRAILING_ATR_MULT": "1.65",
            "MERIDIAN_DYNAMIC_STOPS": "1",
            "MERIDIAN_ALLOW_FRACTIONAL_EQUITIES": "1",
            "MERIDIAN_MAX_DAILY_DRAWDOWN_PCT": "0.05",
            "MERIDIAN_MAX_GROSS_LEVERAGE": "2.0",
            "MERIDIAN_MAX_OPEN_POSITIONS": "12",
            "MERIDIAN_MAX_SYMBOL_EXPOSURE_PCT": "0.25",
            "MERIDIAN_MAX_PORTFOLIO_HEAT_PCT": "0.06",
            "MERIDIAN_MAX_CORRELATED_POSITIONS": "4",
            "MERIDIAN_MIN_ORDER_NOTIONAL": "100.0",
        },
    },
}

_VAULT_SETTINGS_MAP: dict[str, tuple[str, Callable[[str], Any]]] = {
    "MERIDIAN_AUTONOMOUS": ("autonomous", lambda v: v.strip().lower() in {"1", "true", "yes", "on"}),
    "MERIDIAN_TICK_INTERVAL": ("tick_interval", lambda v: float(v.strip())),
    "MERIDIAN_BAR_TIMEFRAME": ("bar_timeframe", lambda v: v.strip().lower()),
    "MERIDIAN_SIM_TIME_SCALE": ("sim_time_scale", lambda v: float(v.strip())),
    "MERIDIAN_DEFAULT_BROKER": ("default_broker", lambda v: v.strip().lower()),
    "MERIDIAN_INITIAL_CAPITAL": ("initial_capital", lambda v: float(v.strip())),
    "MERIDIAN_MARKET_DATA_MODE": ("market_data_mode", lambda v: v.strip().lower()),
    "MERIDIAN_LIVE_POLL_INTERVAL": ("live_poll_interval", lambda v: float(v.strip())),
    "MERIDIAN_WEBHOOK_SECRET": ("webhook_secret", lambda v: v.strip()),
    "MERIDIAN_AUTH_PASSWORD": ("auth_password", str),
    "MERIDIAN_AUTH_TOKEN": ("auth_token", str),
    "MERIDIAN_RISK_PER_TRADE_PCT": ("risk_per_trade_pct", lambda v: float(v.strip())),
    "MERIDIAN_KELLY_FRACTION": ("kelly_fraction", lambda v: float(v.strip())),
    "MERIDIAN_MAX_KELLY_CAP": ("max_kelly_cap", lambda v: float(v.strip())),
    "MERIDIAN_ATR_SL_MULT": ("atr_sl_mult", lambda v: float(v.strip())),
    "MERIDIAN_ATR_TP_MULT": ("atr_tp_mult", lambda v: float(v.strip())),
    "MERIDIAN_PARTIAL_TP_R": ("partial_tp_r", lambda v: float(v.strip())),
    "MERIDIAN_PARTIAL_TP_FRACTION": ("partial_tp_fraction", lambda v: float(v.strip())),
    "MERIDIAN_BREAKEVEN_TRIGGER_R": ("breakeven_trigger_r", lambda v: float(v.strip())),
    "MERIDIAN_TRAILING_ATR_MULT": ("trailing_atr_mult", lambda v: float(v.strip())),
    "MERIDIAN_STALE_TRADE_BARS": ("stale_trade_bars", lambda v: int(float(v.strip()))),
    "MERIDIAN_DYNAMIC_STOPS": ("dynamic_stops_enabled", lambda v: v.strip().lower() in {"1", "true", "yes", "on"}),
    "MERIDIAN_ALLOW_FRACTIONAL_EQUITIES": ("allow_fractional_equities", lambda v: v.strip().lower() in {"1", "true", "yes", "on"}),
    "MERIDIAN_MAX_DAILY_DRAWDOWN_PCT": ("max_daily_drawdown_pct", lambda v: float(v.strip())),
    "MERIDIAN_MAX_GROSS_LEVERAGE": ("max_gross_leverage", lambda v: float(v.strip())),
    "MERIDIAN_MAX_OPEN_POSITIONS": ("max_open_positions", lambda v: int(float(v.strip()))),
    "MERIDIAN_MAX_SYMBOL_EXPOSURE_PCT": ("max_symbol_exposure_pct", lambda v: float(v.strip())),
    "MERIDIAN_MAX_PORTFOLIO_HEAT_PCT": ("max_portfolio_heat_pct", lambda v: float(v.strip())),
    "MERIDIAN_MAX_CORRELATED_POSITIONS": ("max_correlated_positions", lambda v: int(float(v.strip()))),
    "MERIDIAN_MIN_ORDER_NOTIONAL": ("min_order_notional", lambda v: float(v.strip())),
    "MERIDIAN_SENTIMENT_VETO_THRESHOLD": ("sentiment_veto_threshold", lambda v: float(v.strip())),
    "MERIDIAN_RECONCILE_ON_STARTUP": ("reconcile_on_startup", lambda v: v.strip().lower() in {"1", "true", "yes", "on"}),
    "MERIDIAN_REVIEW_SCHEDULE_ENABLED": ("review_schedule_enabled", lambda v: v.strip().lower() in {"1", "true", "yes", "on"}),
    "MERIDIAN_REVIEW_INTERVAL_HOURS": ("review_interval_hours", lambda v: float(v.strip())),
    "MERIDIAN_REVIEW_AUTO_APPLY": ("review_auto_apply", lambda v: v.strip().lower() in {"1", "true", "yes", "on"}),
    "MERIDIAN_NOTIFICATIONS_ENABLED": ("notifications_enabled", lambda v: v.strip().lower() in {"1", "true", "yes", "on"}),
    "MERIDIAN_NOTIFY_BIG_WIN_USD": ("notify_big_win_usd", lambda v: float(v.strip())),
    "MERIDIAN_NOTIFY_BIG_LOSS_USD": ("notify_big_loss_usd", lambda v: float(v.strip())),
    "MERIDIAN_NOTIFY_DRAWDOWN_WARN_PCT": ("notify_drawdown_warn_pct", lambda v: float(v.strip())),
    "MERIDIAN_ACCOUNT_TYPE": ("account_type", lambda v: v.strip().lower()),
    "MERIDIAN_GFV_GUARD": ("gfv_guard_enabled", lambda v: v.strip().lower() in {"1", "true", "yes", "on"}),
    "MERIDIAN_CRYPTO_ALLOW_SHORT": ("crypto_allow_short", lambda v: v.strip().lower() in {"1", "true", "yes", "on"}),
    "MERIDIAN_CRYPTO_MAKER_LIMIT": ("crypto_prefer_maker_limit", lambda v: v.strip().lower() in {"1", "true", "yes", "on"}),
    "MERIDIAN_FUTURES_INTRADAY_ONLY": ("futures_intraday_only_under_overnight", lambda v: v.strip().lower() in {"1", "true", "yes", "on"}),
    "MERIDIAN_FUTURES_MAX_MARGIN_PCT": ("futures_max_margin_pct", lambda v: float(v.strip())),
    "MERIDIAN_FUTURES_FLATTEN_MINS": ("futures_flatten_mins_before_close", lambda v: int(float(v.strip()))),
    "MERIDIAN_OPTIONS_AUTO_CONTRACTS": ("options_auto_trade_contracts", lambda v: v.strip().lower() in {"1", "true", "yes", "on"}),
    "MERIDIAN_OPTIONS_MIN_DTE": ("options_min_dte", lambda v: int(float(v.strip()))),
    "MERIDIAN_OPTIONS_MAX_DTE": ("options_max_dte", lambda v: int(float(v.strip()))),
    "MERIDIAN_OPTIONS_EXIT_DTE": ("options_exit_dte", lambda v: int(float(v.strip()))),
    "MERIDIAN_OPTIONS_MAX_SPREAD_PCT": ("options_max_spread_pct", lambda v: float(v.strip())),
    "MERIDIAN_OPTIONS_MIN_OI": ("options_min_oi", lambda v: int(float(v.strip()))),
    "MERIDIAN_OPTIONS_VERTICAL_SPREADS": ("options_prefer_vertical_spreads", lambda v: v.strip().lower() in {"1", "true", "yes", "on"}),
    "MERIDIAN_AI_HARNESS": ("default_ai_harness", lambda v: v.strip().lower()),
    "MERIDIAN_MTF_ALIGNMENT": ("mtf_alignment_enabled", lambda v: v.strip().lower() in {"1", "true", "yes", "on"}),
    "MERIDIAN_MTF_STRICT": ("mtf_strict_filter", lambda v: v.strip().lower() in {"1", "true", "yes", "on"}),
    "MERIDIAN_CORRELATION_GUARD": ("correlation_guard_enabled", lambda v: v.strip().lower() in {"1", "true", "yes", "on"}),
    "MERIDIAN_MAX_PAIRWISE_CORR": ("max_pairwise_correlation", lambda v: float(v.strip())),
    "MERIDIAN_PYRAMIDING_ENABLED": ("pyramiding_enabled", lambda v: v.strip().lower() in {"1", "true", "yes", "on"}),
    "MERIDIAN_MAX_PYRAMID_ADDS": ("max_pyramid_adds", lambda v: int(float(v.strip()))),
    "MERIDIAN_SHADOW_TRACKING": ("shadow_tracking_enabled", lambda v: v.strip().lower() in {"1", "true", "yes", "on"}),
    "MERIDIAN_WS_STREAMING": ("ws_streaming_enabled", lambda v: v.strip().lower() in {"1", "true", "yes", "on"}),
    "MERIDIAN_MAX_QUOTE_AGE_SEC": ("max_quote_age_sec", lambda v: float(v.strip())),
    "MERIDIAN_EQUITY_SESSION_GUARD": ("equity_session_guard_enabled", lambda v: v.strip().lower() in {"1", "true", "yes", "on"}),
    "MERIDIAN_COST_EDGE_MAX_PCT": ("cost_edge_max_pct", lambda v: float(v.strip())),
    "MERIDIAN_SMART_LIMIT_EXEC": ("smart_limit_execution", lambda v: v.strip().lower() in {"1", "true", "yes", "on"}),
    "MERIDIAN_LIVE_NEWS_ENABLED": ("live_news_enabled", lambda v: v.strip().lower() in {"1", "true", "yes", "on"}),
    "MERIDIAN_AI_CATALYST_VETO": ("ai_catalyst_veto_enabled", lambda v: v.strip().lower() in {"1", "true", "yes", "on"}),
}


class WebSocketHub:
    """Tracks connected WebSocket clients and broadcasts engine telemetry frames."""

    def __init__(self) -> None:
        self._clients: set[WebSocket] = set()
        self._lock = asyncio.Lock()

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        async with self._lock:
            self._clients.add(ws)

    async def disconnect(self, ws: WebSocket) -> None:
        async with self._lock:
            self._clients.discard(ws)

    async def broadcast(self, payload: dict[str, Any]) -> None:
        async with self._lock:
            clients = list(self._clients)
        if not clients:
            return
        stale: list[WebSocket] = []
        for ws in clients:
            try:
                await ws.send_json(payload)
            except Exception:
                stale.append(ws)
        if stale:
            async with self._lock:
                for ws in stale:
                    self._clients.discard(ws)


class MeridianEngine:
    """Core autonomous trading orchestrator connecting data, strategies, risk, adapters, sentiment, and AI."""

    def __init__(self, settings: Optional[Settings] = None) -> None:
        self._base_settings = settings or Settings.from_env()
        self.settings = replace(self._base_settings)
        self.db = Database(self.settings.resolved_db_path)
        self.vault = SettingsVault(self.db, self.settings.resolved_data_dir)
        self._apply_vault_to_settings()
        self.auth = AuthManager(self.settings)
        self.auth.configure(
            password=self.settings.auth_password,
            token=self.settings.auth_token,
        )
        raw_baselines = self.db.get_state("drawdown_baselines") or {}
        self._drawdown_baselines: dict[str, float] = {str(k): float(v) for k, v in raw_baselines.items()}
        self.build_sha = (os.getenv("MERIDIAN_GIT_SHA") or "dev").strip()[:7] or "dev"
        self.build_time = (os.getenv("MERIDIAN_BUILD_TIME") or "").strip() or None
        self.market_data = MarketDataHub(
            db=self.db,
            mode=self.settings.market_data_mode,
            bar_timeframe=self.settings.bar_timeframe,
            sim_time_scale=self.settings.sim_time_scale,
        )
        self.risk = RiskManager(self.settings)
        self.compliance = ComplianceGuard(self.settings, self.db)
        self.strategies = StrategyRegistry(db=self.db)
        self.lab = WalkForwardLab(
            self.strategies,
            db=self.db,
            settings=self.settings,
            market_data=self.market_data,
        )
        self.walk_forward = self.lab
        self.sentiment = SentimentEngine(db=self.db)
        self.sentiment.register_symbols(self.market_data.symbols())
        self.adapters = AdapterRegistry(
            settings=self.settings,
            market_data=self.market_data,
            db=self.db,
            getenv=self.vault.get_str,
        )
        self.webhooks = TradingViewWebhookHandler(
            settings=self.settings,
            adapters=self.adapters,
            market_data=self.market_data,
            risk_manager=self.risk,
            sentiment=self.sentiment,
            db=self.db,
        )
        self.ai = AIHarnessRouter(
            settings=self.settings,
            db=self.db,
            getenv=self.vault.get_str,
            env_provider=self.vault.resolved_env_map,
        )
        self.ws_hub = WebSocketHub()
        self.backtester = BacktestEngine(self.strategies, self.market_data, self.db, self.ws_hub)
        self.advisor = AutonomyAdvisor(self.db, self.strategies, self.settings, self.ai)
        self.streams = MarketStreamManager(self.market_data, self.adapters, self.settings)
        self.shadow = ShadowTracker(self.db, self.risk, self.settings)
        self.executor = SmartOrderExecutor(self.settings, self.db)
        self.ai_veto = AICatalystVetoAdvisor(self.ai)
        self.notifications = NotificationManager(self.settings, self.vault, self.db)

        self.session_id = f"sess-{uuid.uuid4().hex[:8]}"
        saved_mode = self.db.get_state("trading_mode")
        self.trading_mode: str = (
            saved_mode
            if saved_mode in {"paper", "live"}
            else ("paper" if self.adapters.active_broker == "paper" else "live")
        )
        self.reconciler = PositionReconciler(
            adapters=self.adapters,
            db=self.db,
            market_data=self.market_data,
            risk=self.risk,
            settings=self.settings,
            notifications=self.notifications,
            record_trade_event=self._record_trade_event_safe,
            on_trade_closed=self._on_trade_closed,
            session_id=self.session_id,
            trading_mode_getter=lambda: getattr(self.trading_mode, "value", self.trading_mode),
        )
        saved_profile = self.db.get_state("account_profile")
        if isinstance(saved_profile, str) and saved_profile in ACCOUNT_PROFILES:
            self.account_profile = saved_profile
        else:
            eq_seed = float(self.settings.initial_capital)
            self.account_profile = "small_1k" if eq_seed <= 2500 else ("growth_5k" if eq_seed <= 12_000 else ("active_25k" if eq_seed <= 50_000 else "pro_100k"))
        saved_auto = self.db.get_state("autonomy_config")
        self.autonomy_cfg = AutonomyConfig(**saved_auto) if isinstance(saved_auto, dict) else AutonomyConfig()

        self._position_entry_tick: dict[str, int] = {}
        self._symbol_cooldown_until: dict[str, int] = {}
        self._symbol_regimes: dict[str, dict[str, Any]] = {}
        self._pos_last_bar_ts: dict[str, str] = {}
        self._last_entry_bar_ts: dict[str, str] = {}
        self._last_live_poll_ts: float = 0.0
        self._last_news_sync_ts: float = 0.0
        self._last_macro_regime: dict[str, Any] = {}
        self._last_mtf_map: dict[str, Any] = {}
        self._last_rs_map: dict[str, Any] = {}
        self._last_corr_matrix: dict[str, Any] = {}
        self._live_sync_lock = asyncio.Lock()
        self._live_sync_task: Optional[asyncio.Task[Any]] = None
        self._news_sync_task: Optional[asyncio.Task[Any]] = None
        self._drawdown_warned_session = False
        self._last_strategy_review_at: Optional[str] = self.db.get_state("last_strategy_review_at")
        self.adapters.paper.on_trade_closed = self._on_trade_closed

        self._loop_task: Optional[asyncio.Task[None]] = None
        self._running = False
        self.autonomous_enabled = self.settings.autonomous
        self.kill_switch_active = False
        self.kill_switch_reason: Optional[str] = None
        self.tick_count = 0
        self.started_at = datetime.now(timezone.utc).isoformat()
        self.last_tick_at: Optional[str] = None
        self._step_lock = asyncio.Lock()

        # Seed initial equity curve point if empty
        if not self.db.list_equity_curve(limit=1):
            self.db.append_equity_point(
                timestamp=self.started_at,
                broker=self.adapters.active_broker,
                equity=self.settings.initial_capital,
                cash=self.settings.initial_capital,
                unrealized_pnl=0.0,
                realized_pnl=0.0,
                drawdown_pct=0.0,
            )

    def _schedule_notify(self, coro: Any) -> None:
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(coro)
        except RuntimeError:
            try:
                coro.close()
            except Exception:
                pass

    def _next_strategy_review_dt(self) -> Optional[datetime]:
        if not self.settings.review_schedule_enabled:
            return None
        interval_h = max(0.25, float(self.settings.review_interval_hours))
        if self._last_strategy_review_at:
            try:
                base = datetime.fromisoformat(str(self._last_strategy_review_at).replace("Z", "+00:00"))
                return base + timedelta(hours=interval_h)
            except ValueError:
                pass
        try:
            base = datetime.fromisoformat(self.started_at.replace("Z", "+00:00"))
        except ValueError:
            base = datetime.now(timezone.utc)
        return base + timedelta(hours=interval_h)

    def _current_portfolio_heat_pct(self) -> float:
        try:
            if self.adapters.active_broker == "paper":
                pos_list = list(self.adapters.paper._positions.values())
                eq = max(1.0, float(self.adapters.paper._cash))
            else:
                pos_list = self.db.list_positions(broker=self.adapters.active_broker)
                eq = max(1.0, float(self.settings.initial_capital))
            heat = self.risk.compute_portfolio_heat(pos_list)
            return round((heat / eq) * 100.0, 2)
        except Exception:
            return 0.0

    def status(self) -> EngineStatus:
        next_rev = self._next_strategy_review_dt()
        return EngineStatus(
            running=self._running,
            autonomous_enabled=self.autonomous_enabled,
            headless=self.settings.headless,
            kill_switch_active=self.kill_switch_active,
            kill_switch_reason=self.kill_switch_reason,
            active_broker=self.adapters.active_broker,
            tick_count=self.tick_count,
            tick_interval=self.settings.tick_interval,
            bar_timeframe=self.market_data.bar_timeframe,
            sim_time_scale=self.market_data.sim_time_scale,
            bar_seconds_remaining=self.market_data.bar_seconds_remaining(),
            started_at=self.started_at,
            last_tick_at=self.last_tick_at,
            enabled_strategies=self.strategies.enabled_ids(),
            universe_size=len(self.market_data.symbols()),
            trading_mode=self.trading_mode,
            market_data_mode=self.settings.market_data_mode,
            live_data_synced_at=self.market_data.last_live_sync_at,
            live_quotes_count=self.market_data.live_quotes_count(),
            account_profile=self.account_profile,
            portfolio_heat_pct=self._current_portfolio_heat_pct(),
            reconciled_positions_count=self.reconciler.adopted_count,
            last_reconciled_at=self.reconciler.last_reconciled_at,
            next_scheduled_review_at=next_rev.isoformat() if next_rev else None,
            notification_channels_count=len(self.notifications.configured_channels()),
            build_sha=self.build_sha,
            build_time=self.build_time,
        )

    async def start_background(self) -> None:
        if self._running:
            return
        self._running = True
        if self.settings.reconcile_on_startup:
            try:
                await self.reconciler.reconcile_all()
            except Exception as exc:
                logger.warning("Startup reconciliation failed (continuing): %s", exc)
            if self._should_sync_external_closes():
                try:
                    await self.reconciler.sync_external_closes()
                except Exception as exc:
                    logger.warning("Startup external close sync failed (continuing): %s", exc)
        if self.settings.market_data_mode == "live" and (self._live_sync_task is None or self._live_sync_task.done()):
            self._live_sync_task = asyncio.create_task(
                self.sync_live_market_data(full_bars=True),
                name="meridian-live-sync",
            )
        try:
            await self.streams.start()
        except Exception as exc:
            logger.warning("Market stream startup warning (continuing): %s", exc)
        self._loop_task = asyncio.create_task(self._run_loop(), name="meridian-engine-loop")

    async def stop_background(self) -> None:
        self._running = False
        try:
            await self.streams.stop()
        except Exception:
            pass
        for t in (self._loop_task, self._live_sync_task, self._news_sync_task):
            if t is not None:
                t.cancel()
                try:
                    await t
                except (asyncio.CancelledError, Exception):
                    pass
        self._loop_task = None
        self._live_sync_task = None
        self._news_sync_task = None

    def close(self) -> None:
        if self._news_sync_task is not None and not self._news_sync_task.done():
            try:
                self._news_sync_task.cancel()
            except Exception:
                pass
        self.db.close()

    async def _run_loop(self) -> None:
        while self._running:
            try:
                await self.step_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception("Error inside engine loop: %s", exc)
            await asyncio.sleep(max(0.2, self.settings.tick_interval))

    def apply_drawdown_baseline(self, account: AccountSnapshot) -> AccountSnapshot:
        """Compute drawdown against the most recent post-reset baseline or new high-water equity."""
        broker = account.broker
        if broker in self._drawdown_baselines:
            base = float(self._drawdown_baselines[broker])
            if account.equity > base:
                base = float(account.equity)
                self._drawdown_baselines[broker] = base
                self.db.set_state("drawdown_baselines", self._drawdown_baselines)
            dd_pct = max(0.0, (base - account.equity) / base) if base > 0 and account.equity > 0 else 0.0
            return account.model_copy(update={"drawdown_pct": round(dd_pct, 6)})
        return account

    def activate_kill_switch(self, reason: str = "Manual emergency kill switch") -> EngineStatus:
        was_active = self.kill_switch_active
        self.kill_switch_active = True
        self.kill_switch_reason = reason
        self.autonomous_enabled = False
        if not was_active:
            self._schedule_notify(
                self.notifications.notify(
                    event_type="kill_switch",
                    severity="critical",
                    title="Kill Switch Activated",
                    message=f"{reason} (broker: {self.adapters.active_broker}, mode: {self.trading_mode})",
                    key="kill_switch",
                    metadata={"reason": reason, "broker": self.adapters.active_broker},
                    bypass_cooldown=True,
                )
            )
        return self.status()

    def reset_kill_switch(self) -> EngineStatus:
        self.kill_switch_active = False
        self.kill_switch_reason = None
        self._drawdown_warned_session = False
        snap = self.adapters.paper.reset_drawdown_baseline()
        self._drawdown_baselines["paper"] = float(max(0.0, snap.equity))
        self.db.set_state("drawdown_baselines", self._drawdown_baselines)
        return self.status()

    async def reset_kill_switch_async(self) -> EngineStatus:
        """Atomically clear kill switch and rebase paper + active broker drawdown baselines."""
        async with self._step_lock:
            self.kill_switch_active = False
            self.kill_switch_reason = None
            self._drawdown_warned_session = False
            paper_snap = self.adapters.paper.reset_drawdown_baseline()
            self._drawdown_baselines["paper"] = float(max(0.0, paper_snap.equity))
            if self.adapters.active_broker != "paper":
                try:
                    acct = await self.adapters.get().get_account()
                    self._drawdown_baselines[acct.broker] = float(max(0.0, acct.equity))
                except Exception:
                    pass
            self.db.set_state("drawdown_baselines", self._drawdown_baselines)
        await self.notifications.notify(
            event_type="kill_switch_reset",
            severity="info",
            title="Kill Switch Reset",
            message=f"Drawdown baseline rebased (${paper_snap.equity:,.2f}); engine ready to resume.",
            key="kill_switch_reset",
            bypass_cooldown=True,
        )
        await self.ws_hub.broadcast(await self.snapshot_payload(extra={"event": "kill_switch_reset"}))
        return self.status()

    async def set_engine_timing(
        self,
        *,
        bar_timeframe: Optional[str] = None,
        tick_interval: Optional[float] = None,
        sim_time_scale: Optional[float] = None,
    ) -> dict[str, Any]:
        updates: list[dict[str, Any]] = []
        if bar_timeframe is not None:
            tf = bar_timeframe.strip().lower()
            if tf not in SUPPORTED_TIMEFRAMES:
                raise ValueError(f"Unsupported bar_timeframe '{bar_timeframe}'")
            updates.append({"key": "MERIDIAN_BAR_TIMEFRAME", "value": tf, "is_secret": False, "category": "core"})
        if tick_interval is not None:
            ti = float(tick_interval)
            if ti < 0.25 or ti > 60.0:
                raise ValueError("tick_interval must be between 0.25 and 60.0 seconds")
            updates.append({"key": "MERIDIAN_TICK_INTERVAL", "value": str(round(ti, 3)), "is_secret": False, "category": "core"})
        if sim_time_scale is not None:
            sc = float(sim_time_scale)
            if sc < 0.01 or sc > 3600.0:
                raise ValueError("sim_time_scale must be between 0.01 and 3600.0")
            updates.append({"key": "MERIDIAN_SIM_TIME_SCALE", "value": str(round(sc, 3)), "is_secret": False, "category": "core"})

        if updates:
            self.vault.set_many(updates)
            await self.reload_from_vault(changed_keys={u["key"] for u in updates})
        return {
            "bar_timeframe": self.market_data.bar_timeframe,
            "tick_interval": self.settings.tick_interval,
            "sim_time_scale": self.market_data.sim_time_scale,
            "bar_seconds_remaining": self.market_data.bar_seconds_remaining(),
            "market_data_mode": self.settings.market_data_mode,
            "status": self.status().model_dump(),
        }

    def _detect_opposing_trend(self, bars: list[Bar], pos_side: str) -> tuple[bool, str]:
        """Detect clear SuperTrend + EMA(9/21) + ADX trend reversal against an open position."""
        if len(bars) < 25:
            return False, ""
        highs = np.array([b.high for b in bars], dtype=float)
        lows = np.array([b.low for b in bars], dtype=float)
        closes = np.array([b.close for b in bars], dtype=float)
        _, st_dir = calc_supertrend(highs, lows, closes, 10, 2.8)
        e9 = calc_ema(closes, 9)
        e21 = calc_ema(closes, 21)
        adx = calc_adx(highs, lows, closes, 14)

        cur_adx = float(adx[-1]) if len(adx) else 0.0
        if cur_adx < float(self.autonomy_cfg.trend_reversal_adx):
            return False, ""

        cur_dir = float(st_dir[-1])
        cur_close = float(closes[-1])
        if pos_side == "long":
            if cur_dir < 0 and float(e9[-1]) < float(e21[-1]) and cur_close < float(e21[-1]):
                return True, f"Bearish reversal confirmed (SuperTrend=-1, EMA9<EMA21, close<EMA21, ADX {cur_adx:.1f})"
        elif pos_side == "short":
            if cur_dir > 0 and float(e9[-1]) > float(e21[-1]) and cur_close > float(e21[-1]):
                return True, f"Bullish reversal confirmed (SuperTrend=+1, EMA9>EMA21, close>EMA21, ADX {cur_adx:.1f})"
        return False, ""

    async def run_strategy_review(
        self,
        *,
        window_days: int = 30,
        auto_apply: Optional[bool] = None,
        notify: bool = True,
    ) -> dict[str, Any]:
        use_auto = self.settings.review_auto_apply if auto_apply is None else bool(auto_apply)
        res = self.advisor.generate_strategy_scorecard_review(window_days=window_days, auto_apply=use_auto)
        if use_auto:
            for act in list(res.get("applied_actions", [])):
                if act.get("action") != "pause_strategy":
                    continue
                sid = str(act.get("strategy_id") or "")
                if not sid:
                    continue
                try:
                    strat = self.strategies.get(sid)
                except KeyError:
                    continue
                candidate_syms: list[str] = []
                for tr in self.db.list_trade_journal(limit=100, strategy_id=sid):
                    s_up = str(tr.get("symbol") or "").upper()
                    if s_up and s_up not in candidate_syms:
                        candidate_syms.append(s_up)
                for sym in self.market_data.symbols():
                    if sym not in candidate_syms:
                        candidate_syms.append(sym)
                best_sym: Optional[str] = None
                best_bars: list[Bar] = []
                for sym in candidate_syms:
                    q = self.market_data.get_quote(sym)
                    if q is None or q.asset_class not in strat.supported_assets:
                        continue
                    sym_bars = self.market_data.get_bars(sym, limit=340)
                    if len(sym_bars) >= 140:
                        best_sym = sym
                        best_bars = sym_bars
                        break
                if best_sym is not None:
                    try:
                        bench = self.market_data.get_pair_benchmark(best_sym)
                        wf_ctx = (
                            {"benchmark_symbol": bench, "benchmark_bars": self.market_data.get_bars(bench, limit=340)}
                            if bench
                            else None
                        )
                        wf_res = self.lab.run_walk_forward(
                            strategy_id=sid,
                            symbol=best_sym,
                            bars=best_bars,
                            n_folds=3,
                            auto_promote=True,
                            initial_capital=max(1000.0, float(self.settings.initial_capital)),
                            context=wf_ctx,
                        )
                        act["walk_forward_run_id"] = wf_res.run_id
                        act["walk_forward_symbol"] = best_sym
                        act["walk_forward_promoted"] = bool(wf_res.passes_gate and wf_res.promoted)
                    except Exception:
                        pass
        self._last_strategy_review_at = str(res["created_at"])
        self.db.set_state("last_strategy_review_at", self._last_strategy_review_at)
        if notify:
            top = next((r for r in res["leaderboard"] if r["trade_count"] > 0), None)
            top_txt = f"Top: {top['strategy_id']} (${top['net_pnl']:+,.2f}, PF {top['profit_factor']:.2f})" if top else "Awaiting closed trades"
            await self.notifications.notify(
                event_type="scheduled_review",
                severity="info",
                title="Strategy Performance Review Completed",
                message=f"Window {window_days}d | {len(res['leaderboard'])} strategies scored | {top_txt}",
                key="strategy_review",
                metadata={"review_id": res["review_id"], "applied_count": len(res.get("applied_actions", []))},
                bypass_cooldown=True,
            )
        return res

    async def run_watchlist_benchmark(
        self,
        *,
        symbols: Optional[list[str]] = None,
        strategy_ids: Optional[list[str]] = None,
        timeframe: str = "1h",
        bars_limit: int = 340,
        n_folds: int = 3,
        auto_prune: bool = False,
        auto_promote: bool = False,
        watchlist_category: Optional[str] = None,
        watchlist_id: Optional[str] = None,
    ) -> dict[str, Any]:
        """Run multi-symbol Walk-Forward OOS benchmark via worker thread and persist/broadcast results."""
        lab = getattr(self, "walk_forward", None) or self.lab
        if getattr(lab, "market_data", None) is None:
            lab.market_data = self.market_data
        report = await asyncio.to_thread(
            lab.run_batch_benchmark,
            symbols=symbols,
            strategy_ids=strategy_ids,
            market_data=self.market_data,
            timeframe=timeframe,
            n_folds=n_folds,
            bars_limit=bars_limit,
            auto_prune=auto_prune,
            auto_promote=auto_promote,
            watchlist_category=watchlist_category,
            watchlist_id=watchlist_id,
        )
        pruned = list(report.get("pruned_strategies") or [])
        if pruned:
            try:
                await self.notifications.notify(
                    event_type="strategy_change",
                    severity="warning",
                    title="Walk-Forward Benchmark Auto-Pruned Strategies",
                    message=(
                        f"Benchmark {report.get('benchmark_id', '')} disabled {len(pruned)} "
                        f"underperforming strategy(ies): {', '.join(pruned)}"
                    ),
                    key=f"wf_prune:{report.get('benchmark_id', 'latest')}",
                    metadata={
                        "benchmark_id": report.get("benchmark_id"),
                        "pruned_strategies": pruned,
                    },
                    bypass_cooldown=True,
                )
            except Exception:
                pass
        try:
            snap = await self.snapshot_payload(
                extra={
                    "event": "walk_forward_benchmark_completed",
                    "benchmark_id": report.get("benchmark_id"),
                    "pruned_strategies": pruned,
                }
            )
            await self.ws_hub.broadcast(snap)
        except Exception:
            pass
        return report

    def get_latest_benchmark(self) -> Optional[dict[str, Any]]:
        """Return the most recently persisted Walk-Forward batch benchmark report."""
        lab = getattr(self, "walk_forward", None) or getattr(self, "lab", None)
        if lab is not None and hasattr(lab, "get_last_benchmark"):
            res = lab.get_last_benchmark()
            if isinstance(res, dict):
                return res
        raw = self.db.get_state("last_wf_benchmark")
        return raw if isinstance(raw, dict) else None

    async def sync_live_market_data(self, full_bars: bool = True) -> dict[str, Any]:
        """Synchronize live real-market bars & quotes into MarketDataHub for paper trading."""
        async with self._live_sync_lock:
            if full_bars:
                res = await sync_live_universe(
                    self.market_data,
                    db=self.db,
                    adapters=self.adapters,
                )
            else:
                quotes = await fetch_live_quotes_batch(
                    self.market_data.symbols(),
                    market_data=self.market_data,
                    adapters=self.adapters,
                )
                updated_srcs: dict[str, str] = {}
                for sym, qdata in quotes.items():
                    q = self.market_data.apply_live_quote(
                        symbol=sym,
                        last=float(qdata["last"]),
                        bid=qdata.get("bid"),
                        ask=qdata.get("ask"),
                        prev_close=qdata.get("prev_close"),
                        volume=qdata.get("volume"),
                        source=str(qdata.get("source", "yahoo")),
                    )
                    if q is not None:
                        updated_srcs[sym] = str(qdata.get("source", "yahoo"))
                res = {
                    "synced": len(updated_srcs),
                    "total": len(self.market_data.symbols()),
                    "live_quotes_count": self.market_data.live_quotes_count(),
                    "sources": updated_srcs,
                    "synced_at": self.market_data.last_live_sync_at,
                }
            self._last_live_poll_ts = time.monotonic()
        try:
            snap = await self.snapshot_payload(extra={"event": "live_quotes_synced"})
            await self.ws_hub.broadcast(snap)
        except Exception:
            pass
        return res

    async def refresh_live_quotes(self) -> int:
        """Poll fresh L1 quotes without replacing full bar arrays."""
        async with self._live_sync_lock:
            quotes = await fetch_live_quotes_batch(
                self.market_data.symbols(),
                market_data=self.market_data,
                adapters=self.adapters,
            )
            count = 0
            for sym, qdata in quotes.items():
                updated = self.market_data.apply_live_quote(
                    symbol=sym,
                    last=float(qdata["last"]),
                    bid=qdata.get("bid"),
                    ask=qdata.get("ask"),
                    prev_close=qdata.get("prev_close"),
                    volume=qdata.get("volume"),
                    source=str(qdata.get("source", "yahoo")),
                )
                if updated is not None:
                    count += 1
            self._last_live_poll_ts = time.monotonic()
            return count

    async def set_market_data_mode(self, mode: str) -> dict[str, Any]:
        m = mode.strip().lower()
        if m not in {"live", "simulated"}:
            raise ValueError("market_data_mode must be 'live' or 'simulated'")
        self.vault.set_var("MERIDIAN_MARKET_DATA_MODE", m, is_secret=False, category="core")
        await self.reload_from_vault(changed_keys={"MERIDIAN_MARKET_DATA_MODE"})
        self.market_data.mode = m
        if m == "live":
            await self.sync_live_market_data(full_bars=True)
        else:
            snap = await self.snapshot_payload(extra={"event": "market_data_mode_changed"})
            await self.ws_hub.broadcast(snap)
            return snap
        return await self.snapshot_payload(extra={"event": "market_data_mode_changed"})

    def _compute_bar_dynamics(self, symbol: str, side: str) -> tuple[float, bool, Optional[float]]:
        """Compute short/long ATR volatility ratio, momentum exhaustion flag, and swing stop reference."""
        bars = self.market_data.get_bars(symbol, limit=60)
        if len(bars) < 16:
            return (1.0, False, None)
        opens = np.array([b.open for b in bars], dtype=float)
        highs = np.array([b.high for b in bars], dtype=float)
        lows = np.array([b.low for b in bars], dtype=float)
        closes = np.array([b.close for b in bars], dtype=float)

        atr5 = calc_atr(highs, lows, closes, 5)
        atr14 = calc_atr(highs, lows, closes, 14)
        atr40 = calc_atr(highs, lows, closes, 40)
        ema9 = calc_ema(closes, 9)

        cur_atr14 = max(float(atr14[-1]), float(closes[-1]) * 0.002)
        base_atr40 = float(np.mean(atr40[-min(20, len(atr40)) :])) if len(atr40) else cur_atr14
        vol_ratio = min(3.0, max(0.35, float(atr5[-1]) / max(base_atr40, 1e-9)))

        cur_close = float(closes[-1])
        cur_open = float(opens[-1])
        cur_ema9 = float(ema9[-1])
        if side == "long":
            momentum_fading = cur_close < cur_ema9 and cur_close < cur_open
            swing_ref = float(np.min(lows[-min(3, len(lows)) :])) - cur_atr14 * 0.30
        else:
            momentum_fading = cur_close > cur_ema9 and cur_close > cur_open
            swing_ref = float(np.max(highs[-min(3, len(highs)) :])) + cur_atr14 * 0.30
        return (round(vol_ratio, 3), momentum_fading, round(swing_ref, 4))

    def _record_trade_event_safe(self, **kwargs: Any) -> None:
        try:
            self.db.record_trade_event(**kwargs)
        except Exception:
            pass

    def _update_signal_audit(
        self,
        sig: StrategySignal,
        gates: list[dict[str, Any]],
        status: str,
        reason: str,
        executed: bool = False,
        executed_at: Optional[str] = None,
        order_id: Optional[str] = None,
        trade_id: Optional[str] = None,
        confluence_votes: int = 1,
    ) -> None:
        sig.status = status
        sig.executed = executed
        sig.executed_at = executed_at
        sig.execution_order_id = order_id
        sig.trade_id = trade_id
        sig.decision_reason = reason
        sig.decision_gates = list(gates)
        sig.confluence_votes = confluence_votes
        self.db.save_signal(sig)

    def _should_sync_external_closes(self) -> bool:
        active = str(self.adapters.active_broker or "paper").strip().lower()
        if active != "paper":
            try:
                if self.adapters.get(active).is_configured():
                    return True
            except Exception:
                pass
        if str(getattr(self.trading_mode, "value", self.trading_mode) or "paper").strip().lower() != "paper":
            for meta in self.adapters.list_adapters():
                if meta.get("adapter_id") != "paper" and meta.get("configured"):
                    return True
        for p in self.db.list_positions():
            bid = str(p.broker or "").strip().lower()
            if bid and bid != "paper":
                try:
                    if self.adapters.get(bid).is_configured():
                        return True
                except Exception:
                    pass
        return False

    def _merge_live_position_sidecar(self, broker_id: str, pos: Position) -> Position:
        sym = pos.symbol.upper()
        db_rows = self.db.list_positions(broker=broker_id)
        sc = next((p for p in db_rows if p.symbol.upper() == sym), None)
        if sc is None:
            return pos
        return pos.model_copy(
            update={
                "stop_loss": pos.stop_loss if pos.stop_loss is not None else sc.stop_loss,
                "take_profit": pos.take_profit if pos.take_profit is not None else sc.take_profit,
                "take_profit_1": pos.take_profit_1 if pos.take_profit_1 is not None else sc.take_profit_1,
                "partial_tp_taken": pos.partial_tp_taken or sc.partial_tp_taken,
                "bars_held": max(int(pos.bars_held), int(sc.bars_held)),
                "initial_risk_per_unit": pos.initial_risk_per_unit or sc.initial_risk_per_unit,
                "trailing_atr": pos.trailing_atr or sc.trailing_atr,
                "high_water_mark": pos.high_water_mark or sc.high_water_mark,
                "low_water_mark": pos.low_water_mark or sc.low_water_mark,
                "breakeven_activated": pos.breakeven_activated or sc.breakeven_activated,
                "stop_mode": pos.stop_mode if pos.stop_mode != "initial" else (sc.stop_mode or "initial"),
                "strategy_id": pos.strategy_id or sc.strategy_id,
                "trade_id": pos.trade_id or sc.trade_id,
                "broker_stop_order_id": pos.broker_stop_order_id or sc.broker_stop_order_id,
                "pyramid_count": max(
                    int(getattr(pos, "pyramid_count", 0) or 0),
                    int(getattr(sc, "pyramid_count", 0) or 0),
                ),
                "signal_price": pos.signal_price if pos.signal_price is not None else sc.signal_price,
                "opened_at": sc.opened_at or pos.opened_at,
                "realized_pnl": pos.realized_pnl if abs(float(pos.realized_pnl or 0.0)) > 0.0 else sc.realized_pnl,
            }
        )

    async def _finalize_live_close(
        self,
        *,
        adapter: BrokerAdapter,
        pos: Position,
        close_order: Optional[Order],
        fallback_price: float,
        exit_reason: str,
        is_partial: bool = False,
        override_qty: Optional[float] = None,
        high_water_mark: Optional[float] = None,
        low_water_mark: Optional[float] = None,
    ) -> Optional[dict[str, Any]]:
        broker_id = str(adapter.adapter_id or "").strip().lower()
        if broker_id == "paper":
            return None

        merged_pos = self._merge_live_position_sidecar(broker_id, pos)
        sym = merged_pos.symbol.upper()
        parent_tid = merged_pos.trade_id or f"tr-{broker_id}-{sym.lower()}-{uuid.uuid4().hex[:8]}"

        if is_partial:
            closed_qty = float(
                override_qty
                if override_qty is not None
                else (
                    (close_order.filled_qty if close_order and float(close_order.filled_qty or 0.0) > 0.0 else None)
                    or (close_order.qty if close_order and float(close_order.qty or 0.0) > 0.0 else 0.0)
                )
            )
            if closed_qty <= 1e-8:
                return None
            if float(merged_pos.qty or 0.0) - closed_qty <= 1e-8:
                is_partial = False
                closed_qty = float(merged_pos.qty or closed_qty)
        else:
            closed_qty = float(merged_pos.qty or 0.0)
            if closed_qty <= 1e-8 and close_order is not None:
                closed_qty = float(close_order.filled_qty or close_order.qty or 0.0)
            if closed_qty <= 1e-8:
                return None

        journaled_ids = getattr(self.reconciler, "_journaled_full_trade_ids", None)
        if not is_partial and isinstance(journaled_ids, set) and (broker_id, sym, parent_tid) in journaled_ids:
            self.db.delete_position(merged_pos.symbol, broker_id)
            if merged_pos.symbol != sym:
                self.db.delete_position(sym, broker_id)
            return None

        consumed_map = getattr(self.reconciler, "_consumed_fill_qty", None)
        matched_fills: list[tuple[Any, float]] = []
        if close_order is not None and close_order.order_id:
            try:
                fills = await adapter.get_fills(limit=25)
            except Exception:
                fills = []
            for f in fills:
                if f.order_id != close_order.order_id:
                    continue
                if float(f.qty or 0.0) <= 0.0 or float(f.price or 0.0) <= 0.0:
                    continue
                already_used = consumed_map.get((broker_id, f.fill_id), 0.0) if isinstance(consumed_map, dict) else 0.0
                avail = float(f.qty) - already_used
                if avail <= 1e-8:
                    continue
                matched_fills.append((f, avail))

        if matched_fills:
            matched_qty = sum(q for _, q in matched_fills)
            exit_price = sum(float(f.price) * q for f, q in matched_fills) / matched_qty
            commission = sum(
                abs(float(f.commission or 0.0)) * (q / max(float(f.qty), 1e-9))
                for f, q in matched_fills
            )
            closed_at = max(
                (f.timestamp for f, _ in matched_fills if f.timestamp),
                default=datetime.now(timezone.utc).isoformat(),
            )
            consumed_pairs = [(f.fill_id, q) for f, q in matched_fills]
        else:
            if close_order is not None and float(close_order.avg_fill_price or 0.0) > 0.0:
                exit_price = float(close_order.avg_fill_price)
            elif fallback_price > 0.0:
                exit_price = float(fallback_price)
            elif float(merged_pos.market_price or 0.0) > 0.0:
                exit_price = float(merged_pos.market_price)
            else:
                exit_price = float(merged_pos.avg_entry_price or 0.0)
            commission = float((close_order.meta or {}).get("commission") or 0.0) if close_order is not None else 0.0
            closed_at = (
                (close_order.updated_at or close_order.created_at)
                if close_order is not None and (close_order.updated_at or close_order.created_at)
                else datetime.now(timezone.utc).isoformat()
            )
            consumed_pairs = []

        signal_id: Optional[str] = close_order.signal_id if close_order is not None else None
        strategy_id = merged_pos.strategy_id
        if hasattr(self.reconciler, "_lookup_trade_signal_info"):
            try:
                sig_db, strat_db = self.reconciler._lookup_trade_signal_info(merged_pos)
                signal_id = signal_id or sig_db
                strategy_id = strategy_id or strat_db
            except Exception:
                pass

        if is_partial:
            rec_tid = (
                f"{parent_tid}-tp1"
                if "partial_take_profit" in str(exit_reason)
                else f"{parent_tid}-p-{uuid.uuid4().hex[:4]}"
            )
        else:
            rec_tid = parent_tid

        mode_str = str(getattr(self.trading_mode, "value", self.trading_mode) or "live").strip().lower()
        record = build_closed_trade_record(
            merged_pos,
            trade_id=rec_tid,
            parent_trade_id=parent_tid,
            signal_id=signal_id,
            session_id=self.session_id,
            broker=broker_id,
            mode=mode_str,
            strategy_id=strategy_id,
            qty=closed_qty,
            exit_price=exit_price,
            commission=commission,
            exit_reason=exit_reason,
            regime=self._symbol_regimes.get(sym, {}).get("regime", "unknown"),
            opened_at=merged_pos.opened_at,
            closed_at=closed_at,
            high_water_mark=high_water_mark if high_water_mark is not None else merged_pos.high_water_mark,
            low_water_mark=low_water_mark if low_water_mark is not None else merged_pos.low_water_mark,
        )

        if not is_partial and isinstance(journaled_ids, set):
            journaled_ids.add((broker_id, sym, rec_tid))
            if merged_pos.trade_id:
                journaled_ids.add((broker_id, sym, merged_pos.trade_id))

        self._on_trade_closed(record)
        if consumed_pairs and hasattr(self.reconciler, "_mark_consumed_fills"):
            self.reconciler._mark_consumed_fills(broker_id, consumed_pairs)

        if not is_partial:
            if (
                merged_pos.broker_stop_order_id
                and (close_order is None or merged_pos.broker_stop_order_id != close_order.order_id)
            ):
                try:
                    await adapter.cancel_order(merged_pos.broker_stop_order_id)
                except Exception:
                    pass
            self.db.delete_position(merged_pos.symbol, broker_id)
            if merged_pos.symbol != sym:
                self.db.delete_position(sym, broker_id)

        return record

    async def close_position(
        self,
        symbol: str,
        broker: Optional[str] = None,
        reason: str = "manual_close",
    ) -> Optional[Order]:
        """Close an open position on the target broker and journal live non-paper closes."""
        sym = symbol.upper().strip()
        adapter = self.adapters.get(broker)
        is_paper = adapter.adapter_id == "paper"
        existing: Optional[Position] = None
        if not is_paper:
            try:
                positions = await adapter.get_positions()
                existing = next((p for p in positions if p.symbol.upper() == sym), None)
            except Exception:
                existing = None
            if existing is None:
                db_positions = self.db.list_positions(broker=adapter.adapter_id)
                existing = next((p for p in db_positions if p.symbol.upper() == sym), None)

        order = await adapter.close_position(sym, reason=reason)
        if order is None:
            return None

        if not is_paper and existing is not None:
            quote = self.market_data.get_quote(sym)
            fallback_px = (
                float(quote.last)
                if quote is not None and float(quote.last or 0.0) > 0.0
                else float(existing.market_price or existing.avg_entry_price or 0.0)
            )
            await self._finalize_live_close(
                adapter=adapter,
                pos=existing,
                close_order=order,
                fallback_price=fallback_px,
                exit_reason=reason,
            )
        return order

    async def _manage_open_positions(
        self,
        advance_bar: bool = True,
        now_utc: Optional[datetime] = None,
    ) -> list[dict[str, Any]]:
        """Update two-stage TP1, dynamic trailing stops (paper & live brokers), CME EOD flatten, and options DTE exits."""
        closed_events: list[dict[str, Any]] = []
        adapter = self.adapters.get()
        is_paper = adapter.adapter_id == "paper"
        paper = self.adapters.paper

        try:
            account = self.apply_drawdown_baseline(await adapter.get_account())
            positions = await adapter.get_positions()
        except Exception:
            adapter = paper
            is_paper = True
            account = self.apply_drawdown_baseline(await paper.get_account())
            positions = await paper.get_positions()

        if not is_paper:
            sidecar = {p.symbol.upper(): p for p in self.db.list_positions(broker=adapter.adapter_id)}
            merged: list[Position] = []
            for p in positions:
                sc = sidecar.get(p.symbol.upper())
                if sc:
                    merged.append(
                        p.model_copy(
                            update={
                                "stop_loss": sc.stop_loss,
                                "take_profit": sc.take_profit,
                                "take_profit_1": sc.take_profit_1,
                                "partial_tp_taken": sc.partial_tp_taken,
                                "bars_held": sc.bars_held,
                                "initial_risk_per_unit": sc.initial_risk_per_unit,
                                "trailing_atr": sc.trailing_atr,
                                "high_water_mark": sc.high_water_mark,
                                "low_water_mark": sc.low_water_mark,
                                "breakeven_activated": sc.breakeven_activated,
                                "stop_mode": sc.stop_mode,
                                "strategy_id": sc.strategy_id or p.strategy_id,
                                "trade_id": sc.trade_id or p.trade_id or f"tr-{adapter.adapter_id}-{p.symbol}",
                                "broker_stop_order_id": sc.broker_stop_order_id,
                                "signal_price": p.signal_price if p.signal_price is not None else sc.signal_price,
                                "opened_at": sc.opened_at or p.opened_at,
                                "realized_pnl": p.realized_pnl if abs(float(p.realized_pnl or 0.0)) > 0.0 else sc.realized_pnl,
                            }
                        )
                    )
                else:
                    q = self.market_data.get_quote(p.symbol)
                    if p.stop_loss is None and q is not None and p.avg_entry_price > 0:
                        init_sz = self.risk.size_position(
                            equity=max(100.0, account.equity),
                            entry_price=p.avg_entry_price,
                            atr=q.atr,
                            side=OrderSide.BUY if p.side == "long" else OrderSide.SELL,
                            contract_multiplier=p.contract_multiplier,
                            asset_class=p.asset_class,
                            symbol=p.symbol,
                        )
                        p = p.model_copy(
                            update={
                                "stop_loss": init_sz.stop_loss,
                                "take_profit": init_sz.take_profit,
                                "initial_risk_per_unit": abs(p.avg_entry_price - init_sz.stop_loss),
                                "high_water_mark": max(p.avg_entry_price, p.market_price),
                                "low_water_mark": min(p.avg_entry_price, p.market_price),
                                "trade_id": p.trade_id or f"tr-{adapter.adapter_id}-{p.symbol}",
                            }
                        )
                    merged.append(p)
            positions = merged

        active_syms = {p.symbol for p in positions}
        for stale_sym in list(self._pos_last_bar_ts.keys()):
            if stale_sym not in active_syms:
                self._pos_last_bar_ts.pop(stale_sym, None)

        cme_sess = cme_session_status(now_utc, self.settings.futures_flatten_mins_before_close)

        for pos in positions:
            quote = self.market_data.get_quote(pos.symbol)
            if quote is not None:
                mark_px = quote.last
                cur_atr = quote.atr
                q_ts = quote.timestamp
            elif pos.asset_class == AssetClass.OPTIONS or parse_occ_symbol(pos.symbol) is not None:
                mark_px = paper._mark_price(pos.symbol) if is_paper else pos.market_price
                cur_atr = max(0.05, mark_px * 0.15)
                q_ts = datetime.now(timezone.utc).isoformat()
            else:
                continue

            # Enforce CME intraday-margin auto-flatten prior to 17:00 ET close
            if (
                pos.asset_class == AssetClass.FUTURES
                and self.settings.futures_intraday_only_under_overnight
                and (self.settings.market_data_mode == "live" or now_utc is not None)
                and cme_sess["should_flatten_intraday"]
            ):
                fspec = get_futures_spec(pos.symbol)
                if fspec is not None and account.equity < fspec.overnight_margin * pos.qty:
                    close_ord = await adapter.close_position(pos.symbol, reason="risk:eod_margin_flatten")
                    if close_ord:
                        closed_events.append(
                            {
                                "symbol": pos.symbol,
                                "trigger": "eod_margin_flatten",
                                "price": mark_px,
                                "order_id": close_ord.order_id,
                            }
                        )
                        closed_rec: Optional[dict[str, Any]] = None
                        if not is_paper:
                            closed_rec = await self._finalize_live_close(
                                adapter=adapter,
                                pos=pos,
                                close_order=close_ord,
                                fallback_price=mark_px,
                                exit_reason="risk:eod_margin_flatten",
                            )
                        ev_tid = pos.trade_id or (closed_rec or {}).get("parent_trade_id")
                        if ev_tid:
                            self._record_trade_event_safe(
                                trade_id=ev_tid,
                                symbol=pos.symbol,
                                asset_class=pos.asset_class.value,
                                broker=adapter.adapter_id,
                                strategy_id=pos.strategy_id,
                                event_type="eod_margin_flatten",
                                title="CME Pre-Close Intraday Margin Flatten",
                                detail=f"Auto-flattened before 17:00 ET halt (equity ${account.equity:,.0f} < overnight margin ${fspec.overnight_margin * pos.qty:,.0f})",
                                price=mark_px,
                                qty=pos.qty,
                                order_id=close_ord.order_id,
                            )
                    continue

            bar_inc = 0
            sym_bars = self.market_data.get_bars(pos.symbol, limit=60)
            if advance_bar:
                latest_ts = sym_bars[-1].timestamp if sym_bars else q_ts
                if self._pos_last_bar_ts.get(pos.symbol) != latest_ts:
                    bar_inc = 1
                    self._pos_last_bar_ts[pos.symbol] = latest_ts
            next_bars_held = int(pos.bars_held) + bar_inc

            prev_sl = pos.stop_loss
            prev_mode = pos.stop_mode or "initial"
            vol_ratio, momentum_fading, swing_ref = self._compute_bar_dynamics(pos.symbol, pos.side)
            upd = self.risk.update_trailing_levels(
                pos,
                mark_px,
                cur_atr,
                bars_held=next_bars_held,
                vol_ratio=vol_ratio,
                momentum_fading=momentum_fading,
                swing_stop_ref=swing_ref,
                dynamic_stops=self.autonomy_cfg.dynamic_stops_enabled,
            )

            init_r_chk = float(pos.initial_risk_per_unit or max(abs(pos.avg_entry_price - (prev_sl or pos.avg_entry_price)), 1e-6))
            cur_r_chk = ((mark_px - pos.avg_entry_price) if pos.side == "long" else (pos.avg_entry_price - mark_px)) / max(init_r_chk, 1e-9)
            if (
                upd.trigger is None
                and self.autonomy_cfg.auto_reverse_on_trend_flip
                and next_bars_held >= 2
                and not pos.partial_tp_taken
                and cur_r_chk <= -0.35
                and len(sym_bars) >= 25
            ):
                opp_trend, opp_desc = self._detect_opposing_trend(sym_bars, pos.side)
                if opp_trend:
                    close_ord = await adapter.close_position(pos.symbol, reason="risk:opposing_trend_exit")
                    if close_ord:
                        closed_events.append(
                            {
                                "symbol": pos.symbol,
                                "trigger": "opposing_trend_exit",
                                "price": mark_px,
                                "order_id": close_ord.order_id,
                            }
                        )
                        closed_rec = None
                        if not is_paper:
                            closed_rec = await self._finalize_live_close(
                                adapter=adapter,
                                pos=pos,
                                close_order=close_ord,
                                fallback_price=mark_px,
                                exit_reason="risk:opposing_trend_exit",
                                high_water_mark=upd.high_water_mark,
                                low_water_mark=upd.low_water_mark,
                            )
                        ev_tid = pos.trade_id or (closed_rec or {}).get("parent_trade_id")
                        if ev_tid:
                            self._record_trade_event_safe(
                                trade_id=ev_tid,
                                symbol=pos.symbol,
                                asset_class=pos.asset_class.value,
                                broker=adapter.adapter_id,
                                strategy_id=pos.strategy_id,
                                event_type="trend_reversal_exit",
                                title="Proactive Opposing-Trend Exit",
                                detail=opp_desc,
                                price=mark_px,
                                qty=pos.qty,
                                stop_loss=upd.stop_loss,
                                stop_mode="trend_reversal",
                                r_multiple=round(cur_r_chk, 3),
                                order_id=close_ord.order_id,
                            )
                    continue

            stop_changed = (
                upd.stop_loss is not None
                and (
                    prev_sl is None
                    or upd.stop_mode != prev_mode
                    or abs(upd.stop_loss - prev_sl) >= max(0.01, cur_atr * 0.15)
                )
            )
            init_r = float(pos.initial_risk_per_unit or max(abs(pos.avg_entry_price - (prev_sl or pos.avg_entry_price)), 1e-6))
            cur_r = ((mark_px - pos.avg_entry_price) if pos.side == "long" else (pos.avg_entry_price - mark_px)) / max(init_r, 1e-9)

            if upd.trigger == "partial_take_profit":
                part_ord = None
                if self.autonomy_cfg.partial_tp_enabled:
                    part_ord = await adapter.partial_close_position(
                        pos.symbol,
                        fraction=self.settings.partial_tp_fraction,
                        reason="risk:partial_take_profit",
                    )
                    closed_events.append(
                        {
                            "symbol": pos.symbol,
                            "trigger": "partial_take_profit",
                            "price": mark_px,
                            "order_id": part_ord.order_id if part_ord else "sl_locked",
                        }
                    )
                partial_rec: Optional[dict[str, Any]] = None
                remaining_live_qty = float(pos.qty)
                if not is_paper and part_ord is not None:
                    part_qty = float(part_ord.filled_qty or 0.0) or float(part_ord.qty or 0.0)
                    if part_qty > 1e-8:
                        remaining_live_qty = max(0.0, round(float(pos.qty) - part_qty, 6))
                        partial_rec = await self._finalize_live_close(
                            adapter=adapter,
                            pos=pos,
                            close_order=part_ord,
                            fallback_price=mark_px,
                            exit_reason=part_ord.reason or "risk:partial_take_profit",
                            is_partial=True,
                            override_qty=part_qty,
                            high_water_mark=upd.high_water_mark,
                            low_water_mark=upd.low_water_mark,
                        )
                new_stop_oid = pos.broker_stop_order_id
                if not is_paper and remaining_live_qty > 1e-8 and upd.stop_loss is not None:
                    try:
                        new_stop_oid = await adapter.sync_stop_order(
                            pos.symbol,
                            pos.side,
                            remaining_live_qty,
                            upd.stop_loss,
                            existing_order_id=pos.broker_stop_order_id,
                            asset_class=pos.asset_class,
                        )
                    except Exception:
                        pass
                if is_paper:
                    paper.update_position_risk(
                        symbol=pos.symbol,
                        stop_loss=upd.stop_loss,
                        take_profit=upd.take_profit,
                        high_water_mark=upd.high_water_mark,
                        low_water_mark=upd.low_water_mark,
                        breakeven_activated=True,
                        partial_tp_taken=True,
                        take_profit_1=upd.take_profit_1,
                        bars_held=next_bars_held,
                        trailing_atr=upd.trailing_atr,
                        stop_mode=upd.stop_mode,
                    )
                elif remaining_live_qty > 1e-8:
                    parent_tid = pos.trade_id or (partial_rec or {}).get("parent_trade_id")
                    next_realized = round(
                        float(pos.realized_pnl or 0.0) + float((partial_rec or {}).get("net_pnl") or 0.0),
                        2,
                    )
                    self.db.save_position(
                        pos.model_copy(
                            update={
                                "qty": remaining_live_qty,
                                "realized_pnl": next_realized,
                                "trade_id": parent_tid,
                                "stop_loss": upd.stop_loss,
                                "take_profit": upd.take_profit,
                                "high_water_mark": upd.high_water_mark,
                                "low_water_mark": upd.low_water_mark,
                                "breakeven_activated": True,
                                "partial_tp_taken": True,
                                "take_profit_1": upd.take_profit_1,
                                "bars_held": next_bars_held,
                                "trailing_atr": upd.trailing_atr,
                                "stop_mode": upd.stop_mode,
                                "broker_stop_order_id": new_stop_oid,
                                "updated_at": datetime.now(timezone.utc).isoformat(),
                            }
                        )
                    )
                ev_tid = pos.trade_id or (partial_rec or {}).get("parent_trade_id")
                if ev_tid:
                    self._record_trade_event_safe(
                        trade_id=ev_tid,
                        symbol=pos.symbol,
                        asset_class=pos.asset_class.value,
                        broker=adapter.adapter_id,
                        strategy_id=pos.strategy_id,
                        event_type="stop_updated",
                        title="TP1 Reached · Stop Locked in Profit",
                        detail=f"SL moved {prev_sl} -> {upd.stop_loss} ({upd.stop_mode})" + (" | 60% scaled out" if part_ord else " | Whole contract held"),
                        price=mark_px,
                        stop_loss=upd.stop_loss,
                        take_profit=upd.take_profit,
                        stop_mode=upd.stop_mode,
                        r_multiple=round(cur_r, 3),
                        order_id=part_ord.order_id if part_ord else new_stop_oid,
                    )
            elif upd.trigger in {"stop_loss", "take_profit", "stale_exit", "expiration_exit"}:
                order = await adapter.close_position(pos.symbol, reason=f"risk:{upd.trigger}")
                if order:
                    closed_events.append(
                        {"symbol": pos.symbol, "trigger": upd.trigger, "price": mark_px, "order_id": order.order_id}
                    )
                    if not is_paper:
                        await self._finalize_live_close(
                            adapter=adapter,
                            pos=pos,
                            close_order=order,
                            fallback_price=mark_px,
                            exit_reason=f"risk:{upd.trigger}",
                            high_water_mark=upd.high_water_mark,
                            low_water_mark=upd.low_water_mark,
                        )
            else:
                new_stop_oid = pos.broker_stop_order_id
                if not is_paper and upd.stop_loss is not None and (stop_changed or not pos.broker_stop_order_id):
                    try:
                        new_stop_oid = await adapter.sync_stop_order(
                            pos.symbol,
                            pos.side,
                            pos.qty,
                            upd.stop_loss,
                            existing_order_id=pos.broker_stop_order_id,
                            asset_class=pos.asset_class,
                        )
                    except Exception:
                        pass

                if is_paper:
                    paper.update_position_risk(
                        symbol=pos.symbol,
                        stop_loss=upd.stop_loss,
                        take_profit=upd.take_profit,
                        high_water_mark=upd.high_water_mark,
                        low_water_mark=upd.low_water_mark,
                        breakeven_activated=upd.breakeven_activated,
                        partial_tp_taken=upd.partial_tp_taken,
                        take_profit_1=upd.take_profit_1,
                        bars_held=next_bars_held,
                        trailing_atr=upd.trailing_atr,
                        stop_mode=upd.stop_mode,
                    )
                else:
                    self.db.save_position(
                        pos.model_copy(
                            update={
                                "stop_loss": upd.stop_loss,
                                "take_profit": upd.take_profit,
                                "high_water_mark": upd.high_water_mark,
                                "low_water_mark": upd.low_water_mark,
                                "breakeven_activated": upd.breakeven_activated,
                                "partial_tp_taken": upd.partial_tp_taken,
                                "take_profit_1": upd.take_profit_1,
                                "bars_held": next_bars_held,
                                "trailing_atr": upd.trailing_atr,
                                "stop_mode": upd.stop_mode,
                                "broker_stop_order_id": new_stop_oid,
                                "updated_at": datetime.now(timezone.utc).isoformat(),
                            }
                        )
                    )
                if stop_changed and pos.trade_id:
                    self._record_trade_event_safe(
                        trade_id=pos.trade_id,
                        symbol=pos.symbol,
                        asset_class=pos.asset_class.value,
                        broker=adapter.adapter_id,
                        strategy_id=pos.strategy_id,
                        event_type="stop_updated",
                        title=f"Dynamic Stop Ratchet ({upd.stop_mode})",
                        detail=f"SL {prev_sl} -> {upd.stop_loss} | Mark {mark_px:.2f} | R={cur_r:+.2f}",
                        price=mark_px,
                        stop_loss=upd.stop_loss,
                        take_profit=upd.take_profit,
                        stop_mode=upd.stop_mode,
                        r_multiple=round(cur_r, 3),
                        order_id=new_stop_oid,
                    )
        return closed_events

    async def step_once(self) -> dict[str, Any]:
        """Execute one deterministic market + dynamic risk + priority-ranked autonomous cycle with full signal audit."""
        async with self._step_lock:
            self.tick_count += 1
            now_iso = datetime.now(timezone.utc).isoformat()
            self.last_tick_at = now_iso

            # 1) Advance simulated market OR refresh live real-market quotes without random drift
            if self.settings.market_data_mode == "live":
                now_mono = time.monotonic()
                if (now_mono - self._last_live_poll_ts) >= max(2.0, self.settings.live_poll_interval):
                    await self.refresh_live_quotes()
                if self.settings.live_news_enabled and (now_mono - self._last_news_sync_ts) >= 300.0:
                    if self._news_sync_task is None or self._news_sync_task.done():
                        self._last_news_sync_ts = now_mono
                        self._news_sync_task = asyncio.create_task(
                            self.sentiment.ingest_live_news(
                                symbols=self.market_data.symbols(),
                                adapters=self.adapters,
                            ),
                            name="meridian-news-sync",
                        )
            else:
                self.market_data.step_all()

            # 2) Sync external live-broker closes/reductions before managing open positions & evaluating signals
            if self._should_sync_external_closes():
                try:
                    await self.reconciler.sync_external_closes()
                except Exception as exc:
                    logger.warning("External broker close sync warning: %s", exc)

            # 3) Process pending limit/stop paper orders & dynamic trailing stops across active broker
            self.adapters.paper.process_market_tick()
            risk_exits = await self._manage_open_positions(advance_bar=True)
            if self.autonomy_cfg.shadow_tracking_enabled and self.settings.shadow_tracking_enabled:
                self.shadow.on_tick(self.market_data)

            adapter = self.adapters.get()
            try:
                account = self.apply_drawdown_baseline(await adapter.get_account())
                positions = await adapter.get_positions()
                if adapter.adapter_id != "paper":
                    positions = [self._merge_live_position_sidecar(adapter.adapter_id, p) for p in positions]
            except Exception:
                adapter = self.adapters.paper
                account = self.apply_drawdown_baseline(await adapter.get_account())
                positions = await adapter.get_positions()

            # 3) Check drawdown warning & auto kill switch
            if (
                account.drawdown_pct >= self.settings.notify_drawdown_warn_pct
                and account.drawdown_pct < self.settings.max_daily_drawdown_pct
                and not self._drawdown_warned_session
                and not self.kill_switch_active
            ):
                self._drawdown_warned_session = True
                await self.notifications.notify(
                    event_type="drawdown_warning",
                    severity="warning",
                    title="Drawdown Warning Threshold Reached",
                    message=(
                        f"Account drawdown {account.drawdown_pct:.2%} reached warning threshold "
                        f"{self.settings.notify_drawdown_warn_pct:.2%} (kill switch at {self.settings.max_daily_drawdown_pct:.2%})"
                    ),
                    key="drawdown_warning",
                    metadata={"drawdown_pct": account.drawdown_pct, "equity": account.equity},
                )

            if account.drawdown_pct >= self.settings.max_daily_drawdown_pct and not self.kill_switch_active:
                self.activate_kill_switch(
                    f"Auto kill-switch: daily drawdown {account.drawdown_pct:.2%} >= {self.settings.max_daily_drawdown_pct:.2%}"
                )
                if self.autonomy_cfg.auto_review_on_stop:
                    try:
                        if self.db.list_trade_journal(limit=1, session_id=self.session_id):
                            asyncio.create_task(
                                self.advisor.generate_review(
                                    session_id=self.session_id,
                                    broker=adapter.adapter_id,
                                    mode=self.trading_mode,
                                    autonomy_cfg=self.autonomy_cfg,
                                    use_ai=False,
                                )
                            )
                    except Exception:
                        pass

            # 4) Evaluate enabled strategies with full Signal Audit Trail & Priority Execution
            emitted_signals: list[StrategySignal] = []
            executed_orders: list[dict[str, Any]] = []

            if self.autonomous_enabled and not self.kill_switch_active:
                target_cat = "paper" if self.trading_mode == "paper" else "live"
                wls = self.db.list_watchlists(category=target_cat)
                wl_symbols: list[str] = []
                for wl in wls:
                    for sym in wl.get("symbols", []):
                        if sym not in wl_symbols:
                            wl_symbols.append(sym)
                active_symbols = wl_symbols or ["SPY", "QQQ", "NVDA", "AMD", "IWM", "PLTR", "BTC-USD", "ETH-USD", "SOL-USD"]
                self.sentiment.register_symbols(active_symbols)
                bars_by_sym = {s: self.market_data.get_bars(s, limit=120) for s in active_symbols}
                macro_eq = compute_macro_regime(bars_by_sym, "equity")
                macro_crypto = compute_macro_regime(bars_by_sym, "crypto")
                self._last_macro_regime = {"equity": macro_eq, "crypto": macro_crypto}
                rs_map = rank_relative_strength(bars_by_sym, active_symbols)
                self._last_rs_map = rs_map
                self._last_corr_matrix = compute_correlation_matrix(bars_by_sym, active_symbols, window=60)

                pos_map = {p.symbol: p for p in positions}
                candidates: list[dict[str, Any]] = []
                shadow_active = bool(self.autonomy_cfg.shadow_tracking_enabled and self.settings.shadow_tracking_enabled)
                mtf_enabled = bool(self.autonomy_cfg.mtf_alignment_enabled and self.settings.mtf_alignment_enabled)
                mtf_strict = bool(self.autonomy_cfg.mtf_strict_filter or self.settings.mtf_strict_filter)
                htf_tf = higher_timeframe_for(self.market_data.bar_timeframe)

                for sym in active_symbols:
                    bars = bars_by_sym.get(sym) or self.market_data.get_bars(sym, limit=120)
                    quote = self.market_data.get_quote(sym)
                    if not bars or not quote:
                        continue
                    if (
                        self.settings.market_data_mode == "live"
                        and quote.is_live
                        and self.settings.max_quote_age_sec > 0
                        and self.market_data.quote_age_ms(sym) > self.settings.max_quote_age_sec * 1000.0
                    ):
                        continue

                    regime_info = detect_market_regime(bars)
                    self._symbol_regimes[sym] = regime_info
                    regime = str(regime_info["regime"])

                    htf_bars = self.market_data.get_bars(sym, limit=80, timeframe=htf_tf)
                    mtf_info = analyze_mtf_context(sym, bars, htf_bars, htf_tf)
                    self._last_mtf_map[sym] = mtf_info

                    macro_info = macro_crypto if quote.asset_class == AssetClass.CRYPTO else macro_eq
                    rs_rank = float(rs_map.get(sym, {}).get("rs_rank", 0.5))
                    bench_sym = self.market_data.get_pair_benchmark(sym)
                    ctx: dict[str, Any] = {
                        "htf_timeframe": htf_tf,
                        "htf_bars": htf_bars,
                        "htf_trend": mtf_info["htf_trend"],
                        "macro_regime": macro_info,
                        "rs_rank": rs_rank,
                    }
                    if bench_sym:
                        ctx["benchmark_symbol"] = bench_sym
                        ctx["benchmark_bars"] = self.market_data.get_bars(bench_sym, limit=120)
                    sent = self.sentiment.get_symbol_sentiment(sym)

                    buy_score = 0.0
                    sell_score = 0.0
                    buy_sigs: list[tuple[StrategySignal, float, list[dict[str, Any]]]] = []
                    sell_sigs: list[tuple[StrategySignal, float, list[dict[str, Any]]]] = []
                    best_buy = None
                    best_buy_conf = 0.0
                    best_sell = None
                    best_sell_conf = 0.0

                    for sid, strat in list(self.strategies._strategies.items()):
                        if quote.asset_class not in strat.supported_assets:
                            continue
                        if not getattr(strat, "enabled", True):
                            if shadow_active:
                                sh_sig = strat.evaluate(sym, bars, context=ctx)
                                if sh_sig.action != SignalAction.HOLD:
                                    self.shadow.record_signal(sh_sig, quote, regime)
                            continue
                        sig = strat.evaluate(sym, bars, context=ctx)
                        if sig.action != SignalAction.HOLD:
                            w_reg = regime_weight(sid, regime, enabled=self.autonomy_cfg.regime_filter_enabled)
                            _, _, perf_mult = (
                                self.advisor.strategy_performance_stats(
                                    sid,
                                    asset_class=quote.asset_class.value,
                                    regime=regime,
                                )
                                if self.autonomy_cfg.adaptive_sizing_enabled
                                else (0.55, 1.6, 1.0)
                            )
                            alignment = evaluate_mtf_macro_alignment(
                                side=sig.action.value,
                                mtf_info=mtf_info,
                                macro_info=macro_info,
                                enabled=mtf_enabled,
                                strict=mtf_strict,
                            )
                            eff_conf = min(
                                0.99,
                                sig.confidence * w_reg * max(0.65, perf_mult) * float(alignment["weight"]),
                            )
                            sig.asset_class = quote.asset_class.value
                            sig.regime = regime
                            sig.effective_confidence = round(eff_conf, 4)
                            sig.broker = adapter.adapter_id
                            sig.mode = self.trading_mode

                            gates = [
                                {
                                    "gate": "regime_filter",
                                    "passed": w_reg >= 0.70,
                                    "detail": f"Regime {regime}, weight {w_reg:.2f}",
                                },
                                {
                                    "gate": "mtf_macro_alignment",
                                    "passed": bool(alignment["allowed"]),
                                    "detail": f"{alignment['detail']} (weight {float(alignment['weight']):.2f})",
                                },
                            ]
                            emitted_signals.append(sig)
                            if not alignment["allowed"]:
                                self._update_signal_audit(sig, gates, "blocked", str(alignment["detail"]))
                                continue
                            self.db.save_signal(sig)

                            if sig.action == SignalAction.BUY:
                                buy_score += eff_conf
                                buy_sigs.append((sig, eff_conf, gates))
                                if best_buy is None or eff_conf > best_buy_conf:
                                    best_buy = sig
                                    best_buy_conf = eff_conf
                            else:
                                sell_score += eff_conf
                                sell_sigs.append((sig, eff_conf, gates))
                                if best_sell is None or eff_conf > best_sell_conf:
                                    best_sell = sig
                                    best_sell_conf = eff_conf

                    if best_buy is None and best_sell is None:
                        continue

                    if buy_score > 0.0 and sell_score > 0.0:
                        stronger = max(buy_score, sell_score)
                        weaker = min(buy_score, sell_score)
                        ratio = 0.60 if self.autonomy_cfg.consensus_required else 0.72
                        if weaker >= stronger * ratio or (stronger - weaker) < 0.06:
                            reason = f"Consensus conflict: buy={buy_score:.2f} vs sell={sell_score:.2f}"
                            for s, _, g in buy_sigs + sell_sigs:
                                g.append({"gate": "consensus", "passed": False, "detail": reason})
                                self._update_signal_audit(s, g, "skipped", reason)
                            continue

                    if buy_score >= sell_score and best_buy is not None:
                        win_sigs = buy_sigs
                        lose_sigs = sell_sigs
                        best_signal = best_buy
                        best_eff_conf = best_buy_conf
                        n_votes = len(buy_sigs)
                    elif best_sell is not None:
                        win_sigs = sell_sigs
                        lose_sigs = buy_sigs
                        best_signal = best_sell
                        best_eff_conf = best_sell_conf
                        n_votes = len(sell_sigs)
                    else:
                        continue

                    for s, _, g in lose_sigs:
                        r_lose = f"Outvoted by opposing side on {sym}"
                        g.append({"gate": "consensus", "passed": False, "detail": r_lose})
                        self._update_signal_audit(s, g, "skipped", r_lose)

                    for s, _, g in win_sigs:
                        g.append({"gate": "consensus", "passed": True, "detail": f"{n_votes} strategy vote(s) aligned"})

                    req_conf = self.autonomy_cfg.min_confidence + (0.06 if regime == "high_vol" else 0.0)
                    if best_eff_conf < req_conf:
                        reason = f"Confidence {best_eff_conf:.2f} < min_confidence {req_conf:.2f} ({regime})"
                        for s, _, g in win_sigs:
                            g.append({"gate": "min_confidence", "passed": False, "detail": reason})
                            self._update_signal_audit(s, g, "blocked", reason, confluence_votes=n_votes)
                        continue
                    for _, _, g in win_sigs:
                        g.append({"gate": "min_confidence", "passed": True, "detail": f"{best_eff_conf:.2f} >= {req_conf:.2f}"})

                    existing = pos_map.get(sym)
                    desired_side = OrderSide.BUY if best_signal.action == SignalAction.BUY else OrderSide.SELL
                    side_str = "long" if desired_side == OrderSide.BUY else "short"
                    did_flip = False
                    is_pyramid = False
                    pyramid_scale = 1.0
                    pyramid_stop: Optional[float] = None
                    if existing is not None:
                        same_dir = (existing.side == "long" and desired_side == OrderSide.BUY) or (
                            existing.side == "short" and desired_side == OrderSide.SELL
                        )
                        if same_dir:
                            pyr_eval: Optional[dict[str, Any]] = None
                            if self.autonomy_cfg.pyramiding_enabled and self.settings.pyramiding_enabled:
                                max_adds = min(int(self.autonomy_cfg.max_pyramid_adds), int(self.settings.max_pyramid_adds))
                                if max_adds > 0:
                                    pyr_eval = evaluate_pyramid_opportunity(
                                        existing,
                                        quote.last,
                                        quote.atr,
                                        side_str,
                                        max_pyramid_adds=max_adds,
                                    )
                            if pyr_eval and pyr_eval.get("allowed"):
                                is_pyramid = True
                                pyramid_scale = float(pyr_eval.get("scale_factor") or 0.50)
                                pyramid_stop = pyr_eval.get("new_stop_loss")
                                for _, _, g in win_sigs:
                                    g.append({"gate": "pyramid_entry", "passed": True, "detail": str(pyr_eval.get("reason") or "Pyramid approved")})
                            else:
                                reason = (
                                    str(pyr_eval.get("reason"))
                                    if pyr_eval is not None and pyr_eval.get("reason")
                                    else f"Position already open in {existing.side} direction on {sym}"
                                )
                                for s, _, g in win_sigs:
                                    g.append({"gate": "existing_position", "passed": False, "detail": reason})
                                    self._update_signal_audit(s, g, "skipped", reason, confluence_votes=n_votes)
                                continue
                        else:
                            if sym not in self._position_entry_tick:
                                self._position_entry_tick[sym] = self.tick_count
                            ticks_held = self.tick_count - self._position_entry_tick[sym]
                            opposing_trend, opp_desc = (
                                self._detect_opposing_trend(bars, existing.side)
                                if self.autonomy_cfg.auto_reverse_on_trend_flip
                                else (False, "")
                            )
                            if ticks_held < self.autonomy_cfg.min_hold_ticks and not (
                                opposing_trend and best_eff_conf >= self.autonomy_cfg.flip_confidence
                            ):
                                reason = f"Min hold {ticks_held}/{self.autonomy_cfg.min_hold_ticks} ticks before flip"
                                for s, _, g in win_sigs:
                                    g.append({"gate": "existing_position", "passed": False, "detail": reason})
                                    self._update_signal_audit(s, g, "blocked", reason, confluence_votes=n_votes)
                                continue
                            if best_eff_conf < self.autonomy_cfg.flip_confidence:
                                reason = f"Flip confidence {best_eff_conf:.2f} < {self.autonomy_cfg.flip_confidence:.2f}"
                                for s, _, g in win_sigs:
                                    g.append({"gate": "existing_position", "passed": False, "detail": reason})
                                    self._update_signal_audit(s, g, "blocked", reason, confluence_votes=n_votes)
                                continue

                            flip_prefix = "trend_reversal_exit" if opposing_trend else "signal_flip"
                            flip_reason = f"{flip_prefix}:{best_signal.strategy_id}"
                            close_ord = await adapter.close_position(sym, reason=flip_reason)
                            if close_ord:
                                did_flip = True
                                closed_rec: Optional[dict[str, Any]] = None
                                if adapter.adapter_id != "paper":
                                    closed_rec = await self._finalize_live_close(
                                        adapter=adapter,
                                        pos=existing,
                                        close_order=close_ord,
                                        fallback_price=quote.last,
                                        exit_reason=flip_reason,
                                    )
                                executed_orders.append(close_ord.model_dump())
                                positions = await adapter.get_positions()
                                if adapter.adapter_id != "paper":
                                    positions = [self._merge_live_position_sidecar(adapter.adapter_id, p) for p in positions]
                                pos_map = {p.symbol: p for p in positions}
                                account = self.apply_drawdown_baseline(await adapter.get_account())
                                self._position_entry_tick.pop(sym, None)
                                self._symbol_cooldown_until.pop(sym, None)
                                flip_detail = f"Closed opposing {existing.side} ({opp_desc or 'signal flip'})"
                                flip_tid = existing.trade_id or (closed_rec or {}).get("parent_trade_id")
                                for s, _, g in win_sigs:
                                    g.append({"gate": "existing_position", "passed": True, "detail": flip_detail})
                                    self._update_signal_audit(
                                        s,
                                        g,
                                        "flipped_exit",
                                        flip_detail,
                                        executed=True,
                                        executed_at=now_iso,
                                        order_id=close_ord.order_id,
                                        trade_id=flip_tid,
                                        confluence_votes=n_votes,
                                    )
                                if flip_tid:
                                    self._record_trade_event_safe(
                                        trade_id=flip_tid,
                                        symbol=sym,
                                        asset_class=quote.asset_class.value,
                                        broker=adapter.adapter_id,
                                        strategy_id=best_signal.strategy_id,
                                        event_type="trend_reversal_exit",
                                        title="Opposing Trend Flip Exit",
                                        detail=flip_detail,
                                        price=quote.last,
                                        qty=existing.qty,
                                        order_id=close_ord.order_id,
                                        signal_id=best_signal.signal_id,
                                    )
                            if not self.autonomy_cfg.auto_reverse_on_trend_flip:
                                continue

                    if not did_flip and self.tick_count < self._symbol_cooldown_until.get(sym, 0):
                        rem = self._symbol_cooldown_until[sym] - self.tick_count
                        reason = f"Post-loss cooldown active ({rem} ticks remaining)"
                        for s, _, g in win_sigs:
                            g.append({"gate": "cooldown", "passed": False, "detail": reason})
                            self._update_signal_audit(s, g, "blocked", reason, confluence_votes=n_votes)
                        continue

                    if not did_flip and self.settings.market_data_mode == "live" and self._last_entry_bar_ts.get(sym) == bars[-1].timestamp:
                        reason = f"Already entered on current live bar ({bars[-1].timestamp})"
                        for s, _, g in win_sigs:
                            g.append({"gate": "same_bar_dedup", "passed": False, "detail": reason})
                            self._update_signal_audit(s, g, "skipped", reason, confluence_votes=n_votes)
                        continue

                    priority = best_eff_conf + 0.08 * max(0, n_votes - 1) + rs_rank * 0.05
                    candidates.append(
                        {
                            "priority": priority,
                            "n_votes": n_votes,
                            "sym": sym,
                            "bars": bars,
                            "quote": quote,
                            "regime": regime,
                            "sent": sent,
                            "signal": best_signal,
                            "win_sigs": win_sigs,
                            "eff_conf": best_eff_conf,
                            "side": desired_side,
                            "is_pyramid": is_pyramid,
                            "pyramid_scale": pyramid_scale,
                            "pyramid_stop": pyramid_stop,
                            "existing_position": existing if is_pyramid else None,
                        }
                    )

                candidates.sort(key=lambda c: c["priority"], reverse=True)
                for cand in candidates:
                    sym = cand["sym"]
                    quote = cand["quote"]
                    regime = cand["regime"]
                    sent = cand["sent"]
                    best_signal = cand["signal"]
                    win_sigs = cand["win_sigs"]
                    best_eff_conf = cand["eff_conf"]
                    desired_side = cand["side"]
                    n_votes = cand["n_votes"]
                    bars = cand["bars"]
                    is_pyramid = bool(cand.get("is_pyramid", False))
                    pyramid_scale = float(cand.get("pyramid_scale", 1.0))
                    pyramid_stop = cand.get("pyramid_stop")
                    existing_pos: Optional[Position] = cand.get("existing_position")

                    if not is_pyramid and len(positions) >= self.settings.max_open_positions:
                        reason = f"Max open positions ({self.settings.max_open_positions}) reached"
                        for s, _, g in win_sigs:
                            g.append({"gate": "max_positions", "passed": False, "detail": reason})
                            self._update_signal_audit(s, g, "blocked", reason, confluence_votes=n_votes)
                        continue

                    side_str = "long" if desired_side == OrderSide.BUY else "short"
                    if not is_pyramid:
                        same_cluster = sum(
                            1 for p in positions if p.asset_class == quote.asset_class and p.side == side_str
                        )
                        if same_cluster >= self.settings.max_correlated_positions:
                            reason = f"Correlated cluster limit ({self.settings.max_correlated_positions} {quote.asset_class.value} {side_str})"
                            for s, _, g in win_sigs:
                                g.append({"gate": "correlated_cluster", "passed": False, "detail": reason})
                                self._update_signal_audit(s, g, "blocked", reason, confluence_votes=n_votes)
                            continue

                    mult = self.market_data.get_contract_multiplier(sym)
                    win_rate, payoff_ratio, perf_mult = (
                        self.advisor.strategy_performance_stats(
                            best_signal.strategy_id,
                            asset_class=quote.asset_class.value,
                            regime=regime,
                        )
                        if self.autonomy_cfg.adaptive_sizing_enabled
                        else (0.55, 1.6, 1.0)
                    )
                    vol_ratio, _, _ = self._compute_bar_dynamics(sym, side_str)
                    sizing = self.risk.size_position(
                        equity=account.equity,
                        entry_price=quote.last,
                        atr=quote.atr,
                        side=desired_side,
                        contract_multiplier=mult,
                        win_rate=win_rate,
                        avg_win_loss_ratio=payoff_ratio,
                        asset_class=quote.asset_class,
                        sentiment_score=sent,
                        vol_ratio=vol_ratio,
                        symbol=sym,
                    )

                    is_fractional = quote.asset_class in {AssetClass.CRYPTO, AssetClass.FOREX} or (
                        quote.asset_class == AssetClass.EQUITY and self.settings.allow_fractional_equities
                    )
                    eff_cap_qty = (
                        sizing.margin_cap_qty
                        if quote.asset_class == AssetClass.FUTURES and sizing.margin_cap_qty is not None
                        else sizing.notional_cap_qty
                    )
                    if not is_fractional and (sizing.atr_qty < 1.0 or eff_cap_qty < 1.0):
                        reason = (
                            f"Whole-contract sizing cap: atr_qty={sizing.atr_qty:.2f}, cap_qty={eff_cap_qty:.2f} < 1.0"
                        )
                        for s, _, g in win_sigs:
                            g.append({"gate": "position_sizing", "passed": False, "detail": reason})
                            self._update_signal_audit(s, g, "blocked", reason, confluence_votes=n_votes)
                        continue

                    vol_mult = 0.65 if regime == "high_vol" else 1.0
                    streak = (
                        self.advisor.strategy_loss_streak(best_signal.strategy_id)
                        if self.autonomy_cfg.loss_streak_breaker
                        else 0
                    )
                    cb_mult = self.advisor.circuit_breaker_multiplier(streak)
                    dd_mult = (
                        0.45
                        if account.drawdown_pct >= 0.035
                        else (0.70 if account.drawdown_pct >= 0.02 else 1.0)
                    ) if self.autonomy_cfg.drawdown_throttle_enabled else 1.0
                    conf_boost = 1.15 if n_votes >= 2 else 1.0

                    adj_qty = sizing.final_qty * vol_mult * min(1.2, perf_mult) * cb_mult * dd_mult * conf_boost
                    if is_pyramid:
                        adj_qty *= pyramid_scale
                    if is_fractional:
                        qty = round_qty_for_asset(sym, quote.asset_class, adj_qty, self.settings.allow_fractional_equities)
                        if qty <= 0.0:
                            qty = round_qty_for_asset(
                                sym,
                                quote.asset_class,
                                sizing.final_qty * (pyramid_scale if is_pyramid else 1.0),
                                self.settings.allow_fractional_equities,
                            ) or sizing.final_qty
                    else:
                        qty_int = int(round(adj_qty))
                        if qty_int < 1:
                            reason = f"Adjusted contract qty {adj_qty:.2f} rounds to < 1"
                            for s, _, g in win_sigs:
                                g.append({"gate": "position_sizing", "passed": False, "detail": reason})
                                self._update_signal_audit(s, g, "blocked", reason, confluence_votes=n_votes)
                            continue
                        qty = float(qty_int)

                    min_qty_ok, min_qty_reason = validate_min_order_qty(sym, quote.asset_class, qty)
                    if not min_qty_ok:
                        for s, _, g in win_sigs:
                            g.append({"gate": "asset_class_guard", "passed": False, "detail": min_qty_reason})
                            self._update_signal_audit(s, g, "blocked", min_qty_reason, confluence_votes=n_votes)
                        continue

                    notional = qty * quote.last * mult
                    min_notional = min(self.settings.min_order_notional, max(1.0, account.equity * 0.02))
                    if notional < min_notional:
                        reason = f"Order notional ${notional:.2f} < minimum ${min_notional:.2f}"
                        for s, _, g in win_sigs:
                            g.append({"gate": "position_sizing", "passed": False, "detail": reason})
                            self._update_signal_audit(s, g, "blocked", reason, confluence_votes=n_votes)
                        continue

                    raw_sl = sizing.stop_loss
                    if best_signal.stop_loss is not None:
                        raw_sl = (
                            min(float(best_signal.stop_loss), float(sizing.stop_loss))
                            if desired_side == OrderSide.BUY
                            else max(float(best_signal.stop_loss), float(sizing.stop_loss))
                        ) if self.settings.dynamic_stops_enabled else float(best_signal.stop_loss)
                    if is_pyramid and pyramid_stop is not None:
                        if desired_side == OrderSide.BUY:
                            raw_sl = max(float(raw_sl), float(pyramid_stop))
                        else:
                            raw_sl = min(float(raw_sl), float(pyramid_stop))
                    raw_tp = best_signal.take_profit or sizing.take_profit
                    stop_px = round_price_for_asset(sym, quote.asset_class, raw_sl)
                    tp_px = round_price_for_asset(sym, quote.asset_class, raw_tp)
                    unit_risk = abs(quote.last - stop_px)
                    trade_heat = unit_risk * qty * mult

                    if not is_pyramid and self.autonomy_cfg.correlation_guard_enabled and self.settings.correlation_guard_enabled:
                        corr_bars = dict(bars_by_sym)
                        for p in positions:
                            if p.symbol not in corr_bars:
                                corr_bars[p.symbol] = self.market_data.get_bars(p.symbol, limit=120)
                        max_corr_thr = (
                            self.settings.max_pairwise_correlation
                            if abs(self.autonomy_cfg.max_pairwise_correlation - 0.80) < 1e-6
                            else self.autonomy_cfg.max_pairwise_correlation
                        )
                        corr_res = check_correlation_guard(
                            candidate_symbol=sym,
                            candidate_side=side_str,
                            candidate_risk_usd=trade_heat,
                            open_positions=positions,
                            bars_by_symbol=corr_bars,
                            equity=account.equity,
                            max_pairwise_corr=float(max_corr_thr),
                            max_correlated_positions=self.settings.max_correlated_positions,
                            max_portfolio_heat_pct=self.settings.max_portfolio_heat_pct,
                        )
                        if not corr_res["allowed"]:
                            for s, _, g in win_sigs:
                                g.append({"gate": "correlation_risk", "passed": False, "detail": corr_res["reason"]})
                                self._update_signal_audit(s, g, "blocked", corr_res["reason"], confluence_votes=n_votes)
                            continue
                        for _, _, g in win_sigs:
                            g.append(
                                {
                                    "gate": "correlation_risk",
                                    "passed": True,
                                    "detail": f"Max signed corr {corr_res['max_corr']:.2f}, corr-adj heat ${corr_res['corr_adjusted_heat_usd']:.2f}",
                                }
                            )

                    comp = self.compliance.check_order_compliance(
                        symbol=sym,
                        asset_class=quote.asset_class,
                        side=desired_side,
                        order_notional=notional,
                        account=account,
                        positions=positions,
                        broker_id=adapter.adapter_id,
                        enforce_equity_session=(False if not self.autonomy_cfg.equity_session_guard else None),
                    )
                    if not comp.allowed:
                        for s, _, g in win_sigs:
                            g.append({"gate": "compliance_check", "passed": False, "detail": comp.reason})
                            self._update_signal_audit(s, g, "blocked", comp.reason, confluence_votes=n_votes)
                        continue
                    for _, _, g in win_sigs:
                        g.append({"gate": "compliance_check", "passed": True, "detail": comp.reason})

                    if self.autonomy_cfg.portfolio_heat_guard and account.equity > 0:
                        open_heat = self.risk.compute_portfolio_heat(positions)
                        if (open_heat + trade_heat) > account.equity * self.settings.max_portfolio_heat_pct * 1.05:
                            reason = f"Portfolio heat ${(open_heat + trade_heat):.2f} exceeds {self.settings.max_portfolio_heat_pct:.1%} limit"
                            for s, _, g in win_sigs:
                                g.append({"gate": "portfolio_heat", "passed": False, "detail": reason})
                                self._update_signal_audit(s, g, "blocked", reason, confluence_votes=n_votes)
                            continue

                    req_margin = None
                    if quote.asset_class == AssetClass.FUTURES:
                        fspec = get_futures_spec(sym)
                        per_ct = (
                            (fspec.intraday_margin if self.settings.futures_intraday_only_under_overnight else fspec.overnight_margin)
                            if fspec
                            else 250.0
                        )
                        req_margin = qty * per_ct

                    check = self.risk.check_pre_trade_risk(
                        account=account,
                        positions=positions,
                        order_notional=notional,
                        side=desired_side,
                        symbol=sym,
                        kill_switch_active=self.kill_switch_active,
                        sentiment_score=sent,
                        enforce_symbol_cap=(quote.asset_class != AssetClass.FUTURES),
                        asset_class=quote.asset_class,
                        required_margin=req_margin,
                    )
                    if not check.allowed:
                        for s, _, g in win_sigs:
                            g.append({"gate": "pre_trade_risk", "passed": False, "detail": check.reason})
                            self._update_signal_audit(s, g, "blocked", check.reason, confluence_votes=n_votes)
                        continue
                    for _, _, g in win_sigs:
                        g.append({"gate": "pre_trade_risk", "passed": True, "detail": "Pre-trade risk & heat approved"})

                    is_options_route = (
                        (
                            not is_pyramid
                            and best_signal.strategy_id == "options_vol_surface"
                            and self.settings.options_auto_trade_contracts
                            and quote.asset_class == AssetClass.EQUITY
                        )
                        or quote.asset_class == AssetClass.OPTIONS
                    )
                    is_maker = bool(quote.asset_class == AssetClass.CRYPTO and self.settings.crypto_prefer_maker_limit)

                    if self.autonomy_cfg.cost_vs_edge_guard and not is_options_route:
                        tp1_px = tp_px
                        if self.settings.partial_tp_r > 0.0 and unit_risk > 0.0:
                            cand_tp1 = (
                                quote.last + unit_risk * self.settings.partial_tp_r
                                if desired_side == OrderSide.BUY
                                else max(0.0001, quote.last - unit_risk * self.settings.partial_tp_r)
                            )
                            if (desired_side == OrderSide.BUY and cand_tp1 < tp_px) or (
                                desired_side == OrderSide.SELL and cand_tp1 > tp_px
                            ):
                                tp1_px = round_price_for_asset(sym, quote.asset_class, cand_tp1)
                        hist_slip = self.executor.historical_slippage_bps(sym, adapter.adapter_id)
                        cost_res = evaluate_cost_vs_edge(
                            symbol=sym,
                            asset_class=quote.asset_class,
                            side=desired_side,
                            quote=quote,
                            stop_px=stop_px,
                            tp1_px=tp1_px,
                            qty=qty,
                            contract_multiplier=mult,
                            settings=self.settings,
                            historical_slippage_bps=hist_slip,
                            is_maker=is_maker,
                        )
                        if not cost_res["allowed"]:
                            for s, _, g in win_sigs:
                                g.append({"gate": "cost_vs_edge", "passed": False, "detail": cost_res["reason"]})
                                self._update_signal_audit(s, g, "blocked", cost_res["reason"], confluence_votes=n_votes)
                            continue
                        for _, _, g in win_sigs:
                            g.append({"gate": "cost_vs_edge", "passed": True, "detail": cost_res["reason"]})

                    if self.autonomy_cfg.ai_catalyst_veto_enabled or self.settings.ai_catalyst_veto_enabled:
                        news_items = self.sentiment.list_items(symbol=sym, limit=6)
                        headlines = [it.headline for it in news_items if getattr(it, "headline", None)]
                        veto_res = await self.ai_veto.evaluate(
                            symbol=sym,
                            side=desired_side.value,
                            headlines=headlines,
                            enabled=True,
                        )
                        if veto_res.get("veto"):
                            reason = f"AI catalyst veto: {veto_res.get('reason') or 'adverse catalyst risk'}"
                            for s, _, g in win_sigs:
                                g.append({"gate": "ai_catalyst_veto", "passed": False, "detail": reason})
                                self._update_signal_audit(s, g, "blocked", reason, confluence_votes=n_votes)
                            continue
                        ai_scale = float(veto_res.get("size_scale", 1.0) or 1.0)
                        if abs(ai_scale - 1.0) > 1e-4:
                            scaled_raw = qty * ai_scale
                            if is_fractional:
                                scaled_qty = round_qty_for_asset(sym, quote.asset_class, scaled_raw, self.settings.allow_fractional_equities)
                                if scaled_qty > 0.0:
                                    qty = scaled_qty
                            else:
                                scaled_int = int(round(scaled_raw))
                                if scaled_int >= 1:
                                    qty = float(scaled_int)
                            notional = qty * quote.last * mult
                            trade_heat = unit_risk * qty * mult
                        for _, _, g in win_sigs:
                            g.append(
                                {
                                    "gate": "ai_catalyst_veto",
                                    "passed": True,
                                    "detail": f"{veto_res.get('reason', 'approved')} (scale {ai_scale:.2f}x)",
                                }
                            )

                    trade_id = (
                        existing_pos.trade_id
                        if (is_pyramid and existing_pos is not None and existing_pos.trade_id)
                        else f"tr-{uuid.uuid4().hex[:12]}"
                    )

                    # Options real contract / vertical spread auto-routing when enabled
                    if (
                        not is_pyramid
                        and best_signal.strategy_id == "options_vol_surface"
                        and self.settings.options_auto_trade_contracts
                        and quote.asset_class == AssetClass.EQUITY
                    ):
                        chain_data = await fetch_live_option_chain(
                            sym,
                            self.market_data,
                            dte_days=float((self.settings.options_min_dte + self.settings.options_max_dte) // 2),
                            adapters=self.adapters,
                        )
                        opt_sel = select_option_trade(
                            symbol=sym,
                            side=desired_side.value,
                            equity=account.equity,
                            risk_dollars=sizing.risk_dollars,
                            chain_data=chain_data,
                            settings=self.settings,
                        )
                        if not opt_sel["selected"]:
                            for s, _, g in win_sigs:
                                g.append({"gate": "asset_class_guard", "passed": False, "detail": opt_sel["reason"]})
                                self._update_signal_audit(s, g, "blocked", opt_sel["reason"], confluence_votes=n_votes)
                            continue
                        if opt_sel["structure"] == "vertical_debit_spread":
                            leg_reqs = [
                                OrderRequest(
                                    symbol=leg["occ_symbol"],
                                    side=OrderSide(leg["side"]),
                                    qty=float(leg["qty"]),
                                    order_type=OrderType.LIMIT,
                                    limit_price=float(leg["limit_price"]),
                                    asset_class=AssetClass.OPTIONS,
                                    broker=adapter.adapter_id,
                                    strategy_id=best_signal.strategy_id,
                                    trade_id=trade_id,
                                    signal_id=best_signal.signal_id,
                                    stop_loss=opt_sel["stop_loss"] if leg["side"] == "buy" else None,
                                    take_profit=opt_sel["take_profit"] if leg["side"] == "buy" else None,
                                    meta={"reason": opt_sel["reason"], "structure": "vertical_debit_spread", "iv": chain_data.get("atm_iv")},
                                )
                                for leg in opt_sel["legs"]
                            ]
                            opt_orders = await adapter.place_multi_leg_order(leg_reqs, limit_price=opt_sel["limit_price"], meta={"trade_id": trade_id})
                            order = opt_orders[0]
                            for o in opt_orders:
                                executed_orders.append(o.model_dump())
                        else:
                            occ_req = OrderRequest(
                                symbol=opt_sel["occ_symbol"],
                                side=OrderSide.BUY,
                                qty=float(opt_sel["qty"]),
                                order_type=OrderType.LIMIT,
                                limit_price=float(opt_sel["limit_price"]),
                                asset_class=AssetClass.OPTIONS,
                                broker=adapter.adapter_id,
                                strategy_id=best_signal.strategy_id,
                                trade_id=trade_id,
                                signal_id=best_signal.signal_id,
                                stop_loss=float(opt_sel["stop_loss"]),
                                take_profit=float(opt_sel["take_profit"]),
                                meta={"reason": opt_sel["reason"], "iv": opt_sel.get("iv")},
                            )
                            order = await adapter.place_order(occ_req)
                            executed_orders.append(order.model_dump())

                        self._position_entry_tick[opt_sel["occ_symbol"]] = self.tick_count
                        self._last_entry_bar_ts[sym] = bars[-1].timestamp
                        positions = await adapter.get_positions()
                        pos_map = {p.symbol: p for p in positions}
                        account = self.apply_drawdown_baseline(await adapter.get_account())

                        exec_detail = f"Options {opt_sel['structure']}: {opt_sel['reason']}"
                        for s, _, g in win_sigs:
                            g.append({"gate": "broker_execution", "passed": True, "detail": exec_detail})
                            self._update_signal_audit(
                                s,
                                g,
                                "executed",
                                exec_detail,
                                executed=True,
                                executed_at=now_iso,
                                order_id=order.order_id,
                                trade_id=trade_id,
                                confluence_votes=n_votes,
                            )
                        self._record_trade_event_safe(
                            trade_id=trade_id,
                            symbol=opt_sel["occ_symbol"],
                            asset_class="options",
                            broker=adapter.adapter_id,
                            strategy_id=best_signal.strategy_id,
                            event_type="signal_generated",
                            title=f"Options Signal: {best_signal.strategy_id}",
                            detail=best_signal.reason,
                            price=opt_sel["limit_price"],
                            signal_id=best_signal.signal_id,
                            timestamp=best_signal.timestamp,
                        )
                        self._record_trade_event_safe(
                            trade_id=trade_id,
                            symbol=opt_sel["occ_symbol"],
                            asset_class="options",
                            broker=adapter.adapter_id,
                            strategy_id=best_signal.strategy_id,
                            event_type="order_filled",
                            title=f"Options Order Executed ({opt_sel['structure']})",
                            detail=exec_detail,
                            price=opt_sel["limit_price"],
                            qty=float(opt_sel["qty"]),
                            stop_loss=float(opt_sel["stop_loss"]),
                            take_profit=float(opt_sel["take_profit"]),
                            stop_mode="initial",
                            order_id=order.order_id,
                            signal_id=best_signal.signal_id,
                        )
                        continue

                    order_type = OrderType.MARKET
                    limit_px: Optional[float] = None
                    order_meta: dict[str, Any] = {
                        "reason": f"{best_signal.reason} [{regime}]",
                        "confidence": round(best_eff_conf, 3),
                        "trade_id": trade_id,
                    }
                    if is_pyramid:
                        order_meta["pyramid_add"] = True
                    if quote.asset_class == AssetClass.CRYPTO and self.settings.crypto_prefer_maker_limit:
                        order_meta["post_only"] = True
                        if adapter.adapter_id != "paper":
                            order_type = OrderType.LIMIT
                            limit_px = round_price_for_asset(sym, AssetClass.CRYPTO, quote.bid if desired_side == OrderSide.BUY else quote.ask)

                    req = OrderRequest(
                        symbol=sym,
                        side=desired_side,
                        qty=qty,
                        order_type=order_type,
                        limit_price=limit_px,
                        asset_class=quote.asset_class,
                        broker=adapter.adapter_id,
                        strategy_id=best_signal.strategy_id,
                        trade_id=trade_id,
                        signal_id=best_signal.signal_id,
                        stop_loss=stop_px,
                        take_profit=tp_px,
                        meta=order_meta,
                    )
                    use_smart_exec = bool(self.autonomy_cfg.smart_limit_execution and self.settings.smart_limit_execution)
                    order = await self.executor.execute_entry(
                        adapter,
                        req,
                        quote,
                        smart_limit=use_smart_exec,
                    )
                    if adapter.adapter_id != "paper":
                        if is_pyramid and existing_pos is not None:
                            new_total_qty = round(existing_pos.qty + qty, 6)
                            fill_p = order.avg_fill_price or quote.last
                            new_avg_px = round(
                                (existing_pos.avg_entry_price * existing_pos.qty + fill_p * qty) / max(new_total_qty, 1e-9),
                                4,
                            )
                            mono_sl = existing_pos.stop_loss
                            if stop_px is not None:
                                if mono_sl is None:
                                    mono_sl = stop_px
                                elif side_str == "long":
                                    mono_sl = max(mono_sl, stop_px)
                                else:
                                    mono_sl = min(mono_sl, stop_px)
                            stop_oid = existing_pos.broker_stop_order_id
                            if mono_sl is not None:
                                try:
                                    stop_oid = await adapter.sync_stop_order(
                                        sym,
                                        side_str,
                                        new_total_qty,
                                        mono_sl,
                                        existing_order_id=existing_pos.broker_stop_order_id,
                                        asset_class=quote.asset_class,
                                    )
                                except Exception:
                                    pass
                            self.db.save_position(
                                existing_pos.model_copy(
                                    update={
                                        "qty": new_total_qty,
                                        "avg_entry_price": new_avg_px,
                                        "market_price": quote.last,
                                        "stop_loss": mono_sl,
                                        "take_profit": tp_px or existing_pos.take_profit,
                                        "pyramid_count": int(getattr(existing_pos, "pyramid_count", 0) or 0) + 1,
                                        "broker_stop_order_id": stop_oid,
                                        "updated_at": now_iso,
                                    }
                                )
                            )
                        elif stop_px is not None:
                            try:
                                stop_oid = await adapter.sync_stop_order(
                                    sym,
                                    side_str,
                                    qty,
                                    stop_px,
                                    asset_class=quote.asset_class,
                                )
                            except Exception:
                                stop_oid = None
                            self.db.save_position(
                                Position(
                                    symbol=sym,
                                    asset_class=quote.asset_class,
                                    broker=adapter.adapter_id,
                                    qty=qty,
                                    side=side_str,
                                    avg_entry_price=order.avg_fill_price or quote.last,
                                    market_price=quote.last,
                                    contract_multiplier=mult,
                                    stop_loss=stop_px,
                                    take_profit=tp_px,
                                    initial_risk_per_unit=unit_risk,
                                    high_water_mark=quote.last,
                                    low_water_mark=quote.last,
                                    stop_mode="initial",
                                    strategy_id=best_signal.strategy_id,
                                    trade_id=trade_id,
                                    broker_stop_order_id=stop_oid,
                                    pyramid_count=0,
                                    signal_price=float(quote.last),
                                    opened_at=now_iso,
                                    updated_at=now_iso,
                                )
                            )

                    executed_orders.append(order.model_dump())
                    if not is_pyramid:
                        self._position_entry_tick[sym] = self.tick_count
                    self._last_entry_bar_ts[sym] = bars[-1].timestamp
                    positions = await adapter.get_positions()
                    if adapter.adapter_id != "paper":
                        positions = [self._merge_live_position_sidecar(adapter.adapter_id, p) for p in positions]
                    pos_map = {p.symbol: p for p in positions}
                    account = self.apply_drawdown_baseline(await adapter.get_account())

                    actual_trade_id = order.trade_id or trade_id
                    fill_px = order.avg_fill_price or quote.last
                    exec_reason = f"Executed {desired_side.value.upper()} {qty} @ {fill_px:.4f} (SL {stop_px}, TP {tp_px})"
                    for s, _, g in win_sigs:
                        g.append({"gate": "broker_execution", "passed": True, "detail": exec_reason})
                        self._update_signal_audit(
                            s,
                            g,
                            "executed",
                            exec_reason,
                            executed=True,
                            executed_at=now_iso,
                            order_id=order.order_id,
                            trade_id=actual_trade_id,
                            confluence_votes=n_votes,
                        )

                    self._record_trade_event_safe(
                        trade_id=actual_trade_id,
                        symbol=sym,
                        asset_class=quote.asset_class.value,
                        broker=adapter.adapter_id,
                        strategy_id=best_signal.strategy_id,
                        event_type="signal_generated",
                        title=f"Signal Triggered ({best_signal.strategy_id})",
                        detail=best_signal.reason,
                        price=best_signal.price,
                        stop_loss=stop_px,
                        take_profit=tp_px,
                        signal_id=best_signal.signal_id,
                        timestamp=best_signal.timestamp,
                    )
                    self._record_trade_event_safe(
                        trade_id=actual_trade_id,
                        symbol=sym,
                        asset_class=quote.asset_class.value,
                        broker=adapter.adapter_id,
                        strategy_id=best_signal.strategy_id,
                        event_type="risk_approved",
                        title="Risk & Sizing Approved",
                        detail=f"Sized {qty} {sym} | Heat +${trade_heat:.2f} | Conf {best_eff_conf:.2f} [{regime}]",
                        price=quote.last,
                        qty=qty,
                        stop_loss=stop_px,
                        take_profit=tp_px,
                        stop_mode="initial",
                        signal_id=best_signal.signal_id,
                    )
                    self._record_trade_event_safe(
                        trade_id=actual_trade_id,
                        symbol=sym,
                        asset_class=quote.asset_class.value,
                        broker=adapter.adapter_id,
                        strategy_id=best_signal.strategy_id,
                        event_type="order_filled" if order.status == OrderStatus.FILLED else "order_submitted",
                        title=f"{desired_side.value.upper()} {qty} {sym} ({order.status.value})",
                        detail=exec_reason,
                        price=fill_px,
                        qty=qty,
                        stop_loss=stop_px,
                        take_profit=tp_px,
                        stop_mode="initial",
                        r_multiple=0.0,
                        order_id=order.order_id,
                        signal_id=best_signal.signal_id,
                    )
                    if is_pyramid and existing_pos is not None and order.trade_id == existing_pos.trade_id:
                        self._record_trade_event_safe(
                            trade_id=existing_pos.trade_id,
                            symbol=sym,
                            asset_class=quote.asset_class.value,
                            broker=adapter.adapter_id,
                            strategy_id=best_signal.strategy_id,
                            event_type="pyramid_added",
                            title=f"Pyramid Scale-In ({desired_side.value.upper()} +{qty} {sym})",
                            detail=f"Added {qty} @ {fill_px:.4f} | Stop {stop_px}",
                            price=fill_px,
                            qty=qty,
                            stop_loss=stop_px,
                            take_profit=tp_px,
                            stop_mode="pyramid_trail",
                            order_id=order.order_id,
                            signal_id=best_signal.signal_id,
                        )

            # 5) Persist equity point & check scheduled strategy review
            account = self.apply_drawdown_baseline(await adapter.get_account())
            positions = await adapter.get_positions()
            self.db.append_equity_point(
                timestamp=now_iso,
                broker=adapter.adapter_id,
                equity=account.equity,
                cash=account.cash,
                unrealized_pnl=account.unrealized_pnl,
                realized_pnl=account.realized_pnl,
                drawdown_pct=account.drawdown_pct,
            )

            next_rev = self._next_strategy_review_dt()
            if (
                next_rev is not None
                and self.settings.review_schedule_enabled
                and datetime.now(timezone.utc) >= next_rev
            ):
                try:
                    await self.run_strategy_review(
                        window_days=30,
                        auto_apply=self.settings.review_auto_apply,
                        notify=True,
                    )
                except Exception as exc:
                    logger.warning("Scheduled strategy review failed: %s", exc)

            frame = await self.snapshot_payload(
                extra={
                    "event": "tick",
                    "risk_exits": risk_exits,
                    "new_signals": [s.model_dump() for s in emitted_signals],
                    "new_orders": executed_orders,
                }
            )
            await self.ws_hub.broadcast(frame)
            return frame

    async def scan_signals_now(self) -> dict[str, Any]:
        """Evaluate all enabled strategies on current watchlist bars with read-only gate diagnostics."""
        adapter = self.adapters.get()
        try:
            account = self.apply_drawdown_baseline(await adapter.get_account())
            positions = await adapter.get_positions()
        except Exception:
            adapter = self.adapters.paper
            account = self.apply_drawdown_baseline(await adapter.get_account())
            positions = await adapter.get_positions()

        target_cat = "paper" if self.trading_mode == "paper" else "live"
        wls = self.db.list_watchlists(category=target_cat)
        wl_symbols: list[str] = []
        for wl in wls:
            for sym in wl.get("symbols", []):
                if sym not in wl_symbols:
                    wl_symbols.append(sym)
        active_symbols = wl_symbols or ["SPY", "QQQ", "NVDA", "AMD", "BTC-USD", "ETH-USD", "MES"]
        self.sentiment.register_symbols(active_symbols)
        bars_by_sym = {s: self.market_data.get_bars(s, limit=120) for s in active_symbols}
        macro_eq = compute_macro_regime(bars_by_sym, "equity")
        macro_crypto = compute_macro_regime(bars_by_sym, "crypto")
        rs_map = rank_relative_strength(bars_by_sym, active_symbols)
        htf_tf = higher_timeframe_for(self.market_data.bar_timeframe)
        mtf_enabled = bool(self.autonomy_cfg.mtf_alignment_enabled and self.settings.mtf_alignment_enabled)
        mtf_strict = bool(self.autonomy_cfg.mtf_strict_filter or self.settings.mtf_strict_filter)

        scanned: list[dict[str, Any]] = []
        pos_map = {p.symbol: p for p in positions}

        for sym in active_symbols:
            bars = bars_by_sym.get(sym) or self.market_data.get_bars(sym, limit=120)
            quote = self.market_data.get_quote(sym)
            if not bars or not quote:
                continue
            regime = str(detect_market_regime(bars)["regime"])
            htf_bars = self.market_data.get_bars(sym, limit=80, timeframe=htf_tf)
            mtf_info = analyze_mtf_context(sym, bars, htf_bars, htf_tf)
            macro_info = macro_crypto if quote.asset_class == AssetClass.CRYPTO else macro_eq
            rs_rank = float(rs_map.get(sym, {}).get("rs_rank", 0.5))

            bench_sym = self.market_data.get_pair_benchmark(sym)
            ctx: dict[str, Any] = {
                "htf_timeframe": htf_tf,
                "htf_bars": htf_bars,
                "htf_trend": mtf_info["htf_trend"],
                "macro_regime": macro_info,
                "rs_rank": rs_rank,
            }
            if bench_sym:
                ctx["benchmark_symbol"] = bench_sym
                ctx["benchmark_bars"] = self.market_data.get_bars(bench_sym, limit=120)
            sent = self.sentiment.get_symbol_sentiment(sym)

            for sid, strat in list(self.strategies._strategies.items()):
                if not getattr(strat, "enabled", True):
                    continue
                if quote.asset_class not in strat.supported_assets:
                    continue
                sig = strat.evaluate(sym, bars, context=ctx)
                if sig.action == SignalAction.HOLD:
                    continue
                w_reg = regime_weight(sid, regime, enabled=self.autonomy_cfg.regime_filter_enabled)
                _, _, perf_mult = self.advisor.strategy_performance_stats(
                    sid,
                    asset_class=quote.asset_class.value,
                    regime=regime,
                )
                alignment = evaluate_mtf_macro_alignment(
                    side=sig.action.value,
                    mtf_info=mtf_info,
                    macro_info=macro_info,
                    enabled=mtf_enabled,
                    strict=mtf_strict,
                )
                eff_conf = min(0.99, sig.confidence * w_reg * max(0.65, perf_mult) * float(alignment["weight"]))
                sig.asset_class = quote.asset_class.value
                sig.regime = regime
                sig.effective_confidence = round(eff_conf, 4)
                sig.broker = adapter.adapter_id
                sig.mode = self.trading_mode
                sig.metadata = {
                    **(sig.metadata or {}),
                    "htf_timeframe": mtf_info["htf_timeframe"],
                    "htf_trend": mtf_info["htf_trend"],
                    "htf_adx": mtf_info["htf_adx"],
                    "aligned_long": mtf_info["aligned_long"],
                    "aligned_short": mtf_info["aligned_short"],
                    "macro_bias": macro_info.get("bias", "neutral"),
                    "rs_rank": rs_rank,
                }

                req_conf = self.autonomy_cfg.min_confidence + (0.06 if regime == "high_vol" else 0.0)
                desired_side = OrderSide.BUY if sig.action == SignalAction.BUY else OrderSide.SELL
                gates: list[dict[str, Any]] = [
                    {"gate": "regime_filter", "passed": w_reg >= 0.70, "detail": f"Regime {regime}, weight {w_reg:.2f}"},
                    {
                        "gate": "mtf_macro_alignment",
                        "passed": bool(alignment["allowed"]),
                        "detail": f"{alignment['detail']} (weight {float(alignment['weight']):.2f})",
                    },
                    {"gate": "min_confidence", "passed": eff_conf >= req_conf, "detail": f"{eff_conf:.2f} vs {req_conf:.2f}"},
                ]
                status = "simulated_ready"
                reason = "Ready for execution when autonomous loop ticks"

                if not alignment["allowed"]:
                    status = "blocked"
                    reason = str(alignment["detail"])
                elif eff_conf < req_conf:
                    status = "blocked"
                    reason = f"Confidence {eff_conf:.2f} < min_confidence {req_conf:.2f}"
                elif sym in pos_map:
                    existing = pos_map[sym]
                    side_str = "long" if desired_side == OrderSide.BUY else "short"
                    same_dir = (existing.side == "long" and desired_side == OrderSide.BUY) or (
                        existing.side == "short" and desired_side == OrderSide.SELL
                    )
                    pyr_ok = False
                    if same_dir and self.autonomy_cfg.pyramiding_enabled and self.settings.pyramiding_enabled:
                        max_adds = min(int(self.autonomy_cfg.max_pyramid_adds), int(self.settings.max_pyramid_adds))
                        if max_adds > 0:
                            pyr = evaluate_pyramid_opportunity(
                                existing,
                                quote.last,
                                quote.atr,
                                side_str,
                                max_pyramid_adds=max_adds,
                            )
                            if pyr.get("allowed"):
                                pyr_ok = True
                                gates.append({"gate": "pyramid_entry", "passed": True, "detail": str(pyr.get("reason") or "Pyramid approved")})
                    if not pyr_ok:
                        status = "skipped"
                        reason = f"Position already open on {sym}"
                        gates.append({"gate": "existing_position", "passed": False, "detail": reason})
                    else:
                        mult = self.market_data.get_contract_multiplier(sym)
                        sz = self.risk.size_position(
                            equity=account.equity,
                            entry_price=quote.last,
                            atr=quote.atr,
                            side=desired_side,
                            contract_multiplier=mult,
                            asset_class=quote.asset_class,
                            sentiment_score=sent,
                            symbol=sym,
                        )
                        comp = self.compliance.check_order_compliance(
                            symbol=sym,
                            asset_class=quote.asset_class,
                            side=desired_side,
                            order_notional=sz.final_qty * quote.last * mult,
                            account=account,
                            positions=positions,
                            broker_id=adapter.adapter_id,
                            enforce_equity_session=(False if not self.autonomy_cfg.equity_session_guard else None),
                        )
                        gates.append({"gate": "compliance_check", "passed": comp.allowed, "detail": comp.reason})
                        if not comp.allowed:
                            status = "blocked"
                            reason = comp.reason
                else:
                    mult = self.market_data.get_contract_multiplier(sym)
                    sz = self.risk.size_position(
                        equity=account.equity,
                        entry_price=quote.last,
                        atr=quote.atr,
                        side=desired_side,
                        contract_multiplier=mult,
                        asset_class=quote.asset_class,
                        sentiment_score=sent,
                        symbol=sym,
                    )
                    comp = self.compliance.check_order_compliance(
                        symbol=sym,
                        asset_class=quote.asset_class,
                        side=desired_side,
                        order_notional=sz.final_qty * quote.last * mult,
                        account=account,
                        positions=positions,
                        broker_id=adapter.adapter_id,
                        enforce_equity_session=(False if not self.autonomy_cfg.equity_session_guard else None),
                    )
                    gates.append({"gate": "compliance_check", "passed": comp.allowed, "detail": comp.reason})
                    if not comp.allowed:
                        status = "blocked"
                        reason = comp.reason

                sig.status = status
                sig.decision_reason = reason
                sig.decision_gates = gates
                self.db.save_signal(sig)
                scanned.append(sig.model_dump())

        return {"signals": scanned, "stats": self.db.signal_stats()}

    async def intelligence_snapshot(self) -> dict[str, Any]:
        """Return unified MTF, macro regime, RS, correlation, streaming, execution, and shadow recovery telemetry."""
        syms = self.market_data.symbols()
        bars_by_sym = {s: self.market_data.get_bars(s, limit=120) for s in syms}
        macro_eq = compute_macro_regime(bars_by_sym, "equity")
        macro_crypto = compute_macro_regime(bars_by_sym, "crypto")
        self._last_macro_regime = {"equity": macro_eq, "crypto": macro_crypto}

        rs_map = rank_relative_strength(bars_by_sym, syms)
        self._last_rs_map = rs_map

        htf_tf = higher_timeframe_for(self.market_data.bar_timeframe)
        max_age_ms = float(self.settings.max_quote_age_sec) * 1000.0
        symbols_out: list[dict[str, Any]] = []
        for sym in syms:
            bars = bars_by_sym.get(sym, [])
            quote = self.market_data.get_quote(sym)
            reg_info = detect_market_regime(bars)
            self._symbol_regimes[sym] = reg_info
            htf_bars = self.market_data.get_bars(sym, limit=80, timeframe=htf_tf)
            mtf_info = analyze_mtf_context(sym, bars, htf_bars, htf_tf)
            self._last_mtf_map[sym] = mtf_info
            rs_info = rs_map.get(sym, {})
            raw_age_ms = self.market_data.quote_age_ms(sym)
            age_ms = round(raw_age_ms, 2) if math.isfinite(raw_age_ms) else 999_999.0
            is_stale = bool(
                quote is not None
                and quote.is_live
                and self.settings.max_quote_age_sec > 0
                and raw_age_ms > max_age_ms
            )
            symbols_out.append(
                {
                    "symbol": sym,
                    "asset_class": (
                        quote.asset_class.value
                        if quote is not None
                        else self.market_data.get_asset_class(sym).value
                    ),
                    "regime": str(reg_info.get("regime", "unknown")),
                    "adx": float(reg_info.get("adx", 0.0)),
                    "htf_timeframe": str(mtf_info.get("htf_timeframe", htf_tf)),
                    "htf_trend": str(mtf_info.get("htf_trend", "neutral")),
                    "htf_adx": float(mtf_info.get("htf_adx", 0.0)),
                    "aligned_long": bool(mtf_info.get("aligned_long", False)),
                    "aligned_short": bool(mtf_info.get("aligned_short", False)),
                    "rs_rank": float(rs_info.get("rs_rank", 0.5)),
                    "ret_20_pct": float(rs_info.get("ret_20_pct", 0.0)),
                    "quote_age_ms": age_ms,
                    "is_stale": is_stale,
                    "data_source": quote.data_source if quote is not None else "unknown",
                }
            )

        corr_matrix = compute_correlation_matrix(bars_by_sym, syms, window=60)
        self._last_corr_matrix = corr_matrix

        all_trades = self.db.list_trade_journal(limit=1000)
        overall_attr = compute_attribution(all_trades)["overall"]

        return {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "macro": {"equity": macro_eq, "crypto": macro_crypto},
            "symbols": symbols_out,
            "correlation": corr_matrix,
            "streams": self.streams.status(),
            "execution": {
                "smart_limit_execution": bool(
                    self.autonomy_cfg.smart_limit_execution and self.settings.smart_limit_execution
                ),
                "cost_edge_max_pct": float(self.settings.cost_edge_max_pct),
                "avg_slippage_bps": overall_attr["avg_slippage_bps"],
                "avg_mae_r": overall_attr["avg_mae_r"],
                "avg_mfe_r": overall_attr["avg_mfe_r"],
                "capture_efficiency": overall_attr["capture_efficiency"],
            },
            "contextual_matrix": self.advisor.contextual_performance_matrix(),
            "shadow_recovery": self.shadow.recovery_summary(),
            "active_blackouts": self.db.list_blackout_windows(active_only=True),
        }

    async def get_trade_timeline(self, trade_id: str) -> Optional[dict[str, Any]]:
        """Assemble chronological events, linked signals, and price bars for a given trade_id."""
        summary = self.db.get_trade_summary(trade_id)
        events = [e.model_dump() for e in self.db.list_trade_events(trade_id)]
        signals = [s.model_dump() for s in self.db.list_signals_for_trade(trade_id)]
        if summary is None and not events:
            return None
        sym = str((summary or {}).get("symbol") or events[0]["symbol"]).upper()
        bars_all = self.db.list_market_bars(sym, "1h", limit=240)
        if not bars_all:
            bars_all = self.market_data.get_bars(sym, limit=240)
        bars_out = [b.model_dump() for b in bars_all[-120:]]
        return {
            "trade": summary,
            "events": events,
            "signals": signals,
            "bars": bars_out,
        }

    async def snapshot_payload(self, extra: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        adapter = self.adapters.get()
        try:
            account = self.apply_drawdown_baseline(await adapter.get_account())
            positions = await adapter.get_positions()
            orders = await adapter.get_orders(limit=40)
            fills = await adapter.get_fills(limit=40)
        except Exception:
            account = self.apply_drawdown_baseline(await self.adapters.paper.get_account())
            positions = await self.adapters.paper.get_positions()
            orders = await self.adapters.paper.get_orders(limit=40)
            fills = await self.adapters.paper.get_fills(limit=40)

        payload: dict[str, Any] = {
            "type": "snapshot",
            "status": self.status().model_dump(),
            "account": account.model_dump(),
            "quotes": [q.model_dump() for q in self.market_data.list_quotes()],
            "positions": [p.model_dump() for p in positions],
            "orders": [o.model_dump() for o in orders],
            "fills": [f.model_dump() for f in fills],
            "equity_curve": self.db.list_equity_curve(limit=240),
            "sentiment": self.sentiment.summary(self.market_data.symbols()).model_dump(),
            "recent_signals": [s.model_dump() for s in self.db.query_signals(limit=30)],
        }
        if extra:
            payload.update(extra)
        return payload

    def build_ai_context(self, symbol: Optional[str] = None) -> str:
        quotes = self.market_data.list_quotes()
        q_lines = [
            f"{q.symbol} ({q.asset_class.value}): last={q.last}, chg={q.change_pct:+.2f}%, atr={q.atr}"
            for q in quotes
            if not symbol or q.symbol == symbol.upper()
        ]
        sent = self.sentiment.summary(self.market_data.symbols())
        runs = self.db.list_lab_runs(limit=3)
        run_lines = [
            f"Run {r['run_id']} {r['strategy_id']}@{r['symbol']}: OOS Sharpe={r['oos_sharpe']}, Ret={r['oos_return_pct']}%, Gate={'PASS' if r['passes_gate'] else 'FAIL'}"
            for r in runs
        ]
        return "\n".join(
            [
                f"Active Broker: {self.adapters.active_broker} | Autonomous: {self.autonomous_enabled} | KillSwitch: {self.kill_switch_active}",
                f"Global Sentiment: {sent.global_score:+.3f} ({sent.global_label})",
                "Quotes:\n" + "\n".join(q_lines[:10]),
                "Recent Lab Runs:\n" + ("\n".join(run_lines) if run_lines else "None yet"),
            ]
        )

    async def run_ai(self, req: AIRequest) -> dict[str, Any]:
        ctx = self.build_ai_context(symbol=req.symbol)
        resp = await self.ai.complete(req, context_summary=ctx)
        return resp.model_dump()

    def _apply_vault_to_settings(self) -> None:
        merged = replace(self._base_settings)
        for env_key, (attr_name, parser) in _VAULT_SETTINGS_MAP.items():
            if self.vault.has_vault_key(env_key):
                raw = self.vault.get_value(env_key)
                if raw is not None and (
                    raw != ""
                    or env_key in {"MERIDIAN_WEBHOOK_SECRET", "MERIDIAN_AUTH_PASSWORD", "MERIDIAN_AUTH_TOKEN"}
                ):
                    try:
                        setattr(merged, attr_name, parser(raw))
                    except (ValueError, TypeError):
                        pass
        if merged.market_data_mode not in {"live", "simulated"}:
            merged.market_data_mode = "live"
        self.settings = merged

    async def reload_from_vault(self, changed_keys: Optional[set[str]] = None) -> None:
        prev_ws_enabled = bool(getattr(self.settings, "ws_streaming_enabled", True))
        prev_md_mode = self.settings.market_data_mode
        self._apply_vault_to_settings()
        self.auth.configure(
            password=self.settings.auth_password,
            token=self.settings.auth_token,
        )
        self.market_data.mode = self.settings.market_data_mode
        if (
            self.settings.bar_timeframe != self.market_data.bar_timeframe
            or abs(self.settings.sim_time_scale - self.market_data.sim_time_scale) > 1e-6
        ):
            try:
                self.market_data.set_timing(
                    bar_timeframe=self.settings.bar_timeframe,
                    sim_time_scale=self.settings.sim_time_scale,
                )
            except ValueError:
                pass
        self.risk.settings = self.settings
        self.compliance.settings = self.settings
        self.webhooks.settings = self.settings
        self.lab.settings = self.settings
        self.lab.market_data = self.market_data
        if getattr(self, "walk_forward", None) is not None and self.walk_forward is not self.lab:
            self.walk_forward.settings = self.settings
            self.walk_forward.market_data = self.market_data
        self.streams.settings = self.settings
        self.shadow.settings = self.settings
        self.executor.settings = self.settings
        self.reconciler.settings = self.settings
        self.notifications.settings = self.settings
        self.notifications.reload_from_vault()
        self.adapters.reload(self.settings, getenv=self.vault.get_str)
        if changed_keys and "MERIDIAN_DEFAULT_BROKER" in changed_keys:
            if self.settings.default_broker in {a["adapter_id"] for a in self.adapters.list_adapters()}:
                self.adapters.set_active(self.settings.default_broker)
        self.ai.reload(
            self.settings,
            getenv=self.vault.get_str,
            env_provider=self.vault.resolved_env_map,
        )
        ws_toggled = (
            bool(getattr(self.settings, "ws_streaming_enabled", True)) != prev_ws_enabled
            or self.settings.market_data_mode != prev_md_mode
        )
        if self._running and ws_toggled:
            try:
                await self.streams.stop()
                if self.settings.ws_streaming_enabled and self.settings.market_data_mode == "live":
                    await self.streams.start()
            except Exception as exc:
                logger.warning("Market stream reload warning: %s", exc)
        notifiable_keys = {
            "MERIDIAN_BAR_TIMEFRAME",
            "MERIDIAN_TICK_INTERVAL",
            "MERIDIAN_SIM_TIME_SCALE",
            "MERIDIAN_RISK_PER_TRADE_PCT",
            "MERIDIAN_ATR_SL_MULT",
            "MERIDIAN_MAX_DAILY_DRAWDOWN_PCT",
            "MERIDIAN_MARKET_DATA_MODE",
        }
        if changed_keys and (changed_keys & notifiable_keys):
            try:
                await self.notifications.notify(
                    event_type="config_change",
                    severity="info",
                    title="Configuration / Timing Updated",
                    message=f"Updated settings: {', '.join(sorted(changed_keys & notifiable_keys))}",
                    key="config_change",
                    metadata={"keys": sorted(changed_keys & notifiable_keys)},
                )
            except Exception:
                pass
        try:
            snap = await self.snapshot_payload(extra={"event": "settings_reloaded"})
            await self.ws_hub.broadcast(snap)
        except Exception:
            pass

    def _on_trade_closed(self, record: dict[str, Any]) -> None:
        sym = str(record.get("symbol", "")).upper()
        broker = str(record.get("broker") or self.adapters.active_broker or "paper").strip().lower() or "paper"
        raw_sid = str(record.get("session_id") or "").strip()
        resolved_sid = self.session_id if (not raw_sid or raw_sid in {"default", "paper-default"}) else raw_sid
        raw_mode = record.get("mode")
        if raw_mode is not None and str(raw_mode).strip():
            resolved_mode = str(raw_mode).strip().lower()
        else:
            resolved_mode = str(getattr(self.trading_mode, "value", self.trading_mode) or "paper").strip().lower()

        enriched = {
            **record,
            "session_id": resolved_sid,
            "broker": broker,
            "mode": resolved_mode,
            "regime": self._symbol_regimes.get(sym, {}).get("regime", record.get("regime", "unknown")),
        }
        self.db.save_trade_journal_entry(enriched)
        raw_tid = str(enriched["trade_id"])
        parent_tid = str(enriched.get("parent_trade_id") or raw_tid)
        exit_reason_str = str(enriched.get("exit_reason") or "")
        is_tp1_event = "partial_take_profit" in exit_reason_str or raw_tid.endswith("-tp1")
        is_partial = is_tp1_event or "partial" in exit_reason_str or "-ext-" in raw_tid or "-p-" in raw_tid
        is_exp = "expiration_exit" in exit_reason_str
        net_pnl = float(enriched.get("net_pnl", 0.0))
        r_mult = float(enriched.get("r_multiple", 0.0))
        self._record_trade_event_safe(
            trade_id=parent_tid,
            symbol=sym,
            asset_class=str(enriched.get("asset_class", "equity")),
            broker=broker,
            strategy_id=enriched.get("strategy_id"),
            event_type="partial_take_profit" if is_tp1_event else ("expiration_exit" if is_exp else "position_closed"),
            title=(
                "TP1 Partial Scale-Out"
                if is_tp1_event
                else ("Option Expiration Auto-Exit" if is_exp else f"Position Closed ({enriched.get('exit_reason', 'close')})")
            ),
            detail=(
                f"{enriched.get('qty')} {sym} closed @ {enriched.get('exit_price')} | "
                f"Net ${net_pnl:+.2f} ({r_mult:+.2f}R)"
            ),
            price=float(enriched.get("exit_price", 0.0)),
            qty=float(enriched.get("qty", 0.0)),
            r_multiple=r_mult,
            pnl=net_pnl,
            signal_id=enriched.get("signal_id"),
            timestamp=enriched.get("closed_at"),
        )
        if not is_partial:
            self._position_entry_tick.pop(sym, None)
        if net_pnl < 0.0:
            self._symbol_cooldown_until[sym] = self.tick_count + self.autonomy_cfg.cooldown_ticks

        if net_pnl >= self.settings.notify_big_win_usd:
            self._schedule_notify(
                self.notifications.notify(
                    event_type="big_win",
                    severity="info",
                    title=f"Big Win Closed: {sym} (+${net_pnl:,.2f})",
                    message=(
                        f"{enriched.get('strategy_id') or 'manual'} closed {sym} on {broker} @ {enriched.get('exit_price')} | "
                        f"Net +${net_pnl:,.2f} ({r_mult:+.2f}R)"
                    ),
                    key=f"big_win:{parent_tid}",
                    metadata={
                        "symbol": sym,
                        "broker": broker,
                        "mode": resolved_mode,
                        "net_pnl": net_pnl,
                        "r_multiple": r_mult,
                    },
                    bypass_cooldown=True,
                )
            )
        elif net_pnl <= -self.settings.notify_big_loss_usd:
            self._schedule_notify(
                self.notifications.notify(
                    event_type="big_loss",
                    severity="warning",
                    title=f"Big Loss Closed: {sym} (-${abs(net_pnl):,.2f})",
                    message=(
                        f"{enriched.get('strategy_id') or 'manual'} stopped out on {sym} ({broker}) @ {enriched.get('exit_price')} | "
                        f"Net -${abs(net_pnl):,.2f} ({r_mult:+.2f}R, {enriched.get('exit_reason')})"
                    ),
                    key=f"big_loss:{parent_tid}",
                    metadata={
                        "symbol": sym,
                        "broker": broker,
                        "mode": resolved_mode,
                        "net_pnl": net_pnl,
                        "r_multiple": r_mult,
                    },
                    bypass_cooldown=True,
                )
            )

    def _on_paper_trade_closed(self, record: dict[str, Any]) -> None:
        self._on_trade_closed(record)

    def autonomy_status(self) -> dict[str, Any]:
        active_cooldowns = {
            sym: until_tick - self.tick_count
            for sym, until_tick in self._symbol_cooldown_until.items()
            if until_tick > self.tick_count
        }
        return {
            "session_id": self.session_id,
            "config": self.autonomy_cfg.model_dump(),
            "regimes": self._symbol_regimes,
            "cooldowns": active_cooldowns,
            "tick_count": self.tick_count,
        }

    def update_autonomy_config(self, cfg: AutonomyConfig) -> dict[str, Any]:
        self.autonomy_cfg = cfg
        self.db.set_state("autonomy_config", cfg.model_dump())
        return self.autonomy_status()

    async def switch_mode(self, mode: str, broker: Optional[str] = None) -> dict[str, Any]:
        m = mode.strip().lower()
        if m not in {"paper", "live"}:
            raise ValueError("mode must be 'paper' or 'live'")

        target_broker = (broker or "").strip().lower()
        if m == "paper":
            chosen = target_broker or "paper"
            if chosen != "paper":
                adapter = self.adapters.get(chosen)
                if not adapter.is_configured():
                    raise ValueError(f"Broker '{chosen}' is not configured in Settings & Vault")
            self.trading_mode = "paper"
            self.adapters.set_active(chosen)
        else:
            if not target_broker or target_broker == "paper":
                configured = [
                    a["adapter_id"]
                    for a in self.adapters.list_adapters()
                    if a["adapter_id"] != "paper" and a.get("configured")
                ]
                if not configured:
                    raise ValueError(
                        "No live broker configured. Add broker credentials in Settings & Vault before enabling Live mode."
                    )
                chosen = configured[0]
            else:
                adapter = self.adapters.get(target_broker)
                if not adapter.is_configured():
                    raise ValueError(f"Live broker '{target_broker}' is not configured in Settings & Vault")
                chosen = target_broker
            self.trading_mode = "live"
            self.adapters.set_active(chosen)

        self.db.set_state("trading_mode", self.trading_mode)
        snap = await self.snapshot_payload(extra={"event": "mode_switched"})
        await self.ws_hub.broadcast(snap)
        return snap

    async def reset_paper_account(
        self,
        initial_capital: Optional[float] = None,
        clear_history: bool = True,
    ) -> dict[str, Any]:
        async with self._step_lock:
            snap_acct = self.adapters.paper.reset_account(initial_capital=initial_capital, clear_history=clear_history)
            self._drawdown_baselines["paper"] = float(max(0.0, snap_acct.equity))
            self.db.set_state("drawdown_baselines", self._drawdown_baselines)
            self.kill_switch_active = False
            self.kill_switch_reason = None
            self._drawdown_warned_session = False
            self.session_id = f"sess-{uuid.uuid4().hex[:8]}"
            self.reconciler.session_id = self.session_id
            self._position_entry_tick.clear()
            self._symbol_cooldown_until.clear()
            self._pos_last_bar_ts.clear()
            self._last_entry_bar_ts.clear()
            self.db.append_equity_point(
                timestamp=datetime.now(timezone.utc).isoformat(),
                broker="paper",
                equity=snap_acct.equity,
                cash=snap_acct.cash,
                unrealized_pnl=snap_acct.unrealized_pnl,
                realized_pnl=snap_acct.realized_pnl,
                drawdown_pct=0.0,
            )
        frame = await self.snapshot_payload(extra={"event": "paper_reset"})
        await self.ws_hub.broadcast(frame)
        return frame

    async def apply_account_profile(
        self,
        profile: str = "small_1k",
        reset_balance: bool = True,
        clear_history: bool = True,
    ) -> dict[str, Any]:
        key = profile.strip().lower()
        spec = ACCOUNT_PROFILES.get(key)
        if spec is None:
            raise ValueError(f"Unknown account profile '{profile}'. Choose from: {', '.join(ACCOUNT_PROFILES.keys())}")
        self.account_profile = key
        self.db.set_state("account_profile", key)
        updates = [
            {"key": k, "value": v, "is_secret": False, "category": "core" if k == "MERIDIAN_INITIAL_CAPITAL" else "risk"}
            for k, v in spec["vars"].items()
        ]
        self.vault.set_many(updates)
        await self.reload_from_vault(changed_keys={k for k in spec["vars"]})
        if reset_balance:
            return await self.reset_paper_account(
                initial_capital=float(spec["initial_capital"]),
                clear_history=clear_history,
            )
        frame = await self.snapshot_payload(extra={"event": "account_profile_applied", "profile": key})
        await self.ws_hub.broadcast(frame)
        return frame

    async def adjust_paper_balance(self, amount: float, mode: str = "set") -> dict[str, Any]:
        async with self._step_lock:
            snap_acct = self.adapters.paper.adjust_balance(amount=amount, mode=mode)
            self._drawdown_baselines["paper"] = float(max(0.0, snap_acct.equity))
            self.db.set_state("drawdown_baselines", self._drawdown_baselines)
            if self.adapters.active_broker == "paper":
                self.kill_switch_active = False
                self.kill_switch_reason = None
            self.db.append_equity_point(
                timestamp=datetime.now(timezone.utc).isoformat(),
                broker="paper",
                equity=snap_acct.equity,
                cash=snap_acct.cash,
                unrealized_pnl=snap_acct.unrealized_pnl,
                realized_pnl=snap_acct.realized_pnl,
                drawdown_pct=0.0,
            )
        frame = await self.snapshot_payload(extra={"event": "paper_balance_adjusted"})
        await self.ws_hub.broadcast(frame)
        return frame

    async def get_overview_accounts(self) -> dict[str, Any]:
        brokers: list[dict[str, Any]] = []
        for meta in self.adapters.list_adapters():
            aid = meta["adapter_id"]
            item: dict[str, Any] = {**meta, "account": None}
            if aid == "paper" or meta.get("configured"):
                try:
                    acct = self.apply_drawdown_baseline(await self.adapters.get(aid).get_account())
                    item["account"] = acct.model_dump()
                except Exception as exc:
                    item["error"] = str(exc)
            brokers.append(item)
        return {
            "trading_mode": self.trading_mode,
            "active_broker": self.adapters.active_broker,
            "brokers": brokers,
        }
