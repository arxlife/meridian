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
  trade_id?: string | null;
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
  bar_timeframe?: Timeframe | string;
  sim_time_scale?: number;
  bar_seconds_remaining?: number;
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
  reconciled_positions_count?: number;
  last_reconciled_at?: string | null;
  next_scheduled_review_at?: string | null;
  notification_channels_count?: number;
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

export interface SignalGateResult {
  gate: string;
  passed: boolean;
  detail: string;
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
  asset_class?: string;
  status?: "evaluated" | "executed" | "blocked" | "skipped" | "flipped_exit" | "simulated_ready" | string;
  executed?: boolean;
  executed_at?: string | null;
  execution_order_id?: string | null;
  trade_id?: string | null;
  decision_reason?: string | null;
  decision_gates?: SignalGateResult[];
  effective_confidence?: number | null;
  regime?: string | null;
  confluence_votes?: number;
  broker?: string | null;
  mode?: string | null;
}

export interface SignalStats {
  total: number;
  executed: number;
  blocked: number;
  skipped: number;
  flipped_exit: number;
  simulated_ready: number;
  execution_rate_pct: number;
  top_blockers: Array<{ gate: string; count: number }>;
}

export interface SignalFeedPayload {
  signals: StrategySignal[];
  stats: SignalStats;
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
  event?: string;
  status: EngineStatus;
  account: AccountSnapshot;
  quotes: Quote[];
  positions: Position[];
  orders: Order[];
  fills: Fill[];
  equity_curve: EquityPoint[];
  sentiment: SentimentSummary;
  recent_signals?: StrategySignal[];
}

export type SettingCategory = "core" | "risk" | "brokers" | "ai" | "notifications" | "custom";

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

export interface TradeEvent {
  event_id: string;
  trade_id: string;
  symbol: string;
  asset_class: string;
  broker: string;
  strategy_id?: string | null;
  event_type: string;
  title: string;
  detail: string;
  price?: number | null;
  qty?: number | null;
  stop_loss?: number | null;
  take_profit?: number | null;
  stop_mode?: string | null;
  r_multiple?: number | null;
  pnl?: number | null;
  order_id?: string | null;
  signal_id?: string | null;
  metadata: Record<string, unknown>;
  timestamp: string;
}

export interface TradeTimelineSummary {
  trade_id: string;
  status: "open" | "closed" | string;
  symbol: string;
  asset_class: string;
  broker: string;
  strategy_id: string;
  side: string;
  qty: number;
  entry_price: number;
  exit_price?: number | null;
  market_price: number;
  stop_loss?: number | null;
  take_profit?: number | null;
  take_profit_1?: number | null;
  partial_tp_taken: boolean;
  stop_mode?: string | null;
  net_pnl: number;
  unrealized_pnl?: number;
  realized_pnl?: number;
  commission: number;
  r_multiple: number;
  hold_seconds?: number;
  opened_at: string;
  closed_at?: string | null;
  exit_reason?: string | null;
  regime?: string | null;
  event_count: number;
}

export interface TradeTimelineDetail {
  trade: TradeTimelineSummary | null;
  events: TradeEvent[];
  signals: StrategySignal[];
  bars: Bar[];
}

export interface ComplianceAssetStatus {
  status: string;
  paper_ready: boolean;
  live_ready: boolean;
  summary: string;
  issues: string[];
}

export interface ComplianceReadiness {
  account_type: string;
  equity: number;
  cash: number;
  settled_cash: number;
  unsettled_cash_t1: number;
  active_broker: string;
  market_data_mode: string;
  cme_session: {
    is_halted: boolean;
    in_flatten_window?: boolean;
    mins_to_close?: number | null;
    session_phase: string;
  };
  assets: {
    equity: ComplianceAssetStatus;
    crypto: ComplianceAssetStatus;
    futures: ComplianceAssetStatus;
    options: ComplianceAssetStatus;
  };
}

