"""Declarative rule-based Strategy Builder, validator, and AI-assisted generator/reviser (no eval/exec)."""

from __future__ import annotations

import copy
import json
import re
from datetime import datetime, timezone
from typing import Any, Optional

import numpy as np

from meridian.ai.router import AIHarnessRouter
from meridian.models import AIRequest, AssetClass, Bar, SignalAction, StrategyInfo, StrategySignal
from meridian.quant.indicators import (
    adx_proxy,
    atr,
    bollinger_bands,
    donchian_channels,
    ema,
    macd,
    rolling_vwap,
    rsi,
    sma,
    zscore,
)
from meridian.strategies.base import Strategy


SUPPORTED_INDICATORS: set[str] = {
    "close",
    "open",
    "high",
    "low",
    "volume",
    "ema",
    "sma",
    "rsi",
    "atr",
    "macd",
    "macd_signal",
    "macd_hist",
    "vwap",
    "zscore",
    "bb_upper",
    "bb_mid",
    "bb_lower",
    "pct_b",
    "donchian_upper",
    "donchian_lower",
    "adx",
    "volume_ratio",
    "const",
}

SUPPORTED_OPERATORS: set[str] = {
    ">",
    ">=",
    "<",
    "<=",
    "crosses_above",
    "crosses_below",
}


def validate_strategy_rules(rules: dict[str, Any]) -> dict[str, Any]:
    """Validate declarative strategy rule schema strictly (raises ValueError on invalid fields)."""
    if not isinstance(rules, dict):
        raise ValueError("rules must be a JSON object")

    cleaned = copy.deepcopy(rules)
    for logic_key in ("entry_long_logic", "entry_short_logic"):
        logic = str(cleaned.get(logic_key, "all")).lower()
        if logic not in {"all", "any"}:
            raise ValueError(f"{logic_key} must be 'all' or 'any'")
        cleaned[logic_key] = logic

    for list_key in ("entry_long", "entry_short", "exit_long", "exit_short"):
        conds = cleaned.get(list_key, [])
        if conds is None:
            conds = []
        if not isinstance(conds, list):
            raise ValueError(f"{list_key} must be a list of conditions")
        for idx, cond in enumerate(conds):
            if not isinstance(cond, dict):
                raise ValueError(f"{list_key}[{idx}] must be an object")
            op = str(cond.get("op", ""))
            if op not in SUPPORTED_OPERATORS:
                raise ValueError(f"Unsupported operator '{op}' in {list_key}[{idx}]")
            for side in ("left", "right"):
                operand = cond.get(side)
                if not isinstance(operand, dict):
                    raise ValueError(f"Missing '{side}' operand object in {list_key}[{idx}]")
                ind = str(operand.get("indicator", "")).lower()
                if ind not in SUPPORTED_INDICATORS:
                    raise ValueError(f"Unsupported indicator '{ind}' in {list_key}[{idx}].{side}")
                operand["indicator"] = ind
        cleaned[list_key] = conds

    if not cleaned.get("entry_long") and not cleaned.get("entry_short"):
        raise ValueError("Strategy must define at least one entry_long or entry_short condition")
    return cleaned


def _compute_operand_series(
    operand: dict[str, Any],
    opens: np.ndarray,
    highs: np.ndarray,
    lows: np.ndarray,
    closes: np.ndarray,
    volumes: np.ndarray,
    cache: dict[str, np.ndarray],
) -> np.ndarray:
    ind = str(operand.get("indicator", "close")).lower()
    if ind == "const":
        val = float(operand.get("value", 0.0))
        return np.full(len(closes), val, dtype=float)

    period = int(operand.get("period", 14))
    std = float(operand.get("std", 2.0))
    fast = int(operand.get("fast", 12))
    slow = int(operand.get("slow", 26))
    sig = int(operand.get("signal", 9))

    cache_key = f"{ind}:{period}:{std}:{fast}:{slow}:{sig}"
    if cache_key in cache:
        return cache[cache_key]

    if ind == "close":
        res = closes
    elif ind == "open":
        res = opens
    elif ind == "high":
        res = highs
    elif ind == "low":
        res = lows
    elif ind == "volume":
        res = volumes
    elif ind == "ema":
        res = ema(closes, period)
    elif ind == "sma":
        res = sma(closes, period)
    elif ind == "rsi":
        res = rsi(closes, period)
    elif ind == "atr":
        res = atr(highs, lows, closes, period)
    elif ind in {"macd", "macd_signal", "macd_hist"}:
        m_line, s_line, hist = macd(closes, fast=fast, slow=slow, signal=sig)
        res = m_line if ind == "macd" else (s_line if ind == "macd_signal" else hist)
    elif ind == "vwap":
        res = rolling_vwap(highs, lows, closes, volumes, period)
    elif ind == "zscore":
        res = zscore(closes, period)
    elif ind in {"bb_upper", "bb_mid", "bb_lower", "pct_b"}:
        up, mid, lo, pct_b, _ = bollinger_bands(closes, period, std)
        if ind == "bb_upper":
            res = up
        elif ind == "bb_mid":
            res = mid
        elif ind == "bb_lower":
            res = lo
        else:
            res = pct_b
    elif ind in {"donchian_upper", "donchian_lower"}:
        # Use shifted previous-bar channel for genuine breakout signals
        d_up, d_lo, _ = donchian_channels(highs[:-1], lows[:-1], period)
        if len(d_up) > 0:
            up_pad = np.concatenate([[highs[0]], d_up])
            lo_pad = np.concatenate([[lows[0]], d_lo])
        else:
            up_pad = highs
            lo_pad = lows
        res = up_pad if ind == "donchian_upper" else lo_pad
    elif ind == "adx":
        res = adx_proxy(highs, lows, closes, period)
    elif ind == "volume_ratio":
        avg_v = np.maximum(sma(volumes, max(2, period)), 1e-9)
        res = volumes / avg_v
    else:
        res = closes

    cache[cache_key] = res
    return res


