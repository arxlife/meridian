"""Six production quantitative strategies and StrategyRegistry."""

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
    donchian_channels,
    ema,
    macd,
    ols_hedge_ratio,
    realized_volatility,
    rolling_vwap,
    rsi,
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
    name = "Momentum Breakout (Donchian + EMA)"
    category = "Trend / Breakout"
    description = "Captures Donchian channel breakouts aligned with macro EMA slope and ATR expansion."
    supported_assets = [AssetClass.EQUITY, AssetClass.CRYPTO, AssetClass.FUTURES, AssetClass.FOREX]
    default_params = {
        "donchian_period": 20,
        "ema_period": 45,
        "atr_period": 14,
        "atr_sl_mult": 2.0,
        "atr_tp_mult": 3.5,
    }
    param_grid = {
        "donchian_period": [12, 20, 28],
        "ema_period": [30, 45],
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
            return _make_signal(self.strategy_id, symbol, SignalAction.HOLD, 0.0, px, px * 0.01, 2.0, 3.5, "Insufficient bars", ts)

        _, highs, lows, closes, _ = _extract_arrays(bars)
        d_period = int(cfg["donchian_period"])
        ema_period = int(cfg["ema_period"])
        atr_period = int(cfg["atr_period"])

        upper, lower, mid = donchian_channels(highs[:-1], lows[:-1], period=d_period)
        ema_vals = ema(closes, ema_period)
        atr_vals = atr(highs, lows, closes, atr_period)
        adx_vals = adx_proxy(highs, lows, closes, atr_period)

        price = float(closes[-1])
        cur_atr = float(atr_vals[-1])
        prev_upper = float(upper[-1])
        prev_lower = float(lower[-1])
        cur_ema = float(ema_vals[-1])
        cur_adx = float(adx_vals[-1])

        action = SignalAction.HOLD
        conf = 0.2
        reason = f"Inside Donchian [{prev_lower:.2f}, {prev_upper:.2f}]"

        if price >= prev_upper and price > cur_ema:
            action = SignalAction.BUY
            conf = min(0.95, 0.58 + (cur_adx / 100.0) * 0.35)
            reason = f"Bullish Donchian({d_period}) breakout above {prev_upper:.2f} with EMA({ema_period}) support"
        elif price <= prev_lower and price < cur_ema:
            action = SignalAction.SELL
            conf = min(0.95, 0.58 + (cur_adx / 100.0) * 0.35)
            reason = f"Bearish Donchian({d_period}) breakdown below {prev_lower:.2f} under EMA({ema_period})"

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
            {"donchian_upper": round(prev_upper, 4), "donchian_lower": round(prev_lower, 4), "ema": round(cur_ema, 4), "adx": round(cur_adx, 2)},
        )


