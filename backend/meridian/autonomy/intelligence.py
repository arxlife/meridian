"""Multi-timeframe trend analysis, macro regime, relative strength, correlation guard, pyramiding, and AI catalyst advisor."""

from __future__ import annotations

import json
import math
import re
import time
from typing import Any, Optional

import numpy as np

from meridian.ai.router import AIHarnessRouter
from meridian.market_data import infer_asset_class
from meridian.models import AIRequest, AssetClass, Bar, Position
from meridian.quant.indicators import adx_proxy, atr, ema
from meridian.risk.asset_rules import round_price_for_asset

HIGHER_TF_MAP: dict[str, str] = {
    "1m": "15m",
    "5m": "1h",
    "15m": "4h",
    "1h": "4h",
    "4h": "1d",
    "1d": "1d",
}


def higher_timeframe_for(tf: str) -> str:
    """Return the higher confirmation timeframe for a given base chart timeframe."""
    norm = (tf or "1h").strip().lower()
    return HIGHER_TF_MAP.get(norm, "4h")


def _lookup_bars(bars_by_symbol: dict[str, list[Bar]], symbol: str) -> list[Bar]:
    if not bars_by_symbol:
        return []
    if symbol in bars_by_symbol:
        return bars_by_symbol[symbol]
    up = symbol.upper()
    if up in bars_by_symbol:
        return bars_by_symbol[up]
    for k, v in bars_by_symbol.items():
        if k.upper() == up:
            return v
    return []


def analyze_mtf_context(
    symbol: str,
    bars: list[Bar],
    htf_bars: list[Bar],
    htf_tf: str,
) -> dict[str, Any]:
    """Analyze higher-timeframe EMA(20/50), ADX(14), and 5-bar EMA(20) slope for trend alignment."""
    if not htf_bars or len(htf_bars) < 25:
        return {
            "htf_timeframe": htf_tf,
            "htf_trend": "neutral",
            "htf_adx": 0.0,
            "htf_ema_slope_pct": 0.0,
            "aligned_long": False,
            "aligned_short": False,
        }

    highs = np.array([b.high for b in htf_bars], dtype=float)
    lows = np.array([b.low for b in htf_bars], dtype=float)
    closes = np.array([b.close for b in htf_bars], dtype=float)

    ema20 = ema(closes, 20)
    ema50 = ema(closes, 50)
    adx_vals = adx_proxy(highs, lows, closes, 14)

    cur_px = float(closes[-1])
    cur_e20 = float(ema20[-1])
    cur_e50 = float(ema50[-1])
    cur_adx = float(adx_vals[-1]) if len(adx_vals) else 0.0

    lookback = min(5, len(ema20) - 1)
    prev_e20 = float(ema20[-1 - lookback]) if lookback > 0 else cur_e20
    slope_pct = ((cur_e20 - prev_e20) / max(abs(prev_e20), 1e-9)) * 100.0

    bull_cond = (cur_px > cur_e20 and cur_e20 > cur_e50 and slope_pct > 0.0) or (
        cur_px > cur_e50 and cur_e20 > cur_e50 and cur_adx >= 20.0 and slope_pct >= -0.02
    )
    bear_cond = (cur_px < cur_e20 and cur_e20 < cur_e50 and slope_pct < 0.0) or (
        cur_px < cur_e50 and cur_e20 < cur_e50 and cur_adx >= 20.0 and slope_pct <= 0.02
    )
    meaningful_move = (cur_adx >= 15.0) or (abs(slope_pct) >= 0.03)

    if bull_cond and not bear_cond and meaningful_move:
        htf_trend = "bullish"
    elif bear_cond and not bull_cond and meaningful_move:
        htf_trend = "bearish"
    else:
        htf_trend = "neutral"

    return {
        "htf_timeframe": htf_tf,
        "htf_trend": htf_trend,
        "htf_adx": round(cur_adx, 2),
        "htf_ema_slope_pct": round(slope_pct, 4),
        "aligned_long": htf_trend == "bullish",
        "aligned_short": htf_trend == "bearish",
    }