def _eval_condition(
    cond: dict[str, Any],
    opens: np.ndarray,
    highs: np.ndarray,
    lows: np.ndarray,
    closes: np.ndarray,
    volumes: np.ndarray,
    cache: dict[str, np.ndarray],
) -> tuple[bool, str]:
    lhs = _compute_operand_series(cond["left"], opens, highs, lows, closes, volumes, cache)
    rhs = _compute_operand_series(cond["right"], opens, highs, lows, closes, volumes, cache)
    if len(lhs) < 2 or len(rhs) < 2:
        return False, "insufficient"

    l_now, l_prev = float(lhs[-1]), float(lhs[-2])
    r_now, r_prev = float(rhs[-1]), float(rhs[-2])
    op = cond["op"]

    if op == ">":
        ok = l_now > r_now
    elif op == ">=":
        ok = l_now >= r_now
    elif op == "<":
        ok = l_now < r_now
    elif op == "<=":
        ok = l_now <= r_now
    elif op == "crosses_above":
        ok = l_prev <= r_prev and l_now > r_now
    elif op == "crosses_below":
        ok = l_prev >= r_prev and l_now < r_now
    else:
        ok = False

    l_name = cond["left"]["indicator"]
    r_name = str(cond["right"].get("value")) if cond["right"]["indicator"] == "const" else cond["right"]["indicator"]
    return ok, f"{l_name}({l_now:.2f}) {op} {r_name}({r_now:.2f})"


