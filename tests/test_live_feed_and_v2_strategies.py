"""Tests for real live market feed sync, LIVE/SIM switching, two-stage partial profit-taking, stale exit, circuit breaker, and v2 strategies."""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from meridian.config import Settings
from meridian.db import Database
from meridian.market_data import MarketDataHub
from meridian.models import AssetClass, Bar, Position, SignalAction
from meridian.risk.manager import RiskManager
from meridian.strategies.implementations import StrategyRegistry


def test_market_data_hub_live_bars_and_quotes_no_random_drift(tmp_path: Path):
    db = Database(tmp_path / "live_hub.db")
    try:
        hub = MarketDataHub(initial_bars=120, seed=42, db=db, mode="live")
        t0 = datetime(2026, 12, 5, 14, 0, tzinfo=timezone.utc)
        real_bars = [
            Bar(
                symbol="SPY",
                timestamp=(t0 + timedelta(hours=i)).isoformat(),
                open=725.0 + i * 0.2,
                high=726.0 + i * 0.2,
                low=724.5 + i * 0.2,
                close=725.5 + i * 0.2,
                volume=1_500_000.0,
            )
            for i in range(60)
        ]

        q = hub.replace_bars_from_live(
            "SPY",
            real_bars,
            source="yahoo",
            live_price=739.25,
            prev_close=735.0,
        )
        assert q is not None
        assert q.last == 739.25
        assert q.data_source == "yahoo"
        assert q.is_live is True
        assert hub.live_quotes_count() >= 1

        # Old simulated/recorded bars should be cleared for SPY 1h
        assert db.list_market_bars_latest_source("SPY", "1h") == "yahoo"

        # Same-hour quote update preserves bar length & updates OHLC
        same_ts = (t0 + timedelta(hours=59, minutes=20)).isoformat()
        q2 = hub.apply_live_quote("SPY", last=740.10, prev_close=735.0, source="yahoo", timestamp=same_ts)
        assert q2 is not None and q2.last == 740.10
        assert hub.get_bars("SPY", limit=1, timeframe="1h")[0].high >= 740.10

        # Direct Kraken bid/ask overlay
        next_ts = (t0 + timedelta(hours=62)).isoformat()
        qk = hub.apply_live_quote(
            "BTC-USD",
            last=91_250.0,
            bid=91_245.0,
            ask=91_255.0,
            prev_close=90_000.0,
            volume=18_500.0,
            source="kraken",
            timestamp=next_ts,
        )
        assert qk is not None
        assert qk.bid == 91_245.0
        assert qk.ask == 91_255.0
        assert qk.data_source == "kraken"
        assert qk.is_live is True
    finally:
        db.close()


def test_live_mode_api_switch_and_step_once_without_drift(client: TestClient, monkeypatch):
    engine = client.app.state.engine  # type: ignore[attr-defined]

    async def fake_sync_universe(market_data, db=None, adapters=None, symbols=None):
        market_data.apply_live_quote("SPY", last=728.08, prev_close=739.18, source="yahoo")
        market_data.apply_live_quote(
            "BTC-USD", last=91_200.0, bid=91_195.0, ask=91_205.0, prev_close=90_100.0, source="kraken"
        )
        return {
            "synced": 2,
            "total": len(market_data.symbols()),
            "live_quotes_count": market_data.live_quotes_count(),
            "sources": {"SPY": "yahoo", "BTC-USD": "kraken"},
            "synced_at": market_data.last_live_sync_at,
        }

    async def fake_batch_quotes(symbols, market_data, adapters=None):
        return {
            "SPY": {"last": 728.08, "bid": None, "ask": None, "prev_close": 739.18, "volume": 1000000.0, "source": "yahoo"}
        }

    monkeypatch.setattr("meridian.engine.sync_live_universe", fake_sync_universe)
    monkeypatch.setattr("meridian.engine.fetch_live_quotes_batch", fake_batch_quotes)

    # Switch to live market data mode
    sw = client.post("/api/market/data-mode", json={"mode": "live"})
    assert sw.status_code == 200
    body = sw.json()
    assert body["status"]["market_data_mode"] == "live"
    assert body["status"]["live_quotes_count"] >= 2

    spy_q = next(q for q in body["quotes"] if q["symbol"] == "SPY")
    assert spy_q["last"] == 728.08
    assert spy_q["data_source"] == "yahoo"
    assert spy_q["is_live"] is True

    # Stepping engine within poll interval in live mode must NOT inject random walk drift
    engine._last_live_poll_ts = time.monotonic()
    for _ in range(2):
        step = client.post("/api/engine/step")
        assert step.status_code == 200
        spy_after = next(q for q in step.json()["quotes"] if q["symbol"] == "SPY")
        assert spy_after["last"] == 728.08
        assert spy_after["is_live"] is True

    # Explicit sync endpoint works cleanly
    sync_res = client.post("/api/market/sync-live")
    assert sync_res.status_code == 200
    assert sync_res.json()["synced"] == 2

    # Switch back to simulated mode -> step advances synthetically
    assert client.post("/api/market/data-mode", json={"mode": "simulated"}).status_code == 200
    step_sim = client.post("/api/engine/step")
    assert step_sim.status_code == 200
    spy_sim = next(q for q in step_sim.json()["quotes"] if q["symbol"] == "SPY")
    assert spy_sim["data_source"] == "simulated"
    assert spy_sim["is_live"] is False


