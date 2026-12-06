import React, { useEffect, useMemo, useRef, useState } from "react";
import type { Bar, ChartTradeMarker, Timeframe } from "../types/meridian";

interface PriceChartProps {
  symbol: string;
  bars: Bar[];
  timeframe?: Timeframe;
  onTimeframeChange?: (tf: Timeframe) => void;
  tradeMarkers?: ChartTradeMarker[];
  height?: number;
  title?: string;
}

const TIMEFRAMES: Timeframe[] = ["1m", "5m", "15m", "1h", "4h", "1d"];

interface IndicatorConfig {
  emaFastOn: boolean;
  emaFastPeriod: number;
  emaSlowOn: boolean;
  emaSlowPeriod: number;
  smaOn: boolean;
  smaPeriod: number;
  bbOn: boolean;
  bbPeriod: number;
  bbMult: number;
  vwapOn: boolean;
  vwapWindow: number;
  donchianOn: boolean;
  donchianPeriod: number;
  volumeOn: boolean;
  rsiOn: boolean;
  rsiPeriod: number;
  rsiOb: number;
  rsiOs: number;
  macdOn: boolean;
  macdFast: number;
  macdSlow: number;
  macdSignal: number;
  atrOn: boolean;
  atrPeriod: number;
}

function calcEMA(values: number[], period: number): number[] {
  const n = values.length;
  const p = Math.max(1, Math.round(period));
  if (n === 0) return [];
  const out = new Array<number>(n).fill(values[0]);
  const alpha = 2 / (p + 1);
  let prev = values[0];
  out[0] = prev;
  for (let i = 1; i < n; i++) {
    prev = alpha * values[i] + (1 - alpha) * prev;
    out[i] = prev;
  }
  return out;
}

function calcSMA(values: number[], period: number): Array<number | null> {
  const p = Math.max(1, Math.round(period));
  const out: Array<number | null> = new Array(values.length).fill(null);
  let sum = 0;
  for (let i = 0; i < values.length; i++) {
    sum += values[i];
    if (i >= p) sum -= values[i - p];
    if (i >= p - 1) out[i] = sum / p;
  }
  return out;
}

function calcBollinger(
  values: number[],
  period: number,
  mult: number
): { upper: Array<number | null>; mid: Array<number | null>; lower: Array<number | null> } {
  const p = Math.max(2, Math.round(period));
  const upper: Array<number | null> = new Array(values.length).fill(null);
  const mid: Array<number | null> = new Array(values.length).fill(null);
  const lower: Array<number | null> = new Array(values.length).fill(null);
  for (let i = p - 1; i < values.length; i++) {
    let sum = 0;
    for (let j = i - p + 1; j <= i; j++) sum += values[j];
    const mean = sum / p;
    let sq = 0;
    for (let j = i - p + 1; j <= i; j++) {
      const d = values[j] - mean;
      sq += d * d;
    }
    const sd = Math.sqrt(sq / p);
    mid[i] = mean;
    upper[i] = mean + mult * sd;
    lower[i] = mean - mult * sd;
  }
  return { upper, mid, lower };
}

function calcRollingVWAP(bars: Bar[], win: number): number[] {
  const w = Math.max(2, Math.round(win));
  const out: number[] = [];
  for (let i = 0; i < bars.length; i++) {
    const start = Math.max(0, i - w + 1);
    let pv = 0;
    let vol = 0;
    for (let j = start; j <= i; j++) {
      const tp = (bars[j].high + bars[j].low + bars[j].close) / 3;
      const v = Math.max(1e-6, bars[j].volume);
      pv += tp * v;
      vol += v;
    }
    out.push(vol > 0 ? pv / vol : bars[i].close);
  }
  return out;
}

function calcDonchian(
  bars: Bar[],
  period: number
): { upper: Array<number | null>; lower: Array<number | null> } {
  const p = Math.max(2, Math.round(period));
  const upper: Array<number | null> = new Array(bars.length).fill(null);
  const lower: Array<number | null> = new Array(bars.length).fill(null);
  for (let i = p - 1; i < bars.length; i++) {
    let hi = -Infinity;
    let lo = Infinity;
    for (let j = i - p + 1; j <= i; j++) {
      if (bars[j].high > hi) hi = bars[j].high;
      if (bars[j].low < lo) lo = bars[j].low;
    }
    upper[i] = hi;
    lower[i] = lo;
  }
  return { upper, lower };
}

function calcRSI(values: number[], period: number): number[] {
  const n = values.length;
  const p = Math.max(2, Math.round(period));
  if (n === 0) return [];
  const out = new Array<number>(n).fill(50);
  if (n <= p) return out;
  let gainSum = 0;
  let lossSum = 0;
  for (let i = 1; i <= p; i++) {
    const diff = values[i] - values[i - 1];
    if (diff >= 0) gainSum += diff;
    else lossSum -= diff;
  }
  let avgGain = gainSum / p;
  let avgLoss = lossSum / p;
  for (let i = p; i < n; i++) {
    if (i > p) {
      const diff = values[i] - values[i - 1];
      const g = diff > 0 ? diff : 0;
      const l = diff < 0 ? -diff : 0;
      avgGain = (avgGain * (p - 1) + g) / p;
      avgLoss = (avgLoss * (p - 1) + l) / p;
    }
    const rs = avgLoss <= 1e-12 ? 100 : avgGain / avgLoss;
    out[i] = avgLoss <= 1e-12 ? 100 : 100 - 100 / (1 + rs);
  }
  return out;
}

