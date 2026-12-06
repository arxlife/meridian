import type {
  AIHarnessInfo,
  AIHarnessTestResult,
  AIResponse,
  AuthLoginResponse,
  AuthStatus,
  AutonomyConfig,
  AutonomyStatusPayload,
  BacktestConfig,
  BacktestJob,
  BacktestProgressEvent,
  BacktestResult,
  BacktestRunSummary,
  Bar,
  BatchBenchmarkReport,
  BatchBenchmarkRequest,
  BlackoutWindow,
  BrokerAdapterInfo,
  CustomStrategyRules,
  DatasetInfo,
  DeskSummary,
  EngineStatus,
  EngineTimingState,
  InstrumentLookupItem,
  IntelligenceSnapshot,
  NewsItem,
  NotificationLogEntry,
  NotificationStatus,
  OptionChainRow,
  OptionGreeksResult,
  Order,
  OrderSide,
  OrderType,
  ComplianceReadiness,
  LiveOptionChain,
  OptionOrderResponse,
  OptionTradeSelection,
  OverviewAccountsPayload,
  Quote,
  ReconciliationReport,
  ReconciliationStatus,
  ReviewScheduleState,
  SentimentSummary,
  SessionReview,
  SettingsPayload,
  ShadowRecoveryItem,
  SignalFeedPayload,
  SignalStats,
  SnapshotFrame,
  StrategyAIAssistResponse,
  StrategyInfo,
  StrategyReviewRunResponse,
  StrategyReviewsPayload,
  StrategySignal,
  Timeframe,
  TradeJournalPayload,
  TradeTimelineDetail,
  TradeTimelineSummary,
  WalkForwardResult,
  WatchlistInfo,
  WebhookEvent,
} from "../types/meridian";

export const UNAUTHORIZED_EVENT = "meridian:unauthorized";

let unauthorizedHandler: ((detail?: { path?: string; code?: number }) => void) | null = null;

export function setUnauthorizedHandler(
  handler: ((detail?: { path?: string; code?: number }) => void) | null
): void {
  unauthorizedHandler = handler;
}

function notifyUnauthorized(detail?: { path?: string; code?: number }): void {
  if (typeof window !== "undefined") {
    window.dispatchEvent(new CustomEvent(UNAUTHORIZED_EVENT, { detail }));
  }
  unauthorizedHandler?.(detail);
}

async function req<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, {
    credentials: init?.credentials ?? "include",
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers ?? {}),
    },
  });
  const rawText = await res.text();
  if (!res.ok) {
    if (res.status === 401 && !path.startsWith("/api/auth/login")) {
      notifyUnauthorized({ path });
    }
    let msg = `HTTP ${res.status} (${path})`;
    if (rawText) {
      try {
        const errBody = JSON.parse(rawText);
        const detail = errBody.detail
          ? typeof errBody.detail === "string"
            ? errBody.detail
            : JSON.stringify(errBody.detail)
          : rawText;
        msg = `HTTP ${res.status}: ${detail}`;
      } catch {
        msg = `HTTP ${res.status}: ${rawText.slice(0, 300)}`;
      }
    }
    throw new Error(msg);
  }
  return (rawText ? JSON.parse(rawText) : null) as T;
}

export const getAuthStatus = (): Promise<AuthStatus> => req<AuthStatus>("/api/auth/status");

export const loginAuth = (password: string): Promise<AuthLoginResponse> =>
  req<AuthLoginResponse>("/api/auth/login", {
    method: "POST",
    body: JSON.stringify({ password }),
  });

export const logoutAuth = (): Promise<AuthLoginResponse> =>
  req<AuthLoginResponse>("/api/auth/logout", { method: "POST" });

export const runBatchBenchmark = (payload: BatchBenchmarkRequest): Promise<BatchBenchmarkReport> =>
  req<BatchBenchmarkReport>("/api/lab/benchmark", {
    method: "POST",
    body: JSON.stringify(payload),
  });

export const getLatestBenchmark = (): Promise<BatchBenchmarkReport> =>
  req<BatchBenchmarkReport>("/api/lab/benchmark/latest");

