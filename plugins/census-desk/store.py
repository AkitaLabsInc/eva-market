"""U.S. Census ACS 5-year store for census-desk.

Production HTTP uses ``urllib_fetch`` (fixed HTTPS base, timeout, 8 MB body cap, no
redirects). Tests inject a fake fetcher or monkeypatch ``urllib_fetch``.

Verified live 2027-01-02:
- Metadata is keyless: ``/data/2024/acs/acs5/variables/B01003_001E.json`` and group
  metadata for the curated tables returned HTTP 200. ACS 5-year vintages 2021-2024
  returned metadata; 2025 and 2026 returned HTTP 404.
- Data queries require an API key: a keyless request returns HTTP 302 to
  ``https://api.census.gov/data/missing_key.html`` with ``x-datawebapi-keyerror: 1``.
  The Census Bureau made API keys mandatory for all data queries in May 2026.
- ``examples.json`` confirms geography syntax: ``for=state:*``,
  ``for=county:*&in=state:06`` and ``for=place:*&in=state:36`` (county and place require
  the parent state in ``in=``).
"""

from __future__ import annotations

import json
import math
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from typing import Any, Callable, Mapping

USER_AGENT = "EvaCensusDesk/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
CENSUS_BASE = "https://api.census.gov/data"
DATASET = "acs/acs5"
VERIFIED_ON = "2027-01-02"
AVAILABLE_YEARS = (2021, 2022, 2023, 2024)
LATEST_VERIFIED_YEAR = 2024
DEFAULT_TIMEOUT = 20.0
MAX_BODY_BYTES = 8 * 1024 * 1024
MAX_GET_VARIABLES = 50
MAX_PROFILE_LIMIT = 100
DEFAULT_STATE_ALL_LIMIT = 60
DEFAULT_COUNTY_PLACE_LIMIT = 25
KEY_SIGNUP_URL = "https://api.census.gov/data/key_signup.html"
KEY_SETTING = "census_api_key"
KEY_ENV = "CENSUS_API_KEY"

STATE_RECORDS = (
    ("01", "AL", "Alabama"), ("02", "AK", "Alaska"), ("04", "AZ", "Arizona"), ("05", "AR", "Arkansas"),
    ("06", "CA", "California"), ("08", "CO", "Colorado"), ("09", "CT", "Connecticut"), ("10", "DE", "Delaware"),
    ("11", "DC", "District of Columbia"), ("12", "FL", "Florida"), ("13", "GA", "Georgia"), ("15", "HI", "Hawaii"),
    ("16", "ID", "Idaho"), ("17", "IL", "Illinois"), ("18", "IN", "Indiana"), ("19", "IA", "Iowa"),
    ("20", "KS", "Kansas"), ("21", "KY", "Kentucky"), ("22", "LA", "Louisiana"), ("23", "ME", "Maine"),
    ("24", "MD", "Maryland"), ("25", "MA", "Massachusetts"), ("26", "MI", "Michigan"), ("27", "MN", "Minnesota"),
    ("28", "MS", "Mississippi"), ("29", "MO", "Missouri"), ("30", "MT", "Montana"), ("31", "NE", "Nebraska"),
    ("32", "NV", "Nevada"), ("33", "NH", "New Hampshire"), ("34", "NJ", "New Jersey"), ("35", "NM", "New Mexico"),
    ("36", "NY", "New York"), ("37", "NC", "North Carolina"), ("38", "ND", "North Dakota"), ("39", "OH", "Ohio"),
    ("40", "OK", "Oklahoma"), ("41", "OR", "Oregon"), ("42", "PA", "Pennsylvania"), ("44", "RI", "Rhode Island"),
    ("45", "SC", "South Carolina"), ("46", "SD", "South Dakota"), ("47", "TN", "Tennessee"), ("48", "TX", "Texas"),
    ("49", "UT", "Utah"), ("50", "VT", "Vermont"), ("51", "VA", "Virginia"), ("53", "WA", "Washington"),
    ("54", "WV", "West Virginia"), ("55", "WI", "Wisconsin"), ("56", "WY", "Wyoming"), ("72", "PR", "Puerto Rico"),
)
STATE_FIPS = {fips: abbr for fips, abbr, _name in STATE_RECORDS}
STATE_ABBR = {abbr: fips for fips, abbr, _name in STATE_RECORDS}

