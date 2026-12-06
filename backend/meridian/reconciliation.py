"""Startup & on-demand broker reconciliation engine for orphaned positions, protective stops, and ghost cleanup."""

from __future__ import annotations

import asyncio
import inspect
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional

from meridian.adapters.base import BrokerAdapter
from meridian.adapters.registry import AdapterRegistry
from meridian.config import Settings
from meridian.db import Database
from meridian.market_data import MarketDataHub
from meridian.models import (
    AssetClass,
    Fill,
    Order,
    OrderSide,
    OrderStatus,
    OrderType,
    Position,
    SignalAction,
)
from meridian.notifications import NotificationManager
from meridian.risk.asset_rules import extract_futures_root
from meridian.risk.manager import RiskManager


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_iso_dt(value: Optional[str]) -> Optional[datetime]:
    if not value or not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def _norm_symbol(symbol: Optional[str]) -> str:
    return str(symbol or "").upper().strip().replace("/", "-")


def _same_symbol(sym_a: Optional[str], sym_b: Optional[str], asset_class: Optional[AssetClass] = None) -> bool:
    a = _norm_symbol(sym_a)
    b = _norm_symbol(sym_b)
    if not a or not b:
        return False
    if a == b:
        return True
    if asset_class == AssetClass.FUTURES:
        ra = extract_futures_root(a)
        rb = extract_futures_root(b)
        if ra == rb and (ra == a or rb == b):
            return True
    return False


