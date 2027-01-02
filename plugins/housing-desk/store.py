"""Core service for the housing-desk plugin.

Read-only client for the HUD USER Fair Market Rents (FMR) and Income Limits
API (https://www.huduser.gov/hudapi/public), using only the Python standard
library (urllib). Authentication is a HUD USER access token sent as
``Authorization: Bearer <token>`` (setting ``hud_api_token`` or environment
variable ``HUD_API_TOKEN``).

The token is never echoed, logged, or included in errors/source URLs. Requests
are HTTPS-only to the fixed www.huduser.gov host, with a per-request timeout
and response size cap; no telemetry, subprocesses or extra dependencies.
"""

from __future__ import annotations

import json
import math
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from typing import Any

PLUGIN = "housing-desk"
USER_AGENT = "EvaHousingDesk/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
API_HOST = "www.huduser.gov"
API_ROOT = "https://www.huduser.gov/hudapi/public"
FMR_BASE = f"{API_ROOT}/fmr"
IL_BASE = f"{API_ROOT}/il"
DOCS_URL = "https://www.huduser.gov/portal/dataset/fmr-api.html"
TOKEN_URL = "https://www.huduser.gov/hudapi/public/login"
KEY_SETTING = "hud_api_token"
KEY_ENV = "HUD_API_TOKEN"
VERIFIED_ON = "2027-01-02"
DEFAULT_TIMEOUT = 20.0
MIN_TIMEOUT = 1.0
MAX_TIMEOUT = 60.0
MAX_BODY_BYTES = 16 * 1024 * 1024
MIN_YEAR = 1900
MAX_YEAR = 2100
DEFAULT_SEARCH_LIMIT = 100
MAX_SEARCH_LIMIT = 200
MAX_QUERY_LENGTH = 100

# HUD USER state/territory codes (matches the shape of /fmr/listStates; the
# static table lets housing_search list states without a token or network call).
STATE_RECORDS: tuple[tuple[str, str], ...] = (
    ("AL", "Alabama"), ("AK", "Alaska"), ("AZ", "Arizona"), ("AR", "Arkansas"),
    ("CA", "California"), ("CO", "Colorado"), ("CT", "Connecticut"), ("DE", "Delaware"),
    ("DC", "District of Columbia"), ("FL", "Florida"), ("GA", "Georgia"), ("HI", "Hawaii"),
    ("ID", "Idaho"), ("IL", "Illinois"), ("IN", "Indiana"), ("IA", "Iowa"),
    ("KS", "Kansas"), ("KY", "Kentucky"), ("LA", "Louisiana"), ("ME", "Maine"),
    ("MD", "Maryland"), ("MA", "Massachusetts"), ("MI", "Michigan"), ("MN", "Minnesota"),
    ("MS", "Mississippi"), ("MO", "Missouri"), ("MT", "Montana"), ("NE", "Nebraska"),
    ("NV", "Nevada"), ("NH", "New Hampshire"), ("NJ", "New Jersey"), ("NM", "New Mexico"),
    ("NY", "New York"), ("NC", "North Carolina"), ("ND", "North Dakota"), ("OH", "Ohio"),
    ("OK", "Oklahoma"), ("OR", "Oregon"), ("PA", "Pennsylvania"), ("RI", "Rhode Island"),
    ("SC", "South Carolina"), ("SD", "South Dakota"), ("TN", "Tennessee"), ("TX", "Texas"),
    ("UT", "Utah"), ("VT", "Vermont"), ("VA", "Virginia"), ("WA", "Washington"),
    ("WV", "West Virginia"), ("WI", "Wisconsin"), ("WY", "Wyoming"),
    ("AS", "American Samoa"), ("GU", "Guam"), ("MP", "Northern Mariana Islands"),
    ("PR", "Puerto Rico"), ("VI", "U.S. Virgin Islands"),
)
STATE_NAMES = {code: name for code, name in STATE_RECORDS}

