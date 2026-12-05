"""Zero-leakage Walk-Forward Out-of-Sample (OOS) optimization and self-improvement lab."""

from __future__ import annotations

import itertools
import math
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Optional

import numpy as np

from meridian.db import Database
from meridian.models import (
    Bar,
    SignalAction,
    WalkForwardFoldResult,
    WalkForwardResult,
)
from meridian.quant.indicators import atr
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
) -> BacktestMetrics:
    """Strictly causal bar-by-bar simulation: signal on bar t fills on bar t+1 open."""
    n = len(bars)
    if n < warmup + 5:
        return BacktestMetrics(0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0, [initial_capital])

    highs = np.array([b.high for b in bars], dtype=float)
    lows = np.array([b.low for b in bars], dtype=float)
    closes = np.array([b.close for b in bars], dtype=float)
    atr_arr = atr(highs, lows, closes, 14)

    cash = float(initial_capital)
    pos_side: Optional[str] = None
    pos_qty = 0.0
    entry_price = 0.0
    stop_loss: Optional[float] = None
    take_profit: Optional[float] = None
    equity_curve: list[float] = [initial_capital]
    trade_pnls: list[float] = []

    slip = slippage_bps / 10_000.0
    comm = commission_bps / 10_000.0

    pending_action: Optional[SignalAction] = None
    pending_sl: Optional[float] = None
    pending_tp: Optional[float] = None

    bench_all = context.get("benchmark_bars") if context else None

    def _close_pos(exit_px: float) -> None:
        nonlocal cash, pos_side, pos_qty, entry_price, stop_loss, take_profit
        if pos_side is None or pos_qty <= 0.0:
            return
        if pos_side == "long":
            fill_px = exit_px * (1.0 - slip)
            gross_pnl = (fill_px - entry_price) * pos_qty
        else:
            fill_px = exit_px * (1.0 + slip)
            gross_pnl = (entry_price - fill_px) * pos_qty
        fee = fill_px * pos_qty * comm
        net_pnl = gross_pnl - fee
        cash += net_pnl
        trade_pnls.append(net_pnl)
        pos_side = None
        pos_qty = 0.0
        entry_price = 0.0
        stop_loss = None
        take_profit = None

    for t in range(warmup, n):
        bar = bars[t]

        # 1) Execute pending signal from bar t-1 at bar t open (no lookahead)
        if pending_action is not None and pending_action != SignalAction.HOLD:
            desired_side = "long" if pending_action == SignalAction.BUY else "short"
            if pos_side is not None and pos_side != desired_side:
                _close_pos(bar.open)
            if pos_side is None:
                fill_px = bar.open * (1.0 + slip) if desired_side == "long" else bar.open * (1.0 - slip)
                notional = cash * 0.20  # Fixed 20% allocation per backtest leg for stability
                if notional > 0 and fill_px > 0:
                    qty = notional / fill_px
                    fee = fill_px * qty * comm
                    cash -= fee
                    pos_side = desired_side
                    pos_qty = qty
                    entry_price = fill_px
                    stop_loss = pending_sl
                    take_profit = pending_tp
            pending_action = None

        # 2) Check intrabar SL / TP + update trailing stop at close
        if pos_side is not None:
            if pos_side == "long":
                if stop_loss is not None and bar.low <= stop_loss:
                    _close_pos(stop_loss)
                elif take_profit is not None and bar.high >= take_profit:
                    _close_pos(take_profit)
                else:
                    # Trail stop upward using ATR
                    trail = bar.close - float(atr_arr[t]) * 1.8
                    if stop_loss is None or trail > stop_loss:
                        stop_loss = trail
            else:
                if stop_loss is not None and bar.high >= stop_loss:
                    _close_pos(stop_loss)
                elif take_profit is not None and bar.low <= take_profit:
                    _close_pos(take_profit)
                else:
                    trail = bar.close + float(atr_arr[t]) * 1.8
                    if stop_loss is None or trail < stop_loss:
                        stop_loss = trail

        # 3) Mark-to-market equity
        unrealized = 0.0
        if pos_side == "long":
            unrealized = (bar.close - entry_price) * pos_qty
        elif pos_side == "short":
            unrealized = (entry_price - bar.close) * pos_qty
        equity_curve.append(max(1.0, cash + unrealized))

        # 4) Evaluate strategy strictly on causal slice bars[:t+1]
        if t < n - 1:
            start_idx = max(0, t - 119)
            causal_bars = bars[start_idx : t + 1]
            causal_ctx = None
            if isinstance(bench_all, list):
                causal_ctx = {
                    "benchmark_symbol": context.get("benchmark_symbol", "PAIR"),
                    "benchmark_bars": bench_all[start_idx : t + 1],
                }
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
    )


class WalkForwardLab:
    """Zero-leakage Walk-Forward Out-of-Sample optimization & strategy promotion engine."""

    def __init__(self, registry: StrategyRegistry, db: Optional[Database] = None) -> None:
        self.registry = registry
        self.db = db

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
            )
            base_oos = run_backtest(
                strategy,
                symbol,
                test_bars_with_warmup,
                params=strategy.default_params,
                initial_capital=initial_capital,
                context=context,
                warmup=actual_warmup,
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