INDICATORS = (
    {"key": "population", "label": "Total population", "estimate": "B01003_001E",
     "moe": "B01003_001M", "unit": "people", "concept": "Total population"},
    {"key": "median_age", "label": "Median age", "estimate": "B01002_001E",
     "moe": "B01002_001M", "unit": "years", "concept": "Median age"},
    {"key": "median_household_income",
     "label": "Median household income (past 12 months, inflation-adjusted)",
     "estimate": "B19013_001E", "moe": "B19013_001M", "unit": "USD",
     "concept": "Median household income in the past 12 months"},
    {"key": "households", "label": "Occupied housing units (households)", "estimate": "B25003_001E",
     "moe": "B25003_001M", "unit": "households", "concept": "Tenure"},
    {"key": "owner_occupied", "label": "Owner-occupied households", "estimate": "B25003_002E",
     "moe": "B25003_002M", "unit": "households", "concept": "Tenure"},
    {"key": "renter_occupied", "label": "Renter-occupied households", "estimate": "B25003_003E",
     "moe": "B25003_003M", "unit": "households", "concept": "Tenure"},
    {"key": "labor_force", "label": "Civilian labor force", "estimate": "B23025_003E",
     "moe": "B23025_003M", "unit": "people", "concept": "Employment status"},
    {"key": "unemployed", "label": "Unemployed (civilian labor force)", "estimate": "B23025_005E",
     "moe": "B23025_005M", "unit": "people", "concept": "Employment status"},
    {"key": "adults_25_plus", "label": "Population 25 years and over", "estimate": "B15003_001E",
     "moe": "B15003_001M", "unit": "people", "concept": "Educational attainment"},
)

EDUCATION_COMPONENTS = (
    ("bachelors_degree", "Bachelor's degree", "B15003_022E", "B15003_022M"),
    ("masters_degree", "Master's degree", "B15003_023E", "B15003_023M"),
    ("professional_degree", "Professional school degree", "B15003_024E", "B15003_024M"),
    ("doctorate_degree", "Doctorate degree", "B15003_025E", "B15003_025M"),
)

DERIVED = (
    {"key": "bachelors_or_higher", "label": "Bachelor's degree or higher",
     "unit": "people", "source_variables": ["B15003_022E", "B15003_023E", "B15003_024E", "B15003_025E"],
     "moe": "root-sum-square of component MOEs (approximate)"},
    {"key": "pct_bachelors_or_higher", "label": "Bachelor's degree or higher (% of population 25+)",
     "unit": "percent", "formula": "bachelors_or_higher / adults_25_plus * 100 (rounded to 1 decimal)",
     "moe": None},
    {"key": "owner_occupied_pct", "label": "Owner-occupied share of households",
     "unit": "percent", "formula": "owner_occupied / households * 100 (rounded to 1 decimal)",
     "moe": None},
    {"key": "renter_occupied_pct", "label": "Renter-occupied share of households",
     "unit": "percent", "formula": "renter_occupied / households * 100 (rounded to 1 decimal)",
     "moe": None},
    {"key": "unemployment_rate", "label": "Unemployment rate (civilian labor force)",
     "unit": "percent", "formula": "unemployed / labor_force * 100 (rounded to 1 decimal)",
     "moe": None},
)

FETCH_VARIABLES: tuple[str, ...] = ("NAME",) + tuple(
    var for ind in INDICATORS for var in (ind["estimate"], ind["moe"])
) + tuple(var for _key, _label, est, moe in EDUCATION_COMPONENTS for var in (est, moe))

ACS_CAVEATS = [
    "ACS 5-year estimates are survey estimates pooled over five calendar years, not counts; they carry sampling error and should be read with their margins of error (90% confidence).",
    "Small-area estimates (counties, places) can be unreliable; margins of error can be large relative to the estimate.",
    "Geography boundaries and place/county definitions follow the ACS vintage year; places and counties may change between vintages.",
    "The Census Data API requires an API key for data queries (required since May 2026); metadata queries are keyless.",
    "Data are from the U.S. Census Bureau Data API, but this product is not endorsed or certified by the Census Bureau.",
]

SENTINELS = {
    -666666666: "estimate not computed: insufficient sample observations",
    -999999999: "estimate or margin of error not displayed: insufficient sample cases",
    -888888888: "not applicable or not available",
    -777777777: "not available (Z)",
    -222222222: "margin of error not computed: insufficient sample observations",
    -333333333: "margin of error not computed: median in open-ended interval",
    -555555555: "margin of error not applicable: estimate controlled (treated as 0)",
}


