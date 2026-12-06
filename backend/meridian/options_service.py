"""Live options chain fetcher (Yahoo/Alpaca with BSM fallback) and small-account contract/vertical spread selector."""

from __future__ import annotations

import math
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

import httpx
import numpy as np

from meridian.config import Settings
from meridian.market_data import MarketDataHub
from meridian.models import OptionType
from meridian.quant.black_scholes import price_and_greeks
from meridian.quant.indicators import realized_volatility
from meridian.risk.asset_rules import build_occ_symbol

_CHAIN_CACHE: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}
_CACHE_TTL_SEC = 60.0
_YAHOO_CRUMB_CACHE: dict[str, Any] = {"crumb": None, "cookies": None, "fetched_at": 0.0}


def _next_friday(min_days: int) -> date:
    today = datetime.now(timezone.utc).date()
    cand = today + timedelta(days=max(1, min_days))
    # Snap to nearest Friday (>= min_days)
    days_to_fri = (4 - cand.weekday()) % 7
    return cand + timedelta(days=days_to_fri)


async def _get_yahoo_crumb(client: httpx.AsyncClient) -> tuple[Optional[str], Any]:
    now = time.monotonic()
    if _YAHOO_CRUMB_CACHE["crumb"] and (now - float(_YAHOO_CRUMB_CACHE["fetched_at"])) < 1800.0:
        return _YAHOO_CRUMB_CACHE["crumb"], _YAHOO_CRUMB_CACHE["cookies"]
    try:
        r0 = await client.get("https://fc.yahoo.com", headers={"User-Agent": "Mozilla/5.0"})
        cookies = r0.cookies
        r1 = await client.get(
            "https://query1.finance.yahoo.com/v1/test/getcrumb",
            cookies=cookies,
            headers={"User-Agent": "Mozilla/5.0"},
        )
        if r1.status_code == 200 and r1.text.strip():
            _YAHOO_CRUMB_CACHE["crumb"] = r1.text.strip()
            _YAHOO_CRUMB_CACHE["cookies"] = cookies
            _YAHOO_CRUMB_CACHE["fetched_at"] = now
            return _YAHOO_CRUMB_CACHE["crumb"], cookies
    except Exception:
        pass
    return None, None


def _build_contract_row(
    underlying: str,
    spot: float,
    strike: float,
    expiry_iso: str,
    dte_days: float,
    iv: float,
    option_type: OptionType,
    rate: float = 0.045,
    bid: Optional[float] = None,
    ask: Optional[float] = None,
    volume: int = 0,
    open_interest: int = 0,
    occ_symbol: Optional[str] = None,
    is_live: bool = False,
) -> dict[str, Any]:
    T = max(1e-4, dte_days / 365.0)
    g = price_and_greeks(spot=spot, strike=strike, time_to_expiry=T, rate=rate, volatility=max(0.05, iv), option_type=option_type)
    fair = round(max(0.02, g.price), 2)
    if bid is not None and ask is not None and ask >= bid and ask > 0:
        b = round(max(0.01, float(bid)), 2)
        a = round(max(b + 0.01, float(ask)), 2)
    else:
        half_sp = max(0.02, round(fair * 0.018, 2))
        b = round(max(0.01, fair - half_sp), 2)
        a = round(max(b + 0.02, fair + half_sp), 2)
    mid = round((b + a) / 2.0, 2)
    spread_pct = round((a - b) / max(mid, 0.01), 4)
    oi = int(open_interest) if is_live else max(180, int(1200 * math.exp(-abs(strike - spot) / max(spot * 0.08, 1.0))))
    vol_cnt = int(volume) if is_live else max(25, int(oi * 0.25))
    sym = occ_symbol or build_occ_symbol(underlying, expiry_iso, option_type.value, strike)
    return {
        "occ_symbol": sym,
        "underlying": underlying.upper(),
        "expiry": expiry_iso,
        "dte_days": round(dte_days, 1),
        "strike": round(float(strike), 2),
        "option_type": option_type.value,
        "bid": b,
        "ask": a,
        "mid": mid,
        "last": mid,
        "spread_pct": spread_pct,
        "volume": vol_cnt,
        "open_interest": oi,
        "iv": round(max(0.05, iv), 4),
        "delta": round(g.delta, 4),
        "gamma": round(g.gamma, 5),
        "vega": round(g.vega, 4),
        "theta": round(g.theta, 4),
        "is_live": is_live,
    }


