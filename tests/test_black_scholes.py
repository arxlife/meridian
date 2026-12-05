"""Tests for generalized Black-Scholes-Merton pricing, Greeks, IV solver, and option chains."""

from __future__ import annotations

import math
import pytest

from meridian.models import OptionType
from meridian.quant.black_scholes import (
    aggregate_portfolio_greeks,
    generate_option_chain,
    implied_volatility,
    price_and_greeks,
)


def test_call_and_put_put_call_parity():
    S = 100.0
    K = 105.0
    T = 0.5
    r = 0.05
    q = 0.015
    vol = 0.28

    call = price_and_greeks(S, K, T, r, vol, OptionType.CALL, dividend_yield=q)
    put = price_and_greeks(S, K, T, r, vol, OptionType.PUT, dividend_yield=q)

    lhs = call.price - put.price
    rhs = S * math.exp(-q * T) - K * math.exp(-r * T)
    assert lhs == pytest.approx(rhs, abs=1e-9)
    assert call.delta - put.delta == pytest.approx(math.exp(-q * T), abs=1e-9)
    assert call.gamma == pytest.approx(put.gamma, abs=1e-9)
    assert call.vega_raw == pytest.approx(put.vega_raw, abs=1e-9)


def test_greeks_match_finite_differences():
    S, K, T, r, q, vol = 150.0, 145.0, 45.0 / 365.0, 0.045, 0.01, 0.30
    res = price_and_greeks(S, K, T, r, vol, OptionType.CALL, dividend_yield=q)

    eps_s = 1e-3
    up_s = price_and_greeks(S + eps_s, K, T, r, vol, OptionType.CALL, q)
    dn_s = price_and_greeks(S - eps_s, K, T, r, vol, OptionType.CALL, q)
    fd_delta = (up_s.price - dn_s.price) / (2.0 * eps_s)
    fd_gamma = (up_s.delta - dn_s.delta) / (2.0 * eps_s)
    assert res.delta == pytest.approx(fd_delta, rel=1e-4)
    assert res.gamma == pytest.approx(fd_gamma, rel=1e-4)

    eps_v = 1e-4
    up_v = price_and_greeks(S, K, T, r, vol + eps_v, OptionType.CALL, q)
    dn_v = price_and_greeks(S, K, T, r, vol - eps_v, OptionType.CALL, q)
    fd_vega_raw = (up_v.price - dn_v.price) / (2.0 * eps_v)
    assert res.vega_raw == pytest.approx(fd_vega_raw, rel=1e-4)
    assert res.vanna == pytest.approx((up_v.delta - dn_v.delta) / (2.0 * eps_v), rel=1e-3)
    assert res.volga == pytest.approx((up_v.vega_raw - dn_v.vega_raw) / (2.0 * eps_v), rel=1e-3)

    eps_r = 1e-4
    up_r = price_and_greeks(S, K, T, r + eps_r, vol, OptionType.CALL, q)
    dn_r = price_and_greeks(S, K, T, r - eps_r, vol, OptionType.CALL, q)
    fd_rho_raw = (up_r.price - dn_r.price) / (2.0 * eps_r)
    assert res.rho_raw == pytest.approx(fd_rho_raw, rel=1e-4)

    eps_t = 1e-5
    up_t = price_and_greeks(S, K, T + eps_t, r, vol, OptionType.CALL, q)
    dn_t = price_and_greeks(S, K, T - eps_t, r, vol, OptionType.CALL, q)
    fd_theta_annual = -(up_t.price - dn_t.price) / (2.0 * eps_t)
    assert res.theta_annual == pytest.approx(fd_theta_annual, rel=1e-3)


def test_implied_volatility_round_trip_and_arbitrage_error():
    S, K, T, r, q, true_vol = 210.0, 220.0, 60.0 / 365.0, 0.04, 0.0, 0.37
    for opt_type in (OptionType.CALL, OptionType.PUT):
        px = price_and_greeks(S, K, T, r, true_vol, opt_type, q).price
        solved = implied_volatility(px, S, K, T, r, opt_type, q)
        assert solved == pytest.approx(true_vol, abs=1e-6)

    # Below intrinsic arbitrage bound -> ValueError
    with pytest.raises(ValueError, match="no-arbitrage"):
        implied_volatility(1.0, spot=120.0, strike=100.0, time_to_expiry=0.25, rate=0.05, option_type=OptionType.CALL)


def test_expiration_edge_case():
    itm_call = price_and_greeks(110.0, 100.0, 0.0, 0.05, 0.25, OptionType.CALL)
    assert itm_call.price == pytest.approx(10.0)
    assert itm_call.delta == pytest.approx(1.0)
    assert itm_call.gamma == 0.0

    otm_put = price_and_greeks(110.0, 100.0, 0.0, 0.05, 0.25, OptionType.PUT)
    assert otm_put.price == pytest.approx(0.0)
    assert otm_put.delta == pytest.approx(0.0)


def test_option_chain_and_portfolio_aggregation():
    chain = generate_option_chain(spot=500.0, dte_days=30.0, rate=0.045, base_vol=0.22, num_strikes=9)
    assert len(chain) == 9
    # Verify negative equity skew: lower strike IV > ATM IV
    assert chain[0]["iv"] > chain[4]["iv"]

    agg = aggregate_portfolio_greeks(
        [
            {"spot": 500.0, "strike": 500.0, "dte_days": 30.0, "volatility": 0.22, "qty": 2, "option_type": "call"},
            {"spot": 500.0, "strike": 500.0, "dte_days": 30.0, "volatility": 0.22, "qty": -2, "option_type": "put"},
        ]
    )
    # Synthetic long forward: 2 calls - 2 puts ~= 200 delta, ~0 gamma
    assert agg["net_delta"] == pytest.approx(200.0, abs=2.0)
    assert abs(agg["net_gamma"]) < 1e-4
