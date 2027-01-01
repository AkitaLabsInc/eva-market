"""Offline tests for the pure-stdlib Black-Scholes engine (bs.py)."""

from __future__ import annotations

import math
from datetime import date, datetime, timezone

import pytest
from conftest import submodule

AS_OF = datetime(2026, 12, 31, 21, 52, 0, tzinfo=timezone.utc)


@pytest.fixture(scope="module")
def bs():
    return submodule("bs")


def test_norm_cdf_and_pdf(bs):
    assert bs.norm_cdf(0.0) == pytest.approx(0.5)
    assert bs.norm_cdf(1.959963984540054) == pytest.approx(0.975, abs=1e-9)
    assert bs.norm_cdf(-1.0) == pytest.approx(1.0 - bs.norm_cdf(1.0))
    assert bs.norm_pdf(0.0) == pytest.approx(0.3989422804014327)
    assert bs.norm_pdf(1.0) == pytest.approx(0.24197072451914337)


def test_reference_call_and_put_values(bs):
    call = bs.bs_greeks("call", 100.0, 100.0, 1.0, 0.05, 0.20)
    put = bs.bs_greeks("put", 100.0, 100.0, 1.0, 0.05, 0.20)
    assert call["price"] == pytest.approx(10.450583572185565, abs=1e-6)
    assert put["price"] == pytest.approx(5.573526022256971, abs=1e-6)
    assert call["delta"] == pytest.approx(0.636830651, abs=1e-6)
    assert put["delta"] == pytest.approx(-0.363169349, abs=1e-6)
    assert call["gamma"] == pytest.approx(0.018762017, abs=1e-6)
    assert call["vega"] == pytest.approx(0.375240347, abs=1e-6)
    assert put["vega"] == pytest.approx(0.375240347, abs=1e-6)
    assert call["theta"] == pytest.approx(-0.0175726, abs=1e-5)
    assert call["rho"] == pytest.approx(0.532325, abs=1e-4)
    assert put["rho"] == pytest.approx(-0.418902, abs=1e-4)
    assert call["intrinsic"] == 0.0
    assert call["time_value"] == pytest.approx(call["price"])


def test_put_call_parity_with_dividend_yield(bs):
    for spot, strike, t, rate, q, sigma in (
        (100.0, 100.0, 1.0, 0.04, 0.0, 0.25),
        (336.63, 335.0, 0.041, 0.0425, 0.005, 0.24),
        (50.0, 60.0, 0.5, 0.03, 0.02, 0.5),
    ):
        call = bs.bs_price("call", spot, strike, t, rate, sigma, q)
        put = bs.bs_price("put", spot, strike, t, rate, sigma, q)
        rhs = spot * math.exp(-q * t) - strike * math.exp(-rate * t)
        assert call - put == pytest.approx(rhs, abs=1e-9)


def test_greeks_match_finite_differences(bs):
    spot, strike, t, rate, q, sigma = 100.0, 105.0, 0.75, 0.04, 0.01, 0.3
    call = bs.bs_greeks("call", spot, strike, t, rate, sigma, q)
    eps = 1e-3
    up = bs.bs_price("call", spot + eps, strike, t, rate, sigma, q)
    down = bs.bs_price("call", spot - eps, strike, t, rate, sigma, q)
    assert call["delta"] == pytest.approx((up - down) / (2 * eps), abs=1e-5)
    assert call["gamma"] == pytest.approx((up - 2 * call["price"] + down) / (eps * eps), abs=1e-3)
    vol_up = bs.bs_price("call", spot, strike, t, rate, sigma + 0.01, q)
    assert call["vega"] == pytest.approx((vol_up - call["price"]) / 1.0, abs=2e-3)
    t_down = bs.bs_price("call", spot, strike, t - 1.0 / 365.0, rate, sigma, q)
    assert call["theta"] == pytest.approx((t_down - call["price"]) / 1.0, abs=2e-3)
    rate_up = bs.bs_price("call", spot, strike, t, rate + 1e-5, sigma, q)
    rate_down = bs.bs_price("call", spot, strike, t, rate - 1e-5, sigma, q)
    assert call["rho"] == pytest.approx((rate_up - rate_down) / (2e-5) * 0.01, abs=2e-3)


@pytest.mark.parametrize("kind", ["call", "put"])
@pytest.mark.parametrize("strike", [90.0, 100.0, 110.0])
@pytest.mark.parametrize("sigma", [0.15, 0.35, 0.8])
@pytest.mark.parametrize("t", [30.0 / 365.0, 0.25, 1.5])
def test_implied_volatility_round_trip(bs, kind, strike, sigma, t):
    price = bs.bs_price(kind, 100.0, strike, t, 0.04, sigma, 0.015)
    if price < 1e-6:
        pytest.skip("price underflows for this very cheap deep-out-of-the-money case")
    solution = bs.implied_volatility(price, kind, 100.0, strike, t, 0.04, 0.015)
    assert solution["converged"] is True
    assert solution["reason"] is None
    assert solution["iv"] == pytest.approx(sigma, abs=1e-5)
    assert solution["method"] in ("newton", "bisection")
    assert solution["iterations"] >= 1