def _bsm_option_chain_payload(
    symbol: str,
    spot: float,
    base_vol: float,
    realized_vol_val: float,
    dte_days: float = 30.0,
    expiry: Optional[str] = None,
) -> dict[str, Any]:
    exp_dates = sorted({_next_friday(14).isoformat(), _next_friday(28).isoformat(), _next_friday(42).isoformat()})
    if expiry and expiry[:10] in exp_dates:
        sel_exp = expiry[:10]
    else:
        today = datetime.now(timezone.utc).date()
        sel_exp = min(exp_dates, key=lambda d: abs((date.fromisoformat(d) - today).days - dte_days))
    eff_dte = max(1.0, float((date.fromisoformat(sel_exp) - datetime.now(timezone.utc).date()).days))

    if spot < 30:
        step = 1.0
    elif spot < 200:
        step = 2.0
    elif spot < 500:
        step = 5.0
    else:
        step = 5.0
    atm = round(spot / step) * step

    calls: list[dict[str, Any]] = []
    puts: list[dict[str, Any]] = []
    rows: list[dict[str, Any]] = []
    for idx in range(-6, 7):
        strike = round(max(step, atm + idx * step), 2)
        m = math.log(max(strike, 0.01) / max(spot, 0.01))
        skew_iv = max(0.08, base_vol - 0.16 * m + 0.30 * (m**2))
        c_row = _build_contract_row(symbol, spot, strike, sel_exp, eff_dte, skew_iv, OptionType.CALL, is_live=False)
        p_row = _build_contract_row(symbol, spot, strike, sel_exp, eff_dte, skew_iv + 0.015, OptionType.PUT, is_live=False)
        calls.append(c_row)
        puts.append(p_row)
        rows.append(
            {
                "strike": strike,
                "iv": round(skew_iv, 4),
                "moneyness_pct": round((strike / spot - 1.0) * 100.0, 2),
                "call": c_row,
                "put": p_row,
            }
        )

    atm_row = min(rows, key=lambda r: abs(r["strike"] - spot))
    atm_iv = float(atm_row["iv"])
    put_25d = min(puts, key=lambda p: abs(abs(p["delta"]) - 0.25))
    call_25d = min(calls, key=lambda c: abs(c["delta"] - 0.25))
    skew_25d = round(put_25d["iv"] - call_25d["iv"], 4)
    vrp = round(atm_iv / max(realized_vol_val, 0.05), 3)

    return {
        "symbol": symbol.upper(),
        "spot": round(spot, 2),
        "source": "bsm_model",
        "is_live": False,
        "expirations": exp_dates,
        "selected_expiry": sel_exp,
        "dte_days": round(eff_dte, 1),
        "atm_iv": round(atm_iv, 4),
        "realized_vol": round(realized_vol_val, 4),
        "vrp_ratio": vrp,
        "put_call_skew_25d": skew_25d,
        "calls": calls,
        "puts": puts,
        "chain": rows,
    }


