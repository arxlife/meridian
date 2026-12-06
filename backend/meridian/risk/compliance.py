"""Regulatory compliance and asset-class safety guards (PDT, T+1 GFV, Spot Short, Futures Session)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from meridian.config import Settings
from meridian.db import Database
from meridian.models import AccountSnapshot, AssetClass, OrderSide, Position
from meridian.risk.asset_rules import ET_ZONE, cme_session_status, get_futures_spec, resolve_futures_contract


@dataclass(frozen=True)
class ComplianceResult:
    allowed: bool
    code: str = "ok"
    reason: str = "ok"
    details: dict[str, Any] = field(default_factory=dict)


class ComplianceGuard:
    """Enforces US Pattern Day Trader, T+1 cash settlement GFV, spot-crypto short, and CME margin rules."""

    def __init__(self, settings: Settings, db: Optional[Database] = None) -> None:
        self.settings = settings
        self.db = db

    @staticmethod
    def _last_5_business_dates_et(now_utc: Optional[datetime] = None) -> set[str]:
        now_et = now_utc.astimezone(ET_ZONE) if now_utc else datetime.now(ET_ZONE)
        dates: set[str] = set()
        cursor = now_et.date()
        while len(dates) < 5:
            if cursor.weekday() < 5:
                dates.add(cursor.isoformat())
            cursor = cursor - timedelta(days=1)
        return dates

    def count_recent_day_trades(self, now_utc: Optional[datetime] = None) -> int:
        if self.db is None:
            return 0
        valid_dates = self._last_5_business_dates_et(now_utc)
        rows = self.db.list_trade_journal(limit=400)
        seen_day_keys: set[str] = set()
        for row in rows:
            ac = str(row.get("asset_class", "equity")).lower()
            if ac not in {"equity", "options"}:
                continue
            try:
                opened_et = datetime.fromisoformat(str(row["opened_at"])).astimezone(ET_ZONE).date()
                closed_et = datetime.fromisoformat(str(row["closed_at"])).astimezone(ET_ZONE).date()
            except Exception:
                continue
            if opened_et == closed_et and closed_et.isoformat() in valid_dates:
                # Group partial scale-outs on the same parent trade ID so TP1 + runner count as 1 round trip
                parent_id = str(row.get("trade_id", ""))
                if parent_id.endswith("-tp1"):
                    parent_id = parent_id[:-4]
                seen_day_keys.add(parent_id or f"{row.get('symbol')}:{opened_et.isoformat()}")
        return len(seen_day_keys)

    def compute_unsettled_cash(self, now_utc: Optional[datetime] = None) -> float:
        """Estimate unsettled equity/option sale proceeds awaiting T+1 settlement."""
        if self.db is None:
            return 0.0
        now_et = now_utc.astimezone(ET_ZONE) if now_utc else datetime.now(ET_ZONE)
        today_str = now_et.date().isoformat()
        fills = self.db.list_fills(limit=300)
        unsettled = 0.0
        for f in fills:
            if f.asset_class not in {AssetClass.EQUITY, AssetClass.OPTIONS}:
                continue
            if f.side != OrderSide.SELL:
                continue
            try:
                fill_et = datetime.fromisoformat(f.timestamp).astimezone(ET_ZONE).date().isoformat()
            except Exception:
                continue
            if fill_et == today_str:
                mult = 100.0 if f.asset_class == AssetClass.OPTIONS else 1.0
                unsettled += float(f.qty) * float(f.price) * mult
        return round(unsettled, 2)

    def check_order_compliance(
        self,
        symbol: str,
        asset_class: AssetClass,
        side: OrderSide | str,
        order_notional: float,
        account: AccountSnapshot,
        positions: list[Position],
        broker_id: str = "paper",
        now_utc: Optional[datetime] = None,
        enforce_cme_session: Optional[bool] = None,
    ) -> ComplianceResult:
        order_side = OrderSide(side) if isinstance(side, str) else side
        sym_up = symbol.upper()
        existing = next((p for p in positions if p.symbol.upper() == sym_up), None)
        is_reducing = existing is not None and (
            (existing.side == "long" and order_side == OrderSide.SELL)
            or (existing.side == "short" and order_side == OrderSide.BUY)
        )

        # 1) Crypto Spot-Short Protection (unless margin shorting explicitly enabled)
        if asset_class == AssetClass.CRYPTO:
            if order_side == OrderSide.SELL and not is_reducing and not self.settings.crypto_allow_short:
                return ComplianceResult(
                    allowed=False,
                    code="spot_crypto_short_disabled",
                    reason=f"Spot crypto shorting disabled for {sym_up} (set crypto_allow_short=True on margin only)",
                    details={"symbol": sym_up, "crypto_allow_short": self.settings.crypto_allow_short},
                )
            return ComplianceResult(allowed=True, code="crypto_exempt_ok", reason="Crypto exempt from PDT/T+1")

        # 2) Futures Session Halt, EOD Intraday Margin Lock & Margin Validation
        if asset_class == AssetClass.FUTURES:
            session = cme_session_status(now_utc, self.settings.futures_flatten_mins_before_close)
            check_sess = (self.settings.market_data_mode == "live") if enforce_cme_session is None else enforce_cme_session
            spec = get_futures_spec(sym_up)
            if check_sess and not is_reducing and session["is_halted"]:
                return ComplianceResult(
                    allowed=False,
                    code="futures_cme_halted",
                    reason=f"CME Globex session paused ({session['session_phase']})",
                    details=session,
                )
            if (
                check_sess
                and not is_reducing
                and session["block_new_intraday_entries"]
                and spec is not None
                and account.equity < spec.overnight_margin
            ):
                return ComplianceResult(
                    allowed=False,
                    code="futures_pre_close_margin_lock",
                    reason=(
                        f"{sym_up} blocked near 17:00 ET close: equity ${account.equity:,.0f} < overnight margin ${spec.overnight_margin:,.0f}"
                    ),
                    details={"overnight_margin": spec.overnight_margin, **session},
                )
            return ComplianceResult(allowed=True, code="futures_ok", reason="Futures exempt from PDT")

        # 3) US Equities & Options Compliance (PDT < $25k margin OR T+1 GFV on cash accounts)
        if asset_class in {AssetClass.EQUITY, AssetClass.OPTIONS}:
            acct_type = (self.settings.account_type or "cash").strip().lower()
            now_et = now_utc.astimezone(ET_ZONE) if now_utc else datetime.now(ET_ZONE)

            if acct_type == "margin":
                if account.equity < 25_000.0 and self.settings.pdt_guard_enabled:
                    day_trades = self.count_recent_day_trades(now_utc)
                    # Closing a position opened today triggers a day trade
                    if is_reducing and existing is not None:
                        try:
                            opened_et = datetime.fromisoformat(existing.opened_at).astimezone(ET_ZONE).date()
                        except Exception:
                            opened_et = None
                        if opened_et == now_et.date() and day_trades >= 3:
                            return ComplianceResult(
                                allowed=False,
                                code="pdt_limit_reached",
                                reason=(
                                    f"PDT guard: {day_trades}/3 day trades used in 5 business days on margin equity ${account.equity:,.0f} (< $25,000)"
                                ),
                                details={"day_trades_5d": day_trades, "limit": 3, "account_type": acct_type},
                            )
            else:
                # Cash account: prevent Good Faith Violations by verifying T+1 settled cash for buys
                if not is_reducing and order_side == OrderSide.BUY and self.settings.gfv_guard_enabled:
                    unsettled = self.compute_unsettled_cash(now_utc)
                    settled_cash = max(0.0, account.cash - unsettled)
                    if order_notional > settled_cash + 1e-6:
                        return ComplianceResult(
                            allowed=False,
                            code="cash_t1_unsettled_gfv",
                            reason=(
                                f"Cash account T+1 GFV guard: order ${order_notional:,.2f} exceeds settled cash ${settled_cash:,.2f} (${unsettled:,.2f} unsettled)"
                            ),
                            details={
                                "cash": round(account.cash, 2),
                                "unsettled_cash": unsettled,
                                "settled_cash": round(settled_cash, 2),
                            },
                        )

        return ComplianceResult(allowed=True, code="ok", reason="Compliance checks passed")

    def readiness_snapshot(
        self,
        account: AccountSnapshot,
        positions: list[Position],
        active_broker: str,
        market_data_mode: str,
        now_utc: Optional[datetime] = None,
    ) -> dict[str, Any]:
        acct_type = (self.settings.account_type or "cash").strip().lower()
        day_trades = self.count_recent_day_trades(now_utc)
        unsettled = self.compute_unsettled_cash(now_utc)
        settled_cash = max(0.0, round(account.cash - unsettled, 2))
        cme_sess = cme_session_status(now_utc, self.settings.futures_flatten_mins_before_close)

        mes_spec = get_futures_spec("MES")
        es_spec = get_futures_spec("ES")
        mes_contract = resolve_futures_contract("MES", now_utc)

        pdt_applies = acct_type == "margin" and account.equity < 25_000.0
        eq_status = "ready"
        eq_note = (
            f"Cash account (no PDT; settled cash ${settled_cash:,.2f} / T+1 unsettled ${unsettled:,.2f})"
            if acct_type == "cash"
            else (
                f"Margin <$25K: {day_trades}/3 day trades used in 5d"
                if pdt_applies
                else f"Margin >=$25K: unlimited day trades (${account.equity:,.0f})"
            )
        )

        crypto_status = "ready"
        crypto_issues = [
            "Spot long-only enforced (no naked shorts)" if not self.settings.crypto_allow_short else "Margin shorting enabled",
            f"{'Maker post-only limit' if self.settings.crypto_prefer_maker_limit else 'Taker market'} routing + 16/26 bps fees",
            f"Live Kraken balance/order sync {'active' if active_broker == 'kraken' else 'standby (paper simulated)'}",
        ]

        mes_margin = mes_spec.intraday_margin if mes_spec else 50.0
        mes_max_ct = int((account.equity * self.settings.futures_max_margin_pct) // mes_margin)
        fut_ready = mes_max_ct >= 1 and not cme_sess["is_halted"]
        fut_status = "ready" if fut_ready else ("halted" if cme_sess["is_halted"] else "constrained")

        opt_status = "ready" if self.settings.options_auto_trade_contracts else "assisted"
        return {
            "account_type": acct_type,
            "equity": round(account.equity, 2),
            "cash": round(account.cash, 2),
            "settled_cash": settled_cash,
            "unsettled_cash_t1": unsettled,
            "day_trades_5d": day_trades,
            "pdt_limit": 3 if pdt_applies else None,
            "active_broker": active_broker,
            "market_data_mode": market_data_mode,
            "cme_session": cme_sess,
            "assets": {
                "equity": {
                    "status": eq_status,
                    "paper_ready": True,
                    "live_ready": active_broker in {"alpaca", "ibkr", "tastytrade"} or active_broker == "paper",
                    "summary": eq_note,
                    "issues": [
                        f"Fractional sizing: {'enabled' if self.settings.allow_fractional_equities else 'whole shares only'}",
                        eq_note,
                    ],
                },
                "crypto": {
                    "status": crypto_status,
                    "paper_ready": True,
                    "live_ready": True,
                    "summary": f"24/7 Kraken feeds; {'long-only spot' if not self.settings.crypto_allow_short else 'margin long/short'}",
                    "issues": crypto_issues,
                },
                "futures": {
                    "status": fut_status,
                    "paper_ready": mes_max_ct >= 1,
                    "live_ready": active_broker in {"tradovate", "ibkr", "ninjatrader", "tastytrade"} and not cme_sess["is_halted"],
                    "summary": (
                        f"{mes_contract['contract_symbol']} intraday margin ${mes_margin:.0f} ({mes_max_ct} ct max); ES full=${es_spec.overnight_margin:,.0f}"
                        if es_spec
                        else "Margin rules active"
                    ),
                    "issues": [
                        f"Session: {cme_sess['session_phase']}",
                        f"Front-month: {mes_contract['contract_symbol']} (exp {mes_contract['expiry_date']}, {mes_contract['days_to_expiry']}d)",
                        "Intraday-only auto-flatten before 16:45 ET when equity < overnight margin",
                    ],
                },
                "options": {
                    "status": opt_status,
                    "paper_ready": True,
                    "live_ready": active_broker in {"tastytrade", "alpaca", "ibkr"},
                    "summary": (
                        f"Real OCC contracts & vertical spreads active (DTE {self.settings.options_min_dte}-{self.settings.options_max_dte}d, exit <= {self.settings.options_exit_dte}d)"
                        if self.settings.options_auto_trade_contracts
                        else "OCC selector + BSM/Yahoo chain + vertical spreads ready (enable options_auto_trade_contracts for autonomous execution)"
                    ),
                    "issues": [
                        f"Preferred structure: {'Defined-risk vertical spread fallback' if self.settings.options_prefer_vertical_spreads else 'Single-leg only'}",
                        f"Liquidity filter: OI >= {self.settings.options_min_oi}, spread <= {self.settings.options_max_spread_pct:.0%}",
                        f"Auto-exit at <= {self.settings.options_exit_dte} DTE to prevent assignment",
                    ],
                },
            },
        }