RENT_FIELDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("br0", ("Efficiency", "Efficiency FMR", "efficiency", "br0", "rent_0")),
    ("br1", ("One-Bedroom", "One Bedroom", "one_bedroom", "br1", "rent_1")),
    ("br2", ("Two-Bedroom", "Two Bedroom", "two_bedroom", "br2", "rent_2")),
    ("br3", ("Three-Bedroom", "Three Bedroom", "three_bedroom", "br3", "rent_3")),
    ("br4", ("Four-Bedroom", "Four Bedroom", "four_bedroom", "br4", "rent_4")),
)

INCOME_TIERS: tuple[tuple[str, int, tuple[str, ...]], ...] = (
    ("extremely_low_30", 30, ("extremely_low", "ExtVeryLow", "extreamly_low", "extremelylow")),
    ("very_low_50", 50, ("very_low", "VeryLow")),
    ("low_80", 80, ("low", "Low")),
)

CAVEATS = [
    "FMRs are HUD estimates of gross rent (rent plus an allowance for utilities) used to set "
    "payment standards for Section 8 Housing Choice Vouchers and other HUD programs. They are "
    "not asking rents, market listings or guarantees of what a unit will cost.",
    "Most FMRs are 40th-percentile rents for standard-quality units; HUD designates some areas "
    "at the 50th percentile, and Small Area FMRs can vary by ZIP code. Metro-area and county rows "
    "overlap: metro FMRs cover the metro area while county/town rows can carry different values.",
    "FMR area definitions and dollar amounts are updated annually (by HUD fiscal year) and can be "
    "revised. Always check the returned data year and HUD's official tables before making decisions.",
    "HUD income limits are eligibility ceilings for HUD-assisted programs (Public Housing, "
    "Section 8 project-based and voucher, Section 202/811 and others), not general affordability "
    "standards, tax rules or legal advice. Actual eligibility depends on the administering agency's "
    "rules (income exclusions, assets, household composition, utility allowances and preferences).",
    "HUD's 'median_income' field is the area Median Family Income (MFI), not median household "
    "income. Limits are published for 30% (extremely low), 50% (very low) and 80% (low) of AMI "
    "by household size 1-8; HUD's 'extremely low' limit follows statutory adjustments and is not "
    "always simply 30% of MFI.",
    "State-level income-limit values may cover several HUD areas or a statewide summary; confirm "
    "the specific county/metro area when a program requires local limits. Other HUD programs "
    "(HOME, HTF, MTSP, HERA special, CDBG) publish different tables not returned here.",
    "Data source is HUD USER (U.S. Department of Housing and Urban Development). This plugin is "
    "not endorsed or certified by HUD.",
]


def _verified_notes() -> list[str]:
    return [
        "2027-01-02: https://www.huduser.gov/portal/dataset/fmr-api.html returned HTTP 200 "
        "(217,850 bytes; an initial request was answered with HTTP 202 and an empty body). It "
        "documents the API base URL https://www.huduser.gov/hudapi/public/fmr, the endpoints "
        "fmr/listStates, fmr/statedata/{statecode}, il/statedata/{statecode} and "
        "il/data/{entityid}, the optional year query parameter, the Authorization: Bearer access "
        "token header, and response codes 200/400/401/403/404/405/406/500.",
        "2027-01-02: keyless GET https://www.huduser.gov/hudapi/public/fmr/statedata/CA?year=2026 "
        "returned HTTP 401 (application/json, x-ratelimit-limit: 60) with body "
        "{\"error\":\"Unauthenticated\"}; keyless GET /hudapi/public/il/statedata/CA returned "
        "the same HTTP 401 body. Requests with 'Bearer', 'Bearer INVALID_TOKEN_123' and "
        "'Basic abc' all returned the same HTTP 401 body, so the API does not distinguish an "
        "invalid token from a missing one in its error text.",
        "2027-01-02: no HUD API token is configured on this host, so successful authenticated "
        "responses were NOT live-verified. Response shapes are taken from the official HUD docs: "
        "fmr/statedata returns {data:{year, metroareas:[...], counties:[...]}} with Efficiency, "
        "One-Bedroom, Two-Bedroom, Three-Bedroom and Four-Bedroom rent fields; the docs also show "
        "il/data/{entityid} as {data:{year, median_income, very_low:{il50_p1..p8}, "
        "extremely_low:{il30_p1..p8}, low:{il80_p1..p8}}}. The docs table lists il/statedata but "
        "does not print a separate response example for it; the parser accepts both the flat "
        "state-summary shape and metroareas/counties array variants.",
    ]


