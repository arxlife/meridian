import React, { useEffect, useState } from "react";
import { api } from "../api/client";
import type {
  AIHarnessInfo,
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

  const loadAll = async () => {
    try {
      const [strats, sigs, labRuns, hs] = await Promise.all([
        api.getStrategies(),
        api.getSignals(),
        api.getLabRuns(),
        api.getAIHarnesses(),
      ]);
      setStrategies(strats);
      setSignals(sigs);
      setRuns(labRuns);
      setHarnesses(hs);
      if (!activeRun && labRuns.length > 0) setActiveRun(labRuns[0]);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to load strategy lab", true);
    }
  };

  useEffect(() => {
    void loadAll();
  }, []);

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
