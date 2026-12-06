import React, { useEffect, useState } from "react";
import { api } from "../api/client";
import type {
  AutonomyConfig,
  AutonomyStatusPayload,
  ComplianceReadiness,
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
  const [busy, setBusy] = useState(false);

  const loadAll = async (ac = assetFilter) => {
    try {
      const [st, revList, jrnl, comp, recon, srev] = await Promise.all([
        api.getAutonomyConfig(),
        api.getSessionReviews(50),
        api.getTradeJournal({ asset_class: ac, limit: 250 }),
        api.getComplianceReadiness(),
        api.getReconciliationStatus(),
        api.getStrategyReviews({ limit: 80 }),
      ]);
      setStatus(st);
      setCfg({
        ...st.config,
        auto_reverse_on_trend_flip: st.config.auto_reverse_on_trend_flip ?? true,
        trend_reversal_adx: st.config.trend_reversal_adx ?? 25.0,
      });
      setReviews(revList);
      setJournal(jrnl.trades);
      setReadiness(comp);
      setReconStatus(recon);
      setStrategyLeaderboard(srev.leaderboard ?? []);
      if (srev.schedule) setReviewSchedule(srev.schedule);
      if (revList.length > 0 && (!activeReview || !revList.some((r) => r.review_id === activeReview.review_id))) {
        setActiveReview(revList[0]);
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to load autonomy journal", true);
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

            <div className="field-row" style={{ flexWrap: "wrap", marginBottom: 10 }}>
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

      {/* Crash Recovery & Orphan Position Reconciliation */}
      <section className="panel" style={{ marginBottom: 12 }}>
        <div className="panel-header">
          <h2 className="panel-title">Crash Recovery &amp; Orphan Position Reconciliation</h2>
          <div className="row" style={{ gap: 8 }}>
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
              {strategyLeaderboard.map((row) => (
                <tr key={row.snapshot_id}>
                  <td className="mono"><strong>{row.strategy_id}</strong></td>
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
                        row.recommendation === "promote"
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
              ))}
            </tbody>
          </table>
        </div>
      </section>

      {/* All-Time Self-Improvement Session Review */}
      <section className="panel" style={{ marginBottom: 12 }}>
        <div className="panel-header">
          <h2 className="panel-title">Self-Reflection & All-Time Session Review</h2>
          <div className="row" style={{ gap: 8 }}>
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
            <div className="row" style={{ gap: 8, fontSize: 11 }}>
              <span className="tag tag-sky mono">ACCT: {readiness.account_type.toUpperCase()}</span>
              <span className="tag mono">SETTLED: ${readiness.settled_cash.toFixed(0)}</span>
              {readiness.unsettled_cash_t1 > 0 && (
                <span className="tag tag-amber mono">T+1 UNSETTLED: ${readiness.unsettled_cash_t1.toFixed(0)}</span>
              )}
              {readiness.pdt_limit != null && (
                <span className={`tag mono ${readiness.day_trades_5d >= readiness.pdt_limit ? "tag-crimson" : "tag-emerald"}`}>
                  PDT: {readiness.day_trades_5d}/{readiness.pdt_limit} (5D)
                </span>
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
                <th>Regime</th>
                <th>Exit Reason</th>
                <th>Timeline</th>
              </tr>
            </thead>
            <tbody>
              {journal.length === 0 ? (
                <tr>
                  <td colSpan={10} className="muted" style={{ textAlign: "center" }}>
                    No closed trades recorded in persistent journal yet (preserved even across paper resets).
                  </td>
                </tr>
              ) : (
                journal.map((tr) => {
                  const canonicalId = tr.trade_id.replace(/-tp1$/, "");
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