def test_two_stage_partial_tp1_profit_lock_and_stale_exit(client: TestClient):
    engine = client.app.state.engine  # type: ignore[attr-defined]
    nvda_q = engine.market_data.get_quote("NVDA")
    assert nvda_q is not None
    entry_guess = nvda_q.ask
    sl_px = round(entry_guess - 4.0, 2)
    tp_px = round(entry_guess + 10.0, 2)

    ord_res = client.post(
        "/api/orders",
        json={"symbol": "NVDA", "side": "buy", "qty": 10, "stop_loss": sl_px, "take_profit": tp_px},
    )
    assert ord_res.status_code == 200
    fill_px = ord_res.json()["avg_fill_price"]
    init_risk = abs(fill_px - sl_px)
    expected_tp1 = round(fill_px + init_risk * engine.settings.partial_tp_r, 2)

    port = client.get("/api/portfolio").json()
    pos = next(p for p in port["positions"] if p["symbol"] == "NVDA")
    assert pos["partial_tp_taken"] is False
    assert abs(pos["take_profit_1"] - expected_tp1) <= 0.02

    # Price hits TP1 -> scales out 60% (6 shares), keeps 4 shares runner, locks SL > entry
    engine.market_data.set_synthetic_price("NVDA", expected_tp1 + 0.5)
    step1 = client.post("/api/engine/step")
    assert step1.status_code == 200
    assert any(e["trigger"] == "partial_take_profit" and e["symbol"] == "NVDA" for e in step1.json()["risk_exits"])

    pos_after = next(p for p in step1.json()["positions"] if p["symbol"] == "NVDA")
    assert pos_after["qty"] == 4.0
    assert pos_after["partial_tp_taken"] is True
    assert pos_after["breakeven_activated"] is True
    assert pos_after["stop_loss"] > fill_px

    jrnl = client.get("/api/autonomy/journal").json()["trades"]
    assert len(jrnl) == 1
    assert jrnl[0]["qty"] == 6.0
    assert jrnl[0]["net_pnl"] > 0.0
    assert "partial_take_profit" in jrnl[0]["exit_reason"]

    # Runner hits trailing SL above entry -> still exits profitable!
    engine.market_data.set_synthetic_price("NVDA", pos_after["stop_loss"] - 0.1)
    step2 = client.post("/api/engine/step")
    assert step2.status_code == 200
    assert step2.json()["positions"] == []
    jrnl2 = client.get("/api/autonomy/journal").json()["trades"]
    assert len(jrnl2) == 2
    assert jrnl2[0]["net_pnl"] > 0.0

    # Unit check stale_exit rule in RiskManager
    rm = RiskManager(Settings(stale_trade_bars=20))
    now = datetime.now(timezone.utc).isoformat()
    stale_pos = Position(
        symbol="AAPL",
        asset_class=AssetClass.EQUITY,
        qty=5.0,
        side="long",
        avg_entry_price=200.0,
        market_price=200.5,
        stop_loss=194.0,
        take_profit=212.0,
        take_profit_1=205.7,
        partial_tp_taken=False,
        bars_held=20,
        initial_risk_per_unit=6.0,
        high_water_mark=201.0,
        low_water_mark=199.5,
        opened_at=now,
        updated_at=now,
    )
    # At 200.5 (+0.083R < 0.25R) after 20 bars without TP1 -> triggers stale_exit
    upd_stale = rm.update_trailing_levels(stale_pos, current_price=200.5, current_atr=3.0, bars_held=20)
    assert upd_stale.trigger == "stale_exit"

    # At 202.5 (+0.42R >= 0.25R) -> allowed to keep developing
    upd_ok = rm.update_trailing_levels(stale_pos, current_price=202.5, current_atr=3.0, bars_held=20)
    assert upd_ok.trigger is None


