export type AssetClass = "equity" | "crypto" | "futures" | "options" | "forex";
export type OrderSide = "buy" | "sell";
export type OrderType = "market" | "limit" | "stop" | "stop_limit";
export type Timeframe = "1m" | "5m" | "15m" | "1h" | "4h" | "1d";

export interface Bar {
  symbol: string;
  timestamp: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
}

export interface Quote {
  symbol: string;
  asset_class: AssetClass;
  bid: number;
  ask: number;
  last: number;
  prev_close: number;
  change_pct: number;
  volume: number;
  atr: number;
  contract_multiplier: number;
  data_source?: string;
  is_live?: boolean;
  timestamp: string;
}

export interface Order {
  order_id: string;
  client_order_id?: string | null;
  broker: string;
  symbol: string;
  asset_class: AssetClass;
  side: OrderSide;
  order_type: OrderType;
  qty: number;
  filled_qty: number;
  limit_price?: number | null;
  stop_price?: number | null;
  avg_fill_price?: number | null;
  status: string;
  strategy_id?: string | null;
  stop_loss?: number | null;
  take_profit?: number | null;
  reason?: string | null;
  created_at: string;
  updated_at: string;
}

export interface Fill {
  fill_id: string;
  order_id: string;
  broker: string;
  symbol: string;
  asset_class?: AssetClass;
  strategy_id?: string | null;
  reason?: string | null;
  side: OrderSide;
  qty: number;
  price: number;
  commission: number;
  realized_pnl: number;
  timestamp: string;
}

export interface Position {
  symbol: string;
  asset_class: AssetClass;
  broker: string;
  qty: number;
  side: "long" | "short";
  avg_entry_price: number;
  market_price: number;
  contract_multiplier: number;
  unrealized_pnl: number;
  realized_pnl: number;
  stop_loss?: number | null;
  take_profit?: number | null;
  take_profit_1?: number | null;
  partial_tp_taken?: boolean;
  bars_held?: number;
  initial_risk_per_unit?: number | null;
  trailing_atr?: number | null;
  high_water_mark?: number | null;
  low_water_mark?: number | null;
  breakeven_activated: boolean;
  stop_mode?: string;
  strategy_id?: string | null;
  opened_at: string;
  updated_at: string;
}

export interface AccountSnapshot {
  broker: string;
  equity: number;
  cash: number;
  buying_power: number;
  realized_pnl: number;
  unrealized_pnl: number;
  day_pnl: number;
  day_start_equity: number;
  drawdown_pct: number;
  gross_exposure: number;
  leverage: number;
  updated_at: string;
}

export interface EquityPoint {
  timestamp: string;
  broker: string;
  equity: number;
  cash: number;
  unrealized_pnl: number;
  realized_pnl: number;
  drawdown_pct: number;
}

export interface EngineStatus {
  running: boolean;
  autonomous_enabled: boolean;
  headless: boolean;
  kill_switch_active: boolean;
  kill_switch_reason?: string | null;
  active_broker: string;
  tick_count: number;
  tick_interval: number;
  started_at: string;
  last_tick_at?: string | null;
  enabled_strategies: string[];
  universe_size: number;
  trading_mode?: "paper" | "live";
  market_data_mode?: "live" | "simulated";
  live_data_synced_at?: string | null;
  live_quotes_count?: number;
  account_profile?: string;
  portfolio_heat_pct?: number;
  build_sha?: string;
  build_time?: string | null;
}

export interface StrategyInfo {
  strategy_id: string;
  name: string;
  category: string;
  description: string;
  enabled: boolean;
  version: number;
  params: Record<string, number | string>;
  default_params: Record<string, number | string>;
  param_grid: Record<string, Array<number | string>>;
  supported_assets: AssetClass[];
  is_custom?: boolean;
  timeframe?: string;
  rules?: CustomStrategyRules | null;
}

export interface StrategySignal {
  signal_id: string;
  strategy_id: string;
  symbol: string;
  action: "buy" | "sell" | "hold";
  confidence: number;
  price: number;
  stop_loss?: number | null;
  take_profit?: number | null;
  reason: string;
  metadata: Record<string, unknown>;
  timestamp: string;
}

