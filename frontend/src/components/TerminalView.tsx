import React, { useState } from "react";
import { api } from "../api/client";
import type {
  AssetClass,
  Bar,
  BrokerAdapterInfo,
  EquityPoint,
  Fill,
  Order,
  OrderSide,
  OrderType,
  Position,
  Quote,
} from "../types/meridian";
import { PriceChart } from "./PriceChart";

interface TerminalViewProps {
  quotes: Quote[];
  selectedSymbol: string;
  onSelectSymbol: (sym: string) => void;
  bars: Bar[];
  positions: Position[];
  orders: Order[];
  fills: Fill[];
  equityCurve: EquityPoint[];
  adapters: BrokerAdapterInfo[];
  activeBroker: string;
  onRefresh: () => Promise<void>;
  onNotify: (msg: string, isError?: boolean) => void;
}

export const TerminalView: React.FC<TerminalViewProps> = ({
  quotes,
  selectedSymbol,
  onSelectSymbol,
  bars,
  positions,
  orders,
  fills,
  equityCurve,
  adapters,
  activeBroker,
  onRefresh,
  onNotify,
}) => {
  const [assetFilter, setAssetFilter] = useState<"all" | AssetClass>("all");
  const [side, setSide] = useState<OrderSide>("buy");
  const [orderType, setOrderType] = useState<OrderType>("market");
  const [qty, setQty] = useState<string>("10");
  const [limitPrice, setLimitPrice] = useState<string>("");
  const [stopPrice, setStopPrice] = useState<string>("");
  const [stopLoss, setStopLoss] = useState<string>("");
  const [takeProfit, setTakeProfit] = useState<string>("");
  const [broker, setBroker] = useState<string>(activeBroker);
  const [blotterTab, setBlotterTab] = useState<"positions" | "orders" | "fills">("positions");
  const [submitting, setSubmitting] = useState(false);

  const filteredQuotes = quotes.filter((q) => assetFilter === "all" || q.asset_class === assetFilter);
  const currentQuote = quotes.find((q) => q.symbol === selectedSymbol);
  const openPos = positions.find((p) => p.symbol === selectedSymbol);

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
      <div className="terminal-grid">
        {/* Watchlist */}
        <section className="panel">
          <div className="panel-header">
            <h2 className="panel-title">Multi-Asset Watchlist</h2>
            <div className="pill-tabs">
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
          <div className="table-wrap scroll-list">
            <table>
              <thead>
                <tr>
                  <th>Symbol</th>
                  <th>Last</th>
                  <th>Chg%</th>
                  <th>ATR</th>
                </tr>
              </thead>
              <tbody>
                {filteredQuotes.map((q) => (
                  <tr
                    key={q.symbol}
                    className={`clickable-row ${q.symbol === selectedSymbol ? "selected-row" : ""}`}
                    onClick={() => onSelectSymbol(q.symbol)}
                  >
                    <td>
                      <strong className="mono">{q.symbol}</strong>
                      <div style={{ fontSize: 10, color: "var(--text-muted)" }}>{q.asset_class}</div>
                    </td>
                    <td className="mono">{q.last >= 1000 ? q.last.toFixed(1) : q.last.toFixed(2)}</td>
                    <td className={`mono ${q.change_pct >= 0 ? "pos" : "neg"}`}>
                      {q.change_pct >= 0 ? "+" : ""}
                      {q.change_pct.toFixed(2)}%
                    </td>
                    <td className="mono muted">{q.atr.toFixed(2)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>

        {/* Chart */}
        <PriceChart symbol={selectedSymbol} bars={bars} position={openPos} equityCurve={equityCurve} />

        {/* Order Ticket */}
        <section className="panel">
          <div className="panel-header">
            <h2 className="panel-title">Order Ticket · {selectedSymbol}</h2>
            <button id="btn-auto-size" type="button" className="btn btn-sm btn-primary" onClick={handleSizePreview}>
              ATR/Kelly Size
            </button>
          </div>
          <form className="panel-body" onSubmit={handlePlaceOrder}>
            {currentQuote && (
              <div style={{ display: "flex", justifyContent: "space-between", marginBottom: 10, fontSize: 11.5 }} className="mono">
                <span className="muted">Bid: {currentQuote.bid}</span>
                <span>Last: {currentQuote.last}</span>
                <span className="muted">Ask: {currentQuote.ask}</span>
              </div>
            )}

            <div className="field-row" style={{ marginBottom: 10 }}>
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
                  placeholder="Optional"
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
                  placeholder="Optional"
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
      <section className="panel">
        <div className="panel-header">
          <div className="pill-tabs">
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
          <span className="muted mono" style={{ fontSize: 11 }}>
            Trailing SL/TP monitored on every tick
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
                  <th>Trailing SL</th>
                  <th>Take Profit</th>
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
                  positions.map((p) => (
                    <tr key={p.symbol + p.broker}>
                      <td className="mono">
                        <strong>{p.symbol}</strong>
                      </td>
                      <td>
                        <span className={`tag ${p.side === "long" ? "tag-emerald" : "tag-crimson"}`}>{p.side.toUpperCase()}</span>
                      </td>
                      <td className="mono">{p.qty}</td>
                      <td className="mono">{p.avg_entry_price.toFixed(2)}</td>
                      <td className="mono">{p.market_price.toFixed(2)}</td>
                      <td className="mono neg">
                        {p.stop_loss ? p.stop_loss.toFixed(2) : "—"} {p.breakeven_activated ? "BE" : ""}
                      </td>
                      <td className="mono pos">{p.take_profit ? p.take_profit.toFixed(2) : "—"}</td>
                      <td className={`mono ${p.unrealized_pnl >= 0 ? "pos" : "neg"}`}>
                        {p.unrealized_pnl >= 0 ? "+" : ""}${p.unrealized_pnl.toFixed(2)}
                      </td>
                      <td>
                        <button className="btn btn-sm btn-crimson" onClick={() => handleClosePosition(p.symbol)}>
                          Close
                        </button>
                      </td>
                    </tr>
                  ))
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
                  <th>Avg Fill</th>
                  <th>Status</th>
                  <th>Action</th>
                </tr>
              </thead>
              <tbody>
                {orders.length === 0 ? (
                  <tr>
                    <td colSpan={9} className="muted" style={{ textAlign: "center", padding: 18 }}>
                      No orders yet.
                    </td>
                  </tr>
                ) : (
                  orders.map((o) => (
                    <tr key={o.order_id}>
                      <td className="mono">{o.order_id}</td>
                      <td className="mono">{o.broker}</td>
                      <td className="mono">{o.symbol}</td>
                      <td>
                        <span className={`tag ${o.side === "buy" ? "tag-emerald" : "tag-crimson"}`}>{o.side.toUpperCase()}</span>
                      </td>
                      <td className="mono">{o.order_type}</td>
                      <td className="mono">{o.qty}</td>
                      <td className="mono">{o.avg_fill_price ? o.avg_fill_price.toFixed(2) : "—"}</td>
                      <td>
                        <span className="tag">{o.status}</span>
                      </td>
                      <td>
                        {o.status === "new" ? (
                          <button className="btn btn-sm" onClick={() => handleCancelOrder(o.order_id)}>
                            Cancel
                          </button>
                        ) : (
                          "—"
                        )}
                      </td>
                    </tr>
                  ))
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
                      <td className="mono">{f.qty}</td>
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
