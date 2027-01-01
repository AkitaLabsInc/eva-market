"""Pure-stdlib Black-Scholes engine: European price, greeks, implied volatility.

Conventions used everywhere in Options Lab (they match Cboe's delayed-quote greeks):

- ``time`` is in years; ``365`` days per year.
- ``iv`` / ``volatility`` is an annualised decimal fraction (``0.25`` = 25%).
- ``delta`` and ``gamma`` are per 1.00 change in the underlying price.
- ``theta`` is per calendar day (negative for a long option).
- ``vega`` is per 1 percentage point (1.00%) of volatility.
- ``rho`` is per 1 percentage point (1.00%) of the risk-free rate.
- Dividends are a continuous yield ``q``; rates are continuously compounded.

No numpy, scipy or third-party imports — ``math`` only, so it runs on NetBSD,
FreeBSD, Linux and anywhere Python 3.11+ does.
"""

from __future__ import annotations

import math
from datetime import date, datetime, time, timezone

SECONDS_PER_YEAR = 365.0 * 24.0 * 60.0 * 60.0
DEFAULT_MAX_VOLATILITY = 5.0
MIN_VOLATILITY = 1e-8

try:  # pragma: no cover - depends on the host having tzdata
    from zoneinfo import ZoneInfo

    _NEW_YORK = ZoneInfo("America/New_York")
except Exception:  # noqa: BLE001 - fall back to a fixed UTC settlement hour
    _NEW_YORK = None


def norm_cdf(x: float) -> float:
    """Standard normal cumulative distribution function."""
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def norm_pdf(x: float) -> float:
    """Standard normal probability density function."""
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


def _check_type(option_type: str) -> str:
    kind = str(option_type or "").strip().lower()
    if kind not in ("call", "put"):
        raise ValueError("option_type must be 'call' or 'put'")
    return kind


def _check_finite(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} must be a finite number")
    return number


def settlement_datetime(expiry: date, *, hour_utc: int = 21, new_york: bool = False) -> datetime:
    """The moment an option expires, as an aware UTC datetime.

    US equity/index options stop trading at 16:00 New York time; when the host
    has tzdata we use America/New_York so DST is right, otherwise 21:00 UTC.
    Deribit options expire at 08:00 UTC on the expiry date.
    """
    if new_york and _NEW_YORK is not None:
        try:
            return datetime.combine(expiry, time(16, 0), tzinfo=_NEW_YORK).astimezone(timezone.utc)
        except Exception:  # noqa: BLE001 - invalid local time or missing tz
            pass
    return datetime.combine(expiry, time(hour_utc, 0), tzinfo=timezone.utc)


def year_fraction(
    as_of: datetime,
    expiry: date,
    *,
    hour_utc: int = 21,
    new_york: bool = False,
) -> float:
    """Years from *as_of* (aware datetime) until the option's settlement moment.

    Returns 0.0 once the settlement moment has passed (never negative) and for
    a zero-day expiry on its expiry date after the close.
    """
    if as_of.tzinfo is None:
        as_of = as_of.replace(tzinfo=timezone.utc)
    settles = settlement_datetime(expiry, hour_utc=hour_utc, new_york=new_york)
    seconds = (settles - as_of).total_seconds()
    return max(seconds, 0.0) / SECONDS_PER_YEAR


def intrinsic_value(option_type: str, spot: float, strike: float) -> float:
    """Spot intrinsic value: max(S-K, 0) for a call, max(K-S, 0) for a put."""
    kind = _check_type(option_type)
    spot = _check_finite(spot, "spot")
    strike = _check_finite(strike, "strike")
    return max(spot - strike, 0.0) if kind == "call" else max(strike - spot, 0.0)


def _forward_intrinsic(kind: str, spot: float, strike: float, t: float, rate: float, q: float) -> float:
    """Discounted intrinsic value (the European lower bound at zero vol)."""
    if t <= 0.0:
        return intrinsic_value(kind, spot, strike)
    fwd_s = spot * math.exp(-q * t)
    fwd_k = strike * math.exp(-rate * t)
    return max(fwd_s - fwd_k, 0.0) if kind == "call" else max(fwd_k - fwd_s, 0.0)


