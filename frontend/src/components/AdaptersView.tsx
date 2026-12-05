import React, { useEffect, useState } from "react";
import { api } from "../api/client";
import type { BrokerAdapterInfo, WebhookEvent } from "../types/meridian";

interface AdaptersViewProps {
  onRefresh: () => Promise<void>;
  onNotify: (msg: string, isError?: boolean) => void;
}

export const AdaptersView: React.FC<AdaptersViewProps> = ({ onRefresh, onNotify }) => {
  const [adapters, setAdapters] = useState<BrokerAdapterInfo[]>([]);
  const [events, setEvents] = useState<WebhookEvent[]>([]);
  const [healthMap, setHealthMap] = useState<Record<string, Record<string, unknown>>>({});
  const [whSymbol, setWhSymbol] = useState("SPY");
  const [whAction, setWhAction] = useState("buy");
  const [whQty, setWhQty] = useState("5");
  const [whComment, setWhComment] = useState("TradingView Breakout Test");

  const loadAll = async () => {
    try {
      const [adp, ev] = await Promise.all([api.getAdapters(), api.getWebhookEvents()]);
      setAdapters(adp);
      setEvents(ev);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to load adapters", true);
    }
  };

  useEffect(() => {
    void loadAll();
  }, []);

  const handleSetActive = async (adapterId: string) => {
    try {
      await api.setActiveAdapter(adapterId);
      onNotify(`Active execution broker switched to ${adapterId.toUpperCase()}`);
      await loadAll();
      await onRefresh();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to switch broker", true);
    }
  };

  const handleProbe = async (adapterId: string) => {
    try {
      const res = await api.checkAdapterHealth(adapterId);
      setHealthMap((prev) => ({ ...prev, [adapterId]: res }));
      onNotify(`${adapterId}: ${String(res.status ?? "checked")}`, !res.ok);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Health check failed", true);
    }
  };

  const handleSendTestWebhook = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      const res = await api.sendWebhookAlert({
        symbol: whSymbol,
        action: whAction,
        qty: whQty ? Number(whQty) : undefined,
        comment: whComment,
        alert_id: `ui-${Date.now()}`,
      });
      onNotify(`Webhook ${String(res.status)}: ${whAction.toUpperCase()} ${whSymbol}`);
      await loadAll();
      await onRefresh();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Webhook failed", true);
    }
  };

  const sampleJson = JSON.stringify(
    {
      symbol: whSymbol,
      action: whAction,
      qty: Number(whQty) || 5,
      order_type: "market",
      strategy_id: "tradingview",
      alert_id: "{{timenow}}-{{ticker}}",
      comment: whComment,
    },
    null,
    2
  );

  return (
    <div>
      <section className="panel" style={{ marginBottom: 12 }}>
        <div className="panel-header">
          <h2 className="panel-title">7 Pluggable Execution Broker Adapters</h2>
          <button className="btn btn-sm" onClick={loadAll}>
            Refresh
          </button>
        </div>
        <div className="panel-body">
          <div className="three-col-grid" style={{ marginBottom: 0 }}>
            {adapters.map((a) => {
              const probe = healthMap[a.adapter_id];
              return (
                <div
                  key={a.adapter_id}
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
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                      <strong>{a.display_name}</strong>
                      {a.active && <span className="tag tag-sky">ACTIVE</span>}
                    </div>
                    <div style={{ marginTop: 4, display: "flex", gap: 4, flexWrap: "wrap" }}>
                      <span className={`tag ${a.configured ? "tag-emerald" : "tag-amber"}`}>
                        {a.configured ? "CONFIGURED" : "NEEDS ENV CREDS"}
                      </span>
                      {a.supported_assets.map((asset) => (
                        <span key={asset} className="tag">
                          {asset}
                        </span>
                      ))}
                    </div>
                    <div className="mono" style={{ fontSize: 10.5, color: "var(--text-muted)", marginTop: 6 }}>
                      {a.capabilities.join(" · ")}
                    </div>
                    {probe && (
                      <div className="mono" style={{ fontSize: 11, marginTop: 6, color: probe.ok ? "var(--accent-emerald)" : "var(--accent-amber)" }}>
                        Probe: {String(probe.status)} {probe.detail ? `(${String(probe.detail)})` : ""}
                      </div>
                    )}
                  </div>
                  <div style={{ display: "flex", gap: 6 }}>
                    <button className="btn btn-sm" onClick={() => handleProbe(a.adapter_id)}>
                      Health Check
                    </button>
                    {!a.active && (
                      <button className="btn btn-sm btn-primary" onClick={() => handleSetActive(a.adapter_id)}>
                        Set Active
                      </button>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      </section>

      <div className="two-col-grid">
        <section className="panel">
          <div className="panel-header">
            <h2 className="panel-title">TradingView Webhook Ingress</h2>
            <span className="mono tag">POST /api/webhooks/tradingview</span>
          </div>
          <form className="panel-body" onSubmit={handleSendTestWebhook}>
            <div className="field-row">
              <div className="field-group">
                <label htmlFor="tv-symbol">Symbol</label>
                <input id="tv-symbol" value={whSymbol} onChange={(e) => setWhSymbol(e.target.value)} />
              </div>
              <div className="field-group">
                <label htmlFor="tv-action">Action</label>
                <select id="tv-action" value={whAction} onChange={(e) => setWhAction(e.target.value)}>
                  <option value="buy">buy</option>
                  <option value="sell">sell</option>
                  <option value="close">close</option>
                </select>
              </div>
            </div>
            <div className="field-row">
              <div className="field-group">
                <label htmlFor="tv-qty">Qty (blank = ATR/Kelly)</label>
                <input id="tv-qty" value={whQty} onChange={(e) => setWhQty(e.target.value)} />
              </div>
              <div className="field-group">
                <label htmlFor="tv-comment">Comment</label>
                <input id="tv-comment" value={whComment} onChange={(e) => setWhComment(e.target.value)} />
              </div>
            </div>

            <button id="btn-test-webhook" type="submit" className="btn btn-emerald" style={{ width: "100%", marginBottom: 10 }}>
              Dispatch Test TradingView Alert
            </button>

            <label>PineScript Alert JSON Template</label>
            <pre className="code-block" style={{ marginTop: 4 }}>
              {sampleJson}
            </pre>
          </form>
        </section>

        <section className="panel">
          <div className="panel-header">
            <h2 className="panel-title">Webhook Audit Log</h2>
          </div>
          <div className="table-wrap scroll-list">
            <table>
              <thead>
                <tr>
                  <th>Symbol</th>
                  <th>Action</th>
                  <th>Status</th>
                  <th>Order ID</th>
                  <th>Detail</th>
                </tr>
              </thead>
              <tbody>
                {events.length === 0 ? (
                  <tr>
                    <td colSpan={5} className="muted" style={{ textAlign: "center", padding: 18 }}>
                      No TradingView webhook events recorded yet.
                    </td>
                  </tr>
                ) : (
                  events.map((ev) => (
                    <tr key={ev.event_id}>
                      <td className="mono">
                        <strong>{ev.symbol}</strong>
                      </td>
                      <td className="mono">{ev.action}</td>
                      <td>
                        <span className={`tag ${ev.status === "executed" ? "tag-emerald" : "tag-amber"}`}>{ev.status}</span>
                      </td>
                      <td className="mono muted">{ev.order_id ?? "—"}</td>
                      <td className="muted">{ev.detail}</td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </section>
      </div>
    </div>
  );
};
