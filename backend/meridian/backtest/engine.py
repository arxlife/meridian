"""Full causal backtesting engine supporting recorded/fetched SQLite data, adjustments, progress tracking, and trade charting."""

from __future__ import annotations

import asyncio
import math
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Optional

import numpy as np
from pydantic import BaseModel, Field

from meridian.db import Database
from meridian.market_data import MarketDataHub, infer_asset_class
from meridian.models import AssetClass, Bar, SignalAction
from meridian.quant.indicators import atr, ema
from meridian.strategies.implementations import StrategyRegistry


class BacktestConfig(BaseModel):
    strategy_id: str
    symbol: str = "SPY"
    timeframe: str = "1h"
    data_source: str = "auto"  # "auto" | "recorded" | "live_buffer"
    start_ts: Optional[str] = None
    end_ts: Optional[str] = None
    initial_capital: float = Field(default=1_000.0, gt=0.0)
    position_size_pct: float = Field(default=0.30, gt=0.01, le=1.0)
    commission_bps: float = Field(default=1.0, ge=0.0)
    slippage_bps: float = Field(default=3.0, ge=0.0)
    atr_sl_mult: float = Field(default=2.2, ge=0.0)
    atr_tp_mult: float = Field(default=4.0, ge=0.0)
    partial_tp_r: float = Field(default=1.15, ge=0.0)
    partial_tp_fraction: float = Field(default=0.60, ge=0.0, le=0.95)
    stale_trade_bars: int = Field(default=20, ge=0)
    dynamic_stops: bool = True
    use_trailing_stop: bool = True
    trailing_atr_mult: float = Field(default=1.65, gt=0.0)
    breakeven_trigger_r: float = Field(default=1.0, ge=0.0)
    allow_short: bool = True
    reverse_on_opposing_signal: bool = True
    limit_bars: int = Field(default=1000, ge=50, le=5000)
    params: dict[str, Any] = Field(default_factory=dict)


