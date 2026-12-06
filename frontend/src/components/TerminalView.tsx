import React, { useState } from "react";
import { api } from "../api/client";
import type {
  AssetClass,
  Bar,
  BrokerAdapterInfo,
  EquityPoint,
  Fill,
  InstrumentLookupItem,
  Order,
  OrderSide,
  OrderType,
  Position,
  Quote,
  Timeframe,
  WatchlistInfo,
} from "../types/meridian";
import { PriceChart } from "./PriceChart";

interface TerminalViewProps {
  quotes: Quote[];
  selectedSymbol: string;
  onSelectSymbol: (sym: string) => void;
  bars: Bar[];
  timeframe: Timeframe;
  onTimeframeChange: (tf: Timeframe) => void;
  watchlists: WatchlistInfo[];
  onWatchlistsChange: () => Promise<void>;
  positions: Position[];
  orders: Order[];
  fills: Fill[];
  equityCurve: EquityPoint[];
  adapters: BrokerAdapterInfo[];
  activeBroker: string;
  barSecondsRemaining?: number;
  onRefresh: () => Promise<void>;
  onNotify: (msg: string, isError?: boolean) => void;
  onOpenTradeTimeline?: (tradeId: string) => void;
}

export const TerminalView: React.FC<TerminalViewProps> = ({
  quotes,
  selectedSymbol,
  onSelectSymbol,
  bars,
  timeframe,
  onTimeframeChange,
  watchlists,
  onWatchlistsChange,
  positions,
  orders,
  fills,
  equityCurve,
  adapters,
  activeBroker,
  barSecondsRemaining,
  onRefresh,
  onNotify,
  onOpenTradeTimeline,
}) => {
  const [assetFilter, setAssetFilter] = useState<"all" | AssetClass>("all");
  const [wlCategory, setWlCategory] = useState<"all" | "paper" | "live" | "custom">("all");
  const [selectedWlId, setSelectedWlId] = useState<string>("");

  const [showNewWl, setShowNewWl] = useState(false);
  const [newWlName, setNewWlName] = useState("");
  const [newWlCat, setNewWlCat] = useState<"custom" | "paper" | "live">("custom");

  const [showLookup, setShowLookup] = useState(false);
  const [lookupQuery, setLookupQuery] = useState("");
  const [lookupBroker, setLookupBroker] = useState("auto");
  const [lookupFetchReal, setLookupFetchReal] = useState(true);
  const [lookupResults, setLookupResults] = useState<InstrumentLookupItem[]>([]);
  const [searchingLookup, setSearchingLookup] = useState(false);

  const [side, setSide] = useState<OrderSide>("buy");
  const [orderType, setOrderType] = useState<OrderType>("market");
  const [qty, setQty] = useState<string>("");
  const [limitPrice, setLimitPrice] = useState<string>("");
  const [stopPrice, setStopPrice] = useState<string>("");
  const [stopLoss, setStopLoss] = useState<string>("");
  const [takeProfit, setTakeProfit] = useState<string>("");
  const [broker, setBroker] = useState<string>(activeBroker);
  const [blotterTab, setBlotterTab] = useState<"positions" | "orders" | "fills">("positions");
  const [mobilePane, setMobilePane] = useState<"chart" | "trade" | "watchlist" | "positions" | "all">("chart");
  const [submitting, setSubmitting] = useState(false);

  const catWatchlists = watchlists.filter((w) => wlCategory === "all" || w.category === wlCategory);
  const activeWatchlist =
    catWatchlists.find((w) => w.watchlist_id === selectedWlId) ?? (wlCategory === "all" ? undefined : catWatchlists[0]);

  const filteredQuotes = quotes.filter((q) => {
    if (wlCategory !== "all" && activeWatchlist) {
      if (!activeWatchlist.symbols.includes(q.symbol)) return false;
    }
    return assetFilter === "all" || q.asset_class === assetFilter;
  });

  const currentQuote = quotes.find((q) => q.symbol === selectedSymbol);
  const openPos = positions.find((p) => p.symbol === selectedSymbol);
  const latestEq = equityCurve.length > 0 ? equityCurve[equityCurve.length - 1] : null;

  const handleSearchLookup = async (e?: React.FormEvent) => {
    if (e) e.preventDefault();
    setSearchingLookup(true);
    try {
      const items = await api.lookupInstruments(lookupQuery.trim(), lookupBroker);
      setLookupResults(items);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Lookup failed", true);
    } finally {
      setSearchingLookup(false);
    }
  };

  const handleAddInstrument = async (item: Partial<InstrumentLookupItem> & { symbol: string }) => {
    const targetWlId = activeWatchlist?.watchlist_id ?? watchlists[0]?.watchlist_id ?? null;
    try {
      await api.addInstrument({
        symbol: item.symbol.toUpperCase(),
        name: item.name,
        asset_class: item.asset_class || "equity",
        exchange: item.exchange || "CUSTOM",
        contract_multiplier: item.contract_multiplier ?? 1.0,
        spread_bps: item.spread_bps ?? 2.5,
        base_price: item.base_price ?? 100.0,
        annual_vol: item.annual_vol ?? 0.3,
        pair_benchmark: item.pair_benchmark ?? null,
        watchlist_id: targetWlId,
        fetch_real: lookupFetchReal,
      });
      await Promise.all([onRefresh(), onWatchlistsChange()]);
      onSelectSymbol(item.symbol.toUpperCase());
      onNotify(`Added ${item.symbol.toUpperCase()}${targetWlId ? ` to ${targetWlId}` : ""}`);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Add symbol failed", true);
    }
  };

  const handleRemoveSymbol = async (sym: string, e: React.MouseEvent) => {
    e.stopPropagation();
    try {
      if (wlCategory !== "all" && activeWatchlist) {
        await api.removeWatchlistSymbol(activeWatchlist.watchlist_id, sym);
        await onWatchlistsChange();
        onNotify(`Removed ${sym} from ${activeWatchlist.name}`);
      } else {
        await api.deleteInstrument(sym);
        await Promise.all([onRefresh(), onWatchlistsChange()]);
        onNotify(`Removed instrument ${sym}`);
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Remove failed", true);
    }
  };

  const handleCreateWatchlist = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!newWlName.trim()) return;
    try {
      const created = await api.createWatchlist({
        name: newWlName.trim(),
        category: newWlCat,
        description: `Created in ${newWlCat} mode`,
        symbols: selectedSymbol ? [selectedSymbol] : [],
      });
      setNewWlName("");
      setShowNewWl(false);
      setWlCategory(created.category);
      setSelectedWlId(created.watchlist_id);
      await onWatchlistsChange();
      onNotify(`Watchlist "${created.name}" (${created.category}) created`);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Create watchlist failed", true);
    }
  };

  const handleDeleteWatchlist = async () => {
    if (!activeWatchlist) return;
    try {
      await api.deleteWatchlist(activeWatchlist.watchlist_id);
      setSelectedWlId("");
      await onWatchlistsChange();
      onNotify(`Deleted watchlist "${activeWatchlist.name}"`);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Delete watchlist failed", true);
    }
  };

  const handleSizePreview = async () => {
    try {
      const res = await api.previewRiskSize(selectedSymbol, side);
      setQty(String(res.final_qty));
      setStopLoss(String(res.stop_loss));
      setTakeProfit(String(res.take_profit));
      onNotify(
        `ATR/Kelly sized ${res.final_qty} ${selectedSymbol} (Risk $${res.risk_dollars}, Kelly ${(res.kelly_fraction_used * 100).toFixed(1)}%)`
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Sizing failed", true);
    }
  };

  const handlePlaceOrder = async (e: React.FormEvent) => {
    e.preventDefault();
    setSubmitting(true);
    try {
      const parsedQty = Number(qty);
      const ord = await api.placeOrder({
        symbol: selectedSymbol,
        side,
        qty: parsedQty > 0 ? parsedQty : undefined,
        order_type: orderType,
        limit_price: limitPrice ? Number(limitPrice) : undefined,
        stop_price: stopPrice ? Number(stopPrice) : undefined,
        stop_loss: stopLoss ? Number(stopLoss) : undefined,
        take_profit: takeProfit ? Number(takeProfit) : undefined,
        broker: broker || activeBroker,
        auto_size: !parsedQty || parsedQty <= 0,
      });
      onNotify(`Order ${ord.order_id} (${ord.status}): ${ord.side.toUpperCase()} ${ord.qty} ${ord.symbol}`);
      await onRefresh();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Order failed", true);
    } finally {
      setSubmitting(false);
    }
  };

  const handleClosePosition = async (sym: string) => {
    try {
      await api.closePosition(sym);
      onNotify(`Closed ${sym} position`);
      await onRefresh();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Close failed", true);
    }
  };

  const handleCancelOrder = async (orderId: string) => {
    try {
      await api.cancelOrder(orderId);
      onNotify(`Canceled order ${orderId}`);
      await onRefresh();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Cancel failed", true);
    }
  };

  return (
    <div>
      {/* Mobile Terminal Pane Switcher (hidden on >768px desktop/tablet) */}
      <div className="mobile-terminal-bar" role="region" aria-label="Mobile Terminal Pane Switcher">
        <div className="mobile-terminal-symbol-row">
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => setMobilePane("watchlist")}
            title="Switch symbol from watchlist"
          >
            <strong className="mono">{selectedSymbol}</strong>
            {currentQuote && (
              <span className={`mono ${currentQuote.change_pct >= 0 ? "pos" : "neg"}`}>
                {currentQuote.last >= 1000 ? currentQuote.last.toFixed(1) : currentQuote.last.toFixed(2)} (
                {currentQuote.change_pct >= 0 ? "+" : ""}
                {currentQuote.change_pct.toFixed(2)}%)
              </span>
            )}
          </button>
          <span className="mono muted" style={{ fontSize: 10.5 }}>
            {openPos
              ? `${openPos.side.toUpperCase()} ${Number(openPos.qty.toFixed(3))} (${openPos.unrealized_pnl >= 0 ? "+" : ""}$${openPos.unrealized_pnl.toFixed(2)})`
              : "FLAT"}
          </span>
        </div>
        <div className="mobile-terminal-tabs">
          {(
            [
              { id: "chart", label: "Chart" },
              { id: "trade", label: "Trade" },
              { id: "watchlist", label: `Watch (${filteredQuotes.length})` },
              { id: "positions", label: `Blotter (${positions.length})` },
              { id: "all", label: "All" },
            ] as const
          ).map((pane) => (
            <button
              key={pane.id}
              id={`mobile-pane-${pane.id}`}
              type="button"
              className={`mobile-terminal-tab ${mobilePane === pane.id ? "active" : ""}`}
              onClick={() => setMobilePane(pane.id)}
            >
              {pane.label}
            </button>
          ))}
        </div>
      </div>

      <div className="terminal-grid">
        {/* Watchlists & Broker Lookup */}
        <section className={`panel term-pane-watchlist ${mobilePane !== "watchlist" && mobilePane !== "all" ? "mobile-pane-hidden" : ""}`}>
          <div className="panel-header">
            <h2 className="panel-title">Watchlists</h2>
            <div className="row" style={{ gap: 4 }}>
              <button
                type="button"
                className={`btn btn-sm ${showLookup ? "btn-primary" : ""}`}
                onClick={() => {
                  const next = !showLookup;
                  setShowLookup(next);
                  if (next && lookupResults.length === 0) void handleSearchLookup();
                }}
              >
                + Symbol
              </button>
              <button
                type="button"
                className={`btn btn-sm ${showNewWl ? "btn-primary" : ""}`}
                onClick={() => setShowNewWl((v) => !v)}
              >
                + List
              </button>
            </div>
          </div>

          <div className="watchlist-toolbar">
            <div className="pill-tabs pill-tabs-scroll">
              {(["all", "paper", "live", "custom"] as const).map((cat) => (
                <button
                  key={cat}
                  type="button"
                  className={`pill-tab ${wlCategory === cat ? "active" : ""}`}
                  onClick={() => {
                    setWlCategory(cat);
                    setSelectedWlId("");
                  }}
                >
                  {cat.toUpperCase()}
                </button>
              ))}
            </div>

            {wlCategory !== "all" && (
              <div className="row" style={{ gap: 6 }}>
                <select
                  value={activeWatchlist?.watchlist_id ?? ""}
                  onChange={(e) => setSelectedWlId(e.target.value)}
                  style={{ flex: 1, fontSize: 11.5 }}
                >
                  {catWatchlists.length === 0 && <option value="">No lists in category</option>}
                  {catWatchlists.map((wl) => (
                    <option key={wl.watchlist_id} value={wl.watchlist_id}>
                      {wl.name} ({wl.symbols.length})
                    </option>
                  ))}
                </select>
                {activeWatchlist && (
                  <button
                    type="button"
                    className="btn btn-sm btn-crimson"
                    onClick={handleDeleteWatchlist}
                    title="Delete watchlist"
                  >
                    Del
                  </button>
                )}
              </div>
            )}

            <div className="pill-tabs pill-tabs-scroll">
              {(["all", "equity", "crypto", "futures", "forex"] as const).map((cls) => (
                <button
                  key={cls}
                  id={`watchlist-filter-${cls}`}
                  className={`pill-tab ${assetFilter === cls ? "active" : ""}`}
                  onClick={() => setAssetFilter(cls)}
                >
                  {cls.toUpperCase()}
                </button>
              ))}
            </div>
          </div>

          {/* New Categorized Watchlist Drawer */}
          {showNewWl && (
            <form className="lookup-box" onSubmit={handleCreateWatchlist}>
              <input
                type="text"
                placeholder="New watchlist name..."
                value={newWlName}
                onChange={(e) => setNewWlName(e.target.value)}
                required
              />
              <div className="row" style={{ gap: 6 }}>
                <select value={newWlCat} onChange={(e) => setNewWlCat(e.target.value as "custom" | "paper" | "live")}>
                  <option value="custom">Custom Watchlist</option>
                  <option value="paper">Paper Trading</option>
                  <option value="live">Live Trading</option>
                </select>
                <button type="submit" className="btn btn-sm btn-emerald">
                  Create
                </button>
              </div>
            </form>
          )}

          {/* Dynamic Broker Lookup Drawer */}
          {showLookup && (
            <div className="lookup-box">
              <form onSubmit={handleSearchLookup} className="row" style={{ gap: 4 }}>
                <input
                  type="text"
                  placeholder="Lookup ticker or crypto (e.g. TSLA, AVAX)..."
                  value={lookupQuery}
                  onChange={(e) => setLookupQuery(e.target.value)}
                  style={{ flex: 1 }}
                />
                <button type="submit" className="btn btn-sm btn-primary" disabled={searchingLookup}>
                  {searchingLookup ? "..." : "Find"}
                </button>
              </form>
              <div className="filter-controls" style={{ justifyContent: "space-between", fontSize: 11 }}>
                <select value={lookupBroker} onChange={(e) => setLookupBroker(e.target.value)} className="filter-select-sm">
                  <option value="auto">All Brokers</option>
                  <option value="kraken">Kraken</option>
                  <option value="alpaca">Alpaca</option>
                  <option value="ibkr">IBKR</option>
                </select>
                <label className="row" style={{ gap: 4, margin: 0, textTransform: "none" }}>
                  <input
                    type="checkbox"
                    checked={lookupFetchReal}
                    onChange={(e) => setLookupFetchReal(e.target.checked)}
                  />
                  Fetch real bars
                </label>
                {lookupQuery.trim() && (
                  <button
                    type="button"
                    className="btn btn-sm btn-emerald"
                    onClick={() => handleAddInstrument({ symbol: lookupQuery.trim().toUpperCase() })}
                  >
                    + Raw
                  </button>
                )}
              </div>
              <div className="lookup-results">
                {lookupResults.slice(0, 20).map((item) => (
                  <div
                    key={`${item.symbol}-${item.source}`}
                    style={{
                      display: "flex",
                      justifyContent: "space-between",
                      alignItems: "center",
                      padding: "5px 8px",
                      borderBottom: "1px solid var(--border-subtle)",
                    }}
                  >
                    <div>
                      <strong className="mono">{item.symbol}</strong>{" "}
                      <span className="muted" style={{ fontSize: 10.5 }}>
                        {item.exchange} · {item.asset_class}
                      </span>
                      <div className="muted" style={{ fontSize: 10 }}>
                        {item.name} ({item.source})
                      </div>
                    </div>
                    <button
                      type="button"
                      className="btn btn-sm btn-emerald"
                      onClick={() => handleAddInstrument(item)}
                    >
                      Add
                    </button>
                  </div>
                ))}
              </div>
            </div>
          )}

          <div className="table-wrap scroll-list">
            <table>
              <thead>
                <tr>
                  <th>Symbol</th>
                  <th>Last</th>
                  <th>Chg%</th>
                  <th>ATR</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {filteredQuotes.map((q) => (
                  <tr
                    key={q.symbol}
                    className={`clickable-row ${q.symbol === selectedSymbol ? "selected-row" : ""}`}
                    onClick={() => {
                      onSelectSymbol(q.symbol);
                      if (mobilePane === "watchlist") setMobilePane("chart");
                    }}
                  >
                    <td>
                      <strong className="mono">{q.symbol}</strong>
                      <div style={{ fontSize: 10, color: "var(--text-muted)", display: "flex", gap: 4, alignItems: "center" }}>
                        <span>{q.asset_class}</span>
                        <span
                          className="mono"
                          style={{
                            fontSize: 9,
                            padding: "0 4px",
                            borderRadius: 3,
                            border: "1px solid var(--border-subtle)",
                            color: q.is_live ? "var(--accent-emerald)" : "var(--text-muted)",
                          }}
                        >
                          {(q.data_source || "sim").toUpperCase()}
                        </span>
                      </div>
                    </td>
                    <td className="mono">{q.last >= 1000 ? q.last.toFixed(1) : q.last.toFixed(2)}</td>
                    <td className={`mono ${q.change_pct >= 0 ? "pos" : "neg"}`}>
                      {q.change_pct >= 0 ? "+" : ""}
                      {q.change_pct.toFixed(2)}%
                    </td>
                    <td className="mono muted">{q.atr.toFixed(2)}</td>
                    <td>
                      <button
                        type="button"
                        className="btn btn-sm"
                        style={{ padding: "1px 5px", fontSize: 10 }}
                        onClick={(e) => handleRemoveSymbol(q.symbol, e)}
                        title={activeWatchlist ? `Remove ${q.symbol} from ${activeWatchlist.name}` : `Delete ${q.symbol}`}
                      >
                        ×
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>

        {/* Pro Interactive Chart Panel */}
        <section className={`panel term-pane-chart ${mobilePane !== "chart" && mobilePane !== "all" ? "mobile-pane-hidden" : ""}`} style={{ overflow: "hidden" }}>
          <PriceChart
            symbol={selectedSymbol}
            bars={bars}
            timeframe={timeframe}
            onTimeframeChange={onTimeframeChange}
            openPosition={openPos}
            barSecondsRemaining={barSecondsRemaining}
            openOrders={orders.filter(
              (o) => o.symbol === selectedSymbol && (o.status === "new" || o.status === "partially_filled")
            )}
          />
          <div
            style={{
              display: "flex",
              justifyContent: "space-between",
              flexWrap: "wrap",
              gap: 6,
              padding: "6px 10px",
              borderTop: "1px solid var(--border-subtle)",
              background: "var(--bg-inset)",
              fontSize: 11,
            }}
            className="mono"
          >
            <span>
              {openPos ? (
                <>
                  Open {openPos.side.toUpperCase()} {Number(openPos.qty.toFixed(4))} @ {openPos.avg_entry_price.toFixed(2)} ·{" "}
                  <span className={openPos.unrealized_pnl >= 0 ? "pos" : "neg"}>
                    uPnL {openPos.unrealized_pnl >= 0 ? "+" : ""}${openPos.unrealized_pnl.toFixed(2)}
                  </span>
                </>
              ) : (
                <span className="muted">Flat on {selectedSymbol}</span>
              )}
            </span>
            {latestEq && (
              <span className="muted">
                Equity ${latestEq.equity.toLocaleString()} · DD {latestEq.drawdown_pct.toFixed(2)}%
              </span>
            )}
          </div>
          <div className="mobile-quick-trade-bar">
            <button
              type="button"
              className="btn btn-emerald"
              onClick={() => {
                setSide("buy");
                setMobilePane("trade");
              }}
            >
              Buy / Long {selectedSymbol}
            </button>
            <button
              type="button"
              className="btn btn-crimson"
              onClick={() => {
                setSide("sell");
                setMobilePane("trade");
              }}
            >
              Sell / Short {selectedSymbol}
            </button>
          </div>
        </section>

        {/* Order Ticket */}
        <section className={`panel term-pane-order ${mobilePane !== "trade" && mobilePane !== "all" ? "mobile-pane-hidden" : ""}`}>
          <div className="panel-header">
            <h2 className="panel-title">Order Ticket · {selectedSymbol}</h2>
            <button id="btn-auto-size" type="button" className="btn btn-sm btn-primary" onClick={handleSizePreview}>
              ATR/Kelly Size
            </button>
          </div>
          <form className="panel-body" onSubmit={handlePlaceOrder}>
            {currentQuote && (
              <div style={{ display: "flex", justifyContent: "space-between", flexWrap: "wrap", gap: 4, marginBottom: 10, fontSize: 11.5 }} className="mono">
                <span className="muted">Bid: {currentQuote.bid}</span>
                <span>
                  Last: {currentQuote.last}{" "}
                  <span className={currentQuote.is_live ? "pos" : "muted"} style={{ fontSize: 9.5 }}>
                    [{currentQuote.data_source?.toUpperCase() ?? "SIM"}]
                  </span>
                </span>
                <span className="muted">Ask: {currentQuote.ask}</span>
              </div>
            )}

            <div className="field-row field-row-keep-2" style={{ marginBottom: 10 }}>
              <button
                type="button"
                id="order-side-buy"
                className={`btn ${side === "buy" ? "btn-emerald" : ""}`}
                onClick={() => setSide("buy")}
              >
                BUY / LONG
              </button>
              <button
                type="button"
                id="order-side-sell"
                className={`btn ${side === "sell" ? "btn-crimson" : ""}`}
                onClick={() => setSide("sell")}
              >
                SELL / SHORT
              </button>
            </div>

            <div className="field-row">
              <div className="field-group">
                <label htmlFor="order-type-select">Order Type</label>
                <select id="order-type-select" value={orderType} onChange={(e) => setOrderType(e.target.value as OrderType)}>
                  <option value="market">Market</option>
                  <option value="limit">Limit</option>
                  <option value="stop">Stop</option>
                  <option value="stop_limit">Stop-Limit</option>
                </select>
              </div>
              <div className="field-group">
                <label htmlFor="order-qty-input">Quantity</label>
                <input
                  id="order-qty-input"
                  type="number"
                  step="any"
                  min="0"
                  placeholder="Auto"
                  value={qty}
                  onChange={(e) => setQty(e.target.value)}
                />
              </div>
            </div>

            {(orderType === "limit" || orderType === "stop_limit") && (
              <div className="field-group">
                <label htmlFor="order-limit-input">Limit Price</label>
                <input
                  id="order-limit-input"
                  type="number"
                  step="any"
                  value={limitPrice}
                  onChange={(e) => setLimitPrice(e.target.value)}
                  placeholder={String(currentQuote?.last ?? "")}
                />
              </div>
            )}

            {(orderType === "stop" || orderType === "stop_limit") && (
              <div className="field-group">
                <label htmlFor="order-stop-input">Stop Trigger Price</label>
                <input
                  id="order-stop-input"
                  type="number"
                  step="any"
                  value={stopPrice}
                  onChange={(e) => setStopPrice(e.target.value)}
                  placeholder={String(currentQuote?.last ?? "")}
                />
              </div>
            )}

            <div className="field-row">
              <div className="field-group">
                <label htmlFor="order-sl-input">Stop Loss</label>
                <input
                  id="order-sl-input"
                  type="number"
                  step="any"
                  value={stopLoss}
                  onChange={(e) => setStopLoss(e.target.value)}
                  placeholder="Dynamic ATR"
                />
              </div>
              <div className="field-group">
                <label htmlFor="order-tp-input">Take Profit</label>
                <input
                  id="order-tp-input"
                  type="number"
                  step="any"
                  value={takeProfit}
                  onChange={(e) => setTakeProfit(e.target.value)}
                  placeholder="Dynamic ATR"
                />
              </div>
            </div>

            <div className="field-group">
              <label htmlFor="order-broker-select">Execution Broker</label>
              <select id="order-broker-select" value={broker} onChange={(e) => setBroker(e.target.value)}>
                {adapters.map((a) => (
                  <option key={a.adapter_id} value={a.adapter_id}>
                    {a.display_name} {a.configured ? "" : "(Unconfigured)"}
                  </option>
                ))}
              </select>
            </div>

            <button
              id="btn-submit-order"
              type="submit"
              disabled={submitting}
              className={`btn ${side === "buy" ? "btn-emerald" : "btn-crimson"}`}
              style={{ width: "100%", marginTop: 4 }}
            >
              {submitting ? "Submitting..." : `Submit ${side.toUpperCase()} ${selectedSymbol}`}
            </button>
          </form>
        </section>
      </div>

      {/* Positions / Orders / Fills Blotter */}
      <section className={`panel term-pane-blotter ${mobilePane !== "positions" && mobilePane !== "all" ? "mobile-pane-hidden" : ""}`}>
        <div className="panel-header">
          <div className="pill-tabs pill-tabs-scroll">
            <button
              id="blotter-tab-positions"
              className={`pill-tab ${blotterTab === "positions" ? "active" : ""}`}
              onClick={() => setBlotterTab("positions")}
            >
              Open Positions ({positions.length})
            </button>
            <button
              id="blotter-tab-orders"
              className={`pill-tab ${blotterTab === "orders" ? "active" : ""}`}
              onClick={() => setBlotterTab("orders")}
            >
              Orders ({orders.length})
            </button>
            <button
              id="blotter-tab-fills"
              className={`pill-tab ${blotterTab === "fills" ? "active" : ""}`}
              onClick={() => setBlotterTab("fills")}
            >
              Fills ({fills.length})
            </button>
          </div>
          <span className="muted mono hide-mobile" style={{ fontSize: 11 }}>
            Click row to inspect dynamic stops on chart · 60% TP1 scale-out + volatility-adaptive Chandelier SL
          </span>
        </div>

        <div className="table-wrap">
          {blotterTab === "positions" && (
            <table>
              <thead>
                <tr>
                  <th>Symbol</th>
                  <th>Side</th>
                  <th>Qty</th>
                  <th>Entry</th>
                  <th>Mark</th>
                  <th>Dynamic SL</th>
                  <th>TP1 / TP2</th>
                  <th>Unrealized PnL</th>
                  <th>Action</th>
                </tr>
              </thead>
              <tbody>
                {positions.length === 0 ? (
                  <tr>
                    <td colSpan={9} className="muted" style={{ textAlign: "center", padding: 18 }}>
                      No open positions. Submit an order or enable Autonomous mode.
                    </td>
                  </tr>
                ) : (
                  positions.map((p) => {
                    const isLocked =
                      p.stop_loss != null &&
                      (p.side === "long" ? p.stop_loss >= p.avg_entry_price : p.stop_loss <= p.avg_entry_price);
                    return (
                      <tr
                        key={p.symbol + p.broker}
                        className={`clickable-row ${p.symbol === selectedSymbol ? "selected-row" : ""}`}
                        onClick={() => {
                          onSelectSymbol(p.symbol);
                          if (mobilePane === "positions") setMobilePane("chart");
                        }}
                        title={`Inspect ${p.symbol} stops on chart`}
                      >
                        <td className="mono">
                          <strong>{p.symbol}</strong>
                        </td>
                        <td>
                          <span className={`tag ${p.side === "long" ? "tag-emerald" : "tag-crimson"}`}>{p.side.toUpperCase()}</span>
                        </td>
                        <td className="mono">{Number(p.qty.toFixed(4))}</td>
                        <td className="mono">{p.avg_entry_price.toFixed(2)}</td>
                        <td className="mono">{p.market_price.toFixed(2)}</td>
                        <td className={`mono ${isLocked ? "pos" : "neg"}`}>
                          {p.stop_loss ? p.stop_loss.toFixed(2) : "—"}{" "}
                          <span className="tag" style={{ fontSize: 9, padding: "0 4px" }}>
                            {(p.stop_mode || (p.breakeven_activated ? "BE" : "INIT")).toUpperCase()}
                          </span>
                        </td>
                        <td className="mono pos">
                          {p.take_profit_1 ? `${p.take_profit_1.toFixed(2)}${p.partial_tp_taken ? "✓" : ""}` : "—"} /{" "}
                          {p.take_profit ? p.take_profit.toFixed(2) : "—"}
                        </td>
                        <td className={`mono ${p.unrealized_pnl >= 0 ? "pos" : "neg"}`}>
                          {p.unrealized_pnl >= 0 ? "+" : ""}${p.unrealized_pnl.toFixed(2)}
                        </td>
                        <td>
                          <div className="row" style={{ gap: 4 }}>
                            {onOpenTradeTimeline && p.trade_id && (
                              <button
                                type="button"
                                className="btn btn-sm"
                                title="Inspect signal gates & trade timeline"
                                onClick={(e) => {
                                  e.stopPropagation();
                                  onOpenTradeTimeline(p.trade_id!);
                                }}
                              >
                                Timeline
                              </button>
                            )}
                            <button
                              className="btn btn-sm btn-crimson"
                              onClick={(e) => {
                                e.stopPropagation();
                                void handleClosePosition(p.symbol);
                              }}
                            >
                              Close
                            </button>
                          </div>
                        </td>
                      </tr>
                    );
                  })
                )}
              </tbody>
            </table>
          )}

          {blotterTab === "orders" && (
            <table>
              <thead>
                <tr>
                  <th>Order ID</th>
                  <th>Broker</th>
                  <th>Symbol</th>
                  <th>Side</th>
                  <th>Type</th>
                  <th>Qty</th>
                  <th>Trigger / Stop / TP</th>
                  <th>Avg Fill</th>
                  <th>Status</th>
                  <th>Action</th>
                </tr>
              </thead>
              <tbody>
                {orders.length === 0 ? (
                  <tr>
                    <td colSpan={10} className="muted" style={{ textAlign: "center", padding: 18 }}>
                      No orders yet.
                    </td>
                  </tr>
                ) : (
                  orders.map((o) => {
                    const ordParts = [
                      o.limit_price ? `L:${o.limit_price.toFixed(2)}` : null,
                      o.stop_price ? `TRIG:${o.stop_price.toFixed(2)}` : null,
                      o.stop_loss ? `SL:${o.stop_loss.toFixed(2)}` : null,
                      o.take_profit ? `TP:${o.take_profit.toFixed(2)}` : null,
                    ].filter(Boolean);
                    return (
                      <tr
                        key={o.order_id}
                        className={`clickable-row ${o.symbol === selectedSymbol ? "selected-row" : ""}`}
                        onClick={() => onSelectSymbol(o.symbol)}
                        title={`Show ${o.symbol} chart`}
                      >
                        <td className="mono">{o.order_id}</td>
                        <td className="mono">{o.broker}</td>
                        <td className="mono">{o.symbol}</td>
                        <td>
                          <span className={`tag ${o.side === "buy" ? "tag-emerald" : "tag-crimson"}`}>{o.side.toUpperCase()}</span>
                        </td>
                        <td className="mono">{o.order_type}</td>
                        <td className="mono">{Number(o.qty.toFixed(4))}</td>
                        <td className="mono muted" style={{ fontSize: 10.5 }}>
                          {ordParts.length > 0 ? ordParts.join(" · ") : "—"}
                        </td>
                        <td className="mono">{o.avg_fill_price ? o.avg_fill_price.toFixed(2) : "—"}</td>
                        <td>
                          <span className="tag">{o.status}</span>
                        </td>
                        <td>
                          {o.status === "new" ? (
                            <button
                              className="btn btn-sm"
                              onClick={(e) => {
                                e.stopPropagation();
                                void handleCancelOrder(o.order_id);
                              }}
                            >
                              Cancel
                            </button>
                          ) : (
                            "—"
                          )}
                        </td>
                      </tr>
                    );
                  })
                )}
              </tbody>
            </table>
          )}

          {blotterTab === "fills" && (
            <table>
              <thead>
                <tr>
                  <th>Fill ID</th>
                  <th>Symbol</th>
                  <th>Side</th>
                  <th>Qty</th>
                  <th>Price</th>
                  <th>Commission</th>
                  <th>Realized PnL</th>
                  <th>Time</th>
                </tr>
              </thead>
              <tbody>
                {fills.length === 0 ? (
                  <tr>
                    <td colSpan={8} className="muted" style={{ textAlign: "center", padding: 18 }}>
                      No fills yet.
                    </td>
                  </tr>
                ) : (
                  fills.map((f) => (
                    <tr key={f.fill_id}>
                      <td className="mono">{f.fill_id}</td>
                      <td className="mono">{f.symbol}</td>
                      <td className={`mono ${f.side === "buy" ? "pos" : "neg"}`}>{f.side.toUpperCase()}</td>
                      <td className="mono">{Number(f.qty.toFixed(4))}</td>
                      <td className="mono">{f.price.toFixed(2)}</td>
                      <td className="mono muted">${f.commission.toFixed(2)}</td>
                      <td className={`mono ${f.realized_pnl >= 0 ? "pos" : "neg"}`}>
                        {f.realized_pnl >= 0 ? "+" : ""}${f.realized_pnl.toFixed(2)}
                      </td>
                      <td className="mono muted">{new Date(f.timestamp).toLocaleTimeString()}</td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          )}
        </div>
      </section>
    </div>
  );
};