def build_closed_trade_record(
    position: Optional[Position] = None,
    *,
    trade_id: Optional[str] = None,
    parent_trade_id: Optional[str] = None,
    signal_id: Optional[str] = None,
    session_id: Optional[str] = None,
    broker: Optional[str] = None,
    mode: Optional[str] = None,
    symbol: Optional[str] = None,
    asset_class: Optional[AssetClass | str] = None,
    strategy_id: Optional[str] = None,
    side: Optional[str] = None,
    qty: Optional[float] = None,
    entry_price: Optional[float] = None,
    exit_price: Optional[float] = None,
    gross_pnl: Optional[float] = None,
    commission: float = 0.0,
    net_pnl: Optional[float] = None,
    return_pct: Optional[float] = None,
    r_multiple: Optional[float] = None,
    mae_r: Optional[float] = None,
    mfe_r: Optional[float] = None,
    signal_price: Optional[float] = None,
    slippage_bps: Optional[float] = None,
    hold_seconds: Optional[float] = None,
    entry_reason: Optional[str] = None,
    exit_reason: str = "close",
    regime: str = "unknown",
    opened_at: Optional[str] = None,
    closed_at: Optional[str] = None,
    contract_multiplier: Optional[float] = None,
    initial_risk_per_unit: Optional[float] = None,
    high_water_mark: Optional[float] = None,
    low_water_mark: Optional[float] = None,
) -> dict[str, Any]:
    """Construct a closed-trade dict matching the exact schema expected by _on_paper_trade_closed and trade_journal."""
    resolved_symbol = _norm_symbol(symbol or (position.symbol if position is not None else "UNKNOWN")) or "UNKNOWN"
    resolved_broker = str(broker or (position.broker if position is not None else "paper")).strip().lower() or "paper"
    if mode is not None and str(mode).strip():
        resolved_mode = str(mode).strip().lower()
    else:
        resolved_mode = "paper" if resolved_broker == "paper" else "live"

    raw_ac = asset_class if asset_class is not None else (position.asset_class if position is not None else AssetClass.EQUITY)
    resolved_asset_class = str(getattr(raw_ac, "value", raw_ac)).strip().lower() or "equity"

    raw_side = str(side or (position.side if position is not None else "long")).strip().lower()
    if raw_side == "buy":
        resolved_side = "long"
    elif raw_side == "sell":
        resolved_side = "short"
    elif raw_side in {"long", "short"}:
        resolved_side = raw_side
    else:
        resolved_side = "long"
    side_dir = 1.0 if resolved_side == "long" else -1.0

    raw_qty = float(qty if qty is not None else (position.qty if position is not None else 0.0))
    resolved_qty = round(max(0.0, abs(raw_qty)), 6)

    resolved_entry = float(
        entry_price
        if entry_price is not None
        else (position.avg_entry_price if position is not None else 0.0)
    )
    if exit_price is not None:
        resolved_exit = float(exit_price)
    elif position is not None and float(position.market_price or 0.0) > 0.0:
        resolved_exit = float(position.market_price)
    else:
        resolved_exit = resolved_entry

    raw_mult = float(
        contract_multiplier
        if contract_multiplier is not None
        else (position.contract_multiplier if position is not None else 1.0)
    )
    mult = raw_mult if raw_mult > 0.0 else 1.0

    calc_comm = round(abs(float(commission or 0.0)), 4)
    if gross_pnl is not None:
        calc_gross_pnl = float(gross_pnl)
    else:
        calc_gross_pnl = (resolved_exit - resolved_entry) * side_dir * resolved_qty * mult

    calc_net_pnl = float(net_pnl) if net_pnl is not None else (calc_gross_pnl - calc_comm)

    notional_entry = resolved_entry * resolved_qty * mult
    if return_pct is not None:
        calc_ret_pct = float(return_pct)
    else:
        calc_ret_pct = (calc_net_pnl / notional_entry * 100.0) if notional_entry > 1e-6 else 0.0

    if initial_risk_per_unit is not None:
        unit_risk = max(0.0, float(initial_risk_per_unit))
    elif position is not None and position.initial_risk_per_unit is not None and float(position.initial_risk_per_unit) > 0.0:
        unit_risk = float(position.initial_risk_per_unit)
    elif (
        position is not None
        and not position.breakeven_activated
        and position.stop_loss is not None
        and resolved_entry > 0.0
    ):
        sl_val = float(position.stop_loss)
        if (resolved_side == "long" and sl_val < resolved_entry) or (resolved_side == "short" and sl_val > resolved_entry):
            unit_risk = abs(resolved_entry - sl_val)
        else:
            unit_risk = 0.0
    else:
        unit_risk = 0.0

    if unit_risk > 0.0:
        raw_hwm = high_water_mark if high_water_mark is not None else (position.high_water_mark if position is not None else None)
        raw_lwm = low_water_mark if low_water_mark is not None else (position.low_water_mark if position is not None else None)
        hwm = max(float(raw_hwm), resolved_exit) if raw_hwm is not None else resolved_exit
        lwm = min(float(raw_lwm), resolved_exit) if raw_lwm is not None else resolved_exit
        if resolved_side == "long":
            default_mfe_r = max(0.0, (hwm - resolved_entry) / unit_risk)
            default_mae_r = max(0.0, (resolved_entry - lwm) / unit_risk)
        else:
            default_mfe_r = max(0.0, (resolved_entry - lwm) / unit_risk)
            default_mae_r = max(0.0, (hwm - resolved_entry) / unit_risk)
    else:
        default_mfe_r = 0.0
        default_mae_r = 0.0

    calc_mae_r = float(mae_r) if mae_r is not None else default_mae_r
    calc_mfe_r = float(mfe_r) if mfe_r is not None else default_mfe_r

    if r_multiple is not None:
        calc_r_mult = float(r_multiple)
    else:
        risk_dollars = unit_risk * resolved_qty * mult
        calc_r_mult = (calc_net_pnl / risk_dollars) if risk_dollars > 1e-6 else 0.0

    raw_sig_px = signal_price if signal_price is not None else (position.signal_price if position is not None else None)
    sig_px_out = round(float(raw_sig_px), 4) if raw_sig_px is not None else None
    if slippage_bps is not None:
        calc_slip_bps = float(slippage_bps)
    elif raw_sig_px is not None and float(raw_sig_px) > 0.0 and resolved_entry > 0.0:
        calc_slip_bps = ((resolved_entry - float(raw_sig_px)) / max(float(raw_sig_px), 1e-9)) * 10_000.0 * side_dir
    else:
        calc_slip_bps = 0.0

    now_iso = _utc_iso()
    resolved_closed_at = closed_at or now_iso
    resolved_opened_at = opened_at or (
        position.opened_at if position is not None and position.opened_at else resolved_closed_at
    )
    if hold_seconds is not None:
        resolved_hold = max(0.0, float(hold_seconds))
    else:
        dt_open = _parse_iso_dt(resolved_opened_at)
        dt_close = _parse_iso_dt(resolved_closed_at)
        if dt_open is not None and dt_close is not None:
            resolved_hold = max(0.0, (dt_close - dt_open).total_seconds())
        else:
            resolved_hold = 0.0

    pos_tid = position.trade_id if position is not None and position.trade_id else None
    base_tid = parent_trade_id or pos_tid
    rec_tid = trade_id or base_tid or f"tr-{resolved_broker}-{resolved_symbol.lower()}-{uuid.uuid4().hex[:8]}"
    resolved_parent_tid = base_tid or str(rec_tid).removesuffix("-tp1")

    resolved_strategy_id = (
        strategy_id
        or (position.strategy_id if position is not None and position.strategy_id else None)
        or "manual"
    )
    resolved_entry_reason = entry_reason or resolved_strategy_id
    resolved_exit_reason = exit_reason or "close"
    resolved_session_id = session_id or "default"
    resolved_regime = regime or "unknown"

    return {
        "trade_id": rec_tid,
        "parent_trade_id": resolved_parent_tid,
        "signal_id": signal_id,
        "session_id": resolved_session_id,
        "broker": resolved_broker,
        "mode": resolved_mode,
        "symbol": resolved_symbol,
        "asset_class": resolved_asset_class,
        "strategy_id": resolved_strategy_id,
        "side": resolved_side,
        "qty": resolved_qty,
        "entry_price": round(resolved_entry, 4),
        "exit_price": round(resolved_exit, 4),
        "gross_pnl": round(calc_gross_pnl, 2),
        "commission": calc_comm,
        "net_pnl": round(calc_net_pnl, 2),
        "return_pct": round(calc_ret_pct, 3),
        "r_multiple": round(calc_r_mult, 3),
        "mae_r": round(calc_mae_r, 3),
        "mfe_r": round(calc_mfe_r, 3),
        "signal_price": sig_px_out,
        "slippage_bps": round(calc_slip_bps, 2),
        "hold_seconds": round(resolved_hold, 2),
        "entry_reason": resolved_entry_reason,
        "exit_reason": resolved_exit_reason,
        "regime": resolved_regime,
        "opened_at": resolved_opened_at,
        "closed_at": resolved_closed_at,
    }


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
        on_trade_closed: Optional[Callable[[dict[str, Any]], Any]] = None,
        session_id: Optional[str] = None,
        trading_mode_getter: Optional[Callable[[], str]] = None,
    ) -> None:
        self.adapters = adapters
        self.db = db
        self.market_data = market_data
        self.risk = risk
        self.settings = settings
        self.notifications = notifications
        self.record_trade_event = record_trade_event
        self.on_trade_closed = on_trade_closed
        self.session_id = session_id
        self.trading_mode_getter = trading_mode_getter
        self._lock = asyncio.Lock()
        self._consumed_fill_qty: dict[tuple[str, str], float] = {}
        self._journaled_full_trade_ids: set[tuple[str, str, str]] = set()

        prior = self.db.get_state("last_reconciliation")
        self.last_report: Optional[dict[str, Any]] = prior if isinstance(prior, dict) else None
        self.adopted_count: int = int(prior.get("adopted_count", 0)) if isinstance(prior, dict) else 0
        self.last_reconciled_at: Optional[str] = prior.get("reconciled_at") if isinstance(prior, dict) else None

    def _resolve_session_id(self) -> str:
        return self.session_id or "default"

    def _resolve_mode(self, broker_id: str) -> str:
        if self.trading_mode_getter is not None:
            try:
                mode_val = self.trading_mode_getter()
                if isinstance(mode_val, str) and mode_val.strip():
                    return mode_val.strip().lower()
            except Exception:
                pass
        return "paper" if broker_id.lower() == "paper" else "live"

    async def _emit_trade_closed(self, record: dict[str, Any]) -> None:
        if self.on_trade_closed is not None:
            try:
                res = self.on_trade_closed(record)
                if inspect.isawaitable(res):
                    await res
                return
            except Exception:
                pass
        try:
            self.db.save_trade_journal_entry(record)
        except Exception:
            pass

    def _lookup_trade_signal_info(self, pos: Position) -> tuple[Optional[str], Optional[str]]:
        if not pos.trade_id:
            return (None, pos.strategy_id)
        try:
            sigs = self.db.list_signals_for_trade(pos.trade_id)
        except Exception:
            sigs = []
        if not sigs:
            return (None, pos.strategy_id)
        sig = sigs[0]
        return (sig.signal_id, pos.strategy_id or sig.strategy_id)

    def _resolve_close_details(
        self,
        broker_id: str,
        pos: Position,
        close_qty: float,
        broker_fills: list[Fill],
        broker_orders: list[Order],
        default_exit_reason: str,
        fallback_market_price: Optional[float] = None,
    ) -> dict[str, Any]:
        sym = _norm_symbol(pos.symbol)
        opposing_side = OrderSide.SELL if pos.side == "long" else OrderSide.BUY
        opened_dt = _parse_iso_dt(pos.opened_at)
        orders_by_id = {o.order_id: o for o in broker_orders if o.order_id}
        signal_id, strategy_id = self._lookup_trade_signal_info(pos)

        candidate_fills: list[Fill] = []
        for f in broker_fills:
            if not _same_symbol(f.symbol, sym, pos.asset_class):
                continue
            if f.side != opposing_side:
                continue
            if float(f.qty or 0.0) <= 0.0 or float(f.price or 0.0) <= 0.0:
                continue
            avail = float(f.qty) - self._consumed_fill_qty.get((broker_id, f.fill_id), 0.0)
            if avail <= 1e-8:
                continue
            if opened_dt is not None:
                f_dt = _parse_iso_dt(f.timestamp)
                if f_dt is not None and f_dt < (opened_dt - timedelta(seconds=5)):
                    continue
            candidate_fills.append(f)

        candidate_fills.sort(
            key=lambda f: (
                1 if (pos.broker_stop_order_id and f.order_id == pos.broker_stop_order_id) else 0,
                _parse_iso_dt(f.timestamp) or datetime.min.replace(tzinfo=timezone.utc),
                f.timestamp or "",
            ),
            reverse=True,
        )

        matched: list[tuple[Fill, float]] = []
        matched_qty = 0.0
        target_qty = max(0.0, float(close_qty))
        for f in candidate_fills:
            avail = float(f.qty) - self._consumed_fill_qty.get((broker_id, f.fill_id), 0.0)
            take = min(avail, target_qty - matched_qty) if target_qty > 0.0 else avail
            if take <= 1e-8:
                continue
            matched.append((f, take))
            matched_qty += take
            if target_qty <= 0.0 or matched_qty >= target_qty - 1e-8:
                break

        if matched and matched_qty > 1e-8:
            exit_price = sum(float(f.price) * q for f, q in matched) / matched_qty
            commission = sum(
                abs(float(f.commission or 0.0)) * (q / max(float(f.qty), 1e-9))
                for f, q in matched
            )
            latest_fill = max(
                matched,
                key=lambda item: _parse_iso_dt(item[0].timestamp) or datetime.min.replace(tzinfo=timezone.utc),
            )[0]
            closed_at = latest_fill.timestamp or _utc_iso()

            exit_reason: Optional[str] = None
            for f, _ in matched:
                if f.reason:
                    exit_reason = str(f.reason)
                    break
                ord_obj = orders_by_id.get(f.order_id) if f.order_id else None
                if ord_obj is not None:
                    if ord_obj.reason:
                        exit_reason = str(ord_obj.reason)
                        break
                    if (
                        (pos.broker_stop_order_id and ord_obj.order_id == pos.broker_stop_order_id)
                        or ord_obj.order_type in {OrderType.STOP, OrderType.STOP_LIMIT}
                    ):
                        exit_reason = "broker_stop_loss"
                        break
                    if ord_obj.order_type == OrderType.LIMIT:
                        exit_reason = "broker_take_profit"
                        break
                if pos.broker_stop_order_id and f.order_id == pos.broker_stop_order_id:
                    exit_reason = "broker_stop_loss"
                    break

            if not exit_reason:
                if pos.stop_loss is not None and (
                    (pos.side == "long" and exit_price <= float(pos.stop_loss) + 1e-6)
                    or (pos.side == "short" and exit_price >= float(pos.stop_loss) - 1e-6)
                ):
                    exit_reason = "broker_stop_loss"
                elif pos.take_profit is not None and (
                    (pos.side == "long" and exit_price >= float(pos.take_profit) - 1e-6)
                    or (pos.side == "short" and exit_price <= float(pos.take_profit) + 1e-6)
                ):
                    exit_reason = "broker_take_profit"
                else:
                    exit_reason = default_exit_reason

            return {
                "exit_price": exit_price,
                "commission": commission,
                "closed_at": closed_at,
                "exit_reason": exit_reason,
                "signal_id": signal_id,
                "strategy_id": strategy_id,
                "consumed_fills": [(f.fill_id, q) for f, q in matched],
            }

        # Fallback 1: matching FILLED order on the broker
        filled_orders: list[Order] = []
        for o in broker_orders:
            if not _same_symbol(o.symbol, sym, pos.asset_class):
                continue
            if o.side != opposing_side or o.status != OrderStatus.FILLED:
                continue
            px = o.avg_fill_price or o.stop_price or o.limit_price
            if px is None or float(px) <= 0.0:
                continue
            if opened_dt is not None:
                o_dt = _parse_iso_dt(o.updated_at or o.created_at)
                if o_dt is not None and o_dt < (opened_dt - timedelta(seconds=5)):
                    continue
            filled_orders.append(o)

        if filled_orders:
            filled_orders.sort(
                key=lambda o: (
                    1 if (pos.broker_stop_order_id and o.order_id == pos.broker_stop_order_id) else 0,
                    _parse_iso_dt(o.updated_at or o.created_at) or datetime.min.replace(tzinfo=timezone.utc),
                ),
                reverse=True,
            )
            ord_best = filled_orders[0]
            exit_price = float(ord_best.avg_fill_price or ord_best.stop_price or ord_best.limit_price)
            if ord_best.reason:
                exit_reason = str(ord_best.reason)
            elif (
                (pos.broker_stop_order_id and ord_best.order_id == pos.broker_stop_order_id)
                or ord_best.order_type in {OrderType.STOP, OrderType.STOP_LIMIT}
            ):
                exit_reason = "broker_stop_loss"
            elif ord_best.order_type == OrderType.LIMIT:
                exit_reason = "broker_take_profit"
            else:
                exit_reason = default_exit_reason
            return {
                "exit_price": exit_price,
                "commission": 0.0,
                "closed_at": ord_best.updated_at or _utc_iso(),
                "exit_reason": exit_reason,
                "signal_id": signal_id or ord_best.signal_id,
                "strategy_id": strategy_id or ord_best.strategy_id,
                "consumed_fills": [],
            }

        # Fallback 2: latest market quote or position mark
        quote = self.market_data.get_quote(sym) or self.market_data.get_quote(pos.symbol.upper())
        quote_px = float(quote.last) if (quote is not None and float(quote.last or 0.0) > 0.0) else None
        if fallback_market_price is not None and float(fallback_market_price) > 0.0:
            exit_price = float(fallback_market_price)
        elif quote_px is not None:
            exit_price = quote_px
        elif float(pos.market_price or 0.0) > 0.0:
            exit_price = float(pos.market_price)
        else:
            exit_price = float(pos.avg_entry_price or 0.0)

        return {
            "exit_price": exit_price,
            "commission": 0.0,
            "closed_at": _utc_iso(),
            "exit_reason": default_exit_reason,
            "signal_id": signal_id,
            "strategy_id": strategy_id,
            "consumed_fills": [],
        }

    def _mark_consumed_fills(self, broker_id: str, consumed_fills: list[tuple[str, float]]) -> None:
        for fill_id, qty_taken in consumed_fills:
            key = (broker_id, fill_id)
            self._consumed_fill_qty[key] = self._consumed_fill_qty.get(key, 0.0) + float(qty_taken)

    async def _cancel_orphaned_stops(
        self,
        adapter: BrokerAdapter,
        pos: Position,
        broker_orders: list[Order],
        broker_fills: list[Fill],
    ) -> list[str]:
        sym = _norm_symbol(pos.symbol)
        opposing_side = OrderSide.SELL if pos.side == "long" else OrderSide.BUY
        filled_order_ids = {f.order_id for f in broker_fills if f.order_id}
        orders_by_id = {o.order_id: o for o in broker_orders if o.order_id}

        stop_ids: list[str] = []
        if pos.broker_stop_order_id:
            oid = pos.broker_stop_order_id
            ord_obj = orders_by_id.get(oid)
            already_done = (
                oid in filled_order_ids
                or (ord_obj is not None and ord_obj.status in {OrderStatus.FILLED, OrderStatus.CANCELED, OrderStatus.REJECTED})
            )
            if not already_done:
                stop_ids.append(oid)

        for o in broker_orders:
            if (
                _same_symbol(o.symbol, sym, pos.asset_class)
                and o.side == opposing_side
                and o.order_type in {OrderType.STOP, OrderType.STOP_LIMIT}
                and o.status in {OrderStatus.NEW, OrderStatus.PARTIALLY_FILLED}
                and o.order_id
                and o.order_id not in stop_ids
            ):
                stop_ids.append(o.order_id)

        canceled: list[str] = []
        for oid in stop_ids:
            try:
                await adapter.cancel_order(oid)
                canceled.append(oid)
            except Exception:
                pass
        return canceled

    async def reconcile_all(self, brokers: Optional[list[str]] = None) -> dict[str, Any]:
        """Reconcile active/configured brokers against persisted SQLite positions, orders, and signals."""
        async with self._lock:
            if brokers:
                target_brokers = list(dict.fromkeys(b.strip().lower() for b in brokers if b and b.strip()))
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

                db_positions = {_norm_symbol(p.symbol): p for p in self.db.list_positions(broker=broker_id)}
                seen_syms: set[str] = set()

                for pos in broker_positions:
                    if abs(float(pos.qty or 0.0)) <= 1e-8:
                        continue
                    sym = _norm_symbol(pos.symbol)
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
                            if _norm_symbol(s.symbol) == sym and s.action == want_action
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
                            if _norm_symbol(o.symbol) == sym
                            and o.side == opposing_side
                            and o.order_type in {OrderType.STOP, OrderType.STOP_LIMIT}
                            and o.status in {OrderStatus.NEW, OrderStatus.PARTIALLY_FILLED}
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
                ghosts = [
                    (ghost_sym, ghost_pos)
                    for ghost_sym, ghost_pos in db_positions.items()
                    if ghost_sym not in seen_syms
                ]
                broker_fills: list[Fill] = []
                if ghosts and broker_id != "paper":
                    try:
                        broker_fills = await adapter.get_fills(limit=120)
                    except Exception:
                        broker_fills = []

                for ghost_sym, ghost_pos in ghosts:
                    if broker_id != "paper":
                        already_journaled = bool(
                            ghost_pos.trade_id
                            and (broker_id, ghost_sym, ghost_pos.trade_id) in self._journaled_full_trade_ids
                        )
                        canceled_stops = await self._cancel_orphaned_stops(
                            adapter,
                            ghost_pos,
                            broker_orders,
                            broker_fills,
                        )
                        details = self._resolve_close_details(
                            broker_id=broker_id,
                            pos=ghost_pos,
                            close_qty=float(ghost_pos.qty),
                            broker_fills=broker_fills,
                            broker_orders=broker_orders,
                            default_exit_reason="reconciled_offline_close",
                        )
                        record = build_closed_trade_record(
                            ghost_pos,
                            trade_id=ghost_pos.trade_id,
                            parent_trade_id=ghost_pos.trade_id,
                            signal_id=details["signal_id"],
                            session_id=self._resolve_session_id(),
                            broker=broker_id,
                            mode=self._resolve_mode(broker_id),
                            strategy_id=details["strategy_id"],
                            qty=float(ghost_pos.qty),
                            exit_price=details["exit_price"],
                            commission=details["commission"],
                            exit_reason=details["exit_reason"],
                            closed_at=details["closed_at"],
                        )
                        if not already_journaled:
                            await self._emit_trade_closed(record)
                            self._mark_consumed_fills(broker_id, details["consumed_fills"])
                            self._journaled_full_trade_ids.add((broker_id, ghost_sym, record["trade_id"]))
                            if ghost_pos.trade_id:
                                self._journaled_full_trade_ids.add((broker_id, ghost_sym, ghost_pos.trade_id))

                        self.db.delete_position(ghost_pos.symbol, broker_id)
                        if ghost_pos.trade_id and self.record_trade_event is not None:
                            self.record_trade_event(
                                trade_id=ghost_pos.trade_id,
                                symbol=ghost_sym,
                                asset_class=ghost_pos.asset_class.value,
                                broker=broker_id,
                                strategy_id=record["strategy_id"],
                                event_type="position_closed_offline",
                                title=f"Closed Offline ({ghost_sym})",
                                detail=(
                                    f"Position {ghost_pos.qty} {ghost_sym} closed offline on {broker_id} "
                                    f"@ {record['exit_price']:.4f} | Net ${record['net_pnl']:+.2f} ({record['exit_reason']})"
                                ),
                                price=record["exit_price"],
                                qty=ghost_pos.qty,
                                r_multiple=record["r_multiple"],
                                pnl=record["net_pnl"],
                                signal_id=record["signal_id"],
                                timestamp=record["closed_at"],
                            )
                        closed_offline.append(
                            {
                                "broker": broker_id,
                                "symbol": ghost_sym,
                                "trade_id": record["trade_id"],
                                "strategy_id": record["strategy_id"],
                                "exit_price": record["exit_price"],
                                "net_pnl": record["net_pnl"],
                                "exit_reason": record["exit_reason"],
                                "canceled_stop_orders": canceled_stops,
                            }
                        )
                    else:
                        self.db.delete_position(ghost_pos.symbol, broker_id)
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

    async def sync_external_closes(self, brokers: Optional[list[str]] = None) -> dict[str, Any]:
        """Detect live non-paper positions closed or reduced externally at the broker and journal them."""
        async with self._lock:
            if brokers is not None:
                target_brokers = list(
                    dict.fromkeys(
                        b.strip().lower()
                        for b in brokers
                        if b and b.strip() and b.strip().lower() != "paper"
                    )
                )
            else:
                ordered: list[str] = []
                if self.adapters.active_broker and self.adapters.active_broker != "paper":
                    ordered.append(self.adapters.active_broker.lower())
                for meta in self.adapters.list_adapters():
                    aid = str(meta.get("adapter_id", "")).lower()
                    if aid and aid != "paper" and meta.get("configured"):
                        ordered.append(aid)
                for p in self.db.list_positions():
                    if p.broker and p.broker.lower() != "paper":
                        ordered.append(p.broker.lower())
                target_brokers = list(dict.fromkeys(ordered))

            closed: list[dict[str, Any]] = []
            reduced: list[dict[str, Any]] = []
            errors: list[dict[str, str]] = []

            for broker_id in target_brokers:
                db_positions = self.db.list_positions(broker=broker_id)
                if not db_positions:
                    continue

                try:
                    adapter = self.adapters.get(broker_id)
                    if not adapter.is_configured():
                        continue
                    broker_positions = await adapter.get_positions()
                except Exception as exc:
                    errors.append({"broker": broker_id, "error": str(exc)})
                    continue

                live_by_sym: dict[str, Position] = {}
                live_by_root: dict[str, Position] = {}
                for bp in broker_positions:
                    if abs(float(bp.qty or 0.0)) <= 1e-8:
                        continue
                    nsym = _norm_symbol(bp.symbol)
                    live_by_sym[nsym] = bp
                    if bp.asset_class == AssetClass.FUTURES:
                        root = extract_futures_root(nsym)
                        live_by_root.setdefault(root, bp)

                def _match_broker_pos(dbp: Position) -> Optional[Position]:
                    ns = _norm_symbol(dbp.symbol)
                    if ns in live_by_sym:
                        return live_by_sym[ns]
                    if dbp.asset_class == AssetClass.FUTURES:
                        root = extract_futures_root(ns)
                        cand = live_by_root.get(root)
                        if cand is not None:
                            cand_sym = _norm_symbol(cand.symbol)
                            if root == ns or root == cand_sym:
                                return cand
                    return None

                has_changes = False
                for db_pos in db_positions:
                    bp = _match_broker_pos(db_pos)
                    if (
                        bp is None
                        or bp.side != db_pos.side
                        or float(bp.qty) < float(db_pos.qty) - 1e-6
                    ):
                        has_changes = True
                        break

                if not has_changes:
                    continue

                try:
                    broker_fills = await adapter.get_fills(limit=120)
                except Exception:
                    broker_fills = []
                try:
                    broker_orders = await adapter.get_orders(limit=120)
                except Exception:
                    broker_orders = []

                for db_pos in db_positions:
                    sym = _norm_symbol(db_pos.symbol)
                    bp = _match_broker_pos(db_pos)

                    # Still open in same direction at full (or increased) size -> do not journal
                    if bp is not None and bp.side == db_pos.side and float(bp.qty) >= float(db_pos.qty) - 1e-6:
                        continue

                    # Case 1: Partially reduced externally at the broker
                    if bp is not None and bp.side == db_pos.side and float(bp.qty) > 1e-8:
                        remaining_qty = round(float(bp.qty), 6)
                        closed_qty = round(float(db_pos.qty) - remaining_qty, 6)
                        if closed_qty <= 1e-8:
                            continue
                        parent_tid = db_pos.trade_id or f"tr-{broker_id}-{sym.lower()}-{uuid.uuid4().hex[:8]}"
                        partial_tid = f"{parent_tid}-ext-{uuid.uuid4().hex[:6]}"
                        fallback_px = float(bp.market_price) if float(bp.market_price or 0.0) > 0.0 else None

                        details = self._resolve_close_details(
                            broker_id=broker_id,
                            pos=db_pos,
                            close_qty=closed_qty,
                            broker_fills=broker_fills,
                            broker_orders=broker_orders,
                            default_exit_reason="external_partial_close",
                            fallback_market_price=fallback_px,
                        )
                        record = build_closed_trade_record(
                            db_pos,
                            trade_id=partial_tid,
                            parent_trade_id=parent_tid,
                            signal_id=details["signal_id"],
                            session_id=self._resolve_session_id(),
                            broker=broker_id,
                            mode=self._resolve_mode(broker_id),
                            strategy_id=details["strategy_id"],
                            qty=closed_qty,
                            exit_price=details["exit_price"],
                            commission=details["commission"],
                            exit_reason=details["exit_reason"],
                            closed_at=details["closed_at"],
                        )
                        await self._emit_trade_closed(record)
                        self._mark_consumed_fills(broker_id, details["consumed_fills"])

                        new_stop_oid = db_pos.broker_stop_order_id
                        if db_pos.stop_loss is not None:
                            try:
                                new_stop_oid = await adapter.sync_stop_order(
                                    db_pos.symbol,
                                    db_pos.side,
                                    remaining_qty,
                                    float(db_pos.stop_loss),
                                    existing_order_id=db_pos.broker_stop_order_id,
                                    asset_class=db_pos.asset_class,
                                )
                            except Exception:
                                pass

                        updated_pos = db_pos.model_copy(
                            update={
                                "qty": remaining_qty,
                                "market_price": float(bp.market_price or details["exit_price"] or db_pos.market_price),
                                "realized_pnl": round(float(db_pos.realized_pnl or 0.0) + float(record["net_pnl"]), 2),
                                "trade_id": parent_tid,
                                "broker_stop_order_id": new_stop_oid,
                                "updated_at": _utc_iso(),
                            }
                        )
                        self.db.save_position(updated_pos)

                        if self.record_trade_event is not None:
                            self.record_trade_event(
                                trade_id=parent_tid,
                                symbol=sym,
                                asset_class=db_pos.asset_class.value,
                                broker=broker_id,
                                strategy_id=record["strategy_id"],
                                event_type="external_partial_close",
                                title=f"External Partial Close ({sym})",
                                detail=(
                                    f"Broker reduced {sym} by {closed_qty} (remaining {remaining_qty}) "
                                    f"@ {record['exit_price']:.4f} | Net ${record['net_pnl']:+.2f} ({record['exit_reason']})"
                                ),
                                price=record["exit_price"],
                                qty=closed_qty,
                                stop_loss=db_pos.stop_loss,
                                r_multiple=record["r_multiple"],
                                pnl=record["net_pnl"],
                                order_id=new_stop_oid,
                                signal_id=record["signal_id"],
                                timestamp=record["closed_at"],
                            )

                        reduced.append(
                            {
                                "broker": broker_id,
                                "symbol": sym,
                                "trade_id": record["trade_id"],
                                "parent_trade_id": parent_tid,
                                "strategy_id": record["strategy_id"],
                                "side": record["side"],
                                "closed_qty": record["qty"],
                                "remaining_qty": remaining_qty,
                                "exit_price": record["exit_price"],
                                "net_pnl": record["net_pnl"],
                                "exit_reason": record["exit_reason"],
                                "broker_stop_order_id": new_stop_oid,
                            }
                        )
                        continue

                    # Case 2: Fully closed or flipped externally at the broker
                    if db_pos.trade_id and (broker_id, sym, db_pos.trade_id) in self._journaled_full_trade_ids:
                        self.db.delete_position(db_pos.symbol, broker_id)
                        continue

                    canceled_stops = await self._cancel_orphaned_stops(
                        adapter,
                        db_pos,
                        broker_orders,
                        broker_fills,
                    )
                    details = self._resolve_close_details(
                        broker_id=broker_id,
                        pos=db_pos,
                        close_qty=float(db_pos.qty),
                        broker_fills=broker_fills,
                        broker_orders=broker_orders,
                        default_exit_reason="external_broker_close",
                    )
                    record = build_closed_trade_record(
                        db_pos,
                        trade_id=db_pos.trade_id,
                        parent_trade_id=db_pos.trade_id,
                        signal_id=details["signal_id"],
                        session_id=self._resolve_session_id(),
                        broker=broker_id,
                        mode=self._resolve_mode(broker_id),
                        strategy_id=details["strategy_id"],
                        qty=float(db_pos.qty),
                        exit_price=details["exit_price"],
                        commission=details["commission"],
                        exit_reason=details["exit_reason"],
                        closed_at=details["closed_at"],
                    )
                    await self._emit_trade_closed(record)
                    self._mark_consumed_fills(broker_id, details["consumed_fills"])
                    self._journaled_full_trade_ids.add((broker_id, sym, record["trade_id"]))
                    if db_pos.trade_id:
                        self._journaled_full_trade_ids.add((broker_id, sym, db_pos.trade_id))

                    self.db.delete_position(db_pos.symbol, broker_id)

                    if self.record_trade_event is not None:
                        self.record_trade_event(
                            trade_id=record["parent_trade_id"],
                            symbol=sym,
                            asset_class=db_pos.asset_class.value,
                            broker=broker_id,
                            strategy_id=record["strategy_id"],
                            event_type="external_close",
                            title=f"External Broker Close ({sym})",
                            detail=(
                                f"Detected external close of {db_pos.qty} {sym} on {broker_id} "
                                f"@ {record['exit_price']:.4f} | Net ${record['net_pnl']:+.2f} ({record['exit_reason']})"
                            ),
                            price=record["exit_price"],
                            qty=float(db_pos.qty),
                            r_multiple=record["r_multiple"],
                            pnl=record["net_pnl"],
                            signal_id=record["signal_id"],
                            timestamp=record["closed_at"],
                        )

                    closed.append(
                        {
                            "broker": broker_id,
                            "symbol": sym,
                            "trade_id": record["trade_id"],
                            "parent_trade_id": record["parent_trade_id"],
                            "strategy_id": record["strategy_id"],
                            "side": record["side"],
                            "closed_qty": record["qty"],
                            "remaining_qty": 0.0,
                            "exit_price": record["exit_price"],
                            "net_pnl": record["net_pnl"],
                            "exit_reason": record["exit_reason"],
                            "canceled_stop_orders": canceled_stops,
                        }
                    )

            now_done = _utc_iso()
            report = {
                "synced_at": now_done,
                "brokers_checked": target_brokers,
                "closed_count": len(closed),
                "reduced_count": len(reduced),
                "closed": closed,
                "reduced": reduced,
                "errors": errors,
            }

            if self.notifications is not None and (closed or reduced):
                parts: list[str] = []
                if closed:
                    csyms = ", ".join(f"{c['symbol']} ({c['broker']})" for c in closed)
                    parts.append(f"External close(s) journaled: {csyms}")
                if reduced:
                    rsyms = ", ".join(f"{r['symbol']} ({r['broker']})" for r in reduced)
                    parts.append(f"External partial reduction(s) journaled: {rsyms}")
                try:
                    await self.notifications.notify(
                        event_type="reconciliation",
                        severity="info",
                        title="External Broker Close Synced",
                        message=" | ".join(parts),
                        key="sync_external_closes",
                        metadata={
                            "closed_count": len(closed),
                            "reduced_count": len(reduced),
                        },
                        bypass_cooldown=True,
                    )
                except Exception:
                    pass

            return report
