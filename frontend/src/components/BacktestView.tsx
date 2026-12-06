import React, { useEffect, useMemo, useState } from "react";
import { api } from "../api/client";
import type {
  BacktestConfig,
  BacktestProgressEvent,
  BacktestResult,
  BacktestRunSummary,
  ChartTradeMarker,
  DatasetInfo,
  Quote,
  StrategyInfo,
  Timeframe,
} from "../types/meridian";
import { PriceChart } from "./PriceChart";
import { computeDynamicTimeTicks } from "../utils/timeAxis";
import { useContainerWidth } from "../utils/useContainerWidth";

interface BacktestViewProps {
  quotes: Quote[];
  btProgress: BacktestProgressEvent | null;
  onNotify: (msg: string, isError?: boolean) => void;
}

function EquityAndDrawdownChart({ result }: { result: BacktestResult }) {
  const [wrapEl, setWrapEl] = useState<HTMLDivElement | null>(null);
  const measuredW = useContainerWidth(wrapEl, 860);
  const pts = result.equity_curve;
  if (!pts || pts.length < 2) {
    return (
      <div ref={setWrapEl} className="panel-body muted" style={{ textAlign: "center" }}>
        Insufficient equity points for curve visualization.
      </div>
    );
  }

  const w = Math.max(300, measuredW);
  const compact = w < 520;
  const eqH = compact ? 165 : 190;
  const ddH = compact ? 64 : 75;
  const padL = compact ? 46 : 56;
  const padR = compact ? 10 : 16;
  const padT = 14;
  const padB = 18;
  const plotW = Math.max(120, w - padL - padR);

  let minEq = Infinity;
  let maxEq = -Infinity;
  let maxDd = 1;
  for (const p of pts) {
    if (p.equity < minEq) minEq = p.equity;
    if (p.benchmark_equity < minEq) minEq = p.benchmark_equity;
    if (p.equity > maxEq) maxEq = p.equity;
    if (p.benchmark_equity > maxEq) maxEq = p.benchmark_equity;
    if (p.drawdown_pct > maxDd) maxDd = p.drawdown_pct;
  }
  const eqSpan = Math.max(1, maxEq - minEq);
  const xFor = (i: number) => padL + (i / (pts.length - 1)) * plotW;
  const yEq = (v: number) => padT + ((maxEq - v) / eqSpan) * (eqH - padT - padB);

  const stratPath = pts.map((p, i) => `${i === 0 ? "M" : "L"}${xFor(i).toFixed(1)},${yEq(p.equity).toFixed(1)}`).join(" ");
  const bnhPath = pts
    .map((p, i) => `${i === 0 ? "M" : "L"}${xFor(i).toFixed(1)},${yEq(p.benchmark_equity).toFixed(1)}`)
    .join(" ");

  const ddTop = eqH + 10;
  const yDd = (dd: number) => ddTop + (dd / maxDd) * (ddH - 16);
  const ddArea = [
    `M${xFor(0).toFixed(1)},${ddTop}`,
    ...pts.map((p, i) => `L${xFor(i).toFixed(1)},${yDd(p.drawdown_pct).toFixed(1)}`),
    `L${xFor(pts.length - 1).toFixed(1)},${ddTop}`,
    "Z",
  ].join(" ");
  const timeTicks = computeDynamicTimeTicks(
    pts.map((p) => p.timestamp),
    plotW
  );

  return (
    <div ref={setWrapEl} style={{ width: "100%" }}>
      <svg viewBox={`0 0 ${w} ${eqH + ddH + 26}`} style={{ width: "100%", height: eqH + ddH + 26, display: "block", background: "#000000" }}>
        {[0, 0.5, 1].map((frac, idx) => {
          const val = minEq + frac * eqSpan;
          const y = yEq(val);
          return (
            <g key={idx}>
              <line x1={padL} y1={y} x2={w - padR} y2={y} stroke="rgba(148,163,184,0.12)" />
              <text x={padL - 5} y={y + 3} textAnchor="end" fill="#64748b" fontSize={compact ? 9 : 10} fontFamily="var(--font-mono)">
                ${Math.round(val).toLocaleString()}
              </text>
            </g>
          );
        })}
        <path d={bnhPath} fill="none" stroke="rgba(148,163,184,0.48)" strokeWidth={1.3} strokeDasharray="4 3" />
        <path d={stratPath} fill="none" stroke="#10b981" strokeWidth={1.8} />

        <line x1={padL} y1={ddTop} x2={w - padR} y2={ddTop} stroke="rgba(148,163,184,0.16)" />
        <path d={ddArea} fill="rgba(239,68,68,0.28)" stroke="#ef4444" strokeWidth={1} />
        <text x={padL - 5} y={ddTop + 12} textAnchor="end" fill="#ef4444" fontSize={compact ? 8.5 : 9.5} fontFamily="var(--font-mono)">
          DD {maxDd.toFixed(1)}%
        </text>

        {timeTicks.map((tk, idx, arr) => {
          const tx = xFor(tk.index);
          const anchor = idx === 0 ? "start" : idx === arr.length - 1 ? "end" : "middle";
          return (
            <g key={`eqt-${tk.index}`}>
              <line x1={tx} y1={padT} x2={tx} y2={eqH + ddH} stroke="rgba(148,163,184,0.08)" />
              <text
                x={idx === 0 ? Math.max(padL, tx) : idx === arr.length - 1 ? Math.min(w - padR, tx) : tx}
                y={eqH + ddH + 16}
                textAnchor={anchor}
                fill={tk.isMajor ? "#94a3b8" : "#64748b"}
                fontWeight={tk.isMajor ? 600 : 400}
                fontSize={compact ? 8.5 : 9.5}
                fontFamily="var(--font-mono)"
              >
                {tk.label}
              </text>
            </g>
          );
        })}
      </svg>
    </div>
  );
}

