"""Dynamic ATR/Kelly position sizing, monotonic trailing SL/TP, and pre-trade risk guards."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from meridian.config import Settings
from meridian.models import AccountSnapshot, AssetClass, OrderSide, Position


@dataclass(frozen=True)
class PositionSizingResult:
    atr_qty: float
    kelly_qty: float
    notional_cap_qty: float
    final_qty: float
    stop_loss: float
    take_profit: float
    risk_dollars: float
    kelly_fraction_used: float
    atr_used: float


@dataclass(frozen=True)
class TrailingUpdateResult:
    stop_loss: Optional[float]
    take_profit: Optional[float]
    high_water_mark: Optional[float]
    low_water_mark: Optional[float]
    breakeven_activated: bool
    trigger: Optional[str]  # "stop_loss" | "take_profit" | "partial_take_profit" | "stale_exit" | None
    partial_tp_taken: bool = False
    take_profit_1: Optional[float] = None


@dataclass(frozen=True)
class PreTradeRiskCheck:
    allowed: bool
    reason: str = "ok"


class RiskManager:
    """Institutional risk manager combining ATR sizing, fractional Kelly, and trailing stops."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    @staticmethod
    def compute_kelly_fraction(
        win_rate: float,
        avg_win: float,
        avg_loss: float,
        fraction: float = 0.25,
        max_cap: float = 0.10,
    ) -> float:
        """Compute clamped fractional Kelly fraction; returns 0.0 if edge <= 0."""
        if avg_loss <= 0.0 or avg_win <= 0.0 or win_rate <= 0.0 or win_rate >= 1.0:
            if win_rate >= 1.0 and avg_win > 0.0:
                return max_cap
            return 0.0
        b = avg_win / avg_loss
        p = win_rate
        q = 1.0 - p
        full_kelly = (p * b - q) / b
        if full_kelly <= 0.0:
            return 0.0
        scaled = full_kelly * max(0.0, fraction)
        return round(min(max_cap, max(0.0, scaled)), 6)

    def size_position(
        self,
        equity: float,
        entry_price: float,
        atr: float,
        side: OrderSide | str,
        contract_multiplier: float = 1.0,
        win_rate: float = 0.55,
        avg_win_loss_ratio: float = 1.6,
        asset_class: AssetClass = AssetClass.EQUITY,
        sentiment_score: float = 0.0,
    ) -> PositionSizingResult:
        """Compute risk-bounded position size and initial ATR-based SL/TP levels."""
        if equity <= 0.0 or entry_price <= 0.0:
            raise ValueError("equity and entry_price must be positive")

        order_side = OrderSide(side) if isinstance(side, str) else side
        mult = max(1e-6, float(contract_multiplier))
        safe_atr = max(float(atr), entry_price * 0.0025)

        stop_distance = safe_atr * self.settings.atr_sl_mult
        tp_distance = safe_atr * self.settings.atr_tp_mult

        if order_side == OrderSide.BUY:
            stop_loss = max(0.0001, entry_price - stop_distance)
            take_profit = entry_price + tp_distance
        else:
            stop_loss = entry_price + stop_distance
            take_profit = max(0.0001, entry_price - tp_distance)

        risk_dollars = equity * self.settings.risk_per_trade_pct
        # Adjust risk modestly by sentiment alignment
        if order_side == OrderSide.BUY and sentiment_score > 0.25:
            risk_dollars *= 1.1
        elif order_side == OrderSide.SELL and sentiment_score < -0.25:
            risk_dollars *= 1.1

        atr_qty = risk_dollars / (stop_distance * mult)

        kelly_f = self.compute_kelly_fraction(
            win_rate=win_rate,
            avg_win=avg_win_loss_ratio,
            avg_loss=1.0,
            fraction=self.settings.kelly_fraction,
            max_cap=self.settings.max_kelly_cap,
        )
        kelly_notional = equity * kelly_f
        kelly_qty = kelly_notional / (entry_price * mult)

        notional_cap = equity * self.settings.max_symbol_exposure_pct
        notional_cap_qty = notional_cap / (entry_price * mult)

        raw_qty = min(atr_qty, kelly_qty if kelly_qty > 0 else atr_qty, notional_cap_qty)

        if asset_class in {AssetClass.CRYPTO, AssetClass.FOREX}:
            final_qty = round(max(0.001, raw_qty), 4)
        else:
            final_qty = float(max(1, int(raw_qty)))

        decimals = 4 if asset_class == AssetClass.FOREX else 2
        return PositionSizingResult(
            atr_qty=round(atr_qty, 4),
            kelly_qty=round(kelly_qty, 4),
            notional_cap_qty=round(notional_cap_qty, 4),
            final_qty=final_qty,
            stop_loss=round(stop_loss, decimals),
            take_profit=round(take_profit, decimals),
            risk_dollars=round(risk_dollars, 2),
            kelly_fraction_used=kelly_f,
            atr_used=round(safe_atr, 4),
        )

    def update_trailing_levels(
        self,
        position: Position,
        current_price: float,
        current_atr: float,
        bars_held: int = 0,
    ) -> TrailingUpdateResult:
        """Apply two-stage partial take-profit, breakeven ratchet, monotonic trailing SL, and stale-trade exit."""
        entry = position.avg_entry_price
        safe_atr = max(float(current_atr), entry * 0.002)
        trail_dist = safe_atr * self.settings.trailing_atr_mult
        init_risk = position.initial_risk_per_unit
        if init_risk is None or init_risk <= 0.0:
            if position.stop_loss is not None:
                init_risk = abs(entry - position.stop_loss)
            else:
                init_risk = safe_atr * self.settings.atr_sl_mult

        sl = position.stop_loss
        tp = position.take_profit
        tp1 = position.take_profit_1
        partial_done = bool(position.partial_tp_taken)
        hwm = position.high_water_mark if position.high_water_mark is not None else entry
        lwm = position.low_water_mark if position.low_water_mark is not None else entry
        be_active = position.breakeven_activated
        trigger: Optional[str] = None
        decimals = 4 if position.asset_class == AssetClass.FOREX else 2

        if position.side == "long":
            # First check if existing stop or full target was breached
            if sl is not None and current_price <= sl:
                return TrailingUpdateResult(sl, tp, hwm, lwm, be_active, "stop_loss", partial_done, tp1)
            if tp is not None and current_price >= tp:
                return TrailingUpdateResult(sl, tp, hwm, lwm, be_active, "take_profit", partial_done, tp1)

            hwm = max(hwm, current_price)

            # Stage 1 partial take-profit & profit lock above commission buffer
            if tp1 is not None and not partial_done and current_price >= tp1:
                partial_done = True
                be_active = True
                lock_px = entry + init_risk * 0.10
                sl = lock_px if sl is None else max(sl, lock_px)
                trigger = "partial_take_profit"
            else:
                # Breakeven trigger check (+0.05R commission buffer)
                if not be_active and (current_price - entry) >= init_risk * self.settings.breakeven_trigger_r:
                    be_active = True
                    be_px = entry + init_risk * 0.05
                    sl = be_px if sl is None else max(sl, be_px)

                # Tighten trailing stop once trade proves itself (+0.5R) or partial/breakeven activated
                if partial_done or be_active or (hwm - entry) >= init_risk * 0.5:
                    candidate_sl = hwm - trail_dist
                    if be_active:
                        candidate_sl = max(candidate_sl, entry)
                    sl = candidate_sl if sl is None else max(sl, candidate_sl)

                # Stale-trade time stop: cut non-advancing capital locks early
                if (
                    self.settings.stale_trade_bars > 0
                    and bars_held >= self.settings.stale_trade_bars
                    and not partial_done
                ):
                    unr_r = (current_price - entry) / max(init_risk, 1e-9)
                    if unr_r < 0.25:
                        trigger = "stale_exit"

        else:  # short
            if sl is not None and current_price >= sl:
                return TrailingUpdateResult(sl, tp, hwm, lwm, be_active, "stop_loss", partial_done, tp1)
            if tp is not None and current_price <= tp:
                return TrailingUpdateResult(sl, tp, hwm, lwm, be_active, "take_profit", partial_done, tp1)

            lwm = min(lwm, current_price)

            if tp1 is not None and not partial_done and current_price <= tp1:
                partial_done = True
                be_active = True
                lock_px = entry - init_risk * 0.10
                sl = lock_px if sl is None else min(sl, lock_px)
                trigger = "partial_take_profit"
            else:
                if not be_active and (entry - current_price) >= init_risk * self.settings.breakeven_trigger_r:
                    be_active = True
                    be_px = entry - init_risk * 0.05
                    sl = be_px if sl is None else min(sl, be_px)

                if partial_done or be_active or (entry - lwm) >= init_risk * 0.5:
                    candidate_sl = lwm + trail_dist
                    if be_active:
                        candidate_sl = min(candidate_sl, entry)
                    sl = candidate_sl if sl is None else min(sl, candidate_sl)

                if (
                    self.settings.stale_trade_bars > 0
                    and bars_held >= self.settings.stale_trade_bars
                    and not partial_done
                ):
                    unr_r = (entry - current_price) / max(init_risk, 1e-9)
                    if unr_r < 0.25:
                        trigger = "stale_exit"

        return TrailingUpdateResult(
            stop_loss=round(sl, decimals) if sl is not None else None,
            take_profit=round(tp, decimals) if tp is not None else None,
            high_water_mark=round(hwm, decimals),
            low_water_mark=round(lwm, decimals),
            breakeven_activated=be_active,
            trigger=trigger,
            partial_tp_taken=partial_done,
            take_profit_1=round(tp1, decimals) if tp1 is not None else None,
        )

    def check_pre_trade_risk(
        self,
        account: AccountSnapshot,
        positions: list[Position],
        order_notional: float,
        side: OrderSide | str,
        symbol: str,
        kill_switch_active: bool = False,
        sentiment_score: float = 0.0,
        enforce_symbol_cap: bool = False,
    ) -> PreTradeRiskCheck:
        if kill_switch_active:
            return PreTradeRiskCheck(False, "Kill switch is active; new entries halted")

        if account.drawdown_pct >= self.settings.max_daily_drawdown_pct:
            return PreTradeRiskCheck(
                False,
                f"Daily drawdown {account.drawdown_pct:.2%} exceeds limit {self.settings.max_daily_drawdown_pct:.2%}",
            )

        order_side = OrderSide(side) if isinstance(side, str) else side
        existing = next((p for p in positions if p.symbol.upper() == symbol.upper()), None)

        # Allow risk-reducing trades even when limits are saturated
        is_reducing = existing is not None and (
            (existing.side == "long" and order_side == OrderSide.SELL)
            or (existing.side == "short" and order_side == OrderSide.BUY)
        )
        if is_reducing:
            return PreTradeRiskCheck(True, "risk-reducing order allowed")

        if order_side == OrderSide.BUY and sentiment_score <= self.settings.sentiment_veto_threshold:
            return PreTradeRiskCheck(
                False,
                f"Sentiment veto: score {sentiment_score:.2f} <= {self.settings.sentiment_veto_threshold:.2f}",
            )

        if existing is None and len(positions) >= self.settings.max_open_positions:
            return PreTradeRiskCheck(
                False,
                f"Max open positions ({self.settings.max_open_positions}) reached",
            )

        if account.equity <= 0:
            return PreTradeRiskCheck(False, "Account equity <= 0")

        if enforce_symbol_cap and abs(order_notional) > account.equity * self.settings.max_symbol_exposure_pct * 1.15:
            return PreTradeRiskCheck(
                False,
                f"Single-symbol notional ${abs(order_notional):,.0f} exceeds max_symbol_exposure_pct cap",
            )

        projected_gross = account.gross_exposure + abs(order_notional)
        projected_lev = projected_gross / account.equity
        if projected_lev > self.settings.max_gross_leverage:
            return PreTradeRiskCheck(
                False,
                f"Projected leverage {projected_lev:.2f}x exceeds max {self.settings.max_gross_leverage:.2f}x",
            )

        return PreTradeRiskCheck(True, "ok")
