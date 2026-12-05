"""Tradovate Futures REST broker adapter (CME/CBOT/NYMEX/COMEX)."""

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


class TradovateAdapter(BrokerAdapter):
    adapter_id = "tradovate"
    display_name = "Tradovate Futures"
    supported_assets = [AssetClass.FUTURES]
    capabilities = ["cme_futures", "demo_and_live", "low_latency_rest", "oco_brackets"]

    def __init__(self, getenv: Callable[[str, str], str] = os.getenv) -> None:
        self.username = (getenv("TRADOVATE_USERNAME", "") or "").strip()
        self.password = (getenv("TRADOVATE_PASSWORD", "") or "").strip()
        self.cid = (getenv("TRADOVATE_CID", "") or "").strip()
        self.secret = (getenv("TRADOVATE_SECRET", "") or "").strip()
        self.env = (getenv("TRADOVATE_ENV", "demo") or "demo").strip().lower()
        self.base_url = (
            "https://live.tradovateapi.com/v1" if self.env == "live" else "https://demo.tradovateapi.com/v1"
        )
        self._access_token: Optional[str] = None

    def is_configured(self) -> bool:
        return bool(self.username and self.password and self.cid and self.secret)

    async def _authenticate(self) -> str:
        if not self.is_configured():
            raise RuntimeError("Tradovate credentials not configured")
        payload = {
            "name": self.username,
            "password": self.password,
            "appId": "Meridian",
            "appVersion": "0.1.0",
            "cid": int(self.cid) if self.cid.isdigit() else self.cid,
            "sec": self.secret,
        }
        async with httpx.AsyncClient(timeout=8.0) as client:
            r = await client.post(f"{self.base_url}/auth/accesstokenrequest", json=payload)
            r.raise_for_status()
            data = r.json()
        token = data.get("accessToken")
        if not token:
            raise RuntimeError(f"Tradovate auth failed: {data.get('errorText', 'unknown')}")
        self._access_token = token
        return token

    async def health_check(self) -> dict[str, Any]:
        if not self.is_configured():
            return {
                "adapter_id": self.adapter_id,
                "ok": False,
                "configured": False,
                "status": "missing_credentials",
                "detail": "Set TRADOVATE_USERNAME, TRADOVATE_PASSWORD, TRADOVATE_CID, TRADOVATE_SECRET",
            }
        try:
            await self._authenticate()
            return {"adapter_id": self.adapter_id, "ok": True, "configured": True, "status": "connected", "env": self.env}
        except Exception as exc:
            return {"adapter_id": self.adapter_id, "ok": False, "configured": True, "status": "error", "detail": str(exc)}

    async def get_account(self) -> AccountSnapshot:
        token = self._access_token or await self._authenticate()
        async with httpx.AsyncClient(timeout=6.0) as client:
            r = await client.get(f"{self.base_url}/cashBalance/list", headers={"Authorization": f"Bearer {token}"})
            r.raise_for_status()
            rows = r.json()
        bal = float(rows[0].get("amount", 0.0)) if rows else 0.0
        return AccountSnapshot(
            broker=self.adapter_id,
            equity=bal,
            cash=bal,
            buying_power=bal,
            realized_pnl=0.0,
            unrealized_pnl=0.0,
            day_pnl=0.0,
            day_start_equity=bal,
            drawdown_pct=0.0,
            gross_exposure=0.0,
            leverage=0.0,
            updated_at=datetime.now(timezone.utc).isoformat(),
        )

    async def get_positions(self) -> list[Position]:
        return []

    async def get_orders(self, limit: int = 100) -> list[Order]:
        return []

    async def get_fills(self, limit: int = 100) -> list[Fill]:
        return []

    async def place_order(self, req: OrderRequest) -> Order:
        token = self._access_token or await self._authenticate()
        payload = {
            "accountSpec": self.username,
            "action": "Buy" if req.side == OrderSide.BUY else "Sell",
            "symbol": req.symbol.upper(),
            "orderQty": int(max(1, round(req.qty or 1))),
            "orderType": "Limit" if req.order_type == OrderType.LIMIT else "Market",
            "isAutomated": True,
            **({"price": req.limit_price} if req.limit_price is not None else {}),
        }
        async with httpx.AsyncClient(timeout=8.0) as client:
            r = await client.post(
                f"{self.base_url}/order/placeorder",
                json=payload,
                headers={"Authorization": f"Bearer {token}"},
            )
            r.raise_for_status()
            data = r.json()
        now = datetime.now(timezone.utc).isoformat()
        return Order(
            order_id=str(data.get("orderId", f"tvt-{uuid.uuid4().hex[:10]}")),
            broker=self.adapter_id,
            symbol=req.symbol.upper(),
            asset_class=AssetClass.FUTURES,
            side=req.side,
            order_type=req.order_type,
            qty=float(req.qty or 1),
            status=OrderStatus.NEW,
            strategy_id=req.strategy_id,
            created_at=now,
            updated_at=now,
        )

    async def cancel_order(self, order_id: str) -> Order:
        token = self._access_token or await self._authenticate()
        async with httpx.AsyncClient(timeout=6.0) as client:
            r = await client.post(
                f"{self.base_url}/order/cancelorder",
                json={"orderId": int(order_id) if order_id.isdigit() else order_id},
                headers={"Authorization": f"Bearer {token}"},
            )
            r.raise_for_status()
        now = datetime.now(timezone.utc).isoformat()
        return Order(
            order_id=order_id,
            broker=self.adapter_id,
            symbol="",
            asset_class=AssetClass.FUTURES,
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            qty=0.0,
            status=OrderStatus.CANCELED,
            created_at=now,
            updated_at=now,
        )

    async def close_position(self, symbol: str, reason: str = "manual_close") -> Optional[Order]:
        return None
