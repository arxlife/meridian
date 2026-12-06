"""Asset-class microstructure rules, margin schedules, CME tick rounding, and OCC option helpers."""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Optional
from zoneinfo import ZoneInfo

from meridian.models import AssetClass

ET_ZONE = ZoneInfo("America/New_York")

_QUARTERLY_MONTHS: tuple[int, ...] = (3, 6, 9, 12)
_METALS_MONTHS: tuple[int, ...] = (2, 4, 6, 8, 10, 12)
_ALL_MONTHS: tuple[int, ...] = tuple(range(1, 13))
_MONTH_CODES: dict[int, str] = {
    1: "F",
    2: "G",
    3: "H",
    4: "J",
    5: "K",
    6: "M",
    7: "N",
    8: "Q",
    9: "U",
    10: "V",
    11: "X",
    12: "Z",
}
_OCC_RE = re.compile(r"^([A-Z]{1,6})\s*(\d{6})([CP])(\d{8})$")
_FUTURES_CONTRACT_RE = re.compile(r"^([A-Z]{1,4})([FGHJKMNQUVXZ])(\d{1,2})$")


@dataclass(frozen=True)
class FuturesContractSpec:
    root: str
    name: str
    exchange: str
    contract_multiplier: float
    tick_size: float
    intraday_margin: float
    overnight_margin: float
    commission_per_contract: float
    roll_months: tuple[int, ...] = _QUARTERLY_MONTHS


FUTURES_SPECS: dict[str, FuturesContractSpec] = {
    "ES": FuturesContractSpec("ES", "E-mini S&P 500", "CME", 50.0, 0.25, 500.0, 13_200.0, 2.10, _QUARTERLY_MONTHS),
    "MES": FuturesContractSpec("MES", "Micro E-mini S&P 500", "CME", 5.0, 0.25, 50.0, 1_320.0, 0.62, _QUARTERLY_MONTHS),
    "NQ": FuturesContractSpec("NQ", "E-mini Nasdaq-100", "CME", 20.0, 0.25, 1_000.0, 18_500.0, 2.10, _QUARTERLY_MONTHS),
    "MNQ": FuturesContractSpec("MNQ", "Micro E-mini Nasdaq-100", "CME", 2.0, 0.25, 100.0, 1_850.0, 0.62, _QUARTERLY_MONTHS),
    "RTY": FuturesContractSpec("RTY", "E-mini Russell 2000", "CME", 50.0, 0.10, 500.0, 7_200.0, 2.10, _QUARTERLY_MONTHS),
    "M2K": FuturesContractSpec("M2K", "Micro E-mini Russell 2000", "CME", 5.0, 0.10, 50.0, 720.0, 0.62, _QUARTERLY_MONTHS),
    "YM": FuturesContractSpec("YM", "E-mini Dow ($5)", "CBOT", 5.0, 1.0, 500.0, 9_500.0, 2.10, _QUARTERLY_MONTHS),
    "MYM": FuturesContractSpec("MYM", "Micro E-mini Dow", "CBOT", 0.5, 1.0, 50.0, 950.0, 0.62, _QUARTERLY_MONTHS),
    "GC": FuturesContractSpec("GC", "Gold Futures (100 oz)", "COMEX", 100.0, 0.10, 1_000.0, 11_000.0, 2.35, _METALS_MONTHS),
    "MGC": FuturesContractSpec("MGC", "Micro Gold Futures (10 oz)", "COMEX", 10.0, 0.10, 100.0, 1_100.0, 0.72, _METALS_MONTHS),
    "SI": FuturesContractSpec("SI", "Silver Futures", "COMEX", 5_000.0, 0.005, 1_500.0, 12_500.0, 2.35, _METALS_MONTHS),
    "CL": FuturesContractSpec("CL", "Crude Oil WTI", "NYMEX", 1_000.0, 0.01, 1_000.0, 6_800.0, 2.35, _ALL_MONTHS),
    "MCL": FuturesContractSpec("MCL", "Micro Crude Oil WTI", "NYMEX", 100.0, 0.01, 100.0, 680.0, 0.72, _ALL_MONTHS),
    "NG": FuturesContractSpec("NG", "Henry Hub Natural Gas", "NYMEX", 10_000.0, 0.001, 1_000.0, 3_600.0, 2.35, _ALL_MONTHS),
    "ZB": FuturesContractSpec("ZB", "30Y U.S. Treasury Bond", "CBOT", 1_000.0, 0.03125, 1_000.0, 4_200.0, 1.85, _QUARTERLY_MONTHS),
    "ZN": FuturesContractSpec("ZN", "10Y U.S. Treasury Note", "CBOT", 1_000.0, 0.015625, 600.0, 2_200.0, 1.85, _QUARTERLY_MONTHS),
}


