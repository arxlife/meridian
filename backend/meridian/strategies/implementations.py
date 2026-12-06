"""Ten production quantitative strategies and StrategyRegistry."""

from __future__ import annotations

import math
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

import numpy as np

from meridian.db import Database
from meridian.models import AssetClass, Bar, OptionType, SignalAction, StrategyInfo, StrategySignal
from meridian.quant.black_scholes import price_and_greeks
from meridian.quant.indicators import (
    adx_proxy,
    atr,
    bollinger_bands,
    chaikin_money_flow,
    donchian_channels,
    ema,
    keltner_channels,
    macd,
    ols_hedge_ratio,
    realized_volatility,
    rolling_vwap,
    rsi,
    supertrend,
    zscore,
)
from meridian.strategies.base import Strategy


def _extract_arrays(bars: list[Bar]) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    opens = np.array([b.open for b in bars], dtype=float)
    highs = np.array([b.high for b in bars], dtype=float)
    lows = np.array([b.low for b in bars], dtype=float)
    closes = np.array([b.close for b in bars], dtype=float)
    volumes = np.array([b.volume for b in bars], dtype=float)
    return opens, highs, lows, closes, volumes


def _make_signal(
    strategy_id: str,
    symbol: str,
    action: SignalAction,
    confidence: float,
    price: float,
    atr_val: float,
    atr_sl_mult: float,
    atr_tp_mult: float,
    reason: str,
    timestamp: str,
    metadata: Optional[dict[str, Any]] = None,
) -> StrategySignal:
    sl: Optional[float] = None
    tp: Optional[float] = None
    safe_atr = max(atr_val, price * 0.002)
    if action == SignalAction.BUY:
        sl = round(max(0.0001, price - safe_atr * atr_sl_mult), 4)
        tp = round(price + safe_atr * atr_tp_mult, 4)
    elif action == SignalAction.SELL:
        sl = round(price + safe_atr * atr_sl_mult, 4)
        tp = round(max(0.0001, price - safe_atr * atr_tp_mult), 4)

    return StrategySignal(
        signal_id=f"sig-{uuid.uuid4().hex[:12]}",
        strategy_id=strategy_id,
        symbol=symbol,
        action=action,
        confidence=round(float(min(1.0, max(0.0, confidence))), 4),
        price=round(float(price), 4),
        stop_loss=sl,
        take_profit=tp,
        reason=reason,
        metadata=metadata or {},
        timestamp=timestamp,
    )


def _bar_ohlc(bar: Any) -> Optional[tuple[float, float, float, float]]:
    try:
        if isinstance(bar, dict):
            o = float(bar["open"])
            h = float(bar["high"])
            l = float(bar["low"])
            c = float(bar["close"])
        else:
            o = float(bar.open)
            h = float(bar.high)
            l = float(bar.low)
            c = float(bar.close)
        if not (math.isfinite(o) and math.isfinite(h) and math.isfinite(l) and math.isfinite(c)):
            return None
        if h <= 0.0 or l <= 0.0 or c <= 0.0 or h < l:
            return None
        return o, h, l, c
    except Exception:
        return None


def _infer_htf_trend(
    highs: np.ndarray,
    lows: np.ndarray,
    closes: np.ndarray,
) -> str:
    """Infer HTF trend when htf_bars >= 25 and htf_trend is omitted from context."""
    if len(closes) < 25:
        return "neutral"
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
        return "bullish"
    if bear_cond and not bull_cond and meaningful_move:
        return "bearish"
    return "neutral"


def _extract_mtf_context(
    context: Optional[dict[str, Any]],
    price: float,
    side: SignalAction | str,
) -> dict[str, Any]:
    """Safely extract higher-timeframe swings, supply/demand zones, HTF trend, macro regime, and RS rank."""
    side_norm = str(getattr(side, "value", side) or "hold").strip().lower()
    if side_norm == "long":
        side_norm = "buy"
    elif side_norm == "short":
        side_norm = "sell"

    default_out: dict[str, Any] = {
        "has_context": False,
        "side": side_norm,
        "htf_timeframe": "4h",
        "has_htf_bars": False,
        "htf_bars_count": 0,
        "htf_atr": 0.0,
        "htf_trend": "neutral",
        "htf_trend_explicit": False,
        "swing_low": None,
        "swing_high": None,
        "swing_lows": [],
        "swing_highs": [],
        "nearest_resistance": None,
        "nearest_support": None,
        "macro_bias": "neutral",
        "macro_vol_regime": "normal",
        "macro_breadth_pct": 50.0,
        "macro_adx": 0.0,
        "has_macro": False,
        "rs_rank": 0.5,
        "has_rs": False,
    }
    if not isinstance(context, dict) or not context or not math.isfinite(price) or price <= 0.0:
        return default_out

    htf_tf = str(context.get("htf_timeframe") or "4h").strip() or "4h"

    raw_htf = context.get("htf_bars")
    ohlc_rows: list[tuple[float, float, float, float]] = []
    if isinstance(raw_htf, (list, tuple)) and len(raw_htf) > 0:
        for b in raw_htf[-40:]:
            parsed = _bar_ohlc(b)
            if parsed is not None:
                ohlc_rows.append(parsed)

    has_htf_bars = len(ohlc_rows) >= 4
    htf_atr_val = 0.0
    swing_lows: list[float] = []
    swing_highs: list[float] = []
    supply_zones: list[float] = []
    demand_zones: list[float] = []
    inferred_trend = "neutral"

    if has_htf_bars:
        h_highs = np.array([r[1] for r in ohlc_rows], dtype=float)
        h_lows = np.array([r[2] for r in ohlc_rows], dtype=float)
        h_closes = np.array([r[3] for r in ohlc_rows], dtype=float)
        m = len(ohlc_rows)
        htf_atr_arr = atr(h_highs, h_lows, h_closes, min(14, max(2, m - 1)))
        raw_hatr = float(htf_atr_arr[-1]) if len(htf_atr_arr) else 0.0
        htf_atr_val = max(raw_hatr if math.isfinite(raw_hatr) else 0.0, price * 0.002)

        for i in range(m - 2, 0, -1):
            lo_i = float(h_lows[i])
            if lo_i <= h_lows[i - 1] and lo_i <= h_lows[i + 1] and (lo_i < h_lows[i - 1] or lo_i < h_lows[i + 1]):
                if lo_i < price:
                    swing_lows.append(lo_i)
                if lo_i <= price and (i <= m - 3 or float(np.max(h_highs[i + 1 :])) - lo_i >= 0.25 * htf_atr_val):
                    demand_zones.append(lo_i)

            hi_i = float(h_highs[i])
            if hi_i >= h_highs[i - 1] and hi_i >= h_highs[i + 1] and (hi_i > h_highs[i - 1] or hi_i > h_highs[i + 1]):
                if hi_i > price:
                    swing_highs.append(hi_i)
                if hi_i >= price and (i <= m - 3 or hi_i - float(np.min(h_lows[i + 1 :])) >= 0.25 * htf_atr_val):
                    supply_zones.append(hi_i)

        if m >= 6:
            hi0 = float(h_highs[0])
            if hi0 >= price and hi0 > h_highs[1] and (hi0 - float(np.min(h_lows[1:-1]))) >= 0.35 * htf_atr_val:
                if hi0 not in supply_zones:
                    supply_zones.append(hi0)
            lo0 = float(h_lows[0])
            if lo0 <= price and lo0 < h_lows[1] and (float(np.max(h_highs[1:-1])) - lo0) >= 0.35 * htf_atr_val:
                if lo0 not in demand_zones:
                    demand_zones.append(lo0)

        if m >= 25:
            inferred_trend = _infer_htf_trend(h_highs, h_lows, h_closes)

    raw_trend = context.get("htf_trend")
    if isinstance(raw_trend, str) and raw_trend.strip().lower() in {"bullish", "bearish", "neutral"}:
        htf_trend = raw_trend.strip().lower()
        htf_trend_explicit = htf_trend in {"bullish", "bearish"}
    else:
        htf_trend = inferred_trend
        htf_trend_explicit = inferred_trend in {"bullish", "bearish"}

    raw_macro = context.get("macro_regime")
    macro_bias = "neutral"
    macro_vol_regime = "normal"
    macro_breadth = 50.0
    macro_adx = 0.0
    has_macro = False
    if isinstance(raw_macro, dict) and raw_macro:
        b_raw = str(raw_macro.get("bias") or "neutral").strip().lower()
        if b_raw in {"bullish", "bearish", "neutral"}:
            macro_bias = b_raw
        v_raw = str(raw_macro.get("vol_regime") or "normal").strip().lower()
        if v_raw in {"normal", "high_vol", "low_vol"}:
            macro_vol_regime = v_raw
        try:
            br = float(raw_macro.get("breadth_pct", 50.0))
            if math.isfinite(br):
                macro_breadth = br
        except (TypeError, ValueError):
            pass
        try:
            ad = float(raw_macro.get("anchor_adx", 0.0))
            if math.isfinite(ad):
                macro_adx = ad
        except (TypeError, ValueError):
            pass
        has_macro = (macro_bias in {"bullish", "bearish"}) or (macro_vol_regime == "high_vol")
    elif isinstance(raw_macro, str) and raw_macro.strip().lower() in {"bullish", "bearish", "neutral"}:
        macro_bias = raw_macro.strip().lower()
        has_macro = macro_bias in {"bullish", "bearish"}

    raw_rs = context.get("rs_rank")
    if isinstance(raw_rs, dict):
        raw_rs = raw_rs.get("rs_rank")
    rs_rank = 0.5
    has_rs = False
    if raw_rs is not None:
        try:
            parsed_rs = float(raw_rs)
            if math.isfinite(parsed_rs):
                rs_rank = min(1.0, max(0.0, parsed_rs))
                has_rs = (rs_rank >= 0.70) or (rs_rank <= 0.30)
        except (TypeError, ValueError):
            pass

    swing_low = swing_lows[0] if swing_lows else None
    swing_high = swing_highs[0] if swing_highs else None
    nearest_resistance = min(supply_zones) if supply_zones else None
    nearest_support = max(demand_zones) if demand_zones else None

    has_context = bool(has_htf_bars or htf_trend_explicit or has_macro or has_rs)

    return {
        "has_context": has_context,
        "side": side_norm,
        "htf_timeframe": htf_tf,
        "has_htf_bars": has_htf_bars,
        "htf_bars_count": len(ohlc_rows),
        "htf_atr": round(htf_atr_val, 6) if has_htf_bars else 0.0,
        "htf_trend": htf_trend,
        "htf_trend_explicit": htf_trend_explicit,
        "swing_low": swing_low,
        "swing_high": swing_high,
        "swing_lows": swing_lows,
        "swing_highs": swing_highs,
        "nearest_resistance": nearest_resistance,
        "nearest_support": nearest_support,
        "macro_bias": macro_bias,
        "macro_vol_regime": macro_vol_regime,
        "macro_breadth_pct": macro_breadth,
        "macro_adx": macro_adx,
        "has_macro": has_macro,
        "rs_rank": rs_rank,
        "has_rs": has_rs,
    }