function calcMACD(
  values: number[],
  fast: number,
  slow: number,
  signalPeriod: number
): { line: number[]; signal: number[]; hist: number[] } {
  const f = calcEMA(values, Math.max(2, fast));
  const s = calcEMA(values, Math.max(3, slow));
  const line = values.map((_, i) => f[i] - s[i]);
  const signal = calcEMA(line, Math.max(2, signalPeriod));
  const hist = line.map((v, i) => v - signal[i]);
  return { line, signal, hist };
}

function calcATR(bars: Bar[], period: number): number[] {
  const n = bars.length;
  const p = Math.max(2, Math.round(period));
  if (n === 0) return [];
  const tr: number[] = [bars[0].high - bars[0].low];
  for (let i = 1; i < n; i++) {
    const h = bars[i].high;
    const l = bars[i].low;
    const pc = bars[i - 1].close;
    tr.push(Math.max(h - l, Math.abs(h - pc), Math.abs(l - pc)));
  }
  return calcEMA(tr, p);
}

function buildPolylinePath(
  series: Array<number | null>,
  startIdx: number,
  endIdx: number,
  xForLocal: (localIdx: number) => number,
  yForVal: (v: number) => number
): string {
  const parts: string[] = [];
  let penUp = true;
  for (let i = startIdx; i < endIdx; i++) {
    const val = series[i];
    if (val === null || val === undefined || Number.isNaN(val)) {
      penUp = true;
      continue;
    }
    const x = xForLocal(i - startIdx);
    const y = yForVal(val);
    parts.push(`${penUp ? "M" : "L"}${x.toFixed(1)},${y.toFixed(1)}`);
    penUp = false;
  }
  return parts.join(" ");
}

function formatPx(val: number): string {
  if (val >= 1000) return val.toFixed(2);
  if (val >= 10) return val.toFixed(2);
  if (val >= 1) return val.toFixed(3);
  return val.toFixed(4);
}