def compute_macro_regime(
    bars_by_symbol: dict[str, list[Bar]],
    asset_class: AssetClass | str = "equity",
) -> dict[str, Any]:
    """Compute cross-market anchor trend, breadth (% above EMA-20), ADX, and volatility regime."""
    ac_str = str(getattr(asset_class, "value", asset_class) or "equity").strip().lower()
    if ac_str == AssetClass.CRYPTO.value:
        anchor_syms: tuple[str, ...] = ("BTC-USD", "ETH-USD")
    else:
        anchor_syms = ("SPY", "QQQ")

    upper_map: dict[str, list[Bar]] = {
        k.upper(): v for k, v in bars_by_symbol.items() if v and len(v) >= 5
    }

    anchors: dict[str, dict[str, Any]] = {}
    for anc in anchor_syms:
        anc_bars = upper_map.get(anc)
        if not anc_bars or len(anc_bars) < 10:
            continue
        highs = np.array([b.high for b in anc_bars], dtype=float)
        lows = np.array([b.low for b in anc_bars], dtype=float)
        closes = np.array([b.close for b in anc_bars], dtype=float)

        e20 = ema(closes, 20)
        e50 = ema(closes, 50)
        adx_vals = adx_proxy(highs, lows, closes, 14)

        cur_px = float(closes[-1])
        cur_e20 = float(e20[-1])
        cur_e50 = float(e50[-1])
        cur_adx = float(adx_vals[-1]) if len(adx_vals) else 0.0
        above_ema20 = cur_px > cur_e20

        ref_idx = max(0, len(closes) - 21)
        ret_20_pct = ((cur_px / max(float(closes[ref_idx]), 1e-9)) - 1.0) * 100.0

        short_atr = atr(highs, lows, closes, 10)
        long_win = min(40, max(14, len(anc_bars) - 1))
        long_atr = atr(highs, lows, closes, long_win)
        s_atr = float(short_atr[-1]) if len(short_atr) else 0.0
        l_atr = (
            float(np.mean(long_atr[-min(30, len(long_atr)) :]))
            if len(long_atr)
            else s_atr
        )
        vol_ratio = (s_atr / l_atr) if l_atr > 1e-9 else 1.0

        if cur_px > cur_e20 and cur_e20 >= cur_e50:
            anc_trend = "bullish"
        elif cur_px < cur_e20 and cur_e20 <= cur_e50:
            anc_trend = "bearish"
        else:
            anc_trend = "neutral"

        anchors[anc] = {
            "price": round(cur_px, 4),
            "ema20": round(cur_e20, 4),
            "ema50": round(cur_e50, 4),
            "adx": round(cur_adx, 2),
            "above_ema20": above_ema20,
            "ret_20_pct": round(ret_20_pct, 3),
            "vol_ratio": round(vol_ratio, 3),
            "trend": anc_trend,
        }

    # Matching symbols for breadth (% trading above EMA-20)
    if ac_str == AssetClass.CRYPTO.value:
        matching = [s for s in upper_map if infer_asset_class(s) == AssetClass.CRYPTO]
    elif ac_str in {AssetClass.EQUITY.value, AssetClass.OPTIONS.value}:
        matching = [s for s in upper_map if infer_asset_class(s) == AssetClass.EQUITY]
    elif ac_str == AssetClass.FUTURES.value:
        matching = [s for s in upper_map if infer_asset_class(s) == AssetClass.FUTURES]
        if not matching:
            matching = [s for s in upper_map if infer_asset_class(s) == AssetClass.EQUITY]
    else:
        matching = [s for s in upper_map if infer_asset_class(s).value == ac_str]
        if not matching:
            matching = list(upper_map.keys())

    above_count = 0
    for sym in matching:
        sym_bars = upper_map[sym]
        closes = np.array([b.close for b in sym_bars], dtype=float)
        e20 = ema(closes, 20)
        if float(closes[-1]) > float(e20[-1]):
            above_count += 1

    breadth_pct = round((above_count / len(matching)) * 100.0, 2) if matching else 0.0
    anchor_adx = (
        round(float(np.mean([a["adx"] for a in anchors.values()])), 2)
        if anchors
        else 0.0
    )
    avg_vol_ratio = (
        float(np.mean([a["vol_ratio"] for a in anchors.values()]))
        if anchors
        else 1.0
    )

    if avg_vol_ratio >= 1.55:
        vol_regime = "high_vol"
    elif avg_vol_ratio <= 0.75:
        vol_regime = "low_vol"
    else:
        vol_regime = "normal"

    if not matching and not anchors:
        bias = "neutral"
    elif anchors:
        anc_above = sum(1 for a in anchors.values() if a["above_ema20"])
        anc_bull = sum(1 for a in anchors.values() if a["trend"] == "bullish")
        anc_bear = sum(1 for a in anchors.values() if a["trend"] == "bearish")
        n_anc = len(anchors)

        if (
            (anc_above == n_anc and breadth_pct >= 55.0)
            or (anc_bull >= 1 and anc_bear == 0 and breadth_pct >= 60.0)
            or (breadth_pct >= 70.0 and anc_above >= n_anc / 2.0)
        ):
            bias = "bullish"
        elif (
            (anc_above == 0 and breadth_pct <= 45.0)
            or (anc_bear >= 1 and anc_bull == 0 and breadth_pct <= 40.0)
            or (breadth_pct <= 30.0 and anc_above <= n_anc / 2.0)
        ):
            bias = "bearish"
        else:
            bias = "neutral"
    else:
        if breadth_pct >= 65.0:
            bias = "bullish"
        elif breadth_pct <= 35.0:
            bias = "bearish"
        else:
            bias = "neutral"

    return {
        "bias": bias,
        "breadth_pct": breadth_pct,
        "anchor_adx": anchor_adx,
        "vol_regime": vol_regime,
        "anchors": anchors,
    }