def _apply_mtf_structure(
    signal: StrategySignal,
    mtf_ctx: Optional[dict[str, Any]],
    *,
    atr_val: Optional[float] = None,
    is_breakout: bool = False,
) -> StrategySignal:
    """Apply MTF swing stop anchoring, breakout vs HTF supply/demand zone attenuation, and macro/RS scoring."""
    if signal.action == SignalAction.HOLD or not mtf_ctx or not mtf_ctx.get("has_context"):
        return signal

    price = float(signal.price)
    if price <= 0.0 or not math.isfinite(price):
        return signal

    is_long = signal.action == SignalAction.BUY
    if atr_val is not None and math.isfinite(float(atr_val)) and float(atr_val) > 0.0:
        safe_atr = max(float(atr_val), price * 0.002)
    elif signal.stop_loss is not None:
        safe_atr = max(abs(price - float(signal.stop_loss)) / 2.2, price * 0.002)
    else:
        safe_atr = price * 0.01

    base_conf = float(signal.confidence)
    conf_delta = 0.0
    notes: list[str] = []
    extra_meta: dict[str, Any] = {}

    htf_tf = str(mtf_ctx.get("htf_timeframe") or "4h")
    htf_trend = str(mtf_ctx.get("htf_trend") or "neutral").lower()
    htf_atr = max(float(mtf_ctx.get("htf_atr") or safe_atr), safe_atr)

    # 1) HTF trend alignment / opposition
    if mtf_ctx.get("htf_trend_explicit") and htf_trend in {"bullish", "bearish"}:
        htf_aligned = (is_long and htf_trend == "bullish") or (not is_long and htf_trend == "bearish")
        if htf_aligned:
            conf_delta += 0.05
            notes.append(f"HTF {htf_tf} {htf_trend} aligned")
        else:
            conf_delta -= 0.10
            notes.append(f"opposes HTF {htf_tf} {htf_trend}")
        extra_meta["htf_trend"] = htf_trend
        extra_meta["htf_timeframe"] = htf_tf

    # 2) Macro regime tailwind / headwind
    if mtf_ctx.get("has_macro"):
        macro_bias = str(mtf_ctx.get("macro_bias") or "neutral").lower()
        macro_vol = str(mtf_ctx.get("macro_vol_regime") or "normal").lower()
        macro_breadth = float(mtf_ctx.get("macro_breadth_pct", 50.0) or 50.0)
        macro_adx = float(mtf_ctx.get("macro_adx", 0.0) or 0.0)
        if macro_bias in {"bullish", "bearish"}:
            macro_aligned = (is_long and macro_bias == "bullish") or (not is_long and macro_bias == "bearish")
            if macro_aligned:
                conf_delta += 0.04
                notes.append(f"macro {macro_bias}")
            else:
                strong_macro = (
                    macro_adx >= 20.0
                    or (macro_bias == "bullish" and macro_breadth >= 65.0)
                    or (macro_bias == "bearish" and macro_breadth <= 35.0)
                )
                conf_delta -= 0.08 if strong_macro else 0.06
                notes.append(f"hostile macro {macro_bias}")
            extra_meta["macro_bias"] = macro_bias
        if macro_vol == "high_vol":
            conf_delta -= 0.04
            notes.append("high-vol regime")
            extra_meta["macro_vol_regime"] = macro_vol

    # 3) Relative-strength leader reward vs laggard attenuation
    if mtf_ctx.get("has_rs"):
        rs_rank = float(mtf_ctx.get("rs_rank", 0.5))
        if is_long:
            if rs_rank >= 0.70:
                boost = 0.03 + 0.04 * ((rs_rank - 0.70) / 0.30)
                conf_delta += boost
                notes.append(f"RS leader ({rs_rank:.2f})")
            elif rs_rank <= 0.30:
                pen = 0.04 + 0.05 * ((0.30 - rs_rank) / 0.30)
                conf_delta -= pen
                notes.append(f"RS laggard ({rs_rank:.2f})")
        else:
            if rs_rank <= 0.30:
                boost = 0.03 + 0.04 * ((0.30 - rs_rank) / 0.30)
                conf_delta += boost
                notes.append(f"RS weak short ({rs_rank:.2f})")
            elif rs_rank >= 0.70:
                pen = 0.04 + 0.05 * ((rs_rank - 0.70) / 0.30)
                conf_delta -= pen
                notes.append(f"shorting RS leader ({rs_rank:.2f})")
        extra_meta["rs_rank"] = round(rs_rank, 4)

    # 4) Breakout vs nearby HTF supply/demand zone attenuation
    if is_breakout and mtf_ctx.get("has_htf_bars"):
        zone_reach = min(price * 0.03, max(safe_atr * 1.6, htf_atr * 0.85))
        if is_long and mtf_ctx.get("nearest_resistance") is not None:
            res_px = float(mtf_ctx["nearest_resistance"])
            dist = res_px - price
            if 0.0 <= dist <= zone_reach:
                prox = 1.0 - (dist / max(zone_reach, 1e-9))
                zone_pen = 0.08 + 0.08 * prox
                conf_delta -= zone_pen
                notes.append(f"into HTF supply @ {res_px:.2f} (-{zone_pen:.2f})")
                extra_meta["htf_zone_conflict"] = True
                extra_meta["nearest_htf_resistance"] = round(res_px, 4)
                extra_meta["htf_zone_distance_atr"] = round(dist / safe_atr, 2)
        elif (not is_long) and mtf_ctx.get("nearest_support") is not None:
            sup_px = float(mtf_ctx["nearest_support"])
            dist = price - sup_px
            if 0.0 <= dist <= zone_reach:
                prox = 1.0 - (dist / max(zone_reach, 1e-9))
                zone_pen = 0.08 + 0.08 * prox
                conf_delta -= zone_pen
                notes.append(f"into HTF demand @ {sup_px:.2f} (-{zone_pen:.2f})")
                extra_meta["htf_zone_conflict"] = True
                extra_meta["nearest_htf_support"] = round(sup_px, 4)
                extra_meta["htf_zone_distance_atr"] = round(dist / safe_atr, 2)

    # 5) HTF swing stop-loss anchoring (only when structurally valid and outside noise)
    new_sl = signal.stop_loss
    new_tp = signal.take_profit
    if signal.stop_loss is not None and mtf_ctx.get("has_htf_bars"):
        base_sl = float(signal.stop_loss)
        base_risk = abs(price - base_sl)
        min_risk = max(safe_atr * 1.45, base_risk * 0.75)
        max_risk = min(max(base_risk * 1.65, safe_atr * 3.5), safe_atr * 4.5, price * 0.12)
        pad = min(safe_atr * 0.45, max(safe_atr * 0.20, htf_atr * 0.15))

        if is_long:
            for sw_low in mtf_ctx.get("swing_lows", []):
                cand_sl = round(max(0.0001, float(sw_low) - pad), 4)
                cand_risk = price - cand_sl
                if min_risk <= cand_risk <= max_risk:
                    if abs(cand_sl - base_sl) > max(safe_atr * 0.05, price * 0.0002):
                        new_sl = cand_sl
                        if new_tp is not None:
                            min_tp = price + cand_risk * 1.55
                            if float(new_tp) < min_tp:
                                new_tp = round(min_tp, 4)
                        notes.append(f"SL anchored below HTF swing {float(sw_low):.2f}")
                        extra_meta["mtf_sl_adjusted"] = True
                        extra_meta["mtf_base_stop_loss"] = round(base_sl, 4)
                        extra_meta["mtf_swing_anchor"] = round(float(sw_low), 4)
                        extra_meta["htf_timeframe"] = htf_tf
                    break
        else:
            for sw_high in mtf_ctx.get("swing_highs", []):
                cand_sl = round(float(sw_high) + pad, 4)
                cand_risk = cand_sl - price
                if min_risk <= cand_risk <= max_risk:
                    if abs(cand_sl - base_sl) > max(safe_atr * 0.05, price * 0.0002):
                        new_sl = cand_sl
                        if new_tp is not None:
                            max_tp = max(0.0001, price - cand_risk * 1.55)
                            if float(new_tp) > max_tp:
                                new_tp = round(max_tp, 4)
                        notes.append(f"SL anchored above HTF swing {float(sw_high):.2f}")
                        extra_meta["mtf_sl_adjusted"] = True
                        extra_meta["mtf_base_stop_loss"] = round(base_sl, 4)
                        extra_meta["mtf_swing_anchor"] = round(float(sw_high), 4)
                        extra_meta["htf_timeframe"] = htf_tf
                    break

    if abs(conf_delta) > 1e-9:
        upper_cap = max(0.96, base_conf)
        new_conf = round(float(min(upper_cap, max(0.25, base_conf + conf_delta))), 4)
    else:
        new_conf = base_conf

    conf_changed = abs(new_conf - base_conf) >= 0.0005
    sl_changed = new_sl != signal.stop_loss
    if not conf_changed and not sl_changed and not extra_meta:
        return signal

    merged_meta = dict(signal.metadata or {})
    merged_meta.update(extra_meta)
    merged_meta["mtf_adjusted"] = True
    merged_meta["mtf_base_confidence"] = round(base_conf, 4)
    merged_meta["mtf_conf_delta"] = round(new_conf - base_conf, 4)
    if notes:
        merged_meta["mtf_diagnostics"] = notes

    new_reason = f"{signal.reason} | MTF: {'; '.join(notes)}" if notes else signal.reason

    return signal.model_copy(
        update={
            "confidence": new_conf,
            "stop_loss": new_sl,
            "take_profit": new_tp,
            "reason": new_reason,
            "metadata": merged_meta,
        }
    )