@dataclass(frozen=True)
class CryptoPairSpec:
    symbol: str
    kraken_pair: str
    price_decimals: int
    lot_decimals: int
    order_min_qty: float
    maker_fee_bps: float = 16.0
    taker_fee_bps: float = 26.0


CRYPTO_SPECS: dict[str, CryptoPairSpec] = {
    "BTC-USD": CryptoPairSpec("BTC-USD", "XXBTZUSD", price_decimals=1, lot_decimals=6, order_min_qty=0.0001),
    "ETH-USD": CryptoPairSpec("ETH-USD", "XETHZUSD", price_decimals=2, lot_decimals=5, order_min_qty=0.002),
    "SOL-USD": CryptoPairSpec("SOL-USD", "SOLUSD", price_decimals=2, lot_decimals=4, order_min_qty=0.02),
    "AVAX-USD": CryptoPairSpec("AVAX-USD", "AVAXUSD", price_decimals=2, lot_decimals=4, order_min_qty=0.1),
    "DOGE-USD": CryptoPairSpec("DOGE-USD", "XDGUSD", price_decimals=5, lot_decimals=2, order_min_qty=10.0),
    "XRP-USD": CryptoPairSpec("XRP-USD", "XXRPZUSD", price_decimals=4, lot_decimals=3, order_min_qty=2.0),
    "LINK-USD": CryptoPairSpec("LINK-USD", "LINKUSD", price_decimals=3, lot_decimals=4, order_min_qty=0.1),
    "ADA-USD": CryptoPairSpec("ADA-USD", "ADAUSD", price_decimals=4, lot_decimals=2, order_min_qty=5.0),
}


def extract_futures_root(symbol: str) -> str:
    up = symbol.upper().strip()
    if up in FUTURES_SPECS:
        return up
    m = _FUTURES_CONTRACT_RE.match(up)
    if m and m.group(1) in FUTURES_SPECS:
        return m.group(1)
    return up


def get_futures_spec(symbol: str) -> Optional[FuturesContractSpec]:
    return FUTURES_SPECS.get(extract_futures_root(symbol))


def get_crypto_spec(symbol: str) -> CryptoPairSpec:
    up = symbol.upper().strip().replace("/", "-")
    if up in CRYPTO_SPECS:
        return CRYPTO_SPECS[up]
    return CryptoPairSpec(
        symbol=up,
        kraken_pair=up.replace("-", ""),
        price_decimals=2,
        lot_decimals=4,
        order_min_qty=0.001,
    )


def round_to_tick(price: float, tick_size: float) -> float:
    if tick_size <= 0.0:
        return round(float(price), 4)
    d_price = Decimal(str(price))
    d_tick = Decimal(str(tick_size))
    snapped = (d_price / d_tick).quantize(Decimal("1"), rounding=ROUND_HALF_UP) * d_tick
    return float(max(d_tick, snapped))


def round_price_for_asset(symbol: str, asset_class: AssetClass, price: float) -> float:
    val = max(0.0001, float(price))
    if asset_class == AssetClass.FUTURES:
        spec = get_futures_spec(symbol)
        if spec:
            return round_to_tick(val, spec.tick_size)
        return round(val, 2)
    if asset_class == AssetClass.CRYPTO:
        spec = get_crypto_spec(symbol)
        return round(val, spec.price_decimals)
    if asset_class == AssetClass.FOREX:
        decimals = 2 if "JPY" in symbol.upper() else 4
        return round(val, decimals)
    return round(val, 2)


def round_qty_for_asset(
    symbol: str,
    asset_class: AssetClass,
    qty: float,
    allow_fractional_equities: bool = True,
) -> float:
    raw = max(0.0, float(qty))
    if asset_class == AssetClass.CRYPTO:
        spec = get_crypto_spec(symbol)
        return round(raw, spec.lot_decimals)
    if asset_class == AssetClass.FOREX:
        return round(raw, 4)
    if asset_class == AssetClass.EQUITY and allow_fractional_equities:
        return round(raw, 4)
    if raw <= 0.0:
        return 0.0
    return float(int(raw) if int(raw) >= 1 else 0)


def validate_min_order_qty(symbol: str, asset_class: AssetClass, qty: float) -> tuple[bool, str]:
    if qty <= 0.0:
        return (False, "Order quantity must be positive")
    if asset_class == AssetClass.CRYPTO:
        spec = get_crypto_spec(symbol)
        if qty < spec.order_min_qty:
            return (False, f"{symbol.upper()} minimum Kraken lot is {spec.order_min_qty}")
    elif asset_class in {AssetClass.FUTURES, AssetClass.OPTIONS}:
        if qty < 1.0:
            return (False, f"{asset_class.value} require at least 1 whole contract")
    return (True, "ok")


