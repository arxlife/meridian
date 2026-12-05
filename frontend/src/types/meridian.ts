export type AssetClass = "equity" | "crypto" | "futures" | "options" | "forex";
export type OrderSide = "buy" | "sell";
export type OrderType = "market" | "limit" | "stop" | "stop_limit";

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
  breakeven_activated: boolean;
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