export const PriceChart: React.FC<PriceChartProps> = ({
  symbol,
  bars,
  timeframe = "1h",
  onTimeframeChange,
  tradeMarkers,
  height = 390,
  title,
}) => {
  const [ind, setInd] = useState<IndicatorConfig>({
    emaFastOn: true,
    emaFastPeriod: 9,
    emaSlowOn: true,
    emaSlowPeriod: 21,
    smaOn: false,
    smaPeriod: 50,
    bbOn: true,
    bbPeriod: 20,
    bbMult: 2.0,
    vwapOn: false,
    vwapWindow: 24,
    donchianOn: false,
    donchianPeriod: 20,
    volumeOn: true,
    rsiOn: true,
    rsiPeriod: 14,
    rsiOb: 70,
    rsiOs: 30,
    macdOn: false,
    macdFast: 12,
    macdSlow: 26,
    macdSignal: 9,
    atrOn: false,
    atrPeriod: 14,
  });

  const [showDrawer, setShowDrawer] = useState(false);
  const [focusMode, setFocusMode] = useState(false);
  const [hoverLocalIdx, setHoverLocalIdx] = useState<number | null>(null);
  const [hoverY, setHoverY] = useState<number | null>(null);

  // [viewStart, viewEnd) slice bounds inside `bars`
  const [viewRange, setViewRange] = useState<[number, number]>([0, bars.length]);
  const prevLenRef = useRef<number>(bars.length);
  const prevSymRef = useRef<string>(symbol);

  useEffect(() => {
    const len = bars.length;
    if (symbol !== prevSymRef.current || Math.abs(len - prevLenRef.current) > 15 || len < prevLenRef.current) {
      const initWin = Math.min(len, 120);
      setViewRange([Math.max(0, len - initWin), len]);
      setHoverLocalIdx(null);
    } else if (len > prevLenRef.current) {
      setViewRange(([s, e]) => {
        const atRightEdge = e >= prevLenRef.current - 1;
        if (atRightEdge) {
          const width = Math.max(15, e - s);
          return [Math.max(0, len - width), len];
        }
        return [s, Math.min(len, e)];
      });
    }
    prevLenRef.current = len;
    prevSymRef.current = symbol;
  }, [bars.length, symbol]);

  const containerRef = useRef<HTMLDivElement | null>(null);
  const panStateRef = useRef<{
    mode: "none" | "pan" | "box";
    startX: number;
    currentX: number;
    initStart: number;
    initEnd: number;
  }>({ mode: "none", startX: 0, currentX: 0, initStart: 0, initEnd: 0 });
  const [focusBoxPx, setFocusBoxPx] = useState<{ x1: number; x2: number } | null>(null);

  const safeStart = Math.max(0, Math.min(viewRange[0], Math.max(0, bars.length - 12)));
  const safeEnd = Math.min(bars.length, Math.max(safeStart + Math.min(12, bars.length), viewRange[1]));
  const visibleBars = bars.slice(safeStart, safeEnd);

  // Geometry constants
  const subPaneCount = (ind.rsiOn ? 1 : 0) + (ind.macdOn ? 1 : 0) + (ind.atrOn ? 1 : 0);
  const subH = 62;
  const subGap = 10;
  const svgW = 920;
  const padL = 12;
  const padR = 64;
  const padT = 14;
  const padB = 22;
  const totalH = height + subPaneCount * (subH + subGap);
  const plotW = svgW - padL - padR;
  const mainH = height - padT - padB;

  const zoomWindow = (factor: number, anchorFrac = 0.5) => {
    if (bars.length <= 12) return;
    setViewRange(([s, e]) => {
      const curW = Math.max(12, e - s);
      const nextW = Math.max(12, Math.min(bars.length, Math.round(curW * factor)));
      const anchorIdx = s + curW * anchorFrac;
      let ns = Math.round(anchorIdx - nextW * anchorFrac);
      let ne = ns + nextW;
      if (ns < 0) {
        ns = 0;
        ne = Math.min(bars.length, nextW);
      }
      if (ne > bars.length) {
        ne = bars.length;
        ns = Math.max(0, ne - nextW);
      }
      return [ns, ne];
    });
  };

  // Non-passive wheel zoom so page does not scroll over chart
  const viewRangeRef = useRef(viewRange);
  viewRangeRef.current = [safeStart, safeEnd];
  const barsLenRef = useRef(bars.length);
  barsLenRef.current = bars.length;

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    const onWheel = (ev: WheelEvent) => {
      ev.preventDefault();
      const rect = el.getBoundingClientRect();
      const relX = ((ev.clientX - rect.left) / Math.max(1, rect.width)) * svgW;
      const anchorFrac = Math.max(0, Math.min(1, (relX - padL) / plotW));
      const factor = ev.deltaY > 0 ? 1.18 : 0.84;
      const total = barsLenRef.current;
      if (total <= 12) return;
      const [s, e] = viewRangeRef.current;
      const curW = Math.max(12, e - s);
      const nextW = Math.max(12, Math.min(total, Math.round(curW * factor)));
      const anchorIdx = s + curW * anchorFrac;
      let ns = Math.round(anchorIdx - nextW * anchorFrac);
      let ne = ns + nextW;
      if (ns < 0) {
        ns = 0;
        ne = Math.min(total, nextW);
      }
      if (ne > total) {
        ne = total;
        ns = Math.max(0, ne - nextW);
      }
      setViewRange([ns, ne]);
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  }, [plotW]);

  // Precompute all indicators on full bar series so edge calculations are exact
  const computed = useMemo(() => {
    const closes = bars.map((b) => b.close);
    return {
      emaFast: calcEMA(closes, ind.emaFastPeriod),
      emaSlow: calcEMA(closes, ind.emaSlowPeriod),
      sma: calcSMA(closes, ind.smaPeriod),
      bb: calcBollinger(closes, ind.bbPeriod, ind.bbMult),
      vwap: calcRollingVWAP(bars, ind.vwapWindow),
      donchian: calcDonchian(bars, ind.donchianPeriod),
      rsi: calcRSI(closes, ind.rsiPeriod),
      macd: calcMACD(closes, ind.macdFast, ind.macdSlow, ind.macdSignal),
      atr: calcATR(bars, ind.atrPeriod),
    };
  }, [
    bars,
    ind.emaFastPeriod,
    ind.emaSlowPeriod,
    ind.smaPeriod,
    ind.bbPeriod,
    ind.bbMult,
    ind.vwapWindow,
    ind.donchianPeriod,
    ind.rsiPeriod,
    ind.macdFast,
    ind.macdSlow,
    ind.macdSignal,
    ind.atrPeriod,
  ]);

  if (bars.length === 0) {
    return (
      <div className="panel" style={{ padding: 24, textAlign: "center", color: "var(--text-muted)" }}>
        Waiting for {symbol} market data...
      </div>
    );
  }

  // Price domain over visible range
  let rawMin = Infinity;
  let rawMax = -Infinity;
  let maxVol = 1;
  for (let i = safeStart; i < safeEnd; i++) {
    const b = bars[i];
    if (b.low < rawMin) rawMin = b.low;
    if (b.high > rawMax) rawMax = b.high;
    if (b.volume > maxVol) maxVol = b.volume;
    if (ind.bbOn && computed.bb.upper[i] !== null && computed.bb.lower[i] !== null) {
      rawMax = Math.max(rawMax, computed.bb.upper[i]!);
      rawMin = Math.min(rawMin, computed.bb.lower[i]!);
    }
    if (ind.donchianOn && computed.donchian.upper[i] !== null && computed.donchian.lower[i] !== null) {
      rawMax = Math.max(rawMax, computed.donchian.upper[i]!);
      rawMin = Math.min(rawMin, computed.donchian.lower[i]!);
    }
  }
  const padVal = (rawMax - rawMin || rawMax * 0.02 || 1) * 0.07;
  const pMin = rawMin - padVal;
  const pMax = rawMax + padVal;
  const pSpan = pMax - pMin || 1;

  const visCount = Math.max(1, visibleBars.length);
  const candleSlot = plotW / visCount;
  const candleBodyW = Math.max(1.5, Math.min(12, candleSlot * 0.68));
  const xForLocal = (localIdx: number) => padL + (localIdx + 0.5) * candleSlot;
  const yForPrice = (px: number) => padT + ((pMax - px) / pSpan) * mainH;

  const activeBarLocal = hoverLocalIdx !== null && hoverLocalIdx >= 0 && hoverLocalIdx < visCount ? hoverLocalIdx : visCount - 1;
  const activeGlobalIdx = safeStart + activeBarLocal;
  const activeBar = bars[activeGlobalIdx];
  const prevGlobalBar = activeGlobalIdx > 0 ? bars[activeGlobalIdx - 1] : activeBar;
  const barDeltaPct = prevGlobalBar.close > 0 ? ((activeBar.close - prevGlobalBar.close) / prevGlobalBar.close) * 100 : 0;

  // Mouse interactions on SVG
  const toSvgX = (clientX: number): number => {
    const rect = containerRef.current?.getBoundingClientRect();
    if (!rect || rect.width === 0) return padL;
    return ((clientX - rect.left) / rect.width) * svgW;
  };

  const toSvgY = (clientY: number): number => {
    const rect = containerRef.current?.getBoundingClientRect();
    if (!rect || rect.height === 0) return padT;
    return ((clientY - rect.top) / rect.height) * totalH;
  };

  const handleMouseDown = (e: React.MouseEvent<HTMLDivElement>) => {
    const sx = toSvgX(e.clientX);
    if (focusMode || e.shiftKey) {
      panStateRef.current = { mode: "box", startX: sx, currentX: sx, initStart: safeStart, initEnd: safeEnd };
      setFocusBoxPx({ x1: sx, x2: sx });
    } else {
      panStateRef.current = { mode: "pan", startX: sx, currentX: sx, initStart: safeStart, initEnd: safeEnd };
    }
  };

  const handleMouseMove = (e: React.MouseEvent<HTMLDivElement>) => {
    const sx = toSvgX(e.clientX);
    const sy = toSvgY(e.clientY);
    const localIdx = Math.floor((sx - padL) / candleSlot);
    if (localIdx >= 0 && localIdx < visCount && sx >= padL && sx <= svgW - padR) {
      setHoverLocalIdx(localIdx);
      setHoverY(sy);
    } else {
      setHoverLocalIdx(null);
      setHoverY(null);
    }

    const st = panStateRef.current;
    if (st.mode === "pan") {
      const dx = sx - st.startX;
      const barShift = Math.round((-dx / plotW) * (st.initEnd - st.initStart));
      const winW = st.initEnd - st.initStart;
      let ns = st.initStart + barShift;
      if (ns < 0) ns = 0;
      if (ns + winW > bars.length) ns = Math.max(0, bars.length - winW);
      setViewRange([ns, Math.min(bars.length, ns + winW)]);
    } else if (st.mode === "box") {
      st.currentX = sx;
      setFocusBoxPx({ x1: Math.min(st.startX, sx), x2: Math.max(st.startX, sx) });
    }
  };

  const handleMouseUp = () => {
    const st = panStateRef.current;
    if (st.mode === "box" && focusBoxPx) {
      const x1 = Math.max(padL, focusBoxPx.x1);
      const x2 = Math.min(svgW - padR, focusBoxPx.x2);
      if (x2 - x1 > 12) {
        const i1 = safeStart + Math.max(0, Math.floor((x1 - padL) / candleSlot));
        const i2 = safeStart + Math.min(visCount, Math.ceil((x2 - padL) / candleSlot));
        const ns = Math.max(0, Math.min(i1, bars.length - 12));
        const ne = Math.min(bars.length, Math.max(ns + 12, i2));
        setViewRange([ns, ne]);
        setFocusMode(false);
      }
      setFocusBoxPx(null);
    }
    panStateRef.current.mode = "none";
  };

  // Horizontal grid levels
  const yTicks = [0, 0.25, 0.5, 0.75, 1].map((frac) => {
    const px = pMin + frac * pSpan;
    return { px, y: yForPrice(px) };
  });

  // Lower sub-pane layout cursors
  let nextPaneTop = height + 4;
  const rsiTop = ind.rsiOn ? nextPaneTop : 0;
  if (ind.rsiOn) nextPaneTop += subH + subGap;
  const macdTop = ind.macdOn ? nextPaneTop : 0;
  if (ind.macdOn) nextPaneTop += subH + subGap;
  const atrTop = ind.atrOn ? nextPaneTop : 0;

  // MACD visible bounds
  let macdAbsMax = 0.01;
  if (ind.macdOn) {
    for (let i = safeStart; i < safeEnd; i++) {
      macdAbsMax = Math.max(
        macdAbsMax,
        Math.abs(computed.macd.line[i] ?? 0),
        Math.abs(computed.macd.signal[i] ?? 0),
        Math.abs(computed.macd.hist[i] ?? 0)
      );
    }
  }

  // ATR visible bounds
  let atrMin = Infinity;
  let atrMax = -Infinity;
  if (ind.atrOn) {
    for (let i = safeStart; i < safeEnd; i++) {
      const v = computed.atr[i] ?? 0;
      if (v < atrMin) atrMin = v;
      if (v > atrMax) atrMax = v;
    }
  }
  const atrSpan = Math.max(1e-6, atrMax - atrMin);

  return (
    <div style={{ display: "flex", flexDirection: "column" }}>
      {/* Pro Chart Toolbar */}
      <div className="chart-toolbar">
        <div className="row" style={{ gap: 10 }}>
          <strong className="mono" style={{ fontSize: 13 }}>
            {title ?? symbol}
          </strong>
          <div className="tf-pills">
            {TIMEFRAMES.map((tf) => (
              <button
                key={tf}
                type="button"
                className={`tf-btn ${timeframe === tf ? "active" : ""}`}
                onClick={() => onTimeframeChange?.(tf)}
                disabled={!onTimeframeChange}
                title={onTimeframeChange ? `Switch timeframe to ${tf}` : `Chart timeframe ${tf}`}
              >
                {tf}
              </button>
            ))}
          </div>
        </div>

        <div className="row" style={{ gap: 6 }}>
          <span className="mono muted" style={{ fontSize: 10.5 }}>
            {visCount}/{bars.length} bars
          </span>
          <button type="button" className="btn btn-sm" onClick={() => zoomWindow(0.75)} title="Zoom In">
            +
          </button>
          <button type="button" className="btn btn-sm" onClick={() => zoomWindow(1.35)} title="Zoom Out">
            -
          </button>
          <button
            type="button"
            className={`btn btn-sm ${focusMode ? "btn-primary" : ""}`}
            onClick={() => setFocusMode((v) => !v)}
            title="Drag a box on the chart to zoom into that exact area (or hold Shift + Drag)"
          >
            Focus Box
          </button>
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => {
              const initWin = Math.min(bars.length, 120);
              setViewRange([Math.max(0, bars.length - initWin), bars.length]);
              setFocusMode(false);
            }}
            title="Reset zoom to default window"
          >
            Reset
          </button>
          <button
            type="button"
            className={`btn btn-sm ${showDrawer ? "btn-primary" : ""}`}
            onClick={() => setShowDrawer((v) => !v)}
          >
            Indicators
          </button>
        </div>
      </div>

      {/* Collapsible Indicator Studio */}
      {showDrawer && (
        <div className="indicator-drawer">
          <label className="indicator-row">
            <input
              type="checkbox"
              checked={ind.emaFastOn}
              onChange={(e) => setInd({ ...ind, emaFastOn: e.target.checked })}
            />
            <span style={{ color: "#38bdf8" }}>EMA</span>
            <input
              type="number"
              min={2}
              max={200}
              value={ind.emaFastPeriod}
              onChange={(e) => setInd({ ...ind, emaFastPeriod: Number(e.target.value) || 9 })}
            />
          </label>

          <label className="indicator-row">
            <input
              type="checkbox"
              checked={ind.emaSlowOn}
              onChange={(e) => setInd({ ...ind, emaSlowOn: e.target.checked })}
            />
            <span style={{ color: "#f59e0b" }}>EMA</span>
            <input
              type="number"
              min={2}
              max={300}
              value={ind.emaSlowPeriod}
              onChange={(e) => setInd({ ...ind, emaSlowPeriod: Number(e.target.value) || 21 })}
            />
          </label>

          <label className="indicator-row">
            <input
              type="checkbox"
              checked={ind.smaOn}
              onChange={(e) => setInd({ ...ind, smaOn: e.target.checked })}
            />
            <span style={{ color: "#cbd5e1" }}>SMA</span>
            <input
              type="number"
              min={2}
              max={400}
              value={ind.smaPeriod}
              onChange={(e) => setInd({ ...ind, smaPeriod: Number(e.target.value) || 50 })}
            />
          </label>

          <label className="indicator-row">
            <input
              type="checkbox"
              checked={ind.bbOn}
              onChange={(e) => setInd({ ...ind, bbOn: e.target.checked })}
            />
            <span style={{ color: "#94a3b8" }}>BB</span>
            <input
              type="number"
              min={5}
              max={200}
              value={ind.bbPeriod}
              onChange={(e) => setInd({ ...ind, bbPeriod: Number(e.target.value) || 20 })}
            />
            <input
              type="number"
              step={0.1}
              min={0.5}
              max={5}
              value={ind.bbMult}
              onChange={(e) => setInd({ ...ind, bbMult: Number(e.target.value) || 2 })}
            />
          </label>

          <label className="indicator-row">
            <input
              type="checkbox"
              checked={ind.vwapOn}
              onChange={(e) => setInd({ ...ind, vwapOn: e.target.checked })}
            />
            <span style={{ color: "#10b981" }}>VWAP</span>
            <input
              type="number"
              min={4}
              max={300}
              value={ind.vwapWindow}
              onChange={(e) => setInd({ ...ind, vwapWindow: Number(e.target.value) || 24 })}
            />
          </label>

          <label className="indicator-row">
            <input
              type="checkbox"
              checked={ind.donchianOn}
              onChange={(e) => setInd({ ...ind, donchianOn: e.target.checked })}
            />
            <span style={{ color: "#06b6d4" }}>Donchian</span>
            <input
              type="number"
              min={5}
              max={200}
              value={ind.donchianPeriod}
              onChange={(e) => setInd({ ...ind, donchianPeriod: Number(e.target.value) || 20 })}
            />
          </label>

          <label className="indicator-row">
            <input
              type="checkbox"
              checked={ind.volumeOn}
              onChange={(e) => setInd({ ...ind, volumeOn: e.target.checked })}
            />
            <span>Vol</span>
          </label>

          <label className="indicator-row">
            <input
              type="checkbox"
              checked={ind.rsiOn}
              onChange={(e) => setInd({ ...ind, rsiOn: e.target.checked })}
            />
            <span style={{ color: "#38bdf8" }}>RSI</span>
            <input
              type="number"
              min={2}
              max={100}
              value={ind.rsiPeriod}
              onChange={(e) => setInd({ ...ind, rsiPeriod: Number(e.target.value) || 14 })}
            />
          </label>

          <label className="indicator-row">
            <input
              type="checkbox"
              checked={ind.macdOn}
              onChange={(e) => setInd({ ...ind, macdOn: e.target.checked })}
            />
            <span style={{ color: "#f59e0b" }}>MACD</span>
            <input
              type="number"
              min={2}
              max={50}
              value={ind.macdFast}
              onChange={(e) => setInd({ ...ind, macdFast: Number(e.target.value) || 12 })}
            />
            <input
              type="number"
              min={5}
              max={100}
              value={ind.macdSlow}
              onChange={(e) => setInd({ ...ind, macdSlow: Number(e.target.value) || 26 })}
            />
            <input
              type="number"
              min={2}
              max={50}
              value={ind.macdSignal}
              onChange={(e) => setInd({ ...ind, macdSignal: Number(e.target.value) || 9 })}
            />
          </label>

          <label className="indicator-row">
            <input
              type="checkbox"
              checked={ind.atrOn}
              onChange={(e) => setInd({ ...ind, atrOn: e.target.checked })}
            />
            <span style={{ color: "#10b981" }}>ATR</span>
            <input
              type="number"
              min={2}
              max={100}
              value={ind.atrPeriod}
              onChange={(e) => setInd({ ...ind, atrPeriod: Number(e.target.value) || 14 })}
            />
          </label>
        </div>
      )}

      {/* Crosshair OHLCV + Active Indicator Readout HUD */}
      <div className="chart-hud">
        <span>{activeBar.timestamp.slice(0, 16).replace("T", " ")}</span>
        <span>
          O <strong style={{ color: "var(--text-primary)" }}>{formatPx(activeBar.open)}</strong>
        </span>
        <span>
          H <strong style={{ color: "var(--text-primary)" }}>{formatPx(activeBar.high)}</strong>
        </span>
        <span>
          L <strong style={{ color: "var(--text-primary)" }}>{formatPx(activeBar.low)}</strong>
        </span>
        <span>
          C{" "}
          <strong className={barDeltaPct >= 0 ? "pos" : "neg"}>
            {formatPx(activeBar.close)} ({barDeltaPct >= 0 ? "+" : ""}
            {barDeltaPct.toFixed(2)}%)
          </strong>
        </span>
        <span>V {Math.round(activeBar.volume).toLocaleString()}</span>
        {ind.emaFastOn && (
          <span style={{ color: "#38bdf8" }}>
            EMA{ind.emaFastPeriod}: {formatPx(computed.emaFast[activeGlobalIdx] ?? activeBar.close)}
          </span>
        )}
        {ind.emaSlowOn && (
          <span style={{ color: "#f59e0b" }}>
            EMA{ind.emaSlowPeriod}: {formatPx(computed.emaSlow[activeGlobalIdx] ?? activeBar.close)}
          </span>
        )}
        {ind.rsiOn && (
          <span style={{ color: "#38bdf8" }}>
            RSI{ind.rsiPeriod}: {(computed.rsi[activeGlobalIdx] ?? 50).toFixed(1)}
          </span>
        )}
        {ind.atrOn && (
          <span style={{ color: "#10b981" }}>
            ATR{ind.atrPeriod}: {formatPx(computed.atr[activeGlobalIdx] ?? 0)}
          </span>
        )}
        <span style={{ marginLeft: "auto", color: "var(--text-muted)", fontSize: 10 }}>
          Drag: Pan · Wheel: Zoom · Shift+Drag: Focus
        </span>
      </div>

      {/* Main SVG Viewport */}
      <div
        ref={containerRef}
        onMouseDown={handleMouseDown}
        onMouseMove={handleMouseMove}
        onMouseUp={handleMouseUp}
        onMouseLeave={() => {
          setHoverLocalIdx(null);
          setHoverY(null);
          handleMouseUp();
        }}
        style={{
          position: "relative",
          background: "#000000",
          cursor: focusMode ? "crosshair" : panStateRef.current.mode === "pan" ? "grabbing" : "grab",
          userSelect: "none",
        }}
      >
        <svg viewBox={`0 0 ${svgW} ${totalH}`} style={{ width: "100%", height: totalH, display: "block" }}>
          {/* Grid lines & Y-axis labels */}
          {yTicks.map((t, idx) => (
            <g key={idx}>
              <line
                x1={padL}
                y1={t.y}
                x2={svgW - padR}
                y2={t.y}
                stroke="rgba(148,163,184,0.10)"
                strokeWidth={1}
              />
              <text
                x={svgW - padR + 6}
                y={t.y + 3}
                fill="#64748b"
                fontSize={10}
                fontFamily="var(--font-mono)"
              >
                {formatPx(t.px)}
              </text>
            </g>
          ))}

          {/* Volume Histogram */}
          {ind.volumeOn &&
            visibleBars.map((b, i) => {
              const vh = (b.volume / maxVol) * (mainH * 0.22);
              const isUp = b.close >= b.open;
              return (
                <rect
                  key={`vol-${i}`}
                  x={xForLocal(i) - candleBodyW / 2}
                  y={padT + mainH - vh}
                  width={candleBodyW}
                  height={vh}
                  fill={isUp ? "rgba(16,185,129,0.22)" : "rgba(239,68,68,0.22)"}
                />
              );
            })}

          {/* Overlays: Bollinger, Donchian, SMA, VWAP, EMAs */}
          {ind.bbOn && (
            <>
              <path
                d={buildPolylinePath(computed.bb.upper, safeStart, safeEnd, xForLocal, yForPrice)}
                fill="none"
                stroke="rgba(148,163,184,0.45)"
                strokeWidth={1}
                strokeDasharray="3 3"
              />
              <path
                d={buildPolylinePath(computed.bb.lower, safeStart, safeEnd, xForLocal, yForPrice)}
                fill="none"
                stroke="rgba(148,163,184,0.45)"
                strokeWidth={1}
                strokeDasharray="3 3"
              />
            </>
          )}
          {ind.donchianOn && (
            <>
              <path
                d={buildPolylinePath(computed.donchian.upper, safeStart, safeEnd, xForLocal, yForPrice)}
                fill="none"
                stroke="#06b6d4"
                strokeWidth={1.1}
                strokeDasharray="4 2"
              />
              <path
                d={buildPolylinePath(computed.donchian.lower, safeStart, safeEnd, xForLocal, yForPrice)}
                fill="none"
                stroke="#06b6d4"
                strokeWidth={1.1}
                strokeDasharray="4 2"
              />
            </>
          )}
          {ind.smaOn && (
            <path
              d={buildPolylinePath(computed.sma, safeStart, safeEnd, xForLocal, yForPrice)}
              fill="none"
              stroke="#cbd5e1"
              strokeWidth={1.2}
            />
          )}
          {ind.vwapOn && (
            <path
              d={buildPolylinePath(computed.vwap, safeStart, safeEnd, xForLocal, yForPrice)}
              fill="none"
              stroke="#10b981"
              strokeWidth={1.3}
            />
          )}
          {ind.emaFastOn && (
            <path
              d={buildPolylinePath(computed.emaFast, safeStart, safeEnd, xForLocal, yForPrice)}
              fill="none"
              stroke="#38bdf8"
              strokeWidth={1.4}
            />
          )}
          {ind.emaSlowOn && (
            <path
              d={buildPolylinePath(computed.emaSlow, safeStart, safeEnd, xForLocal, yForPrice)}
              fill="none"
              stroke="#f59e0b"
              strokeWidth={1.4}
            />
          )}

          {/* Candlesticks */}
          {visibleBars.map((b, i) => {
            const x = xForLocal(i);
            const yHigh = yForPrice(b.high);
            const yLow = yForPrice(b.low);
            const yOpen = yForPrice(b.open);
            const yClose = yForPrice(b.close);
            const isUp = b.close >= b.open;
            const color = isUp ? "#10b981" : "#ef4444";
            const top = Math.min(yOpen, yClose);
            const bodyH = Math.max(1.5, Math.abs(yClose - yOpen));
            return (
              <g key={`c-${i}`}>
                <line x1={x} y1={yHigh} x2={x} y2={yLow} stroke={color} strokeWidth={1.1} />
                <rect
                  x={x - candleBodyW / 2}
                  y={top}
                  width={candleBodyW}
                  height={bodyH}
                  fill={color}
                  rx={0.5}
                />
              </g>
            );
          })}

          {/* Optional Backtest Trade Markers */}
          {tradeMarkers &&
            tradeMarkers
              .filter((m) => m.bar_idx >= safeStart && m.bar_idx < safeEnd)
              .map((m, idx) => {
                const x = xForLocal(m.bar_idx - safeStart);
                const y = yForPrice(m.price);
                const color = m.side === "buy" ? "#10b981" : m.side === "sell" ? "#ef4444" : "#f59e0b";
                const dy = m.side === "buy" ? 12 : m.side === "sell" ? -12 : 0;
                return (
                  <g key={`tm-${idx}`}>
                    {m.side === "buy" && (
                      <polygon
                        points={`${x},${y + 3} ${x - 5},${y + dy} ${x + 5},${y + dy}`}
                        fill={color}
                        stroke="#000000"
                        strokeWidth={1}
                      />
                    )}
                    {m.side === "sell" && (
                      <polygon
                        points={`${x},${y - 3} ${x - 5},${y + dy} ${x + 5},${y + dy}`}
                        fill={color}
                        stroke="#000000"
                        strokeWidth={1}
                      />
                    )}
                    {m.side === "exit" && (
                      <circle cx={x} cy={y} r={3.5} fill={color} stroke="#000000" strokeWidth={1} />
                    )}
                  </g>
                );
              })}

          {/* RSI Sub-Pane */}
          {ind.rsiOn && (
            <g>
              <line x1={padL} y1={rsiTop} x2={svgW - padR} y2={rsiTop} stroke="rgba(148,163,184,0.16)" />
              <line
                x1={padL}
                y1={rsiTop + ((100 - ind.rsiOb) / 100) * subH}
                x2={svgW - padR}
                y2={rsiTop + ((100 - ind.rsiOb) / 100) * subH}
                stroke="rgba(239,68,68,0.35)"
                strokeDasharray="3 3"
              />
              <line
                x1={padL}
                y1={rsiTop + ((100 - ind.rsiOs) / 100) * subH}
                x2={svgW - padR}
                y2={rsiTop + ((100 - ind.rsiOs) / 100) * subH}
                stroke="rgba(16,185,129,0.35)"
                strokeDasharray="3 3"
              />
              <path
                d={buildPolylinePath(
                  computed.rsi,
                  safeStart,
                  safeEnd,
                  xForLocal,
                  (v) => rsiTop + ((100 - Math.max(0, Math.min(100, v))) / 100) * subH
                )}
                fill="none"
                stroke="#38bdf8"
                strokeWidth={1.3}
              />
              <text x={svgW - padR + 6} y={rsiTop + 14} fill="#64748b" fontSize={9.5} fontFamily="var(--font-mono)">
                RSI {ind.rsiPeriod}
              </text>
            </g>
          )}

          {/* MACD Sub-Pane */}
          {ind.macdOn && (
            <g>
              <line x1={padL} y1={macdTop} x2={svgW - padR} y2={macdTop} stroke="rgba(148,163,184,0.16)" />
              <line
                x1={padL}
                y1={macdTop + subH / 2}
                x2={svgW - padR}
                y2={macdTop + subH / 2}
                stroke="rgba(148,163,184,0.18)"
              />
              {visibleBars.map((_, i) => {
                const h = computed.macd.hist[safeStart + i] ?? 0;
                const barH = (Math.abs(h) / macdAbsMax) * (subH / 2 - 4);
                const y = h >= 0 ? macdTop + subH / 2 - barH : macdTop + subH / 2;
                return (
                  <rect
                    key={`mh-${i}`}
                    x={xForLocal(i) - candleBodyW / 2}
                    y={y}
                    width={candleBodyW}
                    height={Math.max(1, barH)}
                    fill={h >= 0 ? "rgba(16,185,129,0.55)" : "rgba(239,68,68,0.55)"}
                  />
                );
              })}
              <path
                d={buildPolylinePath(
                  computed.macd.line,
                  safeStart,
                  safeEnd,
                  xForLocal,
                  (v) => macdTop + subH / 2 - (v / macdAbsMax) * (subH / 2 - 4)
                )}
                fill="none"
                stroke="#38bdf8"
                strokeWidth={1.2}
              />
              <path
                d={buildPolylinePath(
                  computed.macd.signal,
                  safeStart,
                  safeEnd,
                  xForLocal,
                  (v) => macdTop + subH / 2 - (v / macdAbsMax) * (subH / 2 - 4)
                )}
                fill="none"
                stroke="#f59e0b"
                strokeWidth={1.2}
              />
              <text x={svgW - padR + 6} y={macdTop + 14} fill="#64748b" fontSize={9.5} fontFamily="var(--font-mono)">
                MACD
              </text>
            </g>
          )}

          {/* ATR Sub-Pane */}
          {ind.atrOn && (
            <g>
              <line x1={padL} y1={atrTop} x2={svgW - padR} y2={atrTop} stroke="rgba(148,163,184,0.16)" />
              <path
                d={buildPolylinePath(
                  computed.atr,
                  safeStart,
                  safeEnd,
                  xForLocal,
                  (v) => atrTop + subH - 6 - ((v - atrMin) / atrSpan) * (subH - 12)
                )}
                fill="none"
                stroke="#10b981"
                strokeWidth={1.3}
              />
              <text x={svgW - padR + 6} y={atrTop + 14} fill="#64748b" fontSize={9.5} fontFamily="var(--font-mono)">
                ATR {ind.atrPeriod}
              </text>
            </g>
          )}

          {/* X-axis sparse timestamps */}
          {[0, 0.25, 0.5, 0.75, 0.99].map((frac, idx) => {
            const li = Math.min(visCount - 1, Math.floor(frac * visCount));
            const b = visibleBars[li];
            return (
              <text
                key={`xt-${idx}`}
                x={xForLocal(li)}
                y={height - 6}
                textAnchor="middle"
                fill="#64748b"
                fontSize={9.5}
                fontFamily="var(--font-mono)"
              >
                {b.timestamp.slice(5, 16).replace("T", " ")}
              </text>
            );
          })}

          {/* Interactive Crosshair */}
          {hoverLocalIdx !== null && (
            <g>
              <line
                x1={xForLocal(hoverLocalIdx)}
                y1={padT}
                x2={xForLocal(hoverLocalIdx)}
                y2={totalH - 6}
                stroke="rgba(148,163,184,0.35)"
                strokeDasharray="3 3"
              />
              {hoverY !== null && hoverY >= padT && hoverY <= padT + mainH && (
                <>
                  <line
                    x1={padL}
                    y1={hoverY}
                    x2={svgW - padR}
                    y2={hoverY}
                    stroke="rgba(148,163,184,0.35)"
                    strokeDasharray="3 3"
                  />
                  <rect x={svgW - padR + 2} y={hoverY - 8} width={58} height={16} fill="#0a0a0a" stroke="rgba(255,255,255,0.16)" rx={2} />
                  <text
                    x={svgW - padR + 6}
                    y={hoverY + 3}
                    fill="#38bdf8"
                    fontSize={9.5}
                    fontFamily="var(--font-mono)"
                  >
                    {formatPx(pMax - ((hoverY - padT) / mainH) * pSpan)}
                  </text>
                </>
              )}
            </g>
          )}

          {/* Focus Area Zoom Box */}
          {focusBoxPx && (
            <rect
              x={Math.max(padL, focusBoxPx.x1)}
              y={padT}
              width={Math.max(1, Math.min(svgW - padR, focusBoxPx.x2) - Math.max(padL, focusBoxPx.x1))}
              height={mainH}
              fill="rgba(56,189,248,0.14)"
              stroke="#38bdf8"
              strokeWidth={1}
              strokeDasharray="4 2"
            />
          )}
        </svg>
      </div>
    </div>
  );
};
