import React, { useCallback, useEffect, useMemo, useState } from "react";
import { api } from "../api/client";
import type {
  Bar,
  SignalStats,
  StrategySignal,
  TradeEvent,
  TradeTimelineDetail,
  TradeTimelineSummary,
} from "../types/meridian";
import { computeDynamicTimeTicks, formatDynamicTimeLabel } from "../utils/timeAxis";
import { useContainerWidth } from "../utils/useContainerWidth";

interface SignalsViewProps {
  recentSignals?: StrategySignal[];
  focusedTradeId?: string | null;
  onSelectSymbol?: (sym: string) => void;
  onNotify: (msg: string, isError?: boolean) => void;
}

const OUTCOME_CLASS: Record<string, string> = {
  executed: "tag-emerald",
  blocked: "tag-crimson",
  skipped: "tag-amber",
  flipped_exit: "tag-sky",
  simulated_ready: "tag-muted",
  evaluated: "tag-muted",
};

const EVENT_COLORS: Record<string, string> = {
  signal_generated: "#38bdf8",
  risk_approved: "#60a5fa",
  order_submitted: "#94a3b8",
  order_filled: "#10b981",
  stop_updated: "#f59e0b",
  partial_take_profit: "#34d399",
  eod_margin_flatten: "#fb923c",
  expiration_exit: "#f472b6",
  position_closed: "#ef4444",
};

function formatDuration(sec?: number): string {
  if (!sec || sec <= 0) return "—";
  if (sec < 60) return `${sec.toFixed(0)}s`;
  if (sec < 3600) return `${Math.floor(sec / 60)}m ${Math.floor(sec % 60)}s`;
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  return `${h}h ${m}m`;
}

