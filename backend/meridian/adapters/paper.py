"""Stateful multi-asset Paper execution adapter backed by SQLite + MarketDataHub."""

from __future__ import annotations

import threading
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from meridian.adapters.base import BrokerAdapter
from meridian.config import Settings
from meridian.db import Database
from meridian.market_data import MarketDataHub
from meridian.models import (
    AccountSnapshot,
    AssetClass,
    Fill,
    OptionType,
    Order,
    OrderRequest,
    OrderSide,
    OrderStatus,
    OrderType,
    Position,
)
from meridian.quant.black_scholes import price_and_greeks
from meridian.risk.asset_rules import (
    estimate_commission,
    get_futures_spec,
    is_occ_option_symbol,
    parse_occ_symbol,
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class PaperAdapter(BrokerAdapter):
    """Full-featured multi-asset paper simulator with slippage, commissions, pending limit/stop, and PnL accounting."""

    adapter_id = "paper"
    display_name = "Meridian Paper Engine"
    supported_assets = [
        AssetClass.EQUITY,
        AssetClass.CRYPTO,
        AssetClass.FUTURES,
        AssetClass.OPTIONS,
        AssetClass.FOREX,
    ]
    capabilities = [
        "market_orders",
        "limit_orders",
        "stop_orders",
        "stop_limit_orders",
        "short_selling",
        "trailing_sl_tp",
        "multi_asset_multipliers",
        "multi_leg_options",
    ]

    def __init__(
        self,
        settings: Settings,
        market_data: MarketDataHub,
        db: Optional[Database] = None,
    ) -> None:
        self.settings = settings
        self.market_data = market_data
        self.db = db
        self.on_trade_closed: Optional[Callable[[dict[str, Any]], None]] = None
        self._lock = threading.RLock()

        saved_state = self.db.get_state("paper_account") if self.db else None
        if saved_state:
            self._cash = float(saved_state["cash"])
            self._realized_pnl = float(saved_state["realized_pnl"])
            self._day_start_equity = float(saved_state["day_start_equity"])
            self._peak_equity = float(saved_state.get("peak_equity", self._day_start_equity))
        else:
            self._cash = float(settings.initial_capital)
            self._realized_pnl = 0.0
            self._day_start_equity = float(settings.initial_capital)
            self._peak_equity = float(settings.initial_capital)
            self._persist_account_state()

        self._orders: dict[str, Order] = {}
        self._fills: list[Fill] = []
        self._positions: dict[str, Position] = {}
        self._occ_anchors: dict[str, tuple[float, float, float]] = {}

        if self.db:
            for o in self.db.list_orders(broker=self.adapter_id, limit=250):
                self._orders[o.order_id] = o
            self._fills = list(self.db.list_fills(broker=self.adapter_id, limit=250))
            for p in self.db.list_positions(broker=self.adapter_id):
                self._positions[p.symbol] = p

    def _persist_account_state(self) -> None:
        if self.db:
            self.db.set_state(
                "paper_account",
                {
                    "cash": round(self._cash, 4),
                    "realized_pnl": round(self._realized_pnl, 4),
                    "day_start_equity": round(self._day_start_equity, 4),
                    "peak_equity": round(self._peak_equity, 4),
                },
            )

    def is_configured(self) -> bool:
        return True

    async def health_check(self) -> dict[str, Any]:
        return {
            "adapter_id": self.adapter_id,
            "ok": True,
            "configured": True,
            "status": "ready",
            "mode": "simulation",
            "open_positions": len(self._positions),
        }

    def _mark_price(self, symbol: str) -> float:
        sym = symbol.upper()
        q = self.market_data.get_quote(sym)
        if q is not None:
            return q.last
        occ = parse_occ_symbol(sym)
        if occ is not None:
            und_q = self.market_data.get_quote(occ["underlying"])
            spec = self.market_data.get_spec(occ["underlying"])
            if und_q is not None:
                spot_now = und_q.last
                T = max(1.0 / 365.0, float(occ["dte_days"]) / 365.0)
                iv = spec.annual_vol if spec else 0.25
                opt_t = OptionType(occ["option_type"])
                theo_now = price_and_greeks(spot_now, occ["strike"], T, 0.045, iv, opt_t).price
                anchor = self._occ_anchors.get(sym)
                if anchor is not None:
                    a_spot, a_fill, a_iv = anchor
                    if abs(spot_now - a_spot) <= 1e-6:
                        return a_fill
                    theo_entry = price_and_greeks(a_spot, occ["strike"], T, 0.045, a_iv, opt_t).price
                    theo_mv = price_and_greeks(spot_now, occ["strike"], T, 0.045, a_iv, opt_t).price
                    return round(max(0.01, a_fill + (theo_mv - theo_entry)), 2)
                return round(max(0.01, theo_now), 2)
        pos = self._positions.get(sym)
        return pos.market_price if pos else 100.0

    def _compute_snapshot(self) -> AccountSnapshot:
        unrealized = 0.0
        gross_exposure = 0.0
        margin_used = 0.0
        now = _now_iso()
        for sym, pos in self._positions.items():
            mark = self._mark_price(sym)
            pos.market_price = mark
            direction = 1.0 if pos.side == "long" else -1.0
            pos.unrealized_pnl = round(
                (mark - pos.avg_entry_price) * direction * pos.qty * pos.contract_multiplier,
                2,
            )
            pos.updated_at = now
            unrealized += pos.unrealized_pnl
            if pos.asset_class == AssetClass.FUTURES:
                fspec = get_futures_spec(sym)
                per_ct = (
                    (fspec.intraday_margin if self.settings.futures_intraday_only_under_overnight else fspec.overnight_margin)
                    if fspec
                    else 250.0
                )
                margin_used += pos.qty * per_ct
                gross_exposure += abs(pos.qty * mark * pos.contract_multiplier)
            else:
                gross_exposure += abs(pos.qty * mark * pos.contract_multiplier)
                margin_used += abs(pos.qty * mark * pos.contract_multiplier)

        equity = self._cash + unrealized
        if equity > self._peak_equity:
            self._peak_equity = equity
        day_pnl = equity - self._day_start_equity
        peak = max(self._peak_equity, self._day_start_equity)
        dd_pct = max(0.0, (peak - equity) / peak) if peak > 0 and equity > 0 else 0.0
        leverage = (gross_exposure / equity) if equity > 0 else 0.0
        effective_bp = max(0.0, equity * self.settings.max_gross_leverage - margin_used)

        return AccountSnapshot(
            broker=self.adapter_id,
            equity=round(equity, 2),
            cash=round(self._cash, 2),
            buying_power=round(effective_bp, 2),
            realized_pnl=round(self._realized_pnl, 2),
            unrealized_pnl=round(unrealized, 2),
            day_pnl=round(day_pnl, 2),
            day_start_equity=round(self._day_start_equity, 2),
            drawdown_pct=round(dd_pct, 6),
            gross_exposure=round(gross_exposure, 2),
            leverage=round(leverage, 4),
            updated_at=now,
        )

    def reset_drawdown_baseline(self) -> AccountSnapshot:
        """Rebase day-start and peak equity to current mark-to-market equity after kill-switch reset."""
        with self._lock:
            snap = self._compute_snapshot()
            cur_eq = max(0.0, float(snap.equity))
            self._day_start_equity = cur_eq
            self._peak_equity = cur_eq
            self._persist_account_state()
            return self._compute_snapshot()

    def reset_account(self, initial_capital: Optional[float] = None, clear_history: bool = True) -> AccountSnapshot:
        """Reset paper cash/positions (and active paper history) while keeping persistent trade_journal intact."""
        with self._lock:
            cap = float(initial_capital if initial_capital is not None else self.settings.initial_capital)
            if cap <= 0.0:
                raise ValueError("initial_capital must be positive")
            self._positions.clear()
            self._cash = cap
            self._realized_pnl = 0.0
            self._day_start_equity = cap
            self._peak_equity = cap
            if clear_history:
                self._orders.clear()
                self._fills.clear()
                if self.db:
                    self.db.clear_paper_trading_records()
            elif self.db:
                for p in list(self.db.list_positions(broker=self.adapter_id)):
                    self.db.delete_position(p.symbol, self.adapter_id)
            self._persist_account_state()
            return self._compute_snapshot()

    def adjust_balance(self, amount: float, mode: str = "set") -> AccountSnapshot:
        """Manually adjust paper cash balance ('set' | 'deposit' | 'withdraw') and rebase drawdown cleanly."""
        with self._lock:
            m = mode.strip().lower()
            amt = float(amount)
            if m not in {"set", "deposit", "withdraw"}:
                raise ValueError("mode must be 'set', 'deposit', or 'withdraw'")
            if amt < 0.0 or (m == "set" and amt <= 0.0):
                raise ValueError("Adjustment amount must be positive")

            if m == "set":
                self._cash = amt
            elif m == "deposit":
                self._cash += amt
            else:
                if amt > self._cash + 1e-9:
                    raise ValueError(
                        f"Withdraw amount (${amt:,.2f}) exceeds available paper cash (${self._cash:,.2f})"
                    )
                self._cash -= amt

            snap = self._compute_snapshot()
            new_eq = max(0.0, float(snap.equity))
            self._day_start_equity = new_eq
            self._peak_equity = new_eq
            self._persist_account_state()
            return self._compute_snapshot()

    async def get_account(self) -> AccountSnapshot:
        with self._lock:
            return self._compute_snapshot()

    async def get_positions(self) -> list[Position]:
        with self._lock:
            self._compute_snapshot()
            return list(self._positions.values())

    async def get_orders(self, limit: int = 100) -> list[Order]:
        with self._lock:
            orders = sorted(self._orders.values(), key=lambda x: x.created_at, reverse=True)
            return orders[:limit]

    async def get_fills(self, limit: int = 100) -> list[Fill]:
        with self._lock:
            fills = sorted(self._fills, key=lambda x: x.timestamp, reverse=True)
            return fills[:limit]

    def update_position_risk(
        self,
        symbol: str,
        stop_loss: Optional[float],
        take_profit: Optional[float],
        high_water_mark: Optional[float],
        low_water_mark: Optional[float],
        breakeven_activated: bool,
        partial_tp_taken: Optional[bool] = None,
        take_profit_1: Optional[float] = None,
        bars_held: Optional[int] = None,
        trailing_atr: Optional[float] = None,
        stop_mode: Optional[str] = None,
    ) -> Optional[Position]:
        with self._lock:
            pos = self._positions.get(symbol.upper())
            if not pos:
                return None
            pos.stop_loss = stop_loss
            pos.take_profit = take_profit
            pos.high_water_mark = high_water_mark
            pos.low_water_mark = low_water_mark
            pos.breakeven_activated = breakeven_activated
            if partial_tp_taken is not None:
                pos.partial_tp_taken = partial_tp_taken
            if take_profit_1 is not None:
                pos.take_profit_1 = take_profit_1
            if bars_held is not None:
                pos.bars_held = int(bars_held)
            if trailing_atr is not None:
                pos.trailing_atr = float(trailing_atr)
            if stop_mode is not None:
                pos.stop_mode = str(stop_mode)
            pos.updated_at = _now_iso()
            if self.db:
                self.db.save_position(pos)
            return pos

    def _compute_tp1(
        self,
        fill_px: float,
        side_dir: float,
        init_risk: Optional[float],
        full_tp: Optional[float],
        asset_class: AssetClass,
    ) -> Optional[float]:
        if init_risk is None or init_risk <= 0.0 or self.settings.partial_tp_r <= 0.0:
            return None
        cand = fill_px + init_risk * self.settings.partial_tp_r if side_dir > 0 else fill_px - init_risk * self.settings.partial_tp_r
        if full_tp is not None:
            if side_dir > 0 and cand >= full_tp:
                return None
            if side_dir < 0 and cand <= full_tp:
                return None
        decimals = 4 if asset_class == AssetClass.FOREX else 2
        return round(max(0.0001, cand), decimals)

    def _execute_fill(self, order: Order, raw_price: float) -> None:
        sym = order.symbol.upper()
        is_occ = is_occ_option_symbol(sym)
        order_dir = 1.0 if order.side == OrderSide.BUY else -1.0
        order_meta = order.meta or {}
        signal_price = float(order_meta.get("signal_price") or raw_price)

        if order.asset_class == AssetClass.OPTIONS or is_occ:
            fill_px = raw_price  # Options fill at negotiated/mid limit or quote price
        elif (
            order.order_type == OrderType.LIMIT
            and order_meta.get("smart_limit")
            and order.limit_price is not None
        ):
            min_slip = (self.settings.paper_slippage_bps * 0.35) / 10_000.0
            if order.side == OrderSide.BUY:
                fill_px = min(float(order.limit_price), raw_price * (1.0 + min_slip))
            else:
                fill_px = max(float(order.limit_price), raw_price * (1.0 - min_slip))
        else:
            slip = self.settings.paper_slippage_bps / 10_000.0
            fill_px = raw_price * (1.0 + slip) if order.side == OrderSide.BUY else raw_price * (1.0 - slip)
        fill_px = round(max(0.0001, fill_px), 4)
        slippage_bps = round(((fill_px - signal_price) / max(signal_price, 1e-9)) * 10_000.0 * order_dir, 2)

        mult = 100.0 if (order.asset_class == AssetClass.OPTIONS or is_occ) else self.market_data.get_contract_multiplier(order.symbol)
        is_maker = bool(order_meta.get("post_only"))
        commission = estimate_commission(
            sym,
            order.asset_class,
            order.qty,
            fill_px,
            mult,
            self.settings.paper_commission_bps,
            is_maker=is_maker,
        )
        self._cash -= commission

        existing = self._positions.get(sym)
        realized = 0.0
        now = _now_iso()
        closed_trade_record: Optional[dict[str, Any]] = None
        orig_strategy = existing.strategy_id if existing else order.strategy_id

        if existing is None:
            trade_id = order.trade_id or order_meta.get("trade_id") or f"tr-{uuid.uuid4().hex[:12]}"
            order.trade_id = trade_id
            init_risk = abs(fill_px - order.stop_loss) if order.stop_loss is not None else None
            tp1 = self._compute_tp1(fill_px, order_dir, init_risk, order.take_profit, order.asset_class)
            if is_occ:
                occ = parse_occ_symbol(sym)
                if occ:
                    uq = self.market_data.get_quote(occ["underlying"])
                    uspec = self.market_data.get_spec(occ["underlying"])
                    a_spot = uq.last if uq else (uspec.base_price if uspec else 100.0)
                    a_iv = float(order_meta.get("iv") or (uspec.annual_vol if uspec else 0.25))
                    self._occ_anchors[sym] = (a_spot, fill_px, a_iv)
            pos = Position(
                symbol=sym,
                asset_class=order.asset_class,
                broker=self.adapter_id,
                qty=order.qty,
                side="long" if order_dir > 0 else "short",
                avg_entry_price=fill_px,
                market_price=fill_px,
                contract_multiplier=mult,
                unrealized_pnl=0.0,
                realized_pnl=0.0,
                stop_loss=order.stop_loss,
                take_profit=order.take_profit,
                take_profit_1=tp1,
                partial_tp_taken=False,
                bars_held=0,
                initial_risk_per_unit=init_risk,
                trailing_atr=None,
                high_water_mark=fill_px,
                low_water_mark=fill_px,
                breakeven_activated=False,
                strategy_id=order.strategy_id,
                trade_id=trade_id,
                pyramid_count=0,
                signal_price=signal_price,
                opened_at=now,
                updated_at=now,
            )
            self._positions[sym] = pos
            if self.db:
                self.db.save_position(pos)
        else:
            existing_dir = 1.0 if existing.side == "long" else -1.0
            if not existing.trade_id:
                existing.trade_id = order.trade_id or f"tr-{uuid.uuid4().hex[:12]}"
            order.trade_id = existing.trade_id

            if existing_dir == order_dir:
                # Scale in
                total_qty = existing.qty + order.qty
                new_avg = (existing.avg_entry_price * existing.qty + fill_px * order.qty) / total_qty
                existing.qty = round(total_qty, 6)
                existing.avg_entry_price = round(new_avg, 4)
                existing.market_price = fill_px
                existing.pyramid_count = int(getattr(existing, "pyramid_count", 0) or 0) + 1
                if existing.high_water_mark is not None:
                    existing.high_water_mark = max(existing.high_water_mark, fill_px)
                if existing.low_water_mark is not None:
                    existing.low_water_mark = min(existing.low_water_mark, fill_px)
                if order_meta.get("pyramid_add"):
                    # Preserve breakeven lock & anchor initial_risk_per_unit safely; update stop_loss monotonically
                    if (existing.initial_risk_per_unit is None or existing.initial_risk_per_unit <= 0.0) and order.stop_loss is not None:
                        existing.initial_risk_per_unit = abs(existing.avg_entry_price - order.stop_loss)
                    if order.stop_loss is not None:
                        if existing.stop_loss is None:
                            existing.stop_loss = order.stop_loss
                        elif existing.side == "long":
                            existing.stop_loss = max(existing.stop_loss, order.stop_loss)
                        else:
                            existing.stop_loss = min(existing.stop_loss, order.stop_loss)
                elif order.stop_loss is not None:
                    existing.stop_loss = order.stop_loss
                if order.take_profit is not None:
                    existing.take_profit = order.take_profit
                existing.updated_at = now
                if self.db:
                    self.db.save_position(existing)
            else:
                # Reduce, close, or flip
                close_qty = min(existing.qty, order.qty)
                realized = (fill_px - existing.avg_entry_price) * existing_dir * close_qty * mult
                self._cash += realized
                self._realized_pnl += realized
                remaining = round(existing.qty - close_qty, 6)

                try:
                    hold_seconds = max(
                        0.0,
                        (datetime.fromisoformat(now) - datetime.fromisoformat(existing.opened_at)).total_seconds(),
                    )
                except Exception:
                    hold_seconds = 0.0

                unit_risk = float(existing.initial_risk_per_unit or 0.0)
                if unit_risk > 0.0:
                    hwm = max(float(existing.high_water_mark), fill_px) if existing.high_water_mark is not None else fill_px
                    lwm = min(float(existing.low_water_mark), fill_px) if existing.low_water_mark is not None else fill_px
                    if existing.side == "long":
                        mfe_r = max(0.0, (hwm - existing.avg_entry_price) / unit_risk)
                        mae_r = max(0.0, (existing.avg_entry_price - lwm) / unit_risk)
                    else:
                        mfe_r = max(0.0, (existing.avg_entry_price - lwm) / unit_risk)
                        mae_r = max(0.0, (hwm - existing.avg_entry_price) / unit_risk)
                else:
                    mfe_r = 0.0
                    mae_r = 0.0

                risk_dollars = unit_risk * close_qty * mult
                entry_comm = estimate_commission(
                    sym,
                    existing.asset_class,
                    close_qty,
                    existing.avg_entry_price,
                    mult,
                    self.settings.paper_commission_bps,
                    is_maker=False,
                )
                exit_comm = commission
                total_comm = entry_comm + exit_comm
                net_trade_pnl = realized - total_comm
                notional_entry = existing.avg_entry_price * close_qty * mult
                ret_pct = (net_trade_pnl / notional_entry * 100.0) if notional_entry > 1e-6 else 0.0
                r_mult = (net_trade_pnl / risk_dollars) if risk_dollars > 1e-6 else 0.0

                parent_tid = existing.trade_id
                is_partial_tp = "partial_take_profit" in (order.reason or "")
                if remaining > 1e-8:
                    rec_tid = f"{parent_tid}-tp1" if is_partial_tp else f"{parent_tid}-p-{uuid.uuid4().hex[:4]}"
                else:
                    rec_tid = parent_tid

                closed_trade_record = {
                    "trade_id": rec_tid,
                    "parent_trade_id": parent_tid,
                    "signal_id": order.signal_id,
                    "session_id": "paper-default",
                    "broker": self.adapter_id,
                    "mode": "paper",
                    "symbol": sym,
                    "asset_class": existing.asset_class.value,
                    "strategy_id": existing.strategy_id or order.strategy_id or "manual",
                    "side": existing.side,
                    "qty": round(close_qty, 6),
                    "entry_price": round(existing.avg_entry_price, 4),
                    "exit_price": round(fill_px, 4),
                    "gross_pnl": round(realized, 2),
                    "commission": round(total_comm, 4),
                    "net_pnl": round(net_trade_pnl, 2),
                    "return_pct": round(ret_pct, 3),
                    "r_multiple": round(r_mult, 3),
                    "mae_r": round(mae_r, 3),
                    "mfe_r": round(mfe_r, 3),
                    "signal_price": round(signal_price, 4),
                    "slippage_bps": slippage_bps,
                    "hold_seconds": round(hold_seconds, 2),
                    "entry_reason": existing.strategy_id or "manual",
                    "exit_reason": order.reason or "close",
                    "regime": "unknown",
                    "opened_at": existing.opened_at,
                    "closed_at": now,
                }

                if remaining > 1e-8:
                    existing.qty = remaining
                    existing.realized_pnl = round(existing.realized_pnl + realized, 2)
                    existing.market_price = fill_px
                    existing.updated_at = now
                    if self.db:
                        self.db.save_position(existing)
                else:
                    leftover = round(order.qty - close_qty, 6)
                    if leftover > 1e-8:
                        new_tid = f"tr-{uuid.uuid4().hex[:12]}"
                        flip_risk = abs(fill_px - order.stop_loss) if order.stop_loss is not None else None
                        flip_tp1 = self._compute_tp1(fill_px, order_dir, flip_risk, order.take_profit, order.asset_class)
                        flipped = Position(
                            symbol=sym,
                            asset_class=order.asset_class,
                            broker=self.adapter_id,
                            qty=leftover,
                            side="long" if order_dir > 0 else "short",
                            avg_entry_price=fill_px,
                            market_price=fill_px,
                            contract_multiplier=mult,
                            unrealized_pnl=0.0,
                            realized_pnl=0.0,
                            stop_loss=order.stop_loss,
                            take_profit=order.take_profit,
                            take_profit_1=flip_tp1,
                            partial_tp_taken=False,
                            bars_held=0,
                            initial_risk_per_unit=flip_risk,
                            high_water_mark=fill_px,
                            low_water_mark=fill_px,
                            breakeven_activated=False,
                            strategy_id=order.strategy_id,
                            trade_id=new_tid,
                            pyramid_count=0,
                            signal_price=signal_price,
                            opened_at=now,
                            updated_at=now,
                        )
                        self._positions[sym] = flipped
                        if self.db:
                            self.db.save_position(flipped)
                    else:
                        del self._positions[sym]
                        self._occ_anchors.pop(sym, None)
                        if self.db:
                            self.db.delete_position(sym, self.adapter_id)

        order.filled_qty = order.qty
        order.avg_fill_price = fill_px
        order.status = OrderStatus.FILLED
        order.updated_at = now

        fill = Fill(
            fill_id=f"fill-{uuid.uuid4().hex[:12]}",
            order_id=order.order_id,
            broker=self.adapter_id,
            symbol=sym,
            asset_class=order.asset_class,
            strategy_id=orig_strategy,
            reason=order.reason,
            side=order.side,
            qty=order.qty,
            price=fill_px,
            commission=commission,
            realized_pnl=round(realized, 2),
            timestamp=now,
        )
        self._fills.insert(0, fill)
        if self.db:
            self.db.save_order(order)
            self.db.save_fill(fill)
        self._persist_account_state()

        if closed_trade_record is not None:
            if self.on_trade_closed is not None:
                try:
                    self.on_trade_closed(closed_trade_record)
                except Exception:
                    if self.db:
                        self.db.save_trade_journal_entry(closed_trade_record)
            elif self.db:
                self.db.save_trade_journal_entry(closed_trade_record)

    def _should_trigger(self, order: Order, price: float) -> bool:
        if order.order_type == OrderType.MARKET:
            return True
        if order.order_type == OrderType.LIMIT and order.limit_price is not None:
            if order.side == OrderSide.BUY:
                return price <= order.limit_price
            return price >= order.limit_price
        if order.order_type == OrderType.STOP and order.stop_price is not None:
            if order.side == OrderSide.BUY:
                return price >= order.stop_price
            return price <= order.stop_price
        if order.order_type == OrderType.STOP_LIMIT and order.stop_price is not None and order.limit_price is not None:
            if order.side == OrderSide.BUY:
                return price >= order.stop_price and price <= order.limit_price
            return price <= order.stop_price and price >= order.limit_price
        return False

    async def place_order(self, req: OrderRequest) -> Order:
        with self._lock:
            sym = req.symbol.upper()
            is_occ = is_occ_option_symbol(sym)
            asset_class = req.asset_class or (AssetClass.OPTIONS if is_occ else self.market_data.get_asset_class(sym))
            qty = float(req.qty or 0.0)
            now = _now_iso()
            trade_id = req.trade_id or (req.meta.get("trade_id") if req.meta else None) or f"tr-{uuid.uuid4().hex[:12]}"

            if qty <= 0.0:
                rejected = Order(
                    order_id=f"ord-{uuid.uuid4().hex[:12]}",
                    client_order_id=req.client_order_id,
                    broker=self.adapter_id,
                    symbol=sym,
                    asset_class=asset_class,
                    side=req.side,
                    order_type=req.order_type,
                    qty=qty,
                    status=OrderStatus.REJECTED,
                    strategy_id=req.strategy_id,
                    trade_id=trade_id,
                    signal_id=req.signal_id,
                    reason="Order quantity must be positive",
                    created_at=now,
                    updated_at=now,
                    meta=dict(req.meta),
                )
                self._orders[rejected.order_id] = rejected
                if self.db:
                    self.db.save_order(rejected)
                return rejected

            order = Order(
                order_id=f"ord-{uuid.uuid4().hex[:12]}",
                client_order_id=req.client_order_id,
                broker=self.adapter_id,
                symbol=sym,
                asset_class=asset_class,
                side=req.side,
                order_type=req.order_type,
                qty=qty,
                limit_price=req.limit_price,
                stop_price=req.stop_price,
                status=OrderStatus.NEW,
                strategy_id=req.strategy_id,
                trade_id=trade_id,
                signal_id=req.signal_id,
                stop_loss=req.stop_loss,
                take_profit=req.take_profit,
                reason=req.meta.get("reason") if req.meta else None,
                created_at=now,
                updated_at=now,
                meta=dict(req.meta),
            )
            self._orders[order.order_id] = order
            if self.db:
                self.db.save_order(order)

            quote = self.market_data.get_quote(sym)
            if quote is not None:
                ref_px = quote.ask if req.side == OrderSide.BUY else quote.bid
            elif req.meta and req.meta.get("ref_price"):
                ref_px = float(req.meta["ref_price"])
            elif is_occ and req.limit_price is not None:
                ref_px = float(req.limit_price)
            else:
                ref_px = self._mark_price(sym)
            if self._should_trigger(order, ref_px):
                self._execute_fill(order, ref_px)

            return order

    def process_market_tick(self) -> list[Order]:
        """Evaluate open limit/stop orders against latest quotes."""
        with self._lock:
            filled: list[Order] = []
            for order in list(self._orders.values()):
                if order.status != OrderStatus.NEW:
                    continue
                quote = self.market_data.get_quote(order.symbol)
                if quote is not None:
                    ref_px = quote.ask if order.side == OrderSide.BUY else quote.bid
                elif is_occ_option_symbol(order.symbol):
                    ref_px = self._mark_price(order.symbol)
                else:
                    continue
                if self._should_trigger(order, ref_px):
                    self._execute_fill(order, ref_px)
                    filled.append(order)
            return filled

    async def cancel_order(self, order_id: str) -> Order:
        with self._lock:
            order = self._orders.get(order_id)
            if not order:
                raise KeyError(f"Order {order_id} not found")
            if order.status in {OrderStatus.FILLED, OrderStatus.CANCELED, OrderStatus.REJECTED}:
                return order
            order.status = OrderStatus.CANCELED
            order.reason = "Canceled by user"
            order.updated_at = _now_iso()
            if self.db:
                self.db.save_order(order)
            return order

    async def close_position(self, symbol: str, reason: str = "manual_close") -> Optional[Order]:
        with self._lock:
            sym = symbol.upper()
            pos = self._positions.get(sym)
            if not pos:
                return None
            close_side = OrderSide.SELL if pos.side == "long" else OrderSide.BUY
            req = OrderRequest(
                symbol=sym,
                side=close_side,
                qty=pos.qty,
                order_type=OrderType.MARKET,
                asset_class=pos.asset_class,
                broker=self.adapter_id,
                strategy_id=pos.strategy_id,
                trade_id=pos.trade_id,
                meta={"reason": reason},
            )
        return await self.place_order(req)

    async def partial_close_position(
        self,
        symbol: str,
        fraction: float = 0.60,
        reason: str = "risk:partial_take_profit",
    ) -> Optional[Order]:
        """Scale out a fraction of an open position cleanly to bank early TP1 profits."""
        with self._lock:
            sym = symbol.upper()
            pos = self._positions.get(sym)
            if not pos:
                return None
            frac = min(0.90, max(0.10, float(fraction)))
            is_fractional = pos.asset_class in {AssetClass.CRYPTO, AssetClass.FOREX} or (
                pos.asset_class == AssetClass.EQUITY and self.settings.allow_fractional_equities
            )
            if is_fractional:
                close_qty = round(pos.qty * frac, 4)
                if close_qty <= 0.0 or (pos.qty - close_qty) < 0.001:
                    return None
            else:
                if pos.qty < 2.0:
                    return None
                close_qty = float(int(round(pos.qty * frac)))
                if close_qty < 1.0 or (pos.qty - close_qty) < 1.0:
                    return None

            close_side = OrderSide.SELL if pos.side == "long" else OrderSide.BUY
            req = OrderRequest(
                symbol=sym,
                side=close_side,
                qty=close_qty,
                order_type=OrderType.MARKET,
                asset_class=pos.asset_class,
                broker=self.adapter_id,
                strategy_id=pos.strategy_id,
                trade_id=pos.trade_id,
                meta={"reason": reason},
            )
        return await self.place_order(req)

    async def place_multi_leg_order(
        self,
        legs: list[OrderRequest],
        limit_price: Optional[float] = None,
        meta: Optional[dict[str, Any]] = None,
    ) -> list[Order]:
        """Execute a defined-risk multi-leg option spread atomically in Paper mode."""
        spread_id = f"spr-{uuid.uuid4().hex[:10]}"
        out: list[Order] = []
        for idx, leg in enumerate(legs):
            leg_meta = {
                **(leg.meta or {}),
                **(meta or {}),
                "spread_id": spread_id,
                "leg_index": idx,
                "ref_price": leg.limit_price if leg.limit_price is not None else limit_price,
            }
            leg_req = leg.model_copy(update={"meta": leg_meta, "broker": self.adapter_id})
            out.append(await self.place_order(leg_req))
        return out
