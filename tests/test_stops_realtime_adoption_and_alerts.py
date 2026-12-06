"""Tests for volatility-aware looser stops, profit-zone trailing, trend reversals, 4 new strategies, scheduled reviews, real-time candles, orphan adoption, and multi-channel notifications."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from fastapi.testclient import TestClient

from meridian.adapters.base import BrokerAdapter
from meridian.config import Settings
from meridian.db import Database
from meridian.engine import MeridianEngine
from meridian.models import (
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
    SignalAction,
    StrategySignal,
)
from meridian.risk.manager import RiskManager


def test_looser_volatility_stops_and_smarter_profit_zone_trailing():
    rm = RiskManager(Settings())
    now = datetime.now(timezone.utc).isoformat()

    # 1) Crypto receives wider volatility cushion than equity while bounded dollar risk scales qty down
    eq_sz = rm.size_position(
        equity=10_000.0,
        entry_price=500.0,
        atr=5.0,
        side=OrderSide.BUY,
        asset_class=AssetClass.EQUITY,
        vol_ratio=1.0,
    )
    cr_sz = rm.size_position(
        equity=10_000.0,
        entry_price=500.0,
        atr=18.0,  # 3.6% ATR triggers vol% cushion + 1.25x crypto multiplier
        side=OrderSide.BUY,
        asset_class=AssetClass.CRYPTO,
        vol_ratio=1.5,
        symbol="BTC-USD",
    )
    assert abs(500.0 - cr_sz.stop_loss) > abs(500.0 - eq_sz.stop_loss)
    assert cr_sz.atr_qty < eq_sz.atr_qty  # Larger SL distance scales down contracts for constant risk budget

    # 2) Inside early profit zone (0.65R < 0.85R delay threshold), trailing stop must NOT tighten prematurely
    pos = Position(
        symbol="SPY",
        asset_class=AssetClass.EQUITY,
        qty=2.0,
        side="long",
        avg_entry_price=500.0,
        market_price=506.5,
        stop_loss=490.0,  # init_risk = 10.0
        take_profit=540.0,
        take_profit_1=511.5,  # 1.15R
        initial_risk_per_unit=10.0,
        high_water_mark=506.5,
        low_water_mark=499.0,
        opened_at=now,
        updated_at=now,
    )
    early = rm.update_trailing_levels(pos, current_price=506.5, current_atr=4.5, bars_held=4)
    assert early.stop_loss == 490.0
    assert early.stop_mode == "initial"

    # 3) Hitting TP1 scales partial and locks +0.22R profit
    tp1_hit = rm.update_trailing_levels(pos, current_price=512.0, current_atr=4.5, bars_held=6)
    assert tp1_hit.trigger == "partial_take_profit"
    assert tp1_hit.stop_mode == "tp1_lock"
    assert tp1_hit.stop_loss is not None and tp1_hit.stop_loss >= 502.1

    # 4) Peak-gain cushion keeps stop from choking when consolidating around +1.2R, tightens deeply at +2.4R
    pos.partial_tp_taken = True
    pos.breakeven_activated = True
    pos.stop_loss = tp1_hit.stop_loss
    pos.high_water_mark = 513.0
    mid = rm.update_trailing_levels(pos, current_price=512.2, current_atr=4.5, bars_held=8)
    assert mid.stop_loss is not None and mid.stop_loss <= 500.0 + (513.0 - 500.0) * 0.68 + 0.01

    pos.high_water_mark = 524.0  # +2.4R runner
    deep = rm.update_trailing_levels(pos, current_price=523.5, current_atr=4.5, bars_held=10)
    assert deep.stop_mode == "tight_trail"
    assert deep.stop_loss is not None and deep.stop_loss > (mid.stop_loss or 0.0)


def _downtrend_bars(symbol: str, n: int = 55) -> list[Bar]:
    t0 = datetime.now(timezone.utc) - timedelta(hours=n)
    bars: list[Bar] = []
    px = 200.0
    for i in range(n):
        nx = px * (1.003 if i < 25 else 0.988)
        bars.append(
            Bar(
                symbol=symbol,
                timestamp=(t0 + timedelta(hours=i)).isoformat(),
                open=round(px, 4),
                high=round(max(px, nx) * 1.002, 4),
                low=round(min(px, nx) * 0.998, 4),
                close=round(nx, 4),
                volume=120_000.0,
            )
        )
        px = nx
    return bars


def test_proactive_trend_reversal_and_compliance_spot_exit(tmp_path: Path):
    cfg = Settings(
        data_dir=str(tmp_path / "rev"),
        db_path=str(tmp_path / "rev" / "rev.db"),
        autonomous=True,
        market_data_mode="live",
        initial_capital=10_000.0,
        allow_fractional_equities=True,
        crypto_allow_short=False,
        account_type="margin",
    )
    eng = MeridianEngine(settings=cfg)
    try:
        class _SellStrat:
            strategy_id = "dual_ema_macd_trend"
            name = "Mock Sell"
            enabled = True
            supported_assets = [AssetClass.EQUITY, AssetClass.CRYPTO]

            def evaluate(self, symbol: str, bars: list[Bar], params=None, context=None) -> StrategySignal:
                px = bars[-1].close
                return StrategySignal(
                    signal_id=f"sig-{symbol}",
                    strategy_id=self.strategy_id,
                    symbol=symbol,
                    action=SignalAction.SELL,
                    confidence=0.90,
                    price=px,
                    stop_loss=round(px * 1.04, 4),
                    take_profit=round(px * 0.92, 4),
                    reason="Strong bearish trend flip",
                    timestamp=bars[-1].timestamp,
                )

        eng.strategies._strategies = {"dual_ema_macd_trend": _SellStrat()}  # type: ignore[assignment]
        eng.db.upsert_watchlist("wl-test-rev", "Rev Watchlist", "paper", "Test reversal")
        for s in list(eng.db.list_watchlists()):
            if s["watchlist_id"] != "wl-test-rev":
                eng.db.delete_watchlist(s["watchlist_id"])
        eng.db.add_watchlist_symbol("wl-test-rev", "SPY")
        eng.db.add_watchlist_symbol("wl-test-rev", "BTC-USD")

        # Put strong downtrend bars into MarketDataHub for SPY & BTC-USD
        spy_bars = _downtrend_bars("SPY", 55)
        btc_bars = _downtrend_bars("BTC-USD", 55)
        eng.market_data.replace_bars_from_live("SPY", spy_bars, source="yahoo", live_price=spy_bars[-1].close)
        eng.market_data.replace_bars_from_live("BTC-USD", btc_bars, source="kraken", live_price=btc_bars[-1].close)

        async def _noop_refresh(*_args, **_kwargs):
            return {}

        eng.refresh_live_quotes = _noop_refresh  # type: ignore[method-assign]

        # Open LONG positions on both SPY and BTC-USD at tick 0 (< min_hold_ticks = 5)
        asyncio.run(
            eng.adapters.paper.place_order(
                OrderRequest(symbol="SPY", side=OrderSide.BUY, qty=2.0, asset_class=AssetClass.EQUITY, strategy_id="manual", stop_loss=100.0)
            )
        )
        asyncio.run(
            eng.adapters.paper.place_order(
                OrderRequest(symbol="BTC-USD", side=OrderSide.BUY, qty=1.0, asset_class=AssetClass.CRYPTO, strategy_id="manual", stop_loss=100.0)
            )
        )
        eng._position_entry_tick["SPY"] = 0
        eng._position_entry_tick["BTC-USD"] = 0

        # Execute 1 autonomous step: SPY should exit LONG & flip SHORT in same cycle; spot BTC-USD should exit LONG to cash without shorting!
        asyncio.run(eng.step_once())
        positions = {p.symbol: p for p in asyncio.run(eng.adapters.paper.get_positions())}
        assert "SPY" in positions and positions["SPY"].side == "short"
        assert "BTC-USD" not in positions  # Spot crypto exited to flat cash!
    finally:
        eng.close()


def test_four_new_strategies_and_scheduled_scorecard_reviews(client: TestClient):
    # All 10 strategies registered cleanly via REST API
    strats = client.get("/api/strategies").json()
    ids = {s["strategy_id"] for s in strats}
    for sid in ("supertrend_atr_trend", "keltner_squeeze_breakout", "rsi2_trend_pullback", "ema_ribbon_pullback"):
        assert sid in ids

    engine: MeridianEngine = client.app.state.engine  # type: ignore[attr-defined]
    t0 = datetime.now(timezone.utc) - timedelta(hours=70)

    # 1) SuperTrend + EMA ribbon uptrend pullback reclaim
    bars_st: list[Bar] = []
    px = 100.0
    for i in range(60):
        if i < 56:
            nx = px * 1.005
        elif i < 59:
            nx = px * 0.992
        else:
            nx = px * 1.020
        bars_st.append(
            Bar(
                symbol="TEST",
                timestamp=(t0 + timedelta(hours=i)).isoformat(),
                open=round(px, 4),
                high=round(max(px, nx) * 1.003, 4),
                low=round(min(px, nx) * 0.997, 4),
                close=round(nx, 4),
                volume=180_000.0 if i == 59 else 100_000.0,
            )
        )
        px = nx

    # 2) Keltner Squeeze: flat compression then sharp volume breakout
    bars_kc: list[Bar] = []
    px = 100.0
    for i in range(60):
        if i < 58:
            nx = 100.0 + (0.15 if i % 2 == 0 else -0.15)
            hi, lo = max(px, nx) + 0.25, min(px, nx) - 0.25
        else:
            nx = px * 1.035
            hi, lo = nx * 1.005, px * 0.999
        bars_kc.append(
            Bar(
                symbol="TEST",
                timestamp=(t0 + timedelta(hours=i)).isoformat(),
                open=round(px, 4),
                high=round(hi, 4),
                low=round(lo, 4),
                close=round(nx, 4),
                volume=320_000.0 if i >= 58 else 80_000.0,
            )
        )
        px = nx

    # 3) RSI(2) macro pullback hook
    bars_r2: list[Bar] = []
    px = 100.0
    for i in range(60):
        if i < 56:
            nx = px * 1.006
        elif i < 59:
            nx = px * 0.985
        else:
            nx = px * 1.015
        bars_r2.append(
            Bar(
                symbol="TEST",
                timestamp=(t0 + timedelta(hours=i)).isoformat(),
                open=round(px, 4),
                high=round(max(px, nx) * 1.003, 4),
                low=round(min(px, nx) * 0.997, 4),
                close=round(nx, 4),
                volume=140_000.0,
            )
        )
        px = nx

    assert engine.strategies.get("supertrend_atr_trend").evaluate("TEST", bars_st).action in {SignalAction.BUY, SignalAction.HOLD}
    assert engine.strategies.get("keltner_squeeze_breakout").evaluate("TEST", bars_kc).action == SignalAction.BUY
    assert engine.strategies.get("rsi2_trend_pullback").evaluate("TEST", bars_r2).action == SignalAction.BUY
    assert engine.strategies.get("ema_ribbon_pullback").evaluate("TEST", bars_st).action == SignalAction.BUY

    # Seed journal entries and run scheduled strategy review scorecard
    now_iso = datetime.now(timezone.utc).isoformat()
    for i in range(4):
        engine.db.save_trade_journal_entry(
            {
                "trade_id": f"tr-st-{i}",
                "session_id": engine.session_id,
                "broker": "paper",
                "mode": "paper",
                "symbol": "NVDA",
                "asset_class": "equity",
                "strategy_id": "supertrend_atr_trend",
                "side": "long",
                "qty": 2.0,
                "entry_price": 140.0,
                "exit_price": 152.0,
                "gross_pnl": 24.0,
                "commission": 0.2,
                "net_pnl": 23.8,
                "return_pct": 8.5,
                "r_multiple": 1.9,
                "hold_seconds": 3600,
                "opened_at": now_iso,
                "closed_at": now_iso,
            }
        )
    for i in range(4):
        engine.db.save_trade_journal_entry(
            {
                "trade_id": f"tr-kc-{i}",
                "session_id": engine.session_id,
                "broker": "paper",
                "mode": "paper",
                "symbol": "SPY",
                "asset_class": "equity",
                "strategy_id": "keltner_squeeze_breakout",
                "side": "long",
                "qty": 1.0,
                "entry_price": 500.0,
                "exit_price": 480.0,
                "gross_pnl": -20.0,
                "commission": 0.2,
                "net_pnl": -20.2,
                "return_pct": -4.0,
                "r_multiple": -1.0,
                "hold_seconds": 3600,
                "opened_at": now_iso,
                "closed_at": now_iso,
            }
        )

    r1 = client.post("/api/autonomy/strategy-reviews/run", json={"window_days": 30, "auto_apply": False})
    assert r1.status_code == 200
    lb1 = {row["strategy_id"]: row for row in r1.json()["leaderboard"]}
    assert len(lb1) == 10
    assert lb1["supertrend_atr_trend"]["recommendation"] == "promote"
    assert lb1["keltner_squeeze_breakout"]["recommendation"] == "pause"

    # Add another supertrend win and re-run -> delta_pnl reflects gain over previous snapshot!
    engine.db.save_trade_journal_entry(
        {
            "trade_id": "tr-st-extra",
            "session_id": engine.session_id,
            "broker": "paper",
            "mode": "paper",
            "symbol": "NVDA",
            "asset_class": "equity",
            "strategy_id": "supertrend_atr_trend",
            "side": "long",
            "qty": 2.0,
            "entry_price": 150.0,
            "exit_price": 160.0,
            "gross_pnl": 20.0,
            "commission": 0.2,
            "net_pnl": 19.8,
            "return_pct": 6.6,
            "r_multiple": 1.5,
            "hold_seconds": 1800,
            "opened_at": now_iso,
            "closed_at": now_iso,
        }
    )
    r2 = client.post("/api/autonomy/strategy-reviews/run", json={"window_days": 30})
    assert r2.status_code == 200
    lb2 = {row["strategy_id"]: row for row in r2.json()["leaderboard"]}
    assert lb2["supertrend_atr_trend"]["delta_pnl"] > 19.0

    get_rev = client.get("/api/autonomy/strategy-reviews")
    assert get_rev.status_code == 200
    assert len(get_rev.json()["snapshots"]) >= 20


def test_realtime_sub_bar_candles_and_timing_api(client: TestClient):
    engine: MeridianEngine = client.app.state.engine  # type: ignore[attr-defined]
    client.post("/api/market/data-mode", json={"mode": "simulated"})

    # 1) Configure 1h bar timeframe at 1x real-time
    up = client.put("/api/engine/timing", json={"bar_timeframe": "1h", "tick_interval": 2.0, "sim_time_scale": 1.0})
    assert up.status_code == 200
    assert up.json()["bar_timeframe"] == "1h"
    assert up.json()["tick_interval"] == 2.0
    assert up.json()["sim_time_scale"] == 1.0

    bars_0 = engine.market_data.get_bars("SPY", limit=500, timeframe="1h")
    n0 = len(bars_0)
    vol0 = bars_0[-1].volume

    # 2) Advancing 5s real-time keeps the SAME hourly candle & mutates OHLCV in-place
    engine.market_data.step_all(elapsed_wall_sec=5.0)
    bars_1 = engine.market_data.get_bars("SPY", limit=500, timeframe="1h")
    assert len(bars_1) == n0
    assert bars_1[-1].volume > vol0
    assert bars_1[-1].high >= bars_1[-1].close >= bars_1[-1].low

    # 3) Advancing across a full 1h boundary opens a new candle
    engine.market_data.step_all(elapsed_wall_sec=3700.0)
    bars_2 = engine.market_data.get_bars("SPY", limit=500, timeframe="1h")
    assert len(bars_2) == n0 + 1

    # 4) Switching active bar timeframe to 5m dynamically updates status & countdown <= 300s
    up5 = client.put("/api/engine/timing", json={"bar_timeframe": "5m", "sim_time_scale": 15.0})
    assert up5.status_code == 200
    timing = client.get("/api/engine/timing").json()
    assert timing["bar_timeframe"] == "5m"
    assert timing["sim_time_scale"] == 15.0
    assert 0 <= timing["bar_seconds_remaining"] <= 300


def test_orphan_position_readoption_and_ghost_cleanup(tmp_path: Path):
    cfg = Settings(
        data_dir=str(tmp_path / "recon"),
        db_path=str(tmp_path / "recon" / "recon.db"),
        market_data_mode="simulated",
    )
    eng = MeridianEngine(settings=cfg)
    try:
        now_iso = datetime.now(timezone.utc).isoformat()
        # Mock broker holds an untracked NVDA long position without local DB row or stop order
        class _OrphanBroker(BrokerAdapter):
            adapter_id = "mockbroker"
            display_name = "Mock Broker"
            supported_assets = [AssetClass.EQUITY]
            capabilities = ["stocks"]

            def __init__(self) -> None:
                self.synced_stops: list[tuple[str, str, float, float]] = []

            def is_configured(self) -> bool:
                return True

            async def health_check(self) -> dict[str, Any]:
                return {"status": "ok"}

            async def get_account(self) -> AccountSnapshot:
                return AccountSnapshot(
                    broker="mockbroker",
                    equity=5000.0,
                    cash=3500.0,
                    buying_power=5000.0,
                    realized_pnl=0.0,
                    unrealized_pnl=50.0,
                    day_pnl=50.0,
                    day_start_equity=4950.0,
                    drawdown_pct=0.0,
                    gross_exposure=1450.0,
                    leverage=0.29,
                    updated_at=now_iso,
                )

            async def get_positions(self) -> list[Position]:
                return [
                    Position(
                        symbol="NVDA",
                        asset_class=AssetClass.EQUITY,
                        broker="mockbroker",
                        qty=10.0,
                        side="long",
                        avg_entry_price=140.0,
                        market_price=145.0,
                        unrealized_pnl=50.0,
                        opened_at=now_iso,
                        updated_at=now_iso,
                    )
                ]

            async def get_orders(self, limit: int = 100) -> list[Order]:
                return []

            async def get_fills(self, limit: int = 100) -> list[Fill]:
                return []

            async def place_order(self, req: OrderRequest) -> Order:
                raise NotImplementedError

            async def cancel_order(self, order_id: str) -> Order:
                raise NotImplementedError

            async def close_position(self, symbol: str, reason: str = "manual") -> Optional[Order]:
                return None

            async def sync_stop_order(
                self,
                symbol: str,
                side: str,
                qty: float,
                stop_price: float,
                existing_order_id: Optional[str] = None,
                asset_class: AssetClass = AssetClass.EQUITY,
            ) -> Optional[str]:
                self.synced_stops.append((symbol, side, qty, stop_price))
                return "brk-sl-adopted-1"

        mock_brk = _OrphanBroker()
        eng.adapters._adapters["mockbroker"] = mock_brk
        eng.adapters.set_active("mockbroker")

        # Save a prior BUY signal for NVDA so reconciler attributes it automatically
        eng.db.save_signal(
            StrategySignal(
                signal_id="sig-nvda-prior",
                strategy_id="supertrend_atr_trend",
                symbol="NVDA",
                action=SignalAction.BUY,
                confidence=0.84,
                price=140.0,
                reason="SuperTrend breakout prior to crash",
                timestamp=now_iso,
            )
        )

        # Inject a ghost DB position TSLA that no longer exists on mockbroker
        eng.db.save_position(
            Position(
                symbol="TSLA",
                asset_class=AssetClass.EQUITY,
                broker="mockbroker",
                qty=2.0,
                side="long",
                avg_entry_price=300.0,
                market_price=310.0,
                trade_id="tr-ghost-tsla",
                opened_at=now_iso,
                updated_at=now_iso,
            )
        )

        report = asyncio.run(eng.reconciler.reconcile_all(brokers=["mockbroker"]))
        assert report["adopted_count"] == 1
        assert report["closed_offline_count"] == 1
        adopted_nvda = report["adopted"][0]
        assert adopted_nvda["symbol"] == "NVDA"
        assert adopted_nvda["strategy_id"] == "supertrend_atr_trend"
        assert adopted_nvda["broker_stop_order_id"] == "brk-sl-adopted-1"
        assert len(mock_brk.synced_stops) == 1

        saved_nvda = next(p for p in eng.db.list_positions("mockbroker") if p.symbol == "NVDA")
        assert saved_nvda.stop_loss is not None and saved_nvda.stop_loss < 140.0
        assert all(p.symbol != "TSLA" for p in eng.db.list_positions("mockbroker"))
        events = [e.event_type for e in eng.db.list_trade_events(adopted_nvda["trade_id"])]
        assert "position_adopted" in events
        ghost_events = [e.event_type for e in eng.db.list_trade_events("tr-ghost-tsla")]
        assert "position_closed_offline" in ghost_events
    finally:
        eng.close()


def test_multi_channel_notifications_and_triggers(client: TestClient, monkeypatch):
    engine: MeridianEngine = client.app.state.engine  # type: ignore[attr-defined]
    sent_calls: list[dict[str, Any]] = []

    async def fake_http_post(url: str, *, json_body=None, data=None, headers=None):
        sent_calls.append({"url": url, "json": json_body, "data": data, "headers": headers or {}})
        return True, None

    monkeypatch.setattr(engine.notifications, "_http_post", fake_http_post)

    # Configure all 5 notification channels via encrypted Settings Vault API
    res_set = client.put(
        "/api/settings",
        json={
            "updates": [
                {"key": "TELEGRAM_BOT_TOKEN", "value": "123456:fake-tg-token", "is_secret": True, "category": "notifications"},
                {"key": "TELEGRAM_CHAT_ID", "value": "99887766", "is_secret": False, "category": "notifications"},
                {"key": "DISCORD_WEBHOOK_URL", "value": "https://discord.com/api/webhooks/1/test", "is_secret": True, "category": "notifications"},
                {"key": "SLACK_WEBHOOK_URL", "value": "https://hooks.slack.com/services/T/B/X", "is_secret": True, "category": "notifications"},
                {"key": "NTFY_TOPIC", "value": "meridian-alerts-test", "is_secret": False, "category": "notifications"},
                {"key": "MERIDIAN_ALERT_WEBHOOK_URL", "value": "https://hooks.example.com/meridian", "is_secret": True, "category": "notifications"},
                {"key": "MERIDIAN_WEBHOOK_SECRET", "value": "supersecretkey", "is_secret": True, "category": "core"},
            ]
        },
    )
    assert res_set.status_code == 200
    assert "notifications" in res_set.json()["categories"]

    st = client.get("/api/notifications/status").json()
    assert st["channels_count"] == 5
    assert set(st["configured_channels"]) == {"telegram", "discord", "slack", "ntfy", "webhook"}

    # Fire test alert -> verify all 5 transports + HMAC webhook signature + SQLite history
    test_res = client.post("/api/notifications/test")
    assert test_res.status_code == 200
    tjson = test_res.json()
    assert tjson["delivered"] is True
    assert len(sent_calls) == 5

    tg = next(c for c in sent_calls if "api.telegram.org" in c["url"])
    assert tg["json"]["chat_id"] == "99887766"
    wh = next(c for c in sent_calls if "hooks.example.com" in c["url"])
    sig_header = wh["headers"]["X-Meridian-Signature"]
    expected_sig = "sha256=" + hmac.new(b"supersecretkey", json.dumps(wh["json"], sort_keys=True).encode("utf-8"), hashlib.sha256).hexdigest()
    assert sig_header == expected_sig

    # Kill-switch trigger & reset + big win paper trade alert
    client.post("/api/engine/kill-switch", json={"active": True, "reason": "Emergency test halt"})
    client.post("/api/engine/kill-switch", json={"active": False})
    engine._on_paper_trade_closed(
        {
            "trade_id": "tr-big-win-test",
            "symbol": "SPY",
            "asset_class": "equity",
            "broker": "paper",
            "strategy_id": "supertrend_atr_trend",
            "side": "long",
            "qty": 5.0,
            "entry_price": 500.0,
            "exit_price": 510.0,
            "gross_pnl": 50.0,
            "commission": 0.5,
            "net_pnl": 49.5,
            "return_pct": 2.0,
            "r_multiple": 2.2,
            "hold_seconds": 1200,
            "opened_at": datetime.now(timezone.utc).isoformat(),
            "closed_at": datetime.now(timezone.utc).isoformat(),
        }
    )

    hist = client.get("/api/notifications/history?limit=20").json()
    ev_types = {h["event_type"] for h in hist}
    assert "test_ping" in ev_types
    assert "kill_switch" in ev_types
    assert "kill_switch_reset" in ev_types
