import type { Bar, Quote } from "../types/meridian";

/** Default bar interval in milliseconds (`1h`) matching backend MarketDataHub. */
export const DEFAULT_TIMEFRAME_MS = 3_600_000;

/** Rolling bar buffer cap matching backend MarketDataHub's 1,000-bar limit. */
export const MAX_STREAM_BARS = 1000;

/** Max valid ECMAScript Date epoch timestamp in milliseconds (`±8.64e15`). */
const MAX_EPOCH_MS = 8_640_000_000_000_000;

/** Naive ISO date-time pattern lacking an explicit timezone offset or `Z`. */
const NAIVE_ISO_DATETIME_RE = /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?$/;

/**
 * Duration in milliseconds for all timeframes supported by Meridian,
 * plus common upstream feed aliases (`60m`, `1min`, `1hour`, `1day`, etc.).
 */
export const TIMEFRAME_MS: Record<string, number> = {
  "1m": 60_000,
  "5m": 300_000,
  "15m": 900_000,
  "30m": 1_800_000,
  "1h": 3_600_000,
  "4h": 14_400_000,
  "1d": 86_400_000,
  // Upstream feed aliases
  "1min": 60_000,
  "5min": 300_000,
  "15min": 900_000,
  "30min": 1_800_000,
  "60m": 3_600_000,
  "1hour": 3_600_000,
  "4hour": 14_400_000,
  "1day": 86_400_000,
  "240m": 14_400_000,
  "1440m": 86_400_000,
};

/**
 * Resolve a timeframe string (case-insensitive) to its duration in milliseconds,
 * falling back to `DEFAULT_TIMEFRAME_MS` (`1h` = 3,600,000 ms) for unrecognized inputs.
 */
export function getTimeframeMs(timeframe: string): number {
  if (typeof timeframe !== "string") {
    return DEFAULT_TIMEFRAME_MS;
  }
  const key = timeframe.trim().toLowerCase();
  const ms = TIMEFRAME_MS[key];
  return typeof ms === "number" && Number.isFinite(ms) && ms > 0 ? ms : DEFAULT_TIMEFRAME_MS;
}

function parseUtcTimestampMs(timestamp: string | number): number {
  if (typeof timestamp === "number") {
    return Number.isFinite(timestamp) && timestamp > 0 && timestamp <= MAX_EPOCH_MS ? timestamp : NaN;
  }
  if (typeof timestamp !== "string") {
    return NaN;
  }
  const trimmed = timestamp.trim();
  if (!trimmed) {
    return NaN;
  }
  const normalized = NAIVE_ISO_DATETIME_RE.test(trimmed) ? `${trimmed.replace(" ", "T")}Z` : trimmed;
  const parsed = Date.parse(normalized);
  return Number.isFinite(parsed) && parsed > 0 && parsed <= MAX_EPOCH_MS ? parsed : NaN;
}

/**
 * Align a timestamp (epoch ms or ISO string) down to the start of its UTC
 * timeframe bucket and return an ISO-8601 UTC string (`YYYY-MM-DDTHH:mm:ss.sssZ`).
 *
 * Matches Python `floor_dt_to_timeframe` UTC epoch alignment. Returns `""` safely
 * for invalid, non-positive, or out-of-range timestamps without throwing.
 */
export function floorTimestampToBucketIso(timestamp: string | number, timeframe: string): string {
  const ms = parseUtcTimestampMs(timestamp);
  if (!Number.isFinite(ms)) {
    return "";
  }
  const bucketMs = getTimeframeMs(timeframe);
  const flooredMs = Math.floor(ms / bucketMs) * bucketMs;
  if (!Number.isFinite(flooredMs) || flooredMs < 0 || flooredMs > MAX_EPOCH_MS) {
    return "";
  }
  try {
    return new Date(flooredMs).toISOString();
  } catch {
    return "";
  }
}

/**
 * Immutably patch a symbol's OHLCV `Bar[]` series using a streaming `Quote`.
 *
 * Empty-history behavior: returns `bars` unchanged when `bars.length === 0` so
 * `PriceChart` preserves its `"Waiting for <symbol> market data..."` state until
 * the initial REST `/api/market/bars` fetch completes, rather than flashing a
 * synthetic single-bar chart with flat indicators and an approximated open.
 *
 * Referential equality: returns the exact same `bars` array reference whenever
 * the quote is invalid, mismatched by symbol, older than the last bar's bucket,
 * or produces no change to `close`, `high`, `low`, or `volume` in the active bucket.
 */
export function patchBarsWithQuote(
  bars: Bar[],
  quote: Quote | null | undefined,
  timeframe: string,
): Bar[] {
  if (!Array.isArray(bars) || bars.length === 0 || !quote) {
    return bars;
  }

  const price = quote.last;
  if (typeof price !== "number" || !Number.isFinite(price) || price <= 0) {
    return bars;
  }

  const lastBar = bars[bars.length - 1];
  const barSymbol = typeof lastBar.symbol === "string" ? lastBar.symbol.trim().toUpperCase() : "";
  const quoteSymbol = typeof quote.symbol === "string" ? quote.symbol.trim().toUpperCase() : "";
  if (barSymbol && quoteSymbol && barSymbol !== quoteSymbol) {
    return bars;
  }

  const quoteBucketIso = floorTimestampToBucketIso(quote.timestamp, timeframe);
  if (!quoteBucketIso) {
    return bars;
  }
  const quoteBucketMs = Date.parse(quoteBucketIso);
  if (!Number.isFinite(quoteBucketMs)) {
    return bars;
  }

  const lastBucketIso = floorTimestampToBucketIso(lastBar.timestamp, timeframe);
  if (!lastBucketIso) {
    return bars;
  }
  const lastBucketMs = Date.parse(lastBucketIso);
  if (!Number.isFinite(lastBucketMs)) {
    return bars;
  }

  if (quoteBucketMs < lastBucketMs) {
    return bars;
  }

  if (quoteBucketMs === lastBucketMs) {
    const nextClose = price;
    const nextHigh = Number.isFinite(lastBar.high) ? Math.max(lastBar.high, price) : price;
    const nextLow = Number.isFinite(lastBar.low) ? Math.min(lastBar.low, price) : price;
    const prevVolume = Number.isFinite(lastBar.volume) && lastBar.volume >= 0 ? lastBar.volume : 0;
    const nextVolume =
      typeof quote.volume === "number" && Number.isFinite(quote.volume) && quote.volume > prevVolume
        ? quote.volume
        : prevVolume;

    if (
      nextClose === lastBar.close &&
      nextHigh === lastBar.high &&
      nextLow === lastBar.low &&
      nextVolume === lastBar.volume
    ) {
      return bars;
    }

    const updatedBar: Bar = {
      ...lastBar,
      high: nextHigh,
      low: nextLow,
      close: nextClose,
      volume: nextVolume,
    };
    return [...bars.slice(0, -1), updatedBar];
  }

  const newVolume =
    typeof quote.volume === "number" && Number.isFinite(quote.volume) && quote.volume >= 0
      ? quote.volume
      : 0;
  const newBar: Bar = {
    symbol: quote.symbol || lastBar.symbol,
    timestamp: quoteBucketIso,
    open: price,
    high: price,
    low: price,
    close: price,
    volume: newVolume,
  };
  const nextBars = [...bars, newBar];
  return nextBars.length > MAX_STREAM_BARS ? nextBars.slice(nextBars.length - MAX_STREAM_BARS) : nextBars;
}
