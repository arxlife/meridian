"""Pure numpy vectorized technical indicators with safe short-array handling."""

from __future__ import annotations

import numpy as np


def _to_float_array(values: np.ndarray | list[float]) -> np.ndarray:
    arr = np.asarray(values, dtype=float)
    if arr.ndim != 1:
        arr = arr.ravel()
    return arr


def sma(values: np.ndarray | list[float], period: int) -> np.ndarray:
    arr = _to_float_array(values)
    n = len(arr)
    if n == 0:
        return arr.copy()
    p = max(1, int(period))
    out = np.empty(n, dtype=float)
    csum = np.cumsum(arr, dtype=float)
    for i in range(n):
        start = max(0, i - p + 1)
        total = csum[i] - (csum[start - 1] if start > 0 else 0.0)
        out[i] = total / (i - start + 1)
    return out


def ema(values: np.ndarray | list[float], period: int) -> np.ndarray:
    arr = _to_float_array(values)
    n = len(arr)
    if n == 0:
        return arr.copy()
    p = max(1, int(period))
    alpha = 2.0 / (p + 1.0)
    out = np.empty(n, dtype=float)
    out[0] = arr[0]
    for i in range(1, n):
        out[i] = alpha * arr[i] + (1.0 - alpha) * out[i - 1]
    return out


def true_range(
    highs: np.ndarray | list[float],
    lows: np.ndarray | list[float],
    closes: np.ndarray | list[float],
) -> np.ndarray:
    h = _to_float_array(highs)
    l = _to_float_array(lows)
    c = _to_float_array(closes)
    n = len(c)
    if n == 0:
        return np.array([], dtype=float)
    tr = np.empty(n, dtype=float)
    tr[0] = max(0.0, h[0] - l[0])
    if n > 1:
        prev_c = c[:-1]
        tr[1:] = np.maximum(
            h[1:] - l[1:],
            np.maximum(np.abs(h[1:] - prev_c), np.abs(l[1:] - prev_c)),
        )
    return tr


def atr(
    highs: np.ndarray | list[float],
    lows: np.ndarray | list[float],
    closes: np.ndarray | list[float],
    period: int = 14,
) -> np.ndarray:
    tr = true_range(highs, lows, closes)
    n = len(tr)
    if n == 0:
        return tr
    p = max(1, int(period))
    out = np.empty(n, dtype=float)
    if n <= p:
        out = np.cumsum(tr) / np.arange(1, n + 1)
        return out
    out[:p] = np.cumsum(tr[:p]) / np.arange(1, p + 1)
    for i in range(p, n):
        out[i] = (out[i - 1] * (p - 1) + tr[i]) / p
    return out


def rsi(closes: np.ndarray | list[float], period: int = 14) -> np.ndarray:
    c = _to_float_array(closes)
    n = len(c)
    if n == 0:
        return c.copy()
    if n == 1:
        return np.array([50.0], dtype=float)
    p = max(1, int(period))
    deltas = np.diff(c)
    gains = np.where(deltas > 0.0, deltas, 0.0)
    losses = np.where(deltas < 0.0, -deltas, 0.0)

    out = np.full(n, 50.0, dtype=float)
    avg_gain = float(np.mean(gains[: min(p, len(gains))]))
    avg_loss = float(np.mean(losses[: min(p, len(losses))]))

    for i in range(1, n):
        g = gains[i - 1]
        l = losses[i - 1]
        if i <= p:
            avg_gain = float(np.mean(gains[:i]))
            avg_loss = float(np.mean(losses[:i]))
        else:
            avg_gain = (avg_gain * (p - 1) + g) / p
            avg_loss = (avg_loss * (p - 1) + l) / p
        if avg_loss <= 1e-12 and avg_gain <= 1e-12:
            out[i] = 50.0
        elif avg_loss <= 1e-12:
            out[i] = 100.0
        else:
            rs = avg_gain / avg_loss
            out[i] = 100.0 - (100.0 / (1.0 + rs))
    return out


