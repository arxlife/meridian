"""Alpaca Trading v2 REST broker adapter (equities, crypto, options)."""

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


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class AlpacaAdapter(BrokerAdapter):
    adapter_id = "alpaca"
    display_name = "Alpaca Markets (v2 REST)"
    supported_assets = [AssetClass.EQUITY, AssetClass.CRYPTO, AssetClass.OPTIONS]
    capabilities = ["equities", "crypto", "options", "paper_and_live", "bracket_orders"]

    def __init__(self, getenv: Callable[[str, str], str] = os.getenv) -> None:
        self.api_key = (getenv("APCA_API_KEY_ID", "") or "").strip()
        self.api_secret = (getenv("APCA_API_SECRET_KEY", "") or "").strip()
        self.base_url = (getenv("APCA_API_BASE_URL", "https://paper-api.alpaca.markets") or "https://paper-api.alpaca.markets").rstrip("/")

    def is_configured(self) -> bool:
        return bool(self.api_key and self.api_secret)

    def _headers(self) -> dict[str, str]:
        return {
            "APCA-API-KEY-ID": self.api_key,
            "APCA-API-SECRET-KEY": self.api_secret,
            "Content-Type": "application/json",
        }

    @staticmethod
    def normalize_symbol(symbol: str) -> str:
        up = symbol.upper()
        if up.endswith("-USD"):
            return up.replace("-USD", "/USD")
        return up

    def build_order_payload(self, req: OrderRequest) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "symbol": self.normalize_symbol(req.symbol),
            "qty": str(req.qty),
            "side": req.side.value,
            "type": req.order_type.value,
            "time_in_force": "gtc" if req.asset_class == AssetClass.CRYPTO else "day",
        }
        if req.limit_price is not None:
            payload["limit_price"] = str(req.limit_price)
        if req.stop_price is not None:
            payload["stop_price"] = str(req.stop_price)
        if req.client_order_id:
            payload["client_order_id"] = req.client_order_id
        return payload

    async def health_check(self) -> dict[str, Any]:
        if not self.is_configured():
            return {
                "adapter_id": self.adapter_id,
                "ok": False,
                "configured": False,
                "status": "missing_credentials",
                "detail": "Set APCA_API_KEY_ID and APCA_API_SECRET_KEY",
            }
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                r = await client.get(f"{self.base_url}/v2/account", headers=self._headers())
            if r.status_code == 200:
                data = r.json()
                return {
                    "adapter_id": self.adapter_id,
                    "ok": True,
                    "configured": True,
                    "status": "connected",
                    "account_status": data.get("status"),
                    "base_url": self.base_url,
                }
            return {
                "adapter_id": self.adapter_id,
                "ok": False,
                "configured": True,
                "status": f"http_{r.status_code}",
                "detail": r.text[:200],
            }
        except Exception as exc:
            return {
                "adapter_id": self.adapter_id,
                "ok": False,
                "configured": True,
                "status": "unreachable",
                "detail": str(exc),
            }

    async def get_account(self) -> AccountSnapshot:
        if not self.is_configured():
            raise RuntimeError("Alpaca credentials not configured")
        async with httpx.AsyncClient(timeout=6.0) as client:
            r = await client.get(f"{self.base_url}/v2/account", headers=self._headers())
            r.raise_for_status()
            d = r.json()
        eq = float(d.get("equity", 0.0))
        last_eq = float(d.get("last_equity", eq))
        cash = float(d.get("cash", 0.0))
        bp = float(d.get("buying_power", 0.0))
        gross = float(d.get("long_market_value", 0.0)) + abs(float(d.get("short_market_value", 0.0)))
        return AccountSnapshot(
            broker=self.adapter_id,
            equity=eq,
            cash=cash,
            buying_power=bp,
            realized_pnl=0.0,
            unrealized_pnl=0.0,
            day_pnl=round(eq - last_eq, 2),
            day_start_equity=last_eq,
            drawdown_pct=max(0.0, (last_eq - eq) / last_eq) if last_eq > 0 else 0.0,
            gross_exposure=gross,
            leverage=(gross / eq) if eq > 0 else 0.0,
            updated_at=_now_iso(),
        )

    async def get_positions(self) -> list[Position]:
        if not self.is_configured():
            return []
        async with httpx.AsyncClient(timeout=6.0) as client:
            r = await client.get(f"{self.base_url}/v2/positions", headers=self._headers())
            r.raise_for_status()
            rows = r.json()
        now = _now_iso()
        out: list[Position] = []
        for p in rows:
            qty = abs(float(p["qty"]))
            side = "long" if p.get("side", "long") == "long" else "short"
            out.append(
                Position(
                    symbol=p["symbol"],
                    asset_class=AssetClass.CRYPTO if "/" in p["symbol"] else AssetClass.EQUITY,
                    broker=self.adapter_id,
                    qty=qty,
                    side=side,
                    avg_entry_price=float(p["avg_entry_price"]),
                    market_price=float(p["current_price"]),
                    unrealized_pnl=float(p["unrealized_pl"]),
                    opened_at=now,
                    updated_at=now,
                )
            )
        return out

    async def get_orders(self, limit: int = 100) -> list[Order]:
        if not self.is_configured():
            return []
        async with httpx.AsyncClient(timeout=6.0) as client:
            r = await client.get(f"{self.base_url}/v2/orders", params={"status": "all", "limit": limit}, headers=self._headers())
            r.raise_for_status()
            rows = r.json()
        out: list[Order] = []
        for o in rows:
            status_map = {"filled": OrderStatus.FILLED, "canceled": OrderStatus.CANCELED, "rejected": OrderStatus.REJECTED, "partially_filled": OrderStatus.PARTIALLY_FILLED}
            out.append(
                Order(
                    order_id=o["id"],
                    client_order_id=o.get("client_order_id"),
                    broker=self.adapter_id,
                    symbol=o["symbol"],
                    asset_class=AssetClass.CRYPTO if "/" in o["symbol"] else AssetClass.EQUITY,
                    side=OrderSide(o["side"]),
                    order_type=OrderType(o["type"]),
                    qty=float(o["qty"]),
                    filled_qty=float(o.get("filled_qty") or 0.0),
                    avg_fill_price=float(o["filled_avg_price"]) if o.get("filled_avg_price") else None,
                    status=status_map.get(o["status"], OrderStatus.NEW),
                    created_at=o["created_at"],
                    updated_at=o["updated_at"],
                )
            )
        return out

    async def get_fills(self, limit: int = 100) -> list[Fill]:
        return []

    async def place_order(self, req: OrderRequest) -> Order:
        if not self.is_configured():
            raise RuntimeError("Alpaca credentials not configured")
        payload = self.build_order_payload(req)
        async with httpx.AsyncClient(timeout=8.0) as client:
            r = await client.post(f"{self.base_url}/v2/orders", json=payload, headers=self._headers())
            r.raise_for_status()
            o = r.json()
        return Order(
            order_id=o.get("id", f"alp-{uuid.uuid4().hex[:10]}"),
            client_order_id=o.get("client_order_id"),
            broker=self.adapter_id,
            symbol=req.symbol.upper(),
            asset_class=req.asset_class or AssetClass.EQUITY,
            side=req.side,
            order_type=req.order_type,
            qty=float(req.qty or 0.0),
            status=OrderStatus.NEW,
            strategy_id=req.strategy_id,
            created_at=_now_iso(),
            updated_at=_now_iso(),
        )

    async def cancel_order(self, order_id: str) -> Order:
        if not self.is_configured():
            raise RuntimeError("Alpaca credentials not configured")
        async with httpx.AsyncClient(timeout=6.0) as client:
            r = await client.delete(f"{self.base_url}/v2/orders/{order_id}", headers=self._headers())
            r.raise_for_status()
        return Order(
            order_id=order_id,
            broker=self.adapter_id,
            symbol="",
            asset_class=AssetClass.EQUITY,
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            qty=0.0,
            status=OrderStatus.CANCELED,
            created_at=_now_iso(),
            updated_at=_now_iso(),
        )

    async def close_position(self, symbol: str, reason: str = "manual_close") -> Optional[Order]:
        if not self.is_configured():
            raise RuntimeError("Alpaca credentials not configured")
        sym = self.normalize_symbol(symbol)
        async with httpx.AsyncClient(timeout=6.0) as client:
            r = await client.delete(f"{self.base_url}/v2/positions/{sym}", headers=self._headers())
            if r.status_code == 404:
                return None
            r.raise_for_status()
            o = r.json()
        return Order(
            order_id=o.get("id", f"alp-{uuid.uuid4().hex[:10]}"),
            broker=self.adapter_id,
            symbol=symbol.upper(),
            asset_class=AssetClass.EQUITY,
            side=OrderSide(o.get("side", "sell")),
            order_type=OrderType.MARKET,
            qty=float(o.get("qty", 0.0)),
            status=OrderStatus.NEW,
            reason=reason,
            created_at=_now_iso(),
            updated_at=_now_iso(),
        )