def _third_friday(year: int, month: int) -> date:
    first_day = date(year, month, 1)
    offset = (calendar.FRIDAY - first_day.weekday()) % 7
    return first_day + timedelta(days=offset + 14)


def resolve_futures_contract(root_symbol: str, now_utc: Optional[datetime] = None) -> dict[str, Any]:
    """Resolve active CME/NYMEX/COMEX front-month contract code (e.g. MESZ6) and roll countdown."""
    root = extract_futures_root(root_symbol)
    spec = get_futures_spec(root)
    months = spec.roll_months if spec else _QUARTERLY_MONTHS
    dt = now_utc.astimezone(timezone.utc) if now_utc else datetime.now(timezone.utc)
    today = dt.date()

    candidates: list[tuple[date, int, int]] = []
    for yr in (today.year, today.year + 1):
        for mo in months:
            exp = _third_friday(yr, mo)
            if (exp - today).days >= 3:
                candidates.append((exp, yr, mo))
    candidates.sort(key=lambda x: x[0])
    exp_date, yr, mo = candidates[0]
    m_code = _MONTH_CODES[mo]
    y_digit = yr % 10
    days_left = (exp_date - today).days
    return {
        "root": root,
        "contract_symbol": f"{root}{m_code}{y_digit}",
        "month_code": m_code,
        "year_digit": y_digit,
        "expiry_date": exp_date.isoformat(),
        "days_to_expiry": days_left,
        "roll_warning": days_left <= 8,
    }


def cme_session_status(now_utc: Optional[datetime] = None, flatten_mins_before_close: int = 15) -> dict[str, Any]:
    """Return CME Globex trading session status in US/Eastern (17:00-18:00 ET maintenance break)."""
    now = now_utc.astimezone(ET_ZONE) if now_utc else datetime.now(ET_ZONE)
    wd = now.weekday()  # 0=Mon .. 4=Fri, 5=Sat, 6=Sun
    t = now.time()

    is_weekend_closed = (
        wd == 5
        or (wd == 4 and t >= time(17, 0))
        or (wd == 6 and t < time(18, 0))
    )
    is_maintenance_break = (wd in {0, 1, 2, 3}) and (time(17, 0) <= t < time(18, 0))
    is_halted = is_weekend_closed or is_maintenance_break

    flatten_start = (datetime.combine(now.date(), time(17, 0)) - timedelta(minutes=max(1, flatten_mins_before_close))).time()
    entry_cutoff = (datetime.combine(now.date(), time(17, 0)) - timedelta(minutes=max(15, flatten_mins_before_close + 15))).time()

    should_flatten_intraday = (wd in {0, 1, 2, 3, 4}) and (flatten_start <= t < time(17, 0))
    block_new_intraday_entries = is_halted or ((wd in {0, 1, 2, 3, 4}) and (entry_cutoff <= t < time(17, 0)))

    phase = "globex_open"
    if is_weekend_closed:
        phase = "weekend_closed"
    elif is_maintenance_break:
        phase = "maintenance_break"
    elif should_flatten_intraday:
        phase = "pre_close_flatten"
    elif block_new_intraday_entries:
        phase = "pre_close_entry_lock"

    return {
        "et_now": now.isoformat(),
        "is_halted": is_halted,
        "is_weekend_closed": is_weekend_closed,
        "is_maintenance_break": is_maintenance_break,
        "should_flatten_intraday": should_flatten_intraday,
        "block_new_intraday_entries": block_new_intraday_entries,
        "session_phase": phase,
    }


