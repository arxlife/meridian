import type { SettingVariable } from "../types/meridian";

export type SettingsWorkspace = "environment" | "credentials" | "custom";

export type ControlKind =
  | "toggle"
  | "segmented"
  | "slider"
  | "select"
  | "preset_text"
  | "secret"
  | "text";

export interface PresetOption {
  label: string;
  value: string;
}

export interface SettingUiMeta {
  label: string;
  workspace: SettingsWorkspace;
  group: string;
  control: ControlKind;
  min?: number;
  max?: number;
  step?: number;
  displayScale?: number;
  unit?: string;
  unitPrefix?: boolean;
  presets?: PresetOption[];
  placeholder?: string;
}

export interface SettingsGroupMeta {
  id: string;
  title: string;
  subtitle: string;
  subsection?: "brokers" | "ai" | "alerts";
  adapterId?: string;
}

export const ENV_GROUPS: SettingsGroupMeta[] = [
  { id: "engine", title: "Engine & Market Feed", subtitle: "Execution broker, candle interval, and quote timing" },
  { id: "security", title: "Security & Core Auth", subtitle: "Optional operator login password, API bearer token, and session lock" },
  { id: "autonomy", title: "Autonomy & Strategy Reviews", subtitle: "Startup recovery, automated loop, and rolling strategy scorecards" },
  { id: "stops", title: "Position Sizing & Dynamic Stops", subtitle: "ATR stop/target multipliers, TP1 profit locks, and Kelly sizing" },
  { id: "guardrails", title: "Risk Guardrails & Compliance", subtitle: "Drawdown kill-switch, portfolio heat, and cash settlement" },
  { id: "assets", title: "Crypto, Futures & Options Rules", subtitle: "Per-asset compliance, margin limits, EOD flatten & option filters" },
  { id: "alert_rules", title: "Alert Triggers & Thresholds", subtitle: "PnL & drawdown cutoffs that trigger out-of-band notifications" },
];

export const CREDENTIAL_GROUPS: SettingsGroupMeta[] = [
  // Brokers
  { id: "broker_alpaca", title: "Alpaca Markets", subtitle: "Equities, ETFs & Crypto REST/WebSocket API", subsection: "brokers", adapterId: "alpaca" },
  { id: "broker_kraken", title: "Kraken Spot & Margin", subtitle: "Cryptocurrency HMAC-SHA512 spot/margin keys", subsection: "brokers", adapterId: "kraken" },
  { id: "broker_ibkr", title: "Interactive Brokers (IBKR)", subtitle: "Client Portal Gateway & TWS/IBG socket routing", subsection: "brokers", adapterId: "ibkr" },
  { id: "broker_tradovate", title: "Tradovate Futures", subtitle: "CME futures OSO bracket API credentials", subsection: "brokers", adapterId: "tradovate" },
  { id: "broker_ninjatrader", title: "NinjaTrader 8", subtitle: "ATI socket / HTTP relay bridge", subsection: "brokers", adapterId: "ninjatrader" },
  { id: "broker_tastytrade", title: "TastyTrade", subtitle: "Multi-leg options & equity account API", subsection: "brokers", adapterId: "tastytrade" },
  // AI & CLI Harnesses
  { id: "ai_openrouter", title: "OpenRouter", subtitle: "Cloud multi-model routing for reviews & strategy studio", subsection: "ai" },
  { id: "ai_vercel", title: "Vercel AI Gateway", subtitle: "OpenAI-compatible cloud AI gateway", subsection: "ai" },
  { id: "ai_lmstudio", title: "LM Studio (Local LLM)", subtitle: "Local OpenAI-compatible inference server", subsection: "ai" },
  { id: "ai_cli", title: "Local AI CLI Binaries", subtitle: "Executable paths or names for headless agent CLIs", subsection: "ai" },
  // Alert Channels & Webhooks
  { id: "webhook_tv", title: "TradingView Webhook Ingress", subtitle: "HMAC-SHA256 secret securing incoming TradingView alerts", subsection: "alerts" },
  { id: "notif_telegram", title: "Telegram Alerts", subtitle: "BotFather token & target chat/channel ID", subsection: "alerts" },
  { id: "notif_discord", title: "Discord Alerts", subtitle: "Discord channel webhook for live notifications", subsection: "alerts" },
  { id: "notif_slack", title: "Slack Alerts", subtitle: "Incoming Slack webhook endpoint", subsection: "alerts" },
  { id: "notif_ntfy", title: "ntfy Push Alerts", subtitle: "Topic URL & optional bearer token", subsection: "alerts" },
  { id: "notif_webhook", title: "Custom JSON Alert Webhook", subtitle: "Outbound HTTP webhook & optional HMAC signature", subsection: "alerts" },
];