def rank_relative_strength(
    bars_by_symbol: dict[str, list[Bar]],
    symbols: list[str],
) -> dict[str, dict[str, Any]]:
    """Rank symbols by 20-bar risk-adjusted momentum (ret_20 / max(realized_vol, 1e-4))."""
    if not symbols:
        return {}

    unique_syms = list(dict.fromkeys(symbols))
    raw_metrics: dict[str, tuple[float, float]] = {}

    for sym in unique_syms:
        sym_bars = _lookup_bars(bars_by_symbol, sym)
        if len(sym_bars) < 2:
            raw_metrics[sym] = (0.0, 0.0)
            continue

        closes = np.array([b.close for b in sym_bars], dtype=float)
        win = min(len(closes), 21)
        sub = np.maximum(closes[-win:], 1e-12)
        ret_20 = (float(sub[-1]) / float(sub[0])) - 1.0

        log_rets = np.diff(np.log(sub))
        if len(log_rets) >= 2:
            realized_vol = float(np.std(log_rets, ddof=1) * math.sqrt(len(log_rets)))
        elif len(log_rets) == 1:
            realized_vol = float(abs(log_rets[0]))
        else:
            realized_vol = 0.0

        rs_score = ret_20 / max(realized_vol, 1e-4)
        raw_metrics[sym] = (ret_20, rs_score)

    n = len(unique_syms)
    ordered = sorted(unique_syms, key=lambda s: raw_metrics[s][1])

    # Average rank on ties so equal RS scores receive identical rs_rank in [0.0, 1.0]
    ranks: dict[str, float] = {}
    if n == 1:
        ranks[unique_syms[0]] = 0.5
    else:
        i = 0
        while i < n:
            j = i
            score_i = raw_metrics[ordered[i]][1]
            while j + 1 < n and abs(raw_metrics[ordered[j + 1]][1] - score_i) <= 1e-12:
                j += 1
            avg_pos = 0.5 * (i + j)
            pct_rank = avg_pos / float(n - 1)
            for k in range(i, j + 1):
                ranks[ordered[k]] = pct_rank
            i = j + 1

    out: dict[str, dict[str, Any]] = {}
    for sym in unique_syms:
        ret_20, rs_score = raw_metrics[sym]
        out[sym] = {
            "rs_rank": round(float(ranks[sym]), 4),
            "ret_20_pct": round(ret_20 * 100.0, 3),
            "rs_score": round(rs_score, 4),
        }
    return out