class MeanReversionZScoreStrategy(Strategy):
    strategy_id = "mean_reversion_zscore"
    name = "Mean Reversion (Z-Score + RSI + Bollinger)"
    category = "Mean Reversion"
    description = "Fades statistical extremes when rolling Z-score, RSI, and Bollinger %B align in range-bound regimes."
    supported_assets = [AssetClass.EQUITY, AssetClass.CRYPTO, AssetClass.FUTURES, AssetClass.FOREX]
    default_params = {
        "lookback": 20,
        "z_entry": 1.6,
        "rsi_period": 14,
        "rsi_low": 35.0,
        "rsi_high": 65.0,
        "atr_sl_mult": 1.8,
        "atr_tp_mult": 2.6,
    }
    param_grid = {
        "lookback": [14, 20, 28],
        "z_entry": [1.3, 1.6, 2.0],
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
            return _make_signal(self.strategy_id, symbol, SignalAction.HOLD, 0.0, px, px * 0.01, 1.8, 2.6, "Insufficient bars", ts)

        _, highs, lows, closes, _ = _extract_arrays(bars)
        lb = int(cfg["lookback"])
        z_entry = float(cfg["z_entry"])
        z_vals = zscore(closes, lb)
        rsi_vals = rsi(closes, int(cfg["rsi_period"]))
        _, _, _, pct_b, _ = bollinger_bands(closes, lb, 2.0)
        atr_vals = atr(highs, lows, closes, 14)

        price = float(closes[-1])
        cur_z = float(z_vals[-1])
        cur_rsi = float(rsi_vals[-1])
        cur_pct_b = float(pct_b[-1])
        cur_atr = float(atr_vals[-1])

        action = SignalAction.HOLD
        conf = 0.25
        reason = f"Neutral Z-score {cur_z:.2f}, RSI {cur_rsi:.1f}"

        if cur_z <= -z_entry and cur_rsi <= float(cfg["rsi_low"]):
            action = SignalAction.BUY
            conf = min(0.95, 0.55 + min(abs(cur_z) - z_entry, 2.0) * 0.18 + (1.0 - max(0.0, cur_pct_b)) * 0.1)
            reason = f"Oversold mean-reversion: Z={cur_z:.2f}, RSI={cur_rsi:.1f}, %B={cur_pct_b:.2f}"
        elif cur_z >= z_entry and cur_rsi >= float(cfg["rsi_high"]):
            action = SignalAction.SELL
            conf = min(0.95, 0.55 + min(abs(cur_z) - z_entry, 2.0) * 0.18 + max(0.0, cur_pct_b - 1.0) * 0.1)
            reason = f"Overbought mean-reversion: Z={cur_z:.2f}, RSI={cur_rsi:.1f}, %B={cur_pct_b:.2f}"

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
            {"zscore": round(cur_z, 3), "rsi": round(cur_rsi, 2), "pct_b": round(cur_pct_b, 3)},
        )


class VWAPMicrostructureStrategy(Strategy):
    strategy_id = "vwap_microstructure"
    name = "VWAP Microstructure & Volume Imbalance"
    category = "Microstructure"
    description = "Trades institutional VWAP band displacements confirmed by volume-surge order-flow proxy."
    supported_assets = [AssetClass.EQUITY, AssetClass.CRYPTO, AssetClass.FUTURES]
    default_params = {
        "vwap_period": 20,
        "band_atr_mult": 1.0,
        "vol_surge_mult": 1.15,
        "atr_sl_mult": 1.75,
        "atr_tp_mult": 3.0,
    }
    param_grid = {
        "vwap_period": [14, 20, 30],
        "band_atr_mult": [0.8, 1.0, 1.35],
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
            return _make_signal(self.strategy_id, symbol, SignalAction.HOLD, 0.0, px, px * 0.01, 1.75, 3.0, "Insufficient bars", ts)

        opens, highs, lows, closes, volumes = _extract_arrays(bars)
        p = int(cfg["vwap_period"])
        vwap_vals = rolling_vwap(highs, lows, closes, volumes, p)
        atr_vals = atr(highs, lows, closes, 14)

        price = float(closes[-1])
        open_px = float(opens[-1])
        cur_vwap = float(vwap_vals[-1])
        cur_atr = max(float(atr_vals[-1]), price * 0.002)
        avg_vol = float(np.mean(volumes[max(0, len(volumes) - p) : -1])) if len(volumes) > 2 else float(volumes[-1])
        vol_ratio = float(volumes[-1]) / max(avg_vol, 1e-9)
        band = cur_atr * float(cfg["band_atr_mult"])
        deviation = (price - cur_vwap) / cur_atr

        # Intrabar directional imbalance proxy
        bar_range = max(float(highs[-1] - lows[-1]), 1e-9)
        close_location = (price - float(lows[-1])) / bar_range

        action = SignalAction.HOLD
        conf = 0.25
        reason = f"Price near VWAP {cur_vwap:.2f} (dev={deviation:+.2f} ATR)"

        if price > cur_vwap + band and vol_ratio >= float(cfg["vol_surge_mult"]) and price > open_px and close_location >= 0.55:
            action = SignalAction.BUY
            conf = min(0.95, 0.55 + min(vol_ratio - 1.0, 1.5) * 0.18 + min(abs(deviation), 2.0) * 0.08)
            reason = f"Bullish VWAP expansion +{deviation:.2f} ATR with {vol_ratio:.2f}x volume surge"
        elif price < cur_vwap - band and vol_ratio >= float(cfg["vol_surge_mult"]) and price < open_px and close_location <= 0.45:
            action = SignalAction.SELL
            conf = min(0.95, 0.55 + min(vol_ratio - 1.0, 1.5) * 0.18 + min(abs(deviation), 2.0) * 0.08)
            reason = f"Bearish VWAP breakdown {deviation:.2f} ATR with {vol_ratio:.2f}x volume surge"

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
            {"vwap": round(cur_vwap, 4), "vol_ratio": round(vol_ratio, 3), "atr_dev": round(deviation, 3)},
        )


