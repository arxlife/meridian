"""Tests for all 6 industry quantitative strategies and StrategyRegistry."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from meridian.market_data import MarketDataHub
from meridian.models import Bar, SignalAction
from meridian.strategies.implementations import StrategyRegistry


def _make_trending_bars(symbol: str = "SPY", count: int = 80, drift: float = 0.008) -> list[Bar]:
    bars: list[Bar] = []
    px = 100.0
    t0 = datetime.now(timezone.utc) - timedelta(hours=count)
    for i in range(count):
        open_p = px
        close_p = open_p * (1.0 + drift)
        bars.append(
            Bar(
                symbol=symbol,
                timestamp=(t0 + timedelta(hours=i)).isoformat(),
                open=round(open_p, 4),
                high=round(max(open_p, close_p) * 1.004, 4),
                low=round(min(open_p, close_p) * 0.996, 4),
                close=round(close_p, 4),
                volume=100_000.0 * (1.5 if i == count - 1 else 1.0),
            )
        )
        px = close_p
    return bars


def test_all_six_strategies_registered_and_evaluate():
    reg = StrategyRegistry(db=None)
    infos = reg.list_strategies()
    assert len(infos) == 10
    ids = {s.strategy_id for s in infos}
    assert ids == {
        "momentum_breakout",
        "mean_reversion_zscore",
        "vwap_microstructure",
        "dual_ema_macd_trend",
        "stat_arb_pairs",
        "options_vol_surface",
        "supertrend_atr_trend",
        "keltner_squeeze_breakout",
        "rsi2_trend_pullback",
        "ema_ribbon_pullback",
    }

    hub = MarketDataHub()
    spy_bars = hub.get_bars("SPY", 150)
    qqq_bars = hub.get_bars("QQQ", 150)
    ctx = {"benchmark_symbol": "QQQ", "benchmark_bars": qqq_bars}

    for info in infos:
        strat = reg.get(info.strategy_id)
        sig = strat.evaluate("SPY", spy_bars, context=ctx)
        assert sig.strategy_id == info.strategy_id
        assert sig.symbol == "SPY"
        assert 0.0 <= sig.confidence <= 1.0
        assert sig.action in {SignalAction.BUY, SignalAction.SELL, SignalAction.HOLD}


def test_trend_strategies_emit_buy_on_strong_uptrend():
    reg = StrategyRegistry(db=None)
    up_bars = _make_trending_bars("NVDA", count=70, drift=0.01)

    mom_sig = reg.get("momentum_breakout").evaluate("NVDA", up_bars)
    assert mom_sig.action == SignalAction.BUY
    assert mom_sig.stop_loss is not None and mom_sig.stop_loss < mom_sig.price
    assert mom_sig.take_profit is not None and mom_sig.take_profit > mom_sig.price

    ema_sig = reg.get("dual_ema_macd_trend").evaluate("NVDA", up_bars)
    assert ema_sig.action == SignalAction.BUY

    vwap_sig = reg.get("vwap_microstructure").evaluate("NVDA", up_bars)
    assert vwap_sig.action == SignalAction.BUY