export interface WalkForwardFoldResult {
  fold: number;
  train_start_idx: number;
  train_end_idx: number;
  test_start_idx: number;
  test_end_idx: number;
  best_params: Record<string, unknown>;
  is_sharpe: number;
  is_return_pct: number;
  oos_sharpe: number;
  oos_sortino: number;
  oos_return_pct: number;
  oos_max_drawdown_pct: number;
  oos_win_rate: number;
  oos_profit_factor: number;
  oos_trade_count: number;
}

export interface WalkForwardResult {
  run_id: string;
  strategy_id: string;
  symbol: string;
  n_folds: number;
  train_ratio: number;
  embargo_bars: number;
  folds: WalkForwardFoldResult[];
  recommended_params: Record<string, unknown>;
  baseline_oos_sharpe: number;
  baseline_oos_return_pct: number;
  oos_sharpe: number;
  oos_sortino: number;
  oos_return_pct: number;
  oos_max_drawdown_pct: number;
  oos_win_rate: number;
  oos_profit_factor: number;
  oos_trade_count: number;
  wfe: number;
  profitable_folds: number;
  passes_gate: boolean;
  gate_reasons: string[];
  promoted: boolean;
  created_at: string;
}

export interface OptionGreeksResult {
  spot: number;
  strike: number;
  time_to_expiry: number;
  dte_days: number;
  rate: number;
  volatility: number;
  dividend_yield: number;
  option_type: "call" | "put";
  price: number;
  intrinsic_value: number;
  time_value: number;
  delta: number;
  gamma: number;
  vega: number;
  vega_raw: number;
  theta: number;
  theta_annual: number;
  rho: number;
  rho_raw: number;
  vanna: number;
  charm: number;
  volga: number;
}

export interface OptionChainRow {
  strike: number;
  iv: number;
  moneyness_pct: number;
  call: OptionGreeksResult;
  put: OptionGreeksResult;
}

export interface NewsItem {
  news_id: string;
  headline: string;
  body: string;
  source: string;
  category: string;
  symbols: string[];
  sentiment_score: number;
  sentiment_label: string;
  confidence: number;
  published_at: string;
}

export interface SentimentSummary {
  global_score: number;
  global_label: string;
  item_count: number;
  symbol_scores: Record<string, number>;
  updated_at: string;
}

export interface BrokerAdapterInfo {
  adapter_id: string;
  display_name: string;
  configured: boolean;
  active: boolean;
  supported_assets: AssetClass[];
  capabilities: string[];
}

export interface WebhookEvent {
  event_id: string;
  alert_id?: string | null;
  symbol: string;
  action: string;
  status: string;
  order_id?: string | null;
  detail?: string | null;
  received_at?: string;
}

export interface AIHarnessInfo {
  harness_id: string;
  display_name: string;
  kind: "http" | "cli";
  available: boolean;
  status: string;
  default_model: string;
  default: boolean;
  endpoint?: string;
  binary?: string;
}

export interface AIResponse {
  invocation_id: string;
  harness_id: string;
  model: string;
  ok: boolean;
  content: string;
  latency_ms: number;
  error?: string | null;
  created_at: string;
}

export interface SnapshotFrame {
  type: string;
  status: EngineStatus;
  account: AccountSnapshot;
  quotes: Quote[];
  positions: Position[];
  orders: Order[];
  fills: Fill[];
  equity_curve: EquityPoint[];
  sentiment: SentimentSummary;
}

export type SettingCategory = "core" | "risk" | "brokers" | "ai" | "custom";

export interface SettingVariable {
  key: string;
  label: string;
  category: SettingCategory;
  is_secret: boolean;
  value: string;
  configured: boolean;
  source: "vault" | "env" | "default" | "unset";
  input_type: "text" | "password" | "number" | "boolean" | "select";
  options: string[];
  description: string;
  default: string;
  is_custom: boolean;
  updated_at?: string | null;
}

export interface SettingsPayload {
  variables: SettingVariable[];
  categories: SettingCategory[];
  vault_encrypted: boolean;
  key_file: string;
  custom_count: number;
  updated_count?: number;
  deleted?: string;
  generated_secret?: string;
  adapters?: BrokerAdapterInfo[];
  harnesses?: AIHarnessInfo[];
}


