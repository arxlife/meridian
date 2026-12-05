import React, { useMemo, useState } from "react";
import type { Bar, EquityPoint, Position } from "../types/meridian";

interface PriceChartProps {
  symbol: string;
  bars: Bar[];
  position?: Position;
  equityCurve: EquityPoint[];
}

function calcEma(values: number[], period: number): number[] {
  if (!values.length) return [];
  const k = 2 / (period + 1);
  const out = [values[0]];
  for (let i = 1; i < values.length; i++) {
    out.push(values[i] * k + out[i - 1] * (1 - k));
  }
  return out;
}

function calcRollingVwap(bars: Bar[], period = 20): number[] {
  return bars.map((_, idx) => {
    const start = Math.max(0, idx - period + 1);
    let pv = 0;
    let v = 0;
    for (let j = start; j <= idx; j++) {
      const tp = (bars[j].high + bars[j].low + bars[j].close) / 3;
      pv += tp * bars[j].volume;
      v += bars[j].volume;
    }
    return v > 0 ? pv / v : bars[idx].close;
  });
}

export const PriceChart: React.FC<PriceChartProps> = ({ symbol, bars, position, equityCurve }) => {
  const [showEma, setShowEma] = useState(true);
  const [showVwap, setShowVwap] = useState(true);
  const [viewMode, setViewMode] = useState<"price" | "equity">("price");

  const visibleBars = useMemo(() => bars.slice(-72), [bars]);

  const chartData = useMemo(() => {
    if (!visibleBars.length) return null;
    const closes = visibleBars.map((b) => b.close);
    const ema20 = calcEma(closes, 20);
    const vwap = calcRollingVwap(visibleBars, 20);
    const lows = visibleBars.map((b) => b.low);
    const highs = visibleBars.map((b) => b.high);

    if (position) {
      if (position.stop_loss) {
        lows.push(position.stop_loss);
        highs.push(position.stop_loss);
      }
      if (position.take_profit) {
        lows.push(position.take_profit);
        highs.push(position.take_profit);
      }
      lows.push(position.avg_entry_price);
      highs.push(position.avg_entry_price);
    }

    const minP = Math.min(...lows);
    const maxP = Math.max(...highs);
    const pad = Math.max((maxP - minP) * 0.08, maxP * 0.002);
    return {
      min: minP - pad,
      max: maxP + pad,
      ema20,
      vwap,
      maxVol: Math.max(...visibleBars.map((b) => b.volume), 1),
    };
  }, [visibleBars, position]);

  const w = 780;
  const h = 290;
  const padL = 10;
  const padR = 64;
  const padT = 14;
  const padB = 46;
  const plotW = w - padL - padR;
  const plotH = h - padT - padB;

  const yOf = (p: number, min: number, max: number) => {
    const span = Math.max(max - min, 1e-6);
    return padT + ((max - p) / span) * plotH;
  };

  return (
    <section className="panel">
      <div className="panel-header">
        <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
          <h2 className="panel-title">{viewMode === "price" ? `${symbol} OHLCV & Risk Levels` : "Portfolio Equity Curve"}</h2>
          {position && viewMode === "price" && (
            <span className={`tag ${position.side === "long" ? "tag-emerald" : "tag-crimson"}`}>
              {position.side.toUpperCase()} {position.qty} @ {position.avg_entry_price.toFixed(2)}
            </span>
          )}
        </div>
        <div className="pill-tabs">
          <button
            id="chart-mode-price"
            className={`pill-tab ${viewMode === "price" ? "active" : ""}`}
            onClick={() => setViewMode("price")}
          >
            Candles
          </button>
          <button
            id="chart-mode-equity"
            className={`pill-tab ${viewMode === "equity" ? "active" : ""}`}
            onClick={() => setViewMode("equity")}
          >
            Equity
          </button>
          {viewMode === "price" && (
            <>
              <button
                id="chart-toggle-ema"
                className={`pill-tab ${showEma ? "active" : ""}`}
                onClick={() => setShowEma((v) => !v)}
              >
                EMA20
              </button>
              <button
                id="chart-toggle-vwap"
                className={`pill-tab ${showVwap ? "active" : ""}`}
                onClick={() => setShowVwap((v) => !v)}
              >
                VWAP
              </button>
            </>
          )}
        </div>
      </div>

      <div className="panel-body" style={{ padding: "8px 10px" }}>
        {viewMode === "price" && chartData ? (
          <svg viewBox={`0 0 ${w} ${h}`} style={{ width: "100%", height: "285px", display: "block" }}>
            {[0, 0.25, 0.5, 0.75, 1].map((frac) => {
              const price = chartData.min + (chartData.max - chartData.min) * (1 - frac);
              const y = padT + frac * plotH;
              return (
                <g key={frac}>
                  <line x1={padL} y1={y} x2={w - padR} y2={y} stroke="rgba(148,163,184,0.09)" strokeDasharray="3 3" />
                  <text x={w - padR + 6} y={y + 3} fill="#64748b" fontSize="10" fontFamily="JetBrains Mono, monospace">
                    {price >= 1000 ? price.toFixed(0) : price >= 10 ? price.toFixed(2) : price.toFixed(4)}
                  </text>
                </g>
              );
            })}

            {visibleBars.map((b, idx) => {
              const step = plotW / visibleBars.length;
              const cx = padL + idx * step + step * 0.5;
              const candleW = Math.max(2.5, step * 0.62);
              const bull = b.close >= b.open;
              const color = bull ? "#10b981" : "#ef4444";
              const yHigh = yOf(b.high, chartData.min, chartData.max);
              const yLow = yOf(b.low, chartData.min, chartData.max);
              const yOpen = yOf(b.open, chartData.min, chartData.max);
              const yClose = yOf(b.close, chartData.min, chartData.max);
              const top = Math.min(yOpen, yClose);
              const bodyH = Math.max(1.5, Math.abs(yClose - yOpen));
              const volH = (b.volume / chartData.maxVol) * 28;
              return (
                <g key={b.timestamp + idx}>
                  <rect
                    x={cx - candleW / 2}
                    y={h - 6 - volH}
                    width={candleW}
                    height={volH}
                    fill={bull ? "rgba(16,185,129,0.22)" : "rgba(239,68,68,0.22)"}
                  />
                  <line x1={cx} y1={yHigh} x2={cx} y2={yLow} stroke={color} strokeWidth={1.1} />
                  <rect x={cx - candleW / 2} y={top} width={candleW} height={bodyH} fill={color} rx={0.6} />
                </g>
              );
            })}

            {showEma && (
              <polyline
                fill="none"
                stroke="#38bdf8"
                strokeWidth="1.5"
                points={chartData.ema20
                  .map((v, i) => {
                    const step = plotW / visibleBars.length;
                    const cx = padL + i * step + step * 0.5;
                    return `${cx.toFixed(1)},${yOf(v, chartData.min, chartData.max).toFixed(1)}`;
                  })
                  .join(" ")}
              />
            )}

            {showVwap && (
              <polyline
                fill="none"
                stroke="#f59e0b"
                strokeWidth="1.3"
                strokeDasharray="4 2"
                points={chartData.vwap
                  .map((v, i) => {
                    const step = plotW / visibleBars.length;
                    const cx = padL + i * step + step * 0.5;
                    return `${cx.toFixed(1)},${yOf(v, chartData.min, chartData.max).toFixed(1)}`;
                  })
                  .join(" ")}
              />
            )}

            {position && (
              <>
                <line
                  x1={padL}
                  y1={yOf(position.avg_entry_price, chartData.min, chartData.max)}
                  x2={w - padR}
                  y2={yOf(position.avg_entry_price, chartData.min, chartData.max)}
                  stroke="#38bdf8"
                  strokeDasharray="5 3"
                  strokeWidth="1.1"
                />
                {position.stop_loss && (
                  <line
                    x1={padL}
                    y1={yOf(position.stop_loss, chartData.min, chartData.max)}
                    x2={w - padR}
                    y2={yOf(position.stop_loss, chartData.min, chartData.max)}
                    stroke="#ef4444"
                    strokeDasharray="3 3"
                    strokeWidth="1.2"
                  />
                )}
                {position.take_profit && (
                  <line
                    x1={padL}
                    y1={yOf(position.take_profit, chartData.min, chartData.max)}
                    x2={w - padR}
                    y2={yOf(position.take_profit, chartData.min, chartData.max)}
                    stroke="#10b981"
                    strokeDasharray="3 3"
                    strokeWidth="1.2"
                  />
                )}
              </>
            )}
          </svg>
        ) : (
          <svg viewBox={`0 0 ${w} ${h}`} style={{ width: "100%", height: "285px", display: "block" }}>
            {(() => {
              const pts = equityCurve.length ? equityCurve : [{ equity: 100000, timestamp: "" }];
              const vals = pts.map((p) => p.equity);
              const minE = Math.min(...vals);
              const maxE = Math.max(...vals);
              const padE = Math.max((maxE - minE) * 0.15, 50);
              const lo = minE - padE;
              const hi = maxE + padE;
              const points = vals
                .map((v, idx) => {
                  const x = padL + (pts.length === 1 ? plotW * 0.5 : (idx / (pts.length - 1)) * plotW);
                  const y = yOf(v, lo, hi);
                  return `${x.toFixed(1)},${y.toFixed(1)}`;
                })
                .join(" ");
              return (
                <>
                  {[0, 0.5, 1].map((frac) => {
                    const val = lo + (hi - lo) * (1 - frac);
                    const y = padT + frac * plotH;
                    return (
                      <g key={frac}>
                        <line x1={padL} y1={y} x2={w - padR} y2={y} stroke="rgba(148,163,184,0.1)" />
                        <text x={w - padR + 6} y={y + 3} fill="#64748b" fontSize="10" fontFamily="JetBrains Mono, monospace">
                          ${val.toFixed(0)}
                        </text>
                      </g>
                    );
                  })}
                  <polyline fill="none" stroke="#10b981" strokeWidth="2" points={points} />
                </>
              );
            })()}
          </svg>
        )}
      </div>
    </section>
  );
};