@pytest.mark.parametrize("kind", ["call", "put"])
@pytest.mark.parametrize("strike", [95.0, 100.0, 105.0])
@pytest.mark.parametrize("sigma", [0.15, 0.5])
def test_implied_volatility_round_trip_one_week(bs, kind, strike, sigma):
    t = 7.0 / 365.0
    price = bs.bs_price(kind, 100.0, strike, t, 0.04, sigma, 0.0)
    if price < 1e-7:
        pytest.skip("price underflows at one week for this strike/vol")
    solution = bs.implied_volatility(price, kind, 100.0, strike, t, 0.04, 0.0)
    assert solution["converged"] is True
    assert solution["iv"] == pytest.approx(sigma, abs=1e-4)


def test_implied_volatility_failures_are_honest(bs):
    expired = bs.implied_volatility(5.0, "call", 100.0, 100.0, 0.0, 0.04)
    assert expired["iv"] is None
    assert expired["converged"] is False
    assert expired["reason"] == "expired_or_zero_time"

    below = bs.implied_volatility(1.0, "call", 100.0, 50.0, 0.5, 0.04)
    assert below["iv"] is None
    assert below["reason"] in ("below_no_arbitrage_bound", "below_solver_range")

    above = bs.implied_volatility(150.0, "call", 100.0, 100.0, 0.5, 0.04)
    assert above["iv"] is None
    assert above["reason"] == "above_no_arbitrage_bound"

    zero = bs.implied_volatility(0.0, "put", 100.0, 100.0, 0.5, 0.04)
    assert zero["iv"] is None
    assert zero["reason"] == "price_not_positive"

    too_high_vol = bs.implied_volatility(99.5, "call", 100.0, 50.0, 0.5, 0.04)
    assert too_high_vol["iv"] is None
    assert too_high_vol["reason"] in ("above_solver_range", "above_no_arbitrage_bound")


def test_expiry_and_zero_vol_edges(bs):
    assert bs.bs_price("call", 100.0, 95.0, 0.0, 0.04, 0.3) == 5.0
    assert bs.bs_price("put", 100.0, 105.0, 0.0, 0.04, 0.3) == 5.0
    at_expiry = bs.bs_greeks("call", 100.0, 95.0, 0.0, 0.04, 0.3)
    assert at_expiry["price"] == 5.0
    assert at_expiry["delta"] == 1.0
    assert at_expiry["gamma"] == 0.0
    assert at_expiry["theta"] == 0.0
    zero_vol = bs.bs_greeks("call", 100.0, 95.0, 0.5, 0.04, 0.0)
    assert zero_vol["price"] == pytest.approx(100.0 - 95.0 * math.exp(-0.04 * 0.5), abs=1e-9)
    assert zero_vol["delta"] == pytest.approx(math.exp(0.0), abs=1e-9)
    assert zero_vol["gamma"] == 0.0


def test_invalid_inputs_raise_value_error(bs):
    with pytest.raises(ValueError):
        bs.bs_price("straddle", 100.0, 100.0, 1.0, 0.04, 0.2)
    with pytest.raises(ValueError):
        bs.bs_price("call", 0.0, 100.0, 1.0, 0.04, 0.2)
    with pytest.raises(ValueError):
        bs.bs_price("call", 100.0, 100.0, -0.1, 0.04, 0.2)
    with pytest.raises(ValueError):
        bs.bs_greeks("put", 100.0, 100.0, 1.0, 0.04, -0.2)
    with pytest.raises(ValueError):
        bs.implied_volatility(float("nan"), "call", 100.0, 100.0, 1.0, 0.04)


def test_year_fraction_and_settlement(bs):
    t = bs.year_fraction(AS_OF, date(2027, 1, 15), new_york=True)
    expected = (datetime(2027, 1, 15, 21, 0, tzinfo=timezone.utc) - AS_OF).total_seconds() / bs.SECONDS_PER_YEAR
    assert t == pytest.approx(expected, abs=2.0 / 365.0)  # 20:00/21:00 UTC depending on tzdata
    assert 0.039 <= t <= 0.042
    assert bs.year_fraction(AS_OF, date(2026, 12, 31), new_york=True) == 0.0
    assert bs.year_fraction(AS_OF, date(2020, 1, 1), new_york=True) == 0.0
    # Deribit settlement is 08:00 UTC.
    deribit_t = bs.year_fraction(AS_OF, date(2027, 1, 8), hour_utc=8)
    expected_d = (datetime(2027, 1, 8, 8, 0, tzinfo=timezone.utc) - AS_OF).total_seconds() / bs.SECONDS_PER_YEAR
    assert deribit_t == pytest.approx(expected_d, abs=1e-12)


def test_intrinsic_value(bs):
    assert bs.intrinsic_value("call", 110.0, 100.0) == 10.0
    assert bs.intrinsic_value("call", 90.0, 100.0) == 0.0
    assert bs.intrinsic_value("put", 90.0, 100.0) == 10.0
    assert bs.intrinsic_value("put", 110.0, 100.0) == 0.0