export interface LiveOptionContract {
  occ_symbol: string;
  underlying: string;
  expiry: string;
  dte_days: number;
  strike: number;
  option_type: "call" | "put";
  bid: number;
  ask: number;
  mid: number;
  last: number;
  spread_pct: number;
  volume: number;
  open_interest: number;
  iv: number;
  delta: number;
  gamma: number;
  vega: number;
  theta: number;
  is_live: boolean;
}

export interface LiveOptionChainRow {
  strike: number;
  iv: number;
  moneyness_pct: number;
  call: LiveOptionContract;
  put: LiveOptionContract;
}

export interface LiveOptionChain {
  symbol: string;
  spot: number;
  source: string;
  is_live: boolean;
  expirations: string[];
  selected_expiry: string;
  dte_days: number;
  atm_iv: number;
  realized_vol: number;
  vrp_ratio: number;
  put_call_skew_25d: number;
  calls: LiveOptionContract[];
  puts: LiveOptionContract[];
  chain: LiveOptionChainRow[];
}

export interface OptionTradeSelection {
  chain_source?: string;
  is_live?: boolean;
  selected: boolean;
  structure: "single_leg" | "vertical_debit_spread" | "none" | string;
  underlying?: string;
  option_type?: "call" | "put";
  occ_symbol?: string;
  short_occ_symbol?: string;
  spread_label?: string;
  spread_symbol?: string;
  expiry?: string;
  dte_days?: number;
  qty?: number;
  limit_price?: number;
  net_debit?: number;
  width?: number;
  stop_loss?: number;
  take_profit?: number;
  max_loss?: number;
  max_profit?: number | null;
  breakeven?: number;
  delta?: number;
  iv?: number;
  legs?: Array<{
    occ_symbol: string;
    side: "buy" | "sell";
    qty: number;
    limit_price: number;
    strike?: number;
    option_type?: "call" | "put";
    delta?: number;
  }>;
  reason: string;
}

