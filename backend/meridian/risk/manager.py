"""Dynamic ATR/Kelly position sizing, monotonic trailing SL/TP, and pre-trade risk guards."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from meridian.config import Settings
from meridian.models import AccountSnapshot, AssetClass, OrderSide, Position
from meridian.risk.asset_rules import (
    get_crypto_spec,
    get_futures_spec,
    parse_occ_symbol,
    round_price_for_asset,
    round_qty_for_asset,
)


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
    margin_cap_qty: Optional[float] = None
    required_margin: float = 0.0
    tick_size: float = 0.01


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
    trailing_atr: Optional[float] = None
    stop_mode: str = "initial"
    trail_mult_used: float = 0.0


@dataclass(frozen=True)
class PreTradeRiskCheck:
    allowed: bool
    reason: str = "ok"


class RiskManager:
    """Institutional risk manager combining ATR sizing, fractional Kelly, and dynamic multi-phase trailing stops."""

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

    @staticmethod
    def compute_portfolio_heat(positions: list[Position]) -> float:
        """Total un-locked dollar risk currently exposed between avg_entry_price and active stop_loss."""
        heat = 0.0
        for p in positions:
            if p.stop_loss is None:
                continue
            if p.side == "long" and p.stop_loss < p.avg_entry_price:
                heat += (p.avg_entry_price - p.stop_loss) * p.qty * p.contract_multiplier
            elif p.side == "short" and p.stop_loss > p.avg_entry_price:
                heat += (p.stop_loss - p.avg_entry_price) * p.qty * p.contract_multiplier
        return round(heat, 2)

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
        vol_ratio: float = 1.0,
        symbol: str = "",
    ) -> PositionSizingResult:
        """Compute risk-bounded position size and initial dynamic SL/TP levels with asset-class rules."""
        if equity <= 0.0 or entry_price <= 0.0:
            raise ValueError("equity and entry_price must be positive")

        order_side = OrderSide(side) if isinstance(side, str) else side
        mult = max(1e-6, float(contract_multiplier))
        safe_atr = max(float(atr), entry_price * 0.0025)

        if self.settings.dynamic_stops_enabled:
            vol_adj = min(1.30, max(0.85, max(0.25, float(vol_ratio)) ** 0.35))
            atr_pct = safe_atr / max(entry_price, 1e-9)
            vol_pct_cushion = 1.20 if atr_pct >= 0.03 else (1.10 if atr_pct >= 0.015 else 1.0)
            class_sl_mult = (
                1.25 if asset_class == AssetClass.CRYPTO
                else (1.10 if asset_class == AssetClass.FUTURES else 1.0)
            )
        else:
            vol_adj = 1.0
            vol_pct_cushion = 1.0
            class_sl_mult = 1.0

        stop_distance = safe_atr * self.settings.atr_sl_mult * vol_adj * vol_pct_cushion * class_sl_mult
        tp_distance = (
            safe_atr
            * self.settings.atr_tp_mult
            * (max(0.95, vol_adj) * class_sl_mult if self.settings.dynamic_stops_enabled else 1.0)
        )
        if asset_class == AssetClass.OPTIONS and mult >= 50.0:
            # Options trade on contract premium rather than linear underlying ATR multiples
            stop_distance = min(stop_distance, max(0.05, entry_price * 0.40))
            tp_distance = max(0.10, entry_price * 0.70)

        if order_side == OrderSide.BUY:
            stop_loss = max(0.0001, entry_price - stop_distance)
            take_profit = entry_price + tp_distance
        else:
            stop_loss = entry_price + stop_distance
            take_profit = max(0.0001, entry_price - tp_distance)

        risk_dollars = equity * self.settings.risk_per_trade_pct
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

        margin_cap_qty: Optional[float] = None
        per_ct_margin = 0.0
        tick_size = 0.01

        if asset_class == AssetClass.FUTURES:
            spec = get_futures_spec(symbol) if symbol else None
            tick_size = spec.tick_size if spec else 0.01
            per_ct_margin = (
                (spec.intraday_margin if self.settings.futures_intraday_only_under_overnight else spec.overnight_margin)
                if spec
                else max(100.0, entry_price * mult * 0.08)
            )
            margin_cap_qty = (equity * self.settings.futures_max_margin_pct) / max(per_ct_margin, 1.0)
            cap_qty = margin_cap_qty
        elif asset_class == AssetClass.CRYPTO:
            cspec = get_crypto_spec(symbol or "BTC-USD")
            tick_size = round(10 ** (-cspec.price_decimals), 6)
            cap_qty = notional_cap_qty
        elif asset_class == AssetClass.FOREX:
            tick_size = 0.0001
            cap_qty = notional_cap_qty
        else:
            cap_qty = notional_cap_qty

        raw_qty = min(atr_qty, kelly_qty if kelly_qty > 0 else atr_qty, cap_qty)

        is_fractional = asset_class in {AssetClass.CRYPTO, AssetClass.FOREX} or (
            asset_class == AssetClass.EQUITY and self.settings.allow_fractional_equities
        )
        if is_fractional:
            floor_qty = get_crypto_spec(symbol or "BTC-USD").order_min_qty if asset_class == AssetClass.CRYPTO else 0.001
            final_qty = round_qty_for_asset(symbol or "SPY", asset_class, max(floor_qty, raw_qty), self.settings.allow_fractional_equities)
        else:
            final_qty = float(max(1, int(raw_qty)))

        required_margin = round(final_qty * per_ct_margin, 2) if asset_class == AssetClass.FUTURES else 0.0
        sl_rounded = round_price_for_asset(symbol or "", asset_class, stop_loss)
        tp_rounded = round_price_for_asset(symbol or "", asset_class, take_profit)

        return PositionSizingResult(
            atr_qty=round(atr_qty, 4),
            kelly_qty=round(kelly_qty, 4),
            notional_cap_qty=round(notional_cap_qty, 4),
            final_qty=final_qty,
            stop_loss=sl_rounded,
            take_profit=tp_rounded,
            risk_dollars=round(risk_dollars, 2),
            kelly_fraction_used=kelly_f,
            atr_used=round(safe_atr, 4),
            margin_cap_qty=round(margin_cap_qty, 4) if margin_cap_qty is not None else None,
            required_margin=required_margin,
            tick_size=tick_size,
        )

    def update_trailing_levels(
        self,
        position: Position,
        current_price: float,
        current_atr: float,
        bars_held: int = 0,
        vol_ratio: float = 1.0,
        momentum_fading: bool = False,
        swing_stop_ref: Optional[float] = None,
        dynamic_stops: Optional[bool] = None,
    ) -> TrailingUpdateResult:
        """Apply two-stage partial TP, time-decay stop, breakeven lock, dynamic Chandelier trail, and options expiry exit."""
        use_dyn = self.settings.dynamic_stops_enabled if dynamic_stops is None else dynamic_stops
        entry = position.avg_entry_price
        safe_atr = max(float(current_atr), entry * 0.002)
        base_trail_mult = float(self.settings.trailing_atr_mult)
        t_mult_used = base_trail_mult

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
        stop_mode = position.stop_mode or "initial"
        trigger: Optional[str] = None
        decimals = 4 if position.asset_class == AssetClass.FOREX else 2

        if position.asset_class == AssetClass.OPTIONS:
            occ = parse_occ_symbol(position.symbol)
            if occ and occ["dte_days"] <= float(self.settings.options_exit_dte):
                return TrailingUpdateResult(
                    sl,
                    tp,
                    hwm,
                    lwm,
                    be_active,
                    "expiration_exit",
                    partial_done,
                    tp1,
                    round(safe_atr * t_mult_used, decimals),
                    "expiration_exit",
                    round(t_mult_used, 3),
                )

        class_trail_mult = (
            1.15 if (use_dyn and position.asset_class == AssetClass.CRYPTO)
            else (1.08 if (use_dyn and position.asset_class == AssetClass.FUTURES) else 1.0)
        )

        if position.side == "long":
            if sl is not None and current_price <= sl:
                return TrailingUpdateResult(
                    sl, tp, hwm, lwm, be_active, "stop_loss", partial_done, tp1,
                    round(safe_atr * t_mult_used, decimals), stop_mode, round(t_mult_used, 3),
                )
            if tp is not None and current_price >= tp:
                return TrailingUpdateResult(
                    sl, tp, hwm, lwm, be_active, "take_profit", partial_done, tp1,
                    round(safe_atr * t_mult_used, decimals), stop_mode, round(t_mult_used, 3),
                )

            hwm = max(hwm, current_price)
            mfe_r = (hwm - entry) / max(init_risk, 1e-9)

            if tp1 is not None and not partial_done and current_price >= tp1:
                partial_done = True
                be_active = True
                lock_px = entry + init_risk * (0.22 if use_dyn else 0.15)
                sl = lock_px if sl is None else max(sl, lock_px)
                stop_mode = "tp1_lock"
                trigger = "partial_take_profit"
            else:
                if (
                    use_dyn
                    and not partial_done
                    and bars_held >= 8
                    and mfe_r < 0.40
                ):
                    decay = min(0.40, (bars_held - 7) * 0.035)
                    time_sl = entry - init_risk * (1.0 - decay)
                    if sl is None or time_sl > sl:
                        sl = time_sl
                        if not be_active:
                            stop_mode = "time_decay"

                if not be_active and (current_price - entry) >= init_risk * self.settings.breakeven_trigger_r:
                    be_active = True
                    be_px = entry + init_risk * (0.10 if use_dyn else 0.05)
                    sl = be_px if sl is None else max(sl, be_px)
                    stop_mode = "breakeven"

                if partial_done or be_active or mfe_r >= 0.85:
                    if use_dyn:
                        scale = base_trail_mult / 1.65
                        if mfe_r >= 2.2:
                            t_mult_used = 1.15 * scale
                            tier_mode = "tight_trail"
                        elif mfe_r >= 1.5:
                            t_mult_used = 1.35 * scale
                            tier_mode = "tight_trail"
                        elif partial_done:
                            t_mult_used = 1.55 * scale
                            tier_mode = "chandelier_trail"
                        else:
                            t_mult_used = 1.75 * scale
                            tier_mode = "chandelier_trail"

                        vol_factor = min(1.25, max(0.85, max(0.25, float(vol_ratio)) ** 0.25))
                        t_mult_used *= vol_factor * class_trail_mult

                        if momentum_fading and mfe_r >= 1.10:
                            t_mult_used *= 0.78
                            tier_mode = "exhaustion_tight"
                    else:
                        t_mult_used = base_trail_mult
                        tier_mode = "chandelier_trail"

                    trail_dist = safe_atr * t_mult_used
                    candidate_sl = hwm - trail_dist
                    if use_dyn and partial_done and swing_stop_ref is not None:
                        swing_padded = swing_stop_ref - safe_atr * 0.35
                        candidate_sl = max(candidate_sl, min(swing_padded, current_price - safe_atr * 0.55))
                    if use_dyn and not momentum_fading and 0.85 <= mfe_r < 2.2:
                        peak_cushion_cap = entry + max(0.0, hwm - entry) * 0.68
                        candidate_sl = min(candidate_sl, peak_cushion_cap)
                    if be_active:
                        candidate_sl = max(candidate_sl, entry)
                    if sl is None or candidate_sl > sl:
                        sl = candidate_sl
                        stop_mode = tier_mode
                else:
                    trail_dist = safe_atr * base_trail_mult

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
                return TrailingUpdateResult(
                    sl, tp, hwm, lwm, be_active, "stop_loss", partial_done, tp1,
                    round(safe_atr * t_mult_used, decimals), stop_mode, round(t_mult_used, 3),
                )
            if tp is not None and current_price <= tp:
                return TrailingUpdateResult(
                    sl, tp, hwm, lwm, be_active, "take_profit", partial_done, tp1,
                    round(safe_atr * t_mult_used, decimals), stop_mode, round(t_mult_used, 3),
                )

            lwm = min(lwm, current_price)
            mfe_r = (entry - lwm) / max(init_risk, 1e-9)

            if tp1 is not None and not partial_done and current_price <= tp1:
                partial_done = True
                be_active = True
                lock_px = entry - init_risk * (0.22 if use_dyn else 0.15)
                sl = lock_px if sl is None else min(sl, lock_px)
                stop_mode = "tp1_lock"
                trigger = "partial_take_profit"
            else:
                if (
                    use_dyn
                    and not partial_done
                    and bars_held >= 8
                    and mfe_r < 0.40
                ):
                    decay = min(0.40, (bars_held - 7) * 0.035)
                    time_sl = entry + init_risk * (1.0 - decay)
                    if sl is None or time_sl < sl:
                        sl = time_sl
                        if not be_active:
                            stop_mode = "time_decay"

                if not be_active and (entry - current_price) >= init_risk * self.settings.breakeven_trigger_r:
                    be_active = True
                    be_px = entry - init_risk * (0.10 if use_dyn else 0.05)
                    sl = be_px if sl is None else min(sl, be_px)
                    stop_mode = "breakeven"

                if partial_done or be_active or mfe_r >= 0.85:
                    if use_dyn:
                        scale = base_trail_mult / 1.65
                        if mfe_r >= 2.2:
                            t_mult_used = 1.15 * scale
                            tier_mode = "tight_trail"
                        elif mfe_r >= 1.5:
                            t_mult_used = 1.35 * scale
                            tier_mode = "tight_trail"
                        elif partial_done:
                            t_mult_used = 1.55 * scale
                            tier_mode = "chandelier_trail"
                        else:
                            t_mult_used = 1.75 * scale
                            tier_mode = "chandelier_trail"

                        vol_factor = min(1.25, max(0.85, max(0.25, float(vol_ratio)) ** 0.25))
                        t_mult_used *= vol_factor * class_trail_mult

                        if momentum_fading and mfe_r >= 1.10:
                            t_mult_used *= 0.78
                            tier_mode = "exhaustion_tight"
                    else:
                        t_mult_used = base_trail_mult
                        tier_mode = "chandelier_trail"

                    trail_dist = safe_atr * t_mult_used
                    candidate_sl = lwm + trail_dist
                    if use_dyn and partial_done and swing_stop_ref is not None:
                        swing_padded = swing_stop_ref + safe_atr * 0.35
                        candidate_sl = min(candidate_sl, max(swing_padded, current_price + safe_atr * 0.55))
                    if use_dyn and not momentum_fading and 0.85 <= mfe_r < 2.2:
                        peak_cushion_cap = entry - max(0.0, entry - lwm) * 0.68
                        candidate_sl = max(candidate_sl, peak_cushion_cap)
                    if be_active:
                        candidate_sl = min(candidate_sl, entry)
                    if sl is None or candidate_sl < sl:
                        sl = candidate_sl
                        stop_mode = tier_mode
                else:
                    trail_dist = safe_atr * base_trail_mult

                if (
                    self.settings.stale_trade_bars > 0
                    and bars_held >= self.settings.stale_trade_bars
                    and not partial_done
                ):
                    unr_r = (entry - current_price) / max(init_risk, 1e-9)
                    if unr_r < 0.25:
                        trigger = "stale_exit"

        sl_out = round_price_for_asset(position.symbol, position.asset_class, sl) if sl is not None else None
        if sl_out is not None and position.stop_loss is not None:
            if position.side == "long" and sl_out < position.stop_loss:
                sl_out = position.stop_loss
            elif position.side == "short" and sl_out > position.stop_loss:
                sl_out = position.stop_loss

        return TrailingUpdateResult(
            stop_loss=sl_out,
            take_profit=round_price_for_asset(position.symbol, position.asset_class, tp) if tp is not None else None,
            high_water_mark=round(hwm, decimals),
            low_water_mark=round(lwm, decimals),
            breakeven_activated=be_active,
            trigger=trigger,
            partial_tp_taken=partial_done,
            take_profit_1=round_price_for_asset(position.symbol, position.asset_class, tp1) if tp1 is not None else None,
            trailing_atr=round(safe_atr * t_mult_used, decimals),
            stop_mode=stop_mode,
            trail_mult_used=round(t_mult_used, 3),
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
        asset_class: Optional[AssetClass] = None,
        required_margin: Optional[float] = None,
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

        if asset_class == AssetClass.FUTURES and required_margin is not None:
            if required_margin > account.equity * self.settings.futures_max_margin_pct * 1.15:
                return PreTradeRiskCheck(
                    False,
                    f"Futures margin ${required_margin:,.0f} exceeds max_margin_pct ({self.settings.futures_max_margin_pct:.0%}) of equity",
                )
            open_fut_margin = 0.0
            for p in positions:
                if p.asset_class == AssetClass.FUTURES:
                    fspec = get_futures_spec(p.symbol)
                    per_ct = (
                        (fspec.intraday_margin if self.settings.futures_intraday_only_under_overnight else fspec.overnight_margin)
                        if fspec
                        else 250.0
                    )
                    open_fut_margin += p.qty * per_ct
            if (open_fut_margin + required_margin) > account.equity * 0.85:
                return PreTradeRiskCheck(
                    False,
                    f"Total futures margin ${open_fut_margin + required_margin:,.0f} exceeds 85% of equity ${account.equity:,.0f}",
                )
            return PreTradeRiskCheck(True, "ok")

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
