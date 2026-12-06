import React, { useEffect, useState } from "react";
import { api } from "../api/client";
import type {
  AutonomyConfig,
  AutonomyStatusPayload,
  BlackoutWindow,
  ComplianceReadiness,
  IntelligenceSnapshot,
  ReconciliationStatus,
  ReviewScheduleState,
  SessionReview,
  StrategyReviewSnapshot,
  TradeJournalEntry,
} from "../types/meridian";

interface AutonomyViewProps {
  onRefresh: () => Promise<void>;
  onNotify: (msg: string, isError?: boolean) => void;
  onOpenTradeTimeline?: (tradeId: string) => void;
}

function defaultBlackoutTimes(): { start: string; end: string } {
  const now = Date.now();
  return {
    start: new Date(now).toISOString().slice(0, 19) + "Z",
    end: new Date(now + 2 * 3600_000).toISOString().slice(0, 19) + "Z",
  };
}

function formatQuoteAge(ageMs: number): string {
  if (!Number.isFinite(ageMs) || ageMs < 0) return "—";
  if (ageMs < 1000) return `${Math.round(ageMs)}ms`;
  if (ageMs < 60_000) return `${(ageMs / 1000).toFixed(1)}s`;
  return `${(ageMs / 60_000).toFixed(1)}m`;
}

function biasTone(bias?: string): string {
  const norm = (bias || "neutral").toLowerCase();
  if (norm === "bullish") return "pos";
  if (norm === "bearish") return "neg";
  return "warn";
}

