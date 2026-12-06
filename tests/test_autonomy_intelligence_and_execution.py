"""Comprehensive offline tests for Meridian's 6 intelligence & execution pillars plus API endpoints."""

from __future__ import annotations

import asyncio
import json
import math
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi.testclient import TestClient

import meridian.streaming as streaming_mod
from meridian.adapters.base import BrokerAdapter
from meridian.adapters.paper import PaperAdapter
from meridian.adapters.registry import AdapterRegistry
from meridian.autonomy.intelligence import (
    HIGHER_TF_MAP,
    AICatalystVetoAdvisor,
    analyze_mtf_context,
    check_correlation_guard,
    compute_correlation_matrix,
    compute_macro_regime,
    evaluate_mtf_macro_alignment,
    evaluate_pyramid_opportunity,
    higher_timeframe_for,
    rank_relative_strength,
)
from meridian.autonomy.journal import AutonomyAdvisor, AutonomyConfig, compute_attribution
from meridian.autonomy.shadow import ShadowTracker
from meridian.config import Settings
from meridian.db import Database
from meridian.execution import (
    SmartOrderExecutor,
    compute_smart_limit_price,
    evaluate_cost_vs_edge,
)
from meridian.lab.walk_forward import WalkForwardLab, run_backtest
from meridian.market_data import MarketDataHub, SymbolSpec
from meridian.models import (
    AIResponse,
    AccountSnapshot,
    AssetClass,
    Bar,
    Fill,
    Order,
    OrderRequest,
    OrderSide,
    OrderStatus,
    OrderType,
    Position,
    Quote,
    SignalAction,
    StrategySignal,
)
from meridian.risk.asset_rules import us_equity_session_status
from meridian.risk.compliance import ComplianceGuard
from meridian.risk.manager import RiskManager
from meridian.sentiment.engine import SentimentEngine, extract_symbols
from meridian.strategies.base import Strategy
from meridian.strategies.implementations import StrategyRegistry
from meridian.streaming import (
    MarketStreamManager,
    parse_alpaca_ws_message,
    parse_kraken_v2_ticker,
)


ET_ZONE = ZoneInfo("America/New_York")


def _make_bars(
    symbol: str,
    closes: list[float],
    *,
    spread_pct: float = 0.003,
    start: Optional[datetime] = None,
    step_hours: int = 1,
    volumes: Optional[list[float]] = None,
) -> list[Bar]:
    base_dt = start or datetime(2026, 11, 1, 0, 0, tzinfo=timezone.utc)
    bars: list[Bar] = []
    for idx, c in enumerate(closes):
        prev_c = closes[idx - 1] if idx > 0 else c * 0.999
        o = prev_c
        hi = max(o, c) * (1.0 + spread_pct)
        lo = max(0.0001, min(o, c) * (1.0 - spread_pct))
        vol = volumes[idx] if volumes is not None else 50_000.0 + (idx % 5) * 2_500.0
        bars.append(
            Bar(
                symbol=symbol,
                timestamp=(base_dt + timedelta(hours=step_hours * idx)).isoformat(),
                open=round(o, 4),
                high=round(hi, 4),
                low=round(lo, 4),
                close=round(c, 4),
                volume=vol,
            )
        )
    return bars


def _make_trend_bars(
    symbol: str,
    *,
    n: int = 70,
    start_px: float = 100.0,
    step_pct: float = 0.006,
    spread_pct: float = 0.002,
    start: Optional[datetime] = None,
) -> list[Bar]:
    closes = [start_px * ((1.0 + step_pct) ** i) for i in range(n)]
    return _make_bars(symbol, closes, spread_pct=spread_pct, start=start)


def _make_correlated_bars(
    symbol: str,
    returns: list[float],
    *,
    start_px: float = 100.0,
    start: Optional[datetime] = None,
) -> list[Bar]:
    closes = [start_px]
    for r in returns:
        closes.append(max(0.01, closes[-1] * math.exp(r)))
    return _make_bars(symbol, closes, spread_pct=0.002, start=start)


class _FakeHttpxResponse:
    def __init__(self, payload: Any = None, *, text: str = "", status_code: int = 200) -> None:
        self._payload = payload
        self.text = text
        self.status_code = status_code

    def json(self) -> Any:
        return self._payload


def _patch_sentiment_httpx(
    monkeypatch: pytest.MonkeyPatch,
    responder,
) -> list[tuple[str, dict[str, Any]]]:
    calls: list[tuple[str, dict[str, Any]]] = []

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb) -> None:
            return None

        async def get(self, url: str, **kwargs):
            calls.append((url, kwargs))
            return responder(url, kwargs)

    monkeypatch.setattr("meridian.sentiment.engine.httpx.AsyncClient", _FakeAsyncClient)
    return calls


# ---------------------------------------------------------------------------
# Pillar 1: Multi-Timeframe, Macro Regime & Relative Strength
# ---------------------------------------------------------------------------


def test_mtf_context_macro_regime_relative_strength_and_alignment():
    # 1) Timeframe mapping
    assert HIGHER_TF_MAP["1h"] == "4h"
    assert higher_timeframe_for("1m") == "15m"
    assert higher_timeframe_for("5m") == "1h"
    assert higher_timeframe_for("15m") == "4h"
    assert higher_timeframe_for("4h") == "1d"
    assert higher_timeframe_for("1d") == "1d"

    # 2) MTF context: insufficient bars -> neutral; strong up/down trends -> bullish/bearish with ADX >= 25
    short_htf = _make_trend_bars("SPY", n=15, start_px=500.0, step_pct=0.005)
    mtf_short = analyze_mtf_context("SPY", short_htf, short_htf, "4h")
    assert mtf_short["htf_trend"] == "neutral"
    assert mtf_short["aligned_long"] is False
    assert mtf_short["aligned_short"] is False
    assert mtf_short["htf_adx"] == 0.0

    bull_htf = _make_trend_bars("SPY", n=70, start_px=500.0, step_pct=0.007, spread_pct=0.001)
    mtf_bull = analyze_mtf_context("SPY", bull_htf, bull_htf, "4h")
    assert mtf_bull["htf_timeframe"] == "4h"
    assert mtf_bull["htf_trend"] == "bullish"
    assert mtf_bull["aligned_long"] is True
    assert mtf_bull["aligned_short"] is False
    assert mtf_bull["htf_adx"] >= 25.0
    assert mtf_bull["htf_ema_slope_pct"] > 0.0

    bear_htf = _make_trend_bars("SPY", n=70, start_px=500.0, step_pct=-0.007, spread_pct=0.001)
    mtf_bear = analyze_mtf_context("SPY", bear_htf, bear_htf, "4h")
    assert mtf_bear["htf_trend"] == "bearish"
    assert mtf_bear["aligned_short"] is True
    assert mtf_bear["aligned_long"] is False
    assert mtf_bear["htf_adx"] >= 25.0
    assert mtf_bear["htf_ema_slope_pct"] < 0.0

    # 3) Macro regime for equity (SPY/QQQ anchors) and crypto (BTC-USD/ETH-USD anchors) + high_vol regime
    bars_map = {
        "SPY": _make_trend_bars("SPY", n=60, start_px=500.0, step_pct=0.005),
        "QQQ": _make_trend_bars("QQQ", n=60, start_px=450.0, step_pct=0.006),
        "NVDA": _make_trend_bars("NVDA", n=60, start_px=120.0, step_pct=0.009),
        "AAPL": _make_trend_bars("AAPL", n=60, start_px=210.0, step_pct=0.004),
        "BTC-USD": _make_trend_bars("BTC-USD", n=60, start_px=98_000.0, step_pct=-0.006),
        "ETH-USD": _make_trend_bars("ETH-USD", n=60, start_px=3_800.0, step_pct=-0.007),
        "SOL-USD": _make_trend_bars("SOL-USD", n=60, start_px=240.0, step_pct=-0.008),
    }
    macro_eq = compute_macro_regime(bars_map, "equity")
    assert macro_eq["bias"] == "bullish"
    assert macro_eq["breadth_pct"] == 100.0
    assert "SPY" in macro_eq["anchors"] and "QQQ" in macro_eq["anchors"]
    assert macro_eq["anchor_adx"] > 0.0

    macro_crypto = compute_macro_regime(bars_map, AssetClass.CRYPTO)
    assert macro_crypto["bias"] == "bearish"
    assert macro_crypto["breadth_pct"] == 0.0
    assert "BTC-USD" in macro_crypto["anchors"] and "ETH-USD" in macro_crypto["anchors"]

    # High-volatility expansion detection on anchors
    calm = [100.0 + (0.05 if i % 2 == 0 else -0.04) for i in range(45)]
    spike = [100.0 + (4.5 if i % 2 == 0 else -4.2) for i in range(15)]
    vol_bars = _make_bars("SPY", calm, spread_pct=0.001) + _make_bars(
        "SPY",
        spike,
        spread_pct=0.035,
        start=datetime(2026, 11, 3, 0, 0, tzinfo=timezone.utc),
    )
    high_vol_macro = compute_macro_regime({"SPY": vol_bars, "QQQ": vol_bars}, "equity")
    assert high_vol_macro["vol_regime"] == "high_vol"

    # 4) Relative strength ranking across symbols
    rs = rank_relative_strength(
        {
            "NVDA": _make_trend_bars("NVDA", n=30, start_px=100.0, step_pct=0.012),
            "SPY": _make_trend_bars("SPY", n=30, start_px=100.0, step_pct=0.003),
            "AAPL": _make_trend_bars("AAPL", n=30, start_px=100.0, step_pct=-0.006),
        },
        ["NVDA", "SPY", "AAPL"],
    )
    assert rs["NVDA"]["rs_rank"] == 1.0
    assert rs["SPY"]["rs_rank"] == 0.5
    assert rs["AAPL"]["rs_rank"] == 0.0
    assert rs["NVDA"]["ret_20_pct"] > rs["SPY"]["ret_20_pct"] > rs["AAPL"]["ret_20_pct"]
    assert rs["NVDA"]["rs_score"] > rs["AAPL"]["rs_score"]
    assert rank_relative_strength({}, []) == {}

    # 5) Alignment weight boost and strict_filter veto when opposing HTF ADX >= 25
    aligned_res = evaluate_mtf_macro_alignment("buy", mtf_bull, macro_eq, enabled=True, strict=False)
    assert aligned_res["allowed"] is True
    assert aligned_res["weight"] == 1.12

    soft_opp = evaluate_mtf_macro_alignment("buy", mtf_bear, {"bias": "neutral", "anchor_adx": 15.0, "breadth_pct": 50.0}, enabled=True, strict=False)
    assert soft_opp["allowed"] is True
    assert soft_opp["weight"] == 0.78

    macro_opp = evaluate_mtf_macro_alignment("buy", mtf_short, macro_crypto, enabled=True, strict=False)
    assert macro_opp["allowed"] is True
    assert macro_opp["weight"] == 0.85

    strict_veto = evaluate_mtf_macro_alignment("buy", mtf_bear, macro_eq, enabled=True, strict=True)
    assert strict_veto["allowed"] is False
    assert "Strict MTF veto" in strict_veto["detail"]

    weak_htf_bear = {**mtf_bear, "htf_adx": 19.5}
    strict_weak_ok = evaluate_mtf_macro_alignment("buy", weak_htf_bear, macro_eq, enabled=True, strict=True)
    assert strict_weak_ok["allowed"] is True

    disabled_res = evaluate_mtf_macro_alignment("buy", mtf_bear, macro_crypto, enabled=False, strict=True)
    assert disabled_res["allowed"] is True
    assert disabled_res["weight"] == 1.0


