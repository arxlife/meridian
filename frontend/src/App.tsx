import React, { useCallback, useEffect, useState } from "react";
import { api, createMeridianSocket } from "./api/client";
import { AdaptersView } from "./components/AdaptersView";
import { AIView } from "./components/AIView";
import { AutonomyView } from "./components/AutonomyView";
import { DesksView } from "./components/DesksView";
import { NewsView } from "./components/NewsView";
import { OptionsView } from "./components/OptionsView";
import { SettingsView } from "./components/SettingsView";
import { NAV_ITEMS, Sidebar, type NavTab } from "./components/Sidebar";
import { SignalsView } from "./components/SignalsView";
import { BacktestView } from "./components/BacktestView";
import { StrategiesLabView } from "./components/StrategiesLabView";
import { TerminalView } from "./components/TerminalView";
import { TopBar } from "./components/TopBar";
import type {
  AccountSnapshot,
  BacktestProgressEvent,
  Bar,
  BrokerAdapterInfo,
  EngineStatus,
  EquityPoint,
  Fill,
  Order,
  Position,
  Quote,
  StrategySignal,
  Timeframe,
  WatchlistInfo,
} from "./types/meridian";

export const App: React.FC = () => {
  const [activeTab, setActiveTab] = useState<NavTab>("terminal");
  const [mobileNavOpen, setMobileNavOpen] = useState(false);
  const [wsConnected, setWsConnected] = useState(false);
  const [status, setStatus] = useState<EngineStatus | null>(null);
  const [account, setAccount] = useState<AccountSnapshot | null>(null);
  const [quotes, setQuotes] = useState<Quote[]>([]);
  const [selectedSymbol, setSelectedSymbol] = useState("SPY");
  const [timeframe, setTimeframe] = useState<Timeframe>("1h");
  const [watchlists, setWatchlists] = useState<WatchlistInfo[]>([]);
  const [bars, setBars] = useState<Bar[]>([]);
  const [btProgress, setBtProgress] = useState<BacktestProgressEvent | null>(null);
  const [positions, setPositions] = useState<Position[]>([]);
  const [orders, setOrders] = useState<Order[]>([]);
  const [fills, setFills] = useState<Fill[]>([]);
  const [equityCurve, setEquityCurve] = useState<EquityPoint[]>([]);
  const [adapters, setAdapters] = useState<BrokerAdapterInfo[]>([]);
  const [recentSignals, setRecentSignals] = useState<StrategySignal[]>([]);
  const [focusedTradeId, setFocusedTradeId] = useState<string | null>(null);
  const [notice, setNotice] = useState<{ text: string; isError: boolean } | null>(null);

  const activeTabLabel = NAV_ITEMS.find((i) => i.id === activeTab)?.shortLabel ?? "Terminal";

  const notify = useCallback((text: string, isError = false) => {
    setNotice({ text, isError });
  }, []);

  const handleSelectTab = useCallback((tab: NavTab) => {
    setActiveTab(tab);
    setMobileNavOpen(false);
  }, []);

  const handleOpenTradeTimeline = useCallback((tradeId: string) => {
    setFocusedTradeId(tradeId);
    setActiveTab("signals");
    setMobileNavOpen(false);
  }, []);

  useEffect(() => {
    if (!mobileNavOpen) return;
    const prevOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setMobileNavOpen(false);
    };
    window.addEventListener("keydown", onKey);
    return () => {
      document.body.style.overflow = prevOverflow;
      window.removeEventListener("keydown", onKey);
    };
  }, [mobileNavOpen]);

  const refreshState = useCallback(async () => {
    try {
      const [st, port, qs, adps] = await Promise.all([
        api.getStatus(),
        api.getPortfolio(),
        api.getQuotes(),
        api.getAdapters(),
      ]);
      setStatus(st);
      setAccount(port.account);
      setPositions(port.positions);
      setOrders(port.orders);
      setFills(port.fills);
      setEquityCurve(port.equity_curve);
      setQuotes(qs);
      setAdapters(adps);
    } catch (err) {
      notify(err instanceof Error ? err.message : "Failed to load terminal state", true);
    }
  }, [notify]);

  const refreshBars = useCallback(async (sym: string, tf: Timeframe = "1h") => {
    try {
      const data = await api.getBars(sym, 240, tf);
      setBars(data);
    } catch {
      // ignore missing symbol while switching
    }
  }, []);

  const refreshWatchlists = useCallback(async () => {
    try {
      const wls = await api.getWatchlists();
      setWatchlists(wls);
    } catch {
      // ignore initial boot race
    }
  }, []);

  useEffect(() => {
    void refreshState();
    void refreshWatchlists();
  }, [refreshState, refreshWatchlists]);

  useEffect(() => {
    void refreshBars(selectedSymbol, timeframe);
  }, [selectedSymbol, timeframe, status?.tick_count, refreshBars]);

  useEffect(() => {
    const disconnect = createMeridianSocket(
      (frame) => {
        setStatus(frame.status);
        setAccount(frame.account);
        setQuotes(frame.quotes);
        setPositions(frame.positions);
        setOrders(frame.orders);
        setFills(frame.fills);
        setEquityCurve(frame.equity_curve);
        if (Array.isArray(frame.recent_signals)) {
          setRecentSignals(frame.recent_signals);
        }
      },
      (connected) => setWsConnected(connected),
      (prog) => setBtProgress(prog)
    );
    return disconnect;
  }, []);

  const handleToggleAutonomous = async () => {
    try {
      const next = status?.autonomous_enabled ? await api.stopEngine() : await api.startEngine();
      setStatus(next);
      notify(next.autonomous_enabled ? "Autonomous trading enabled" : "Autonomous trading paused");
    } catch (err) {
      notify(err instanceof Error ? err.message : "Failed to toggle autonomous loop", true);
    }
  };

  const handleStep = async () => {
    try {
      const frame = await api.stepEngine();
      setStatus(frame.status);
      setAccount(frame.account);
      setQuotes(frame.quotes);
      setPositions(frame.positions);
      setOrders(frame.orders);
      setFills(frame.fills);
      setEquityCurve(frame.equity_curve);
      if (Array.isArray(frame.recent_signals)) {
        setRecentSignals(frame.recent_signals);
      }
    } catch (err) {
      notify(err instanceof Error ? err.message : "Step tick failed", true);
    }
  };

  const handleKillSwitch = async () => {
    try {
      const activating = !status?.kill_switch_active;
      const next = await api.setKillSwitch(activating, "Operator triggered emergency kill switch");
      setStatus(next);
      await refreshState();
      notify(
        next.kill_switch_active
          ? "KILL SWITCH ACTIVE — all new autonomous & manual entries halted"
          : "Kill switch reset — drawdown baseline rebased to current equity",
        next.kill_switch_active
      );
    } catch (err) {
      notify(err instanceof Error ? err.message : "Kill switch failed", true);
    }
  };

  return (
    <div className="app-shell">
      <TopBar
        status={status}
        account={account}
        adapters={adapters}
        wsConnected={wsConnected}
        activeTabLabel={activeTabLabel}
        mobileNavOpen={mobileNavOpen}
        onToggleMobileNav={() => setMobileNavOpen((v) => !v)}
        onToggleAutonomous={handleToggleAutonomous}
        onStep={handleStep}
        onKillSwitch={handleKillSwitch}
        onRefresh={refreshState}
        onNotify={notify}
      />

      <Sidebar
        activeTab={activeTab}
        onSelect={handleSelectTab}
        openPositionsCount={positions.length}
        enabledStrategiesCount={status?.enabled_strategies.length ?? 10}
        buildSha={status?.build_sha}
        isOpen={mobileNavOpen}
        onClose={() => setMobileNavOpen(false)}
      />

      <main className="main-workspace">
        {status?.kill_switch_active && (
          <div className="notice-banner error">
            <span>
              <strong>EMERGENCY KILL SWITCH ACTIVE:</strong> {status.kill_switch_reason || "Trading halted"}
            </span>
          </div>
        )}

        {notice && (
          <div className={`notice-banner ${notice.isError ? "error" : "success"}`}>
            <span>{notice.text}</span>
            <button className="btn btn-sm" onClick={() => setNotice(null)}>
              Dismiss
            </button>
          </div>
        )}

        {activeTab === "terminal" && (
          <TerminalView
            quotes={quotes}
            selectedSymbol={selectedSymbol}
            onSelectSymbol={setSelectedSymbol}
            bars={bars}
            timeframe={timeframe}
            onTimeframeChange={setTimeframe}
            watchlists={watchlists}
            onWatchlistsChange={refreshWatchlists}
            positions={positions}
            orders={orders}
            fills={fills}
            equityCurve={equityCurve}
            adapters={adapters}
            activeBroker={status?.active_broker ?? "paper"}
            barSecondsRemaining={status?.bar_seconds_remaining}
            onRefresh={refreshState}
            onNotify={notify}
            onOpenTradeTimeline={handleOpenTradeTimeline}
          />
        )}

        {activeTab === "desks" && (
          <DesksView
            onSelectSymbolInTerminal={(sym) => {
              setSelectedSymbol(sym);
              handleSelectTab("terminal");
            }}
            onOpenOptionsTab={() => handleSelectTab("options")}
            onNotify={notify}
          />
        )}
        {activeTab === "signals" && (
          <SignalsView
            recentSignals={recentSignals}
            focusedTradeId={focusedTradeId}
            onSelectSymbol={(sym) => {
              setSelectedSymbol(sym);
              handleSelectTab("terminal");
            }}
            onNotify={notify}
          />
        )}
        {activeTab === "autonomy" && (
          <AutonomyView
            onRefresh={refreshState}
            onNotify={notify}
            onOpenTradeTimeline={handleOpenTradeTimeline}
          />
        )}
        {activeTab === "strategies" && <StrategiesLabView quotes={quotes} onNotify={notify} />}
        {activeTab === "backtest" && <BacktestView quotes={quotes} btProgress={btProgress} onNotify={notify} />}

        {activeTab === "options" && (
          <OptionsView
            selectedSymbol={selectedSymbol}
            quotes={quotes}
            onRefresh={refreshState}
            onOpenTradeTimeline={handleOpenTradeTimeline}
            onNotify={notify}
          />
        )}

        {activeTab === "news" && <NewsView onNotify={notify} />}

        {activeTab === "adapters" && <AdaptersView onRefresh={refreshState} onNotify={notify} />}

        {activeTab === "ai" && <AIView selectedSymbol={selectedSymbol} quotes={quotes} onNotify={notify} />}

        {activeTab === "settings" && <SettingsView onRefresh={refreshState} onNotify={notify} />}
      </main>
    </div>
  );
};

export default App;
