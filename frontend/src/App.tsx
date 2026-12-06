import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  UNAUTHORIZED_EVENT,
  api,
  createMeridianSocket,
  getAuthStatus,
  loginAuth,
  logoutAuth,
} from "./api/client";
import { AdaptersView } from "./components/AdaptersView";
import { AIView } from "./components/AIView";
import { AutonomyView } from "./components/AutonomyView";
import { DesksView } from "./components/DesksView";
import { LoginOverlay } from "./components/LoginOverlay";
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
  AuthStatus,
  BacktestProgressEvent,
  Bar,
  BrokerAdapterInfo,
  EngineStatus,
  EquityPoint,
  Fill,
  Order,
  Position,
  Quote,
  SnapshotFrame,
  StrategySignal,
  Timeframe,
  WatchlistInfo,
} from "./types/meridian";
import { patchBarsWithQuote } from "./utils/barStream";

export const App: React.FC = () => {
  const [authStatus, setAuthStatus] = useState<AuthStatus | null>(null);
  const [authChecked, setAuthChecked] = useState(false);
  const [authError, setAuthError] = useState<string | null>(null);
  const [authLoading, setAuthLoading] = useState(false);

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

  const selectedSymbolRef = useRef(selectedSymbol);
  const timeframeRef = useRef(timeframe);
  const barsContextRef = useRef<{ symbol: string; timeframe: Timeframe } | null>(null);
  const barsReqIdRef = useRef(0);
  const wasAuthenticatedRef = useRef(false);

  useEffect(() => {
    selectedSymbolRef.current = selectedSymbol;
  }, [selectedSymbol]);

  useEffect(() => {
    timeframeRef.current = timeframe;
  }, [timeframe]);

  useEffect(() => {
    wasAuthenticatedRef.current = Boolean(authStatus?.authenticated);
  }, [authStatus?.authenticated]);

  const authLocked = Boolean(authStatus?.enabled && !authStatus?.authenticated);
  const canAccessTerminal = authChecked && !authLocked;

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
    let active = true;
    void (async () => {
      try {
        const st = await getAuthStatus();
        if (!active) return;
        setAuthStatus(st);
        setAuthError(null);
      } catch {
        if (!active) return;
        setAuthStatus({
          enabled: false,
          password_configured: false,
          token_configured: false,
          authenticated: true,
        });
      } finally {
        if (active) setAuthChecked(true);
      }
    })();
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    const onUnauthorized = (ev: Event) => {
      const detail = (ev as CustomEvent<{ path?: string; code?: number }>).detail;
      setWsConnected(false);
      if (wasAuthenticatedRef.current) {
        setAuthError(
          detail?.code === 4401
            ? "WebSocket session requires authentication. Unlock to resume live stream."
            : "Session expired or unauthorized. Please unlock the terminal."
        );
      }
      setAuthStatus((prev) => ({
        enabled: true,
        password_configured: prev?.password_configured ?? true,
        token_configured: prev?.token_configured ?? false,
        authenticated: false,
      }));
      setAuthChecked(true);
    };
    window.addEventListener(UNAUTHORIZED_EVENT, onUnauthorized);
    return () => window.removeEventListener(UNAUTHORIZED_EVENT, onUnauthorized);
  }, []);

  const handleLogin = useCallback(async (password: string) => {
    setAuthLoading(true);
    setAuthError(null);
    try {
      const loginRes = await loginAuth(password);
      try {
        const nextStatus = await getAuthStatus();
        setAuthStatus(nextStatus);
        if (!nextStatus.authenticated && nextStatus.enabled) {
          setAuthError("Session cookie was not accepted. Verify browser cookie settings.");
        }
      } catch {
        setAuthStatus((prev) => ({
          enabled: loginRes.enabled,
          password_configured: prev?.password_configured ?? true,
          token_configured: prev?.token_configured ?? false,
          authenticated: loginRes.authenticated,
        }));
      }
      setAuthChecked(true);
    } catch (err) {
      setAuthError(err instanceof Error ? err.message : "Authentication failed");
    } finally {
      setAuthLoading(false);
    }
  }, []);

  const handleLogout = useCallback(async () => {
    try {
      await logoutAuth();
    } catch {
      // ignore network errors on logout and lock local UI state
    } finally {
      setWsConnected(false);
      setAuthError(null);
      setMobileNavOpen(false);
      setAuthStatus((prev) => ({
        enabled: prev?.enabled ?? true,
        password_configured: prev?.password_configured ?? true,
        token_configured: prev?.token_configured ?? false,
        authenticated: false,
      }));
    }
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

  const applyQuotePatch = useCallback((incomingQuotes: Quote[] | undefined) => {
    if (!Array.isArray(incomingQuotes) || incomingQuotes.length === 0) return;
    const sym = selectedSymbolRef.current;
    const tf = timeframeRef.current;
    const ctx = barsContextRef.current;
    if (!ctx || ctx.symbol.toUpperCase() !== sym.toUpperCase() || ctx.timeframe !== tf) {
      return;
    }
    const matchingQuote = incomingQuotes.find((q) => q.symbol.toUpperCase() === sym.toUpperCase());
    if (!matchingQuote) return;
    setBars((prevBars) => patchBarsWithQuote(prevBars, matchingQuote, tf));
  }, []);

  const applySnapshotFrame = useCallback(
    (frame: SnapshotFrame) => {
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
      applyQuotePatch(frame.quotes);
    },
    [applyQuotePatch]
  );

  const refreshState = useCallback(async () => {
    if (!canAccessTerminal) return;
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
  }, [canAccessTerminal, notify]);

  const refreshBars = useCallback(async (sym: string, tf: Timeframe = "1h") => {
    const reqId = ++barsReqIdRef.current;
    try {
      const data = await api.getBars(sym, 240, tf);
      if (reqId !== barsReqIdRef.current) return;
      barsContextRef.current = { symbol: sym, timeframe: tf };
      setBars(data);
    } catch {
      // ignore missing symbol while switching
    }
  }, []);

  const refreshWatchlists = useCallback(async () => {
    if (!canAccessTerminal) return;
    try {
      const wls = await api.getWatchlists();
      setWatchlists(wls);
    } catch {
      // ignore initial boot race
    }
  }, [canAccessTerminal]);

  useEffect(() => {
    if (!canAccessTerminal) return;
    void refreshState();
    void refreshWatchlists();
  }, [canAccessTerminal, refreshState, refreshWatchlists]);

  useEffect(() => {
    if (!canAccessTerminal) {
      barsContextRef.current = null;
      return;
    }
    barsContextRef.current = null;
    void refreshBars(selectedSymbol, timeframe);
  }, [canAccessTerminal, selectedSymbol, timeframe, refreshBars]);

  useEffect(() => {
    if (!canAccessTerminal) {
      setWsConnected(false);
      return;
    }
    const disconnect = createMeridianSocket(
      applySnapshotFrame,
      (connected) => setWsConnected(connected),
      (prog) => setBtProgress(prog),
      () => {
        setWsConnected(false);
        setAuthError("WebSocket stream closed (4401): operator authentication required.");
        setAuthStatus((prev) => ({
          enabled: true,
          password_configured: prev?.password_configured ?? true,
          token_configured: prev?.token_configured ?? false,
          authenticated: false,
        }));
      },
      (incomingQuotes) => {
        setQuotes(incomingQuotes);
        applyQuotePatch(incomingQuotes);
      }
    );
    return disconnect;
  }, [canAccessTerminal, applySnapshotFrame, applyQuotePatch]);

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
      applySnapshotFrame(frame);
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

  if (!authChecked) {
    return (
      <div className="login-overlay" aria-busy="true" aria-label="Checking terminal authentication">
        <div className="login-card login-checking">
          <div className="brand">
            <div className="brand-mark" aria-hidden="true">
              M
            </div>
            <h1>Meridian</h1>
          </div>
          <p className="muted mono" style={{ margin: "10px 0 0", fontSize: 12 }}>
            Verifying operator session...
          </p>
        </div>
      </div>
    );
  }

  if (authLocked) {
    return (
      <LoginOverlay
        passwordConfigured={Boolean(authStatus?.password_configured ?? true)}
        tokenConfigured={Boolean(authStatus?.token_configured)}
        error={authError}
        loading={authLoading}
        onSubmit={handleLogin}
        onClearError={() => setAuthError(null)}
      />
    );
  }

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
        authEnabled={Boolean(authStatus?.enabled)}
        authenticated={Boolean(authStatus?.authenticated)}
        onLogout={handleLogout}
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
