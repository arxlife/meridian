"""Kraken spot & margin crypto REST broker adapter with HMAC-SHA512 request signing."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import os
import time
import urllib.parse
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Optional

import httpx

from meridian.adapters.base import BrokerAdapter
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
from meridian.risk.asset_rules import get_crypto_spec, round_price_for_asset, round_qty_for_asset


def build_kraken_signature(urlpath: str, data: dict[str, Any], secret_b64: str) -> str:
    """Generate Kraken API-Sign header: base64(HMAC-SHA512(path + SHA256(nonce + postdata), b64decode(secret)))."""
    postdata = urllib.parse.urlencode(data)
    encoded = (str(data["nonce"]) + postdata).encode("utf-8")
    message = urlpath.encode("utf-8") + hashlib.sha256(encoded).digest()
    mac = hmac.new(base64.b64decode(secret_b64), message, hashlib.sha512)
    return base64.b64encode(mac.digest()).decode("utf-8")


_PAIR_MAP: dict[str, str] = {
    "BTC-USD": "XXBTZUSD",
    "ETH-USD": "XETHZUSD",
    "SOL-USD": "SOLUSD",
    "DOGE-USD": "XDGUSD",
    "XRP-USD": "XXRPZUSD",
    "AVAX-USD": "AVAXUSD",
    "LINK-USD": "LINKUSD",
    "ADA-USD": "ADAUSD",
}
_ASSET_CODE_TO_MERIDIAN: dict[str, str] = {
    "XXBT": "BTC-USD",
    "XBT": "BTC-USD",
    "XETH": "ETH-USD",
    "ETH": "ETH-USD",
    "SOL": "SOL-USD",
    "XXDG": "DOGE-USD",
    "XDG": "DOGE-USD",
    "DOGE": "DOGE-USD",
    "XXRP": "XRP-USD",
    "XRP": "XRP-USD",
    "AVAX": "AVAX-USD",
    "LINK": "LINK-USD",
    "ADA": "ADA-USD",
}
_PAIR_TO_MERIDIAN: dict[str, str] = {v: k for k, v in _PAIR_MAP.items()}
_FIAT_CODES: set[str] = {"ZUSD", "USD", "USD.HOLD", "ZEUR", "EUR", "USDC", "USDT"}


def normalize_kraken_pair(symbol: str) -> str:
    up = symbol.upper().replace("/", "-")
    return _PAIR_MAP.get(up, up.replace("-", ""))


def _denormalize_pair(pair: str) -> str:
    up = pair.upper()
    if up in _PAIR_TO_MERIDIAN:
        return _PAIR_TO_MERIDIAN[up]
    if up.endswith("ZUSD") and len(up) > 4:
        base = up[:-4].lstrip("XZ")
        return f"{base}-USD"
    if up.endswith("USD") and len(up) > 3 and "-" not in up:
        return f"{up[:-3]}-USD"
    return up


def _iso_from_unix(ts: Any) -> str:
    try:
        return datetime.fromtimestamp(float(ts), tz=timezone.utc).isoformat()
    except Exception:
        return datetime.now(timezone.utc).isoformat()


class KrakenAdapter(BrokerAdapter):
    adapter_id = "kraken"
    display_name = "Kraken Spot & Crypto"
    supported_assets = [AssetClass.CRYPTO]
    capabilities = [
        "spot_crypto",
        "margin_crypto",
        "hmac_sha512_auth",
        "limit_and_market",
        "conditional_stop_loss",
        "maker_post_only",
    ]

    def __init__(
        self,
        getenv: Callable[[str, str], str] = os.getenv,
        market_data: Optional[Any] = None,
    ) -> None:
        self.api_key = (getenv("KRAKEN_API_KEY", "") or "").strip()
        self.api_secret = (getenv("KRAKEN_API_SECRET", "") or "").strip()
        self.base_url = "https://api.kraken.com"
        self.market_data = market_data
        self._last_nonce = 0
        self._nonce_lock = asyncio.Lock()

    def is_configured(self) -> bool:
        return bool(self.api_key and self.api_secret)

    async def _next_nonce(self) -> str:
        async with self._nonce_lock:
            now_ms = int(time.time() * 1000)
            self._last_nonce = max(now_ms, self._last_nonce + 1)
            return str(self._last_nonce)

    async def _private_post(self, urlpath: str, payload: dict[str, Any]) -> dict[str, Any]:
        if not self.is_configured():
            raise RuntimeError("Kraken credentials not configured")
        data = dict(payload)
        data["nonce"] = await self._next_nonce()
        sig = build_kraken_signature(urlpath, data, self.api_secret)
        headers = {"API-Key": self.api_key, "API-Sign": sig}
        async with httpx.AsyncClient(timeout=8.0) as client:
            r = await client.post(f"{self.base_url}{urlpath}", data=data, headers=headers)
            r.raise_for_status()
            body = r.json()
        if body.get("error"):
            raise RuntimeError(f"Kraken API error: {body['error']}")
        return body.get("result", {})

    def _spot_price(self, meridian_sym: str) -> float:
        if self.market_data is not None:
            q = self.market_data.get_quote(meridian_sym)
            if q is not None:
                return float(q.last)
        return 0.0

    async def health_check(self) -> dict[str, Any]:
        if not self.is_configured():
            return {
                "adapter_id": self.adapter_id,
                "ok": False,
                "configured": False,
                "status": "missing_credentials",
                "detail": "Set KRAKEN_API_KEY and KRAKEN_API_SECRET",
            }
        try:
            res = await self._private_post("/0/private/Balance", {})
            return {
                "adapter_id": self.adapter_id,
                "ok": True,
                "configured": True,
                "status": "connected",
                "assets_count": len(res),
            }
        except Exception as exc:
            return {
                "adapter_id": self.adapter_id,
                "ok": False,
                "configured": True,
                "status": "error",
                "detail": str(exc),
            }

    async def get_account(self) -> AccountSnapshot:
        balances = await self._private_post("/0/private/Balance", {})
        cash_usd = float(balances.get("ZUSD", balances.get("USD", 0.0)))
        equity = cash_usd
        unrealized = 0.0
        free_margin = cash_usd
        gross = 0.0

        # Compute mark-to-market spot holdings so holding BTC does not look like cash drawdown
        for code, qty_raw in balances.items():
            if code in _FIAT_CODES:
                continue
            qty = float(qty_raw or 0.0)
            if abs(qty) <= 1e-8:
                continue
            sym = _ASSET_CODE_TO_MERIDIAN.get(code.upper(), f"{code.upper().lstrip('XZ')}-USD")
            px = self._spot_price(sym)
            val = qty * px
            gross += abs(val)
            equity += val

        # Authoritative TradeBalance if available
        try:
            tb = await self._private_post("/0/private/TradeBalance", {"asset": "ZUSD"})
            if tb:
                eb = float(tb.get("eb", 0.0))
                if eb > 0.0:
                    equity = max(equity, eb)
                unrealized = float(tb.get("n", unrealized))
                free_margin = float(tb.get("mf", equity))
        except Exception:
            pass

        now = datetime.now(timezone.utc).isoformat()
        return AccountSnapshot(
            broker=self.adapter_id,
            equity=round(equity, 2),
            cash=round(cash_usd, 2),
            buying_power=round(free_margin, 2),
            realized_pnl=0.0,
            unrealized_pnl=round(unrealized, 2),
            day_pnl=0.0,
            day_start_equity=round(equity, 2),
            drawdown_pct=0.0,
            gross_exposure=round(gross, 2),
            leverage=round(gross / equity, 4) if equity > 0 else 0.0,
            updated_at=now,
        )

    async def get_positions(self) -> list[Position]:
        if not self.is_configured():
            return []
        now = datetime.now(timezone.utc).isoformat()
        out: list[Position] = []

        # 1) Margin open positions if any
        try:
            margin_pos = await self._private_post("/0/private/OpenPositions", {})
            for _, p in (margin_pos or {}).items():
                sym = _denormalize_pair(str(p.get("pair", "")))
                vol = float(p.get("vol", 0.0)) - float(p.get("vol_closed", 0.0))
                if vol <= 1e-8:
                    continue
                cost = float(p.get("cost", 0.0))
                entry = (cost / vol) if vol > 0 else self._spot_price(sym)
                mkt = self._spot_price(sym) or entry
                side = "long" if p.get("type") == "buy" else "short"
                out.append(
                    Position(
                        symbol=sym,
                        asset_class=AssetClass.CRYPTO,
                        broker=self.adapter_id,
                        qty=round(vol, 6),
                        side=side,
                        avg_entry_price=round(entry, 4),
                        market_price=round(mkt, 4),
                        unrealized_pnl=round(float(p.get("net", 0.0)), 2),
                        opened_at=_iso_from_unix(p.get("time")),
                        updated_at=now,
                    )
                )
        except Exception:
            pass

        # 2) Non-zero spot balances tracked above exchange dust threshold
        seen = {p.symbol for p in out}
        try:
            balances = await self._private_post("/0/private/Balance", {})
            for code, qty_raw in (balances or {}).items():
                if code in _FIAT_CODES:
                    continue
                qty = float(qty_raw or 0.0)
                sym = _ASSET_CODE_TO_MERIDIAN.get(code.upper(), f"{code.upper().lstrip('XZ')}-USD")
                spec = get_crypto_spec(sym)
                if qty < spec.order_min_qty or sym in seen:
                    continue
                mkt = self._spot_price(sym)
                out.append(
                    Position(
                        symbol=sym,
                        asset_class=AssetClass.CRYPTO,
                        broker=self.adapter_id,
                        qty=round(qty, spec.lot_decimals),
                        side="long",
                        avg_entry_price=round(mkt, spec.price_decimals) if mkt > 0 else 0.0,
                        market_price=round(mkt, spec.price_decimals) if mkt > 0 else 0.0,
                        unrealized_pnl=0.0,
                        opened_at=now,
                        updated_at=now,
                    )
                )
        except Exception:
            pass

        return out

    async def get_orders(self, limit: int = 100) -> list[Order]:
        if not self.is_configured():
            return []
        out: list[Order] = []
        status_map = {
            "open": OrderStatus.NEW,
            "pending": OrderStatus.NEW,
            "closed": OrderStatus.FILLED,
            "canceled": OrderStatus.CANCELED,
            "expired": OrderStatus.CANCELED,
        }
        try:
            open_res = await self._private_post("/0/private/OpenOrders", {})
            closed_res = await self._private_post("/0/private/ClosedOrders", {})
            combined: list[tuple[str, dict[str, Any]]] = []
            for oid, o in (open_res.get("open", {}) or {}).items():
                combined.append((oid, o))
            for oid, o in (closed_res.get("closed", {}) or {}).items():
                combined.append((oid, o))
            for oid, o in combined[:limit]:
                descr = o.get("descr", {}) or {}
                sym = _denormalize_pair(str(descr.get("pair", "")))
                otype_raw = str(descr.get("ordertype", "market")).lower()
                otype = (
                    OrderType.LIMIT
                    if "limit" in otype_raw
                    else (OrderType.STOP if "stop" in otype_raw else OrderType.MARKET)
                )
                px = float(o.get("price") or descr.get("price") or 0.0) or None
                out.append(
                    Order(
                        order_id=oid,
                        broker=self.adapter_id,
                        symbol=sym,
                        asset_class=AssetClass.CRYPTO,
                        side=OrderSide.BUY if descr.get("type") == "buy" else OrderSide.SELL,
                        order_type=otype,
                        qty=float(o.get("vol") or 0.0),
                        filled_qty=float(o.get("vol_exec") or 0.0),
                        limit_price=px if otype == OrderType.LIMIT else None,
                        stop_price=px if otype == OrderType.STOP else None,
                        avg_fill_price=float(o.get("price") or 0.0) or None,
                        status=status_map.get(str(o.get("status", "open")), OrderStatus.NEW),
                        created_at=_iso_from_unix(o.get("opentm")),
                        updated_at=_iso_from_unix(o.get("closetm") or o.get("opentm")),
                    )
                )
        except Exception:
            pass
        return out[:limit]

    async def get_fills(self, limit: int = 100) -> list[Fill]:
        if not self.is_configured():
            return []
        out: list[Fill] = []
        try:
            res = await self._private_post("/0/private/TradesHistory", {})
            trades = res.get("trades", {}) or {}
            for tid, tr in list(trades.items())[:limit]:
                out.append(
                    Fill(
                        fill_id=tid,
                        order_id=str(tr.get("ordertxid", tid)),
                        broker=self.adapter_id,
                        symbol=_denormalize_pair(str(tr.get("pair", ""))),
                        asset_class=AssetClass.CRYPTO,
                        side=OrderSide.BUY if tr.get("type") == "buy" else OrderSide.SELL,
                        qty=float(tr.get("vol") or 0.0),
                        price=float(tr.get("price") or 0.0),
                        commission=float(tr.get("fee") or 0.0),
                        realized_pnl=float(tr.get("net") or 0.0),
                        timestamp=_iso_from_unix(tr.get("time")),
                    )
                )
        except Exception:
            pass
        return out[:limit]

    def build_order_payload(self, req: OrderRequest) -> dict[str, Any]:
        sym = req.symbol.upper()
        qty = round_qty_for_asset(sym, AssetClass.CRYPTO, float(req.qty or 0.0))
        ordertype = "market"
        if req.order_type == OrderType.LIMIT:
            ordertype = "limit"
        elif req.order_type == OrderType.STOP:
            ordertype = "stop-loss"
        elif req.order_type == OrderType.STOP_LIMIT:
            ordertype = "stop-loss-limit"

        payload: dict[str, Any] = {
            "pair": normalize_kraken_pair(sym),
            "type": req.side.value,
            "ordertype": ordertype,
            "volume": str(qty),
        }
        if req.order_type in {OrderType.LIMIT, OrderType.STOP_LIMIT} and req.limit_price is not None:
            px = round_price_for_asset(sym, AssetClass.CRYPTO, req.limit_price)
            if req.order_type == OrderType.LIMIT:
                payload["price"] = str(px)
            else:
                payload["price2"] = str(px)
        if req.order_type in {OrderType.STOP, OrderType.STOP_LIMIT} and req.stop_price is not None:
            payload["price"] = str(round_price_for_asset(sym, AssetClass.CRYPTO, req.stop_price))

        if req.meta.get("post_only") and req.order_type == OrderType.LIMIT:
            payload["oflags"] = "post"
        if req.meta.get("leverage"):
            payload["leverage"] = str(req.meta["leverage"])
        if req.meta.get("reduce_only"):
            payload["reduce_only"] = "true"
        if req.stop_loss is not None and req.order_type in {OrderType.MARKET, OrderType.LIMIT}:
            payload["close[ordertype]"] = "stop-loss"
            payload["close[price]"] = str(round_price_for_asset(sym, AssetClass.CRYPTO, req.stop_loss))
        return payload

    async def place_order(self, req: OrderRequest) -> Order:
        payload = self.build_order_payload(req)
        res = await self._private_post("/0/private/AddOrder", payload)
        txids = res.get("txid", [])
        now = datetime.now(timezone.utc).isoformat()
        return Order(
            order_id=txids[0] if txids else f"krk-{uuid.uuid4().hex[:10]}",
            broker=self.adapter_id,
            symbol=req.symbol.upper(),
            asset_class=AssetClass.CRYPTO,
            side=req.side,
            order_type=req.order_type,
            qty=float(req.qty or 0.0),
            limit_price=req.limit_price,
            stop_price=req.stop_price,
            stop_loss=req.stop_loss,
            take_profit=req.take_profit,
            status=OrderStatus.NEW,
            strategy_id=req.strategy_id,
            trade_id=req.trade_id,
            signal_id=req.signal_id,
            created_at=now,
            updated_at=now,
            meta=dict(req.meta),
        )

    async def cancel_order(self, order_id: str) -> Order:
        await self._private_post("/0/private/CancelOrder", {"txid": order_id})
        now = datetime.now(timezone.utc).isoformat()
        return Order(
            order_id=order_id,
            broker=self.adapter_id,
            symbol="",
            asset_class=AssetClass.CRYPTO,
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            qty=0.0,
            status=OrderStatus.CANCELED,
            created_at=now,
            updated_at=now,
        )

    async def close_position(self, symbol: str, reason: str = "manual_close") -> Optional[Order]:
        sym = symbol.upper()
        positions = await self.get_positions()
        pos = next((p for p in positions if p.symbol.upper() == sym), None)
        if not pos or pos.qty <= 0.0:
            return None
        close_side = OrderSide.SELL if pos.side == "long" else OrderSide.BUY
        return await self.place_order(
            OrderRequest(
                symbol=sym,
                side=close_side,
                qty=pos.qty,
                order_type=OrderType.MARKET,
                asset_class=AssetClass.CRYPTO,
                broker=self.adapter_id,
                strategy_id=pos.strategy_id,
                trade_id=pos.trade_id,
                meta={"reason": reason},
            )
        )

    async def sync_stop_order(
        self,
        symbol: str,
        side: str,
        qty: float,
        stop_price: float,
        existing_order_id: Optional[str] = None,
        asset_class: AssetClass = AssetClass.CRYPTO,
    ) -> Optional[str]:
        if not self.is_configured():
            return existing_order_id
        if existing_order_id:
            try:
                await self.cancel_order(existing_order_id)
            except Exception:
                pass
        exit_side = OrderSide.SELL if side == "long" else OrderSide.BUY
        stop_ord = await self.place_order(
            OrderRequest(
                symbol=symbol.upper(),
                side=exit_side,
                qty=qty,
                order_type=OrderType.STOP,
                stop_price=round_price_for_asset(symbol.upper(), AssetClass.CRYPTO, stop_price),
                asset_class=AssetClass.CRYPTO,
                broker=self.adapter_id,
                meta={"reduce_only": True, "reason": "dynamic_stop_sync"},
            )
        )
        return stop_ord.order_id