class BacktestEngine:
    """Runs detailed causal backtests with progress notifications and SQLite persistence."""

    def __init__(
        self,
        strategies: StrategyRegistry,
        market_data: MarketDataHub,
        db: Optional[Database] = None,
        ws_hub: Optional[Any] = None,
    ) -> None:
        self.strategies = strategies
        self.market_data = market_data
        self.db = db
        self.ws_hub = ws_hub
        self._jobs: dict[str, dict[str, Any]] = {}

    def _load_bars(self, cfg: BacktestConfig) -> tuple[list[Bar], str]:
        sym = cfg.symbol.upper()
        tf = cfg.timeframe.lower()
        bars: list[Bar] = []
        resolved_src = cfg.data_source

        if cfg.data_source in {"auto", "recorded"} and self.db is not None:
            bars = self.db.list_market_bars(
                sym,
                tf,
                start_ts=cfg.start_ts,
                end_ts=cfg.end_ts,
                limit=cfg.limit_bars,
            )
            if bars:
                resolved_src = f"sqlite:{tf}"

        if len(bars) < 35:
            bars = self.market_data.get_bars(sym, limit=cfg.limit_bars, timeframe=tf)
            if cfg.start_ts:
                bars = [b for b in bars if b.timestamp >= cfg.start_ts]
            if cfg.end_ts:
                bars = [b for b in bars if b.timestamp <= cfg.end_ts]
            resolved_src = f"hub_resampled:{tf}"

        if len(bars) < 35:
            raise ValueError(f"Need at least 35 bars for backtesting {sym} ({tf}), got {len(bars)}")
        return bars, resolved_src

    def _execute(
        self,
        run_id: str,
        cfg: BacktestConfig,
        on_progress: Optional[Callable[[float, int, int], None]] = None,
    ) -> dict[str, Any]:
        strategy = self.strategies.get(cfg.strategy_id)
        sym = cfg.symbol.upper()
        tf = cfg.timeframe.lower()
        bars, resolved_source = self._load_bars(cfg)

        n = len(bars)
        warmup = min(25, max(10, n // 5))
        opens = np.array([b.open for b in bars], dtype=float)
        highs = np.array([b.high for b in bars], dtype=float)
        lows = np.array([b.low for b in bars], dtype=float)
        closes = np.array([b.close for b in bars], dtype=float)
        atr_arr = atr(highs, lows, closes, 14)
        atr5_arr = atr(highs, lows, closes, 5)
        atr40_arr = atr(highs, lows, closes, 40)
        ema9_arr = ema(closes, 9)

        bench_sym = self.market_data.get_pair_benchmark(sym)
        bench_all = self.market_data.get_bars(bench_sym, limit=len(bars), timeframe=tf) if bench_sym else None

        cash = float(cfg.initial_capital)
        slip = cfg.slippage_bps / 10_000.0
        comm = cfg.commission_bps / 10_000.0
        merged_params = {**strategy.params, **(cfg.params or {})}

        pos_side: Optional[str] = None
        pos_qty = 0.0
        entry_price = 0.0
        entry_ts = ""
        entry_bar_idx = 0
        stop_loss: Optional[float] = None
        take_profit: Optional[float] = None
        take_profit_1: Optional[float] = None
        tp1_done = False
        hwm = 0.0
        lwm = 0.0
        init_risk = 0.0
        be_active = False
        total_fees = 0.0
        bars_in_market = 0

        pending_action: Optional[SignalAction] = None
        trades: list[dict[str, Any]] = []
        equity_curve: list[dict[str, Any]] = []

        bnh_start = bars[warmup].open if bars[warmup].open > 0 else bars[warmup].close

        def _record_partial(exit_px_raw: float, qty_close: float, ts: str, bar_idx: int, reason: str) -> None:
            nonlocal cash, pos_qty, total_fees
            if pos_side is None or qty_close <= 0:
                return
            if pos_side == "long":
                exit_px = exit_px_raw * (1.0 - slip)
                gross_pnl = (exit_px - entry_price) * qty_close
            else:
                exit_px = exit_px_raw * (1.0 + slip)
                gross_pnl = (entry_price - exit_px) * qty_close
            fee = exit_px * qty_close * comm
            net_pnl = gross_pnl - fee
            cash += net_pnl
            total_fees += fee
            notional_entry = entry_price * qty_close
            ret_pct = (net_pnl / notional_entry * 100.0) if notional_entry > 0 else 0.0
            trades.append(
                {
                    "trade_id": len(trades) + 1,
                    "side": pos_side,
                    "qty": round(qty_close, 4),
                    "entry_time": entry_ts,
                    "exit_time": ts,
                    "entry_idx": entry_bar_idx,
                    "exit_idx": bar_idx,
                    "entry_price": round(entry_price, 4),
                    "exit_price": round(exit_px, 4),
                    "net_pnl": round(net_pnl, 2),
                    "return_pct": round(ret_pct, 3),
                    "fees": round(fee * 2.0, 2),
                    "exit_reason": reason,
                }
            )
            pos_qty = max(0.0, pos_qty - qty_close)

        def _close_trade(exit_px_raw: float, ts: str, bar_idx: int, reason: str) -> None:
            nonlocal pos_side, pos_qty, entry_price, stop_loss, take_profit, take_profit_1, tp1_done, init_risk, be_active
            _record_partial(exit_px_raw, pos_qty, ts, bar_idx, reason)
            pos_side = None
            pos_qty = 0.0
            entry_price = 0.0
            stop_loss = None
            take_profit = None
            take_profit_1 = None
            tp1_done = False
            init_risk = 0.0
            be_active = False

        peak_eq = float(cfg.initial_capital)

        asset_cls = infer_asset_class(sym)
        class_sl_mult = (
            1.25 if (cfg.dynamic_stops and asset_cls == AssetClass.CRYPTO)
            else (1.10 if (cfg.dynamic_stops and asset_cls == AssetClass.FUTURES) else 1.0)
        )
        class_trail_mult = (
            1.15 if (cfg.dynamic_stops and asset_cls == AssetClass.CRYPTO)
            else (1.08 if (cfg.dynamic_stops and asset_cls == AssetClass.FUTURES) else 1.0)
        )

        for t in range(warmup, n):
            bar = bars[t]
            cur_atr = max(float(atr_arr[t]), bar.close * 0.002)
            base_long_atr = float(np.mean(atr40_arr[max(0, t - 20) : t + 1])) if t > 0 else cur_atr
            vol_ratio = min(2.5, max(0.35, float(atr5_arr[t]) / max(base_long_atr, 1e-9)))

            # 1) Execute pending causal signal at bar t open
            if pending_action is not None and pending_action != SignalAction.HOLD:
                want_side = "long" if pending_action == SignalAction.BUY else "short"
                if want_side == "short" and not cfg.allow_short:
                    if pos_side == "long":
                        _close_trade(bar.open, bar.timestamp, t, "signal_exit")
                elif pos_side is not None and pos_side != want_side:
                    if cfg.reverse_on_opposing_signal:
                        _close_trade(bar.open, bar.timestamp, t, "signal_flip")
                    else:
                        _close_trade(bar.open, bar.timestamp, t, "signal_exit")
                        want_side = ""
                if want_side and pos_side is None and cash > 0:
                    fill_px = bar.open * (1.0 + slip) if want_side == "long" else bar.open * (1.0 - slip)
                    notional = cash * cfg.position_size_pct
                    qty = notional / max(fill_px, 1e-9)
                    fee = fill_px * qty * comm
                    cash -= fee
                    total_fees += fee
                    pos_side = want_side
                    pos_qty = qty
                    entry_price = fill_px
                    entry_ts = bar.timestamp
                    entry_bar_idx = t
                    hwm = fill_px
                    lwm = fill_px
                    tp1_done = False
                    if cfg.dynamic_stops:
                        vol_adj = min(1.30, max(0.85, vol_ratio ** 0.35))
                        atr_pct = cur_atr / max(fill_px, 1e-9)
                        vol_pct_cushion = 1.20 if atr_pct >= 0.03 else (1.10 if atr_pct >= 0.015 else 1.0)
                    else:
                        vol_adj = 1.0
                        vol_pct_cushion = 1.0
                    init_risk = (
                        cur_atr * cfg.atr_sl_mult * vol_adj * vol_pct_cushion * class_sl_mult
                        if cfg.atr_sl_mult > 0
                        else fill_px * 0.015
                    )
                    tp_scale = (max(0.95, vol_adj) * class_sl_mult) if cfg.dynamic_stops else 1.0
                    if want_side == "long":
                        stop_loss = round(max(0.0001, fill_px - init_risk), 4) if cfg.atr_sl_mult > 0 else None
                        take_profit = round(fill_px + cur_atr * cfg.atr_tp_mult * tp_scale, 4) if cfg.atr_tp_mult > 0 else None
                        take_profit_1 = (
                            round(fill_px + init_risk * cfg.partial_tp_r, 4)
                            if cfg.partial_tp_r > 0 and (take_profit is None or fill_px + init_risk * cfg.partial_tp_r < take_profit)
                            else None
                        )
                    else:
                        stop_loss = round(fill_px + init_risk, 4) if cfg.atr_sl_mult > 0 else None
                        take_profit = round(max(0.0001, fill_px - cur_atr * cfg.atr_tp_mult * tp_scale), 4) if cfg.atr_tp_mult > 0 else None
                        take_profit_1 = (
                            round(max(0.0001, fill_px - init_risk * cfg.partial_tp_r), 4)
                            if cfg.partial_tp_r > 0 and (take_profit is None or fill_px - init_risk * cfg.partial_tp_r > take_profit)
                            else None
                        )
                    be_active = False
                pending_action = None

            # 2) Check SL / partial TP1 / TP2 / dynamic Chandelier trail / stale exit
            if pos_side is not None:
                bars_in_market += 1
                held_bars = t - entry_bar_idx
                if pos_side == "long":
                    if stop_loss is not None and bar.low <= stop_loss:
                        _close_trade(stop_loss, bar.timestamp, t, "trailing_sl" if be_active else "stop_loss")
                    else:
                        if not tp1_done and take_profit_1 is not None and cfg.partial_tp_fraction > 0 and bar.high >= take_profit_1:
                            p_qty = pos_qty * cfg.partial_tp_fraction
                            _record_partial(take_profit_1, p_qty, bar.timestamp, t, "partial_take_profit")
                            tp1_done = True
                            be_active = True
                            lock_sl = entry_price + init_risk * (0.22 if cfg.dynamic_stops else 0.15)
                            stop_loss = round(lock_sl if stop_loss is None else max(stop_loss, lock_sl), 4)
                        if take_profit is not None and bar.high >= take_profit and pos_qty > 0:
                            _close_trade(take_profit, bar.timestamp, t, "take_profit")
                        elif cfg.stale_trade_bars > 0 and held_bars >= cfg.stale_trade_bars and not tp1_done and init_risk > 0 and (bar.close - entry_price) / init_risk < 0.25:
                            _close_trade(bar.close, bar.timestamp, t, "stale_exit")
                        elif cfg.use_trailing_stop and pos_qty > 0:
                            hwm = max(hwm, bar.high)
                            mfe_r = (hwm - entry_price) / max(init_risk, 1e-9)
                            if cfg.dynamic_stops and not tp1_done and held_bars >= 8 and mfe_r < 0.40 and init_risk > 0:
                                decay = min(0.40, (held_bars - 7) * 0.035)
                                time_sl = entry_price - init_risk * (1.0 - decay)
                                if stop_loss is None or time_sl > stop_loss:
                                    stop_loss = round(time_sl, 4)
                            if not be_active and init_risk > 0 and (bar.high - entry_price) >= init_risk * cfg.breakeven_trigger_r:
                                be_active = True
                                lock_be = entry_price + init_risk * (0.10 if cfg.dynamic_stops else 0.05)
                                stop_loss = round(lock_be if stop_loss is None else max(stop_loss, lock_be), 4)
                            if tp1_done or be_active or mfe_r >= 0.85:
                                mom_fading = mfe_r >= 1.10 and bar.close < float(ema9_arr[t]) and bar.close < float(opens[t])
                                if cfg.dynamic_stops:
                                    sc = cfg.trailing_atr_mult / 1.65
                                    tm = (1.15 if mfe_r >= 2.2 else (1.35 if mfe_r >= 1.5 else (1.55 if tp1_done else 1.75))) * sc
                                    tm *= min(1.25, max(0.85, vol_ratio ** 0.25)) * class_trail_mult
                                    if mom_fading:
                                        tm *= 0.78
                                else:
                                    tm = cfg.trailing_atr_mult
                                trail = hwm - cur_atr * tm
                                if cfg.dynamic_stops and not mom_fading and 0.85 <= mfe_r < 2.2:
                                    trail = min(trail, entry_price + max(0.0, hwm - entry_price) * 0.68)
                                if be_active:
                                    trail = max(trail, entry_price)
                                if stop_loss is None or trail > stop_loss:
                                    stop_loss = round(trail, 4)
                else:
                    if stop_loss is not None and bar.high >= stop_loss:
                        _close_trade(stop_loss, bar.timestamp, t, "trailing_sl" if be_active else "stop_loss")
                    else:
                        if not tp1_done and take_profit_1 is not None and cfg.partial_tp_fraction > 0 and bar.low <= take_profit_1:
                            p_qty = pos_qty * cfg.partial_tp_fraction
                            _record_partial(take_profit_1, p_qty, bar.timestamp, t, "partial_take_profit")
                            tp1_done = True
                            be_active = True
                            lock_sl = entry_price - init_risk * (0.22 if cfg.dynamic_stops else 0.15)
                            stop_loss = round(lock_sl if stop_loss is None else min(stop_loss, lock_sl), 4)
                        if take_profit is not None and bar.low <= take_profit and pos_qty > 0:
                            _close_trade(take_profit, bar.timestamp, t, "take_profit")
                        elif cfg.stale_trade_bars > 0 and held_bars >= cfg.stale_trade_bars and not tp1_done and init_risk > 0 and (entry_price - bar.close) / init_risk < 0.25:
                            _close_trade(bar.close, bar.timestamp, t, "stale_exit")
                        elif cfg.use_trailing_stop and pos_qty > 0:
                            lwm = min(lwm, bar.low)
                            mfe_r = (entry_price - lwm) / max(init_risk, 1e-9)
                            if cfg.dynamic_stops and not tp1_done and held_bars >= 8 and mfe_r < 0.40 and init_risk > 0:
                                decay = min(0.40, (held_bars - 7) * 0.035)
                                time_sl = entry_price + init_risk * (1.0 - decay)
                                if stop_loss is None or time_sl < stop_loss:
                                    stop_loss = round(time_sl, 4)
                            if not be_active and init_risk > 0 and (entry_price - bar.low) >= init_risk * cfg.breakeven_trigger_r:
                                be_active = True
                                lock_be = entry_price - init_risk * (0.10 if cfg.dynamic_stops else 0.05)
                                stop_loss = round(lock_be if stop_loss is None else min(stop_loss, lock_be), 4)
                            if tp1_done or be_active or mfe_r >= 0.85:
                                mom_fading = mfe_r >= 1.10 and bar.close > float(ema9_arr[t]) and bar.close > float(opens[t])
                                if cfg.dynamic_stops:
                                    sc = cfg.trailing_atr_mult / 1.65
                                    tm = (1.15 if mfe_r >= 2.2 else (1.35 if mfe_r >= 1.5 else (1.55 if tp1_done else 1.75))) * sc
                                    tm *= min(1.25, max(0.85, vol_ratio ** 0.25)) * class_trail_mult
                                    if mom_fading:
                                        tm *= 0.78
                                else:
                                    tm = cfg.trailing_atr_mult
                                trail = lwm + cur_atr * tm
                                if cfg.dynamic_stops and not mom_fading and 0.85 <= mfe_r < 2.2:
                                    trail = max(trail, entry_price - max(0.0, entry_price - lwm) * 0.68)
                                if be_active:
                                    trail = min(trail, entry_price)
                                if stop_loss is None or trail < stop_loss:
                                    stop_loss = round(trail, 4)

            # 3) Mark-to-market equity
            unr = 0.0
            if pos_side == "long":
                unr = (bar.close - entry_price) * pos_qty
            elif pos_side == "short":
                unr = (entry_price - bar.close) * pos_qty
            cur_eq = max(1.0, cash + unr)
            peak_eq = max(peak_eq, cur_eq)
            dd_pct = max(0.0, (peak_eq - cur_eq) / peak_eq * 100.0)
            bnh_eq = cfg.initial_capital * (bar.close / max(bnh_start, 1e-9))
            equity_curve.append(
                {
                    "timestamp": bar.timestamp,
                    "equity": round(cur_eq, 2),
                    "benchmark_equity": round(bnh_eq, 2),
                    "drawdown_pct": round(dd_pct, 3),
                }
            )

            # 4) Causal strategy evaluation on bars[:t+1]
            if t < n - 1:
                s_idx = max(0, t - 119)
                causal_bars = bars[s_idx : t + 1]
                causal_ctx = None
                if bench_all is not None and len(bench_all) >= t + 1:
                    causal_ctx = {
                        "benchmark_symbol": bench_sym,
                        "benchmark_bars": bench_all[s_idx : t + 1],
                    }
                sig = strategy.evaluate(sym, causal_bars, params=merged_params, context=causal_ctx)
                if sig.action != SignalAction.HOLD:
                    pending_action = sig.action

            if on_progress and (t % 20 == 0 or t == n - 1):
                pct = round(((t - warmup + 1) / max(1, n - warmup)) * 100.0, 1)
                on_progress(pct, t - warmup + 1, n - warmup)

        # Final liquidation
        if pos_side is not None:
            _close_trade(bars[-1].close, bars[-1].timestamp, n - 1, "end_of_test")
            equity_curve[-1]["equity"] = round(max(1.0, cash), 2)

        eq_vals = np.array([pt["equity"] for pt in equity_curve], dtype=float)
        final_eq = float(eq_vals[-1])
        total_ret_pct = ((final_eq - cfg.initial_capital) / cfg.initial_capital) * 100.0
        bnh_ret_pct = ((bars[-1].close - bnh_start) / max(bnh_start, 1e-9)) * 100.0
        rets = np.diff(eq_vals) / np.maximum(eq_vals[:-1], 1e-9)

        tf_ann = {
            "1m": 252.0 * 390.0,
            "5m": 252.0 * 78.0,
            "15m": 252.0 * 26.0,
            "1h": 252.0 * 24.0,
            "4h": 252.0 * 6.0,
            "1d": 252.0,
        }.get(tf, 252.0 * 24.0)
        ann = math.sqrt(tf_ann)
        mean_r = float(np.mean(rets)) if len(rets) else 0.0
        std_r = float(np.std(rets, ddof=1)) if len(rets) > 1 else 0.0
        sharpe = (mean_r / std_r * ann) if std_r > 1e-12 else 0.0

        downside = rets[rets < 0.0]
        down_std = float(np.std(downside, ddof=1)) if len(downside) > 1 else (float(abs(downside[0])) if len(downside) == 1 else 0.0)
        sortino = (mean_r / down_std * ann) if down_std > 1e-12 else sharpe

        max_dd_pct = max((pt["drawdown_pct"] for pt in equity_curve), default=0.0)
        calmar = (total_ret_pct / max_dd_pct) if max_dd_pct > 1e-6 else total_ret_pct

        wins = [tr["net_pnl"] for tr in trades if tr["net_pnl"] > 0.0]
        losses = [abs(tr["net_pnl"]) for tr in trades if tr["net_pnl"] < 0.0]
        win_rate = (len(wins) / len(trades)) if trades else 0.0
        avg_win = float(np.mean(wins)) if wins else 0.0
        avg_loss = float(np.mean(losses)) if losses else 0.0
        profit_factor = min(99.0, sum(wins) / sum(losses)) if sum(losses) > 1e-9 else (99.0 if wins else 1.0)
        expectancy = float(np.mean([tr["net_pnl"] for tr in trades])) if trades else 0.0
        exposure_pct = (bars_in_market / max(1, n - warmup)) * 100.0

        metrics = {
            "initial_capital": round(cfg.initial_capital, 2),
            "final_equity": round(final_eq, 2),
            "net_pnl": round(final_eq - cfg.initial_capital, 2),
            "total_return_pct": round(total_ret_pct, 3),
            "buy_and_hold_return_pct": round(bnh_ret_pct, 3),
            "sharpe": round(sharpe, 3),
            "sortino": round(sortino, 3),
            "calmar": round(calmar, 3),
            "max_drawdown_pct": round(max_dd_pct, 3),
            "win_rate": round(win_rate, 4),
            "profit_factor": round(profit_factor, 3),
            "expectancy": round(expectancy, 2),
            "avg_win": round(avg_win, 2),
            "avg_loss": round(avg_loss, 2),
            "total_fees": round(total_fees, 2),
            "trade_count": len(trades),
            "exposure_pct": round(exposure_pct, 2),
        }

        now_iso = datetime.now(timezone.utc).isoformat()
        return {
            "run_id": run_id,
            "strategy_id": cfg.strategy_id,
            "strategy_name": strategy.name,
            "symbol": sym,
            "timeframe": tf,
            "data_source": resolved_source,
            "bar_count": len(bars),
            "status": "completed",
            "progress_pct": 100.0,
            "config": cfg.model_dump(),
            "metrics": metrics,
            "equity_curve": equity_curve,
            "trades": trades,
            "bars": [b.model_dump() for b in bars],
            "completed_at": now_iso,
        }

    def run_sync(self, cfg: BacktestConfig) -> dict[str, Any]:
        run_id = f"bt-{uuid.uuid4().hex[:10]}"
        created_at = datetime.now(timezone.utc).isoformat()
        result = self._execute(run_id, cfg)
        result["created_at"] = created_at
        if self.db:
            self.db.save_backtest_run(
                run_id=run_id,
                strategy_id=cfg.strategy_id,
                symbol=cfg.symbol,
                timeframe=cfg.timeframe,
                status="completed",
                progress_pct=100.0,
                config=cfg.model_dump(),
                result=result,
                created_at=created_at,
                completed_at=result["completed_at"],
            )
        return result

    async def start_job(self, cfg: BacktestConfig) -> dict[str, Any]:
        # Validate strategy and data availability upfront so errors fail fast with HTTP 400/404
        self.strategies.get(cfg.strategy_id)
        self._load_bars(cfg)

        run_id = f"bt-{uuid.uuid4().hex[:10]}"
        created_at = datetime.now(timezone.utc).isoformat()
        job: dict[str, Any] = {
            "run_id": run_id,
            "strategy_id": cfg.strategy_id,
            "symbol": cfg.symbol.upper(),
            "timeframe": cfg.timeframe.lower(),
            "status": "running",
            "progress_pct": 0.0,
            "current_bar": 0,
            "total_bars": 0,
            "config": cfg.model_dump(),
            "result": None,
            "error": None,
            "created_at": created_at,
        }
        self._jobs[run_id] = job
        if self.db:
            self.db.save_backtest_run(
                run_id=run_id,
                strategy_id=cfg.strategy_id,
                symbol=cfg.symbol,
                timeframe=cfg.timeframe,
                status="running",
                progress_pct=0.0,
                config=cfg.model_dump(),
                result=None,
                created_at=created_at,
            )

        async def _runner() -> None:
            loop = asyncio.get_running_loop()

            def _progress_cb(pct: float, cur: int, tot: int) -> None:
                job["progress_pct"] = pct
                job["current_bar"] = cur
                job["total_bars"] = tot
                if self.ws_hub is not None:
                    asyncio.run_coroutine_threadsafe(
                        self.ws_hub.broadcast(
                            {
                                "type": "backtest_progress",
                                "run_id": run_id,
                                "progress_pct": pct,
                                "current_bar": cur,
                                "total_bars": tot,
                                "status": "running",
                            }
                        ),
                        loop,
                    )

            try:
                res = await asyncio.to_thread(self._execute, run_id, cfg, _progress_cb)
                res["created_at"] = created_at
                job["status"] = "completed"
                job["progress_pct"] = 100.0
                job["result"] = res
                if self.db:
                    self.db.save_backtest_run(
                        run_id=run_id,
                        strategy_id=cfg.strategy_id,
                        symbol=cfg.symbol,
                        timeframe=cfg.timeframe,
                        status="completed",
                        progress_pct=100.0,
                        config=cfg.model_dump(),
                        result=res,
                        created_at=created_at,
                        completed_at=res["completed_at"],
                    )
                if self.ws_hub is not None:
                    await self.ws_hub.broadcast(
                        {
                            "type": "backtest_progress",
                            "run_id": run_id,
                            "progress_pct": 100.0,
                            "status": "completed",
                        }
                    )
            except Exception as exc:
                job["status"] = "failed"
                job["error"] = str(exc)
                if self.db:
                    self.db.save_backtest_run(
                        run_id=run_id,
                        strategy_id=cfg.strategy_id,
                        symbol=cfg.symbol,
                        timeframe=cfg.timeframe,
                        status="failed",
                        progress_pct=job["progress_pct"],
                        config=cfg.model_dump(),
                        result={"error": str(exc)},
                        created_at=created_at,
                    )

        asyncio.create_task(_runner(), name=f"backtest-{run_id}")
        return job

    def get_job(self, run_id: str) -> Optional[dict[str, Any]]:
        if run_id in self._jobs:
            return self._jobs[run_id]
        if self.db:
            return self.db.get_backtest_run(run_id)
        return None