export const AutonomyView: React.FC<AutonomyViewProps> = ({ onRefresh, onNotify, onOpenTradeTimeline }) => {
  const [status, setStatus] = useState<AutonomyStatusPayload | null>(null);
  const [readiness, setReadiness] = useState<ComplianceReadiness | null>(null);
  const [cfg, setCfg] = useState<AutonomyConfig>({
    min_confidence: 0.60,
    flip_confidence: 0.68,
    min_hold_ticks: 5,
    cooldown_ticks: 6,
    regime_filter_enabled: true,
    consensus_required: false,
    adaptive_sizing_enabled: true,
    partial_tp_enabled: true,
    loss_streak_breaker: true,
    dynamic_stops_enabled: true,
    portfolio_heat_guard: true,
    drawdown_throttle_enabled: true,
    auto_review_on_stop: true,
    auto_reverse_on_trend_flip: true,
    trend_reversal_adx: 25.0,
    mtf_alignment_enabled: true,
    mtf_strict_filter: false,
    correlation_guard_enabled: true,
    max_pairwise_correlation: 0.80,
    pyramiding_enabled: true,
    max_pyramid_adds: 1,
    shadow_tracking_enabled: true,
    cost_vs_edge_guard: true,
    smart_limit_execution: true,
    equity_session_guard: true,
    ai_catalyst_veto_enabled: false,
  });
  const [reviews, setReviews] = useState<SessionReview[]>([]);
  const [activeReview, setActiveReview] = useState<SessionReview | null>(null);
  const [journal, setJournal] = useState<TradeJournalEntry[]>([]);
  const [assetFilter, setAssetFilter] = useState("all");
  const [useAiReview, setUseAiReview] = useState(false);
  const [reconStatus, setReconStatus] = useState<ReconciliationStatus | null>(null);
  const [strategyLeaderboard, setStrategyLeaderboard] = useState<StrategyReviewSnapshot[]>([]);
  const [reviewSchedule, setReviewSchedule] = useState<ReviewScheduleState>({
    enabled: true,
    interval_hours: 24,
    auto_apply: false,
  });
  const [reviewWindowDays, setReviewWindowDays] = useState(30);
  const [intel, setIntel] = useState<IntelligenceSnapshot | null>(null);
  const [blackouts, setBlackouts] = useState<BlackoutWindow[]>([]);
  const initialBo = defaultBlackoutTimes();
  const [boTitle, setBoTitle] = useState("");
  const [boScope, setBoScope] = useState("all");
  const [boSymbol, setBoSymbol] = useState("");
  const [boStartAt, setBoStartAt] = useState(initialBo.start);
  const [boEndAt, setBoEndAt] = useState(initialBo.end);
  const [busy, setBusy] = useState(false);

  const loadAll = async (ac = assetFilter) => {
    const [stRes, revRes, jrnlRes, compRes, reconRes, srevRes, intelRes, boRes] = await Promise.allSettled([
      api.getAutonomyConfig(),
      api.getSessionReviews(50),
      api.getTradeJournal({ asset_class: ac, limit: 250 }),
      api.getComplianceReadiness(),
      api.getReconciliationStatus(),
      api.getStrategyReviews({ limit: 80 }),
      api.getAutonomyIntelligence(),
      api.listBlackouts(),
    ]);

    if (stRes.status === "fulfilled") {
      const st = stRes.value;
      setStatus(st);
      setCfg({
        ...st.config,
        auto_reverse_on_trend_flip: st.config.auto_reverse_on_trend_flip ?? true,
        trend_reversal_adx: st.config.trend_reversal_adx ?? 25.0,
        mtf_alignment_enabled: st.config.mtf_alignment_enabled ?? true,
        mtf_strict_filter: st.config.mtf_strict_filter ?? false,
        correlation_guard_enabled: st.config.correlation_guard_enabled ?? true,
        max_pairwise_correlation: st.config.max_pairwise_correlation ?? 0.80,
        pyramiding_enabled: st.config.pyramiding_enabled ?? true,
        max_pyramid_adds: st.config.max_pyramid_adds ?? 1,
        shadow_tracking_enabled: st.config.shadow_tracking_enabled ?? true,
        cost_vs_edge_guard: st.config.cost_vs_edge_guard ?? true,
        smart_limit_execution: st.config.smart_limit_execution ?? true,
        equity_session_guard: st.config.equity_session_guard ?? true,
        ai_catalyst_veto_enabled: st.config.ai_catalyst_veto_enabled ?? false,
      });
    }
    if (revRes.status === "fulfilled") {
      const revList = revRes.value;
      setReviews(revList);
      if (revList.length > 0 && (!activeReview || !revList.some((r) => r.review_id === activeReview.review_id))) {
        setActiveReview(revList[0]);
      }
    }
    if (jrnlRes.status === "fulfilled") {
      setJournal(jrnlRes.value.trades);
    }
    if (compRes.status === "fulfilled") {
      setReadiness(compRes.value);
    }
    if (reconRes.status === "fulfilled") {
      setReconStatus(reconRes.value);
    }
    if (srevRes.status === "fulfilled") {
      setStrategyLeaderboard(srevRes.value.leaderboard ?? []);
      if (srevRes.value.schedule) setReviewSchedule(srevRes.value.schedule);
    }
    if (intelRes.status === "fulfilled") {
      setIntel(intelRes.value);
    }
    if (boRes.status === "fulfilled") {
      setBlackouts(boRes.value.windows);
    } else if (intelRes.status === "fulfilled" && intelRes.value.active_blackouts) {
      setBlackouts(intelRes.value.active_blackouts);
    }

    const firstRejected = [stRes, revRes, jrnlRes, compRes, reconRes, srevRes, intelRes, boRes].find(
      (r): r is PromiseRejectedResult => r.status === "rejected"
    );
    if (firstRejected) {
      const err = firstRejected.reason;
      onNotify(err instanceof Error ? err.message : "Partial failure loading autonomy telemetry", true);
    }
  };

  useEffect(() => {
    void loadAll(assetFilter);
  }, [assetFilter]);

  const handleSaveConfig = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    try {
      const updated = await api.updateAutonomyConfig(cfg);
      setStatus(updated);
      setCfg(updated.config);
      onNotify("Autonomous engine guardrails updated");
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to save guardrails", true);
    } finally {
      setBusy(false);
    }
  };

  const handleGenerateReview = async () => {
    setBusy(true);
    try {
      const created = await api.generateSessionReview({ use_ai: useAiReview });
      setActiveReview(created);
      onNotify(`Generated session & lifetime review ${created.review_id}`);
      await loadAll();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to generate review", true);
    } finally {
      setBusy(false);
    }
  };

  const handleApplyReview = async (reviewId: string) => {
    setBusy(true);
    try {
      const res = await api.applySessionReview(reviewId);
      setActiveReview(res.review);
      onNotify(
        res.applied_changes.length > 0
          ? `Applied: ${res.applied_changes.join("; ")}`
          : "Marked review recommendations applied"
      );
      await Promise.all([loadAll(), onRefresh()]);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to apply review", true);
    } finally {
      setBusy(false);
    }
  };

  const handleCreateBlackout = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!boTitle.trim() || !boStartAt.trim() || !boEndAt.trim()) return;
    setBusy(true);
    try {
      const created = await api.createBlackout({
        title: boTitle.trim(),
        scope: boScope,
        symbol: boSymbol.trim() ? boSymbol.trim().toUpperCase() : null,
        start_at: boStartAt.trim(),
        end_at: boEndAt.trim(),
        reason: boTitle.trim(),
      });
      setBoTitle("");
      setBoSymbol("");
      const nextWin = defaultBlackoutTimes();
      setBoStartAt(nextWin.start);
      setBoEndAt(nextWin.end);
      onNotify(`Scheduled catalyst blackout "${created.title}"`);
      await loadAll();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to create blackout window", true);
    } finally {
      setBusy(false);
    }
  };

  const handleDeleteBlackout = async (blackoutId: string) => {
    setBusy(true);
    try {
      await api.deleteBlackout(blackoutId);
      onNotify("Removed catalyst blackout window");
      await loadAll();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to delete blackout window", true);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div>
      {/* Guardrails & Live Symbol Regimes */}
      <div className="two-col-grid">
        <section className="panel">
          <div className="panel-header">
            <h2 className="panel-title">Autonomous Guardrails & Anti-Churn</h2>
            <span className="tag tag-sky mono">{status?.session_id ?? "session"}</span>
          </div>
          <form className="panel-body" onSubmit={handleSaveConfig}>
            <div className="field-row">
              <div className="field-group">
                <label>Min Entry Conf</label>
                <input
                  type="number"
                  step={0.01}
                  min={0.4}
                  max={0.95}
                  value={cfg.min_confidence}
                  onChange={(e) => setCfg({ ...cfg, min_confidence: Number(e.target.value) })}
                />
              </div>
              <div className="field-group">
                <label>Flip Reversal Conf</label>
                <input
                  type="number"
                  step={0.01}
                  min={0.5}
                  max={0.98}
                  value={cfg.flip_confidence}
                  onChange={(e) => setCfg({ ...cfg, flip_confidence: Number(e.target.value) })}
                />
              </div>
              <div className="field-group">
                <label>Min Hold Ticks</label>
                <input
                  type="number"
                  min={0}
                  max={200}
                  value={cfg.min_hold_ticks}
                  onChange={(e) => setCfg({ ...cfg, min_hold_ticks: Number(e.target.value) })}
                />
              </div>
              <div className="field-group">
                <label>Loss Cooldown Ticks</label>
                <input
                  type="number"
                  min={0}
                  max={200}
                  value={cfg.cooldown_ticks}
                  onChange={(e) => setCfg({ ...cfg, cooldown_ticks: Number(e.target.value) })}
                />
              </div>
            </div>

            <div className="checkbox-grid" style={{ marginBottom: 10 }}>
              <label className="row" style={{ gap: 5, textTransform: "none" }}>
                <input
                  type="checkbox"
                  checked={cfg.regime_filter_enabled}
                  onChange={(e) => setCfg({ ...cfg, regime_filter_enabled: e.target.checked })}
                />
                Regime Weighting
              </label>
              <label className="row" style={{ gap: 5, textTransform: "none" }}>
                <input
                  type="checkbox"
                  checked={cfg.consensus_required}
                  onChange={(e) => setCfg({ ...cfg, consensus_required: e.target.checked })}
                />
                Strict Consensus
              </label>
              <label className="row" style={{ gap: 5, textTransform: "none" }}>
                <input
                  type="checkbox"
                  checked={cfg.adaptive_sizing_enabled}
                  onChange={(e) => setCfg({ ...cfg, adaptive_sizing_enabled: e.target.checked })}
                />
                Adaptive Kelly Expectancy
              </label>
              <label className="row" style={{ gap: 5, textTransform: "none" }}>
                <input
                  type="checkbox"
                  checked={cfg.partial_tp_enabled}
                  onChange={(e) => setCfg({ ...cfg, partial_tp_enabled: e.target.checked })}
                />
                Partial TP1 Scale-Out (60%)
              </label>
              <label className="row" style={{ gap: 5, textTransform: "none" }}>
                <input
                  type="checkbox"
                  checked={cfg.loss_streak_breaker}
                  onChange={(e) => setCfg({ ...cfg, loss_streak_breaker: e.target.checked })}
                />
                Loss-Streak Circuit Breaker
              </label>
              <label className="row" style={{ gap: 5, textTransform: "none" }}>
                <input
                  type="checkbox"
                  checked={cfg.dynamic_stops_enabled ?? true}
                  onChange={(e) => setCfg({ ...cfg, dynamic_stops_enabled: e.target.checked })}
                />
                Dynamic Volatility &amp; Time-Decay Stops
              </label>
              <label className="row" style={{ gap: 5, textTransform: "none" }}>
                <input
                  type="checkbox"
                  checked={cfg.portfolio_heat_guard ?? true}
                  onChange={(e) => setCfg({ ...cfg, portfolio_heat_guard: e.target.checked })}
                />
                Portfolio Heat Cap (4.5%)
              </label>
              <label className="row" style={{ gap: 5, textTransform: "none" }}>
                <input
                  type="checkbox"
                  checked={cfg.drawdown_throttle_enabled ?? true}
                  onChange={(e) => setCfg({ ...cfg, drawdown_throttle_enabled: e.target.checked })}
                />
                Drawdown Risk Throttle
              </label>
              <label className="row" style={{ gap: 5, textTransform: "none" }}>
                <input
                  type="checkbox"
                  checked={cfg.auto_review_on_stop}
                  onChange={(e) => setCfg({ ...cfg, auto_review_on_stop: e.target.checked })}
                />
                Auto-Review on Kill-Switch
              </label>
              <label className="row" style={{ gap: 5, textTransform: "none" }}>
                <input
                  type="checkbox"
                  checked={cfg.auto_reverse_on_trend_flip ?? true}
                  onChange={(e) => setCfg({ ...cfg, auto_reverse_on_trend_flip: e.target.checked })}
                />
                Auto-Reverse on Opposing Trend
              </label>
              <div className="row" style={{ gap: 6 }}>
                <label style={{ margin: 0 }}>Rev ADX</label>
                <input
                  type="number"
                  step={1}
                  min={15}
                  max={50}
                  style={{ width: 62 }}
                  value={cfg.trend_reversal_adx ?? 25}
                  onChange={(e) => setCfg({ ...cfg, trend_reversal_adx: Number(e.target.value) })}
                />
              </div>
              <label className="row" style={{ gap: 5, textTransform: "none" }}>
                <input
                  type="checkbox"
                  checked={cfg.mtf_alignment_enabled ?? true}
                  onChange={(e) => setCfg({ ...cfg, mtf_alignment_enabled: e.target.checked })}
                />
                MTF Trend Alignment
              </label>
              <label className="row" style={{ gap: 5, textTransform: "none" }}>
                <input
                  type="checkbox"
                  checked={cfg.mtf_strict_filter ?? false}
                  onChange={(e) => setCfg({ ...cfg, mtf_strict_filter: e.target.checked })}
                />
                Strict MTF Filter
              </label>
              <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
                <label className="row" style={{ gap: 5, textTransform: "none" }}>
                  <input
                    type="checkbox"
                    checked={cfg.correlation_guard_enabled ?? true}
                    onChange={(e) => setCfg({ ...cfg, correlation_guard_enabled: e.target.checked })}
                  />
                  Correlation Guard
                </label>
                <div className="row" style={{ gap: 5 }}>
                  <label style={{ margin: 0 }}>Max Corr</label>
                  <input
                    type="number"
                    step={0.01}
                    min={0.5}
                    max={0.98}
                    style={{ width: 62 }}
                    value={cfg.max_pairwise_correlation ?? 0.8}
                    onChange={(e) => setCfg({ ...cfg, max_pairwise_correlation: Number(e.target.value) })}
                  />
                </div>
              </div>
              <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
                <label className="row" style={{ gap: 5, textTransform: "none" }}>
                  <input
                    type="checkbox"
                    checked={cfg.pyramiding_enabled ?? true}
                    onChange={(e) => setCfg({ ...cfg, pyramiding_enabled: e.target.checked })}
                  />
                  Winner Pyramiding
                </label>
                <div className="row" style={{ gap: 5 }}>
                  <label style={{ margin: 0 }}>Adds</label>
                  <input
                    type="number"
                    step={1}
                    min={0}
                    max={3}
                    style={{ width: 52 }}
                    value={cfg.max_pyramid_adds ?? 1}
                    onChange={(e) => setCfg({ ...cfg, max_pyramid_adds: Number(e.target.value) })}
                  />
                </div>
              </div>
              <label className="row" style={{ gap: 5, textTransform: "none" }}>
                <input
                  type="checkbox"
                  checked={cfg.shadow_tracking_enabled ?? true}
                  onChange={(e) => setCfg({ ...cfg, shadow_tracking_enabled: e.target.checked })}
                />
                Shadow Trade Tracking
              </label>
              <label className="row" style={{ gap: 5, textTransform: "none" }}>
                <input
                  type="checkbox"
                  checked={cfg.cost_vs_edge_guard ?? true}
                  onChange={(e) => setCfg({ ...cfg, cost_vs_edge_guard: e.target.checked })}
                />
                Cost-vs-Edge Gate
              </label>
              <label className="row" style={{ gap: 5, textTransform: "none" }}>
                <input
                  type="checkbox"
                  checked={cfg.smart_limit_execution ?? true}
                  onChange={(e) => setCfg({ ...cfg, smart_limit_execution: e.target.checked })}
                />
                Smart Limit Execution
              </label>
              <label className="row" style={{ gap: 5, textTransform: "none" }}>
                <input
                  type="checkbox"
                  checked={cfg.equity_session_guard ?? true}
                  onChange={(e) => setCfg({ ...cfg, equity_session_guard: e.target.checked })}
                />
                Equity Session Timing Guard
              </label>
              <label className="row" style={{ gap: 5, textTransform: "none" }}>
                <input
                  type="checkbox"
                  checked={cfg.ai_catalyst_veto_enabled ?? false}
                  onChange={(e) => setCfg({ ...cfg, ai_catalyst_veto_enabled: e.target.checked })}
                />
                AI Catalyst Entry Veto
              </label>
            </div>

            <div className="field-row" style={{ marginBottom: 0 }}>
              <button type="submit" className="btn btn-primary" disabled={busy}>
                Save Guardrails
              </button>
              <button
                type="button"
                className="btn btn-emerald"
                disabled={busy}
                onClick={async () => {
                  setBusy(true);
                  try {
                    await api.applyAccountProfile({ profile: "small_1k", reset_balance: false, clear_history: false });
                    await onRefresh();
                    onNotify("Applied $1,000 small-account risk parameters (kept existing balance)");
                  } catch (err) {
                    onNotify(err instanceof Error ? err.message : "Failed to apply $1K risk profile", true);
                  } finally {
                    setBusy(false);
                  }
                }}
              >
                Tune Risk for $1K Account
              </button>
            </div>
          </form>
        </section>

        {/* Detected Regimes & Active Cooldowns */}
        <section className="panel">
          <div className="panel-header">
            <h2 className="panel-title">Live Regimes & Post-Loss Cooldowns</h2>
            <button type="button" className="btn btn-sm" onClick={() => void loadAll()}>
              Refresh
            </button>
          </div>
          <div className="table-wrap scroll-list" style={{ maxHeight: 220 }}>
            <table>
              <thead>
                <tr>
                  <th>Symbol</th>
                  <th>Regime</th>
                  <th>ADX</th>
                  <th>Vol Ratio</th>
                  <th>Cooldown</th>
                </tr>
              </thead>
              <tbody>
                {status && Object.keys(status.regimes).length > 0 ? (
                  Object.entries(status.regimes).map(([sym, r]) => {
                    const cd = status.cooldowns[sym] ?? 0;
                    return (
                      <tr key={sym}>
                        <td className="mono">
                          <strong>{sym}</strong>
                        </td>
                        <td>
                          <span className="regime-pill sky">{r.regime.toUpperCase()}</span>
                        </td>
                        <td className="mono">{r.adx.toFixed(1)}</td>
                        <td className="mono">{r.vol_ratio.toFixed(2)}x</td>
                        <td className={`mono ${cd > 0 ? "warn" : "muted"}`}>{cd > 0 ? `${cd} ticks` : "Ready"}</td>
                      </tr>
                    );
                  })
                ) : (
                  <tr>
                    <td colSpan={5} className="muted" style={{ textAlign: "center" }}>
                      Step engine or enable Auto mode to inspect live symbol regimes.
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </section>
      </div>

      {/* Quant Intelligence, Streaming & Execution Telemetry */}
      <section className="panel" style={{ marginBottom: 12 }}>
        <div className="panel-header">
          <h2 className="panel-title">Quant Intelligence, Streaming &amp; Execution Telemetry</h2>
          <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
            {intel?.timestamp && (
              <span className="tag mono">
                Updated: {intel.timestamp.slice(11, 19)} UTC
              </span>
            )}
            <button type="button" className="btn btn-sm" onClick={() => void loadAll()}>
              Refresh
            </button>
          </div>
        </div>
        <div className="panel-body">
          {(() => {
            const eqMacro = intel?.macro?.equity;
            const crMacro = intel?.macro?.crypto;
            const streams = intel?.streams;
            const streamEntries = Object.entries(streams?.streams ?? {});
            const connectedNames = streamEntries.filter(([, s]) => s.connected).map(([k]) => k.toUpperCase());
            const staleCount = Object.keys(streams?.stale_symbols ?? {}).length;
            const exec = intel?.execution;
            const highPairs = intel?.correlation?.high_pairs ?? [];
            const shadowRec = intel?.shadow_recovery ?? [];
            const nowMs = Date.now();

            return (
              <>
                {/* Top Summary Badges */}
                <div className="intel-summary-row">
                  <div className="intel-summary-card">
                    <div className="label">Macro Bias (Equity / Crypto)</div>
                    <div className="val">
                      <span className={biasTone(eqMacro?.bias)}>
                        EQ {(eqMacro?.bias ?? "neutral").toUpperCase()}
                      </span>
                      {" · "}
                      <span className={biasTone(crMacro?.bias)}>
                        CR {(crMacro?.bias ?? "neutral").toUpperCase()}
                      </span>
                    </div>
                    <div className="sub">
                      Breadth EQ {(eqMacro?.breadth_pct ?? 0).toFixed(0)}% · CR {(crMacro?.breadth_pct ?? 0).toFixed(0)}%
                    </div>
                  </div>

                  <div className="intel-summary-card">
                    <div className="label">WebSocket Streams</div>
                    <div className={`val ${streams?.active ? "pos" : streams?.enabled ? "sky" : "muted"}`}>
                      {streams?.active ? "ACTIVE" : streams?.enabled ? "STANDBY" : "DISABLED"}{" "}
                      <span className="muted">· {(streams?.total_messages ?? 0).toLocaleString()} msgs</span>
                    </div>
                    <div className="sub">
                      {connectedNames.length > 0 ? `Live: ${connectedNames.join(", ")}` : "Polling / Idle"}
                      {staleCount > 0 ? ` · ${staleCount} stale` : ""}
                    </div>
                  </div>

                  <div className="intel-summary-card">
                    <div className="label">Avg Execution Slippage</div>
                    <div className={`val ${(exec?.avg_slippage_bps ?? 0) >= 8 ? "warn" : "pos"}`}>
                      {(exec?.avg_slippage_bps ?? 0).toFixed(2)} bps
                    </div>
                    <div className="sub">
                      Smart Limit {exec?.smart_limit_execution ? "ON" : "OFF"} · Edge Cap{" "}
                      {((exec?.cost_edge_max_pct ?? 0.22) * 100).toFixed(0)}%
                    </div>
                  </div>

                  <div className="intel-summary-card">
                    <div className="label">MAE / MFE &amp; Capture Efficiency</div>
                    <div className="val">
                      {(exec?.avg_mae_r ?? 0).toFixed(2)}R / {(exec?.avg_mfe_r ?? 0).toFixed(2)}R
                    </div>
                    <div className="sub">
                      Capture Eff:{" "}
                      <span className={(exec?.capture_efficiency ?? 0) >= 0.35 ? "pos" : "sky"}>
                        {((exec?.capture_efficiency ?? 0) * 100).toFixed(1)}%
                      </span>
                    </div>
                  </div>
                </div>

                {/* MTF & RS Table + Correlations & Shadow Recovery */}
                <div className="intel-grid">
                  <div className="intel-card">
                    <div className="intel-card-head">
                      <span className="intel-card-title">Multi-Timeframe &amp; Relative Strength</span>
                      <span className="tag mono">{intel?.symbols?.length ?? 0} symbols</span>
                    </div>
                    <div className="table-wrap scroll-list" style={{ maxHeight: 300 }}>
                      <table>
                        <thead>
                          <tr>
                            <th>Symbol</th>
                            <th>HTF Trend + ADX</th>
                            <th>RS Rank %</th>
                            <th>20-bar Return %</th>
                            <th>Feed Source &amp; Age</th>
                          </tr>
                        </thead>
                        <tbody>
                          {intel && intel.symbols.length > 0 ? (
                            intel.symbols.map((symRow) => (
                              <tr key={symRow.symbol}>
                                <td className="mono">
                                  <strong>{symRow.symbol}</strong>
                                </td>
                                <td className="mono">
                                  <span className={biasTone(symRow.htf_trend)}>
                                    {symRow.htf_timeframe} {symRow.htf_trend.toUpperCase()}
                                  </span>{" "}
                                  <span className="muted">({symRow.htf_adx.toFixed(1)})</span>
                                </td>
                                <td className="mono">{(symRow.rs_rank * 100).toFixed(0)}%</td>
                                <td className={`mono ${symRow.ret_20_pct >= 0 ? "pos" : "neg"}`}>
                                  {symRow.ret_20_pct >= 0 ? "+" : ""}
                                  {symRow.ret_20_pct.toFixed(2)}%
                                </td>
                                <td className="mono">
                                  <span className={symRow.is_stale ? "neg" : "muted"}>
                                    {symRow.data_source} · {formatQuoteAge(symRow.quote_age_ms)}
                                  </span>
                                  {symRow.is_stale && (
                                    <span className="tag tag-crimson" style={{ marginLeft: 5, fontSize: 9.5 }}>
                                      STALE
                                    </span>
                                  )}
                                </td>
                              </tr>
                            ))
                          ) : (
                            <tr>
                              <td colSpan={5} className="muted" style={{ textAlign: "center" }}>
                                Intelligence snapshot loading or no active symbols yet.
                              </td>
                            </tr>
                          )}
                        </tbody>
                      </table>
                    </div>
                  </div>

                  <div style={{ display: "flex", flexDirection: "column", gap: 12, minWidth: 0 }}>
                    <div className="intel-card">
                      <div className="intel-card-head">
                        <span className="intel-card-title">High Cross-Asset Correlations</span>
                        <span className="tag mono">{highPairs.length} pairs</span>
                      </div>
                      <div className="corr-chip-list">
                        {highPairs.length > 0 ? (
                          highPairs.map((pair) => {
                            const absC = Math.abs(pair.corr);
                            const threshold = cfg.max_pairwise_correlation ?? 0.8;
                            return (
                              <span
                                key={`${pair.sym_a}-${pair.sym_b}`}
                                className={`corr-chip ${absC >= threshold ? "high" : pair.corr < 0 ? "neg" : ""}`}
                              >
                                <strong>{pair.sym_a}</strong>
                                <span className="muted">↔</span>
                                <strong>{pair.sym_b}</strong>
                                <span className={pair.corr >= 0 ? "warn" : "sky"}>
                                  {pair.corr >= 0 ? "+" : ""}
                                  {pair.corr.toFixed(2)}
                                </span>
                              </span>
                            );
                          })
                        ) : (
                          <span className="muted" style={{ fontSize: 11.5 }}>
                            No high pairwise correlations (≥ 0.70) across active symbols.
                          </span>
                        )}
                      </div>
                    </div>

                    <div className="intel-card">
                      <div className="intel-card-head">
                        <span className="intel-card-title">Shadow Recovery Ledger</span>
                        <span className="tag mono">{shadowRec.length} tracked</span>
                      </div>
                      <div className="table-wrap scroll-list" style={{ maxHeight: 200 }}>
                        <table>
                          <thead>
                            <tr>
                              <th>Strategy</th>
                              <th>Shadow Trades</th>
                              <th>PF</th>
                              <th>Avg R</th>
                              <th>Eligible</th>
                            </tr>
                          </thead>
                          <tbody>
                            {shadowRec.length > 0 ? (
                              shadowRec.map((sh) => (
                                <tr key={sh.strategy_id}>
                                  <td className="mono">
                                    <strong>{sh.strategy_id}</strong>
                                  </td>
                                  <td className="mono">
                                    {sh.trade_count}
                                    {sh.open_virtual_count > 0 && (
                                      <span className="muted"> ({sh.open_virtual_count} open)</span>
                                    )}
                                  </td>
                                  <td className="mono">{sh.profit_factor.toFixed(2)}</td>
                                  <td className={`mono ${sh.avg_r >= 0 ? "pos" : "neg"}`}>
                                    {sh.avg_r >= 0 ? "+" : ""}
                                    {sh.avg_r.toFixed(2)}R
                                  </td>
                                  <td>
                                    <span className={`shadow-pill ${sh.eligible_for_reenable ? "eligible" : "muted"}`}>
                                      {sh.eligible_for_reenable ? "ELIGIBLE" : "TRACKING"}
                                    </span>
                                  </td>
                                </tr>
                              ))
                            ) : (
                              <tr>
                                <td colSpan={5} className="muted" style={{ textAlign: "center" }}>
                                  No shadow recovery trades closed yet.
                                </td>
                              </tr>
                            )}
                          </tbody>
                        </table>
                      </div>
                    </div>
                  </div>
                </div>

                {/* Catalyst Blackout Calendar */}
                <div className="intel-card">
                  <div className="intel-card-head">
                    <span className="intel-card-title">Catalyst Blackout Calendar</span>
                    <span className="tag mono">{blackouts.length} windows</span>
                  </div>
                  <form className="blackout-form" onSubmit={handleCreateBlackout}>
                    <div className="field-group">
                      <label htmlFor="blackout-title-input">Title</label>
                      <input
                        id="blackout-title-input"
                        type="text"
                        placeholder="e.g. FOMC Rate Decision"
                        value={boTitle}
                        onChange={(e) => setBoTitle(e.target.value)}
                        required
                      />
                    </div>
                    <div className="field-group">
                      <label htmlFor="blackout-scope-select">Scope</label>
                      <select
                        id="blackout-scope-select"
                        value={boScope}
                        onChange={(e) => setBoScope(e.target.value)}
                      >
                        <option value="all">ALL</option>
                        <option value="equity">EQUITY</option>
                        <option value="options">OPTIONS</option>
                        <option value="futures">FUTURES</option>
                        <option value="crypto">CRYPTO</option>
                        <option value="forex">FOREX</option>
                      </select>
                    </div>
                    <div className="field-group">
                      <label htmlFor="blackout-symbol-input">Symbol (Opt)</label>
                      <input
                        id="blackout-symbol-input"
                        type="text"
                        placeholder="NVDA"
                        value={boSymbol}
                        onChange={(e) => setBoSymbol(e.target.value)}
                      />
                    </div>
                    <div className="field-group">
                      <label htmlFor="blackout-start-input">Start (ISO UTC)</label>
                      <input
                        id="blackout-start-input"
                        type="text"
                        value={boStartAt}
                        onChange={(e) => setBoStartAt(e.target.value)}
                        required
                      />
                    </div>
                    <div className="field-group">
                      <label htmlFor="blackout-end-input">End (ISO UTC)</label>
                      <input
                        id="blackout-end-input"
                        type="text"
                        value={boEndAt}
                        onChange={(e) => setBoEndAt(e.target.value)}
                        required
                      />
                    </div>
                    <button id="btn-add-blackout" type="submit" className="btn btn-primary" disabled={busy}>
                      Add Blackout
                    </button>
                  </form>

                  <div className="blackout-list">
                    {blackouts.length > 0 ? (
                      blackouts.map((win) => {
                        const sMs = Date.parse(win.start_at);
                        const eMs = Date.parse(win.end_at);
                        const isLive = Number.isFinite(sMs) && Number.isFinite(eMs) && nowMs >= sMs && nowMs <= eMs;
                        return (
                          <div key={win.blackout_id} className="blackout-row">
                            <div className="blackout-meta">
                              <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
                                <strong>{win.title}</strong>
                                <span className="tag">{win.scope.toUpperCase()}</span>
                                {win.symbol && <span className="tag tag-sky">{win.symbol}</span>}
                                {isLive && <span className="tag tag-crimson">ACTIVE</span>}
                              </div>
                              <div className="mono muted" style={{ fontSize: 11 }}>
                                {win.start_at} → {win.end_at}
                              </div>
                            </div>
                            <button
                              type="button"
                              className="btn btn-sm btn-crimson"
                              disabled={busy}
                              onClick={() => void handleDeleteBlackout(win.blackout_id)}
                            >
                              Delete
                            </button>
                          </div>
                        );
                      })
                    ) : (
                      <div className="muted" style={{ fontSize: 11.5 }}>
                        No catalyst blackout windows scheduled. New entries are never blocked during wind-down/closing orders.
                      </div>
                    )}
                  </div>
                </div>
              </>
            );
          })()}
        </div>
      </section>

      {/* Crash Recovery & Orphan Position Reconciliation */}
      <section className="panel" style={{ marginBottom: 12 }}>
        <div className="panel-header">
          <h2 className="panel-title">Crash Recovery &amp; Orphan Position Reconciliation</h2>
          <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
            <span className="tag mono">
              Last Check: {reconStatus?.last_reconciled_at ? new Date(reconStatus.last_reconciled_at).toLocaleString() : "Startup Pending"}
            </span>
            <button
              id="btn-reconcile-now"
              type="button"
              className="btn btn-sm btn-primary"
              disabled={busy}
              onClick={async () => {
                setBusy(true);
                try {
                  const rep = await api.runReconciliation();
                  await Promise.all([loadAll(), onRefresh()]);
                  onNotify(
                    `Reconciled ${rep.brokers_checked.join(", ")}: ${rep.adopted_count} adopted, ${rep.matched_count} matched, ${rep.closed_offline_count} offline closed`
                  );
                } catch (err) {
                  onNotify(err instanceof Error ? err.message : "Reconciliation failed", true);
                } finally {
                  setBusy(false);
                }
              }}
            >
              Reconcile Brokers Now
            </button>
          </div>
        </div>
        <div className="panel-body">
          <div className="kpi-strip" style={{ marginBottom: reconStatus?.last_report?.adopted?.length ? 10 : 0 }}>
            <div className="kpi-box">
              <div className="label">Startup Guard</div>
              <div className="val pos">{reconStatus?.reconcile_on_startup ? "ENABLED" : "MANUAL"}</div>
            </div>
            <div className="kpi-box">
              <div className="label">Adopted Orphans</div>
              <div className="val warn">{reconStatus?.last_report?.adopted_count ?? reconStatus?.adopted_count ?? 0}</div>
            </div>
            <div className="kpi-box">
              <div className="label">Matched Open</div>
              <div className="val sky">{reconStatus?.last_report?.matched_count ?? 0}</div>
            </div>
            <div className="kpi-box">
              <div className="label">Offline Closed Ghosts</div>
              <div className="val">{reconStatus?.last_report?.closed_offline_count ?? 0}</div>
            </div>
          </div>
          {reconStatus?.last_report && reconStatus.last_report.adopted.length > 0 && (
            <div className="table-wrap scroll-list" style={{ maxHeight: 160 }}>
              <table>
                <thead>
                  <tr>
                    <th>Broker</th>
                    <th>Symbol</th>
                    <th>Side</th>
                    <th>Qty</th>
                    <th>Entry</th>
                    <th>Matched Strategy</th>
                    <th>Protective SL</th>
                    <th>Trade Timeline</th>
                  </tr>
                </thead>
                <tbody>
                  {reconStatus.last_report.adopted.map((item) => (
                    <tr key={`${item.broker}-${item.symbol}-${item.trade_id}`}>
                      <td className="mono">{item.broker.toUpperCase()}</td>
                      <td className="mono"><strong>{item.symbol}</strong></td>
                      <td className="mono">{item.side.toUpperCase()}</td>
                      <td className="mono">{item.qty}</td>
                      <td className="mono">${item.entry_price.toFixed(2)}</td>
                      <td className="mono sky">{item.strategy_id}</td>
                      <td className="mono">{item.stop_loss != null ? `$${item.stop_loss.toFixed(2)}` : "—"}</td>
                      <td>
                        {onOpenTradeTimeline ? (
                          <button type="button" className="btn btn-sm" onClick={() => onOpenTradeTimeline(item.trade_id)}>
                            Timeline →
                          </button>
                        ) : (
                          item.trade_id
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </section>

      {/* Scheduled Strategy Performance Reviews Leaderboard */}
      <section className="panel" style={{ marginBottom: 12 }}>
        <div className="panel-header" style={{ flexWrap: "wrap", gap: 8 }}>
          <h2 className="panel-title">Scheduled Strategy Performance Reviews ({strategyLeaderboard.length} Strategies)</h2>
          <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
            <label className="row" style={{ gap: 4, textTransform: "none", fontSize: 11.5 }}>
              <input
                type="checkbox"
                checked={reviewSchedule.enabled}
                onChange={async (e) => {
                  const res = await api.updateReviewSchedule({ enabled: e.target.checked });
                  setReviewSchedule(res);
                }}
              />
              Auto-Schedule
            </label>
            <label className="row" style={{ gap: 4, textTransform: "none", fontSize: 11.5 }}>
              Every
              <input
                type="number"
                min={1}
                max={720}
                style={{ width: 52 }}
                value={reviewSchedule.interval_hours}
                onChange={(e) => setReviewSchedule({ ...reviewSchedule, interval_hours: Number(e.target.value) || 24 })}
              />
              h
            </label>
            <label className="row" style={{ gap: 4, textTransform: "none", fontSize: 11.5 }}>
              <input
                type="checkbox"
                checked={reviewSchedule.auto_apply}
                onChange={async (e) => {
                  const res = await api.updateReviewSchedule({ auto_apply: e.target.checked });
                  setReviewSchedule(res);
                }}
              />
              Auto-Pause Losers
            </label>
            <button
              type="button"
              className="btn btn-sm"
              disabled={busy}
              onClick={async () => {
                const res = await api.updateReviewSchedule({
                  enabled: reviewSchedule.enabled,
                  interval_hours: reviewSchedule.interval_hours,
                  auto_apply: reviewSchedule.auto_apply,
                });
                setReviewSchedule(res);
                onNotify(`Saved review schedule (every ${res.interval_hours}h)`);
              }}
            >
              Save Schedule
            </button>
            <select
              value={reviewWindowDays}
              onChange={(e) => setReviewWindowDays(Number(e.target.value))}
              style={{ width: 84, padding: "3px 6px", fontSize: 11 }}
            >
              <option value={7}>7 Days</option>
              <option value={30}>30 Days</option>
              <option value={90}>90 Days</option>
              <option value={0}>All Time</option>
            </select>
            <button
              id="btn-run-strategy-review"
              type="button"
              className="btn btn-sm btn-primary"
              disabled={busy}
              onClick={async () => {
                setBusy(true);
                try {
                  const run = await api.runStrategyReview({ window_days: reviewWindowDays });
                  setStrategyLeaderboard(run.leaderboard);
                  await loadAll();
                  onNotify(`Scored ${run.leaderboard.length} strategies (window: ${reviewWindowDays || "All"}d)`);
                } catch (err) {
                  onNotify(err instanceof Error ? err.message : "Strategy review failed", true);
                } finally {
                  setBusy(false);
                }
              }}
            >
              Run Strategy Review Now
            </button>
          </div>
        </div>
        <div className="table-wrap scroll-list" style={{ maxHeight: 280 }}>
          <table>
            <thead>
              <tr>
                <th>Strategy</th>
                <th>Status</th>
                <th>Trades</th>
                <th>Win Rate</th>
                <th>Net PnL</th>
                <th>Δ PnL</th>
                <th>PF</th>
                <th>Avg R</th>
                <th>Max DD</th>
                <th>Score</th>
                <th>Action</th>
              </tr>
            </thead>
            <tbody>
              {strategyLeaderboard.map((row) => {
                const showShadow = (row.shadow_trades ?? 0) > 0 || row.recommendation === "re_enable";
                return (
                  <tr key={row.snapshot_id}>
                    <td className="mono">
                      <strong>{row.strategy_id}</strong>
                      {showShadow && (
                        <span
                          className={`shadow-pill ${row.recommendation === "re_enable" ? "eligible" : ""}`}
                          style={{ marginLeft: 6 }}
                          title={
                            row.shadow_pf != null
                              ? `Shadow PF ${row.shadow_pf.toFixed(2)}, Avg ${(row.shadow_avg_r ?? 0).toFixed(2)}R`
                              : "Shadow recovery tracking"
                          }
                        >
                          SHADOW {row.shadow_trades ?? 0}
                        </span>
                      )}
                    </td>
                    <td>
                      <span className={`tag ${row.enabled ? "tag-emerald" : "tag-muted"}`}>
                        {row.enabled ? "ACTIVE" : "PAUSED"}
                      </span>
                    </td>
                    <td className="mono">{row.trade_count}</td>
                    <td className="mono">{(row.win_rate * 100).toFixed(1)}%</td>
                    <td className={`mono ${row.net_pnl >= 0 ? "pos" : "neg"}`}>
                      {row.net_pnl >= 0 ? "+" : ""}${row.net_pnl.toFixed(2)}
                    </td>
                    <td className={`mono ${row.delta_pnl >= 0 ? "pos" : "neg"}`}>
                      {row.delta_pnl >= 0 ? "+" : ""}${row.delta_pnl.toFixed(2)}
                    </td>
                    <td className="mono">{row.profit_factor.toFixed(2)}</td>
                    <td className="mono">{row.avg_r.toFixed(2)}R</td>
                    <td className="mono muted">${row.max_drawdown.toFixed(2)}</td>
                    <td className="mono">{row.rank_score.toFixed(1)}</td>
                    <td>
                      <span
                        className={`tag ${
                          row.recommendation === "promote" || row.recommendation === "re_enable"
                            ? "tag-emerald"
                            : row.recommendation === "pause"
                            ? "tag-crimson"
                            : row.recommendation === "tune"
                            ? "tag-amber"
                            : "tag-sky"
                        }`}
                        title={row.notes}
                      >
                        {row.recommendation.toUpperCase()}
                      </span>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </section>

      {/* All-Time Self-Improvement Session Review */}
      <section className="panel" style={{ marginBottom: 12 }}>
        <div className="panel-header">
          <h2 className="panel-title">Self-Reflection & All-Time Session Review</h2>
          <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
            <label className="row" style={{ gap: 4, margin: 0, textTransform: "none", fontSize: 11.5 }}>
              <input type="checkbox" checked={useAiReview} onChange={(e) => setUseAiReview(e.target.checked)} />
              Enrich with AI Harness
            </label>
            <button type="button" className="btn btn-sm btn-primary" onClick={handleGenerateReview} disabled={busy}>
              {busy ? "Analyzing..." : "Generate Session Review"}
            </button>
          </div>
        </div>

        <div className="panel-body">
          {!activeReview ? (
            <p className="muted">
              Click <strong>Generate Session Review</strong> to inspect what went well, what went wrong, cross-session
              all-time context, and executable parameter improvements.
            </p>
          ) : (
            <>
              <div className="desk-banner" style={{ marginBottom: 12 }}>
                <div>
                  <div className="mono" style={{ fontSize: 12 }}>
                    <strong>{activeReview.review_id}</strong> · Session{" "}
                    <span className="sky">{activeReview.session_id}</span> · Mode{" "}
                    <span className="tag">{activeReview.mode.toUpperCase()}</span>
                  </div>
                  <div className="muted" style={{ fontSize: 12, marginTop: 4 }}>
                    {activeReview.summary.prior_sessions_context}
                  </div>
                </div>
                <div className="row" style={{ gap: 6 }}>
                  {activeReview.applied ? (
                    <span className="tag tag-emerald">APPLIED</span>
                  ) : (
                    <button
                      type="button"
                      className="btn btn-sm btn-emerald"
                      disabled={busy}
                      onClick={() => handleApplyReview(activeReview.review_id)}
                    >
                      Apply Recommended Changes
                    </button>
                  )}
                </div>
              </div>

              <div className="review-grid">
                <div className="review-card review-card-good">
                  <strong className="pos">What Went Well</strong>
                  <ul>
                    {activeReview.summary.what_went_well.map((line, i) => (
                      <li key={i}>{line}</li>
                    ))}
                  </ul>
                </div>

                <div className="review-card review-card-bad">
                  <strong className="neg">What Went Wrong</strong>
                  <ul>
                    {activeReview.summary.what_went_wrong.map((line, i) => (
                      <li key={i}>{line}</li>
                    ))}
                  </ul>
                </div>

                <div className="review-card review-card-plan">
                  <strong className="sky">Changes For Next Time</strong>
                  <ul>
                    {activeReview.summary.changes_for_next_time.map((line, i) => (
                      <li key={i}>{line}</li>
                    ))}
                  </ul>
                </div>
              </div>

              {activeReview.summary.ai_narrative && (
                <div className="diag-card" style={{ marginBottom: 12 }}>
                  <strong>AI Quant Officer Note: </strong>
                  {activeReview.summary.ai_narrative}
                </div>
              )}
            </>
          )}

          {reviews.length > 0 && (
            <div className="pill-tabs">
              {reviews.slice(0, 12).map((r) => (
                <button
                  key={r.review_id}
                  type="button"
                  className={`pill-tab ${activeReview?.review_id === r.review_id ? "active" : ""}`}
                  onClick={() => setActiveReview(r)}
                >
                  {r.created_at.slice(0, 10)} · {r.lifetime_trades}tr · {r.applied ? "✓" : "•"}
                </button>
              ))}
            </div>
          )}
        </div>
      </section>

      {/* Multi-Asset Readiness & Regulatory Guardrails */}
      {readiness && (
        <section className="panel" style={{ marginBottom: 12 }}>
          <div className="panel-header">
            <h2 className="panel-title">Multi-Asset Readiness &amp; Compliance Guardrails</h2>
            <div className="row" style={{ gap: 8, fontSize: 11, flexWrap: "wrap" }}>
              <span className="tag tag-sky mono">ACCT: {readiness.account_type.toUpperCase()}</span>
              <span className="tag tag-emerald mono">DAY TRADES: ALL SIZES</span>
              {readiness.account_type === "cash" && (
                <span className="tag mono">SETTLED: ${readiness.settled_cash.toFixed(0)}</span>
              )}
              {readiness.account_type === "cash" && readiness.unsettled_cash_t1 > 0 && (
                <span className="tag tag-amber mono">T+1 UNSETTLED: ${readiness.unsettled_cash_t1.toFixed(0)}</span>
              )}
            </div>
          </div>
          <div className="panel-body">
            <div className="readiness-grid">
              {(["equity", "crypto", "futures", "options"] as const).map((ac) => {
                const item = readiness.assets[ac];
                return (
                  <div key={ac} className="readiness-card">
                    <div className="row" style={{ justifyContent: "space-between", marginBottom: 4 }}>
                      <strong className="mono">{ac.toUpperCase()}</strong>
                      <div className="row" style={{ gap: 4 }}>
                        <span className={`tag ${item.paper_ready ? "tag-emerald" : "tag-crimson"}`} style={{ fontSize: 9.5 }}>
                          PAPER {item.paper_ready ? "OK" : "CAP"}
                        </span>
                        <span className={`tag ${item.live_ready ? "tag-sky" : "tag-amber"}`} style={{ fontSize: 9.5 }}>
                          LIVE {item.live_ready ? "READY" : "CHECK"}
                        </span>
                      </div>
                    </div>
                    <div style={{ fontSize: 11.5, color: "var(--text-primary)" }}>{item.summary}</div>
                    <ul>
                      {item.issues.map((iss, idx) => (
                        <li key={idx}>{iss}</li>
                      ))}
                    </ul>
                  </div>
                );
              })}
            </div>
          </div>
        </section>
      )}

      {/* Persistent All-Time Trade Journal */}
      <section className="panel">
        <div className="panel-header">
          <h2 className="panel-title">All-Time Persistent Trade Journal ({journal.length})</h2>
          <div className="pill-tabs">
            {(["all", "equity", "options", "futures", "crypto", "forex"] as const).map((ac) => (
              <button
                key={ac}
                type="button"
                className={`pill-tab ${assetFilter === ac ? "active" : ""}`}
                onClick={() => setAssetFilter(ac)}
              >
                {ac.toUpperCase()}
              </button>
            ))}
          </div>
        </div>
        <div className="table-wrap scroll-list" style={{ maxHeight: 280 }}>
          <table>
            <thead>
              <tr>
                <th>Time</th>
                <th>Symbol</th>
                <th>Desk</th>
                <th>Strategy</th>
                <th>Side</th>
                <th>Net PnL</th>
                <th>R-Mult</th>
                <th>MAE / MFE</th>
                <th>Slip</th>
                <th>Regime</th>
                <th>Exit Reason</th>
                <th>Timeline</th>
              </tr>
            </thead>
            <tbody>
              {journal.length === 0 ? (
                <tr>
                  <td colSpan={12} className="muted" style={{ textAlign: "center" }}>
                    No closed trades recorded in persistent journal yet (preserved even across paper resets).
                  </td>
                </tr>
              ) : (
                journal.map((tr) => {
                  const canonicalId = tr.trade_id.replace(/-tp1$/, "");
                  const hasMaeMfe = tr.mae_r != null || tr.mfe_r != null;
                  const slip = tr.slippage_bps;
                  return (
                    <tr key={tr.trade_id}>
                      <td className="mono muted">{tr.closed_at.slice(5, 16).replace("T", " ")}</td>
                      <td className="mono">
                        <strong>{tr.symbol}</strong>
                      </td>
                      <td>
                        <span className="tag">{tr.asset_class}</span>
                      </td>
                      <td className="mono">{tr.strategy_id}</td>
                      <td className="mono">{tr.side.toUpperCase()}</td>
                      <td className={`mono ${tr.net_pnl >= 0 ? "pos" : "neg"}`}>
                        {tr.net_pnl >= 0 ? "+" : ""}${tr.net_pnl.toFixed(2)}
                      </td>
                      <td className={`mono ${tr.r_multiple >= 0 ? "pos" : "neg"}`}>
                        {tr.r_multiple >= 0 ? "+" : ""}
                        {tr.r_multiple.toFixed(2)}R
                      </td>
                      <td className="mono muted">
                        {hasMaeMfe ? `${(tr.mae_r ?? 0).toFixed(2)}R / ${(tr.mfe_r ?? 0).toFixed(2)}R` : "—"}
                      </td>
                      <td className={`mono ${slip != null && slip >= 8 ? "warn" : "muted"}`}>
                        {slip != null ? `${slip >= 0 ? "+" : ""}${slip.toFixed(1)}bps` : "—"}
                      </td>
                      <td className="mono muted">{tr.regime || "—"}</td>
                      <td className="mono muted">{tr.exit_reason || "close"}</td>
                      <td>
                        {onOpenTradeTimeline ? (
                          <button
                            type="button"
                            className="btn btn-sm"
                            onClick={() => onOpenTradeTimeline(canonicalId)}
                          >
                            Timeline →
                          </button>
                        ) : (
                          "—"
                        )}
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
};