function TradeReplayChart({ detail }: { detail: TradeTimelineDetail }) {
  const { trade, events, bars } = detail;
  const [wrapEl, setWrapEl] = useState<HTMLDivElement | null>(null);
  const measuredW = useContainerWidth(wrapEl, 760);

  const model = useMemo(() => {
    const W = Math.max(300, measuredW);
    const compact = W < 500;
    const H = compact ? 195 : 220;
    const PAD_L = compact ? 44 : 56;
    const PAD_R = compact ? 10 : 16;
    const PAD_T = 18;
    const PAD_B = 28;

    const plotBars: Array<{ ts: number; close: number; high: number; low: number; label: string }> = (bars || [])
      .map((b: Bar) => ({
        ts: Date.parse(b.timestamp) || 0,
        close: Number(b.close),
        high: Number(b.high),
        low: Number(b.low),
        label: b.timestamp.slice(5, 16).replace("T", " "),
      }))
      .filter((b) => Number.isFinite(b.close) && b.close > 0);

    const priceEvents = events
      .filter((e) => e.price != null && Number.isFinite(e.price) && Number(e.price) > 0)
      .map((e) => ({
        ...e,
        ts: Date.parse(e.timestamp) || 0,
      }));

    // Build fallback series from trade + events if no historical bars exist
    if (plotBars.length < 2) {
      const pts: Array<{ ts: number; close: number; high: number; low: number; label: string }> = priceEvents.map((e) => ({
        ts: e.ts,
        close: Number(e.price),
        high: Number(e.price),
        low: Number(e.price),
        label: e.timestamp.slice(11, 19),
      }));
      if (trade && pts.length === 1) {
        pts.push({
          ts: pts[0].ts + 60_000,
          close: Number(trade.exit_price ?? trade.market_price),
          high: Number(trade.exit_price ?? trade.market_price),
          low: Number(trade.exit_price ?? trade.market_price),
          label: "Current",
        });
      }
      if (pts.length < 2) {
        return null;
      }
      plotBars.push(...pts);
    }

    const prices: number[] = [];
    for (const b of plotBars) {
      prices.push(b.high, b.low, b.close);
    }
    if (trade?.entry_price) prices.push(trade.entry_price);
    if (trade?.exit_price) prices.push(trade.exit_price);
    if (trade?.take_profit_1) prices.push(trade.take_profit_1);
    if (trade?.stop_loss) prices.push(trade.stop_loss);
    for (const ev of events) {
      if (ev.price) prices.push(ev.price);
      if (ev.stop_loss) prices.push(ev.stop_loss);
    }

    const rawMin = Math.min(...prices);
    const rawMax = Math.max(...prices);
    const span = Math.max(rawMax - rawMin, rawMax * 0.005, 0.01);
    const pMin = rawMin - span * 0.12;
    const pMax = rawMax + span * 0.12;

    const toY = (px: number) => PAD_T + ((pMax - px) / Math.max(pMax - pMin, 1e-9)) * (H - PAD_T - PAD_B);
    const n = plotBars.length;
    const toBarX = (idx: number) => PAD_L + (idx / Math.max(n - 1, 1)) * (W - PAD_L - PAD_R);

    const polyPoints = plotBars.map((b, i) => `${toBarX(i).toFixed(1)},${toY(b.close).toFixed(1)}`).join(" ");

    // Align timestamps onto bar indices for events and stepped stop line
    const firstTs = plotBars[0].ts;
    const lastTs = plotBars[n - 1].ts;
    const toEventX = (ts: number, fallbackIdx: number) => {
      if (lastTs > firstTs && ts >= firstTs && ts <= lastTs) {
        return PAD_L + ((ts - firstTs) / (lastTs - firstTs)) * (W - PAD_L - PAD_R);
      }
      if (ts > lastTs) {
        return W - PAD_R - 4;
      }
      return PAD_L + (fallbackIdx / Math.max(events.length, 1)) * (W - PAD_L - PAD_R) * 0.5 + (W - PAD_L - PAD_R) * 0.45;
    };

    const stopEvents = events
      .filter((e) => e.stop_loss != null && Number.isFinite(e.stop_loss))
      .map((e, i) => ({
        x: toEventX(Date.parse(e.timestamp) || 0, i),
        y: toY(Number(e.stop_loss)),
        sl: Number(e.stop_loss),
        mode: e.stop_mode || "",
      }));

    // Stepped stop-loss polyline extending rightwards
    let slPath = "";
    if (stopEvents.length > 0) {
      const parts: string[] = [];
      stopEvents.forEach((pt, idx) => {
        if (idx === 0) {
          parts.push(`M ${pt.x.toFixed(1)} ${pt.y.toFixed(1)}`);
        } else {
          parts.push(`L ${pt.x.toFixed(1)} ${stopEvents[idx - 1].y.toFixed(1)}`);
          parts.push(`L ${pt.x.toFixed(1)} ${pt.y.toFixed(1)}`);
        }
      });
      parts.push(`L ${(W - PAD_R).toFixed(1)} ${stopEvents[stopEvents.length - 1].y.toFixed(1)}`);
      slPath = parts.join(" ");
    } else if (trade?.stop_loss) {
      const ySl = toY(trade.stop_loss);
      slPath = `M ${PAD_L} ${ySl.toFixed(1)} L ${W - PAD_R} ${ySl.toFixed(1)}`;
    }

    const mappedEvents = events.map((ev, idx) => {
      const px = ev.price ?? trade?.entry_price ?? plotBars[plotBars.length - 1].close;
      const x = toEventX(Date.parse(ev.timestamp) || 0, idx);
      const y = toY(px);
      return {
        ev,
        x,
        y,
        color:
          ev.event_type === "position_closed"
            ? Number(ev.pnl ?? 0) >= 0
              ? "#10b981"
              : "#ef4444"
            : EVENT_COLORS[ev.event_type] || "#94a3b8",
      };
    });

    const yTicks = [pMax, (pMax + pMin) / 2, pMin].map((val) => ({ val, y: toY(val) }));
    const plotW = W - PAD_L - PAD_R;
    const rawTimeTicks = computeDynamicTimeTicks(
      plotBars.map((b) => new Date(b.ts || Date.now()).toISOString()),
      plotW
    );
    const timeTicks = rawTimeTicks.map((tk) => ({
      ...tk,
      x: toBarX(tk.index),
    }));

    return {
      W,
      H,
      PAD_L,
      PAD_R,
      PAD_B,
      toY,
      polyPoints,
      slPath,
      mappedEvents,
      yTicks,
      timeTicks,
      startLabel: formatDynamicTimeLabel(plotBars[0].ts, Math.max(0, lastTs - firstTs), true),
      endLabel: formatDynamicTimeLabel(plotBars[plotBars.length - 1].ts, Math.max(0, lastTs - firstTs), true),
    };
  }, [bars, events, trade, measuredW]);

  if (!model) {
    return (
      <div ref={setWrapEl} style={{ width: "100%" }}>
        <div className="muted mono" style={{ padding: 14, background: "#000000", border: "1px solid var(--border-subtle)", borderRadius: 4 }}>
          No price bar or event trajectory available to chart for this trade yet.
        </div>
      </div>
    );
  }

  return (
    <div ref={setWrapEl} style={{ width: "100%" }}>
      <svg
        viewBox={`0 0 ${model.W} ${model.H}`}
        style={{
          width: "100%",
          height: model.H,
          background: "#000000",
          border: "1px solid var(--border-subtle)",
          borderRadius: 4,
          display: "block",
        }}
      >
        {model.yTicks.map((t, i) => (
          <g key={i}>
            <line x1={model.PAD_L} y1={t.y} x2={model.W - model.PAD_R} y2={t.y} stroke="rgba(255,255,255,0.08)" strokeDasharray="2 3" />
            <text x={model.PAD_L - 6} y={t.y + 3} textAnchor="end" fill="#737373" fontSize="9.5" fontFamily="var(--font-mono)">
              {t.val >= 100 ? t.val.toFixed(1) : t.val.toFixed(2)}
            </text>
          </g>
        ))}

        {/* Entry reference line */}
        {trade?.entry_price ? (
          <g>
            <line
              x1={model.PAD_L}
              y1={model.toY(trade.entry_price)}
              x2={model.W - model.PAD_R}
              y2={model.toY(trade.entry_price)}
              stroke="rgba(255,255,255,0.4)"
              strokeDasharray="4 4"
            />
            <text
              x={model.W - model.PAD_R - 4}
              y={model.toY(trade.entry_price) - 4}
              textAnchor="end"
              fill="#d4d4d4"
              fontSize="9.5"
              fontFamily="var(--font-mono)"
            >
              ENTRY {trade.entry_price.toFixed(2)}
            </text>
          </g>
        ) : null}

        {/* TP1 reference line */}
        {trade?.take_profit_1 ? (
          <g>
            <line
              x1={model.PAD_L}
              y1={model.toY(trade.take_profit_1)}
              x2={model.W - model.PAD_R}
              y2={model.toY(trade.take_profit_1)}
              stroke="rgba(16,185,129,0.45)"
              strokeDasharray="2 4"
            />
            <text
              x={model.PAD_L + 6}
              y={model.toY(trade.take_profit_1) - 4}
              fill="#34d399"
              fontSize="9"
              fontFamily="var(--font-mono)"
            >
              TP1 {trade.take_profit_1.toFixed(2)}
            </text>
          </g>
        ) : null}

        {/* Stepped Dynamic Stop-Loss Trajectory */}
        {model.slPath ? <path d={model.slPath} fill="none" stroke="#f59e0b" strokeWidth="1.75" strokeDasharray="5 2" /> : null}

        {/* Price Curve */}
        <polyline fill="none" stroke="#38bdf8" strokeWidth="1.7" points={model.polyPoints} />

        {/* Lifecycle Event Markers */}
        {model.mappedEvents.map((m, idx) => (
          <g key={m.ev.event_id || idx}>
            <circle cx={m.x} cy={m.y} r={4.5} fill={m.color} stroke="#000000" strokeWidth="1.2" />
            <title>{`${m.ev.title} (${m.ev.timestamp}) ${m.ev.detail}`}</title>
          </g>
        ))}

        {model.timeTicks.map((tk, idx, arr) => {
          const anchor = idx === 0 ? "start" : idx === arr.length - 1 ? "end" : "middle";
          return (
            <g key={`st-${tk.index}`}>
              <line x1={tk.x} y1={18} x2={tk.x} y2={model.H - model.PAD_B} stroke="rgba(255,255,255,0.06)" />
              <text
                x={idx === 0 ? Math.max(model.PAD_L, tk.x) : idx === arr.length - 1 ? Math.min(model.W - model.PAD_R, tk.x) : tk.x}
                y={model.H - 8}
                textAnchor={anchor}
                fill={tk.isMajor ? "#a3a3a3" : "#737373"}
                fontWeight={tk.isMajor ? 600 : 400}
                fontSize="9.5"
                fontFamily="var(--font-mono)"
              >
                {tk.label}
              </text>
            </g>
          );
        })}
      </svg>

      <div className="row" style={{ gap: 12, flexWrap: "wrap", marginTop: 6, fontSize: 10.5 }} aria-label="Chart Legend">
        <span className="mono" style={{ color: "#38bdf8" }}>● Price Curve</span>
        <span className="mono" style={{ color: "#f59e0b" }}>--- Stepped Dynamic SL</span>
        <span className="mono" style={{ color: "#d4d4d4" }}>-- Entry</span>
        <span className="mono" style={{ color: "#10b981" }}>● Entry Fill / TP1</span>
        <span className="mono" style={{ color: "#ef4444" }}>● Exit / Stop</span>
      </div>
    </div>
  );
}

