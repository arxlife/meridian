"""Regulatory compliance and asset-class safety guards (T+1 GFV, Spot Short, Futures Session)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

from meridian.config import Settings
from meridian.db import Database
from meridian.models import AccountSnapshot, AssetClass, OrderSide, Position
from meridian.risk.asset_rules import (
    ET_ZONE,
    cme_session_status,
    get_futures_spec,
    resolve_futures_contract,
    us_equity_session_status,
)


@dataclass(frozen=True)
class ComplianceResult:
    allowed: bool
    code: str = "ok"
    reason: str = "ok"
    details: dict[str, Any] = field(default_factory=dict)


class ComplianceGuard:
    """Enforces T+1 cash settlement GFV, spot-crypto short, catalyst blackout, equity session, and CME margin rules; all account sizes are eligible for day trades."""

    def __init__(self, settings: Settings, db: Optional[Database] = None) -> None:
        self.settings = settings
        self.db = db

    @staticmethod
    def _normalize_utc(now_utc: Optional[datetime] = None) -> datetime:
        if now_utc is None:
            return datetime.now(timezone.utc)
        if now_utc.tzinfo is None:
            return now_utc.replace(tzinfo=timezone.utc)
        return now_utc.astimezone(timezone.utc)

    def _active_blackout_windows(self, now_dt: datetime) -> list[dict[str, Any]]:
        if self.db is None or not hasattr(self.db, "list_blackout_windows"):
            return []
        try:
            return list(self.db.list_blackout_windows(active_only=True, now_iso=now_dt.isoformat()))
        except Exception:
            return []

    def compute_unsettled_cash(self, now_utc: Optional[datetime] = None) -> float:
        """Estimate unsettled equity/option sale proceeds awaiting T+1 settlement."""
        if self.db is None:
            return 0.0
        now_et = self._normalize_utc(now_utc).astimezone(ET_ZONE)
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
        enforce_equity_session: Optional[bool] = None,
    ) -> ComplianceResult:
        order_side = OrderSide(side) if isinstance(side, str) else side
        sym_up = symbol.upper()
        now_dt = self._normalize_utc(now_utc)
        existing = next((p for p in positions if p.symbol.upper() == sym_up), None)
        is_reducing = existing is not None and (
            (existing.side == "long" and order_side == OrderSide.SELL)
            or (existing.side == "short" and order_side == OrderSide.BUY)
        )

        # 0) Catalyst Blackout Windows (never block closing/reducing orders)
        if not is_reducing:
            for win in self._active_blackout_windows(now_dt):
                scope = str(win.get("scope") or "all").strip().lower()
                win_sym = str(win.get("symbol") or "").strip().upper()
                if win_sym and win_sym not in {"ALL", "*"}:
                    matched = win_sym == sym_up
                else:
                    matched = scope in {"all", asset_class.value} or scope.upper() == sym_up
                if matched:
                    title = str(win.get("title") or "Catalyst Blackout").strip()
                    win_reason = str(win.get("reason") or "").strip()
                    reason_msg = (
                        f"Catalyst blackout active ({title}): {win_reason}"
                        if win_reason
                        else f"Catalyst blackout active: {title}"
                    )
                    return ComplianceResult(
                        allowed=False,
                        code="catalyst_blackout",
                        reason=reason_msg,
                        details=dict(win),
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
            return ComplianceResult(allowed=True, code="crypto_exempt_ok", reason="Crypto exempt from T+1 settlement")

        # 2) Futures Session Halt, EOD Intraday Margin Lock & Margin Validation
        if asset_class == AssetClass.FUTURES:
            session = cme_session_status(now_dt, self.settings.futures_flatten_mins_before_close)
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
            return ComplianceResult(allowed=True, code="futures_ok", reason="Futures session and margin checks passed")

        # 3) US Equities & Options Compliance (all account sizes eligible for day trades; T+1 GFV applies only on cash accounts)
        if asset_class in {AssetClass.EQUITY, AssetClass.OPTIONS}:
            acct_type = (self.settings.account_type or "margin").strip().lower()

            if acct_type == "cash":
                # Cash account: prevent Good Faith Violations by verifying T+1 settled cash for buys
                if not is_reducing and order_side == OrderSide.BUY and self.settings.gfv_guard_enabled:
                    unsettled = self.compute_unsettled_cash(now_dt)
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

            broker_norm = (broker_id or "paper").strip().lower()
            check_eq_sess = (enforce_equity_session is True) or (
                enforce_equity_session is None
                and bool(getattr(self.settings, "equity_session_guard_enabled", True))
                and self.settings.market_data_mode == "live"
                and broker_norm != "paper"
            )
            if not is_reducing and check_eq_sess:
                eq_sess = us_equity_session_status(now_dt)
                if not eq_sess["allow_new_entries"]:
                    return ComplianceResult(
                        allowed=False,
                        code="equity_session_closed",
                        reason=eq_sess["reason"],
                        details=eq_sess,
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
        now_dt = self._normalize_utc(now_utc)
        acct_type = (self.settings.account_type or "margin").strip().lower()
        unsettled = self.compute_unsettled_cash(now_dt)
        settled_cash = max(0.0, round(account.cash - unsettled, 2))
        cme_sess = cme_session_status(now_dt, self.settings.futures_flatten_mins_before_close)
        eq_sess = us_equity_session_status(now_dt)
        active_blackouts = self._active_blackout_windows(now_dt)

        mes_spec = get_futures_spec("MES")
        es_spec = get_futures_spec("ES")
        mes_contract = resolve_futures_contract("MES", now_dt)

        eq_status = "ready"
        eq_note = (
            f"Cash account (settled cash ${settled_cash:,.2f} / T+1 unsettled ${unsettled:,.2f}; day trades eligible with settled cash)"
            if acct_type == "cash"
            else f"Margin account: unlimited day trades eligible at all account sizes (${account.equity:,.0f} equity)"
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
            "active_broker": active_broker,
            "market_data_mode": market_data_mode,
            "cme_session": cme_sess,
            "equity_session": eq_sess,
            "active_blackouts": active_blackouts,
            "assets": {
                "equity": {
                    "status": eq_status,
                    "paper_ready": True,
                    "live_ready": active_broker in {"alpaca", "ibkr", "tastytrade"} or active_broker == "paper",
                    "summary": eq_note,
                    "issues": [
                        f"Session: {eq_sess['phase']}",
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
