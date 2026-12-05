"""TastyTrade Open API broker adapter (equities, options, futures)."""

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


class TastyTradeAdapter(BrokerAdapter):
    adapter_id = "tastytrade"
    display_name = "TastyTrade Open API"
    supported_assets = [AssetClass.EQUITY, AssetClass.OPTIONS, AssetClass.FUTURES]
    capabilities = ["multi_leg_options", "equities", "futures", "sandbox_and_prod"]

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
        return []

    async def get_orders(self, limit: int = 100) -> list[Order]:
        return []

    async def get_fills(self, limit: int = 100) -> list[Fill]:
        return []

    def build_order_payload(self, req: OrderRequest) -> dict[str, Any]:
        instr_type = "Equity Option" if req.asset_class == AssetClass.OPTIONS else ("Future" if req.asset_class == AssetClass.FUTURES else "Equity")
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
            asset_class=req.asset_class or AssetClass.EQUITY,
            side=req.side,
            order_type=req.order_type,
            qty=float(req.qty or 1),
            status=OrderStatus.NEW,
            strategy_id=req.strategy_id,
            created_at=now,
            updated_at=now,
        )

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
        return None