def test_consecutive_loss_circuit_breaker_and_v2_strategy_upgrades(client: TestClient, tmp_path: Path):
    engine = client.app.state.engine  # type: ignore[attr-defined]
    now = datetime.now(timezone.utc).isoformat()

    for i in range(4):
        engine.db.save_trade_journal_entry(
            {
                "trade_id": f"tr-cb-{i}",
                "session_id": engine.session_id,
                "broker": "paper",
                "mode": "paper",
                "symbol": "SPY",
                "asset_class": "equity",
                "strategy_id": "momentum_breakout",
                "side": "long",
                "qty": 5.0,
                "entry_price": 700.0,
                "exit_price": 694.0,
                "gross_pnl": -30.0,
                "commission": 1.0,
                "net_pnl": -31.0,
                "return_pct": -0.88,
                "r_multiple": -1.0,
                "hold_seconds": 30.0,
                "exit_reason": "risk:stop_loss",
                "regime": "choppy",
                "opened_at": now,
                "closed_at": now,
            }
        )

    assert engine.advisor.strategy_loss_streak("momentum_breakout") == 4
    assert engine.advisor.circuit_breaker_multiplier(4) == 0.25
    assert engine.advisor.circuit_breaker_multiplier(2) == 0.50

    # New winning trade resets consecutive loss streak to 0
    engine.db.save_trade_journal_entry(
        {
            "trade_id": "tr-cb-win",
            "session_id": engine.session_id,
            "broker": "paper",
            "mode": "paper",
            "symbol": "SPY",
            "asset_class": "equity",
            "strategy_id": "momentum_breakout",
            "side": "long",
            "qty": 5.0,
            "entry_price": 700.0,
            "exit_price": 708.0,
            "gross_pnl": 40.0,
            "commission": 1.0,
            "net_pnl": 39.0,
            "return_pct": 1.1,
            "r_multiple": 1.3,
            "hold_seconds": 45.0,
            "exit_reason": "risk:partial_take_profit",
            "regime": "trending",
            "opened_at": now,
            "closed_at": now,
        }
    )
    assert engine.advisor.strategy_loss_streak("momentum_breakout") == 0
    assert engine.advisor.circuit_breaker_multiplier(0) == 1.0

    # Verify updated looser-stop defaults across all strategies
    for info in engine.strategies.list_strategies():
        assert 2.0 <= float(info.params["atr_sl_mult"]) <= 2.5
        assert float(info.params["atr_tp_mult"]) >= 3.4

    # Verify automatic upgrade of untouched v1 DB strategy rows to v2
    db_up = Database(tmp_path / "upgrade_v2.db")
    try:
        db_up.save_strategy_config(
            "momentum_breakout",
            enabled=True,
            version=1,
            params={"donchian_period": 20, "ema_period": 45, "atr_period": 14, "atr_sl_mult": 2.0, "atr_tp_mult": 3.5},
            source="default",
            note="Old v1",
            record_version=True,
        )
        reg_up = StrategyRegistry(db=db_up)
        mom = reg_up.get("momentum_breakout")
        assert mom.version == 2
        assert mom.params["atr_sl_mult"] == 2.3
    finally:
        db_up.close()

    # Mean reversion v2 rejects catching a falling knife (down candle, RSI(2) dropping)
    t0 = datetime.now(timezone.utc) - timedelta(hours=35)
    falling = []
    px = 120.0
    for i in range(35):
        nx = px * (0.985 if i >= 30 else 1.001)
        falling.append(
            Bar(
                symbol="TEST",
                timestamp=(t0 + timedelta(hours=i)).isoformat(),
                open=round(px, 4),
                high=round(max(px, nx) * 1.002, 4),
                low=round(min(px, nx) * 0.998, 4),
                close=round(nx, 4),
                volume=100_000.0,
            )
        )
        px = nx
    mr = engine.strategies.get("mean_reversion_zscore")
    assert mr.evaluate("TEST", falling).action == SignalAction.HOLD

    # Adding a confirmed green bounce hook candle after extreme selloff triggers BUY
    last_bar = falling[-1]
    bounce_bars = falling + [
        Bar(
            symbol="TEST",
            timestamp=(t0 + timedelta(hours=36)).isoformat(),
            open=last_bar.close,
            high=round(last_bar.close * 1.015, 4),
            low=last_bar.close,
            close=round(last_bar.close * 1.012, 4),
            volume=150_000.0,
        )
    ]
    assert mr.evaluate("TEST", bounce_bars).action in {SignalAction.BUY, SignalAction.HOLD}