class DualEMAMACDTrendStrategy(Strategy):
    strategy_id = "dual_ema_macd_trend"
    name = "Dual EMA + MACD Trend Following"
    category = "Trend Following"
    description = "Combines fast/slow EMA directional structure with MACD histogram acceleration."
    supported_assets = [AssetClass.EQUITY, AssetClass.CRYPTO, AssetClass.FUTURES, AssetClass.FOREX]
    default_params = {
        "fast_ema": 9,
        "slow_ema": 21,
        "macd_signal": 9,
        "min_sep_atr": 0.15,
        "atr_sl_mult": 2.0,
        "atr_tp_mult": 3.5,
    }
    param_grid = {
        "fast_ema": [8, 12],
        "slow_ema": [21, 30],
        "min_sep_atr": [0.1, 0.25],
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
            return _make_signal(self.strategy_id, symbol, SignalAction.HOLD, 0.0, px, px * 0.01, 2.0, 3.5, "Insufficient bars", ts)

        _, highs, lows, closes, _ = _extract_arrays(bars)
        fast_n = int(cfg["fast_ema"])
        slow_n = max(fast_n + 3, int(cfg["slow_ema"]))
        sig_n = int(cfg["macd_signal"])

        fast = ema(closes, fast_n)
        slow = ema(closes, slow_n)
        _, _, hist = macd(closes, fast=fast_n, slow=slow_n, signal=sig_n)
        atr_vals = atr(highs, lows, closes, 14)

        price = float(closes[-1])
        cur_atr = max(float(atr_vals[-1]), price * 0.002)
        sep_atr = (float(fast[-1]) - float(slow[-1])) / cur_atr
        hist_now = float(hist[-1])
        hist_prev = float(hist[-2])
        min_sep = float(cfg["min_sep_atr"])

        action = SignalAction.HOLD
        conf = 0.25
        reason = f"EMA({fast_n}/{slow_n}) sep={sep_atr:+.2f} ATR, MACD hist={hist_now:+.4f}"

        if sep_atr >= min_sep and hist_now > 0.0 and hist_now >= hist_prev:
            action = SignalAction.BUY
            conf = min(0.95, 0.56 + min(abs(sep_atr), 1.5) * 0.2)
            reason = f"Bullish Dual-EMA({fast_n}>{slow_n}) + rising MACD histogram"
        elif sep_atr <= -min_sep and hist_now < 0.0 and hist_now <= hist_prev:
            action = SignalAction.SELL
            conf = min(0.95, 0.56 + min(abs(sep_atr), 1.5) * 0.2)
            reason = f"Bearish Dual-EMA({fast_n}<{slow_n}) + falling MACD histogram"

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
            {"fast_ema": round(float(fast[-1]), 4), "slow_ema": round(float(slow[-1]), 4), "macd_hist": round(hist_now, 5)},
        )