class StoreError(RuntimeError):
    """An expected failure surfaced to the model as a ToolError."""

    def __init__(self, message: str, *, reason: str = "unavailable", status: int | None = None) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


def _redact(text: str, key: str) -> str:
    if key and key in text:
        return text.replace(key, "***")
    return text


def _key_error(status: int, headers: Mapping[str, str]) -> StoreError | None:
    """Recognize the Census API's key-error redirects (missing_key / invalid_key)."""
    if status not in (301, 302, 303, 307, 308):
        return None
    location = ""
    key_error = ""
    for name, value in (headers or {}).items():
        lowered = str(name).lower()
        if lowered == "location":
            location = str(value)
        elif lowered == "x-datawebapi-keyerror":
            key_error = str(value)
    if "missing_key.html" in location:
        return StoreError(
            "The U.S. Census Data API requires an API key for data queries (required since May 2026). "
            f"Set the plugin setting `{KEY_SETTING}` or environment variable {KEY_ENV}; "
            f"free key signup: {KEY_SIGNUP_URL}",
            reason="key_required", status=status,
        )
    if "invalid_key.html" in location:
        return StoreError(
            "The U.S. Census Data API rejected the API key (invalid or unactivated). "
            f"Check `{KEY_SETTING}` / {KEY_ENV}; a new key must be activated via the link in the signup email.",
            reason="invalid_key", status=status,
        )
    if key_error == "1":
        return StoreError(
            f"The U.S. Census Data API rejected the request key (HTTP {status}). "
            f"Set `{KEY_SETTING}` or {KEY_ENV}.",
            reason="key_required", status=status,
        )
    return None