class HousingError(RuntimeError):
    """An expected failure surfaced to the model as a ToolError."""

    def __init__(self, message: str, *, reason: str = "error", status: int | None = None) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status


# ── generic helpers ───────────────────────────────────────────────────────────


def _clip(value: Any, limit: int = 300) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _redact(text: str, token: str) -> str:
    if token and token in text:
        return text.replace(token, "***")
    return text


def _norm(key: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(key).lower())


def _get_ci(row: Mapping[str, Any], *names: str) -> Any:
    """Case/punctuation-insensitive first match for any of the candidate keys."""
    wanted = {_norm(name) for name in names}
    for key, value in row.items():
        if _norm(key) in wanted:
            return value
    return None


def _text(value: Any, limit: int = 300) -> str | None:
    if value is None:
        return None
    text = _clip(value, limit)
    return text or None


def _number(value: Any) -> int | float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    else:
        text = str(value).strip().replace(",", "").replace("$", "")
        if not text:
            return None
        try:
            number = float(text)
        except ValueError:
            return None
    if not math.isfinite(number):
        return None
    if number.is_integer():
        return int(number)
    return round(number, 2)


def _bool_or_none(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "y"):
        return True
    if text in ("0", "false", "no", "n", ""):
        return False if text != "" else None
    return None


def _error_detail(raw: bytes) -> str:
    if not raw:
        return ""
    text = raw[:4096].decode("utf-8", "replace").strip()
    if not text:
        return ""
    try:
        data = json.loads(text)
    except Exception:
        return _clip(text, 200)
    if isinstance(data, Mapping):
        for key in ("message", "error", "detail", "title"):
            value = data.get(key)
            if isinstance(value, Mapping):
                inner = value.get("message") or value.get("error")
                if isinstance(inner, str) and inner.strip():
                    return _clip(inner, 200)
            if isinstance(value, str) and value.strip():
                return _clip(value, 200)
    return _clip(text, 200)


def _http_error(status: int, raw: bytes, token: str = "") -> HousingError:
    detail = _redact(_error_detail(raw), token)
    suffix = f": {detail}" if detail else ""
    if status == 401:
        return HousingError(
            "HUD USER API rejected the request (HTTP 401" + suffix + "). Configure a valid "
            f"`{KEY_SETTING}` setting or {KEY_ENV} token (create one at {TOKEN_URL}).",
            reason="unauthorized", status=status,
        )
    if status == 403:
        return HousingError(
            "HUD USER API denied access (HTTP 403" + suffix + "). The token may not be "
            "registered for the FMR/Income Limits dataset API; check the HUD USER account.",
            reason="forbidden", status=status,
        )
    if status == 404:
        return HousingError(
            "HUD USER API found no data (HTTP 404" + suffix + "). Check the state code and year.",
            reason="not_found", status=status,
        )
    if status == 400:
        return HousingError(
            "HUD USER API rejected the request parameters (HTTP 400" + suffix + ").",
            reason="invalid_request", status=status,
        )
    if status == 429:
        return HousingError(
            "HUD USER API rate limit reached (HTTP 429" + suffix + "). Retry later.",
            reason="rate_limited", status=status,
        )
    return HousingError(
        f"HUD USER API request failed (HTTP {status}{suffix}).", reason="http_error", status=status
    )