export const SETTING_UI_MAP: Record<string, SettingUiMeta> = {
  // --- Security & Core Auth ---
  MERIDIAN_AUTH_PASSWORD: {
    label: "Operator Password",
    workspace: "environment",
    group: "security",
    control: "secret",
    placeholder: "Blank disables UI password lock",
  },
  MERIDIAN_AUTH_TOKEN: {
    label: "Operator Bearer Token",
    workspace: "environment",
    group: "security",
    control: "secret",
    placeholder: "Blank disables static API token",
  },

  // --- Engine & Data Feed ---
  MERIDIAN_DEFAULT_BROKER: {
    label: "Default Broker",
    workspace: "environment",
    group: "engine",
    control: "select",
    presets: [
      { label: "Meridian Paper", value: "paper" },
      { label: "Alpaca", value: "alpaca" },
      { label: "Kraken", value: "kraken" },
      { label: "IBKR", value: "ibkr" },
      { label: "Tradovate", value: "tradovate" },
      { label: "NinjaTrader", value: "ninjatrader" },
      { label: "TastyTrade", value: "tastytrade" },
    ],
  },
  MERIDIAN_MARKET_DATA_MODE: {
    label: "Market Data Feed",
    workspace: "environment",
    group: "engine",
    control: "segmented",
    presets: [
      { label: "Live Market", value: "live" },
      { label: "Simulated", value: "simulated" },
    ],
  },
  MERIDIAN_BAR_TIMEFRAME: {
    label: "Candle Interval",
    workspace: "environment",
    group: "engine",
    control: "segmented",
    presets: [
      { label: "1m", value: "1m" },
      { label: "5m", value: "5m" },
      { label: "15m", value: "15m" },
      { label: "1h", value: "1h" },
      { label: "4h", value: "4h" },
      { label: "1d", value: "1d" },
    ],
  },
  MERIDIAN_TICK_INTERVAL: {
    label: "Engine Tick Speed",
    workspace: "environment",
    group: "engine",
    control: "slider",
    min: 0.5,
    max: 15,
    step: 0.25,
    unit: "s",
  },
  MERIDIAN_LIVE_POLL_INTERVAL: {
    label: "Quote Refresh Interval",
    workspace: "environment",
    group: "engine",
    control: "slider",
    min: 3,
    max: 60,
    step: 1,
    unit: "s",
  },
  MERIDIAN_SIM_TIME_SCALE: {
    label: "Simulated Clock Speed",
    workspace: "environment",
    group: "engine",
    control: "slider",
    min: 1,
    max: 300,
    step: 1,
    unit: "×",
    presets: [
      { label: "1× Real-Time", value: "1.0" },
      { label: "5×", value: "5" },
      { label: "15×", value: "15" },
      { label: "60×", value: "60" },
      { label: "300×", value: "300" },
    ],
  },
  MERIDIAN_INITIAL_CAPITAL: {
    label: "Starting Paper Capital",
    workspace: "environment",
    group: "engine",
    control: "slider",
    min: 250,
    max: 100000,
    step: 250,
    unit: "$",
    unitPrefix: true,
    presets: [
      { label: "$1K Small", value: "1000.0" },
      { label: "$5K Growth", value: "5000" },
      { label: "$25K Active", value: "25000" },
      { label: "$100K Pro", value: "100000" },
    ],
  },
  MERIDIAN_AI_HARNESS: {
    label: "Primary AI Harness",
    workspace: "environment",
    group: "engine",
    control: "select",
    presets: [
      { label: "OpenRouter", value: "openrouter" },
      { label: "Vercel AI", value: "vercel_ai_gateway" },
      { label: "LM Studio (Local)", value: "lm_studio" },
      { label: "Claude CLI", value: "claude" },
      { label: "Codex CLI", value: "codex" },
      { label: "Antigravity CLI", value: "agy" },
      { label: "Hermes CLI", value: "hermes" },
    ],
  },
  MERIDIAN_WS_STREAMING: {
    label: "WebSocket Real-Time Streaming",
    workspace: "environment",
    group: "engine",
    control: "toggle",
  },
  MERIDIAN_MAX_QUOTE_AGE_SEC: {
    label: "Max Quote Staleness",
    workspace: "environment",
    group: "engine",
    control: "slider",
    min: 10,
    max: 600,
    step: 5,
    unit: "s",
  },
  MERIDIAN_SMART_LIMIT_EXEC: {
    label: "Smart Limit Execution",
    workspace: "environment",
    group: "engine",
    control: "toggle",
  },
  MERIDIAN_LIVE_NEWS_ENABLED: {
    label: "Live News Feed Ingestion",
    workspace: "environment",
    group: "engine",
    control: "toggle",
  },

  // --- Autonomy & Reviews ---
  MERIDIAN_AUTONOMOUS: {
    label: "Auto-Start Trading on Boot",
    workspace: "environment",
    group: "autonomy",
    control: "toggle",
  },
  MERIDIAN_RECONCILE_ON_STARTUP: {
    label: "Re-Adopt Open Trades on Boot",
    workspace: "environment",
    group: "autonomy",
    control: "toggle",
  },
  MERIDIAN_REVIEW_SCHEDULE_ENABLED: {
    label: "Scheduled Strategy Reviews",
    workspace: "environment",
    group: "autonomy",
    control: "toggle",
  },
  MERIDIAN_REVIEW_INTERVAL_HOURS: {
    label: "Review Cadence",
    workspace: "environment",
    group: "autonomy",
    control: "segmented",
    presets: [
      { label: "6 Hours", value: "6" },
      { label: "Daily", value: "24" },
      { label: "3 Days", value: "72" },
      { label: "Weekly", value: "168" },
    ],
  },
  MERIDIAN_REVIEW_AUTO_APPLY: {
    label: "Auto-Pause Weak Strategies",
    workspace: "environment",
    group: "autonomy",
    control: "toggle",
  },
  MERIDIAN_SHADOW_TRACKING: {
    label: "Shadow Trade Tracking",
    workspace: "environment",
    group: "autonomy",
    control: "toggle",
  },
  MERIDIAN_AI_CATALYST_VETO: {
    label: "AI Catalyst Entry Veto",
    workspace: "environment",
    group: "autonomy",
    control: "toggle",
  },

  // --- Sizing & Dynamic Stops ---
  MERIDIAN_RISK_PER_TRADE_PCT: {
    label: "Risk per Trade",
    workspace: "environment",
    group: "stops",
    control: "slider",
    min: 0.25,
    max: 5.0,
    step: 0.25,
    displayScale: 100,
    unit: "%",
  },
  MERIDIAN_KELLY_FRACTION: {
    label: "Kelly Multiplier",
    workspace: "environment",
    group: "stops",
    control: "slider",
    min: 5,
    max: 100,
    step: 5,
    displayScale: 100,
    unit: "%",
  },
  MERIDIAN_MAX_KELLY_CAP: {
    label: "Max Kelly Position Cap",
    workspace: "environment",
    group: "stops",
    control: "slider",
    min: 2,
    max: 35,
    step: 1,
    displayScale: 100,
    unit: "%",
  },
  MERIDIAN_ATR_SL_MULT: {
    label: "Stop-Loss Distance",
    workspace: "environment",
    group: "stops",
    control: "slider",
    min: 0.8,
    max: 4.5,
    step: 0.1,
    unit: "× ATR",
  },
  MERIDIAN_ATR_TP_MULT: {
    label: "Take-Profit Target",
    workspace: "environment",
    group: "stops",
    control: "slider",
    min: 1.5,
    max: 8.0,
    step: 0.1,
    unit: "× ATR",
  },
  MERIDIAN_TRAILING_ATR_MULT: {
    label: "Trailing Stop Cushion",
    workspace: "environment",
    group: "stops",
    control: "slider",
    min: 0.8,
    max: 3.5,
    step: 0.05,
    unit: "× ATR",
  },
  MERIDIAN_PARTIAL_TP_R: {
    label: "Partial Profit Trigger",
    workspace: "environment",
    group: "stops",
    control: "slider",
    min: 0.5,
    max: 3.0,
    step: 0.05,
    unit: "R",
  },
  MERIDIAN_PARTIAL_TP_FRACTION: {
    label: "Partial Scale-Out Size",
    workspace: "environment",
    group: "stops",
    control: "slider",
    min: 20,
    max: 90,
    step: 5,
    displayScale: 100,
    unit: "%",
  },
  MERIDIAN_BREAKEVEN_TRIGGER_R: {
    label: "Breakeven Lock Trigger",
    workspace: "environment",
    group: "stops",
    control: "slider",
    min: 0.5,
    max: 2.5,
    step: 0.05,
    unit: "R",
  },
  MERIDIAN_STALE_TRADE_BARS: {
    label: "Stale Trade Timeout",
    workspace: "environment",
    group: "stops",
    control: "slider",
    min: 4,
    max: 60,
    step: 1,
    unit: "bars",
  },
  MERIDIAN_DYNAMIC_STOPS: {
    label: "Dynamic Multi-Phase Stops",
    workspace: "environment",
    group: "stops",
    control: "toggle",
  },
  MERIDIAN_ALLOW_FRACTIONAL_EQUITIES: {
    label: "Fractional Equity Shares",
    workspace: "environment",
    group: "stops",
    control: "toggle",
  },
  MERIDIAN_MIN_ORDER_NOTIONAL: {
    label: "Minimum Order Size",
    workspace: "environment",
    group: "stops",
    control: "slider",
    min: 5,
    max: 500,
    step: 5,
    unit: "$",
    unitPrefix: true,
  },
  MERIDIAN_PYRAMIDING_ENABLED: {
    label: "Winner Pyramiding Enabled",
    workspace: "environment",
    group: "stops",
    control: "toggle",
  },
  MERIDIAN_MAX_PYRAMID_ADDS: {
    label: "Max Pyramid Adds Per Position",
    workspace: "environment",
    group: "stops",
    control: "slider",
    min: 0,
    max: 3,
    step: 1,
    unit: "adds",
  },

  // --- Risk Guardrails & Compliance ---
  MERIDIAN_MAX_DAILY_DRAWDOWN_PCT: {
    label: "Daily Kill-Switch Limit",
    workspace: "environment",
    group: "guardrails",
    control: "slider",
    min: 1,
    max: 15,
    step: 0.5,
    displayScale: 100,
    unit: "%",
  },
  MERIDIAN_MAX_PORTFOLIO_HEAT_PCT: {
    label: "Max Open Portfolio Heat",
    workspace: "environment",
    group: "guardrails",
    control: "slider",
    min: 1,
    max: 15,
    step: 0.5,
    displayScale: 100,
    unit: "%",
  },
  MERIDIAN_MAX_OPEN_POSITIONS: {
    label: "Max Concurrent Positions",
    workspace: "environment",
    group: "guardrails",
    control: "slider",
    min: 1,
    max: 20,
    step: 1,
    unit: "pos",
  },
  MERIDIAN_MAX_CORRELATED_POSITIONS: {
    label: "Max Same-Side Correlated",
    workspace: "environment",
    group: "guardrails",
    control: "slider",
    min: 1,
    max: 8,
    step: 1,
    unit: "pos",
  },
  MERIDIAN_CORRELATION_GUARD: {
    label: "Correlation Concentration Guard",
    workspace: "environment",
    group: "guardrails",
    control: "toggle",
  },
  MERIDIAN_MAX_PAIRWISE_CORR: {
    label: "Max Pairwise Return Correlation",
    workspace: "environment",
    group: "guardrails",
    control: "slider",
    min: 50,
    max: 98,
    step: 1,
    displayScale: 100,
    unit: "%",
  },
  MERIDIAN_MTF_ALIGNMENT: {
    label: "Multi-Timeframe Alignment",
    workspace: "environment",
    group: "guardrails",
    control: "toggle",
  },
  MERIDIAN_MTF_STRICT: {
    label: "Strict MTF Trend Filter",
    workspace: "environment",
    group: "guardrails",
    control: "toggle",
  },
  MERIDIAN_EQUITY_SESSION_GUARD: {
    label: "Equity Session Timing Guard",
    workspace: "environment",
    group: "guardrails",
    control: "toggle",
  },
  MERIDIAN_COST_EDGE_MAX_PCT: {
    label: "Max Cost-to-Edge Ratio",
    workspace: "environment",
    group: "guardrails",
    control: "slider",
    min: 5,
    max: 60,
    step: 1,
    displayScale: 100,
    unit: "%",
  },
  MERIDIAN_MAX_SYMBOL_EXPOSURE_PCT: {
    label: "Max Single-Asset Size",
    workspace: "environment",
    group: "guardrails",
    control: "slider",
    min: 5,
    max: 100,
    step: 5,
    displayScale: 100,
    unit: "%",
  },
  MERIDIAN_MAX_GROSS_LEVERAGE: {
    label: "Max Gross Leverage",
    workspace: "environment",
    group: "guardrails",
    control: "slider",
    min: 0.5,
    max: 4.0,
    step: 0.1,
    unit: "×",
  },
  MERIDIAN_SENTIMENT_VETO_THRESHOLD: {
    label: "Sentiment Block Cutoff",
    workspace: "environment",
    group: "guardrails",
    control: "slider",
    min: -1.0,
    max: 0.0,
    step: 0.05,
    unit: "score",
  },
  MERIDIAN_ACCOUNT_TYPE: {
    label: "Account Settlement Mode",
    workspace: "environment",
    group: "guardrails",
    control: "segmented",
    presets: [
      { label: "Cash (T+1)", value: "cash" },
      { label: "Margin", value: "margin" },
    ],
  },
  MERIDIAN_GFV_GUARD: {
    label: "Cash T+1 Settlement Guard",
    workspace: "environment",
    group: "guardrails",
    control: "toggle",
  },

  // --- Asset-Specific Rules ---
  MERIDIAN_CRYPTO_ALLOW_SHORT: {
    label: "Allow Crypto Margin Shorts",
    workspace: "environment",
    group: "assets",
    control: "toggle",
  },
  MERIDIAN_CRYPTO_MAKER_LIMIT: {
    label: "Prefer Crypto Maker Limits",
    workspace: "environment",
    group: "assets",
    control: "toggle",
  },
  MERIDIAN_FUTURES_INTRADAY_ONLY: {
    label: "Futures Intraday & EOD Flatten",
    workspace: "environment",
    group: "assets",
    control: "toggle",
  },
  MERIDIAN_FUTURES_MAX_MARGIN_PCT: {
    label: "Max Futures Margin Use",
    workspace: "environment",
    group: "assets",
    control: "slider",
    min: 10,
    max: 90,
    step: 5,
    displayScale: 100,
    unit: "%",
  },
  MERIDIAN_FUTURES_FLATTEN_MINS: {
    label: "CME EOD Flatten Lead Time",
    workspace: "environment",
    group: "assets",
    control: "slider",
    min: 5,
    max: 60,
    step: 5,
    unit: "min",
  },
  MERIDIAN_OPTIONS_AUTO_CONTRACTS: {
    label: "Auto-Route Options Contracts",
    workspace: "environment",
    group: "assets",
    control: "toggle",
  },
  MERIDIAN_OPTIONS_VERTICAL_SPREADS: {
    label: "Prefer Vertical Debit Spreads",
    workspace: "environment",
    group: "assets",
    control: "toggle",
  },
  MERIDIAN_OPTIONS_MIN_DTE: {
    label: "Options Min Days to Expiry",
    workspace: "environment",
    group: "assets",
    control: "slider",
    min: 1,
    max: 60,
    step: 1,
    unit: "d",
  },
  MERIDIAN_OPTIONS_MAX_DTE: {
    label: "Options Max Days to Expiry",
    workspace: "environment",
    group: "assets",
    control: "slider",
    min: 7,
    max: 120,
    step: 1,
    unit: "d",
  },
  MERIDIAN_OPTIONS_EXIT_DTE: {
    label: "Pin-Risk Auto-Exit DTE",
    workspace: "environment",
    group: "assets",
    control: "slider",
    min: 0,
    max: 14,
    step: 1,
    unit: "d",
  },
  MERIDIAN_OPTIONS_MAX_SPREAD_PCT: {
    label: "Max Option Bid-Ask Spread",
    workspace: "environment",
    group: "assets",
    control: "slider",
    min: 2,
    max: 35,
    step: 1,
    displayScale: 100,
    unit: "%",
  },
  MERIDIAN_OPTIONS_MIN_OI: {
    label: "Minimum Option Open Interest",
    workspace: "environment",
    group: "assets",
    control: "slider",
    min: 0,
    max: 2000,
    step: 25,
    unit: "OI",
  },

  // --- Alert Thresholds ---
  MERIDIAN_NOTIFICATIONS_ENABLED: {
    label: "Enable Critical Alert Notifications",
    workspace: "environment",
    group: "alert_rules",
    control: "toggle",
  },
  MERIDIAN_NOTIFY_BIG_WIN_USD: {
    label: "Big Win Alert Threshold",
    workspace: "environment",
    group: "alert_rules",
    control: "slider",
    min: 5,
    max: 500,
    step: 5,
    unit: "$",
    unitPrefix: true,
  },
  MERIDIAN_NOTIFY_BIG_LOSS_USD: {
    label: "Big Loss Alert Threshold",
    workspace: "environment",
    group: "alert_rules",
    control: "slider",
    min: 5,
    max: 500,
    step: 5,
    unit: "$",
    unitPrefix: true,
  },
  MERIDIAN_NOTIFY_DRAWDOWN_WARN_PCT: {
    label: "Drawdown Warning Threshold",
    workspace: "environment",
    group: "alert_rules",
    control: "slider",
    min: 0.5,
    max: 10,
    step: 0.25,
    displayScale: 100,
    unit: "%",
  },

  // --- Broker Credentials ---
  APCA_API_KEY_ID: {
    label: "API Key ID",
    workspace: "credentials",
    group: "broker_alpaca",
    control: "text",
    placeholder: "PK...",
  },
  APCA_API_SECRET_KEY: {
    label: "API Secret Key",
    workspace: "credentials",
    group: "broker_alpaca",
    control: "secret",
  },
  APCA_API_BASE_URL: {
    label: "Endpoint URL",
    workspace: "credentials",
    group: "broker_alpaca",
    control: "preset_text",
    presets: [
      { label: "Paper", value: "https://paper-api.alpaca.markets" },
      { label: "Live", value: "https://api.alpaca.markets" },
    ],
  },
  KRAKEN_API_KEY: {
    label: "API Key",
    workspace: "credentials",
    group: "broker_kraken",
    control: "text",
  },
  KRAKEN_API_SECRET: {
    label: "Private Secret",
    workspace: "credentials",
    group: "broker_kraken",
    control: "secret",
  },
  IBKR_BASE_URL: {
    label: "Client Portal URL",
    workspace: "credentials",
    group: "broker_ibkr",
    control: "text",
  },
  IBKR_ACCOUNT_ID: {
    label: "Account ID",
    workspace: "credentials",
    group: "broker_ibkr",
    control: "text",
    placeholder: "DU1234567",
  },
  IBKR_TWS_HOST: {
    label: "TWS / Gateway Host",
    workspace: "credentials",
    group: "broker_ibkr",
    control: "text",
  },
  IBKR_TWS_PORT: {
    label: "TWS Socket Port",
    workspace: "credentials",
    group: "broker_ibkr",
    control: "preset_text",
    presets: [
      { label: "Paper (7497)", value: "7497" },
      { label: "Live (7496)", value: "7496" },
    ],
  },
  TRADOVATE_USERNAME: {
    label: "Username",
    workspace: "credentials",
    group: "broker_tradovate",
    control: "text",
  },
  TRADOVATE_PASSWORD: {
    label: "Password",
    workspace: "credentials",
    group: "broker_tradovate",
    control: "secret",
  },
  TRADOVATE_CID: {
    label: "Client ID (CID)",
    workspace: "credentials",
    group: "broker_tradovate",
    control: "text",
  },
  TRADOVATE_SECRET: {
    label: "API Secret",
    workspace: "credentials",
    group: "broker_tradovate",
    control: "secret",
  },
  TRADOVATE_ENV: {
    label: "Environment",
    workspace: "credentials",
    group: "broker_tradovate",
    control: "segmented",
    presets: [
      { label: "Demo", value: "demo" },
      { label: "Live", value: "live" },
    ],
  },
  NINJATRADER_BRIDGE_URL: {
    label: "HTTP Bridge URL",
    workspace: "credentials",
    group: "broker_ninjatrader",
    control: "text",
    placeholder: "http://localhost:8085/oif",
  },
  NINJATRADER_ACCOUNT: {
    label: "Account Name",
    workspace: "credentials",
    group: "broker_ninjatrader",
    control: "text",
  },
  NINJATRADER_ATI_HOST: {
    label: "ATI Host",
    workspace: "credentials",
    group: "broker_ninjatrader",
    control: "text",
  },
  NINJATRADER_ATI_PORT: {
    label: "ATI Port",
    workspace: "credentials",
    group: "broker_ninjatrader",
    control: "text",
  },
  TASTYTRADE_USERNAME: {
    label: "Username",
    workspace: "credentials",
    group: "broker_tastytrade",
    control: "text",
  },
  TASTYTRADE_PASSWORD: {
    label: "Password",
    workspace: "credentials",
    group: "broker_tastytrade",
    control: "secret",
  },
  TASTYTRADE_ACCOUNT: {
    label: "Account Number",
    workspace: "credentials",
    group: "broker_tastytrade",
    control: "text",
  },
  TASTYTRADE_ENV: {
    label: "Environment",
    workspace: "credentials",
    group: "broker_tastytrade",
    control: "segmented",
    presets: [
      { label: "Sandbox", value: "sandbox" },
      { label: "Live", value: "live" },
    ],
  },

  // --- AI & CLI Credentials ---
  OPENROUTER_API_KEY: {
    label: "API Key",
    workspace: "credentials",
    group: "ai_openrouter",
    control: "secret",
  },
  OPENROUTER_MODEL: {
    label: "Model",
    workspace: "credentials",
    group: "ai_openrouter",
    control: "preset_text",
    presets: [
      { label: "Claude 3.5 Sonnet", value: "anthropic/claude-3.5-sonnet" },
      { label: "GPT-4o", value: "openai/gpt-4o" },
      { label: "DeepSeek R1", value: "deepseek/deepseek-r1" },
    ],
  },
  AI_GATEWAY_API_KEY: {
    label: "Gateway API Key",
    workspace: "credentials",
    group: "ai_vercel",
    control: "secret",
  },
  VERCEL_AI_GATEWAY_URL: {
    label: "Gateway URL",
    workspace: "credentials",
    group: "ai_vercel",
    control: "text",
  },
  VERCEL_AI_MODEL: {
    label: "Default Model",
    workspace: "credentials",
    group: "ai_vercel",
    control: "text",
  },
  LM_STUDIO_BASE_URL: {
    label: "Server URL",
    workspace: "credentials",
    group: "ai_lmstudio",
    control: "text",
  },
  LM_STUDIO_MODEL: {
    label: "Loaded Model Name",
    workspace: "credentials",
    group: "ai_lmstudio",
    control: "text",
  },
  LM_STUDIO_API_KEY: {
    label: "API Key (Optional)",
    workspace: "credentials",
    group: "ai_lmstudio",
    control: "secret",
  },
  CLAUDE_CLI_BIN: {
    label: "Claude CLI Binary",
    workspace: "credentials",
    group: "ai_cli",
    control: "text",
  },
  CODEX_CLI_BIN: {
    label: "Codex CLI Binary",
    workspace: "credentials",
    group: "ai_cli",
    control: "text",
  },
  AGY_CLI_BIN: {
    label: "Antigravity CLI Binary",
    workspace: "credentials",
    group: "ai_cli",
    control: "text",
  },
  HERMES_CLI_BIN: {
    label: "Hermes CLI Binary",
    workspace: "credentials",
    group: "ai_cli",
    control: "text",
  },

  // --- Webhooks & Notification Channels ---
  MERIDIAN_WEBHOOK_SECRET: {
    label: "Inbound HMAC Secret",
    workspace: "credentials",
    group: "webhook_tv",
    control: "secret",
  },
  TELEGRAM_BOT_TOKEN: {
    label: "Bot Token",
    workspace: "credentials",
    group: "notif_telegram",
    control: "secret",
  },
  TELEGRAM_CHAT_ID: {
    label: "Chat / Channel ID",
    workspace: "credentials",
    group: "notif_telegram",
    control: "text",
    placeholder: "-1001234567890",
  },
  DISCORD_WEBHOOK_URL: {
    label: "Channel Webhook URL",
    workspace: "credentials",
    group: "notif_discord",
    control: "secret",
  },
  SLACK_WEBHOOK_URL: {
    label: "Incoming Webhook URL",
    workspace: "credentials",
    group: "notif_slack",
    control: "secret",
  },
  NTFY_TOPIC_URL: {
    label: "Topic URL",
    workspace: "credentials",
    group: "notif_ntfy",
    control: "text",
    placeholder: "https://ntfy.sh/meridian-alerts",
  },
  NTFY_TOKEN: {
    label: "Bearer Token (Optional)",
    workspace: "credentials",
    group: "notif_ntfy",
    control: "secret",
  },
  MERIDIAN_ALERT_WEBHOOK_URL: {
    label: "Target Endpoint URL",
    workspace: "credentials",
    group: "notif_webhook",
    control: "secret",
  },
  MERIDIAN_ALERT_WEBHOOK_SECRET: {
    label: "Signing HMAC Secret",
    workspace: "credentials",
    group: "notif_webhook",
    control: "secret",
  },
};