def evaluate_mtf_macro_alignment(
    side: str,
    mtf_info: dict[str, Any],
    macro_info: dict[str, Any],
    enabled: bool = True,
    strict: bool = False,
) -> dict[str, Any]:
    """Evaluate signal weight multiplier and strict HTF veto against MTF and macro regime."""
    if not enabled:
        return {"allowed": True, "weight": 1.0, "detail": "MTF/macro alignment disabled"}

    s_norm = str(getattr(side, "value", side) or "").strip().lower()
    if s_norm not in {"buy", "long", "sell", "short"}:
        return {"allowed": True, "weight": 1.0, "detail": "Neutral side"}
    is_long = s_norm in {"buy", "long"}

    htf_trend = str(mtf_info.get("htf_trend", "neutral")).strip().lower()
    htf_adx = float(mtf_info.get("htf_adx", 0.0) or 0.0)
    htf_tf = str(mtf_info.get("htf_timeframe", "4h"))

    if htf_trend == "neutral" and "htf_trend" not in mtf_info:
        if is_long and mtf_info.get("aligned_long") is True:
            htf_trend = "bullish"
        elif not is_long and mtf_info.get("aligned_short") is True:
            htf_trend = "bearish"

    htf_aligned = (is_long and htf_trend == "bullish") or (not is_long and htf_trend == "bearish")
    htf_opposing = (is_long and htf_trend == "bearish") or (not is_long and htf_trend == "bullish")

    macro_bias = str(macro_info.get("bias", "neutral")).strip().lower()
    macro_adx = float(macro_info.get("anchor_adx", 0.0) or 0.0)
    breadth_pct = float(macro_info.get("breadth_pct", 50.0) or 50.0)
    macro_aligned = (is_long and macro_bias == "bullish") or (not is_long and macro_bias == "bearish")
    macro_opposing = (is_long and macro_bias == "bearish") or (not is_long and macro_bias == "bullish")
    strong_macro = (
        macro_adx >= 20.0
        or breadth_pct >= 65.0
        or breadth_pct <= 35.0
        or ("anchor_adx" not in macro_info and "breadth_pct" not in macro_info)
    )

    if strict and htf_opposing and htf_adx >= 25.0:
        return {
            "allowed": False,
            "weight": 0.78,
            "detail": (
                f"Strict MTF veto: {s_norm.upper()} opposes {htf_tf} {htf_trend} trend "
                f"(ADX {htf_adx:.1f} >= 25.0)"
            ),
        }

    if htf_aligned and macro_aligned:
        weight = 1.12
        detail = f"Aligned with {htf_tf} {htf_trend} and {macro_bias} macro"
    elif htf_aligned and macro_opposing:
        weight = 0.94
        detail = f"Aligned with {htf_tf} {htf_trend}, opposing {macro_bias} macro"
    elif htf_aligned:
        weight = 1.06
        detail = f"Aligned with {htf_tf} {htf_trend} (macro neutral)"
    elif htf_opposing and macro_opposing:
        weight = 0.75
        detail = f"Opposes {htf_tf} {htf_trend} (ADX {htf_adx:.1f}) and {macro_bias} macro"
    elif htf_opposing:
        weight = 0.78
        detail = f"Opposes {htf_tf} {htf_trend} (ADX {htf_adx:.1f})"
    elif macro_opposing:
        weight = 0.85 if strong_macro else 0.90
        detail = f"Opposes {macro_bias} macro bias (breadth {breadth_pct:.0f}%)"
    elif macro_aligned:
        weight = 1.05
        detail = f"Aligned with {macro_bias} macro ({htf_tf} neutral)"
    else:
        weight = 1.0
        detail = f"Neutral MTF ({htf_tf}) and macro"

    return {
        "allowed": True,
        "weight": round(weight, 4),
        "detail": detail,
    }


def _symbol_log_returns(bars: list[Bar]) -> tuple[list[str], list[float], dict[str, float]]:
    if len(bars) < 2:
        return [], [], {}
    ts_list: list[str] = []
    rets: list[float] = []
    ret_map: dict[str, float] = {}
    for i in range(1, len(bars)):
        prev_c = max(float(bars[i - 1].close), 1e-12)
        cur_c = max(float(bars[i].close), 1e-12)
        lr = math.log(cur_c / prev_c)
        ts = str(bars[i].timestamp)
        ts_list.append(ts)
        rets.append(lr)
        ret_map[ts] = lr
    return ts_list, rets, ret_map


