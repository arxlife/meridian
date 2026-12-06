import React, { useState } from "react";
import { api } from "../api/client";
import type { AccountSnapshot, BrokerAdapterInfo, EngineStatus } from "../types/meridian";
import { formatCountdown } from "../utils/timeAxis";

interface TopBarProps {
  status: EngineStatus | null;
  account: AccountSnapshot | null;
  adapters: BrokerAdapterInfo[];
  wsConnected: boolean;
  activeTabLabel: string;
  mobileNavOpen: boolean;
  onToggleMobileNav: () => void;
  onToggleAutonomous: () => void;
  onStep: () => void;
  onKillSwitch: () => void;
  onRefresh: () => Promise<void>;
  onNotify: (msg: string, isError?: boolean) => void;
  authEnabled?: boolean;
  authenticated?: boolean;
  onLogout?: () => Promise<void> | void;
}

const fmtCurrency = (v: number | undefined) =>
  v === undefined
    ? "—"
    : v.toLocaleString("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 2 });

export const TopBar: React.FC<TopBarProps> = ({
  status,
  account,
  adapters,
  wsConnected,
  activeTabLabel,
  mobileNavOpen,
  onToggleMobileNav,
  onToggleAutonomous,
  onStep,
  onKillSwitch,
  onRefresh,
  onNotify,
  authEnabled,
  authenticated,
  onLogout,
}) => {
  const [showPaperMenu, setShowPaperMenu] = useState(false);
  const [mobileControlsOpen, setMobileControlsOpen] = useState(false);
  const [balMode, setBalMode] = useState<"set" | "deposit" | "withdraw">("set");
  const [balAmount, setBalAmount] = useState("1000");
  const [resetClearHistory, setResetClearHistory] = useState(true);
  const [busy, setBusy] = useState(false);

  const dayPnl = account?.day_pnl ?? 0;
  const unrPnl = account?.unrealized_pnl ?? 0;
  const activeMode = status?.trading_mode ?? (status?.active_broker === "paper" ? "paper" : "live");
  const activeBroker = status?.active_broker ?? "paper";
  const feedMode = status?.market_data_mode ?? "live";
  const liveCount = status?.live_quotes_count ?? 0;
  const universeSize = status?.universe_size ?? 0;
  const accountProfile = status?.account_profile ?? "small_1k";
  const portfolioHeatPct = status?.portfolio_heat_pct ?? 0;

  const handleApplyProfile = async (profile: string, capStr: string, label: string) => {
    setBusy(true);
    try {
      await api.applyAccountProfile({ profile, reset_balance: true, clear_history: resetClearHistory });
      setBalAmount(capStr);
      await onRefresh();
      setShowPaperMenu(false);
      onNotify(`Applied ${label} profile (dynamic stops + fractional equity sizing enabled)`);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to apply account profile", true);
    } finally {
      setBusy(false);
    }
  };

  const handleFeedModeSwitch = async (mode: "live" | "simulated") => {
    setBusy(true);
    try {
      await api.setMarketDataMode(mode);
      await onRefresh();
      onNotify(
        mode === "live"
          ? "Switched paper quotes to LIVE market feed (Yahoo / Kraken / Alpaca)"
          : "Switched paper quotes to offline SIMULATED feed"
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to switch market feed", true);
    } finally {
      setBusy(false);
    }
  };

  const handleSyncLive = async () => {
    setBusy(true);
    try {
      const res = await api.syncLiveMarketData();
      await onRefresh();
      onNotify(`Synced ${res.synced}/${res.total} real market quotes & 1h bars`);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Live market sync failed", true);
    } finally {
      setBusy(false);
    }
  };

  const handleModeSwitch = async (mode: "paper" | "live", broker?: string | null) => {
    setBusy(true);
    try {
      const snap = await api.switchMode({ mode, broker });
      await onRefresh();
      onNotify(
        `Switched overview to ${snap.status.trading_mode?.toUpperCase() ?? mode.toUpperCase()} · ${snap.status.active_broker.toUpperCase()}`
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to switch mode/broker", true);
    } finally {
      setBusy(false);
    }
  };

  const handleAdjustBalance = async (e: React.FormEvent) => {
    e.preventDefault();
    const num = Number(balAmount);
    if (Number.isNaN(num) || num < 0) return;
    setBusy(true);
    try {
      await api.paperAdjustBalance({ amount: num, mode: balMode });
      await onRefresh();
      setShowPaperMenu(false);
      onNotify(`Paper balance updated (${balMode} $${num.toLocaleString()})`);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Balance update failed", true);
    } finally {
      setBusy(false);
    }
  };

  const handleResetPaper = async () => {
    const cap = Number(balAmount);
    setBusy(true);
    try {
      await api.paperReset({
        initial_capital: !Number.isNaN(cap) && cap > 0 ? cap : undefined,
        clear_history: resetClearHistory,
      });
      await onRefresh();
      setShowPaperMenu(false);
      onNotify(
        `Paper account reset${!Number.isNaN(cap) && cap > 0 ? ` to $${cap.toLocaleString()}` : ""} (all-time learning journal preserved)`
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Paper reset failed", true);
    } finally {
      setBusy(false);
    }
  };

  return (
    <header className="topbar">
      <div className="topbar-row-primary">
        <div className="topbar-left">
          <button
            id="btn-mobile-nav"
            type="button"
            className="mobile-menu-btn"
            aria-label={mobileNavOpen ? "Close navigation menu" : "Open navigation menu"}
            aria-expanded={mobileNavOpen}
            aria-controls="workspace-sidebar"
            onClick={onToggleMobileNav}
          >
            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round">
              <line x1="3" y1="6" x2="21" y2="6" />
              <line x1="3" y1="12" x2="21" y2="12" />
              <line x1="3" y1="18" x2="21" y2="18" />
            </svg>
          </button>

          <div className="brand">
            <div className="brand-mark" aria-hidden="true">
              M
            </div>
            <h1>Meridian</h1>
          </div>

          <span className="mobile-active-view" title={`Current workspace: ${activeTabLabel}`}>
            {activeTabLabel}
          </span>
        </div>

        {/* Canonical Environment Controls (inline on desktop >1024px, collapsible tray on <=1024px) */}
        <div id="topbar-env-panel" className={`topbar-env-panel ${mobileControlsOpen ? "open" : ""}`}>
          <div className="mode-switcher" role="group" aria-label="Trading Mode Switch">
            <button
              type="button"
              className={`mode-btn ${activeMode === "paper" ? "active-paper" : ""}`}
              disabled={busy}
              onClick={() => handleModeSwitch("paper", "paper")}
            >
              PAPER
            </button>
            <button
              type="button"
              className={`mode-btn ${activeMode === "live" ? "active-live" : ""}`}
              disabled={busy}
              onClick={() => handleModeSwitch("live", activeBroker === "paper" ? null : activeBroker)}
            >
              LIVE
            </button>
          </div>

          <select
            aria-label="Active Broker Overview"
            className="topbar-select-broker"
            value={activeBroker}
            disabled={busy}
            onChange={(e) => {
              const target = e.target.value;
              void handleModeSwitch(target === "paper" ? "paper" : "live", target);
            }}
          >
            {adapters.length === 0 ? (
              <option value="paper">Meridian Paper</option>
            ) : (
              adapters.map((a) => (
                <option key={a.adapter_id} value={a.adapter_id}>
                  {a.adapter_id.toUpperCase()} {a.configured ? "" : "(Setup)"}
                </option>
              ))
            )}
          </select>

          <div className="mode-switcher" role="group" aria-label="Paper Market Feed Switch">
            <button
              id="btn-feed-live"
              type="button"
              className={`mode-btn ${feedMode === "live" ? "active-paper" : ""}`}
              disabled={busy}
              onClick={() => handleFeedModeSwitch("live")}
              title={`Real market quotes (${liveCount}/${universeSize} live)`}
            >
              FEED: LIVE ({liveCount})
            </button>
            <button
              id="btn-feed-sim"
              type="button"
              className={`mode-btn ${feedMode === "simulated" ? "active-live" : ""}`}
              disabled={busy}
              onClick={() => handleFeedModeSwitch("simulated")}
              title="Offline synthetic random walk simulation"
            >
              SIM
            </button>
          </div>

          <button
            id="btn-feed-sync"
            type="button"
            className="btn btn-sm"
            disabled={busy}
            onClick={handleSyncLive}
            title={status?.live_data_synced_at ? `Last live sync: ${status.live_data_synced_at}` : "Sync real quotes now"}
          >
            Sync
          </button>

          <select
            id="select-bar-timeframe"
            aria-label="Engine Bar Timeframe"
            className="topbar-select-tf"
            value={status?.bar_timeframe ?? "1h"}
            disabled={busy}
            onChange={async (e) => {
              setBusy(true);
              try {
                await api.updateEngineTiming({ bar_timeframe: e.target.value });
                await onRefresh();
                onNotify(`Candle interval set to ${e.target.value}`);
              } catch (err) {
                onNotify(err instanceof Error ? err.message : "Failed to update bar timeframe", true);
              } finally {
                setBusy(false);
              }
            }}
            title="Active forming candle timeframe (1m / 5m / 15m / 1h / 4h / 1d)"
          >
            {(["1m", "5m", "15m", "1h", "4h", "1d"] as const).map((tf) => (
              <option key={tf} value={tf}>
                {tf}
              </option>
            ))}
          </select>

          {feedMode === "simulated" && (
            <select
              id="select-sim-speed"
              aria-label="Sim Time Scale"
              className="topbar-select-speed"
              value={String(status?.sim_time_scale ?? 1)}
              disabled={busy}
              onChange={async (e) => {
                const sc = Number(e.target.value);
                setBusy(true);
                try {
                  await api.updateEngineTiming({ sim_time_scale: sc });
                  await onRefresh();
                  onNotify(`Sim speed set to ${sc === 1 ? "1x Real-Time" : `${sc}x`}`);
                } catch (err) {
                  onNotify(err instanceof Error ? err.message : "Failed to update sim speed", true);
                } finally {
                  setBusy(false);
                }
              }}
              title="Simulated clock multiplier (1x = real-time candles)"
            >
              <option value="1">1x RT</option>
              <option value="5">5x</option>
              <option value="15">15x</option>
              <option value="60">60x</option>
              <option value="300">300x</option>
            </select>
          )}
        </div>

        <div className="topbar-actions">
          <div className="ws-status" title={wsConnected ? "WebSocket Live" : "WebSocket Reconnecting"}>
            <span className={`status-dot ${wsConnected ? "online" : "offline"}`} />
            <span className="hide-xs">{wsConnected ? "LIVE" : "SYNC"}</span>
          </div>

          <button
            id="btn-mobile-controls"
            type="button"
            className={`btn btn-sm mobile-controls-toggle ${mobileControlsOpen ? "btn-primary" : ""}`}
            aria-expanded={mobileControlsOpen}
            aria-controls="topbar-env-panel"
            onClick={() => setMobileControlsOpen((v) => !v)}
          >
            {mobileControlsOpen ? "Env ▴" : "Env ▾"}
          </button>

          {activeBroker === "paper" && (
            <button
              id="btn-paper-balance"
              type="button"
              className={`btn btn-sm ${showPaperMenu ? "btn-primary" : ""}`}
              onClick={() => setShowPaperMenu((v) => !v)}
              title={`Active account profile: ${accountProfile}`}
            >
              <span className="hide-xs">
                {accountProfile === "small_1k"
                  ? "$1K · Balance"
                  : accountProfile === "growth_5k"
                    ? "$5K · Balance"
                    : accountProfile === "active_25k"
                      ? "$25K · Balance"
                      : "Balance / Reset"}
              </span>
              <span className="show-xs">
                {accountProfile === "small_1k"
                  ? "$1K"
                  : accountProfile === "growth_5k"
                    ? "$5K"
                    : accountProfile === "active_25k"
                      ? "$25K"
                      : "Bal"}
              </span>
            </button>
          )}

          <button id="btn-engine-step" className="btn btn-sm" onClick={onStep} title="Advance market & risk by 1 tick">
            Step <span className="hide-xs">Tick</span>
          </button>

          <button
            id="btn-engine-autonomous"
            className={`btn btn-sm ${status?.autonomous_enabled ? "btn-amber" : "btn-emerald"}`}
            onClick={onToggleAutonomous}
            disabled={Boolean(status?.kill_switch_active)}
          >
            <span className="hide-xs">{status?.autonomous_enabled ? "Pause Auto" : "Start Auto"}</span>
            <span className="show-xs">{status?.autonomous_enabled ? "Pause" : "Auto"}</span>
          </button>

          <button
            id="btn-kill-switch"
            className={`btn btn-sm ${status?.kill_switch_active ? "btn-primary" : "btn-crimson"}`}
            onClick={onKillSwitch}
          >
            <span className="hide-xs">{status?.kill_switch_active ? "Reset Kill Switch" : "Kill Switch"}</span>
            <span className="show-xs">{status?.kill_switch_active ? "Reset KS" : "Kill"}</span>
          </button>

          {authEnabled && authenticated && (
            <button
              id="btn-auth-logout"
              type="button"
              className="btn btn-sm btn-lock"
              disabled={busy}
              onClick={async () => {
                if (!onLogout) return;
                setBusy(true);
                try {
                  await onLogout();
                } finally {
                  setBusy(false);
                }
              }}
              title="Lock terminal & sign out"
              aria-label="Lock terminal and sign out"
            >
              <svg
                width="12"
                height="12"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="2"
                strokeLinecap="round"
                strokeLinejoin="round"
                aria-hidden="true"
              >
                <rect x="3" y="11" width="18" height="11" rx="2" ry="2" />
                <path d="M7 11V7a5 5 0 0 1 10 0v4" />
              </svg>
              <span className="hide-xs">Lock</span>
            </button>
          )}
        </div>
      </div>

      {/* Responsive Swipeable Telemetry Strip */}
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
        <div className="metric-chip" title="Open stop-loss portfolio heat (at-risk % before breakeven lock)">
          <span className="metric-label">Heat</span>
          <span className={`metric-value ${portfolioHeatPct > 4.0 ? "warn" : ""}`}>
            {portfolioHeatPct.toFixed(1)}%
          </span>
        </div>
        <div className="metric-chip" title="Countdown until current candle closes">
          <span className="metric-label">Next Bar</span>
          <span className="metric-value mono">{formatCountdown(status?.bar_seconds_remaining)}</span>
        </div>
        <div className="metric-chip" title="Configured alert channels & tick counter">
          <span className="metric-label">Tick</span>
          <span className="metric-value">
            #{status?.tick_count ?? 0}
            {(status?.notification_channels_count ?? 0) > 0 ? ` · ${status?.notification_channels_count}ch` : ""}
          </span>
        </div>
      </div>

      {/* Paper Balance & Account Reset Popover / Mobile Bottom Sheet */}
      {showPaperMenu && activeBroker === "paper" && (
        <>
          <div className="sheet-backdrop" onClick={() => setShowPaperMenu(false)} aria-hidden="true" />
          <div className="balance-popover" role="dialog" aria-label="Paper Account Controls">
            <div className="row" style={{ justifyContent: "space-between" }}>
              <strong className="panel-title">Paper Account Controls</strong>
              <button type="button" className="btn btn-sm" onClick={() => setShowPaperMenu(false)} aria-label="Close">
                ×
              </button>
            </div>

            <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
              <span className="muted" style={{ fontSize: 10.5 }}>
                Account Tier Presets (auto-tunes risk, fractional shares &amp; dynamic stops):
              </span>
              <div className="row" style={{ gap: 4, flexWrap: "wrap" }}>
                {[
                  { id: "small_1k", cap: "1000", label: "$1K Small" },
                  { id: "growth_5k", cap: "5000", label: "$5K Growth" },
                  { id: "active_25k", cap: "25000", label: "$25K Active" },
                  { id: "pro_100k", cap: "100000", label: "$100K Pro" },
                ].map((tier) => (
                  <button
                    key={tier.id}
                    id={`btn-profile-${tier.id}`}
                    type="button"
                    disabled={busy}
                    className={`btn btn-sm ${accountProfile === tier.id ? "btn-primary" : ""}`}
                    onClick={() => handleApplyProfile(tier.id, tier.cap, tier.label)}
                  >
                    {tier.label}
                  </button>
                ))}
              </div>
            </div>

            <form onSubmit={handleAdjustBalance} style={{ display: "flex", flexDirection: "column", gap: 8 }}>
              <div className="field-row" style={{ marginBottom: 0 }}>
                <div className="field-group">
                  <label>Action</label>
                  <select value={balMode} onChange={(e) => setBalMode(e.target.value as "set" | "deposit" | "withdraw")}>
                    <option value="set">Set Cash Balance</option>
                    <option value="deposit">Deposit Cash (+)</option>
                    <option value="withdraw">Withdraw Cash (-)</option>
                  </select>
                </div>
                <div className="field-group">
                  <label>Amount ($)</label>
                  <input
                    type="number"
                    step="any"
                    min={0}
                    value={balAmount}
                    onChange={(e) => setBalAmount(e.target.value)}
                    required
                  />
                </div>
              </div>
              <button type="submit" className="btn btn-sm btn-emerald" disabled={busy}>
                Apply Cash Adjustment
              </button>
            </form>

            <div style={{ borderTop: "1px solid var(--border-subtle)", paddingTop: 8, display: "flex", flexDirection: "column", gap: 6 }}>
              <label className="row" style={{ gap: 6, textTransform: "none", fontSize: 11.5 }}>
                <input
                  type="checkbox"
                  checked={resetClearHistory}
                  onChange={(e) => setResetClearHistory(e.target.checked)}
                />
                Clear open positions &amp; paper order/fill blotter
              </label>
              <button type="button" className="btn btn-sm btn-crimson" disabled={busy} onClick={handleResetPaper}>
                Reset Paper Account ({balAmount ? `$${Number(balAmount).toLocaleString()}` : "Default"})
              </button>
              <span className="muted" style={{ fontSize: 10.5 }}>
                Preserves all-time Trade Journal &amp; Session Reviews for self-learning.
              </span>
            </div>
          </div>
        </>
      )}
    </header>
  );
};
