"""Comprehensive offline tests for live journaling/sync, MTF/macro/RS strategy context, operator auth/WS 4401/$1K defaults, and batch Walk-Forward benchmark."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

import pytest
import yaml
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from meridian.adapters.base import BrokerAdapter
from meridian.api import create_app
from meridian.auth import AuthManager, SESSION_COOKIE_NAME
from meridian.config import Settings
from meridian.db import Database
from meridian.engine import MeridianEngine
from meridian.lab.walk_forward import WalkForwardLab
from meridian.market_data import MarketDataHub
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
    WalkForwardFoldResult,
    WalkForwardResult,
)
from meridian.reconciliation import PositionReconciler, build_closed_trade_record
from meridian.risk.manager import RiskManager
from meridian.secrets import KNOWN_SPEC_MAP
from meridian.strategies.implementations import (
    DualEMAMACDTrendStrategy,
    EMARibbonPullbackStrategy,
    KeltnerSqueezeBreakoutStrategy,
    MomentumBreakoutStrategy,
    RSI2TrendPullbackStrategy,
    STRATEGY_CLASSES,
    StrategyRegistry,
    SuperTrendATRTrendStrategy,
    VWAPMicrostructureStrategy,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
ET_ZONE = ZoneInfo("America/New_York")


def _make_bars(
    symbol: str = "SPY",
    count: int = 80,
    *,
    start_price: float = 100.0,
    drift: float = 0.008,
    volume: float = 100_000.0,
    last_vol_mult: float = 1.5,
    timeframe_hours: int = 1,
    end_dt: Optional[datetime] = None,
) -> list[Bar]:
    bars: list[Bar] = []
    px = float(start_price)
    end_t = end_dt or datetime(2026, 6, 10, 16, 0, tzinfo=timezone.utc)
    t0 = end_t - timedelta(hours=count * timeframe_hours)
    for i in range(count):
        open_p = px
        close_p = open_p * (1.0 + drift)
        vol = volume * (last_vol_mult if i == count - 1 else 1.0)
        bars.append(
            Bar(
                symbol=symbol,
                timestamp=(t0 + timedelta(hours=i * timeframe_hours)).isoformat(),
                open=round(open_p, 4),
                high=round(max(open_p, close_p) * 1.004, 4),
                low=round(min(open_p, close_p) * 0.996, 4),
                close=round(close_p, 4),
                volume=round(vol, 2),
            )
        )
        px = close_p
    return bars


def _make_htf_bars_with_pivots(
    symbol: str,
    base_price: float,
    unit_atr: float,
    *,
    swing_low_price: Optional[float] = None,
    swing_high_price: Optional[float] = None,
    supply_zone_price: Optional[float] = None,
    demand_zone_price: Optional[float] = None,
    count: int = 16,
) -> list[Bar]:
    """Build deterministic 4h bars containing exact completed-bar pivot swings/zones."""
    t0 = datetime(2026, 6, 1, 0, 0, tzinfo=timezone.utc)
    bars: list[Bar] = []
    half_band = max(unit_atr * 0.35, base_price * 0.002)
    for i in range(count):
        c = base_price * (0.995 + 0.0003 * i)
        o = c * 0.999
        hi = max(o, c) + half_band
        lo = min(o, c) - half_band

        if swing_low_price is not None and i == count - 4:
            lo = swing_low_price
            c = max(c, lo + half_band * 0.5)
        if swing_high_price is not None and i == count - 4:
            hi = swing_high_price
            c = min(c, hi - half_band * 0.5)
        if supply_zone_price is not None and i == count - 6:
            hi = supply_zone_price
            c = min(c, hi - half_band * 0.5)
        if demand_zone_price is not None and i == count - 6:
            lo = demand_zone_price
            c = max(c, lo + half_band * 0.5)

        hi = max(hi, o, c)
        lo = min(lo, o, c)
        bars.append(
            Bar(
                symbol=symbol,
                timestamp=(t0 + timedelta(hours=i * 4)).isoformat(),
                open=round(o, 4),
                high=round(hi, 4),
                low=round(lo, 4),
                close=round(c, 4),
                volume=250_000.0,
            )
        )
    return bars


class _FakeLiveAdapter(BrokerAdapter):
    """100% offline configurable live-broker mock adapter for reconciliation and engine close tests."""

    def __init__(
        self,
        adapter_id: str = "mocklive",
        configured: bool = True,
        equity: float = 10_000.0,
    ) -> None:
        self.adapter_id = adapter_id
        self.display_name = f"Mock {adapter_id.title()}"
        self.supported_assets = [
            AssetClass.EQUITY,
            AssetClass.CRYPTO,
            AssetClass.FUTURES,
            AssetClass.OPTIONS,
            AssetClass.FOREX,
        ]
        self.capabilities = ["stocks", "futures", "crypto", "options"]
        self._configured = configured
        self.equity = equity
        self.positions: list[Position] = []
        self.orders: list[Order] = []
        self.fills: list[Fill] = []
        self.canceled_order_ids: list[str] = []
        self.stop_sync_calls: list[dict[str, Any]] = []
        self.closed_symbols: list[tuple[str, str]] = []
        self.partial_calls: list[tuple[str, float, str]] = []
        self.close_prices: dict[str, float] = {}
        self.close_commissions: dict[str, float] = {}
        self._stop_seq = 0

    def is_configured(self) -> bool:
        return self._configured

    async def health_check(self) -> dict[str, Any]:
        return {"status": "ok", "configured": self._configured}

    async def get_account(self) -> AccountSnapshot:
        gross = sum(abs(p.qty * p.market_price * p.contract_multiplier) for p in self.positions)
        unr = sum(p.unrealized_pnl for p in self.positions)
        return AccountSnapshot(
            broker=self.adapter_id,
            equity=self.equity,
            cash=max(0.0, self.equity - gross * 0.25),
            buying_power=self.equity * 2.0,
            realized_pnl=0.0,
            unrealized_pnl=unr,
            day_pnl=unr,
            day_start_equity=self.equity,
            drawdown_pct=0.0,
            gross_exposure=gross,
            leverage=round(gross / max(self.equity, 1.0), 4),
            updated_at=datetime.now(timezone.utc).isoformat(),
        )

    async def get_positions(self) -> list[Position]:
        return list(self.positions)

    async def get_orders(self, limit: int = 100) -> list[Order]:
        return list(self.orders)[:limit]

    async def get_fills(self, limit: int = 100) -> list[Fill]:
        return list(self.fills)[:limit]

    async def place_order(self, req: OrderRequest) -> Order:
        now = datetime.now(timezone.utc).isoformat()
        px = float(req.limit_price or self.close_prices.get(req.symbol.upper(), 100.0))
        return Order(
            order_id=f"ord-{self.adapter_id}-{len(self.orders) + 1}",
            broker=self.adapter_id,
            symbol=req.symbol.upper(),
            asset_class=req.asset_class,
            side=req.side,
            qty=req.qty,
            filled_qty=req.qty,
            order_type=req.order_type,
            status=OrderStatus.FILLED,
            avg_fill_price=px,
            strategy_id=req.strategy_id,
            signal_id=req.signal_id,
            reason=req.reason,
            created_at=now,
            updated_at=now,
        )

    async def cancel_order(self, order_id: str) -> Order:
        self.canceled_order_ids.append(order_id)
        now = datetime.now(timezone.utc).isoformat()
        for idx, ord_obj in enumerate(self.orders):
            if ord_obj.order_id == order_id:
                updated = ord_obj.model_copy(update={"status": OrderStatus.CANCELED, "updated_at": now})
                self.orders[idx] = updated
                return updated
        return Order(
            order_id=order_id,
            broker=self.adapter_id,
            symbol="UNKNOWN",
            asset_class=AssetClass.EQUITY,
            side=OrderSide.SELL,
            qty=1.0,
            order_type=OrderType.STOP,
            status=OrderStatus.CANCELED,
            created_at=now,
            updated_at=now,
        )

    async def close_position(self, symbol: str, reason: str = "manual_close") -> Optional[Order]:
        sym = symbol.upper()
        self.closed_symbols.append((sym, reason))
        pos = next((p for p in self.positions if p.symbol.upper() == sym), None)
        if pos is None:
            return None
        self.positions = [p for p in self.positions if p.symbol.upper() != sym]
        now = datetime.now(timezone.utc).isoformat()
        exit_px = float(self.close_prices.get(sym, pos.market_price or pos.avg_entry_price))
        comm = float(self.close_commissions.get(sym, 0.0))
        oid = f"close-{self.adapter_id}-{sym.lower()}-{len(self.orders) + 1}"
        exit_side = OrderSide.SELL if pos.side == "long" else OrderSide.BUY
        ord_obj = Order(
            order_id=oid,
            broker=self.adapter_id,
            symbol=sym,
            asset_class=pos.asset_class,
            side=exit_side,
            qty=pos.qty,
            filled_qty=pos.qty,
            order_type=OrderType.MARKET,
            status=OrderStatus.FILLED,
            avg_fill_price=exit_px,
            strategy_id=pos.strategy_id,
            reason=reason,
            created_at=now,
            updated_at=now,
            meta={"commission": comm},
        )
        self.orders.append(ord_obj)
        self.fills.append(
            Fill(
                fill_id=f"fill-{oid}",
                order_id=oid,
                broker=self.adapter_id,
                symbol=sym,
                side=exit_side,
                qty=pos.qty,
                price=exit_px,
                commission=comm,
                reason=reason,
                timestamp=now,
            )
        )
        return ord_obj

    async def partial_close_position(
        self,
        symbol: str,
        fraction: float = 0.60,
        reason: str = "risk:partial_take_profit",
    ) -> Optional[Order]:
        sym = symbol.upper()
        self.partial_calls.append((sym, fraction, reason))
        pos = next((p for p in self.positions if p.symbol.upper() == sym), None)
        if pos is None or pos.qty <= 0.0:
            return None
        part_qty = round(pos.qty * fraction, 4)
        rem_qty = round(pos.qty - part_qty, 4)
        if part_qty <= 0.0:
            return None
        self.positions = [
            (p.model_copy(update={"qty": rem_qty}) if p.symbol.upper() == sym else p)
            for p in self.positions
            if p.symbol.upper() != sym or rem_qty > 0.0
        ]
        now = datetime.now(timezone.utc).isoformat()
        exit_px = float(self.close_prices.get(sym, pos.market_price or pos.avg_entry_price))
        comm = float(self.close_commissions.get(sym, 0.50))
        oid = f"part-{self.adapter_id}-{sym.lower()}-{len(self.orders) + 1}"
        exit_side = OrderSide.SELL if pos.side == "long" else OrderSide.BUY
        ord_obj = Order(
            order_id=oid,
            broker=self.adapter_id,
            symbol=sym,
            asset_class=pos.asset_class,
            side=exit_side,
            qty=part_qty,
            filled_qty=part_qty,
            order_type=OrderType.MARKET,
            status=OrderStatus.FILLED,
            avg_fill_price=exit_px,
            strategy_id=pos.strategy_id,
            reason=reason,
            created_at=now,
            updated_at=now,
            meta={"commission": comm},
        )
        self.orders.append(ord_obj)
        self.fills.append(
            Fill(
                fill_id=f"fill-{oid}",
                order_id=oid,
                broker=self.adapter_id,
                symbol=sym,
                side=exit_side,
                qty=part_qty,
                price=exit_px,
                commission=comm,
                reason=reason,
                timestamp=now,
            )
        )
        return ord_obj

    async def sync_stop_order(
        self,
        symbol: str,
        side: str,
        qty: float,
        stop_price: float,
        existing_order_id: Optional[str] = None,
        asset_class: AssetClass = AssetClass.EQUITY,
    ) -> Optional[str]:
        self._stop_seq += 1
        new_id = f"stop-{self.adapter_id}-{self._stop_seq}"
        self.stop_sync_calls.append(
            {
                "symbol": symbol,
                "side": side,
                "qty": qty,
                "stop_price": stop_price,
                "existing_order_id": existing_order_id,
                "new_order_id": new_id,
            }
        )
        return new_id


# ==============================================================================
# 1. Live-Broker Closed-Trade Journaling & Sync
# ==============================================================================


def test_build_closed_trade_record_calculations_and_schema(tmp_path: Path):
    opened = "2026-06-10T13:00:00Z"
    closed = "2026-06-10T14:30:00+00:00"

    # Futures long with contract_multiplier=5.0, signal slippage, MAE/MFE, commission, and -tp1 suffix
    pos_long = Position(
        symbol="MES",
        asset_class=AssetClass.FUTURES,
        broker="tradovate",
        qty=2.0,
        side="long",
        avg_entry_price=6002.0,
        market_price=6012.0,
        contract_multiplier=5.0,
        stop_loss=5992.0,
        initial_risk_per_unit=10.0,
        high_water_mark=6016.0,
        low_water_mark=5997.0,
        signal_price=6000.0,
        strategy_id="momentum_breakout",
        trade_id="tr-tv-mes-1",
        opened_at=opened,
        updated_at=closed,
    )
    rec = build_closed_trade_record(
        pos_long,
        trade_id="tr-tv-mes-1-tp1",
        session_id="sess-live-1",
        exit_price=6012.0,
        commission=2.50,
        exit_reason="risk:partial_take_profit",
        regime="trending",
        closed_at=closed,
    )

    expected_keys = {
        "trade_id",
        "parent_trade_id",
        "signal_id",
        "session_id",
        "broker",
        "mode",
        "symbol",
        "asset_class",
        "strategy_id",
        "side",
        "qty",
        "entry_price",
        "exit_price",
        "gross_pnl",
        "commission",
        "net_pnl",
        "return_pct",
        "r_multiple",
        "mae_r",
        "mfe_r",
        "signal_price",
        "slippage_bps",
        "hold_seconds",
        "entry_reason",
        "exit_reason",
        "regime",
        "opened_at",
        "closed_at",
    }
    assert set(rec.keys()) == expected_keys
    assert rec["broker"] == "tradovate"
    assert rec["mode"] == "live"
    assert rec["parent_trade_id"] == "tr-tv-mes-1"
    assert rec["gross_pnl"] == 100.0  # (6012 - 6002) * 2 * 5.0
    assert rec["commission"] == 2.5
    assert rec["net_pnl"] == 97.5
    assert rec["r_multiple"] == round(97.5 / (10.0 * 2.0 * 5.0), 3)
    assert rec["mae_r"] == 0.5  # (6002 - 5997) / 10
    assert rec["mfe_r"] == 1.4  # (6016 - 6002) / 10
    assert rec["slippage_bps"] == round(((6002.0 - 6000.0) / 6000.0) * 10_000.0, 2)
    assert rec["hold_seconds"] == 5400.0
    assert rec["return_pct"] == round(97.5 / (6002.0 * 2.0 * 5.0) * 100.0, 3)

    # Short equity calculation verifies inverted PnL, MAE/MFE, and favorable negative slippage
    pos_short = Position(
        symbol="NVDA",
        asset_class=AssetClass.EQUITY,
        broker="alpaca",
        qty=10.0,
        side="short",
        avg_entry_price=140.0,
        market_price=135.0,
        stop_loss=144.0,
        initial_risk_per_unit=4.0,
        high_water_mark=142.0,
        low_water_mark=134.0,
        signal_price=139.0,  # Short filled higher than signal -> favorable (-71.94 bps)
        strategy_id="dual_ema_macd_trend",
        trade_id="tr-apca-nvda-1",
        opened_at=opened,
        updated_at=closed,
    )
    short_rec = build_closed_trade_record(
        pos_short,
        exit_price=135.0,
        commission=1.0,
        closed_at=closed,
    )
    assert short_rec["side"] == "short"
    assert short_rec["gross_pnl"] == 50.0
    assert short_rec["net_pnl"] == 49.0
    assert short_rec["mae_r"] == 0.5  # (142 - 140) / 4
    assert short_rec["mfe_r"] == 1.5  # (140 - 134) / 4
    assert short_rec["r_multiple"] == round(49.0 / 40.0, 3)
    assert short_rec["slippage_bps"] < 0.0

    # Persist directly into Database trade_journal to verify schema compatibility
    db = Database(tmp_path / "journal.db")
    try:
        db.save_trade_journal_entry(rec)
        db.save_trade_journal_entry(short_rec)
        rows = db.list_trade_journal(limit=10)
        assert len(rows) == 2
        by_tid = {r["trade_id"]: r for r in rows}
        assert by_tid["tr-tv-mes-1-tp1"]["broker"] == "tradovate"
        assert by_tid["tr-apca-nvda-1"]["net_pnl"] == 49.0
    finally:
        db.close()


def test_reconcile_all_offline_ghost_cleanup_journals_live_only(tmp_path: Path):
    cfg = Settings(
        data_dir=str(tmp_path / "recon_ghost"),
        db_path=str(tmp_path / "recon_ghost" / "recon.db"),
        market_data_mode="simulated",
    )
    eng = MeridianEngine(settings=cfg)
    try:
        now = datetime.now(timezone.utc)
        open_iso = (now - timedelta(minutes=25)).isoformat()
        close_iso = (now - timedelta(minutes=2)).isoformat()

        fake_live = _FakeLiveAdapter("mocklive", configured=True, equity=8_000.0)
        # Broker has an orphaned protective stop order and a closing fill for NVDA
        fake_live.orders.append(
            Order(
                order_id="brk-sl-orphan-1",
                broker="mocklive",
                symbol="NVDA",
                asset_class=AssetClass.EQUITY,
                side=OrderSide.SELL,
                qty=5.0,
                order_type=OrderType.STOP,
                stop_price=135.0,
                status=OrderStatus.NEW,
                created_at=open_iso,
                updated_at=open_iso,
            )
        )
        fake_live.fills.append(
            Fill(
                fill_id="fill-nvda-close-1",
                order_id="ord-nvda-mkt-close",
                broker="mocklive",
                symbol="NVDA",
                side=OrderSide.SELL,
                qty=5.0,
                price=148.0,
                commission=0.75,
                reason="broker_manual_close",
                timestamp=close_iso,
            )
        )
        eng.adapters._adapters["mocklive"] = fake_live
        eng.trading_mode = "live"

        # Seed ghost DB positions on both live broker and paper broker
        eng.db.save_position(
            Position(
                symbol="NVDA",
                asset_class=AssetClass.EQUITY,
                broker="mocklive",
                qty=5.0,
                side="long",
                avg_entry_price=140.0,
                market_price=145.0,
                stop_loss=135.0,
                initial_risk_per_unit=5.0,
                strategy_id="momentum_breakout",
                trade_id="tr-live-nvda-ghost",
                broker_stop_order_id="brk-sl-orphan-1",
                opened_at=open_iso,
                updated_at=open_iso,
            )
        )
        eng.db.save_position(
            Position(
                symbol="AAPL",
                asset_class=AssetClass.EQUITY,
                broker="paper",
                qty=3.0,
                side="long",
                avg_entry_price=230.0,
                market_price=235.0,
                strategy_id="vwap_microstructure",
                trade_id="tr-paper-aapl-ghost",
                opened_at=open_iso,
                updated_at=open_iso,
            )
        )

        report = asyncio.run(eng.reconciler.reconcile_all(brokers=["mocklive", "paper"]))
        assert report["closed_offline_count"] == 2
        assert "brk-sl-orphan-1" in fake_live.canceled_order_ids

        # Non-paper ghost is journaled via _on_trade_closed into trade_journal
        live_journal = eng.db.list_trade_journal(broker="mocklive")
        assert len(live_journal) == 1
        j = live_journal[0]
        assert j["trade_id"] == "tr-live-nvda-ghost"
        assert j["broker"] == "mocklive"
        assert j["mode"] == "live"
        assert j["exit_price"] == 148.0
        assert j["commission"] == 0.75
        assert j["net_pnl"] == 39.25  # (148 - 140) * 5 - 0.75
        assert j["exit_reason"] == "broker_manual_close"

        # Paper ghost cleanup remains un-journaled
        assert eng.db.list_trade_journal(broker="paper") == []
        assert eng.db.list_positions() == []

        live_events = [e.event_type for e in eng.db.list_trade_events("tr-live-nvda-ghost")]
        paper_events = [e.event_type for e in eng.db.list_trade_events("tr-paper-aapl-ghost")]
        assert "position_closed_offline" in live_events
        assert "position_closed_offline" in paper_events
    finally:
        eng.close()


def test_sync_external_closes_full_partial_and_double_journal_guard(tmp_path: Path):
    cfg = Settings(
        data_dir=str(tmp_path / "sync_ext"),
        db_path=str(tmp_path / "sync_ext" / "sync.db"),
        market_data_mode="simulated",
    )
    eng = MeridianEngine(settings=cfg)
    try:
        now = datetime.now(timezone.utc)
        open_iso = (now - timedelta(minutes=30)).isoformat()
        fake_live = _FakeLiveAdapter("mocklive", configured=False, equity=12_000.0)
        eng.adapters._adapters["mocklive"] = fake_live

        spy_pos = Position(
            symbol="SPY",
            asset_class=AssetClass.EQUITY,
            broker="mocklive",
            qty=10.0,
            side="long",
            avg_entry_price=500.0,
            market_price=505.0,
            stop_loss=490.0,
            initial_risk_per_unit=10.0,
            strategy_id="supertrend_atr_trend",
            trade_id="tr-ext-spy-1",
            broker_stop_order_id="stop-init-spy",
            opened_at=open_iso,
            updated_at=open_iso,
        )
        eng.db.save_position(spy_pos)

        # 1) Unconfigured adapter must NOT falsely close/journal DB positions
        rep_unconf = asyncio.run(eng.reconciler.sync_external_closes(brokers=["mocklive"]))
        assert rep_unconf["closed_count"] == 0
        assert rep_unconf["reduced_count"] == 0
        assert len(eng.db.list_positions("mocklive")) == 1
        assert eng.db.list_trade_journal(broker="mocklive") == []

        # 2) Configured & still open at full qty -> no-op
        fake_live._configured = True
        fake_live.positions = [spy_pos.model_copy()]
        rep_full = asyncio.run(eng.reconciler.sync_external_closes(brokers=["mocklive"]))
        assert rep_full["closed_count"] == 0
        assert rep_full["reduced_count"] == 0
        assert eng.db.list_trade_journal(broker="mocklive") == []

        # 3) External partial reduction: broker drops qty 10 -> 4 with closing fill for 6 @ 512
        fake_live.positions = [spy_pos.model_copy(update={"qty": 4.0, "market_price": 512.0})]
        fake_live.fills.append(
            Fill(
                fill_id="fill-ext-part-1",
                order_id="ord-ext-part-1",
                broker="mocklive",
                symbol="SPY",
                side=OrderSide.SELL,
                qty=6.0,
                price=512.0,
                commission=1.20,
                reason="external_scale_out",
                timestamp=(now - timedelta(minutes=5)).isoformat(),
            )
        )
        rep_part = asyncio.run(eng.reconciler.sync_external_closes(brokers=["mocklive"]))
        assert rep_part["reduced_count"] == 1
        assert rep_part["closed_count"] == 0
        red_info = rep_part["reduced"][0]
        assert red_info["parent_trade_id"] == "tr-ext-spy-1"
        assert red_info["closed_qty"] == 6.0
        assert red_info["remaining_qty"] == 4.0

        # Stop order resized to remaining qty=4.0 and DB position updated
        assert len(fake_live.stop_sync_calls) == 1
        assert fake_live.stop_sync_calls[0]["qty"] == 4.0
        updated_db_pos = next(p for p in eng.db.list_positions("mocklive") if p.symbol == "SPY")
        assert updated_db_pos.qty == 4.0
        assert updated_db_pos.broker_stop_order_id == fake_live.stop_sync_calls[0]["new_order_id"]
        assert updated_db_pos.realized_pnl == 70.80  # (512 - 500) * 6 - 1.20

        journal_1 = eng.db.list_trade_journal(broker="mocklive")
        assert len(journal_1) == 1
        assert journal_1[0]["parent_trade_id"] == "tr-ext-spy-1"
        assert journal_1[0]["trade_id"].startswith("tr-ext-spy-1-ext-")
        assert journal_1[0]["qty"] == 6.0

        # 4) External full close of remaining 4 shares + orphaned stop cancellation
        orphan_stop_id = "stop-orphan-extra"
        fake_live.orders.append(
            Order(
                order_id=orphan_stop_id,
                broker="mocklive",
                symbol="SPY",
                asset_class=AssetClass.EQUITY,
                side=OrderSide.SELL,
                qty=4.0,
                order_type=OrderType.STOP,
                stop_price=490.0,
                status=OrderStatus.NEW,
                created_at=open_iso,
                updated_at=open_iso,
            )
        )
        fake_live.positions = []
        fake_live.fills.append(
            Fill(
                fill_id="fill-ext-final-1",
                order_id="ord-ext-final-1",
                broker="mocklive",
                symbol="SPY",
                side=OrderSide.SELL,
                qty=4.0,
                price=515.0,
                commission=0.80,
                timestamp=(now - timedelta(minutes=1)).isoformat(),
            )
        )
        rep_close = asyncio.run(eng.reconciler.sync_external_closes(brokers=["mocklive"]))
        assert rep_close["closed_count"] == 1
        assert orphan_stop_id in fake_live.canceled_order_ids
        assert updated_db_pos.broker_stop_order_id in fake_live.canceled_order_ids
        assert eng.db.list_positions("mocklive") == []

        journal_2 = eng.db.list_trade_journal(broker="mocklive")
        assert len(journal_2) == 2
        final_entry = next(r for r in journal_2 if r["trade_id"] == "tr-ext-spy-1")
        assert final_entry["qty"] == 4.0
        assert final_entry["exit_price"] == 515.0
        assert final_entry["net_pnl"] == 59.20

        # 5) Double-journal guard: re-inserting same trade_id and syncing again must not re-journal
        eng.db.save_position(updated_db_pos)
        rep_dup = asyncio.run(eng.reconciler.sync_external_closes(brokers=["mocklive"]))
        assert rep_dup["closed_count"] == 0
        assert len(eng.db.list_trade_journal(broker="mocklive")) == 2
        assert eng.db.list_positions("mocklive") == []
    finally:
        eng.close()


def test_engine_live_close_paths_and_on_trade_closed_preservation(tmp_path: Path):
    cfg = Settings(
        data_dir=str(tmp_path / "eng_live"),
        db_path=str(tmp_path / "eng_live" / "eng.db"),
        market_data_mode="simulated",
        initial_capital=1_000.0,
        allow_fractional_equities=True,
        futures_intraday_only_under_overnight=True,
        futures_flatten_mins_before_close=15,
    )
    eng = MeridianEngine(settings=cfg)
    try:
        # Paper mode keeps _should_sync_external_closes() == False
        assert eng._should_sync_external_closes() is False

        fake_live = _FakeLiveAdapter("mocklive", configured=True, equity=1_000.0)
        eng.adapters._adapters["mocklive"] = fake_live
        eng.adapters.set_active("mocklive")
        eng.trading_mode = "live"
        eng.reconciler.session_id = eng.session_id
        assert eng._should_sync_external_closes() is True

        # Direct _on_trade_closed preserves non-paper broker & mode and sets session/regime
        now_iso = datetime.now(timezone.utc).isoformat()
        eng._symbol_regimes["NVDA"] = {"regime": "trending"}
        eng._on_trade_closed(
            {
                "trade_id": "tr-direct-live-1",
                "symbol": "NVDA",
                "asset_class": "equity",
                "broker": "mocklive",
                "mode": "live",
                "strategy_id": "momentum_breakout",
                "side": "long",
                "qty": 2.0,
                "entry_price": 140.0,
                "exit_price": 145.0,
                "gross_pnl": 10.0,
                "commission": 0.2,
                "net_pnl": 9.8,
                "return_pct": 3.5,
                "r_multiple": 1.2,
                "hold_seconds": 600.0,
                "opened_at": now_iso,
                "closed_at": now_iso,
            }
        )
        direct_rows = eng.db.list_trade_journal(broker="mocklive")
        assert len(direct_rows) == 1
        assert direct_rows[0]["broker"] == "mocklive"
        assert direct_rows[0]["mode"] == "live"
        assert direct_rows[0]["session_id"] == eng.session_id
        assert direct_rows[0]["regime"] == "trending"

        # 1) Engine manual close_position() with sidecar merge + orphaned stop cancellation + double-journal guard
        aapl_pos = Position(
            symbol="AAPL",
            asset_class=AssetClass.EQUITY,
            broker="mocklive",
            qty=2.0,
            side="long",
            avg_entry_price=230.0,
            market_price=236.0,
            stop_loss=224.0,
            initial_risk_per_unit=6.0,
            strategy_id="ema_ribbon_pullback",
            trade_id="tr-live-aapl-manual",
            broker_stop_order_id="stop-aapl-1",
            opened_at=now_iso,
            updated_at=now_iso,
        )
        eng.db.save_position(aapl_pos)
        fake_live.positions = [
            Position(
                symbol="AAPL",
                asset_class=AssetClass.EQUITY,
                broker="mocklive",
                qty=2.0,
                side="long",
                avg_entry_price=230.0,
                market_price=236.0,
                opened_at=now_iso,
                updated_at=now_iso,
            )
        ]
        fake_live.close_prices["AAPL"] = 236.0
        fake_live.close_commissions["AAPL"] = 0.40

        close_ord = asyncio.run(eng.close_position("AAPL", broker="mocklive", reason="manual_close_test"))
        assert close_ord is not None
        assert "stop-aapl-1" in fake_live.canceled_order_ids
        assert eng.db.list_positions("mocklive") == []
        aapl_entry = next(r for r in eng.db.list_trade_journal(broker="mocklive") if r["trade_id"] == "tr-live-aapl-manual")
        assert aapl_entry["strategy_id"] == "ema_ribbon_pullback"
        assert aapl_entry["exit_reason"] == "manual_close_test"
        assert aapl_entry["net_pnl"] == 11.60  # (236 - 230) * 2 - 0.40

        # Subsequent sync_external_closes must NOT double-journal AAPL
        asyncio.run(eng.reconciler.sync_external_closes(brokers=["mocklive"]))
        assert len([r for r in eng.db.list_trade_journal(broker="mocklive") if r["symbol"] == "AAPL"]) == 1

        # 2) TP1 partial scale-out followed by SL exit via _manage_open_positions
        msft_pos = Position(
            symbol="MSFT",
            asset_class=AssetClass.EQUITY,
            broker="mocklive",
            qty=1.0,
            side="long",
            avg_entry_price=400.0,
            market_price=400.0,
            stop_loss=390.0,
            take_profit=440.0,
            take_profit_1=411.5,
            initial_risk_per_unit=10.0,
            high_water_mark=400.0,
            low_water_mark=400.0,
            strategy_id="vwap_microstructure",
            trade_id="tr-live-msft-1",
            broker_stop_order_id="stop-msft-init",
            opened_at=now_iso,
            updated_at=now_iso,
        )
        eng.db.save_position(msft_pos)
        fake_live.positions = [msft_pos.model_copy()]
        fake_live.close_prices["MSFT"] = 412.5
        fake_live.close_commissions["MSFT"] = 0.25
        eng.market_data.set_synthetic_price("MSFT", 412.5)

        tp1_events = asyncio.run(eng._manage_open_positions(advance_bar=False))
        assert any(e["symbol"] == "MSFT" and e["trigger"] == "partial_take_profit" for e in tp1_events)

        msft_after_tp1 = next(p for p in eng.db.list_positions("mocklive") if p.symbol == "MSFT")
        assert msft_after_tp1.partial_tp_taken is True
        assert msft_after_tp1.qty == pytest.approx(0.4, abs=1e-4)
        tp1_journal = next(r for r in eng.db.list_trade_journal(broker="mocklive") if r["trade_id"] == "tr-live-msft-1-tp1")
        assert tp1_journal["parent_trade_id"] == "tr-live-msft-1"
        assert tp1_journal["qty"] == pytest.approx(0.6, abs=1e-4)
        assert tp1_journal["broker"] == "mocklive"

        # Now drop price below updated profit-locked stop -> full close of remaining 0.40
        fake_live.close_prices["MSFT"] = 398.0
        eng.market_data.set_synthetic_price("MSFT", 398.0)
        sl_events = asyncio.run(eng._manage_open_positions(advance_bar=False))
        assert any(e["symbol"] == "MSFT" and e["trigger"] == "stop_loss" for e in sl_events)
        assert eng.db.list_positions("mocklive") == []
        msft_final = next(r for r in eng.db.list_trade_journal(broker="mocklive") if r["trade_id"] == "tr-live-msft-1")
        assert msft_final["qty"] == pytest.approx(0.4, abs=1e-4)
        assert msft_final["exit_reason"] == "risk:stop_loss"

        # 3) CME EOD flatten in _manage_open_positions for live futures (MES, $5/pt multiplier, equity $1000 < $1320 overnight margin)
        mes_pos = Position(
            symbol="MES",
            asset_class=AssetClass.FUTURES,
            broker="mocklive",
            qty=1.0,
            side="long",
            avg_entry_price=6000.0,
            market_price=6010.0,
            contract_multiplier=5.0,
            stop_loss=5985.0,
            initial_risk_per_unit=15.0,
            strategy_id="supertrend_atr_trend",
            trade_id="tr-live-mes-cme",
            broker_stop_order_id="stop-mes-1",
            opened_at=now_iso,
            updated_at=now_iso,
        )
        eng.db.save_position(mes_pos)
        fake_live.positions = [mes_pos.model_copy()]
        fake_live.close_prices["MES"] = 6010.0
        fake_live.close_commissions["MES"] = 0.62
        eng.market_data.set_synthetic_price("MES", 6010.0)

        # Wednesday 16:50 ET -> inside 15-min CME pre-close flatten window
        wed_1650_utc = datetime(2026, 6, 10, 16, 50, tzinfo=ET_ZONE).astimezone(timezone.utc)
        cme_events = asyncio.run(eng._manage_open_positions(advance_bar=False, now_utc=wed_1650_utc))
        assert any(e["symbol"] == "MES" and e["trigger"] == "eod_margin_flatten" for e in cme_events)
        mes_journal = next(r for r in eng.db.list_trade_journal(broker="mocklive") if r["trade_id"] == "tr-live-mes-cme")
        assert mes_journal["exit_reason"] == "risk:eod_margin_flatten"
        assert mes_journal["gross_pnl"] == 50.0
        assert mes_journal["net_pnl"] == 49.38
        assert "stop-mes-1" in fake_live.canceled_order_ids
    finally:
        eng.close()


# ==============================================================================
# 2. Native MTF, Macro & Relative-Strength Strategy Context
# ==============================================================================


def test_all_ten_strategies_backward_compatible_none_vs_empty_htf():
    assert len(STRATEGY_CLASSES) == 10
    bars = _make_bars("SPY", count=75, drift=0.009)
    bench_bars = _make_bars("QQQ", count=75, drift=0.004)

    for cls in STRATEGY_CLASSES:
        strat = cls()
        ctx_empty: dict[str, Any] = {"htf_bars": []}
        ctx_neutral: dict[str, Any] = {
            "htf_bars": [],
            "htf_trend": "neutral",
            "macro_regime": {"bias": "neutral", "vol_regime": "normal"},
            "rs_rank": 0.5,
        }
        if strat.strategy_id == "stat_arb_pairs":
            # Verify None vs {"htf_bars": []} parity without benchmark, plus benchmark parity with empty htf_bars
            s_none_raw = strat.evaluate("SPY", bars, context=None)
            s_empty_raw = strat.evaluate("SPY", bars, context={"htf_bars": []})
            assert s_none_raw.model_dump(exclude={"signal_id"}) == s_empty_raw.model_dump(exclude={"signal_id"})

            s_bench_only = strat.evaluate("SPY", bars, context={"benchmark_symbol": "QQQ", "benchmark_bars": bench_bars})
            s_bench_empty = strat.evaluate(
                "SPY",
                bars,
                context={"benchmark_symbol": "QQQ", "benchmark_bars": bench_bars, "htf_bars": [], "rs_rank": 0.5},
            )
            assert s_bench_only.model_dump(exclude={"signal_id"}) == s_bench_empty.model_dump(exclude={"signal_id"})
        else:
            s_none = strat.evaluate("SPY", bars, context=None)
            s_empty = strat.evaluate("SPY", bars, context=ctx_empty)
            s_neutral = strat.evaluate("SPY", bars, context=ctx_neutral)
            assert s_none.model_dump(exclude={"signal_id"}) == s_empty.model_dump(exclude={"signal_id"})
            assert s_none.model_dump(exclude={"signal_id"}) == s_neutral.model_dump(exclude={"signal_id"})


def test_all_ten_strategies_execute_cleanly_with_rich_and_partial_contexts():
    bars = _make_bars("NVDA", count=80, start_price=120.0, drift=0.008)
    bench_bars = _make_bars("QQQ", count=80, start_price=480.0, drift=0.004)
    htf_bars = _make_bars("NVDA", count=40, start_price=110.0, drift=0.015, timeframe_hours=4)

    rich_ctx = {
        "htf_bars": htf_bars,
        "htf_timeframe": "4h",
        "htf_trend": "bullish",
        "macro_regime": {"bias": "bullish", "vol_regime": "normal", "breadth_pct": 74.0, "anchor_adx": 28.0},
        "rs_rank": 0.90,
        "benchmark_symbol": "QQQ",
        "benchmark_bars": bench_bars,
        "implied_vol": 0.25,
    }
    malformed_ctx = {
        "htf_bars": [{"bad": "bar"}, {"open": 10, "high": 9, "low": 11, "close": 10}],
        "htf_trend": "sideways",
        "macro_regime": None,
        "rs_rank": "not-a-float",
    }

    for cls in STRATEGY_CLASSES:
        strat = cls()
        sig_rich = strat.evaluate("NVDA", bars, context=rich_ctx)
        sig_bad = strat.evaluate("NVDA", bars, context=malformed_ctx)
        assert sig_rich.strategy_id == strat.strategy_id
        assert sig_rich.action in {SignalAction.BUY, SignalAction.SELL, SignalAction.HOLD}
        assert 0.0 <= sig_rich.confidence <= 1.0
        assert sig_bad.action in {SignalAction.BUY, SignalAction.SELL, SignalAction.HOLD}
        assert 0.0 <= sig_bad.confidence <= 1.0


def test_mtf_swing_sl_anchoring_and_noise_bounds():
    # BUY setup: MomentumBreakout emits BUY on strong uptrend
    up_bars = _make_bars("NVDA", count=70, start_price=100.0, drift=0.010, last_vol_mult=1.6)
    mom = MomentumBreakoutStrategy()
    base_buy = mom.evaluate("NVDA", up_bars, context=None)
    assert base_buy.action == SignalAction.BUY
    assert base_buy.stop_loss is not None
    est_atr = (base_buy.price - base_buy.stop_loss) / 2.3

    # 1) Valid HTF swing low ~2.6 ATR below entry anchors SL structurally outside noise
    htf_valid_buy = _make_htf_bars_with_pivots(
        "NVDA",
        base_buy.price,
        est_atr,
        swing_low_price=round(base_buy.price - 2.6 * est_atr, 4),
    )
    anchored_buy = mom.evaluate("NVDA", up_bars, context={"htf_bars": htf_valid_buy, "htf_timeframe": "4h"})
    assert anchored_buy.stop_loss is not None
    assert anchored_buy.metadata.get("mtf_sl_adjusted") is True
    assert anchored_buy.stop_loss != base_buy.stop_loss
    risk_anchored = anchored_buy.price - anchored_buy.stop_loss
    assert risk_anchored >= 1.45 * est_atr - 1e-3
    assert risk_anchored <= min(4.5 * est_atr, anchored_buy.price * 0.12) + 1e-3
    assert anchored_buy.take_profit is not None
    assert (anchored_buy.take_profit - anchored_buy.price) >= risk_anchored * 1.54

    # 2) Noise swing (0.3 ATR) and excessive swing (7.5 ATR) must be rejected -> keep base SL
    htf_noise = _make_htf_bars_with_pivots(
        "NVDA",
        base_buy.price,
        est_atr,
        swing_low_price=round(base_buy.price - 0.3 * est_atr, 4),
    )
    noise_sig = mom.evaluate("NVDA", up_bars, context={"htf_bars": htf_noise, "htf_timeframe": "4h"})
    assert noise_sig.stop_loss == base_buy.stop_loss
    assert not noise_sig.metadata.get("mtf_sl_adjusted")

    htf_too_far = _make_htf_bars_with_pivots(
        "NVDA",
        base_buy.price,
        est_atr,
        swing_low_price=round(base_buy.price - 7.5 * est_atr, 4),
    )
    far_sig = mom.evaluate("NVDA", up_bars, context={"htf_bars": htf_too_far, "htf_timeframe": "4h"})
    assert far_sig.stop_loss == base_buy.stop_loss
    assert not far_sig.metadata.get("mtf_sl_adjusted")

    # SELL setup: DualEMAMACD emits SELL on strong downtrend and anchors above HTF swing high
    dn_bars = _make_bars("NVDA", count=70, start_price=200.0, drift=-0.010, last_vol_mult=1.6)
    dema = DualEMAMACDTrendStrategy()
    base_sell = dema.evaluate("NVDA", dn_bars, context=None)
    assert base_sell.action == SignalAction.SELL
    assert base_sell.stop_loss is not None
    est_atr_s = (base_sell.stop_loss - base_sell.price) / 2.3

    htf_valid_sell = _make_htf_bars_with_pivots(
        "NVDA",
        base_sell.price,
        est_atr_s,
        swing_high_price=round(base_sell.price + 2.7 * est_atr_s, 4),
    )
    anchored_sell = dema.evaluate("NVDA", dn_bars, context={"htf_bars": htf_valid_sell, "htf_timeframe": "4h"})
    assert anchored_sell.metadata.get("mtf_sl_adjusted") is True
    assert anchored_sell.stop_loss is not None and anchored_sell.stop_loss > anchored_sell.price
    assert anchored_sell.stop_loss != base_sell.stop_loss


def test_mtf_breakout_zone_conflict_and_macro_rs_confidence_ordering():
    up_bars = _make_bars("NVDA", count=70, start_price=100.0, drift=0.010, last_vol_mult=1.6)
    mom = MomentumBreakoutStrategy()
    base_sig = mom.evaluate("NVDA", up_bars, context=None)
    assert base_sig.action == SignalAction.BUY
    assert base_sig.stop_loss is not None
    est_atr = (base_sig.price - base_sig.stop_loss) / 2.3

    # Breakout straight into nearby HTF supply zone (+0.25 ATR above price) -> attenuated + htf_zone_conflict metadata
    htf_supply = _make_htf_bars_with_pivots(
        "NVDA",
        base_sig.price,
        est_atr,
        supply_zone_price=round(base_sig.price + 0.25 * est_atr, 4),
    )
    conflict_sig = mom.evaluate(
        "NVDA",
        up_bars,
        context={"htf_bars": htf_supply, "htf_timeframe": "4h"},
    )
    assert conflict_sig.action == SignalAction.BUY
    assert conflict_sig.metadata.get("htf_zone_conflict") is True
    assert conflict_sig.metadata.get("nearest_htf_resistance") is not None
    assert conflict_sig.metadata.get("htf_zone_distance_atr") is not None
    assert conflict_sig.confidence < base_sig.confidence
    assert "into HTF supply" in conflict_sig.reason

    # Aligned HTF + bullish macro + RS leader > baseline > opposing HTF + hostile high-vol macro + RS laggard
    clean_htf = _make_htf_bars_with_pivots("NVDA", base_sig.price, est_atr)
    aligned_leader = mom.evaluate(
        "NVDA",
        up_bars,
        context={
            "htf_bars": clean_htf,
            "htf_timeframe": "4h",
            "htf_trend": "bullish",
            "macro_regime": {"bias": "bullish", "vol_regime": "normal", "breadth_pct": 75.0, "anchor_adx": 28.0},
            "rs_rank": 0.94,
        },
    )
    hostile_laggard = mom.evaluate(
        "NVDA",
        up_bars,
        context={
            "htf_bars": clean_htf,
            "htf_timeframe": "4h",
            "htf_trend": "bearish",
            "macro_regime": {"bias": "bearish", "vol_regime": "high_vol", "breadth_pct": 22.0, "anchor_adx": 30.0},
            "rs_rank": 0.12,
        },
    )
    assert aligned_leader.action == SignalAction.BUY
    assert hostile_laggard.action == SignalAction.BUY  # Attenuated, not suppressed to HOLD
    assert aligned_leader.confidence > base_sig.confidence > hostile_laggard.confidence
    assert hostile_laggard.confidence >= 0.25

    # Non-breakout strategy (VWAPMicrostructure) ignores breakout zone penalty while honoring macro/HTF/RS ordering
    vwap = VWAPMicrostructureStrategy()
    vwap_base = vwap.evaluate("NVDA", up_bars, context=None)
    assert vwap_base.action == SignalAction.BUY
    vwap_supply = vwap.evaluate("NVDA", up_bars, context={"htf_bars": htf_supply, "htf_timeframe": "4h"})
    assert not vwap_supply.metadata.get("htf_zone_conflict")
    vwap_leader = vwap.evaluate(
        "NVDA",
        up_bars,
        context={"htf_trend": "bullish", "macro_regime": {"bias": "bullish"}, "rs_rank": 0.90},
    )
    vwap_laggard = vwap.evaluate(
        "NVDA",
        up_bars,
        context={"htf_trend": "bearish", "macro_regime": {"bias": "bearish", "vol_regime": "high_vol"}, "rs_rank": 0.15},
    )
    assert vwap_leader.confidence > vwap_base.confidence > vwap_laggard.confidence


# ==============================================================================
# 3. AuthManager, FastAPI Auth Middleware, WS 4401, Vault Reload & $1K Defaults
# ==============================================================================


def test_auth_manager_disabled_lockout_tokens_and_cookie_rotation():
    # Disabled by default when credentials are blank
    auth_off = AuthManager(Settings(auth_password="", auth_token=""))
    assert auth_off.enabled is False
    assert auth_off.password_configured is False
    assert auth_off.token_configured is False
    assert auth_off.is_authenticated() is True
    assert auth_off.issue_session_cookie() == ""

    # Enabled with password + token
    auth = AuthManager(password="correct-horse-battery", token="tok-api-999", max_failed_attempts=5, lockout_seconds=60.0)
    assert auth.enabled is True
    assert auth.password_configured is True
    assert auth.token_configured is True

    # Token verification
    assert auth.verify_token("tok-api-999") is True
    assert auth.verify_token("tok-api-998") is False
    assert auth.verify_token("") is False

    # Valid login resets failure streak before reaching 5 attempts
    ip1 = "192.168.1.50"
    for _ in range(4):
        ok, msg = auth.verify_password("wrong", client_ip=ip1)
        assert ok is False
        assert "remaining" in msg
        assert auth.is_locked_out(ip1) is False

    ok_good, err_good = auth.verify_password("correct-horse-battery", client_ip=ip1)
    assert ok_good is True and err_good == ""
    assert auth.is_locked_out(ip1) is False

    # 5 consecutive failures lock out only ip1
    for attempt in range(5):
        ok, _ = auth.verify_password("bad", client_ip=ip1)
        assert ok is False
        if attempt < 4:
            assert auth.is_locked_out(ip1) is False
    assert auth.is_locked_out(ip1) is True
    assert auth.lockout_remaining_seconds(ip1) > 0.0

    # Even correct password is blocked while ip1 is locked out; ip2 remains unaffected
    ok_locked, msg_locked = auth.verify_password("correct-horse-battery", client_ip=ip1)
    assert ok_locked is False
    assert "locked out" in msg_locked.lower() or "too many" in msg_locked.lower()
    ok_other, _ = auth.verify_password("correct-horse-battery", client_ip="192.168.1.99")
    assert ok_other is True

    # Signed session cookie verification, expiry check, and invalidation on credential rotation
    cookie = auth.issue_session_cookie()
    assert cookie and auth.verify_session_cookie(cookie) is True
    assert auth.verify_session_cookie(cookie + "x") is False
    expired_cookie = auth.issue_session_cookie(ttl_seconds=-5.0)
    assert auth.verify_session_cookie(expired_cookie) is False

    auth.configure(password="rotated-password", token="tok-api-999")
    assert auth.verify_session_cookie(cookie) is False
    new_cookie = auth.issue_session_cookie()
    assert auth.verify_session_cookie(new_cookie) is True


def test_fastapi_auth_middleware_cookies_tokens_lockout_and_ws_4401(tmp_path: Path):
    data_dir = tmp_path / "auth_api"
    wh_secret = "tv-webhook-secret-xyz"
    cfg = Settings(
        data_dir=str(data_dir),
        db_path=str(data_dir / "auth.db"),
        headless=False,
        autonomous=False,
        market_data_mode="simulated",
        webhook_secret=wh_secret,
        auth_password="op-login-pass",
        auth_token="op-bearer-tok",
    )
    app = create_app(settings=cfg, autostart_loop=False)

    with TestClient(app) as tc:
        # 1) Exempt endpoints work without credentials
        assert tc.get("/api/health").status_code == 200

        st_unauth = tc.get("/api/auth/status")
        assert st_unauth.status_code == 200
        assert st_unauth.json() == {
            "enabled": True,
            "password_configured": True,
            "token_configured": True,
            "authenticated": False,
        }

        wh_payload = json.dumps({"symbol": "SPY", "action": "buy", "qty": 1, "alert_id": "auth-exempt-1"}).encode("utf-8")
        wh_sig = hmac.new(wh_secret.encode("utf-8"), wh_payload, hashlib.sha256).hexdigest()
        r_wh = tc.post(
            "/api/webhooks/tradingview",
            content=wh_payload,
            headers={"Content-Type": "application/json", "X-Meridian-Signature": wh_sig},
        )
        assert r_wh.status_code == 200

        # OPTIONS preflight passes auth middleware with CORS headers
        r_opt = tc.options(
            "/api/status",
            headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "GET"},
        )
        assert r_opt.status_code in {200, 204}

        # 2) Protected /api/* returns 401 while preserving CORS headers
        r_401 = tc.get("/api/status", headers={"Origin": "http://localhost:5173"})
        assert r_401.status_code == 401
        assert r_401.headers.get("access-control-allow-origin") in {"http://localhost:5173", "*"}
        assert r_401.headers.get("access-control-allow-credentials") == "true"

        # 3) Bearer header & ?token= query authentication
        r_bearer = tc.get("/api/status", headers={"Authorization": "Bearer op-bearer-tok"})
        assert r_bearer.status_code == 200
        r_query = tc.get("/api/status?token=op-bearer-tok")
        assert r_query.status_code == 200
        assert tc.get("/api/auth/status", headers={"Authorization": "Bearer op-bearer-tok"}).json()["authenticated"] is True

        # 4) WebSocket /ws rejects unauthenticated client with code 4401 and accepts authenticated client
        with pytest.raises(WebSocketDisconnect) as ws_exc:
            with tc.websocket_connect("/ws") as ws:
                ws.receive_json()
        assert ws_exc.value.code == 4401

        with tc.websocket_connect("/ws?token=op-bearer-tok") as ws_ok:
            snap = ws_ok.receive_json()
            assert snap["type"] == "snapshot"
            assert "account" in snap

        # 5) Cookie login flow + HttpOnly cookie + logout clearing cookie + 429 IP lockout
        assert tc.post("/api/auth/login", json={"password": "wrong"}).status_code == 401
        r_login = tc.post("/api/auth/login", json={"password": "op-login-pass"})
        assert r_login.status_code == 200
        assert r_login.json() == {"authenticated": True, "enabled": True}
        set_cookie_hdr = r_login.headers.get("set-cookie", "")
        assert SESSION_COOKIE_NAME in set_cookie_hdr
        assert "httponly" in set_cookie_hdr.lower()

        assert tc.get("/api/status").status_code == 200
        assert tc.get("/api/auth/status").json()["authenticated"] is True
        with tc.websocket_connect("/ws") as ws_cookie:
            assert ws_cookie.receive_json()["type"] == "snapshot"

        r_logout = tc.post("/api/auth/logout")
        assert r_logout.status_code == 200
        assert r_logout.json() == {"authenticated": False, "enabled": True}
        assert tc.get("/api/status").status_code == 401

        # 5 bad attempts trigger 429 lockout
        for i in range(4):
            assert tc.post("/api/auth/login", json={"password": f"bad-{i}"}).status_code == 401
        r_429 = tc.post("/api/auth/login", json={"password": "bad-5"})
        assert r_429.status_code == 429
        assert tc.post("/api/auth/login", json={"password": "op-login-pass"}).status_code == 429


def test_vault_live_auth_reload_and_small_capital_docker_defaults(tmp_path: Path):
    data_dir = tmp_path / "vault_auth"
    cfg = Settings(
        data_dir=str(data_dir),
        db_path=str(data_dir / "vault.db"),
        headless=False,
        autonomous=False,
        market_data_mode="simulated",
        auth_password="",
        auth_token="",
    )
    app = create_app(settings=cfg, autostart_loop=False)

    with TestClient(app) as tc:
        assert tc.get("/api/auth/status").json()["enabled"] is False
        assert tc.get("/api/status").status_code == 200

        # Dynamically enable operator auth via encrypted Settings Vault -> reload_from_vault takes effect immediately
        r_put = tc.put(
            "/api/settings",
            json={
                "updates": [
                    {"key": "MERIDIAN_AUTH_PASSWORD", "value": "vault-pass-123"},
                    {"key": "MERIDIAN_AUTH_TOKEN", "value": "vault-tok-456"},
                ]
            },
        )
        assert r_put.status_code == 200
        vars_by_key = {v["key"]: v for v in r_put.json()["variables"]}
        assert vars_by_key["MERIDIAN_AUTH_PASSWORD"]["value"].startswith("••••")
        assert vars_by_key["MERIDIAN_AUTH_TOKEN"]["value"].startswith("••••")

        assert tc.get("/api/auth/status").json()["enabled"] is True
        assert tc.get("/api/status").status_code == 401
        with pytest.raises(WebSocketDisconnect) as ws_exc:
            with tc.websocket_connect("/ws") as ws:
                ws.receive_json()
        assert ws_exc.value.code == 4401

        # Authenticated via Bearer token, remove vault overrides -> auth disables live again
        hdr = {"Authorization": "Bearer vault-tok-456"}
        assert tc.get("/api/status", headers=hdr).status_code == 200
        assert tc.delete("/api/settings/MERIDIAN_AUTH_PASSWORD", headers=hdr).status_code == 200
        assert tc.delete("/api/settings/MERIDIAN_AUTH_TOKEN", headers=hdr).status_code == 200

        assert tc.get("/api/auth/status").json()["enabled"] is False
        assert tc.get("/api/status").status_code == 200

    # Verify secrets.py registrations, Settings.from_env defaults, and Docker/.env $1K defaults
    assert "MERIDIAN_AUTH_PASSWORD" in KNOWN_SPEC_MAP
    assert "MERIDIAN_AUTH_TOKEN" in KNOWN_SPEC_MAP
    assert KNOWN_SPEC_MAP["MERIDIAN_AUTH_PASSWORD"].is_secret is True
    assert KNOWN_SPEC_MAP["MERIDIAN_AUTH_TOKEN"].is_secret is True
    assert KNOWN_SPEC_MAP["MERIDIAN_INITIAL_CAPITAL"].default == "1000.0"

    empty_env_cfg = Settings.from_env(lambda _key, default=None: default)
    assert empty_env_cfg.initial_capital == 1000.0
    assert empty_env_cfg.market_data_mode == "live"
    assert empty_env_cfg.auth_password == ""
    assert empty_env_cfg.auth_token == ""

    for fname in ("docker-compose.yml", "docker-compose.prod.yml"):
        compose = yaml.safe_load((REPO_ROOT / fname).read_text(encoding="utf-8"))
        for svc_name in ("meridian", "meridian-headless"):
            env = compose["services"][svc_name]["environment"]
            assert env["MERIDIAN_INITIAL_CAPITAL"] == "${MERIDIAN_INITIAL_CAPITAL:-1000.0}"
            assert env["MERIDIAN_MARKET_DATA_MODE"] == "${MERIDIAN_MARKET_DATA_MODE:-live}"
            assert "MERIDIAN_AUTH_PASSWORD" in env
            assert "MERIDIAN_AUTH_TOKEN" in env

    env_text = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    env_lines = {
        line.split("=", 1)[0].strip(): line.split("=", 1)[1].strip()
        for line in env_text.splitlines()
        if line.strip() and not line.strip().startswith("#") and "=" in line
    }
    assert env_lines["MERIDIAN_INITIAL_CAPITAL"] == "1000.0"
    assert env_lines["MERIDIAN_MARKET_DATA_MODE"] == "live"
    assert "MERIDIAN_AUTH_PASSWORD" in env_lines
    assert "MERIDIAN_AUTH_TOKEN" in env_lines


# ==============================================================================
# 4. Watchlist Batch Walk-Forward Benchmark
# ==============================================================================


def test_walk_forward_batch_benchmark_skip_isolate_floor_and_persistence(tmp_path: Path, monkeypatch):
    db = Database(tmp_path / "wf_batch.db")
    try:
        reg = StrategyRegistry(db=db)
        lab = WalkForwardLab(registry=reg, db=db, settings=Settings(initial_capital=1_000.0))

        # 1) Real Walk-Forward execution across multi-symbol bars + <120-bar skip + error isolation
        bars_by_symbol = {
            "SPY": _make_bars("SPY", count=150, start_price=500.0, drift=0.004),
            "QQQ": _make_bars("QQQ", count=150, start_price=420.0, drift=0.003),
            "TINY": _make_bars("TINY", count=80, start_price=50.0, drift=0.002),
        }
        orig_run_wf = lab.run_walk_forward

        def _run_with_isolated_error(strategy_id: str, symbol: str, *args, **kwargs):
            if strategy_id == "vwap_microstructure" and symbol == "QQQ":
                raise RuntimeError("Simulated per-pair walk-forward error")
            return orig_run_wf(strategy_id, symbol, *args, **kwargs)

        monkeypatch.setattr(lab, "run_walk_forward", _run_with_isolated_error)

        report_real = lab.run_batch_benchmark(
            symbols=["SPY", "QQQ", "TINY"],
            strategy_ids=["momentum_breakout", "vwap_microstructure"],
            bars_by_symbol=bars_by_symbol,
            n_folds=2,
            bars_limit=150,
            min_bars=120,
            auto_prune=False,
        )
        assert report_real["symbols_tested"] == ["SPY", "QQQ"]
        assert report_real["symbols_skipped"] == ["TINY"]
        assert report_real["skipped_symbols"][0]["bar_count"] == 80
        assert report_real["skipped_symbols"][0]["required_bars"] == 120
        assert report_real["pairs_succeeded"] == 3  # (mom, SPY), (mom, QQQ), (vwap, SPY)
        assert report_real["pairs_failed"] == 1
        assert report_real["failures"][0]["strategy_id"] == "vwap_microstructure"
        assert report_real["failures"][0]["symbol"] == "QQQ"
        assert report_real["persisted"] is True
        assert lab.get_last_benchmark() == report_real
        assert db.get_state("last_wf_benchmark") == report_real

        # 2) Leaderboard ranking, verdicts (keep/watch/prune), and >= 2 enabled safety floor when auto_prune=True
        # Leave only 4 strategies enabled so auto_prune must disable worst 2 and block the remaining prune candidates at floor=2
        all_ids = [s.strategy_id for s in reg.list_strategies()]
        keep_enabled = {
            "momentum_breakout",
            "dual_ema_macd_trend",
            "mean_reversion_zscore",
            "rsi2_trend_pullback",
        }
        for sid in all_ids:
            reg.toggle(sid, enabled=(sid in keep_enabled))

        def _fake_wf(strategy_id: str, symbol: str, bars: list[Bar], **kwargs) -> WalkForwardResult:
            fold = WalkForwardFoldResult(
                fold=1,
                train_start_idx=0,
                train_end_idx=80,
                test_start_idx=82,
                test_end_idx=140,
                best_params={},
                is_sharpe=0.5,
                is_return_pct=2.0,
                oos_sharpe=1.0,
                oos_sortino=1.2,
                oos_return_pct=4.0,
                oos_max_drawdown_pct=5.0,
                oos_win_rate=0.60,
                oos_profit_factor=1.8,
                oos_trade_count=6,
            )
            if strategy_id == "momentum_breakout":
                sharpe, ret, wr, pf, dd, passes = 2.2, 12.0, 0.68, 2.5, 4.0, True
            elif strategy_id == "dual_ema_macd_trend":
                sharpe, ret, wr, pf, dd, passes = -0.8, -6.0, 0.25, 0.5, 18.0, False
            elif strategy_id == "mean_reversion_zscore":
                sharpe, ret, wr, pf, dd, passes = -1.4, -11.0, 0.20, 0.35, 28.0, False
            else:
                sharpe, ret, wr, pf, dd, passes = -1.9, -15.0, 0.15, 0.25, 31.0, False

            return WalkForwardResult(
                run_id=f"wf-mock-{strategy_id}-{symbol}",
                strategy_id=strategy_id,
                symbol=symbol,
                n_folds=2,
                train_ratio=0.7,
                embargo_bars=2,
                folds=[fold],
                recommended_params={},
                baseline_oos_sharpe=0.0,
                baseline_oos_return_pct=0.0,
                oos_sharpe=sharpe,
                oos_sortino=sharpe * 1.1,
                oos_return_pct=ret,
                oos_max_drawdown_pct=dd,
                oos_win_rate=wr,
                oos_profit_factor=pf,
                oos_trade_count=8,
                wfe=0.8 if passes else -0.5,
                profitable_folds=2 if passes else 0,
                passes_gate=passes,
                gate_reasons=["ok" if passes else "failed"],
                promoted=False,
                created_at=datetime.now(timezone.utc).isoformat(),
            )

        monkeypatch.setattr(lab, "run_walk_forward", _fake_wf)

        rep_prune = lab.run_batch_benchmark(
            symbols=["SPY", "QQQ"],
            strategy_ids=sorted(keep_enabled),
            bars_by_symbol=bars_by_symbol,
            n_folds=2,
            auto_prune=True,
        )
        lb = rep_prune["leaderboard"]
        assert [r["rank"] for r in lb] == [1, 2, 3, 4]
        assert lb[0]["strategy_id"] == "momentum_breakout"
        assert lb[0]["verdict"] == "keep"
        assert lb[-1]["verdict"] == "prune"

        # 3 strategies had verdict=="prune", 4 total were enabled -> worst 2 pruned, 2 remain enabled (safety floor = 2)
        assert rep_prune["safety_floor_min_enabled"] == 2
        assert rep_prune["enabled_count_after"] == 2
        assert len(rep_prune["pruned_strategies"]) == 2
        assert set(rep_prune["pruned_strategies"]) == {"rsi2_trend_pullback", "mean_reversion_zscore"}
        blocked_rows = [r for r in lb if r["prune_blocked_by_floor"]]
        assert len(blocked_rows) == 1
        assert blocked_rows[0]["strategy_id"] == "dual_ema_macd_trend"
    finally:
        db.close()


def test_engine_and_api_watchlist_benchmark_end_to_end(tmp_path: Path):
    data_dir = tmp_path / "bench_api"
    cfg = Settings(
        data_dir=str(data_dir),
        db_path=str(data_dir / "bench.db"),
        headless=False,
        autonomous=False,
        market_data_mode="simulated",
        initial_capital=1_000.0,
    )
    app = create_app(settings=cfg, autostart_loop=False)

    with TestClient(app) as tc:
        engine: MeridianEngine = app.state.engine

        # Empty state before any benchmark run
        assert engine.get_latest_benchmark() is None
        r_empty = tc.get("/api/lab/benchmark/latest")
        assert r_empty.status_code == 200
        assert r_empty.json()["available"] is False
        assert r_empty.json()["leaderboard"] == []

        # POST /api/lab/benchmark executes end-to-end through MeridianEngine.run_watchlist_benchmark
        r_post = tc.post(
            "/api/lab/benchmark",
            json={
                "symbols": ["SPY", "QQQ"],
                "strategy_ids": ["momentum_breakout", "vwap_microstructure"],
                "timeframe": "1h",
                "bars_limit": 160,
                "n_folds": 2,
                "auto_prune": False,
            },
        )
        assert r_post.status_code == 200
        body = r_post.json()
        assert body["available"] is True
        assert body["symbols_tested"] == ["SPY", "QQQ"]
        assert body["strategies_tested_count"] == 2
        assert body["pairs_succeeded"] == 4
        assert body["persisted"] is True
        assert len(body["leaderboard"]) == 2

        # GET /api/lab/benchmark/latest and engine.get_latest_benchmark() reflect persisted report
        r_latest = tc.get("/api/lab/benchmark/latest")
        assert r_latest.status_code == 200
        latest_body = r_latest.json()
        assert latest_body["available"] is True
        assert latest_body["benchmark_id"] == body["benchmark_id"]

        eng_latest = engine.get_latest_benchmark()
        assert eng_latest is not None
        assert eng_latest["benchmark_id"] == body["benchmark_id"]

        # Direct engine.run_watchlist_benchmark call updates persisted latest report
        direct_report = asyncio.run(
            engine.run_watchlist_benchmark(
                symbols=["SPY"],
                strategy_ids=["momentum_breakout"],
                timeframe="1h",
                bars_limit=160,
                n_folds=2,
                auto_prune=False,
            )
        )
        assert direct_report["symbols_tested"] == ["SPY"]
        assert direct_report["pairs_succeeded"] == 1
        assert engine.get_latest_benchmark()["benchmark_id"] == direct_report["benchmark_id"]
        assert tc.get("/api/lab/benchmark/latest").json()["benchmark_id"] == direct_report["benchmark_id"]
