import React, { useEffect, useState } from "react";
import { api } from "../api/client";
import type { AIHarnessInfo, AIResponse, Quote } from "../types/meridian";

interface AIViewProps {
  selectedSymbol: string;
  quotes: Quote[];
  onNotify: (msg: string, isError?: boolean) => void;
}

export const AIView: React.FC<AIViewProps> = ({ selectedSymbol, quotes, onNotify }) => {
  const [harnesses, setHarnesses] = useState<AIHarnessInfo[]>([]);
  const [history, setHistory] = useState<Array<AIResponse & { prompt: string }>>([]);
  const [selectedHarness, setSelectedHarness] = useState("openrouter");
  const [template, setTemplate] = useState("analyze_market");
  const [symbol, setSymbol] = useState(selectedSymbol || "SPY");
  const [prompt, setPrompt] = useState("Assess current volatility regime, key support/resistance, and optimal strategy posture.");
  const [running, setRunning] = useState(false);
  const [lastResp, setLastResp] = useState<AIResponse | null>(null);

  const loadData = async () => {
    try {
      const [h, hist] = await Promise.all([api.getAIHarnesses(), api.getAIHistory()]);
      setHarnesses(h);
      setHistory(hist);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to load AI harnesses", true);
    }
  };

  useEffect(() => {
    void loadData();
  }, []);

  const handleRunPrompt = async (e: React.FormEvent) => {
    e.preventDefault();
    setRunning(true);
    try {
      const res = await api.runAIComplete({
        harness_id: selectedHarness,
        prompt,
        template: template || undefined,
        symbol,
      });
      setLastResp(res);
      if (!res.ok) {
        onNotify(res.error || "Harness returned an error", true);
      } else {
        onNotify(`Completed via ${res.harness_id} in ${res.latency_ms}ms`);
      }
      await loadData();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "AI call failed", true);
    } finally {
      setRunning(false);
    }
  };

  return (
    <div>
      <section className="panel" style={{ marginBottom: 12 }}>
        <div className="panel-header">
          <h2 className="panel-title">7 AI & Local CLI Harnesses</h2>
          <button className="btn btn-sm" onClick={loadData}>
            Refresh Status
          </button>
        </div>
        <div className="panel-body">
          <div className="three-col-grid" style={{ marginBottom: 0 }}>
            {harnesses.map((h) => (
              <div
                key={h.harness_id}
                style={{
                  border: "1px solid var(--border-subtle)",
                  borderRadius: "var(--radius-md)",
                  padding: 10,
                  background: "var(--bg-inset)",
                }}
              >
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                  <strong>{h.display_name}</strong>
                  <span className="tag">{h.kind.toUpperCase()}</span>
                </div>
                <div style={{ marginTop: 6, display: "flex", gap: 6, flexWrap: "wrap" }}>
                  <span className={`tag ${h.available ? "tag-emerald" : "tag-amber"}`}>{h.status}</span>
                  <span className="tag mono">{h.default_model}</span>
                </div>
                <div className="mono muted" style={{ fontSize: 10.5, marginTop: 6 }}>
                  {h.endpoint || h.binary}
                </div>
              </div>
            ))}
          </div>
        </div>
      </section>

      <div className="two-col-grid">
        <section className="panel">
          <div className="panel-header">
            <h2 className="panel-title">Quant Co-Pilot Prompt Console</h2>
          </div>
          <form className="panel-body" onSubmit={handleRunPrompt}>
            <div className="field-row">
              <div className="field-group">
                <label htmlFor="ai-harness-select">Target Harness</label>
                <select id="ai-harness-select" value={selectedHarness} onChange={(e) => setSelectedHarness(e.target.value)}>
                  {harnesses.map((h) => (
                    <option key={h.harness_id} value={h.harness_id}>
                      {h.display_name} ({h.status})
                    </option>
                  ))}
                </select>
              </div>
              <div className="field-group">
                <label htmlFor="ai-template-select">Context Template</label>
                <select id="ai-template-select" value={template} onChange={(e) => setTemplate(e.target.value)}>
                  <option value="analyze_market">Market Regime Brief</option>
                  <option value="review_lab_run">Walk-Forward Lab Review</option>
                  <option value="trade_thesis">Structured Trade Thesis</option>
                  <option value="">Raw Prompt</option>
                </select>
              </div>
            </div>

            <div className="field-group">
              <label htmlFor="ai-symbol-select">Focus Symbol</label>
              <select id="ai-symbol-select" value={symbol} onChange={(e) => setSymbol(e.target.value)}>
                {(quotes.length ? quotes.map((q) => q.symbol) : ["SPY", "NVDA", "BTC-USD"]).map((s) => (
                  <option key={s} value={s}>
                    {s}
                  </option>
                ))}
              </select>
            </div>

            <div className="field-group">
              <label htmlFor="ai-prompt-input">Prompt</label>
              <textarea id="ai-prompt-input" rows={4} value={prompt} onChange={(e) => setPrompt(e.target.value)} required />
            </div>

            <button id="btn-run-ai" type="submit" disabled={running} className="btn btn-primary" style={{ width: "100%" }}>
              {running ? "Executing Harness..." : "Invoke AI / CLI Harness"}
            </button>
          </form>
        </section>

        <section className="panel">
          <div className="panel-header">
            <h2 className="panel-title">Harness Output & Audit Trail</h2>
          </div>
          <div className="panel-body">
            {lastResp && (
              <div style={{ marginBottom: 12 }}>
                <div style={{ display: "flex", justifyContent: "space-between", marginBottom: 6 }} className="mono">
                  <span className={`tag ${lastResp.ok ? "tag-emerald" : "tag-crimson"}`}>
                    {lastResp.harness_id} · {lastResp.ok ? "OK" : "ERROR"}
                  </span>
                  <span className="muted">{lastResp.latency_ms} ms</span>
                </div>
                <pre className="code-block">{lastResp.ok ? lastResp.content : lastResp.error}</pre>
              </div>
            )}

            <label>Recent Invocations ({history.length})</label>
            <div className="table-wrap" style={{ maxHeight: 220, overflowY: "auto", marginTop: 4 }}>
              <table>
                <thead>
                  <tr>
                    <th>Harness</th>
                    <th>Status</th>
                    <th>Latency</th>
                    <th>Prompt</th>
                  </tr>
                </thead>
                <tbody>
                  {history.map((item) => (
                    <tr key={item.invocation_id}>
                      <td className="mono">{item.harness_id}</td>
                      <td>
                        <span className={`tag ${item.ok ? "tag-emerald" : "tag-amber"}`}>{item.ok ? "OK" : "ERR"}</span>
                      </td>
                      <td className="mono muted">{item.latency_ms}ms</td>
                      <td className="muted">{item.prompt.slice(0, 65)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </section>
      </div>
    </div>
  );
};