export const SignalsView: React.FC<SignalsViewProps> = ({
  recentSignals = [],
  focusedTradeId,
  onSelectSymbol,
  onNotify,
}) => {
  const [subTab, setSubTab] = useState<"signals" | "timeline">(focusedTradeId ? "timeline" : "signals");

  // Signals state
  const [signals, setSignals] = useState<StrategySignal[]>([]);
  const [stats, setStats] = useState<SignalStats>({
    total: 0,
    executed: 0,
    blocked: 0,
    skipped: 0,
    flipped_exit: 0,
    simulated_ready: 0,
    execution_rate_pct: 0,
    top_blockers: [],
  });
  const [sigAsset, setSigAsset] = useState("all");
  const [sigStatus, setSigStatus] = useState("all");
  const [sigAction, setSigAction] = useState("all");
  const [sigSearch, setSigSearch] = useState("");
  const [expandedSignalId, setExpandedSignalId] = useState<string | null>(null);
  const [scanning, setScanning] = useState(false);

  // Timeline state
  const [timelines, setTimelines] = useState<TradeTimelineSummary[]>([]);
  const [tlAsset, setTlAsset] = useState("all");
  const [tlStatus, setTlStatus] = useState("all");
  const [tlSearch, setTlSearch] = useState("");
  const [selectedTradeId, setSelectedTradeId] = useState<string | null>(focusedTradeId ?? null);
  const [timelineDetail, setTimelineDetail] = useState<TradeTimelineDetail | null>(null);
  const [loadingDetail, setLoadingDetail] = useState(false);

  const loadSignals = useCallback(async () => {
    try {
      const payload = await api.getSignalsFeed({
        asset_class: sigAsset,
        status: sigStatus,
        action: sigAction,
        search: sigSearch.trim() || undefined,
        limit: 150,
      });
      setSignals(payload.signals);
      setStats(payload.stats);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to load signals feed", true);
    }
  }, [sigAsset, sigStatus, sigAction, sigSearch, onNotify]);

  const loadTimelines = useCallback(async () => {
    try {
      const payload = await api.getTradeTimelines({
        asset_class: tlAsset,
        status: tlStatus,
        search: tlSearch.trim() || undefined,
        limit: 120,
      });
      setTimelines(payload.trades);
      setSelectedTradeId((prev) => {
        if (prev && payload.trades.some((t) => t.trade_id === prev)) return prev;
        return payload.trades.length > 0 ? payload.trades[0].trade_id : prev;
      });
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to load trade timelines", true);
    }
  }, [tlAsset, tlStatus, tlSearch, onNotify]);

  const loadTradeDetail = useCallback(
    async (tradeId: string) => {
      setLoadingDetail(true);
      try {
        const d = await api.getTradeTimelineDetail(tradeId);
        setTimelineDetail(d);
      } catch (err) {
        onNotify(err instanceof Error ? err.message : `Failed to load timeline for ${tradeId}`, true);
      } finally {
        setLoadingDetail(false);
      }
    },
    [onNotify]
  );

  useEffect(() => {
    void loadSignals();
  }, [loadSignals]);

  useEffect(() => {
    void loadTimelines();
  }, [loadTimelines]);

  useEffect(() => {
    if (selectedTradeId) {
      void loadTradeDetail(selectedTradeId);
    }
  }, [selectedTradeId, loadTradeDetail]);

  // Honor external jump to a specific trade timeline
  useEffect(() => {
    if (focusedTradeId) {
      setSubTab("timeline");
      setSelectedTradeId(focusedTradeId);
      void loadTradeDetail(focusedTradeId);
    }
  }, [focusedTradeId, loadTradeDetail]);

  // Merge real-time WS signals when active
  useEffect(() => {
    if (!recentSignals || recentSignals.length === 0) return;
    if (sigAsset === "all" && sigStatus === "all" && sigAction === "all" && !sigSearch.trim()) {
      setSignals((prev) => {
        const byId = new Map<string, StrategySignal>();
        for (const s of [...recentSignals, ...prev]) {
          if (!byId.has(s.signal_id)) byId.set(s.signal_id, s);
        }
        return Array.from(byId.values())
          .sort((a, b) => (b.timestamp || "").localeCompare(a.timestamp || ""))
          .slice(0, 150);
      });
    }
  }, [recentSignals, sigAsset, sigStatus, sigAction, sigSearch]);

  const handleScanNow = async () => {
    setScanning(true);
    try {
      const res = await api.scanSignals();
      setStats(res.stats);
      await loadSignals();
      onNotify(`Scanned watchlist: ${res.signals.length} active signal(s) evaluated`);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to scan signals", true);
    } finally {
      setScanning(false);
    }
  };

  const openTimelineForTrade = (tradeId: string) => {
    setSelectedTradeId(tradeId);
    setSubTab("timeline");
    void loadTradeDetail(tradeId);
  };

  return (
    <div>
      {/* Top Sub-Navigation */}
      <div className="panel" style={{ marginBottom: 12 }}>
        <div className="panel-header">
          <div className="pill-tabs">
            <button
              id="tab-signaling-engine"
              type="button"
              className={`pill-tab ${subTab === "signals" ? "active" : ""}`}
              onClick={() => setSubTab("signals")}
            >
              Real-Time Signaling Engine
            </button>
            <button
              id="tab-trade-timeline"
              type="button"
              className={`pill-tab ${subTab === "timeline" ? "active" : ""}`}
              onClick={() => {
                setSubTab("timeline");
                void loadTimelines();
              }}
            >
              Historical Trade Timeline ({timelines.length})
            </button>
          </div>
          <div className="row" style={{ gap: 8 }}>
            <span className="tag tag-emerald mono">STREAMING WS</span>
            {subTab === "signals" ? (
              <button id="btn-scan-signals" type="button" className="btn btn-sm btn-primary" disabled={scanning} onClick={handleScanNow}>
                {scanning ? "Scanning..." : "Scan Signals Now"}
              </button>
            ) : (
              <button type="button" className="btn btn-sm" onClick={() => void loadTimelines()}>
                Refresh Timelines
              </button>
            )}
          </div>
        </div>
      </div>

      {subTab === "signals" && (
        <div>
          {/* Signal Engine KPIs */}
          <div className="metrics-grid" style={{ marginBottom: 12 }}>
            <div className="metric-card">
              <div className="metric-label">Total Audited Signals</div>
              <div className="metric-value mono">{stats.total}</div>
            </div>
            <div className="metric-card">
              <div className="metric-label">Executed Trades</div>
              <div className="metric-value mono pos">
                {stats.executed}{" "}
                <span className="muted" style={{ fontSize: 12 }}>
                  ({stats.execution_rate_pct.toFixed(1)}%)
                </span>
              </div>
            </div>
            <div className="metric-card">
              <div className="metric-label">Blocked by Guardrails</div>
              <div className="metric-value mono neg">{stats.blocked}</div>
            </div>
            <div className="metric-card">
              <div className="metric-label">Skipped / Ready / Flipped</div>
              <div className="metric-value mono warn">
                {stats.skipped} / {stats.simulated_ready} / {stats.flipped_exit}
              </div>
            </div>
          </div>

          {stats.top_blockers.length > 0 && (
            <div className="panel" style={{ marginBottom: 12 }}>
              <div className="panel-body" style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center", padding: "8px 12px" }}>
                <span className="muted mono" style={{ fontSize: 11 }}>
                  TOP BLOCKERS:
                </span>
                {stats.top_blockers.map((b) => (
                  <span key={b.gate} className="tag tag-crimson mono">
                    {b.gate}: {b.count}
                  </span>
                ))}
              </div>
            </div>
          )}

          {/* Filter Bar */}
          <section className="panel">
            <div className="panel-header" style={{ flexWrap: "wrap", gap: 8 }}>
              <div className="pill-tabs pill-tabs-scroll">
                {(["all", "equity", "crypto", "futures", "options", "forex"] as const).map((ac) => (
                  <button
                    key={ac}
                    type="button"
                    className={`pill-tab ${sigAsset === ac ? "active" : ""}`}
                    onClick={() => setSigAsset(ac)}
                  >
                    {ac.toUpperCase()}
                  </button>
                ))}
              </div>
              <div className="filter-controls">
                <select aria-label="Filter Signal Outcome" className="filter-select-md" value={sigStatus} onChange={(e) => setSigStatus(e.target.value)}>
                  <option value="all">All Outcomes</option>
                  <option value="executed">Executed</option>
                  <option value="blocked">Blocked</option>
                  <option value="skipped">Skipped</option>
                  <option value="flipped_exit">Flipped Exit</option>
                  <option value="simulated_ready">Ready (Scan)</option>
                </select>
                <select aria-label="Filter Signal Side" className="filter-select-sm" value={sigAction} onChange={(e) => setSigAction(e.target.value)}>
                  <option value="all">All Sides</option>
                  <option value="buy">BUY</option>
                  <option value="sell">SELL</option>
                </select>
                <input
                  type="text"
                  className="filter-input-search"
                  placeholder="Search symbol / strategy / why..."
                  value={sigSearch}
                  onChange={(e) => setSigSearch(e.target.value)}
                />
                <button type="button" className="btn btn-sm" onClick={() => void loadSignals()}>
                  Refresh
                </button>
              </div>
            </div>

            <div className="table-wrap scroll-list" style={{ maxHeight: 540 }}>
              <table>
                <thead>
                  <tr>
                    <th>Time</th>
                    <th>Symbol</th>
                    <th>Strategy / Regime</th>
                    <th>Action</th>
                    <th>Confidence</th>
                    <th>Outcome</th>
                    <th>Decision / Execution Reason</th>
                    <th>Trade</th>
                  </tr>
                </thead>
                <tbody>
                  {signals.length === 0 ? (
                    <tr>
                      <td colSpan={8} className="muted" style={{ textAlign: "center", padding: 20 }}>
                        No signals recorded yet. Click <strong>Scan Signals Now</strong> or enable Autonomous trading.
                      </td>
                    </tr>
                  ) : (
                    signals.map((sig) => {
                      const isExpanded = expandedSignalId === sig.signal_id;
                      const st = sig.status || (sig.executed ? "executed" : "evaluated");
                      const tagCls = OUTCOME_CLASS[st] || "tag-muted";
                      return (
                        <React.Fragment key={sig.signal_id}>
                          <tr
                            className={`clickable-row ${isExpanded ? "selected-row" : ""}`}
                            onClick={() => setExpandedSignalId(isExpanded ? null : sig.signal_id)}
                          >
                            <td className="mono muted" style={{ fontSize: 11 }}>
                              {sig.timestamp.slice(5, 19).replace("T", " ")}
                            </td>
                            <td className="mono">
                              <strong>{sig.symbol}</strong>{" "}
                              <span className="cat-badge">{(sig.asset_class || "equity").toUpperCase()}</span>
                            </td>
                            <td className="mono" style={{ fontSize: 11.5 }}>
                              <div>{sig.strategy_id}</div>
                              <div className="muted" style={{ fontSize: 10 }}>
                                {sig.regime || "—"} {sig.confluence_votes && sig.confluence_votes > 1 ? `· ${sig.confluence_votes} votes` : ""}
                              </div>
                            </td>
                            <td>
                              <span className={`tag ${sig.action === "buy" ? "tag-emerald" : "tag-crimson"}`}>
                                {sig.action.toUpperCase()}
                              </span>
                            </td>
                            <td className="mono" style={{ fontSize: 11.5 }}>
                              {(sig.confidence * 100).toFixed(0)}%
                              {sig.effective_confidence != null ? ` → ${(sig.effective_confidence * 100).toFixed(0)}%` : ""}
                            </td>
                            <td>
                              <span className={`tag ${tagCls}`}>{st.toUpperCase()}</span>
                            </td>
                            <td style={{ fontSize: 11.5, maxWidth: 320 }}>
                              <div>{sig.decision_reason || sig.reason}</div>
                              {sig.executed && sig.executed_at && (
                                <div className="mono pos" style={{ fontSize: 10 }}>
                                  Filled @ {sig.executed_at.slice(11, 19)} · Ord {sig.execution_order_id}
                                </div>
                              )}
                            </td>
                            <td>
                              {sig.trade_id ? (
                                <button
                                  type="button"
                                  className="btn btn-sm btn-primary"
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    openTimelineForTrade(sig.trade_id!);
                                  }}
                                >
                                  Timeline →
                                </button>
                              ) : (
                                <span className="mono muted">{isExpanded ? "▾" : "▸"} Gates</span>
                              )}
                            </td>
                          </tr>
                          {isExpanded && (
                            <tr>
                              <td colSpan={8} style={{ background: "#050505", padding: "10px 14px" }}>
                                <div className="mono muted" style={{ fontSize: 11, marginBottom: 8 }}>
                                  Signal Px: {sig.price.toFixed(4)} · SL: {sig.stop_loss ? sig.stop_loss.toFixed(4) : "Dynamic"} · TP:{" "}
                                  {sig.take_profit ? sig.take_profit.toFixed(4) : "Dynamic"} · Trigger: {sig.reason}
                                </div>
                                <div style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>
                                  {(sig.decision_gates && sig.decision_gates.length > 0
                                    ? sig.decision_gates
                                    : [{ gate: "evaluation", passed: true, detail: sig.reason }]
                                  ).map((g, gi) => (
                                    <div key={gi} className={`gate-chip ${g.passed ? "gate-pass" : "gate-fail"}`}>
                                      <strong className="mono">
                                        {g.passed ? "PASS" : "FAIL"} · {g.gate}
                                      </strong>
                                      <div className="muted" style={{ fontSize: 10.5, marginTop: 2 }}>
                                        {g.detail}
                                      </div>
                                    </div>
                                  ))}
                                </div>
                                {onSelectSymbol && (
                                  <div style={{ marginTop: 8 }}>
                                    <button
                                      type="button"
                                      className="btn btn-sm"
                                      onClick={() => onSelectSymbol(sig.symbol)}
                                    >
                                      Inspect {sig.symbol} Live Chart
                                    </button>
                                  </div>
                                )}
                              </td>
                            </tr>
                          )}
                        </React.Fragment>
                      );
                    })
                  )}
                </tbody>
              </table>
            </div>
          </section>
        </div>
      )}

      {subTab === "timeline" && (
        <div className="timeline-grid">
          {/* Left Column: Searchable Historical & Open Trades */}
          <section className="panel">
            <div className="panel-header">
              <h2 className="panel-title">Trades ({timelines.length})</h2>
            </div>
            <div className="panel-body" style={{ padding: 8, borderBottom: "1px solid var(--border-subtle)" }}>
              <div className="pill-tabs pill-tabs-scroll" style={{ marginBottom: 6 }}>
                {(["all", "equity", "crypto", "futures", "options"] as const).map((ac) => (
                  <button
                    key={ac}
                    type="button"
                    className={`pill-tab ${tlAsset === ac ? "active" : ""}`}
                    onClick={() => setTlAsset(ac)}
                  >
                    {ac.toUpperCase()}
                  </button>
                ))}
              </div>
              <div className="filter-controls">
                <select value={tlStatus} onChange={(e) => setTlStatus(e.target.value)} className="filter-select-sm">
                  <option value="all">All Status</option>
                  <option value="open">Open</option>
                  <option value="closed">Closed</option>
                  <option value="winners">Winners</option>
                  <option value="losers">Losers</option>
                </select>
                <input
                  type="text"
                  className="filter-input-search"
                  placeholder="Symbol / ID..."
                  value={tlSearch}
                  onChange={(e) => setTlSearch(e.target.value)}
                />
              </div>
            </div>
            <div className="scroll-list" style={{ maxHeight: 580 }}>
              {timelines.length === 0 ? (
                <div className="muted" style={{ textAlign: "center", padding: 20 }}>
                  No recorded trades yet. Execute a paper/live order or run Autonomous trading to capture lifecycles.
                </div>
              ) : (
                timelines.map((tr) => {
                  const active = tr.trade_id === selectedTradeId;
                  return (
                    <div
                      key={tr.trade_id}
                      className={`timeline-trade-card ${active ? "active" : ""}`}
                      onClick={() => setSelectedTradeId(tr.trade_id)}
                    >
                      <div className="row" style={{ justifyContent: "space-between", marginBottom: 4 }}>
                        <div className="mono">
                          <strong>{tr.symbol}</strong>{" "}
                          <span className={`tag ${tr.side === "long" ? "tag-emerald" : "tag-crimson"}`}>{tr.side.toUpperCase()}</span>
                        </div>
                        <span className={`tag ${tr.status === "open" ? "tag-sky" : "tag-muted"}`}>{tr.status.toUpperCase()}</span>
                      </div>
                      <div className="row" style={{ justifyContent: "space-between", fontSize: 11.5 }}>
                        <span className="muted mono">{tr.strategy_id}</span>
                        <span className={`mono ${tr.net_pnl >= 0 ? "pos" : "neg"}`}>
                          {tr.net_pnl >= 0 ? "+" : ""}${tr.net_pnl.toFixed(2)} ({tr.r_multiple >= 0 ? "+" : ""}
                          {tr.r_multiple.toFixed(2)}R)
                        </span>
                      </div>
                      <div className="row" style={{ justifyContent: "space-between", fontSize: 10.5, marginTop: 4 }}>
                        <span className="muted mono">
                          {tr.broker} · {tr.opened_at.slice(5, 16).replace("T", " ")}
                        </span>
                        <span className="muted mono">
                          {tr.event_count} evt{tr.event_count === 1 ? "" : "s"}
                          {tr.partial_tp_taken ? " · TP1✓" : ""}
                        </span>
                      </div>
                    </div>
                  );
                })
              )}
            </div>
          </section>

          {/* Right Column: Replay Chart & Full Chronological Audit Timeline */}
          <section className="panel">
            <div className="panel-header">
              <h2 className="panel-title">
                {timelineDetail?.trade
                  ? `Trade Lifecycle: ${timelineDetail.trade.symbol} (${timelineDetail.trade.trade_id})`
                  : "Select a trade to inspect its historical timeline"}
              </h2>
              {timelineDetail?.trade && onSelectSymbol && (
                <button type="button" className="btn btn-sm" onClick={() => onSelectSymbol(timelineDetail.trade!.symbol)}>
                  Open Terminal Chart
                </button>
              )}
            </div>
            <div className="panel-body">
              {loadingDetail ? (
                <div className="muted mono" style={{ padding: 20 }}>
                  Loading chronological lifecycle...
                </div>
              ) : !timelineDetail || !timelineDetail.trade ? (
                <div className="muted" style={{ padding: 20 }}>
                  Pick any trade on the left or click <strong>Timeline →</strong> from a signal row or position to inspect its complete audit history.
                </div>
              ) : (
                <>
                  {/* Trade KPI Summary Strip */}
                  <div className="metrics-grid" style={{ marginBottom: 12 }}>
                    <div className="metric-card">
                      <div className="metric-label">Entry → {timelineDetail.trade.status === "open" ? "Mark" : "Exit"}</div>
                      <div className="metric-value mono" style={{ fontSize: 15 }}>
                        {timelineDetail.trade.entry_price.toFixed(2)} →{" "}
                        {(timelineDetail.trade.exit_price ?? timelineDetail.trade.market_price).toFixed(2)}
                      </div>
                    </div>
                    <div className="metric-card">
                      <div className="metric-label">Net PnL &amp; R</div>
                      <div className={`metric-value mono ${timelineDetail.trade.net_pnl >= 0 ? "pos" : "neg"}`} style={{ fontSize: 15 }}>
                        {timelineDetail.trade.net_pnl >= 0 ? "+" : ""}${timelineDetail.trade.net_pnl.toFixed(2)} (
                        {timelineDetail.trade.r_multiple >= 0 ? "+" : ""}
                        {timelineDetail.trade.r_multiple.toFixed(2)}R)
                      </div>
                    </div>
                    <div className="metric-card">
                      <div className="metric-label">Hold &amp; Commission</div>
                      <div className="metric-value mono" style={{ fontSize: 14 }}>
                        {formatDuration(timelineDetail.trade.hold_seconds)} · ${timelineDetail.trade.commission.toFixed(2)}
                      </div>
                    </div>
                    <div className="metric-card">
                      <div className="metric-label">Desk / Strategy / Regime</div>
                      <div className="metric-value mono" style={{ fontSize: 12 }}>
                        {timelineDetail.trade.asset_class.toUpperCase()} · {timelineDetail.trade.strategy_id} ·{" "}
                        {timelineDetail.trade.regime || "—"}
                      </div>
                    </div>
                  </div>

                  {/* Trade Replay SVG Chart */}
                  <div style={{ marginBottom: 14 }}>
                    <TradeReplayChart detail={timelineDetail} />
                  </div>

                  {/* Linked Strategy Signal Gates */}
                  {timelineDetail.signals.length > 0 && (
                    <div style={{ marginBottom: 14 }}>
                      <div className="muted mono" style={{ fontSize: 11, marginBottom: 6 }}>
                        ORIGINATING SIGNAL DECISION GATES
                      </div>
                      {timelineDetail.signals.map((s) => (
                        <div key={s.signal_id} className="diag-card" style={{ marginBottom: 6 }}>
                          <div className="mono" style={{ fontSize: 11.5, marginBottom: 6 }}>
                            <strong>{s.strategy_id}</strong> emitted <strong>{s.action.toUpperCase()}</strong> @ {s.price.toFixed(2)} ·
                            Conf {(s.confidence * 100).toFixed(0)}% · {s.reason}
                          </div>
                          <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
                            {(s.decision_gates || []).map((g, gi) => (
                              <span key={gi} className={`tag ${g.passed ? "tag-emerald" : "tag-crimson"} mono`}>
                                {g.passed ? "✓" : "✕"} {g.gate}: {g.detail}
                              </span>
                            ))}
                          </div>
                        </div>
                      ))}
                    </div>
                  )}

                  {/* Vertical Chronological Event Spine */}
                  <div>
                    <div className="muted mono" style={{ fontSize: 11, marginBottom: 8 }}>
                      CHRONOLOGICAL TRADE TIMELINE ({timelineDetail.events.length} EVENTS)
                    </div>
                    {timelineDetail.events.length === 0 ? (
                      <div className="muted mono" style={{ fontSize: 12 }}>
                        Legacy trade recorded before granular event logging was enabled (opened{" "}
                        {timelineDetail.trade.opened_at}, closed {timelineDetail.trade.closed_at || "open"}).
                      </div>
                    ) : (
                      <div className="timeline-spine">
                        {timelineDetail.events.map((ev: TradeEvent) => {
                          const dotColor =
                            ev.event_type === "position_closed"
                              ? Number(ev.pnl ?? 0) >= 0
                                ? "#10b981"
                                : "#ef4444"
                              : EVENT_COLORS[ev.event_type] || "#94a3b8";
                          return (
                            <div key={ev.event_id} className="timeline-event-row">
                              <span className="timeline-dot" style={{ background: dotColor }} />
                              <div className="timeline-event-card">
                                <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: 6 }}>
                                  <div>
                                    <span className="tag mono" style={{ borderColor: dotColor, color: dotColor }}>
                                      {ev.event_type}
                                    </span>{" "}
                                    <strong style={{ marginLeft: 4 }}>{ev.title}</strong>
                                  </div>
                                  <span className="mono muted" style={{ fontSize: 11 }}>
                                    {ev.timestamp.replace("T", " ").slice(0, 23)}
                                  </span>
                                </div>
                                <div className="muted" style={{ fontSize: 12, marginTop: 4 }}>
                                  {ev.detail}
                                </div>
                                <div className="row" style={{ gap: 10, flexWrap: "wrap", marginTop: 6, fontSize: 11 }}>
                                  {ev.price != null && <span className="mono">Px: {ev.price.toFixed(4)}</span>}
                                  {ev.qty != null && <span className="mono">Qty: {Number(ev.qty.toFixed(4))}</span>}
                                  {ev.stop_loss != null && (
                                    <span className="mono warn">
                                      SL: {ev.stop_loss.toFixed(4)} {ev.stop_mode ? `(${ev.stop_mode})` : ""}
                                    </span>
                                  )}
                                  {ev.take_profit != null && <span className="mono pos">TP: {ev.take_profit.toFixed(4)}</span>}
                                  {ev.r_multiple != null && (
                                    <span className={`mono ${ev.r_multiple >= 0 ? "pos" : "neg"}`}>
                                      {ev.r_multiple >= 0 ? "+" : ""}
                                      {ev.r_multiple.toFixed(2)}R
                                    </span>
                                  )}
                                  {ev.pnl != null && (
                                    <span className={`mono ${ev.pnl >= 0 ? "pos" : "neg"}`}>
                                      PnL: {ev.pnl >= 0 ? "+" : ""}${ev.pnl.toFixed(2)}
                                    </span>
                                  )}
                                  {ev.order_id && <span className="mono muted">Ord: {ev.order_id}</span>}
                                </div>
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    )}
                  </div>
                </>
              )}
            </div>
          </section>
        </div>
      )}
    </div>
  );
};
