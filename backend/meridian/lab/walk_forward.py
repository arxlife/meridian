"""Zero-leakage Walk-Forward Out-of-Sample (OOS) optimization and self-improvement lab."""

from __future__ import annotations

import itertools
import math
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Optional

import numpy as np

from meridian.config import Settings
from meridian.db import Database
from meridian.market_data import infer_asset_class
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
    ) -> None:
        self.registry = registry
        self.db = db
        self.settings = settings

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
