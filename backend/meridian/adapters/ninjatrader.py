"""NinjaTrader 8 Automated Trading Interface (ATI / OIF bridge) broker adapter."""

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


def format_oif_command(req: OrderRequest, account: str = "Sim101", order_id: Optional[str] = None) -> str:
    """Format a standard NinjaTrader 8 OIF PLACE command string."""
    action = "BUY" if req.side == OrderSide.BUY else "SELL"
    otype_map = {
        OrderType.MARKET: "MARKET",
        OrderType.LIMIT: "LIMIT",
        OrderType.STOP: "STOP",
        OrderType.STOP_LIMIT: "STOPLIMIT",
    }
    otype = otype_map[req.order_type]
    qty = int(max(1, round(req.qty or 1)))
    limit_px = f"{req.limit_price:.4f}" if req.limit_price is not None else ""
    stop_px = f"{req.stop_price:.4f}" if req.stop_price is not None else ""
    oid = order_id or req.client_order_id or f"MRD-{uuid.uuid4().hex[:8]}"
    # PLACE;<ACCOUNT>;<INSTRUMENT>;<ACTION>;<QTY>;<ORDER TYPE>;<LIMIT PRICE>;<STOP PRICE>;<TIF>;<OCO ID>;<ORDER ID>;<STRATEGY>;<STRATEGY ID>
    return f"PLACE;{account};{req.symbol.upper()};{action};{qty};{otype};{limit_px};{stop_px};DAY;;{oid};{req.strategy_id or ''};"


class NinjaTraderAdapter(BrokerAdapter):
    adapter_id = "ninjatrader"
    display_name = "NinjaTrader 8 (ATI / OIF Bridge)"
    supported_assets = [AssetClass.FUTURES, AssetClass.FOREX, AssetClass.EQUITY]
    capabilities = ["ati_oif_commands", "futures", "forex", "sim_and_live_accounts"]

    def __init__(self, getenv: Callable[[str, str], str] = os.getenv) -> None:
        self.bridge_url = (getenv("NINJATRADER_BRIDGE_URL", "") or "").strip().rstrip("/")
        self.account = (getenv("NINJATRADER_ACCOUNT", "Sim101") or "Sim101").strip()
        self.ati_host = (getenv("NINJATRADER_ATI_HOST", "127.0.0.1") or "127.0.0.1").strip()
        self.ati_port = int((getenv("NINJATRADER_ATI_PORT", "36973") or "36973").strip())

    def is_configured(self) -> bool:
        return bool(self.bridge_url)

    async def health_check(self) -> dict[str, Any]:
        if not self.is_configured():
            return {
                "adapter_id": self.adapter_id,
                "ok": False,
                "configured": False,
                "status": "missing_credentials",
                "detail": "Set NINJATRADER_BRIDGE_URL for HTTP ATI bridge",
                "ati_endpoint": f"{self.ati_host}:{self.ati_port}",
            }
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                r = await client.get(f"{self.bridge_url}/health")
            return {
                "adapter_id": self.adapter_id,
                "ok": r.status_code == 200,
                "configured": True,
                "status": "connected" if r.status_code == 200 else f"http_{r.status_code}",
                "account": self.account,
            }
        except Exception as exc:
            return {"adapter_id": self.adapter_id, "ok": False, "configured": True, "status": "unreachable", "detail": str(exc)}

    async def get_account(self) -> AccountSnapshot:
        if not self.is_configured():
            raise RuntimeError("NinjaTrader bridge URL not configured")
        async with httpx.AsyncClient(timeout=6.0) as client:
            r = await client.get(f"{self.bridge_url}/account/{self.account}")
            r.raise_for_status()
            d = r.json()
        eq = float(d.get("equity", 0.0))
        cash = float(d.get("cash", eq))
        return AccountSnapshot(
            broker=self.adapter_id,
            equity=eq,
            cash=cash,
            buying_power=float(d.get("buying_power", eq)),
            realized_pnl=float(d.get("realized_pnl", 0.0)),
            unrealized_pnl=float(d.get("unrealized_pnl", 0.0)),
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

    async def place_order(self, req: OrderRequest) -> Order:
        if not self.is_configured():
            raise RuntimeError("NinjaTrader bridge URL not configured")
        oid = f"nt8-{uuid.uuid4().hex[:10]}"
        oif = format_oif_command(req, account=self.account, order_id=oid)
        async with httpx.AsyncClient(timeout=6.0) as client:
            r = await client.post(f"{self.bridge_url}/oif", json={"command": oif, "account": self.account})
            r.raise_for_status()
        now = datetime.now(timezone.utc).isoformat()
        return Order(
            order_id=oid,
            broker=self.adapter_id,
            symbol=req.symbol.upper(),
            asset_class=req.asset_class or AssetClass.FUTURES,
            side=req.side,
            order_type=req.order_type,
            qty=float(req.qty or 1),
            status=OrderStatus.NEW,
            strategy_id=req.strategy_id,
            created_at=now,
            updated_at=now,
            meta={"oif_command": oif},
        )

    async def cancel_order(self, order_id: str) -> Order:
        if not self.is_configured():
            raise RuntimeError("NinjaTrader bridge URL not configured")
        oif = f"CANCEL;{self.account};;;;;;;;;{order_id};;"
        async with httpx.AsyncClient(timeout=6.0) as client:
            r = await client.post(f"{self.bridge_url}/oif", json={"command": oif})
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
        if not self.is_configured():
            raise RuntimeError("NinjaTrader bridge URL not configured")
        oif = f"CLOSEPOSITION;{self.account};{symbol.upper()};;;;;;;;;;"
        async with httpx.AsyncClient(timeout=6.0) as client:
            r = await client.post(f"{self.bridge_url}/oif", json={"command": oif})
            r.raise_for_status()
        now = datetime.now(timezone.utc).isoformat()
        return Order(
            order_id=f"nt8-close-{uuid.uuid4().hex[:8]}",
            broker=self.adapter_id,
            symbol=symbol.upper(),
            asset_class=AssetClass.FUTURES,
            side=OrderSide.SELL,
            order_type=OrderType.MARKET,
            qty=0.0,
            status=OrderStatus.NEW,
            reason=reason,
            created_at=now,
            updated_at=now,
        )