class CustomRuleStrategy(Strategy):
    """User- or AI-authored declarative rule strategy with full version/revision support."""

    def __init__(
        self,
        strategy_id: str,
        name: str,
        category: str,
        description: str,
        rules: dict[str, Any],
        params: Optional[dict[str, Any]] = None,
        timeframe: str = "1h",
        supported_assets: Optional[list[AssetClass]] = None,
        enabled: bool = True,
        version: int = 1,
    ) -> None:
        self.strategy_id = strategy_id
        self.name = name
        self.category = category
        self.description = description
        self.timeframe = timeframe or "1h"
        self.supported_assets = supported_assets or [
            AssetClass.EQUITY,
            AssetClass.CRYPTO,
            AssetClass.FUTURES,
            AssetClass.FOREX,
        ]
        self.default_params = {
            "atr_period": 14,
            "atr_sl_mult": 1.8,
            "atr_tp_mult": 3.0,
            "confidence_base": 0.68,
            **(params or {}),
        }
        self.param_grid = {
            "atr_sl_mult": [1.5, 2.0, 2.5],
            "atr_tp_mult": [2.5, 3.2, 4.0],
        }
        self.rules = validate_strategy_rules(rules)
        super().__init__(params=self.default_params, enabled=enabled, version=version)

    def to_info(self) -> StrategyInfo:
        return StrategyInfo(
            strategy_id=self.strategy_id,
            name=self.name,
            category=self.category,
            description=self.description,
            enabled=self.enabled,
            version=self.version,
            params=dict(self.params),
            default_params=dict(self.default_params),
            param_grid={k: list(v) for k, v in self.param_grid.items()},
            supported_assets=list(self.supported_assets),
            is_custom=True,
            timeframe=self.timeframe,
            rules=copy.deepcopy(self.rules),
        )

    def evaluate(
        self,
        symbol: str,
        bars: list[Bar],
        params: Optional[dict[str, Any]] = None,
        context: Optional[dict[str, Any]] = None,
    ) -> StrategySignal:
        cfg = {**self.params, **(params or {})}
        ts = bars[-1].timestamp if bars else datetime.now(timezone.utc).isoformat()
        if len(bars) < 20:
            px = bars[-1].close if bars else 0.0
            return StrategySignal(
                signal_id=f"sig-cust-{abs(hash((self.strategy_id, symbol, ts))) % 10**10}",
                strategy_id=self.strategy_id,
                symbol=symbol,
                action=SignalAction.HOLD,
                confidence=0.0,
                price=px,
                reason="Insufficient bars",
                timestamp=ts,
            )

        opens = np.array([b.open for b in bars], dtype=float)
        highs = np.array([b.high for b in bars], dtype=float)
        lows = np.array([b.low for b in bars], dtype=float)
        closes = np.array([b.close for b in bars], dtype=float)
        volumes = np.array([b.volume for b in bars], dtype=float)

        atr_arr = atr(highs, lows, closes, int(cfg.get("atr_period", 14)))
        price = float(closes[-1])
        cur_atr = max(float(atr_arr[-1]), price * 0.002)
        cache: dict[str, np.ndarray] = {}

        def _check_block(conds: list[dict[str, Any]], logic: str) -> tuple[bool, list[str]]:
            if not conds:
                return False, []
            outcomes = [_eval_condition(c, opens, highs, lows, closes, volumes, cache) for c in conds]
            passed = all(o[0] for o in outcomes) if logic == "all" else any(o[0] for o in outcomes)
            notes = [o[1] for o in outcomes if o[0]]
            return passed, notes

        long_ok, long_notes = _check_block(
            self.rules.get("entry_long", []),
            self.rules.get("entry_long_logic", "all"),
        )
        short_ok, short_notes = _check_block(
            self.rules.get("entry_short", []),
            self.rules.get("entry_short_logic", "all"),
        )

        action = SignalAction.HOLD
        conf = 0.25
        reason = f"{self.name}: waiting for rule alignment"
        sl: Optional[float] = None
        tp: Optional[float] = None

        sl_mult = float(cfg.get("atr_sl_mult", 1.8))
        tp_mult = float(cfg.get("atr_tp_mult", 3.0))
        base_conf = float(cfg.get("confidence_base", 0.68))

        if long_ok and not short_ok:
            action = SignalAction.BUY
            conf = min(0.95, base_conf + 0.04 * len(long_notes))
            sl = round(max(0.0001, price - cur_atr * sl_mult), 4)
            tp = round(price + cur_atr * tp_mult, 4)
            reason = " & ".join(long_notes[:3])
        elif short_ok and not long_ok:
            action = SignalAction.SELL
            conf = min(0.95, base_conf + 0.04 * len(short_notes))
            sl = round(price + cur_atr * sl_mult, 4)
            tp = round(max(0.0001, price - cur_atr * tp_mult), 4)
            reason = " & ".join(short_notes[:3])

        return StrategySignal(
            signal_id=f"sig-cust-{abs(hash((self.strategy_id, symbol, ts, action.value))) % 10**10}",
            strategy_id=self.strategy_id,
            symbol=symbol,
            action=action,
            confidence=round(conf, 4),
            price=round(price, 4),
            stop_loss=sl,
            take_profit=tp,
            reason=reason,
            metadata={"is_custom": True, "timeframe": self.timeframe},
            timestamp=ts,
        )


