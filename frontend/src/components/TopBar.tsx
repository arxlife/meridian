import React from "react";
import type { AccountSnapshot, EngineStatus } from "../types/meridian";

interface TopBarProps {
  status: EngineStatus | null;
  account: AccountSnapshot | null;
  wsConnected: boolean;
  onToggleAutonomous: () => void;
  onStep: () => void;
  onKillSwitch: () => void;
}

const fmtCurrency = (v: number | undefined) =>
  v === undefined
    ? "—"
    : v.toLocaleString("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 2 });

export const TopBar: React.FC<TopBarProps> = ({
  status,
  account,
  wsConnected,
  onToggleAutonomous,
  onStep,
  onKillSwitch,
}) => {
  const dayPnl = account?.day_pnl ?? 0;
  const unrPnl = account?.unrealized_pnl ?? 0;

  return (
    <header className="topbar">
      <div className="brand">
        <div className="brand-mark" aria-hidden="true">
          M
        </div>
        <h1>Meridian Terminal</h1>
        <span className="tag tag-sky">{status?.active_broker?.toUpperCase() ?? "PAPER"}</span>
      </div>

      <div className="topbar-metrics">
        <div className="metric-chip">
          <span className="metric-label">Equity</span>
          <span className="metric-value">{fmtCurrency(account?.equity)}</span>
        </div>
        <div className="metric-chip">
          <span className="metric-label">Cash</span>
          <span className="metric-value">{fmtCurrency(account?.cash)}</span>
        </div>
        <div className="metric-chip">
          <span className="metric-label">Day PnL</span>
          <span className={`metric-value ${dayPnl >= 0 ? "pos" : "neg"}`}>
            {dayPnl >= 0 ? "+" : ""}
            {fmtCurrency(dayPnl)}
          </span>
        </div>
        <div className="metric-chip">
          <span className="metric-label">Unrealized</span>
          <span className={`metric-value ${unrPnl >= 0 ? "pos" : "neg"}`}>
            {unrPnl >= 0 ? "+" : ""}
            {fmtCurrency(unrPnl)}
          </span>
        </div>
        <div className="metric-chip">
          <span className="metric-label">Drawdown</span>
          <span className={`metric-value ${(account?.drawdown_pct ?? 0) > 0.02 ? "warn" : ""}`}>
            {account ? `${(account.drawdown_pct * 100).toFixed(2)}%` : "0.00%"}
          </span>
        </div>
        <div className="metric-chip">
          <span className="metric-label">Tick</span>
          <span className="metric-value">#{status?.tick_count ?? 0}</span>
        </div>
      </div>

      <div className="topbar-actions">
        <div className="ws-status" title={wsConnected ? "WebSocket Live" : "WebSocket Reconnecting"}>
          <span className={`status-dot ${wsConnected ? "online" : "offline"}`} />
          <span>{wsConnected ? "LIVE" : "SYNC"}</span>
        </div>
        <button id="btn-engine-step" className="btn btn-sm" onClick={onStep} title="Advance market & risk by 1 tick">
          Step Tick
        </button>
        <button
          id="btn-engine-autonomous"
          className={`btn btn-sm ${status?.autonomous_enabled ? "btn-amber" : "btn-emerald"}`}
          onClick={onToggleAutonomous}
          disabled={Boolean(status?.kill_switch_active)}
        >
          {status?.autonomous_enabled ? "Pause Auto" : "Start Auto"}
        </button>
        <button
          id="btn-kill-switch"
          className={`btn btn-sm ${status?.kill_switch_active ? "btn-primary" : "btn-crimson"}`}
          onClick={onKillSwitch}
        >
          {status?.kill_switch_active ? "Reset Kill Switch" : "Kill Switch"}
        </button>
      </div>
    </header>
  );
};