export const api = {
  getStatus: () => req<EngineStatus>("/api/status"),
  startEngine: () => req<EngineStatus>("/api/engine/start", { method: "POST" }),
  stopEngine: () => req<EngineStatus>("/api/engine/stop", { method: "POST" }),
  stepEngine: () => req<SnapshotFrame>("/api/engine/step", { method: "POST" }),
  setKillSwitch: (active: boolean, reason = "Terminal emergency kill switch") =>
    req<EngineStatus>("/api/engine/kill-switch", {
      method: "POST",
      body: JSON.stringify({ active, reason }),
    }),

  getQuotes: () => req<Quote[]>("/api/market/quotes"),
  getBars: (symbol: string, limit = 240, timeframe: Timeframe = "1h") =>
    req<Bar[]>(`/api/market/bars/${encodeURIComponent(symbol)}?limit=${limit}&timeframe=${timeframe}`),

  getPortfolio: () => req<SnapshotFrame>("/api/portfolio"),
  previewRiskSize: (symbol: string, side: OrderSide) =>
    req<{
      final_qty: number;
      atr_qty: number;
      kelly_qty: number;
      stop_loss: number;
      take_profit: number;
      risk_dollars: number;
      kelly_fraction_used: number;
      sentiment_score: number;
    }>("/api/risk/size-preview", {
      method: "POST",
      body: JSON.stringify({ symbol, side }),
    }),

  placeOrder: (payload: {
    symbol: string;
    side: OrderSide;
    qty?: number;
    order_type: OrderType;
    limit_price?: number;
    stop_price?: number;
    broker?: string;
    auto_size?: boolean;
    stop_loss?: number;
    take_profit?: number;
  }) => req<Order>("/api/orders", { method: "POST", body: JSON.stringify(payload) }),

  cancelOrder: (orderId: string) => req<Order>(`/api/orders/${encodeURIComponent(orderId)}`, { method: "DELETE" }),
  closePosition: (symbol: string) =>
    req<Order>(`/api/positions/${encodeURIComponent(symbol)}/close`, { method: "POST" }),

  getStrategies: () => req<StrategyInfo[]>("/api/strategies"),
  toggleStrategy: (strategyId: string) =>
    req<StrategyInfo>(`/api/strategies/${encodeURIComponent(strategyId)}/toggle`, { method: "POST" }),
  getSignals: () => req<StrategySignal[]>("/api/strategies/signals"),
  getStrategyVersions: (strategyId: string) =>
    req<Array<{ strategy_id: string; version: number; params: Record<string, unknown>; source: string; note: string; created_at: string }>>(
      `/api/strategies/${encodeURIComponent(strategyId)}/versions`
    ),
  rollbackStrategy: (strategyId: string, version: number) =>
    req<StrategyInfo>(`/api/strategies/${encodeURIComponent(strategyId)}/rollback`, {
      method: "POST",
      body: JSON.stringify({ version }),
    }),

  getLabRuns: () => req<WalkForwardResult[]>("/api/lab/runs"),
  runWalkForward: (payload: {
    strategy_id: string;
    symbol: string;
    n_folds: number;
    train_ratio: number;
    embargo_bars: number;
    auto_promote: boolean;
  }) => req<WalkForwardResult>("/api/lab/run", { method: "POST", body: JSON.stringify(payload) }),
  promoteLabRun: (runId: string) =>
    req<WalkForwardResult>(`/api/lab/runs/${encodeURIComponent(runId)}/promote`, { method: "POST" }),

  priceOption: (payload: {
    spot: number;
    strike: number;
    dte_days: number;
    rate: number;
    volatility: number;
    option_type: "call" | "put";
    dividend_yield: number;
  }) => req<OptionGreeksResult>("/api/options/price", { method: "POST", body: JSON.stringify(payload) }),

  solveImpliedVol: (payload: {
    market_price: number;
    spot: number;
    strike: number;
    dte_days: number;
    rate: number;
    option_type: "call" | "put";
    dividend_yield: number;
  }) => req<{ implied_volatility: number; greeks: OptionGreeksResult }>("/api/options/iv", { method: "POST", body: JSON.stringify(payload) }),

  getOptionChain: (symbol: string, dteDays = 30) =>
    req<{ symbol: string; spot: number; dte_days: number; base_vol: number; chain: OptionChainRow[] }>(
      `/api/options/chain/${encodeURIComponent(symbol)}?dte_days=${dteDays}`
    ),

  getPortfolioGreeks: () =>
    req<{ net_delta: number; net_gamma: number; net_vega: number; net_theta: number; net_rho: number; dollar_delta: number }>(
      "/api/options/portfolio-greeks"
    ),

  getNews: () => req<NewsItem[]>("/api/news"),
  getSentiment: () => req<SentimentSummary>("/api/news/sentiment"),
  ingestNews: (payload: { headline: string; body: string; source?: string; symbols?: string[] }) =>
    req<NewsItem>("/api/news/ingest", { method: "POST", body: JSON.stringify(payload) }),
  syncLiveNews: () =>
    req<{ ingested: number; sources: string[]; total_items: number }>("/api/news/sync", { method: "POST" }),

  getAdapters: () => req<BrokerAdapterInfo[]>("/api/adapters"),
  setActiveAdapter: (adapterId: string) =>
    req<BrokerAdapterInfo>("/api/adapters/active", { method: "POST", body: JSON.stringify({ adapter_id: adapterId }) }),
  checkAdapterHealth: (adapterId: string) =>
    req<Record<string, unknown>>(`/api/adapters/${encodeURIComponent(adapterId)}/health`),

  sendWebhookAlert: (payload: Record<string, unknown>) =>
    req<Record<string, unknown>>("/api/webhooks/tradingview", { method: "POST", body: JSON.stringify(payload) }),
  getWebhookEvents: () => req<WebhookEvent[]>("/api/webhooks/events"),

  getAIHarnesses: () => req<AIHarnessInfo[]>("/api/ai/harnesses"),
  runAIComplete: (payload: {
    harness_id?: string;
    prompt: string;
    template?: string;
    symbol?: string;
  }) => req<AIResponse>("/api/ai/complete", { method: "POST", body: JSON.stringify(payload) }),
  getAIHistory: () => req<Array<AIResponse & { prompt: string }>>("/api/ai/history"),

  getSettings: () => req<SettingsPayload>("/api/settings"),
  updateSettings: (
    updates: Array<{
      key: string;
      value: string;
      is_secret?: boolean;
      category?: string;
      description?: string;
    }>
  ) => req<SettingsPayload>("/api/settings", { method: "PUT", body: JSON.stringify({ updates }) }),
  deleteSetting: (key: string) =>
    req<SettingsPayload>(`/api/settings/${encodeURIComponent(key)}`, { method: "DELETE" }),
  generateWebhookSecret: () =>
    req<SettingsPayload>("/api/settings/generate-webhook-secret", { method: "POST" }),

  // Dynamic Instruments & Categorized Watchlists
  lookupInstruments: (query: string, broker = "auto") =>
    req<InstrumentLookupItem[]>(
      `/api/instruments/lookup?query=${encodeURIComponent(query)}&broker=${encodeURIComponent(broker)}`
    ),
  addInstrument: (payload: {
    symbol: string;
    name?: string;
    asset_class?: string;
    exchange?: string;
    contract_multiplier?: number;
    spread_bps?: number;
    base_price?: number;
    annual_vol?: number;
    pair_benchmark?: string | null;
    watchlist_id?: string | null;
    fetch_real?: boolean;
  }) => req<{ quote: Quote; watchlists: WatchlistInfo[] }>("/api/instruments", { method: "POST", body: JSON.stringify(payload) }),
  deleteInstrument: (symbol: string) =>
    req<{ removed: string; quotes: Quote[]; watchlists: WatchlistInfo[] }>(
      `/api/instruments/${encodeURIComponent(symbol)}`,
      { method: "DELETE" }
    ),

  getWatchlists: (category?: string) =>
    req<WatchlistInfo[]>(category ? `/api/watchlists?category=${encodeURIComponent(category)}` : "/api/watchlists"),
  createWatchlist: (payload: {
    watchlist_id?: string;
    name: string;
    category: "custom" | "paper" | "live";
    description?: string;
    symbols?: string[];
  }) => req<WatchlistInfo>("/api/watchlists", { method: "POST", body: JSON.stringify(payload) }),
  deleteWatchlist: (watchlistId: string) =>
    req<{ deleted: string; watchlists: WatchlistInfo[] }>(`/api/watchlists/${encodeURIComponent(watchlistId)}`, {
      method: "DELETE",
    }),
  addWatchlistSymbol: (watchlistId: string, symbol: string) =>
    req<WatchlistInfo>(`/api/watchlists/${encodeURIComponent(watchlistId)}/symbols`, {
      method: "POST",
      body: JSON.stringify({ symbol }),
    }),
  removeWatchlistSymbol: (watchlistId: string, symbol: string) =>
    req<WatchlistInfo>(
      `/api/watchlists/${encodeURIComponent(watchlistId)}/symbols/${encodeURIComponent(symbol)}`,
      { method: "DELETE" }
    ),

  // Market Data Vault & Download
  getDatasets: () => req<DatasetInfo[]>("/api/data/datasets"),
  fetchMarketData: (payload: { symbol: string; timeframe: Timeframe; limit: number; source: string }) =>
    req<{ symbol: string; timeframe: string; source: string; bar_count: number; start_ts?: string; end_ts?: string }>(
      "/api/data/fetch",
      { method: "POST", body: JSON.stringify(payload) }
    ),
  importMarketData: (payload: { symbol: string; timeframe: Timeframe; csv_text?: string; bars?: Bar[] }) =>
    req<{ symbol: string; timeframe: string; imported: number }>("/api/data/import", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  downloadDataUrl: (symbol: string, timeframe: string, format: "csv" | "json" = "csv") =>
    `/api/data/download/${encodeURIComponent(symbol)}?timeframe=${encodeURIComponent(timeframe)}&format=${format}&limit=2000`,

  // AI / CLI Harness Diagnostics
  testAIHarness: (harnessId: string, livePrompt = false) =>
    req<AIHarnessTestResult>(`/api/ai/harnesses/${encodeURIComponent(harnessId)}/test`, {
      method: "POST",
      body: JSON.stringify({ live_prompt: livePrompt }),
    }),
  testAllAIHarnesses: (livePrompt = false) =>
    req<AIHarnessTestResult[]>("/api/ai/harnesses/test-all", {
      method: "POST",
      body: JSON.stringify({ live_prompt: livePrompt }),
    }),

  // Custom Strategy Builder & AI Assistance
  createCustomStrategy: (payload: {
    name: string;
    rules: CustomStrategyRules;
    params?: Record<string, number | string>;
    category?: string;
    description?: string;
    timeframe?: string;
    supported_assets?: string[];
    source?: string;
    note?: string;
  }) => req<StrategyInfo>("/api/strategies/custom", { method: "POST", body: JSON.stringify(payload) }),
  reviseCustomStrategy: (
    strategyId: string,
    payload: {
      rules?: CustomStrategyRules;
      params?: Record<string, number | string>;
      name?: string;
      category?: string;
      description?: string;
      timeframe?: string;
      source?: string;
      note?: string;
    }
  ) =>
    req<StrategyInfo>(`/api/strategies/custom/${encodeURIComponent(strategyId)}`, {
      method: "PUT",
      body: JSON.stringify(payload),
    }),
  deleteCustomStrategy: (strategyId: string) =>
    req<{ deleted: string }>(`/api/strategies/custom/${encodeURIComponent(strategyId)}`, { method: "DELETE" }),
  aiAssistStrategy: (payload: {
    prompt: string;
    strategy_id?: string | null;
    harness_id?: string | null;
    backtest_summary?: Record<string, unknown> | null;
  }) => req<StrategyAIAssistResponse>("/api/strategies/ai-assist", { method: "POST", body: JSON.stringify(payload) }),

  // Backtesting Engine
  runBacktest: (cfg: BacktestConfig, sync = false) =>
    req<BacktestJob | BacktestResult>(`/api/backtest/run?sync=${sync ? "true" : "false"}`, {
      method: "POST",
      body: JSON.stringify(cfg),
    }),
  getBacktestJob: (jobId: string) => req<BacktestJob>(`/api/backtest/jobs/${encodeURIComponent(jobId)}`),
  getBacktestRuns: (limit = 30) => req<BacktestRunSummary[]>(`/api/backtest/runs?limit=${limit}`),
  getBacktestRun: (runId: string) => req<BacktestRunSummary & { result?: BacktestResult | null }>(`/api/backtest/runs/${encodeURIComponent(runId)}`),

  // Paper Account Controls & Multi-Broker Mode Switcher
  paperReset: (payload?: { initial_capital?: number; clear_history?: boolean }) =>
    req<SnapshotFrame>("/api/paper/reset", { method: "POST", body: JSON.stringify(payload ?? {}) }),
  paperAdjustBalance: (payload: { amount: number; mode: "set" | "deposit" | "withdraw" }) =>
    req<SnapshotFrame>("/api/paper/balance", { method: "POST", body: JSON.stringify(payload) }),
  applyAccountProfile: (payload: { profile: string; reset_balance?: boolean; clear_history?: boolean }) =>
    req<SnapshotFrame>("/api/paper/profile", { method: "POST", body: JSON.stringify(payload) }),
  getOverviewAccounts: () => req<OverviewAccountsPayload>("/api/overview/accounts"),
  switchMode: (payload: { mode: "paper" | "live"; broker?: string | null }) =>
    req<SnapshotFrame>("/api/mode", { method: "POST", body: JSON.stringify(payload) }),

  // Dynamic Trade-Type Desks & Autonomy Intelligence
  getDeskSummary: (assetClass = "all", strategyId = "all") =>
    req<DeskSummary>(
      `/api/desks/summary?asset_class=${encodeURIComponent(assetClass)}&strategy_id=${encodeURIComponent(strategyId)}`
    ),
  getAutonomyConfig: () => req<AutonomyStatusPayload>("/api/autonomy/config"),
  updateAutonomyConfig: (cfg: AutonomyConfig) =>
    req<AutonomyStatusPayload>("/api/autonomy/config", { method: "PUT", body: JSON.stringify(cfg) }),
  getTradeJournal: (params?: { asset_class?: string; strategy_id?: string; broker?: string; limit?: number }) => {
    const q = new URLSearchParams();
    if (params?.asset_class && params.asset_class !== "all") q.set("asset_class", params.asset_class);
    if (params?.strategy_id && params.strategy_id !== "all") q.set("strategy_id", params.strategy_id);
    if (params?.broker && params.broker !== "all") q.set("broker", params.broker);
    if (params?.limit) q.set("limit", String(params.limit));
    const qs = q.toString();
    return req<TradeJournalPayload>(`/api/autonomy/journal${qs ? `?${qs}` : ""}`);
  },
  getSessionReviews: (limit = 50) => req<SessionReview[]>(`/api/autonomy/reviews?limit=${limit}`),
  generateSessionReview: (payload?: { use_ai?: boolean; harness_id?: string | null }) =>
    req<SessionReview>("/api/autonomy/review", { method: "POST", body: JSON.stringify(payload ?? {}) }),
  applySessionReview: (reviewId: string) =>
    req<{ review: SessionReview; applied_changes: string[]; autonomy_config: AutonomyConfig }>(
      `/api/autonomy/reviews/${encodeURIComponent(reviewId)}/apply`,
      { method: "POST" }
    ),
  getAutonomyIntelligence: () => req<IntelligenceSnapshot>("/api/autonomy/intelligence"),
  getShadowStatus: () => req<{ summary: ShadowRecoveryItem[]; trades: Record<string, unknown>[] }>("/api/autonomy/shadow"),
  listBlackouts: () => req<{ windows: BlackoutWindow[] }>("/api/autonomy/blackouts"),
  createBlackout: (payload: {
    title: string;
    scope?: string;
    symbol?: string | null;
    start_at: string;
    end_at: string;
    reason?: string;
  }) => req<BlackoutWindow>("/api/autonomy/blackouts", { method: "POST", body: JSON.stringify(payload) }),
  deleteBlackout: (blackoutId: string) =>
    req<{ deleted: string }>(`/api/autonomy/blackouts/${encodeURIComponent(blackoutId)}`, { method: "DELETE" }),
  setMarketDataMode: (mode: "live" | "simulated") =>
    req<SnapshotFrame>("/api/market/data-mode", { method: "POST", body: JSON.stringify({ mode }) }),
  syncLiveMarketData: () =>
    req<{ synced: number; total: number; live_quotes_count?: number; sources: Record<string, string>; synced_at?: string | null }>(
      "/api/market/sync-live",
      { method: "POST" }
    ),

  // Live Options Chains & Defined-Risk Contracts
  getLiveOptionChain: (symbol: string, dteDays = 30, expiry?: string) => {
    const qs = new URLSearchParams({ dte_days: String(dteDays) });
    if (expiry) qs.set("expiry", expiry);
    return req<LiveOptionChain>(`/api/options/live-chain/${encodeURIComponent(symbol)}?${qs.toString()}`);
  },
  selectOptionContract: (payload: { symbol: string; side?: "buy" | "sell"; dte_days?: number; expiry?: string }) =>
    req<OptionTradeSelection>("/api/options/select-contract", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  placeOptionOrder: (payload: {
    symbol: string;
    side?: "buy" | "sell";
    dte_days?: number;
    expiry?: string;
    structure?: string;
    occ_symbol?: string;
    short_occ_symbol?: string;
    qty?: number;
    limit_price?: number;
  }) =>
    req<OptionOrderResponse>("/api/options/order", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  // Compliance Readiness, Real-Time Signaling Engine & Historical Trade Timeline
  getComplianceReadiness: () => req<ComplianceReadiness>("/api/compliance/readiness"),
  getSignalsFeed: (params?: {
    symbol?: string;
    strategy_id?: string;
    asset_class?: string;
    status?: string;
    action?: string;
    executed?: boolean;
    search?: string;
    limit?: number;
  }) => {
    const qs = new URLSearchParams();
    if (params?.symbol) qs.set("symbol", params.symbol);
    if (params?.strategy_id && params.strategy_id !== "all") qs.set("strategy_id", params.strategy_id);
    if (params?.asset_class && params.asset_class !== "all") qs.set("asset_class", params.asset_class);
    if (params?.status && params.status !== "all") qs.set("status", params.status);
    if (params?.action && params.action !== "all") qs.set("action", params.action);
    if (params?.executed !== undefined) qs.set("executed", String(params.executed));
    if (params?.search) qs.set("search", params.search);
    if (params?.limit) qs.set("limit", String(params.limit));
    return req<SignalFeedPayload>(`/api/signals?${qs.toString()}`);
  },
  getSignalStats: () => req<SignalStats>("/api/signals/stats"),
  scanSignals: () => req<SignalFeedPayload>("/api/signals/scan", { method: "POST" }),
  getTradeTimelines: (params?: { asset_class?: string; status?: string; search?: string; limit?: number }) => {
    const qs = new URLSearchParams();
    if (params?.asset_class && params.asset_class !== "all") qs.set("asset_class", params.asset_class);
    if (params?.status && params.status !== "all") qs.set("status", params.status);
    if (params?.search) qs.set("search", params.search);
    if (params?.limit) qs.set("limit", String(params.limit));
    return req<{ trades: TradeTimelineSummary[] }>(`/api/trades/timelines?${qs.toString()}`);
  },
  getTradeTimelineDetail: (tradeId: string) =>
    req<TradeTimelineDetail>(`/api/trades/${encodeURIComponent(tradeId)}/timeline`),

  // Engine Real-Time Candle & Tick Timing Controls
  getEngineTiming: () => req<EngineTimingState>("/api/engine/timing"),
  updateEngineTiming: (payload: {
    bar_timeframe?: string;
    tick_interval?: number;
    sim_time_scale?: number;
  }) => req<EngineTimingState>("/api/engine/timing", { method: "PUT", body: JSON.stringify(payload) }),

  // Crash Recovery & Orphan Position Reconciliation
  getReconciliationStatus: () => req<ReconciliationStatus>("/api/reconciliation/status"),
  runReconciliation: (brokers?: string[]) =>
    req<ReconciliationReport>("/api/reconciliation/run", {
      method: "POST",
      body: JSON.stringify(brokers ? { brokers } : {}),
    }),

  // Scheduled Strategy Performance Reviews
  getStrategyReviews: (params?: { strategy_id?: string; limit?: number }) => {
    const qs = new URLSearchParams();
    if (params?.strategy_id) qs.set("strategy_id", params.strategy_id);
    if (params?.limit) qs.set("limit", String(params.limit));
    const q = qs.toString();
    return req<StrategyReviewsPayload>(`/api/autonomy/strategy-reviews${q ? `?${q}` : ""}`);
  },
  runStrategyReview: (payload?: { window_days?: number; auto_apply?: boolean }) =>
    req<StrategyReviewRunResponse>("/api/autonomy/strategy-reviews/run", {
      method: "POST",
      body: JSON.stringify(payload ?? {}),
    }),
  updateReviewSchedule: (payload: { enabled?: boolean; interval_hours?: number; auto_apply?: boolean }) =>
    req<ReviewScheduleState>("/api/autonomy/review-schedule", {
      method: "PUT",
      body: JSON.stringify(payload),
    }),

  // Notifications & Alerts
  getNotificationStatus: () => req<NotificationStatus>("/api/notifications/status"),
  getNotificationHistory: (limit = 100) => req<NotificationLogEntry[]>(`/api/notifications/history?limit=${limit}`),
  sendTestNotification: () => req<NotificationLogEntry>("/api/notifications/test", { method: "POST" }),
  updateNotificationRules: (payload: {
    enabled?: boolean;
    notify_big_win_usd?: number;
    notify_big_loss_usd?: number;
    notify_drawdown_warn_pct?: number;
    notify_kill_switch?: boolean;
    notify_reconciliation?: boolean;
    notify_strategy_changes?: boolean;
    notify_scheduled_reviews?: boolean;
    cooldown_sec?: number;
  }) => req<NotificationStatus>("/api/notifications/rules", { method: "PUT", body: JSON.stringify(payload) }),

  // Operator Auth & Batch Walk-Forward Benchmark
  getAuthStatus,
  loginAuth,
  logoutAuth,
  runBatchBenchmark,
  getLatestBenchmark,
};

export function createMeridianSocket(
  onFrame: (frame: SnapshotFrame) => void,
  onStatusChange: (connected: boolean) => void,
  onProgress?: (msg: BacktestProgressEvent) => void,
  onUnauthorizedClose?: (ev: CloseEvent) => void,
  onQuotes?: (quotes: Quote[]) => void
): () => void {
  let closedByCaller = false;
  let ws: WebSocket | null = null;
  let retryTimer: number | null = null;
  let pingTimer: number | null = null;

  const connect = () => {
    if (closedByCaller) return;
    if (retryTimer) {
      clearTimeout(retryTimer);
      retryTimer = null;
    }
    const proto = window.location.protocol === "https:" ? "wss" : "ws";
    const url = `${proto}://${window.location.host}/ws`;
    ws = new WebSocket(url);

    ws.onopen = () => {
      onStatusChange(true);
      pingTimer = window.setInterval(() => {
        if (ws && ws.readyState === WebSocket.OPEN) {
          ws.send("ping");
        }
      }, 15000);
    };

    ws.onmessage = (ev) => {
      try {
        const data = JSON.parse(ev.data);
        if (data && (data.type === "snapshot" || data.type === "connected")) {
          onFrame(data as SnapshotFrame);
        } else if (data && data.type === "quotes" && Array.isArray(data.quotes) && onQuotes) {
          onQuotes(data.quotes as Quote[]);
        } else if (data && data.type === "backtest_progress" && onProgress) {
          onProgress(data as BacktestProgressEvent);
        }
      } catch {
        // ignore heartbeat/non-snapshot frames
      }
    };

    ws.onclose = (ev) => {
      onStatusChange(false);
      if (pingTimer) {
        clearInterval(pingTimer);
        pingTimer = null;
      }
      if (ev.code === 4401) {
        closedByCaller = true;
        if (retryTimer) {
          clearTimeout(retryTimer);
          retryTimer = null;
        }
        notifyUnauthorized({ path: "/ws", code: 4401 });
        onUnauthorizedClose?.(ev);
        return;
      }
      if (!closedByCaller) {
        retryTimer = window.setTimeout(connect, 2500);
      }
    };

    ws.onerror = () => {
      if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) {
        ws.close();
      }
    };
  };

  connect();

  return () => {
    closedByCaller = true;
    if (pingTimer) clearInterval(pingTimer);
    if (retryTimer) clearTimeout(retryTimer);
    ws?.close();
  };
}
