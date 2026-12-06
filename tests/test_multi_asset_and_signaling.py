"""Comprehensive offline tests for multi-asset readiness (Crypto, Futures, Options), regulatory compliance, live broker stop sync, Real-Time Signaling Engine, and Historical Trade Timeline."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Optional

import httpx
import pytest
from fastapi.testclient import TestClient

from meridian.adapters.base import BrokerAdapter
from meridian.adapters.ibkr import IBKRAdapter
from meridian.adapters.kraken import KrakenAdapter
from meridian.adapters.tastytrade import TastyTradeAdapter
from meridian.adapters.tradovate import TradovateAdapter
from meridian.config import Settings
from meridian.db import Database
from meridian.engine import MeridianEngine
from meridian.models import (
    AccountSnapshot,
    AssetClass,
    Fill,
    Order,
    OrderRequest,
    OrderSide,
    OrderStatus,
    OrderType,
    Position,
)
from meridian.options_service import fetch_live_option_chain, select_option_trade
from meridian.risk.asset_rules import (
    build_occ_symbol,
    cme_session_status,
    estimate_commission,
    is_occ_option_symbol,
    parse_occ_symbol,
    resolve_futures_contract,
    round_price_for_asset,
    validate_min_order_qty,
)
from meridian.risk.compliance import ComplianceGuard
from meridian.risk.manager import RiskManager


class _FakeHttpxResponse:
    def __init__(self, payload: Any, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise httpx.HTTPStatusError("err", request=None, response=None)  # type: ignore[arg-type]

    def json(self) -> Any:
        return self._payload


def _patch_fake_httpx(monkeypatch: pytest.MonkeyPatch, calls: list[tuple[str, str, dict[str, Any]]], responder):
    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb) -> None:
            return None

        async def get(self, url: str, **kwargs):
            calls.append(("GET", url, kwargs))
            return responder("GET", url, kwargs)

        async def post(self, url: str, **kwargs):
            calls.append(("POST", url, kwargs))
            return responder("POST", url, kwargs)

        async def delete(self, url: str, **kwargs):
            calls.append(("DELETE", url, kwargs))
            return responder("DELETE", url, kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)


def _env_map(values: dict[str, str]):
    return lambda k, default="": values.get(k, default)


# ---------------------------------------------------------------------------
# 1. Crypto Readiness & Kraken Adapter
# ---------------------------------------------------------------------------


def test_crypto_spot_short_block_fees_lot_rules_and_kraken_adapter(monkeypatch: pytest.MonkeyPatch, client: TestClient):
    # Spot short on BTC-USD must be blocked with 400 when no long position exists
    short_resp = client.post("/api/orders", json={"symbol": "BTC-USD", "side": "sell", "qty": 0.01})
    assert short_resp.status_code == 400
    assert "shorting disabled" in short_resp.json()["detail"].lower()

    # Buying and closing long spot BTC-USD succeeds
    buy_resp = client.post("/api/orders", json={"symbol": "BTC-USD", "side": "buy", "qty": 0.01})
    assert buy_resp.status_code == 200
    sell_resp = client.post("/api/orders", json={"symbol": "BTC-USD", "side": "sell", "qty": 0.01})
    assert sell_resp.status_code == 200

    # Fees: maker 16 bps / taker 26 bps when commission enabled; 0.0 when base_bps == 0
    assert estimate_commission("BTC-USD", AssetClass.CRYPTO, 1.0, 90_000.0, 1.0, base_bps=3.0, is_maker=True) == 144.0
    assert estimate_commission("BTC-USD", AssetClass.CRYPTO, 1.0, 90_000.0, 1.0, base_bps=3.0, is_maker=False) == 234.0
    assert estimate_commission("BTC-USD", AssetClass.CRYPTO, 1.0, 90_000.0, 1.0, base_bps=0.0, is_maker=False) == 0.0

    ok_dust, _ = validate_min_order_qty("BTC-USD", AssetClass.CRYPTO, 0.00001)
    ok_valid, _ = validate_min_order_qty("BTC-USD", AssetClass.CRYPTO, 0.0005)
    assert ok_dust is False
    assert ok_valid is True

    # KrakenAdapter payload & mocked private API sync
    fake_mkt = SimpleNamespace(
        get_quote=lambda sym: SimpleNamespace(last=90_000.0) if sym == "BTC-USD" else SimpleNamespace(last=3_000.0)
    )
    krk = KrakenAdapter(
        getenv=_env_map({"KRAKEN_API_KEY": "k-key", "KRAKEN_API_SECRET": "c2VjcmV0a2V5MTIzNDU2Nzg5MA=="}),
        market_data=fake_mkt,
    )
    payload = krk.build_order_payload(
        OrderRequest(
            symbol="BTC-USD",
            side=OrderSide.BUY,
            qty=0.005,
            order_type=OrderType.LIMIT,
            limit_price=89_500.14,
            stop_loss=87_123.49,
            asset_class=AssetClass.CRYPTO,
            meta={"post_only": True},
        )
    )
    assert payload["pair"] == "XXBTZUSD" or payload["pair"] == "XBTUSD"
    assert payload["oflags"] == "post"
    assert payload["close[ordertype]"] == "stop-loss"
    assert payload["close[price]"] == "87123.5"

    calls: list[tuple[str, str, dict[str, Any]]] = []

    def responder(method: str, url: str, kwargs: dict[str, Any]):
        if url.endswith("/0/private/Balance"):
            return _FakeHttpxResponse({"error": [], "result": {"ZUSD": "400.0", "XXBT": "0.01"}})
        if url.endswith("/0/private/TradeBalance"):
            return _FakeHttpxResponse({"error": [], "result": {"eb": "1300.0", "n": "12.5", "mf": "400.0"}})
        if url.endswith("/0/private/OpenPositions"):
            return _FakeHttpxResponse({"error": [], "result": {}})
        if url.endswith("/0/private/OpenOrders"):
            return _FakeHttpxResponse(
                {
                    "error": [],
                    "result": {
                        "open": {
                            "O-SL-1": {
                                "status": "open",
                                "vol": "0.01",
                                "vol_exec": "0",
                                "descr": {"pair": "XXBTZUSD", "type": "sell", "ordertype": "stop-loss", "price": "87000"},
                            }
                        }
                    },
                }
            )
        if url.endswith("/0/private/CancelOrder"):
            return _FakeHttpxResponse({"error": [], "result": {"count": 1}})
        if url.endswith("/0/private/AddOrder"):
            return _FakeHttpxResponse({"error": [], "result": {"txid": ["O-SL-NEW"]}})
        return _FakeHttpxResponse({"error": [], "result": {}})

    _patch_fake_httpx(monkeypatch, calls, responder)

    async def _run_krk():
        acct = await krk.get_account()
        pos = await krk.get_positions()
        ords = await krk.get_orders()
        new_sl_oid = await krk.sync_stop_order("BTC-USD", "long", 0.01, 88_250.34, existing_order_id="O-SL-1")
        return acct, pos, ords, new_sl_oid

    acct, pos, ords, new_sl_oid = asyncio.run(_run_krk())
    # Equity marks spot BTC to market ($400 cash + 0.01 * $90,000 = $1300) rather than reporting false drawdown
    assert acct.equity == 1300.0
    assert acct.cash == 400.0
    assert len(pos) == 1 and pos[0].symbol == "BTC-USD" and pos[0].qty == 0.01
    assert len(ords) == 1 and ords[0].order_id == "O-SL-1"
    assert new_sl_oid == "O-SL-NEW"
    assert any(u.endswith("/0/private/CancelOrder") for _, u, _ in calls)
    add_call = next(kw for _, u, kw in calls if u.endswith("/0/private/AddOrder"))
    assert add_call["data"]["ordertype"] == "stop-loss"
    assert add_call["data"]["reduce_only"] == "true"


def test_autonomous_crypto_maker_limit_routing(tmp_path):
    """Autonomous step_once routes crypto buys as LIMIT post_only when crypto_prefer_maker_limit=True."""
    from meridian.models import StrategySignal, SignalAction

    eng = MeridianEngine(
        Settings(
            db_path=tmp_path / "crypto_maker.db",
            initial_capital=1_000.0,
            market_data_mode="simulated",
            autonomous=True,
            crypto_prefer_maker_limit=True,
        )
    )
    # Force BTC-USD watchlist + high-confidence BUY signal
    eng.db.upsert_watchlist("paper-crypto-test", "Paper Crypto", "paper", "test")
    eng.db.add_watchlist_symbol("paper-crypto-test", "BTC-USD")
    placed: list[OrderRequest] = []
    orig_place = eng.adapters.paper.place_order

    async def _capture_place(req: OrderRequest) -> Order:
        placed.append(req)
        return await orig_place(req)

    eng.adapters.paper.place_order = _capture_place  # type: ignore[method-assign]

    eng.autonomy_cfg.regime_filter_enabled = False

    class _BuyCryptoStrat:
        strategy_id = "mean_reversion_zscore"
        name = "FakeCryptoBuy"
        category = "mean_reversion"
        enabled = True
        supported_assets = [AssetClass.CRYPTO, AssetClass.EQUITY]

        def get_params(self):
            return {}

        def evaluate(self, symbol: str, bars, context=None):
            px = bars[-1].close
            return StrategySignal(
                signal_id=f"sig-{symbol}",
                strategy_id=self.strategy_id,
                symbol=symbol,
                action=SignalAction.BUY if symbol == "BTC-USD" else SignalAction.HOLD,
                confidence=0.92,
                price=px,
                stop_loss=px * 0.96,
                take_profit=px * 1.06,
                reason="test crypto maker signal",
                timestamp=datetime.now(timezone.utc).isoformat(),
            )

    eng.strategies._strategies = {"mean_reversion_zscore": _BuyCryptoStrat()}  # type: ignore[assignment]
    asyncio.run(eng.step_once())

    btc_orders = [r for r in placed if r.symbol == "BTC-USD"]
    assert len(btc_orders) == 1
    assert btc_orders[0].meta.get("post_only") is True

    audited = eng.db.query_signals(symbol="BTC-USD", limit=5)
    assert len(audited) >= 1
    assert audited[0].executed is True
    assert audited[0].status == "executed"
    assert audited[0].trade_id is not None
    assert len(audited[0].decision_gates) >= 1

    # On live non-paper broker (e.g. Kraken), step_once routes crypto BUY as resting maker LIMIT + post_only
    eng_krk = MeridianEngine(
        Settings(
            db_path=tmp_path / "crypto_maker_live.db",
            initial_capital=1_000.0,
            market_data_mode="simulated",
            autonomous=True,
            crypto_prefer_maker_limit=True,
        )
    )
    eng_krk.db.upsert_watchlist("live-crypto-test", "Live Crypto", "live", "test")
    eng_krk.db.add_watchlist_symbol("live-crypto-test", "BTC-USD")
    eng_krk.autonomy_cfg.regime_filter_enabled = False
    eng_krk.strategies._strategies = {"mean_reversion_zscore": _BuyCryptoStrat()}  # type: ignore[assignment]
    live_placed: list[OrderRequest] = []
    now_iso = datetime.now(timezone.utc).isoformat()

    class _FakeKraken(BrokerAdapter):
        adapter_id = "kraken"
        display_name = "Fake Kraken"
        supported_assets = [AssetClass.CRYPTO]
        capabilities = ["maker_post_only"]

        def is_configured(self) -> bool:
            return True

        async def health_check(self) -> dict[str, Any]:
            return {"ok": True}

        async def get_account(self) -> AccountSnapshot:
            return AccountSnapshot(
                broker="kraken",
                equity=1_000.0,
                cash=1_000.0,
                buying_power=1_000.0,
                realized_pnl=0.0,
                unrealized_pnl=0.0,
                day_pnl=0.0,
                day_start_equity=1_000.0,
                drawdown_pct=0.0,
                gross_exposure=0.0,
                leverage=0.0,
                updated_at=now_iso,
            )

        async def get_positions(self) -> list[Position]:
            return []

        async def get_orders(self, limit: int = 100) -> list[Order]:
            return []

        async def get_fills(self, limit: int = 100) -> list[Fill]:
            return []

        async def place_order(self, req: OrderRequest) -> Order:
            live_placed.append(req)
            return Order(
                order_id="krk-lim-1",
                broker="kraken",
                symbol=req.symbol,
                asset_class=AssetClass.CRYPTO,
                side=req.side,
                order_type=req.order_type,
                qty=float(req.qty or 0.0),
                limit_price=req.limit_price,
                status=OrderStatus.NEW,
                created_at=now_iso,
                updated_at=now_iso,
            )

        async def cancel_order(self, order_id: str) -> Order:
            return Order(
                order_id=order_id,
                broker="kraken",
                symbol="",
                asset_class=AssetClass.CRYPTO,
                side=OrderSide.BUY,
                order_type=OrderType.MARKET,
                qty=0.0,
                status=OrderStatus.CANCELED,
                created_at=now_iso,
                updated_at=now_iso,
            )

        async def close_position(self, symbol: str, reason: str = "manual_close") -> Optional[Order]:
            return None

    eng_krk.adapters._adapters["kraken"] = _FakeKraken()
    eng_krk.adapters.set_active("kraken")
    asyncio.run(eng_krk.step_once())

    live_btc = [r for r in live_placed if r.symbol == "BTC-USD"]
    assert len(live_btc) == 1
    assert live_btc[0].order_type == OrderType.LIMIT
    assert live_btc[0].meta.get("post_only") is True
    assert live_btc[0].limit_price is not None and live_btc[0].limit_price > 0.0


# ---------------------------------------------------------------------------
# 2. Futures Readiness, Intraday Margin, CME EOD Flatten & Brokers
# ---------------------------------------------------------------------------


def test_futures_margin_sizing_ticks_eod_flatten_single_contract_lock_and_brokers(
    tmp_path, monkeypatch: pytest.MonkeyPatch
):
    rm = RiskManager(Settings(risk_per_trade_pct=0.02, futures_max_margin_pct=0.40))
    # $1,000 account sizing MES ($50 intraday margin, 0.25 tick)
    mes_sz = rm.size_position(
        equity=1_000.0,
        entry_price=5850.10,
        atr=10.0,
        side=OrderSide.BUY,
        contract_multiplier=5.0,
        asset_class=AssetClass.FUTURES,
        symbol="MES",
    )
    assert mes_sz.margin_cap_qty is not None and mes_sz.margin_cap_qty >= 1.0
    assert mes_sz.final_qty >= 1.0
    assert abs((mes_sz.stop_loss * 4.0) - round(mes_sz.stop_loss * 4.0)) < 1e-9
    assert round_price_for_asset("MGC", AssetClass.FUTURES, 2650.14) == 2650.1
    assert round_price_for_asset("MCL", AssetClass.FUTURES, 68.146) == 68.15

    # Front-month resolution & CME break/flatten windows
    res_contract = resolve_futures_contract("MES", now_utc=datetime(2026, 12, 5, tzinfo=timezone.utc))
    assert res_contract["contract_symbol"] == "MESZ6"
    # 17:15 ET = 22:15 UTC on Mon-Thu -> halted; 16:50 ET = 21:50 UTC on Thu (Dec 3 2026) -> flatten window
    halted_sess = cme_session_status(datetime(2026, 12, 3, 22, 15, tzinfo=timezone.utc), flatten_mins_before_close=15)
    assert halted_sess["is_halted"] is True
    flatten_sess = cme_session_status(datetime(2026, 12, 3, 21, 50, tzinfo=timezone.utc), flatten_mins_before_close=15)
    assert flatten_sess["should_flatten_intraday"] is True
    assert flatten_sess["block_new_intraday_entries"] is True

    # Single-contract TP1 lock + EOD intraday-margin flatten inside MeridianEngine
    eng = MeridianEngine(
        Settings(
            db_path=tmp_path / "fut.db",
            initial_capital=1_000.0,
            market_data_mode="simulated",
            futures_intraday_only_under_overnight=True,
            futures_flatten_mins_before_close=15,
        )
    )

    async def _run_engine_fut():
        q = eng.market_data.get_quote("MES")
        assert q is not None
        entry_px = q.last
        # Open 1 whole MES contract directly on paper adapter
        await eng.adapters.paper.place_order(
            OrderRequest(
                symbol="MES",
                side=OrderSide.BUY,
                qty=1.0,
                order_type=OrderType.MARKET,
                asset_class=AssetClass.FUTURES,
                broker="paper",
                strategy_id="test_fut",
                trade_id="tr-mes-1",
                stop_loss=entry_px - 10.0,
                take_profit=entry_px + 20.0,
            )
        )
        # Simulate move past TP1 (1.15R slippage-adjusted ~+16.75) during regular open hours (10:00 ET = 15:00 UTC)
        eng.market_data._quotes["MES"].last = entry_px + 18.0
        eng.market_data._quotes["MES"].bid = entry_px + 17.75
        eng.market_data._quotes["MES"].ask = entry_px + 18.25
        open_res = await eng._manage_open_positions(now_utc=datetime(2026, 12, 3, 15, 0, tzinfo=timezone.utc))
        pos_after = await eng.adapters.paper.get_positions()
        assert len(pos_after) == 1 and pos_after[0].qty == 1.0  # 1 contract preserved!
        assert pos_after[0].partial_tp_taken is True
        assert pos_after[0].stop_loss is not None and pos_after[0].stop_loss >= entry_px
        assert any(e["trigger"] == "partial_take_profit" for e in open_res)

        # Now hit 16:50 ET pre-close window with $1,000 < $1,320 MES overnight margin -> auto-flatten!
        flat_res = await eng._manage_open_positions(now_utc=datetime(2026, 12, 3, 21, 50, tzinfo=timezone.utc))
        pos_flat = await eng.adapters.paper.get_positions()
        assert pos_flat == []
        assert any(e["trigger"] == "eod_margin_flatten" for e in flat_res)
        tl = await eng.get_trade_timeline("tr-mes-1")
        assert tl is not None
        assert any(ev["event_type"] == "eod_margin_flatten" for ev in tl["events"])

    asyncio.run(_run_engine_fut())

    # Tradovate OSO payload
    tvt = TradovateAdapter(
        getenv=_env_map(
            {"TRADOVATE_USERNAME": "tv_user", "TRADOVATE_PASSWORD": "tv_pass", "TRADOVATE_CID": "1", "TRADOVATE_SECRET": "sec"}
        )
    )
    ep, osopayload = tvt.build_order_payload(
        OrderRequest(
            symbol="MES",
            side=OrderSide.BUY,
            qty=1,
            order_type=OrderType.MARKET,
            stop_loss=5840.12,
            take_profit=5880.38,
            asset_class=AssetClass.FUTURES,
        ),
        account_id=42,
        account_spec="DEMO42",
    )
    assert ep == "/order/placeOSO"
    assert osopayload["bracket1"]["stopPrice"] == 5840.0
    assert osopayload["bracket2"]["price"] == 5880.5

    # IBKR conid lookup + interactive reply confirmation loop
    ibkr = IBKRAdapter(
        getenv=_env_map({"IBKR_BASE_URL": "https://127.0.0.1:5000/v1/api", "IBKR_ACCOUNT_ID": "DU123456"})
    )
    ib_calls: list[tuple[str, str, dict[str, Any]]] = []

    def ib_responder(method: str, url: str, kwargs: dict[str, Any]):
        if "/iserver/secdef/search" in url:
            return _FakeHttpxResponse([{"conid": 777001, "symbol": "MES"}])
        if "/iserver/account/DU123456/orders" in url:
            return _FakeHttpxResponse([{"id": "confirm-1", "message": ["Confirm futures order"]}])
        if "/iserver/reply/confirm-1" in url:
            return _FakeHttpxResponse([{"order_id": "IBKR-ORD-99", "order_status": "Submitted"}])
        if "/iserver/account/DU123456/order/" in url and method == "DELETE":
            return _FakeHttpxResponse({"msg": "canceled"})
        return _FakeHttpxResponse([])

    _patch_fake_httpx(monkeypatch, ib_calls, ib_responder)

    async def _run_ib():
        ord_res = await ibkr.place_order(
            OrderRequest(symbol="MES", side=OrderSide.BUY, qty=1, order_type=OrderType.MARKET, asset_class=AssetClass.FUTURES)
        )
        sl_oid = await ibkr.sync_stop_order("MES", "long", 1, 5835.25, existing_order_id="OLD-1", asset_class=AssetClass.FUTURES)
        return ord_res, sl_oid

    ib_ord, ib_sl_oid = asyncio.run(_run_ib())
    assert ib_ord.order_id == "IBKR-ORD-99"
    assert ib_sl_oid == "IBKR-ORD-99"
    assert any("/iserver/reply/confirm-1" in u for _, u, _ in ib_calls)
    assert any(m == "DELETE" and "OLD-1" in u for m, u, _ in ib_calls)


# ---------------------------------------------------------------------------
# 3. Options Readiness, Live/BSM Chain, Vertical Spreads & DTE Auto-Exit
# ---------------------------------------------------------------------------


def test_options_occ_bsm_spread_selection_expiration_exit_and_tastytrade(tmp_path):
    occ = build_occ_symbol("SPY", "2026-12-18", "call", 590.0)
    assert occ == "SPY261218C00590000"
    assert is_occ_option_symbol(occ) is True
    parsed = parse_occ_symbol(occ, now_utc=datetime(2026, 12, 1, tzinfo=timezone.utc))
    assert parsed is not None
    assert parsed["underlying"] == "SPY"
    assert parsed["strike"] == 590.0
    assert parsed["option_type"] == "call"
    assert parsed["dte_days"] == 17.0

    eng = MeridianEngine(
        Settings(
            db_path=tmp_path / "opt.db",
            initial_capital=1_000.0,
            market_data_mode="simulated",
            max_symbol_exposure_pct=0.25,
            options_prefer_vertical_spreads=True,
            options_exit_dte=2.0,
        )
    )
    eng.market_data._quotes["SPY"].last = 650.0
    eng.market_data._quotes["SPY"].bid = 649.8
    eng.market_data._quotes["SPY"].ask = 650.2

    async def _run_opt():
        chain = await fetch_live_option_chain("SPY", eng.market_data, dte_days=30.0, allow_network=False)
        assert chain["source"] == "bsm_model"
        assert len(chain["calls"]) >= 5 and len(chain["puts"]) >= 5

        # Boost mid values so outright single-leg contracts > $250 allocation -> triggers Vertical Debit Spread fallback!
        for c in chain["calls"]:
            if abs(c["delta"] - 0.5) < 0.25:
                c["mid"] = max(c["mid"], 8.0)
                c["bid"] = c["mid"] - 0.05
                c["ask"] = c["mid"] + 0.05
        sel = select_option_trade(
            symbol="SPY",
            side="buy",
            equity=1_000.0,
            risk_dollars=20.0,
            chain_data=chain,
            settings=eng.settings,
        )
        assert sel["selected"] is True
        assert sel["structure"] == "vertical_debit_spread"
        assert sel["max_loss"] <= 250.0
        assert len(sel["legs"]) == 2

        # Paper OCC option 100x accounting + DTE <= 2 pin-risk auto-exit
        tomorrow_iso = (datetime.now(timezone.utc).date() + timedelta(days=1)).isoformat()
        expiring_occ = build_occ_symbol("SPY", tomorrow_iso, "call", 650.0)
        await eng.adapters.paper.place_order(
            OrderRequest(
                symbol=expiring_occ,
                side=OrderSide.BUY,
                qty=1.0,
                order_type=OrderType.LIMIT,
                limit_price=2.10,
                asset_class=AssetClass.OPTIONS,
                broker="paper",
                strategy_id="test_opt",
                trade_id="tr-opt-exp",
                stop_loss=1.20,
                take_profit=3.80,
            )
        )
        acct_after_fill = await eng.adapters.paper.get_account()
        # Verify 100x contract multiplier in exposure (1 * $2.10 * 100 = $210) and $0.65 options commission
        assert acct_after_fill.gross_exposure == 210.0
        assert acct_after_fill.cash == 999.35

        exits = await eng._manage_open_positions()
        assert any(e["symbol"] == expiring_occ and e["trigger"] == "expiration_exit" for e in exits)
        assert await eng.adapters.paper.get_positions() == []
        tl = await eng.get_trade_timeline("tr-opt-exp")
        assert tl is not None and any(ev["event_type"] == "expiration_exit" for ev in tl["events"])

    asyncio.run(_run_opt())

    # TastyTrade multi-leg payload verification
    tt = TastyTradeAdapter(
        getenv=_env_map({"TASTYTRADE_USERNAME": "tt", "TASTYTRADE_PASSWORD": "pw", "TASTYTRADE_ACCOUNT": "5WT0001"})
    )
    leg_reqs = [
        OrderRequest(symbol="SPY261218C00650000", side=OrderSide.BUY, qty=1, order_type=OrderType.LIMIT, asset_class=AssetClass.OPTIONS),
        OrderRequest(symbol="SPY261218C00655000", side=OrderSide.SELL, qty=1, order_type=OrderType.LIMIT, asset_class=AssetClass.OPTIONS),
    ]
    tt_payload = tt.build_multi_leg_payload(leg_reqs, limit_price=2.15, price_effect="Debit")
    assert tt_payload["order-type"] == "Limit"
    assert tt_payload["price"] == "2.15"
    assert tt_payload["price-effect"] == "Debit"
    assert len(tt_payload["legs"]) == 2
    assert tt_payload["legs"][0]["action"] == "Buy to Open"
    assert tt_payload["legs"][1]["action"] == "Sell to Open"


def test_options_endpoints_and_portfolio_greeks(client: TestClient):
    ch = client.get("/api/options/live-chain/SPY?dte_days=30")
    assert ch.status_code == 200
    body = ch.json()
    assert body["symbol"] == "SPY"
    assert len(body["expirations"]) >= 1
    assert len(body["calls"]) >= 3

    sel = client.post("/api/options/select-contract", json={"symbol": "SPY", "side": "buy", "dte_days": 30})
    assert sel.status_code == 200

    # Place a single-leg affordable option order using chain's cheapest liquid call
    c_row = body["calls"][-1]
    ord_resp = client.post(
        "/api/options/order",
        json={
            "symbol": "SPY",
            "side": "buy",
            "occ_symbol": c_row["occ_symbol"],
            "qty": 1,
            "limit_price": max(0.5, float(c_row["mid"])),
        },
    )
    assert ord_resp.status_code == 200
    assert ord_resp.json()["trade_id"].startswith("tr-")

    greeks = client.get("/api/options/portfolio-greeks")
    assert greeks.status_code == 200
    gdata = greeks.json()
    assert gdata["net_delta"] > 0.0
    assert gdata["dollar_delta"] > 0.0


# ---------------------------------------------------------------------------
# 4. Compliance Guards (Unrestricted Day Trading & T+1 Cash GFV) & Universal Live Broker Stop Sync
# ---------------------------------------------------------------------------


def test_compliance_day_trade_eligibility_cash_gfv_and_universal_live_stop_sync(tmp_path):
    now = datetime(2026, 12, 3, 15, 0, tzinfo=timezone.utc)
    now_iso = now.isoformat()

    # A) Small margin account ($1,000) with multiple same-day round trips remains unrestricted for day trades
    db_margin = Database(tmp_path / "margin_day_trades.db")
    for idx in range(5):
        db_margin.save_trade_journal_entry(
            {
                "trade_id": f"dt-{idx}",
                "symbol": "NVDA",
                "asset_class": "equity",
                "qty": 1.0,
                "entry_price": 130.0,
                "exit_price": 131.0,
                "gross_pnl": 1.0,
                "commission": 0.0,
                "net_pnl": 1.0,
                "return_pct": 0.7,
                "opened_at": now_iso,
                "closed_at": now_iso,
            }
        )
    guard_margin = ComplianceGuard(Settings(account_type="margin"), db=db_margin)
    acct_small = AccountSnapshot(
        broker="paper",
        equity=1_000.0,
        cash=1_000.0,
        buying_power=1_000.0,
        realized_pnl=0.0,
        unrealized_pnl=0.0,
        day_pnl=0.0,
        day_start_equity=1_000.0,
        drawdown_pct=0.0,
        gross_exposure=0.0,
        leverage=0.0,
        updated_at=now_iso,
    )
    open_eq_today = Position(
        symbol="SPY",
        asset_class=AssetClass.EQUITY,
        qty=2.0,
        side="long",
        avg_entry_price=580.0,
        market_price=582.0,
        opened_at=now_iso,
        updated_at=now_iso,
    )
    open_opt_today = Position(
        symbol="SPY261218C00585000",
        asset_class=AssetClass.OPTIONS,
        qty=1.0,
        side="long",
        avg_entry_price=3.50,
        market_price=4.10,
        opened_at=now_iso,
        updated_at=now_iso,
    )
    open_btc_today = Position(
        symbol="BTC-USD",
        asset_class=AssetClass.CRYPTO,
        qty=0.05,
        side="long",
        avg_entry_price=90_000.0,
        market_price=91_000.0,
        opened_at=now_iso,
        updated_at=now_iso,
    )
    res_eq = guard_margin.check_order_compliance(
        symbol="SPY",
        asset_class=AssetClass.EQUITY,
        side=OrderSide.SELL,
        order_notional=1_164.0,
        account=acct_small,
        positions=[open_eq_today],
        now_utc=now,
    )
    assert res_eq.allowed is True

    res_opt = guard_margin.check_order_compliance(
        symbol="SPY261218C00585000",
        asset_class=AssetClass.OPTIONS,
        side=OrderSide.SELL,
        order_notional=410.0,
        account=acct_small,
        positions=[open_opt_today],
        now_utc=now,
    )
    assert res_opt.allowed is True

    res_crypto = guard_margin.check_order_compliance(
        symbol="BTC-USD",
        asset_class=AssetClass.CRYPTO,
        side=OrderSide.SELL,
        order_notional=4_550.0,
        account=acct_small,
        positions=[open_btc_today],
        now_utc=now,
    )
    assert res_crypto.allowed is True

    snap = guard_margin.readiness_snapshot(
        account=acct_small,
        positions=[open_eq_today],
        active_broker="paper",
        market_data_mode="live",
        now_utc=now,
    )
    assert "day_trades_5d" not in snap
    assert "pdt_limit" not in snap
    assert "pdt" not in str(snap).lower()

    # B) Cash T+1 Good Faith Violation (GFV) guard
    db_cash = Database(tmp_path / "cash.db")
    db_cash.save_fill(
        Fill(
            fill_id="f-t1",
            order_id="o-t1",
            broker="paper",
            symbol="NVDA",
            asset_class=AssetClass.EQUITY,
            side=OrderSide.SELL,
            qty=5.0,
            price=160.0,  # $800 unsettled sale today
            commission=0.0,
            realized_pnl=10.0,
            timestamp=now_iso,
        )
    )
    guard_cash = ComplianceGuard(Settings(account_type="cash", gfv_guard_enabled=True), db=db_cash)
    acct_cash = AccountSnapshot(
        broker="paper",
        equity=1_000.0,
        cash=1_000.0,
        buying_power=1_000.0,
        realized_pnl=0.0,
        unrealized_pnl=0.0,
        day_pnl=0.0,
        day_start_equity=1_000.0,
        drawdown_pct=0.0,
        gross_exposure=0.0,
        leverage=0.0,
        updated_at=now_iso,
    )
    # $1,000 cash - $800 unsettled = $200 settled
    res_gfv_block = guard_cash.check_order_compliance(
        symbol="SPY",
        asset_class=AssetClass.EQUITY,
        side=OrderSide.BUY,
        order_notional=400.0,
        account=acct_cash,
        positions=[],
        now_utc=now,
    )
    assert res_gfv_block.allowed is False
    assert res_gfv_block.code == "cash_t1_unsettled_gfv"

    res_gfv_ok = guard_cash.check_order_compliance(
        symbol="SPY",
        asset_class=AssetClass.EQUITY,
        side=OrderSide.BUY,
        order_notional=150.0,
        account=acct_cash,
        positions=[],
        now_utc=now,
    )
    assert res_gfv_ok.allowed is True

    # C) Universal live-broker stop ratchet calling adapter.sync_stop_order
    class _MockLiveBroker(BrokerAdapter):
        adapter_id = "mocklive"
        display_name = "Mock Live"
        supported_assets = [AssetClass.EQUITY]
        capabilities = ["bracket_orders"]

        def __init__(self, sym_pos: Position) -> None:
            self._pos = sym_pos
            self.synced: list[tuple[str, str, float, float, Optional[str]]] = []

        def is_configured(self) -> bool:
            return True

        async def health_check(self) -> dict[str, Any]:
            return {"ok": True}

        async def get_account(self) -> AccountSnapshot:
            return AccountSnapshot(
                broker=self.adapter_id,
                equity=10_000.0,
                cash=8_000.0,
                buying_power=8_000.0,
                realized_pnl=0.0,
                unrealized_pnl=0.0,
                day_pnl=0.0,
                day_start_equity=10_000.0,
                drawdown_pct=0.0,
                gross_exposure=0.0,
                leverage=0.0,
                updated_at=now_iso,
            )

        async def get_positions(self) -> list[Position]:
            return [self._pos]

        async def get_orders(self, limit: int = 100) -> list[Order]:
            return []

        async def get_fills(self, limit: int = 100) -> list[Fill]:
            return []

        async def place_order(self, req: OrderRequest) -> Order:
            return Order(
                order_id="ml-1",
                broker=self.adapter_id,
                symbol=req.symbol,
                asset_class=AssetClass.EQUITY,
                side=req.side,
                order_type=req.order_type,
                qty=float(req.qty or 1.0),
                status=OrderStatus.FILLED,
                created_at=now_iso,
                updated_at=now_iso,
            )

        async def cancel_order(self, order_id: str) -> Order:
            return Order(
                order_id=order_id,
                broker=self.adapter_id,
                symbol="",
                asset_class=AssetClass.EQUITY,
                side=OrderSide.BUY,
                order_type=OrderType.MARKET,
                qty=0.0,
                status=OrderStatus.CANCELED,
                created_at=now_iso,
                updated_at=now_iso,
            )

        async def close_position(self, symbol: str, reason: str = "manual_close") -> Optional[Order]:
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
            self.synced.append((symbol, side, qty, stop_price, existing_order_id))
            return "ml-sl-2"

    eng_live = MeridianEngine(Settings(db_path=tmp_path / "live_sync.db", initial_capital=10_000.0, market_data_mode="simulated"))
    q_spy = eng_live.market_data.get_quote("SPY")
    assert q_spy is not None
    entry = q_spy.last
    init_sl = round(entry - 4.0, 2)
    live_pos = Position(
        symbol="SPY",
        asset_class=AssetClass.EQUITY,
        broker="mocklive",
        qty=2.0,
        side="long",
        avg_entry_price=entry,
        market_price=entry + 4.2,
        stop_loss=init_sl,
        take_profit=entry + 12.0,
        take_profit_1=entry + 5.0,
        initial_risk_per_unit=4.0,
        high_water_mark=entry + 4.2,
        low_water_mark=entry,
        breakeven_activated=False,
        broker_stop_order_id="ml-sl-1",
        trade_id="tr-live-spy",
        opened_at=now_iso,
        updated_at=now_iso,
    )
    eng_live.db.save_position(live_pos)
    mock_broker = _MockLiveBroker(live_pos)
    eng_live.adapters._adapters["mocklive"] = mock_broker
    eng_live.adapters.set_active("mocklive")
    eng_live.market_data._quotes["SPY"].last = entry + 4.2
    asyncio.run(eng_live._manage_open_positions(now_utc=now))
    assert len(mock_broker.synced) == 1
    assert mock_broker.synced[0][0] == "SPY"
    assert mock_broker.synced[0][3] >= entry  # ratcheted to breakeven+
    assert mock_broker.synced[0][4] == "ml-sl-1"


# ---------------------------------------------------------------------------
# 5. Compliance Readiness Endpoint, Real-Time Signaling Engine & Trade Timeline
# ---------------------------------------------------------------------------


def test_compliance_readiness_signaling_engine_and_trade_timeline(client: TestClient):
    # 1) Compliance readiness endpoint
    comp = client.get("/api/compliance/readiness")
    assert comp.status_code == 200
    cdata = comp.json()
    assert set(cdata["assets"].keys()) == {"equity", "crypto", "futures", "options"}
    assert "cme_session" in cdata

    # 2) Real-Time Signaling Engine: scan + query + stats
    scan = client.post("/api/signals/scan")
    assert scan.status_code == 200
    sdata = scan.json()
    assert "signals" in sdata and "stats" in sdata

    feed = client.get("/api/signals?limit=50")
    assert feed.status_code == 200
    fbody = feed.json()
    assert "signals" in fbody and "stats" in fbody
    if fbody["signals"]:
        sig0 = fbody["signals"][0]
        assert "decision_gates" in sig0
        assert "status" in sig0
        assert "decision_reason" in sig0

    stats = client.get("/api/signals/stats")
    assert stats.status_code == 200
    assert {"total", "executed", "blocked", "execution_rate_pct", "top_blockers"}.issubset(stats.json().keys())

    # 3) Full Trade Lifecycle -> Chronological Events & Historical Trade Timeline View API
    buy = client.post(
        "/api/orders",
        json={
            "symbol": "SPY",
            "side": "buy",
            "qty": 2,
            "stop_loss": 500.0,
            "take_profit": 700.0,
        },
    )
    assert buy.status_code == 200
    ord_json = buy.json()
    trade_id = ord_json["trade_id"]
    assert trade_id

    # Move quote up past breakeven and run engine step to log stop_updated event
    eng = client.app.state.engine  # type: ignore[attr-defined]
    q_spy = eng.market_data.get_quote("SPY")
    assert q_spy is not None
    eng.market_data._quotes["SPY"].last = q_spy.last + 25.0
    eng.market_data._quotes["SPY"].bid = q_spy.last + 24.9
    eng.market_data._quotes["SPY"].ask = q_spy.last + 25.1
    assert client.post("/api/engine/step").status_code == 200

    # Close position to log position_closed event and persist into trade_journal
    close = client.post("/api/positions/SPY/close")
    assert close.status_code == 200

    # Check timelines index (deduplicated per parent trade_id)
    timelines = client.get("/api/trades/timelines?limit=50")
    assert timelines.status_code == 200
    rows = timelines.json()["trades"]
    matches = [r for r in rows if r["trade_id"] == trade_id]
    assert len(matches) == 1
    assert matches[0]["status"] == "closed"
    assert matches[0]["event_count"] >= 2

    # Check single trade timeline detail
    detail = client.get(f"/api/trades/{trade_id}/timeline")
    assert detail.status_code == 200
    dbody = detail.json()
    ev_types = [ev["event_type"] for ev in dbody["events"]]
    assert "order_filled" in ev_types
    assert "position_closed" in ev_types
    assert len(dbody["bars"]) >= 1