def us_equity_session_status(
    now_utc: Optional[datetime] = None,
    avoid_open_mins: int = 5,
    avoid_close_mins: int = 5,
    allow_extended_hours: bool = False,
) -> dict[str, Any]:
    """Classify US equity market session in US/Eastern (pre-market, RTH, open/close auction buffers, after-hours, closed)."""
    if now_utc is None:
        now = datetime.now(ET_ZONE)
    elif now_utc.tzinfo is None:
        now = now_utc.replace(tzinfo=timezone.utc).astimezone(ET_ZONE)
    else:
        now = now_utc.astimezone(ET_ZONE)

    wd = now.weekday()  # 0=Mon .. 4=Fri, 5=Sat, 6=Sun
    t = now.time()

    if wd >= 5:
        return {
            "et_now": now.isoformat(),
            "phase": "weekend_closed",
            "is_rth": False,
            "allow_new_entries": False,
            "reason": "US equity market closed for weekend",
        }

    open_mins = max(0, min(int(avoid_open_mins), 120))
    close_mins = max(0, min(int(avoid_close_mins), 120))
    rth_open = time(9, 30)
    rth_close = time(16, 0)
    open_whipsaw_end = (datetime.combine(now.date(), rth_open) + timedelta(minutes=open_mins)).time()
    close_auction_start = (datetime.combine(now.date(), rth_close) - timedelta(minutes=close_mins)).time()

    if t < time(4, 0) or t >= time(20, 0):
        phase = "overnight_closed"
        is_rth = False
        allow_new_entries = False
        reason = "US equity market closed overnight (20:00-04:00 ET)"
    elif t < rth_open:
        phase = "pre_market"
        is_rth = False
        allow_new_entries = bool(allow_extended_hours)
        reason = (
            "US equity pre-market extended hours active"
            if allow_extended_hours
            else "US equity market in pre-market (outside regular hours 09:30-16:00 ET)"
        )
    elif open_mins > 0 and t < open_whipsaw_end:
        phase = "open_whipsaw"
        is_rth = True
        allow_new_entries = False
        reason = f"US equity opening whipsaw window (09:30-{open_whipsaw_end.strftime('%H:%M')} ET)"
    elif t < close_auction_start:
        phase = "regular_hours"
        is_rth = True
        allow_new_entries = True
        reason = "US equity regular trading hours open"
    elif t < rth_close:
        phase = "close_auction"
        is_rth = True
        allow_new_entries = False
        reason = f"US equity closing auction buffer ({close_auction_start.strftime('%H:%M')}-16:00 ET)"
    else:
        phase = "after_hours"
        is_rth = False
        allow_new_entries = bool(allow_extended_hours)
        reason = (
            "US equity after-hours extended hours active"
            if allow_extended_hours
            else "US equity market in after-hours (outside regular hours 09:30-16:00 ET)"
        )

    return {
        "et_now": now.isoformat(),
        "phase": phase,
        "is_rth": is_rth,
        "allow_new_entries": allow_new_entries,
        "reason": reason,
    }


def estimate_commission(
    symbol: str,
    asset_class: AssetClass,
    qty: float,
    fill_price: float,
    contract_multiplier: float,
    base_bps: float,
    is_maker: bool = False,
) -> float:
    """Compute realistic asset-specific trading commissions (respecting explicit zero-fee mode)."""
    if base_bps <= 0.0:
        return 0.0
    q = abs(float(qty))
    if q <= 0.0:
        return 0.0
    if asset_class == AssetClass.CRYPTO:
        spec = get_crypto_spec(symbol)
        bps = spec.maker_fee_bps if is_maker else spec.taker_fee_bps
        return round(q * fill_price * contract_multiplier * (bps / 10_000.0), 4)
    if asset_class == AssetClass.FUTURES:
        spec = get_futures_spec(symbol)
        per_ct = spec.commission_per_contract if spec else 1.50
        return round(q * per_ct, 4)
    if asset_class == AssetClass.OPTIONS:
        return round(q * 0.65, 4)
    return round(q * fill_price * contract_multiplier * (base_bps / 10_000.0), 4)


def is_occ_option_symbol(symbol: str) -> bool:
    return bool(_OCC_RE.match(symbol.upper().strip()))


def parse_occ_symbol(symbol: str, now_utc: Optional[datetime] = None) -> Optional[dict[str, Any]]:
    up = symbol.upper().strip()
    m = _OCC_RE.match(up)
    if not m:
        return None
    root, yymmdd, cp, strike_raw = m.groups()
    yy = 2000 + int(yymmdd[:2])
    mm = int(yymmdd[2:4])
    dd = int(yymmdd[4:6])
    exp_date = date(yy, mm, dd)
    today = (now_utc or datetime.now(timezone.utc)).date()
    dte_days = float((exp_date - today).days)
    return {
        "occ_symbol": up.replace(" ", ""),
        "underlying": root,
        "expiry_date": exp_date.isoformat(),
        "option_type": "call" if cp == "C" else "put",
        "strike": round(int(strike_raw) / 1000.0, 3),
        "dte_days": dte_days,
    }


def build_occ_symbol(underlying: str, expiry_iso: str, option_type: str, strike: float) -> str:
    root = underlying.upper().strip().replace("-USD", "")[:6]
    exp = date.fromisoformat(expiry_iso[:10])
    yymmdd = f"{exp.year % 100:02d}{exp.month:02d}{exp.day:02d}"
    cp = "C" if option_type.strip().lower().startswith("c") else "P"
    strike_mill = int(round(float(strike) * 1000.0))
    return f"{root}{yymmdd}{cp}{strike_mill:08d}"
