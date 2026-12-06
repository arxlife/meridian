import React, { useEffect, useState } from "react";
import { api } from "../api/client";
import type { NewsItem, SentimentSummary } from "../types/meridian";

interface NewsViewProps {
  onNotify: (msg: string, isError?: boolean) => void;
}

export const NewsView: React.FC<NewsViewProps> = ({ onNotify }) => {
  const [items, setItems] = useState<NewsItem[]>([]);
  const [summary, setSummary] = useState<SentimentSummary | null>(null);
  const [headline, setHeadline] = useState("");
  const [body, setBody] = useState("");
  const [symbolsInput, setSymbolsInput] = useState("");
  const [syncing, setSyncing] = useState(false);

  const loadData = async () => {
    try {
      const [n, s] = await Promise.all([api.getNews(), api.getSentiment()]);
      setItems(n);
      setSummary(s);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to load news", true);
    }
  };

  useEffect(() => {
    void loadData();
  }, []);

  const handleSyncLive = async () => {
    setSyncing(true);
    try {
      const res = await api.syncLiveNews();
      await loadData();
      const srcText = res.sources?.length ? ` (${res.sources.join(", ")})` : "";
      onNotify(`Synced ${res.ingested} live news item${res.ingested === 1 ? "" : "s"}${srcText} · ${res.total_items} indexed`);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Live news sync failed", true);
    } finally {
      setSyncing(false);
    }
  };

  const handleIngest = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!headline.trim()) return;
    try {
      const syms = symbolsInput
        .split(",")
        .map((s) => s.trim().toUpperCase())
        .filter(Boolean);
      const item = await api.ingestNews({
        headline,
        body,
        source: "operator-wire",
        symbols: syms.length ? syms : undefined,
      });
      setHeadline("");
      setBody("");
      setSymbolsInput("");
      onNotify(`Ingested (${item.sentiment_label} ${item.sentiment_score.toFixed(2)}) for ${item.symbols.join(", ")}`);
      await loadData();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Ingest failed", true);
    }
  };

  return (
    <div>
      <section className="panel" style={{ marginBottom: 12 }}>
        <div className="panel-header">
          <h2 className="panel-title">Live News &amp; Catalyst Sentiment Wire</h2>
          <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
            <button
              id="btn-sync-live-news"
              type="button"
              className="btn btn-sm btn-primary"
              onClick={handleSyncLive}
              disabled={syncing}
            >
              {syncing ? "Syncing..." : "Sync Live News"}
            </button>
            <button type="button" className="btn btn-sm" onClick={loadData}>
              Refresh
            </button>
          </div>
        </div>
      </section>

      {summary && (
        <div className="kpi-strip">
          <div className="kpi-box">
            <div className="label">Global Sentiment</div>
            <div className={`val ${summary.global_score >= 0.15 ? "pos" : summary.global_score <= -0.15 ? "neg" : ""}`}>
              {summary.global_score >= 0 ? "+" : ""}
              {summary.global_score.toFixed(3)} ({summary.global_label})
            </div>
          </div>
          <div className="kpi-box">
            <div className="label">Indexed Articles</div>
            <div className="val">{summary.item_count}</div>
          </div>
          <div className="kpi-box">
            <div className="label">Tracked Symbols</div>
            <div className="val sky">{Object.keys(summary.symbol_scores).length}</div>
          </div>
        </div>
      )}

      <div className="two-col-grid">
        <section className="panel">
          <div className="panel-header">
            <h2 className="panel-title">Time-Decayed Symbol Sentiment</h2>
            <button className="btn btn-sm" onClick={loadData}>
              Refresh
            </button>
          </div>
          <div className="panel-body">
            {summary &&
              Object.entries(summary.symbol_scores).map(([sym, score]) => {
                const pct = ((score + 1) / 2) * 100;
                const color = score >= 0.15 ? "var(--accent-emerald)" : score <= -0.15 ? "var(--accent-crimson)" : "var(--accent-sky)";
                return (
                  <div key={sym} style={{ marginBottom: 10 }}>
                    <div style={{ display: "flex", justifyContent: "space-between", fontSize: 11.5, marginBottom: 3 }} className="mono">
                      <strong>{sym}</strong>
                      <span style={{ color }}>
                        {score >= 0 ? "+" : ""}
                        {score.toFixed(3)}
                      </span>
                    </div>
                    <div className="sentiment-bar-track">
                      <div className="sentiment-bar-fill" style={{ width: `${pct}%`, background: color }} />
                    </div>
                  </div>
                );
              })}
          </div>
        </section>

        <section className="panel">
          <div className="panel-header">
            <h2 className="panel-title">Ingest News / Macro Event</h2>
          </div>
          <form className="panel-body" onSubmit={handleIngest}>
            <div className="field-group">
              <label htmlFor="news-headline-input">Headline</label>
              <input
                id="news-headline-input"
                value={headline}
                onChange={(e) => setHeadline(e.target.value)}
                placeholder="e.g. NVDA beats revenue guidance on strong data center inflows"
                required
              />
            </div>
            <div className="field-group">
              <label htmlFor="news-body-input">Details (Optional)</label>
              <textarea
                id="news-body-input"
                rows={3}
                value={body}
                onChange={(e) => setBody(e.target.value)}
                placeholder="Additional context for lexicon + negation scoring..."
              />
            </div>
            <div className="field-group">
              <label htmlFor="news-symbols-input">Symbols (comma-separated, auto-detected if blank)</label>
              <input
                id="news-symbols-input"
                value={symbolsInput}
                onChange={(e) => setSymbolsInput(e.target.value)}
                placeholder="NVDA, QQQ"
              />
            </div>
            <button id="btn-ingest-news" type="submit" className="btn btn-primary" style={{ width: "100%" }}>
              Score & Ingest Event
            </button>
          </form>
        </section>
      </div>

      <section className="panel">
        <div className="panel-header">
          <h2 className="panel-title">Scored News & Macro Telemetry Feed</h2>
        </div>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Score</th>
                <th>Category</th>
                <th>Symbols</th>
                <th>Headline</th>
                <th>Source</th>
              </tr>
            </thead>
            <tbody>
              {items.map((item) => (
                <tr key={item.news_id}>
                  <td className={`mono ${item.sentiment_score >= 0.15 ? "pos" : item.sentiment_score <= -0.15 ? "neg" : ""}`}>
                    {item.sentiment_score >= 0 ? "+" : ""}
                    {item.sentiment_score.toFixed(2)} ({item.sentiment_label})
                  </td>
                  <td>
                    <span className="tag">{item.category}</span>
                  </td>
                  <td className="mono sky">{item.symbols.join(", ")}</td>
                  <td>
                    <div>{item.headline}</div>
                    {item.body && <div style={{ fontSize: 11, color: "var(--text-muted)" }}>{item.body}</div>}
                  </td>
                  <td className="mono muted">{item.source}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
};
