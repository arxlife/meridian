export interface DynamicTimeTick {
  index: number;
  label: string;
  isMajor: boolean;
}

const MONTH_NAMES = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

export function parseTimestampMs(isoOrMs: string | number): number {
  if (typeof isoOrMs === "number") return Number.isFinite(isoOrMs) ? isoOrMs : 0;
  const parsed = Date.parse(isoOrMs);
  return Number.isFinite(parsed) ? parsed : 0;
}

export function formatDynamicTimeLabel(
  isoOrMs: string | number,
  spanMs: number,
  isDayBoundary = false,
): string {
  const ms = parseTimestampMs(isoOrMs);
  if (!ms) return typeof isoOrMs === "string" ? isoOrMs.slice(5, 16).replace("T", " ") : "";
  const d = new Date(ms);
  const hh = String(d.getHours()).padStart(2, "0");
  const mm = String(d.getMinutes()).padStart(2, "0");
  const ss = String(d.getSeconds()).padStart(2, "0");
  const mon = MONTH_NAMES[d.getMonth()] ?? "";
  const day = d.getDate();

  if (spanMs <= 15 * 60_000) {
    return `${hh}:${mm}:${ss}`;
  }
  if (spanMs <= 36 * 3_600_000) {
    return isDayBoundary ? `${mon} ${day} ${hh}:${mm}` : `${hh}:${mm}`;
  }
  if (spanMs <= 14 * 86_400_000) {
    return `${mon} ${day} ${hh}:${mm}`;
  }
  if (spanMs <= 180 * 86_400_000) {
    return `${mon} ${day}`;
  }
  const yr = String(d.getFullYear()).slice(-2);
  return `${mon} '${yr}`;
}

export function formatCrosshairTimestamp(isoOrMs: string | number): string {
  const ms = parseTimestampMs(isoOrMs);
  if (!ms) return typeof isoOrMs === "string" ? isoOrMs.slice(5, 16).replace("T", " ") : "";
  const d = new Date(ms);
  const mon = MONTH_NAMES[d.getMonth()] ?? "";
  const day = d.getDate();
  const hh = String(d.getHours()).padStart(2, "0");
  const mm = String(d.getMinutes()).padStart(2, "0");
  return `${mon} ${day} ${hh}:${mm}`;
}

export function formatCountdown(seconds: number | null | undefined): string {
  if (seconds == null || !Number.isFinite(seconds)) return "--:--";
  const s = Math.max(0, Math.round(seconds));
  const hrs = Math.floor(s / 3600);
  const mins = Math.floor((s % 3600) / 60);
  const secs = s % 60;
  if (hrs > 0) {
    return `${hrs}:${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
  }
  return `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
}

export function computeDynamicTimeTicks(
  timestamps: string[],
  widthPx: number,
): DynamicTimeTick[] {
  const n = timestamps.length;
  if (n === 0) return [];
  if (n === 1) {
    return [{ index: 0, label: formatDynamicTimeLabel(timestamps[0], 0, true), isMajor: true }];
  }

  const startMs = parseTimestampMs(timestamps[0]);
  const endMs = parseTimestampMs(timestamps[n - 1]);
  const spanMs = Math.max(0, endMs - startMs);
  const targetCount = Math.max(4, Math.min(9, Math.floor(Math.max(320, widthPx) / 105)));
  const step = Math.max(1, Math.floor((n - 1) / Math.max(1, targetCount - 1)));

  const indices: number[] = [];
  for (let i = 0; i < n; i += step) {
    indices.push(i);
  }
  if (indices[indices.length - 1] !== n - 1) {
    if (n - 1 - indices[indices.length - 1] < step * 0.45 && indices.length > 1) {
      indices[indices.length - 1] = n - 1;
    } else {
      indices.push(n - 1);
    }
  }

  let prevDayKey = "";
  return indices.map((idx, pos) => {
    const ms = parseTimestampMs(timestamps[idx]);
    const d = ms ? new Date(ms) : null;
    const dayKey = d ? `${d.getFullYear()}-${d.getMonth()}-${d.getDate()}` : "";
    const isDayBoundary = pos === 0 || (dayKey !== "" && dayKey !== prevDayKey);
    if (dayKey) prevDayKey = dayKey;
    return {
      index: idx,
      label: formatDynamicTimeLabel(timestamps[idx], spanMs, isDayBoundary),
      isMajor: isDayBoundary && spanMs <= 36 * 3_600_000,
    };
  });
}
