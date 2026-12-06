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
    default_broker: str = "paper"
    initial_capital: float = 100_000.0
    market_data_mode: str = "live"  # "live" | "simulated"
    live_poll_interval: float = 12.0
    webhook_secret: str = ""
    log_level: str = "INFO"

    # Risk defaults
    risk_per_trade_pct: float = 0.01
    kelly_fraction: float = 0.25
    max_kelly_cap: float = 0.10
    atr_sl_mult: float = 1.6
    atr_tp_mult: float = 3.2
    partial_tp_r: float = 0.95
    partial_tp_fraction: float = 0.60
    breakeven_trigger_r: float = 0.85
    trailing_atr_mult: float = 1.05
    stale_trade_bars: int = 20
    max_daily_drawdown_pct: float = 0.05
    max_gross_leverage: float = 2.0
    max_open_positions: int = 12
    max_symbol_exposure_pct: float = 0.25
    sentiment_veto_threshold: float = -0.75
    paper_slippage_bps: float = 3.0
    paper_commission_bps: float = 2.0

    # AI harness defaults
    default_ai_harness: str = "openrouter"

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
            default_broker=_env_str("MERIDIAN_DEFAULT_BROKER", "paper", getenv),
            initial_capital=_env_float("MERIDIAN_INITIAL_CAPITAL", 100_000.0, getenv),
            market_data_mode=_env_str("MERIDIAN_MARKET_DATA_MODE", "live", getenv),
            live_poll_interval=_env_float("MERIDIAN_LIVE_POLL_INTERVAL", 12.0, getenv),
            webhook_secret=_env_str("MERIDIAN_WEBHOOK_SECRET", "", getenv),
            log_level=_env_str("MERIDIAN_LOG_LEVEL", "INFO", getenv),
            risk_per_trade_pct=_env_float("MERIDIAN_RISK_PER_TRADE_PCT", 0.01, getenv),
            kelly_fraction=_env_float("MERIDIAN_KELLY_FRACTION", 0.25, getenv),
            max_kelly_cap=_env_float("MERIDIAN_MAX_KELLY_CAP", 0.10, getenv),
            atr_sl_mult=_env_float("MERIDIAN_ATR_SL_MULT", 1.6, getenv),
            atr_tp_mult=_env_float("MERIDIAN_ATR_TP_MULT", 3.2, getenv),
            partial_tp_r=_env_float("MERIDIAN_PARTIAL_TP_R", 0.95, getenv),
            partial_tp_fraction=_env_float("MERIDIAN_PARTIAL_TP_FRACTION", 0.60, getenv),
            breakeven_trigger_r=_env_float("MERIDIAN_BREAKEVEN_TRIGGER_R", 0.85, getenv),
            trailing_atr_mult=_env_float("MERIDIAN_TRAILING_ATR_MULT", 1.05, getenv),
            stale_trade_bars=_env_int("MERIDIAN_STALE_TRADE_BARS", 20, getenv),
            max_daily_drawdown_pct=_env_float("MERIDIAN_MAX_DAILY_DRAWDOWN_PCT", 0.05, getenv),
            max_gross_leverage=_env_float("MERIDIAN_MAX_GROSS_LEVERAGE", 2.0, getenv),
            max_open_positions=_env_int("MERIDIAN_MAX_OPEN_POSITIONS", 12, getenv),
            max_symbol_exposure_pct=_env_float("MERIDIAN_MAX_SYMBOL_EXPOSURE_PCT", 0.25, getenv),
            sentiment_veto_threshold=_env_float("MERIDIAN_SENTIMENT_VETO_THRESHOLD", -0.75, getenv),
            paper_slippage_bps=_env_float("MERIDIAN_PAPER_SLIPPAGE_BPS", 3.0, getenv),
            paper_commission_bps=_env_float("MERIDIAN_PAPER_COMMISSION_BPS", 2.0, getenv),
            default_ai_harness=_env_str("MERIDIAN_AI_HARNESS", "openrouter", getenv),
        )