# ---------------------------------------------------------------------------
# Pillar 2: Cross-Asset Correlation Matrix, Portfolio Heat Guard & Pyramiding
# ---------------------------------------------------------------------------


def test_cross_asset_correlation_matrix_and_portfolio_heat_guard():
    base_rets = [0.014 if (i % 3 != 0) else -0.011 for i in range(40)]
    qqq_rets = [r * 0.96 + 0.0004 * ((i % 2) * 2 - 1) for i, r in enumerate(base_rets)]
    mnq_rets = [r * 1.04 - 0.0003 * ((i % 2) * 2 - 1) for i, r in enumerate(base_rets)]
    btc_rets = [-r * 0.85 if i % 4 != 0 else 0.018 for i, r in enumerate(base_rets)]

    bars_by_sym = {
        "NVDA": _make_correlated_bars("NVDA", base_rets, start_px=140.0),
        "QQQ": _make_correlated_bars("QQQ", qqq_rets, start_px=500.0),
        "MNQ": _make_correlated_bars("MNQ", mnq_rets, start_px=21_000.0),
        "BTC-USD": _make_correlated_bars("BTC-USD", btc_rets, start_px=95_000.0),
    }

    corr_out = compute_correlation_matrix(bars_by_sym, ["NVDA", "MNQ", "QQQ", "BTC-USD"], window=60)
    assert corr_out["symbols"] == ["NVDA", "MNQ", "QQQ", "BTC-USD"]
    assert corr_out["matrix"][0][0] == 1.0
    assert corr_out["matrix"][0][1] > 0.90  # NVDA (equity) & MNQ (futures) strongly co-moving
    pair_sets = {frozenset((p["sym_a"], p["sym_b"])) for p in corr_out["high_pairs"]}
    assert frozenset(("NVDA", "MNQ")) in pair_sets

    now_iso = datetime.now(timezone.utc).isoformat()
    open_nvda = Position(
        symbol="NVDA",
        asset_class=AssetClass.EQUITY,
        qty=20.0,
        side="long",
        avg_entry_price=140.0,
        market_price=142.0,
        stop_loss=132.0,  # $160 open risk
        opened_at=now_iso,
        updated_at=now_iso,
    )
    open_qqq = Position(
        symbol="QQQ",
        asset_class=AssetClass.EQUITY,
        qty=10.0,
        side="long",
        avg_entry_price=500.0,
        market_price=505.0,
        stop_loss=485.0,  # $150 open risk
        opened_at=now_iso,
        updated_at=now_iso,
    )

    # 1) Empty positions -> always allowed
    empty_guard = check_correlation_guard("MNQ", "buy", 150.0, [], bars_by_sym, equity=25_000.0)
    assert empty_guard["allowed"] is True
    assert empty_guard["corr_adjusted_heat_usd"] == 150.0

    # 2) Cross-asset directional overlap (NVDA + QQQ long, candidate MNQ long) -> blocked by count
    blocked_count = check_correlation_guard(
        candidate_symbol="MNQ",
        candidate_side="buy",
        candidate_risk_usd=140.0,
        open_positions=[open_nvda, open_qqq],
        bars_by_symbol=bars_by_sym,
        equity=50_000.0,
        max_pairwise_corr=0.80,
        max_correlated_positions=2,
        max_portfolio_heat_pct=0.045,
    )
    assert blocked_count["allowed"] is False
    assert blocked_count["high_corr_count"] == 2
    assert blocked_count["max_corr"] > 0.90
    assert "Correlation guard" in blocked_count["reason"]

    # 3) Opposing/hedging direction (MNQ short vs NVDA/QQQ long) -> negative signed corr & lower adjusted heat
    hedged = check_correlation_guard(
        candidate_symbol="MNQ",
        candidate_side="sell",
        candidate_risk_usd=140.0,
        open_positions=[open_nvda, open_qqq],
        bars_by_symbol=bars_by_sym,
        equity=50_000.0,
        max_pairwise_corr=0.80,
        max_correlated_positions=2,
        max_portfolio_heat_pct=0.045,
    )
    assert hedged["allowed"] is True
    assert hedged["high_corr_count"] == 0
    assert hedged["max_corr"] < 0.0
    assert hedged["corr_adjusted_heat_usd"] < blocked_count["corr_adjusted_heat_usd"]

    # 4) Correlation-adjusted heat cap blocks even 1 correlated pair when sqrt(r^T Sigma r) exceeds cap
    heavy_nvda = open_nvda.model_copy(update={"qty": 35.0, "stop_loss": 130.0})  # $350 open risk
    blocked_heat = check_correlation_guard(
        candidate_symbol="MNQ",
        candidate_side="buy",
        candidate_risk_usd=350.0,
        open_positions=[heavy_nvda],
        bars_by_symbol=bars_by_sym,
        equity=10_000.0,  # 10_000 * 0.045 * 1.15 = $517.50 cap; corr-adj heat ~ $695
        max_pairwise_corr=0.80,
        max_correlated_positions=2,
        max_portfolio_heat_pct=0.045,
    )
    assert blocked_heat["allowed"] is False
    assert blocked_heat["corr_adjusted_heat_usd"] > 517.5
    assert "Correlation-adjusted heat" in blocked_heat["reason"]


def test_risk_free_pyramiding_gates_and_paper_adapter_increment(tmp_path: Path):
    now_iso = datetime.now(timezone.utc).isoformat()
    base_pos = Position(
        symbol="SPY",
        asset_class=AssetClass.EQUITY,
        qty=10.0,
        side="long",
        avg_entry_price=500.0,
        market_price=506.0,
        stop_loss=496.0,
        initial_risk_per_unit=4.0,
        breakeven_activated=False,
        pyramid_count=0,
        opened_at=now_iso,
        updated_at=now_iso,
    )

    # Blocked before breakeven lock
    no_be = evaluate_pyramid_opportunity(base_pos, current_price=506.0, current_atr=2.0, desired_side="buy")
    assert no_be["allowed"] is False
    assert "Breakeven" in no_be["reason"]

    # Blocked if breakeven flag set but stop_loss still below entry
    bad_sl = base_pos.model_copy(update={"breakeven_activated": True, "stop_loss": 499.0})
    unlocked = evaluate_pyramid_opportunity(bad_sl, current_price=506.0, current_atr=2.0, desired_side="buy")
    assert unlocked["allowed"] is False
    assert "avg_entry_price" in unlocked["reason"]

    # Blocked below +1.0R
    locked_pos = base_pos.model_copy(update={"breakeven_activated": True, "stop_loss": 500.5})
    below_1r = evaluate_pyramid_opportunity(locked_pos, current_price=503.0, current_atr=2.0, desired_side="buy")
    assert below_1r["allowed"] is False
    assert below_1r["open_r"] < 1.0

    # Blocked on opposing side
    opp_side = evaluate_pyramid_opportunity(locked_pos, current_price=506.0, current_atr=2.0, desired_side="sell")
    assert opp_side["allowed"] is False

    # Allowed when breakeven locked >= entry and open_r >= 1.0
    ok_pyr = evaluate_pyramid_opportunity(locked_pos, current_price=506.0, current_atr=2.0, desired_side="buy")
    assert ok_pyr["allowed"] is True
    assert ok_pyr["scale_factor"] == 0.50
    assert ok_pyr["open_r"] == 1.5
    assert ok_pyr["new_stop_loss"] is not None and ok_pyr["new_stop_loss"] >= 500.5

    # Short-side pyramiding check
    short_pos = Position(
        symbol="QQQ",
        asset_class=AssetClass.EQUITY,
        qty=10.0,
        side="short",
        avg_entry_price=400.0,
        market_price=394.0,
        stop_loss=399.5,
        initial_risk_per_unit=4.0,
        breakeven_activated=True,
        pyramid_count=0,
        opened_at=now_iso,
        updated_at=now_iso,
    )
    ok_short = evaluate_pyramid_opportunity(short_pos, current_price=394.0, current_atr=1.8, desired_side="sell")
    assert ok_short["allowed"] is True
    assert ok_short["new_stop_loss"] is not None and ok_short["new_stop_loss"] <= 399.5

    # PaperAdapter pyramid_count increment + breakeven preservation + monotonic SL tightening + SQLite persistence
    db = Database(tmp_path / "pyr.db")
    try:
        settings = Settings(db_path=str(tmp_path / "pyr.db"), initial_capital=50_000.0, market_data_mode="simulated")
        hub = MarketDataHub(initial_bars=120, seed=42, db=db, mode="simulated")
        hub.set_synthetic_price("SPY", 500.0)
        adapter = PaperAdapter(settings, hub, db=db)

        async def _run_pyr():
            o1 = await adapter.place_order(
                OrderRequest(
                    symbol="SPY",
                    side=OrderSide.BUY,
                    qty=10.0,
                    order_type=OrderType.MARKET,
                    asset_class=AssetClass.EQUITY,
                    stop_loss=496.0,
                    take_profit=520.0,
                    meta={"signal_price": 500.0},
                )
            )
            assert o1.status == OrderStatus.FILLED
            pos1 = (await adapter.get_positions())[0]
            assert pos1.pyramid_count == 0
            assert pos1.signal_price == 500.0

            # Simulate favorable advance and breakeven lock
            hub.set_synthetic_price("SPY", 506.0)
            locked_sl = round(pos1.avg_entry_price + 0.5, 2)
            adapter.update_position_risk(
                "SPY",
                stop_loss=locked_sl,
                take_profit=520.0,
                high_water_mark=506.0,
                low_water_mark=pos1.avg_entry_price,
                breakeven_activated=True,
            )
            pos_ready = (await adapter.get_positions())[0]
            decision = evaluate_pyramid_opportunity(pos_ready, current_price=506.0, current_atr=1.5, desired_side="buy")
            assert decision["allowed"] is True

            o2 = await adapter.place_order(
                OrderRequest(
                    symbol="SPY",
                    side=OrderSide.BUY,
                    qty=5.0,
                    order_type=OrderType.MARKET,
                    asset_class=AssetClass.EQUITY,
                    stop_loss=decision["new_stop_loss"],
                    take_profit=520.0,
                    meta={"pyramid_add": True, "signal_price": 506.0},
                )
            )
            assert o2.status == OrderStatus.FILLED
            assert o2.trade_id == pos1.trade_id
            pos2 = (await adapter.get_positions())[0]
            return pos2, locked_sl, decision

        pos_after, prev_locked_sl, decision = asyncio.run(_run_pyr())
        assert pos_after.pyramid_count == 1
        assert pos_after.qty == 15.0
        assert pos_after.breakeven_activated is True
        assert pos_after.stop_loss is not None and pos_after.stop_loss >= prev_locked_sl
        assert pos_after.stop_loss == max(prev_locked_sl, decision["new_stop_loss"])

        # Persisted in SQLite positions table
        db_positions = db.list_positions(broker="paper")
        assert len(db_positions) == 1
        assert db_positions[0].pyramid_count == 1
        assert db_positions[0].breakeven_activated is True

        # Max adds = 1 now blocks any 2nd pyramid attempt
        blocked_second = evaluate_pyramid_opportunity(
            pos_after,
            current_price=510.0,
            current_atr=1.5,
            desired_side="buy",
            max_pyramid_adds=1,
        )
        assert blocked_second["allowed"] is False
        assert "Max pyramid adds" in blocked_second["reason"]
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Pillar 3: MAE/MFE Telemetry, Implementation Shortfall, Walk-Forward & Decay
# ---------------------------------------------------------------------------