export function resolveSettingMeta(v: SettingVariable): SettingUiMeta {
  const mapped = SETTING_UI_MAP[v.key];
  if (mapped) return mapped;

  if (v.is_custom || v.category === "custom") {
    return {
      label: v.label,
      workspace: "custom",
      group: "custom",
      control: v.is_secret ? "secret" : "text",
    };
  }
  if (v.category === "brokers" || v.category === "ai" || v.is_secret) {
    return {
      label: v.label,
      workspace: "credentials",
      group: v.category === "brokers" ? "broker_alpaca" : v.category === "ai" ? "ai_openrouter" : "notif_webhook",
      control: v.is_secret ? "secret" : "text",
    };
  }
  return {
    label: v.label,
    workspace: "environment",
    group: v.category === "risk" ? "guardrails" : v.category === "notifications" ? "alert_rules" : "engine",
    control: v.input_type === "boolean" ? "toggle" : v.input_type === "select" ? "select" : "text",
    presets: v.options.map((opt) => ({ label: opt, value: opt })),
  };
}

export function cleanNumberStr(num: number): string {
  if (!Number.isFinite(num)) return "0";
  return Number(num.toPrecision(10)).toString();
}

export function toDisplayNumber(raw: string, scale = 1): number {
  const n = Number(raw);
  if (!Number.isFinite(n)) return 0;
  return Number((n * scale).toPrecision(10));
}

export function fromDisplayNumber(displayVal: number, scale = 1): string {
  if (!Number.isFinite(displayVal)) return "0";
  return cleanNumberStr(displayVal / scale);
}
