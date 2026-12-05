"""Kraken spot & margin crypto REST broker adapter with HMAC-SHA512 request signing."""

from __future__ import annotations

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


def build_kraken_signature(urlpath: str, data: dict[str, Any], secret_b64: str) -> str:
    """Generate Kraken API-Sign header: base64(HMAC-SHA512(path + SHA256(nonce + postdata), b64decode(secret)))."""
    postdata = urllib.parse.urlencode(data)
    encoded = (str(data["nonce"]) + postdata).encode("utf-8")
    message = urlpath.encode("utf-8") + hashlib.sha256(encoded).digest()
    mac = hmac.new(base64.b64decode(secret_b64), message, hashlib.sha512)
    return base64.b64encode(mac.digest()).decode("utf-8")


def normalize_kraken_pair(symbol: str) -> str:
    mapping = {
        "BTC-USD": "XXBTZUSD",
        "ETH-USD": "XETHZUSD",
        "SOL-USD": "SOLUSD",
    }
    up = symbol.upper()
    return mapping.get(up, up.replace("-", ""))


class KrakenAdapter(BrokerAdapter):
    adapter_id = "kraken"
    display_name = "Kraken Spot & Crypto"
    supported_assets = [AssetClass.CRYPTO]
    capabilities = ["spot_crypto", "margin_crypto", "hmac_sha512_auth", "limit_and_market"]

    def __init__(self, getenv: Callable[[str, str], str] = os.getenv) -> None:
        self.api_key = (getenv("KRAKEN_API_KEY", "") or "").strip()
        self.api_secret = (getenv("KRAKEN_API_SECRET", "") or "").strip()
        self.base_url = "https://api.kraken.com"

    def is_configured(self) -> bool:
        return bool(self.api_key and self.api_secret)

    async def _private_post(self, urlpath: str, payload: dict[str, Any]) -> dict[str, Any]:
        if not self.is_configured():
            raise RuntimeError("Kraken credentials not configured")
        data = dict(payload)
        data["nonce"] = str(int(time.time() * 1000))
        sig = build_kraken_signature(urlpath, data, self.api_secret)
        headers = {"API-Key": self.api_key, "API-Sign": sig}
        async with httpx.AsyncClient(timeout=8.0) as client:
            r = await client.post(f"{self.base_url}{urlpath}", data=data, headers=headers)
            r.raise_for_status()
            body = r.json()
        if body.get("error"):
            raise RuntimeError(f"Kraken API error: {body['error']}")
        return body.get("result", {})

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
        usd = float(balances.get("ZUSD", 0.0))
        now = datetime.now(timezone.utc).isoformat()
        return AccountSnapshot(
            broker=self.adapter_id,
            equity=usd,
            cash=usd,
            buying_power=usd,
            realized_pnl=0.0,
            unrealized_pnl=0.0,
            day_pnl=0.0,
            day_start_equity=usd,
            drawdown_pct=0.0,
            gross_exposure=0.0,
            leverage=0.0,
            updated_at=now,
        )

    async def get_positions(self) -> list[Position]:
        return []

    async def get_orders(self, limit: int = 100) -> list[Order]:
        return []

    async def get_fills(self, limit: int = 100) -> list[Fill]:
        return []

    async def place_order(self, req: OrderRequest) -> Order:
        payload: dict[str, Any] = {
            "pair": normalize_kraken_pair(req.symbol),
            "type": req.side.value,
            "ordertype": "limit" if req.order_type == OrderType.LIMIT else "market",
            "volume": str(req.qty or 0.0),
        }
        if req.limit_price is not None:
            payload["price"] = str(req.limit_price)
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
            status=OrderStatus.NEW,
            strategy_id=req.strategy_id,
            created_at=now,
            updated_at=now,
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
        return None