def macd(
    closes: np.ndarray | list[float],
    fast: int = 12,
    slow: int = 26,
    signal: int = 9,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    c = _to_float_array(closes)
    if len(c) == 0:
        empty = np.array([], dtype=float)
        return empty, empty, empty
    ema_fast = ema(c, fast)
    ema_slow = ema(c, slow)
    macd_line = ema_fast - ema_slow
    signal_line = ema(macd_line, signal)
    histogram = macd_line - signal_line
    return macd_line, signal_line, histogram


def bollinger_bands(
    closes: np.ndarray | list[float],
    period: int = 20,
    num_std: float = 2.0,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    c = _to_float_array(closes)
    n = len(c)
    if n == 0:
        empty = np.array([], dtype=float)
        return empty, empty, empty, empty, empty
    p = max(2, int(period))
    mid = sma(c, p)
    std = np.zeros(n, dtype=float)
    for i in range(n):
        start = max(0, i - p + 1)
        window = c[start : i + 1]
        std[i] = float(np.std(window, ddof=0))
    upper = mid + num_std * std
    lower = mid - num_std * std
    width = np.maximum(upper - lower, 1e-12)
    pct_b = np.where(std > 1e-12, (c - lower) / width, 0.5)
    bandwidth = width / np.maximum(np.abs(mid), 1e-12)
    return upper, mid, lower, pct_b, bandwidth


def donchian_channels(
    highs: np.ndarray | list[float],
    lows: np.ndarray | list[float],
    period: int = 20,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    h = _to_float_array(highs)
    l = _to_float_array(lows)
    n = len(h)
    if n == 0:
        empty = np.array([], dtype=float)
        return empty, empty, empty
    p = max(1, int(period))
    upper = np.empty(n, dtype=float)
    lower = np.empty(n, dtype=float)
    for i in range(n):
        start = max(0, i - p + 1)
        upper[i] = float(np.max(h[start : i + 1]))
        lower[i] = float(np.min(l[start : i + 1]))
    mid = 0.5 * (upper + lower)
    return upper, lower, mid


def zscore(values: np.ndarray | list[float], period: int = 20) -> np.ndarray:
    arr = _to_float_array(values)
    n = len(arr)
    if n == 0:
        return arr.copy()
    p = max(2, int(period))
    out = np.zeros(n, dtype=float)
    for i in range(n):
        start = max(0, i - p + 1)
        window = arr[start : i + 1]
        if len(window) < 2:
            out[i] = 0.0
            continue
        mu = float(np.mean(window))
        sd = float(np.std(window, ddof=0))
        out[i] = (arr[i] - mu) / sd if sd > 1e-12 else 0.0
    return out


def rolling_vwap(
    highs: np.ndarray | list[float],
    lows: np.ndarray | list[float],
    closes: np.ndarray | list[float],
    volumes: np.ndarray | list[float],
    period: int = 20,
) -> np.ndarray:
    h = _to_float_array(highs)
    l = _to_float_array(lows)
    c = _to_float_array(closes)
    v = np.maximum(_to_float_array(volumes), 0.0)
    n = len(c)
    if n == 0:
        return np.array([], dtype=float)
    tp = (h + l + c) / 3.0
    p = max(1, int(period))
    out = np.empty(n, dtype=float)
    for i in range(n):
        start = max(0, i - p + 1)
        vw = v[start : i + 1]
        pw = tp[start : i + 1]
        denom = float(np.sum(vw))
        out[i] = float(np.sum(pw * vw) / denom) if denom > 1e-12 else float(np.mean(pw))
    return out


def realized_volatility(
    closes: np.ndarray | list[float],
    period: int = 20,
    periods_per_year: float = 252.0 * 24.0,
) -> np.ndarray:
    c = _to_float_array(closes)
    n = len(c)
    if n < 2:
        return np.zeros(n, dtype=float)
    safe_c = np.maximum(c, 1e-12)
    log_ret = np.diff(np.log(safe_c))
    p = max(2, int(period))
    out = np.zeros(n, dtype=float)
    ann = float(np.sqrt(periods_per_year))
    for i in range(1, n):
        start = max(0, i - p)
        window = log_ret[start:i]
        if len(window) < 2:
            out[i] = float(abs(window[-1]) * ann) if len(window) else 0.0
        else:
            out[i] = float(np.std(window, ddof=1) * ann)
    out[0] = out[1] if n > 1 else 0.0
    return out


def adx_proxy(
    highs: np.ndarray | list[float],
    lows: np.ndarray | list[float],
    closes: np.ndarray | list[float],
    period: int = 14,
) -> np.ndarray:
    h = _to_float_array(highs)
    l = _to_float_array(lows)
    c = _to_float_array(closes)
    n = len(c)
    if n < 2:
        return np.zeros(n, dtype=float)
    up_move = np.zeros(n, dtype=float)
    dn_move = np.zeros(n, dtype=float)
    up_move[1:] = h[1:] - h[:-1]
    dn_move[1:] = l[:-1] - l[1:]
    plus_dm = np.where((up_move > dn_move) & (up_move > 0.0), up_move, 0.0)
    minus_dm = np.where((dn_move > up_move) & (dn_move > 0.0), dn_move, 0.0)
    atr_vals = np.maximum(atr(h, l, c, period), 1e-12)
    plus_di = 100.0 * ema(plus_dm, period) / atr_vals
    minus_di = 100.0 * ema(minus_dm, period) / atr_vals
    denom = np.maximum(plus_di + minus_di, 1e-12)
    dx = 100.0 * np.abs(plus_di - minus_di) / denom
    return ema(dx, period)


def ols_hedge_ratio(
    y: np.ndarray | list[float],
    x: np.ndarray | list[float],
) -> tuple[float, float, np.ndarray]:
    """Ordinary least squares y = alpha + beta * x; returns (beta, alpha, spread)."""
    ya = _to_float_array(y)
    xa = _to_float_array(x)
    n = min(len(ya), len(xa))
    if n < 2:
        return 1.0, 0.0, ya - xa
    ya = ya[-n:]
    xa = xa[-n:]
    x_mean = float(np.mean(xa))
    y_mean = float(np.mean(ya))
    dx = xa - x_mean
    denom = float(np.dot(dx, dx))
    if denom <= 1e-12:
        beta = 1.0
    else:
        beta = float(np.dot(dx, ya - y_mean) / denom)
    alpha = y_mean - beta * x_mean
    spread = ya - (alpha + beta * xa)
    return beta, alpha, spread


def supertrend(
    highs: np.ndarray | list[float],
    lows: np.ndarray | list[float],
    closes: np.ndarray | list[float],
    period: int = 10,
    multiplier: float = 3.0,
) -> tuple[np.ndarray, np.ndarray]:
    """Wilder-ATR SuperTrend indicator returning (supertrend_line, direction: +1 bull / -1 bear)."""
    h = _to_float_array(highs)
    l = _to_float_array(lows)
    c = _to_float_array(closes)
    n = len(c)
    if n == 0:
        return np.array([], dtype=float), np.array([], dtype=float)
    hl2 = (h + l) / 2.0
    atr_vals = np.maximum(atr(h, l, c, period), 1e-12)
    upper_basic = hl2 + float(multiplier) * atr_vals
    lower_basic = hl2 - float(multiplier) * atr_vals

    upper_final = np.copy(upper_basic)
    lower_final = np.copy(lower_basic)
    direction = np.ones(n, dtype=float)
    st_line = np.empty(n, dtype=float)
    if c[0] < hl2[0]:
        direction[0] = -1.0
    st_line[0] = lower_final[0] if direction[0] > 0 else upper_final[0]

    for i in range(1, n):
        if upper_basic[i] < upper_final[i - 1] or c[i - 1] > upper_final[i - 1]:
            upper_final[i] = upper_basic[i]
        else:
            upper_final[i] = upper_final[i - 1]

        if lower_basic[i] > lower_final[i - 1] or c[i - 1] < lower_final[i - 1]:
            lower_final[i] = lower_basic[i]
        else:
            lower_final[i] = lower_final[i - 1]

        prev_dir = direction[i - 1]
        if prev_dir > 0 and c[i] < lower_final[i]:
            direction[i] = -1.0
        elif prev_dir < 0 and c[i] > upper_final[i]:
            direction[i] = 1.0
        else:
            direction[i] = prev_dir

        st_line[i] = lower_final[i] if direction[i] > 0 else upper_final[i]

    return st_line, direction


def keltner_channels(
    highs: np.ndarray | list[float],
    lows: np.ndarray | list[float],
    closes: np.ndarray | list[float],
    ema_period: int = 20,
    atr_period: int = 14,
    mult: float = 1.5,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Keltner Channels (upper, mid_ema, lower)."""
    h = _to_float_array(highs)
    l = _to_float_array(lows)
    c = _to_float_array(closes)
    mid = ema(c, ema_period)
    atr_vals = np.maximum(atr(h, l, c, atr_period), 1e-12)
    upper = mid + float(mult) * atr_vals
    lower = mid - float(mult) * atr_vals
    return upper, mid, lower


def chaikin_money_flow(
    highs: np.ndarray | list[float],
    lows: np.ndarray | list[float],
    closes: np.ndarray | list[float],
    volumes: np.ndarray | list[float],
    period: int = 20,
) -> np.ndarray:
    """Chaikin Money Flow bounded in [-1, 1] measuring volume-weighted accumulation/distribution."""
    h = _to_float_array(highs)
    l = _to_float_array(lows)
    c = _to_float_array(closes)
    v = np.maximum(_to_float_array(volumes), 0.0)
    n = len(c)
    if n == 0:
        return np.array([], dtype=float)
    span = np.maximum(h - l, 1e-12)
    mfm = ((c - l) - (h - c)) / span
    mfv = mfm * v
    p = max(1, int(period))
    out = np.zeros(n, dtype=float)
    c_mfv = np.cumsum(mfv, dtype=float)
    c_vol = np.cumsum(v, dtype=float)
    for i in range(n):
        start = max(0, i - p + 1)
        sum_mfv = c_mfv[i] - (c_mfv[start - 1] if start > 0 else 0.0)
        sum_vol = c_vol[i] - (c_vol[start - 1] if start > 0 else 0.0)
        if sum_vol > 1e-12:
            out[i] = float(np.clip(sum_mfv / sum_vol, -1.0, 1.0))
        else:
            out[i] = 0.0
    return out

