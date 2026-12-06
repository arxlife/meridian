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
        up = symbol.upper().strip()
        if up.endswith("-USD"):
            return up.replace("-USD", "/USD")
        return up.replace(" ", "")

    @staticmethod
    def _classify_symbol(symbol: str) -> AssetClass:
        from meridian.risk.asset_rules import is_occ_option_symbol

        up = symbol.upper().strip()
        if "/" in up or up.endswith("-USD"):
            return AssetClass.CRYPTO
        if is_occ_option_symbol(up):
            return AssetClass.OPTIONS
        return AssetClass.EQUITY

    def build_order_payload(self, req: OrderRequest) -> dict[str, Any]:
        sym = self.normalize_symbol(req.symbol)
        ac = req.asset_class or self._classify_symbol(sym)
        qty_f = float(req.qty or 0.0)
        is_whole = qty_f >= 1.0 and abs(qty_f - round(qty_f)) < 1e-6

        payload: dict[str, Any] = {
            "symbol": sym,
            "qty": str(int(round(qty_f)) if is_whole else qty_f),
            "side": req.side.value,
            "type": req.order_type.value,
            "time_in_force": "gtc" if ac == AssetClass.CRYPTO else "day",
        }
        if req.limit_price is not None:
            payload["limit_price"] = str(round(req.limit_price, 2))
        if req.stop_price is not None:
            payload["stop_price"] = str(round(req.stop_price, 2))
        if req.client_order_id:
            payload["client_order_id"] = req.client_order_id

        # Alpaca native bracket orders support whole-share equities cleanly
        if ac == AssetClass.EQUITY and is_whole and req.stop_loss is not None and req.order_type in {OrderType.MARKET, OrderType.LIMIT}:
            payload["order_class"] = "bracket"
            payload["stop_loss"] = {"stop_price": str(round(req.stop_loss, 2))}
            if req.take_profit is not None:
                payload["take_profit"] = {"limit_price": str(round(req.take_profit, 2))}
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
            ac = self._classify_symbol(p["symbol"])
            out.append(
                Position(
                    symbol=p["symbol"].replace("/", "-"),
                    asset_class=ac,
                    broker=self.adapter_id,
                    qty=qty,
                    side=side,
                    avg_entry_price=float(p["avg_entry_price"]),
                    market_price=float(p["current_price"]),
                    contract_multiplier=100.0 if ac == AssetClass.OPTIONS else 1.0,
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
            otype_str = o["type"] if o["type"] in {"market", "limit", "stop", "stop_limit"} else "market"
            out.append(
                Order(
                    order_id=o["id"],
                    client_order_id=o.get("client_order_id"),
                    broker=self.adapter_id,
                    symbol=o["symbol"].replace("/", "-"),
                    asset_class=self._classify_symbol(o["symbol"]),
                    side=OrderSide(o["side"]),
                    order_type=OrderType(otype_str),
                    qty=float(o["qty"]),
                    filled_qty=float(o.get("filled_qty") or 0.0),
                    limit_price=float(o["limit_price"]) if o.get("limit_price") else None,
                    stop_price=float(o["stop_price"]) if o.get("stop_price") else None,
                    avg_fill_price=float(o["filled_avg_price"]) if o.get("filled_avg_price") else None,
                    status=status_map.get(o["status"], OrderStatus.NEW),
                    created_at=o["created_at"],
                    updated_at=o["updated_at"],
                )
            )
        return out

    async def get_fills(self, limit: int = 100) -> list[Fill]:
        if not self.is_configured():
            return []
        try:
            async with httpx.AsyncClient(timeout=6.0) as client:
                r = await client.get(
                    f"{self.base_url}/v2/account/activities/FILL",
                    params={"page_size": limit},
                    headers=self._headers(),
                )
                r.raise_for_status()
                rows = r.json()
        except Exception:
            return []
        out: list[Fill] = []
        for row in rows:
            sym = str(row.get("symbol", ""))
            out.append(
                Fill(
                    fill_id=str(row.get("id", f"alp-f-{uuid.uuid4().hex[:8]}")),
                    order_id=str(row.get("order_id", "")),
                    broker=self.adapter_id,
                    symbol=sym.replace("/", "-"),
                    asset_class=self._classify_symbol(sym),
                    side=OrderSide.BUY if row.get("side") == "buy" else OrderSide.SELL,
                    qty=float(row.get("qty") or 0.0),
                    price=float(row.get("price") or 0.0),
                    commission=0.0,
                    realized_pnl=0.0,
                    timestamp=str(row.get("transaction_time", _now_iso())),
                )
            )
        return out[:limit]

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
            asset_class=req.asset_class or self._classify_symbol(req.symbol),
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
            asset_class=self._classify_symbol(symbol),
            side=OrderSide(o.get("side", "sell")),
            order_type=OrderType.MARKET,
            qty=float(o.get("qty", 0.0)),
            status=OrderStatus.NEW,
            reason=reason,
            created_at=_now_iso(),
            updated_at=_now_iso(),
        )

    async def sync_stop_order(
        self,
        symbol: str,
        side: str,
        qty: float,
        stop_price: float,
        existing_order_id: Optional[str] = None,
        asset_class: AssetClass = AssetClass.EQUITY,
    ) -> Optional[str]:
        if not self.is_configured():
            return existing_order_id
        # Crypto & Options do not support GTC trailing stop orders consistently via Alpaca bracket; protect equity/whole-share stops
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
                stop_price=round(stop_price, 2),
                asset_class=asset_class,
                broker=self.adapter_id,
            )
        )
        return stop_ord.order_id