export interface WatchlistInfo {
  watchlist_id: string;
  name: string;
  category: "custom" | "paper" | "live";
  description: string;
  symbols: string[];
  created_at: string;
}

export interface InstrumentLookupItem {
  symbol: string;
  name: string;
  asset_class: AssetClass;
  exchange: string;
  contract_multiplier: number;
  spread_bps: number;
  base_price: number;
  annual_vol: number;
  pair_benchmark?: string | null;
  source: string;
}

export interface DatasetInfo {
  symbol: string;
  timeframe: string;
  source: string;
  bar_count: number;
  start_ts: string;
  end_ts: string;
}

export interface AIHarnessTestResult {
  harness_id: string;
  name?: string;
  kind?: string;
  ok: boolean;
  configured?: boolean;
  available?: boolean;
  latency_ms: number;
  model?: string;
  detail: string;
  binary?: string | null;
  version?: string | null;
  error?: string | null;
  live_response?: string | null;
}

export interface RuleOperand {
  indicator: string;
  period?: number;
  fast?: number;
  slow?: number;
  signal?: number;
  std_mult?: number;
  value?: number;
}

export interface RuleCondition {
  left: RuleOperand;
  op: ">" | ">=" | "<" | "<=" | "crosses_above" | "crosses_below";
  right: RuleOperand;
}

export interface CustomStrategyRules {
  entry_long_logic: "all" | "any";
  entry_long: RuleCondition[];
  entry_short_logic: "all" | "any";
  entry_short: RuleCondition[];
  exit_long?: RuleCondition[];
  exit_short?: RuleCondition[];
}

export interface StrategyAIAssistResponse {
  source: string;
  harness_id: string;
  ai_used: boolean;
  draft: {
    name: string;
    category: string;
    timeframe: string;
    description: string;
    params: Record<string, number | string>;
    rules: CustomStrategyRules;
    rationale: string;
  };
}

export interface ChartTradeMarker {
  bar_idx: number;
  timestamp: string;
  price: number;
  side: "buy" | "sell" | "exit";
  label?: string;
}

export interface BacktestConfig {
  strategy_id: string;
  symbol: string;
  timeframe: Timeframe;
  data_source: "auto" | "recorded" | "live_buffer";
  start_ts?: string | null;
  end_ts?: string | null;
  initial_capital: number;
  position_size_pct: number;
  commission_bps: number;
  slippage_bps: number;
  atr_sl_mult: number;
  atr_tp_mult: number;
  use_trailing_stop: boolean;
  trailing_atr_mult: number;
  breakeven_trigger_r: number;
  allow_short: boolean;
  limit_bars: number;
  params?: Record<string, number | string>;
}

export interface BacktestTrade {
  trade_id: number;
  side: "long" | "short";
  qty: number;
  entry_time: string;
  exit_time: string;
  entry_idx: number;
  exit_idx: number;
  entry_price: number;
  exit_price: number;
  net_pnl: number;
  return_pct: number;
  fees: number;
  exit_reason: string;
}

export interface BacktestEquityPoint {
  timestamp: string;
  equity: number;
  benchmark_equity: number;
  drawdown_pct: number;
}

export interface BacktestMetrics {
  initial_capital: number;
  final_equity: number;
  net_pnl: number;
  total_return_pct: number;
  buy_and_hold_return_pct: number;
  sharpe: number;
  sortino: number;
  calmar: number;
  max_drawdown_pct: number;
  win_rate: number;
  profit_factor: number;
  expectancy: number;
  avg_win: number;
  avg_loss: number;
  total_fees: number;
  trade_count: number;
  exposure_pct: number;
}

export interface BacktestResult {
  run_id: string;
  strategy_id: string;
  strategy_name: string;
  symbol: string;
  timeframe: string;
  data_source: string;
  bar_count: number;
  status: string;
  progress_pct: number;
  config: BacktestConfig;
  metrics: BacktestMetrics;
  equity_curve: BacktestEquityPoint[];
  trades: BacktestTrade[];
  bars: Bar[];
  created_at?: string;
  completed_at?: string;
}