def _pairwise_corr_from_series(
    series_a: tuple[list[str], list[float], dict[str, float]],
    series_b: tuple[list[str], list[float], dict[str, float]],
    window: int = 60,
) -> tuple[float, int]:
    ts_a, rets_a, map_a = series_a
    _, rets_b, map_b = series_b

    common_ts = [ts for ts in ts_a if ts in map_b]
    if len(common_ts) >= 12:
        use_ts = common_ts[-max(12, int(window)) :]
        ra = np.array([map_a[ts] for ts in use_ts], dtype=float)
        rb = np.array([map_b[ts] for ts in use_ts], dtype=float)
    else:
        n = min(max(12, int(window)), len(rets_a), len(rets_b))
        if n < 12:
            return 0.0, n
        ra = np.array(rets_a[-n:], dtype=float)
        rb = np.array(rets_b[-n:], dtype=float)

    overlap_len = len(ra)
    if overlap_len < 12:
        return 0.0, overlap_len

    std_a = float(np.std(ra, ddof=1))
    std_b = float(np.std(rb, ddof=1))
    if std_a <= 1e-12 or std_b <= 1e-12:
        return 0.0, overlap_len

    corr = float(np.corrcoef(ra, rb)[0, 1])
    if not math.isfinite(corr):
        return 0.0, overlap_len
    corr = max(-1.0, min(1.0, corr))
    return round(corr, 4), overlap_len


def compute_correlation_matrix(
    bars_by_symbol: dict[str, list[Bar]],
    symbols: list[str],
    window: int = 60,
) -> dict[str, Any]:
    """Compute pairwise Pearson log-return correlation matrix and highlight |corr| >= 0.70 pairs."""
    syms = list(dict.fromkeys(symbols))
    n = len(syms)
    if n == 0:
        return {"symbols": [], "matrix": [], "high_pairs": []}

    series_cache = {s: _symbol_log_returns(_lookup_bars(bars_by_symbol, s)) for s in syms}
    matrix: list[list[float]] = [[1.0 if i == j else 0.0 for j in range(n)] for i in range(n)]
    high_pairs: list[dict[str, Any]] = []

    for i in range(n):
        for j in range(i + 1, n):
            corr, overlap = _pairwise_corr_from_series(series_cache[syms[i]], series_cache[syms[j]], window=window)
            matrix[i][j] = corr
            matrix[j][i] = corr
            if overlap >= 12 and abs(corr) >= 0.70:
                high_pairs.append({"sym_a": syms[i], "sym_b": syms[j], "corr": corr})

    high_pairs.sort(key=lambda p: abs(float(p["corr"])), reverse=True)
    return {
        "symbols": syms,
        "matrix": matrix,
        "high_pairs": high_pairs,
    }


def _position_open_risk_usd(pos: Position) -> float:
    qty = max(0.0, float(pos.qty))
    mult = max(1e-6, float(pos.contract_multiplier))
    entry = float(pos.avg_entry_price)
    if pos.stop_loss is not None:
        sl = float(pos.stop_loss)
        if str(pos.side).lower() in {"long", "buy"} and sl < entry:
            return (entry - sl) * qty * mult
        if str(pos.side).lower() in {"short", "sell"} and sl > entry:
            return (sl - entry) * qty * mult
        return 0.0
    if pos.initial_risk_per_unit is not None and float(pos.initial_risk_per_unit) > 0.0:
        return float(pos.initial_risk_per_unit) * qty * mult
    return 0.0