class MomentumBreakoutStrategy(Strategy):
    strategy_id = "momentum_breakout"
    name = "Momentum Breakout (Donchian + ADX + Vol)"
    category = "Trend / Breakout"
    description = "Captures volume-confirmed Donchian breakouts with macro EMA(50) alignment, ADX trend confirmation, and anti-chasing extension cap."
    supported_assets = [AssetClass.EQUITY, AssetClass.CRYPTO, AssetClass.FUTURES, AssetClass.FOREX]
    default_params = {
        "donchian_period": 16,
        "ema_period": 50,
        "fast_ema": 9,
        "atr_period": 14,
        "min_adx": 20.0,
        "vol_mult": 1.05,
        "max_ext_fast_atr": 2.6,
        "atr_sl_mult": 2.3,
        "atr_tp_mult": 4.2,
    }
    param_grid = {
        "donchian_period": [12, 16, 20],
        "ema_period": [34, 50],
    }

    def evaluate(
        self,
        symbol: str,
        bars: list[Bar],
        params: Optional[dict[str, Any]] = None,
        context: Optional[dict[str, Any]] = None,
    ) -> StrategySignal:
        cfg = {**self.params, **(params or {})}
        ts = bars[-1].timestamp if bars else datetime.now(timezone.utc).isoformat()
        if len(bars) < 35:
            px = bars[-1].close if bars else 0.0
            return _make_signal(self.strategy_id, symbol, SignalAction.HOLD, 0.0, px, px * 0.01, 1.6, 3.5, "Insufficient bars", ts)

        _, highs, lows, closes, volumes = _extract_arrays(bars)
        d_period = int(cfg["donchian_period"])
        ema_period = int(cfg["ema_period"])
        fast_n = int(cfg.get("fast_ema", 9))
        atr_period = int(cfg["atr_period"])

        upper, lower, _ = donchian_channels(highs[:-1], lows[:-1], period=d_period)
        ema_vals = ema(closes, ema_period)
        fast_vals = ema(closes, fast_n)
        atr_vals = atr(highs, lows, closes, atr_period)
        adx_vals = adx_proxy(highs, lows, closes, atr_period)

        price = float(closes[-1])
        cur_atr = max(float(atr_vals[-1]), price * 0.002)
        prev_upper = float(upper[-1])
        prev_lower = float(lower[-1])
        cur_ema = float(ema_vals[-1])
        cur_fast = float(fast_vals[-1])
        cur_adx = float(adx_vals[-1])

        avg_vol = float(np.mean(volumes[max(0, len(volumes) - 21) : -1])) if len(volumes) > 2 else float(volumes[-1])
        vol_ratio = float(volumes[-1]) / max(avg_vol, 1e-9)
        ext_fast_long = (price - cur_fast) / cur_atr
        ext_fast_short = (cur_fast - price) / cur_atr
        min_adx = float(cfg.get("min_adx", 20.0))
        vol_mult = float(cfg.get("vol_mult", 1.05))
        max_ext = float(cfg.get("max_ext_fast_atr", 2.6))

        action = SignalAction.HOLD
        conf = 0.2
        reason = f"Inside Donchian [{prev_lower:.2f}, {prev_upper:.2f}], ADX={cur_adx:.1f}"

        if (
            price >= prev_upper
            and price > cur_ema
            and cur_adx >= min_adx
            and vol_ratio >= vol_mult
            and (ext_fast_long <= max_ext or cur_adx >= 45.0)
        ):
            action = SignalAction.BUY
            conf = min(0.95, 0.60 + min(cur_adx / 100.0, 0.25) + min(max(0.0, vol_ratio - 1.0), 0.5) * 0.15)
            reason = f"Bullish Donchian({d_period}) breakout > {prev_upper:.2f}, ADX={cur_adx:.1f}, Vol={vol_ratio:.2f}x"
        elif (
            price <= prev_lower
            and price < cur_ema
            and cur_adx >= max(min_adx, 22.0)
            and vol_ratio >= vol_mult
            and (ext_fast_short <= max_ext or cur_adx >= 45.0)
        ):
            action = SignalAction.SELL
            conf = min(0.95, 0.60 + min(cur_adx / 100.0, 0.25) + min(max(0.0, vol_ratio - 1.0), 0.5) * 0.15)
            reason = f"Bearish Donchian({d_period}) breakdown < {prev_lower:.2f}, ADX={cur_adx:.1f}, Vol={vol_ratio:.2f}x"

        sig = _make_signal(
            self.strategy_id,
            symbol,
            action,
            conf,
            price,
            cur_atr,
            float(cfg["atr_sl_mult"]),
            float(cfg["atr_tp_mult"]),
            reason,
            ts,
            {
                "donchian_upper": round(prev_upper, 4),
                "donchian_lower": round(prev_lower, 4),
                "ema": round(cur_ema, 4),
                "adx": round(cur_adx, 2),
                "vol_ratio": round(vol_ratio, 2),
            },
        )
        mtf_ctx = _extract_mtf_context(context, price, action)
        return _apply_mtf_structure(sig, mtf_ctx, atr_val=cur_atr, is_breakout=True)


class MeanReversionZScoreStrategy(Strategy):
    strategy_id = "mean_reversion_zscore"
    name = "Mean Reversion (Trend Pullback RSI-2 & Extremes)"
    category = "Mean Reversion"
    default_version = 3
    description = "Buys confirmed RSI(2) pullback hooks aligned with the EMA(50) macro trend (below EMA-21 dip) plus range-bound Z-score climax reversals."
    supported_assets = [AssetClass.EQUITY, AssetClass.CRYPTO, AssetClass.FUTURES, AssetClass.FOREX]
    default_params = {
        "lookback": 20,
        "z_entry": 2.1,
        "ema_fast": 21,
        "ema_macro": 50,
        "rsi_period": 14,
        "rsi2_low": 22.0,
        "rsi2_high": 78.0,
        "max_adx": 22.0,
        "atr_sl_mult": 2.0,
        "atr_tp_mult": 3.4,
    }
    param_grid = {
        "lookback": [14, 20, 28],
        "z_entry": [1.8, 2.1, 2.4],
    }

    def evaluate(
        self,
        symbol: str,
        bars: list[Bar],
        params: Optional[dict[str, Any]] = None,
        context: Optional[dict[str, Any]] = None,
    ) -> StrategySignal:
        cfg = {**self.params, **(params or {})}
        ts = bars[-1].timestamp if bars else datetime.now(timezone.utc).isoformat()
        if len(bars) < 55:
            px = bars[-1].close if bars else 0.0
            return _make_signal(self.strategy_id, symbol, SignalAction.HOLD, 0.0, px, px * 0.01, 1.5, 2.9, "Insufficient bars", ts)

        opens, highs, lows, closes, _ = _extract_arrays(bars)
        lb = int(cfg["lookback"])
        z_entry = float(cfg["z_entry"])
        z_vals = zscore(closes, lb)
        r2_vals = rsi(closes, 2)
        r14_vals = rsi(closes, int(cfg["rsi_period"]))
        e21_vals = ema(closes, int(cfg.get("ema_fast", 21)))
        e50_vals = ema(closes, int(cfg.get("ema_macro", 50)))
        _, _, _, pct_b, _ = bollinger_bands(closes, lb, 2.0)
        atr_vals = atr(highs, lows, closes, 14)
        adx_vals = adx_proxy(highs, lows, closes, 14)

        price = float(closes[-1])
        prev_close = float(closes[-2])
        open_px = float(opens[-1])
        cur_z = float(z_vals[-1])
        prev_z = float(z_vals[-2])
        cur_r2 = float(r2_vals[-1])
        prev_r2 = float(r2_vals[-2])
        cur_rsi = float(r14_vals[-1])
        cur_pct_b = float(pct_b[-1])
        cur_atr = max(float(atr_vals[-1]), price * 0.002)
        cur_adx = float(adx_vals[-1])
        e21_prev = float(e21_vals[-2])
        e50_now = float(e50_vals[-1])
        e50_prev5 = float(e50_vals[-6]) if len(e50_vals) >= 6 else float(e50_vals[0])

        bar_range = max(float(highs[-1] - lows[-1]), 1e-9)
        close_loc = (price - float(lows[-1])) / bar_range
        max_adx = float(cfg.get("max_adx", 22.0))
        r2_lo = float(cfg.get("rsi2_low", 22.0))
        r2_hi = float(cfg.get("rsi2_high", 78.0))

        action = SignalAction.HOLD
        conf = 0.25
        reason = f"Neutral Z={cur_z:.2f}, RSI2={cur_r2:.1f}, ADX={cur_adx:.1f}"

        bull_pullback = (
            price > e50_now
            and e50_now >= e50_prev5
            and prev_close < e21_prev
            and prev_r2 < r2_lo
            and cur_r2 > prev_r2
            and price > open_px
        )
        bull_extreme = (
            cur_adx <= max_adx
            and prev_z <= -z_entry
            and price > prev_close
            and price > open_px
            and close_loc >= 0.65
        )
        bear_pullback = (
            price < e50_now
            and e50_now <= e50_prev5
            and prev_close > e21_prev
            and prev_r2 > r2_hi
            and cur_r2 < prev_r2
            and price < open_px
        )
        bear_extreme = (
            cur_adx <= max_adx
            and prev_z >= z_entry
            and price < prev_close
            and price < open_px
            and close_loc <= 0.35
        )

        if bull_pullback or bull_extreme:
            action = SignalAction.BUY
            base = 0.66 if bull_pullback else 0.61
            conf = min(0.95, base + min(abs(prev_z), 2.5) * 0.06 + (1.0 - max(0.0, cur_pct_b)) * 0.08)
            tag = "Trend-aligned RSI(2) pullback hook" if bull_pullback else "Range Z-score climax bounce"
            reason = f"{tag}: prevZ={prev_z:.2f}, RSI2 {prev_r2:.0f}->{cur_r2:.0f}, ADX={cur_adx:.1f}"
        elif bear_pullback or bear_extreme:
            action = SignalAction.SELL
            base = 0.66 if bear_pullback else 0.61
            conf = min(0.95, base + min(abs(prev_z), 2.5) * 0.06 + max(0.0, cur_pct_b - 1.0) * 0.08)
            tag = "Downtrend RSI(2) rally hook" if bear_pullback else "Range Z-score climax fade"
            reason = f"{tag}: prevZ={prev_z:.2f}, RSI2 {prev_r2:.0f}->{cur_r2:.0f}, ADX={cur_adx:.1f}"

        sig = _make_signal(
            self.strategy_id,
            symbol,
            action,
            conf,
            price,
            cur_atr,
            float(cfg["atr_sl_mult"]),
            float(cfg["atr_tp_mult"]),
            reason,
            ts,
            {"zscore": round(cur_z, 3), "rsi": round(cur_rsi, 2), "rsi2": round(cur_r2, 2), "pct_b": round(cur_pct_b, 3)},
        )
        mtf_ctx = _extract_mtf_context(context, price, action)
        return _apply_mtf_structure(sig, mtf_ctx, atr_val=cur_atr, is_breakout=False)


