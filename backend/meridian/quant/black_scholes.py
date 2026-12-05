"""Generalized Black-Scholes-Merton options pricing, Greeks, IV solver, and option chains."""

from __future__ import annotations

import math
from typing import Any

from meridian.models import OptionGreeksResult, OptionType


_INV_SQRT_2PI = 1.0 / math.sqrt(2.0 * math.pi)
_SQRT_2 = math.sqrt(2.0)


def norm_pdf(x: float) -> float:
    return _INV_SQRT_2PI * math.exp(-0.5 * x * x)


def norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / _SQRT_2))


def price_and_greeks(
    spot: float,
    strike: float,
    time_to_expiry: float,
    rate: float,
    volatility: float,
    option_type: OptionType | str = OptionType.CALL,
    dividend_yield: float = 0.0,
) -> OptionGreeksResult:
    """Compute generalized Black-Scholes-Merton price and 1st/2nd order Greeks."""
    if spot <= 0.0:
        raise ValueError("spot must be positive")
    if strike <= 0.0:
        raise ValueError("strike must be positive")
    if volatility < 0.0:
        raise ValueError("volatility must be non-negative")

    opt = OptionType(option_type) if isinstance(option_type, str) else option_type
    T = max(0.0, float(time_to_expiry))
    dte_days = T * 365.0
    r = float(rate)
    q = float(dividend_yield)
    sigma = float(volatility)

    intrinsic = max(0.0, spot - strike) if opt == OptionType.CALL else max(0.0, strike - spot)

    # Expiration or zero-volatility deterministic edge cases
    if T <= 1e-12 or sigma <= 1e-12:
        df_r = math.exp(-r * T)
        df_q = math.exp(-q * T)
        fwd_diff = spot * df_q - strike * df_r
        if opt == OptionType.CALL:
            px = max(0.0, fwd_diff)
            delta = df_q if fwd_diff > 0.0 else (0.5 * df_q if abs(fwd_diff) <= 1e-12 and T <= 1e-12 else 0.0)
            rho_raw = strike * T * df_r if fwd_diff > 0.0 else 0.0
        else:
            px = max(0.0, -fwd_diff)
            delta = -df_q if fwd_diff < 0.0 else (-0.5 * df_q if abs(fwd_diff) <= 1e-12 and T <= 1e-12 else 0.0)
            rho_raw = -strike * T * df_r if fwd_diff < 0.0 else 0.0

        return OptionGreeksResult(
            spot=spot,
            strike=strike,
            time_to_expiry=T,
            dte_days=dte_days,
            rate=r,
            volatility=sigma,
            dividend_yield=q,
            option_type=opt,
            price=px,
            intrinsic_value=intrinsic,
            time_value=max(0.0, px - intrinsic),
            delta=delta,
            gamma=0.0,
            vega=0.0,
            vega_raw=0.0,
            theta=0.0,
            theta_annual=0.0,
            rho=rho_raw * 0.01,
            rho_raw=rho_raw,
            vanna=0.0,
            charm=0.0,
            volga=0.0,
        )

    sqrt_T = math.sqrt(T)
    vol_sqrt_T = sigma * sqrt_T
    d1 = (math.log(spot / strike) + (r - q + 0.5 * sigma * sigma) * T) / vol_sqrt_T
    d2 = d1 - vol_sqrt_T

    df_r = math.exp(-r * T)
    df_q = math.exp(-q * T)
    pdf_d1 = norm_pdf(d1)
    cdf_d1 = norm_cdf(d1)
    cdf_d2 = norm_cdf(d2)

    if opt == OptionType.CALL:
        price = spot * df_q * cdf_d1 - strike * df_r * cdf_d2
        delta = df_q * cdf_d1
        theta_annual = (
            -(spot * df_q * pdf_d1 * sigma) / (2.0 * sqrt_T)
            - r * strike * df_r * cdf_d2
            + q * spot * df_q * cdf_d1
        )
        rho_raw = strike * T * df_r * cdf_d2
        charm_carry = q * df_q * cdf_d1
    else:
        cdf_neg_d1 = norm_cdf(-d1)
        cdf_neg_d2 = norm_cdf(-d2)
        price = strike * df_r * cdf_neg_d2 - spot * df_q * cdf_neg_d1
        delta = df_q * (cdf_d1 - 1.0)
        theta_annual = (
            -(spot * df_q * pdf_d1 * sigma) / (2.0 * sqrt_T)
            + r * strike * df_r * cdf_neg_d2
            - q * spot * df_q * cdf_neg_d1
        )
        rho_raw = -strike * T * df_r * cdf_neg_d2
        charm_carry = -q * df_q * cdf_neg_d1

    gamma = (df_q * pdf_d1) / (spot * vol_sqrt_T)
    vega_raw = spot * df_q * pdf_d1 * sqrt_T
    vega = vega_raw * 0.01
    theta = theta_annual / 365.0
    rho = rho_raw * 0.01

    # 2nd-order Greeks
    vanna = -df_q * pdf_d1 * d2 / sigma
    charm_core = -df_q * pdf_d1 * (2.0 * (r - q) * T - d2 * vol_sqrt_T) / (2.0 * T * vol_sqrt_T)
    charm = charm_core + charm_carry
    volga = vega_raw * d1 * d2 / sigma

    return OptionGreeksResult(
        spot=spot,
        strike=strike,
        time_to_expiry=T,
        dte_days=dte_days,
        rate=r,
        volatility=sigma,
        dividend_yield=q,
        option_type=opt,
        price=price,
        intrinsic_value=intrinsic,
        time_value=price - intrinsic,
        delta=delta,
        gamma=gamma,
        vega=vega,
        vega_raw=vega_raw,
        theta=theta,
        theta_annual=theta_annual,
        rho=rho,
        rho_raw=rho_raw,
        vanna=vanna,
        charm=charm,
        volga=volga,
    )