def check_correlation_guard(
    candidate_symbol: str,
    candidate_side: str,
    candidate_risk_usd: float,
    open_positions: list[Position],
    bars_by_symbol: dict[str, list[Bar]],
    equity: float,
    max_pairwise_corr: float = 0.80,
    max_correlated_positions: int = 2,
    max_portfolio_heat_pct: float = 0.045,
) -> dict[str, Any]:
    """Guard against concentrated directional correlation and correlation-adjusted heat sqrt(r^T Sigma r)."""
    cand_risk = max(0.0, float(candidate_risk_usd))
    if not open_positions:
        return {
            "allowed": True,
            "max_corr": 0.0,
            "high_corr_count": 0,
            "corr_adjusted_heat_usd": round(cand_risk, 2),
            "pairs": [],
            "reason": "ok",
        }

    cs = str(getattr(candidate_side, "value", candidate_side) or "buy").strip().lower()
    cand_sign = 1.0 if cs in {"buy", "long"} else -1.0
    cand_sym = candidate_symbol.upper()

    series_cache: dict[str, tuple[list[str], list[float], dict[str, float]]] = {}

    def _get_series(sym: str) -> tuple[list[str], list[float], dict[str, float]]:
        up = sym.upper()
        if up not in series_cache:
            series_cache[up] = _symbol_log_returns(_lookup_bars(bars_by_symbol, up))
        return series_cache[up]

    cand_series = _get_series(cand_sym)
    pairs: list[dict[str, Any]] = []
    valid_signed_corrs: list[float] = []
    high_corr_count = 0
    has_overlap = False

    # Build portfolio nodes: open positions + candidate
    nodes: list[tuple[str, float, float]] = []
    for pos in open_positions:
        pos_sym = pos.symbol.upper()
        pos_sign = 1.0 if str(pos.side).lower() in {"long", "buy"} else -1.0
        pos_risk = _position_open_risk_usd(pos)
        nodes.append((pos_sym, pos_sign, pos_risk))

        if pos_sym == cand_sym:
            raw_corr = 1.0 if len(cand_series[1]) >= 12 else 0.0
            overlap = len(cand_series[1])
        else:
            raw_corr, overlap = _pairwise_corr_from_series(cand_series, _get_series(pos_sym), window=60)

        signed_corr = round(raw_corr * cand_sign * pos_sign, 4)
        if overlap >= 12:
            has_overlap = True
            valid_signed_corrs.append(signed_corr)
            if signed_corr >= max_pairwise_corr:
                high_corr_count += 1

        pairs.append(
            {
                "symbol": pos.symbol,
                "side": pos.side,
                "raw_corr": raw_corr,
                "signed_corr": signed_corr,
                "overlap_bars": overlap,
                "risk_usd": round(pos_risk, 2),
            }
        )

    nodes.append((cand_sym, cand_sign, cand_risk))
    m = len(nodes)
    r_vec = np.array([n[2] for n in nodes], dtype=float)
    sigma = np.eye(m, dtype=float)
    for i in range(m):
        sym_i, sign_i, _ = nodes[i]
        for j in range(i + 1, m):
            sym_j, sign_j, _ = nodes[j]
            if sym_i == sym_j:
                c_ij = 1.0 if len(_get_series(sym_i)[1]) >= 12 else 0.0
            else:
                c_ij, ov = _pairwise_corr_from_series(_get_series(sym_i), _get_series(sym_j), window=60)
                if ov < 12:
                    c_ij = 0.0
            signed_ij = max(-1.0, min(1.0, c_ij * sign_i * sign_j))
            sigma[i, j] = signed_ij
            sigma[j, i] = signed_ij

    quad_var = max(0.0, float(r_vec @ sigma @ r_vec))
    corr_adjusted_heat_usd = round(math.sqrt(quad_var), 2)
    max_signed_corr = round(max(valid_signed_corrs), 4) if valid_signed_corrs else 0.0

    heat_cap_usd = max(0.0, float(equity)) * float(max_portfolio_heat_pct) * 1.15
    blocked_count = high_corr_count >= max_correlated_positions
    blocked_heat = (
        float(equity) > 0.0
        and corr_adjusted_heat_usd > heat_cap_usd
        and max_signed_corr >= float(max_pairwise_corr) * 0.85
    )

    blocked = bool(open_positions) and has_overlap and (blocked_count or blocked_heat)
    if blocked_count and has_overlap:
        reason = (
            f"Correlation guard: {high_corr_count} open positions have signed correlation "
            f">= {max_pairwise_corr:.2f} with {cand_sym} ({cs})"
        )
    elif blocked_heat and has_overlap:
        reason = (
            f"Correlation-adjusted heat ${corr_adjusted_heat_usd:,.2f} exceeds "
            f"${heat_cap_usd:,.2f} (max signed corr {max_signed_corr:.2f})"
        )
    else:
        reason = "ok"

    return {
        "allowed": not blocked,
        "max_corr": max_signed_corr,
        "high_corr_count": high_corr_count,
        "corr_adjusted_heat_usd": corr_adjusted_heat_usd,
        "pairs": pairs,
        "reason": reason,
    }