def _allowed_url(url: str) -> bool:
    try:
        parsed = urllib.parse.urlsplit(str(url or ""))
        port = parsed.port
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    return (
        parsed.scheme == "https"
        and host == API_HOST
        and not parsed.username
        and not parsed.password
        and port in (None, 443)
        and not parsed.fragment
        and parsed.path.startswith("/hudapi/public/")
    )


def urllib_fetch(
    url: str,
    *,
    headers: Mapping[str, str] | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> tuple[int, dict[str, str], bytes]:
    """Fetch one fixed HTTPS HUD USER URL and return (status, headers, body)."""
    if not _allowed_url(url):
        raise HousingError(
            "Refusing a request that is not HTTPS to www.huduser.gov/hudapi/public/.",
            reason="invalid_url",
        )
    request_headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if headers:
        request_headers.update({str(k): str(v) for k, v in headers.items()})
    request = urllib.request.Request(url, headers=request_headers, method="GET")
    response = None
    try:
        response = urllib.request.urlopen(request, timeout=float(timeout))
        status = int(getattr(response, "status", 200) or 200)
        final_url = response.geturl() if hasattr(response, "geturl") else url
        raw = response.read(MAX_BODY_BYTES + 1)
        resp_headers = {
            str(k).lower(): str(v) for k, v in dict(getattr(response, "headers", {}) or {}).items()
        }
    except urllib.error.HTTPError as exc:
        try:
            error_raw = exc.read(4096)
        except Exception:  # noqa: BLE001 - best-effort error detail
            error_raw = b""
        raise _http_error(int(exc.code), error_raw) from None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        detail = str(getattr(exc, "reason", exc) or type(exc).__name__)
        raise HousingError(
            f"HUD USER API request failed (network error): {_clip(detail, 200)}",
            reason="network_error",
        ) from None
    finally:
        close = getattr(response, "close", None)
        if callable(close):
            try:
                close()
            except Exception:  # noqa: BLE001 - closing is best-effort
                pass
    if final_url and not _allowed_url(final_url):
        raise HousingError(
            "HUD USER API redirected off the allowed host.", reason="invalid_url"
        )
    if len(raw) > MAX_BODY_BYTES:
        raise HousingError("HUD USER response exceeded the size cap.", reason="response_too_large")
    return status, resp_headers, raw


def _parse_json(raw: bytes) -> Any:
    if not raw or not raw.strip():
        raise HousingError("HUD USER API returned an empty response.", reason="invalid_response")
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise HousingError("HUD USER API returned invalid JSON.", reason="invalid_response") from None


def _data_object(payload: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(payload, Mapping):
        raise HousingError(
            f"HUD USER API returned an unexpected {label} payload (not a JSON object).",
            reason="invalid_response",
        )
    data = payload.get("data", payload)
    if not isinstance(data, Mapping):
        raise HousingError(
            f"HUD USER API returned an unexpected {label} payload (missing data object).",
            reason="invalid_response",
        )
    return data


# ── validation ────────────────────────────────────────────────────────────────


def _validate_state(raw: Any) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise HousingError(
            "state is required: a two-letter HUD state/territory code such as CA.",
            reason="invalid_state",
        )
    text = raw.strip().upper()
    if not re.fullmatch(r"[A-Z]{2}", text):
        raise HousingError(
            f"Invalid state code {_clip(raw, 40)!r}; use a two-letter code such as CA or NY.",
            reason="invalid_state",
        )
    return text


def _validate_year(raw: Any) -> int | None:
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise HousingError("year must be a four-digit year such as 2026.", reason="invalid_year")
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise HousingError(
            f"year must be a four-digit year such as 2026 (got {_clip(raw, 40)!r}).",
            reason="invalid_year",
        ) from None
    if value < MIN_YEAR or value > MAX_YEAR:
        raise HousingError(
            f"year must be between {MIN_YEAR} and {MAX_YEAR} (got {value}).",
            reason="invalid_year",
        )
    return value


def _validate_limit(raw: Any) -> int:
    if raw is None:
        return DEFAULT_SEARCH_LIMIT
    if isinstance(raw, bool):
        raise HousingError("limit must be an integer 1-200.", reason="invalid_limit")
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise HousingError(
            f"limit must be an integer between 1 and {MAX_SEARCH_LIMIT}.",
            reason="invalid_limit",
        ) from None
    if value < 1 or value > MAX_SEARCH_LIMIT:
        raise HousingError(
            f"limit must be between 1 and {MAX_SEARCH_LIMIT} (got {value}).",
            reason="invalid_limit",
        )
    return value


def _validate_query(raw: Any) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise HousingError("query must be text.", reason="invalid_query")
    text = " ".join(raw.split())
    if not text:
        return None
    if len(text) > MAX_QUERY_LENGTH:
        raise HousingError(
            f"query is too long (max {MAX_QUERY_LENGTH} characters).", reason="invalid_query"
        )
    return text


# ── normalization ─────────────────────────────────────────────────────────────


def _normalize_rents(row: Mapping[str, Any]) -> dict[str, int | float | None]:
    return {key: _number(_get_ci(row, *names)) for key, names in RENT_FIELDS}


def _row_state(row: Mapping[str, Any], fallback: str) -> str:
    raw = _get_ci(row, "state_code", "statecode", "state")
    if isinstance(raw, str) and raw.strip():
        return raw.strip().upper()
    return fallback


def _row_state_name(row: Mapping[str, Any], state: str) -> str | None:
    return _text(_get_ci(row, "state_name", "statename")) or STATE_NAMES.get(state)


def _area_name(row: Mapping[str, Any]) -> str | None:
    name = _text(_get_ci(row, "name", "area_name"))
    county = _text(_get_ci(row, "county_name"))
    town = _text(_get_ci(row, "town_name"))
    if name:
        return name
    if town and county:
        return f"{town}, {county}"
    if county or town:
        return county or town
    return _text(_get_ci(row, "metro_name", "counties_msa"))


def _normalize_fmr_area(row: Mapping[str, Any], area_type: str, fallback_state: str) -> dict[str, Any]:
    state = _row_state(row, fallback_state)
    return {
        "area_type": area_type,
        "code": _text(_get_ci(row, "code", "fips_code", "area_code", "entity_id", "entityid"), 80),
        "name": _area_name(row),
        "county_name": _text(_get_ci(row, "county_name"), 160),
        "town_name": _text(_get_ci(row, "town_name"), 160),
        "metro_name": _text(_get_ci(row, "metro_name", "counties_msa"), 160),
        "state": state,
        "state_name": _row_state_name(row, state),
        "small_area": _bool_or_none(_get_ci(row, "smallarea_status", "small_area")),
        "fmr_percentile": _number(_get_ci(row, "FMR Percentile", "fmr_percentile")),
        "rents": _normalize_rents(row),
    }


def _extract_limits(row: Mapping[str, Any]) -> dict[str, dict[str, int | float | None]]:
    limits: dict[str, dict[str, int | float | None]] = {}
    for tier, pct, nested_names in INCOME_TIERS:
        nested = _get_ci(row, *nested_names)
        values: dict[str, int | float | None] = {}
        for persons in range(1, 9):
            value = None
            if isinstance(nested, Mapping):
                value = _number(
                    _get_ci(
                        nested,
                        f"il{pct}_p{persons}",
                        f"l{persons}",
                        f"p{persons}",
                        str(persons),
                    )
                )
            if value is None:
                value = _number(_get_ci(row, f"il{pct}_p{persons}"))
            values[str(persons)] = value
        limits[tier] = values
    return limits


def _normalize_income_area(row: Mapping[str, Any], area_type: str, fallback_state: str) -> dict[str, Any]:
    state = _row_state(row, fallback_state)
    name = _area_name(row)
    if area_type == "state" and not name:
        name = STATE_NAMES.get(state)
    return {
        "area_type": area_type,
        "code": _text(
            _get_ci(row, "area_code", "code", "fips_code", "entity_id", "entityid", "stateid"), 80
        ),
        "name": name,
        "county_name": _text(_get_ci(row, "county_name"), 160),
        "town_name": _text(_get_ci(row, "town_name"), 160),
        "metro_name": _text(_get_ci(row, "metro_name", "counties_msa"), 160),
        "state": state,
        "state_name": _row_state_name(row, state),
        "median_family_income": _number(
            _get_ci(row, "median_income", "median_family_income", "median_familyincome", "mfi")
        ),
        "limits": _extract_limits(row),
    }


def _has_direct_income_fields(data: Mapping[str, Any]) -> bool:
    if _number(_get_ci(data, "median_income", "median_family_income", "mfi")) is not None:
        return True
    for _tier, _pct, nested_names in INCOME_TIERS:
        if isinstance(_get_ci(data, *nested_names), Mapping):
            return True
    for pct in (30, 50, 80):
        for persons in range(1, 9):
            if _number(_get_ci(data, f"il{pct}_p{persons}")) is not None:
                return True
    return False


def _normalize_fmr_data(data: Mapping[str, Any], state: str) -> tuple[list[dict[str, Any]], dict[str, int]]:
    areas: list[dict[str, Any]] = []
    counts = {"metroareas": 0, "counties": 0}
    found = False
    for key, area_type in (("metroareas", "metro"), ("counties", "county")):
        if key not in data or data.get(key) is None:
            continue
        rows = data.get(key)
        if not isinstance(rows, list):
            raise HousingError(
                f"HUD USER FMR payload field {key!r} was not a list.", reason="invalid_response"
            )
        found = True
        for row in rows:
            if isinstance(row, Mapping):
                areas.append(_normalize_fmr_area(row, area_type, state))
                counts[key] += 1
    if not found:
        raise HousingError(
            "HUD USER FMR response did not include metroareas or counties.",
            reason="invalid_response",
        )
    return areas, counts


def _normalize_income_data(data: Mapping[str, Any], state: str) -> list[dict[str, Any]]:
    areas: list[dict[str, Any]] = []
    has_arrays = False
    if _has_direct_income_fields(data):
        areas.append(_normalize_income_area(data, "state", state))
    for key, area_type in (("metroareas", "metro"), ("counties", "county")):
        if key not in data or data.get(key) is None:
            continue
        rows = data.get(key)
        if not isinstance(rows, list):
            raise HousingError(
                f"HUD USER income-limits payload field {key!r} was not a list.",
                reason="invalid_response",
            )
        has_arrays = True
        for row in rows:
            if isinstance(row, Mapping):
                areas.append(_normalize_income_area(row, area_type, state))
    if not areas and not has_arrays:
        raise HousingError(
            "HUD USER income-limits response did not include median income or limit fields.",
            reason="invalid_response",
        )
    return areas


# ── store ─────────────────────────────────────────────────────────────────────


class HousingStore:
    """One HUD USER API session bound to the resolved profile settings."""

    def __init__(
        self,
        services: Any,
        *,
        fetcher: Callable[..., tuple[int, dict[str, str], bytes]] | None = None,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self._services = services
        self._environ = os.environ if environ is None else environ
        self._fetch = fetcher or urllib_fetch
        self._timeout = self._read_timeout()
        self._token, self._key_source = self._resolve_token()

    # ── settings and credentials ──────────────────────────────────────────────

    def _setting(self, key: str, default: Any = None) -> Any:
        settings = getattr(self._services, "settings", None)
        if settings is None:
            return default
        try:
            value = settings.get(key)
        except Exception:  # noqa: BLE001 - optional settings reader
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
        return max(MIN_TIMEOUT, min(value, MAX_TIMEOUT))

    def _resolve_token(self) -> tuple[str, str | None]:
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
                secret_value = ""
            if isinstance(secret_value, str) and secret_value.strip():
                return secret_value.strip(), "secret"
        return "", None

    def _require_token(self) -> str:
        if not self._token:
            raise HousingError(
                "No HUD USER API token is configured. Set the `hud_api_token` plugin setting or "
                f"{KEY_ENV} environment variable (create a free access token at {TOKEN_URL}).",
                reason="missing_key",
            )
        return self._token

    # ── HTTP ──────────────────────────────────────────────────────────────────

    def _request(
        self, base: str, path: str, params: Mapping[str, Any] | None = None
    ) -> tuple[Any, str]:
        token = self._require_token()
        query = {key: value for key, value in (params or {}).items() if value is not None}
        url = f"{base}/{path}"
        if query:
            url = f"{url}?{urllib.parse.urlencode(query)}"
        if not _allowed_url(url):
            raise HousingError("Refusing a request outside the HUD USER API.", reason="invalid_url")
        try:
            status, _headers, raw = self._fetch(
                url,
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                timeout=self._timeout,
            )
        except HousingError as exc:
            message = _redact(str(exc), token)
            if message != str(exc):
                raise HousingError(message, reason=exc.reason, status=exc.status) from None
            raise
        if int(status) >= 400:
            raise _http_error(int(status), raw, token)
        return _parse_json(raw), url

    # ── operations ────────────────────────────────────────────────────────────

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "plugin": PLUGIN,
            "source": "HUD USER Fair Market Rents and Income Limits API",
            "api_base": API_ROOT,
            "endpoints": {
                "fmr_statedata": f"{FMR_BASE}/statedata/{{statecode}}?year={{year}}",
                "il_statedata": f"{IL_BASE}/statedata/{{statecode}}?year={{year}}",
                "fmr_list_states": f"{FMR_BASE}/listStates",
            },
            "docs_url": DOCS_URL,
            "token_url": TOKEN_URL,
            "key_configured": bool(self._token),
            "key_source": self._key_source,
            "auth_scheme": "Authorization: Bearer <hud_api_token>",
            "verified_on": VERIFIED_ON,
            "verified_notes": _verified_notes(),
            "limits": {
                "timeout_seconds": self._timeout,
                "max_body_bytes": MAX_BODY_BYTES,
                "year_min": MIN_YEAR,
                "year_max": MAX_YEAR,
                "search_default_limit": DEFAULT_SEARCH_LIMIT,
                "search_max_limit": MAX_SEARCH_LIMIT,
                "query_max_length": MAX_QUERY_LENGTH,
            },
            "caveats": list(CAVEATS),
            "notes": [
                "Read-only HTTPS GETs to www.huduser.gov using Python stdlib urllib with a "
                f"descriptive User-Agent ({USER_AGENT}), per-request timeout and 16 MiB response cap.",
                "The access token is sent only as the Authorization: Bearer header to "
                "www.huduser.gov and is redacted from errors; it is omitted from status and results.",
                "housing_search without a state returns the built-in HUD state/territory code list "
                "and makes no network request; searching areas uses the same FMR statedata call as "
                "housing_fmr.",
            ],
        }

    def fmr(self, state: Any, year: Any = None) -> dict[str, Any]:
        code = _validate_state(state)
        year_value = _validate_year(year)
        payload, url = self._request(FMR_BASE, f"statedata/{code}", {"year": year_value})
        data = _data_object(payload, "FMR")
        areas, counts = _normalize_fmr_data(data, code)
        data_year = _text(_get_ci(data, "year"), 10)
        result: dict[str, Any] = {
            "ok": True,
            "service": "fmr",
            "state": code,
            "state_name": STATE_NAMES.get(code),
            "year": data_year or (str(year_value) if year_value is not None else None),
            "count": len(areas),
            "counts": counts,
            "areas": areas,
            "source": "HUD USER Fair Market Rents API (fmr/statedata)",
            "source_url": url,
            "caveats": list(CAVEATS),
            "notes": [],
        }
        if not areas:
            result["notes"].append(
                f"HUD returned no FMR areas for {code}. Check that the state code is covered and "
                "that data exists for the requested year."
            )
        return result

    def income_limits(self, state: Any, year: Any = None) -> dict[str, Any]:
        code = _validate_state(state)
        year_value = _validate_year(year)
        payload, url = self._request(IL_BASE, f"statedata/{code}", {"year": year_value})
        data = _data_object(payload, "income-limits")
        areas = _normalize_income_data(data, code)
        data_year = _text(_get_ci(data, "year"), 10)
        result: dict[str, Any] = {
            "ok": True,
            "service": "income_limits",
            "state": code,
            "state_name": STATE_NAMES.get(code),
            "year": data_year or (str(year_value) if year_value is not None else None),
            "household_sizes": list(range(1, 9)),
            "count": len(areas),
            "areas": areas,
            "source": "HUD USER Income Limits API (il/statedata)",
            "source_url": url,
            "caveats": list(CAVEATS),
            "notes": [],
        }
        if not areas:
            result["notes"].append(
                f"HUD returned no income-limit areas for {code}. Check that the state code is "
                "covered and that data exists for the requested year."
            )
        return result

    def search(
        self, state: Any = None, query: Any = None, year: Any = None, limit: Any = None
    ) -> dict[str, Any]:
        query_text = _validate_query(query)
        max_rows = _validate_limit(limit)
        year_value = _validate_year(year)
        if state is None or (isinstance(state, str) and not state.strip()):
            rows = [{"code": code, "name": name} for code, name in STATE_RECORDS]
            if query_text:
                tokens = query_text.lower().split()
                rows = [
                    row for row in rows
                    if all(token in f"{row['code']} {row['name']}".lower() for token in tokens)
                ]
            selected = rows[:max_rows]
            result: dict[str, Any] = {
                "ok": True,
                "service": "search",
                "mode": "states",
                "query": query_text,
                "count": len(rows),
                "returned": len(selected),
                "truncated": len(selected) < len(rows),
                "limit": max_rows,
                "states": selected,
                "source": "Built-in HUD USER state/territory list",
                "source_url": f"{FMR_BASE}/listStates",
                "caveats": list(CAVEATS),
                "notes": [
                    "State list is the built-in 50 states + DC + 5 inhabited territories table; "
                    "use housing_fmr with a state code to fetch HUD data. The live HUD endpoint "
                    f"{FMR_BASE}/listStates returns the canonical list."
                ],
            }
            if query_text and not rows:
                result["notes"].append(f"No states matched query {query_text!r}.")
            return result

        code = _validate_state(state)
        fmr_result = self.fmr(code, year_value)
        areas = fmr_result["areas"]
        if query_text:
            tokens = query_text.lower().split()
            areas = [
                area for area in areas
                if all(token in _search_haystack(area) for token in tokens)
            ]
        selected = areas[:max_rows]
        result = {
            "ok": True,
            "service": "search",
            "mode": "areas",
            "state": code,
            "state_name": fmr_result.get("state_name"),
            "year": fmr_result.get("year"),
            "query": query_text,
            "count": len(areas),
            "returned": len(selected),
            "truncated": len(selected) < len(areas),
            "limit": max_rows,
            "areas": selected,
            "source": fmr_result["source"],
            "source_url": fmr_result["source_url"],
            "caveats": list(CAVEATS),
            "notes": list(fmr_result.get("notes") or []),
        }
        if query_text and not areas:
            result["notes"].append(f"No FMR areas in {code} matched query {query_text!r}.")
        return result


def _search_haystack(area: Mapping[str, Any]) -> str:
    parts = [
        area.get("code"), area.get("name"), area.get("county_name"), area.get("town_name"),
        area.get("metro_name"), area.get("state_name"),
    ]
    return " ".join(str(part) for part in parts if part).lower()
