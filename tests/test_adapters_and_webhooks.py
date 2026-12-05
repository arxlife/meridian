"""Tests for all 7 broker adapters, Kraken/NinjaTrader helpers, and TradingView webhooks."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from pathlib import Path

import pytest

from meridian.adapters.kraken import build_kraken_signature, normalize_kraken_pair
from meridian.adapters.ninjatrader import format_oif_command
from meridian.adapters.registry import AdapterRegistry
from meridian.config import Settings
from meridian.db import Database
from meridian.market_data import MarketDataHub
from meridian.models import AssetClass, OrderRequest, OrderSide, OrderStatus, OrderType


@pytest.mark.asyncio
async def test_paper_adapter_full_lifecycle(tmp_path: Path):
    db = Database(tmp_path / "paper.db")
    try:
        hub = MarketDataHub()
        settings = Settings(initial_capital=100_000.0, paper_slippage_bps=0.0, paper_commission_bps=0.0)
        reg = AdapterRegistry(settings, hub, db)

        adapters = reg.list_adapters()
        assert len(adapters) == 7
        assert {a["adapter_id"] for a in adapters} == {
            "paper",
            "alpaca",
            "kraken",
            "ibkr",
            "tradovate",
            "ninjatrader",
            "tastytrade",
        }

        paper = reg.paper
        hub.set_synthetic_price("SPY", 500.0)

        # Market buy 10 SPY @ 500
        ord1 = await paper.place_order(OrderRequest(symbol="SPY", side=OrderSide.BUY, qty=10, order_type=OrderType.MARKET))
        assert ord1.status == OrderStatus.FILLED
        assert ord1.avg_fill_price == pytest.approx(500.0, abs=0.5)

        positions = await paper.get_positions()
        assert len(positions) == 1
        assert positions[0].qty == 10

        # Price moves to 520 -> unrealized PnL ~ +200
        hub.set_synthetic_price("SPY", 520.0)
        acct = await paper.get_account()
        assert acct.unrealized_pnl > 190.0

        # Limit buy order below market remains NEW until triggered
        lim = await paper.place_order(
            OrderRequest(symbol="AAPL", side=OrderSide.BUY, qty=5, order_type=OrderType.LIMIT, limit_price=150.0)
        )
        assert lim.status == OrderStatus.NEW
        canceled = await paper.cancel_order(lim.order_id)
        assert canceled.status == OrderStatus.CANCELED

        # Close SPY position -> realized PnL credited
        closed = await paper.close_position("SPY")
        assert closed is not None and closed.status == OrderStatus.FILLED
        assert len(await paper.get_positions()) == 0
        acct_after = await paper.get_account()
        assert acct_after.realized_pnl > 190.0
    finally:
        db.close()


def test_kraken_signature_and_ninjatrader_oif():
    secret = base64.b64encode(b"super-secret-kraken-key").decode("utf-8")
    sig = build_kraken_signature("/0/private/Balance", {"nonce": "1700000000000"}, secret)
    assert isinstance(sig, str) and len(sig) > 20
    assert normalize_kraken_pair("BTC-USD") == "XXBTZUSD"

    req = OrderRequest(
        symbol="ES",
        side=OrderSide.BUY,
        qty=2,
        order_type=OrderType.LIMIT,
        limit_price=6040.25,
        asset_class=AssetClass.FUTURES,
        strategy_id="momentum_breakout",
    )
    oif = format_oif_command(req, account="Sim101", order_id="ORD-1")
    assert oif.startswith("PLACE;Sim101;ES;BUY;2;LIMIT;6040.2500;;DAY;;ORD-1;momentum_breakout;")


def test_tradingview_webhook_auth_dedupe_and_routing(client):
    payload = {
        "symbol": "SPY",
        "action": "buy",
        "qty": 4,
        "alert_id": "tv-alert-100",
        "comment": "Breakout",
    }
    raw = json.dumps(payload).encode("utf-8")

    # Missing signature/passphrase -> 401
    r_unauth = client.post("/api/webhooks/tradingview", content=raw, headers={"Content-Type": "application/json"})
    assert r_unauth.status_code == 401

    # Valid HMAC signature -> 200 & executes order
    sig = hmac.new(b"meridian-test-secret", raw, hashlib.sha256).hexdigest()
    r_ok = client.post(
        "/api/webhooks/tradingview",
        content=raw,
        headers={"Content-Type": "application/json", "X-Meridian-Signature": f"sha256={sig}"},
    )
    assert r_ok.status_code == 200
    body = r_ok.json()
    assert body["status"] == "executed"
    assert body["order"]["symbol"] == "SPY"
    assert body["order"]["qty"] == 4.0

    # Replay duplicate -> 409
    r_dup = client.post(
        "/api/webhooks/tradingview",
        content=raw,
        headers={"Content-Type": "application/json", "X-Meridian-Signature": sig},
    )
    assert r_dup.status_code == 409

    # Passphrase auth close -> closes position
    close_payload = {
        "symbol": "SPY",
        "action": "close",
        "alert_id": "tv-alert-101",
        "passphrase": "meridian-test-secret",
    }
    r_close = client.post("/api/webhooks/tradingview", json=close_payload)
    assert r_close.status_code == 200
    assert r_close.json()["status"] == "closed"
