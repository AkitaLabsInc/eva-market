"""Core service for the holiday-desk plugin.

Worldwide public holidays through the keyless Nager.Date API v3
(https://date.nager.at/api/v3) using only the Python standard library:
country list, public holidays for a year/country, upcoming holidays (worldwide or
per country) and long-weekend suggestions.

Nager.Date is a community-maintained open-source project, not an official
government source. Verify legal, payroll, travel and visa-sensitive dates against
official sources, and check regional/local holidays for the exact location.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from datetime import date, datetime, timezone
from typing import Any

from hermes_sdk import Services

DEFAULT_TIMEOUT_SECONDS = 20
MIN_TIMEOUT_SECONDS = 5
MAX_TIMEOUT_SECONDS = 120
MAX_BODY_BYTES = 4 * 1024 * 1024
USER_AGENT = "EvaHolidayDesk/0.1 (contact@example.invalid)"
VERIFIED_ON = "2027-01-02"

API_BASE = "https://date.nager.at/api/v3"
COUNTRIES_URL = f"{API_BASE}/AvailableCountries"
PUBLIC_HOLIDAYS_URL = f"{API_BASE}/PublicHolidays/{{year}}/{{country}}"
NEXT_WORLDWIDE_URL = f"{API_BASE}/NextPublicHolidaysWorldwide"
NEXT_COUNTRY_URL = f"{API_BASE}/NextPublicHolidays/{{country}}"
LONG_WEEKEND_URL = f"{API_BASE}/LongWeekend/{{year}}/{{country}}"

ALLOWED_HOST = "date.nager.at"
ALLOWED_PATH_PREFIX = "/api/v3/"

MIN_YEAR = 2020
MAX_YEAR = 2035
COUNTRY_PATTERN = r"^[A-Z]{2}$"
MAX_QUERY_CHARS = 100
DEFAULT_COUNTRIES_LIMIT = 200
MIN_COUNTRIES_LIMIT = 1
MAX_COUNTRIES_LIMIT = 200
DEFAULT_NEXT_LIMIT = 10
MIN_NEXT_LIMIT = 1
MAX_NEXT_LIMIT = 10

_COUNTRY_RE = re.compile(COUNTRY_PATTERN)
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

COVERAGE_NOTE = (
    "Public holidays published by Nager.Date for the countries and territories listed "
    "by /AvailableCountries (205 entries observed on 2027-01-02; the service advertises "
    "200+ countries). Coverage varies by country and year: national holidays are usually "
    "present, while regional/local, school, bank, optional and observance days can be "
    "missing or incomplete. AvailableCountries includes territories and dependencies."
)
CAVEATS = [
    "Nager.Date is a community-maintained open-source project, not an official "
    "government source. Dates can lag, change or be missing; verify legal, payroll, "
    "travel and visa-sensitive dates against official government or embassy sources.",
    "Rows with global=false are regional/local holidays that apply only in the listed "
    "ISO 3166-2 counties (subdivision codes); a holiday may exist for only part of a "
    "country, and local holidays may be absent from the dataset entirely.",
    "The types field can include Public, Bank, School, Authorities, Optional and "
    "Observance days; some rows are not legal public holidays for every employer or "
    "office. Filter by types/global as needed.",
    "Dates are local calendar dates as published (YYYY-MM-DD); no time zones, observed "
    "substitute days or company-specific shutdowns are modelled.",
    "Coverage varies by year: /PublicHolidays answered 200 for 2019 and 2036 during "
    "probing, but this plugin enforces the briefed 2020-2035 range so results stay in "
    "the documented window.",
    "NextPublicHolidaysWorldwide covers today through the next 7 days inclusive (8 "
    "calendar dates observed on 2027-01-02) and is unsorted; NextPublicHolidays/{country} "
    "returns roughly the next year of upcoming rows. Use holiday_list for a specific "
    "year and holiday_long_weekend for long-weekend planning.",
    "LongWeekend suggestions are Nager.Date's own bridge-day calculation; confirm "
    "whether a bridge day is a working day for the relevant office or school before "
    "booking travel.",
]


class HolidayError(RuntimeError):
    """One Nager.Date request or argument that could not be answered."""

    def __init__(
        self, message: str, *, reason: str = "error", status: int | None = None
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status


# ── settings ──────────────────────────────────────────────────────────────────


def _setting(services: Services, key: str, default: Any = None) -> Any:
    try:
        value = services.settings.get(key, default)
    except Exception:
        return default
    return default if value is None else value


def _timeout(services: Services) -> int:
    raw = _setting(services, "request_timeout_seconds", DEFAULT_TIMEOUT_SECONDS)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = DEFAULT_TIMEOUT_SECONDS
    return max(MIN_TIMEOUT_SECONDS, min(MAX_TIMEOUT_SECONDS, value))


# ── small helpers ─────────────────────────────────────────────────────────────


def _clean_text(value: Any) -> str:
    return " ".join(str(value or "").split())


def _clip(value: Any, limit: int) -> str:
    text = _clean_text(value)
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _utc_today() -> date:
    return datetime.now(timezone.utc).date()


def _error_message(raw: bytes) -> str:
    """Extract a concise message from a Nager.Date error body."""
    if not raw:
        return ""
    text = raw[:4096].decode("utf-8", "replace").strip()
    if not text:
        return ""
    try:
        data = json.loads(text)
    except Exception:
        return _clip(text, 300)
    if isinstance(data, Mapping):
        base = ""
        for key in ("detail", "title", "message", "error"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                base = _clip(value, 300)
                break
        errors = data.get("errors")
        if isinstance(errors, Mapping):
            for value in errors.values():
                if isinstance(value, list) and value and _clean_text(value[0]):
                    suffix = _clip(value[0], 200)
                    return f"{base}: {suffix}" if base else suffix
                if isinstance(value, str) and value.strip():
                    suffix = _clip(value, 200)
                    return f"{base}: {suffix}" if base else suffix
        if base:
            return base
    return _clip(text, 300)


# ── validation ────────────────────────────────────────────────────────────────


def _validate_country(raw: Any) -> str:
    if not isinstance(raw, str):
        raise HolidayError(
            "country must be a 2-letter ISO 3166-1 alpha-2 code (e.g. CA, US, DE).",
            reason="invalid_country",
        )
    text = raw.strip().upper()
    if not _COUNTRY_RE.fullmatch(text):
        raise HolidayError(
            "country must be a 2-letter ISO 3166-1 alpha-2 code (e.g. CA, US, DE); "
            "use holiday_countries to list supported codes.",
            reason="invalid_country",
        )
    return text


def _validate_optional_country(raw: Any) -> str | None:
    if raw is None:
        return None
    if isinstance(raw, str) and not raw.strip():
        return None
    return _validate_country(raw)


def _resolve_year(raw: Any) -> int:
    if raw is None:
        return _utc_today().year
    message = f"year must be an integer between {MIN_YEAR} and {MAX_YEAR}."
    if isinstance(raw, bool):
        raise HolidayError(message, reason="invalid_year")
    if isinstance(raw, float) and not raw.is_integer():
        raise HolidayError(message, reason="invalid_year")
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise HolidayError(message, reason="invalid_year") from exc
    if value < MIN_YEAR or value > MAX_YEAR:
        raise HolidayError(message, reason="invalid_year")
    return value


def _validate_limit(raw: Any, *, default: int, maximum: int) -> int:
    message = f"limit must be an integer between 1 and {maximum}."
    if isinstance(raw, bool):
        raise HolidayError(message, reason="invalid_limit")
    if isinstance(raw, float) and not raw.is_integer():
        raise HolidayError(message, reason="invalid_limit")
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise HolidayError(message, reason="invalid_limit") from exc
    if value < 1 or value > maximum:
        raise HolidayError(message, reason="invalid_limit")
    return value


def _validate_optional_query(raw: Any) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise HolidayError("query must be a string.", reason="invalid_query")
    text = " ".join(raw.split())
    if not text:
        return None
    if len(text) > MAX_QUERY_CHARS:
        raise HolidayError(
            f"query must be at most {MAX_QUERY_CHARS} characters.",
            reason="invalid_query",
        )
    if any(ord(ch) < 32 for ch in text):
        raise HolidayError("query contains control characters.", reason="invalid_query")
    return text


# ── HTTP ──────────────────────────────────────────────────────────────────────


def fetch_json(url: str, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> Any:
    """Send one HTTPS GET to Nager.Date and return parsed JSON.

    Refuses non-HTTPS URLs, credentials and hosts other than date.nager.at, and
    paths outside /api/v3/. Raises :class:`HolidayError` on HTTP, network,
    size-cap and JSON failures.
    """
    parsed = urllib.parse.urlsplit(str(url or ""))
    host = (parsed.hostname or "").lower()
    if (
        parsed.scheme != "https"
        or not host
        or parsed.username
        or parsed.password
        or host != ALLOWED_HOST
        or not parsed.path.startswith(ALLOWED_PATH_PREFIX)
    ):
        raise HolidayError(
            "Refusing a request that is not HTTPS to the Nager.Date API "
            "(date.nager.at/api/v3/).",
            reason="invalid_url",
        )
    request = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=float(timeout)) as response:
            raw = response.read(MAX_BODY_BYTES + 1)
    except urllib.error.HTTPError as exc:
        try:
            error_raw = exc.read(4096)
        except Exception:
            error_raw = b""
        status = int(exc.code)
        detail = _error_message(error_raw) or str(
            getattr(exc, "reason", "") or "request failed"
        )
        if status == 404:
            reason = "not_found"
        elif status == 429:
            reason = "rate_limited"
        else:
            reason = "http_error"
        raise HolidayError(
            f"Nager.Date request failed (HTTP {status}): {detail}",
            reason=reason,
            status=status,
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        detail = str(getattr(exc, "reason", exc) or type(exc).__name__)
        raise HolidayError(
            f"Nager.Date request failed (network error): {detail}",
            reason="network_error",
        ) from exc
    if len(raw) > MAX_BODY_BYTES:
        raise HolidayError(
            "Nager.Date response exceeded the size cap.", reason="response_too_large"
        )
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HolidayError(
            "Nager.Date returned invalid JSON.", reason="invalid_response"
        ) from exc


# ── normalization ─────────────────────────────────────────────────────────────


def _normalize_holiday(item: Any) -> dict[str, Any] | None:
    if not isinstance(item, Mapping):
        return None
    date_text = _clean_text(item.get("date"))
    name = _clean_text(item.get("name"))
    if not date_text or not name or not _DATE_RE.fullmatch(date_text):
        return None
    row: dict[str, Any] = {"date": date_text, "name": name}
    local_name = _clean_text(item.get("localName"))
    if local_name:
        row["local_name"] = local_name
    if isinstance(item.get("global"), bool):
        row["global"] = item["global"]
    types = item.get("types")
    if isinstance(types, list):
        cleaned = [_clean_text(entry) for entry in types if _clean_text(entry)]
        if cleaned:
            row["types"] = cleaned
    counties = item.get("counties")
    if isinstance(counties, list):
        cleaned = [_clean_text(entry) for entry in counties if _clean_text(entry)]
        if cleaned:
            row["counties"] = cleaned
    return row


def _holiday_sort_key(row: Mapping[str, Any]) -> tuple[str, str, str, str]:
    return (
        str(row.get("date") or ""),
        str(row.get("name") or "").lower(),
        str(row.get("local_name") or "").lower(),
        ",".join(row.get("counties") or []),
    )


def _normalize_long_weekend(item: Any) -> dict[str, Any] | None:
    if not isinstance(item, Mapping):
        return None
    start = _clean_text(item.get("startDate"))
    end = _clean_text(item.get("endDate"))
    if not _DATE_RE.fullmatch(start) or not _DATE_RE.fullmatch(end):
        return None
    need = item.get("needBridgeDay")
    raw_bridge = item.get("bridgeDays")
    bridge_days: list[str] = []
    if isinstance(raw_bridge, list):
        for entry in raw_bridge:
            text = _clean_text(entry)
            if _DATE_RE.fullmatch(text):
                bridge_days.append(text)
    return {
        "start_date": start,
        "end_date": end,
        "day_count": _as_int(item.get("dayCount")),
        "need_bridge_day": need if isinstance(need, bool) else False,
        "bridge_days": bridge_days,
    }


def _country_map(timeout: float) -> dict[str, str]:
    """Best-effort country code -> name map; empty on any failure."""
    try:
        data = fetch_json(COUNTRIES_URL, timeout)
    except HolidayError:
        return {}
    if not isinstance(data, list):
        return {}
    names: dict[str, str] = {}
    for item in data:
        if not isinstance(item, Mapping):
            continue
        code = _clean_text(item.get("countryCode")).upper()
        name = _clean_text(item.get("name"))
        if code and name:
            names[code] = name
    return names


def _country_codes(timeout: float) -> set[str] | None:
    """Country codes for error disambiguation; None when the list is unavailable."""
    try:
        data = fetch_json(COUNTRIES_URL, timeout)
    except HolidayError:
        return None
    if not isinstance(data, list):
        return None
    codes: set[str] = set()
    for item in data:
        if isinstance(item, Mapping):
            code = _clean_text(item.get("countryCode")).upper()
            if code:
                codes.add(code)
    return codes


# ── operations ────────────────────────────────────────────────────────────────


def countries(
    services: Services,
    query: Any = None,
    limit: Any = DEFAULT_COUNTRIES_LIMIT,
) -> dict[str, Any]:
    """List Nager.Date countries/territories with an optional name/code filter."""
    text = _validate_optional_query(query)
    capped = _validate_limit(
        limit, default=DEFAULT_COUNTRIES_LIMIT, maximum=MAX_COUNTRIES_LIMIT
    )
    timeout = _timeout(services)
    payload = fetch_json(COUNTRIES_URL, timeout)
    if not isinstance(payload, list):
        raise HolidayError(
            "Nager.Date returned an unexpected country list payload.",
            reason="invalid_response",
        )
    rows: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in payload:
        if not isinstance(item, Mapping):
            continue
        code = _clean_text(item.get("countryCode")).upper()
        name = _clean_text(item.get("name"))
        if not code or not name or code in seen:
            continue
        seen.add(code)
        rows.append({"code": code, "name": name})
    rows.sort(key=lambda row: (row["name"].lower(), row["code"]))
    total = len(rows)
    if text:
        needle = text.lower()
        rows = [
            row
            for row in rows
            if needle in row["name"].lower() or needle == row["code"].lower()
        ]
    matched = len(rows)
    selected = rows[:capped]
    result: dict[str, Any] = {
        "ok": True,
        "service": "countries",
        "query": text,
        "limit": capped,
        "count": len(selected),
        "matched": matched,
        "total": total,
        "countries": selected,
        "source": "nager-date",
        "request_url": COUNTRIES_URL,
    }
    if matched == 0:
        result["note"] = (
            f"No Nager.Date country matched {text!r}."
            if text
            else "Nager.Date returned no countries."
        )
    elif matched > len(selected):
        result["note"] = (
            f"Showing {len(selected)} of {matched} matching countries (limit {capped}); "
            "narrow the list with query."
        )
    return result


def list_holidays(
    services: Services,
    country: Any,
    year: Any = None,
) -> dict[str, Any]:
    """Public holidays for one country and calendar year, sorted by date."""
    country_code = _validate_country(country)
    target_year = _resolve_year(year)
    timeout = _timeout(services)
    url = PUBLIC_HOLIDAYS_URL.format(year=target_year, country=country_code)
    payload = fetch_json(url, timeout)
    if not isinstance(payload, list):
        raise HolidayError(
            "Nager.Date returned an unexpected public-holidays payload.",
            reason="invalid_response",
        )
    rows: list[dict[str, Any]] = []
    for item in payload:
        normalized = _normalize_holiday(item)
        if normalized is not None:
            rows.append(normalized)
    rows.sort(key=_holiday_sort_key)
    regional_count = sum(1 for row in rows if row.get("global") is False)
    result: dict[str, Any] = {
        "ok": True,
        "service": "list",
        "country": country_code,
        "year": target_year,
        "count": len(rows),
        "regional_count": regional_count,
        "holidays": rows,
        "source": "nager-date",
        "request_url": url,
    }
    if not rows:
        result["note"] = (
            f"Nager.Date returned no public holidays for {country_code} in {target_year}."
        )
    elif regional_count:
        result["note"] = (
            f"{regional_count} of {len(rows)} rows are regional/local holidays "
            "(global=false, see counties); check which apply at the relevant location."
        )
    return result


def next_holidays(
    services: Services,
    country: Any = None,
    limit: Any = DEFAULT_NEXT_LIMIT,
) -> dict[str, Any]:
    """Upcoming public holidays worldwide or for one country, sorted by date."""
    country_code = _validate_optional_country(country)
    capped = _validate_limit(limit, default=DEFAULT_NEXT_LIMIT, maximum=MAX_NEXT_LIMIT)
    timeout = _timeout(services)
    url = (
        NEXT_COUNTRY_URL.format(country=country_code)
        if country_code
        else NEXT_WORLDWIDE_URL
    )
    try:
        payload = fetch_json(url, timeout)
    except HolidayError as exc:
        if country_code and exc.status in (404, 500):
            known = _country_codes(timeout)
            if known is not None and country_code not in known:
                raise HolidayError(
                    f"Unknown Nager.Date country code {country_code!r} (see "
                    "holiday_countries for supported codes).",
                    reason="not_found",
                    status=404,
                ) from exc
            if known is not None:
                raise HolidayError(
                    f"Nager.Date could not return upcoming holidays for {country_code} "
                    f"(HTTP {exc.status}): {exc}",
                    reason="provider_error",
                    status=exc.status,
                ) from exc
        raise
    if not isinstance(payload, list):
        raise HolidayError(
            "Nager.Date returned an unexpected upcoming-holidays payload.",
            reason="invalid_response",
        )
    names = _country_map(timeout)
    rows: list[dict[str, Any]] = []
    for item in payload:
        normalized = _normalize_holiday(item)
        if normalized is None or not isinstance(item, Mapping):
            continue
        code = _clean_text(item.get("countryCode")).upper()
        if code:
            normalized["country_code"] = code
            if code in names:
                normalized["country_name"] = names[code]
        rows.append(normalized)
    rows.sort(
        key=lambda row: (
            str(row.get("date") or ""),
            str(row.get("country_code") or ""),
            str(row.get("name") or "").lower(),
            str(row.get("local_name") or "").lower(),
            ",".join(row.get("counties") or []),
        )
    )
    selected = rows[:capped]
    result: dict[str, Any] = {
        "ok": True,
        "service": "next",
        "scope": "country" if country_code else "worldwide",
        "country": country_code,
        "limit": capped,
        "count": len(selected),
        "total": len(rows),
        "holidays": selected,
        "source": "nager-date",
        "request_url": url,
    }
    if not selected:
        result["note"] = (
            "Nager.Date returned no upcoming holidays"
            + (f" for {country_code}." if country_code else " in the next 7 days.")
        )
    elif len(rows) > len(selected):
        result["note"] = (
            f"Showing the first {len(selected)} of {len(rows)} upcoming holidays "
            f"(limit {capped})."
        )
    return result


def long_weekend(
    services: Services,
    country: Any,
    year: Any = None,
) -> dict[str, Any]:
    """Long-weekend suggestions for one country and year (Nager.Date LongWeekend)."""
    country_code = _validate_country(country)
    target_year = _resolve_year(year)
    timeout = _timeout(services)
    url = LONG_WEEKEND_URL.format(year=target_year, country=country_code)
    payload = fetch_json(url, timeout)
    if not isinstance(payload, list):
        raise HolidayError(
            "Nager.Date returned an unexpected long-weekend payload.",
            reason="invalid_response",
        )
    rows: list[dict[str, Any]] = []
    for item in payload:
        normalized = _normalize_long_weekend(item)
        if normalized is not None:
            rows.append(normalized)
    rows.sort(key=lambda row: (row["start_date"], row["end_date"]))
    result: dict[str, Any] = {
        "ok": True,
        "service": "long_weekend",
        "country": country_code,
        "year": target_year,
        "count": len(rows),
        "long_weekends": rows,
        "source": "nager-date",
        "request_url": url,
    }
    if not rows:
        result["note"] = (
            f"Nager.Date returned no long-weekend suggestions for {country_code} in "
            f"{target_year}."
        )
    return result


def status(services: Services) -> dict[str, Any]:
    """Report Nager.Date endpoints, coverage, limits and caveats (no network)."""
    return {
        "ok": True,
        "plugin": "holiday-desk",
        "keyless": True,
        "source": "Nager.Date public holiday API v3",
        "api_base": API_BASE,
        "coverage": COVERAGE_NOTE,
        "limits": {
            "year_min": MIN_YEAR,
            "year_max": MAX_YEAR,
            "countries_limit_max": MAX_COUNTRIES_LIMIT,
            "next_limit_max": MAX_NEXT_LIMIT,
            "query_max_chars": MAX_QUERY_CHARS,
        },
        "timeout_seconds": _timeout(services),
        "sources": {
            "countries": COUNTRIES_URL,
            "list": PUBLIC_HOLIDAYS_URL,
            "next_worldwide": NEXT_WORLDWIDE_URL,
            "next_country": NEXT_COUNTRY_URL,
            "long_weekend": LONG_WEEKEND_URL,
        },
        "caveats": list(CAVEATS),
        "verified": VERIFIED_ON,
        "verified_notes": [
            "GET /AvailableCountries returned 200 with 205 entries (first entry AD "
            "Andorra) on 2027-01-02 — not ~110; the service advertises 200+ countries, "
            "and the list includes territories/dependencies.",
            "GET /PublicHolidays/2027/CA returned 200 with 31 rows mixing global=true "
            "national holidays and global=false regional rows with counties (e.g. "
            "Louis Riel Day ['CA-MB'], Family Day ['CA-AB','CA-BC','CA-NB','CA-ON','CA-SK']); "
            "/PublicHolidays/2027/FR returned 200 with 11 rows and localName distinct "
            "from name (e.g. 'Jour de l'an' vs 'New Year's Day').",
            "GET /NextPublicHolidaysWorldwide returned 200 with 82 rows spanning "
            "2027-01-02..2027-01-09 (today through +7 days inclusive) and unsorted; "
            "GET /NextPublicHolidays/CA returned 200 with upcoming CA rows from "
            "2027-02-15 through 2028-01-01 (about one year ahead).",
            "GET /LongWeekend/2027/CA returned 200 with 7 rows shaped "
            "{startDate, endDate, dayCount, needBridgeDay, bridgeDays}; /LongWeekend/2027/US "
            "and /LongWeekend/2020/DE also returned 200.",
            "Unknown country: /PublicHolidays/2027/XX returned 404 "
            "{title:'Unknown country code', detail:'The country code provided is invalid "
            "or not recognized.'}; /LongWeekend/2027/XX returned 404; /NextPublicHolidays/XX "
            "returned HTTP 500 with an empty body.",
            "Country codes are case-insensitive (/PublicHolidays/2027/ca returned 200 "
            "with countryCode CA rows); the plugin normalizes codes to uppercase.",
            "GET /PublicHolidays/2019/CA and /PublicHolidays/2036/CA both returned 200 "
            "during probes, so the API does not enforce a year range; this plugin "
            "enforces 2020-2035.",
            "GET /Version returned 200 {name:'Nager.Date', version:'2.46.0'}. The "
            "Nager website now advertises a v4 API at "
            "https://nagerholidays.com/api/v4/Holidays/{CountryCode}/{Year}; this plugin "
            "uses the date.nager.at v3 endpoints only.",
        ],
        "notes": [
            "Read-only HTTPS GET requests to date.nager.at only, with a descriptive "
            "User-Agent, per-request timeout and 4 MiB response cap; no API keys, "
            "telemetry, subprocesses or disk writes.",
            "holiday_countries sorts by country name and applies the optional query "
            "client-side (case-insensitive name substring or exact code).",
            "holiday_list and holiday_long_weekend default year to the current UTC year "
            "when omitted and accept 2020-2035 only.",
            "holiday_next uses NextPublicHolidaysWorldwide when country is omitted and "
            "NextPublicHolidays/{country} otherwise, sorts rows by date/country/name and "
            "caps at 10; country_name is added from AvailableCountries on a best-effort "
            "basis (omitted if that extra call fails).",
            "On a 404/500 from NextPublicHolidays/{country}, the plugin checks "
            "AvailableCountries to distinguish an unknown country code (not_found) from a "
            "Nager.Date server error (provider_error).",
            "All returned date lists are sorted by date client-side; the upstream API "
            "does not guarantee ordering.",
        ],
    }
