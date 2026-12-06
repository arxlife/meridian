"""TastyTrade Open API broker adapter (equities, single/multi-leg options, futures)."""

from __future__ import annotations

import os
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
from meridian.risk.asset_rules import is_occ_option_symbol


def _tasty_instr_type(ac: AssetClass, sym: str) -> str:
    if ac == AssetClass.OPTIONS or is_occ_option_symbol(sym):
        return "Equity Option"
    if ac == AssetClass.FUTURES:
        return "Future"
    return "Equity"


class TastyTradeAdapter(BrokerAdapter):
    adapter_id = "tastytrade"
    display_name = "TastyTrade Open API"
    supported_assets = [AssetClass.EQUITY, AssetClass.OPTIONS, AssetClass.FUTURES]
    capabilities = ["single_leg_options", "multi_leg_options", "equities", "futures", "sandbox_and_prod"]

    def __init__(self, getenv: Callable[[str, str], str] = os.getenv) -> None:
        self.username = (getenv("TASTYTRADE_USERNAME", "") or "").strip()
        self.password = (getenv("TASTYTRADE_PASSWORD", "") or "").strip()
        self.account = (getenv("TASTYTRADE_ACCOUNT", "") or "").strip()
        self.env = (getenv("TASTYTRADE_ENV", "sandbox") or "sandbox").strip().lower()
        self.base_url = (
            "https://api.tastyworks.com" if self.env == "live" else "https://api.cert.tastyworks.com"
        )
        self._session_token: Optional[str] = None

    def is_configured(self) -> bool:
        return bool(self.username and self.password and self.account)

    async def _login(self) -> str:
        if not self.is_configured():
            raise RuntimeError("TastyTrade credentials not configured")
        async with httpx.AsyncClient(timeout=8.0) as client:
            r = await client.post(
                f"{self.base_url}/sessions",
                json={"login": self.username, "password": self.password, "remember-me": True},
            )
            r.raise_for_status()
            data = r.json().get("data", {})
        token = data.get("session-token")
        if not token:
            raise RuntimeError("TastyTrade login failed: missing session-token")
        self._session_token = token
        return token

    async def health_check(self) -> dict[str, Any]:
        if not self.is_configured():
            return {
                "adapter_id": self.adapter_id,
                "ok": False,
                "configured": False,
                "status": "missing_credentials",
                "detail": "Set TASTYTRADE_USERNAME, TASTYTRADE_PASSWORD, TASTYTRADE_ACCOUNT",
            }
        try:
            await self._login()
            return {"adapter_id": self.adapter_id, "ok": True, "configured": True, "status": "connected", "env": self.env}
        except Exception as exc:
            return {"adapter_id": self.adapter_id, "ok": False, "configured": True, "status": "error", "detail": str(exc)}

    async def get_account(self) -> AccountSnapshot:
        token = self._session_token or await self._login()
        async with httpx.AsyncClient(timeout=6.0) as client:
            r = await client.get(
                f"{self.base_url}/accounts/{self.account}/balances",
                headers={"Authorization": token},
            )
            r.raise_for_status()
            d = r.json().get("data", {})
        eq = float(d.get("net-liquidating-value", 0.0))
        cash = float(d.get("cash-balance", 0.0))
        bp = float(d.get("equity-buying-power", 0.0))
        return AccountSnapshot(
            broker=self.adapter_id,
            equity=eq,
            cash=cash,
            buying_power=bp,
            realized_pnl=0.0,
            unrealized_pnl=0.0,
            day_pnl=0.0,
            day_start_equity=eq,
            drawdown_pct=0.0,
            gross_exposure=0.0,
            leverage=0.0,
            updated_at=datetime.now(timezone.utc).isoformat(),
        )

    async def get_positions(self) -> list[Position]:
        if not self.is_configured():
            return []
        token = self._session_token or await self._login()
        try:
            async with httpx.AsyncClient(timeout=6.0) as client:
                r = await client.get(
                    f"{self.base_url}/accounts/{self.account}/positions",
                    headers={"Authorization": token},
                )
                r.raise_for_status()
                items = r.json().get("data", {}).get("items", [])
        except Exception:
            return []
        now = datetime.now(timezone.utc).isoformat()
        out: list[Position] = []
        for p in items or []:
            qty = abs(float(p.get("quantity", 0.0)))
            if qty <= 0.0:
                continue
            sym = str(p.get("symbol", "")).upper()
            itype = str(p.get("instrument-type", "Equity"))
            ac = (
                AssetClass.OPTIONS
                if "Option" in itype or is_occ_option_symbol(sym)
                else (AssetClass.FUTURES if "Future" in itype else AssetClass.EQUITY)
            )
            direction = "short" if str(p.get("quantity-direction", "Long")).lower() == "short" else "long"
            entry = float(p.get("average-open-price", 0.0))
            mkt = float(p.get("close-price", entry))
            out.append(
                Position(
                    symbol=sym,
                    asset_class=ac,
                    broker=self.adapter_id,
                    qty=qty,
                    side=direction,
                    avg_entry_price=entry,
                    market_price=mkt,
                    contract_multiplier=float(p.get("multiplier") or (100.0 if ac == AssetClass.OPTIONS else 1.0)),
                    unrealized_pnl=0.0,
                    opened_at=str(p.get("created-at", now)),
                    updated_at=now,
                )
            )
        return out

    async def get_orders(self, limit: int = 100) -> list[Order]:
        if not self.is_configured():
            return []
        token = self._session_token or await self._login()
        try:
            async with httpx.AsyncClient(timeout=6.0) as client:
                r = await client.get(
                    f"{self.base_url}/accounts/{self.account}/orders/live",
                    headers={"Authorization": token},
                )
                r.raise_for_status()
                items = r.json().get("data", {}).get("items", [])
        except Exception:
            return []
        now = datetime.now(timezone.utc).isoformat()
        status_map = {"Filled": OrderStatus.FILLED, "Cancelled": OrderStatus.CANCELED, "Rejected": OrderStatus.REJECTED}
        out: list[Order] = []
        for o in (items or [])[:limit]:
            legs = o.get("legs", [])
            leg0 = legs[0] if legs else {}
            sym = str(leg0.get("symbol", "")).upper()
            act = str(leg0.get("action", "Buy to Open"))
            out.append(
                Order(
                    order_id=str(o.get("id", "")),
                    broker=self.adapter_id,
                    symbol=sym,
                    asset_class=AssetClass.OPTIONS if "Option" in str(leg0.get("instrument-type", "")) else AssetClass.EQUITY,
                    side=OrderSide.BUY if "Buy" in act else OrderSide.SELL,
                    order_type=OrderType.LIMIT if o.get("order-type") == "Limit" else OrderType.MARKET,
                    qty=float(leg0.get("quantity") or 1),
                    limit_price=float(o["price"]) if o.get("price") else None,
                    status=status_map.get(str(o.get("status", "Live")), OrderStatus.NEW),
                    created_at=str(o.get("received-at", now)),
                    updated_at=now,
                )
            )
        return out

    async def get_fills(self, limit: int = 100) -> list[Fill]:
        if not self.is_configured():
            return []
        token = self._session_token or await self._login()
        try:
            async with httpx.AsyncClient(timeout=6.0) as client:
                r = await client.get(
                    f"{self.base_url}/accounts/{self.account}/transactions",
                    params={"per-page": limit, "type": "Trade"},
                    headers={"Authorization": token},
                )
                r.raise_for_status()
                items = r.json().get("data", {}).get("items", [])
        except Exception:
            return []
        now = datetime.now(timezone.utc).isoformat()
        out: list[Fill] = []
        for t in (items or [])[:limit]:
            sym = str(t.get("symbol", "")).upper()
            out.append(
                Fill(
                    fill_id=str(t.get("id", f"tt-f-{uuid.uuid4().hex[:8]}")),
                    order_id=str(t.get("order-id", "")),
                    broker=self.adapter_id,
                    symbol=sym,
                    asset_class=AssetClass.OPTIONS if is_occ_option_symbol(sym) else AssetClass.EQUITY,
                    side=OrderSide.BUY if "Buy" in str(t.get("action", "Buy")) else OrderSide.SELL,
                    qty=abs(float(t.get("quantity") or 0.0)),
                    price=float(t.get("price") or 0.0),
                    commission=abs(float(t.get("commission") or 0.0)),
                    realized_pnl=0.0,
                    timestamp=str(t.get("executed-at", now)),
                )
            )
        return out

    def build_order_payload(self, req: OrderRequest) -> dict[str, Any]:
        ac = req.asset_class or (AssetClass.OPTIONS if is_occ_option_symbol(req.symbol) else AssetClass.EQUITY)
        instr_type = _tasty_instr_type(ac, req.symbol)
        explicit_action = req.meta.get("action") if req.meta else None
        if explicit_action:
            action = str(explicit_action)
        else:
            action = "Buy to Open" if req.side == OrderSide.BUY else "Sell to Close"
        return {
            "order-type": "Limit" if req.order_type == OrderType.LIMIT else "Market",
            "time-in-force": "Day",
            **({"price": str(req.limit_price), "price-effect": "Debit" if req.side == OrderSide.BUY else "Credit"} if req.limit_price else {}),
            "legs": [
                {
                    "instrument-type": instr_type,
                    "symbol": req.symbol.upper(),
                    "quantity": int(max(1, round(req.qty or 1))),
                    "action": action,
                }
            ],
        }

    def build_multi_leg_payload(
        self,
        legs: list[OrderRequest],
        limit_price: Optional[float] = None,
        price_effect: str = "Debit",
    ) -> dict[str, Any]:
        formatted_legs = []
        for idx, leg in enumerate(legs):
            ac = leg.asset_class or (AssetClass.OPTIONS if is_occ_option_symbol(leg.symbol) else AssetClass.EQUITY)
            action = (
                str(leg.meta["action"])
                if leg.meta and leg.meta.get("action")
                else ("Buy to Open" if leg.side == OrderSide.BUY else "Sell to Open")
            )
            formatted_legs.append(
                {
                    "instrument-type": _tasty_instr_type(ac, leg.symbol),
                    "symbol": leg.symbol.upper(),
                    "quantity": int(max(1, round(leg.qty or 1))),
                    "action": action,
                }
            )
        payload: dict[str, Any] = {
            "order-type": "Limit" if limit_price is not None else "Market",
            "time-in-force": "Day",
            "legs": formatted_legs,
        }
        if limit_price is not None:
            payload["price"] = str(round(limit_price, 2))
            payload["price-effect"] = price_effect
        return payload

    async def place_order(self, req: OrderRequest) -> Order:
        token = self._session_token or await self._login()
        payload = self.build_order_payload(req)
        async with httpx.AsyncClient(timeout=8.0) as client:
            r = await client.post(
                f"{self.base_url}/accounts/{self.account}/orders",
                json=payload,
                headers={"Authorization": token},
            )
            r.raise_for_status()
            data = r.json().get("data", {}).get("order", {})
        now = datetime.now(timezone.utc).isoformat()
        return Order(
            order_id=str(data.get("id", f"tasty-{uuid.uuid4().hex[:10]}")),
            broker=self.adapter_id,
            symbol=req.symbol.upper(),
            asset_class=req.asset_class or (AssetClass.OPTIONS if is_occ_option_symbol(req.symbol) else AssetClass.EQUITY),
            side=req.side,
            order_type=req.order_type,
            qty=float(req.qty or 1),
            limit_price=req.limit_price,
            stop_loss=req.stop_loss,
            take_profit=req.take_profit,
            status=OrderStatus.NEW,
            strategy_id=req.strategy_id,
            trade_id=req.trade_id,
            signal_id=req.signal_id,
            created_at=now,
            updated_at=now,
        )

    async def place_multi_leg_order(
        self,
        legs: list[OrderRequest],
        limit_price: Optional[float] = None,
        meta: Optional[dict[str, Any]] = None,
    ) -> list[Order]:
        token = self._session_token or await self._login()
        effect = str((meta or {}).get("price_effect", "Debit"))
        payload = self.build_multi_leg_payload(legs, limit_price=limit_price, price_effect=effect)
        async with httpx.AsyncClient(timeout=8.0) as client:
            r = await client.post(
                f"{self.base_url}/accounts/{self.account}/orders",
                json=payload,
                headers={"Authorization": token},
            )
            r.raise_for_status()
            data = r.json().get("data", {}).get("order", {})
        oid = str(data.get("id", f"tasty-spr-{uuid.uuid4().hex[:8]}"))
        now = datetime.now(timezone.utc).isoformat()
        return [
            Order(
                order_id=f"{oid}-L{idx + 1}",
                broker=self.adapter_id,
                symbol=leg.symbol.upper(),
                asset_class=leg.asset_class or AssetClass.OPTIONS,
                side=leg.side,
                order_type=OrderType.LIMIT if limit_price is not None else OrderType.MARKET,
                qty=float(leg.qty or 1),
                limit_price=limit_price,
                status=OrderStatus.NEW,
                strategy_id=leg.strategy_id,
                trade_id=leg.trade_id,
                created_at=now,
                updated_at=now,
                meta={"multi_leg_order_id": oid, **(meta or {})},
            )
            for idx, leg in enumerate(legs)
        ]

    async def cancel_order(self, order_id: str) -> Order:
        token = self._session_token or await self._login()
        async with httpx.AsyncClient(timeout=6.0) as client:
            r = await client.delete(
                f"{self.base_url}/accounts/{self.account}/orders/{order_id}",
                headers={"Authorization": token},
            )
            r.raise_for_status()
        now = datetime.now(timezone.utc).isoformat()
        return Order(
            order_id=order_id,
            broker=self.adapter_id,
            symbol="",
            asset_class=AssetClass.EQUITY,
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            qty=0.0,
            status=OrderStatus.CANCELED,
            created_at=now,
            updated_at=now,
        )

    async def close_position(self, symbol: str, reason: str = "manual_close") -> Optional[Order]:
        if not self.is_configured():
            return None
        positions = await self.get_positions()
        pos = next((p for p in positions if p.symbol.upper() == symbol.upper()), None)
        if not pos or pos.qty <= 0:
            return None
        close_side = OrderSide.SELL if pos.side == "long" else OrderSide.BUY
        action = "Sell to Close" if pos.side == "long" else "Buy to Close"
        return await self.place_order(
            OrderRequest(
                symbol=pos.symbol,
                side=close_side,
                qty=pos.qty,
                order_type=OrderType.MARKET,
                asset_class=pos.asset_class,
                broker=self.adapter_id,
                meta={"reason": reason, "action": action},
            )
        )