export interface BacktestJob {
  run_id: string;
  strategy_id: string;
  symbol: string;
  timeframe: string;
  status: "running" | "completed" | "failed";
  progress_pct: number;
  current_bar?: number;
  total_bars?: number;
  config: BacktestConfig;
  result?: BacktestResult | null;
  error?: string | null;
  created_at: string;
}

export interface BacktestRunSummary {
  run_id: string;
  strategy_id: string;
  symbol: string;
  timeframe: string;
  status: string;
  progress_pct: number;
  config: BacktestConfig;
  metrics?: BacktestMetrics | null;
  created_at: string;
  completed_at?: string | null;
}

export interface BacktestProgressEvent {
  type: "backtest_progress";
  run_id: string;
  progress_pct: number;
  current_bar?: number;
  total_bars?: number;
  status: string;
}

export interface AttributionGroup {
  trade_count: number;
  wins: number;
  losses: number;
  win_rate: number;
  gross_pnl: number;
  commission: number;
  net_pnl: number;
  profit_factor: number;
  avg_r: number;
  expectancy: number;
}

export interface TradeJournalEntry {
  trade_id: string;
  session_id: string;
  broker: string;
  mode: string;
  symbol: string;
  asset_class: AssetClass;
  strategy_id: string;
  side: string;
  qty: number;
  entry_price: number;
  exit_price: number;
  gross_pnl: number;
  commission: number;
  net_pnl: number;
  return_pct: number;
  r_multiple: number;
  hold_seconds: number;
  entry_reason?: string | null;
  exit_reason?: string | null;
  regime?: string | null;
  opened_at: string;
  closed_at: string;
}

export interface TradeJournalPayload {
  trades: TradeJournalEntry[];
  attribution: {
    overall: AttributionGroup;
    by_asset_class: Record<string, AttributionGroup>;
    by_strategy: Record<string, AttributionGroup>;
    by_symbol: Record<string, AttributionGroup>;
    by_exit_reason: Record<string, AttributionGroup>;
  };
}

export interface AutonomyConfig {
  min_confidence: number;
  flip_confidence: number;
  min_hold_ticks: number;
  cooldown_ticks: number;
  regime_filter_enabled: boolean;
  consensus_required: boolean;
  adaptive_sizing_enabled: boolean;
  partial_tp_enabled: boolean;
  loss_streak_breaker: boolean;
  dynamic_stops_enabled?: boolean;
  portfolio_heat_guard?: boolean;
  drawdown_throttle_enabled?: boolean;
  auto_review_on_stop: boolean;
}

export interface AutonomyStatusPayload {
  session_id: string;
  config: AutonomyConfig;
  regimes: Record<string, { regime: string; adx: number; vol_ratio: number }>;
  cooldowns: Record<string, number>;
  tick_count: number;
}

export interface SessionReview {
  review_id: string;
  session_id: string;
  broker: string;
  mode: string;
  created_at: string;
  trades_analyzed: number;
  lifetime_trades: number;
  session_net_pnl: number;
  lifetime_net_pnl: number;
  win_rate: number;
  profit_factor: number;
  summary: {
    what_went_well: string[];
    what_went_wrong: string[];
    prior_sessions_context: string;
    changes_for_next_time: string[];
    recommended_actions: Array<{
      action: string;
      target: string;
      value: unknown;
      reason: string;
    }>;
    ai_narrative?: string | null;
    [key: string]: unknown;
  };
  applied: boolean;
  applied_at?: string | null;
}

export interface DeskSummary {
  asset_class: string;
  strategy_id: string;
  strategies: Array<StrategyInfo & { attribution?: AttributionGroup }>;
  quotes: Quote[];
  positions: Position[];
  signals: StrategySignal[];
  trades: TradeJournalEntry[];
  attribution: TradeJournalPayload["attribution"];
  open_exposure: number;
}

export interface OverviewAccountsPayload {
  trading_mode: "paper" | "live";
  active_broker: string;
  brokers: Array<BrokerAdapterInfo & { account?: AccountSnapshot | null; error?: string }>;
}