export const BacktestView: React.FC<BacktestViewProps> = ({ quotes, btProgress, onNotify }) => {
  const [strategies, setStrategies] = useState<StrategyInfo[]>([]);
  const [datasets, setDatasets] = useState<DatasetInfo[]>([]);
  const [runHistory, setRunHistory] = useState<BacktestRunSummary[]>([]);

  // Data Vault Fetch & Import
  const [fetchSymbol, setFetchSymbol] = useState("SPY");
  const [fetchTf, setFetchTf] = useState<Timeframe>("1h");
  const [fetchLimit, setFetchLimit] = useState(400);
  const [fetchSource, setFetchSource] = useState("auto");
  const [fetchingData, setFetchingData] = useState(false);

  const [showImport, setShowImport] = useState(false);
  const [importSymbol, setImportSymbol] = useState("SPY");
  const [importTf, setImportTf] = useState<Timeframe>("1h");
  const [importCsv, setImportCsv] = useState("timestamp,open,high,low,close,volume\n2026-01-01T00:00:00+00:00,500,502,499,501.5,120000");

  // Backtest Studio Config ($1,000 small-account + dynamic v3 defaults)
  const [cfg, setCfg] = useState<BacktestConfig>({
    strategy_id: "momentum_breakout",
    symbol: "SPY",
    timeframe: "1h",
    data_source: "auto",
    initial_capital: 1000,
    position_size_pct: 0.3,
    commission_bps: 1.0,
    slippage_bps: 3.0,
    atr_sl_mult: 2.2,
    atr_tp_mult: 4.0,
    use_trailing_stop: true,
    trailing_atr_mult: 1.65,
    breakeven_trigger_r: 1.0,
    allow_short: true,
    limit_bars: 500,
  });
  const [paramOverrides, setParamOverrides] = useState<Record<string, string>>({});

  // Execution & Progress State
  const [activeJobId, setActiveJobId] = useState<string | null>(null);
  const [jobStatus, setJobStatus] = useState<"idle" | "running" | "completed" | "failed">("idle");
  const [progressPct, setProgressPct] = useState(0);
  const [progressBarInfo, setProgressBarInfo] = useState("");
  const [result, setResult] = useState<BacktestResult | null>(null);

  const loadMetadata = async () => {
    try {
      const [strats, ds, hist] = await Promise.all([
        api.getStrategies(),
        api.getDatasets(),
        api.getBacktestRuns(25),
      ]);
      setStrategies(strats);
      setDatasets(ds);
      setRunHistory(hist);
      const curStrat = strats.find((s) => s.strategy_id === cfg.strategy_id) ?? strats[0];
      if (curStrat) {
        const initParams: Record<string, string> = {};
        for (const [k, v] of Object.entries(curStrat.params)) {
          initParams[k] = String(v);
        }
        setParamOverrides((prev) => (Object.keys(prev).length === 0 ? initParams : prev));
      }
      if (!result && hist.length > 0 && hist[0].status === "completed") {
        const full = await api.getBacktestRun(hist[0].run_id);
        if (full.result) setResult(full.result);
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to load backtest workspace", true);
    }
  };

  useEffect(() => {
    void loadMetadata();
  }, []);

  // React immediately to WebSocket progress events
  useEffect(() => {
    if (!btProgress || btProgress.run_id !== activeJobId) return;
    setProgressPct(btProgress.progress_pct);
    if (btProgress.current_bar && btProgress.total_bars) {
      setProgressBarInfo(`Bar ${btProgress.current_bar} / ${btProgress.total_bars}`);
    }
  }, [btProgress, activeJobId]);

  // Reliable poll fallback until activeJob completes
  useEffect(() => {
    if (!activeJobId || jobStatus !== "running") return;
    const timer = window.setInterval(async () => {
      try {
        const job = await api.getBacktestJob(activeJobId);
        setProgressPct(job.progress_pct);
        if (job.current_bar && job.total_bars) {
          setProgressBarInfo(`Bar ${job.current_bar} / ${job.total_bars}`);
        }
        if (job.status === "completed" && job.result) {
          setJobStatus("completed");
          setResult(job.result);
          setActiveJobId(null);
          onNotify(
            `Backtest completed: ${job.result.metrics.total_return_pct.toFixed(2)}% return (${job.result.metrics.trade_count} trades)`
          );
          const hist = await api.getBacktestRuns(25);
          setRunHistory(hist);
        } else if (job.status === "failed") {
          setJobStatus("failed");
          setActiveJobId(null);
          onNotify(job.error || "Backtest failed", true);
        }
      } catch {
        // keep polling briefly
      }
    }, 300);
    return () => clearInterval(timer);
  }, [activeJobId, jobStatus]);

  const handleSelectStrategy = (sid: string) => {
    setCfg((c) => ({ ...c, strategy_id: sid }));
    const st = strategies.find((s) => s.strategy_id === sid);
    if (st) {
      const next: Record<string, string> = {};
      for (const [k, v] of Object.entries(st.params)) {
        next[k] = String(v);
      }
      setParamOverrides(next);
    }
  };

  const handleFetchData = async (e: React.FormEvent) => {
    e.preventDefault();
    setFetchingData(true);
    try {
      const res = await api.fetchMarketData({
        symbol: fetchSymbol,
        timeframe: fetchTf,
        limit: fetchLimit,
        source: fetchSource,
      });
      onNotify(`Stored ${res.bar_count} ${res.symbol} (${res.timeframe}) bars from ${res.source}`);
      setDatasets(await api.getDatasets());
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Data fetch failed", true);
    } finally {
      setFetchingData(false);
    }
  };

  const handleImportCsv = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      const res = await api.importMarketData({
        symbol: importSymbol,
        timeframe: importTf,
        csv_text: importCsv,
      });
      onNotify(`Imported ${res.imported} bars into ${res.symbol} (${res.timeframe})`);
      setDatasets(await api.getDatasets());
      setShowImport(false);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "CSV import failed", true);
    }
  };

  const handleRunBacktest = async (e: React.FormEvent) => {
    e.preventDefault();
    setJobStatus("running");
    setProgressPct(2);
    setProgressBarInfo("Starting engine...");
    try {
      const parsedParams: Record<string, number | string> = {};
      for (const [k, raw] of Object.entries(paramOverrides)) {
        const n = Number(raw);
        parsedParams[k] = raw !== "" && !Number.isNaN(n) ? n : raw;
      }
      const res = await api.runBacktest({ ...cfg, params: parsedParams }, false);
      if ("result" in res && res.result) {
        setJobStatus("completed");
        setProgressPct(100);
        setResult(res.result);
      } else {
        setActiveJobId(res.run_id);
      }
    } catch (err) {
      setJobStatus("failed");
      onNotify(err instanceof Error ? err.message : "Failed to launch backtest", true);
    }
  };

  const handleLoadRun = async (runId: string) => {
    try {
      const full = await api.getBacktestRun(runId);
      if (full.result) {
        setResult(full.result);
        onNotify(`Loaded backtest ${runId}`);
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to load run", true);
    }
  };

  const tradeMarkers = useMemo<ChartTradeMarker[]>(() => {
    if (!result) return [];
    const markers: ChartTradeMarker[] = [];
    for (const tr of result.trades) {
      markers.push({
        bar_idx: tr.entry_idx,
        timestamp: tr.entry_time,
        price: tr.entry_price,
        side: tr.side === "long" ? "buy" : "sell",
        label: `#${tr.trade_id} ${tr.side.toUpperCase()}`,
      });
      markers.push({
        bar_idx: tr.exit_idx,
        timestamp: tr.exit_time,
        price: tr.exit_price,
        side: "exit",
        label: `#${tr.trade_id} ${tr.exit_reason}`,
      });
    }
    return markers;
  }, [result]);

  const symbolList = quotes.length > 0 ? quotes.map((q) => q.symbol) : ["SPY", "QQQ", "NVDA", "BTC-USD", "ETH-USD", "ES", "GC"];

  return (
    <div>
      {/* Section 1: Recorded Data Vault & Downloader */}
      <section className="panel" style={{ marginBottom: 12 }}>
        <div className="panel-header">
          <h2 className="panel-title">Historical & Recorded Market Data Vault (SQLite)</h2>
          <button type="button" className="btn btn-sm" onClick={() => setShowImport((v) => !v)}>
            {showImport ? "Hide CSV Import" : "+ Import CSV"}
          </button>
        </div>
        <div className="panel-body">
          <form onSubmit={handleFetchData} className="auto-form-grid" style={{ marginBottom: 10 }}>
            <div className="field-group">
              <label>Symbol</label>
              <input value={fetchSymbol} onChange={(e) => setFetchSymbol(e.target.value.toUpperCase())} list="bt-sym-list" />
              <datalist id="bt-sym-list">
                {symbolList.map((s) => (
                  <option key={s} value={s} />
                ))}
              </datalist>
            </div>
            <div className="field-group">
              <label>Timeframe</label>
              <select value={fetchTf} onChange={(e) => setFetchTf(e.target.value as Timeframe)}>
                {(["1m", "5m", "15m", "1h", "4h", "1d"] as Timeframe[]).map((tf) => (
                  <option key={tf} value={tf}>
                    {tf}
                  </option>
                ))}
              </select>
            </div>
            <div className="field-group">
              <label>Bars</label>
              <input type="number" min={50} max={5000} value={fetchLimit} onChange={(e) => setFetchLimit(Number(e.target.value))} />
            </div>
            <div className="field-group">
              <label>Data Source</label>
              <select value={fetchSource} onChange={(e) => setFetchSource(e.target.value)}>
                <option value="auto">Auto (Kraken / Alpaca / Yahoo / Recorded)</option>
                <option value="kraken">Kraken Public Crypto OHLC</option>
                <option value="alpaca">Alpaca Market Data API</option>
                <option value="yahoo">Yahoo Finance Equities/Futures</option>
                <option value="recorded">Meridian Recorded Feed</option>
              </select>
            </div>
            <div className="field-group" style={{ justifyContent: "flex-end" }}>
              <button type="submit" className="btn btn-primary" disabled={fetchingData}>
                {fetchingData ? "Downloading..." : "Fetch & Store Real Data"}
              </button>
            </div>
          </form>

          {showImport && (
            <form onSubmit={handleImportCsv} style={{ marginBottom: 10, padding: 10, background: "var(--bg-inset)", border: "1px solid var(--border-subtle)", borderRadius: "var(--radius-sm)" }}>
              <div className="field-row">
                <div className="field-group">
                  <label>Import Symbol</label>
                  <input value={importSymbol} onChange={(e) => setImportSymbol(e.target.value.toUpperCase())} required />
                </div>
                <div className="field-group">
                  <label>Timeframe</label>
                  <select value={importTf} onChange={(e) => setImportTf(e.target.value as Timeframe)}>
                    {(["1m", "5m", "15m", "1h", "4h", "1d"] as Timeframe[]).map((tf) => (
                      <option key={tf} value={tf}>
                        {tf}
                      </option>
                    ))}
                  </select>
                </div>
              </div>
              <div className="field-group">
                <label>CSV Rows (timestamp,open,high,low,close,volume)</label>
                <textarea rows={4} value={importCsv} onChange={(e) => setImportCsv(e.target.value)} />
              </div>
              <button type="submit" className="btn btn-sm btn-emerald">
                Store Imported CSV into SQLite
              </button>
            </form>
          )}

          <div className="table-wrap scroll-list" style={{ maxHeight: 190 }}>
            <table>
              <thead>
                <tr>
                  <th>Symbol</th>
                  <th>TF</th>
                  <th>Source</th>
                  <th>Bars</th>
                  <th>Window</th>
                  <th>Download / Load</th>
                </tr>
              </thead>
              <tbody>
                {datasets.map((d, i) => (
                  <tr key={`${d.symbol}-${d.timeframe}-${d.source}-${i}`}>
                    <td className="mono">
                      <strong>{d.symbol}</strong>
                    </td>
                    <td className="mono">{d.timeframe}</td>
                    <td>
                      <span className="tag">{d.source}</span>
                    </td>
                    <td className="mono">{d.bar_count}</td>
                    <td className="mono muted" style={{ fontSize: 11 }}>
                      {d.start_ts.slice(0, 16)} .. {d.end_ts.slice(0, 16)}
                    </td>
                    <td>
                      <div className="row" style={{ gap: 4 }}>
                        <a
                          href={api.downloadDataUrl(d.symbol, d.timeframe, "csv")}
                          download={`${d.symbol}_${d.timeframe}.csv`}
                          className="btn btn-sm"
                          style={{ textDecoration: "none" }}
                        >
                          CSV
                        </a>
                        <a
                          href={api.downloadDataUrl(d.symbol, d.timeframe, "json")}
                          download={`${d.symbol}_${d.timeframe}.json`}
                          className="btn btn-sm"
                          style={{ textDecoration: "none" }}
                        >
                          JSON
                        </a>
                        <button
                          type="button"
                          className="btn btn-sm btn-primary"
                          onClick={() =>
                            setCfg((c) => ({ ...c, symbol: d.symbol, timeframe: d.timeframe as Timeframe }))
                          }
                        >
                          Use
                        </button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      </section>

      {/* Section 2: Backtesting Config Studio & Progress */}
      <div className="two-col-grid">
        <section className="panel">
          <div className="panel-header">
            <h2 className="panel-title">Backtesting Engine Studio</h2>
            <span className="tag tag-sky">Causal Next-Bar Fill Simulator</span>
          </div>
          <form className="panel-body" onSubmit={handleRunBacktest}>
            <div className="field-row">
              <div className="field-group">
                <label>Strategy</label>
                <select value={cfg.strategy_id} onChange={(e) => handleSelectStrategy(e.target.value)}>
                  {strategies.map((s) => (
                    <option key={s.strategy_id} value={s.strategy_id}>
                      {s.name} {s.is_custom ? "(Custom)" : ""}
                    </option>
                  ))}
                </select>
              </div>
              <div className="field-group">
                <label>Symbol</label>
                <select value={cfg.symbol} onChange={(e) => setCfg({ ...cfg, symbol: e.target.value })}>
                  {symbolList.map((s) => (
                    <option key={s} value={s}>
                      {s}
                    </option>
                  ))}
                </select>
              </div>
              <div className="field-group">
                <label>Timeframe</label>
                <select value={cfg.timeframe} onChange={(e) => setCfg({ ...cfg, timeframe: e.target.value as Timeframe })}>
                  {(["1m", "5m", "15m", "1h", "4h", "1d"] as Timeframe[]).map((tf) => (
                    <option key={tf} value={tf}>
                      {tf}
                    </option>
                  ))}
                </select>
              </div>
            </div>

            <div className="field-row">
              <div className="field-group">
                <label>Data Source</label>
                <select
                  value={cfg.data_source}
                  onChange={(e) => setCfg({ ...cfg, data_source: e.target.value as BacktestConfig["data_source"] })}
                >
                  <option value="auto">Auto (SQLite Recorded First)</option>
                  <option value="recorded">SQLite Recorded Only</option>
                  <option value="live_buffer">Live Resampled Buffer</option>
                </select>
              </div>
              <div className="field-group">
                <label>Initial Capital ($)</label>
                <input
                  type="number"
                  min={100}
                  value={cfg.initial_capital}
                  onChange={(e) => setCfg({ ...cfg, initial_capital: Number(e.target.value) })}
                />
              </div>
              <div className="field-group">
                <label>Size % of Equity</label>
                <input
                  type="number"
                  step={0.05}
                  min={0.05}
                  max={1}
                  value={cfg.position_size_pct}
                  onChange={(e) => setCfg({ ...cfg, position_size_pct: Number(e.target.value) })}
                />
              </div>
              <div className="field-group">
                <label>Bar Limit</label>
                <input
                  type="number"
                  min={50}
                  max={5000}
                  value={cfg.limit_bars}
                  onChange={(e) => setCfg({ ...cfg, limit_bars: Number(e.target.value) })}
                />
              </div>
            </div>

            <div className="field-row">
              <div className="field-group">
                <label>Commission (bps)</label>
                <input
                  type="number"
                  step={0.5}
                  value={cfg.commission_bps}
                  onChange={(e) => setCfg({ ...cfg, commission_bps: Number(e.target.value) })}
                />
              </div>
              <div className="field-group">
                <label>Slippage (bps)</label>
                <input
                  type="number"
                  step={0.5}
                  value={cfg.slippage_bps}
                  onChange={(e) => setCfg({ ...cfg, slippage_bps: Number(e.target.value) })}
                />
              </div>
              <div className="field-group">
                <label>ATR SL Mult</label>
                <input
                  type="number"
                  step={0.1}
                  value={cfg.atr_sl_mult}
                  onChange={(e) => setCfg({ ...cfg, atr_sl_mult: Number(e.target.value) })}
                />
              </div>
              <div className="field-group">
                <label>ATR TP Mult</label>
                <input
                  type="number"
                  step={0.1}
                  value={cfg.atr_tp_mult}
                  onChange={(e) => setCfg({ ...cfg, atr_tp_mult: Number(e.target.value) })}
                />
              </div>
            </div>

            <div className="field-row" style={{ alignItems: "center" }}>
              <label className="row" style={{ gap: 5, textTransform: "none" }}>
                <input
                  type="checkbox"
                  checked={cfg.use_trailing_stop}
                  onChange={(e) => setCfg({ ...cfg, use_trailing_stop: e.target.checked })}
                />
                Trailing ATR Stop ({cfg.trailing_atr_mult}x)
              </label>
              <label className="row" style={{ gap: 5, textTransform: "none" }}>
                <input
                  type="checkbox"
                  checked={cfg.allow_short}
                  onChange={(e) => setCfg({ ...cfg, allow_short: e.target.checked })}
                />
                Allow Short Selling
              </label>
            </div>

            {/* Dynamic Strategy Parameter Overrides */}
            {Object.keys(paramOverrides).length > 0 && (
              <div style={{ marginTop: 8, marginBottom: 10 }}>
                <label>Strategy Parameter Adjustments</label>
                <div className="field-row" style={{ flexWrap: "wrap", marginTop: 4 }}>
                  {Object.entries(paramOverrides).map(([k, v]) => (
                    <div key={k} className="field-group" style={{ minWidth: 110, flex: "1 1 110px" }}>
                      <label style={{ fontSize: 10 }}>{k}</label>
                      <input
                        value={v}
                        onChange={(e) => setParamOverrides((prev) => ({ ...prev, [k]: e.target.value }))}
                      />
                    </div>
                  ))}
                </div>
              </div>
            )}

            <button type="submit" className="btn btn-primary" disabled={jobStatus === "running"} style={{ width: "100%" }}>
              {jobStatus === "running" ? `Running Simulation (${progressPct.toFixed(0)}%)...` : "Run Backtest Simulation"}
            </button>

            {(jobStatus === "running" || progressPct > 0) && (
              <div style={{ marginTop: 10 }}>
                <div className="row" style={{ justifyContent: "space-between", fontSize: 11, marginBottom: 4 }}>
                  <span className="mono">{progressBarInfo || jobStatus}</span>
                  <span className="mono">{progressPct.toFixed(1)}%</span>
                </div>
                <div className="progress-track">
                  <div className="progress-fill" style={{ width: `${Math.min(100, progressPct)}%` }} />
                </div>
              </div>
            )}
          </form>
        </section>

        {/* Backtest Run History */}
        <section className="panel">
          <div className="panel-header">
            <h2 className="panel-title">Backtest Run History</h2>
            <button type="button" className="btn btn-sm" onClick={loadMetadata}>
              Refresh
            </button>
          </div>
          <div className="table-wrap scroll-list" style={{ maxHeight: 360 }}>
            <table>
              <thead>
                <tr>
                  <th>Run</th>
                  <th>Strategy · Sym</th>
                  <th>Return</th>
                  <th>Sharpe</th>
                  <th>Trades</th>
                  <th>Status</th>
                </tr>
              </thead>
              <tbody>
                {runHistory.map((r) => (
                  <tr
                    key={r.run_id}
                    className={`clickable-row ${result?.run_id === r.run_id ? "selected-row" : ""}`}
                    onClick={() => handleLoadRun(r.run_id)}
                  >
                    <td className="mono">{r.run_id.slice(0, 10)}</td>
                    <td>
                      <div className="mono">{r.strategy_id}</div>
                      <div className="muted" style={{ fontSize: 10.5 }}>
                        {r.symbol} · {r.timeframe}
                      </div>
                    </td>
                    <td className={`mono ${(r.metrics?.total_return_pct ?? 0) >= 0 ? "pos" : "neg"}`}>
                      {r.metrics ? `${r.metrics.total_return_pct.toFixed(2)}%` : "—"}
                    </td>
                    <td className="mono">{r.metrics ? r.metrics.sharpe.toFixed(2) : "—"}</td>
                    <td className="mono">{r.metrics ? r.metrics.trade_count : "—"}</td>
                    <td>
                      <span className={`tag ${r.status === "completed" ? "tag-emerald" : "tag-amber"}`}>
                        {r.status}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      </div>

      {/* Section 3: Backtest Results Analytics & Charting */}
      {result && (
        <>
          <section className="panel" style={{ marginBottom: 12 }}>
            <div className="panel-header">
              <h2 className="panel-title">
                Performance Summary · {result.strategy_name} on {result.symbol} ({result.timeframe})
              </h2>
              <span className="tag mono">{result.data_source} · {result.bar_count} bars</span>
            </div>
            <div className="panel-body">
              <div className="kpi-strip">
                <div className="kpi-box">
                  <div className="label">Total Return</div>
                  <div className={`val ${result.metrics.total_return_pct >= 0 ? "pos" : "neg"}`}>
                    {result.metrics.total_return_pct >= 0 ? "+" : ""}
                    {result.metrics.total_return_pct.toFixed(2)}%
                  </div>
                </div>
                <div className="kpi-box">
                  <div className="label">Buy & Hold</div>
                  <div className="val muted">{result.metrics.buy_and_hold_return_pct.toFixed(2)}%</div>
                </div>
                <div className="kpi-box">
                  <div className="label">Final Equity</div>
                  <div className="val mono">${result.metrics.final_equity.toLocaleString()}</div>
                </div>
                <div className="kpi-box">
                  <div className="label">Sharpe / Sortino</div>
                  <div className="val sky">
                    {result.metrics.sharpe.toFixed(2)} / {result.metrics.sortino.toFixed(2)}
                  </div>
                </div>
                <div className="kpi-box">
                  <div className="label">Max Drawdown</div>
                  <div className="val warn">{result.metrics.max_drawdown_pct.toFixed(2)}%</div>
                </div>
                <div className="kpi-box">
                  <div className="label">Win Rate</div>
                  <div className="val mono">{(result.metrics.win_rate * 100).toFixed(1)}%</div>
                </div>
                <div className="kpi-box">
                  <div className="label">Profit Factor</div>
                  <div className="val mono">{result.metrics.profit_factor.toFixed(2)}</div>
                </div>
                <div className="kpi-box">
                  <div className="label">Trades / Fees</div>
                  <div className="val mono">
                    {result.metrics.trade_count} / ${result.metrics.total_fees.toFixed(0)}
                  </div>
                </div>
              </div>
            </div>
          </section>

          <section className="panel" style={{ marginBottom: 12, overflow: "hidden" }}>
            <PriceChart
              symbol={result.symbol}
              bars={result.bars}
              timeframe={result.timeframe as Timeframe}
              tradeMarkers={tradeMarkers}
              title={`Executed Trades Overlay · ${result.symbol}`}
              height={340}
            />
          </section>

          <div className="two-col-grid">
            <section className="panel" style={{ overflow: "hidden" }}>
              <div className="panel-header">
                <h2 className="panel-title">Equity vs Buy & Hold + Drawdown</h2>
                <span className="mono muted" style={{ fontSize: 11 }}>
                  Green: Strategy · Dashed: Buy & Hold
                </span>
              </div>
              <EquityAndDrawdownChart result={result} />
            </section>

            <section className="panel">
              <div className="panel-header">
                <h2 className="panel-title">Simulated Trade Ledger ({result.trades.length})</h2>
              </div>
              <div className="table-wrap scroll-list" style={{ maxHeight: 280 }}>
                <table>
                  <thead>
                    <tr>
                      <th>#</th>
                      <th>Side</th>
                      <th>Entry Px</th>
                      <th>Exit Px</th>
                      <th>Net PnL</th>
                      <th>Ret%</th>
                      <th>Reason</th>
                    </tr>
                  </thead>
                  <tbody>
                    {result.trades.map((tr) => (
                      <tr key={tr.trade_id}>
                        <td className="mono">{tr.trade_id}</td>
                        <td>
                          <span className={`tag ${tr.side === "long" ? "tag-emerald" : "tag-crimson"}`}>
                            {tr.side.toUpperCase()}
                          </span>
                        </td>
                        <td className="mono">{tr.entry_price.toFixed(2)}</td>
                        <td className="mono">{tr.exit_price.toFixed(2)}</td>
                        <td className={`mono ${tr.net_pnl >= 0 ? "pos" : "neg"}`}>
                          {tr.net_pnl >= 0 ? "+" : ""}${tr.net_pnl.toFixed(2)}
                        </td>
                        <td className={`mono ${tr.return_pct >= 0 ? "pos" : "neg"}`}>
                          {tr.return_pct >= 0 ? "+" : ""}
                          {tr.return_pct.toFixed(2)}%
                        </td>
                        <td className="mono muted">{tr.exit_reason}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          </div>
        </>
      )}
    </div>
  );
};