def implied_volatility(
    market_price: float,
    spot: float,
    strike: float,
    time_to_expiry: float,
    rate: float,
    option_type: OptionType | str = OptionType.CALL,
    dividend_yield: float = 0.0,
    tol: float = 1e-8,
    max_iter: int = 100,
) -> float:
    """Solve Black-Scholes-Merton implied volatility using hybrid Newton-Raphson + bisection."""
    if spot <= 0.0 or strike <= 0.0 or time_to_expiry <= 0.0:
        raise ValueError("spot, strike, and time_to_expiry must be strictly positive")

    opt = OptionType(option_type) if isinstance(option_type, str) else option_type
    df_r = math.exp(-rate * time_to_expiry)
    df_q = math.exp(-dividend_yield * time_to_expiry)
    fwd_diff = spot * df_q - strike * df_r

    if opt == OptionType.CALL:
        lower_bound = max(0.0, fwd_diff)
        upper_bound = spot * df_q
    else:
        lower_bound = max(0.0, -fwd_diff)
        upper_bound = strike * df_r

    if market_price < lower_bound - 1e-9 or market_price > upper_bound + 1e-9:
        raise ValueError(
            f"Market price {market_price:.6f} violates no-arbitrage bounds [{lower_bound:.6f}, {upper_bound:.6f}]"
        )
    if market_price <= lower_bound + 1e-12:
        return 1e-5

    vol_low = 1e-5
    vol_high = 5.0
    px_high = price_and_greeks(spot, strike, time_to_expiry, rate, vol_high, opt, dividend_yield).price
    if market_price >= px_high:
        return vol_high

    # Brenner-Subrahmanyam style initial guess
    sigma = max(0.05, min(2.0, math.sqrt(2.0 * math.pi / time_to_expiry) * market_price / spot))
    sigma = max(vol_low, min(vol_high, sigma))

    for _ in range(max_iter):
        res = price_and_greeks(spot, strike, time_to_expiry, rate, sigma, opt, dividend_yield)
        diff = res.price - market_price
        if abs(diff) < tol:
            return sigma

        if diff < 0.0:
            vol_low = max(vol_low, sigma)
        else:
            vol_high = min(vol_high, sigma)

        if res.vega_raw > 1e-10:
            newton = sigma - diff / res.vega_raw
            if vol_low < newton < vol_high:
                sigma = newton
            else:
                sigma = 0.5 * (vol_low + vol_high)
        else:
            sigma = 0.5 * (vol_low + vol_high)

        if abs(vol_high - vol_low) < tol:
            return 0.5 * (vol_low + vol_high)

    return sigma