async def fetch_live_option_chain(
    symbol: str,
    market_data: MarketDataHub,
    dte_days: float = 30.0,
    expiry: Optional[str] = None,
    adapters: Optional[Any] = None,
    allow_network: Optional[bool] = None,
) -> dict[str, Any]:
    """Fetch live Yahoo option chain (or BSM fallback when offline/simulated)."""
    sym = symbol.upper().strip()
    cache_key = (sym, (expiry or f"dte:{int(round(dte_days))}")[:16])
    now_mono = time.monotonic()
    cached = _CHAIN_CACHE.get(cache_key)
    if cached and (now_mono - cached[0]) < _CACHE_TTL_SEC:
        return cached[1]

    quote = market_data.get_quote(sym)
    spec = market_data.get_spec(sym)
    bars = market_data.get_bars(sym, limit=90)
    spot = quote.last if quote else (spec.base_price if spec else 100.0)
    rv_val = float(realized_volatility(np.array([b.close for b in bars], dtype=float), 20)[-1]) if len(bars) >= 25 else (spec.annual_vol if spec else 0.25)
    base_vol = max(0.12, rv_val * 1.12, spec.annual_vol if spec else 0.25)

    use_net = (market_data.mode == "live") if allow_network is None else allow_network
    if use_net and "-USD" not in sym and "=" not in sym:
        try:
            async with httpx.AsyncClient(timeout=4.0) as client:
                crumb, cookies = await _get_yahoo_crumb(client)
                params: dict[str, Any] = {}
                if crumb:
                    params["crumb"] = crumb
                if expiry:
                    exp_dt = datetime.fromisoformat(expiry[:10]).replace(tzinfo=timezone.utc)
                    params["date"] = int(exp_dt.timestamp())
                r = await client.get(
                    f"https://query1.finance.yahoo.com/v7/finance/options/{sym}",
                    params=params,
                    cookies=cookies,
                    headers={"User-Agent": "Mozilla/5.0"},
                )
                if r.status_code == 200:
                    data = r.json().get("optionChain", {}).get("result", [])
                    if data:
                        res0 = data[0]
                        exp_epochs = res0.get("expirationDates", [])
                        exp_dates = sorted({datetime.fromtimestamp(int(ts), tz=timezone.utc).date().isoformat() for ts in exp_epochs})
                        opt_list = res0.get("options", [])
                        if opt_list and exp_dates:
                            # If caller didn't force an expiry Epoch, see if another expiry is closer to dte_days
                            if not expiry and len(exp_epochs) > 1:
                                target_epoch = int((datetime.now(timezone.utc) + timedelta(days=dte_days)).timestamp())
                                best_epoch = min(exp_epochs, key=lambda ts: abs(int(ts) - target_epoch))
                                best_iso = datetime.fromtimestamp(int(best_epoch), tz=timezone.utc).date().isoformat()
                                cur_exp_ts = opt_list[0].get("expirationDate", exp_epochs[0])
                                cur_iso = datetime.fromtimestamp(int(cur_exp_ts), tz=timezone.utc).date().isoformat()
                                if best_iso != cur_iso:
                                    r2 = await client.get(
                                        f"https://query1.finance.yahoo.com/v7/finance/options/{sym}",
                                        params={**params, "date": int(best_epoch)},
                                        cookies=cookies,
                                        headers={"User-Agent": "Mozilla/5.0"},
                                    )
                                    if r2.status_code == 200:
                                        res2 = r2.json().get("optionChain", {}).get("result", [])
                                        if res2 and res2[0].get("options"):
                                            opt_list = res2[0]["options"]
                            blk = opt_list[0]
                            sel_ts = int(blk.get("expirationDate", exp_epochs[0]))
                            sel_exp = datetime.fromtimestamp(sel_ts, tz=timezone.utc).date().isoformat()
                            eff_dte = max(1.0, float((date.fromisoformat(sel_exp) - datetime.now(timezone.utc).date()).days))
                            live_spot = float(res0.get("quote", {}).get("regularMarketPrice") or spot)

                            raw_calls = blk.get("calls", [])
                            raw_puts = blk.get("puts", [])
                            # Keep ~13 strikes nearest ATM
                            raw_calls.sort(key=lambda c: abs(float(c.get("strike", live_spot)) - live_spot))
                            raw_puts.sort(key=lambda p: abs(float(p.get("strike", live_spot)) - live_spot))
                            sel_calls = sorted(raw_calls[:13], key=lambda c: float(c.get("strike", 0.0)))
                            sel_puts = sorted(raw_puts[:13], key=lambda p: float(p.get("strike", 0.0)))

                            calls = [
                                _build_contract_row(
                                    sym,
                                    live_spot,
                                    float(c["strike"]),
                                    sel_exp,
                                    eff_dte,
                                    float(c.get("impliedVolatility") or base_vol),
                                    OptionType.CALL,
                                    bid=float(c.get("bid") or 0.0),
                                    ask=float(c.get("ask") or 0.0),
                                    volume=int(c.get("volume") or 0),
                                    open_interest=int(c.get("openInterest") or 0),
                                    occ_symbol=str(c.get("contractSymbol") or ""),
                                    is_live=True,
                                )
                                for c in sel_calls
                            ]
                            puts = [
                                _build_contract_row(
                                    sym,
                                    live_spot,
                                    float(p["strike"]),
                                    sel_exp,
                                    eff_dte,
                                    float(p.get("impliedVolatility") or base_vol),
                                    OptionType.PUT,
                                    bid=float(p.get("bid") or 0.0),
                                    ask=float(p.get("ask") or 0.0),
                                    volume=int(p.get("volume") or 0),
                                    open_interest=int(p.get("openInterest") or 0),
                                    occ_symbol=str(p.get("contractSymbol") or ""),
                                    is_live=True,
                                )
                                for p in sel_puts
                            ]
                            if calls and puts:
                                put_by_k = {p["strike"]: p for p in puts}
                                rows = []
                                for c in calls:
                                    k = c["strike"]
                                    p = put_by_k.get(k) or min(puts, key=lambda item: abs(item["strike"] - k))
                                    rows.append(
                                        {
                                            "strike": k,
                                            "iv": c["iv"],
                                            "moneyness_pct": round((k / live_spot - 1.0) * 100.0, 2),
                                            "call": c,
                                            "put": p,
                                        }
                                    )
                                atm_row = min(rows, key=lambda row: abs(row["strike"] - live_spot))
                                atm_iv = float(atm_row["iv"])
                                put_25d = min(puts, key=lambda p: abs(abs(p["delta"]) - 0.25))
                                call_25d = min(calls, key=lambda c: abs(c["delta"] - 0.25))
                                payload = {
                                    "symbol": sym,
                                    "spot": round(live_spot, 2),
                                    "source": "yahoo_options",
                                    "is_live": True,
                                    "expirations": exp_dates[:10],
                                    "selected_expiry": sel_exp,
                                    "dte_days": round(eff_dte, 1),
                                    "atm_iv": round(atm_iv, 4),
                                    "realized_vol": round(rv_val, 4),
                                    "vrp_ratio": round(atm_iv / max(rv_val, 0.05), 3),
                                    "put_call_skew_25d": round(put_25d["iv"] - call_25d["iv"], 4),
                                    "calls": calls,
                                    "puts": puts,
                                    "chain": rows,
                                }
                                _CHAIN_CACHE[cache_key] = (now_mono, payload)
                                return payload
        except Exception:
            pass

    payload = _bsm_option_chain_payload(sym, spot, base_vol, rv_val, dte_days=dte_days, expiry=expiry)
    _CHAIN_CACHE[cache_key] = (now_mono, payload)
    return payload