def urllib_fetch(
    url: str,
    *,
    method: str = "GET",
    headers: Mapping[str, str] | None = None,
    body: bytes | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> tuple[int, dict[str, str], bytes]:
    """Fetch one fixed HTTPS URL. Raises StoreError on any network/HTTP failure."""
    try:
        parsed = urllib.parse.urlsplit(url)
        port = parsed.port
    except ValueError:
        raise StoreError("invalid request URL", reason="invalid_url") from None
    if parsed.scheme != "https" or parsed.username or parsed.password or port not in (None, 443):
        raise StoreError("refused a non-HTTPS or credentialed URL", reason="invalid_url")
    request_headers = {"User-Agent": USER_AGENT, "Accept": "application/json, */*;q=0.5"}
    if headers:
        request_headers.update({str(k): str(v) for k, v in headers.items()})
    request = urllib.request.Request(url, data=body, headers=request_headers, method=method)
    opener = urllib.request.build_opener(_NoRedirect())
    try:
        with opener.open(request, timeout=float(timeout)) as response:
            data = response.read(MAX_BODY_BYTES + 1)
            if len(data) > MAX_BODY_BYTES:
                raise StoreError("upstream response exceeded the size limit", reason="too_large")
            resp_headers = {str(k).lower(): str(v) for k, v in response.headers.items()}
            return int(response.status), resp_headers, data
    except urllib.error.HTTPError as exc:
        normalized = {str(k).lower(): str(v) for k, v in (exc.headers or {}).items()}
        key_failure = _key_error(exc.code, normalized)
        if key_failure is not None:
            raise key_failure from None
        snippet = ""
        try:
            snippet = _clip((exc.read(600) or b"").decode("utf-8", "replace"), 300)
        except Exception:  # noqa: BLE001 - best-effort error detail
            snippet = ""
        reason = {
            400: "bad_request", 401: "unauthorized", 403: "forbidden", 404: "not_found",
            422: "bad_request", 429: "rate_limit",
        }.get(exc.code, "upstream")
        message = f"upstream returned HTTP {exc.code}"
        if snippet:
            message += f": {snippet}"
        raise StoreError(message, reason=reason, status=exc.code) from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise StoreError(f"network request failed: {type(exc).__name__}", reason="network") from None


# ── helpers ────────────────────────────────────────────────────────────────────


def _clip(value: Any, limit: int = 400) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _clean_number(value: Any) -> int | float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    if number.is_integer():
        return int(number)
    return round(number, 4)


def _raw_number(value: Any) -> int | float | None:
    """Parse an API value (numbers arrive as strings) without sentinel handling."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        return int(value) if value.is_integer() else round(value, 4)
    text = str(value).strip()
    if not text:
        return None
    if re.fullmatch(r"-?[0-9]+", text):
        return int(text)
    try:
        number = float(text)
    except ValueError:
        return None
    if not math.isfinite(number):
        return None
    return int(number) if number.is_integer() else round(number, 4)


def _parse_estimate(value: Any) -> tuple[int | float | None, str | None]:
    number = _raw_number(value)
    if number is None:
        return None, None
    if number <= -222222222:
        code = int(number)
        meaning = SENTINELS.get(code, "Census special value (estimate unavailable)")
        return None, f"{meaning} (Census code {code})"
    return _clean_number(number), None


def _parse_moe(value: Any) -> tuple[int | float | None, str | None]:
    number = _raw_number(value)
    if number is None:
        return None, None
    if number == -555555555:
        return 0, "margin of error not applicable: estimate controlled (Census code -555555555 treated as 0)"
    if number <= -222222222:
        code = int(number)
        meaning = SENTINELS.get(code, "Census special value (margin of error unavailable)")
        return None, f"{meaning} (Census code {code})"
    return _clean_number(number), None


def _metric_pair(record: Mapping[str, Any], estimate_var: str, moe_var: str) -> dict[str, Any]:
    value, value_note = _parse_estimate(record.get(estimate_var))
    moe, moe_note = _parse_moe(record.get(moe_var))
    item: dict[str, Any] = {"value": value, "moe": moe}
    notes = [note for note in (value_note, moe_note) if note]
    if notes:
        item["note"] = "; ".join(notes)
    return item


def _derived_entry(value: int | float | None, formula: str) -> dict[str, Any]:
    return {
        "value": _clean_number(value) if value is not None else None,
        "moe": None,
        "derived": True,
        "note": f"computed from estimates: {formula}; no margin of error computed",
    }


def _pct(numerator: Any, denominator: Any) -> float | None:
    if numerator is None or denominator is None or denominator == 0:
        return None
    try:
        return round(float(numerator) / float(denominator) * 100.0, 1)
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def _build_variables(record: Mapping[str, Any]) -> dict[str, Any]:
    variables: dict[str, Any] = {}
    for indicator in INDICATORS:
        variables[indicator["key"]] = _metric_pair(record, indicator["estimate"], indicator["moe"])

    component_notes: list[str] = []
    component_values: list[int | float] = []
    component_moes: list[int | float] = []
    values_ok = True
    moes_ok = True
    for key, _label, estimate_var, moe_var in EDUCATION_COMPONENTS:
        pair = _metric_pair(record, estimate_var, moe_var)
        if pair["value"] is None:
            values_ok = False
            component_notes.append(f"{key}: {pair.get('note', 'estimate missing')}")
        else:
            component_values.append(pair["value"])
        if pair["moe"] is None:
            moes_ok = False
            if pair.get("note"):
                component_notes.append(f"{key} moe: {pair['note']}")
        else:
            component_moes.append(pair["moe"])
    total_value = _clean_number(sum(component_values)) if values_ok else None
    total_moe = None
    if values_ok and moes_ok:
        total_moe = _clean_number(math.sqrt(sum(float(m) * float(m) for m in component_moes)))
    bachelors = {
        "value": total_value,
        "moe": total_moe,
        "derived": True,
        "note": (
            "sum of B15003_022E..025E (bachelor's, master's, professional, doctorate); "
            "MOE is the root-sum-square of component MOEs (approximate)"
        ),
    }
    if component_notes:
        bachelors["note"] += "; " + "; ".join(component_notes[:4])
    variables["bachelors_or_higher"] = bachelors

    households = variables["households"]["value"]
    adults = variables["adults_25_plus"]["value"]
    variables["pct_bachelors_or_higher"] = _derived_entry(
        _pct(bachelors["value"], adults), "bachelors_or_higher / adults_25_plus * 100"
    )
    variables["owner_occupied_pct"] = _derived_entry(
        _pct(variables["owner_occupied"]["value"], households), "owner_occupied / households * 100"
    )
    variables["renter_occupied_pct"] = _derived_entry(
        _pct(variables["renter_occupied"]["value"], households), "renter_occupied / households * 100"
    )
    variables["unemployment_rate"] = _derived_entry(
        _pct(variables["unemployed"]["value"], variables["labor_force"]["value"]),
        "unemployed / labor_force * 100",
    )
    return variables


def _resolve_state(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.lower() in ("all", "*"):
        return None
    upper = text.upper()
    if upper in STATE_ABBR:
        return STATE_ABBR[upper]
    if re.fullmatch(r"[0-9]{1,2}", text):
        fips = text.zfill(2)
        if fips in STATE_FIPS:
            return fips
    raise StoreError(
        "state must be a 2-letter US state/territory abbreviation (e.g. CA), a 2-digit FIPS code "
        "(e.g. 06), or omitted for all states at level='state'",
        reason="invalid_arguments",
    )


def _resolve_year(value: Any) -> int:
    if value is None:
        return LATEST_VERIFIED_YEAR
    if isinstance(value, bool):
        raise StoreError("year must be a 4-digit ACS 5-year vintage", reason="invalid_arguments")
    text = str(value).strip()
    if not re.fullmatch(r"[0-9]{4}", text):
        raise StoreError("year must be a 4-digit ACS 5-year vintage", reason="invalid_arguments")
    year = int(text)
    if year not in AVAILABLE_YEARS:
        allowed = ", ".join(str(item) for item in AVAILABLE_YEARS)
        raise StoreError(
            f"year must be one of {allowed} (ACS 5-year vintages verified available on {VERIFIED_ON})",
            reason="invalid_arguments",
        )
    return year


def _resolve_limit(value: Any, default: int) -> int:
    if value is None:
        return default
    if isinstance(value, bool):
        raise StoreError("limit must be an integer", reason="invalid_arguments")
    if isinstance(value, int):
        number = value
    else:
        text = str(value).strip()
        if not re.fullmatch(r"[0-9]+", text):
            raise StoreError("limit must be an integer", reason="invalid_arguments")
        number = int(text)
    if number < 1 or number > MAX_PROFILE_LIMIT:
        raise StoreError(f"limit must be between 1 and {MAX_PROFILE_LIMIT}", reason="invalid_arguments")
    return number


def _resolve_subcode(value: Any, digits: int, label: str, example: str) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.lower() in ("all", "*"):
        return None
    if not re.fullmatch(rf"[0-9]{{1,{digits}}}", text):
        raise StoreError(
            f"{label} must be a {digits}-digit FIPS code (e.g. {example}) or omitted for all",
            reason="invalid_arguments",
        )
    return text.zfill(digits)


def _has_value(value: Any) -> bool:
    return value is not None and bool(str(value).strip())


class CensusStore:
    """Read-only client for the U.S. Census ACS 5-year Data API."""

    def __init__(
        self,
        services: Any = None,
        *,
        fetcher: Callable[..., tuple[int, dict[str, str], bytes]] | None = None,
        clock: Callable[[], float] | None = None,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self._services = services
        self._fetcher = fetcher
        self._clock = clock or time.time
        self._environ = environ if environ is not None else os.environ
        self._timeout = self._read_timeout()
        self._api_key, self._key_source = self._resolve_api_key()

    # ── settings and credentials ───────────────────────────────────────────────

    def _setting(self, key: str, default: Any = None) -> Any:
        settings = getattr(self._services, "settings", None)
        if settings is None:
            return default
        try:
            value = settings.get(key)
        except Exception:  # noqa: BLE001
            return default
        return default if value is None else value

    def _read_timeout(self) -> float:
        raw = self._setting("timeout_seconds", DEFAULT_TIMEOUT)
        if isinstance(raw, bool):
            return DEFAULT_TIMEOUT
        try:
            value = float(raw)
        except (TypeError, ValueError):
            return DEFAULT_TIMEOUT
        if not math.isfinite(value):
            return DEFAULT_TIMEOUT
        return max(1.0, min(value, 60.0))

    def _resolve_api_key(self) -> tuple[str, str | None]:
        """Resolve the API key: plugin setting, then environment, then profile secrets."""
        configured = self._setting(KEY_SETTING, "")
        if isinstance(configured, str) and configured.strip():
            return configured.strip(), "setting"
        env_value = self._environ.get(KEY_ENV, "")
        if isinstance(env_value, str) and env_value.strip():
            return env_value.strip(), "env"
        secrets = getattr(self._services, "secrets", None)
        if secrets is not None:
            try:
                secret_value = secrets.get(KEY_ENV)
            except Exception:  # noqa: BLE001 - undeclared secret or unavailable reader
                secret_value = None
            if isinstance(secret_value, str) and secret_value.strip():
                return secret_value.strip(), "secret"
        return "", None

    # ── transport ──────────────────────────────────────────────────────────────

    def _request(self, url: str) -> tuple[int, dict[str, str], bytes]:
        fetch = self._fetcher or urllib_fetch
        try:
            result = fetch(url, method="GET", headers=None, body=None, timeout=self._timeout)
        except StoreError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise StoreError(f"network request failed: {type(exc).__name__}", reason="network") from None
        try:
            status, resp_headers, raw = result
        except (TypeError, ValueError):
            raise StoreError("fetcher returned an invalid response", reason="bad_response") from None
        if isinstance(raw, str):
            raw = raw.encode("utf-8")
        if not isinstance(raw, (bytes, bytearray)):
            raise StoreError("fetcher returned an invalid body", reason="bad_response")
        headers = {str(k).lower(): str(v) for k, v in dict(resp_headers or {}).items()}
        return int(status), headers, bytes(raw)

    def _get_json(self, url: str) -> Any:
        try:
            status, headers, raw = self._request(url)
        except StoreError as exc:
            raise StoreError(
                _redact(str(exc), self._api_key), reason=exc.reason, status=exc.status
            ) from None
        key_failure = _key_error(status, headers)
        if key_failure is not None:
            raise key_failure
        if status >= 300:
            reason = {
                400: "bad_request", 401: "unauthorized", 403: "forbidden", 404: "not_found",
                422: "bad_request", 429: "rate_limit",
            }.get(status, "upstream")
            message = f"upstream returned HTTP {status}"
            snippet = _clip(raw.decode("utf-8", "replace"), 300)
            if snippet:
                message += f": {_redact(snippet, self._api_key)}"
            raise StoreError(message, reason=reason, status=status)
        if status == 204 or not raw.strip():
            raise StoreError(
                "Census API returned no data for this request (HTTP 204). Check the geography FIPS codes and vintage.",
                reason="not_found", status=status,
            )
        if len(raw) > MAX_BODY_BYTES:
            raise StoreError("upstream response exceeded the size limit", reason="too_large")
        try:
            return json.loads(raw.decode("utf-8-sig"))
        except (UnicodeDecodeError, ValueError):
            raise StoreError("upstream returned invalid JSON", reason="bad_response") from None

    def _now_iso(self) -> str:
        return datetime.fromtimestamp(float(self._clock()), tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    def _require_key(self) -> str:
        if not self._api_key:
            raise StoreError(
                "The U.S. Census Data API requires an API key for data queries (required since May 2026). "
                f"Set the plugin setting `{KEY_SETTING}` or environment variable {KEY_ENV}; "
                f"free key signup: {KEY_SIGNUP_URL}",
                reason="key_required",
            )
        return self._api_key

    # ── public operations ──────────────────────────────────────────────────────

    def indicators(self) -> dict[str, Any]:
        return {
            "ok": True,
            "dataset": DATASET,
            "year_default": LATEST_VERIFIED_YEAR,
            "available_years": list(AVAILABLE_YEARS),
            "count": len(INDICATORS),
            "derived_count": len(DERIVED),
            "variables": [
                {
                    "key": indicator["key"],
                    "label": indicator["label"],
                    "estimate": indicator["estimate"],
                    "moe": indicator["moe"],
                    "unit": indicator["unit"],
                    "concept": indicator["concept"],
                    "table": indicator["estimate"].split("_")[0],
                }
                for indicator in INDICATORS
            ],
            "education_components": [
                {"key": key, "label": label, "estimate": estimate_var, "moe": moe_var}
                for key, label, estimate_var, moe_var in EDUCATION_COMPONENTS
            ],
            "derived": [dict(item) for item in DERIVED],
            "caveats": list(ACS_CAVEATS),
            "source": "U.S. Census Bureau, American Community Survey 5-Year Estimates Detailed Tables",
            "notes": [
                "All variables are curated single ACS detailed-table variables except bachelors_or_higher, which sums B15003_022E..025E.",
                "census_profile fetches both estimate (E) and margin-of-error (M) variables for each indicator.",
            ],
        }

    def profile(
        self,
        level: Any = "state",
        state: Any = None,
        county: Any = None,
        place: Any = None,
        year: Any = None,
        limit: Any = None,
    ) -> dict[str, Any]:
        level_name = str(level or "state").strip().lower()
        if level_name not in ("state", "county", "place"):
            raise StoreError("level must be 'state', 'county' or 'place'", reason="invalid_arguments")
        vintage = _resolve_year(year)
        state_fips = _resolve_state(state)

        if level_name != "county" and _has_value(county):
            raise StoreError("county is only used with level='county'", reason="invalid_arguments")
        if level_name != "place" and _has_value(place):
            raise StoreError("place is only used with level='place'", reason="invalid_arguments")

        params: dict[str, str] = {"get": ",".join(FETCH_VARIABLES)}
        if level_name == "state":
            if state_fips is None:
                params["for"] = "state:*"
                geography = {"state": None, "county": None, "place": None}
            else:
                params["for"] = f"state:{state_fips}"
                geography = {"state": state_fips, "county": None, "place": None}
            default_limit = DEFAULT_STATE_ALL_LIMIT if state_fips is None else DEFAULT_COUNTY_PLACE_LIMIT
        elif level_name == "county":
            if state_fips is None:
                raise StoreError(
                    "state is required for level='county' (2-letter abbreviation or 2-digit FIPS code)",
                    reason="invalid_arguments",
                )
            county_fips = _resolve_subcode(county, 3, "county", "061")
            params["for"] = f"county:{county_fips or '*'}"
            params["in"] = f"state:{state_fips}"
            geography = {"state": state_fips, "county": county_fips, "place": None}
            default_limit = DEFAULT_COUNTY_PLACE_LIMIT
        else:
            if state_fips is None:
                raise StoreError(
                    "state is required for level='place' (2-letter abbreviation or 2-digit FIPS code)",
                    reason="invalid_arguments",
                )
            place_fips = _resolve_subcode(place, 5, "place", "51000")
            params["for"] = f"place:{place_fips or '*'}"
            params["in"] = f"state:{state_fips}"
            geography = {"state": state_fips, "county": None, "place": place_fips}
            default_limit = DEFAULT_COUNTY_PLACE_LIMIT

        lim = _resolve_limit(limit, default_limit)
        api_key = self._require_key()
        source_url = f"{CENSUS_BASE}/{vintage}/{DATASET}?{urllib.parse.urlencode(params, safe=':,*')}"
        request_params = dict(params)
        request_params["key"] = api_key
        request_url = f"{CENSUS_BASE}/{vintage}/{DATASET}?{urllib.parse.urlencode(request_params, safe=':,*')}"
        payload = self._get_json(request_url)

        if not isinstance(payload, list) or not payload:
            raise StoreError("Census API returned an unexpected response", reason="bad_response")
        header = payload[0]
        if not isinstance(header, list) or "NAME" not in [str(item) for item in header]:
            raise StoreError("Census API response is missing the NAME column", reason="bad_response")
        names = [str(item) for item in header]
        rows: list[dict[str, Any]] = []
        for raw_row in payload[1:]:
            if not isinstance(raw_row, list) or len(raw_row) != len(names):
                raise StoreError("Census API returned a malformed data row", reason="bad_response")
            record = dict(zip(names, raw_row))
            row: dict[str, Any] = {
                "name": record.get("NAME"),
                "level": level_name,
            }
            for geo_key in ("state", "county", "place"):
                if geo_key in record:
                    row[geo_key] = record.get(geo_key)
            row["variables"] = _build_variables(record)
            rows.append(row)
        if not rows:
            raise StoreError(
                "Census API returned no rows for this geography; check the FIPS codes and level.",
                reason="not_found",
            )
        matched = len(rows)
        rows = rows[:lim]
        period = f"{vintage - 4}-{vintage}"
        notes = [
            f"ACS 5-year estimates pool {period} data; they are survey estimates with sampling error, not counts.",
            "Values are as published; Census special codes (for example -666666666, -555555555) are converted to null or 0 with a note.",
            "Derived indicators are computed from estimates and carry no computed margin of error; bachelors_or_higher MOE is an approximate root-sum-square.",
            f"Geography boundaries follow the {vintage} ACS vintage.",
        ]
        if api_key:
            notes.append("The Census API key is not included in source_url.")
        return {
            "ok": True,
            "level": level_name,
            "year": vintage,
            "dataset": DATASET,
            "dataset_title": f"American Community Survey 5-Year Estimates Detailed Tables ({vintage})",
            "period": period,
            "geography": geography,
            "count": len(rows),
            "matched": matched,
            "limit": lim,
            "truncated": matched > lim,
            "rows": rows,
            "source": "U.S. Census Bureau, American Community Survey 5-Year Estimates",
            "source_url": source_url,
            "fetched_at": self._now_iso(),
            "notes": notes,
        }

    def _probe_data(self) -> None:
        params = {"get": "NAME,B01003_001E", "for": "state:06"}
        request_params = dict(params)
        request_params["key"] = self._require_key()
        url = f"{CENSUS_BASE}/{LATEST_VERIFIED_YEAR}/{DATASET}?{urllib.parse.urlencode(request_params, safe=':,*')}"
        payload = self._get_json(url)
        if not (isinstance(payload, list) and payload and isinstance(payload[0], list)
                and "NAME" in [str(item) for item in payload[0]]):
            raise StoreError("Census API returned an unexpected data probe response", reason="bad_response")

    def status(self, probe: bool = False) -> dict[str, Any]:
        result: dict[str, Any] = {
            "ok": True,
            "plugin": "census-desk",
            "version": "0.1.0",
            "source": "U.S. Census Bureau Data API",
            "base_url": CENSUS_BASE,
            "dataset": DATASET,
            "dataset_title": "American Community Survey 5-Year Estimates Detailed Tables",
            "latest_verified_year": LATEST_VERIFIED_YEAR,
            "available_years": list(AVAILABLE_YEARS),
            "verified_on": VERIFIED_ON,
            "key_required": True,
            "key_required_note": (
                "The Census Bureau requires an API key for all data queries (since May 2026); "
                "keyless data requests return HTTP 302 to missing_key.html with x-datawebapi-keyerror: 1. "
                "Metadata endpoints (variables/groups/examples) remain keyless."
            ),
            "key_configured": bool(self._api_key),
            "key_source": self._key_source,
            "key_setting": KEY_SETTING,
            "key_env": KEY_ENV,
            "key_signup_url": KEY_SIGNUP_URL,
            "limits": {
                "get_max_variables": MAX_GET_VARIABLES,
                "response_bytes_max": MAX_BODY_BYTES,
                "timeout_seconds": self._timeout,
                "profile_limit_max": MAX_PROFILE_LIMIT,
                "profile_limit_defaults": {
                    "all_states": DEFAULT_STATE_ALL_LIMIT,
                    "county_or_place": DEFAULT_COUNTY_PLACE_LIMIT,
                },
            },
            "geography_levels": ["state", "county (requires state)", "place (requires state)"],
            "tools": ["census_status", "census_indicators", "census_profile"],
            "settings": {"timeout_seconds": self._timeout},
            "caveats": list(ACS_CAVEATS),
            "notes": [
                "Verified live 2027-01-02: metadata endpoints keyless (HTTP 200 for ACS 5-year vintages 2021-2024); 2025 and 2026 returned 404.",
                "Data-query response shape follows Census API documentation (JSON array of arrays; header row first; up to 50 variables in get); data queries were not live-verified because no API key is configured on this host.",
            ],
        }
        if probe:
            probes: dict[str, Any] = {}
            try:
                metadata = self._get_json(
                    f"{CENSUS_BASE}/{LATEST_VERIFIED_YEAR}/{DATASET}/variables/B01003_001E.json"
                )
                if isinstance(metadata, dict) and str(metadata.get("name") or "") == "B01003_001E":
                    probes["metadata"] = {"reachable": True, "keyless": True}
                else:
                    probes["metadata"] = {
                        "reachable": False, "reason": "bad_response",
                        "error": "metadata response did not contain B01003_001E",
                    }
            except StoreError as exc:
                probes["metadata"] = {"reachable": False, "error": _redact(str(exc), self._api_key), "reason": exc.reason}
            if self._api_key:
                try:
                    self._probe_data()
                    probes["data_query"] = {"reachable": True, "keyless": False}
                except StoreError as exc:
                    probes["data_query"] = {
                        "reachable": False, "error": _redact(str(exc), self._api_key), "reason": exc.reason,
                    }
            else:
                probes["data_query"] = {
                    "reachable": False,
                    "reason": "key_required",
                    "note": (
                        "No API key configured; the Census Data API returns HTTP 302 to missing_key.html "
                        "for data queries (verified live 2027-01-02)."
                    ),
                }
            result["probe"] = probes
        return result