def test_paper_lifecycle_mae_mfe_slippage_and_review_diagnostics(tmp_path: Path):
    db = Database(tmp_path / "telemetry.db")
    try:
        settings = Settings(
            db_path=str(tmp_path / "telemetry.db"),
            initial_capital=100_000.0,
            market_data_mode="simulated",
            paper_slippage_bps=3.0,
            paper_commission_bps=1.0,
        )
        hub = MarketDataHub(initial_bars=120, seed=42, db=db, mode="simulated")
        hub.set_synthetic_price("SPY", 500.0)
        adapter = PaperAdapter(settings, hub, db=db)

        async def _trade_lifecycle():
            entry_ord = await adapter.place_order(
                OrderRequest(
                    symbol="SPY",
                    side=OrderSide.BUY,
                    qty=10.0,
                    order_type=OrderType.MARKET,
                    asset_class=AssetClass.EQUITY,
                    strategy_id="momentum_breakout",
                    stop_loss=490.0,
                    take_profit=530.0,
                    meta={"signal_price": 500.0},
                )
            )
            assert entry_ord.status == OrderStatus.FILLED
            pos = (await adapter.get_positions())[0]
            # Adverse excursion down to -0.5R, then favorable excursion up to +2.0R, then pullback exit at +1.0R
            adapter.update_position_risk(
                "SPY",
                stop_loss=490.0,
                take_profit=530.0,
                high_water_mark=round(pos.avg_entry_price + 20.0, 2),
                low_water_mark=round(pos.avg_entry_price - 5.0, 2),
                breakeven_activated=True,
            )
            hub.set_synthetic_price("SPY", 510.0)
            close_ord = await adapter.close_position("SPY", reason="risk:stop_loss")
            assert close_ord is not None and close_ord.status == OrderStatus.FILLED

        asyncio.run(_trade_lifecycle())
        trades = db.list_trade_journal(limit=10)
        assert len(trades) == 1
        tr = trades[0]
        assert tr["mae_r"] > 0.45
        assert tr["mfe_r"] >= 1.9
        assert tr["signal_price"] is not None and tr["signal_price"] > 0.0
        assert tr["slippage_bps"] >= 2.0

        attr = compute_attribution(trades)
        ov = attr["overall"]
        assert ov["avg_mae_r"] > 0.45
        assert ov["avg_mfe_r"] >= 1.9
        assert 0.0 < ov["capture_efficiency"] < 1.0
        assert ov["avg_slippage_bps"] >= 2.0

        # Seed diagnostics triggers for generate_review:
        # 1) High MAE on winners (> 0.95R), 2) High MFE giveback (avg_mfe_r >= 1.5 & avg_r < 0.45),
        # 3) Elevated slippage (>= 8.0 bps)
        now_iso = datetime.now(timezone.utc).isoformat()
        for idx in range(3):
            db.save_trade_journal_entry(
                {
                    "trade_id": f"tr-diag-{idx}",
                    "session_id": "sess-diag",
                    "broker": "paper",
                    "mode": "paper",
                    "symbol": "NVDA",
                    "asset_class": "equity",
                    "strategy_id": "mean_reversion_zscore",
                    "side": "long",
                    "qty": 5.0,
                    "entry_price": 100.0,
                    "exit_price": 101.0,
                    "gross_pnl": 5.0,
                    "commission": 0.2,
                    "net_pnl": 4.8,
                    "return_pct": 0.96,
                    "r_multiple": 0.15,
                    "mae_r": 1.25,
                    "mfe_r": 2.1,
                    "signal_price": 100.0,
                    "slippage_bps": 12.5,
                    "hold_seconds": 120.0,
                    "exit_reason": "risk:stop_loss",
                    "regime": "choppy",
                    "opened_at": now_iso,
                    "closed_at": now_iso,
                }
            )

        reg = StrategyRegistry(db=db)
        from meridian.ai.router import AIHarnessRouter

        advisor = AutonomyAdvisor(db, reg, settings, AIHarnessRouter(settings, db=db))
        cfg = AutonomyConfig(partial_tp_enabled=False, smart_limit_execution=False)
        review = asyncio.run(
            advisor.generate_review(
                session_id="sess-diag",
                broker="paper",
                mode="paper",
                autonomy_cfg=cfg,
                use_ai=False,
            )
        )
        summary = review["summary"]
        wrong_text = " ".join(summary["what_went_wrong"]).lower()
        assert "mae" in wrong_text
        assert "giveback" in wrong_text or "mfe" in wrong_text
        assert "slippage" in wrong_text or "shortfall" in wrong_text

        action_kinds = {a["action"] for a in summary["recommended_actions"]}
        assert "widen_atr_stop_buffer" in action_kinds
        assert "enable_partial_tp_and_tighter_trail" in action_kinds
        assert "enable_smart_limit_execution" in action_kinds

        applied = asyncio.run(
            advisor.apply_review_actions(
                review["review_id"],
                cfg,
                lambda _c: None,
            )
        )
        assert applied["autonomy_config"]["partial_tp_enabled"] is True
        assert applied["autonomy_config"]["smart_limit_execution"] is True
    finally:
        db.close()


class _DeterministicBacktestStrategy(Strategy):
    """Test-only strategy asserting causal HTF context and emitting deterministic entries."""

    strategy_id = "deterministic_test_strat"
    name = "Deterministic Test"
    category = "Test"
    description = "Test-only causal backtest strategy"
    supported_assets = [AssetClass.EQUITY]
    default_params = {"entry_bar": 30}
    param_grid = {}

    def __init__(self) -> None:
        super().__init__()
        self.observed_contexts: list[tuple[str, dict[str, Any]]] = []

    def evaluate(
        self,
        symbol: str,
        bars: list[Bar],
        params: Optional[dict[str, Any]] = None,
        context: Optional[dict[str, Any]] = None,
    ) -> StrategySignal:
        ctx = dict(context or {})
        self.observed_contexts.append((bars[-1].timestamp, ctx))
        cfg = {**self.default_params, **(params or {})}
        action = SignalAction.BUY if len(bars) == int(cfg["entry_bar"]) else SignalAction.HOLD
        px = bars[-1].close
        return StrategySignal(
            signal_id=f"sig-bt-{len(bars)}",
            strategy_id=self.strategy_id,
            symbol=symbol,
            action=action,
            confidence=0.90,
            price=px,
            stop_loss=round(px * 0.96, 2),
            take_profit=round(px * 1.12, 2),
            reason="deterministic entry",
            timestamp=bars[-1].timestamp,
        )