def select_option_trade(
    symbol: str,
    side: str,
    equity: float,
    risk_dollars: float,
    chain_data: dict[str, Any],
    settings: Settings,
) -> dict[str, Any]:
    """Select an affordable, liquid OCC single-leg option or defined-risk vertical debit spread."""
    direction = "call" if side.strip().lower() in {"buy", "long", "call", "bullish"} else "put"
    pool = list(chain_data.get("calls" if direction == "call" else "puts", []))
    if not pool:
        return {"selected": False, "structure": "none", "reason": "Empty option chain"}

    dte = float(chain_data.get("dte_days", 0.0))
    if dte < settings.options_min_dte or dte > settings.options_max_dte:
        return {
            "selected": False,
            "structure": "none",
            "reason": f"Chain DTE {dte:.0f}d outside target window [{settings.options_min_dte}, {settings.options_max_dte}]",
        }

    liquid = [
        c
        for c in pool
        if int(c.get("open_interest", 0)) >= settings.options_min_oi
        and float(c.get("spread_pct", 1.0)) <= settings.options_max_spread_pct
        and float(c.get("mid", 0.0)) >= 0.10
    ]
    if not liquid:
        return {
            "selected": False,
            "structure": "none",
            "reason": f"No contracts meet OI>={settings.options_min_oi} & spread<={settings.options_max_spread_pct:.0%}",
        }

    max_notional = max(50.0, equity * settings.max_symbol_exposure_pct)
    # Single-leg selection prefers 0.35-0.55 absolute delta that fits within account allocation
    in_delta = [c for c in liquid if 0.32 <= abs(float(c["delta"])) <= 0.60] or liquid
    in_delta.sort(key=lambda c: abs(abs(float(c["delta"])) - 0.45))

    for cand in in_delta:
        cost_per_contract = float(cand["mid"]) * 100.0
        if cost_per_contract <= max_notional:
            mid = round(float(cand["mid"]), 2)
            return {
                "selected": True,
                "structure": "single_leg",
                "underlying": symbol.upper(),
                "option_type": direction,
                "occ_symbol": cand["occ_symbol"],
                "strike": cand["strike"],
                "expiry": cand["expiry"],
                "dte_days": cand["dte_days"],
                "qty": 1,
                "limit_price": mid,
                "stop_loss": round(max(0.05, mid * 0.62), 2),
                "take_profit": round(mid * 1.65, 2),
                "max_loss": round(cost_per_contract, 2),
                "max_profit": None,
                "delta": cand["delta"],
                "iv": cand["iv"],
                "reason": f"Single-leg {direction.upper()} {cand['occ_symbol']} (${cost_per_contract:.0f} <= ${max_notional:.0f} cap)",
            }

    # Vertical debit spread fallback for small accounts when outright contracts exceed budget
    if not settings.options_prefer_vertical_spreads:
        return {
            "selected": False,
            "structure": "none",
            "reason": f"Cheapest liquid single-leg (${min(c['mid'] * 100.0 for c in in_delta):.0f}) exceeds ${max_notional:.0f} cap",
        }

    # Try pairs: long leg ~0.40-0.65 delta, short leg further OTM by 1-2 strikes
    long_cands = sorted(liquid, key=lambda c: abs(abs(float(c["delta"])) - 0.48))
    best_spread: Optional[dict[str, Any]] = None
    for long_leg in long_cands:
        short_cands = [
            s
            for s in liquid
            if (s["strike"] > long_leg["strike"] if direction == "call" else s["strike"] < long_leg["strike"])
        ]
        short_cands.sort(key=lambda s: abs(s["strike"] - long_leg["strike"]))
        for short_leg in short_cands[:3]:
            width = abs(float(short_leg["strike"]) - float(long_leg["strike"]))
            net_debit = round(float(long_leg["mid"]) - float(short_leg["mid"]), 2)
            if net_debit <= 0.05 or width <= 0.0 or net_debit >= width * 0.85:
                continue
            max_loss = round(net_debit * 100.0, 2)
            max_profit = round((width - net_debit) * 100.0, 2)
            if max_loss <= max_notional:
                breakeven = round(
                    float(long_leg["strike"]) + net_debit if direction == "call" else float(long_leg["strike"]) - net_debit,
                    2,
                )
                spread_sym = f"{long_leg['occ_symbol']}/{short_leg['occ_symbol']}"
                best_spread = {
                    "selected": True,
                    "structure": "vertical_debit_spread",
                    "underlying": symbol.upper(),
                    "option_type": direction,
                    "occ_symbol": long_leg["occ_symbol"],
                    "short_occ_symbol": short_leg["occ_symbol"],
                    "spread_label": f"{symbol.upper()} {long_leg['strike']}/{short_leg['strike']}{direction[0].upper()} {long_leg['expiry']}",
                    "spread_symbol": spread_sym,
                    "expiry": long_leg["expiry"],
                    "dte_days": long_leg["dte_days"],
                    "qty": 1,
                    "limit_price": net_debit,
                    "net_debit": net_debit,
                    "width": width,
                    "max_loss": max_loss,
                    "max_profit": max_profit,
                    "breakeven": breakeven,
                    "stop_loss": round(max(0.05, net_debit * 0.55), 2),
                    "take_profit": round(min(width * 0.85, net_debit * 1.75), 2),
                    "legs": [
                        {
                            "occ_symbol": long_leg["occ_symbol"],
                            "side": "buy",
                            "qty": 1,
                            "limit_price": long_leg["mid"],
                            "strike": long_leg["strike"],
                            "option_type": direction,
                            "delta": long_leg["delta"],
                        },
                        {
                            "occ_symbol": short_leg["occ_symbol"],
                            "side": "sell",
                            "qty": 1,
                            "limit_price": short_leg["mid"],
                            "strike": short_leg["strike"],
                            "option_type": direction,
                            "delta": short_leg["delta"],
                        },
                    ],
                    "reason": f"Defined-risk ${width:g}-wide {direction} vertical (${max_loss:.0f} debit <= ${max_notional:.0f} cap, max +${max_profit:.0f})",
                }
                break
        if best_spread is not None:
            break

    if best_spread is not None:
        return best_spread

    return {
        "selected": False,
        "structure": "none",
        "reason": f"No single-leg or vertical spread fits ${max_notional:.0f} small-account allocation cap",
    }
