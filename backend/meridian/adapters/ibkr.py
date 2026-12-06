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
from meridian.risk.asset_rules import extract_futures_root, get_futures_spec, is_occ_option_symbol


def _ibkr_asset_class(sec_type: str, sym: str) -> AssetClass:
    st = sec_type.upper()
    if st in {"OPT", "FOP"} or is_occ_option_symbol(sym):
        return AssetClass.OPTIONS
    if st == "FUT" or get_futures_spec(sym) is not None:
        return AssetClass.FUTURES
    if st == "CASH" or "-USD" in sym:
        return AssetClass.FOREX if sym in {"EUR-USD", "GBP-USD", "USD-JPY"} else AssetClass.CRYPTO
    return AssetClass.EQUITY


class IBKRAdapter(BrokerAdapter):
    adapter_id = "ibkr"
    display_name = "Interactive Brokers (IBKR CPAPI)"
    supported_assets = [AssetClass.EQUITY, AssetClass.FUTURES, AssetClass.OPTIONS, AssetClass.FOREX]
    capabilities = ["equities", "futures", "options", "forex", "portfolio_margin", "conid_resolution", "tws_bridge"]

    def __init__(self, getenv: Callable[[str, str], str] = os.getenv) -> None:
        self.base_url = (getenv("IBKR_BASE_URL", "") or "").strip().rstrip("/")
        self.account_id = (getenv("IBKR_ACCOUNT_ID", "") or "").strip()
        self.tws_host = (getenv("IBKR_TWS_HOST", "127.0.0.1") or "127.0.0.1").strip()
        self.tws_port = int((getenv("IBKR_TWS_PORT", "7497") or "7497").strip())
        self._conid_cache: dict[str, int] = {}

    def is_configured(self) -> bool:
        return bool(self.base_url and self.account_id)

    async def _resolve_conid(self, symbol: str, asset_class: AssetClass) -> Optional[int]:
        sym = symbol.upper()
        if sym in self._conid_cache:
            return self._conid_cache[sym]
        sec_pref = "FUT" if asset_class == AssetClass.FUTURES else ("OPT" if asset_class == AssetClass.OPTIONS else "STK")
        search_sym = extract_futures_root(sym) if asset_class == AssetClass.FUTURES else sym
        try:
            async with httpx.AsyncClient(timeout=5.0, verify=False) as client:
                r = await client.get(
                    f"{self.base_url}/iserver/secdef/search",
                    params={"symbol": search_sym, "secType": sec_pref},
                )
                if r.status_code == 200:
                    rows = r.json()
                    if isinstance(rows, list) and rows:
                        for row in rows:
                            cid = row.get("conid")
                            if cid:
                                self._conid_cache[sym] = int(cid)
                                return int(cid)
        except Exception:
            pass
        return None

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
        out: list[Position] = []
        for p in rows or []:
            qty_raw = float(p.get("position", 0.0))
            if abs(qty_raw) < 1e-8:
                continue
            sym = str(p.get("contractDesc", p.get("ticker", "UNKNOWN"))).upper()
            ac = _ibkr_asset_class(str(p.get("assetClass", "STK")), sym)
            mult = float(p.get("multiplier") or (100.0 if ac == AssetClass.OPTIONS else 1.0))
            out.append(
                Position(
                    symbol=sym,
                    asset_class=ac,
                    broker=self.adapter_id,
                    qty=abs(qty_raw),
                    side="long" if qty_raw >= 0 else "short",
                    avg_entry_price=float(p.get("avgPrice", 0.0)),
                    market_price=float(p.get("mktPrice", 0.0)),
                    contract_multiplier=mult,
                    unrealized_pnl=float(p.get("unrealizedPnl", 0.0)),
                    opened_at=now,
                    updated_at=now,
                )
            )
        return out

    async def get_orders(self, limit: int = 100) -> list[Order]:
        if not self.is_configured():
            return []
        try:
            async with httpx.AsyncClient(timeout=6.0, verify=False) as client:
                r = await client.get(f"{self.base_url}/iserver/account/orders")
                r.raise_for_status()
                body = r.json()
                rows = body.get("orders", body) if isinstance(body, dict) else body
        except Exception:
            return []
        status_map = {
            "Submitted": OrderStatus.NEW,
            "PreSubmitted": OrderStatus.NEW,
            "Filled": OrderStatus.FILLED,
            "Cancelled": OrderStatus.CANCELED,
            "Inactive": OrderStatus.REJECTED,
        }
        now = datetime.now(timezone.utc).isoformat()
        out: list[Order] = []
        for o in (rows or [])[:limit]:
            sym = str(o.get("ticker", "UNKNOWN")).upper()
            otype_raw = str(o.get("orderType", "MKT")).upper()
            otype = (
                OrderType.LIMIT
                if otype_raw == "LMT"
                else (OrderType.STOP if otype_raw == "STP" else (OrderType.STOP_LIMIT if otype_raw == "STP LMT" else OrderType.MARKET))
            )
            out.append(
                Order(
                    order_id=str(o.get("orderId", "")),
                    broker=self.adapter_id,
                    symbol=sym,
                    asset_class=_ibkr_asset_class(str(o.get("secType", "STK")), sym),
                    side=OrderSide.BUY if str(o.get("side", "BUY")).upper() == "BUY" else OrderSide.SELL,
                    order_type=otype,
                    qty=float(o.get("totalSize") or o.get("remainingQuantity") or 0.0),
                    filled_qty=float(o.get("filledQuantity") or 0.0),
                    limit_price=float(o["price"]) if o.get("price") else None,
                    avg_fill_price=float(o["avgPrice"]) if o.get("avgPrice") else None,
                    status=status_map.get(str(o.get("status", "Submitted")), OrderStatus.NEW),
                    created_at=now,
                    updated_at=now,
                )
            )
        return out

    async def get_fills(self, limit: int = 100) -> list[Fill]:
        if not self.is_configured():
            return []
        try:
            async with httpx.AsyncClient(timeout=6.0, verify=False) as client:
                r = await client.get(f"{self.base_url}/iserver/account/trades")
                r.raise_for_status()
                rows = r.json()
        except Exception:
            return []
        now = datetime.now(timezone.utc).isoformat()
        out: list[Fill] = []
        for tr in (rows or [])[:limit]:
            sym = str(tr.get("symbol", "UNKNOWN")).upper()
            out.append(
                Fill(
                    fill_id=str(tr.get("execution_id", f"ibf-{uuid.uuid4().hex[:8]}")),
                    order_id=str(tr.get("order_ref", tr.get("orderId", ""))),
                    broker=self.adapter_id,
                    symbol=sym,
                    asset_class=_ibkr_asset_class(str(tr.get("sec_type", "STK")), sym),
                    side=OrderSide.BUY if str(tr.get("side", "B")).upper().startswith("B") else OrderSide.SELL,
                    qty=float(tr.get("size") or 0.0),
                    price=float(tr.get("price") or 0.0),
                    commission=float(tr.get("commission") or 0.0),
                    realized_pnl=float(tr.get("realized_pnl") or 0.0),
                    timestamp=str(tr.get("trade_time", now)),
                )
            )
        return out

    async def place_order(self, req: OrderRequest) -> Order:
        if not self.is_configured():
            raise RuntimeError("IBKR credentials not configured")
        sym = req.symbol.upper()
        ac = req.asset_class or AssetClass.EQUITY
        conid = await self._resolve_conid(sym, ac)
        otype_map = {
            OrderType.MARKET: "MKT",
            OrderType.LIMIT: "LMT",
            OrderType.STOP: "STP",
            OrderType.STOP_LIMIT: "STP LMT",
        }
        order_obj: dict[str, Any] = {
            "acctId": self.account_id,
            "ticker": sym,
            **({"conid": conid} if conid is not None else {}),
            "orderType": otype_map[req.order_type],
            "side": req.side.value.upper(),
            "quantity": float(req.qty or 0.0),
            "tif": "DAY",
        }
        if req.limit_price is not None:
            order_obj["price"] = req.limit_price
        if req.stop_price is not None:
            order_obj["auxPrice"] = req.stop_price
        payload = {"orders": [order_obj]}

        async with httpx.AsyncClient(timeout=8.0, verify=False) as client:
            r = await client.post(f"{self.base_url}/iserver/account/{self.account_id}/orders", json=payload)
            r.raise_for_status()
            resp = r.json()
            # Handle interactive IBKR CPAPI warning/confirmation prompts
            hops = 0
            while isinstance(resp, list) and resp and "id" in resp[0] and "order_id" not in resp[0] and hops < 3:
                reply_id = resp[0]["id"]
                r = await client.post(f"{self.base_url}/iserver/reply/{reply_id}", json={"confirmed": True})
                r.raise_for_status()
                resp = r.json()
                hops += 1

        oid = resp[0].get("order_id") if isinstance(resp, list) and resp else f"ibkr-{uuid.uuid4().hex[:10]}"
        now = datetime.now(timezone.utc).isoformat()
        return Order(
            order_id=str(oid),
            broker=self.adapter_id,
            symbol=sym,
            asset_class=ac,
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
        if not self.is_configured():
            return None
        positions = await self.get_positions()
        pos = next((p for p in positions if p.symbol.upper() == symbol.upper()), None)
        if not pos or pos.qty <= 0:
            return None
        close_side = OrderSide.SELL if pos.side == "long" else OrderSide.BUY
        return await self.place_order(
            OrderRequest(
                symbol=pos.symbol,
                side=close_side,
                qty=pos.qty,
                order_type=OrderType.MARKET,
                asset_class=pos.asset_class,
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
        asset_class: AssetClass = AssetClass.EQUITY,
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
                stop_price=stop_price,
                asset_class=asset_class,
                broker=self.adapter_id,
            )
        )
        return stop_ord.order_id
