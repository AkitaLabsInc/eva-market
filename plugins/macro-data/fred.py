"""FRED (Federal Reserve Bank of St. Louis) API helpers: catalog, URLs, parsing, errors.

All requests go to ``https://api.stlouisfed.org/fred`` and need a free API key, read
from the profile secret ``EVA_FINANCE_FRED_API_KEY``. The key travels only in the query
string built here; every message that leaves this module is scrubbed of it.

Documented endpoints used:

- ``GET /fred/series/observations`` — observations for one series, with optional
  ``observation_start``/``observation_end``, ``frequency``, ``aggregation_method``,
  ``sort_order`` and ``limit``.
- ``GET /fred/series/search`` — series search by text.

Missing observations arrive from FRED as ``"."``; they are preserved as ``null`` so a
list of observations mirrors the published series (rates such as DGS10 have no value on
market holidays).
"""

from __future__ import annotations

import json
import math
import re
from typing import Any
from urllib.parse import urlencode

FRED_SOURCE = "fred"
FRED_SOURCE_NAME = "Federal Reserve Bank of St. Louis (FRED)"
FRED_BASE = "https://api.stlouisfed.org/fred"
FRED_KEY_ENV = "EVA_FINANCE_FRED_API_KEY"
FRED_KEY_URL = "https://fred.stlouisfed.org/docs/api/api_key.html"

# Friendly names (normalised via _normalise) and metadata for the commonly used series.
SERIES_CATALOG: dict[str, dict[str, Any]] = {
    "DFF": {
        "name": "Effective Federal Funds Rate",
        "units": "percent",
        "frequency": "daily",
        "kind": "rate",
        "friendly": "fed_funds",
        "aliases": {
            "fed_funds", "federal_funds", "fed_funds_rate", "effective_fed_funds_rate",
            "policy_rate", "interest_rate",
        },
    },
    "DGS10": {
        "name": "Market Yield on U.S. Treasury Securities at 10-Year Constant Maturity",
        "units": "percent",
        "frequency": "daily",
        "kind": "rate",
        "friendly": "10y_treasury",
        "aliases": {
            "10y", "10_y", "10yr", "10_year", "10y_treasury", "10_year_treasury",
            "treasury_10y", "ust_10y", "ten_year", "ten_year_treasury",
        },
    },
    "CPIAUCSL": {
        "name": "Consumer Price Index for All Urban Consumers: All Items",
        "units": "index (1982-1984=100)",
        "frequency": "monthly",
        "kind": "index",
        "friendly": "cpi",
        "aliases": {
            "cpi", "inflation", "cpi_all_items", "headline_cpi", "consumer_price_index",
        },
    },
    "PCEPILFE": {
        "name": "Core PCE Price Index (PCE excluding food and energy)",
        "units": "index",
        "frequency": "monthly",
        "kind": "index",
        "friendly": "core_pce",
        "aliases": {
            "core_pce", "pce", "pce_core", "core_pce_price_index", "core_inflation",
        },
    },
    "UNRATE": {
        "name": "Unemployment Rate",
        "units": "percent",
        "frequency": "monthly",
        "kind": "rate",
        "friendly": "unemployment",
        "aliases": {"unemployment", "unemployment_rate", "jobless_rate", "u3"},
    },
    "PAYEMS": {
        "name": "All Employees, Total Nonfarm",
        "units": "thousands of persons",
        "frequency": "monthly",
        "kind": "level",
        "friendly": "payrolls",
        "aliases": {
            "payrolls", "nonfarm_payrolls", "nonfarm", "total_nonfarm_payrolls", "jobs",
        },
    },
    "ICSA": {
        "name": "Initial Claims",
        "units": "persons (weekly)",
        "frequency": "weekly",
        "kind": "flow",
        "friendly": "claims",
        "aliases": {
            "claims", "initial_claims", "jobless_claims", "unemployment_claims",
        },
    },
    "GDPC1": {
        "name": "Real Gross Domestic Product",
        "units": "billions of chained dollars (SAAR)",
        "frequency": "quarterly",
        "kind": "index",
        "friendly": "real_gdp",
        "aliases": {"gdp", "real_gdp", "real_gross_domestic_product"},
    },
}

FRIENDLY_NAMES: dict[str, str] = {}
for _sid, _meta in SERIES_CATALOG.items():
    FRIENDLY_NAMES[_sid.lower()] = _sid
    for _alias in _meta["aliases"]:
        FRIENDLY_NAMES[_alias] = _sid

