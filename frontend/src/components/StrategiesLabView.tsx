import React, { useEffect, useMemo, useState } from "react";
import { api, getLatestBenchmark, runBatchBenchmark } from "../api/client";
import type {
  AIHarnessInfo,
  BatchBenchmarkReport,
  BenchmarkVerdict,
  CustomStrategyRules,
  Quote,
  RuleCondition,
  RuleOperand,
  StrategyAIAssistResponse,
  StrategyInfo,
  StrategySignal,
  Timeframe,
  WalkForwardResult,
} from "../types/meridian";

interface StrategiesLabViewProps {
  quotes: Quote[];
  onNotify: (msg: string, isError?: boolean) => void;
}

const RULE_INDICATORS = [
  "close",
  "open",
  "high",
  "low",
  "ema",
  "sma",
  "rsi",
  "atr",
  "macd",
  "macd_signal",
  "macd_hist",
  "vwap",
  "zscore",
  "bb_upper",
  "bb_mid",
  "bb_lower",
  "pct_b",
  "donchian_upper",
  "donchian_lower",
  "adx",
  "volume_ratio",
  "const",
];

const PERIOD_INDICATORS = new Set([
  "ema",
  "sma",
  "rsi",
  "atr",
  "vwap",
  "zscore",
  "bb_upper",
  "bb_mid",
  "bb_lower",
  "pct_b",
  "donchian_upper",
  "donchian_lower",
  "adx",
  "volume_ratio",
]);

const DEFAULT_RULES: CustomStrategyRules = {
  entry_long_logic: "all",
  entry_long: [
    { left: { indicator: "close" }, op: ">", right: { indicator: "vwap", period: 24 } },
    { left: { indicator: "rsi", period: 14 }, op: "<", right: { indicator: "const", value: 42 } },
  ],
  entry_short_logic: "all",
  entry_short: [
    { left: { indicator: "close" }, op: "<", right: { indicator: "vwap", period: 24 } },
    { left: { indicator: "rsi", period: 14 }, op: ">", right: { indicator: "const", value: 58 } },
  ],
};

function describeCondition(c: RuleCondition): string {
  const fmtOp = (o: RuleOperand) => {
    if (o.indicator === "const") return String(o.value ?? 0);
    if (o.period) return `${o.indicator}(${o.period})`;
    return o.indicator;
  };
  return `${fmtOp(c.left)} ${c.op} ${fmtOp(c.right)}`;
}

function verdictBadgeClass(verdict: BenchmarkVerdict): string {
  const v = String(verdict || "").toLowerCase();
  if (v === "keep") return "verdict-badge verdict-keep";
  if (v === "prune") return "verdict-badge verdict-prune";
  return "verdict-badge verdict-watch";
}