def test_walk_forward_risk_manager_parity_causal_htf_and_embargo(tmp_path: Path):
    # Price path: flat warmup (30 bars), dip (-2.5%) for MAE, then sustained rally (+15%) for MFE & TP1
    closes = (
        [100.0 + (0.15 if i % 2 == 0 else -0.15) for i in range(30)]
        + [99.5, 98.4, 97.6, 98.2]
        + [99.0 + i * 0.9 for i in range(25)]
    )
    bars = _make_bars("SPY", closes, spread_pct=0.003)
    strat = _DeterministicBacktestStrategy()
    bt_settings = Settings(
        initial_capital=50_000.0,
        atr_sl_mult=2.0,
        atr_tp_mult=4.5,
        partial_tp_r=1.0,
        partial_tp_fraction=0.5,
    )
    metrics = run_backtest(
        strat,
        "SPY",
        bars,
        initial_capital=50_000.0,
        warmup=25,
        settings=bt_settings,
        use_risk_manager=True,
    )
    assert metrics.trade_count >= 1
    assert metrics.avg_mae_r > 0.0
    assert metrics.avg_mfe_r > 0.0
    assert len(strat.observed_contexts) >= 10
    for bar_ts, ctx in strat.observed_contexts:
        assert ctx.get("htf_timeframe") == "4h"
        htf_bars = ctx.get("htf_bars")
        assert isinstance(htf_bars, list) and len(htf_bars) >= 1
        # Strictly causal: HTF bars never exceed current bar timestamp
        assert max(b.timestamp for b in htf_bars) <= bar_ts

    # WalkForwardLab with Settings + embargo check
    db = Database(tmp_path / "wf_rm.db")
    try:
        reg = StrategyRegistry(db=db)
        lab = WalkForwardLab(registry=reg, db=db, settings=Settings(initial_capital=25_000.0))
        hub = MarketDataHub(initial_bars=340, seed=42)
        spy_bars = hub.get_bars("SPY", 340)
        wf_res = lab.run_walk_forward(
            strategy_id="momentum_breakout",
            symbol="SPY",
            bars=spy_bars,
            n_folds=3,
            train_ratio=0.7,
            embargo_bars=4,
            auto_promote=False,
            initial_capital=25_000.0,
        )
        assert len(wf_res.folds) == 3
        for fold in wf_res.folds:
            assert fold.train_end_idx + 4 <= fold.test_start_idx
            assert fold.test_end_idx > fold.test_start_idx
    finally:
        db.close()


def test_contextual_exponential_decay_and_performance_matrix(tmp_path: Path):
    db = Database(tmp_path / "decay.db")
    try:
        settings = Settings(db_path=str(tmp_path / "decay.db"))
        reg = StrategyRegistry(db=db)
        from meridian.ai.router import AIHarnessRouter

        advisor = AutonomyAdvisor(db, reg, settings, AIHarnessRouter(settings, db=db))
        now = datetime.now(timezone.utc)
        old_ts = (now - timedelta(days=42)).isoformat()  # 3 half-lives -> weight 0.125
        recent_ts = (now - timedelta(hours=2)).isoformat()  # weight ~1.0

        # Old losing trades in (equity, trending)
        for i in range(6):
            db.save_trade_journal_entry(
                {
                    "trade_id": f"tr-old-{i}",
                    "session_id": "s-old",
                    "broker": "paper",
                    "mode": "paper",
                    "symbol": "SPY",
                    "asset_class": "equity",
                    "strategy_id": "momentum_breakout",
                    "side": "long",
                    "qty": 5.0,
                    "entry_price": 500.0,
                    "exit_price": 495.0,
                    "gross_pnl": -25.0,
                    "commission": 0.5,
                    "net_pnl": -25.5,
                    "return_pct": -1.0,
                    "r_multiple": -1.0,
                    "mae_r": 1.0,
                    "mfe_r": 0.1,
                    "opened_at": old_ts,
                    "closed_at": old_ts,
                    "regime": "trending",
                }
            )

        # Recent winning trades in (equity, trending) -> dominate decayed stats
        for i in range(8):
            db.save_trade_journal_entry(
                {
                    "trade_id": f"tr-rec-{i}",
                    "session_id": "s-new",
                    "broker": "paper",
                    "mode": "paper",
                    "symbol": "NVDA",
                    "asset_class": "equity",
                    "strategy_id": "momentum_breakout",
                    "side": "long",
                    "qty": 5.0,
                    "entry_price": 140.0,
                    "exit_price": 147.0,
                    "gross_pnl": 35.0,
                    "commission": 0.5,
                    "net_pnl": 34.5,
                    "return_pct": 4.9,
                    "r_multiple": 1.8,
                    "mae_r": 0.2,
                    "mfe_r": 2.0,
                    "opened_at": recent_ts,
                    "closed_at": recent_ts,
                    "regime": "trending",
                }
            )

        # Recent losing trades in (crypto, choppy)
        for i in range(6):
            db.save_trade_journal_entry(
                {
                    "trade_id": f"tr-cry-{i}",
                    "session_id": "s-new",
                    "broker": "paper",
                    "mode": "paper",
                    "symbol": "BTC-USD",
                    "asset_class": "crypto",
                    "strategy_id": "momentum_breakout",
                    "side": "long",
                    "qty": 0.1,
                    "entry_price": 95_000.0,
                    "exit_price": 94_800.0,
                    "gross_pnl": -20.0,
                    "commission": 0.5,
                    "net_pnl": -20.5,
                    "return_pct": -0.22,
                    "r_multiple": -1.1,
                    "mae_r": 1.1,
                    "mfe_r": 0.1,
                    "opened_at": recent_ts,
                    "closed_at": recent_ts,
                    "regime": "choppy",
                }
            )

        # Backward-compatible 1-arg signature still returns 3-tuple
        g_wr, g_payoff, g_mult = advisor.strategy_performance_stats("momentum_breakout")
        assert 0.0 < g_wr < 1.0 and g_payoff > 0.0 and g_mult > 0.0

        eq_wr, _, eq_mult = advisor.strategy_performance_stats(
            "momentum_breakout", asset_class="equity", regime="trending"
        )
        cr_wr, _, cr_mult = advisor.strategy_performance_stats(
            "momentum_breakout", asset_class="crypto", regime="choppy"
        )
        assert eq_wr > g_wr > cr_wr
        assert eq_mult > g_mult > cr_mult
        assert eq_mult > 1.0
        assert cr_mult < 1.0

        matrix = advisor.contextual_performance_matrix()
        assert len(matrix) == 2
        by_ctx = {(r["strategy_id"], r["asset_class"], r["regime"]): r for r in matrix}
        eq_row = by_ctx[("momentum_breakout", "equity", "trending")]
        cr_row = by_ctx[("momentum_breakout", "crypto", "choppy")]
        assert eq_row["trade_count"] == 14
        # 8 recent (~1.0 each) + 6 aged 42 days (~0.125 each) -> decayed_trade_count ~ 8.75 << 14
        assert 8.5 <= eq_row["decayed_trade_count"] <= 9.0
        assert eq_row["win_rate"] > 0.90
        assert eq_row["size_mult"] > cr_row["size_mult"]
        assert cr_row["trade_count"] == 6
        assert cr_row["win_rate"] == 0.0
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Pillar 4: Virtual Shadow Mode Recovery
# ---------------------------------------------------------------------------


