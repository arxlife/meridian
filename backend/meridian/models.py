"""Typed Pydantic models and domain enums for Meridian."""

from __future__ import annotations

from enum import Enum
from typing import Any, Optional

from pydantic import BaseModel, Field


class AssetClass(str, Enum):
    EQUITY = "equity"
    CRYPTO = "crypto"
    FUTURES = "futures"
    OPTIONS = "options"
    FOREX = "forex"


class OrderSide(str, Enum):
    BUY = "buy"
    SELL = "sell"


class OrderType(str, Enum):
    MARKET = "market"
    LIMIT = "limit"
    STOP = "stop"
    STOP_LIMIT = "stop_limit"


class OrderStatus(str, Enum):
    NEW = "new"
    FILLED = "filled"
    PARTIALLY_FILLED = "partially_filled"
    CANCELED = "canceled"
    REJECTED = "rejected"


class SignalAction(str, Enum):
    BUY = "buy"
    SELL = "sell"
    HOLD = "hold"


class OptionType(str, Enum):
    CALL = "call"
    PUT = "put"


class Bar(BaseModel):
    symbol: str
    timestamp: str
    open: float
    high: float
    low: float
    close: float
    volume: float


class Quote(BaseModel):
    symbol: str
    asset_class: AssetClass
    bid: float
    ask: float
    last: float
    prev_close: float
    change_pct: float
    volume: float
    atr: float
    contract_multiplier: float = 1.0
    data_source: str = "simulated"
    is_live: bool = False
    timestamp: str


class OrderRequest(BaseModel):
    symbol: str
    side: OrderSide
    qty: Optional[float] = None
    order_type: OrderType = OrderType.MARKET
    limit_price: Optional[float] = None
    stop_price: Optional[float] = None
    asset_class: Optional[AssetClass] = None
    broker: Optional[str] = None
    strategy_id: Optional[str] = None
    stop_loss: Optional[float] = None
    take_profit: Optional[float] = None
    client_order_id: Optional[str] = None
    trade_id: Optional[str] = None
    signal_id: Optional[str] = None
    auto_size: bool = False
    meta: dict[str, Any] = Field(default_factory=dict)


class Order(BaseModel):
    order_id: str
    client_order_id: Optional[str] = None
    broker: str
    symbol: str
    asset_class: AssetClass
    side: OrderSide
    order_type: OrderType
    qty: float
    filled_qty: float = 0.0
    limit_price: Optional[float] = None
    stop_price: Optional[float] = None
    avg_fill_price: Optional[float] = None
    status: OrderStatus
    strategy_id: Optional[str] = None
    trade_id: Optional[str] = None
    signal_id: Optional[str] = None
    stop_loss: Optional[float] = None
    take_profit: Optional[float] = None
    reason: Optional[str] = None
    created_at: str
    updated_at: str
    meta: dict[str, Any] = Field(default_factory=dict)


class Fill(BaseModel):
    fill_id: str
    order_id: str
    broker: str
    symbol: str
    asset_class: AssetClass = AssetClass.EQUITY
    strategy_id: Optional[str] = None
    reason: Optional[str] = None
    side: OrderSide
    qty: float
    price: float
    commission: float = 0.0
    realized_pnl: float = 0.0
    timestamp: str


class Position(BaseModel):
    symbol: str
    asset_class: AssetClass
    broker: str = "paper"
    qty: float
    side: str  # "long" or "short"
    avg_entry_price: float
    market_price: float
    contract_multiplier: float = 1.0
    unrealized_pnl: float = 0.0
    realized_pnl: float = 0.0
    stop_loss: Optional[float] = None
    take_profit: Optional[float] = None
    take_profit_1: Optional[float] = None
    partial_tp_taken: bool = False
    bars_held: int = 0
    initial_risk_per_unit: Optional[float] = None
    trailing_atr: Optional[float] = None
    high_water_mark: Optional[float] = None
    low_water_mark: Optional[float] = None
    breakeven_activated: bool = False
    stop_mode: str = "initial"
    strategy_id: Optional[str] = None
    trade_id: Optional[str] = None
    broker_stop_order_id: Optional[str] = None
    pyramid_count: int = 0
    signal_price: Optional[float] = None
    opened_at: str
    updated_at: str


class AccountSnapshot(BaseModel):
    broker: str
    equity: float
    cash: float
    buying_power: float
    realized_pnl: float
    unrealized_pnl: float
    day_pnl: float
    day_start_equity: float
    drawdown_pct: float
    gross_exposure: float
    leverage: float
    updated_at: str


class StrategySignal(BaseModel):
    signal_id: str
    strategy_id: str
    symbol: str
    action: SignalAction
    confidence: float = Field(ge=0.0, le=1.0)
    price: float
    stop_loss: Optional[float] = None
    take_profit: Optional[float] = None
    reason: str
    metadata: dict[str, Any] = Field(default_factory=dict)
    timestamp: str
    asset_class: str = "equity"
    status: str = "evaluated"
    executed: bool = False
    executed_at: Optional[str] = None
    execution_order_id: Optional[str] = None
    trade_id: Optional[str] = None
    decision_reason: Optional[str] = None
    decision_gates: list[dict[str, Any]] = Field(default_factory=list)
    effective_confidence: Optional[float] = None
    regime: Optional[str] = None
    confluence_votes: int = 1
    broker: Optional[str] = None
    mode: Optional[str] = None


class TradeEvent(BaseModel):
    event_id: str
    trade_id: str
    symbol: str
    asset_class: str = "equity"
    broker: str = "paper"
    strategy_id: Optional[str] = None
    event_type: str
    title: str
    detail: str = ""
    price: Optional[float] = None
    qty: Optional[float] = None
    stop_loss: Optional[float] = None
    take_profit: Optional[float] = None
    stop_mode: Optional[str] = None
    r_multiple: Optional[float] = None
    pnl: Optional[float] = None
    order_id: Optional[str] = None
    signal_id: Optional[str] = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    timestamp: str


