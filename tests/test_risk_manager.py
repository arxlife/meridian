"""Tests for RiskManager ATR/Kelly sizing, monotonic trailing stops, and risk guards."""

from __future__ import annotations

from datetime import datetime, timezone

from meridian.config import Settings
from meridian.models import AccountSnapshot, AssetClass, OrderSide, Position
from meridian.risk.manager import RiskManager


def test_kelly_fraction_edge_cases():
    # Positive edge: 60% win, 1.5 R -> f* = (0.6*1.5 - 0.4)/1.5 = 0.3333; quarter kelly = 0.08333
    f = RiskManager.compute_kelly_fraction(0.60, 1.5, 1.0, fraction=0.25, max_cap=0.10)
    assert 0.08 < f < 0.09

    # Negative edge returns 0.0
    assert RiskManager.compute_kelly_fraction(0.30, 1.0, 1.5, fraction=0.25, max_cap=0.10) == 0.0

    # Capped at max_cap
    assert RiskManager.compute_kelly_fraction(0.85, 3.0, 1.0, fraction=1.0, max_cap=0.10) == 0.10


def test_atr_kelly_sizing_and_sl_tp_geometry():
    rm = RiskManager(Settings())
    long_sz = rm.size_position(
        equity=100_000.0,
        entry_price=200.0,
        atr=4.0,
        side=OrderSide.BUY,
        contract_multiplier=1.0,
        asset_class=AssetClass.EQUITY,
    )
    assert long_sz.final_qty >= 1
    assert long_sz.stop_loss < 200.0
    assert long_sz.take_profit > 200.0
    assert long_sz.final_qty <= long_sz.notional_cap_qty + 1

    short_sz = rm.size_position(
        equity=100_000.0,
        entry_price=200.0,
        atr=4.0,
        side=OrderSide.SELL,
        contract_multiplier=1.0,
        asset_class=AssetClass.EQUITY,
    )
    assert short_sz.stop_loss > 200.0
    assert short_sz.take_profit < 200.0


def test_monotonic_trailing_stop_breakeven_and_triggers():
    rm = RiskManager(Settings(atr_sl_mult=2.0, breakeven_trigger_r=1.0, trailing_atr_mult=1.5))
    now = datetime.now(timezone.utc).isoformat()
    pos = Position(
        symbol="SPY",
        asset_class=AssetClass.EQUITY,
        qty=10,
        side="long",
        avg_entry_price=100.0,
        market_price=100.0,
        stop_loss=96.0,
        take_profit=112.0,
        initial_risk_per_unit=4.0,
        high_water_mark=100.0,
        low_water_mark=100.0,
        opened_at=now,
        updated_at=now,
    )

    # Price moves +5 (>= 1R = 4.0) -> breakeven activates & SL ratchets up
    u1 = rm.update_trailing_levels(pos, current_price=105.0, current_atr=2.0)
    assert u1.trigger is None
    assert u1.breakeven_activated is True
    assert u1.stop_loss is not None and u1.stop_loss >= 100.0

    pos.stop_loss = u1.stop_loss
    pos.high_water_mark = u1.high_water_mark
    pos.breakeven_activated = u1.breakeven_activated

    # Pullback to 103.5 must NEVER widen stop-loss downward
    u2 = rm.update_trailing_levels(pos, current_price=103.5, current_atr=2.0)
    assert u2.stop_loss is not None and u2.stop_loss >= pos.stop_loss

    # Breaching SL triggers stop_loss exit
    u3 = rm.update_trailing_levels(pos, current_price=pos.stop_loss - 0.1, current_atr=2.0)
    assert u3.trigger == "stop_loss"

    # Hitting TP triggers take_profit exit
    pos.stop_loss = 96.0
    u4 = rm.update_trailing_levels(pos, current_price=112.5, current_atr=2.0)
    assert u4.trigger == "take_profit"


def test_pre_trade_risk_kill_switch_drawdown_and_sentiment_veto():
    rm = RiskManager(Settings(max_daily_drawdown_pct=0.05, sentiment_veto_threshold=-0.75))
    acct = AccountSnapshot(
        broker="paper",
        equity=94_000.0,
        cash=94_000.0,
        buying_power=188_000.0,
        realized_pnl=-6000.0,
        unrealized_pnl=0.0,
        day_pnl=-6000.0,
        day_start_equity=100_000.0,
        drawdown_pct=0.06,
        gross_exposure=0.0,
        leverage=0.0,
        updated_at=datetime.now(timezone.utc).isoformat(),
    )
    chk_dd = rm.check_pre_trade_risk(acct, [], 5000.0, OrderSide.BUY, "SPY")
    assert chk_dd.allowed is False
    assert "drawdown" in chk_dd.reason.lower()

    acct.drawdown_pct = 0.01
    chk_ks = rm.check_pre_trade_risk(acct, [], 5000.0, OrderSide.BUY, "SPY", kill_switch_active=True)
    assert chk_ks.allowed is False

    chk_sent = rm.check_pre_trade_risk(acct, [], 5000.0, OrderSide.BUY, "SPY", sentiment_score=-0.85)
    assert chk_sent.allowed is False
    assert "sentiment" in chk_sent.reason.lower()
