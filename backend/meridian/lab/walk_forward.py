"""Zero-leakage Walk-Forward Out-of-Sample (OOS) optimization and self-improvement lab."""

from __future__ import annotations

import itertools
import logging
import math
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Optional, Sequence

import numpy as np

from meridian.config import Settings
from meridian.db import Database
from meridian.market_data import DEFAULT_UNIVERSE, infer_asset_class
from meridian.models import (
    AssetClass,
    Bar,
    OrderSide,
    Position,
    SignalAction,
    WalkForwardFoldResult,
    WalkForwardResult,
)
from meridian.quant.indicators import atr
from meridian.risk.asset_rules import get_futures_spec, round_price_for_asset, round_qty_for_asset
from meridian.risk.manager import RiskManager
from meridian.strategies.base import Strategy
from meridian.strategies.implementations import StrategyRegistry

logger = logging.getLogger("meridian.lab.walk_forward")

_BATCH_SAFETY_FLOOR_ENABLED = 2
_DEFAULT_BENCHMARK_MIN_BARS = 120
_UNIVERSE_SPEC_MAP = {spec.symbol.upper(): spec for spec in DEFAULT_UNIVERSE}


def _clean_float(value: Any, digits: int = 4, default: float = 0.0) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return float(default)
    if not math.isfinite(num):
        return float(default)
    return round(num, digits)


def _wf_field(res: Any, key: str, default: Any = None) -> Any:
    if isinstance(res, dict):
        return res.get(key, default)
    return getattr(res, key, default)


