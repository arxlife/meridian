import React, { useEffect, useState } from "react";
import { api } from "../api/client";
import type { DeskSummary } from "../types/meridian";

interface DesksViewProps {
  onSelectSymbolInTerminal: (sym: string) => void;
  onOpenOptionsTab: () => void;
  onNotify: (msg: string, isError?: boolean) => void;
}

const DESK_TABS: Array<{ id: string; label: string; blurb: string }> = [
  {
    id: "all",
    label: "All Desks",
    blurb: "Unified multi-asset overview across equities, options, futures, crypto, and forex.",
  },
  {
    id: "equity",
    label: "Stocks (23/5)",
    blurb: "Equities & ETFs: fractional share sizing ($1K+ accounts), dynamic ATR stops, VWAP/mean-reversion & momentum strategies.",
  },
  {
    id: "options",
    label: "Options",
    blurb: "Volatility surface & VRP strategies using generalized Black-Scholes Greeks and implied/realized spread filters.",
  },
  {
    id: "futures",
    label: "Futures",
    blurb: "Index & commodity contracts (ES, NQ, CL, GC) with strict multiplier-aware sizing & single-symbol notional cap.",
  },
  {
    id: "crypto",
    label: "Crypto (24/7)",
    blurb: "Continuous 24/7 digital assets (BTC-USD, ETH-USD, SOL-USD) supporting fractional 0.001+ sizing and breakout/trend algos.",
  },
  {
    id: "forex",
    label: "Forex",
    blurb: "24/5 currency pairs (EUR-USD, GBP-USD) with statistical arbitrage pairs & mean-reversion oscillators.",
  },
];

