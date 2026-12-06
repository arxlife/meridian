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

    def strategy_performance_stats(self, strategy_id: str) -> tuple[float, float, float]:
        """Return Bayesian-smoothed (win_rate, payoff_ratio, size_multiplier) across all recorded history."""
        trades = self.db.list_trade_journal(limit=1000, strategy_id=strategy_id)
        n = len(trades)
        if n == 0:
            return (0.55, 1.6, 1.0)

        wins = [float(t["net_pnl"]) for t in trades if float(t.get("net_pnl", 0.0)) > 0.0]
        losses = [abs(float(t["net_pnl"])) for t in trades if float(t.get("net_pnl", 0.0)) < 0.0]

        # Bayesian prior: 5.5 wins out of 10 synthetic observations so early trades don't spike Kelly
        smoothed_wr = (len(wins) + 5.5) / (n + 10.0)
        avg_w = float(np.mean(wins)) if wins else 1.5
        avg_l = float(np.mean(losses)) if losses else 1.0
        payoff = max(0.75, min(3.2, avg_w / max(avg_l, 1e-6)))

        stats = _aggregate_group(trades)
        size_mult = 1.0
        if n >= 5:
            if stats["expectancy"] < 0.0:
                size_mult = max(0.45, min(0.95, float(stats["profit_factor"])))
            elif stats["profit_factor"] >= 1.35:
                size_mult = min(1.25, 0.90 + float(stats["profit_factor"]) * 0.12)

        return (round(smoothed_wr, 4), round(payoff, 3), round(size_mult, 3))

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

            if auto_apply and recommendation == "pause" and st.enabled and enabled_count > 1:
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