class VWAPMicrostructureStrategy(Strategy):
    strategy_id = "vwap_microstructure"
    name = "VWAP Reclaim & Volume Surge"
    category = "Microstructure"
    description = "Combines trend-aligned VWAP momentum surges and institutional VWAP reclaim crosses with strong close-location confirmation."
    supported_assets = [AssetClass.EQUITY, AssetClass.CRYPTO, AssetClass.FUTURES]
    default_params = {
        "vwap_period": 20,
        "ema_trend": 50,
        "band_atr_mult": 0.40,
        "vol_surge_mult": 1.20,
        "min_adx": 20.0,
        "atr_sl_mult": 2.1,
        "atr_tp_mult": 3.8,
    }
    param_grid = {
        "vwap_period": [14, 20, 30],
        "band_atr_mult": [0.3, 0.4, 0.6],
    }

    def evaluate(
        self,
        symbol: str,
        bars: list[Bar],
        params: Optional[dict[str, Any]] = None,
        context: Optional[dict[str, Any]] = None,
    ) -> StrategySignal:
        cfg = {**self.params, **(params or {})}
        ts = bars[-1].timestamp if bars else datetime.now(timezone.utc).isoformat()
        if len(bars) < 25:
            px = bars[-1].close if bars else 0.0
            return _make_signal(self.strategy_id, symbol, SignalAction.HOLD, 0.0, px, px * 0.01, 1.5, 3.15, "Insufficient bars", ts)

        opens, highs, lows, closes, volumes = _extract_arrays(bars)
        p = int(cfg["vwap_period"])
        vwap_vals = rolling_vwap(highs, lows, closes, volumes, p)
        ema_tr_vals = ema(closes, int(cfg.get("ema_trend", 50)))
        atr_vals = atr(highs, lows, closes, 14)
        adx_vals = adx_proxy(highs, lows, closes, 14)

        price = float(closes[-1])
        open_px = float(opens[-1])
        cur_vwap = float(vwap_vals[-1])
        prev_vwap = float(vwap_vals[-2])
        cur_atr = max(float(atr_vals[-1]), price * 0.002)
        prev_atr = max(float(atr_vals[-2]), float(closes[-2]) * 0.002)
        ema_tr = float(ema_tr_vals[-1])
        cur_adx = float(adx_vals[-1])

        avg_vol = float(np.mean(volumes[max(0, len(volumes) - p) : -1])) if len(volumes) > 2 else float(volumes[-1])
        vol_ratio = float(volumes[-1]) / max(avg_vol, 1e-9)
        dev = (price - cur_vwap) / cur_atr
        prev_dev = (float(closes[-2]) - prev_vwap) / prev_atr

        bar_range = max(float(highs[-1] - lows[-1]), 1e-9)
        close_location = (price - float(lows[-1])) / bar_range
        band_mult = float(cfg.get("band_atr_mult", 0.40))
        min_adx = float(cfg.get("min_adx", 20.0))

        action = SignalAction.HOLD
        conf = 0.25
        reason = f"Price near VWAP {cur_vwap:.2f} (dev={dev:+.2f} ATR)"

        bull_surge = (
            dev >= band_mult
            and price > ema_tr
            and cur_adx >= min_adx
            and vol_ratio >= float(cfg["vol_surge_mult"])
            and price > open_px
            and close_location >= 0.65
        )
        bull_reclaim = (
            prev_dev <= 0.0
            and dev > 0.08
            and price > ema_tr
            and vol_ratio >= 1.0
            and price > open_px
            and close_location >= 0.60
        )
        bear_surge = (
            dev <= -band_mult
            and price < ema_tr
            and cur_adx >= min_adx
            and vol_ratio >= float(cfg["vol_surge_mult"])
            and price < open_px
            and close_location <= 0.35
        )
        bear_reclaim = (
            prev_dev >= 0.0
            and dev < -0.08
            and price < ema_tr
            and vol_ratio >= 1.0
            and price < open_px
            and close_location <= 0.40
        )

        if bull_surge or bull_reclaim:
            action = SignalAction.BUY
            conf = min(0.95, 0.60 + min(vol_ratio - 1.0, 1.5) * 0.14 + (0.08 if bull_reclaim else 0.05))
            tag = "VWAP Reclaim" if bull_reclaim else "VWAP Surge"
            reason = f"{tag} +{dev:.2f} ATR > EMA({int(cfg.get('ema_trend', 50))}) with {vol_ratio:.2f}x vol"
        elif bear_surge or bear_reclaim:
            action = SignalAction.SELL
            conf = min(0.95, 0.60 + min(vol_ratio - 1.0, 1.5) * 0.14 + (0.08 if bear_reclaim else 0.05))
            tag = "VWAP Loss" if bear_reclaim else "VWAP Breakdown"
            reason = f"{tag} {dev:.2f} ATR < EMA({int(cfg.get('ema_trend', 50))}) with {vol_ratio:.2f}x vol"

        sig = _make_signal(
            self.strategy_id,
            symbol,
            action,
            conf,
            price,
            cur_atr,
            float(cfg["atr_sl_mult"]),
            float(cfg["atr_tp_mult"]),
            reason,
            ts,
            {"vwap": round(cur_vwap, 4), "vol_ratio": round(vol_ratio, 3), "atr_dev": round(dev, 3)},
        )
        mtf_ctx = _extract_mtf_context(context, price, action)
        return _apply_mtf_structure(sig, mtf_ctx, atr_val=cur_atr, is_breakout=False)


class DualEMAMACDTrendStrategy(Strategy):
    strategy_id = "dual_ema_macd_trend"
    name = "Dual EMA + MACD Pullback Trend"
    category = "Trend Following"
    description = "Aligns fast/slow/macro EMAs with ADX trend strength, rising MACD histogram turn, and anti-extension entry cap."
    supported_assets = [AssetClass.EQUITY, AssetClass.CRYPTO, AssetClass.FUTURES, AssetClass.FOREX]
    default_params = {
        "fast_ema": 9,
        "slow_ema": 21,
        "macro_ema": 50,
        "macd_signal": 9,
        "min_sep_atr": 0.10,
        "min_adx": 18.0,
        "max_ext_fast_atr": 2.6,
        "atr_sl_mult": 2.3,
        "atr_tp_mult": 4.2,
    }
    param_grid = {
        "fast_ema": [8, 9, 12],
        "slow_ema": [21, 30],
        "min_sep_atr": [0.10, 0.20],
    }

    def evaluate(
        self,
        symbol: str,
        bars: list[Bar],
        params: Optional[dict[str, Any]] = None,
        context: Optional[dict[str, Any]] = None,
    ) -> StrategySignal:
        cfg = {**self.params, **(params or {})}
        ts = bars[-1].timestamp if bars else datetime.now(timezone.utc).isoformat()
        if len(bars) < 35:
            px = bars[-1].close if bars else 0.0
            return _make_signal(self.strategy_id, symbol, SignalAction.HOLD, 0.0, px, px * 0.01, 1.6, 3.5, "Insufficient bars", ts)

        opens, highs, lows, closes, _ = _extract_arrays(bars)
        fast_n = int(cfg["fast_ema"])
        slow_n = max(fast_n + 3, int(cfg["slow_ema"]))
        macro_n = int(cfg.get("macro_ema", 50))
        sig_n = int(cfg["macd_signal"])

        fast = ema(closes, fast_n)
        slow = ema(closes, slow_n)
        macro = ema(closes, macro_n)
        _, _, hist = macd(closes, fast=fast_n, slow=slow_n, signal=sig_n)
        atr_vals = atr(highs, lows, closes, 14)
        adx_vals = adx_proxy(highs, lows, closes, 14)

        price = float(closes[-1])
        open_px = float(opens[-1])
        cur_atr = max(float(atr_vals[-1]), price * 0.002)
        fast_now = float(fast[-1])
        slow_now = float(slow[-1])
        macro_now = float(macro[-1])
        sep_atr = (fast_now - slow_now) / cur_atr
        ext_fast = (price - fast_now) / cur_atr
        hist_now = float(hist[-1])
        hist_prev = float(hist[-2])
        cur_adx = float(adx_vals[-1])
        min_sep = float(cfg["min_sep_atr"])
        min_adx = float(cfg.get("min_adx", 18.0))
        max_ext = float(cfg.get("max_ext_fast_atr", 2.6))

        action = SignalAction.HOLD
        conf = 0.25
        reason = f"EMA({fast_n}/{slow_n}/{macro_n}) sep={sep_atr:+.2f} ATR, ADX={cur_adx:.1f}"

        if (
            sep_atr >= min_sep
            and slow_now > macro_now
            and cur_adx >= min_adx
            and hist_now >= hist_prev
            and (hist_now > 0.0 or price > open_px)
            and price > open_px
            and (ext_fast <= max_ext or cur_adx >= 45.0)
        ):
            action = SignalAction.BUY
            conf = min(0.95, 0.60 + min(abs(sep_atr), 1.5) * 0.16 + min(cur_adx / 100.0, 0.12))
            reason = f"Bullish EMA({fast_n}>{slow_n}>{macro_n}) turn + MACD hist rising (ADX={cur_adx:.1f})"
        elif (
            sep_atr <= -min_sep
            and slow_now < macro_now
            and cur_adx >= min_adx
            and hist_now <= hist_prev
            and (hist_now < 0.0 or price < open_px)
            and price < open_px
            and (-ext_fast <= max_ext or cur_adx >= 45.0)
        ):
            action = SignalAction.SELL
            conf = min(0.95, 0.60 + min(abs(sep_atr), 1.5) * 0.16 + min(cur_adx / 100.0, 0.12))
            reason = f"Bearish EMA({fast_n}<{slow_n}<{macro_n}) turn + MACD hist falling (ADX={cur_adx:.1f})"

        sig = _make_signal(
            self.strategy_id,
            symbol,
            action,
            conf,
            price,
            cur_atr,
            float(cfg["atr_sl_mult"]),
            float(cfg["atr_tp_mult"]),
            reason,
            ts,
            {"fast_ema": round(fast_now, 4), "slow_ema": round(slow_now, 4), "macd_hist": round(hist_now, 5), "adx": round(cur_adx, 2)},
        )
        mtf_ctx = _extract_mtf_context(context, price, action)
        return _apply_mtf_structure(sig, mtf_ctx, atr_val=cur_atr, is_breakout=True)