def test_shadow_tracker_recovery_and_auto_reenable(tmp_path: Path):
    db = Database(tmp_path / "shadow.db")
    try:
        settings = Settings(
            db_path=str(tmp_path / "shadow.db"),
            initial_capital=10_000.0,
            atr_sl_mult=2.0,
            atr_tp_mult=4.0,
            breakeven_trigger_r=1.0,
            trailing_atr_mult=1.5,
            stale_trade_bars=20,
        )
        risk = RiskManager(settings)
        hub = MarketDataHub(initial_bars=60, seed=42, db=db, mode="simulated")
        reg = StrategyRegistry(db=db)
        reg.toggle("momentum_breakout", enabled=False)
        assert reg.get("momentum_breakout").enabled is False

        tracker = ShadowTracker(db, risk, settings)
        from meridian.ai.router import AIHarnessRouter

        advisor = AutonomyAdvisor(db, reg, settings, AIHarnessRouter(settings, db=db))

        # HOLD signal ignored
        q_spy = hub.set_synthetic_price("SPY", 500.0)
        assert q_spy is not None
        tracker.record_signal(
            StrategySignal(
                signal_id="sh-hold",
                strategy_id="momentum_breakout",
                symbol="SPY",
                action=SignalAction.HOLD,
                confidence=0.2,
                price=500.0,
                reason="hold",
                timestamp=datetime.now(timezone.utc).isoformat(),
            ),
            q_spy,
            regime="trending",
        )
        assert len(tracker._open) == 0

        # Execute 4 profitable shadow trades on SPY, QQQ, AAPL, NVDA -> still < 5 min_trades
        win_specs = [("SPY", 500.0), ("QQQ", 400.0), ("AAPL", 200.0), ("NVDA", 120.0)]
        for idx, (sym, px) in enumerate(win_specs):
            q = hub.set_synthetic_price(sym, px)
            assert q is not None
            tracker.record_signal(
                StrategySignal(
                    signal_id=f"sh-win-{idx}",
                    strategy_id="momentum_breakout",
                    symbol=sym,
                    action=SignalAction.BUY,
                    confidence=0.88,
                    price=px,
                    stop_loss=px * 0.96,
                    take_profit=px * 1.08,
                    reason="shadow breakout",
                    timestamp=datetime.now(timezone.utc).isoformat(),
                ),
                q,
                regime="trending",
            )
            assert ("momentum_breakout", sym) in tracker._open
            # Intermediate tick past +1.1R activates trailing/breakeven without closing
            hub.set_synthetic_price(sym, px * 1.045)
            mid_closed = tracker.on_tick(hub)
            assert mid_closed == []
            assert tracker._open[("momentum_breakout", sym)]["breakeven_activated"] is True

            # Hit TP -> closes virtual trade into shadow_trades SQLite table
            hub.set_synthetic_price(sym, px * 1.09)
            closed_now = tracker.on_tick(hub)
            assert len(closed_now) == 1
            assert closed_now[0]["exit_reason"] == "take_profit"
            assert closed_now[0]["r_multiple"] > 1.5
            assert closed_now[0]["mfe_r"] > 1.5

        # With only 4 trades, not yet eligible for re-enable
        summ4 = tracker.recovery_summary(strategy_id="momentum_breakout", min_trades=5, min_pf=1.30)
        assert len(summ4) == 1
        assert summ4[0]["trade_count"] == 4
        assert summ4[0]["eligible_for_reenable"] is False

        # 5th profitable trade (short trade hitting trailing/take_profit on MSFT)
        q_msft = hub.set_synthetic_price("MSFT", 400.0)
        assert q_msft is not None
        tracker.record_signal(
            StrategySignal(
                signal_id="sh-win-5",
                strategy_id="momentum_breakout",
                symbol="MSFT",
                action=SignalAction.SELL,
                confidence=0.86,
                price=400.0,
                stop_loss=416.0,
                take_profit=368.0,
                reason="shadow short",
                timestamp=datetime.now(timezone.utc).isoformat(),
            ),
            q_msft,
            regime="trending",
        )
        hub.set_synthetic_price("MSFT", 365.0)
        closed_5 = tracker.on_tick(hub)
        assert len(closed_5) == 1
        assert closed_5[0]["side"] == "short"
        assert closed_5[0]["r_multiple"] > 1.5

        # Add a 6th virtual trade closing via trailing stop_loss (still profitable / small loss keeping PF >> 1.30)
        q_iwm = hub.set_synthetic_price("IWM", 200.0)
        assert q_iwm is not None
        tracker.record_signal(
            StrategySignal(
                signal_id="sh-trail-sl",
                strategy_id="momentum_breakout",
                symbol="IWM",
                action=SignalAction.BUY,
                confidence=0.84,
                price=200.0,
                stop_loss=194.0,
                take_profit=224.0,
                reason="shadow trailing stop test",
                timestamp=datetime.now(timezone.utc).isoformat(),
            ),
            q_iwm,
            regime="trending",
        )
        hub.set_synthetic_price("IWM", 208.0)  # +1.33R activates breakeven + trailing SL > 200
        assert tracker.on_tick(hub) == []
        locked_sl = tracker._open[("momentum_breakout", "IWM")]["stop_loss"]
        assert locked_sl > 200.0
        hub.set_synthetic_price("IWM", locked_sl - 0.5)
        closed_sl = tracker.on_tick(hub)
        assert len(closed_sl) == 1
        assert closed_sl[0]["exit_reason"] == "stop_loss"

        # Verify stale_exit trigger with a short stale_trade_bars tracker
        stale_settings = Settings(db_path=str(tmp_path / "shadow.db"), stale_trade_bars=2)
        stale_tracker = ShadowTracker(db, RiskManager(stale_settings), stale_settings)
        q_pltr = hub.set_synthetic_price("PLTR", 50.0)
        assert q_pltr is not None
        stale_tracker.record_signal(
            StrategySignal(
                signal_id="sh-stale-1",
                strategy_id="dual_ema_macd_trend",
                symbol="PLTR",
                action=SignalAction.BUY,
                confidence=0.80,
                price=50.0,
                stop_loss=47.0,
                take_profit=62.0,
                reason="stale exit test",
                timestamp=datetime.now(timezone.utc).isoformat(),
            ),
            q_pltr,
            regime="choppy",
        )
        assert stale_tracker.on_tick(hub) == []
        stale_closed = stale_tracker.on_tick(hub)
        assert len(stale_closed) == 1
        assert stale_closed[0]["exit_reason"] == "stale_exit"

        saved_rows = db.list_shadow_trades(strategy_id="momentum_breakout")
        assert len(saved_rows) == 6

        summ6 = tracker.recovery_summary(strategy_id="momentum_breakout", min_trades=5, min_pf=1.30)
        assert summ6[0]["trade_count"] == 6
        assert summ6[0]["wins"] >= 5
        assert summ6[0]["profit_factor"] >= 1.30
        assert summ6[0]["eligible_for_reenable"] is True

        # Preview review (auto_apply=False) recommends re_enable without toggling yet
        preview = advisor.generate_strategy_scorecard_review(window_days=30, auto_apply=False)
        snap_prev = next(r for r in preview["leaderboard"] if r["strategy_id"] == "momentum_breakout")
        assert snap_prev["recommendation"] == "re_enable"
        assert snap_prev["shadow_trades"] == 6
        assert snap_prev["shadow_pf"] >= 1.30
        assert reg.get("momentum_breakout").enabled is False

        # auto_apply=True sets recommendation="re_enable" AND re-enables the paused strategy
        applied = advisor.generate_strategy_scorecard_review(window_days=30, auto_apply=True)
        snap_app = next(r for r in applied["leaderboard"] if r["strategy_id"] == "momentum_breakout")
        assert snap_app["recommendation"] == "re_enable"
        assert snap_app["enabled"] is True
        assert reg.get("momentum_breakout").enabled is True
        assert {"action": "re_enable_strategy", "strategy_id": "momentum_breakout"} in applied["applied_actions"]
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Pillar 5: Streaming, Quote Staleness, Equity Sessions, Blackouts, Cost/Limits
# ---------------------------------------------------------------------------