export const DesksView: React.FC<DesksViewProps> = ({
  onSelectSymbolInTerminal,
  onOpenOptionsTab,
  onNotify,
}) => {
  const [assetClass, setAssetClass] = useState<string>("all");
  const [strategyFilter, setStrategyFilter] = useState<string>("all");
  const [summary, setSummary] = useState<DeskSummary | null>(null);
  const [loading, setLoading] = useState(false);

  const loadDesk = async (ac: string, sid: string) => {
    setLoading(true);
    try {
      const data = await api.getDeskSummary(ac, sid);
      setSummary(data);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to load desk view", true);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void loadDesk(assetClass, strategyFilter);
  }, [assetClass, strategyFilter]);

  const handleToggleStrat = async (sid: string) => {
    try {
      await api.toggleStrategy(sid);
      await loadDesk(assetClass, strategyFilter);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to toggle strategy", true);
    }
  };

  const activeMeta = DESK_TABS.find((t) => t.id === assetClass) ?? DESK_TABS[0];
  const overall = summary?.attribution.overall;

  return (
    <div>
      {/* Trade-Type Navigation Pills */}
      <section className="panel" style={{ marginBottom: 12 }}>
        <div className="panel-header">
          <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
            <h2 className="panel-title">Trade-Type Desks</h2>
            <div className="pill-tabs pill-tabs-scroll">
              {DESK_TABS.map((t) => (
                <button
                  key={t.id}
                  id={`desk-tab-${t.id}`}
                  type="button"
                  className={`pill-tab ${assetClass === t.id ? "active" : ""}`}
                  onClick={() => {
                    setAssetClass(t.id);
                    setStrategyFilter("all");
                  }}
                >
                  {t.label}
                </button>
              ))}
            </div>
          </div>
          <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
            {assetClass === "options" && (
              <button type="button" className="btn btn-sm btn-primary" onClick={onOpenOptionsTab}>
                Open Option Chain & Greeks
              </button>
            )}
            <button type="button" className="btn btn-sm" onClick={() => void loadDesk(assetClass, strategyFilter)} disabled={loading}>
              {loading ? "Loading..." : "Refresh"}
            </button>
          </div>
        </div>

        {/* Dynamic Strategy Pills for selected Desk */}
        {summary && (
          <div style={{ padding: "8px 12px", borderBottom: "1px solid var(--border-subtle)" }}>
            <div className="pill-tabs pill-tabs-scroll">
              <button
                type="button"
                className={`pill-tab ${strategyFilter === "all" ? "active" : ""}`}
                onClick={() => setStrategyFilter("all")}
              >
                ALL STRATEGIES ({summary.strategies.length})
              </button>
              {summary.strategies.map((s) => (
                <button
                  key={s.strategy_id}
                  type="button"
                  className={`pill-tab ${strategyFilter === s.strategy_id ? "active" : ""}`}
                  onClick={() => setStrategyFilter(s.strategy_id)}
                >
                  {s.name}
                </button>
              ))}
            </div>
          </div>
        )}

        <div className="panel-body">
          <div className="desk-banner">
            <div>
              <strong>{activeMeta.label} Desk</strong>
              <div className="muted" style={{ fontSize: 12, marginTop: 2 }}>
                {activeMeta.blurb}
              </div>
            </div>
            <span className="tag mono">
              {strategyFilter === "all" ? "All Desk Strategies" : strategyFilter}
            </span>
          </div>

          <div className="kpi-strip" style={{ marginBottom: 0 }}>
            <div className="kpi-box">
              <div className="label">Desk Net PnL</div>
              <div className={`val ${(overall?.net_pnl ?? 0) >= 0 ? "pos" : "neg"}`}>
                {(overall?.net_pnl ?? 0) >= 0 ? "+" : ""}${(overall?.net_pnl ?? 0).toLocaleString()}
              </div>
            </div>
            <div className="kpi-box">
              <div className="label">Closed Trades</div>
              <div className="val mono">{overall?.trade_count ?? 0}</div>
            </div>
            <div className="kpi-box">
              <div className="label">Win Rate</div>
              <div className="val mono">{((overall?.win_rate ?? 0) * 100).toFixed(1)}%</div>
            </div>
            <div className="kpi-box">
              <div className="label">Profit Factor</div>
              <div className="val sky">{(overall?.profit_factor ?? 1).toFixed(2)}</div>
            </div>
            <div className="kpi-box">
              <div className="label">Open Exposure</div>
              <div className="val mono">${(summary?.open_exposure ?? 0).toLocaleString()}</div>
            </div>
            <div className="kpi-box">
              <div className="label">Instruments</div>
              <div className="val mono">{summary?.quotes.length ?? 0}</div>
            </div>
          </div>
        </div>
      </section>

      <div className="two-col-grid">
        {/* Compatible Strategies & Attribution */}
        <section className="panel">
          <div className="panel-header">
            <h2 className="panel-title">Compatible Strategies & Attribution</h2>
          </div>
          <div className="table-wrap scroll-list" style={{ maxHeight: 280 }}>
            <table>
              <thead>
                <tr>
                  <th>Strategy</th>
                  <th>Category</th>
                  <th>Trades</th>
                  <th>Win%</th>
                  <th>Net PnL</th>
                  <th>State</th>
                </tr>
              </thead>
              <tbody>
                {summary?.strategies.map((s) => {
                  const attr = s.attribution;
                  return (
                    <tr key={s.strategy_id}>
                      <td>
                        <strong>{s.name}</strong>
                        <div className="mono muted" style={{ fontSize: 10 }}>
                          {s.strategy_id}
                        </div>
                      </td>
                      <td className="sky">{s.category}</td>
                      <td className="mono">{attr?.trade_count ?? 0}</td>
                      <td className="mono">{((attr?.win_rate ?? 0) * 100).toFixed(0)}%</td>
                      <td className={`mono ${(attr?.net_pnl ?? 0) >= 0 ? "pos" : "neg"}`}>
                        {(attr?.net_pnl ?? 0) >= 0 ? "+" : ""}${(attr?.net_pnl ?? 0).toFixed(2)}
                      </td>
                      <td>
                        <button
                          type="button"
                          className={`btn btn-sm ${s.enabled ? "btn-amber" : "btn-emerald"}`}
                          onClick={() => handleToggleStrat(s.strategy_id)}
                        >
                          {s.enabled ? "Pause" : "Enable"}
                        </button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </section>

        {/* Live Desk Quotes (Click to trade in Terminal) */}
        <section className="panel">
          <div className="panel-header">
            <h2 className="panel-title">Desk Instruments & Quotes</h2>
            <span className="muted" style={{ fontSize: 11 }}>
              Click row to trade in Execution Terminal
            </span>
          </div>
          <div className="table-wrap scroll-list" style={{ maxHeight: 280 }}>
            <table>
              <thead>
                <tr>
                  <th>Symbol</th>
                  <th>Type</th>
                  <th>Last</th>
                  <th>Chg%</th>
                  <th>ATR</th>
                  <th>Mult</th>
                </tr>
              </thead>
              <tbody>
                {summary?.quotes.map((q) => (
                  <tr
                    key={q.symbol}
                    className="clickable-row"
                    onClick={() => onSelectSymbolInTerminal(q.symbol)}
                  >
                    <td className="mono">
                      <strong>{q.symbol}</strong>
                    </td>
                    <td>
                      <span className="tag">{q.asset_class}</span>
                    </td>
                    <td className="mono">{q.last.toFixed(2)}</td>
                    <td className={`mono ${q.change_pct >= 0 ? "pos" : "neg"}`}>
                      {q.change_pct >= 0 ? "+" : ""}
                      {q.change_pct.toFixed(2)}%
                    </td>
                    <td className="mono muted">{q.atr.toFixed(2)}</td>
                    <td className="mono muted">{q.contract_multiplier}x</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      </div>

      {/* Positions & Desk Closed Trades */}
      <div className="two-col-grid">
        <section className="panel">
          <div className="panel-header">
            <h2 className="panel-title">Open Desk Positions ({summary?.positions.length ?? 0})</h2>
          </div>
          <div className="table-wrap scroll-list" style={{ maxHeight: 250 }}>
            <table>
              <thead>
                <tr>
                  <th>Symbol</th>
                  <th>Side</th>
                  <th>Qty</th>
                  <th>Entry</th>
                  <th>Mark</th>
                  <th>uPnL</th>
                  <th>Strategy</th>
                </tr>
              </thead>
              <tbody>
                {summary?.positions.length ? (
                  summary.positions.map((p) => (
                    <tr key={p.symbol}>
                      <td className="mono">
                        <strong>{p.symbol}</strong>
                      </td>
                      <td>
                        <span className={`tag ${p.side === "long" ? "tag-emerald" : "tag-crimson"}`}>
                          {p.side.toUpperCase()}
                        </span>
                      </td>
                      <td className="mono">{p.qty}</td>
                      <td className="mono">{p.avg_entry_price.toFixed(2)}</td>
                      <td className="mono">{p.market_price.toFixed(2)}</td>
                      <td className={`mono ${p.unrealized_pnl >= 0 ? "pos" : "neg"}`}>
                        {p.unrealized_pnl >= 0 ? "+" : ""}${p.unrealized_pnl.toFixed(2)}
                      </td>
                      <td className="mono muted">{p.strategy_id || "manual"}</td>
                    </tr>
                  ))
                ) : (
                  <tr>
                    <td colSpan={7} className="muted" style={{ textAlign: "center" }}>
                      No open positions in this desk filter.
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </section>

        <section className="panel">
          <div className="panel-header">
            <h2 className="panel-title">Desk Closed Trade Ledger ({summary?.trades.length ?? 0})</h2>
          </div>
          <div className="table-wrap scroll-list" style={{ maxHeight: 250 }}>
            <table>
              <thead>
                <tr>
                  <th>Symbol</th>
                  <th>Strategy</th>
                  <th>Side</th>
                  <th>Net PnL</th>
                  <th>R</th>
                  <th>Exit Reason</th>
                </tr>
              </thead>
              <tbody>
                {summary?.trades.length ? (
                  summary.trades.map((tr) => (
                    <tr key={tr.trade_id}>
                      <td className="mono">
                        <strong>{tr.symbol}</strong>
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
                      <td className="mono muted">{tr.exit_reason || "close"}</td>
                    </tr>
                  ))
                ) : (
                  <tr>
                    <td colSpan={6} className="muted" style={{ textAlign: "center" }}>
                      No closed trades recorded yet for this desk.
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </section>
      </div>
    </div>
  );
};