FREQUENCY_ALIASES = {
    "d": "d", "daily": "d", "day": "d",
    "w": "w", "weekly": "w", "week": "w",
    "m": "m", "monthly": "m", "month": "m",
    "q": "q", "quarterly": "q", "quarter": "q",
    "sa": "sa", "semiannual": "sa", "semi_annual": "sa", "half_year": "sa",
    "a": "a", "annual": "a", "annually": "a", "yearly": "a", "year": "a",
}
AGGREGATION_METHODS = ("avg", "sum", "eop")
_SERIES_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_]{0,31}")
_ALIAS_SEPARATORS = re.compile(r"[^a-z0-9]+")


class FredParseError(ValueError):
    """A FRED response that was not in the documented shape."""


def _normalise(value: str) -> str:
    return _ALIAS_SEPARATORS.sub("_", str(value or "").strip().lower()).strip("_")


def resolve_series(value: str) -> tuple[str, dict[str, Any] | None]:
    """Resolve a FRED series ID or friendly name to ``(series_id, catalog_meta)``.

    Known friendly names map to their series; any other token that looks like a FRED
    series ID is accepted as-is (metadata then comes back null). Raises ``ValueError``
    for empty or malformed input.
    """
    raw = " ".join(str(value or "").split())
    if not raw:
        raise ValueError(
            "series is required: a FRED series ID (e.g. UNRATE, DGS10, T10Y2Y) or a friendly "
            "name (cpi, core_pce, unemployment, payrolls, claims, fed_funds, 10y_treasury, real_gdp)"
        )
    if len(raw) > 64:
        raise ValueError("series must be at most 64 characters")
    exact = SERIES_CATALOG.get(raw.upper())
    if exact is not None:
        return raw.upper(), exact
    normalised = _normalise(raw)
    if normalised in FRIENDLY_NAMES:
        series_id = FRIENDLY_NAMES[normalised]
        return series_id, SERIES_CATALOG[series_id]
    if not _SERIES_ID_RE.fullmatch(raw):
        raise ValueError(
            f"Unknown series {raw!r}: use a FRED series ID (letters/digits/underscore, e.g. "
            "UNRATE) or a friendly name such as cpi, core_pce, unemployment, payrolls, claims, "
            "fed_funds, 10y_treasury, real_gdp. Use macro_series_search to find a series ID."
        )
    return raw.upper(), None


def normalize_frequency(value: str | None) -> str | None:
    if value is None:
        return None
    text = _normalise(value)
    if not text:
        return None
    if text not in FREQUENCY_ALIASES:
        raise ValueError(
            f"Unknown frequency {value!r}: use d/w/m/q/sa/a or daily, weekly, monthly, "
            "quarterly, semiannual, annual"
        )
    return FREQUENCY_ALIASES[text]


def normalize_aggregation(value: str | None) -> str | None:
    if value is None:
        return None
    text = str(value).strip().lower()
    if not text:
        return None
    if text not in AGGREGATION_METHODS:
        raise ValueError("aggregation must be one of avg, sum or eop")
    return text


def default_aggregation(meta: dict[str, Any] | None) -> str:
    """Aggregation used when a frequency is requested without an explicit method."""
    kind = (meta or {}).get("kind")
    if kind == "rate":
        return "avg"
    if kind == "flow":
        return "sum"
    return "eop"


def observations_url(
    series_id: str,
    api_key: str,
    *,
    start: str | None = None,
    end: str | None = None,
    frequency: str | None = None,
    aggregation: str | None = None,
    limit: int | None = None,
    sort_order: str = "asc",
) -> str:
    params: dict[str, Any] = {
        "series_id": series_id,
        "api_key": api_key,
        "file_type": "json",
        "sort_order": sort_order,
    }
    if start:
        params["observation_start"] = start
    if end:
        params["observation_end"] = end
    if frequency:
        params["frequency"] = frequency
        if aggregation:
            params["aggregation_method"] = aggregation
    if limit is not None:
        params["limit"] = int(limit)
    return f"{FRED_BASE}/series/observations?{urlencode(params)}"


def search_url(query: str, api_key: str, *, limit: int = 10) -> str:
    params = {
        "search_text": query,
        "api_key": api_key,
        "file_type": "json",
        "limit": int(limit),
        "order_by": "search_rank",
        "sort_order": "desc",
    }
    return f"{FRED_BASE}/series/search?{urlencode(params)}"


