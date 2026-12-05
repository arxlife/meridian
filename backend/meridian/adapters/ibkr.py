"""Interactive Brokers (IBKR) Client Portal REST + TWS/IBG broker adapter."""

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


class IBKRAdapter(BrokerAdapter):
    adapter_id = "ibkr"
    display_name = "Interactive Brokers (IBKR CPAPI)"
    supported_assets = [AssetClass.EQUITY, AssetClass.FUTURES, AssetClass.OPTIONS, AssetClass.FOREX]
    capabilities = ["equities", "futures", "options", "forex", "portfolio_margin", "tws_bridge"]

    def __init__(self, getenv: Callable[[str, str], str] = os.getenv) -> None:
        self.base_url = (getenv("IBKR_BASE_URL", "") or "").strip().rstrip("/")
        self.account_id = (getenv("IBKR_ACCOUNT_ID", "") or "").strip()
        self.tws_host = (getenv("IBKR_TWS_HOST", "127.0.0.1") or "127.0.0.1").strip()
        self.tws_port = int((getenv("IBKR_TWS_PORT", "7497") or "7497").strip())

    def is_configured(self) -> bool:
        return bool(self.base_url and self.account_id)

    async def health_check(self) -> dict[str, Any]:
        if not self.is_configured():
            return {
                "adapter_id": self.adapter_id,
                "ok": False,
                "configured": False,
                "status": "missing_credentials",
                "detail": "Set IBKR_BASE_URL and IBKR_ACCOUNT_ID (Client Portal Gateway)",
            }
        try:
            async with httpx.AsyncClient(timeout=5.0, verify=False) as client:
                r = await client.post(f"{self.base_url}/iserver/auth/status")
            if r.status_code == 200:
                data = r.json()
                return {
                    "adapter_id": self.adapter_id,
                    "ok": bool(data.get("authenticated")),
                    "configured": True,
                    "status": "authenticated" if data.get("authenticated") else "unauthenticated",
                    "tws": f"{self.tws_host}:{self.tws_port}",
                }
            return {"adapter_id": self.adapter_id, "ok": False, "configured": True, "status": f"http_{r.status_code}"}
        except Exception as exc:
            return {"adapter_id": self.adapter_id, "ok": False, "configured": True, "status": "unreachable", "detail": str(exc)}

    async def get_account(self) -> AccountSnapshot:
        if not self.is_configured():
            raise RuntimeError("IBKR credentials not configured")
        async with httpx.AsyncClient(timeout=6.0, verify=False) as client:
            r = await client.get(f"{self.base_url}/portfolio/{self.account_id}/summary")
            r.raise_for_status()
            d = r.json()
        eq = float(d.get("netliquidation", {}).get("amount", 0.0))
        cash = float(d.get("totalcashvalue", {}).get("amount", 0.0))
        bp = float(d.get("buyingpower", {}).get("amount", 0.0))
        gross = float(d.get("grosspositionvalue", {}).get("amount", 0.0))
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
            gross_exposure=gross,
            leverage=(gross / eq) if eq > 0 else 0.0,
            updated_at=datetime.now(timezone.utc).isoformat(),
        )

    async def get_positions(self) -> list[Position]:
        if not self.is_configured():
            return []
        async with httpx.AsyncClient(timeout=6.0, verify=False) as client:
            r = await client.get(f"{self.base_url}/portfolio/{self.account_id}/positions/0")
            r.raise_for_status()
            rows = r.json()
        now = datetime.now(timezone.utc).isoformat()
        return [
            Position(
                symbol=str(p.get("contractDesc", p.get("ticker", "UNKNOWN"))),
                asset_class=AssetClass.EQUITY,
                broker=self.adapter_id,
                qty=abs(float(p.get("position", 0.0))),
                side="long" if float(p.get("position", 0.0)) >= 0 else "short",
                avg_entry_price=float(p.get("avgPrice", 0.0)),
                market_price=float(p.get("mktPrice", 0.0)),
                unrealized_pnl=float(p.get("unrealizedPnl", 0.0)),
                opened_at=now,
                updated_at=now,
            )
            for p in rows
        ]

    async def get_orders(self, limit: int = 100) -> list[Order]:
        return []

    async def get_fills(self, limit: int = 100) -> list[Fill]:
        return []

    async def place_order(self, req: OrderRequest) -> Order:
        if not self.is_configured():
            raise RuntimeError("IBKR credentials not configured")
        payload = {
            "orders": [
                {
                    "acctId": self.account_id,
                    "ticker": req.symbol.upper(),
                    "orderType": "LMT" if req.order_type == OrderType.LIMIT else "MKT",
                    "side": req.side.value.upper(),
                    "quantity": float(req.qty or 0.0),
                    "tif": "DAY",
                    **({"price": req.limit_price} if req.limit_price is not None else {}),
                }
            ]
        }
        async with httpx.AsyncClient(timeout=8.0, verify=False) as client:
            r = await client.post(f"{self.base_url}/iserver/account/{self.account_id}/orders", json=payload)
            r.raise_for_status()
            resp = r.json()
        oid = resp[0].get("order_id") if isinstance(resp, list) and resp else f"ibkr-{uuid.uuid4().hex[:10]}"
        now = datetime.now(timezone.utc).isoformat()
        return Order(
            order_id=str(oid),
            broker=self.adapter_id,
            symbol=req.symbol.upper(),
            asset_class=req.asset_class or AssetClass.EQUITY,
            side=req.side,
            order_type=req.order_type,
            qty=float(req.qty or 0.0),
            status=OrderStatus.NEW,
            strategy_id=req.strategy_id,
            created_at=now,
            updated_at=now,
        )

    async def cancel_order(self, order_id: str) -> Order:
        if not self.is_configured():
            raise RuntimeError("IBKR credentials not configured")
        async with httpx.AsyncClient(timeout=6.0, verify=False) as client:
            r = await client.delete(f"{self.base_url}/iserver/account/{self.account_id}/order/{order_id}")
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