def generate_option_chain(
    spot: float,
    dte_days: float = 30.0,
    rate: float = 0.045,
    base_vol: float = 0.25,
    num_strikes: int = 9,
    strike_step: float | None = None,
    dividend_yield: float = 0.0,
) -> list[dict[str, Any]]:
    """Generate a symmetric option chain with realistic volatility smile/skew."""
    if spot <= 0.0:
        raise ValueError("spot must be positive")
    T = max(1e-4, dte_days / 365.0)
    if strike_step is None or strike_step <= 0:
        raw_step = spot * 0.025
        if spot < 5:
            strike_step = round(max(0.01, raw_step), 2)
        elif spot < 100:
            strike_step = max(1.0, round(raw_step))
        elif spot < 1000:
            strike_step = max(2.5, round(raw_step / 5.0) * 5.0)
        else:
            strike_step = max(25.0, round(raw_step / 50.0) * 50.0)

    if spot < 5:
        atm = round(spot / strike_step) * strike_step
    else:
        atm = round(spot / strike_step) * strike_step

    half = num_strikes // 2
    chain: list[dict[str, Any]] = []
    for idx in range(-half, half + 1):
        strike = round(max(strike_step, atm + idx * strike_step), 4)
        moneyness = math.log(strike / spot)
        # Equity-style negative skew + convexity smile
        skew_vol = max(0.05, base_vol - 0.18 * moneyness + 0.35 * (moneyness**2))
        call_g = price_and_greeks(spot, strike, T, rate, skew_vol, OptionType.CALL, dividend_yield)
        put_g = price_and_greeks(spot, strike, T, rate, skew_vol, OptionType.PUT, dividend_yield)
        chain.append(
            {
                "strike": strike,
                "iv": round(skew_vol, 4),
                "moneyness_pct": round((strike / spot - 1.0) * 100.0, 2),
                "call": call_g.model_dump(),
                "put": put_g.model_dump(),
            }
        )
    return chain


def aggregate_portfolio_greeks(option_positions: list[dict[str, Any]]) -> dict[str, float]:
    """Aggregate net portfolio Delta, Gamma, Vega, Theta, Rho across option positions."""
    net_delta = 0.0
    net_gamma = 0.0
    net_vega = 0.0
    net_theta = 0.0
    net_rho = 0.0
    dollar_delta = 0.0

    for pos in option_positions:
        qty = float(pos.get("qty", 0.0))
        mult = float(pos.get("contract_multiplier", 100.0))
        scale = qty * mult
        spot = float(pos.get("spot", 0.0))
        strike = float(pos.get("strike", spot or 100.0))
        dte = float(pos.get("dte_days", 30.0))
        rate = float(pos.get("rate", 0.045))
        vol = float(pos.get("volatility", 0.25))
        opt_type = pos.get("option_type", OptionType.CALL)
        div = float(pos.get("dividend_yield", 0.0))

        g = price_and_greeks(spot, strike, max(0.0, dte / 365.0), rate, vol, opt_type, div)
        net_delta += g.delta * scale
        net_gamma += g.gamma * scale
        net_vega += g.vega * scale
        net_theta += g.theta * scale
        net_rho += g.rho * scale
        dollar_delta += g.delta * scale * spot

    return {
        "net_delta": round(net_delta, 4),
        "net_gamma": round(net_gamma, 6),
        "net_vega": round(net_vega, 4),
        "net_theta": round(net_theta, 4),
        "net_rho": round(net_rho, 4),
        "dollar_delta": round(dollar_delta, 2),
    }
