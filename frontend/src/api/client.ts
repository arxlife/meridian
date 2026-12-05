import type {
  AIHarnessInfo,
  AIResponse,
  Bar,
  BrokerAdapterInfo,
  EngineStatus,
  NewsItem,
  OptionChainRow,
  OptionGreeksResult,
  Order,
  OrderSide,
  OrderType,
  Quote,
  SentimentSummary,
  SettingsPayload,
  SnapshotFrame,
  StrategyInfo,
  StrategySignal,
  WalkForwardResult,
  WebhookEvent,
} from "../types/meridian";

async function req<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers ?? {}),
    },
  });
  const rawText = await res.text();
  if (!res.ok) {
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
  getBars: (symbol: string, limit = 160) => req<Bar[]>(`/api/market/bars/${encodeURIComponent(symbol)}?limit=${limit}`),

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
};

export function createMeridianSocket(
  onFrame: (frame: SnapshotFrame) => void,
  onStatusChange: (connected: boolean) => void
): () => void {
  let closedByCaller = false;
  let ws: WebSocket | null = null;
  let retryTimer: number | null = null;
  let pingTimer: number | null = null;

  const connect = () => {
    if (closedByCaller) return;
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
        if (data && data.type === "snapshot") {
          onFrame(data as SnapshotFrame);
        }
      } catch {
        // ignore heartbeat/non-snapshot frames
      }
    };

    ws.onclose = () => {
      onStatusChange(false);
      if (pingTimer) {
        clearInterval(pingTimer);
        pingTimer = null;
      }
      if (!closedByCaller) {
        retryTimer = window.setTimeout(connect, 2500);
      }
    };

    ws.onerror = () => {
      ws?.close();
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