def evaluate_pyramid_opportunity(
    position: Position,
    current_price: float,
    current_atr: float,
    desired_side: str,
    max_pyramid_adds: int = 1,
    scale_factor: float = 0.50,
) -> dict[str, Any]:
    """Allow risk-free same-side pyramiding only after breakeven lock and >= +1.0R unrealized progress."""
    pos_side = str(position.side).strip().lower()
    des = str(getattr(desired_side, "value", desired_side) or "").strip().lower()
    same_side = (pos_side == "long" and des in {"buy", "long"}) or (
        pos_side == "short" and des in {"sell", "short"}
    )

    entry = float(position.avg_entry_price)
    px = float(current_price)
    init_risk = position.initial_risk_per_unit
    if init_risk is None or float(init_risk) <= 0.0:
        init_risk = max(float(current_atr) * 2.0, entry * 0.005, 1e-9)
    else:
        init_risk = float(init_risk)

    open_r = ((px - entry) if pos_side == "long" else (entry - px)) / max(init_risk, 1e-9)
    pyramid_count = int(getattr(position, "pyramid_count", 0) or 0)

    if not same_side:
        return {
            "allowed": False,
            "scale_factor": 0.0,
            "new_stop_loss": position.stop_loss,
            "open_r": round(open_r, 3),
            "reason": f"Desired side '{des}' opposes open {pos_side} position",
        }

    if pyramid_count >= int(max_pyramid_adds):
        return {
            "allowed": False,
            "scale_factor": 0.0,
            "new_stop_loss": position.stop_loss,
            "open_r": round(open_r, 3),
            "reason": f"Max pyramid adds reached ({pyramid_count}/{max_pyramid_adds})",
        }

    if not bool(position.breakeven_activated):
        return {
            "allowed": False,
            "scale_factor": 0.0,
            "new_stop_loss": position.stop_loss,
            "open_r": round(open_r, 3),
            "reason": "Breakeven stop lock not yet activated",
        }

    if position.stop_loss is None:
        return {
            "allowed": False,
            "scale_factor": 0.0,
            "new_stop_loss": None,
            "open_r": round(open_r, 3),
            "reason": "Position has no protective stop-loss",
        }

    sl = float(position.stop_loss)
    stop_locked = (sl >= entry - 1e-9) if pos_side == "long" else (sl <= entry + 1e-9)
    if not stop_locked:
        return {
            "allowed": False,
            "scale_factor": 0.0,
            "new_stop_loss": position.stop_loss,
            "open_r": round(open_r, 3),
            "reason": f"Stop-loss ({sl}) not locked at/past avg_entry_price ({entry})",
        }

    if open_r < 1.0:
        return {
            "allowed": False,
            "scale_factor": 0.0,
            "new_stop_loss": position.stop_loss,
            "open_r": round(open_r, 3),
            "reason": f"Open profit {open_r:+.2f}R < +1.00R minimum for pyramiding",
        }

    safe_atr = max(float(current_atr), entry * 0.002)
    if pos_side == "long":
        trail_sl = px - safe_atr * 1.5
        candidate_sl = max(sl, entry + init_risk * 0.20, trail_sl)
        if candidate_sl >= px:
            candidate_sl = max(sl, px - safe_atr * 0.5)
        new_sl = max(sl, round_price_for_asset(position.symbol, position.asset_class, candidate_sl))
    else:
        trail_sl = px + safe_atr * 1.5
        candidate_sl = min(sl, entry - init_risk * 0.20, trail_sl)
        if candidate_sl <= px:
            candidate_sl = min(sl, px + safe_atr * 0.5)
        new_sl = min(sl, round_price_for_asset(position.symbol, position.asset_class, candidate_sl))

    return {
        "allowed": True,
        "scale_factor": float(scale_factor),
        "new_stop_loss": new_sl,
        "open_r": round(open_r, 3),
        "reason": f"Pyramid approved at {open_r:+.2f}R (add {pyramid_count + 1}/{max_pyramid_adds})",
    }


