"""Transaction-cost-vs-edge gate and adaptive SmartOrderExecutor."""

from __future__ import annotations

import asyncio
from typing import Any, Optional

from meridian.adapters.base import BrokerAdapter
from meridian.config import Settings
from meridian.db import Database
from meridian.models import (
    AssetClass,
    Order,
    OrderRequest,
    OrderSide,
    OrderStatus,
    OrderType,
    Quote,
)
from meridian.risk.asset_rules import (
    estimate_commission,
    round_price_for_asset,
    validate_min_order_qty,
)


def evaluate_cost_vs_edge(
    symbol: str,
    asset_class: AssetClass,
    side: OrderSide | str,
    quote: Quote,
    stop_px: Optional[float],
    tp1_px: Optional[float],
    qty: float,
    contract_multiplier: float,
    settings: Settings,
    historical_slippage_bps: float = 0.0,
    is_maker: bool = False,
) -> dict[str, Any]:
    """Compare round-trip spread + commission + slippage cost against expected TP1 reward."""
    _ = OrderSide(side) if isinstance(side, str) else side
    _ = stop_px
    q = abs(float(qty or 0.0))
    mult = max(1e-6, float(contract_multiplier or 1.0))

    entry_px = float(quote.last or 0.0)
    if entry_px <= 0.0 and quote.ask > 0.0 and quote.bid > 0.0:
        entry_px = 0.5 * (float(quote.bid) + float(quote.ask))

    if quote.ask > quote.bid > 0.0:
        spread = float(quote.ask) - float(quote.bid)
        mid = 0.5 * (float(quote.bid) + float(quote.ask))
        spread_bps = (spread / max(mid, 1e-9)) * 10_000.0
    else:
        spread = 0.0
        spread_bps = 0.0

    if q <= 0.0 or entry_px <= 0.0:
        return {
            "allowed": True,
            "cost_usd": 0.0,
            "tp1_reward_usd": 0.0,
            "cost_to_tp1_pct": 0.0,
            "spread_bps": round(spread_bps, 2),
            "reason": "No size or price for cost evaluation",
        }

    notional = q * entry_px * mult
    spread_cost_usd = (0.5 if is_maker else 1.0) * spread * q * mult

    base_comm_bps = float(getattr(settings, "paper_commission_bps", 1.0))
    exit_ref_px = float(tp1_px) if (tp1_px is not None and float(tp1_px) > 0.0) else entry_px
    entry_comm = estimate_commission(symbol, asset_class, q, entry_px, mult, base_comm_bps, is_maker=is_maker)
    exit_comm = estimate_commission(symbol, asset_class, q, exit_ref_px, mult, base_comm_bps, is_maker=False)
    commission_usd = entry_comm + exit_comm

    hist_slip = max(0.0, float(historical_slippage_bps or 0.0))
    paper_slip = max(0.0, float(getattr(settings, "paper_slippage_bps", 3.0)))
    slip_bps = hist_slip if hist_slip > 0.0 else paper_slip
    slip_legs = 1.0 if is_maker else 2.0
    slippage_cost_usd = notional * (slip_bps / 10_000.0) * slip_legs

    total_cost_usd = spread_cost_usd + commission_usd + slippage_cost_usd

    if tp1_px is None or abs(float(tp1_px) - entry_px) <= 1e-9:
        return {
            "allowed": True,
            "cost_usd": round(total_cost_usd, 4),
            "tp1_reward_usd": 0.0,
            "cost_to_tp1_pct": 0.0,
            "spread_bps": round(spread_bps, 2),
            "reason": "No TP1 distance specified; cost gate bypassed",
        }

    tp1_reward_usd = abs(float(tp1_px) - entry_px) * q * mult
    cost_to_tp1_pct = total_cost_usd / max(tp1_reward_usd, 1e-9)
    max_pct = float(getattr(settings, "cost_edge_max_pct", 0.22))
    allowed = cost_to_tp1_pct <= max_pct

    reason = (
        f"Cost-to-TP1 {cost_to_tp1_pct:.1%} <= {max_pct:.1%} (${total_cost_usd:.2f} vs ${tp1_reward_usd:.2f})"
        if allowed
        else f"Round-trip friction ${total_cost_usd:.2f} consumes {cost_to_tp1_pct:.1%} of TP1 reward ${tp1_reward_usd:.2f} (> {max_pct:.1%})"
    )

    return {
        "allowed": bool(allowed),
        "cost_usd": round(total_cost_usd, 4),
        "tp1_reward_usd": round(tp1_reward_usd, 4),
        "cost_to_tp1_pct": round(cost_to_tp1_pct, 4),
        "spread_bps": round(spread_bps, 2),
        "reason": reason,
    }