export interface OptionOrderResponse {
  trade_id: string;
  structure: string;
  selection: OptionTradeSelection;
  orders: Order[];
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
  avg_mae_r?: number;
  avg_mfe_r?: number;
  capture_efficiency?: number;
  avg_slippage_bps?: number;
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
  mae_r?: number;
  mfe_r?: number;
  signal_price?: number | null;
  slippage_bps?: number;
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
  auto_reverse_on_trend_flip?: boolean;
  trend_reversal_adx?: number;
  mtf_alignment_enabled?: boolean;
  mtf_strict_filter?: boolean;
  correlation_guard_enabled?: boolean;
  max_pairwise_correlation?: number;
  pyramiding_enabled?: boolean;
  max_pyramid_adds?: number;
  shadow_tracking_enabled?: boolean;
  cost_vs_edge_guard?: boolean;
  smart_limit_execution?: boolean;
  equity_session_guard?: boolean;
  ai_catalyst_veto_enabled?: boolean;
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

export interface EngineTimingState {
  bar_timeframe: Timeframe | string;
  tick_interval: number;
  sim_time_scale: number;
  bar_seconds_remaining: number;
  market_data_mode: string;
  status: EngineStatus;
}

export interface ReconciliationAdoptedItem {
  broker: string;
  symbol: string;
  side: string;
  qty: number;
  entry_price: number;
  strategy_id: string;
  trade_id: string;
  stop_loss?: number | null;
  take_profit?: number | null;
  broker_stop_order_id?: string | null;
  matched_signal_id?: string | null;
}

export interface ReconciliationReport {
  reconciled_at: string;
  brokers_checked: string[];
  adopted_count: number;
  closed_offline_count: number;
  matched_count: number;
  adopted: ReconciliationAdoptedItem[];
  closed_offline: Array<{ broker: string; symbol: string; trade_id?: string | null; strategy_id?: string | null }>;
  errors: Array<{ broker: string; error: string }>;
}

export interface ReconciliationStatus {
  last_report: ReconciliationReport | null;
  adopted_count: number;
  last_reconciled_at?: string | null;
  reconcile_on_startup: boolean;
}

export interface StrategyReviewSnapshot {
  snapshot_id: string;
  review_id: string;
  created_at: string;
  window_days: number;
  strategy_id: string;
  enabled: boolean;
  trade_count: number;
  wins: number;
  losses: number;
  win_rate: number;
  net_pnl: number;
  profit_factor: number;
  avg_r: number;
  expectancy: number;
  sharpe_proxy: number;
  max_drawdown: number;
  rank_score: number;
  delta_pnl: number;
  shadow_trades?: number;
  shadow_pf?: number | null;
  shadow_avg_r?: number | null;
  recommendation: "promote" | "hold" | "tune" | "pause" | "re_enable" | "collect_data" | string;
  notes: string;
}

export interface ReviewScheduleState {
  enabled: boolean;
  interval_hours: number;
  auto_apply: boolean;
  last_review_at?: string | null;
  next_review_at?: string | null;
}

export interface StrategyReviewsPayload {
  schedule: ReviewScheduleState;
  latest_review_id?: string | null;
  leaderboard: StrategyReviewSnapshot[];
  snapshots: StrategyReviewSnapshot[];
}

export interface StrategyReviewRunResponse {
  review_id: string;
  created_at: string;
  window_days: number;
  auto_apply: boolean;
  applied_actions: Array<{ action: string; strategy_id: string; net_pnl?: number }>;
  leaderboard: StrategyReviewSnapshot[];
}

export interface NotificationStatus {
  enabled: boolean;
  configured_channels: string[];
  channels_count: number;
  channel_states: {
    telegram: boolean;
    discord: boolean;
    slack: boolean;
    ntfy: boolean;
    webhook: boolean;
  };
  thresholds: {
    notify_big_win_usd: number;
    notify_big_loss_usd: number;
    notify_drawdown_warn_pct: number;
    notify_kill_switch: boolean;
    notify_reconciliation: boolean;
    notify_strategy_changes: boolean;
    notify_scheduled_reviews: boolean;
    cooldown_sec: number;
  };
}

export interface NotificationLogEntry {
  notification_id: string;
  event_type: string;
  severity: string;
  title: string;
  message: string;
  channels: string[];
  delivered: boolean;
  error?: string | null;
  metadata?: Record<string, unknown>;
  created_at: string;
}

export interface BlackoutWindow {
  blackout_id: string;
  title: string;
  scope: string;
  symbol?: string | null;
  start_at: string;
  end_at: string;
  reason: string;
  created_at: string;
}

export interface ShadowRecoveryItem {
  strategy_id: string;
  trade_count: number;
  wins: number;
  losses?: number;
  win_rate: number;
  profit_factor: number;
  avg_r: number;
  net_r: number;
  net_pnl_est?: number;
  open_virtual_count: number;
  eligible_for_reenable: boolean;
}

export interface IntelligenceSnapshot {
  timestamp: string;
  macro: Record<string, { bias: string; breadth_pct: number; anchor_adx: number; vol_regime: string }>;
  symbols: Array<{
    symbol: string;
    asset_class: string;
    regime: string;
    adx: number;
    htf_timeframe: string;
    htf_trend: string;
    htf_adx: number;
    aligned_long: boolean;
    aligned_short: boolean;
    rs_rank: number;
    ret_20_pct: number;
    quote_age_ms: number;
    is_stale: boolean;
    data_source: string;
  }>;
  correlation: {
    symbols: string[];
    matrix: number[][];
    high_pairs: Array<{ sym_a: string; sym_b: string; corr: number }>;
  };
  streams: {
    enabled: boolean;
    active: boolean;
    total_messages: number;
    stale_symbols?: Record<string, number>;
    streams: Record<
      string,
      { connected: boolean; msg_count: number; last_msg_at?: string | null; last_error?: string | null }
    >;
  };
  execution: {
    smart_limit_execution: boolean;
    cost_edge_max_pct: number;
    avg_slippage_bps: number;
    avg_mae_r: number;
    avg_mfe_r: number;
    capture_efficiency: number;
  };
  contextual_matrix: Array<{
    strategy_id: string;
    asset_class: string;
    regime: string;
    eff_trades: number;
    raw_trades: number;
    win_rate: number;
    profit_factor: number;
    avg_r: number;
    avg_mae_r: number;
    avg_mfe_r: number;
    size_mult: number;
  }>;
  shadow_recovery: ShadowRecoveryItem[];
  active_blackouts: BlackoutWindow[];
}

export interface AuthStatus {
  enabled: boolean;
  password_configured: boolean;
  token_configured: boolean;
  authenticated: boolean;
}

export interface AuthLoginResponse {
  authenticated: boolean;
  enabled: boolean;
}

export interface BatchBenchmarkRequest {
  symbols?: string[] | null;
  strategy_ids?: string[] | null;
  timeframe?: Timeframe | string;
  bars_limit?: number;
  n_folds?: number;
  auto_prune?: boolean;
  auto_promote?: boolean;
  watchlist_category?: string | null;
  watchlist_id?: string | null;
}

export type BenchmarkVerdict = "keep" | "watch" | "prune" | string;

export interface BenchmarkLeaderboardRow {
  rank: number;
  strategy_id: string;
  strategy_name: string;
  category: string;
  enabled: boolean;
  tested_count: number;
  pass_count: number;
  fail_count: number;
  pass_rate: number;
  avg_oos_sharpe: number;
  total_oos_sharpe: number;
  avg_oos_sortino: number;
  avg_oos_return_pct: number;
  total_oos_return_pct: number;
  avg_oos_win_rate: number;
  avg_oos_profit_factor: number;
  max_oos_drawdown_pct: number;
  avg_oos_drawdown_pct: number;
  avg_wfe: number;
  total_oos_trades: number;
  composite_score: number;
  verdict: BenchmarkVerdict;
  verdict_reason: string;
  pruned: boolean;
  prune_blocked_by_floor: boolean;
  symbols: string[];
  failed_symbols: string[];
}

export interface BenchmarkPairResult {
  run_id: string;
  strategy_id: string;
  symbol: string;
  asset_class: string;
  bar_count: number;
  n_folds: number;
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
  recommended_params: Record<string, unknown>;
  status: string;
}

export interface SkippedSymbolInfo {
  symbol: string;
  bar_count: number;
  required_bars: number;
  reason: string;
}

export interface BenchmarkFailureInfo {
  strategy_id: string;
  symbol: string;
  asset_class: string;
  error: string;
  error_type: string;
}

export interface BenchmarkPruneAction {
  strategy_id: string;
  action: string;
  composite_score: number;
  verdict: BenchmarkVerdict;
  reason: string;
}

export interface BatchBenchmarkReport {
  available?: boolean;
  benchmark_id?: string;
  timestamp?: string;
  timeframe?: string;
  n_folds?: number;
  train_ratio?: number;
  embargo_bars?: number;
  min_bars?: number;
  initial_capital?: number;
  auto_prune?: boolean;
  auto_promote?: boolean;
  symbols_requested?: string[];
  symbols_tested: string[];
  symbols_tested_count?: number;
  symbols_skipped: string[];
  skipped_symbols: SkippedSymbolInfo[];
  strategies_tested?: string[];
  strategies_tested_count?: number;
  pairs_attempted?: number;
  pairs_succeeded?: number;
  pairs_failed?: number;
  pairs_incompatible?: number;
  failures: BenchmarkFailureInfo[];
  leaderboard: BenchmarkLeaderboardRow[];
  pair_results: BenchmarkPairResult[];
  pruned_strategies: string[];
  prune_actions?: BenchmarkPruneAction[];
  safety_floor_min_enabled?: number;
  enabled_strategies_after?: string[];
  enabled_count_after?: number;
  duration_seconds?: number;
  persisted?: boolean;
}