class AICatalystVetoAdvisor:
    """TTL-cached AI news catalyst risk reviewer that fails open on errors or missing harnesses."""

    def __init__(self, ai_router: AIHarnessRouter, ttl_seconds: float = 1800.0) -> None:
        self.ai_router = ai_router
        self.ttl_seconds = max(0.0, float(ttl_seconds))
        self._cache: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}

    def _has_available_harness(self) -> bool:
        if self.ai_router is None:
            return False
        if not hasattr(self.ai_router, "list_harnesses"):
            return True
        try:
            harnesses = self.ai_router.list_harnesses()
        except Exception:
            return False
        if not harnesses:
            return False
        for h in harnesses:
            avail = bool(h.get("available") or h.get("healthy"))
            if not avail:
                continue
            if h.get("harness_id") == "lm_studio" and not h.get("default"):
                continue
            return True
        return False

    @staticmethod
    def _parse_json_response(content: str) -> dict[str, Any]:
        cleaned = re.sub(r"```(?:json)?|```", "", content or "").strip()
        try:
            parsed = json.loads(cleaned)
        except json.JSONDecodeError:
            match = re.search(r"\{.*\}", cleaned, re.DOTALL)
            if not match:
                raise
            parsed = json.loads(match.group(0))
        if not isinstance(parsed, dict):
            raise ValueError("AI response JSON must be an object")
        return parsed

    async def evaluate(
        self,
        symbol: str,
        side: str,
        headlines: list[str],
        enabled: bool = False,
    ) -> dict[str, Any]:
        if not enabled:
            return {
                "veto": False,
                "size_scale": 1.0,
                "reason": "AI catalyst veto disabled",
                "cached": False,
            }
        clean_headlines = [str(h).strip() for h in (headlines or []) if str(h).strip()]
        if not clean_headlines:
            return {
                "veto": False,
                "size_scale": 1.0,
                "reason": "No catalyst headlines provided",
                "cached": False,
            }

        sym_u = symbol.strip().upper()
        side_l = str(getattr(side, "value", side) or "buy").strip().lower()
        cache_key = (sym_u, side_l)
        now_mono = time.monotonic()

        cached_entry = self._cache.get(cache_key)
        if cached_entry is not None and (now_mono - cached_entry[0]) < self.ttl_seconds:
            return {**cached_entry[1], "cached": True}

        if not self._has_available_harness():
            return {
                "veto": False,
                "size_scale": 1.0,
                "reason": "No healthy/available AI harness",
                "cached": False,
            }

        bullet_lines = "\n".join(f"- {h}" for h in clean_headlines[:8])
        prompt = (
            f"Evaluate whether recent headlines create extreme binary or adverse catalyst risk for a "
            f"{side_l.upper()} entry on {sym_u}.\n"
            f"Headlines:\n{bullet_lines}\n\n"
            f'Respond ONLY with valid JSON: {{"veto": false, "size_scale": 1.0, "reason": "short explanation"}}'
        )
        req = AIRequest(
            prompt=prompt,
            system_prompt=(
                "You are an institutional risk officer. Output strict JSON with keys veto (bool), "
                "size_scale (float in [0.5, 1.15]), and reason (string)."
            ),
            temperature=0.1,
            max_tokens=220,
            symbol=sym_u,
        )

        try:
            resp = await self.ai_router.complete(req)
            ok = bool(resp.get("ok") if isinstance(resp, dict) else getattr(resp, "ok", False))
            content = str(resp.get("content", "") if isinstance(resp, dict) else getattr(resp, "content", ""))
            err = resp.get("error") if isinstance(resp, dict) else getattr(resp, "error", None)
            if not ok or not content.strip():
                return {
                    "veto": False,
                    "size_scale": 1.0,
                    "reason": f"AI catalyst advisor failed open ({err or 'empty response'})",
                    "cached": False,
                }

            parsed = self._parse_json_response(content)
            veto = bool(parsed.get("veto", False))
            raw_scale = float(parsed.get("size_scale", 1.0))
            if not math.isfinite(raw_scale):
                raw_scale = 1.0
            size_scale = round(max(0.5, min(1.15, raw_scale)), 4)
            reason = str(parsed.get("reason") or "AI catalyst evaluation")[:300]

            result = {
                "veto": veto,
                "size_scale": size_scale,
                "reason": reason,
                "cached": False,
            }
            self._cache[cache_key] = (time.monotonic(), dict(result))
            return result
        except Exception as exc:
            return {
                "veto": False,
                "size_scale": 1.0,
                "reason": f"AI catalyst advisor fail-open: {exc}",
                "cached": False,
            }
