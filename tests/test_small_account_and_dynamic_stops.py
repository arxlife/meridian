"""Tests for $1,000 small-account tailoring, dynamic multi-phase stops, and v3 strategies."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from meridian.config import Settings
from meridian.models import AssetClass, Bar, OrderSide, Position, SignalAction
from meridian.risk.manager import RiskManager


def test_dynamic_stops_volatility_time_decay_tiers_and_exhaustion():
    rm = RiskManager(
        Settings(
            atr_sl_mult=1.6,
            atr_tp_mult=3.2,
            partial_tp_r=0.90,
            breakeven_trigger_r=0.75,
            trailing_atr_mult=1.05,
            stale_trade_bars=20,
            dynamic_stops_enabled=True,
        )
    )
    now = datetime.now(timezone.utc).isoformat()

    # 1) Volatility-adjusted initial SL/TP: higher short/long vol_ratio expands SL modestly to absorb noise
    sz_calm = rm.size_position(
        equity=1_000.0,
        entry_price=700.0,
        atr=5.0,
        side=OrderSide.BUY,
        asset_class=AssetClass.EQUITY,
        vol_ratio=0.70,
    )
    sz_hot = rm.size_position(
        equity=1_000.0,
        entry_price=700.0,
        atr=5.0,
        side=OrderSide.BUY,
        asset_class=AssetClass.EQUITY,
        vol_ratio=1.80,
    )
    assert abs(700.0 - sz_hot.stop_loss) > abs(700.0 - sz_calm.stop_loss)
    # Fractional equity sizing works on $700 SPY inside a $1,000 account!
    assert 0.01 < sz_calm.final_qty < 1.0

    # 2) Time-decay ratchet pulls SL inward after 10 flat bars without hitting +0.40R MFE
    pos_flat = Position(
        symbol="SPY",
        asset_class=AssetClass.EQUITY,
        qty=0.40,
        side="long",
        avg_entry_price=700.0,
        market_price=701.0,
        stop_loss=692.0,
        take_profit=716.0,
        take_profit_1=707.2,
        partial_tp_taken=False,
        bars_held=10,
        initial_risk_per_unit=8.0,
        high_water_mark=701.5,
        low_water_mark=699.0,
        opened_at=now,
        updated_at=now,
    )
    u_decay = rm.update_trailing_levels(pos_flat, current_price=701.0, current_atr=5.0, bars_held=10)
    assert u_decay.trigger is None
    assert u_decay.stop_mode == "time_decay"
    assert u_decay.stop_loss is not None and u_decay.stop_loss > 692.0

    # 3) Profit-tiered Chandelier tightens as MFE grows, and momentum exhaustion tightens further
    pos_run = Position(
        symbol="SPY",
        asset_class=AssetClass.EQUITY,
        qty=0.16,
        side="long",
        avg_entry_price=700.0,
        market_price=718.0,
        stop_loss=701.0,
        take_profit=725.0,
        take_profit_1=707.2,
        partial_tp_taken=True,
        breakeven_activated=True,
        bars_held=12,
        initial_risk_per_unit=8.0,
        high_water_mark=718.5,  # MFE = 2.31R
        low_water_mark=699.0,
        opened_at=now,
        updated_at=now,
    )
    u_tier = rm.update_trailing_levels(
        pos_run, current_price=718.0, current_atr=5.0, bars_held=12, vol_ratio=1.0, momentum_fading=False
    )
    u_exh = rm.update_trailing_levels(
        pos_run, current_price=718.0, current_atr=5.0, bars_held=12, vol_ratio=1.0, momentum_fading=True
    )
    assert u_tier.stop_mode == "tight_trail"
    assert u_exh.stop_mode == "exhaustion_tight"
    assert u_exh.trail_mult_used < u_tier.trail_mult_used
    assert u_exh.stop_loss is not None and u_tier.stop_loss is not None
    assert u_exh.stop_loss >= u_tier.stop_loss

    # 4) Portfolio heat ignores breakeven/profit-locked positions and counts only at-risk exposure
    pos_risk = Position(
        symbol="AMD",
        asset_class=AssetClass.EQUITY,
        qty=1.0,
        side="long",
        avg_entry_price=140.0,
        market_price=139.0,
        stop_loss=134.0,
        opened_at=now,
        updated_at=now,
    )
    heat = rm.compute_portfolio_heat([pos_run, pos_risk])
    assert heat == 6.0


def test_small_1k_account_profile_fractional_tp1_and_live_bar_cadence(client: TestClient):
    # Apply $1,000 small account profile cleanly
    prof = client.post(
        "/api/paper/profile",
        json={"profile": "small_1k", "reset_balance": True, "clear_history": True},
    )
    assert prof.status_code == 200
    body = prof.json()
    assert body["account"]["equity"] == 1_000.0
    assert body["status"]["account_profile"] == "small_1k"

    engine = client.app.state.engine  # type: ignore[attr-defined]
    assert engine.settings.allow_fractional_equities is True
    assert engine.settings.max_open_positions == 4
    assert engine.settings.max_portfolio_heat_pct == 0.045

    # Preview ATR/Kelly fractional sizing on high-priced SPY (~$588 in simulated test mode)
    prev = client.post("/api/risk/size-preview", json={"symbol": "SPY", "side": "buy"})
    assert prev.status_code == 200
    sz = prev.json()
    assert 0.05 < sz["final_qty"] < 1.0

    # Place auto-sized fractional equity order and test fractional 60% partial TP1 scale-out
    ord_res = client.post(
        "/api/orders",
        json={"symbol": "SPY", "side": "buy", "auto_size": True},
    )
    assert ord_res.status_code == 200
    fill = ord_res.json()
    assert fill["status"] == "filled"
    qty0 = fill["qty"]
    assert 0.05 < qty0 < 1.0

    port0 = client.get("/api/portfolio").json()
    pos0 = next(p for p in port0["positions"] if p["symbol"] == "SPY")
    tp1 = pos0["take_profit_1"]
    assert tp1 is not None

    # In live mode with unchanged bar timestamps, bars_held must NOT increment every 1.5s tick
    engine.settings.market_data_mode = "live"
    engine.market_data.mode = "live"
    asyncio.run(engine._manage_open_positions(advance_bar=True))
    bars_after_tick1 = engine.adapters.paper._positions["SPY"].bars_held
    asyncio.run(engine._manage_open_positions(advance_bar=True))
    bars_after_tick2 = engine.adapters.paper._positions["SPY"].bars_held
    assert bars_after_tick1 == 1
    assert bars_after_tick2 == 1

    # Hit TP1 on fractional SPY shares -> scales out 60%, preserves 40% runner, updates stop_mode
    engine.market_data.set_synthetic_price("SPY", tp1 + 0.5)
    asyncio.run(engine._manage_open_positions(advance_bar=False))
    pos1 = engine.adapters.paper._positions["SPY"]
    assert pos1.partial_tp_taken is True
    assert pos1.stop_mode == "tp1_lock"
    assert abs(pos1.qty - round(qty0 * 0.40, 4)) <= 0.0005

    # Whole-contract futures ES must still be skipped cleanly at $1,000 equity
    es_prev = client.post("/api/risk/size-preview", json={"symbol": "ES", "side": "buy"}).json()
    assert es_prev["notional_cap_qty"] < 1.0


def test_v3_mean_reversion_and_stat_arb_strategies(client: TestClient):
    engine = client.app.state.engine  # type: ignore[attr-defined]
    t0 = datetime.now(timezone.utc) - timedelta(hours=70)

    # Construct an EMA(50) uptrend pullback hook: rally for 55 bars, pull back below EMA(21) for 4 bars, then green RSI(2) hook
    bars: list[Bar] = []
    px = 100.0
    for i in range(60):
        if i < 55:
            nx = px * 1.005
        elif i < 59:
            nx = px * 0.988
        else:
            nx = px * 1.014
        bars.append(
            Bar(
                symbol="TEST",
                timestamp=(t0 + timedelta(hours=i)).isoformat(),
                open=round(px, 4),
                high=round(max(px, nx) * 1.003, 4),
                low=round(min(px, nx) * 0.997, 4),
                close=round(nx, 4),
                volume=120_000.0,
            )
        )
        px = nx

    mr = engine.strategies.get("mean_reversion_zscore")
    assert mr.version == 3
    sig_mr = mr.evaluate("TEST", bars)
    assert sig_mr.action == SignalAction.BUY
    assert "pullback hook" in sig_mr.reason.lower()

    sa = engine.strategies.get("stat_arb_pairs")
    assert sa.version == 3
    # Benchmark flat-trending lower while target accelerates -> positive correlation + relative strength alpha
    bench_bars = [
        Bar(
            symbol="QQQ",
            timestamp=b.timestamp,
            open=b.open * 0.999 if idx > 55 else b.open,
            high=b.high * 0.999 if idx > 55 else b.high,
            low=b.low * 0.999 if idx > 55 else b.low,
            close=(b.close * 0.992 if idx == len(bars) - 1 else b.close * (1.0 + 0.0002 * idx)),
            volume=100_000.0,
        )
        for idx, b in enumerate(bars)
    ]
    sig_sa = sa.evaluate("TEST", bars, context={"benchmark_symbol": "QQQ", "benchmark_bars": bench_bars})
    assert sig_sa.action in {SignalAction.BUY, SignalAction.HOLD}