def compute_smart_limit_price(
    symbol: str,
    asset_class: AssetClass,
    side: OrderSide | str,
    quote: Quote,
    aggression: float = 0.25,
) -> float:
    """Compute spread-aware limit price inside the NBBO, rounded to asset tick precision."""
    order_side = OrderSide(side) if isinstance(side, str) else side
    agg = min(1.0, max(0.0, float(aggression)))
    if quote.ask > quote.bid > 0.0:
        spread = float(quote.ask) - float(quote.bid)
        if order_side == OrderSide.BUY:
            raw_px = float(quote.bid) + spread * agg
        else:
            raw_px = float(quote.ask) - spread * agg
    else:
        raw_px = float(quote.last)
    return round_price_for_asset(symbol, asset_class, raw_px)


class SmartOrderExecutor:
    """Adaptive order router with smart limit pricing, single-step chase, and slippage telemetry."""

    def __init__(
        self,
        settings: Settings,
        db: Optional[Database] = None,
        *,
        max_chase_bps: float = 15.0,
        poll_delay_sec: float = 0.25,
    ) -> None:
        self.settings = settings
        self.db = db
        self.max_chase_bps = max(0.0, float(max_chase_bps))
        self.poll_delay_sec = max(0.0, float(poll_delay_sec))

    def historical_slippage_bps(
        self,
        symbol: str,
        broker: Optional[str] = None,
        limit: int = 30,
    ) -> float:
        if self.db is None:
            return 0.0
        sym = symbol.upper().strip()
        lim = max(1, int(limit))
        rows = self.db.list_trade_journal(
            limit=max(lim * 10, 300),
            broker=broker.lower() if broker else None,
        )
        matched = [
            r
            for r in rows
            if str(r.get("symbol", "")).upper() == sym
            and (not broker or str(r.get("broker", "")).lower() == broker.lower())
        ][:lim]
        if not matched:
            return 0.0
        vals = [abs(float(r.get("slippage_bps") or 0.0)) for r in matched]
        return round(sum(vals) / len(vals), 4)

    async def execute_entry(
        self,
        adapter: BrokerAdapter,
        req: OrderRequest,
        quote: Quote,
        smart_limit: Optional[bool] = None,
    ) -> Order:
        """Route an entry order using smart limits and single-step price chase where appropriate."""
        meta = dict(req.meta or {})
        meta["signal_price"] = float(quote.last)
        req.meta["signal_price"] = float(quote.last)

        asset_class = req.asset_class or quote.asset_class
        use_smart = (
            bool(getattr(self.settings, "smart_limit_execution", True))
            if smart_limit is None
            else bool(smart_limit)
        )

        if (
            not use_smart
            or asset_class == AssetClass.OPTIONS
            or req.order_type != OrderType.MARKET
        ):
            work_req = req.model_copy(update={"meta": meta})
            order = await adapter.place_order(work_req)
            order.meta = {**meta, **(order.meta or {})}
            return order

        if adapter.adapter_id == "paper":
            if quote.ask > quote.bid > 0.0:
                meta["smart_limit"] = True
                req.meta["smart_limit"] = True
                limit_px = compute_smart_limit_price(
                    req.symbol,
                    asset_class,
                    req.side,
                    quote,
                    aggression=1.0,
                )
                # Ensure PaperAdapter's touch check (_should_trigger) fills immediately without hanging
                if req.side == OrderSide.BUY and limit_px < float(quote.ask):
                    limit_px = round(float(quote.ask), 4)
                elif req.side == OrderSide.SELL and limit_px > float(quote.bid):
                    limit_px = round(float(quote.bid), 4)
                work_req = req.model_copy(
                    update={
                        "order_type": OrderType.LIMIT,
                        "limit_price": limit_px,
                        "meta": meta,
                    }
                )
            else:
                work_req = req.model_copy(update={"meta": meta})

            order = await adapter.place_order(work_req)
            order.meta = {**meta, **(order.meta or {})}
            return order

        # Live non-paper adapter path
        if not (quote.ask > quote.bid > 0.0):
            work_req = req.model_copy(update={"meta": meta})
            order = await adapter.place_order(work_req)
            order.meta = {**meta, **(order.meta or {})}
            return order

        meta["smart_limit"] = True
        req.meta["smart_limit"] = True
        is_post_only = bool(meta.get("post_only"))
        init_agg = 0.0 if (asset_class == AssetClass.CRYPTO and is_post_only) else 0.25
        init_px = compute_smart_limit_price(
            req.symbol,
            asset_class,
            req.side,
            quote,
            aggression=init_agg,
        )

        req1 = req.model_copy(
            update={
                "order_type": OrderType.LIMIT,
                "limit_price": init_px,
                "meta": dict(meta),
            }
        )
        order1 = await adapter.place_order(req1)
        order1.meta = {**meta, **(order1.meta or {})}

        if order1.status in {OrderStatus.FILLED, OrderStatus.CANCELED, OrderStatus.REJECTED}:
            return order1

        if self.poll_delay_sec > 0.0:
            await asyncio.sleep(self.poll_delay_sec)

        ref_order = order1
        try:
            recent = await adapter.get_orders(limit=25)
            matched = next((o for o in recent if o.order_id == order1.order_id), None)
            if matched is not None:
                ref_order = matched
        except Exception:
            pass

        ref_order.meta = {**meta, **(ref_order.meta or {})}
        if ref_order.status not in {OrderStatus.NEW, OrderStatus.PARTIALLY_FILLED}:
            return ref_order

        orig_qty = float(req.qty or ref_order.qty or 0.0)
        filled_qty = max(0.0, float(ref_order.filled_qty or 0.0))
        rem_qty = max(0.0, orig_qty - filled_qty)
        if rem_qty <= 1e-9:
            return ref_order

        min_ok, _ = validate_min_order_qty(req.symbol, asset_class, rem_qty)
        if not min_ok:
            return ref_order

        try:
            canceled = await adapter.cancel_order(order1.order_id)
            if canceled and canceled.filled_qty > filled_qty:
                filled_qty = float(canceled.filled_qty)
                rem_qty = max(0.0, orig_qty - filled_qty)
                if rem_qty <= 1e-9:
                    canceled.meta = {**meta, **(canceled.meta or {})}
                    return canceled
        except Exception:
            return ref_order

        sig_px = float(quote.last) if quote.last > 0.0 else 0.5 * (float(quote.bid) + float(quote.ask))
        touch_px = compute_smart_limit_price(
            req.symbol,
            asset_class,
            req.side,
            quote,
            aggression=1.0,
        )
        if req.side == OrderSide.BUY:
            chase_cap = sig_px * (1.0 + self.max_chase_bps / 10_000.0)
            stepped_raw = min(touch_px, chase_cap)
            stepped_px = round_price_for_asset(req.symbol, asset_class, max(init_px, stepped_raw))
        else:
            chase_cap = sig_px * (1.0 - self.max_chase_bps / 10_000.0)
            stepped_raw = max(touch_px, chase_cap)
            stepped_px = round_price_for_asset(req.symbol, asset_class, min(init_px, stepped_raw))

        chase_meta = {
            **meta,
            "smart_limit_chased": True,
            "chased_from_order_id": order1.order_id,
            "prior_filled_qty": filled_qty,
        }
        chase_meta.pop("post_only", None)

        req2 = req.model_copy(
            update={
                "qty": rem_qty,
                "order_type": OrderType.LIMIT,
                "limit_price": stepped_px,
                "client_order_id": f"{req.client_order_id}-c1" if req.client_order_id else None,
                "meta": chase_meta,
            }
        )
        order2 = await adapter.place_order(req2)
        order2.meta = {**chase_meta, **(order2.meta or {})}
        return order2
