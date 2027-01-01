"""Nasdaq calendar endpoints: browser-like request headers and response parsers.

Endpoints (public JSON used by nasdaq.com's market-activity pages):

- ``https://api.nasdaq.com/api/calendar/earnings?date=YYYY-MM-DD``
- ``https://api.nasdaq.com/api/calendar/dividends?date=YYYY-MM-DD``
- ``https://api.nasdaq.com/api/quote/<SYMBOL>/dividends?assetclass=stocks`` (latest
  published yield for one symbol; the calendar endpoint itself carries no yield field)

Every request carries browser-like headers (the API resets or stalls bare clients); the
plugin's disclosure names the host and the header behaviour. Stdlib only.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any
from urllib.parse import quote

NASDAQ_EARNINGS_URL = "https://api.nasdaq.com/api/calendar/earnings"
NASDAQ_DIVIDENDS_URL = "https://api.nasdaq.com/api/calendar/dividends"
NASDAQ_QUOTE_DIVIDENDS_URL = "https://api.nasdaq.com/api/quote/{symbol}/dividends?assetclass=stocks"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

_REFERERS = {
    "earnings": "https://www.nasdaq.com/market-activity/earnings",
    "dividends": "https://www.nasdaq.com/market-activity/dividends",
    "quote_dividends": "https://www.nasdaq.com/market-activity/stocks",
}


class NasdaqError(RuntimeError):
    """A Nasdaq request or response that did not produce usable calendar data."""

    def __init__(self, message: str, *, reason: str = "unavailable") -> None:
        super().__init__(message)
        self.reason = reason


def nasdaq_headers(kind: str = "earnings") -> dict[str, str]:
    referer = _REFERERS.get(kind, _REFERERS["earnings"])
    return {
        "User-Agent": USER_AGENT,
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-US,en;q=0.9",
        "Origin": "https://www.nasdaq.com",
        "Referer": referer,
        "sec-ch-ua": '"Google Chrome";v="131", "Chromium";v="131", "Not_A Brand";v="24"',
        "sec-ch-ua-mobile": "?0",
        "sec-ch-ua-platform": '"Windows"',
        "Sec-Fetch-Dest": "empty",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Site": "same-site",
        "Connection": "keep-alive",
    }


def _text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value if value is not None else "").strip())


def parse_money(value: Any) -> float | None:
    """Parse ``$363,150,868,000``, ``$2.03``, ``($0.10)`` or ``N/A`` into a number."""

    text = _text(value)
    if not text or text.upper() in {"N/A", "NA", "NONE", "-", "--"}:
        return None
    negative = text.startswith("(") and text.endswith(")")
    cleaned = text.replace("$", "").replace(",", "").replace("%", "").strip("() ")
    try:
        number = float(cleaned)
    except ValueError:
        return None
    return -number if negative else number


def parse_int(value: Any) -> int | None:
    text = _text(value).replace(",", "")
    if not text or text.upper() in {"N/A", "NA", "NONE", "-", "--"}:
        return None
    try:
        return int(float(text))
    except ValueError:
        return None


def parse_nasdaq_date(value: Any) -> str | None:
    """Convert Nasdaq's ``M/D/YYYY`` date strings to ISO ``YYYY-MM-DD``."""

    text = _text(value)
    if not text or text.upper() in {"N/A", "NA", "NONE", "-", "--"}:
        return None
    for pattern in ("%m/%d/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, pattern).date().isoformat()
        except ValueError:
            continue
    return None


def normalize_time_of_day(value: Any) -> tuple[str | None, str]:
    """Map Nasdaq's ``time-*`` codes to a readable time-of-day, with the raw code."""

    raw = _text(value)
    mapping = {
        "time-pre-market": "pre-market",
        "time-after-hours": "after-hours",
        "time-during-market": "during-market",
        "time-not-supplied": None,
    }
    if raw in mapping:
        return mapping[raw], raw
    if raw.lower().startswith("time-"):
        return raw[5:].replace("-", " "), raw
    return (raw or None), raw


def _json_payload(text: str) -> dict[str, Any]:
    try:
        payload = json.loads(text or "")
    except (ValueError, TypeError) as exc:
        raise NasdaqError("Nasdaq returned a response that was not JSON", reason="parse") from exc
    if not isinstance(payload, dict):
        raise NasdaqError("Nasdaq returned a response that was not a JSON object", reason="parse")
    return payload


def _check_status(payload: dict[str, Any]) -> None:
    status = payload.get("status")
    code: Any = None
    if isinstance(status, dict):
        code = status.get("rCode")
    try:
        numeric = int(code) if code is not None else 200
    except (TypeError, ValueError):
        numeric = 200
    if numeric != 200:
        message = ""
        if isinstance(status, dict):
            message = _text(status.get("developerMessage") or status.get("bCodeMessage"))
        message = message or _text(payload.get("message")) or f"Nasdaq status {numeric}"
        raise NasdaqError(f"Nasdaq API error: {message}", reason="unavailable")


def _require_data(payload: dict[str, Any]) -> dict[str, Any]:
    data = payload.get("data")
    if data is None:
        message = _text(payload.get("message"))
        if message:
            raise NasdaqError(f"Nasdaq returned no data: {message}", reason="no_data")
        raise NasdaqError("Nasdaq returned no data for this date", reason="no_data")
    if not isinstance(data, dict):
        raise NasdaqError("Nasdaq returned an unexpected data shape", reason="parse")
    return data


def _require_rows(container: dict[str, Any], key: str = "rows") -> list[dict[str, Any]]:
    rows = container.get(key)
    if rows is None:
        return []
    if not isinstance(rows, list):
        raise NasdaqError("Nasdaq returned unexpected calendar rows", reason="parse")
    return [row for row in rows if isinstance(row, dict)]


def parse_earnings(text: str, date_iso: str) -> dict[str, Any]:
    """Parse a Nasdaq earnings-calendar response for one date."""

    payload = _json_payload(text)
    _check_status(payload)
    data = _require_data(payload)
    rows: list[dict[str, Any]] = []
    for item in _require_rows(data):
        symbol = _text(item.get("symbol")).upper()
        if not symbol:
            continue
        time_of_day, time_raw = normalize_time_of_day(item.get("time"))
        market_cap = parse_money(item.get("marketCap"))
        eps_forecast = parse_money(item.get("epsForecast"))
        rows.append(
            {
                "date": date_iso,
                "symbol": symbol,
                "name": _text(item.get("name")),
                "market_cap": int(market_cap) if market_cap is not None else None,
                "market_cap_display": _text(item.get("marketCap")) or None,
                "eps_forecast": eps_forecast,
                "eps_forecast_display": _text(item.get("epsForecast")) or None,
                "eps_estimate_count": parse_int(item.get("noOfEsts")),
                "time_of_day": time_of_day,
                "time_raw": time_raw or None,
                "fiscal_quarter_ending": _text(item.get("fiscalQuarterEnding")) or None,
                "last_year_eps": parse_money(item.get("lastYearEPS")),
                "last_year_report_date": parse_nasdaq_date(item.get("lastYearRptDt")),
            }
        )
    return {
        "date": date_iso,
        "as_of": _text(data.get("asOf")) or None,
        "headers": data.get("headers") if isinstance(data.get("headers"), dict) else {},
        "rows": rows,
    }


def parse_dividends(text: str, date_iso: str) -> dict[str, Any]:
    """Parse a Nasdaq dividends-calendar response for one date."""

    payload = _json_payload(text)
    _check_status(payload)
    data = _require_data(payload)
    calendar = data.get("calendar")
    if calendar is None:
        calendar = data
    if not isinstance(calendar, dict):
        raise NasdaqError("Nasdaq returned an unexpected dividends shape", reason="parse")
    rows: list[dict[str, Any]] = []
    for item in _require_rows(calendar):
        symbol = _text(item.get("symbol")).upper()
        if not symbol:
            continue
        rows.append(
            {
                "date": date_iso,
                "symbol": symbol,
                "name": _text(item.get("companyName")),
                "ex_date": parse_nasdaq_date(item.get("dividend_Ex_Date")),
                "record_date": parse_nasdaq_date(item.get("record_Date")),
                "pay_date": parse_nasdaq_date(item.get("payment_Date")),
                "announcement_date": parse_nasdaq_date(item.get("announcement_Date")),
                "dividend": parse_money(item.get("dividend_Rate")),
                "annual_dividend_indicated": parse_money(
                    item.get("indicated_Annual_Dividend")
                ),
                "yield": None,
                "yield_source": None,
            }
        )
    return {
        "date": date_iso,
        "as_of": _text(calendar.get("asOf")) or None,
        "headers": calendar.get("headers") if isinstance(calendar.get("headers"), dict) else {},
        "rows": rows,
    }


def parse_quote_dividends(text: str) -> dict[str, Any]:
    """Parse the per-symbol Nasdaq dividends page (its ``yield`` is a percentage string)."""

    payload = _json_payload(text)
    _check_status(payload)
    data = _require_data(payload)
    raw_yield = data.get("yield")
    yield_percent = None
    if raw_yield is not None:
        cleaned = _text(raw_yield).replace("%", "")
        if cleaned and cleaned.upper() not in {"N/A", "NA", "NONE"}:
            try:
                yield_percent = float(cleaned)
            except ValueError:
                yield_percent = None
    if yield_percent is None:
        headers = data.get("dividendHeaderValues")
        if isinstance(headers, list):
            for entry in headers:
                if not isinstance(entry, dict):
                    continue
                if "yield" in _text(entry.get("label")).lower():
                    cleaned = _text(entry.get("value")).replace("%", "")
                    try:
                        yield_percent = float(cleaned)
                    except ValueError:
                        yield_percent = None
                    break
    return {
        "symbol": _text(data.get("symbol")).upper() or None,
        "yield": yield_percent,
        "annual_dividend": parse_money(data.get("annualizedDividend")),
        "ex_dividend_date": parse_nasdaq_date(data.get("exDividendDate")),
        "dividend_payment_date": parse_nasdaq_date(data.get("dividendPaymentDate")),
    }


def symbol_allowed(symbol: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z0-9.\-^/]{1,15}", symbol or ""))


def quote_url(symbol: str) -> str:
    return NASDAQ_QUOTE_DIVIDENDS_URL.format(symbol=quote(symbol.strip().upper(), safe=""))
