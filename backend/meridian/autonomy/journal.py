"""Market regime detection, Bayesian expectancy adaptation, trade attribution, and persistent all-time session reviews."""

from __future__ import annotations

import json
import math
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional

import numpy as np
from pydantic import BaseModel, Field

from meridian.ai.router import AIHarnessRouter
from meridian.config import Settings
from meridian.db import Database
from meridian.models import AIRequest, Bar
from meridian.quant.indicators import adx_proxy, atr
from meridian.strategies.implementations import StrategyRegistry


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class AutonomyConfig(BaseModel):
    """Tunable guardrails preventing churn, whipsaw reversals, and high-volatility oversizing."""

    min_confidence: float = Field(default=0.60, ge=0.40, le=0.95)
    flip_confidence: float = Field(default=0.68, ge=0.50, le=0.98)
    min_hold_ticks: int = Field(default=5, ge=0, le=200)
    cooldown_ticks: int = Field(default=6, ge=0, le=200)
    regime_filter_enabled: bool = True
    consensus_required: bool = False
    adaptive_sizing_enabled: bool = True
    partial_tp_enabled: bool = True
    loss_streak_breaker: bool = True
    dynamic_stops_enabled: bool = True
    portfolio_heat_guard: bool = True
    drawdown_throttle_enabled: bool = True
    auto_review_on_stop: bool = True
    auto_reverse_on_trend_flip: bool = True
    trend_reversal_adx: float = Field(default=25.0, ge=15.0, le=50.0)
    mtf_alignment_enabled: bool = True
    mtf_strict_filter: bool = False
    correlation_guard_enabled: bool = True
    max_pairwise_correlation: float = Field(default=0.80, ge=0.50, le=0.98)
    pyramiding_enabled: bool = True
    max_pyramid_adds: int = Field(default=1, ge=0, le=3)
    shadow_tracking_enabled: bool = True
    cost_vs_edge_guard: bool = True
    smart_limit_execution: bool = True
    equity_session_guard: bool = True
    ai_catalyst_veto_enabled: bool = False


TREND_STRATEGIES = {
    "momentum_breakout",
    "dual_ema_macd_trend",
    "supertrend_atr_trend",
    "keltner_squeeze_breakout",
    "ema_ribbon_pullback",
}
REVERSION_STRATEGIES = {"mean_reversion_zscore", "stat_arb_pairs", "rsi2_trend_pullback"}
HYBRID_STRATEGIES = {"vwap_microstructure", "options_vol_surface"}


def detect_market_regime(bars: list[Bar]) -> dict[str, Any]:
    """Classify current market structure into trending, mean_reverting, high_vol, or choppy."""
    if len(bars) < 25:
        return {"regime": "mean_reverting", "adx": 20.0, "vol_ratio": 1.0}

    highs = np.array([b.high for b in bars], dtype=float)
    lows = np.array([b.low for b in bars], dtype=float)
    closes = np.array([b.close for b in bars], dtype=float)

    adx_vals = adx_proxy(highs, lows, closes, period=14)
    cur_adx = float(adx_vals[-1]) if len(adx_vals) else 20.0

    short_atr_arr = atr(highs, lows, closes, period=10)
    long_win = min(40, len(bars) - 1)
    long_atr_arr = atr(highs, lows, closes, period=max(14, long_win))
    s_atr = float(short_atr_arr[-1]) if len(short_atr_arr) else 0.0
    l_atr = float(np.mean(long_atr_arr[-min(30, len(long_atr_arr)) :])) if len(long_atr_arr) else s_atr
    vol_ratio = (s_atr / l_atr) if l_atr > 1e-9 else 1.0

    if vol_ratio >= 1.55:
        regime = "high_vol"
    elif cur_adx >= 28.0:
        regime = "trending"
    elif cur_adx <= 18.0:
        regime = "choppy"
    else:
        regime = "mean_reverting"

    return {
        "regime": regime,
        "adx": round(cur_adx, 2),
        "vol_ratio": round(vol_ratio, 3),
    }


def regime_weight(strategy_id: str, regime: str, enabled: bool = True) -> float:
    """Adjust signal confidence by market-regime compatibility."""
    if not enabled:
        return 1.0
    if regime == "high_vol":
        return 0.94 if strategy_id in HYBRID_STRATEGIES else 0.85
    if regime == "trending":
        if strategy_id in TREND_STRATEGIES:
            return 1.18
        if strategy_id in HYBRID_STRATEGIES:
            return 1.08
        if strategy_id in REVERSION_STRATEGIES:
            return 0.65
        return 0.95
    if regime == "mean_reverting":
        if strategy_id in REVERSION_STRATEGIES:
            return 1.16
        if strategy_id in HYBRID_STRATEGIES:
            return 1.04
        if strategy_id in TREND_STRATEGIES:
            return 0.72
        return 1.0
    # choppy
    if strategy_id in REVERSION_STRATEGIES:
        return 0.95
    if strategy_id in HYBRID_STRATEGIES:
        return 0.88
    if strategy_id in TREND_STRATEGIES:
        return 0.55
    return 0.80