def _synthesize_local_strategy(
    prompt: str,
    current_strategy: Optional[StrategyInfo] = None,
    backtest_summary: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Deterministic quant rule synthesizer used when external AI harness is offline/unconfigured."""
    p = prompt.lower()

    if current_strategy and current_strategy.rules:
        rules = copy.deepcopy(current_strategy.rules)
        params = dict(current_strategy.params)
        name = current_strategy.name
        category = current_strategy.category
        timeframe = current_strategy.timeframe
        desc = current_strategy.description
        changes: list[str] = []

        if "tight" in p or "smaller stop" in p or "reduce drawdown" in p:
            params["atr_sl_mult"] = round(max(0.8, float(params.get("atr_sl_mult", 1.8)) * 0.8), 2)
            changes.append(f"tightened atr_sl_mult to {params['atr_sl_mult']}")
        if "wider target" in p or "let winners" in p or "higher tp" in p:
            params["atr_tp_mult"] = round(float(params.get("atr_tp_mult", 3.0)) * 1.25, 2)
            changes.append(f"expanded atr_tp_mult to {params['atr_tp_mult']}")
        if "adx" in p or "trend filter" in p:
            rules.setdefault("entry_long", []).append({"left": {"indicator": "adx", "period": 14}, "op": ">", "right": {"indicator": "const", "value": 22}})
            rules.setdefault("entry_short", []).append({"left": {"indicator": "adx", "period": 14}, "op": ">", "right": {"indicator": "const", "value": 22}})
            changes.append("added ADX(14) > 22 trend strength filter")
        if "volume" in p or "rvol" in p:
            rules.setdefault("entry_long", []).append({"left": {"indicator": "volume_ratio", "period": 20}, "op": ">", "right": {"indicator": "const", "value": 1.25}})
            rules.setdefault("entry_short", []).append({"left": {"indicator": "volume_ratio", "period": 20}, "op": ">", "right": {"indicator": "const", "value": 1.25}})
            changes.append("added relative volume surge filter (>1.25x)")
        if "scalp" in p or "5m" in p or "1m" in p:
            timeframe = "1m" if "1m" in p else "5m"
            changes.append(f"switched timeframe to {timeframe}")
        if not changes:
            params["atr_sl_mult"] = round(max(1.0, float(params.get("atr_sl_mult", 1.8)) * 0.9), 2)
            params["atr_tp_mult"] = round(float(params.get("atr_tp_mult", 3.0)) * 1.1, 2)
            changes.append("refined risk/reward ATR multipliers based on prompt")

        return {
            "name": name,
            "category": category,
            "timeframe": timeframe,
            "description": f"{desc} (Revised: {', '.join(changes)})",
            "params": params,
            "rules": validate_strategy_rules(rules),
            "rationale": f"Synthesized revision from prompt: {', '.join(changes)}.",
        }

    # Build a fresh strategy matching prompt intent
    if "scalp" in p or "vwap" in p:
        timeframe = "1m" if "1m" in p else "5m"
        spec = {
            "name": "AI VWAP Volume Micro-Scalper",
            "category": "Scalping / Microstructure",
            "timeframe": timeframe,
            "description": "Short-horizon VWAP momentum scalp gated by fast EMA alignment and relative volume surge.",
            "params": {"atr_period": 14, "atr_sl_mult": 1.3, "atr_tp_mult": 2.4, "confidence_base": 0.72},
            "rules": {
                "entry_long_logic": "all",
                "entry_long": [
                    {"left": {"indicator": "close"}, "op": ">", "right": {"indicator": "vwap", "period": 20}},
                    {"left": {"indicator": "ema", "period": 9}, "op": ">", "right": {"indicator": "ema", "period": 21}},
                    {"left": {"indicator": "volume_ratio", "period": 20}, "op": ">", "right": {"indicator": "const", "value": 1.15}},
                ],
                "entry_short_logic": "all",
                "entry_short": [
                    {"left": {"indicator": "close"}, "op": "<", "right": {"indicator": "vwap", "period": 20}},
                    {"left": {"indicator": "ema", "period": 9}, "op": "<", "right": {"indicator": "ema", "period": 21}},
                    {"left": {"indicator": "volume_ratio", "period": 20}, "op": ">", "right": {"indicator": "const", "value": 1.15}},
                ],
            },
            "rationale": "Built a tight-ATR VWAP + EMA(9/21) + volume-surge scalper aligned with intraday microstructure research.",
        }
    elif "mean" in p or "reversion" in p or "rsi" in p or "bollinger" in p or "zscore" in p:
        spec = {
            "name": "AI RSI + Bollinger Mean Reversion",
            "category": "Mean Reversion",
            "timeframe": "15m",
            "description": "Fades Bollinger Band %B extremes confirmed by RSI oversold/overbought reversals.",
            "params": {"atr_period": 14, "atr_sl_mult": 1.6, "atr_tp_mult": 2.4, "confidence_base": 0.7},
            "rules": {
                "entry_long_logic": "all",
                "entry_long": [
                    {"left": {"indicator": "rsi", "period": 14}, "op": "<", "right": {"indicator": "const", "value": 34}},
                    {"left": {"indicator": "close"}, "op": "<", "right": {"indicator": "bb_lower", "period": 20, "std": 2.0}},
                ],
                "entry_short_logic": "all",
                "entry_short": [
                    {"left": {"indicator": "rsi", "period": 14}, "op": ">", "right": {"indicator": "const", "value": 66}},
                    {"left": {"indicator": "close"}, "op": ">", "right": {"indicator": "bb_upper", "period": 20, "std": 2.0}},
                ],
            },
            "rationale": "Built a symmetric RSI(14) + Bollinger(20, 2.0) mean-reversion rule set.",
        }
    else:
        spec = {
            "name": "AI Donchian + MACD Momentum",
            "category": "Day Trading / Breakout",
            "timeframe": "15m" if "day" in p else "1h",
            "description": "Captures Donchian channel breakouts confirmed by positive MACD histogram and ADX trend.",
            "params": {"atr_period": 14, "atr_sl_mult": 1.8, "atr_tp_mult": 3.4, "confidence_base": 0.7},
            "rules": {
                "entry_long_logic": "all",
                "entry_long": [
                    {"left": {"indicator": "close"}, "op": ">=", "right": {"indicator": "donchian_upper", "period": 20}},
                    {"left": {"indicator": "macd_hist", "fast": 12, "slow": 26, "signal": 9}, "op": ">", "right": {"indicator": "const", "value": 0}},
                ],
                "entry_short_logic": "all",
                "entry_short": [
                    {"left": {"indicator": "close"}, "op": "<=", "right": {"indicator": "donchian_lower", "period": 20}},
                    {"left": {"indicator": "macd_hist", "fast": 12, "slow": 26, "signal": 9}, "op": "<", "right": {"indicator": "const", "value": 0}},
                ],
            },
            "rationale": "Built a Donchian(20) breakout strategy filtered by MACD histogram momentum.",
        }
    spec["rules"] = validate_strategy_rules(spec["rules"])
    return spec


async def assist_strategy_design(
    prompt: str,
    router: AIHarnessRouter,
    current_strategy: Optional[StrategyInfo] = None,
    harness_id: Optional[str] = None,
    backtest_summary: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Use configured AI/CLI harness to author or revise declarative rules, falling back cleanly if offline."""
    system_prompt = (
        "You are Meridian Quant Strategy Architect. Return ONLY valid JSON with keys: "
        "name, category, timeframe (one of 1m,5m,15m,1h,4h,1d), description, params (with atr_period, atr_sl_mult, atr_tp_mult), "
        "rules ({entry_long_logic:'all'|'any', entry_long:[{left:{indicator,period?}, op, right:{indicator,value?,period?}}], "
        "entry_short_logic:'all'|'any', entry_short:[...]}), and rationale. "
        f"Allowed indicators: {sorted(SUPPORTED_INDICATORS)}. Allowed operators: {sorted(SUPPORTED_OPERATORS)}."
    )
    context_parts = []
    if current_strategy:
        context_parts.append(f"Current Strategy JSON: {json.dumps(current_strategy.model_dump())}")
    if backtest_summary:
        context_parts.append(f"Latest Backtest Metrics: {json.dumps(backtest_summary)}")
    context_parts.append(f"Operator Prompt: {prompt}")

    ai_used = False
    used_harness = "local_quant_synthesizer"
    if harness_id or any(h.get("available") and h.get("harness_id") != "lm_studio" for h in router.list_harnesses()):
        try:
            resp = await router.complete(
                AIRequest(
                    harness_id=harness_id,
                    prompt="\n".join(context_parts),
                    system_prompt=system_prompt,
                    temperature=0.2,
                    max_tokens=1200,
                )
            )
            if resp.ok and resp.content.strip():
                match = re.search(r"\{[\s\S]*\}", resp.content)
                if match:
                    parsed = json.loads(match.group(0))
                    validated_rules = validate_strategy_rules(parsed["rules"])
                    ai_used = True
                    used_harness = resp.harness_id
                    return {
                        "source": "ai_harness",
                        "harness_id": used_harness,
                        "ai_used": ai_used,
                        "draft": {
                            "name": str(parsed.get("name") or (current_strategy.name if current_strategy else "AI Quant Strategy")),
                            "category": str(parsed.get("category") or "AI Quantitative"),
                            "timeframe": str(parsed.get("timeframe") or "15m"),
                            "description": str(parsed.get("description") or prompt[:180]),
                            "params": dict(parsed.get("params") or {"atr_period": 14, "atr_sl_mult": 1.8, "atr_tp_mult": 3.0}),
                            "rules": validated_rules,
                            "rationale": str(parsed.get("rationale") or "Generated by AI harness"),
                        },
                    }
        except Exception:
            pass

    draft = _synthesize_local_strategy(prompt, current_strategy=current_strategy, backtest_summary=backtest_summary)
    return {
        "source": "local_quant_synthesizer",
        "harness_id": used_harness,
        "ai_used": False,
        "draft": draft,
    }
