"""Virtual shadow-trade tracker for paused/blocked strategies to measure recovery expectancy."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from meridian.config import Settings
from meridian.db import Database
from meridian.models import AssetClass, OrderSide, Position, Quote, SignalAction, StrategySignal
from meridian.risk.manager import RiskManager


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class ShadowTracker:
    """Tracks virtual positions for paused or gated signals to detect alpha recovery."""

    def __init__(self, db: Database, risk: RiskManager, settings: Settings) -> None:
        self.db = db
        self.risk = risk
        self.settings = settings
        self._open: dict[tuple[str, str], dict[str, Any]] = {}

    def record_signal(
        self,
        signal: StrategySignal,
        quote: Quote,
        regime: str = "unknown",
    ) -> None:
        """Open a virtual shadow position for BUY/SELL signals if not already open for (strategy_id, symbol)."""
        try:
            action = (
                signal.action
                if isinstance(signal.action, SignalAction)
                else SignalAction(str(signal.action).lower())
            )
        except ValueError:
            return

        if action not in {SignalAction.BUY, SignalAction.SELL}:
            return

        strategy_id = str(signal.strategy_id or "manual")
        symbol = str(signal.symbol).upper()
        key = (strategy_id, symbol)
        if key in self._open:
            return

        entry_price = float(quote.last if quote is not None and quote.last > 0.0 else signal.price)
        if entry_price <= 0.0:
            return

        is_buy = action == SignalAction.BUY
        side = "long" if is_buy else "short"
        asset_class = (
            quote.asset_class
            if isinstance(quote.asset_class, AssetClass)
            else AssetClass(str(getattr(quote, "asset_class", signal.asset_class) or "equity").lower())
        )
        cur_atr = float(quote.atr) if quote is not None and float(quote.atr) > 0.0 else entry_price * 0.01
        mult = float(getattr(quote, "contract_multiplier", 1.0) or 1.0)

        sl = float(signal.stop_loss) if signal.stop_loss is not None else None
        tp = float(signal.take_profit) if signal.take_profit is not None else None

        sl_invalid = sl is None or (is_buy and sl >= entry_price) or ((not is_buy) and sl <= entry_price)
        tp_invalid = tp is None or (is_buy and tp <= entry_price) or ((not is_buy) and tp >= entry_price)

        if sl_invalid or tp_invalid:
            sizing = self.risk.size_position(
                equity=max(1000.0, float(self.settings.initial_capital)),
                entry_price=entry_price,
                atr=cur_atr,
                side=OrderSide.BUY if is_buy else OrderSide.SELL,
                contract_multiplier=mult,
                asset_class=asset_class,
                symbol=symbol,
            )
            if sl_invalid:
                sl = sizing.stop_loss
            if tp_invalid:
                tp = sizing.take_profit

        assert sl is not None and tp is not None
        init_risk = max(abs(entry_price - sl), entry_price * 0.002, 1e-6)
        opened_at = signal.timestamp or _now_iso()

        self._open[key] = {
            "shadow_id": f"shd-{uuid.uuid4().hex[:12]}",
            "strategy_id": strategy_id,
            "symbol": symbol,
            "asset_class": asset_class,
            "side": side,
            "entry_price": entry_price,
            "stop_loss": float(sl),
            "take_profit": float(tp),
            "initial_risk_per_unit": init_risk,
            "high_water_mark": entry_price,
            "low_water_mark": entry_price,
            "breakeven_activated": False,
            "stop_mode": "initial",
            "bars_held": 0,
            "regime": regime or signal.regime or "unknown",
            "opened_at": opened_at,
        }

    def on_tick(self, market_data: Any) -> list[dict[str, Any]]:
        """Update all open virtual positions with latest quotes, ratchet trailing stops, and close triggered exits."""
        closed: list[dict[str, Any]] = []
        now_iso = _now_iso()

        for key, pos_dict in list(self._open.items()):
            symbol = pos_dict["symbol"]
            quote = market_data.get_quote(symbol) if hasattr(market_data, "get_quote") else None
            if quote is None:
                continue

            price = float(quote.last)
            if price <= 0.0:
                continue
            cur_atr = max(float(getattr(quote, "atr", 0.0) or 0.0), price * 0.002)

            pos_dict["bars_held"] = int(pos_dict.get("bars_held", 0)) + 1
            pos_dict["high_water_mark"] = max(float(pos_dict["high_water_mark"]), price)
            pos_dict["low_water_mark"] = min(float(pos_dict["low_water_mark"]), price)

            virt_pos = Position(
                symbol=symbol,
                asset_class=pos_dict["asset_class"],
                broker="shadow",
                qty=1.0,
                side=pos_dict["side"],
                avg_entry_price=float(pos_dict["entry_price"]),
                market_price=price,
                stop_loss=pos_dict["stop_loss"],
                take_profit=pos_dict["take_profit"],
                initial_risk_per_unit=float(pos_dict["initial_risk_per_unit"]),
                high_water_mark=float(pos_dict["high_water_mark"]),
                low_water_mark=float(pos_dict["low_water_mark"]),
                breakeven_activated=bool(pos_dict["breakeven_activated"]),
                stop_mode=str(pos_dict.get("stop_mode") or "initial"),
                bars_held=pos_dict["bars_held"],
                strategy_id=pos_dict["strategy_id"],
                opened_at=pos_dict["opened_at"],
                updated_at=now_iso,
            )

            upd = self.risk.update_trailing_levels(
                virt_pos,
                price,
                cur_atr,
                bars_held=pos_dict["bars_held"],
                dynamic_stops=True,
            )

            pos_dict["stop_loss"] = upd.stop_loss
            pos_dict["take_profit"] = upd.take_profit
            pos_dict["breakeven_activated"] = upd.breakeven_activated
            pos_dict["stop_mode"] = upd.stop_mode
            if upd.high_water_mark is not None:
                pos_dict["high_water_mark"] = max(float(pos_dict["high_water_mark"]), float(upd.high_water_mark))
            if upd.low_water_mark is not None:
                pos_dict["low_water_mark"] = min(float(pos_dict["low_water_mark"]), float(upd.low_water_mark))

            if upd.trigger in {"stop_loss", "take_profit", "stale_exit"}:
                entry = float(pos_dict["entry_price"])
                init_r = max(float(pos_dict["initial_risk_per_unit"]), 1e-9)
                hwm = float(pos_dict["high_water_mark"])
                lwm = float(pos_dict["low_water_mark"])

                if pos_dict["side"] == "long":
                    r_multiple = (price - entry) / init_r
                    mfe_r = max(0.0, (hwm - entry) / init_r)
                    mae_r = max(0.0, (entry - lwm) / init_r)
                else:
                    r_multiple = (entry - price) / init_r
                    mfe_r = max(0.0, (entry - lwm) / init_r)
                    mae_r = max(0.0, (hwm - entry) / init_r)

                net_pnl_est = r_multiple * 10.0
                asset_val = (
                    pos_dict["asset_class"].value
                    if isinstance(pos_dict["asset_class"], AssetClass)
                    else str(pos_dict["asset_class"])
                )
                trade_rec: dict[str, Any] = {
                    "shadow_id": pos_dict["shadow_id"],
                    "strategy_id": pos_dict["strategy_id"],
                    "symbol": symbol,
                    "asset_class": asset_val,
                    "side": pos_dict["side"],
                    "entry_price": round(entry, 4),
                    "exit_price": round(price, 4),
                    "r_multiple": round(r_multiple, 4),
                    "mae_r": round(mae_r, 4),
                    "mfe_r": round(mfe_r, 4),
                    "net_pnl_est": round(net_pnl_est, 4),
                    "regime": pos_dict["regime"],
                    "exit_reason": upd.trigger,
                    "opened_at": pos_dict["opened_at"],
                    "closed_at": now_iso,
                }
                self._open.pop(key, None)
                if self.db is not None and hasattr(self.db, "save_shadow_trade"):
                    self.db.save_shadow_trade(trade_rec)
                closed.append(trade_rec)

        return closed

    def recovery_summary(
        self,
        strategy_id: Optional[str] = None,
        min_trades: int = 5,
        min_pf: float = 1.30,
    ) -> list[dict[str, Any]]:
        """Aggregate closed shadow trades and open virtual counts per strategy to evaluate re-enable eligibility."""
        rows: list[dict[str, Any]] = []
        if self.db is not None and hasattr(self.db, "list_shadow_trades"):
            rows = self.db.list_shadow_trades(strategy_id=strategy_id, limit=1000)

        open_counts: dict[str, int] = {}
        for sid, _sym in self._open:
            if strategy_id and sid != strategy_id:
                continue
            open_counts[sid] = open_counts.get(sid, 0) + 1

        by_strat: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            sid = str(row.get("strategy_id") or "")
            if not sid:
                continue
            if strategy_id and sid != strategy_id:
                continue
            by_strat.setdefault(sid, []).append(row)

        all_sids = sorted(set(by_strat.keys()) | set(open_counts.keys()))
        summaries: list[dict[str, Any]] = []
        for sid in all_sids:
            trades = by_strat.get(sid, [])
            trade_count = len(trades)
            r_vals = [float(t.get("r_multiple", 0.0) or 0.0) for t in trades]
            wins = sum(1 for r in r_vals if r > 0.0)
            losses = sum(1 for r in r_vals if r < 0.0)
            win_sum = sum(r for r in r_vals if r > 0.0)
            loss_sum = sum(abs(r) for r in r_vals if r < 0.0)

            win_rate = round(wins / trade_count, 4) if trade_count > 0 else 0.0
            net_r = round(sum(r_vals), 4)
            avg_r = round(net_r / trade_count, 4) if trade_count > 0 else 0.0
            pf = (
                min(99.0, win_sum / loss_sum)
                if loss_sum > 1e-9
                else (99.0 if wins > 0 else 1.0)
            )
            pf_rounded = round(pf, 3)
            open_virtual_count = open_counts.get(sid, 0)
            eligible = bool(trade_count >= min_trades and pf_rounded >= min_pf and net_r > 0.0)

            summaries.append(
                {
                    "strategy_id": sid,
                    "trade_count": trade_count,
                    "wins": wins,
                    "losses": losses,
                    "win_rate": win_rate,
                    "profit_factor": pf_rounded,
                    "avg_r": avg_r,
                    "net_r": net_r,
                    "net_pnl_est": round(sum(float(t.get("net_pnl_est", 0.0) or 0.0) for t in trades), 2),
                    "open_virtual_count": open_virtual_count,
                    "eligible_for_reenable": eligible,
                }
            )

        summaries.sort(
            key=lambda s: (s["eligible_for_reenable"], s["net_r"], s["profit_factor"], s["trade_count"]),
            reverse=True,
        )
        return summaries