def bs_price(
    option_type: str,
    spot: float,
    strike: float,
    time_to_expiry: float,
    rate: float,
    volatility: float,
    dividend_yield: float = 0.0,
) -> float:
    """European Black-Scholes price for one unit of underlying (per share)."""
    kind = _check_type(option_type)
    spot = _check_finite(spot, "spot")
    strike = _check_finite(strike, "strike")
    t = _check_finite(time_to_expiry, "time_to_expiry")
    r = _check_finite(rate, "rate")
    q = _check_finite(dividend_yield, "dividend_yield")
    sigma = _check_finite(volatility, "volatility")
    if spot <= 0.0 or strike <= 0.0:
        raise ValueError("spot and strike must be positive")
    if t < 0.0:
        raise ValueError("time_to_expiry must not be negative")
    if sigma < 0.0:
        raise ValueError("volatility must not be negative")
    if t == 0.0:
        return intrinsic_value(kind, spot, strike)
    if sigma <= MIN_VOLATILITY:
        return _forward_intrinsic(kind, spot, strike, t, r, q)
    sqrt_t = math.sqrt(t)
    d1 = (math.log(spot / strike) + (r - q + 0.5 * sigma * sigma) * t) / (sigma * sqrt_t)
    d2 = d1 - sigma * sqrt_t
    disc_s = spot * math.exp(-q * t)
    disc_k = strike * math.exp(-r * t)
    if kind == "call":
        return disc_s * norm_cdf(d1) - disc_k * norm_cdf(d2)
    return disc_k * norm_cdf(-d2) - disc_s * norm_cdf(-d1)


def bs_greeks(
    option_type: str,
    spot: float,
    strike: float,
    time_to_expiry: float,
    rate: float,
    volatility: float,
    dividend_yield: float = 0.0,
) -> dict[str, float | None]:
    """Black-Scholes price and greeks in the plugin's documented units."""
    kind = _check_type(option_type)
    spot = _check_finite(spot, "spot")
    strike = _check_finite(strike, "strike")
    t = _check_finite(time_to_expiry, "time_to_expiry")
    r = _check_finite(rate, "rate")
    q = _check_finite(dividend_yield, "dividend_yield")
    sigma = _check_finite(volatility, "volatility")
    if spot <= 0.0 or strike <= 0.0:
        raise ValueError("spot and strike must be positive")
    if t < 0.0:
        raise ValueError("time_to_expiry must not be negative")
    if sigma < 0.0:
        raise ValueError("volatility must not be negative")

    intrinsic = intrinsic_value(kind, spot, strike)
    if t == 0.0 or sigma <= MIN_VOLATILITY:
        price = bs_price(kind, spot, strike, t, r, sigma, q)
        if t == 0.0:
            if kind == "call":
                delta = 1.0 if spot > strike else 0.0
            else:
                delta = -1.0 if spot < strike else 0.0
            gamma = theta = vega = rho = 0.0
        else:
            # Zero-vol limit: discounted intrinsic, step delta, no convexity.
            disc_s = spot * math.exp(-q * t)
            disc_k = strike * math.exp(-r * t)
            itm = disc_s > disc_k if kind == "call" else disc_k > disc_s
            if kind == "call":
                delta = math.exp(-q * t) if itm else (0.5 * math.exp(-q * t) if abs(disc_s - disc_k) < 1e-12 else 0.0)
                rho = strike * t * math.exp(-r * t) / 100.0 if itm else 0.0
            else:
                delta = -math.exp(-q * t) if itm else (-0.5 * math.exp(-q * t) if abs(disc_s - disc_k) < 1e-12 else 0.0)
                rho = -strike * t * math.exp(-r * t) / 100.0 if itm else 0.0
            gamma = 0.0
            theta = 0.0
            vega = 0.0
        return {
            "price": price,
            "delta": delta,
            "gamma": gamma,
            "theta": theta,
            "vega": vega,
            "rho": rho,
            "d1": None,
            "d2": None,
            "intrinsic": intrinsic,
            "time_value": max(price - intrinsic, 0.0),
        }

    sqrt_t = math.sqrt(t)
    d1 = (math.log(spot / strike) + (r - q + 0.5 * sigma * sigma) * t) / (sigma * sqrt_t)
    d2 = d1 - sigma * sqrt_t
    disc_s = spot * math.exp(-q * t)
    disc_k = strike * math.exp(-r * t)
    pdf_d1 = norm_pdf(d1)

    if kind == "call":
        price = disc_s * norm_cdf(d1) - disc_k * norm_cdf(d2)
        delta = math.exp(-q * t) * norm_cdf(d1)
        theta_annual = (
            -disc_s * pdf_d1 * sigma / (2.0 * sqrt_t)
            - r * disc_k * norm_cdf(d2)
            + q * disc_s * norm_cdf(d1)
        )
        rho_annual = strike * t * math.exp(-r * t) * norm_cdf(d2)
    else:
        price = disc_k * norm_cdf(-d2) - disc_s * norm_cdf(-d1)
        delta = math.exp(-q * t) * (norm_cdf(d1) - 1.0)
        theta_annual = (
            -disc_s * pdf_d1 * sigma / (2.0 * sqrt_t)
            + r * disc_k * norm_cdf(-d2)
            - q * disc_s * norm_cdf(-d1)
        )
        rho_annual = -strike * t * math.exp(-r * t) * norm_cdf(-d2)

    gamma = math.exp(-q * t) * pdf_d1 / (spot * sigma * sqrt_t)
    vega_one = disc_s * pdf_d1 * sqrt_t  # per 1.00 of volatility

    return {
        "price": price,
        "delta": delta,
        "gamma": gamma,
        "theta": theta_annual / 365.0,
        "vega": vega_one / 100.0,
        "rho": rho_annual / 100.0,
        "d1": d1,
        "d2": d2,
        "intrinsic": intrinsic,
        "time_value": max(price - intrinsic, 0.0),
    }