class StrategyInfo(BaseModel):
    strategy_id: str
    name: str
    category: str
    description: str
    enabled: bool
    version: int
    params: dict[str, Any]
    default_params: dict[str, Any]
    param_grid: dict[str, list[Any]]
    supported_assets: list[AssetClass]
    is_custom: bool = False
    timeframe: str = "1h"
    rules: Optional[dict[str, Any]] = None


class WalkForwardRequest(BaseModel):
    strategy_id: str
    symbol: str = "SPY"
    n_folds: int = Field(default=4, ge=2, le=10)
    train_ratio: float = Field(default=0.7, gt=0.4, lt=0.9)
    embargo_bars: int = Field(default=2, ge=0, le=20)
    auto_promote: bool = False
    initial_capital: float = Field(default=1_000.0, gt=0.0)


class WalkForwardFoldResult(BaseModel):
    fold: int
    train_start_idx: int
    train_end_idx: int
    test_start_idx: int
    test_end_idx: int
    best_params: dict[str, Any]
    is_sharpe: float
    is_return_pct: float
    oos_sharpe: float
    oos_sortino: float
    oos_return_pct: float
    oos_max_drawdown_pct: float
    oos_win_rate: float
    oos_profit_factor: float
    oos_trade_count: int


class WalkForwardResult(BaseModel):
    run_id: str
    strategy_id: str
    symbol: str
    n_folds: int
    train_ratio: float
    embargo_bars: int
    folds: list[WalkForwardFoldResult]
    recommended_params: dict[str, Any]
    baseline_oos_sharpe: float
    baseline_oos_return_pct: float
    oos_sharpe: float
    oos_sortino: float
    oos_return_pct: float
    oos_max_drawdown_pct: float
    oos_win_rate: float
    oos_profit_factor: float
    oos_trade_count: int
    wfe: float
    profitable_folds: int
    passes_gate: bool
    gate_reasons: list[str]
    promoted: bool = False
    created_at: str


class OptionPriceRequest(BaseModel):
    spot: float = Field(gt=0.0)
    strike: float = Field(gt=0.0)
    dte_days: float = Field(ge=0.0)
    rate: float = 0.045
    volatility: float = Field(ge=0.0, default=0.25)
    option_type: OptionType = OptionType.CALL
    dividend_yield: float = 0.0


class OptionGreeksResult(BaseModel):
    spot: float
    strike: float
    time_to_expiry: float
    dte_days: float
    rate: float
    volatility: float
    dividend_yield: float
    option_type: OptionType
    price: float
    intrinsic_value: float
    time_value: float
    delta: float
    gamma: float
    vega: float
    vega_raw: float
    theta: float
    theta_annual: float
    rho: float
    rho_raw: float
    vanna: float
    charm: float
    volga: float


class ImpliedVolRequest(BaseModel):
    market_price: float = Field(gt=0.0)
    spot: float = Field(gt=0.0)
    strike: float = Field(gt=0.0)
    dte_days: float = Field(gt=0.0)
    rate: float = 0.045
    option_type: OptionType = OptionType.CALL
    dividend_yield: float = 0.0


class NewsItem(BaseModel):
    news_id: str
    headline: str
    body: str = ""
    source: str = "meridian-feed"
    category: str = "market"
    symbols: list[str] = Field(default_factory=list)
    sentiment_score: float = 0.0
    sentiment_label: str = "neutral"
    confidence: float = 0.5
    published_at: str


class SentimentSummary(BaseModel):
    global_score: float
    global_label: str
    item_count: int
    symbol_scores: dict[str, float]
    updated_at: str


class WebhookAlert(BaseModel):
    symbol: str
    action: str
    qty: Optional[float] = None
    order_type: str = "market"
    price: Optional[float] = None
    limit_price: Optional[float] = None
    stop_price: Optional[float] = None
    stop_loss: Optional[float] = None
    take_profit: Optional[float] = None
    broker: Optional[str] = None
    strategy_id: Optional[str] = "tradingview"
    alert_id: Optional[str] = None
    passphrase: Optional[str] = None
    comment: Optional[str] = None


class AIRequest(BaseModel):
    harness_id: Optional[str] = None
    prompt: str
    system_prompt: Optional[str] = None
    model: Optional[str] = None
    temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    max_tokens: int = Field(default=800, ge=1, le=16384)
    template: Optional[str] = None
    symbol: Optional[str] = None


class AIResponse(BaseModel):
    invocation_id: str
    harness_id: str
    model: str
    ok: bool
    content: str
    latency_ms: float
    error: Optional[str] = None
    created_at: str


class EngineStatus(BaseModel):
    running: bool
    autonomous_enabled: bool
    headless: bool
    kill_switch_active: bool
    kill_switch_reason: Optional[str] = None
    active_broker: str
    tick_count: int
    tick_interval: float
    bar_timeframe: str = "1h"
    sim_time_scale: float = 1.0
    bar_seconds_remaining: int = 0
    started_at: str
    last_tick_at: Optional[str] = None
    enabled_strategies: list[str]
    universe_size: int
    trading_mode: str = "paper"
    market_data_mode: str = "live"
    live_data_synced_at: Optional[str] = None
    live_quotes_count: int = 0
    account_profile: str = "small_1k"
    portfolio_heat_pct: float = 0.0
    reconciled_positions_count: int = 0
    last_reconciled_at: Optional[str] = None
    next_scheduled_review_at: Optional[str] = None
    notification_channels_count: int = 0
    build_sha: str = "dev"
    build_time: Optional[str] = None