def test_streaming_parsers_and_market_stream_manager_offline(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    # Kraken v2 ticker parsing
    kraken_raw = json.dumps(
        {
            "channel": "ticker",
            "type": "update",
            "timestamp": "2026-12-04T15:30:00Z",
            "data": [
                {"symbol": "BTC/USD", "bid": 95_000.0, "ask": 95_020.0, "last": 95_010.0, "volume": 125.5},
                {"symbol": "XBT/USD", "bid": 95_005.0, "ask": 95_015.0},
            ],
        }
    )
    k_updates = parse_kraken_v2_ticker(kraken_raw)
    assert len(k_updates) == 2
    assert k_updates[0]["symbol"] == "BTC-USD"
    assert k_updates[0]["last"] == 95_010.0
    assert k_updates[0]["bid"] == 95_000.0
    assert k_updates[0]["ask"] == 95_020.0
    assert k_updates[0]["source"] == "kraken_ws"
    assert k_updates[1]["symbol"] == "BTC-USD"
    assert k_updates[1]["last"] == 95_010.0  # midpoint fallback when last absent

    # Non-ticker or invalid Kraken payloads ignored cleanly
    assert parse_kraken_v2_ticker({"channel": "heartbeat"}) == []
    assert parse_kraken_v2_ticker("not-json") == []

    # Alpaca WS quote ('q') and trade ('t') parsing
    alpaca_raw = json.dumps(
        [
            {"T": "success", "msg": "authenticated"},
            {"T": "q", "S": "SPY", "bp": 591.10, "ap": 591.20, "t": "2026-12-04T15:30:01Z"},
            {"T": "t", "S": "NVDA", "p": 144.85, "t": "2026-12-04T15:30:02Z"},
        ]
    )
    a_updates = parse_alpaca_ws_message(alpaca_raw)
    assert len(a_updates) == 2
    assert a_updates[0]["symbol"] == "SPY"
    assert a_updates[0]["msg_type"] == "q"
    assert a_updates[0]["last"] == 591.15
    assert a_updates[0]["bid"] == 591.10 and a_updates[0]["ask"] == 591.20
    assert a_updates[1]["symbol"] == "NVDA"
    assert a_updates[1]["msg_type"] == "t"
    assert a_updates[1]["last"] == 144.85
    assert a_updates[1]["source"] == "alpaca_ws"

    # MarketStreamManager does not start in simulated mode
    sim_settings = Settings(market_data_mode="simulated", ws_streaming_enabled=True)
    sim_hub = MarketDataHub(initial_bars=40, seed=42, mode="simulated")
    sim_reg = AdapterRegistry(sim_settings, sim_hub)
    sim_mgr = MarketStreamManager(sim_hub, sim_reg, sim_settings)

    async def _check_sim():
        await sim_mgr.start()
        st = sim_mgr.status()
        assert st["enabled"] is False
        assert st["active"] is False

    asyncio.run(_check_sim())

    # Mocked offline WS streaming updates MarketDataHub and shuts down cleanly
    live_settings = Settings(
        db_path=str(tmp_path / "ws.db"),
        market_data_mode="live",
        ws_streaming_enabled=True,
    )
    live_hub = MarketDataHub(initial_bars=40, seed=42, mode="live")
    live_reg = AdapterRegistry(
        live_settings,
        live_hub,
        getenv=lambda k, d="": {"APCA_API_KEY_ID": "test-key", "APCA_API_SECRET_KEY": "test-sec"}.get(k, d),
    )

    class _FakeWS:
        def __init__(self, messages: list[str]) -> None:
            self._messages = list(messages)
            self.sent: list[dict[str, Any]] = []

        async def send(self, payload: str) -> None:
            self.sent.append(json.loads(payload))

        def __aiter__(self):
            return self._gen()

        async def _gen(self):
            for m in self._messages:
                yield m
            await asyncio.sleep(5.0)

    kraken_ws = _FakeWS([kraken_raw])
    alpaca_ws = _FakeWS([alpaca_raw])

    class _FakeConnectCM:
        def __init__(self, url: str, *args, **kwargs) -> None:
            self.url = url

        async def __aenter__(self):
            return kraken_ws if "kraken" in self.url else alpaca_ws

        async def __aexit__(self, exc_type, exc, tb) -> None:
            return None

    monkeypatch.setattr(streaming_mod.websockets, "connect", _FakeConnectCM)

    mgr = MarketStreamManager(live_hub, live_reg, live_settings)

    async def _run_mock_ws():
        await mgr.start()
        for _ in range(30):
            if mgr.msg_counts["kraken"] >= 2 and mgr.msg_counts["alpaca"] >= 2:
                break
            await asyncio.sleep(0.02)
        st = mgr.status()
        await mgr.stop()
        return st

    st = asyncio.run(_run_mock_ws())
    assert st["enabled"] is True
    assert st["total_messages"] >= 4
    assert any(m.get("method") == "subscribe" for m in kraken_ws.sent)
    assert any(m.get("action") == "auth" for m in alpaca_ws.sent)
    q_btc = live_hub.get_quote("BTC-USD")
    q_spy = live_hub.get_quote("SPY")
    assert q_btc is not None and q_btc.is_live is True and q_btc.last == 95_010.0
    assert q_spy is not None and q_spy.is_live is True and q_spy.last == 591.15


def test_market_data_quote_age_and_staleness_detection():
    hub = MarketDataHub(initial_bars=40, seed=42, mode="live")
    assert hub.quote_age_ms("UNKNOWN_SYM") == float("inf")

    # Simulated quotes are never flagged as stale live feeds
    assert hub.quote_age_ms("SPY") < 10_000.0
    assert hub.stale_symbols(max_age_sec=0.0) == {}

    # Live quote starts fresh, becomes stale when monotonic stamp ages beyond threshold
    hub.apply_live_quote("BTC-USD", last=96_000.0, bid=95_990.0, ask=96_010.0, source="kraken_ws")
    assert hub.quote_age_ms("BTC-USD") < 5_000.0
    assert "BTC-USD" not in hub.stale_symbols(max_age_sec=90.0)

    hub._quote_received_mono["BTC-USD"] = time.monotonic() - 125.0
    assert hub.quote_age_ms("BTC-USD") >= 120_000.0
    stale = hub.stale_symbols(max_age_sec=90.0)
    assert "BTC-USD" in stale and stale["BTC-USD"] >= 120.0

    # Refresh clears staleness
    hub.apply_live_quote("BTC-USD", last=96_100.0, source="kraken_ws")
    assert "BTC-USD" not in hub.stale_symbols(max_age_sec=90.0)


def test_us_equity_session_phases_and_compliance_enforcement():
    # Saturday / Sunday -> weekend_closed
    sat_utc = datetime(2026, 12, 5, 11, 0, tzinfo=ET_ZONE).astimezone(timezone.utc)
    sun_utc = datetime(2026, 12, 6, 11, 0, tzinfo=ET_ZONE).astimezone(timezone.utc)
    assert us_equity_session_status(sat_utc)["phase"] == "weekend_closed"
    assert us_equity_session_status(sun_utc)["phase"] == "weekend_closed"
    assert us_equity_session_status(sun_utc)["allow_new_entries"] is False

    # Wednesday sessions across full day in ET
    overnight_utc = datetime(2026, 12, 2, 3, 0, tzinfo=ET_ZONE).astimezone(timezone.utc)
    pre_utc = datetime(2026, 12, 2, 8, 30, tzinfo=ET_ZONE).astimezone(timezone.utc)
    open_whip_utc = datetime(2026, 12, 2, 9, 32, tzinfo=ET_ZONE).astimezone(timezone.utc)
    rth_utc = datetime(2026, 12, 2, 11, 0, tzinfo=ET_ZONE).astimezone(timezone.utc)
    close_auc_utc = datetime(2026, 12, 2, 15, 57, tzinfo=ET_ZONE).astimezone(timezone.utc)
    after_utc = datetime(2026, 12, 2, 17, 30, tzinfo=ET_ZONE).astimezone(timezone.utc)

    assert us_equity_session_status(overnight_utc)["phase"] == "overnight_closed"
    assert us_equity_session_status(pre_utc)["phase"] == "pre_market"
    assert us_equity_session_status(pre_utc, allow_extended_hours=False)["allow_new_entries"] is False
    assert us_equity_session_status(pre_utc, allow_extended_hours=True)["allow_new_entries"] is True

    whip = us_equity_session_status(open_whip_utc)
    assert whip["phase"] == "open_whipsaw"
    assert whip["is_rth"] is True
    assert whip["allow_new_entries"] is False

    rth = us_equity_session_status(rth_utc)
    assert rth["phase"] == "regular_hours"
    assert rth["is_rth"] is True
    assert rth["allow_new_entries"] is True

    close_auc = us_equity_session_status(close_auc_utc)
    assert close_auc["phase"] == "close_auction"
    assert close_auc["is_rth"] is True
    assert close_auc["allow_new_entries"] is False

    after = us_equity_session_status(after_utc)
    assert after["phase"] == "after_hours"
    assert after["allow_new_entries"] is False
    assert us_equity_session_status(after_utc, allow_extended_hours=True)["allow_new_entries"] is True

    # ComplianceGuard enforce_equity_session behavior
    guard = ComplianceGuard(Settings(account_type="margin", market_data_mode="live", equity_session_guard_enabled=True))
    now_iso = rth_utc.isoformat()
    acct = AccountSnapshot(
        broker="alpaca",
        equity=25_000.0,
        cash=25_000.0,
        buying_power=50_000.0,
        realized_pnl=0.0,
        unrealized_pnl=0.0,
        day_pnl=0.0,
        day_start_equity=25_000.0,
        drawdown_pct=0.0,
        gross_exposure=0.0,
        leverage=0.0,
        updated_at=now_iso,
    )
    open_spy = Position(
        symbol="SPY",
        asset_class=AssetClass.EQUITY,
        qty=5.0,
        side="long",
        avg_entry_price=585.0,
        market_price=588.0,
        opened_at=now_iso,
        updated_at=now_iso,
    )

    for closed_dt in (sun_utc, pre_utc, open_whip_utc, close_auc_utc, after_utc):
        res_block = guard.check_order_compliance(
            symbol="SPY",
            asset_class=AssetClass.EQUITY,
            side=OrderSide.BUY,
            order_notional=1_000.0,
            account=acct,
            positions=[],
            broker_id="paper",
            now_utc=closed_dt,
            enforce_equity_session=True,
        )
        assert res_block.allowed is False
        assert res_block.code == "equity_session_closed"

        # Closing / reducing orders MUST still be allowed outside regular hours
        res_close = guard.check_order_compliance(
            symbol="SPY",
            asset_class=AssetClass.EQUITY,
            side=OrderSide.SELL,
            order_notional=2_940.0,
            account=acct,
            positions=[open_spy],
            broker_id="paper",
            now_utc=closed_dt,
            enforce_equity_session=True,
        )
        assert res_close.allowed is True

    # Allowed during regular_hours; paper simulation stays 24/7 when enforce_equity_session=None
    res_rth = guard.check_order_compliance(
        symbol="SPY",
        asset_class=AssetClass.EQUITY,
        side=OrderSide.BUY,
        order_notional=1_000.0,
        account=acct,
        positions=[],
        broker_id="alpaca",
        now_utc=rth_utc,
    )
    assert res_rth.allowed is True

    res_paper_sun = guard.check_order_compliance(
        symbol="SPY",
        asset_class=AssetClass.EQUITY,
        side=OrderSide.BUY,
        order_notional=1_000.0,
        account=acct,
        positions=[],
        broker_id="paper",
        now_utc=sun_utc,
    )
    assert res_paper_sun.allowed is True


def test_catalyst_blackout_blocks_entries_allows_closing_orders(tmp_path: Path):
    db = Database(tmp_path / "blackout.db")
    try:
        now = datetime(2026, 12, 2, 11, 0, tzinfo=ET_ZONE).astimezone(timezone.utc)
        now_iso = now.isoformat()
        db.save_blackout_window(
            {
                "title": "FOMC Rate Decision",
                "scope": "equity",
                "symbol": None,
                "start_at": (now - timedelta(minutes=30)).isoformat(),
                "end_at": (now + timedelta(minutes=30)).isoformat(),
                "reason": "High-impact macro event",
            }
        )
        guard = ComplianceGuard(Settings(account_type="margin", market_data_mode="simulated"), db=db)
        acct = AccountSnapshot(
            broker="paper",
            equity=25_000.0,
            cash=25_000.0,
            buying_power=50_000.0,
            realized_pnl=0.0,
            unrealized_pnl=0.0,
            day_pnl=0.0,
            day_start_equity=25_000.0,
            drawdown_pct=0.0,
            gross_exposure=0.0,
            leverage=0.0,
            updated_at=now_iso,
        )
        open_spy = Position(
            symbol="SPY",
            asset_class=AssetClass.EQUITY,
            qty=5.0,
            side="long",
            avg_entry_price=585.0,
            market_price=588.0,
            opened_at=now_iso,
            updated_at=now_iso,
        )

        # New equity entry blocked with code="catalyst_blackout"
        blk = guard.check_order_compliance(
            symbol="SPY",
            asset_class=AssetClass.EQUITY,
            side=OrderSide.BUY,
            order_notional=1_200.0,
            account=acct,
            positions=[],
            now_utc=now,
        )
        assert blk.allowed is False
        assert blk.code == "catalyst_blackout"

        # Crypto entry not matched by scope="equity" remains allowed
        crypto_ok = guard.check_order_compliance(
            symbol="BTC-USD",
            asset_class=AssetClass.CRYPTO,
            side=OrderSide.BUY,
            order_notional=1_200.0,
            account=acct,
            positions=[],
            now_utc=now,
        )
        assert crypto_ok.allowed is True

        # Reducing/closing order on open SPY position STILL allowed during blackout
        close_ok = guard.check_order_compliance(
            symbol="SPY",
            asset_class=AssetClass.EQUITY,
            side=OrderSide.SELL,
            order_notional=2_940.0,
            account=acct,
            positions=[open_spy],
            now_utc=now,
        )
        assert close_ok.allowed is True

        # Readiness snapshot exposes active_blackouts and equity_session
        snap = guard.readiness_snapshot(acct, [open_spy], active_broker="paper", market_data_mode="simulated", now_utc=now)
        assert len(snap["active_blackouts"]) == 1
        assert snap["equity_session"]["phase"] == "regular_hours"
    finally:
        db.close()


def test_cost_vs_edge_gate_and_smart_limit_lower_slippage(tmp_path: Path):
    settings = Settings(
        db_path=str(tmp_path / "exec.db"),
        initial_capital=100_000.0,
        paper_slippage_bps=12.0,
        paper_commission_bps=1.0,
        cost_edge_max_pct=0.22,
        smart_limit_execution=True,
    )
    now_iso = datetime.now(timezone.utc).isoformat()

    # 1) Wide-spread / tiny-TP1 blocked by evaluate_cost_vs_edge
    wide_quote = Quote(
        symbol="SPY",
        asset_class=AssetClass.EQUITY,
        bid=99.00,
        ask=101.00,
        last=100.00,
        prev_close=100.00,
        change_pct=0.0,
        volume=50_000.0,
        atr=1.50,
        timestamp=now_iso,
    )
    blocked_cost = evaluate_cost_vs_edge(
        symbol="SPY",
        asset_class=AssetClass.EQUITY,
        side=OrderSide.BUY,
        quote=wide_quote,
        stop_px=98.00,
        tp1_px=100.50,
        qty=10.0,
        contract_multiplier=1.0,
        settings=settings,
    )
    assert blocked_cost["allowed"] is False
    assert blocked_cost["cost_to_tp1_pct"] > 0.22
    assert blocked_cost["spread_bps"] > 150.0

    # Tight spread + strong TP1 passes
    tight_quote = Quote(
        symbol="SPY",
        asset_class=AssetClass.EQUITY,
        bid=99.99,
        ask=100.01,
        last=100.00,
        prev_close=100.00,
        change_pct=0.0,
        volume=50_000.0,
        atr=1.50,
        timestamp=now_iso,
    )
    ok_cost = evaluate_cost_vs_edge(
        symbol="SPY",
        asset_class=AssetClass.EQUITY,
        side=OrderSide.BUY,
        quote=tight_quote,
        stop_px=97.00,
        tp1_px=104.00,
        qty=10.0,
        contract_multiplier=1.0,
        settings=settings,
    )
    assert ok_cost["allowed"] is True
    assert ok_cost["cost_to_tp1_pct"] < 0.22

    # 2) Smart limit price calculation & tick rounding
    q_nbbo = Quote(
        symbol="ES",
        asset_class=AssetClass.FUTURES,
        bid=6000.00,
        ask=6001.00,
        last=6000.50,
        prev_close=6000.00,
        change_pct=0.0,
        volume=10_000.0,
        atr=12.0,
        contract_multiplier=50.0,
        timestamp=now_iso,
    )
    assert compute_smart_limit_price("ES", AssetClass.FUTURES, OrderSide.BUY, q_nbbo, aggression=0.25) == 6000.25
    assert compute_smart_limit_price("ES", AssetClass.FUTURES, OrderSide.SELL, q_nbbo, aggression=0.25) == 6000.75

    # 3) SmartOrderExecutor lowers smart-limit slippage vs raw market on PaperAdapter
    db = Database(tmp_path / "exec.db")
    try:
        hub = MarketDataHub(initial_bars=40, seed=42, db=db, mode="simulated")
        hub.apply_live_quote("SPY", last=100.00, bid=99.98, ask=100.02, source="test")
        hub.apply_live_quote("NVDA", last=100.00, bid=99.98, ask=100.02, source="test")
        paper = PaperAdapter(settings, hub, db=db)
        executor = SmartOrderExecutor(settings, db=db, max_chase_bps=15.0, poll_delay_sec=0.0)

        q_spy = hub.get_quote("SPY")
        q_nvda = hub.get_quote("NVDA")
        assert q_spy is not None and q_nvda is not None

        async def _compare_exec():
            raw_ord = await executor.execute_entry(
                paper,
                OrderRequest(
                    symbol="SPY",
                    side=OrderSide.BUY,
                    qty=10.0,
                    order_type=OrderType.MARKET,
                    asset_class=AssetClass.EQUITY,
                ),
                q_spy,
                smart_limit=False,
            )
            smart_ord = await executor.execute_entry(
                paper,
                OrderRequest(
                    symbol="NVDA",
                    side=OrderSide.BUY,
                    qty=10.0,
                    order_type=OrderType.MARKET,
                    asset_class=AssetClass.EQUITY,
                ),
                q_nvda,
                smart_limit=True,
            )
            return raw_ord, smart_ord

        raw_ord, smart_ord = asyncio.run(_compare_exec())
        assert raw_ord.status == OrderStatus.FILLED and smart_ord.status == OrderStatus.FILLED
        assert smart_ord.order_type == OrderType.LIMIT
        assert smart_ord.meta.get("smart_limit") is True

        raw_slip_bps = ((float(raw_ord.avg_fill_price or 0.0) - q_spy.last) / q_spy.last) * 10_000.0
        smart_slip_bps = ((float(smart_ord.avg_fill_price or 0.0) - q_nvda.last) / q_nvda.last) * 10_000.0
        assert smart_slip_bps < raw_slip_bps

        asyncio.run(paper.close_position("SPY", reason="test_close"))
        assert executor.historical_slippage_bps("SPY", "paper") > 0.0

        # Also check live non-paper single-step chase path with a mock adapter
        class _MockLiveExecAdapter(BrokerAdapter):
            adapter_id = "alpaca"
            display_name = "Mock Alpaca"
            supported_assets = [AssetClass.EQUITY]
            capabilities = ["limit_orders"]

            def __init__(self) -> None:
                self.placed: list[OrderRequest] = []
                self.canceled: list[str] = []

            def is_configured(self) -> bool:
                return True

            async def health_check(self) -> dict[str, Any]:
                return {"ok": True}

            async def get_account(self) -> AccountSnapshot:
                raise NotImplementedError

            async def get_positions(self) -> list[Position]:
                return []

            async def get_orders(self, limit: int = 100) -> list[Order]:
                return [
                    Order(
                        order_id="live-1",
                        broker=self.adapter_id,
                        symbol="AAPL",
                        asset_class=AssetClass.EQUITY,
                        side=OrderSide.BUY,
                        order_type=OrderType.LIMIT,
                        qty=5.0,
                        filled_qty=0.0,
                        status=OrderStatus.NEW,
                        created_at=now_iso,
                        updated_at=now_iso,
                    )
                ]

            async def get_fills(self, limit: int = 100) -> list[Fill]:
                return []

            async def place_order(self, req: OrderRequest) -> Order:
                self.placed.append(req)
                is_first = len(self.placed) == 1
                return Order(
                    order_id="live-1" if is_first else "live-2",
                    broker=self.adapter_id,
                    symbol=req.symbol,
                    asset_class=AssetClass.EQUITY,
                    side=req.side,
                    order_type=req.order_type,
                    qty=float(req.qty or 0.0),
                    filled_qty=0.0 if is_first else float(req.qty or 0.0),
                    limit_price=req.limit_price,
                    avg_fill_price=None if is_first else req.limit_price,
                    status=OrderStatus.NEW if is_first else OrderStatus.FILLED,
                    created_at=now_iso,
                    updated_at=now_iso,
                )

            async def cancel_order(self, order_id: str) -> Order:
                self.canceled.append(order_id)
                return Order(
                    order_id=order_id,
                    broker=self.adapter_id,
                    symbol="AAPL",
                    asset_class=AssetClass.EQUITY,
                    side=OrderSide.BUY,
                    order_type=OrderType.LIMIT,
                    qty=5.0,
                    filled_qty=0.0,
                    status=OrderStatus.CANCELED,
                    created_at=now_iso,
                    updated_at=now_iso,
                )

            async def close_position(self, symbol: str, reason: str = "manual_close") -> Optional[Order]:
                return None

        mock_live = _MockLiveExecAdapter()
        chased_ord = asyncio.run(
            executor.execute_entry(
                mock_live,
                OrderRequest(symbol="AAPL", side=OrderSide.BUY, qty=5.0, order_type=OrderType.MARKET, asset_class=AssetClass.EQUITY),
                Quote(
                    symbol="AAPL",
                    asset_class=AssetClass.EQUITY,
                    bid=200.00,
                    ask=200.20,
                    last=200.10,
                    prev_close=200.00,
                    change_pct=0.05,
                    volume=50_000.0,
                    atr=2.0,
                    timestamp=now_iso,
                ),
                smart_limit=True,
            )
        )
        assert mock_live.canceled == ["live-1"]
        assert len(mock_live.placed) == 2
        assert chased_ord.status == OrderStatus.FILLED
        assert chased_ord.meta.get("smart_limit_chased") is True
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Pillar 6: Dynamic News/Dedupe, Cached AI Catalyst Veto & API Endpoints
# ---------------------------------------------------------------------------


def test_live_news_dynamic_symbols_dedupe_and_offline_fallback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    db = Database(tmp_path / "news.db")
    try:
        sent = SentimentEngine(db=db)
        sent.register_symbols(["MSTR", "AVAX-USD", "ARM"])

        assert "MSTR" in extract_symbols("MSTR surges on strong treasury accumulation", extra_symbols=sent._extra_symbols)
        assert "AVAX-USD" in extract_symbols("AVAX breaks out on institutional inflow", extra_symbols=sent._extra_symbols)

        # Headline normalization + dedupe=True avoids duplicate records
        it1 = sent.ingest_item("MSTR surges on strong revenue beat!", body="Details", dedupe=True)
        it2 = sent.ingest_item("  mstr   surges on strong revenue beat  ", body="Duplicate", dedupe=True)
        assert it1.news_id == it2.news_id
        assert len([x for x in sent.list_items(limit=100) if "MSTR" in x.symbols]) == 1

        # Offline fallback raises ConnectError inside mocked httpx -> never throws, returns 0 ingested
        def _offline_fail(url: str, kwargs: dict[str, Any]):
            raise httpx.ConnectError("offline test")

        _patch_sentiment_httpx(monkeypatch, _offline_fail)
        off_res = asyncio.run(sent.ingest_live_news(symbols=["MSTR", "AVAX-USD"], adapters=None))
        assert off_res["ingested"] == 0
        assert off_res["sources"] == []
        assert off_res["total_items"] >= 1

        # Mocked Alpaca News API + Yahoo RSS + CoinDesk RSS
        class _FakeAlpaca:
            api_key = "apca-key"
            api_secret = "apca-sec"

            def is_configured(self) -> bool:
                return True

        class _FakeAdapters:
            def get(self, name: str):
                return _FakeAlpaca() if name == "alpaca" else None

        yahoo_xml = """<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0"><channel>
          <item><title>ARM rallies on AI chip upgrade cycle</title><description>Strong data-center beat</description><pubDate>Fri, 04 Dec 2026 14:00:00 GMT</pubDate></item>
        </channel></rss>"""
        coindesk_xml = """<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0"><channel>
          <item><title>AVAX surges as Ethereum inflows accelerate</title><description>Crypto momentum</description><pubDate>Fri, 04 Dec 2026 14:15:00 GMT</pubDate></item>
        </channel></rss>"""

        def _live_mock(url: str, kwargs: dict[str, Any]):
            if "data.alpaca.markets" in url:
                return _FakeHttpxResponse(
                    payload={
                        "news": [
                            {
                                "id": 9001,
                                "headline": "MSTR announces expansion with strong institutional demand",
                                "summary": "Corporate update",
                                "source": "benzinga",
                                "symbols": ["MSTR"],
                                "created_at": "2026-12-04T14:30:00Z",
                            }
                        ]
                    }
                )
            if "feeds.finance.yahoo.com" in url:
                return _FakeHttpxResponse(text=yahoo_xml)
            if "coindesk.com" in url:
                return _FakeHttpxResponse(text=coindesk_xml)
            return _FakeHttpxResponse(status_code=404)

        _patch_sentiment_httpx(monkeypatch, _live_mock)
        live_res = asyncio.run(sent.ingest_live_news(symbols=["MSTR", "AVAX-USD", "ARM"], adapters=_FakeAdapters()))
        assert live_res["ingested"] == 3
        assert live_res["sources"] == ["alpaca", "yahoo_rss", "coindesk_rss"]

        # Second sync with identical payloads deduplicates completely
        repeat_res = asyncio.run(sent.ingest_live_news(symbols=["MSTR", "AVAX-USD", "ARM"], adapters=_FakeAdapters()))
        assert repeat_res["ingested"] == 0
    finally:
        db.close()


@pytest.mark.asyncio
async def test_ai_catalyst_veto_advisor_caching_veto_and_fail_open():
    class _FakeRouter:
        def __init__(self, *, has_harness: bool = True, responder=None) -> None:
            self.has_harness = has_harness
            self.responder = responder
            self.calls = 0

        def list_harnesses(self) -> list[dict[str, Any]]:
            return (
                [{"harness_id": "openrouter", "available": True, "default": True}]
                if self.has_harness
                else [{"harness_id": "openrouter", "available": False, "default": True}]
            )

        async def complete(self, req):
            self.calls += 1
            return self.responder(req)

    # 1) Disabled -> immediate pass without invoking AI
    r_disabled = _FakeRouter()
    adv_dis = AICatalystVetoAdvisor(r_disabled, ttl_seconds=600.0)  # type: ignore[arg-type]
    res_dis = await adv_dis.evaluate("NVDA", "buy", ["Earnings tonight"], enabled=False)
    assert res_dis["veto"] is False and res_dis["size_scale"] == 1.0 and r_disabled.calls == 0

    # 2) No available harness -> fails open
    r_no_h = _FakeRouter(has_harness=False)
    adv_no_h = AICatalystVetoAdvisor(r_no_h, ttl_seconds=600.0)  # type: ignore[arg-type]
    res_no_h = await adv_no_h.evaluate("NVDA", "buy", ["Earnings tonight"], enabled=True)
    assert res_no_h["veto"] is False and res_no_h["size_scale"] == 1.0 and r_no_h.calls == 0

    # 3) Mocked JSON veto + TTL cache hit on repeated (symbol, side)
    now_iso = datetime.now(timezone.utc).isoformat()
    r_veto = _FakeRouter(
        responder=lambda req: AIResponse(
            invocation_id="inv-1",
            harness_id="openrouter",
            model="test-model",
            ok=True,
            content=json.dumps({"veto": True, "size_scale": 0.5, "reason": "Emergency regulatory halt"}),
            latency_ms=10.0,
            created_at=now_iso,
        )
    )
    adv_veto = AICatalystVetoAdvisor(r_veto, ttl_seconds=600.0)  # type: ignore[arg-type]
    first = await adv_veto.evaluate("NVDA", "buy", ["SEC trading halt inquiry"], enabled=True)
    assert first["veto"] is True
    assert first["size_scale"] == 0.5
    assert first["cached"] is False
    assert r_veto.calls == 1

    second = await adv_veto.evaluate("nvda", "BUY", ["SEC trading halt inquiry"], enabled=True)
    assert second["veto"] is True
    assert second["cached"] is True
    assert r_veto.calls == 1  # served from cache

    # 4) Size-scale clamping to [0.5, 1.15]
    r_clamp = _FakeRouter(
        responder=lambda req: AIResponse(
            invocation_id="inv-2",
            harness_id="openrouter",
            model="test-model",
            ok=True,
            content='{"veto": false, "size_scale": 3.5, "reason": "Strong tailwind"}',
            latency_ms=10.0,
            created_at=now_iso,
        )
    )
    adv_clamp = AICatalystVetoAdvisor(r_clamp, ttl_seconds=600.0)  # type: ignore[arg-type]
    clamped = await adv_clamp.evaluate("SPY", "buy", ["Dovish FOMC"], enabled=True)
    assert clamped["veto"] is False
    assert clamped["size_scale"] == 1.15

    # 5) Invalid JSON or exception -> fails open cleanly
    r_bad = _FakeRouter(
        responder=lambda req: AIResponse(
            invocation_id="inv-3",
            harness_id="openrouter",
            model="test-model",
            ok=True,
            content="not valid json at all",
            latency_ms=10.0,
            created_at=now_iso,
        )
    )
    adv_bad = AICatalystVetoAdvisor(r_bad, ttl_seconds=600.0)  # type: ignore[arg-type]
    bad_res = await adv_bad.evaluate("AAPL", "buy", ["Mixed headline"], enabled=True)
    assert bad_res["veto"] is False
    assert bad_res["size_scale"] == 1.0
    assert bad_res["cached"] is False

    def _boom(_req):
        raise RuntimeError("gateway timeout")

    r_err = _FakeRouter(responder=_boom)
    adv_err = AICatalystVetoAdvisor(r_err, ttl_seconds=600.0)  # type: ignore[arg-type]
    err_res = await adv_err.evaluate("AAPL", "sell", ["Timeout test"], enabled=True)
    assert err_res["veto"] is False
    assert err_res["size_scale"] == 1.0


def test_intelligence_shadow_blackouts_and_news_sync_api_endpoints(
    monkeypatch: pytest.MonkeyPatch, client: TestClient
):
    engine = client.app.state.engine  # type: ignore[attr-defined]
    now = datetime.now(timezone.utc)

    # 1) GET /api/autonomy/intelligence
    intel_res = client.get("/api/autonomy/intelligence")
    assert intel_res.status_code == 200
    intel = intel_res.json()
    assert {
        "timestamp",
        "macro",
        "symbols",
        "correlation",
        "streams",
        "execution",
        "contextual_matrix",
        "shadow_recovery",
        "active_blackouts",
    }.issubset(intel.keys())
    assert "equity" in intel["macro"] and "crypto" in intel["macro"]
    assert len(intel["symbols"]) >= 1
    assert {"symbol", "htf_trend", "rs_rank", "quote_age_ms", "is_stale"}.issubset(intel["symbols"][0].keys())

    # 2) Seed a shadow trade & verify GET /api/autonomy/shadow
    engine.db.save_shadow_trade(
        {
            "shadow_id": "shd-api-1",
            "strategy_id": "momentum_breakout",
            "symbol": "SPY",
            "asset_class": "equity",
            "side": "long",
            "entry_price": 580.0,
            "exit_price": 592.0,
            "r_multiple": 1.8,
            "mae_r": 0.2,
            "mfe_r": 2.0,
            "net_pnl_est": 18.0,
            "regime": "trending",
            "exit_reason": "take_profit",
            "opened_at": (now - timedelta(hours=2)).isoformat(),
            "closed_at": now.isoformat(),
        }
    )
    sh_res = client.get("/api/autonomy/shadow?strategy_id=momentum_breakout")
    assert sh_res.status_code == 200
    sh_body = sh_res.json()
    assert len(sh_body["trades"]) == 1
    assert sh_body["trades"][0]["shadow_id"] == "shd-api-1"
    assert len(sh_body["summary"]) == 1
    assert sh_body["summary"][0]["strategy_id"] == "momentum_breakout"

    # 3) GET / POST / DELETE /api/autonomy/blackouts + active order blocking
    # Open a SPY position first so we can verify closing works even during blackout
    assert client.post("/api/orders", json={"symbol": "SPY", "side": "buy", "qty": 2.0}).status_code == 200

    bad_scope = client.post(
        "/api/autonomy/blackouts",
        json={
            "title": "Bad Scope",
            "scope": "commodities",
            "start_at": now.isoformat(),
            "end_at": (now + timedelta(hours=1)).isoformat(),
        },
    )
    assert bad_scope.status_code == 400

    create_blk = client.post(
        "/api/autonomy/blackouts",
        json={
            "title": "CPI Release Blackout",
            "scope": "equity",
            "symbol": "NVDA",
            "start_at": (now - timedelta(minutes=15)).isoformat(),
            "end_at": (now + timedelta(minutes=45)).isoformat(),
            "reason": "Macro volatility window",
        },
    )
    assert create_blk.status_code == 200
    blk_row = create_blk.json()
    blk_id = blk_row["blackout_id"]
    assert blk_row["symbol"] == "NVDA"

    list_blk = client.get("/api/autonomy/blackouts?active_only=true")
    assert list_blk.status_code == 200
    assert any(w["blackout_id"] == blk_id for w in list_blk.json()["windows"])

    # Active symbol-specific blackout blocks new NVDA buy order
    nvda_blocked = client.post("/api/orders", json={"symbol": "NVDA", "side": "buy", "qty": 1.0})
    assert nvda_blocked.status_code == 400
    assert "blackout" in nvda_blocked.json()["detail"].lower()

    # Global blackout still permits closing open SPY position
    all_blk = client.post(
        "/api/autonomy/blackouts",
        json={
            "title": "Global Halt",
            "scope": "all",
            "start_at": (now - timedelta(minutes=5)).isoformat(),
            "end_at": (now + timedelta(minutes=15)).isoformat(),
        },
    )
    assert all_blk.status_code == 200
    all_blk_id = all_blk.json()["blackout_id"]
    assert client.post("/api/orders", json={"symbol": "SPY", "side": "sell", "qty": 2.0}).status_code == 200

    # Clean up blackout windows and verify 404 on missing delete
    assert client.delete(f"/api/autonomy/blackouts/{blk_id}").status_code == 200
    assert client.delete(f"/api/autonomy/blackouts/{all_blk_id}").status_code == 200
    assert client.delete(f"/api/autonomy/blackouts/{blk_id}").status_code == 404

    # Now NVDA buy order passes again
    assert client.post("/api/orders", json={"symbol": "NVDA", "side": "buy", "qty": 1.0}).status_code == 200

    # 4) POST /api/news/sync (mocked offline)
    rss_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel>
      <item><title>SPY rallies on cooling inflation</title><description>Broad equity strength</description><pubDate>Fri, 04 Dec 2026 15:00:00 GMT</pubDate></item>
    </channel></rss>"""

    def _api_news_mock(url: str, kwargs: dict[str, Any]):
        if "feeds.finance.yahoo.com" in url:
            return _FakeHttpxResponse(text=rss_xml)
        return _FakeHttpxResponse(status_code=503)

    _patch_sentiment_httpx(monkeypatch, _api_news_mock)
    sync_res = client.post("/api/news/sync")
    assert sync_res.status_code == 200
    sync_body = sync_res.json()
    assert sync_body["ingested"] >= 1
    assert "yahoo_rss" in sync_body["sources"]
    assert sync_body["total_items"] >= 1