def parse_value(raw: Any) -> float | None:
    """FRED observation value: ``"."`` (or empty) is a missing value -> None."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        number = float(raw)
    else:
        text = str(raw).strip()
        if not text or text == ".":
            return None
        try:
            number = float(text)
        except (TypeError, ValueError):
            return None
    return number if math.isfinite(number) else None


def parse_observations(payload: Any) -> dict[str, Any]:
    """Extract ``observations`` from a FRED series/observations answer."""
    if not isinstance(payload, dict):
        raise FredParseError("FRED returned an unexpected response shape")
    raw_list = payload.get("observations")
    if not isinstance(raw_list, list):
        raise FredParseError("FRED response did not include an observations list")
    observations: list[dict[str, Any]] = []
    missing = 0
    for item in raw_list:
        if not isinstance(item, dict):
            continue
        day = item.get("date")
        if not isinstance(day, str) or len(day) < 10:
            continue
        value = parse_value(item.get("value"))
        if value is None:
            missing += 1
        observations.append({"date": day[:10], "value": value})
    return {
        "observations": observations,
        "missing_values": missing,
        "observation_start": payload.get("observation_start"),
        "observation_end": payload.get("observation_end"),
    }


def parse_search(payload: Any) -> tuple[list[dict[str, Any]], int]:
    """Extract trimmed series rows and the total match count from a FRED search answer."""
    if not isinstance(payload, dict):
        raise FredParseError("FRED returned an unexpected response shape")
    items = payload.get("seriess")
    if not isinstance(items, list):
        raise FredParseError("FRED response did not include a seriess list")
    results: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        results.append(
            {
                "series_id": str(item.get("id")),
                "title": item.get("title"),
                "units": item.get("units"),
                "frequency": item.get("frequency"),
                "seasonal_adjustment": item.get("seasonal_adjustment"),
                "observation_start": item.get("observation_start"),
                "observation_end": item.get("observation_end"),
                "last_updated": item.get("last_updated"),
                "popularity": item.get("popularity"),
            }
        )
    try:
        total = int(payload.get("count") or 0)
    except (TypeError, ValueError):
        total = len(results)
    return results, total


def scrub_secret(text: str, secret: str = "") -> str:
    """Remove an API key (and any ``api_key=`` query value) from a message.

    Literal replacement only happens for secrets long enough not to collide with ordinary
    words (real FRED keys are 32 hex characters); the ``api_key=`` query scrub always runs.
    """
    out = str(text or "")
    if secret and len(secret) >= 6:
        out = out.replace(secret, "[REDACTED]")
    return re.sub(r"(api_key=)[^&\s\"']+", r"\1[REDACTED]", out)


def describe_error(status: int, body: str, api_key: str = "") -> tuple[str, str]:
    """Map a non-2xx FRED answer to ``(reason, message)`` with the key scrubbed."""
    detail = ""
    try:
        payload = json.loads(body)
        if isinstance(payload, dict):
            detail = str(payload.get("error_message") or "")
    except (TypeError, ValueError):
        detail = ""
    detail = scrub_secret(" ".join(detail.split()), api_key)[:280]
    lowered = detail.lower()
    if "api_key is not set" in lowered or "api key is not set" in lowered:
        return (
            "missing_api_key",
            "FRED API key is not configured. Set EVA_FINANCE_FRED_API_KEY in the profile .env "
            f"(free key: {FRED_KEY_URL}).",
        )
    if "api_key" in lowered and ("invalid" in lowered or "not valid" in lowered or "bad" in lowered):
        return (
            "invalid_api_key",
            "FRED rejected EVA_FINANCE_FRED_API_KEY (invalid or expired key). Check the key in "
            "the profile .env.",
        )
    if status == 429:
        return (
            "rate_limited",
            "FRED rate limit reached (HTTP 429). Wait a moment before retrying.",
        )
    if "series does not exist" in lowered or "does not exist" in lowered:
        return ("unknown_series", f"FRED has no such series{f': {detail}' if detail else '.'}")
    if status in (401, 403):
        return ("auth", f"FRED refused the request (HTTP {status}){': ' + detail if detail else '.'}")
    if status >= 500:
        return (
            "unavailable",
            f"FRED is temporarily unavailable (HTTP {status}){': ' + detail if detail else '.'}",
        )
    if detail:
        return ("unavailable", f"FRED request failed (HTTP {status}): {detail}")
    return ("unavailable", f"FRED request failed (HTTP {status}).")