def _dedupe_upper(values: Sequence[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in values:
        item = str(raw or "").strip().upper()
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _dedupe_str(values: Sequence[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in values:
        item = str(raw or "").strip()
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _score_and_verdict(
    *,
    tested_count: int,
    pass_rate: float,
    avg_sharpe: float,
    avg_return_pct: float,
    avg_win_rate: float,
    avg_profit_factor: float,
    max_drawdown_pct: float,
    avg_drawdown_pct: float,
    total_trades: int,
) -> tuple[float, str, str]:
    if tested_count <= 0:
        return 0.0, "watch", "No compatible symbols with sufficient bars completed evaluation"

    sharpe_term = max(-4.0, min(4.0, avg_sharpe)) * 8.0 + avg_sharpe * 0.25
    ret_term = max(-30.0, min(30.0, avg_return_pct)) * 0.8 + avg_return_pct * 0.05
    pf_term = (min(3.5, max(0.0, avg_profit_factor)) - 1.0) * 10.0 if total_trades > 0 else -5.0
    wr_term = (avg_win_rate - 0.45) * 20.0 if total_trades > 0 else 0.0
    pass_term = (pass_rate - 0.5) * 20.0
    dd_penalty = max(0.0, max_drawdown_pct - 10.0) * 0.5 + max(0.0, avg_drawdown_pct) * 0.25
    activity_term = 3.0 if total_trades >= max(1, tested_count) else (-12.0 if total_trades == 0 else 0.0)

    composite = round(
        float(sharpe_term + ret_term + pf_term + wr_term + pass_term - dd_penalty + activity_term),
        3,
    )

    if (
        (avg_sharpe < -0.25 and avg_return_pct < 0.0 and composite < 0.0)
        or (pass_rate == 0.0 and avg_return_pct < 0.0 and (avg_sharpe < 0.0 or avg_profit_factor < 1.0))
        or (max_drawdown_pct > 25.0 and avg_return_pct <= 0.0)
        or (composite <= -15.0 and avg_return_pct < 0.0)
    ):
        verdict = "prune"
        reason = (
            f"Underperforming OOS profile (avg Sharpe {avg_sharpe:.2f}, "
            f"mean ret {avg_return_pct:+.2f}%, pass rate {pass_rate:.0%}, max DD {max_drawdown_pct:.2f}%)"
        )
    elif (
        composite >= 15.0
        and pass_rate >= 0.5
        and avg_sharpe > 0.0
        and avg_return_pct > 0.0
        and max_drawdown_pct <= 25.0
    ):
        verdict = "keep"
        reason = (
            f"Strong OOS consistency (avg Sharpe {avg_sharpe:.2f}, "
            f"mean ret {avg_return_pct:+.2f}%, pass rate {pass_rate:.0%})"
        )
    elif total_trades == 0:
        verdict = "watch"
        reason = "Insufficient OOS trades across tested symbols; monitor before weighting"
    else:
        verdict = "watch"
        reason = (
            f"Mixed/borderline OOS edge (avg Sharpe {avg_sharpe:.2f}, "
            f"mean ret {avg_return_pct:+.2f}%, pass rate {pass_rate:.0%})"
        )
    return composite, verdict, reason


@dataclass
class BacktestMetrics:
    total_return_pct: float
    sharpe: float
    sortino: float
    max_drawdown_pct: float
    calmar: float
    win_rate: float
    profit_factor: float
    trade_count: int
    equity_curve: list[float]
    avg_mae_r: float = 0.0
    avg_mfe_r: float = 0.0


def _expand_param_grid(strategy: Strategy, max_combos: int = 12) -> list[dict[str, Any]]:
    grid = strategy.param_grid
    if not grid:
        return [dict(strategy.default_params)]
    keys = list(grid.keys())
    values = [grid[k] for k in keys]
    combos = []
    for prod in itertools.product(*values):
        merged = dict(strategy.default_params)
        for k, v in zip(keys, prod):
            merged[k] = v
        combos.append(merged)
        if len(combos) >= max_combos:
            break
    if dict(strategy.default_params) not in combos:
        combos[0] = dict(strategy.default_params)
    return combos


def _aggregate_htf_bars(bars: list[Bar], group_size: int = 4) -> list[Bar]:
    """Aggregate lower-timeframe bars into strictly causal higher-timeframe bars."""
    if not bars or group_size <= 1:
        return list(bars)
    out: list[Bar] = []
    for i in range(0, len(bars), group_size):
        chunk = bars[i : i + group_size]
        if not chunk:
            continue
        out.append(
            Bar(
                symbol=chunk[0].symbol,
                timestamp=chunk[-1].timestamp,
                open=chunk[0].open,
                high=max(b.high for b in chunk),
                low=min(b.low for b in chunk),
                close=chunk[-1].close,
                volume=round(sum(b.volume for b in chunk), 2),
            )
        )
    return out


def run_backtest(
    strategy: Strategy,
    symbol: str,
    bars: list[Bar],
    params: Optional[dict[str, Any]] = None,
    initial_capital: float = 100_000.0,
    commission_bps: float = 2.0,
    slippage_bps: float = 3.0,
    context: Optional[dict[str, Any]] = None,
    warmup: int = 25,
    settings: Optional[Settings] = None,
    use_risk_manager: bool = True,
) -> BacktestMetrics:
    """Strictly causal bar-by-bar simulation: signal on bar t fills on bar t+1 open."""
    n = len(bars)
    if n < warmup + 5:
        return BacktestMetrics(0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0, [initial_capital], 0.0, 0.0)

    highs = np.array([b.high for b in bars], dtype=float)
    lows = np.array([b.low for b in bars], dtype=float)
    closes = np.array([b.close for b in bars], dtype=float)
    atr_arr = atr(highs, lows, closes, 14)

    rm_settings = settings or Settings()
    rm = RiskManager(rm_settings) if use_risk_manager else None
    asset_class = infer_asset_class(symbol)
    fspec = get_futures_spec(symbol) if asset_class == AssetClass.FUTURES else None
    contract_mult = float(
        (context or {}).get(
            "contract_multiplier",
            fspec.contract_multiplier if fspec is not None else 1.0,
        )
    )
    is_fractional = asset_class in {AssetClass.CRYPTO, AssetClass.FOREX} or (
        asset_class == AssetClass.EQUITY and rm_settings.allow_fractional_equities
    )

    cash = float(initial_capital)
    pos_side: Optional[str] = None
    pos_qty = 0.0
    entry_price = 0.0
    entry_ts = ""
    stop_loss: Optional[float] = None
    take_profit: Optional[float] = None
    take_profit_1: Optional[float] = None
    high_water_mark = 0.0
    low_water_mark = 0.0
    breakeven_activated = False
    partial_tp_taken = False
    bars_held = 0
    initial_risk_per_unit = 0.0
    stop_mode = "initial"
    pos_realized_pnl = 0.0

    equity_curve: list[float] = [initial_capital]
    trade_pnls: list[float] = []
    trade_maes: list[float] = []
    trade_mfes: list[float] = []

    slip = slippage_bps / 10_000.0
    comm = commission_bps / 10_000.0

    pending_action: Optional[SignalAction] = None
    pending_sl: Optional[float] = None
    pending_tp: Optional[float] = None

    bench_all = context.get("benchmark_bars") if context else None

    def _realize_partial(exit_px: float, qty_close: float) -> float:
        nonlocal cash, pos_qty, pos_realized_pnl
        if pos_side is None or qty_close <= 0.0 or pos_qty <= 0.0:
            return 0.0
        q_c = min(pos_qty, qty_close)
        if pos_side == "long":
            fill_px = exit_px * (1.0 - slip)
            gross_pnl = (fill_px - entry_price) * q_c * contract_mult
        else:
            fill_px = exit_px * (1.0 + slip)
            gross_pnl = (entry_price - fill_px) * q_c * contract_mult
        fee = fill_px * q_c * contract_mult * comm
        net_pnl = gross_pnl - fee
        cash += net_pnl
        pos_realized_pnl += net_pnl
        pos_qty = max(0.0, pos_qty - q_c)
        return net_pnl

    def _close_pos(exit_px: float) -> None:
        nonlocal pos_side, pos_qty, entry_price, entry_ts, stop_loss, take_profit, take_profit_1
        nonlocal high_water_mark, low_water_mark, breakeven_activated, partial_tp_taken
        nonlocal bars_held, initial_risk_per_unit, stop_mode, pos_realized_pnl
        if pos_side is None or pos_qty <= 0.0:
            return
        _realize_partial(exit_px, pos_qty)
        trade_pnls.append(pos_realized_pnl)

        risk_unit = max(initial_risk_per_unit, entry_price * 0.002, 1e-9)
        if pos_side == "long":
            mae_r = max(0.0, (entry_price - low_water_mark) / risk_unit)
            mfe_r = max(0.0, (high_water_mark - entry_price) / risk_unit)
        else:
            mae_r = max(0.0, (high_water_mark - entry_price) / risk_unit)
            mfe_r = max(0.0, (entry_price - low_water_mark) / risk_unit)
        trade_maes.append(mae_r)
        trade_mfes.append(mfe_r)

        pos_side = None
        pos_qty = 0.0
        entry_price = 0.0
        entry_ts = ""
        stop_loss = None
        take_profit = None
        take_profit_1 = None
        high_water_mark = 0.0
        low_water_mark = 0.0
        breakeven_activated = False
        partial_tp_taken = False
        bars_held = 0
        initial_risk_per_unit = 0.0
        stop_mode = "initial"
        pos_realized_pnl = 0.0

    def _execute_tp1_scaleout(tp1_px: float) -> None:
        nonlocal partial_tp_taken, breakeven_activated, stop_loss, stop_mode
        if pos_side is None or partial_tp_taken:
            return
        if rm_settings.partial_tp_fraction > 0.0:
            if is_fractional:
                p_qty = round_qty_for_asset(
                    symbol,
                    asset_class,
                    pos_qty * rm_settings.partial_tp_fraction,
                    rm_settings.allow_fractional_equities,
                )
            else:
                p_qty = float(int(round(pos_qty * rm_settings.partial_tp_fraction))) if pos_qty >= 2.0 else 0.0
            if 0.0 < p_qty < pos_qty - 1e-8:
                _realize_partial(tp1_px, p_qty)
        partial_tp_taken = True
        breakeven_activated = True
        lock_mult = 0.22 if rm_settings.dynamic_stops_enabled else 0.15
        if pos_side == "long":
            lock_px = round_price_for_asset(symbol, asset_class, entry_price + initial_risk_per_unit * lock_mult)
            stop_loss = lock_px if stop_loss is None else max(stop_loss, lock_px)
        else:
            lock_px = round_price_for_asset(symbol, asset_class, max(0.0001, entry_price - initial_risk_per_unit * lock_mult))
            stop_loss = lock_px if stop_loss is None else min(stop_loss, lock_px)
        stop_mode = "tp1_lock"

    for t in range(warmup, n):
        bar = bars[t]

        # 1) Execute pending signal from bar t-1 at bar t open (no lookahead)
        if pending_action is not None and pending_action != SignalAction.HOLD:
            desired_side = "long" if pending_action == SignalAction.BUY else "short"
            if pos_side is not None and pos_side != desired_side:
                _close_pos(bar.open)
            if pos_side is None and cash > 0.0 and bar.open > 0.0:
                fill_px = bar.open * (1.0 + slip) if desired_side == "long" else bar.open * (1.0 - slip)
                if fill_px > 0.0:
                    entry_atr = max(float(atr_arr[t - 1]) if t > 0 else float(atr_arr[t]), fill_px * 0.0025)
                    if rm is not None:
                        order_side = OrderSide.BUY if desired_side == "long" else OrderSide.SELL
                        try:
                            sizing = rm.size_position(
                                equity=max(1.0, cash),
                                entry_price=fill_px,
                                atr=entry_atr,
                                side=order_side,
                                contract_multiplier=contract_mult,
                                asset_class=asset_class,
                                symbol=symbol,
                            )
                            qty = float(sizing.final_qty)
                            sl_init = sizing.stop_loss
                            tp_init = sizing.take_profit
                            need_fallback = (
                                qty <= 0.0
                                or (
                                    not is_fractional
                                    and (
                                        (asset_class != AssetClass.FUTURES and qty * fill_px * contract_mult > cash * max(1.0, rm_settings.max_gross_leverage))
                                        or (asset_class == AssetClass.FUTURES and ((sizing.margin_cap_qty is not None and sizing.margin_cap_qty < 1.0) or sizing.required_margin > cash))
                                    )
                                )
                            )
                            if need_fallback:
                                qty = (cash * 0.20) / max(fill_px * contract_mult, 1e-9)
                        except ValueError:
                            qty = (cash * 0.20) / max(fill_px * contract_mult, 1e-9)
                            sl_init = pending_sl
                            tp_init = pending_tp

                        if qty > 0.0:
                            fee = fill_px * qty * contract_mult * comm
                            cash -= fee
                            pos_side = desired_side
                            pos_qty = qty
                            entry_price = fill_px
                            entry_ts = bar.timestamp
                            stop_loss = sl_init
                            take_profit = tp_init
                            initial_risk_per_unit = max(
                                abs(fill_px - stop_loss) if stop_loss is not None else entry_atr * rm_settings.atr_sl_mult,
                                fill_px * 0.002,
                            )
                            take_profit_1 = None
                            if rm_settings.partial_tp_r > 0.0 and initial_risk_per_unit > 0.0:
                                cand_tp1 = (
                                    fill_px + initial_risk_per_unit * rm_settings.partial_tp_r
                                    if desired_side == "long"
                                    else max(0.0001, fill_px - initial_risk_per_unit * rm_settings.partial_tp_r)
                                )
                                if take_profit is None or (
                                    (desired_side == "long" and cand_tp1 < take_profit)
                                    or (desired_side == "short" and cand_tp1 > take_profit)
                                ):
                                    take_profit_1 = round_price_for_asset(symbol, asset_class, cand_tp1)
                            high_water_mark = fill_px
                            low_water_mark = fill_px
                            breakeven_activated = False
                            partial_tp_taken = False
                            bars_held = 0
                            stop_mode = "initial"
                            pos_realized_pnl = -fee
                    else:
                        notional = cash * 0.20  # Fixed 20% allocation per backtest leg for stability
                        if notional > 0:
                            qty = notional / max(fill_px * contract_mult, 1e-9)
                            fee = fill_px * qty * contract_mult * comm
                            cash -= fee
                            pos_side = desired_side
                            pos_qty = qty
                            entry_price = fill_px
                            entry_ts = bar.timestamp
                            stop_loss = pending_sl
                            take_profit = pending_tp
                            take_profit_1 = None
                            initial_risk_per_unit = max(
                                abs(fill_px - stop_loss) if stop_loss is not None else entry_atr * 1.8,
                                fill_px * 0.002,
                            )
                            high_water_mark = fill_px
                            low_water_mark = fill_px
                            breakeven_activated = False
                            partial_tp_taken = False
                            bars_held = 0
                            stop_mode = "initial"
                            pos_realized_pnl = -fee
            pending_action = None

        # 2) Check intrabar SL / TP1 / TP2 + update trailing stop at close
        if pos_side is not None:
            bars_held += 1
            cur_atr = max(float(atr_arr[t]), bar.close * 0.002)
            if rm is not None:
                if pos_side == "long":
                    if stop_loss is not None and bar.low <= stop_loss:
                        low_water_mark = min(low_water_mark, stop_loss)
                        _close_pos(stop_loss)
                    else:
                        low_water_mark = min(low_water_mark, bar.low)
                        if not partial_tp_taken and take_profit_1 is not None and bar.high >= take_profit_1:
                            high_water_mark = max(high_water_mark, take_profit_1)
                            _execute_tp1_scaleout(take_profit_1)
                        if pos_side is not None and take_profit is not None and bar.high >= take_profit:
                            high_water_mark = max(high_water_mark, take_profit)
                            _close_pos(take_profit)
                        elif pos_side is not None:
                            high_water_mark = max(high_water_mark, bar.high)
                            pos_obj = Position(
                                symbol=symbol,
                                asset_class=asset_class,
                                qty=pos_qty,
                                side=pos_side,
                                avg_entry_price=entry_price,
                                market_price=bar.close,
                                contract_multiplier=contract_mult,
                                stop_loss=stop_loss,
                                take_profit=take_profit,
                                take_profit_1=take_profit_1,
                                partial_tp_taken=partial_tp_taken,
                                bars_held=bars_held,
                                initial_risk_per_unit=initial_risk_per_unit,
                                high_water_mark=high_water_mark,
                                low_water_mark=low_water_mark,
                                breakeven_activated=breakeven_activated,
                                stop_mode=stop_mode,
                                opened_at=entry_ts or bar.timestamp,
                                updated_at=bar.timestamp,
                            )
                            upd = rm.update_trailing_levels(
                                pos_obj,
                                bar.close,
                                cur_atr,
                                bars_held=bars_held,
                                dynamic_stops=rm_settings.dynamic_stops_enabled,
                            )
                            if upd.trigger == "stop_loss":
                                _close_pos(stop_loss if stop_loss is not None else bar.close)
                            elif upd.trigger == "take_profit":
                                _close_pos(take_profit if take_profit is not None else bar.close)
                            elif upd.trigger in {"stale_exit", "expiration_exit"}:
                                _close_pos(bar.close)
                            else:
                                if upd.trigger == "partial_take_profit" and not partial_tp_taken:
                                    _execute_tp1_scaleout(take_profit_1 if take_profit_1 is not None else bar.close)
                                stop_loss = upd.stop_loss
                                take_profit = upd.take_profit
                                breakeven_activated = upd.breakeven_activated
                                partial_tp_taken = upd.partial_tp_taken
                                stop_mode = upd.stop_mode
                                if upd.high_water_mark is not None:
                                    high_water_mark = max(high_water_mark, upd.high_water_mark)
                                if upd.low_water_mark is not None:
                                    low_water_mark = min(low_water_mark, upd.low_water_mark)
                else:
                    if stop_loss is not None and bar.high >= stop_loss:
                        high_water_mark = max(high_water_mark, stop_loss)
                        _close_pos(stop_loss)
                    else:
                        high_water_mark = max(high_water_mark, bar.high)
                        if not partial_tp_taken and take_profit_1 is not None and bar.low <= take_profit_1:
                            low_water_mark = min(low_water_mark, take_profit_1)
                            _execute_tp1_scaleout(take_profit_1)
                        if pos_side is not None and take_profit is not None and bar.low <= take_profit:
                            low_water_mark = min(low_water_mark, take_profit)
                            _close_pos(take_profit)
                        elif pos_side is not None:
                            low_water_mark = min(low_water_mark, bar.low)
                            pos_obj = Position(
                                symbol=symbol,
                                asset_class=asset_class,
                                qty=pos_qty,
                                side=pos_side,
                                avg_entry_price=entry_price,
                                market_price=bar.close,
                                contract_multiplier=contract_mult,
                                stop_loss=stop_loss,
                                take_profit=take_profit,
                                take_profit_1=take_profit_1,
                                partial_tp_taken=partial_tp_taken,
                                bars_held=bars_held,
                                initial_risk_per_unit=initial_risk_per_unit,
                                high_water_mark=high_water_mark,
                                low_water_mark=low_water_mark,
                                breakeven_activated=breakeven_activated,
                                stop_mode=stop_mode,
                                opened_at=entry_ts or bar.timestamp,
                                updated_at=bar.timestamp,
                            )
                            upd = rm.update_trailing_levels(
                                pos_obj,
                                bar.close,
                                cur_atr,
                                bars_held=bars_held,
                                dynamic_stops=rm_settings.dynamic_stops_enabled,
                            )
                            if upd.trigger == "stop_loss":
                                _close_pos(stop_loss if stop_loss is not None else bar.close)
                            elif upd.trigger == "take_profit":
                                _close_pos(take_profit if take_profit is not None else bar.close)
                            elif upd.trigger in {"stale_exit", "expiration_exit"}:
                                _close_pos(bar.close)
                            else:
                                if upd.trigger == "partial_take_profit" and not partial_tp_taken:
                                    _execute_tp1_scaleout(take_profit_1 if take_profit_1 is not None else bar.close)
                                stop_loss = upd.stop_loss
                                take_profit = upd.take_profit
                                breakeven_activated = upd.breakeven_activated
                                partial_tp_taken = upd.partial_tp_taken
                                stop_mode = upd.stop_mode
                                if upd.high_water_mark is not None:
                                    high_water_mark = max(high_water_mark, upd.high_water_mark)
                                if upd.low_water_mark is not None:
                                    low_water_mark = min(low_water_mark, upd.low_water_mark)
            else:
                if pos_side == "long":
                    if stop_loss is not None and bar.low <= stop_loss:
                        low_water_mark = min(low_water_mark, stop_loss)
                        _close_pos(stop_loss)
                    elif take_profit is not None and bar.high >= take_profit:
                        low_water_mark = min(low_water_mark, bar.low)
                        high_water_mark = max(high_water_mark, take_profit)
                        _close_pos(take_profit)
                    else:
                        low_water_mark = min(low_water_mark, bar.low)
                        high_water_mark = max(high_water_mark, bar.high)
                        trail = bar.close - float(atr_arr[t]) * 1.8
                        if stop_loss is None or trail > stop_loss:
                            stop_loss = trail
                else:
                    if stop_loss is not None and bar.high >= stop_loss:
                        high_water_mark = max(high_water_mark, stop_loss)
                        _close_pos(stop_loss)
                    elif take_profit is not None and bar.low <= take_profit:
                        high_water_mark = max(high_water_mark, bar.high)
                        low_water_mark = min(low_water_mark, take_profit)
                        _close_pos(take_profit)
                    else:
                        high_water_mark = max(high_water_mark, bar.high)
                        low_water_mark = min(low_water_mark, bar.low)
                        trail = bar.close + float(atr_arr[t]) * 1.8
                        if stop_loss is None or trail < stop_loss:
                            stop_loss = trail

        # 3) Mark-to-market equity
        unrealized = 0.0
        if pos_side == "long":
            unrealized = (bar.close - entry_price) * pos_qty * contract_mult
        elif pos_side == "short":
            unrealized = (entry_price - bar.close) * pos_qty * contract_mult
        equity_curve.append(max(1.0, cash + unrealized))

        # 4) Evaluate strategy strictly on causal slice bars[:t+1]
        if t < n - 1:
            start_idx = max(0, t - 119)
            causal_bars = bars[start_idx : t + 1]
            htf_bars = _aggregate_htf_bars(causal_bars, group_size=4)
            causal_ctx: dict[str, Any] = {
                "htf_bars": htf_bars,
                "htf_timeframe": "4h",
            }
            if context and "implied_vol" in context:
                causal_ctx["implied_vol"] = context["implied_vol"]
            if isinstance(bench_all, list):
                causal_ctx["benchmark_symbol"] = context.get("benchmark_symbol", "PAIR") if context else "PAIR"
                causal_ctx["benchmark_bars"] = bench_all[start_idx : t + 1]
            sig = strategy.evaluate(symbol, causal_bars, params=params, context=causal_ctx)
            if sig.action != SignalAction.HOLD:
                pending_action = sig.action
                pending_sl = sig.stop_loss
                pending_tp = sig.take_profit

    # Close any residual open position at final close
    if pos_side is not None:
        _close_pos(bars[-1].close)
        equity_curve[-1] = max(1.0, cash)

    eq = np.array(equity_curve, dtype=float)
    total_ret_pct = ((eq[-1] - initial_capital) / initial_capital) * 100.0
    rets = np.diff(eq) / np.maximum(eq[:-1], 1e-9)

    ann_factor = math.sqrt(252.0 * 24.0)
    mean_r = float(np.mean(rets)) if len(rets) else 0.0
    std_r = float(np.std(rets, ddof=1)) if len(rets) > 1 else 0.0
    sharpe = (mean_r / std_r * ann_factor) if std_r > 1e-12 else 0.0

    downside = rets[rets < 0.0]
    down_std = float(np.std(downside, ddof=1)) if len(downside) > 1 else (float(abs(downside[0])) if len(downside) == 1 else 0.0)
    sortino = (mean_r / down_std * ann_factor) if down_std > 1e-12 else sharpe

    peaks = np.maximum.accumulate(eq)
    dd = (peaks - eq) / np.maximum(peaks, 1e-9)
    max_dd_pct = float(np.max(dd) * 100.0) if len(dd) else 0.0
    calmar = (total_ret_pct / max_dd_pct) if max_dd_pct > 1e-6 else total_ret_pct

    wins = [p for p in trade_pnls if p > 0.0]
    losses = [abs(p) for p in trade_pnls if p < 0.0]
    trade_count = len(trade_pnls)
    win_rate = (len(wins) / trade_count) if trade_count > 0 else 0.0
    sum_wins = sum(wins)
    sum_losses = sum(losses)
    if sum_losses > 1e-9:
        profit_factor = min(99.0, sum_wins / sum_losses)
    elif sum_wins > 0:
        profit_factor = 99.0
    else:
        profit_factor = 1.0

    avg_mae_r = float(np.mean(trade_maes)) if trade_maes else 0.0
    avg_mfe_r = float(np.mean(trade_mfes)) if trade_mfes else 0.0

    return BacktestMetrics(
        total_return_pct=round(total_ret_pct, 4),
        sharpe=round(sharpe, 4),
        sortino=round(sortino, 4),
        max_drawdown_pct=round(max_dd_pct, 4),
        calmar=round(calmar, 4),
        win_rate=round(win_rate, 4),
        profit_factor=round(profit_factor, 4),
        trade_count=trade_count,
        equity_curve=[round(float(x), 2) for x in eq],
        avg_mae_r=round(avg_mae_r, 4),
        avg_mfe_r=round(avg_mfe_r, 4),
    )


class WalkForwardLab:
    """Zero-leakage Walk-Forward Out-of-Sample optimization & strategy promotion engine."""

    def __init__(
        self,
        registry: StrategyRegistry,
        db: Optional[Database] = None,
        settings: Optional[Settings] = None,
        market_data: Optional[Any] = None,
    ) -> None:
        self.registry = registry
        self.db = db
        self.settings = settings
        self.market_data = market_data

    def run_walk_forward(
        self,
        strategy_id: str,
        symbol: str,
        bars: list[Bar],
        n_folds: int = 4,
        train_ratio: float = 0.7,
        embargo_bars: int = 2,
        auto_promote: bool = False,
        initial_capital: float = 100_000.0,
        context: Optional[dict[str, Any]] = None,
    ) -> WalkForwardResult:
        strategy = self.registry.get(strategy_id)
        n = len(bars)
        if n < 120:
            raise ValueError(f"Need at least 120 bars for walk-forward optimization, got {n}")

        param_candidates = _expand_param_grid(strategy)
        fold_span = max(60, int(n * 0.55))
        step = max(15, (n - fold_span) // max(1, n_folds))

        folds: list[WalkForwardFoldResult] = []
        oos_returns: list[float] = []
        oos_sharpes: list[float] = []
        oos_sortinos: list[float] = []
        oos_dds: list[float] = []
        oos_win_rates: list[float] = []
        oos_pfs: list[float] = []
        total_oos_trades = 0
        baseline_oos_sharpes: list[float] = []
        baseline_oos_returns: list[float] = []
        param_scores: list[tuple[float, dict[str, Any]]] = []

        for f_idx in range(n_folds):
            win_start = min(f_idx * step, max(0, n - fold_span))
            win_end = min(n, win_start + fold_span) if f_idx < n_folds - 1 else n
            win_len = win_end - win_start
            train_len = max(45, int(win_len * train_ratio))
            train_start = win_start
            train_end = train_start + train_len
            test_start = train_end + embargo_bars
            test_end = win_end

            if test_end - test_start < 20:
                test_start = max(train_end + embargo_bars, win_end - 30)
                train_end = test_start - embargo_bars
                if train_end - train_start < 35:
                    raise ValueError("Window too small for strict embargo separation")

            # Strict zero-leakage assertion
            assert train_end + embargo_bars <= test_start, "IS/OOS leakage detected"

            train_bars = bars[train_start:train_end]
            # Include short warmup prefix prior to test_start so indicators warm up without using future bars,
            # while run_backtest only trades from test_start onward.
            warmup_prefix = 25
            slice_start = max(0, test_start - warmup_prefix)
            test_bars_with_warmup = bars[slice_start:test_end]
            actual_warmup = test_start - slice_start

            best_params = dict(strategy.default_params)
            best_score = -1e9
            best_is_metrics: Optional[BacktestMetrics] = None

            for cand in param_candidates:
                m = run_backtest(
                    strategy,
                    symbol,
                    train_bars,
                    params=cand,
                    initial_capital=initial_capital,
                    context=context,
                    warmup=25,
                    settings=self.settings,
                )
                # Score rewards Sharpe + return while penalizing zero-trade solutions
                trade_bonus = 0.25 if m.trade_count >= 2 else -1.0
                score = m.sharpe + 0.15 * m.total_return_pct - 0.05 * m.max_drawdown_pct + trade_bonus
                if score > best_score:
                    best_score = score
                    best_params = dict(cand)
                    best_is_metrics = m

            assert best_is_metrics is not None

            oos_m = run_backtest(
                strategy,
                symbol,
                test_bars_with_warmup,
                params=best_params,
                initial_capital=initial_capital,
                context=context,
                warmup=actual_warmup,
                settings=self.settings,
            )
            base_oos = run_backtest(
                strategy,
                symbol,
                test_bars_with_warmup,
                params=strategy.default_params,
                initial_capital=initial_capital,
                context=context,
                warmup=actual_warmup,
                settings=self.settings,
            )

            folds.append(
                WalkForwardFoldResult(
                    fold=f_idx + 1,
                    train_start_idx=train_start,
                    train_end_idx=train_end,
                    test_start_idx=test_start,
                    test_end_idx=test_end,
                    best_params=best_params,
                    is_sharpe=best_is_metrics.sharpe,
                    is_return_pct=best_is_metrics.total_return_pct,
                    oos_sharpe=oos_m.sharpe,
                    oos_sortino=oos_m.sortino,
                    oos_return_pct=oos_m.total_return_pct,
                    oos_max_drawdown_pct=oos_m.max_drawdown_pct,
                    oos_win_rate=oos_m.win_rate,
                    oos_profit_factor=oos_m.profit_factor,
                    oos_trade_count=oos_m.trade_count,
                )
            )
            oos_returns.append(oos_m.total_return_pct)
            oos_sharpes.append(oos_m.sharpe)
            oos_sortinos.append(oos_m.sortino)
            oos_dds.append(oos_m.max_drawdown_pct)
            oos_win_rates.append(oos_m.win_rate)
            oos_pfs.append(oos_m.profit_factor)
            total_oos_trades += oos_m.trade_count
            baseline_oos_sharpes.append(base_oos.sharpe)
            baseline_oos_returns.append(base_oos.total_return_pct)
            param_scores.append((oos_m.sharpe + 0.1 * oos_m.total_return_pct, best_params))

        agg_oos_sharpe = round(float(np.mean(oos_sharpes)), 4)
        agg_oos_sortino = round(float(np.mean(oos_sortinos)), 4)
        agg_oos_return = round(float(np.sum(oos_returns)), 4)
        agg_oos_dd = round(float(np.max(oos_dds)), 4)
        agg_win_rate = round(float(np.mean(oos_win_rates)), 4)
        agg_pf = round(float(np.mean(oos_pfs)), 4)
        base_sharpe = round(float(np.mean(baseline_oos_sharpes)), 4)
        base_ret = round(float(np.sum(baseline_oos_returns)), 4)

        avg_is_ret = float(np.mean([f.is_return_pct for f in folds]))
        avg_oos_ret = float(np.mean([f.oos_return_pct for f in folds]))
        if abs(avg_is_ret) > 1e-4:
            wfe = round(max(-2.0, min(3.0, avg_oos_ret / abs(avg_is_ret))), 4)
        else:
            wfe = 1.0 if avg_oos_ret >= 0.0 else 0.0

        profitable_folds = sum(1 for f in folds if f.oos_return_pct >= 0.0)
        recommended_params = max(param_scores, key=lambda x: x[0])[1]

        gate_reasons: list[str] = []
        passes_gate = True
        if total_oos_trades < 1:
            passes_gate = False
            gate_reasons.append("Insufficient OOS trades (< 1)")
        if agg_oos_sharpe < base_sharpe - 0.15 and agg_oos_return < base_ret:
            passes_gate = False
            gate_reasons.append("Candidate OOS Sharpe & Return underperformed baseline")
        if agg_oos_dd > 25.0:
            passes_gate = False
            gate_reasons.append(f"Max OOS drawdown {agg_oos_dd:.2f}% exceeds 25% limit")
        if passes_gate:
            gate_reasons.append("Passed OOS stability, drawdown, and benchmark gate")

        run_id = f"wf-{uuid.uuid4().hex[:10]}"
        created_at = datetime.now(timezone.utc).isoformat()
        promoted = False

        if auto_promote and passes_gate:
            self.registry.update_params(
                strategy_id,
                recommended_params,
                source="walk_forward_auto",
                note=f"Auto-promoted from {run_id} (OOS Sharpe {agg_oos_sharpe:.2f})",
            )
            promoted = True

        result = WalkForwardResult(
            run_id=run_id,
            strategy_id=strategy_id,
            symbol=symbol.upper(),
            n_folds=n_folds,
            train_ratio=train_ratio,
            embargo_bars=embargo_bars,
            folds=folds,
            recommended_params=recommended_params,
            baseline_oos_sharpe=base_sharpe,
            baseline_oos_return_pct=base_ret,
            oos_sharpe=agg_oos_sharpe,
            oos_sortino=agg_oos_sortino,
            oos_return_pct=agg_oos_return,
            oos_max_drawdown_pct=agg_oos_dd,
            oos_win_rate=agg_win_rate,
            oos_profit_factor=agg_pf,
            oos_trade_count=total_oos_trades,
            wfe=wfe,
            profitable_folds=profitable_folds,
            passes_gate=passes_gate,
            gate_reasons=gate_reasons,
            promoted=promoted,
            created_at=created_at,
        )

        if self.db:
            self.db.save_lab_run(
                run_id=run_id,
                strategy_id=strategy_id,
                symbol=symbol.upper(),
                result=result.model_dump(),
                promoted=promoted,
                created_at=created_at,
            )

        return result

    def promote_run(self, run_id: str) -> WalkForwardResult:
        if not self.db:
            raise RuntimeError("Database required to promote lab runs")
        raw = self.db.get_lab_run(run_id)
        if not raw:
            raise ValueError(f"Lab run {run_id} not found")
        res = WalkForwardResult(**raw)
        if not res.promoted:
            self.registry.update_params(
                res.strategy_id,
                res.recommended_params,
                source="walk_forward_manual",
                note=f"Promoted champion from {res.run_id} (OOS Sharpe {res.oos_sharpe:.2f})",
            )
            res.promoted = True
            self.db.save_lab_run(
                run_id=res.run_id,
                strategy_id=res.strategy_id,
                symbol=res.symbol,
                result=res.model_dump(),
                promoted=True,
                created_at=res.created_at,
            )
        return res

    def get_last_benchmark(self) -> Optional[dict[str, Any]]:
        """Retrieve the most recently persisted batch benchmark report from engine_state."""
        if self.db is None:
            return None
        try:
            if hasattr(self.db, "get_state"):
                data = self.db.get_state("last_wf_benchmark")
            elif hasattr(self.db, "get_engine_state"):
                data = self.db.get_engine_state("last_wf_benchmark")
            else:
                return None
            return data if isinstance(data, dict) else None
        except Exception as exc:
            logger.warning("Failed to load last walk-forward benchmark state: %s", exc)
            return None

    def _enabled_strategy_ids(self) -> list[str]:
        if hasattr(self.registry, "enabled_ids"):
            return list(self.registry.enabled_ids())
        if hasattr(self.registry, "list_strategies"):
            return [s.strategy_id for s in self.registry.list_strategies() if getattr(s, "enabled", True)]
        if hasattr(self.registry, "_strategies"):
            return [sid for sid, st in self.registry._strategies.items() if getattr(st, "enabled", True)]
        return []

    def _registered_strategy_ids(self, include_disabled: bool = True) -> list[str]:
        if hasattr(self.registry, "list_strategies"):
            return [
                s.strategy_id
                for s in self.registry.list_strategies()
                if include_disabled or getattr(s, "enabled", True)
            ]
        if hasattr(self.registry, "_strategies"):
            return [
                sid
                for sid, st in self.registry._strategies.items()
                if include_disabled or getattr(st, "enabled", True)
            ]
        return self._enabled_strategy_ids()

    def _load_db_instruments(self) -> dict[str, dict[str, Any]]:
        if self.db is None or not hasattr(self.db, "list_instruments"):
            return {}
        try:
            rows = self.db.list_instruments() or []
            return {
                str(r.get("symbol", "")).strip().upper(): r
                for r in rows
                if isinstance(r, dict) and r.get("symbol")
            }
        except Exception:
            return {}

    @staticmethod
    def _resolve_asset_class(
        symbol: str,
        md: Optional[Any],
        db_instruments: dict[str, dict[str, Any]],
    ) -> AssetClass:
        sym = symbol.upper()
        if md is not None and hasattr(md, "get_asset_class"):
            try:
                raw_ac = md.get_asset_class(sym)
                if isinstance(raw_ac, AssetClass):
                    return raw_ac
                return AssetClass(str(raw_ac).strip().lower())
            except Exception:
                pass
        inst = db_instruments.get(sym)
        if inst and inst.get("asset_class"):
            try:
                return AssetClass(str(inst["asset_class"]).strip().lower())
            except ValueError:
                pass
        spec = _UNIVERSE_SPEC_MAP.get(sym)
        if spec is not None:
            return spec.asset_class
        return infer_asset_class(sym)

    @staticmethod
    def _resolve_pair_benchmark(
        symbol: str,
        md: Optional[Any],
        db_instruments: dict[str, dict[str, Any]],
    ) -> Optional[str]:
        sym = symbol.upper()
        if md is not None and hasattr(md, "get_pair_benchmark"):
            try:
                bench = md.get_pair_benchmark(sym)
                if bench:
                    return str(bench).strip().upper()
            except Exception:
                pass
        inst = db_instruments.get(sym)
        if inst and inst.get("pair_benchmark"):
            return str(inst["pair_benchmark"]).strip().upper()
        spec = _UNIVERSE_SPEC_MAP.get(sym)
        return spec.pair_benchmark if spec is not None else None

    def _load_symbol_bars(
        self,
        symbol: str,
        timeframe: str,
        limit: int,
        norm_bars_map: Optional[dict[str, list[Bar]]],
        md: Optional[Any],
    ) -> list[Bar]:
        sym = symbol.upper()
        if norm_bars_map is not None and sym in norm_bars_map:
            return list(norm_bars_map[sym] or [])
        if md is not None and hasattr(md, "get_bars"):
            try:
                res = md.get_bars(sym, limit=limit, timeframe=timeframe)
                return list(res or [])
            except TypeError:
                try:
                    res = md.get_bars(sym, limit)
                    return list(res or [])
                except TypeError:
                    res = md.get_bars(sym)
                    return list(res or [])
        if self.db is not None and hasattr(self.db, "list_market_bars"):
            try:
                return list(self.db.list_market_bars(sym, timeframe=timeframe, limit=limit) or [])
            except TypeError:
                return list(self.db.list_market_bars(sym, timeframe, limit=limit) or [])
        return []

    def _resolve_target_symbols(
        self,
        symbols: Optional[Sequence[str]],
        norm_bars_map: Optional[dict[str, list[Bar]]],
        md: Optional[Any],
        watchlist_category: Optional[str],
        watchlist_id: Optional[str],
    ) -> list[str]:
        if symbols is not None:
            return _dedupe_upper(symbols)
        if norm_bars_map is not None:
            return _dedupe_upper(list(norm_bars_map.keys()))

        wl_syms: list[str] = []
        if self.db is not None:
            if watchlist_id and hasattr(self.db, "get_watchlist"):
                try:
                    wl = self.db.get_watchlist(watchlist_id)
                    if isinstance(wl, dict):
                        wl_syms.extend(wl.get("symbols") or [])
                except Exception:
                    pass
            elif hasattr(self.db, "list_watchlists"):
                try:
                    wls = (
                        self.db.list_watchlists(category=watchlist_category)
                        if watchlist_category is not None
                        else self.db.list_watchlists()
                    )
                    for wl in wls or []:
                        if isinstance(wl, dict):
                            wl_syms.extend(wl.get("symbols") or [])
                except Exception:
                    pass
        if wl_syms:
            return _dedupe_upper(wl_syms)

        if md is not None and hasattr(md, "symbols"):
            try:
                return _dedupe_upper(md.symbols() or [])
            except Exception:
                pass

        if self.db is not None and hasattr(self.db, "list_datasets"):
            try:
                ds_syms = [
                    str(row.get("symbol", ""))
                    for row in (self.db.list_datasets() or [])
                    if isinstance(row, dict)
                ]
                deduped = _dedupe_upper(ds_syms)
                if deduped:
                    return deduped
            except Exception:
                pass

        return []

    def run_batch_benchmark(
        self,
        symbols: Optional[Sequence[str]] = None,
        strategy_ids: Optional[Sequence[str]] = None,
        bars_by_symbol: Optional[dict[str, list[Bar]]] = None,
        market_data: Optional[Any] = None,
        timeframe: Optional[str] = None,
        n_folds: int = 3,
        train_ratio: float = 0.7,
        embargo_bars: int = 2,
        initial_capital: Optional[float] = None,
        bars_limit: int = 340,
        min_bars: int = _DEFAULT_BENCHMARK_MIN_BARS,
        auto_prune: bool = False,
        auto_promote: bool = False,
        include_disabled: bool = True,
        watchlist_category: Optional[str] = None,
        watchlist_id: Optional[str] = None,
        context_by_symbol: Optional[dict[str, dict[str, Any]]] = None,
        persist: bool = True,
    ) -> dict[str, Any]:
        """Run Walk-Forward OOS benchmark across compatible watchlist symbols and strategies.

        Each (strategy_id, symbol) evaluation is isolated so individual failures or
        insufficient bar histories never abort the batch. Returns an aggregated
        leaderboard, per-pair results, failure diagnostics, optional auto-prune
        outcomes (respecting a strict >= 2 enabled strategy safety floor), and
        persists the report to engine_state['last_wf_benchmark'] when DB is present.
        """
        t_start = time.perf_counter()
        timestamp = datetime.now(timezone.utc).isoformat()
        benchmark_id = f"wfb-{uuid.uuid4().hex[:10]}"

        md = market_data if market_data is not None else self.market_data
        raw_tf = (
            timeframe
            or (getattr(md, "bar_timeframe", None) if md is not None else None)
            or (getattr(self.settings, "bar_timeframe", None) if self.settings is not None else None)
            or "1h"
        )
        tf = str(raw_tf).strip().lower() or "1h"

        if initial_capital is not None:
            cap = max(1.0, float(initial_capital))
        elif self.settings is not None:
            cap = max(1.0, float(self.settings.initial_capital))
        else:
            cap = 100_000.0

        req_min_bars = max(1, int(min_bars))
        norm_bars_map: Optional[dict[str, list[Bar]]] = (
            {str(k).strip().upper(): list(v or []) for k, v in bars_by_symbol.items() if str(k).strip()}
            if bars_by_symbol is not None
            else None
        )
        norm_ctx_map: dict[str, dict[str, Any]] = (
            {str(k).strip().upper(): dict(v) for k, v in context_by_symbol.items() if str(k).strip() and isinstance(v, dict)}
            if context_by_symbol
            else {}
        )

        symbols_requested = self._resolve_target_symbols(
            symbols=symbols,
            norm_bars_map=norm_bars_map,
            md=md,
            watchlist_category=watchlist_category,
            watchlist_id=watchlist_id,
        )
        target_strategies = (
            _dedupe_str(strategy_ids)
            if strategy_ids is not None
            else self._registered_strategy_ids(include_disabled=include_disabled)
        )

        db_instruments = self._load_db_instruments()

        loaded_bars: dict[str, list[Bar]] = {}
        asset_classes: dict[str, AssetClass] = {}
        symbols_tested: list[str] = []
        skipped_symbols: list[dict[str, Any]] = []

        for sym in symbols_requested:
            try:
                sym_bars = self._load_symbol_bars(
                    symbol=sym,
                    timeframe=tf,
                    limit=max(req_min_bars, int(bars_limit)),
                    norm_bars_map=norm_bars_map,
                    md=md,
                )
            except Exception as exc:
                skipped_symbols.append(
                    {
                        "symbol": sym,
                        "bar_count": 0,
                        "required_bars": req_min_bars,
                        "reason": f"Failed loading bars: {exc}",
                    }
                )
                continue

            if len(sym_bars) < req_min_bars:
                skipped_symbols.append(
                    {
                        "symbol": sym,
                        "bar_count": len(sym_bars),
                        "required_bars": req_min_bars,
                        "reason": f"Insufficient history ({len(sym_bars)} < {req_min_bars} bars)",
                    }
                )
                continue

            loaded_bars[sym] = sym_bars
            asset_classes[sym] = self._resolve_asset_class(sym, md, db_instruments)
            symbols_tested.append(sym)

        bench_cache: dict[str, list[Bar]] = {}
        pair_results: list[dict[str, Any]] = []
        failures: list[dict[str, Any]] = []
        pairs_attempted = 0
        pairs_incompatible = 0

        strategy_meta: dict[str, dict[str, Any]] = {}
        by_strategy_ok: dict[str, list[dict[str, Any]]] = {sid: [] for sid in target_strategies}
        by_strategy_fail: dict[str, list[dict[str, Any]]] = {sid: [] for sid in target_strategies}

        for sid in target_strategies:
            try:
                strat = self.registry.get(sid)
            except Exception as exc:
                err_rec = {
                    "strategy_id": sid,
                    "symbol": "*",
                    "asset_class": "unknown",
                    "error": str(exc),
                    "error_type": type(exc).__name__,
                }
                failures.append(err_rec)
                by_strategy_fail[sid].append(err_rec)
                strategy_meta[sid] = {
                    "strategy_name": sid,
                    "category": "Unknown",
                    "enabled": False,
                }
                continue

            strategy_meta[sid] = {
                "strategy_name": str(getattr(strat, "name", sid)),
                "category": str(getattr(strat, "category", "Quantitative")),
                "enabled": bool(getattr(strat, "enabled", True)),
            }
            supported_raw = getattr(strat, "supported_assets", None) or []
            supported_ac = {
                str(getattr(ac, "value", ac)).strip().lower()
                for ac in supported_raw
            }

            for sym in symbols_tested:
                ac = asset_classes[sym]
                if supported_ac and ac.value.lower() not in supported_ac:
                    pairs_incompatible += 1
                    continue

                pairs_attempted += 1
                bars = loaded_bars[sym]

                pair_ctx: Optional[dict[str, Any]] = dict(norm_ctx_map[sym]) if sym in norm_ctx_map else None
                if pair_ctx is None:
                    bench_sym = self._resolve_pair_benchmark(sym, md, db_instruments)
                    if bench_sym:
                        if bench_sym not in bench_cache:
                            if bench_sym in loaded_bars:
                                bench_cache[bench_sym] = loaded_bars[bench_sym]
                            else:
                                try:
                                    bench_cache[bench_sym] = self._load_symbol_bars(
                                        symbol=bench_sym,
                                        timeframe=tf,
                                        limit=max(len(bars), int(bars_limit)),
                                        norm_bars_map=norm_bars_map,
                                        md=md,
                                    )
                                except Exception:
                                    bench_cache[bench_sym] = []
                        b_bars = bench_cache[bench_sym]
                        if len(b_bars) >= 55:
                            pair_ctx = {
                                "benchmark_symbol": bench_sym,
                                "benchmark_bars": b_bars[-len(bars) :] if len(b_bars) >= len(bars) else b_bars,
                            }

                try:
                    wf_res = self.run_walk_forward(
                        strategy_id=sid,
                        symbol=sym,
                        bars=bars,
                        n_folds=n_folds,
                        train_ratio=train_ratio,
                        embargo_bars=embargo_bars,
                        auto_promote=auto_promote,
                        initial_capital=cap,
                        context=pair_ctx,
                    )
                    pair_entry = {
                        "run_id": str(_wf_field(wf_res, "run_id", "")),
                        "strategy_id": sid,
                        "symbol": sym,
                        "asset_class": ac.value,
                        "bar_count": len(bars),
                        "n_folds": int(_wf_field(wf_res, "n_folds", n_folds)),
                        "oos_sharpe": _clean_float(_wf_field(wf_res, "oos_sharpe", 0.0), 4),
                        "oos_sortino": _clean_float(_wf_field(wf_res, "oos_sortino", 0.0), 4),
                        "oos_return_pct": _clean_float(_wf_field(wf_res, "oos_return_pct", 0.0), 4),
                        "oos_max_drawdown_pct": _clean_float(_wf_field(wf_res, "oos_max_drawdown_pct", 0.0), 4),
                        "oos_win_rate": _clean_float(_wf_field(wf_res, "oos_win_rate", 0.0), 4),
                        "oos_profit_factor": _clean_float(_wf_field(wf_res, "oos_profit_factor", 1.0), 4, 1.0),
                        "oos_trade_count": int(_wf_field(wf_res, "oos_trade_count", 0) or 0),
                        "wfe": _clean_float(_wf_field(wf_res, "wfe", 0.0), 4),
                        "profitable_folds": int(_wf_field(wf_res, "profitable_folds", 0) or 0),
                        "passes_gate": bool(_wf_field(wf_res, "passes_gate", False)),
                        "gate_reasons": list(_wf_field(wf_res, "gate_reasons", []) or []),
                        "promoted": bool(_wf_field(wf_res, "promoted", False)),
                        "recommended_params": dict(_wf_field(wf_res, "recommended_params", {}) or {}),
                        "status": "ok",
                    }
                    pair_results.append(pair_entry)
                    by_strategy_ok[sid].append(pair_entry)
                except Exception as exc:
                    err_rec = {
                        "strategy_id": sid,
                        "symbol": sym,
                        "asset_class": ac.value,
                        "error": str(exc),
                        "error_type": type(exc).__name__,
                    }
                    failures.append(err_rec)
                    by_strategy_fail[sid].append(err_rec)

        leaderboard: list[dict[str, Any]] = []
        for sid in target_strategies:
            ok_rows = by_strategy_ok[sid]
            fail_rows = by_strategy_fail[sid]
            meta = strategy_meta.get(
                sid,
                {"strategy_name": sid, "category": "Quantitative", "enabled": False},
            )
            tested_cnt = len(ok_rows)
            fail_cnt = len(fail_rows)
            pass_cnt = sum(1 for r in ok_rows if r["passes_gate"])
            pass_rate = round(pass_cnt / tested_cnt, 4) if tested_cnt > 0 else 0.0

            if tested_cnt > 0:
                sharpes = [float(r["oos_sharpe"]) for r in ok_rows]
                sortinos = [float(r["oos_sortino"]) for r in ok_rows]
                rets = [float(r["oos_return_pct"]) for r in ok_rows]
                wrs = [float(r["oos_win_rate"]) for r in ok_rows]
                pfs = [float(r["oos_profit_factor"]) for r in ok_rows]
                dds = [float(r["oos_max_drawdown_pct"]) for r in ok_rows]
                wfes = [float(r["wfe"]) for r in ok_rows]
                total_trades = sum(int(r["oos_trade_count"]) for r in ok_rows)

                avg_sharpe = _clean_float(sum(sharpes) / tested_cnt, 4)
                total_sharpe = _clean_float(sum(sharpes), 4)
                avg_sortino = _clean_float(sum(sortinos) / tested_cnt, 4)
                avg_ret = _clean_float(sum(rets) / tested_cnt, 4)
                total_ret = _clean_float(sum(rets), 4)
                avg_wr = _clean_float(sum(wrs) / tested_cnt, 4)
                avg_pf = _clean_float(sum(pfs) / tested_cnt, 4, 1.0)
                max_dd = _clean_float(max(dds), 4)
                avg_dd = _clean_float(sum(dds) / tested_cnt, 4)
                avg_wfe = _clean_float(sum(wfes) / tested_cnt, 4)
            else:
                avg_sharpe = 0.0
                total_sharpe = 0.0
                avg_sortino = 0.0
                avg_ret = 0.0
                total_ret = 0.0
                avg_wr = 0.0
                avg_pf = 1.0 if fail_cnt == 0 else 0.0
                max_dd = 0.0
                avg_dd = 0.0
                avg_wfe = 0.0
                total_trades = 0

            composite_score, verdict, verdict_reason = _score_and_verdict(
                tested_count=tested_cnt,
                pass_rate=pass_rate,
                avg_sharpe=avg_sharpe,
                avg_return_pct=avg_ret,
                avg_win_rate=avg_wr,
                avg_profit_factor=avg_pf,
                max_drawdown_pct=max_dd,
                avg_drawdown_pct=avg_dd,
                total_trades=total_trades,
            )

            leaderboard.append(
                {
                    "rank": 0,
                    "strategy_id": sid,
                    "strategy_name": meta["strategy_name"],
                    "category": meta["category"],
                    "enabled": bool(meta["enabled"]),
                    "tested_count": tested_cnt,
                    "pass_count": pass_cnt,
                    "fail_count": fail_cnt,
                    "pass_rate": pass_rate,
                    "avg_oos_sharpe": avg_sharpe,
                    "total_oos_sharpe": total_sharpe,
                    "avg_oos_sortino": avg_sortino,
                    "avg_oos_return_pct": avg_ret,
                    "total_oos_return_pct": total_ret,
                    "avg_oos_win_rate": avg_wr,
                    "avg_oos_profit_factor": avg_pf,
                    "max_oos_drawdown_pct": max_dd,
                    "avg_oos_drawdown_pct": avg_dd,
                    "avg_wfe": avg_wfe,
                    "total_oos_trades": total_trades,
                    "composite_score": composite_score,
                    "verdict": verdict,
                    "verdict_reason": verdict_reason,
                    "pruned": False,
                    "prune_blocked_by_floor": False,
                    "symbols": [r["symbol"] for r in ok_rows],
                    "failed_symbols": [f["symbol"] for f in fail_rows],
                }
            )

        leaderboard.sort(
            key=lambda row: (
                row["tested_count"] > 0,
                row["composite_score"],
                row["pass_rate"],
                row["avg_oos_sharpe"],
                row["total_oos_return_pct"],
                -row["max_oos_drawdown_pct"],
            ),
            reverse=True,
        )
        for idx, row in enumerate(leaderboard, start=1):
            row["rank"] = idx

        pruned_strategies: list[str] = []
        prune_actions: list[dict[str, Any]] = []
        enabled_set = set(self._enabled_strategy_ids())

        if auto_prune:
            prune_candidates = sorted(
                [r for r in leaderboard if r["verdict"] == "prune" and r["strategy_id"] in enabled_set],
                key=lambda r: (r["composite_score"], r["avg_oos_sharpe"], r["total_oos_return_pct"]),
            )
            for row in prune_candidates:
                sid = row["strategy_id"]
                if len(enabled_set) <= _BATCH_SAFETY_FLOOR_ENABLED:
                    row["prune_blocked_by_floor"] = True
                    continue
                try:
                    if hasattr(self.registry, "toggle"):
                        self.registry.toggle(sid, enabled=False)
                    else:
                        strat_obj = self.registry.get(sid)
                        strat_obj.enabled = False
                    enabled_set.discard(sid)
                    row["enabled"] = False
                    row["pruned"] = True
                    pruned_strategies.append(sid)
                    prune_actions.append(
                        {
                            "strategy_id": sid,
                            "action": "disabled",
                            "composite_score": row["composite_score"],
                            "verdict": row["verdict"],
                            "reason": row["verdict_reason"],
                        }
                    )
                except Exception as exc:
                    failures.append(
                        {
                            "strategy_id": sid,
                            "symbol": "*",
                            "asset_class": "unknown",
                            "error": f"Auto-prune toggle failed: {exc}",
                            "error_type": type(exc).__name__,
                        }
                    )

        enabled_after = self._enabled_strategy_ids()
        duration_seconds = round(time.perf_counter() - t_start, 3)

        can_persist = bool(
            persist
            and self.db is not None
            and (hasattr(self.db, "set_state") or hasattr(self.db, "set_engine_state"))
        )
        report: dict[str, Any] = {
            "benchmark_id": benchmark_id,
            "timestamp": timestamp,
            "timeframe": tf,
            "n_folds": int(n_folds),
            "train_ratio": float(train_ratio),
            "embargo_bars": int(embargo_bars),
            "min_bars": req_min_bars,
            "initial_capital": round(cap, 2),
            "auto_prune": bool(auto_prune),
            "auto_promote": bool(auto_promote),
            "symbols_requested": symbols_requested,
            "symbols_tested": symbols_tested,
            "symbols_tested_count": len(symbols_tested),
            "symbols_skipped": [item["symbol"] for item in skipped_symbols],
            "skipped_symbols": skipped_symbols,
            "strategies_tested": target_strategies,
            "strategies_tested_count": len(target_strategies),
            "pairs_attempted": pairs_attempted,
            "pairs_succeeded": len(pair_results),
            "pairs_failed": len(failures),
            "pairs_incompatible": pairs_incompatible,
            "failures": failures,
            "leaderboard": leaderboard,
            "pair_results": pair_results,
            "pruned_strategies": pruned_strategies,
            "prune_actions": prune_actions,
            "safety_floor_min_enabled": _BATCH_SAFETY_FLOOR_ENABLED,
            "enabled_strategies_after": enabled_after,
            "enabled_count_after": len(enabled_after),
            "duration_seconds": duration_seconds,
            "persisted": can_persist,
        }

        if can_persist and self.db is not None:
            try:
                if hasattr(self.db, "set_state"):
                    self.db.set_state("last_wf_benchmark", report)
                else:
                    self.db.set_engine_state("last_wf_benchmark", report)
            except Exception as exc:
                logger.warning("Failed to persist last_wf_benchmark to engine_state: %s", exc)
                report["persisted"] = False

        return report