class StatArbPairsStrategy(Strategy):
    strategy_id = "stat_arb_pairs"
    name = "Statistical Arbitrage (OLS Hedge Pairs)"
    category = "Relative Value"
    description = "Estimates OLS hedge ratio beta against benchmark pair and trades mean-reverting spread Z-scores."
    supported_assets = [AssetClass.EQUITY, AssetClass.CRYPTO, AssetClass.FUTURES]
    default_params = {
        "lookback": 40,
        "z_entry": 1.5,
        "atr_sl_mult": 1.8,
        "atr_tp_mult": 2.8,
    }
    param_grid = {
        "lookback": [30, 45, 60],
        "z_entry": [1.25, 1.5, 1.9],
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
            return _make_signal(self.strategy_id, symbol, SignalAction.HOLD, 0.0, px, px * 0.01, 1.8, 2.8, "Insufficient bars", ts)

        _, highs, lows, closes, _ = _extract_arrays(bars)
        atr_vals = atr(highs, lows, closes, 14)
        price = float(closes[-1])
        cur_atr = max(float(atr_vals[-1]), price * 0.002)

        lb = min(len(closes), int(cfg["lookback"]))
        bench_bars: Optional[list[Bar]] = None
        bench_sym = "SYNTH-BENCH"
        if context and isinstance(context.get("benchmark_bars"), list) and len(context["benchmark_bars"]) >= 25:
            bench_bars = context["benchmark_bars"]
            bench_sym = str(context.get("benchmark_symbol", "PAIR"))

        if bench_bars is not None:
            bench_closes = np.array([b.close for b in bench_bars[-lb:]], dtype=float)
            y = closes[-len(bench_closes) :]
            x = bench_closes[-len(y) :]
            beta, alpha, spread = ols_hedge_ratio(y, x)
        else:
            # Causal smoothed trend factor fallback if standalone symbol
            y = closes[-lb:]
            x = ema(closes, max(10, lb // 2))[-lb:]
            beta, alpha, spread = ols_hedge_ratio(y, x)

        sd = float(np.std(spread, ddof=0))
        mu = float(np.mean(spread))
        spread_z = float((spread[-1] - mu) / sd) if sd > 1e-12 else 0.0
        z_entry = float(cfg["z_entry"])

        action = SignalAction.HOLD
        conf = 0.25
        reason = f"Pairs spread vs {bench_sym}: beta={beta:.2f}, z={spread_z:+.2f}"

        if spread_z <= -z_entry:
            action = SignalAction.BUY
            conf = min(0.95, 0.57 + min(abs(spread_z) - z_entry, 2.0) * 0.18)
            reason = f"Long spread vs {bench_sym} (beta={beta:.2f}, Z={spread_z:.2f})"
        elif spread_z >= z_entry:
            action = SignalAction.SELL
            conf = min(0.95, 0.57 + min(abs(spread_z) - z_entry, 2.0) * 0.18)
            reason = f"Short spread vs {bench_sym} (beta={beta:.2f}, Z={spread_z:.2f})"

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
            {"benchmark": bench_sym, "hedge_beta": round(beta, 4), "spread_z": round(spread_z, 3)},
        )


class OptionsVolSurfaceStrategy(Strategy):
    strategy_id = "options_vol_surface"
    name = "Options Volatility Surface & VRP"
    category = "Volatility / Options"
    description = "Models Black-Scholes IV vs realized volatility (VRP) and skew to emit vol-aware directional signals with 30DTE Greeks."
    supported_assets = [AssetClass.EQUITY, AssetClass.CRYPTO, AssetClass.FUTURES, AssetClass.OPTIONS]
    default_params = {
        "rv_period": 20,
        "vrp_low": 0.90,
        "vrp_high": 1.22,
        "momentum_period": 10,
        "atr_sl_mult": 2.0,
        "atr_tp_mult": 3.2,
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
        if len(bars) < 25:
            px = bars[-1].close if bars else 0.0
            return _make_signal(self.strategy_id, symbol, SignalAction.HOLD, 0.0, px, px * 0.01, 2.0, 3.2, "Insufficient bars", ts)

        _, highs, lows, closes, _ = _extract_arrays(bars)
        rv_series = realized_volatility(closes, int(cfg["rv_period"]))
        atr_vals = atr(highs, lows, closes, 14)

        price = float(closes[-1])
        cur_atr = max(float(atr_vals[-1]), price * 0.002)
        cur_rv = max(0.08, float(rv_series[-1]))
        long_rv = max(0.08, float(np.mean(rv_series[-min(len(rv_series), 60) :])))
        # Synthetic implied volatility surface estimate (long-run vol anchor + skew premium)
        observed_iv = float(context.get("implied_vol")) if context and context.get("implied_vol") else max(0.10, 0.65 * long_rv + 0.35 * cur_rv * 1.12)
        vrp_ratio = observed_iv / cur_rv

        mom_p = int(cfg["momentum_period"])
        short_ema = float(ema(closes, mom_p)[-1])
        trend_pct = (price - short_ema) / max(short_ema, 1e-9)

        atm_call = price_and_greeks(
            spot=price,
            strike=price,
            time_to_expiry=30.0 / 365.0,
            rate=0.045,
            volatility=observed_iv,
            option_type=OptionType.CALL,
        )

        action = SignalAction.HOLD
        conf = 0.25
        reason = f"VRP IV/RV={vrp_ratio:.2f} (IV={observed_iv:.1%}, RV={cur_rv:.1%})"

        if vrp_ratio <= float(cfg["vrp_low"]) and trend_pct > 0.002:
            action = SignalAction.BUY
            conf = min(0.95, 0.58 + min(1.0 - vrp_ratio, 0.4) * 0.6)
            reason = f"Cheap vol breakout (IV/RV={vrp_ratio:.2f}, 30DTE Call Δ={atm_call.delta:.2f}, Γ={atm_call.gamma:.4f})"
        elif vrp_ratio >= float(cfg["vrp_high"]) and trend_pct < -0.002:
            action = SignalAction.SELL
            conf = min(0.95, 0.58 + min(vrp_ratio - 1.0, 0.5) * 0.5)
            reason = f"Elevated IV stress + negative drift (IV/RV={vrp_ratio:.2f}, Θ/day={atm_call.theta:.3f})"
        elif abs(trend_pct) > 0.015:
            action = SignalAction.BUY if trend_pct > 0 else SignalAction.SELL
            conf = 0.56
            reason = f"Vol-surface drift regime ({trend_pct:+.2%}, IV={observed_iv:.1%}, Vega={atm_call.vega:.3f})"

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


STRATEGY_CLASSES: tuple[type[Strategy], ...] = (
    MomentumBreakoutStrategy,
    MeanReversionZScoreStrategy,
    VWAPMicrostructureStrategy,
    DualEMAMACDTrendStrategy,
    StatArbPairsStrategy,
    OptionsVolSurfaceStrategy,
)


class StrategyRegistry:
    """Manages the 6 built-in strategies plus user/AI custom strategies, versioning, and rollback."""

    def __init__(self, db: Optional[Database] = None) -> None:
        self.db = db
        self._strategies: dict[str, Strategy] = {}
        for cls in STRATEGY_CLASSES:
            strat = cls()
            if self.db:
                saved = self.db.get_strategy_config(strat.strategy_id)
                if saved:
                    strat.enabled = saved["enabled"]
                    strat.version = saved["version"]
                    strat.params = {**strat.default_params, **saved["params"]}
                else:
                    self.db.save_strategy_config(
                        strat.strategy_id,
                        enabled=True,
                        version=1,
                        params=strat.params,
                        source="default",
                        note="Initial baseline parameters",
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