class StatArbPairsStrategy(Strategy):
    strategy_id = "stat_arb_pairs"
    name = "Statistical Arbitrage (Relative-Strength Alpha Pairs)"
    category = "Relative Value"
    default_version = 3
    description = "Estimates OLS hedge beta & return correlation against benchmark pair and captures macro-aligned relative-strength alpha leaders."
    supported_assets = [AssetClass.EQUITY, AssetClass.CRYPTO, AssetClass.FUTURES]
    default_params = {
        "lookback": 40,
        "z_entry": 1.35,
        "min_corr": 0.45,
        "ema_macro": 50,
        "atr_sl_mult": 2.1,
        "atr_tp_mult": 3.8,
    }
    param_grid = {
        "lookback": [30, 40, 60],
        "z_entry": [1.20, 1.35, 1.60],
    }

    def evaluate(
        self,
        symbol: str,
        bars: list[Bar],
        params: Optional[dict[str, Any]] = None,
        context: Optional[dict[str, Any]] = None,
    ) -> StrategySignal:
        cfg = {**self.params, **(params or {})}
        ts = bars[-1].timestamp if bars else datetime.now(timezone.utc).isoformat()
        if len(bars) < 55:
            px = bars[-1].close if bars else 0.0
            return _make_signal(self.strategy_id, symbol, SignalAction.HOLD, 0.0, px, px * 0.01, 1.55, 3.1, "Insufficient bars", ts)

        opens, highs, lows, closes, _ = _extract_arrays(bars)
        atr_vals = atr(highs, lows, closes, 14)
        e50_vals = ema(closes, int(cfg.get("ema_macro", 50)))
        price = float(closes[-1])
        open_px = float(opens[-1])
        e50_now = float(e50_vals[-1])
        cur_atr = max(float(atr_vals[-1]), price * 0.002)

        lb = min(len(closes), int(cfg["lookback"]))
        bench_bars: Optional[list[Bar]] = None
        bench_sym = "SYNTH-BENCH"
        if context and isinstance(context.get("benchmark_bars"), list) and len(context["benchmark_bars"]) >= 55:
            bench_bars = context["benchmark_bars"]
            bench_sym = str(context.get("benchmark_symbol", "PAIR"))

        if bench_bars is not None:
            bench_closes_full = np.array([b.close for b in bench_bars], dtype=float)
            bench_e50_now = float(ema(bench_closes_full, int(cfg.get("ema_macro", 50)))[-1])
            bench_now = float(bench_closes_full[-1])
            bench_closes = bench_closes_full[-lb:]
            y = closes[-len(bench_closes) :]
            x = bench_closes[-len(y) :]
            dy = np.diff(y)
            dx = np.diff(x)
            corr = float(np.corrcoef(dy, dx)[0, 1]) if len(dy) > 5 and np.std(dy) > 1e-12 and np.std(dx) > 1e-12 else 0.0
            if np.isnan(corr):
                corr = 0.0
            beta, _, spread = ols_hedge_ratio(y, x)
        else:
            bench_now = price
            bench_e50_now = e50_now
            y = closes[-lb:]
            x = ema(closes, max(10, lb // 2))[-lb:]
            corr = 0.70
            beta, _, spread = ols_hedge_ratio(y, x)

        sd = float(np.std(spread, ddof=0))
        mu = float(np.mean(spread))
        spread_z = float((spread[-1] - mu) / sd) if sd > 1e-12 else 0.0
        prev_z = float((spread[-2] - mu) / sd) if (len(spread) >= 2 and sd > 1e-12) else spread_z
        z_entry = float(cfg["z_entry"])
        min_corr = float(cfg.get("min_corr", 0.45))

        action = SignalAction.HOLD
        conf = 0.25
        reason = f"Pairs spread vs {bench_sym}: beta={beta:.2f}, corr={corr:.2f}, z={spread_z:+.2f}"

        if corr >= min_corr:
            if (
                price > e50_now
                and bench_now > bench_e50_now
                and prev_z < z_entry
                and spread_z >= z_entry
                and price > open_px
            ):
                action = SignalAction.BUY
                conf = min(0.95, 0.64 + min(spread_z - z_entry, 1.5) * 0.14 + max(0.0, corr - min_corr) * 0.12)
                reason = f"Rel-strength alpha leader vs {bench_sym} (corr={corr:.2f}, beta={beta:.2f}, Z={spread_z:+.2f})"
            elif (
                price < e50_now
                and bench_now < bench_e50_now
                and prev_z > -z_entry
                and spread_z <= -z_entry
                and price < open_px
            ):
                action = SignalAction.SELL
                conf = min(0.95, 0.64 + min(abs(spread_z) - z_entry, 1.5) * 0.14 + max(0.0, corr - min_corr) * 0.12)
                reason = f"Rel-weakness alpha breakdown vs {bench_sym} (corr={corr:.2f}, beta={beta:.2f}, Z={spread_z:+.2f})"

        sig = _make_signal(
            self.strategy_id,
            symbol,
            action,
            conf,
            price,
            cur_atr,
            float(cfg["atr_sl_mult"]),
            float(cfg["atr_tp_mult"]),
            reason,
            ts,
            {"benchmark": bench_sym, "hedge_beta": round(beta, 4), "corr": round(corr, 3), "spread_z": round(spread_z, 3)},
        )
        mtf_ctx = _extract_mtf_context(context, price, action)
        return _apply_mtf_structure(sig, mtf_ctx, atr_val=cur_atr, is_breakout=False)


class OptionsVolSurfaceStrategy(Strategy):
    strategy_id = "options_vol_surface"
    name = "Options Volatility Surface & VRP"
    category = "Volatility / Options"
    description = "Models Black-Scholes IV vs realized volatility (VRP) to trade calm-vol pullbacks and vol-spike climax reversals with 30DTE Greeks."
    supported_assets = [AssetClass.EQUITY, AssetClass.CRYPTO, AssetClass.FUTURES, AssetClass.OPTIONS]
    default_params = {
        "rv_period": 20,
        "vrp_calm": 1.05,
        "vrp_spike": 0.88,
        "momentum_period": 10,
        "atr_sl_mult": 2.4,
        "atr_tp_mult": 4.2,
    }
    param_grid = {
        "rv_period": [14, 20, 30],
        "momentum_period": [8, 12],
    }

    def evaluate(
        self,
        symbol: str,
        bars: list[Bar],
        params: Optional[dict[str, Any]] = None,
        context: Optional[dict[str, Any]] = None,
    ) -> StrategySignal:
        cfg = {**self.params, **(params or {})}
        ts = bars[-1].timestamp if bars else datetime.now(timezone.utc).isoformat()
        if len(bars) < 30:
            px = bars[-1].close if bars else 0.0
            return _make_signal(self.strategy_id, symbol, SignalAction.HOLD, 0.0, px, px * 0.01, 1.6, 3.3, "Insufficient bars", ts)

        opens, highs, lows, closes, _ = _extract_arrays(bars)
        rv_series = realized_volatility(closes, int(cfg["rv_period"]))
        atr_vals = atr(highs, lows, closes, 14)
        e21 = ema(closes, 21)
        e50 = ema(closes, 50)
        r5 = rsi(closes, 5)
        z20 = zscore(closes, 20)

        price = float(closes[-1])
        open_px = float(opens[-1])
        cur_atr = max(float(atr_vals[-1]), price * 0.002)
        cur_rv = max(0.08, float(rv_series[-1]))
        long_rv = max(0.08, float(np.mean(rv_series[-min(len(rv_series), 60) :])))
        observed_iv = (
            float(context.get("implied_vol"))
            if context and context.get("implied_vol")
            else max(0.10, 0.65 * long_rv + 0.35 * cur_rv * 1.12)
        )
        vrp_ratio = observed_iv / cur_rv

        atm_call = price_and_greeks(
            spot=price,
            strike=price,
            time_to_expiry=30.0 / 365.0,
            rate=0.045,
            volatility=observed_iv,
            option_type=OptionType.CALL,
        )

        vrp_calm = float(cfg.get("vrp_calm", 1.05))
        vrp_spike = float(cfg.get("vrp_spike", 0.88))
        e21_now = float(e21[-1])
        e50_now = float(e50[-1])
        r5_now, r5_prev = float(r5[-1]), float(r5[-2])
        prev_z = float(z20[-2])

        action = SignalAction.HOLD
        conf = 0.25
        reason = f"VRP IV/RV={vrp_ratio:.2f} (IV={observed_iv:.1%}, RV={cur_rv:.1%})"

        if vrp_ratio >= vrp_calm and price > e21_now and e21_now > e50_now and r5_prev < 45.0 and r5_now > r5_prev and price > open_px:
            action = SignalAction.BUY
            conf = min(0.95, 0.62 + min(vrp_ratio - 1.0, 0.35) * 0.45)
            reason = f"Calm VRP ({vrp_ratio:.2f}) uptrend pullback turn (30DTE Call Δ={atm_call.delta:.2f}, Γ={atm_call.gamma:.4f})"
        elif vrp_ratio >= vrp_calm and price < e21_now and e21_now < e50_now and r5_prev > 55.0 and r5_now < r5_prev and price < open_px:
            action = SignalAction.SELL
            conf = min(0.95, 0.62 + min(vrp_ratio - 1.0, 0.35) * 0.45)
            reason = f"Calm VRP ({vrp_ratio:.2f}) downtrend pullback turn (Θ/day={atm_call.theta:.3f})"
        elif vrp_ratio <= vrp_spike and prev_z <= -1.7 and price > open_px:
            action = SignalAction.BUY
            conf = min(0.92, 0.60 + min(1.0 - vrp_ratio, 0.35) * 0.45)
            reason = f"Vol-spike exhaustion bounce (IV/RV={vrp_ratio:.2f}, prevZ={prev_z:.2f}, Vega={atm_call.vega:.3f})"
        elif vrp_ratio <= vrp_spike and prev_z >= 1.7 and price < open_px:
            action = SignalAction.SELL
            conf = min(0.92, 0.60 + min(1.0 - vrp_ratio, 0.35) * 0.45)
            reason = f"Vol-spike climax reversal (IV/RV={vrp_ratio:.2f}, prevZ={prev_z:.2f}, Vega={atm_call.vega:.3f})"

        sig = _make_signal(
            self.strategy_id,
            symbol,
            action,
            conf,
            price,
            cur_atr,
            float(cfg["atr_sl_mult"]),
            float(cfg["atr_tp_mult"]),
            reason,
            ts,
            {
                "implied_vol": round(observed_iv, 4),
                "realized_vol": round(cur_rv, 4),
                "vrp_ratio": round(vrp_ratio, 3),
                "atm_30dte_call_price": round(atm_call.price, 4),
                "atm_delta": round(atm_call.delta, 4),
                "atm_gamma": round(atm_call.gamma, 6),
                "atm_vega": round(atm_call.vega, 4),
                "atm_theta": round(atm_call.theta, 4),
            },
        )
        mtf_ctx = _extract_mtf_context(context, price, action)
        return _apply_mtf_structure(sig, mtf_ctx, atr_val=cur_atr, is_breakout=False)


class SuperTrendATRTrendStrategy(Strategy):
    strategy_id = "supertrend_atr_trend"
    name = "SuperTrend ATR + ADX Trend"
    category = "Trend / Momentum"
    description = "Follows Wilder ATR SuperTrend regime flips and EMA(21) trend pullbacks filtered by macro EMA(50) and ADX momentum."
    supported_assets = [AssetClass.EQUITY, AssetClass.CRYPTO, AssetClass.FUTURES, AssetClass.FOREX]
    default_params = {
        "st_period": 10,
        "st_mult": 2.8,
        "ema_fast": 21,
        "ema_macro": 50,
        "min_adx": 20.0,
        "atr_period": 14,
        "atr_sl_mult": 2.3,
        "atr_tp_mult": 4.2,
    }
    param_grid = {
        "st_period": [8, 10, 14],
        "st_mult": [2.4, 2.8, 3.2],
    }

    def evaluate(
        self,
        symbol: str,
        bars: list[Bar],
        params: Optional[dict[str, Any]] = None,
        context: Optional[dict[str, Any]] = None,
    ) -> StrategySignal:
        cfg = {**self.params, **(params or {})}
        ts = bars[-1].timestamp if bars else datetime.now(timezone.utc).isoformat()
        if len(bars) < 35:
            price = bars[-1].close if bars else 0.0
            return _make_signal(self.strategy_id, symbol, SignalAction.HOLD, 0.0, price, price * 0.01, 2.3, 4.2, "Insufficient bars", ts)

        opens, highs, lows, closes, _ = _extract_arrays(bars)
        price = float(closes[-1])
        cur_atr = float(atr(highs, lows, closes, int(cfg["atr_period"]))[-1])
        st_line, st_dir = supertrend(highs, lows, closes, int(cfg["st_period"]), float(cfg["st_mult"]))
        e21 = ema(closes, int(cfg["ema_fast"]))
        e50 = ema(closes, int(cfg["ema_macro"]))
        adx = adx_proxy(highs, lows, closes, 14)

        cur_dir = float(st_dir[-1])
        prev_dir = float(st_dir[-2])
        cur_st = float(st_line[-1])
        cur_adx = float(adx[-1])
        cur_e21 = float(e21[-1])
        prev_e21 = float(e21[-2])
        cur_e50 = float(e50[-1])

        action = SignalAction.HOLD
        conf = 0.0
        reason = "SuperTrend neutral"

        bull_flip = prev_dir < 0 and cur_dir > 0 and cur_adx >= float(cfg["min_adx"]) * 0.8
        bull_reclaim = (
            cur_dir > 0
            and price > cur_e50
            and closes[-2] <= prev_e21
            and price > cur_e21
            and price > opens[-1]
            and cur_adx >= float(cfg["min_adx"])
        )
        bear_flip = prev_dir > 0 and cur_dir < 0 and cur_adx >= float(cfg["min_adx"]) * 0.8
        bear_reclaim = (
            cur_dir < 0
            and price < cur_e50
            and closes[-2] >= prev_e21
            and price < cur_e21
            and price < opens[-1]
            and cur_adx >= float(cfg["min_adx"])
        )

        if bull_flip or bull_reclaim:
            action = SignalAction.BUY
            conf = min(0.92, (0.76 if bull_flip else 0.68) + max(0.0, (cur_adx - 18.0) / 80.0))
            reason = (
                f"SuperTrend flipped bullish above {cur_st:.2f} (ADX {cur_adx:.1f})"
                if bull_flip
                else f"SuperTrend uptrend EMA(21) reclaim above {cur_st:.2f} (ADX {cur_adx:.1f})"
            )
        elif bear_flip or bear_reclaim:
            action = SignalAction.SELL
            conf = min(0.92, (0.76 if bear_flip else 0.68) + max(0.0, (cur_adx - 18.0) / 80.0))
            reason = (
                f"SuperTrend flipped bearish below {cur_st:.2f} (ADX {cur_adx:.1f})"
                if bear_flip
                else f"SuperTrend downtrend EMA(21) breakdown below {cur_st:.2f} (ADX {cur_adx:.1f})"
            )

        sig = _make_signal(
            self.strategy_id,
            symbol,
            action,
            conf,
            price,
            cur_atr,
            float(cfg["atr_sl_mult"]),
            float(cfg["atr_tp_mult"]),
            reason,
            ts,
            {
                "supertrend": round(cur_st, 4),
                "supertrend_dir": int(cur_dir),
                "adx": round(cur_adx, 2),
                "ema_macro": round(cur_e50, 4),
            },
        )
        mtf_ctx = _extract_mtf_context(context, price, action)
        return _apply_mtf_structure(sig, mtf_ctx, atr_val=cur_atr, is_breakout=True)


class KeltnerSqueezeBreakoutStrategy(Strategy):
    strategy_id = "keltner_squeeze_breakout"
    name = "Keltner Squeeze Momentum Breakout"
    category = "Volatility / Breakout"
    description = "Detects Bollinger-inside-Keltner volatility compression and enters directional breakouts confirmed by CMF flow and volume expansion."
    supported_assets = [AssetClass.EQUITY, AssetClass.CRYPTO, AssetClass.FUTURES, AssetClass.FOREX]
    default_params = {
        "bb_period": 20,
        "bb_std": 2.0,
        "kc_ema": 20,
        "kc_atr": 14,
        "kc_mult": 1.5,
        "squeeze_lookback": 10,
        "vol_mult": 1.05,
        "atr_sl_mult": 2.2,
        "atr_tp_mult": 4.4,
    }
    param_grid = {
        "kc_mult": [1.3, 1.5, 1.8],
        "bb_std": [1.8, 2.0, 2.2],
    }

    def evaluate(
        self,
        symbol: str,
        bars: list[Bar],
        params: Optional[dict[str, Any]] = None,
        context: Optional[dict[str, Any]] = None,
    ) -> StrategySignal:
        cfg = {**self.params, **(params or {})}
        ts = bars[-1].timestamp if bars else datetime.now(timezone.utc).isoformat()
        if len(bars) < 35:
            price = bars[-1].close if bars else 0.0
            return _make_signal(self.strategy_id, symbol, SignalAction.HOLD, 0.0, price, price * 0.01, 2.2, 4.4, "Insufficient bars", ts)

        _, highs, lows, closes, volumes = _extract_arrays(bars)
        price = float(closes[-1])
        cur_atr = float(atr(highs, lows, closes, int(cfg["kc_atr"]))[-1])
        bb_up, bb_mid, bb_lo, _, _ = bollinger_bands(closes, int(cfg["bb_period"]), float(cfg["bb_std"]))
        kc_up, _, kc_lo = keltner_channels(highs, lows, closes, int(cfg["kc_ema"]), int(cfg["kc_atr"]), float(cfg["kc_mult"]))
        cmf = chaikin_money_flow(highs, lows, closes, volumes, 20)

        lb = max(3, min(len(closes) - 1, int(cfg["squeeze_lookback"])))
        squeeze_hist = [
            float(bb_up[i]) <= float(kc_up[i]) and float(bb_lo[i]) >= float(kc_lo[i])
            for i in range(len(closes) - lb, len(closes))
        ]
        squeezed_recently = any(squeeze_hist[:-1]) or (
            float(bb_up[-2] - bb_lo[-2]) <= float(kc_up[-2] - kc_lo[-2]) * 1.15
        )
        avg_vol = float(np.mean(volumes[-21:-1])) if len(volumes) > 20 else float(np.mean(volumes))
        vol_ratio = float(volumes[-1]) / max(avg_vol, 1.0)
        cur_cmf = float(cmf[-1])

        action = SignalAction.HOLD
        conf = 0.0
        reason = "No Keltner squeeze release"

        bull_break = price > float(kc_up[-1]) and price > float(bb_mid[-1]) and closes[-1] > closes[-2]
        bear_break = price < float(kc_lo[-1]) and price < float(bb_mid[-1]) and closes[-1] < closes[-2]

        if bull_break and (squeezed_recently or vol_ratio >= float(cfg["vol_mult"])) and cur_cmf >= -0.08:
            action = SignalAction.BUY
            conf = min(0.92, 0.66 + (0.10 if squeezed_recently else 0.0) + max(0.0, cur_cmf * 0.25) + min(0.10, max(0.0, vol_ratio - 1.0) * 0.12))
            reason = f"Keltner squeeze upside release > {kc_up[-1]:.2f} (CMF {cur_cmf:+.2f}, vol {vol_ratio:.2f}x)"
        elif bear_break and (squeezed_recently or vol_ratio >= float(cfg["vol_mult"])) and cur_cmf <= 0.08:
            action = SignalAction.SELL
            conf = min(0.92, 0.66 + (0.10 if squeezed_recently else 0.0) + max(0.0, -cur_cmf * 0.25) + min(0.10, max(0.0, vol_ratio - 1.0) * 0.12))
            reason = f"Keltner squeeze downside release < {kc_lo[-1]:.2f} (CMF {cur_cmf:+.2f}, vol {vol_ratio:.2f}x)"

        sig = _make_signal(
            self.strategy_id,
            symbol,
            action,
            conf,
            price,
            cur_atr,
            float(cfg["atr_sl_mult"]),
            float(cfg["atr_tp_mult"]),
            reason,
            ts,
            {
                "squeezed_recently": squeezed_recently,
                "kc_upper": round(float(kc_up[-1]), 4),
                "kc_lower": round(float(kc_lo[-1]), 4),
                "cmf": round(cur_cmf, 4),
                "vol_ratio": round(vol_ratio, 3),
            },
        )
        mtf_ctx = _extract_mtf_context(context, price, action)
        return _apply_mtf_structure(sig, mtf_ctx, atr_val=cur_atr, is_breakout=True)


class RSI2TrendPullbackStrategy(Strategy):
    strategy_id = "rsi2_trend_pullback"
    name = "Connors RSI(2) Macro-Trend Pullback"
    category = "Mean Reversion"
    description = "Buys extreme short-term RSI(2) washouts inside macro EMA(50) uptrends (and fades overbought bounces in downtrends) once candle hook confirms."
    supported_assets = [AssetClass.EQUITY, AssetClass.CRYPTO, AssetClass.FUTURES, AssetClass.FOREX]
    default_params = {
        "rsi_period": 2,
        "ema_fast": 5,
        "ema_macro": 50,
        "rsi_buy": 20.0,
        "rsi_sell": 80.0,
        "atr_sl_mult": 2.0,
        "atr_tp_mult": 3.4,
    }
    param_grid = {
        "rsi_buy": [12.0, 20.0, 25.0],
        "rsi_sell": [75.0, 80.0, 88.0],
    }

    def evaluate(
        self,
        symbol: str,
        bars: list[Bar],
        params: Optional[dict[str, Any]] = None,
        context: Optional[dict[str, Any]] = None,
    ) -> StrategySignal:
        cfg = {**self.params, **(params or {})}
        ts = bars[-1].timestamp if bars else datetime.now(timezone.utc).isoformat()
        if len(bars) < 35:
            price = bars[-1].close if bars else 0.0
            return _make_signal(self.strategy_id, symbol, SignalAction.HOLD, 0.0, price, price * 0.01, 2.0, 3.4, "Insufficient bars", ts)

        opens, highs, lows, closes, volumes = _extract_arrays(bars)
        price = float(closes[-1])
        cur_atr = float(atr(highs, lows, closes, 14)[-1])
        rsi2 = rsi(closes, int(cfg["rsi_period"]))
        e5 = ema(closes, int(cfg["ema_fast"]))
        e50 = ema(closes, int(cfg["ema_macro"]))
        cmf = chaikin_money_flow(highs, lows, closes, volumes, 20)

        recent_rsi_min = float(np.min(rsi2[-3:]))
        recent_rsi_max = float(np.max(rsi2[-3:]))
        cur_rsi2 = float(rsi2[-1])
        prev_rsi2 = float(rsi2[-2])
        cur_e50 = float(e50[-1])
        cur_cmf = float(cmf[-1])
        macro_slope_up = cur_e50 >= float(e50[-5])
        macro_slope_dn = cur_e50 <= float(e50[-5])

        action = SignalAction.HOLD
        conf = 0.0
        reason = "No RSI(2) trend pullback setup"

        if (price > cur_e50 or macro_slope_up) and recent_rsi_min <= float(cfg["rsi_buy"]) and (cur_rsi2 > prev_rsi2 or price > opens[-1]) and cur_cmf >= -0.25:
            action = SignalAction.BUY
            depth = max(0.0, float(cfg["rsi_buy"]) - recent_rsi_min)
            conf = min(0.90, 0.65 + depth / 50.0 + (0.06 if price > float(e5[-1]) else 0.0))
            reason = f"Connors RSI(2) oversold hook ({recent_rsi_min:.1f} -> {cur_rsi2:.1f}) inside macro uptrend"
        elif (price < cur_e50 or macro_slope_dn) and recent_rsi_max >= float(cfg["rsi_sell"]) and (cur_rsi2 < prev_rsi2 or price < opens[-1]) and cur_cmf <= 0.25:
            action = SignalAction.SELL
            depth = max(0.0, recent_rsi_max - float(cfg["rsi_sell"]))
            conf = min(0.90, 0.65 + depth / 50.0 + (0.06 if price < float(e5[-1]) else 0.0))
            reason = f"Connors RSI(2) overbought rejection ({recent_rsi_max:.1f} -> {cur_rsi2:.1f}) inside macro downtrend"

        sig = _make_signal(
            self.strategy_id,
            symbol,
            action,
            conf,
            price,
            cur_atr,
            float(cfg["atr_sl_mult"]),
            float(cfg["atr_tp_mult"]),
            reason,
            ts,
            {
                "rsi2": round(cur_rsi2, 2),
                "recent_rsi2_min": round(recent_rsi_min, 2),
                "recent_rsi2_max": round(recent_rsi_max, 2),
                "ema_macro": round(cur_e50, 4),
                "cmf": round(cur_cmf, 4),
            },
        )
        mtf_ctx = _extract_mtf_context(context, price, action)
        return _apply_mtf_structure(sig, mtf_ctx, atr_val=cur_atr, is_breakout=False)


class EMARibbonPullbackStrategy(Strategy):
    strategy_id = "ema_ribbon_pullback"
    name = "EMA Ribbon Pullback + CMF Volume"
    category = "Trend / Pullback"
    description = "Trades healthy pullbacks into an ordered EMA(8/21/55) trend ribbon upon fast-EMA reclaim backed by Chaikin Money Flow and ADX."
    supported_assets = [AssetClass.EQUITY, AssetClass.CRYPTO, AssetClass.FUTURES, AssetClass.FOREX]
    default_params = {
        "ema8": 8,
        "ema21": 21,
        "ema55": 55,
        "cmf_period": 20,
        "min_adx": 18.0,
        "atr_sl_mult": 2.2,
        "atr_tp_mult": 4.0,
    }
    param_grid = {
        "ema8": [8, 10],
        "ema21": [21, 26],
        "min_adx": [16.0, 20.0],
    }

    def evaluate(
        self,
        symbol: str,
        bars: list[Bar],
        params: Optional[dict[str, Any]] = None,
        context: Optional[dict[str, Any]] = None,
    ) -> StrategySignal:
        cfg = {**self.params, **(params or {})}
        ts = bars[-1].timestamp if bars else datetime.now(timezone.utc).isoformat()
        if len(bars) < 35:
            price = bars[-1].close if bars else 0.0
            return _make_signal(self.strategy_id, symbol, SignalAction.HOLD, 0.0, price, price * 0.01, 2.2, 4.0, "Insufficient bars", ts)

        opens, highs, lows, closes, volumes = _extract_arrays(bars)
        price = float(closes[-1])
        cur_atr = float(atr(highs, lows, closes, 14)[-1])
        e8 = ema(closes, int(cfg["ema8"]))
        e21 = ema(closes, int(cfg["ema21"]))
        e55 = ema(closes, int(cfg["ema55"]))
        cmf = chaikin_money_flow(highs, lows, closes, volumes, int(cfg["cmf_period"]))
        adx = adx_proxy(highs, lows, closes, 14)

        cur_adx = float(adx[-1])
        cur_cmf = float(cmf[-1])
        bull_ribbon = float(e8[-1]) > float(e21[-1]) > float(e55[-1])
        bear_ribbon = float(e8[-1]) < float(e21[-1]) < float(e55[-1])

        touched_zone_bull = min(float(lows[-1]), float(lows[-2])) <= float(e21[-1]) + cur_atr * 0.65 or float(closes[-2]) <= float(e8[-2])
        touched_zone_bear = max(float(highs[-1]), float(highs[-2])) >= float(e21[-1]) - cur_atr * 0.65 or float(closes[-2]) >= float(e8[-2])

        action = SignalAction.HOLD
        conf = 0.0
        reason = "EMA ribbon awaiting pullback"

        if bull_ribbon and touched_zone_bull and price > float(e8[-1]) and price > float(opens[-1]) and cur_cmf >= -0.02 and cur_adx >= float(cfg["min_adx"]) * 0.8:
            action = SignalAction.BUY
            conf = min(0.90, 0.65 + max(0.0, cur_cmf * 0.30) + max(0.0, (cur_adx - 16.0) / 80.0))
            reason = f"Bullish EMA(8/21/55) ribbon pullback reclaim (CMF {cur_cmf:+.2f}, ADX {cur_adx:.1f})"
        elif bear_ribbon and touched_zone_bear and price < float(e8[-1]) and price < float(opens[-1]) and cur_cmf <= 0.02 and cur_adx >= float(cfg["min_adx"]) * 0.8:
            action = SignalAction.SELL
            conf = min(0.90, 0.65 + max(0.0, -cur_cmf * 0.30) + max(0.0, (cur_adx - 16.0) / 80.0))
            reason = f"Bearish EMA(8/21/55) ribbon rally rejection (CMF {cur_cmf:+.2f}, ADX {cur_adx:.1f})"

        sig = _make_signal(
            self.strategy_id,
            symbol,
            action,
            conf,
            price,
            cur_atr,
            float(cfg["atr_sl_mult"]),
            float(cfg["atr_tp_mult"]),
            reason,
            ts,
            {
                "ema8": round(float(e8[-1]), 4),
                "ema21": round(float(e21[-1]), 4),
                "ema55": round(float(e55[-1]), 4),
                "cmf": round(cur_cmf, 4),
                "adx": round(cur_adx, 2),
            },
        )
        mtf_ctx = _extract_mtf_context(context, price, action)
        return _apply_mtf_structure(sig, mtf_ctx, atr_val=cur_atr, is_breakout=False)


STRATEGY_CLASSES: tuple[type[Strategy], ...] = (
    MomentumBreakoutStrategy,
    MeanReversionZScoreStrategy,
    VWAPMicrostructureStrategy,
    DualEMAMACDTrendStrategy,
    StatArbPairsStrategy,
    OptionsVolSurfaceStrategy,
    SuperTrendATRTrendStrategy,
    KeltnerSqueezeBreakoutStrategy,
    RSI2TrendPullbackStrategy,
    EMARibbonPullbackStrategy,
)


class StrategyRegistry:
    """Manages the 10 built-in strategies plus user/AI custom strategies, versioning, and rollback."""

    def __init__(self, db: Optional[Database] = None) -> None:
        self.db = db
        self._strategies: dict[str, Strategy] = {}
        for cls in STRATEGY_CLASSES:
            strat = cls()
            if self.db:
                saved = self.db.get_strategy_config(strat.strategy_id)
                if saved:
                    saved_params = saved["params"] or {}
                    is_untouched_v1 = saved["version"] == 1 and (
                        float(saved_params.get("atr_sl_mult", 2.0)) >= 1.75
                        and saved_params != strat.default_params
                    )
                    is_untouched_v3_upgrade = strat.strategy_id in {"mean_reversion_zscore", "stat_arb_pairs"} and saved["version"] < 3 and saved_params != strat.default_params
                    if is_untouched_v3_upgrade:
                        strat.enabled = saved["enabled"]
                        strat.version = 3
                        strat.params = dict(strat.default_params)
                        self.db.save_strategy_config(
                            strat.strategy_id,
                            enabled=strat.enabled,
                            version=3,
                            params=strat.params,
                            source="research_v3",
                            note="Upgraded to empirically validated v3 pullback/relative-strength alpha defaults",
                            record_version=True,
                        )
                    elif is_untouched_v1:
                        strat.enabled = saved["enabled"]
                        strat.version = 2
                        strat.params = dict(strat.default_params)
                        self.db.save_strategy_config(
                            strat.strategy_id,
                            enabled=strat.enabled,
                            version=2,
                            params=strat.params,
                            source="research_v2",
                            note="Upgraded to empirically validated v2 bounce-confirmed + partial-TP defaults",
                            record_version=True,
                        )
                    else:
                        strat.enabled = saved["enabled"]
                        strat.version = saved["version"]
                        strat.params = {**strat.default_params, **saved_params}
                else:
                    self.db.save_strategy_config(
                        strat.strategy_id,
                        enabled=True,
                        version=strat.version,
                        params=strat.params,
                        source="research_v3" if strat.version >= 3 else "default",
                        note=(
                            "Empirically validated v3 pullback/relative-strength defaults"
                            if strat.version >= 3
                            else "Initial baseline parameters"
                        ),
                        record_version=True,
                    )
            self._strategies[strat.strategy_id] = strat

        if self.db:
            self._load_custom_strategies()

    def _load_custom_strategies(self) -> None:
        assert self.db is not None
        from meridian.strategies.builder import CustomRuleStrategy

        for row in self.db.list_custom_strategies():
            try:
                strat = CustomRuleStrategy(
                    strategy_id=row["strategy_id"],
                    name=row["name"],
                    category=row["category"],
                    description=row["description"],
                    rules=row["rules"],
                    params=row["params"],
                    timeframe=row["timeframe"],
                    supported_assets=[AssetClass(a) for a in row["supported_assets"]],
                    enabled=row["enabled"],
                    version=row["version"],
                )
                self._strategies[strat.strategy_id] = strat
            except Exception:
                continue

    def list_strategies(self) -> list[StrategyInfo]:
        return [s.to_info() for s in self._strategies.values()]

    def get(self, strategy_id: str) -> Strategy:
        if strategy_id not in self._strategies:
            raise KeyError(f"Unknown strategy: {strategy_id}")
        return self._strategies[strategy_id]

    def enabled_ids(self) -> list[str]:
        return [sid for sid, s in self._strategies.items() if s.enabled]

    def toggle(self, strategy_id: str, enabled: Optional[bool] = None) -> StrategyInfo:
        strat = self.get(strategy_id)
        strat.enabled = (not strat.enabled) if enabled is None else bool(enabled)
        if self.db:
            from meridian.strategies.builder import CustomRuleStrategy

            if isinstance(strat, CustomRuleStrategy):
                self.db.save_custom_strategy(
                    strategy_id=strat.strategy_id,
                    name=strat.name,
                    category=strat.category,
                    description=strat.description,
                    timeframe=strat.timeframe,
                    supported_assets=[a.value for a in strat.supported_assets],
                    enabled=strat.enabled,
                    version=strat.version,
                    rules=strat.rules,
                    params=strat.params,
                    record_revision=False,
                )
            else:
                self.db.save_strategy_config(
                    strat.strategy_id,
                    enabled=strat.enabled,
                    version=strat.version,
                    params=strat.params,
                    record_version=False,
                )
        return strat.to_info()

    def update_params(
        self,
        strategy_id: str,
        params: dict[str, Any],
        source: str = "manual",
        note: str = "Parameter update",
    ) -> StrategyInfo:
        strat = self.get(strategy_id)
        strat.update_params(params)
        strat.version += 1
        if self.db:
            from meridian.strategies.builder import CustomRuleStrategy

            if isinstance(strat, CustomRuleStrategy):
                self.db.save_custom_strategy(
                    strategy_id=strat.strategy_id,
                    name=strat.name,
                    category=strat.category,
                    description=strat.description,
                    timeframe=strat.timeframe,
                    supported_assets=[a.value for a in strat.supported_assets],
                    enabled=strat.enabled,
                    version=strat.version,
                    rules=strat.rules,
                    params=strat.params,
                    source=source,
                    note=note,
                    record_revision=True,
                )
            else:
                self.db.save_strategy_config(
                    strat.strategy_id,
                    enabled=strat.enabled,
                    version=strat.version,
                    params=strat.params,
                    source=source,
                    note=note,
                    record_version=True,
                )
        return strat.to_info()

    def create_custom_strategy(
        self,
        name: str,
        rules: dict[str, Any],
        params: Optional[dict[str, Any]] = None,
        category: str = "Custom Quantitative",
        description: str = "",
        timeframe: str = "15m",
        supported_assets: Optional[list[AssetClass]] = None,
        source: str = "manual",
        note: str = "Initial strategy creation",
        strategy_id: Optional[str] = None,
    ) -> StrategyInfo:
        from meridian.strategies.builder import CustomRuleStrategy

        sid = strategy_id or f"custom_{uuid.uuid4().hex[:8]}"
        if sid in self._strategies:
            raise ValueError(f"Strategy '{sid}' already exists")

        strat = CustomRuleStrategy(
            strategy_id=sid,
            name=name,
            category=category,
            description=description or f"Custom declarative strategy ({timeframe})",
            rules=rules,
            params=params,
            timeframe=timeframe,
            supported_assets=supported_assets,
            enabled=True,
            version=1,
        )
        self._strategies[sid] = strat
        if self.db:
            self.db.save_custom_strategy(
                strategy_id=sid,
                name=strat.name,
                category=strat.category,
                description=strat.description,
                timeframe=strat.timeframe,
                supported_assets=[a.value for a in strat.supported_assets],
                enabled=strat.enabled,
                version=1,
                rules=strat.rules,
                params=strat.params,
                source=source,
                note=note,
                record_revision=True,
            )
        return strat.to_info()

    def revise_custom_strategy(
        self,
        strategy_id: str,
        rules: Optional[dict[str, Any]] = None,
        params: Optional[dict[str, Any]] = None,
        name: Optional[str] = None,
        category: Optional[str] = None,
        description: Optional[str] = None,
        timeframe: Optional[str] = None,
        source: str = "manual",
        note: str = "Strategy revision",
    ) -> StrategyInfo:
        from meridian.strategies.builder import CustomRuleStrategy, validate_strategy_rules

        strat = self.get(strategy_id)
        if not isinstance(strat, CustomRuleStrategy):
            raise ValueError(f"Strategy '{strategy_id}' is built-in; update params or create a custom copy")

        if rules is not None:
            strat.rules = validate_strategy_rules(rules)
        if params is not None:
            strat.update_params(params)
        if name is not None:
            strat.name = name
        if category is not None:
            strat.category = category
        if description is not None:
            strat.description = description
        if timeframe is not None:
            strat.timeframe = timeframe
        strat.version += 1

        if self.db:
            self.db.save_custom_strategy(
                strategy_id=strat.strategy_id,
                name=strat.name,
                category=strat.category,
                description=strat.description,
                timeframe=strat.timeframe,
                supported_assets=[a.value for a in strat.supported_assets],
                enabled=strat.enabled,
                version=strat.version,
                rules=strat.rules,
                params=strat.params,
                source=source,
                note=note,
                record_revision=True,
            )
        return strat.to_info()

    def delete_custom_strategy(self, strategy_id: str) -> bool:
        from meridian.strategies.builder import CustomRuleStrategy

        strat = self.get(strategy_id)
        if not isinstance(strat, CustomRuleStrategy):
            raise ValueError(f"Cannot delete built-in strategy '{strategy_id}'")
        self._strategies.pop(strategy_id, None)
        if self.db:
            return self.db.delete_custom_strategy(strategy_id)
        return True

    def rollback(self, strategy_id: str, target_version: int) -> StrategyInfo:
        if not self.db:
            raise RuntimeError("Database required for strategy rollback")
        from meridian.strategies.builder import CustomRuleStrategy

        strat = self.get(strategy_id)
        if isinstance(strat, CustomRuleStrategy):
            rev = self.db.get_custom_strategy_revision(strategy_id, target_version)
            if not rev:
                raise ValueError(f"Revision v{target_version} not found for {strategy_id}")
            strat.rules = rev["rules"]
            strat.params = {**strat.default_params, **rev["params"]}
            strat.version += 1
            self.db.save_custom_strategy(
                strategy_id=strat.strategy_id,
                name=strat.name,
                category=strat.category,
                description=strat.description,
                timeframe=strat.timeframe,
                supported_assets=[a.value for a in strat.supported_assets],
                enabled=strat.enabled,
                version=strat.version,
                rules=strat.rules,
                params=strat.params,
                source="rollback",
                note=f"Rolled back to v{target_version}",
                record_revision=True,
            )
            return strat.to_info()

        ver = self.db.get_strategy_version(strategy_id, target_version)
        if not ver:
            raise ValueError(f"Version {target_version} not found for {strategy_id}")
        strat.params = {**strat.default_params, **ver["params"]}
        strat.version += 1
        self.db.save_strategy_config(
            strat.strategy_id,
            enabled=strat.enabled,
            version=strat.version,
            params=strat.params,
            source="rollback",
            note=f"Rolled back to v{target_version}",
            record_version=True,
        )
        return strat.to_info()

    def list_versions(self, strategy_id: str) -> list[dict[str, Any]]:
        strat = self.get(strategy_id)
        from meridian.strategies.builder import CustomRuleStrategy

        if not self.db:
            return [{"strategy_id": strategy_id, "version": strat.version, "params": strat.params, "source": "default", "note": "in-memory"}]
        if isinstance(strat, CustomRuleStrategy):
            return self.db.list_custom_strategy_revisions(strategy_id)
        return self.db.list_strategy_versions(strategy_id)
