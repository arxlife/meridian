"""Configuration settings for Meridian Trading System."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


from typing import Callable, Optional


def _env_bool(name: str, default: bool, getenv: Callable[[str, Optional[str]], Optional[str]] = os.getenv) -> bool:
    raw = getenv(name, None)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int, getenv: Callable[[str, Optional[str]], Optional[str]] = os.getenv) -> int:
    raw = getenv(name, None)
    if raw is None or raw.strip() == "":
        return default
    return int(raw.strip())


def _env_float(name: str, default: float, getenv: Callable[[str, Optional[str]], Optional[str]] = os.getenv) -> float:
    raw = getenv(name, None)
    if raw is None or raw.strip() == "":
        return default
    return float(raw.strip())


def _env_str(name: str, default: str, getenv: Callable[[str, Optional[str]], Optional[str]] = os.getenv) -> str:
    raw = getenv(name, None)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip()


@dataclass
class Settings:
    """Application and engine runtime configuration."""

    host: str = "0.0.0.0"
    port: int = 8000
    data_dir: str = "./data"
    db_path: str = ""
    headless: bool = False
    autonomous: bool = False
    tick_interval: float = 1.5
    bar_timeframe: str = "1h"  # "1m" | "5m" | "15m" | "1h" | "4h" | "1d"
    sim_time_scale: float = 1.0  # 1.0 = true real-time candle progression
    default_broker: str = "paper"
    initial_capital: float = 1_000.0
    market_data_mode: str = "live"  # "live" | "simulated"
    live_poll_interval: float = 12.0
    webhook_secret: str = ""
    log_level: str = "INFO"

    # Risk & small-account defaults ($1,000 baseline + volatility-aware looser stops & smarter trailing)
    risk_per_trade_pct: float = 0.015
    kelly_fraction: float = 0.25
    max_kelly_cap: float = 0.10
    atr_sl_mult: float = 2.2
    atr_tp_mult: float = 4.0
    partial_tp_r: float = 1.15
    partial_tp_fraction: float = 0.60
    breakeven_trigger_r: float = 1.0
    trailing_atr_mult: float = 1.65
    stale_trade_bars: int = 20
    dynamic_stops_enabled: bool = True
    allow_fractional_equities: bool = True
    max_daily_drawdown_pct: float = 0.04
    max_gross_leverage: float = 1.5
    max_open_positions: int = 4
    max_symbol_exposure_pct: float = 0.30
    max_portfolio_heat_pct: float = 0.045
    max_correlated_positions: int = 2
    min_order_notional: float = 15.0
    sentiment_veto_threshold: float = -0.75
    paper_slippage_bps: float = 3.0
    paper_commission_bps: float = 1.0

    # Crash recovery, scheduled strategy reviews & notifications
    reconcile_on_startup: bool = True
    review_schedule_enabled: bool = True
    review_interval_hours: float = 24.0
    review_auto_apply: bool = False
    notifications_enabled: bool = True
    notify_big_win_usd: float = 20.0
    notify_big_loss_usd: float = 15.0
    notify_drawdown_warn_pct: float = 0.025

    # US Compliance & Multi-Asset Readiness
    account_type: str = "margin"  # "margin" (unlimited day trades at all account sizes) | "cash" (T+1 settled cash)
    gfv_guard_enabled: bool = True
    crypto_allow_short: bool = False
    crypto_prefer_maker_limit: bool = True
    futures_intraday_only_under_overnight: bool = True
    futures_max_margin_pct: float = 0.40
    futures_flatten_mins_before_close: int = 15
    options_auto_trade_contracts: bool = False
    options_min_dte: int = 14
    options_max_dte: int = 45
    options_exit_dte: int = 2
    options_max_spread_pct: float = 0.12
    options_min_oi: int = 100
    options_prefer_vertical_spreads: bool = True

    # AI harness defaults
    default_ai_harness: str = "openrouter"

    # Multi-timeframe, correlation, pyramiding, streaming, execution & catalyst guards
    mtf_alignment_enabled: bool = True
    mtf_strict_filter: bool = False
    correlation_guard_enabled: bool = True
    max_pairwise_correlation: float = 0.80
    pyramiding_enabled: bool = True
    max_pyramid_adds: int = 1
    shadow_tracking_enabled: bool = True
    ws_streaming_enabled: bool = True
    max_quote_age_sec: float = 90.0
    equity_session_guard_enabled: bool = True
    cost_edge_max_pct: float = 0.22
    smart_limit_execution: bool = True
    live_news_enabled: bool = True
    ai_catalyst_veto_enabled: bool = False

    # Opt-in operator authentication (disabled when both password and token are blank)
    auth_password: str = ""
    auth_token: str = ""

    @property
    def resolved_data_dir(self) -> Path:
        path = Path(self.data_dir)
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def resolved_db_path(self) -> Path:
        if self.db_path:
            p = Path(self.db_path)
            p.parent.mkdir(parents=True, exist_ok=True)
            return p
        return self.resolved_data_dir / "meridian.db"

    @classmethod
    def from_env(
        cls,
        getenv: Callable[[str, Optional[str]], Optional[str]] = os.getenv,
    ) -> "Settings":
        return cls(
            host=_env_str("MERIDIAN_HOST", "0.0.0.0", getenv),
            port=_env_int("MERIDIAN_PORT", 8000, getenv),
            data_dir=_env_str("MERIDIAN_DATA_DIR", "./data", getenv),
            db_path=_env_str("MERIDIAN_DB_PATH", "", getenv),
            headless=_env_bool("MERIDIAN_HEADLESS", False, getenv),
            autonomous=_env_bool("MERIDIAN_AUTONOMOUS", False, getenv),
            tick_interval=_env_float("MERIDIAN_TICK_INTERVAL", 1.5, getenv),
            bar_timeframe=_env_str("MERIDIAN_BAR_TIMEFRAME", "1h", getenv),
            sim_time_scale=_env_float("MERIDIAN_SIM_TIME_SCALE", 1.0, getenv),
            default_broker=_env_str("MERIDIAN_DEFAULT_BROKER", "paper", getenv),
            initial_capital=_env_float("MERIDIAN_INITIAL_CAPITAL", 1_000.0, getenv),
            market_data_mode=_env_str("MERIDIAN_MARKET_DATA_MODE", "live", getenv),
            live_poll_interval=_env_float("MERIDIAN_LIVE_POLL_INTERVAL", 12.0, getenv),
            webhook_secret=_env_str("MERIDIAN_WEBHOOK_SECRET", "", getenv),
            log_level=_env_str("MERIDIAN_LOG_LEVEL", "INFO", getenv),
            risk_per_trade_pct=_env_float("MERIDIAN_RISK_PER_TRADE_PCT", 0.015, getenv),
            kelly_fraction=_env_float("MERIDIAN_KELLY_FRACTION", 0.25, getenv),
            max_kelly_cap=_env_float("MERIDIAN_MAX_KELLY_CAP", 0.10, getenv),
            atr_sl_mult=_env_float("MERIDIAN_ATR_SL_MULT", 2.2, getenv),
            atr_tp_mult=_env_float("MERIDIAN_ATR_TP_MULT", 4.0, getenv),
            partial_tp_r=_env_float("MERIDIAN_PARTIAL_TP_R", 1.15, getenv),
            partial_tp_fraction=_env_float("MERIDIAN_PARTIAL_TP_FRACTION", 0.60, getenv),
            breakeven_trigger_r=_env_float("MERIDIAN_BREAKEVEN_TRIGGER_R", 1.0, getenv),
            trailing_atr_mult=_env_float("MERIDIAN_TRAILING_ATR_MULT", 1.65, getenv),
            stale_trade_bars=_env_int("MERIDIAN_STALE_TRADE_BARS", 20, getenv),
            dynamic_stops_enabled=_env_bool("MERIDIAN_DYNAMIC_STOPS", True, getenv),
            allow_fractional_equities=_env_bool("MERIDIAN_ALLOW_FRACTIONAL_EQUITIES", True, getenv),
            max_daily_drawdown_pct=_env_float("MERIDIAN_MAX_DAILY_DRAWDOWN_PCT", 0.04, getenv),
            max_gross_leverage=_env_float("MERIDIAN_MAX_GROSS_LEVERAGE", 1.5, getenv),
            max_open_positions=_env_int("MERIDIAN_MAX_OPEN_POSITIONS", 4, getenv),
            max_symbol_exposure_pct=_env_float("MERIDIAN_MAX_SYMBOL_EXPOSURE_PCT", 0.30, getenv),
            max_portfolio_heat_pct=_env_float("MERIDIAN_MAX_PORTFOLIO_HEAT_PCT", 0.045, getenv),
            max_correlated_positions=_env_int("MERIDIAN_MAX_CORRELATED_POSITIONS", 2, getenv),
            min_order_notional=_env_float("MERIDIAN_MIN_ORDER_NOTIONAL", 15.0, getenv),
            sentiment_veto_threshold=_env_float("MERIDIAN_SENTIMENT_VETO_THRESHOLD", -0.75, getenv),
            paper_slippage_bps=_env_float("MERIDIAN_PAPER_SLIPPAGE_BPS", 3.0, getenv),
            paper_commission_bps=_env_float("MERIDIAN_PAPER_COMMISSION_BPS", 1.0, getenv),
            reconcile_on_startup=_env_bool("MERIDIAN_RECONCILE_ON_STARTUP", True, getenv),
            review_schedule_enabled=_env_bool("MERIDIAN_REVIEW_SCHEDULE_ENABLED", True, getenv),
            review_interval_hours=_env_float("MERIDIAN_REVIEW_INTERVAL_HOURS", 24.0, getenv),
            review_auto_apply=_env_bool("MERIDIAN_REVIEW_AUTO_APPLY", False, getenv),
            notifications_enabled=_env_bool("MERIDIAN_NOTIFICATIONS_ENABLED", True, getenv),
            notify_big_win_usd=_env_float("MERIDIAN_NOTIFY_BIG_WIN_USD", 20.0, getenv),
            notify_big_loss_usd=_env_float("MERIDIAN_NOTIFY_BIG_LOSS_USD", 15.0, getenv),
            notify_drawdown_warn_pct=_env_float("MERIDIAN_NOTIFY_DRAWDOWN_WARN_PCT", 0.025, getenv),
            account_type=_env_str("MERIDIAN_ACCOUNT_TYPE", "margin", getenv).lower(),
            gfv_guard_enabled=_env_bool("MERIDIAN_GFV_GUARD", True, getenv),
            crypto_allow_short=_env_bool("MERIDIAN_CRYPTO_ALLOW_SHORT", False, getenv),
            crypto_prefer_maker_limit=_env_bool("MERIDIAN_CRYPTO_MAKER_LIMIT", True, getenv),
            futures_intraday_only_under_overnight=_env_bool("MERIDIAN_FUTURES_INTRADAY_ONLY", True, getenv),
            futures_max_margin_pct=_env_float("MERIDIAN_FUTURES_MAX_MARGIN_PCT", 0.40, getenv),
            futures_flatten_mins_before_close=_env_int("MERIDIAN_FUTURES_FLATTEN_MINS", 15, getenv),
            options_auto_trade_contracts=_env_bool("MERIDIAN_OPTIONS_AUTO_CONTRACTS", False, getenv),
            options_min_dte=_env_int("MERIDIAN_OPTIONS_MIN_DTE", 14, getenv),
            options_max_dte=_env_int("MERIDIAN_OPTIONS_MAX_DTE", 45, getenv),
            options_exit_dte=_env_int("MERIDIAN_OPTIONS_EXIT_DTE", 2, getenv),
            options_max_spread_pct=_env_float("MERIDIAN_OPTIONS_MAX_SPREAD_PCT", 0.12, getenv),
            options_min_oi=_env_int("MERIDIAN_OPTIONS_MIN_OI", 100, getenv),
            options_prefer_vertical_spreads=_env_bool("MERIDIAN_OPTIONS_VERTICAL_SPREADS", True, getenv),
            default_ai_harness=_env_str("MERIDIAN_AI_HARNESS", "openrouter", getenv),
            mtf_alignment_enabled=_env_bool("MERIDIAN_MTF_ALIGNMENT", True, getenv),
            mtf_strict_filter=_env_bool("MERIDIAN_MTF_STRICT", False, getenv),
            correlation_guard_enabled=_env_bool("MERIDIAN_CORRELATION_GUARD", True, getenv),
            max_pairwise_correlation=_env_float("MERIDIAN_MAX_PAIRWISE_CORR", 0.80, getenv),
            pyramiding_enabled=_env_bool("MERIDIAN_PYRAMIDING_ENABLED", True, getenv),
            max_pyramid_adds=_env_int("MERIDIAN_MAX_PYRAMID_ADDS", 1, getenv),
            shadow_tracking_enabled=_env_bool("MERIDIAN_SHADOW_TRACKING", True, getenv),
            ws_streaming_enabled=_env_bool("MERIDIAN_WS_STREAMING", True, getenv),
            max_quote_age_sec=_env_float("MERIDIAN_MAX_QUOTE_AGE_SEC", 90.0, getenv),
            equity_session_guard_enabled=_env_bool("MERIDIAN_EQUITY_SESSION_GUARD", True, getenv),
            cost_edge_max_pct=_env_float("MERIDIAN_COST_EDGE_MAX_PCT", 0.22, getenv),
            smart_limit_execution=_env_bool("MERIDIAN_SMART_LIMIT_EXEC", True, getenv),
            live_news_enabled=_env_bool("MERIDIAN_LIVE_NEWS_ENABLED", True, getenv),
            ai_catalyst_veto_enabled=_env_bool("MERIDIAN_AI_CATALYST_VETO", False, getenv),
            auth_password=_env_str("MERIDIAN_AUTH_PASSWORD", "", getenv),
            auth_token=_env_str("MERIDIAN_AUTH_TOKEN", "", getenv),
        )
