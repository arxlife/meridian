"""Ten production quantitative strategies and StrategyRegistry."""

from __future__ import annotations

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

        return _make_signal(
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

        return _make_signal(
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

        return _make_signal(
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

        return _make_signal(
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

        return _make_signal(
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

        return _make_signal(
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

        return _make_signal(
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

        return _make_signal(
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

        return _make_signal(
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

        return _make_signal(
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
