"""Startup & on-demand broker reconciliation engine for orphaned positions, protective stops, and ghost cleanup."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from meridian.adapters.registry import AdapterRegistry
from meridian.config import Settings
from meridian.db import Database
from meridian.market_data import MarketDataHub
from meridian.models import (
    OrderSide,
    OrderStatus,
    OrderType,
    Position,
    SignalAction,
)
from meridian.notifications import NotificationManager
from meridian.risk.manager import RiskManager


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class PositionReconciler:
    """Re-adopts orphaned broker positions after crash/restart, restores strategy links and stop orders."""

    def __init__(
        self,
        adapters: AdapterRegistry,
        db: Database,
        market_data: MarketDataHub,
        risk: RiskManager,
        settings: Settings,
        notifications: Optional[NotificationManager] = None,
        record_trade_event: Optional[Callable[..., Any]] = None,
    ) -> None:
        self.adapters = adapters
        self.db = db
        self.market_data = market_data
        self.risk = risk
        self.settings = settings
        self.notifications = notifications
        self.record_trade_event = record_trade_event

        prior = self.db.get_state("last_reconciliation")
        self.last_report: Optional[dict[str, Any]] = prior if isinstance(prior, dict) else None
        self.adopted_count: int = int(prior.get("adopted_count", 0)) if isinstance(prior, dict) else 0
        self.last_reconciled_at: Optional[str] = prior.get("reconciled_at") if isinstance(prior, dict) else None

    async def reconcile_all(self, brokers: Optional[list[str]] = None) -> dict[str, Any]:
        """Reconcile active/configured brokers against persisted SQLite positions, orders, and signals."""
        if brokers:
            target_brokers = [b.strip().lower() for b in brokers if b and b.strip()]
        else:
            ordered: list[str] = ["paper", self.adapters.active_broker]
            for meta in self.adapters.list_adapters():
                if meta.get("configured"):
                    ordered.append(str(meta["adapter_id"]).lower())
            target_brokers = list(dict.fromkeys(ordered))

        recent_signals = self.db.list_signals(limit=250)
        adopted: list[dict[str, Any]] = []
        closed_offline: list[dict[str, Any]] = []
        matched_count = 0
        errors: list[dict[str, str]] = []

        for broker_id in target_brokers:
            try:
                adapter = self.adapters.get(broker_id)
                broker_positions = await adapter.get_positions()
                broker_orders = await adapter.get_orders(limit=120)
                account = await adapter.get_account()
            except Exception as exc:
                errors.append({"broker": broker_id, "error": str(exc)})
                continue

            db_positions = {p.symbol.upper(): p for p in self.db.list_positions(broker=broker_id)}
            seen_syms: set[str] = set()

            for pos in broker_positions:
                sym = pos.symbol.upper()
                seen_syms.add(sym)
                db_pos = db_positions.get(sym)

                # Merge any saved risk/strategy metadata first
                base_pos = pos
                if db_pos is not None:
                    base_pos = pos.model_copy(
                        update={
                            "stop_loss": pos.stop_loss if pos.stop_loss is not None else db_pos.stop_loss,
                            "take_profit": pos.take_profit if pos.take_profit is not None else db_pos.take_profit,
                            "take_profit_1": pos.take_profit_1 if pos.take_profit_1 is not None else db_pos.take_profit_1,
                            "partial_tp_taken": pos.partial_tp_taken or db_pos.partial_tp_taken,
                            "bars_held": max(int(pos.bars_held), int(db_pos.bars_held)),
                            "initial_risk_per_unit": pos.initial_risk_per_unit or db_pos.initial_risk_per_unit,
                            "trailing_atr": pos.trailing_atr or db_pos.trailing_atr,
                            "high_water_mark": pos.high_water_mark or db_pos.high_water_mark,
                            "low_water_mark": pos.low_water_mark or db_pos.low_water_mark,
                            "breakeven_activated": pos.breakeven_activated or db_pos.breakeven_activated,
                            "stop_mode": pos.stop_mode if pos.stop_mode != "initial" else (db_pos.stop_mode or "initial"),
                            "strategy_id": pos.strategy_id or db_pos.strategy_id,
                            "trade_id": pos.trade_id or db_pos.trade_id,
                            "broker_stop_order_id": pos.broker_stop_order_id or db_pos.broker_stop_order_id,
                        }
                    )

                needs_adoption = (
                    db_pos is None
                    or base_pos.stop_loss is None
                    or not base_pos.trade_id
                    or not base_pos.strategy_id
                    or (broker_id != "paper" and not base_pos.broker_stop_order_id)
                )

                if not needs_adoption:
                    matched_count += 1
                    continue

                want_action = SignalAction.BUY if base_pos.side == "long" else SignalAction.SELL
                matched_sig = next(
                    (
                        s
                        for s in recent_signals
                        if s.symbol.upper() == sym and s.action == want_action
                    ),
                    None,
                )

                strategy_id = base_pos.strategy_id or (matched_sig.strategy_id if matched_sig else "adopted_orphan")
                trade_id = (
                    base_pos.trade_id
                    or (matched_sig.trade_id if matched_sig and matched_sig.trade_id else None)
                    or f"tr-adopt-{broker_id}-{sym.lower()}-{uuid.uuid4().hex[:6]}"
                )

                opposing_side = OrderSide.SELL if base_pos.side == "long" else OrderSide.BUY
                open_stop_ord = next(
                    (
                        o
                        for o in broker_orders
                        if o.symbol.upper() == sym
                        and o.side == opposing_side
                        and o.order_type in {OrderType.STOP, OrderType.STOP_LIMIT}
                        and o.status in {OrderStatus.PENDING, OrderStatus.SUBMITTED, OrderStatus.PARTIAL}
                    ),
                    None,
                )

                sl = base_pos.stop_loss
                tp = base_pos.take_profit
                tp1 = base_pos.take_profit_1
                init_risk = base_pos.initial_risk_per_unit
                stop_oid = base_pos.broker_stop_order_id

                if open_stop_ord is not None:
                    if sl is None and open_stop_ord.stop_price is not None:
                        sl = float(open_stop_ord.stop_price)
                    if not stop_oid:
                        stop_oid = open_stop_ord.order_id

                quote = self.market_data.get_quote(sym)
                est_atr = quote.atr if quote is not None else max(0.01, base_pos.avg_entry_price * 0.015)

                if sl is None or tp is None:
                    sz = self.risk.size_position(
                        equity=max(100.0, float(account.equity)),
                        entry_price=max(0.0001, float(base_pos.avg_entry_price or base_pos.market_price)),
                        atr=est_atr,
                        side=OrderSide.BUY if base_pos.side == "long" else OrderSide.SELL,
                        contract_multiplier=base_pos.contract_multiplier,
                        asset_class=base_pos.asset_class,
                        symbol=sym,
                    )
                    if sl is None:
                        sl = sz.stop_loss
                    if tp is None:
                        tp = sz.take_profit

                if init_risk is None or init_risk <= 0.0:
                    entry_px = max(0.0001, float(base_pos.avg_entry_price or base_pos.market_price))
                    init_risk = round(abs(entry_px - float(sl)), 4) if sl is not None else round(est_atr * self.settings.atr_sl_mult, 4)

                if tp1 is None and init_risk > 0:
                    entry_px = max(0.0001, float(base_pos.avg_entry_price or base_pos.market_price))
                    if base_pos.side == "long":
                        tp1 = round(entry_px + init_risk * self.settings.partial_tp_r, 4)
                    else:
                        tp1 = round(max(0.0001, entry_px - init_risk * self.settings.partial_tp_r), 4)

                if broker_id != "paper" and sl is not None and not stop_oid:
                    try:
                        stop_oid = await adapter.sync_stop_order(
                            sym,
                            base_pos.side,
                            base_pos.qty,
                            sl,
                            existing_order_id=None,
                            asset_class=base_pos.asset_class,
                        )
                    except Exception:
                        pass

                now_iso = _utc_iso()
                adopted_pos: Position = base_pos.model_copy(
                    update={
                        "stop_loss": sl,
                        "take_profit": tp,
                        "take_profit_1": tp1,
                        "initial_risk_per_unit": init_risk,
                        "high_water_mark": base_pos.high_water_mark or max(base_pos.avg_entry_price, base_pos.market_price),
                        "low_water_mark": base_pos.low_water_mark or min(base_pos.avg_entry_price, base_pos.market_price),
                        "stop_mode": base_pos.stop_mode or "adopted",
                        "strategy_id": strategy_id,
                        "trade_id": trade_id,
                        "broker_stop_order_id": stop_oid,
                        "updated_at": now_iso,
                    }
                )

                if broker_id == "paper":
                    live_paper = self.adapters.paper._positions.get(sym)
                    if live_paper is not None:
                        live_paper.strategy_id = strategy_id
                        live_paper.trade_id = trade_id
                        live_paper.stop_loss = sl
                        live_paper.take_profit = tp
                        live_paper.take_profit_1 = tp1
                        live_paper.initial_risk_per_unit = init_risk
                        live_paper.broker_stop_order_id = stop_oid
                        live_paper.stop_mode = adopted_pos.stop_mode
                        live_paper.updated_at = now_iso
                    self.adapters.paper.update_position_risk(
                        symbol=sym,
                        stop_loss=sl,
                        take_profit=tp,
                        high_water_mark=adopted_pos.high_water_mark,
                        low_water_mark=adopted_pos.low_water_mark,
                        breakeven_activated=adopted_pos.breakeven_activated,
                        partial_tp_taken=adopted_pos.partial_tp_taken,
                        take_profit_1=tp1,
                        bars_held=adopted_pos.bars_held,
                        trailing_atr=adopted_pos.trailing_atr,
                        stop_mode=adopted_pos.stop_mode,
                    )
                self.db.save_position(adopted_pos)

                if matched_sig is not None and not matched_sig.trade_id:
                    matched_sig.trade_id = trade_id
                    self.db.save_signal(matched_sig)

                if self.record_trade_event is not None:
                    self.record_trade_event(
                        trade_id=trade_id,
                        symbol=sym,
                        asset_class=adopted_pos.asset_class.value,
                        broker=broker_id,
                        strategy_id=strategy_id,
                        event_type="position_adopted",
                        title=f"Re-Adopted {adopted_pos.side.upper()} Position ({sym})",
                        detail=(
                            f"Recovered {adopted_pos.qty} {sym} @ {adopted_pos.avg_entry_price:.4f} on {broker_id} "
                            f"| Matched strategy '{strategy_id}' | Protective SL {sl}"
                        ),
                        price=adopted_pos.market_price,
                        qty=adopted_pos.qty,
                        stop_loss=sl,
                        take_profit=tp,
                        stop_mode=adopted_pos.stop_mode,
                        signal_id=matched_sig.signal_id if matched_sig else None,
                        order_id=stop_oid,
                        metadata={
                            "matched_signal": matched_sig.signal_id if matched_sig else None,
                            "recovered_stop_order": open_stop_ord.order_id if open_stop_ord else None,
                        },
                    )

                adopted.append(
                    {
                        "broker": broker_id,
                        "symbol": sym,
                        "side": adopted_pos.side,
                        "qty": adopted_pos.qty,
                        "entry_price": adopted_pos.avg_entry_price,
                        "strategy_id": strategy_id,
                        "trade_id": trade_id,
                        "stop_loss": sl,
                        "take_profit": tp,
                        "broker_stop_order_id": stop_oid,
                        "matched_signal_id": matched_sig.signal_id if matched_sig else None,
                    }
                )

            # Remove ghost DB positions that were closed offline at the broker
            for ghost_sym, ghost_pos in db_positions.items():
                if ghost_sym not in seen_syms:
                    self.db.delete_position(ghost_sym, broker_id)
                    if ghost_pos.trade_id and self.record_trade_event is not None:
                        self.record_trade_event(
                            trade_id=ghost_pos.trade_id,
                            symbol=ghost_sym,
                            asset_class=ghost_pos.asset_class.value,
                            broker=broker_id,
                            strategy_id=ghost_pos.strategy_id,
                            event_type="position_closed_offline",
                            title=f"Closed Offline ({ghost_sym})",
                            detail=f"Position {ghost_pos.qty} {ghost_sym} no longer open on {broker_id}; removed stale DB record.",
                            price=ghost_pos.market_price,
                            qty=ghost_pos.qty,
                        )
                    closed_offline.append(
                        {
                            "broker": broker_id,
                            "symbol": ghost_sym,
                            "trade_id": ghost_pos.trade_id,
                            "strategy_id": ghost_pos.strategy_id,
                        }
                    )

        now_done = _utc_iso()
        report = {
            "reconciled_at": now_done,
            "brokers_checked": target_brokers,
            "adopted_count": len(adopted),
            "closed_offline_count": len(closed_offline),
            "matched_count": matched_count,
            "adopted": adopted,
            "closed_offline": closed_offline,
            "errors": errors,
        }
        self.last_report = report
        self.last_reconciled_at = now_done
        if adopted or self.adopted_count == 0:
            self.adopted_count = len(adopted)
        self.db.set_state("last_reconciliation", report)

        if self.notifications is not None and (adopted or closed_offline):
            summary_parts: list[str] = []
            if adopted:
                syms = ", ".join(f"{a['symbol']} ({a['broker']})" for a in adopted)
                summary_parts.append(f"Adopted {len(adopted)} orphaned position(s): {syms}")
            if closed_offline:
                gsyms = ", ".join(f"{c['symbol']} ({c['broker']})" for c in closed_offline)
                summary_parts.append(f"Cleaned {len(closed_offline)} offline-closed ghost(s): {gsyms}")
            try:
                await self.notifications.notify(
                    event_type="reconciliation",
                    severity="warning" if adopted else "info",
                    title="Startup / Broker Position Reconciliation",
                    message=" | ".join(summary_parts),
                    key="reconcile",
                    metadata={
                        "adopted_count": len(adopted),
                        "closed_offline_count": len(closed_offline),
                    },
                    bypass_cooldown=True,
                )
            except Exception:
                pass

        return report