def implied_volatility(
    price: float,
    option_type: str,
    spot: float,
    strike: float,
    time_to_expiry: float,
    rate: float,
    dividend_yield: float = 0.0,
    *,
    max_volatility: float = DEFAULT_MAX_VOLATILITY,
    tolerance: float = 1e-12,
    max_iterations: int = 100,
) -> dict[str, object]:
    """Solve Black-Scholes implied volatility for a European option price.

    Returns ``{iv, converged, iterations, method, reason, price}``. ``iv`` is
    None and ``reason`` explains why when the price is outside no-arbitrage
    bounds, the time to expiry is zero, or the solver cannot bracket a root
    within ``[MIN_VOLATILITY, max_volatility]``.
    """
    kind = _check_type(option_type)
    price = _check_finite(price, "price")
    spot = _check_finite(spot, "spot")
    strike = _check_finite(strike, "strike")
    t = _check_finite(time_to_expiry, "time_to_expiry")
    r = _check_finite(rate, "rate")
    q = _check_finite(dividend_yield, "dividend_yield")
    max_vol = _check_finite(max_volatility, "max_volatility")
    if spot <= 0.0 or strike <= 0.0:
        raise ValueError("spot and strike must be positive")
    if max_vol <= 0.0:
        raise ValueError("max_volatility must be positive")

    def result(iv, converged, iterations, method, reason):
        return {
            "iv": iv,
            "converged": converged,
            "iterations": iterations,
            "method": method,
            "reason": reason,
            "price": price,
        }

    if t <= 0.0:
        return result(None, False, 0, None, "expired_or_zero_time")
    if price <= 0.0:
        return result(None, False, 0, None, "price_not_positive")

    disc_s = spot * math.exp(-q * t)
    disc_k = strike * math.exp(-r * t)
    lower = max(disc_s - disc_k, 0.0) if kind == "call" else max(disc_k - disc_s, 0.0)
    upper = disc_s if kind == "call" else disc_k
    scale = max(1.0, abs(price))
    if price < lower - 1e-8 * scale:
        return result(None, False, 0, None, "below_no_arbitrage_bound")
    if price > upper + 1e-8 * scale:
        return result(None, False, 0, None, "above_no_arbitrage_bound")
    # Convergence is measured against the option price itself (not max(1, price)),
    # so deep in-the-money options with tiny time value are not declared solved at
    # the initial guess; the floor keeps very cheap options solvable too.
    price_scale = max(abs(price), 1e-8)
    price_tol = tolerance * price_scale

    def model(sigma: float) -> float:
        return bs_price(kind, spot, strike, t, r, sigma, q)

    lo = MIN_VOLATILITY
    hi = max_vol
    f_lo = model(lo) - price
    f_hi = model(hi) - price
    if f_lo > price_tol:
        return result(None, False, 0, None, "below_no_arbitrage_bound")
    if f_hi < -price_tol:
        return result(None, False, 0, None, "above_solver_range")

    sigma = min(max(0.3, lo), hi)
    method = "bisection"
    iterations = 0
    converged = False
    for iterations in range(1, max_iterations + 1):
        model_price = model(sigma)
        diff = model_price - price
        if abs(diff) <= price_tol:
            converged = True
            break
        if diff > 0.0:
            hi = sigma
        else:
            lo = sigma
        if hi - lo <= 1e-12:
            # The root is pinned down to ~1e-12 in volatility; any remaining price
            # difference is floating-point noise at this point.
            converged = abs(diff) <= max(price_tol, 1e-9 * price_scale)
            break
        # vega per 1.00 of volatility, from the analytic greeks
        greeks = bs_greeks(kind, spot, strike, t, r, sigma, q)
        vega_one = greeks["vega"] * 100.0 if greeks["vega"] is not None else 0.0
        candidate = None
        if vega_one > 1e-12:
            candidate = sigma - diff / vega_one
        if candidate is not None and lo < candidate < hi:
            sigma = candidate
            method = "newton"
        else:
            sigma = 0.5 * (lo + hi)
            method = "bisection"
    return result(sigma, converged, iterations, method, None if converged else "no_convergence")