export const StrategiesLabView: React.FC<StrategiesLabViewProps> = ({ quotes, onNotify }) => {
  const [studioTab, setStudioTab] = useState<"lab" | "builder">("lab");
  const [strategies, setStrategies] = useState<StrategyInfo[]>([]);
  const [harnesses, setHarnesses] = useState<AIHarnessInfo[]>([]);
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

  // Watchlist Batch Walk-Forward Benchmark state
  const [benchTimeframe, setBenchTimeframe] = useState<"15m" | "1h" | "4h" | "1d">("1h");
  const [benchFolds, setBenchFolds] = useState(3);
  const [benchBarsLimit, setBenchBarsLimit] = useState(340);
  const [benchSymbolsText, setBenchSymbolsText] = useState("");
  const [benchAutoPrune, setBenchAutoPrune] = useState(false);
  const [runningBenchmark, setRunningBenchmark] = useState(false);
  const [benchmarkReport, setBenchmarkReport] = useState<BatchBenchmarkReport | null>(null);
  const [selectedBenchStrategy, setSelectedBenchStrategy] = useState<string | null>(null);
  const [benchDetailTab, setBenchDetailTab] = useState<"pairs" | "skipped" | "failures" | "none">("pairs");

  // Manual Builder & Revision state
  const [editingId, setEditingId] = useState<string | null>(null);
  const [bName, setBName] = useState("Custom VWAP RSI Scalper");
  const [bCategory, setBCategory] = useState("Scalping & Intraday");
  const [bTimeframe, setBTimeframe] = useState<Timeframe>("15m");
  const [bDesc, setBDesc] = useState("Intraday VWAP regime filtered by RSI pullback.");
  const [bRules, setBRules] = useState<CustomStrategyRules>(DEFAULT_RULES);
  const [bAtrPeriod, setBAtrPeriod] = useState(14);
  const [bSlMult, setBSlMult] = useState(1.4);
  const [bTpMult, setBTpMult] = useState(2.2);
  const [bConfBase, setBConfBase] = useState(0.68);
  const [bNote, setBNote] = useState("Manual strategy revision");
  const [savingBuilder, setSavingBuilder] = useState(false);

  // AI Strategy Architect state
  const [aiPrompt, setAiPrompt] = useState("Build a 15m scalping strategy using VWAP and RSI with tight 1.3 ATR stops.");
  const [aiHarness, setAiHarness] = useState("");
  const [aiLoading, setAiLoading] = useState(false);
  const [aiDraft, setAiDraft] = useState<StrategyAIAssistResponse | null>(null);

  const loadAll = async (preserveBenchmark = false) => {
    try {
      const [strats, sigs, labRuns, hs, latestBench] = await Promise.all([
        api.getStrategies(),
        api.getSignals(),
        api.getLabRuns(),
        api.getAIHarnesses(),
        preserveBenchmark ? Promise.resolve(null) : getLatestBenchmark().catch(() => null),
      ]);
      setStrategies(strats);
      setSignals(sigs);
      setRuns(labRuns);
      setHarnesses(hs);
      if (!activeRun && labRuns.length > 0) setActiveRun(labRuns[0]);
      if (!preserveBenchmark && latestBench) {
        setBenchmarkReport(latestBench);
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to load strategy lab", true);
    }
  };

  useEffect(() => {
    void loadAll();
  }, []);

  const sortedLeaderboard = useMemo(() => {
    const rows = benchmarkReport?.leaderboard ?? [];
    return [...rows].sort((a, b) => {
      if (a.rank && b.rank && a.rank !== b.rank) return a.rank - b.rank;
      return b.composite_score - a.composite_score;
    });
  }, [benchmarkReport]);

  const filteredPairs = useMemo(() => {
    const pairs = benchmarkReport?.pair_results ?? [];
    if (!selectedBenchStrategy) return pairs;
    return pairs.filter((p) => p.strategy_id === selectedBenchStrategy);
  }, [benchmarkReport, selectedBenchStrategy]);

  const hasBenchmarkResults = Boolean(
    benchmarkReport &&
      (benchmarkReport.available ||
        benchmarkReport.benchmark_id ||
        benchmarkReport.leaderboard.length > 0 ||
        benchmarkReport.skipped_symbols.length > 0 ||
        benchmarkReport.failures.length > 0)
  );

  const handleRunBatchBenchmark = async (e: React.FormEvent) => {
    e.preventDefault();
    setRunningBenchmark(true);
    try {
      const parsedSymbols = benchSymbolsText
        .split(/[\s,]+/)
        .map((s) => s.trim().toUpperCase())
        .filter(Boolean);
      const report = await runBatchBenchmark({
        timeframe: benchTimeframe,
        n_folds: benchFolds,
        bars_limit: benchBarsLimit,
        symbols: parsedSymbols.length > 0 ? parsedSymbols : null,
        auto_prune: benchAutoPrune,
      });
      setBenchmarkReport(report);
      setSelectedBenchStrategy(null);
      if (report.failures.length > 0 && report.pair_results.length === 0) {
        setBenchDetailTab("failures");
      } else if (report.skipped_symbols.length > 0 && report.pair_results.length === 0) {
        setBenchDetailTab("skipped");
      } else {
        setBenchDetailTab("pairs");
      }
      const prunedSummary =
        report.pruned_strategies.length > 0 ? ` · pruned: ${report.pruned_strategies.join(", ")}` : "";
      onNotify(
        `Watchlist benchmark finished: ${report.symbols_tested.length} symbol(s), ${report.leaderboard.length} strategies${prunedSummary}`
      );
      await loadAll(true);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Watchlist benchmark failed", true);
    } finally {
      setRunningBenchmark(false);
    }
  };

  const inspectedStrategyId = studioTab === "builder" && editingId ? editingId : labStrategy;
  useEffect(() => {
    void api.getStrategyVersions(inspectedStrategyId).then(setVersions).catch(() => setVersions([]));
  }, [inspectedStrategyId, strategies]);

  const handleToggle = async (sid: string) => {
    try {
      await api.toggleStrategy(sid);
      await loadAll();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Toggle failed", true);
    }
  };

  const handleLoadIntoBuilder = (s: StrategyInfo) => {
    if (s.is_custom && s.rules) {
      setEditingId(s.strategy_id);
      setBName(s.name);
      setBCategory(s.category);
      setBTimeframe((s.timeframe as Timeframe) || "15m");
      setBDesc(s.description);
      setBRules(s.rules);
    } else {
      setEditingId(null);
      setBName(`${s.name} Custom`);
      setBCategory(s.category);
      setBTimeframe("15m");
      setBDesc(s.description);
      setBRules(DEFAULT_RULES);
    }
    setBAtrPeriod(Number(s.params.atr_period ?? 14));
    setBSlMult(Number(s.params.atr_sl_mult ?? 1.5));
    setBTpMult(Number(s.params.atr_tp_mult ?? 2.5));
    setBConfBase(Number(s.params.confidence_base ?? 0.68));
    setStudioTab("builder");
  };

  const handleSaveBuilder = async (e: React.FormEvent) => {
    e.preventDefault();
    setSavingBuilder(true);
    try {
      const params = {
        atr_period: bAtrPeriod,
        atr_sl_mult: bSlMult,
        atr_tp_mult: bTpMult,
        confidence_base: bConfBase,
      };
      if (editingId) {
        const updated = await api.reviseCustomStrategy(editingId, {
          name: bName,
          category: bCategory,
          description: bDesc,
          timeframe: bTimeframe,
          rules: bRules,
          params,
          source: "manual",
          note: bNote || "Manual builder update",
        });
        onNotify(`Saved ${updated.name} v${updated.version}`);
      } else {
        const created = await api.createCustomStrategy({
          name: bName,
          category: bCategory,
          description: bDesc,
          timeframe: bTimeframe,
          rules: bRules,
          params,
          source: "manual",
          note: bNote || "Created in Strategy Builder",
        });
        setEditingId(created.strategy_id);
        onNotify(`Created custom strategy ${created.name} (${created.strategy_id})`);
      }
      await loadAll();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to save custom strategy", true);
    } finally {
      setSavingBuilder(false);
    }
  };

  const handleDeleteCustom = async (sid: string) => {
    try {
      await api.deleteCustomStrategy(sid);
      if (editingId === sid) setEditingId(null);
      if (labStrategy === sid) setLabStrategy("momentum_breakout");
      onNotify(`Deleted custom strategy ${sid}`);
      await loadAll();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Delete failed", true);
    }
  };

  const handleGenerateAI = async (reviseSelected: boolean) => {
    setAiLoading(true);
    try {
      const res = await api.aiAssistStrategy({
        prompt: aiPrompt,
        strategy_id: reviseSelected ? editingId || labStrategy : null,
        harness_id: aiHarness || null,
      });
      setAiDraft(res);
      onNotify(`Generated draft via ${res.harness_id} (${res.source})`);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "AI strategy assist failed", true);
    } finally {
      setAiLoading(false);
    }
  };

  const applyDraftToBuilder = () => {
    if (!aiDraft) return;
    const d = aiDraft.draft;
    setBName(d.name);
    setBCategory(d.category);
    setBTimeframe((d.timeframe as Timeframe) || "15m");
    setBDesc(d.description);
    setBRules(d.rules);
    setBAtrPeriod(Number(d.params.atr_period ?? 14));
    setBSlMult(Number(d.params.atr_sl_mult ?? 1.5));
    setBTpMult(Number(d.params.atr_tp_mult ?? 2.6));
    setBConfBase(Number(d.params.confidence_base ?? 0.68));
    setBNote(`AI draft (${aiDraft.harness_id}): ${d.rationale.slice(0, 80)}`);
  };

  const saveDraftDirectly = async () => {
    if (!aiDraft) return;
    setSavingBuilder(true);
    try {
      const d = aiDraft.draft;
      if (editingId) {
        const rev = await api.reviseCustomStrategy(editingId, {
          name: d.name,
          category: d.category,
          description: d.description,
          timeframe: d.timeframe,
          rules: d.rules,
          params: d.params,
          source: `ai:${aiDraft.harness_id}`,
          note: d.rationale.slice(0, 120),
        });
        onNotify(`AI revised ${rev.name} to v${rev.version}`);
      } else {
        const created = await api.createCustomStrategy({
          name: d.name,
          category: d.category,
          description: d.description,
          timeframe: d.timeframe,
          rules: d.rules,
          params: d.params,
          source: `ai:${aiDraft.harness_id}`,
          note: d.rationale.slice(0, 120),
        });
        setEditingId(created.strategy_id);
        onNotify(`Created AI strategy ${created.name}`);
      }
      await loadAll();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Save AI draft failed", true);
    } finally {
      setSavingBuilder(false);
    }
  };

  const updateCond = (
    listKey: "entry_long" | "entry_short",
    idx: number,
    patch: Partial<RuleCondition>
  ) => {
    setBRules((prev) => {
      const list = [...prev[listKey]];
      list[idx] = { ...list[idx], ...patch };
      return { ...prev, [listKey]: list };
    });
  };

  const addCondRow = (listKey: "entry_long" | "entry_short") => {
    setBRules((prev) => ({
      ...prev,
      [listKey]: [
        ...prev[listKey],
        { left: { indicator: "close" }, op: ">", right: { indicator: "ema", period: 20 } },
      ],
    }));
  };

  const removeCondRow = (listKey: "entry_long" | "entry_short", idx: number) => {
    setBRules((prev) => ({
      ...prev,
      [listKey]: prev[listKey].filter((_, i) => i !== idx),
    }));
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
      await api.rollbackStrategy(inspectedStrategyId, version);
      onNotify(`Rolled back ${inspectedStrategyId} to v${version}`);
      await loadAll();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Rollback failed", true);
    }
  };

  return (
    <div>
      {/* Strategy Registry Grid */}
      <section className="panel" style={{ marginBottom: 12 }}>
        <div className="panel-header">
          <div className="row" style={{ gap: 10, flexWrap: "wrap", minWidth: 0 }}>
            <h2 className="panel-title">Strategy Registry ({strategies.length} Active Models)</h2>
            <div className="pill-tabs pill-tabs-scroll">
              <button
                type="button"
                className={`pill-tab ${studioTab === "lab" ? "active" : ""}`}
                onClick={() => setStudioTab("lab")}
              >
                Walk-Forward OOS Lab
              </button>
              <button
                type="button"
                className={`pill-tab ${studioTab === "builder" ? "active" : ""}`}
                onClick={() => setStudioTab("builder")}
              >
                Strategy Builder & AI Studio
              </button>
            </div>
          </div>
          <button
            type="button"
            className="btn btn-sm btn-primary"
            onClick={() => {
              setEditingId(null);
              setStudioTab("builder");
            }}
          >
            + New Custom Strategy
          </button>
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
                    <div className="row" style={{ gap: 4 }}>
                      {s.is_custom && <span className="tag tag-sky">CUSTOM</span>}
                      {s.timeframe && <span className="tag mono">{s.timeframe}</span>}
                      <span className="tag">v{s.version}</span>
                    </div>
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
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 4 }}>
                    <span className={`tag ${s.enabled ? "tag-emerald" : ""}`}>{s.enabled ? "ENABLED" : "PAUSED"}</span>
                    <div className="row" style={{ gap: 4 }}>
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={() => handleLoadIntoBuilder(s)}
                      >
                        {s.is_custom ? "Edit Rules" : "Clone"}
                      </button>
                      {s.is_custom && (
                        <button
                          type="button"
                          className="btn btn-sm btn-crimson"
                          onClick={() => handleDeleteCustom(s.strategy_id)}
                        >
                          Del
                        </button>
                      )}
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
              </div>
            ))}
          </div>
        </div>
      </section>

      {/* Manual Strategy Builder & AI Strategy Architect */}
      {studioTab === "builder" && (
        <div className="two-col-grid">
          <section className="panel">
            <div className="panel-header">
              <h2 className="panel-title">
                {editingId ? `Edit & Revise: ${editingId}` : "Manual Strategy Rule Builder"}
              </h2>
              {editingId && (
                <button type="button" className="btn btn-sm" onClick={() => setEditingId(null)}>
                  Switch to New
                </button>
              )}
            </div>
            <form className="panel-body" onSubmit={handleSaveBuilder}>
              <div className="field-row">
                <div className="field-group">
                  <label>Strategy Name</label>
                  <input value={bName} onChange={(e) => setBName(e.target.value)} required />
                </div>
                <div className="field-group">
                  <label>Category</label>
                  <input value={bCategory} onChange={(e) => setBCategory(e.target.value)} />
                </div>
                <div className="field-group">
                  <label>Timeframe</label>
                  <select value={bTimeframe} onChange={(e) => setBTimeframe(e.target.value as Timeframe)}>
                    {(["1m", "5m", "15m", "1h", "4h", "1d"] as Timeframe[]).map((tf) => (
                      <option key={tf} value={tf}>
                        {tf}
                      </option>
                    ))}
                  </select>
                </div>
              </div>

              <div className="field-group">
                <label>Description</label>
                <input value={bDesc} onChange={(e) => setBDesc(e.target.value)} />
              </div>

              {/* Long Rules */}
              <div style={{ marginBottom: 10 }}>
                <div className="row" style={{ justifyContent: "space-between", marginBottom: 4 }}>
                  <label style={{ margin: 0 }}>Entry Long Conditions</label>
                  <div className="row" style={{ gap: 6 }}>
                    <select
                      value={bRules.entry_long_logic}
                      onChange={(e) =>
                        setBRules({ ...bRules, entry_long_logic: e.target.value as "all" | "any" })
                      }
                      style={{ width: 90 }}
                    >
                      <option value="all">Match ALL</option>
                      <option value="any">Match ANY</option>
                    </select>
                    <button type="button" className="btn btn-sm btn-emerald" onClick={() => addCondRow("entry_long")}>
                      + Long Rule
                    </button>
                  </div>
                </div>
                <div className="rule-grid">
                  {bRules.entry_long.map((c, idx) => (
                    <div key={idx} className="rule-row">
                      <select
                        value={c.left.indicator}
                        onChange={(e) =>
                          updateCond("entry_long", idx, {
                            left: { ...c.left, indicator: e.target.value, period: PERIOD_INDICATORS.has(e.target.value) ? c.left.period ?? 14 : undefined },
                          })
                        }
                        style={{ width: 120 }}
                      >
                        {RULE_INDICATORS.filter((k) => k !== "const").map((ind) => (
                          <option key={ind} value={ind}>
                            {ind}
                          </option>
                        ))}
                      </select>
                      {PERIOD_INDICATORS.has(c.left.indicator) && (
                        <input
                          type="number"
                          min={2}
                          max={200}
                          value={c.left.period ?? 14}
                          onChange={(e) =>
                            updateCond("entry_long", idx, {
                              left: { ...c.left, period: Number(e.target.value) || 14 },
                            })
                          }
                          style={{ width: 58 }}
                          title="Period"
                        />
                      )}
                      <select
                        value={c.op}
                        onChange={(e) =>
                          updateCond("entry_long", idx, {
                            op: e.target.value as RuleCondition["op"],
                          })
                        }
                        style={{ width: 112 }}
                      >
                        <option value=">">&gt;</option>
                        <option value=">=">&gt;=</option>
                        <option value="<">&lt;</option>
                        <option value="<=">&lt;=</option>
                        <option value="crosses_above">crosses_above</option>
                        <option value="crosses_below">crosses_below</option>
                      </select>
                      <select
                        value={c.right.indicator}
                        onChange={(e) =>
                          updateCond("entry_long", idx, {
                            right: {
                              indicator: e.target.value,
                              period: PERIOD_INDICATORS.has(e.target.value) ? c.right.period ?? 20 : undefined,
                              value: e.target.value === "const" ? c.right.value ?? 50 : undefined,
                            },
                          })
                        }
                        style={{ width: 120 }}
                      >
                        {RULE_INDICATORS.map((ind) => (
                          <option key={ind} value={ind}>
                            {ind}
                          </option>
                        ))}
                      </select>
                      {c.right.indicator === "const" && (
                        <input
                          type="number"
                          step="any"
                          value={c.right.value ?? 0}
                          onChange={(e) =>
                            updateCond("entry_long", idx, {
                              right: { ...c.right, value: Number(e.target.value) },
                            })
                          }
                          style={{ width: 68 }}
                        />
                      )}
                      {PERIOD_INDICATORS.has(c.right.indicator) && (
                        <input
                          type="number"
                          min={2}
                          max={200}
                          value={c.right.period ?? 20}
                          onChange={(e) =>
                            updateCond("entry_long", idx, {
                              right: { ...c.right, period: Number(e.target.value) || 20 },
                            })
                          }
                          style={{ width: 58 }}
                        />
                      )}
                      <button type="button" className="btn btn-sm" onClick={() => removeCondRow("entry_long", idx)}>
                        ×
                      </button>
                    </div>
                  ))}
                </div>
              </div>

              {/* Short Rules */}
              <div style={{ marginBottom: 10 }}>
                <div className="row" style={{ justifyContent: "space-between", marginBottom: 4 }}>
                  <label style={{ margin: 0 }}>Entry Short Conditions</label>
                  <div className="row" style={{ gap: 6 }}>
                    <select
                      value={bRules.entry_short_logic}
                      onChange={(e) =>
                        setBRules({ ...bRules, entry_short_logic: e.target.value as "all" | "any" })
                      }
                      style={{ width: 90 }}
                    >
                      <option value="all">Match ALL</option>
                      <option value="any">Match ANY</option>
                    </select>
                    <button type="button" className="btn btn-sm btn-crimson" onClick={() => addCondRow("entry_short")}>
                      + Short Rule
                    </button>
                  </div>
                </div>
                <div className="rule-grid">
                  {bRules.entry_short.map((c, idx) => (
                    <div key={idx} className="rule-row">
                      <select
                        value={c.left.indicator}
                        onChange={(e) =>
                          updateCond("entry_short", idx, {
                            left: { ...c.left, indicator: e.target.value, period: PERIOD_INDICATORS.has(e.target.value) ? c.left.period ?? 14 : undefined },
                          })
                        }
                        style={{ width: 120 }}
                      >
                        {RULE_INDICATORS.filter((k) => k !== "const").map((ind) => (
                          <option key={ind} value={ind}>
                            {ind}
                          </option>
                        ))}
                      </select>
                      {PERIOD_INDICATORS.has(c.left.indicator) && (
                        <input
                          type="number"
                          min={2}
                          max={200}
                          value={c.left.period ?? 14}
                          onChange={(e) =>
                            updateCond("entry_short", idx, {
                              left: { ...c.left, period: Number(e.target.value) || 14 },
                            })
                          }
                          style={{ width: 58 }}
                        />
                      )}
                      <select
                        value={c.op}
                        onChange={(e) =>
                          updateCond("entry_short", idx, {
                            op: e.target.value as RuleCondition["op"],
                          })
                        }
                        style={{ width: 112 }}
                      >
                        <option value=">">&gt;</option>
                        <option value=">=">&gt;=</option>
                        <option value="<">&lt;</option>
                        <option value="<=">&lt;=</option>
                        <option value="crosses_above">crosses_above</option>
                        <option value="crosses_below">crosses_below</option>
                      </select>
                      <select
                        value={c.right.indicator}
                        onChange={(e) =>
                          updateCond("entry_short", idx, {
                            right: {
                              indicator: e.target.value,
                              period: PERIOD_INDICATORS.has(e.target.value) ? c.right.period ?? 20 : undefined,
                              value: e.target.value === "const" ? c.right.value ?? 50 : undefined,
                            },
                          })
                        }
                        style={{ width: 120 }}
                      >
                        {RULE_INDICATORS.map((ind) => (
                          <option key={ind} value={ind}>
                            {ind}
                          </option>
                        ))}
                      </select>
                      {c.right.indicator === "const" && (
                        <input
                          type="number"
                          step="any"
                          value={c.right.value ?? 0}
                          onChange={(e) =>
                            updateCond("entry_short", idx, {
                              right: { ...c.right, value: Number(e.target.value) },
                            })
                          }
                          style={{ width: 68 }}
                        />
                      )}
                      {PERIOD_INDICATORS.has(c.right.indicator) && (
                        <input
                          type="number"
                          min={2}
                          max={200}
                          value={c.right.period ?? 20}
                          onChange={(e) =>
                            updateCond("entry_short", idx, {
                              right: { ...c.right, period: Number(e.target.value) || 20 },
                            })
                          }
                          style={{ width: 58 }}
                        />
                      )}
                      <button type="button" className="btn btn-sm" onClick={() => removeCondRow("entry_short", idx)}>
                        ×
                      </button>
                    </div>
                  ))}
                </div>
              </div>

              <div className="field-row">
                <div className="field-group">
                  <label>ATR Period</label>
                  <input type="number" min={2} max={100} value={bAtrPeriod} onChange={(e) => setBAtrPeriod(Number(e.target.value))} />
                </div>
                <div className="field-group">
                  <label>ATR SL Mult</label>
                  <input type="number" step={0.1} value={bSlMult} onChange={(e) => setBSlMult(Number(e.target.value))} />
                </div>
                <div className="field-group">
                  <label>ATR TP Mult</label>
                  <input type="number" step={0.1} value={bTpMult} onChange={(e) => setBTpMult(Number(e.target.value))} />
                </div>
                <div className="field-group">
                  <label>Conf Base</label>
                  <input type="number" step={0.01} min={0.1} max={1} value={bConfBase} onChange={(e) => setBConfBase(Number(e.target.value))} />
                </div>
              </div>

              <div className="field-group">
                <label>Revision Note</label>
                <input value={bNote} onChange={(e) => setBNote(e.target.value)} />
              </div>

              <button type="submit" className="btn btn-primary" disabled={savingBuilder} style={{ width: "100%" }}>
                {savingBuilder ? "Saving..." : editingId ? "Save New Revision" : "Create Custom Strategy"}
              </button>

              {versions.length > 0 && editingId && (
                <div style={{ marginTop: 12 }}>
                  <div className="panel-title" style={{ marginBottom: 4 }}>
                    Revisions ({editingId})
                  </div>
                  <div className="table-wrap" style={{ maxHeight: 130, overflowY: "auto" }}>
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

          {/* AI Strategy Architect */}
          <section className="panel">
            <div className="panel-header">
              <h2 className="panel-title">AI Strategy Architect</h2>
              <span className="tag tag-sky">AI Harness + Offline Quant Synth</span>
            </div>
            <div className="panel-body">
              <div className="pill-tabs" style={{ marginBottom: 8 }}>
                {[
                  { label: "15m VWAP Scalper", text: "Build a 15m VWAP + RSI scalping strategy with tight 1.3 ATR stops." },
                  { label: "Donchian Breakout", text: "Create a 1h Donchian breakout trend strategy confirmed by MACD histogram." },
                  { label: "Bollinger Mean Rev", text: "Design a 5m Bollinger Bands + RSI oversold/overbought reversal scalper." },
                  { label: "Tighten Stops", text: "Revise strategy to tighten stop loss and require ADX trend confirmation to cut drawdown." },
                ].map((preset) => (
                  <button
                    key={preset.label}
                    type="button"
                    className="pill-tab"
                    onClick={() => setAiPrompt(preset.text)}
                  >
                    {preset.label}
                  </button>
                ))}
              </div>

              <div className="field-group">
                <label>AI / CLI Harness (Optional)</label>
                <select value={aiHarness} onChange={(e) => setAiHarness(e.target.value)}>
                  <option value="">Auto (Configured AI Harness or Local Quant Synthesizer)</option>
                  {harnesses.map((h) => (
                    <option key={h.harness_id} value={h.harness_id}>
                      {h.display_name} ({h.status})
                    </option>
                  ))}
                </select>
              </div>

              <div className="field-group">
                <label>Design or Revision Prompt</label>
                <textarea rows={4} value={aiPrompt} onChange={(e) => setAiPrompt(e.target.value)} />
              </div>

              <div className="field-row">
                <button
                  type="button"
                  className="btn btn-primary"
                  disabled={aiLoading}
                  onClick={() => handleGenerateAI(false)}
                >
                  {aiLoading ? "Drafting..." : "Draft New Strategy"}
                </button>
                <button
                  type="button"
                  className="btn btn-amber"
                  disabled={aiLoading}
                  onClick={() => handleGenerateAI(true)}
                >
                  {aiLoading ? "Revising..." : `AI Revise (${editingId ?? labStrategy})`}
                </button>
              </div>

              {aiDraft && (
                <div
                  style={{
                    marginTop: 12,
                    padding: 10,
                    background: "var(--bg-inset)",
                    border: "1px solid var(--border-subtle)",
                    borderRadius: "var(--radius-sm)",
                  }}
                >
                  <div className="row" style={{ justifyContent: "space-between", marginBottom: 6 }}>
                    <strong>{aiDraft.draft.name}</strong>
                    <span className="tag mono">
                      {aiDraft.harness_id} · {aiDraft.draft.timeframe}
                    </span>
                  </div>
                  <p className="muted" style={{ margin: "4px 0 8px", fontSize: 11.5 }}>
                    {aiDraft.draft.rationale}
                  </p>
                  <div className="mono" style={{ fontSize: 11, marginBottom: 6 }}>
                    <div>
                      <span className="pos">LONG ({aiDraft.draft.rules.entry_long_logic}):</span>{" "}
                      {aiDraft.draft.rules.entry_long.map(describeCondition).join(" & ")}
                    </div>
                    <div>
                      <span className="neg">SHORT ({aiDraft.draft.rules.entry_short_logic}):</span>{" "}
                      {aiDraft.draft.rules.entry_short.map(describeCondition).join(" & ")}
                    </div>
                  </div>
                  <div className="row" style={{ gap: 8 }}>
                    <button type="button" className="btn btn-sm" onClick={applyDraftToBuilder}>
                      Load into Builder
                    </button>
                    <button
                      type="button"
                      className="btn btn-sm btn-emerald"
                      disabled={savingBuilder}
                      onClick={saveDraftDirectly}
                    >
                      {editingId ? "Save Revision Directly" : "Create Strategy Directly"}
                    </button>
                  </div>
                </div>
              )}
            </div>
          </section>
        </div>
      )}

      {/* Walk-Forward OOS Lab */}
      {studioTab === "lab" && (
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
      )}

      {/* Watchlist Batch Walk-Forward Benchmark */}
      {studioTab === "lab" && (
        <section className="panel" style={{ marginBottom: 12 }} aria-label="Watchlist Batch Walk-Forward Benchmark">
          <div className="panel-header">
            <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
              <h2 className="panel-title">Watchlist Batch Walk-Forward Benchmark</h2>
              <span className="tag tag-sky">Multi-Symbol OOS Matrix</span>
              {hasBenchmarkResults && benchmarkReport?.timeframe && (
                <span className="tag mono">
                  {benchmarkReport.timeframe}
                  {typeof benchmarkReport.duration_seconds === "number"
                    ? ` · ${benchmarkReport.duration_seconds.toFixed(1)}s`
                    : ""}
                </span>
              )}
            </div>
            {hasBenchmarkResults && benchmarkReport?.timestamp && (
              <span className="mono muted" style={{ fontSize: 11 }}>
                Last run: {new Date(benchmarkReport.timestamp).toLocaleString()}
              </span>
            )}
          </div>

          <div className="panel-body">
            <form className="bench-controls-form" onSubmit={handleRunBatchBenchmark}>
              <div className="bench-controls-grid">
                <div className="field-group">
                  <label htmlFor="bench-timeframe-select">Timeframe</label>
                  <select
                    id="bench-timeframe-select"
                    value={benchTimeframe}
                    onChange={(e) => setBenchTimeframe(e.target.value as "15m" | "1h" | "4h" | "1d")}
                    disabled={runningBenchmark}
                  >
                    {(["15m", "1h", "4h", "1d"] as const).map((tf) => (
                      <option key={tf} value={tf}>
                        {tf}
                      </option>
                    ))}
                  </select>
                </div>

                <div className="field-group">
                  <label htmlFor="bench-folds-input">Folds (n_folds)</label>
                  <input
                    id="bench-folds-input"
                    type="number"
                    min={2}
                    max={8}
                    value={benchFolds}
                    onChange={(e) => setBenchFolds(Math.max(2, Math.min(8, Number(e.target.value) || 3)))}
                    disabled={runningBenchmark}
                  />
                </div>

                <div className="field-group">
                  <label htmlFor="bench-bars-limit-input">Bars Limit</label>
                  <input
                    id="bench-bars-limit-input"
                    type="number"
                    min={120}
                    max={2000}
                    step={20}
                    value={benchBarsLimit}
                    onChange={(e) => setBenchBarsLimit(Math.max(120, Math.min(2000, Number(e.target.value) || 340)))}
                    disabled={runningBenchmark}
                  />
                </div>

                <div className="field-group bench-symbols-field">
                  <label htmlFor="bench-symbols-input">Symbols Filter (Optional)</label>
                  <input
                    id="bench-symbols-input"
                    type="text"
                    value={benchSymbolsText}
                    onChange={(e) => setBenchSymbolsText(e.target.value)}
                    placeholder="Blank = all watchlist symbols (e.g. SPY, NVDA, BTC-USD)"
                    disabled={runningBenchmark}
                  />
                </div>
              </div>

              <div className="bench-action-row">
                <label className="bench-prune-toggle">
                  <input
                    id="bench-auto-prune-toggle"
                    type="checkbox"
                    checked={benchAutoPrune}
                    onChange={(e) => setBenchAutoPrune(e.target.checked)}
                    disabled={runningBenchmark}
                  />
                  <span>
                    Auto-prune weak strategies{" "}
                    <span className="muted">(safety floor strictly preserves &gt;= 2 active strategies)</span>
                  </span>
                </label>

                <button
                  id="btn-run-batch-benchmark"
                  type="submit"
                  className="btn btn-primary"
                  disabled={runningBenchmark}
                >
                  {runningBenchmark ? "Running Watchlist Benchmark..." : "Run Watchlist Benchmark"}
                </button>
              </div>
            </form>

            {!hasBenchmarkResults ? (
              <div className="bench-empty-state muted">
                No watchlist batch benchmark has been executed yet. Click <strong>Run Watchlist Benchmark</strong> to
                evaluate all registered strategies across compatible watchlist symbols (&gt;= 120 bars required per
                symbol).
              </div>
            ) : (
              <>
                {/* Summary Pills */}
                <div className="bench-summary-pills">
                  <div className="bench-summary-pill">
                    <span className="label">Tested Symbols</span>
                    <strong className="mono sky">
                      {benchmarkReport?.symbols_tested_count ?? benchmarkReport?.symbols_tested.length ?? 0}
                    </strong>
                    {benchmarkReport && benchmarkReport.symbols_tested.length > 0 && (
                      <span className="sub mono" title={benchmarkReport.symbols_tested.join(", ")}>
                        {benchmarkReport.symbols_tested.slice(0, 6).join(", ")}
                        {benchmarkReport.symbols_tested.length > 6
                          ? ` +${benchmarkReport.symbols_tested.length - 6}`
                          : ""}
                      </span>
                    )}
                  </div>

                  <div className="bench-summary-pill">
                    <span className="label">Skipped (&lt;120 bars)</span>
                    <strong
                      className={`mono ${
                        (benchmarkReport?.skipped_symbols.length ?? 0) > 0 ? "warn" : ""
                      }`}
                    >
                      {benchmarkReport?.skipped_symbols.length ?? benchmarkReport?.symbols_skipped.length ?? 0}
                    </strong>
                    {benchmarkReport && benchmarkReport.skipped_symbols.length > 0 && (
                      <span className="sub mono">
                        {benchmarkReport.skipped_symbols.map((s) => `${s.symbol}(${s.bar_count})`).join(", ")}
                      </span>
                    )}
                  </div>

                  <div className="bench-summary-pill">
                    <span className="label">Strategies Evaluated</span>
                    <strong className="mono">
                      {benchmarkReport?.strategies_tested_count ?? sortedLeaderboard.length}
                    </strong>
                    <span className="sub mono">
                      {benchmarkReport?.pairs_succeeded ?? 0}/{benchmarkReport?.pairs_attempted ?? 0} pairs ok
                    </span>
                  </div>

                  <div className="bench-summary-pill">
                    <span className="label">Pruned (Floor &gt;= 2)</span>
                    <strong
                      className={`mono ${
                        (benchmarkReport?.pruned_strategies.length ?? 0) > 0 ? "neg" : "pos"
                      }`}
                    >
                      {benchmarkReport?.pruned_strategies.length ?? 0}
                    </strong>
                    <span className="sub mono">
                      {benchmarkReport && benchmarkReport.pruned_strategies.length > 0
                        ? benchmarkReport.pruned_strategies.join(", ")
                        : "No strategies disabled"}
                    </span>
                  </div>

                  <div className="bench-summary-pill">
                    <span className="label">Failures</span>
                    <strong className={`mono ${(benchmarkReport?.failures.length ?? 0) > 0 ? "neg" : "pos"}`}>
                      {benchmarkReport?.failures.length ?? 0}
                    </strong>
                    <span className="sub mono">
                      {(benchmarkReport?.failures.length ?? 0) > 0 ? "See failure diagnostics" : "Clean batch"}
                    </span>
                  </div>
                </div>

                {/* Desktop OOS Leaderboard Table */}
                <div className="table-wrap bench-desktop-table">
                  <table>
                    <thead>
                      <tr>
                        <th>Rank</th>
                        <th>Strategy</th>
                        <th>Verdict</th>
                        <th>Avg OOS Sharpe</th>
                        <th>Win Rate</th>
                        <th>Profit Factor</th>
                        <th>Return %</th>
                        <th>Max DD %</th>
                        <th>Pass Rate</th>
                        <th>Trades</th>
                      </tr>
                    </thead>
                    <tbody>
                      {sortedLeaderboard.map((row) => {
                        const isSelected = selectedBenchStrategy === row.strategy_id;
                        return (
                          <tr
                            key={row.strategy_id}
                            className={`clickable-row ${isSelected ? "selected-row" : ""}`}
                            onClick={() => {
                              setSelectedBenchStrategy((prev) =>
                                prev === row.strategy_id ? null : row.strategy_id
                              );
                              setBenchDetailTab("pairs");
                            }}
                            title={`${row.verdict_reason} — Click to filter pair results`}
                          >
                            <td className="mono">
                              <strong>#{row.rank}</strong>
                            </td>
                            <td>
                              <div className="bench-strategy-cell">
                                <strong>{row.strategy_name || row.strategy_id}</strong>
                                <div className="bench-strategy-sub">
                                  <span className="mono muted">{row.strategy_id}</span>
                                  {row.pruned && <span className="tag tag-crimson">PRUNED</span>}
                                  {!row.pruned && !row.enabled && <span className="tag">PAUSED</span>}
                                  {row.prune_blocked_by_floor && (
                                    <span className="tag tag-amber" title="Kept active by >= 2 safety floor">
                                      FLOOR &gt;= 2
                                    </span>
                                  )}
                                </div>
                              </div>
                            </td>
                            <td>
                              <span className={verdictBadgeClass(row.verdict)} title={row.verdict_reason}>
                                {String(row.verdict).toUpperCase()}
                              </span>
                            </td>
                            <td className={`mono ${row.avg_oos_sharpe >= 0 ? "pos" : "neg"}`}>
                              {row.avg_oos_sharpe.toFixed(2)}
                            </td>
                            <td className="mono">{(row.avg_oos_win_rate * 100).toFixed(1)}%</td>
                            <td className="mono">{row.avg_oos_profit_factor.toFixed(2)}</td>
                            <td
                              className={`mono ${row.avg_oos_return_pct >= 0 ? "pos" : "neg"}`}
                              title={`Total OOS Return across pairs: ${row.total_oos_return_pct >= 0 ? "+" : ""}${row.total_oos_return_pct.toFixed(2)}%`}
                            >
                              {row.avg_oos_return_pct >= 0 ? "+" : ""}
                              {row.avg_oos_return_pct.toFixed(2)}%
                            </td>
                            <td className={`mono ${row.max_oos_drawdown_pct > 15 ? "warn" : ""}`}>
                              {row.max_oos_drawdown_pct.toFixed(2)}%
                            </td>
                            <td className="mono">
                              {(row.pass_rate * 100).toFixed(0)}%{" "}
                              <span className="muted">
                                ({row.pass_count}/{row.tested_count})
                              </span>
                            </td>
                            <td className="mono">{row.total_oos_trades}</td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>

                {/* Mobile OOS Leaderboard Cards */}
                <div className="bench-mobile-cards">
                  {sortedLeaderboard.map((row) => {
                    const isSelected = selectedBenchStrategy === row.strategy_id;
                    return (
                      <div
                        key={row.strategy_id}
                        className={`bench-mobile-card ${isSelected ? "selected" : ""}`}
                        onClick={() => {
                          setSelectedBenchStrategy((prev) => (prev === row.strategy_id ? null : row.strategy_id));
                          setBenchDetailTab("pairs");
                        }}
                      >
                        <div className="bench-mobile-card-head">
                          <div style={{ minWidth: 0 }}>
                            <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
                              <span className="mono sky">
                                <strong>#{row.rank}</strong>
                              </span>
                              <strong style={{ fontSize: 13 }}>{row.strategy_name || row.strategy_id}</strong>
                            </div>
                            <div className="bench-strategy-sub" style={{ marginTop: 3 }}>
                              <span className="mono muted">{row.strategy_id}</span>
                              {row.pruned && <span className="tag tag-crimson">PRUNED</span>}
                              {row.prune_blocked_by_floor && <span className="tag tag-amber">FLOOR &gt;= 2</span>}
                            </div>
                          </div>
                          <span className={verdictBadgeClass(row.verdict)}>
                            {String(row.verdict).toUpperCase()}
                          </span>
                        </div>

                        <div className="bench-mobile-stats">
                          <div>
                            <span className="label">Avg Sharpe</span>
                            <span className={`mono ${row.avg_oos_sharpe >= 0 ? "pos" : "neg"}`}>
                              {row.avg_oos_sharpe.toFixed(2)}
                            </span>
                          </div>
                          <div>
                            <span className="label">Win Rate</span>
                            <span className="mono">{(row.avg_oos_win_rate * 100).toFixed(1)}%</span>
                          </div>
                          <div>
                            <span className="label">Profit Factor</span>
                            <span className="mono">{row.avg_oos_profit_factor.toFixed(2)}</span>
                          </div>
                          <div>
                            <span className="label">Return %</span>
                            <span className={`mono ${row.avg_oos_return_pct >= 0 ? "pos" : "neg"}`}>
                              {row.avg_oos_return_pct >= 0 ? "+" : ""}
                              {row.avg_oos_return_pct.toFixed(2)}%
                            </span>
                          </div>
                          <div>
                            <span className="label">Max DD %</span>
                            <span className={`mono ${row.max_oos_drawdown_pct > 15 ? "warn" : ""}`}>
                              {row.max_oos_drawdown_pct.toFixed(2)}%
                            </span>
                          </div>
                          <div>
                            <span className="label">Pass Rate</span>
                            <span className="mono">
                              {(row.pass_rate * 100).toFixed(0)}% ({row.pass_count}/{row.tested_count})
                            </span>
                          </div>
                          <div>
                            <span className="label">Trades</span>
                            <span className="mono">{row.total_oos_trades}</span>
                          </div>
                          <div>
                            <span className="label">Score</span>
                            <span className="mono sky">{row.composite_score.toFixed(1)}</span>
                          </div>
                        </div>

                        {row.verdict_reason && (
                          <div className="muted" style={{ fontSize: 11, marginTop: 6 }}>
                            {row.verdict_reason}
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>

                {/* Expandable Per-Pair / Skipped / Failure Details */}
                <div className="bench-details-bar">
                  <div className="pill-tabs pill-tabs-scroll">
                    <button
                      type="button"
                      className={`pill-tab ${benchDetailTab === "pairs" ? "active" : ""}`}
                      onClick={() => setBenchDetailTab("pairs")}
                    >
                      Per-Pair Breakdown ({filteredPairs.length})
                    </button>
                    <button
                      type="button"
                      className={`pill-tab ${benchDetailTab === "skipped" ? "active" : ""}`}
                      onClick={() => setBenchDetailTab("skipped")}
                    >
                      Skipped &lt;120 Bars ({benchmarkReport?.skipped_symbols.length ?? 0})
                    </button>
                    <button
                      type="button"
                      className={`pill-tab ${benchDetailTab === "failures" ? "active" : ""}`}
                      onClick={() => setBenchDetailTab("failures")}
                    >
                      Failures ({benchmarkReport?.failures.length ?? 0})
                    </button>
                    {benchDetailTab !== "none" && (
                      <button
                        type="button"
                        className="pill-tab"
                        onClick={() => setBenchDetailTab("none")}
                      >
                        Collapse
                      </button>
                    )}
                  </div>

                  {selectedBenchStrategy && (
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => setSelectedBenchStrategy(null)}
                    >
                      Clear Filter: {selectedBenchStrategy} ×
                    </button>
                  )}
                </div>

                {benchDetailTab === "pairs" && (
                  <div className="table-wrap" style={{ maxHeight: 260, overflowY: "auto" }}>
                    {filteredPairs.length === 0 ? (
                      <div className="muted" style={{ padding: 10 }}>
                        No completed pair evaluations to display.
                      </div>
                    ) : (
                      <table>
                        <thead>
                          <tr>
                            <th>Strategy</th>
                            <th>Symbol</th>
                            <th>Asset</th>
                            <th>Bars</th>
                            <th>Gate</th>
                            <th>OOS Sharpe</th>
                            <th>Return %</th>
                            <th>Max DD %</th>
                            <th>Win Rate</th>
                            <th>PF</th>
                            <th>WFE</th>
                            <th>Trades</th>
                          </tr>
                        </thead>
                        <tbody>
                          {filteredPairs.map((p) => (
                            <tr key={`${p.strategy_id}-${p.symbol}-${p.run_id}`}>
                              <td className="mono">{p.strategy_id}</td>
                              <td className="mono">
                                <strong>{p.symbol}</strong>
                              </td>
                              <td className="mono muted">{p.asset_class}</td>
                              <td className="mono">{p.bar_count}</td>
                              <td>
                                <span className={`tag ${p.passes_gate ? "tag-emerald" : "tag-crimson"}`}>
                                  {p.passes_gate ? "PASS" : "FAIL"}
                                </span>
                              </td>
                              <td className={`mono ${p.oos_sharpe >= 0 ? "pos" : "neg"}`}>
                                {p.oos_sharpe.toFixed(2)}
                              </td>
                              <td className={`mono ${p.oos_return_pct >= 0 ? "pos" : "neg"}`}>
                                {p.oos_return_pct >= 0 ? "+" : ""}
                                {p.oos_return_pct.toFixed(2)}%
                              </td>
                              <td className="mono">{p.oos_max_drawdown_pct.toFixed(2)}%</td>
                              <td className="mono">{(p.oos_win_rate * 100).toFixed(1)}%</td>
                              <td className="mono">{p.oos_profit_factor.toFixed(2)}</td>
                              <td className="mono">{p.wfe.toFixed(2)}</td>
                              <td className="mono">{p.oos_trade_count}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    )}
                  </div>
                )}

                {benchDetailTab === "skipped" && (
                  <div className="table-wrap" style={{ maxHeight: 220, overflowY: "auto" }}>
                    {(benchmarkReport?.skipped_symbols.length ?? 0) === 0 ? (
                      <div className="muted" style={{ padding: 10 }}>
                        All requested symbols met the &gt;= 120 bar minimum.
                      </div>
                    ) : (
                      <table>
                        <thead>
                          <tr>
                            <th>Symbol</th>
                            <th>Available Bars</th>
                            <th>Required Bars</th>
                            <th>Reason</th>
                          </tr>
                        </thead>
                        <tbody>
                          {benchmarkReport?.skipped_symbols.map((sk) => (
                            <tr key={sk.symbol}>
                              <td className="mono">
                                <strong>{sk.symbol}</strong>
                              </td>
                              <td className="mono warn">{sk.bar_count}</td>
                              <td className="mono">{sk.required_bars}</td>
                              <td className="muted">{sk.reason}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    )}
                  </div>
                )}

                {benchDetailTab === "failures" && (
                  <div className="table-wrap" style={{ maxHeight: 220, overflowY: "auto" }}>
                    {(benchmarkReport?.failures.length ?? 0) === 0 ? (
                      <div className="muted" style={{ padding: 10 }}>
                        Zero strategy/symbol evaluation failures recorded.
                      </div>
                    ) : (
                      <table>
                        <thead>
                          <tr>
                            <th>Strategy</th>
                            <th>Symbol</th>
                            <th>Asset</th>
                            <th>Error Type</th>
                            <th>Detail</th>
                          </tr>
                        </thead>
                        <tbody>
                          {benchmarkReport?.failures.map((f, idx) => (
                            <tr key={`${f.strategy_id}-${f.symbol}-${idx}`}>
                              <td className="mono">{f.strategy_id}</td>
                              <td className="mono">{f.symbol}</td>
                              <td className="mono muted">{f.asset_class}</td>
                              <td className="mono neg">{f.error_type}</td>
                              <td className="muted">{f.error}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    )}
                  </div>
                )}
              </>
            )}
          </div>
        </section>
      )}

      {/* Live Strategy Signals */}
      <section className="panel">
        <div className="panel-header">
          <h2 className="panel-title">Strategy Signal Scanner</h2>
          <button className="btn btn-sm" onClick={() => void loadAll()}>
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