def _aggregate_group(rows: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(rows)
    if n == 0:
        return {
            "trade_count": 0,
            "wins": 0,
            "losses": 0,
            "win_rate": 0.0,
            "gross_pnl": 0.0,
            "commission": 0.0,
            "net_pnl": 0.0,
            "profit_factor": 1.0,
            "avg_r": 0.0,
            "expectancy": 0.0,
            "avg_mae_r": 0.0,
            "avg_mfe_r": 0.0,
            "capture_efficiency": 0.0,
            "avg_slippage_bps": 0.0,
        }
    wins_list = [float(r.get("net_pnl", 0.0)) for r in rows if float(r.get("net_pnl", 0.0)) > 0.0]
    losses_list = [abs(float(r.get("net_pnl", 0.0))) for r in rows if float(r.get("net_pnl", 0.0)) < 0.0]
    gross = sum(float(r.get("gross_pnl", 0.0)) for r in rows)
    comm = sum(float(r.get("commission", 0.0)) for r in rows)
    net = sum(float(r.get("net_pnl", 0.0)) for r in rows)
    win_sum = sum(wins_list)
    loss_sum = sum(losses_list)
    pf = min(99.0, win_sum / loss_sum) if loss_sum > 1e-9 else (99.0 if wins_list else 1.0)
    avg_r = sum(float(r.get("r_multiple", 0.0)) for r in rows) / n
    avg_mae_r = sum(float(r.get("mae_r") or 0.0) for r in rows) / n
    avg_mfe_r = sum(float(r.get("mfe_r") or 0.0) for r in rows) / n
    capture_efficiency = (avg_r / avg_mfe_r) if avg_mfe_r > 0.05 else 0.0
    avg_slippage_bps = sum(float(r.get("slippage_bps") or 0.0) for r in rows) / n
    return {
        "trade_count": n,
        "wins": len(wins_list),
        "losses": len(losses_list),
        "win_rate": round(len(wins_list) / n, 4),
        "gross_pnl": round(gross, 2),
        "commission": round(comm, 2),
        "net_pnl": round(net, 2),
        "profit_factor": round(pf, 3),
        "avg_r": round(avg_r, 3),
        "expectancy": round(net / n, 2),
        "avg_mae_r": round(avg_mae_r, 3),
        "avg_mfe_r": round(avg_mfe_r, 3),
        "capture_efficiency": round(capture_efficiency, 3),
        "avg_slippage_bps": round(avg_slippage_bps, 2),
    }


def compute_attribution(trades: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute PnL/expectancy breakdowns globally and by asset_class, strategy, symbol, and exit_reason."""
    overall = _aggregate_group(trades)
    by_ac: dict[str, list[dict[str, Any]]] = {}
    by_strat: dict[str, list[dict[str, Any]]] = {}
    by_sym: dict[str, list[dict[str, Any]]] = {}
    by_exit: dict[str, list[dict[str, Any]]] = {}

    for tr in trades:
        raw_ac = tr.get("asset_class") or "equity"
        ac = str(getattr(raw_ac, "value", raw_ac)).lower()
        sid = str(tr.get("strategy_id") or "manual")
        sym = str(tr.get("symbol") or "UNKNOWN")
        ex = str(tr.get("exit_reason") or "close")
        by_ac.setdefault(ac, []).append(tr)
        by_strat.setdefault(sid, []).append(tr)
        by_sym.setdefault(sym, []).append(tr)
        by_exit.setdefault(ex, []).append(tr)

    return {
        "overall": overall,
        "by_asset_class": {k: _aggregate_group(v) for k, v in sorted(by_ac.items())},
        "by_strategy": {k: _aggregate_group(v) for k, v in sorted(by_strat.items())},
        "by_symbol": {k: _aggregate_group(v) for k, v in sorted(by_sym.items())},
        "by_exit_reason": {k: _aggregate_group(v) for k, v in sorted(by_exit.items())},
    }


class AutonomyAdvisor:
    """Persistent all-time trade reviewer, adaptive strategy sizer, and self-improvement advisor."""

    def __init__(
        self,
        db: Database,
        strategies: StrategyRegistry,
        settings: Settings,
        ai_router: AIHarnessRouter,
    ) -> None:
        self.db = db
        self.strategies = strategies
        self.settings = settings
        self.ai = ai_router

    def strategy_loss_streak(self, strategy_id: str) -> int:
        """Count trailing consecutive net-losing trades for a strategy."""
        recent = self.db.list_trade_journal(limit=12, strategy_id=strategy_id)
        streak = 0
        for row in recent:
            if float(row.get("net_pnl", 0.0)) < 0.0:
                streak += 1
            else:
                break
        return streak

    @staticmethod
    def circuit_breaker_multiplier(streak: int) -> float:
        """Throttle risk after >=2 consecutive losses (0.5x) and >=4 losses (0.25x)."""
        if streak >= 4:
            return 0.25
        if streak >= 2:
            return 0.50
        return 1.0

    @staticmethod
    def _decay_weight(row: dict[str, Any], now_dt: datetime, half_life_days: float = 14.0) -> float:
        ts_raw = row.get("closed_at") or row.get("opened_at")
        if not ts_raw:
            return 1.0
        try:
            dt = datetime.fromisoformat(str(ts_raw).replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
        except ValueError:
            return 1.0
        age_days = max(0.0, (now_dt - dt).total_seconds() / 86400.0)
        return math.exp(-math.log(2.0) * (age_days / max(half_life_days, 1e-6)))

    def _decayed_stats(
        self,
        trades: list[dict[str, Any]],
        now_dt: datetime,
        min_eff_n_for_mult: float = 5.0,
    ) -> tuple[float, float, float, float]:
        if not trades:
            return (0.55, 1.6, 1.0, 0.0)
        weights = [self._decay_weight(t, now_dt, 14.0) for t in trades]
        eff_n = sum(weights)
        if eff_n <= 1e-9:
            return (0.55, 1.6, 1.0, 0.0)

        win_w = 0.0
        loss_w = 0.0
        win_pnl_w = 0.0
        loss_pnl_w = 0.0
        net_pnl_w = 0.0
        for tr, w in zip(trades, weights):
            pnl = float(tr.get("net_pnl", 0.0))
            net_pnl_w += w * pnl
            if pnl > 0.0:
                win_w += w
                win_pnl_w += w * pnl
            elif pnl < 0.0:
                loss_w += w
                loss_pnl_w += w * abs(pnl)

        # Bayesian prior: 5.5 wins out of 10 synthetic observations so early trades don't spike Kelly
        smoothed_wr = (win_w + 5.5) / (eff_n + 10.0)
        avg_w = (win_pnl_w / win_w) if win_w > 1e-9 else 1.5
        avg_l = (loss_pnl_w / loss_w) if loss_w > 1e-9 else 1.0
        payoff = max(0.75, min(3.2, avg_w / max(avg_l, 1e-6)))

        decayed_exp = net_pnl_w / eff_n
        decayed_pf = min(99.0, win_pnl_w / loss_pnl_w) if loss_pnl_w > 1e-9 else (99.0 if win_w > 1e-9 else 1.0)
        size_mult = 1.0
        if eff_n >= min_eff_n_for_mult:
            if decayed_exp < 0.0:
                size_mult = max(0.45, min(0.95, float(decayed_pf)))
            elif decayed_pf >= 1.35:
                size_mult = min(1.25, 0.90 + float(decayed_pf) * 0.12)

        return (smoothed_wr, payoff, size_mult, eff_n)

    def strategy_performance_stats(
        self,
        strategy_id: str,
        asset_class: Optional[str] = None,
        regime: Optional[str] = None,
    ) -> tuple[float, float, float]:
        """Return exponentially time-decayed & context-shrunk (win_rate, payoff_ratio, size_multiplier)."""
        all_trades = self.db.list_trade_journal(limit=1000, strategy_id=strategy_id)
        if not all_trades:
            return (0.55, 1.6, 1.0)

        now_dt = datetime.now(timezone.utc)
        g_wr, g_payoff, g_mult, g_eff_n = self._decayed_stats(all_trades, now_dt, min_eff_n_for_mult=5.0)

        if asset_class is None and regime is None:
            return (round(g_wr, 4), round(g_payoff, 3), round(g_mult, 3))

        ac_norm = str(getattr(asset_class, "value", asset_class)).strip().lower() if asset_class is not None else None
        reg_norm = str(regime).strip().lower() if regime is not None else None
        subset = [
            tr
            for tr in all_trades
            if (
                ac_norm is None
                or str(getattr(tr.get("asset_class") or "equity", "value", tr.get("asset_class") or "equity"))
                .strip()
                .lower()
                == ac_norm
            )
            and (reg_norm is None or str(tr.get("regime") or "").strip().lower() == reg_norm)
        ]
        if not subset:
            return (round(g_wr, 4), round(g_payoff, 3), round(g_mult, 3))

        c_min = 2.0 if g_eff_n >= 5.0 else 5.0
        c_wr, c_payoff, c_mult, c_eff_n = self._decayed_stats(subset, now_dt, min_eff_n_for_mult=c_min)
        blend_w = c_eff_n / (c_eff_n + 5.0)
        wr = blend_w * c_wr + (1.0 - blend_w) * g_wr
        payoff = blend_w * c_payoff + (1.0 - blend_w) * g_payoff
        size_mult = blend_w * c_mult + (1.0 - blend_w) * g_mult
        return (round(wr, 4), round(payoff, 3), round(size_mult, 3))

    def contextual_performance_matrix(self) -> list[dict[str, Any]]:
        """Group trade_journal rows by (strategy_id, asset_class, regime) with 14-day decayed metrics."""
        all_trades = self.db.list_trade_journal(limit=5000)
        if not all_trades:
            return []
        now_dt = datetime.now(timezone.utc)
        groups: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
        for tr in all_trades:
            sid = str(tr.get("strategy_id") or "manual")
            raw_ac = tr.get("asset_class") or "equity"
            ac = str(getattr(raw_ac, "value", raw_ac)).strip().lower()
            reg = str(tr.get("regime") or "unknown").strip().lower()
            groups.setdefault((sid, ac, reg), []).append(tr)

        matrix: list[dict[str, Any]] = []
        for (sid, ac, reg), rows in groups.items():
            weights = [self._decay_weight(r, now_dt, 14.0) for r in rows]
            eff_n = sum(weights)
            if eff_n <= 1e-9:
                continue
            win_w = 0.0
            win_pnl_w = 0.0
            loss_pnl_w = 0.0
            r_w = 0.0
            mae_w = 0.0
            mfe_w = 0.0
            for tr, w in zip(rows, weights):
                pnl = float(tr.get("net_pnl", 0.0))
                if pnl > 0.0:
                    win_w += w
                    win_pnl_w += w * pnl
                elif pnl < 0.0:
                    loss_pnl_w += w * abs(pnl)
                r_w += w * float(tr.get("r_multiple", 0.0))
                mae_w += w * float(tr.get("mae_r") or 0.0)
                mfe_w += w * float(tr.get("mfe_r") or 0.0)

            decayed_wr = win_w / eff_n
            decayed_avg_r = r_w / eff_n
            decayed_mae_r = mae_w / eff_n
            decayed_mfe_r = mfe_w / eff_n
            decayed_pf = (
                min(99.0, win_pnl_w / loss_pnl_w)
                if loss_pnl_w > 1e-9
                else (99.0 if win_w > 1e-9 else 1.0)
            )
            _, _, size_mult = self.strategy_performance_stats(sid, asset_class=ac, regime=reg)
            matrix.append(
                {
                    "strategy_id": sid,
                    "asset_class": ac,
                    "regime": reg,
                    "trade_count": len(rows),
                    "decayed_trade_count": round(eff_n, 2),
                    "win_rate": round(decayed_wr, 4),
                    "avg_r": round(decayed_avg_r, 3),
                    "profit_factor": round(decayed_pf, 3),
                    "avg_mae_r": round(decayed_mae_r, 3),
                    "avg_mfe_r": round(decayed_mfe_r, 3),
                    "net_pnl": round(sum(float(tr.get("net_pnl", 0.0)) for tr in rows), 2),
                    "size_mult": round(size_mult, 3),
                }
            )

        matrix.sort(
            key=lambda x: (-x["decayed_trade_count"], -x["avg_r"], x["strategy_id"], x["asset_class"], x["regime"])
        )
        return matrix

    async def generate_review(
        self,
        session_id: str,
        broker: str,
        mode: str,
        autonomy_cfg: AutonomyConfig,
        use_ai: bool = False,
        harness_id: Optional[str] = None,
    ) -> dict[str, Any]:
        """Analyze current session + ALL prior sessions and persist a structured post-mortem review."""
        all_trades = self.db.list_trade_journal(limit=5000)
        session_trades = [t for t in all_trades if t.get("session_id") == session_id]
        target_trades = session_trades if session_trades else all_trades[:120]
        prior_reviews = self.db.list_session_reviews(limit=100)

        sess_attr = compute_attribution(target_trades)
        life_attr = compute_attribution(all_trades)
        overall_s = sess_attr["overall"]
        overall_l = life_attr["overall"]

        what_went_well: list[str] = []
        what_went_wrong: list[str] = []
        changes_for_next_time: list[str] = []
        recommended_actions: list[dict[str, Any]] = []

        # Analyze winners & losers by strategy across lifetime + session
        for sid, st in life_attr["by_strategy"].items():
            if st["trade_count"] >= 2 and st["net_pnl"] > 0:
                what_went_well.append(
                    f"Strategy '{sid}' generated +${st['net_pnl']:,.2f} across {st['trade_count']} trades "
                    f"(win rate {st['win_rate'] * 100:.1f}%, PF {st['profit_factor']:.2f})."
                )
            elif st["trade_count"] >= 3 and st["net_pnl"] < -150.0 and st["profit_factor"] < 0.9:
                what_went_wrong.append(
                    f"Strategy '{sid}' lost ${abs(st['net_pnl']):,.2f} over {st['trade_count']} lifetime trades "
                    f"(win rate {st['win_rate'] * 100:.1f}%, PF {st['profit_factor']:.2f})."
                )
                if sid != "manual":
                    changes_for_next_time.append(
                        f"Pause or re-tune '{sid}' in Walk-Forward Lab until out-of-sample expectancy > 0."
                    )
                    recommended_actions.append(
                        {
                            "action": "pause_strategy",
                            "target": sid,
                            "value": False,
                            "reason": f"Negative lifetime net PnL (${st['net_pnl']:,.2f}, PF {st['profit_factor']:.2f})",
                        }
                    )

        # Analyze by trade type / asset class
        for ac, st in life_attr["by_asset_class"].items():
            if st["net_pnl"] > 0 and st["trade_count"] >= 1:
                what_went_well.append(
                    f"{ac.upper()} desk is net profitable at +${st['net_pnl']:,.2f} ({st['win_rate'] * 100:.0f}% win rate)."
                )
            elif st["net_pnl"] < -250.0:
                what_went_wrong.append(
                    f"{ac.upper()} desk dragged performance by -${abs(st['net_pnl']):,.2f} across {st['trade_count']} trades."
                )

        # Detect signal_flip churn
        flip_losses = [
            tr
            for tr in all_trades
            if str(tr.get("exit_reason", "")).startswith("signal_flip") and float(tr.get("net_pnl", 0.0)) < 0
        ]
        if len(flip_losses) >= 2:
            flip_loss_total = abs(sum(float(tr.get("net_pnl", 0.0)) for tr in flip_losses))
            what_went_wrong.append(
                f"Whipsaw reversals (signal_flip exits) caused {len(flip_losses)} losing trades totaling -${flip_loss_total:,.2f}."
            )
            new_hold = min(14, autonomy_cfg.min_hold_ticks + 2)
            new_flip = round(min(0.85, autonomy_cfg.flip_confidence + 0.04), 2)
            changes_for_next_time.append(
                f"Increase minimum hold ticks to {new_hold} and require reversal confidence >= {new_flip:.0%} to avoid signal whipsaws."
            )
            recommended_actions.append(
                {
                    "action": "increase_min_hold_ticks",
                    "target": "autonomy",
                    "value": new_hold,
                    "reason": f"Reduce {len(flip_losses)} losing signal_flip reversals (-${flip_loss_total:,.2f})",
                }
            )

        # Detect consecutive stops / fee drag
        stop_losses = [tr for tr in all_trades if "stop_loss" in str(tr.get("exit_reason", ""))]
        if overall_l["trade_count"] >= 4 and len(stop_losses) / max(1, overall_l["trade_count"]) > 0.48:
            what_went_wrong.append(
                f"High stop-loss rate: {len(stop_losses)}/{overall_l['trade_count']} lifetime trades stopped out."
            )
            new_conf = round(min(0.82, autonomy_cfg.min_confidence + 0.03), 2)
            new_cd = min(20, autonomy_cfg.cooldown_ticks + 3)
            changes_for_next_time.append(
                f"Raise entry confidence gate to {new_conf:.0%} and extend post-loss cooldown to {new_cd} ticks."
            )
            recommended_actions.append(
                {
                    "action": "raise_min_confidence",
                    "target": "autonomy",
                    "value": new_conf,
                    "reason": "Filter marginal entries that frequently hit initial stops",
                }
            )
            recommended_actions.append(
                {
                    "action": "increase_cooldown_ticks",
                    "target": "autonomy",
                    "value": new_cd,
                    "reason": "Prevent immediate re-entry into unfavorable swings after a stop-out",
                }
            )

        if overall_l["commission"] > max(50.0, abs(overall_l["net_pnl"]) * 0.25):
            what_went_wrong.append(
                f"Commission/fee drag reached ${overall_l['commission']:,.2f} across {overall_l['trade_count']} trades."
            )
            changes_for_next_time.append("Enable consensus voting and raise min_confidence to trade only highest-conviction setups.")

        winning_life = [tr for tr in all_trades if float(tr.get("net_pnl", 0.0)) > 0.0]
        if winning_life:
            win_avg_mae_r = sum(float(tr.get("mae_r") or 0.0) for tr in winning_life) / len(winning_life)
            if win_avg_mae_r > 0.95:
                what_went_wrong.append(
                    f"Stop placement inside market noise: winning trades endured {win_avg_mae_r:.2f}R avg MAE before recovering."
                )
                changes_for_next_time.append(
                    "Widen initial ATR stop cushion or tighten entry confirmation so stops sit outside intraday noise."
                )
                recommended_actions.append(
                    {
                        "action": "widen_atr_stop_buffer",
                        "target": "autonomy",
                        "value": round(min(3.0, self.settings.atr_sl_mult + 0.25), 2),
                        "reason": f"Winning trades averaged {win_avg_mae_r:.2f}R MAE (> 0.95R), indicating stop placement inside noise",
                    }
                )

        if overall_l["trade_count"] > 0 and overall_l["avg_mfe_r"] >= 1.5 and overall_l["avg_r"] < 0.45:
            what_went_wrong.append(
                f"Profit giveback detected: trades reached +{overall_l['avg_mfe_r']:.2f}R avg MFE "
                f"but realized only {overall_l['avg_r']:+.2f}R (capture efficiency {overall_l['capture_efficiency']:.0%})."
            )
            changes_for_next_time.append(
                "Tighten trailing stop capture efficiency after +1.5R MFE and scale out partial profits at TP1."
            )
            recommended_actions.append(
                {
                    "action": "enable_partial_tp_and_tighter_trail",
                    "target": "autonomy",
                    "value": True,
                    "reason": (
                        f"Profit giveback: avg MFE {overall_l['avg_mfe_r']:.2f}R vs avg realized {overall_l['avg_r']:.2f}R "
                        f"(capture efficiency {overall_l['capture_efficiency']:.2f})"
                    ),
                }
            )

        if overall_l["trade_count"] > 0 and overall_l["avg_slippage_bps"] >= 8.0:
            what_went_wrong.append(
                f"Elevated implementation shortfall: average execution slippage reached {overall_l['avg_slippage_bps']:.1f} bps."
            )
            changes_for_next_time.append(
                "Enable smart limit execution and cost-vs-edge guard to cut market-order slippage and implementation shortfall."
            )
            recommended_actions.append(
                {
                    "action": "enable_smart_limit_execution",
                    "target": "autonomy",
                    "value": True,
                    "reason": f"Average slippage {overall_l['avg_slippage_bps']:.1f} bps >= 8.0 bps implementation shortfall threshold",
                }
            )

        if overall_s["trade_count"] == 0 and overall_l["trade_count"] == 0:
            what_went_well.append("Capital preserved intact ($0.00 drawdown) while pre-trade risk guards remain armed.")
            changes_for_next_time.append(
                "Run autonomous mode or place paper trades across desks so Meridian builds empirical per-strategy attribution."
            )
        else:
            if overall_s["avg_r"] > 0.2:
                what_went_well.append(
                    f"Positive reward-to-risk expectancy: average closed trade returned +{overall_s['avg_r']:.2f}R."
                )
            if overall_s["net_pnl"] < 0 and self.settings.risk_per_trade_pct > 0.0075:
                reduced_risk = round(max(0.005, self.settings.risk_per_trade_pct * 0.75), 4)
                changes_for_next_time.append(
                    f"Throttle per-trade risk budget from {self.settings.risk_per_trade_pct:.2%} to {reduced_risk:.2%} until expectancy turns positive."
                )
                recommended_actions.append(
                    {
                        "action": "reduce_risk_per_trade",
                        "target": "MERIDIAN_RISK_PER_TRADE_PCT",
                        "value": reduced_risk,
                        "reason": "Protect capital during negative session expectancy",
                    }
                )

        if not what_went_well:
            what_went_well.append(
                f"Risk containment active: drawdown guard ({self.settings.max_daily_drawdown_pct:.1%}) and trailing stops capped single-position tail risk."
            )
        if not what_went_wrong:
            what_went_wrong.append("No major execution or drawdown anomalies detected across recorded history.")
        if not changes_for_next_time:
            changes_for_next_time.append(
                "Maintain current regime filters, consensus gating, and periodic Walk-Forward OOS validation."
            )

        prior_sessions_count = len(prior_reviews)
        prior_applied_count = sum(1 for r in prior_reviews if r.get("applied"))
        prev_review = prior_reviews[0] if prior_reviews else None
        prior_delta_note = ""
        if prev_review:
            delta_pnl = overall_l["net_pnl"] - float(prev_review.get("lifetime_net_pnl", 0.0))
            prior_delta_note = f" Lifetime PnL shifted {'+' if delta_pnl >= 0 else ''}${delta_pnl:,.2f} since prior review ({prev_review['review_id']})."

        prior_sessions_context = (
            f"All-time memory spans {overall_l['trade_count']} closed trades across "
            f"{prior_sessions_count} prior recorded review(s) ({prior_applied_count} applied). "
            f"Lifetime cumulative Net PnL: {'+' if overall_l['net_pnl'] >= 0 else ''}${overall_l['net_pnl']:,.2f} "
            f"(Win Rate {overall_l['win_rate'] * 100:.1f}%, PF {overall_l['profit_factor']:.2f}).{prior_delta_note}"
        )

        ai_narrative: Optional[str] = None
        if use_ai:
            try:
                prompt = (
                    f"Review Meridian autonomous trading performance.\n"
                    f"Lifetime stats: {json.dumps(overall_l)}\n"
                    f"By asset class: {json.dumps(life_attr['by_asset_class'])}\n"
                    f"By strategy: {json.dumps(life_attr['by_strategy'])}\n"
                    f"Prior context: {prior_sessions_context}\n"
                    f"Findings: well={what_went_well}, wrong={what_went_wrong}.\n"
                    "Provide a concise 3-bullet executive synthesis (Well / Wrong / Next Change)."
                )
                ai_resp = await self.ai.complete(
                    AIRequest(
                        harness_id=harness_id,
                        prompt=prompt,
                        system_prompt="You are a senior quantitative portfolio risk officer. Be concise, data-driven, and actionable.",
                        temperature=0.2,
                        max_tokens=450,
                    )
                )
                if ai_resp.ok and ai_resp.content.strip():
                    clean_txt = re.sub(r"\s+", " ", ai_resp.content).strip()
                    ai_narrative = clean_txt[:900]
            except Exception:
                ai_narrative = None

        review_id = f"rev-{uuid.uuid4().hex[:10]}"
        created_at = _now_iso()
        summary = {
            "what_went_well": what_went_well,
            "what_went_wrong": what_went_wrong,
            "prior_sessions_context": prior_sessions_context,
            "changes_for_next_time": changes_for_next_time,
            "recommended_actions": recommended_actions,
            "session_attribution": sess_attr,
            "lifetime_attribution": life_attr,
            "ai_narrative": ai_narrative,
        }

        review = {
            "review_id": review_id,
            "session_id": session_id,
            "broker": broker,
            "mode": mode,
            "created_at": created_at,
            "trades_analyzed": overall_s["trade_count"],
            "lifetime_trades": overall_l["trade_count"],
            "session_net_pnl": overall_s["net_pnl"],
            "lifetime_net_pnl": overall_l["net_pnl"],
            "win_rate": overall_l["win_rate"],
            "profit_factor": overall_l["profit_factor"],
            "summary": summary,
            "applied": False,
            "applied_at": None,
        }
        self.db.save_session_review(review)
        return review

    async def apply_review_actions(
        self,
        review_id: str,
        autonomy_cfg: AutonomyConfig,
        on_save_cfg: Callable[[AutonomyConfig], None],
        on_update_risk_pct: Optional[Callable[[float], Any]] = None,
    ) -> dict[str, Any]:
        review = self.db.get_session_review(review_id)
        if not review:
            raise KeyError(f"Review '{review_id}' not found")

        actions = review.get("summary", {}).get("recommended_actions", [])
        applied_notes: list[str] = []

        for act in actions:
            kind = str(act.get("action", ""))
            target = str(act.get("target", ""))
            val = act.get("value")
            if kind == "pause_strategy" and target:
                try:
                    self.strategies.toggle(target, enabled=bool(val))
                    applied_notes.append(f"Paused underperforming strategy '{target}'")
                except KeyError:
                    pass
            elif kind == "increase_min_hold_ticks" and val is not None:
                autonomy_cfg.min_hold_ticks = max(autonomy_cfg.min_hold_ticks, int(val))
                applied_notes.append(f"Set min_hold_ticks={autonomy_cfg.min_hold_ticks}")
            elif kind == "raise_min_confidence" and val is not None:
                autonomy_cfg.min_confidence = max(autonomy_cfg.min_confidence, float(val))
                applied_notes.append(f"Set min_confidence={autonomy_cfg.min_confidence:.2f}")
            elif kind == "increase_cooldown_ticks" and val is not None:
                autonomy_cfg.cooldown_ticks = max(autonomy_cfg.cooldown_ticks, int(val))
                applied_notes.append(f"Set cooldown_ticks={autonomy_cfg.cooldown_ticks}")
            elif kind == "enable_partial_tp_and_tighter_trail" and val is not None:
                autonomy_cfg.partial_tp_enabled = bool(val)
                autonomy_cfg.dynamic_stops_enabled = bool(val)
                applied_notes.append("Enabled partial TP1 and dynamic trailing capture")
            elif kind == "enable_smart_limit_execution" and val is not None:
                autonomy_cfg.smart_limit_execution = bool(val)
                autonomy_cfg.cost_vs_edge_guard = True
                applied_notes.append(f"Set smart_limit_execution={autonomy_cfg.smart_limit_execution}")
            elif kind == "reduce_risk_per_trade" and val is not None and on_update_risk_pct is not None:
                res = on_update_risk_pct(float(val))
                if hasattr(res, "__await__"):
                    await res
                applied_notes.append(f"Reduced risk_per_trade_pct to {float(val):.4f}")

        on_save_cfg(autonomy_cfg)
        self.db.mark_session_review_applied(review_id)
        updated = self.db.get_session_review(review_id) or review
        return {
            "review": updated,
            "applied_changes": applied_notes,
            "autonomy_config": autonomy_cfg.model_dump(),
        }

    def generate_strategy_scorecard_review(
        self,
        *,
        window_days: int = 30,
        auto_apply: bool = False,
        review_id: Optional[str] = None,
    ) -> dict[str, Any]:
        """Score, rank, and snapshot every registered strategy over time with actionable recommendations."""
        rid = review_id or f"srev-{uuid.uuid4().hex[:10]}"
        created_at = _now_iso()
        cutoff_iso: Optional[str] = None
        if int(window_days) > 0:
            cutoff_iso = (datetime.now(timezone.utc) - timedelta(days=int(window_days))).isoformat()

        all_trades = self.db.list_trade_journal(limit=5000)
        window_trades = [
            tr
            for tr in all_trades
            if cutoff_iso is None or str(tr.get("closed_at") or tr.get("opened_at") or "") >= cutoff_iso
        ]

        all_strats = self.strategies.list_strategies()
        enabled_count = sum(1 for st in all_strats if st.enabled)
        snapshots: list[dict[str, Any]] = []
        applied_actions: list[dict[str, Any]] = []

        for st in all_strats:
            sid = st.strategy_id
            str_trades = [tr for tr in window_trades if tr.get("strategy_id") == sid]
            # Sort chronological ascending for drawdown and sharpe calculation
            ordered = sorted(str_trades, key=lambda x: str(x.get("closed_at") or x.get("opened_at") or ""))
            agg = _aggregate_group(ordered)

            pnls = [float(tr.get("net_pnl", 0.0)) for tr in ordered]
            cum = 0.0
            peak = 0.0
            max_dd = 0.0
            for pnl in pnls:
                cum += pnl
                if cum > peak:
                    peak = cum
                dd = peak - cum
                if dd > max_dd:
                    max_dd = dd

            if len(pnls) >= 2:
                std_p = float(np.std(pnls, ddof=1))
                mean_p = float(np.mean(pnls))
                sharpe_proxy = (mean_p / std_p) * math.sqrt(len(pnls)) if std_p > 1e-9 else (1.5 if mean_p > 0 else 0.0)
            elif len(pnls) == 1:
                sharpe_proxy = 0.5 if pnls[0] > 0 else -0.5
            else:
                sharpe_proxy = 0.0

            prev_rows = self.db.list_strategy_review_snapshots(strategy_id=sid, limit=1)
            prev_pnl = float(prev_rows[0]["net_pnl"]) if prev_rows else 0.0
            delta_pnl = round(float(agg["net_pnl"]) - prev_pnl, 2)

            tc = int(agg["trade_count"])
            pf = float(agg["profit_factor"])
            wr = float(agg["win_rate"])
            net_pnl = float(agg["net_pnl"])
            avg_r = float(agg["avg_r"])
            exp = float(agg["expectancy"])

            shadow_rows: list[dict[str, Any]] = []
            if hasattr(self.db, "list_shadow_trades"):
                try:
                    shadow_rows = self.db.list_shadow_trades(strategy_id=sid, limit=100) or []
                except Exception:
                    shadow_rows = []
            shadow_count = len(shadow_rows)
            if shadow_count > 0:
                sh_r_vals = [float(r.get("r_multiple", 0.0)) for r in shadow_rows]
                sh_pnl_vals = [float(r.get("net_pnl_est", 0.0)) for r in shadow_rows]
                sh_win_r = sum(r for r in sh_r_vals if r > 0.0)
                sh_loss_r = sum(abs(r) for r in sh_r_vals if r < 0.0)
                if sh_win_r == 0.0 and sh_loss_r == 0.0 and any(abs(v) > 1e-9 for v in sh_pnl_vals):
                    sh_win_sum = sum(v for v in sh_pnl_vals if v > 0.0)
                    sh_loss_sum = sum(abs(v) for v in sh_pnl_vals if v < 0.0)
                else:
                    sh_win_sum = sh_win_r
                    sh_loss_sum = sh_loss_r
                shadow_pf = (
                    min(99.0, sh_win_sum / sh_loss_sum)
                    if sh_loss_sum > 1e-9
                    else (99.0 if sh_win_sum > 0.0 else 1.0)
                )
                shadow_sum_r = sum(sh_r_vals)
                shadow_avg_r = shadow_sum_r / shadow_count
            else:
                shadow_pf = 1.0
                shadow_sum_r = 0.0
                shadow_avg_r = 0.0

            if tc == 0:
                rank_score = 0.0
                recommendation = "collect_data"
                notes = "No closed trades recorded in window; keep active in paper/live to gather sample data."
            else:
                rank_score = (
                    net_pnl * 0.40
                    + exp * 2.0
                    + (min(pf, 4.0) - 1.0) * 20.0
                    + (wr - 0.50) * 40.0
                    + avg_r * 10.0
                    - max_dd * 0.25
                )
                if tc < 3:
                    recommendation = "collect_data"
                    notes = f"Small sample ({tc} trades, net {net_pnl:+.2f}); collect >= 3 trades before weighting."
                elif pf >= 1.35 and net_pnl > 0:
                    recommendation = "promote"
                    notes = (
                        f"Top performer: +{net_pnl:,.2f} across {tc} trades "
                        f"(WR {wr * 100:.1f}%, PF {pf:.2f}, avg {avg_r:+.2f}R)."
                    )
                elif (net_pnl < -50.0 and pf < 0.85) or (tc >= 5 and pf < 0.80):
                    recommendation = "pause"
                    notes = (
                        f"Underperforming: {net_pnl:,.2f} over {tc} trades (PF {pf:.2f}, DD ${max_dd:,.2f}). "
                        "Recommend pausing or re-optimizing in Walk-Forward Lab."
                    )
                elif net_pnl < 0 or pf < 1.05:
                    recommendation = "tune"
                    notes = f"Marginal edge ({net_pnl:+.2f}, PF {pf:.2f}); tune ATR SL/TP and entry threshold."
                else:
                    recommendation = "hold"
                    notes = f"Steady expectancy ({net_pnl:+.2f}, WR {wr * 100:.1f}%, PF {pf:.2f})."

            if not st.enabled and shadow_count >= 5 and shadow_pf >= 1.30 and shadow_sum_r > 0.0:
                recommendation = "re_enable"
                notes = (
                    f"Shadow recovery confirmed: {shadow_count} virtual trades "
                    f"(PF {shadow_pf:.2f}, avg {shadow_avg_r:+.2f}R, total {shadow_sum_r:+.2f}R). "
                    "Recommend re-enabling strategy."
                )

            if auto_apply and recommendation == "re_enable" and not st.enabled:
                try:
                    self.strategies.toggle(sid, enabled=True)
                    enabled_count += 1
                    st_enabled = True
                    applied_actions.append({"action": "re_enable_strategy", "strategy_id": sid})
                    notes = f"{notes} [Auto-re-enabled from shadow recovery]"
                except KeyError:
                    st_enabled = st.enabled
            elif auto_apply and recommendation == "pause" and st.enabled and enabled_count > 1:
                try:
                    self.strategies.toggle(sid, enabled=False)
                    enabled_count -= 1
                    st_enabled = False
                    applied_actions.append({"action": "pause_strategy", "strategy_id": sid, "net_pnl": net_pnl})
                    notes = f"{notes} [Auto-paused by scheduled review]"
                except KeyError:
                    st_enabled = st.enabled
            else:
                st_enabled = st.enabled

            snapshots.append(
                {
                    "snapshot_id": f"{rid}:{sid}",
                    "review_id": rid,
                    "created_at": created_at,
                    "window_days": int(window_days),
                    "strategy_id": sid,
                    "enabled": st_enabled,
                    "trade_count": tc,
                    "wins": int(agg["wins"]),
                    "losses": int(agg["losses"]),
                    "win_rate": round(wr, 4),
                    "net_pnl": round(net_pnl, 2),
                    "profit_factor": round(pf, 3),
                    "avg_r": round(avg_r, 3),
                    "expectancy": round(exp, 2),
                    "sharpe_proxy": round(sharpe_proxy, 3),
                    "max_drawdown": round(max_dd, 2),
                    "rank_score": round(rank_score, 3),
                    "delta_pnl": delta_pnl,
                    "shadow_trades": shadow_count,
                    "shadow_pf": round(shadow_pf, 3),
                    "shadow_avg_r": round(shadow_avg_r, 3),
                    "recommendation": recommendation,
                    "notes": notes,
                }
            )

        snapshots.sort(key=lambda r: (r["rank_score"], r["net_pnl"], r["trade_count"]), reverse=True)
        self.db.save_strategy_review_snapshots(snapshots)
        return {
            "review_id": rid,
            "created_at": created_at,
            "window_days": int(window_days),
            "auto_apply": bool(auto_apply),
            "applied_actions": applied_actions,
            "leaderboard": snapshots,
        }

