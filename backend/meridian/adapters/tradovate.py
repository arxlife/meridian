"""Tradovate Futures REST broker adapter (CME/CBOT/NYMEX/COMEX)."""

from __future__ import annotations

import os
import time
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
from meridian.risk.asset_rules import (
    extract_futures_root,
    get_futures_spec,
    resolve_futures_contract,
    round_price_for_asset,
)


class TradovateAdapter(BrokerAdapter):
    adapter_id = "tradovate"
    display_name = "Tradovate Futures"
    supported_assets = [AssetClass.FUTURES]
    capabilities = ["cme_futures", "demo_and_live", "low_latency_rest", "oco_brackets", "oso_stops"]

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
        self._token_expires_at: float = 0.0
        self._account_id: Optional[int] = None
        self._account_spec: Optional[str] = None
        self._contract_names: dict[int, str] = {}

    def is_configured(self) -> bool:
        return bool(self.username and self.password and self.cid and self.secret)

    async def _authenticate(self) -> str:
        if not self.is_configured():
            raise RuntimeError("Tradovate credentials not configured")
        if self._access_token and time.monotonic() < self._token_expires_at:
            return self._access_token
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
        # Tokens usually live ~75 minutes; refresh after 50 minutes
        self._token_expires_at = time.monotonic() + 3000.0
        return token

    async def _ensure_account(self, token: str) -> tuple[Optional[int], str]:
        if self._account_id is not None and self._account_spec:
            return self._account_id, self._account_spec
        try:
            async with httpx.AsyncClient(timeout=6.0) as client:
                r = await client.get(f"{self.base_url}/account/list", headers={"Authorization": f"Bearer {token}"})
                if r.status_code == 200:
                    rows = r.json()
                    if isinstance(rows, list) and rows:
                        self._account_id = int(rows[0]["id"])
                        self._account_spec = str(rows[0].get("name") or self.username)
        except Exception:
            pass
        return self._account_id, (self._account_spec or self.username)

    @staticmethod
    def resolve_live_symbol(symbol: str) -> str:
        up = symbol.upper().strip()
        if extract_futures_root(up) == up and get_futures_spec(up) is not None:
            return str(resolve_futures_contract(up)["contract_symbol"])
        return up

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
            tok = await self._authenticate()
            acct_id, acct_spec = await self._ensure_account(tok)
            return {
                "adapter_id": self.adapter_id,
                "ok": True,
                "configured": True,
                "status": "connected",
                "env": self.env,
                "account_id": acct_id,
                "account_spec": acct_spec,
            }
        except Exception as exc:
            return {"adapter_id": self.adapter_id, "ok": False, "configured": True, "status": "error", "detail": str(exc)}

    async def get_account(self) -> AccountSnapshot:
        token = await self._authenticate()
        async with httpx.AsyncClient(timeout=6.0) as client:
            r = await client.get(f"{self.base_url}/cashBalance/list", headers={"Authorization": f"Bearer {token}"})
            r.raise_for_status()
            rows = r.json()
        bal = float(rows[0].get("amount", 0.0)) if rows else 0.0
        realized = float(rows[0].get("realizedPnL", 0.0)) if rows else 0.0
        return AccountSnapshot(
            broker=self.adapter_id,
            equity=bal,
            cash=bal,
            buying_power=bal,
            realized_pnl=realized,
            unrealized_pnl=0.0,
            day_pnl=realized,
            day_start_equity=bal - realized,
            drawdown_pct=0.0,
            gross_exposure=0.0,
            leverage=0.0,
            updated_at=datetime.now(timezone.utc).isoformat(),
        )

    async def get_positions(self) -> list[Position]:
        if not self.is_configured():
            return []
        token = await self._authenticate()
        now = datetime.now(timezone.utc).isoformat()
        try:
            async with httpx.AsyncClient(timeout=6.0) as client:
                r = await client.get(f"{self.base_url}/position/list", headers={"Authorization": f"Bearer {token}"})
                r.raise_for_status()
                rows = r.json()
        except Exception:
            return []
        out: list[Position] = []
        for p in rows or []:
            net_pos = float(p.get("netPos", 0.0))
            if abs(net_pos) < 1e-8:
                continue
            cid = p.get("contractId")
            sym = str(p.get("contractName") or (self._contract_names.get(int(cid)) if cid else "") or f"CON-{cid}").upper()
            spec = get_futures_spec(sym)
            mult = spec.contract_multiplier if spec else 5.0
            entry = float(p.get("netPrice", 0.0))
            out.append(
                Position(
                    symbol=sym,
                    asset_class=AssetClass.FUTURES,
                    broker=self.adapter_id,
                    qty=abs(net_pos),
                    side="long" if net_pos > 0 else "short",
                    avg_entry_price=entry,
                    market_price=entry,
                    contract_multiplier=mult,
                    unrealized_pnl=0.0,
                    opened_at=str(p.get("timestamp", now)),
                    updated_at=now,
                )
            )
        return out

    async def get_orders(self, limit: int = 100) -> list[Order]:
        if not self.is_configured():
            return []
        token = await self._authenticate()
        try:
            async with httpx.AsyncClient(timeout=6.0) as client:
                r = await client.get(f"{self.base_url}/order/list", headers={"Authorization": f"Bearer {token}"})
                r.raise_for_status()
                rows = r.json()
        except Exception:
            return []
        status_map = {
            "Working": OrderStatus.NEW,
            "Accepted": OrderStatus.NEW,
            "Filled": OrderStatus.FILLED,
            "Canceled": OrderStatus.CANCELED,
            "Rejected": OrderStatus.REJECTED,
        }
        now = datetime.now(timezone.utc).isoformat()
        out: list[Order] = []
        for o in (rows or [])[-limit:]:
            otype_raw = str(o.get("ordType", "Market"))
            otype = (
                OrderType.LIMIT
                if otype_raw == "Limit"
                else (OrderType.STOP if otype_raw == "Stop" else (OrderType.STOP_LIMIT if otype_raw == "StopLimit" else OrderType.MARKET))
            )
            cid = o.get("contractId")
            sym = str(o.get("symbol") or (self._contract_names.get(int(cid)) if cid else "") or "FUT").upper()
            out.append(
                Order(
                    order_id=str(o.get("id", "")),
                    broker=self.adapter_id,
                    symbol=sym,
                    asset_class=AssetClass.FUTURES,
                    side=OrderSide.BUY if o.get("action") == "Buy" else OrderSide.SELL,
                    order_type=otype,
                    qty=float(o.get("orderQty") or 1),
                    filled_qty=float(o.get("filledQty") or 0),
                    limit_price=float(o["price"]) if o.get("price") is not None else None,
                    stop_price=float(o["stopPrice"]) if o.get("stopPrice") is not None else None,
                    status=status_map.get(str(o.get("ordStatus", "Working")), OrderStatus.NEW),
                    created_at=str(o.get("timestamp", now)),
                    updated_at=str(o.get("timestamp", now)),
                )
            )
        return out

    async def get_fills(self, limit: int = 100) -> list[Fill]:
        if not self.is_configured():
            return []
        token = await self._authenticate()
        try:
            async with httpx.AsyncClient(timeout=6.0) as client:
                r = await client.get(f"{self.base_url}/fill/list", headers={"Authorization": f"Bearer {token}"})
                r.raise_for_status()
                rows = r.json()
        except Exception:
            return []
        now = datetime.now(timezone.utc).isoformat()
        out: list[Fill] = []
        for f in (rows or [])[-limit:]:
            cid = f.get("contractId")
            sym = str(self._contract_names.get(int(cid), "FUT") if cid else "FUT").upper()
            out.append(
                Fill(
                    fill_id=str(f.get("id", "")),
                    order_id=str(f.get("orderId", "")),
                    broker=self.adapter_id,
                    symbol=sym,
                    asset_class=AssetClass.FUTURES,
                    side=OrderSide.BUY if f.get("action") == "Buy" else OrderSide.SELL,
                    qty=float(f.get("qty") or 0.0),
                    price=float(f.get("price") or 0.0),
                    commission=0.0,
                    realized_pnl=0.0,
                    timestamp=str(f.get("timestamp", now)),
                )
            )
        return out

    def build_order_payload(self, req: OrderRequest, account_id: Optional[int] = None, account_spec: Optional[str] = None) -> tuple[str, dict[str, Any]]:
        live_sym = self.resolve_live_symbol(req.symbol)
        root = extract_futures_root(live_sym)
        action = "Buy" if req.side == OrderSide.BUY else "Sell"
        exit_action = "Sell" if req.side == OrderSide.BUY else "Buy"
        qty = int(max(1, round(req.qty or 1)))
        otype_map = {
            OrderType.MARKET: "Market",
            OrderType.LIMIT: "Limit",
            OrderType.STOP: "Stop",
            OrderType.STOP_LIMIT: "StopLimit",
        }
        base: dict[str, Any] = {
            "accountSpec": account_spec or self._account_spec or self.username,
            **({"accountId": account_id} if account_id is not None else {}),
            "action": action,
            "symbol": live_sym,
            "orderQty": qty,
            "orderType": otype_map[req.order_type],
            "isAutomated": True,
        }
        if req.limit_price is not None:
            base["price"] = round_price_for_asset(root, AssetClass.FUTURES, req.limit_price)
        if req.stop_price is not None:
            base["stopPrice"] = round_price_for_asset(root, AssetClass.FUTURES, req.stop_price)

        if req.stop_loss is not None and req.order_type in {OrderType.MARKET, OrderType.LIMIT}:
            bracket1: dict[str, Any] = {
                "action": exit_action,
                "orderType": "Stop",
                "stopPrice": round_price_for_asset(root, AssetClass.FUTURES, req.stop_loss),
            }
            if req.take_profit is not None:
                base["bracket2"] = {
                    "action": exit_action,
                    "orderType": "Limit",
                    "price": round_price_for_asset(root, AssetClass.FUTURES, req.take_profit),
                }
            base["bracket1"] = bracket1
            return "/order/placeOSO", base
        return "/order/placeorder", base

    async def place_order(self, req: OrderRequest) -> Order:
        token = await self._authenticate()
        acct_id, acct_spec = await self._ensure_account(token)
        endpoint, payload = self.build_order_payload(req, account_id=acct_id, account_spec=acct_spec)
        async with httpx.AsyncClient(timeout=8.0) as client:
            r = await client.post(
                f"{self.base_url}{endpoint}",
                json=payload,
                headers={"Authorization": f"Bearer {token}"},
            )
            r.raise_for_status()
            data = r.json()
        now = datetime.now(timezone.utc).isoformat()
        oid = str(data.get("orderId") or data.get("oso1Id") or f"tvt-{uuid.uuid4().hex[:10]}")
        return Order(
            order_id=oid,
            broker=self.adapter_id,
            symbol=str(payload["symbol"]),
            asset_class=AssetClass.FUTURES,
            side=req.side,
            order_type=req.order_type,
            qty=float(req.qty or 1),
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
            meta={**dict(req.meta), "oso_bracket": endpoint == "/order/placeOSO"},
        )

    async def cancel_order(self, order_id: str) -> Order:
        token = await self._authenticate()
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
        if not self.is_configured():
            return None
        positions = await self.get_positions()
        target_root = extract_futures_root(symbol)
        pos = next(
            (p for p in positions if p.symbol.upper() == symbol.upper() or extract_futures_root(p.symbol) == target_root),
            None,
        )
        if not pos or pos.qty <= 0:
            return None
        close_side = OrderSide.SELL if pos.side == "long" else OrderSide.BUY
        return await self.place_order(
            OrderRequest(
                symbol=pos.symbol,
                side=close_side,
                qty=pos.qty,
                order_type=OrderType.MARKET,
                asset_class=AssetClass.FUTURES,
                broker=self.adapter_id,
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
        asset_class: AssetClass = AssetClass.FUTURES,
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
                qty=max(1, int(round(qty))),
                order_type=OrderType.STOP,
                stop_price=round_price_for_asset(symbol.upper(), AssetClass.FUTURES, stop_price),
                asset_class=AssetClass.FUTURES,
                broker=self.adapter_id,
            )
        )
        return stop_ord.order_id
