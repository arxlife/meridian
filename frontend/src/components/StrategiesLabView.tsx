import React, { useEffect, useState } from "react";
import { api } from "../api/client";
import type { Quote, StrategyInfo, StrategySignal, WalkForwardResult } from "../types/meridian";

interface StrategiesLabViewProps {
  quotes: Quote[];
  onNotify: (msg: string, isError?: boolean) => void;
}

export const StrategiesLabView: React.FC<StrategiesLabViewProps> = ({ quotes, onNotify }) => {
  const [strategies, setStrategies] = useState<StrategyInfo[]>([]);
  const [signals, setSignals] = useState<StrategySignal[]>([]);
  const [runs, setRuns] = useState<WalkForwardResult[]>([]);
  const [activeRun, setActiveRun] = useState<WalkForwardResult | null>(null);
  const [versions, setVersions] = useState<Array<{ version: number; params: Record<string, unknown>; source: string; note: string }>>([]);

  const [labStrategy, setLabStrategy] = useState("momentum_breakout");
  const [labSymbol, setLabSymbol] = useState("SPY");
  const [nFolds, setNFolds] = useState(4);
  const [trainRatio, setTrainRatio] = useState(0.7);
  const [embargoBars, setEmbargoBars] = useState(2);
  const [autoPromote, setAutoPromote] = useState(false);
  const [runningLab, setRunningLab] = useState(false);

  const loadAll = async () => {
    try {
      const [strats, sigs, labRuns] = await Promise.all([api.getStrategies(), api.getSignals(), api.getLabRuns()]);
      setStrategies(strats);
      setSignals(sigs);
      setRuns(labRuns);
      if (!activeRun && labRuns.length > 0) setActiveRun(labRuns[0]);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to load strategy lab", true);
    }
  };

  useEffect(() => {
    void loadAll();
  }, []);

  useEffect(() => {
    void api.getStrategyVersions(labStrategy).then(setVersions).catch(() => setVersions([]));
  }, [labStrategy, strategies]);

  const handleToggle = async (sid: string) => {
    try {
      await api.toggleStrategy(sid);
      await loadAll();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Toggle failed", true);
    }
  };

  const handleRunWalkForward = async (e: React.FormEvent) => {
    e.preventDefault();
    setRunningLab(true);
    try {
      const res = await api.runWalkForward({
        strategy_id: labStrategy,
        symbol: labSymbol,
        n_folds: nFolds,
        train_ratio: trainRatio,
        embargo_bars: embargoBars,
        auto_promote: autoPromote,
      });
      setActiveRun(res);
      onNotify(`Walk-Forward ${res.run_id} finished: OOS Sharpe ${res.oos_sharpe.toFixed(2)}, Gate ${res.passes_gate ? "PASS" : "FAIL"}`);
      await loadAll();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Walk-forward failed", true);
    } finally {
      setRunningLab(false);
    }
  };

  const handlePromote = async (runId: string) => {
    try {
      const res = await api.promoteLabRun(runId);
      setActiveRun(res);
      onNotify(`Promoted champion from ${runId} to ${res.strategy_id}`);
      await loadAll();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Promote failed", true);
    }
  };

  const handleRollback = async (version: number) => {
    try {
      await api.rollbackStrategy(labStrategy, version);
      onNotify(`Rolled back ${labStrategy} to v${version}`);
      await loadAll();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Rollback failed", true);
    }
  };

  return (
    <div>
      {/* 6 Industry Strategies Grid */}
      <section className="panel" style={{ marginBottom: 12 }}>
        <div className="panel-header">
          <h2 className="panel-title">6 Quantitative Industry Strategies</h2>
          <span className="muted mono" style={{ fontSize: 11 }}>
            Hot-reloadable params & SQLite version tracking
          </span>
        </div>
        <div className="panel-body">
          <div className="three-col-grid" style={{ marginBottom: 0 }}>
            {strategies.map((s) => (
              <div
                key={s.strategy_id}
                style={{
                  border: "1px solid var(--border-subtle)",
                  borderRadius: "var(--radius-md)",
                  padding: 10,
                  background: "var(--bg-inset)",
                  display: "flex",
                  flexDirection: "column",
                  justifyContent: "space-between",
                  gap: 8,
                }}
              >
                <div>
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 6 }}>
                    <strong style={{ fontSize: 12.5 }}>{s.name}</strong>
                    <span className="tag">v{s.version}</span>
                  </div>
                  <div style={{ fontSize: 11, color: "var(--accent-sky)", marginTop: 2 }}>{s.category}</div>
                  <p style={{ margin: "6px 0", fontSize: 11.5, color: "var(--text-secondary)" }}>{s.description}</p>
                </div>

                <div>
                  <div className="mono" style={{ fontSize: 10.5, color: "var(--text-muted)", marginBottom: 8 }}>
                    {Object.entries(s.params)
                      .map(([k, v]) => `${k}=${v}`)
                      .join(" · ")}
                  </div>
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                    <span className={`tag ${s.enabled ? "tag-emerald" : ""}`}>{s.enabled ? "ENABLED" : "PAUSED"}</span>
                    <button
                      id={`toggle-strat-${s.strategy_id}`}
                      className={`btn btn-sm ${s.enabled ? "btn-amber" : "btn-emerald"}`}
                      onClick={() => handleToggle(s.strategy_id)}
                    >
                      {s.enabled ? "Disable" : "Enable"}
                    </button>
                  </div>
                </div>
              </div>
            ))}
          </div>
        </div>
      </section>

      {/* Walk-Forward OOS Lab */}
      <div className="two-col-grid">
        <section className="panel">
          <div className="panel-header">
            <h2 className="panel-title">Walk-Forward OOS Self-Improvement Lab</h2>
            <span className="tag tag-sky">Zero-Leakage Embargo</span>
          </div>
          <form className="panel-body" onSubmit={handleRunWalkForward}>
            <div className="field-row">
              <div className="field-group">
                <label htmlFor="lab-strategy-select">Target Strategy</label>
                <select id="lab-strategy-select" value={labStrategy} onChange={(e) => setLabStrategy(e.target.value)}>
                  {strategies.map((s) => (
                    <option key={s.strategy_id} value={s.strategy_id}>
                      {s.name}
                    </option>
                  ))}
                </select>
              </div>
              <div className="field-group">
                <label htmlFor="lab-symbol-select">Symbol</label>
                <select id="lab-symbol-select" value={labSymbol} onChange={(e) => setLabSymbol(e.target.value)}>
                  {(quotes.length ? quotes.map((q) => q.symbol) : ["SPY", "QQQ", "NVDA", "BTC-USD", "ES"]).map((sym) => (
                    <option key={sym} value={sym}>
                      {sym}
                    </option>
                  ))}
                </select>
              </div>
            </div>

            <div className="field-row">
              <div className="field-group">
                <label htmlFor="lab-folds-input">Walk-Forward Folds</label>
                <input
                  id="lab-folds-input"
                  type="number"
                  min={2}
                  max={8}
                  value={nFolds}
                  onChange={(e) => setNFolds(Number(e.target.value))}
                />
              </div>
              <div className="field-group">
                <label htmlFor="lab-ratio-input">IS Train Ratio</label>
                <input
                  id="lab-ratio-input"
                  type="number"
                  step="0.05"
                  min={0.5}
                  max={0.85}
                  value={trainRatio}
                  onChange={(e) => setTrainRatio(Number(e.target.value))}
                />
              </div>
            </div>

            <div className="field-row" style={{ alignItems: "center" }}>
              <div className="field-group">
                <label htmlFor="lab-embargo-input">Embargo Bars</label>
                <input
                  id="lab-embargo-input"
                  type="number"
                  min={0}
                  max={15}
                  value={embargoBars}
                  onChange={(e) => setEmbargoBars(Number(e.target.value))}
                />
              </div>
              <label style={{ display: "flex", alignItems: "center", gap: 8, cursor: "pointer", marginTop: 10 }}>
                <input
                  type="checkbox"
                  style={{ width: "auto" }}
                  checked={autoPromote}
                  onChange={(e) => setAutoPromote(e.target.checked)}
                />
                Auto-promote if gate passes
              </label>
            </div>

            <button id="btn-run-walk-forward" type="submit" className="btn btn-primary" disabled={runningLab} style={{ width: "100%" }}>
              {runningLab ? "Running IS/OOS Folds..." : "Run Walk-Forward OOS Optimization"}
            </button>

            {versions.length > 0 && (
              <div style={{ marginTop: 14 }}>
                <div className="panel-title" style={{ marginBottom: 6 }}>
                  Version History ({labStrategy})
                </div>
                <div className="table-wrap" style={{ maxHeight: 150, overflowY: "auto" }}>
                  <table>
                    <thead>
                      <tr>
                        <th>Ver</th>
                        <th>Source</th>
                        <th>Note</th>
                        <th>Action</th>
                      </tr>
                    </thead>
                    <tbody>
                      {versions.map((v) => (
                        <tr key={v.version}>
                          <td className="mono">v{v.version}</td>
                          <td className="mono">{v.source}</td>
                          <td className="muted">{v.note}</td>
                          <td>
                            <button type="button" className="btn btn-sm" onClick={() => handleRollback(v.version)}>
                              Rollback
                            </button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            )}
          </form>
        </section>

        {/* Active Lab Results */}
        <section className="panel">
          <div className="panel-header">
            <h2 className="panel-title">OOS Validation Results</h2>
            {activeRun && (
              <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
                <span className={`tag ${activeRun.passes_gate ? "tag-emerald" : "tag-crimson"}`}>
                  {activeRun.passes_gate ? "GATE PASS" : "GATE FAIL"}
                </span>
                {!activeRun.promoted && (
                  <button id="btn-promote-champion" className="btn btn-sm btn-emerald" onClick={() => handlePromote(activeRun.run_id)}>
                    Promote Champion
                  </button>
                )}
                {activeRun.promoted && <span className="tag tag-sky">PROMOTED</span>}
              </div>
            )}
          </div>
          <div className="panel-body">
            {!activeRun ? (
              <p className="muted">Run a Walk-Forward OOS optimization to inspect fold-by-fold stability, WFE, and parameter selection.</p>
            ) : (
              <>
                <div className="kpi-strip">
                  <div className="kpi-box">
                    <div className="label">OOS Sharpe</div>
                    <div className={`val ${activeRun.oos_sharpe >= 0 ? "pos" : "neg"}`}>{activeRun.oos_sharpe.toFixed(2)}</div>
                  </div>
                  <div className="kpi-box">
                    <div className="label">OOS Return</div>
                    <div className={`val ${activeRun.oos_return_pct >= 0 ? "pos" : "neg"}`}>
                      {activeRun.oos_return_pct >= 0 ? "+" : ""}
                      {activeRun.oos_return_pct.toFixed(2)}%
                    </div>
                  </div>
                  <div className="kpi-box">
                    <div className="label">WFE</div>
                    <div className="val sky">{activeRun.wfe.toFixed(2)}</div>
                  </div>
                  <div className="kpi-box">
                    <div className="label">Max DD</div>
                    <div className="val warn">{activeRun.oos_max_drawdown_pct.toFixed(2)}%</div>
                  </div>
                </div>

                <div className="mono" style={{ fontSize: 11, marginBottom: 8, color: "var(--text-secondary)" }}>
                  Champion Params: {JSON.stringify(activeRun.recommended_params)}
                </div>

                <div className="table-wrap">
                  <table>
                    <thead>
                      <tr>
                        <th>Fold</th>
                        <th>IS Sharpe</th>
                        <th>OOS Sharpe</th>
                        <th>OOS Ret%</th>
                        <th>Trades</th>
                        <th>Best Params</th>
                      </tr>
                    </thead>
                    <tbody>
                      {activeRun.folds.map((f) => (
                        <tr key={f.fold}>
                          <td className="mono">#{f.fold}</td>
                          <td className="mono">{f.is_sharpe.toFixed(2)}</td>
                          <td className={`mono ${f.oos_sharpe >= 0 ? "pos" : "neg"}`}>{f.oos_sharpe.toFixed(2)}</td>
                          <td className={`mono ${f.oos_return_pct >= 0 ? "pos" : "neg"}`}>{f.oos_return_pct.toFixed(2)}%</td>
                          <td className="mono">{f.oos_trade_count}</td>
                          <td className="mono muted">{JSON.stringify(f.best_params)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>

                {runs.length > 1 && (
                  <div style={{ marginTop: 10 }}>
                    <label>Recent Runs</label>
                    <div className="pill-tabs" style={{ marginTop: 4 }}>
                      {runs.slice(0, 6).map((r) => (
                        <button
                          key={r.run_id}
                          className={`pill-tab ${activeRun.run_id === r.run_id ? "active" : ""}`}
                          onClick={() => setActiveRun(r)}
                        >
                          {r.strategy_id.slice(0, 8)}@{r.symbol}
                        </button>
                      ))}
                    </div>
                  </div>
                )}
              </>
            )}
          </div>
        </section>
      </div>

      {/* Live Strategy Signals */}
      <section className="panel">
        <div className="panel-header">
          <h2 className="panel-title">Strategy Signal Scanner</h2>
          <button className="btn btn-sm" onClick={loadAll}>
            Refresh Signals
          </button>
        </div>
        <div className="table-wrap" style={{ maxHeight: 260, overflowY: "auto" }}>
          <table>
            <thead>
              <tr>
                <th>Strategy</th>
                <th>Symbol</th>
                <th>Signal</th>
                <th>Conf</th>
                <th>Price</th>
                <th>Reason</th>
              </tr>
            </thead>
            <tbody>
              {signals.slice(0, 24).map((sig) => (
                <tr key={sig.signal_id}>
                  <td className="mono">{sig.strategy_id}</td>
                  <td className="mono">
                    <strong>{sig.symbol}</strong>
                  </td>
                  <td>
                    <span
                      className={`tag ${
                        sig.action === "buy" ? "tag-emerald" : sig.action === "sell" ? "tag-crimson" : ""
                      }`}
                    >
                      {sig.action.toUpperCase()}
                    </span>
                  </td>
                  <td className="mono">{(sig.confidence * 100).toFixed(0)}%</td>
                  <td className="mono">{sig.price.toFixed(2)}</td>
                  <td className="muted">{sig.reason}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
};
