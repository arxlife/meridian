import React, { useEffect, useState } from "react";
import { api } from "../api/client";
import type {
  LiveOptionChain,
  OptionChainRow,
  OptionGreeksResult,
  OptionTradeSelection,
  Quote,
} from "../types/meridian";
import { useContainerWidth } from "../utils/useContainerWidth";

interface OptionsViewProps {
  selectedSymbol: string;
  quotes: Quote[];
  onRefresh?: () => Promise<void>;
  onOpenTradeTimeline?: (tradeId: string) => void;
  onNotify: (msg: string, isError?: boolean) => void;
}

export const OptionsView: React.FC<OptionsViewProps> = ({
  selectedSymbol,
  quotes,
  onRefresh,
  onOpenTradeTimeline,
  onNotify,
}) => {
  const [payoffEl, setPayoffEl] = useState<HTMLDivElement | null>(null);
  const payoffWidth = useContainerWidth(payoffEl, 440);
  const [spot, setSpot] = useState(588.5);
  const [strike, setStrike] = useState(590.0);
  const [dteDays, setDteDays] = useState(30);
  const [rate, setRate] = useState(0.045);
  const [volatility, setVolatility] = useState(0.22);
  const [dividendYield, setDividendYield] = useState(0.012);
  const [optionType, setOptionType] = useState<"call" | "put">("call");
  const [marketPrice, setMarketPrice] = useState(14.5);

  const [greeks, setGreeks] = useState<OptionGreeksResult | null>(null);
  const [solvedIv, setSolvedIv] = useState<number | null>(null);
  const [chainSymbol, setChainSymbol] = useState(selectedSymbol || "SPY");
  const [chainRows, setChainRows] = useState<OptionChainRow[]>([]);
  const [liveChain, setLiveChain] = useState<LiveOptionChain | null>(null);
  const [selectedExpiry, setSelectedExpiry] = useState<string>("");
  const [orderSide, setOrderSide] = useState<"buy" | "sell">("buy");
  const [orderQty, setOrderQty] = useState(1);
  const [selection, setSelection] = useState<OptionTradeSelection | null>(null);
  const [selecting, setSelecting] = useState(false);
  const [placingOrder, setPlacingOrder] = useState(false);
  const [lastTradeId, setLastTradeId] = useState<string | null>(null);
  const [portfolioGreeks, setPortfolioGreeks] = useState<Record<string, number> | null>(null);

  const runPrice = async () => {
    try {
      const res = await api.priceOption({
        spot,
        strike,
        dte_days: dteDays,
        rate,
        volatility,
        option_type: optionType,
        dividend_yield: dividendYield,
      });
      setGreeks(res);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Options pricing failed", true);
    }
  };

  const runIv = async () => {
    try {
      const res = await api.solveImpliedVol({
        market_price: marketPrice,
        spot,
        strike,
        dte_days: dteDays,
        rate,
        option_type: optionType,
        dividend_yield: dividendYield,
      });
      setSolvedIv(res.implied_volatility);
      setGreeks(res.greeks);
      setVolatility(Number(res.implied_volatility.toFixed(4)));
      onNotify(`Solved IV: ${(res.implied_volatility * 100).toFixed(2)}%`);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "IV solver failed", true);
    }
  };

  const loadChain = async (sym: string, dte: number, expiryOverride?: string) => {
    try {
      const [live, pg] = await Promise.all([
        api.getLiveOptionChain(sym, dte, expiryOverride || undefined),
        api.getPortfolioGreeks(),
      ]);
      setLiveChain(live);
      setSelectedExpiry(live.selected_expiry);
      setPortfolioGreeks(pg);
    } catch {
      try {
        const [ch, pg] = await Promise.all([api.getOptionChain(sym, dte), api.getPortfolioGreeks()]);
        setLiveChain(null);
        setChainRows(ch.chain);
        setPortfolioGreeks(pg);
      } catch (err) {
        onNotify(err instanceof Error ? err.message : "Option chain load failed", true);
      }
    }
  };

  const handleAutoSelect = async () => {
    setSelecting(true);
    try {
      const sel = await api.selectOptionContract({
        symbol: chainSymbol,
        side: orderSide,
        dte_days: dteDays,
        expiry: selectedExpiry || undefined,
      });
      setSelection(sel);
      if (!sel.selected) {
        onNotify(sel.reason, true);
      } else {
        onNotify(sel.reason);
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Auto-select contract failed", true);
    } finally {
      setSelecting(false);
    }
  };

  const handlePlaceOptionOrder = async (overrideOcc?: string, overrideMid?: number, overrideShortOcc?: string) => {
    setPlacingOrder(true);
    try {
      const occ = overrideOcc ?? selection?.occ_symbol;
      const shortOcc = overrideShortOcc ?? (overrideOcc ? undefined : selection?.short_occ_symbol);
      const limitPx = overrideMid ?? selection?.limit_price;
      const res = await api.placeOptionOrder({
        symbol: chainSymbol,
        side: orderSide,
        dte_days: dteDays,
        expiry: selectedExpiry || undefined,
        structure: shortOcc ? "vertical_debit_spread" : occ ? "single_leg" : selection?.structure,
        occ_symbol: occ,
        short_occ_symbol: shortOcc,
        qty: Math.max(1, orderQty),
        limit_price: limitPx,
      });
      setLastTradeId(res.trade_id);
      onNotify(
        `Submitted ${res.structure} ${res.selection.occ_symbol || chainSymbol} @ $${Number(
          res.selection.limit_price ?? limitPx ?? 0
        ).toFixed(2)} (Trade ${res.trade_id})`
      );
      await Promise.all([loadChain(chainSymbol, dteDays, selectedExpiry || undefined), onRefresh ? onRefresh() : Promise.resolve()]);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Option order submission failed", true);
    } finally {
      setPlacingOrder(false);
    }
  };

  useEffect(() => {
    const q = quotes.find((item) => item.symbol === chainSymbol);
    if (q) {
      setSpot(q.last);
      setStrike(Math.round(q.last));
    }
  }, [chainSymbol]);

  useEffect(() => {
    void runPrice();
    void loadChain(chainSymbol, dteDays);
  }, []);

  // Payoff SVG curve across +/- 25% of strike
  const payoffSvg = (() => {
    const minS = strike * 0.78;
    const maxS = strike * 1.22;
    const prem = greeks?.price ?? 0;
    const pts: Array<{ s: number; pnl: number }> = [];
    for (let i = 0; i <= 40; i++) {
      const s = minS + ((maxS - minS) * i) / 40;
      const intr = optionType === "call" ? Math.max(0, s - strike) : Math.max(0, strike - s);
      pts.push({ s, pnl: intr - prem });
    }
    const minP = Math.min(...pts.map((p) => p.pnl), -prem);
    const maxP = Math.max(...pts.map((p) => p.pnl), prem * 1.5, 5);
    const w = Math.max(280, payoffWidth);
    const h = 150;
    const y0 = 14 + ((maxP - 0) / Math.max(maxP - minP, 1e-6)) * (h - 28);
    const poly = pts
      .map((p, idx) => {
        const x = 16 + (idx / 40) * (w - 32);
        const y = 14 + ((maxP - p.pnl) / Math.max(maxP - minP, 1e-6)) * (h - 28);
        return `${x.toFixed(1)},${y.toFixed(1)}`;
      })
      .join(" ");
    return { w, h, y0, poly };
  })();

  return (
    <div>
      {portfolioGreeks && (
        <div className="kpi-strip">
          <div className="kpi-box">
            <div className="label">Net Portfolio Delta</div>
            <div className="val sky">{portfolioGreeks.net_delta.toFixed(2)}</div>
          </div>
          <div className="kpi-box">
            <div className="label">Net Gamma</div>
            <div className="val">{portfolioGreeks.net_gamma.toFixed(4)}</div>
          </div>
          <div className="kpi-box">
            <div className="label">Net Vega (1%)</div>
            <div className="val warn">{portfolioGreeks.net_vega.toFixed(2)}</div>
          </div>
          <div className="kpi-box">
            <div className="label">Net Theta / Day</div>
            <div className="val neg">{portfolioGreeks.net_theta.toFixed(2)}</div>
          </div>
          <div className="kpi-box">
            <div className="label">Dollar Delta</div>
            <div className="val">${portfolioGreeks.dollar_delta.toFixed(0)}</div>
          </div>
        </div>
      )}

      <div className="two-col-grid">
        <section className="panel">
          <div className="panel-header">
            <h2 className="panel-title">Black-Scholes-Merton Pricer & IV Solver</h2>
            <div className="pill-tabs">
              <button
                id="bsm-type-call"
                className={`pill-tab ${optionType === "call" ? "active" : ""}`}
                onClick={() => setOptionType("call")}
              >
                CALL
              </button>
              <button
                id="bsm-type-put"
                className={`pill-tab ${optionType === "put" ? "active" : ""}`}
                onClick={() => setOptionType("put")}
              >
                PUT
              </button>
            </div>
          </div>
          <div className="panel-body">
            <div className="field-row">
              <div className="field-group">
                <label htmlFor="bsm-spot">Spot Price (S)</label>
                <input id="bsm-spot" type="number" step="any" value={spot} onChange={(e) => setSpot(Number(e.target.value))} />
              </div>
              <div className="field-group">
                <label htmlFor="bsm-strike">Strike Price (K)</label>
                <input id="bsm-strike" type="number" step="any" value={strike} onChange={(e) => setStrike(Number(e.target.value))} />
              </div>
            </div>

            <div className="field-row">
              <div className="field-group">
                <label htmlFor="bsm-dte">Days to Expiry (DTE)</label>
                <input id="bsm-dte" type="number" step="1" min="0" value={dteDays} onChange={(e) => setDteDays(Number(e.target.value))} />
              </div>
              <div className="field-group">
                <label htmlFor="bsm-vol">Volatility (σ, decimal)</label>
                <input id="bsm-vol" type="number" step="0.01" min="0" value={volatility} onChange={(e) => setVolatility(Number(e.target.value))} />
              </div>
            </div>

            <div className="field-row">
              <div className="field-group">
                <label htmlFor="bsm-rate">Risk-Free Rate (r)</label>
                <input id="bsm-rate" type="number" step="0.005" value={rate} onChange={(e) => setRate(Number(e.target.value))} />
              </div>
              <div className="field-group">
                <label htmlFor="bsm-div">Dividend Yield (q)</label>
                <input id="bsm-div" type="number" step="0.005" value={dividendYield} onChange={(e) => setDividendYield(Number(e.target.value))} />
              </div>
            </div>

            <button id="btn-calc-greeks" className="btn btn-primary" style={{ width: "100%", marginBottom: 12 }} onClick={runPrice}>
              Compute Price & 1st/2nd Order Greeks
            </button>

            <div className="field-row" style={{ alignItems: "end" }}>
              <div className="field-group" style={{ marginBottom: 0 }}>
                <label htmlFor="bsm-mkt-price">Market Option Price (for IV)</label>
                <input
                  id="bsm-mkt-price"
                  type="number"
                  step="0.05"
                  value={marketPrice}
                  onChange={(e) => setMarketPrice(Number(e.target.value))}
                />
              </div>
              <button id="btn-solve-iv" className="btn btn-emerald" onClick={runIv}>
                Solve Implied Vol {solvedIv !== null ? `(${(solvedIv * 100).toFixed(2)}%)` : ""}
              </button>
            </div>
          </div>
        </section>

        <section className="panel">
          <div className="panel-header">
            <h2 className="panel-title">Analytical Greeks & Payoff at Expiration</h2>
            {greeks && <span className="tag tag-sky">Theoretical: ${greeks.price.toFixed(4)}</span>}
          </div>
          <div className="panel-body">
            {greeks && (
              <>
                <div className="three-col-grid" style={{ gap: 8, marginBottom: 10 }}>
                  <div className="kpi-box">
                    <div className="label">Delta (Δ)</div>
                    <div className="val sky">{greeks.delta.toFixed(4)}</div>
                  </div>
                  <div className="kpi-box">
                    <div className="label">Gamma (Γ)</div>
                    <div className="val">{greeks.gamma.toFixed(5)}</div>
                  </div>
                  <div className="kpi-box">
                    <div className="label">Vega (ν / 1%)</div>
                    <div className="val warn">{greeks.vega.toFixed(4)}</div>
                  </div>
                  <div className="kpi-box">
                    <div className="label">Theta (Θ / day)</div>
                    <div className="val neg">{greeks.theta.toFixed(4)}</div>
                  </div>
                  <div className="kpi-box">
                    <div className="label">Rho (ρ / 1%)</div>
                    <div className="val">{greeks.rho.toFixed(4)}</div>
                  </div>
                  <div className="kpi-box">
                    <div className="label">Intrinsic / Time</div>
                    <div className="val" style={{ fontSize: 12 }}>
                      {greeks.intrinsic_value.toFixed(2)} / {greeks.time_value.toFixed(2)}
                    </div>
                  </div>
                </div>

                <div className="mono" style={{ fontSize: 11, color: "var(--text-secondary)", marginBottom: 8 }}>
                  2nd Order · Vanna: {greeks.vanna.toFixed(4)} · Charm: {greeks.charm.toFixed(4)} · Volga: {greeks.volga.toFixed(4)}
                </div>

                <div ref={setPayoffEl} style={{ width: "100%" }}>
                  <svg viewBox={`0 0 ${payoffSvg.w} ${payoffSvg.h}`} style={{ width: "100%", height: 145, display: "block", background: "var(--bg-inset)", borderRadius: 4, border: "1px solid var(--border-subtle)" }}>
                    <line x1={16} y1={payoffSvg.y0} x2={payoffSvg.w - 16} y2={payoffSvg.y0} stroke="rgba(148,163,184,0.28)" strokeDasharray="3 3" />
                    <polyline fill="none" stroke="#10b981" strokeWidth="2" points={payoffSvg.poly} />
                  </svg>
                </div>
              </>
            )}
          </div>
        </section>
      </div>

      <section className="panel">
        <div className="panel-header" style={{ flexWrap: "wrap", gap: 8 }}>
          <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
            <h2 className="panel-title">Live Option Chain, Vol Surface &amp; $1K Spread Router</h2>
            {liveChain && (
              <>
                <span className={`tag ${liveChain.is_live ? "tag-emerald" : "tag-amber"} mono`}>
                  {liveChain.is_live ? "LIVE YAHOO" : "BSM MODEL"}
                </span>
                <span className="mono muted" style={{ fontSize: 11 }}>
                  Spot ${liveChain.spot.toFixed(2)} · ATM IV {(liveChain.atm_iv * 100).toFixed(1)}% · RV{" "}
                  {(liveChain.realized_vol * 100).toFixed(1)}% · VRP {liveChain.vrp_ratio.toFixed(2)}x · 25Δ Skew{" "}
                  {(liveChain.put_call_skew_25d * 100).toFixed(1)}%
                </span>
              </>
            )}
          </div>
          <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
            <select
              id="chain-symbol-select"
              style={{ width: 110 }}
              value={chainSymbol}
              onChange={(e) => {
                const sym = e.target.value;
                setChainSymbol(sym);
                setSelection(null);
                void loadChain(sym, dteDays);
              }}
            >
              {(quotes.length ? quotes.map((q) => q.symbol) : ["SPY", "QQQ", "NVDA", "BTC-USD"]).map((s) => (
                <option key={s} value={s}>
                  {s}
                </option>
              ))}
            </select>
            {liveChain && liveChain.expirations.length > 0 && (
              <select
                aria-label="Option Expiration"
                style={{ width: 128 }}
                value={selectedExpiry}
                onChange={(e) => {
                  const exp = e.target.value;
                  setSelectedExpiry(exp);
                  void loadChain(chainSymbol, dteDays, exp);
                }}
              >
                {liveChain.expirations.map((exp) => (
                  <option key={exp} value={exp}>
                    {exp}
                  </option>
                ))}
              </select>
            )}
            <button className="btn btn-sm" onClick={() => loadChain(chainSymbol, dteDays, selectedExpiry || undefined)}>
              Refresh Chain
            </button>
          </div>
        </div>

        {/* Auto Contract & Defined-Risk Vertical Spread Selector */}
        <div className="panel-body" style={{ borderBottom: "1px solid var(--border-subtle)" }}>
          <div className="row" style={{ gap: 8, flexWrap: "wrap", justifyContent: "space-between", marginBottom: selection ? 10 : 0 }}>
            <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
              <button
                type="button"
                className={`pill-tab ${orderSide === "buy" ? "active" : ""}`}
                onClick={() => setOrderSide("buy")}
              >
                Bullish (Call / Call Debit Spread)
              </button>
              <button
                type="button"
                className={`pill-tab ${orderSide === "sell" ? "active" : ""}`}
                onClick={() => setOrderSide("sell")}
              >
                Bearish (Put / Put Debit Spread)
              </button>
              <label className="row muted mono" style={{ gap: 5, fontSize: 11 }}>
                Contracts:
                <input
                  type="number"
                  min={1}
                  max={25}
                  value={orderQty}
                  onChange={(e) => setOrderQty(Math.max(1, Number(e.target.value) || 1))}
                  style={{ width: 58 }}
                />
              </label>
            </div>
            <div className="row" style={{ gap: 8 }}>
              <button
                id="btn-auto-select-option"
                type="button"
                className="btn btn-sm btn-primary"
                disabled={selecting}
                onClick={() => void handleAutoSelect()}
              >
                {selecting ? "Selecting..." : "Auto-Select for Account"}
              </button>
              {lastTradeId && onOpenTradeTimeline && (
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => onOpenTradeTimeline(lastTradeId)}
                >
                  View Trade Timeline →
                </button>
              )}
            </div>
          </div>

          {selection && (
            <div className="diag-card" style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 10 }}>
              <div>
                <div className="mono" style={{ fontSize: 12, marginBottom: 3 }}>
                  <span className={`tag ${selection.selected ? "tag-emerald" : "tag-crimson"}`}>
                    {selection.structure.toUpperCase()}
                  </span>{" "}
                  <strong>{selection.spread_label || selection.occ_symbol || chainSymbol}</strong>
                  {selection.limit_price != null && (
                    <span className="sky" style={{ marginLeft: 8 }}>
                      Mid Debit: ${selection.limit_price.toFixed(2)} (${(selection.limit_price * 100 * orderQty).toFixed(0)})
                    </span>
                  )}
                </div>
                <div className="mono muted" style={{ fontSize: 11 }}>
                  {selection.reason}
                  {selection.max_loss != null && ` · Max Risk: $${(selection.max_loss * orderQty).toFixed(0)}`}
                  {selection.max_profit != null && ` · Max Profit: +$${(selection.max_profit * orderQty).toFixed(0)}`}
                  {selection.breakeven != null && ` · BE: $${selection.breakeven.toFixed(2)}`}
                  {selection.stop_loss != null && selection.take_profit != null && ` · SL ${selection.stop_loss.toFixed(2)} / TP ${selection.take_profit.toFixed(2)}`}
                </div>
              </div>
              {selection.selected && (
                <button
                  id="btn-exec-option-selection"
                  type="button"
                  className="btn btn-sm btn-emerald"
                  disabled={placingOrder}
                  onClick={() => void handlePlaceOptionOrder()}
                >
                  {placingOrder ? "Submitting..." : "Execute Midpoint Limit Order"}
                </button>
              )}
            </div>
          )}
        </div>

        <div className="table-wrap scroll-list" style={{ maxHeight: 420 }}>
          {liveChain && liveChain.chain.length > 0 ? (
            <table>
              <thead>
                <tr>
                  <th>Call Bid/Ask</th>
                  <th>Call Mid</th>
                  <th>Call Δ</th>
                  <th>Call OI</th>
                  <th>Call Act</th>
                  <th>Strike</th>
                  <th>IV / Moneyness</th>
                  <th>Put Bid/Ask</th>
                  <th>Put Mid</th>
                  <th>Put Δ</th>
                  <th>Put OI</th>
                  <th>Put Act</th>
                </tr>
              </thead>
              <tbody>
                {liveChain.chain.map((row) => {
                  const callLiquid = row.call.open_interest >= 5 && row.call.spread_pct <= 0.4;
                  const putLiquid = row.put.open_interest >= 5 && row.put.spread_pct <= 0.4;
                  return (
                    <tr key={row.strike}>
                      <td className="mono muted" style={{ fontSize: 11 }}>
                        {row.call.bid.toFixed(2)}/{row.call.ask.toFixed(2)}
                      </td>
                      <td className="mono pos">${row.call.mid.toFixed(2)}</td>
                      <td className="mono">{row.call.delta.toFixed(2)}</td>
                      <td className="mono muted">{row.call.open_interest}</td>
                      <td>
                        <button
                          type="button"
                          className="btn btn-sm btn-emerald"
                          disabled={placingOrder || !callLiquid}
                          title={row.call.occ_symbol}
                          onClick={() => void handlePlaceOptionOrder(row.call.occ_symbol, row.call.mid)}
                        >
                          Buy C
                        </button>
                      </td>
                      <td className="mono" style={{ fontWeight: 700, background: "var(--bg-elevated)" }}>
                        {row.strike}
                      </td>
                      <td className="mono sky" style={{ fontSize: 11 }}>
                        {(row.iv * 100).toFixed(1)}% ({row.moneyness_pct >= 0 ? "+" : ""}
                        {row.moneyness_pct.toFixed(1)}%)
                      </td>
                      <td className="mono muted" style={{ fontSize: 11 }}>
                        {row.put.bid.toFixed(2)}/{row.put.ask.toFixed(2)}
                      </td>
                      <td className="mono neg">${row.put.mid.toFixed(2)}</td>
                      <td className="mono">{row.put.delta.toFixed(2)}</td>
                      <td className="mono muted">{row.put.open_interest}</td>
                      <td>
                        <button
                          type="button"
                          className="btn btn-sm btn-crimson"
                          disabled={placingOrder || !putLiquid}
                          title={row.put.occ_symbol}
                          onClick={() => void handlePlaceOptionOrder(row.put.occ_symbol, row.put.mid)}
                        >
                          Buy P
                        </button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          ) : (
            <table>
              <thead>
                <tr>
                  <th>Call Px</th>
                  <th>Call Δ</th>
                  <th>Call Θ</th>
                  <th>Strike</th>
                  <th>IV</th>
                  <th>Moneyness</th>
                  <th>Put Px</th>
                  <th>Put Δ</th>
                  <th>Gamma</th>
                </tr>
              </thead>
              <tbody>
                {chainRows.map((row) => (
                  <tr key={row.strike}>
                    <td className="mono pos">{row.call.price.toFixed(2)}</td>
                    <td className="mono">{row.call.delta.toFixed(3)}</td>
                    <td className="mono neg">{row.call.theta.toFixed(3)}</td>
                    <td className="mono" style={{ fontWeight: 700, background: "var(--bg-elevated)" }}>
                      {row.strike}
                    </td>
                    <td className="mono sky">{(row.iv * 100).toFixed(1)}%</td>
                    <td className="mono muted">{row.moneyness_pct >= 0 ? "+" : ""}{row.moneyness_pct.toFixed(1)}%</td>
                    <td className="mono neg">{row.put.price.toFixed(2)}</td>
                    <td className="mono">{row.put.delta.toFixed(3)}</td>
                    <td className="mono muted">{row.call.gamma.toFixed(5)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </section>
    </div>
  );
};
