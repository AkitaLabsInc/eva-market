"""Core service for the country-desk plugin.

Keyless country profiles and postal lookups using only the Python standard
library (urllib):

- Country records: the 250-record REST Countries v3.1 dataset JSON from the
  restcountries/restcountries GitHub repository (raw.githubusercontent.com,
  with a jsDelivr mirror fallback). The legacy restcountries.com/v3.1 HTTP API
  was retired in 2027 (it returns a countries.version_deprecated error) and the
  v5 API requires a bearer API key, so the keyless dataset is used directly.
- Postal records: Zippopotam.us (GeoNames-derived community postal data) for
  the 70 country codes its site lists.

Both sources are community-maintained and not authoritative. Read-only HTTPS
GETs with a descriptive User-Agent, per-request timeout and response size cap;
no API keys, telemetry, subprocesses or disk writes.
"""

from __future__ import annotations

import json
import math
import re
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from typing import Any

from hermes_sdk import Services

PLUGIN = "country-desk"
USER_AGENT = "EvaCountryDesk/0.1 (contact@example.invalid)"
DEFAULT_TIMEOUT_SECONDS = 20
MIN_TIMEOUT_SECONDS = 5
MAX_TIMEOUT_SECONDS = 120
MAX_BODY_BYTES = 8 * 1024 * 1024
VERIFIED_ON = "2027-01-02"

DATASET_URL = (
    "https://raw.githubusercontent.com/restcountries/restcountries/master/"
    "src/main/resources/countriesV3.1.json"
)
DATASET_FALLBACK_URL = (
    "https://cdn.jsdelivr.net/gh/restcountries/restcountries@master/"
    "src/main/resources/countriesV3.1.json"
)
LEGACY_API_URL = "https://restcountries.com/v3.1"
V5_API_URL = "https://api.restcountries.com/countries/v5"
POSTAL_BASE_URL = "https://api.zippopotam.us"
POSTAL_URL_TEMPLATE = "https://api.zippopotam.us/{country}/{postal_code}"

DATASET_PATH = "/restcountries/restcountries/master/src/main/resources/countriesV3.1.json"
DATASET_FALLBACK_PATH = (
    "/gh/restcountries/restcountries@master/src/main/resources/countriesV3.1.json"
)

DEFAULT_SEARCH_LIMIT = 20
MAX_SEARCH_LIMIT = 50
MAX_QUERY_CHARS = 100
MAX_NAME_CHARS = 100
MAX_REGION_CHARS = 60
MAX_POSTAL_CHARS = 16
MAX_POSTAL_PLACES = 50

_CODE_RE = re.compile(r"^(?:[A-Za-z]{2}|[A-Za-z]{3}|\d{3})$")
_POSTAL_PATH_RE = re.compile(r"^/[a-z]{2}/[^/]+$")
_POSTAL_RE = re.compile(r"^[A-Z0-9][A-Z0-9 -]*$")

# Zippopotam.us "Countries Supported" table (https://zippopotam.us/), 70 codes.
POSTAL_COUNTRIES: dict[str, str] = {
    "AD": "Andorra",
    "AR": "Argentina",
    "AS": "American Samoa",
    "AT": "Austria",
    "AU": "Australia",
    "BD": "Bangladesh",
    "BE": "Belgium",
    "BG": "Bulgaria",
    "BR": "Brazil",
    "CA": "Canada",
    "CH": "Switzerland",
    "CZ": "Czech Republic",
    "DE": "Germany",
    "DK": "Denmark",
    "DO": "Dominican Republic",
    "ES": "Spain",
    "FI": "Finland",
    "FO": "Faroe Islands",
    "FR": "France",
    "GB": "Great Britain",
    "GF": "French Guyana",
    "GG": "Guernsey",
    "GL": "Greenland",
    "GP": "Guadeloupe",
    "GT": "Guatemala",
    "GU": "Guam",
    "GY": "Guyana",
    "HR": "Croatia",
    "HU": "Hungary",
    "IM": "Isle of Man",
    "IN": "India",
    "IS": "Iceland",
    "IT": "Italy",
    "JE": "Jersey",
    "JP": "Japan",
    "LI": "Liechtenstein",
    "LK": "Sri Lanka",
    "LT": "Lithuania",
    "LU": "Luxembourg",
    "MC": "Monaco",
    "MD": "Moldavia",
    "MH": "Marshall Islands",
    "MK": "Macedonia",
    "MP": "Northern Mariana Islands",
    "MQ": "Martinique",
    "MX": "Mexico",
    "MY": "Malaysia",
    "NL": "Holland",
    "NO": "Norway",
    "NZ": "New Zealand",
    "PH": "Phillippines",
    "PK": "Pakistan",
    "PL": "Poland",
    "PM": "Saint Pierre and Miquelon",
    "PR": "Puerto Rico",
    "PT": "Portugal",
    "RE": "French Reunion",
    "RU": "Russia",
    "SE": "Sweden",
    "SI": "Slovenia",
    "SJ": "Svalbard & Jan Mayen Islands",
    "SK": "Slovak Republic",
    "SM": "San Marino",
    "TH": "Thailand",
    "TR": "Turkey",
    "US": "United States",
    "VA": "Vatican",
    "VI": "Virgin Islands",
    "YT": "Mayotte",
    "ZA": "South Africa",
}

CAVEATS = [
    "REST Countries data is community-maintained (not an official ISO/UN publication); "
    "verify legal, travel, tax, visa or business decisions against official government sources.",
    "The legacy restcountries.com/v3.1 HTTP API was retired in 2027 and returns a "
    "countries.version_deprecated error; v5 (api.restcountries.com/countries/v5) requires a "
    "bearer API key. This plugin reads the keyless v3.1 dataset JSON from the "
    "restcountries/restcountries GitHub repository instead, so dynamic fields such as "
    "population can lag the live world (repository last pushed 2026-06-17).",
    "Zippopotam.us is a community GeoNames-derived postal dataset, not a postal authority. "
    "Coverage, place names, state names and coordinates vary by country and may be incomplete "
    "or outdated; do not use it for mail delivery or formal address validation.",
    "Postal code formats vary: US uses 5-digit ZIP (ZIP+4 is not supported), Canada the first-3 "
    "FSA (e.g. M5V), Great Britain the outward code (e.g. SW1A), Czechia codes with a space "
    "(e.g. 100 00); full UK/CA codes such as SW1A 1AA or M5V 3L9 return 404. Submit the form "
    "the service stores and treat a 404 as 'no match' rather than proof the code is invalid.",
    "Calling codes are derived best-effort from the dataset's idd.root + suffixes fields; for "
    "countries listing many area-code suffixes the shared country root is returned (e.g. +1 for "
    "the US/Canada, +7 for Russia).",
]


def _verified_notes() -> list[str]:
    return [
        "2027-01-02: https://restcountries.com/v3.1/all (with or without fields) returned HTTP 301 "
        "to files-03.restcountries.com/countries.00/legacy.json, whose body was HTTP 200 with "
        "{\"success\": false, \"errors\": [{\"code\": \"countries.version_deprecated\", ...}]}. "
        "/v3.1/alpha/ca, /v3.1/name/canada and unknown codes gave the same deprecation payload.",
        "2027-01-02: https://restcountries.com/countries/v5 returned HTTP 401 "
        "general.auth_key_missing and https://api.restcountries.com/countries/v5 likewise needs "
        "Authorization: Bearer <key>; the documented public demo key returns one fixed Canada "
        "sample object (with data._demo notice) for any query, so it cannot back real lookups.",
        "2027-01-02: the keyless REST Countries v3.1 dataset JSON in the restcountries/restcountries "
        "GitHub repository answered HTTP 200 (1,475,287 bytes, 250 records) from both "
        "raw.githubusercontent.com and cdn.jsdelivr.net.",
        "2027-01-02: Zippopotam.us answered HTTP 200 for us/90210, ca/M5V, gb/SW1A, mx/06600, "
        "de/10115, fr/75001, au/2000, br/01000-000, in/110001, jp/100-0001 and cz/100 00 "
        "(space URL-encoded); unknown codes, gb/SW1A%201AA, ca/M5V%203L9, us/90210-1234 and "
        "nl/1234AB returned HTTP 404 with body {}.",
        "2027-01-02: the Zippopotam.us site listed 70 supported country codes; that table is "
        "embedded as the postal allowlist.",
    ]


class CountryError(RuntimeError):
    """One country or postal request that could not be answered."""

    def __init__(self, message: str, *, reason: str = "error", status: int | None = None) -> None:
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


# ── helpers ───────────────────────────────────────────────────────────────────


def _clean(value: Any) -> str:
    return " ".join(str(value or "").split())


def _clip(value: Any, limit: int) -> str:
    text = _clean(value)
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _fold(value: Any) -> str:
    """Case- and accent-insensitive comparison key."""
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return " ".join(text.casefold().split())


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _as_number(value: Any) -> int | float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            return None
        return value
    try:
        parsed = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    if not math.isfinite(parsed):
        return None
    return int(parsed) if parsed.is_integer() else parsed


def _as_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        parsed = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _safe_https(value: Any) -> str | None:
    text = str(value or "").strip()
    if not text or len(text) > 500 or not text.lower().startswith("https://"):
        return None
    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError:
        return None
    if not parsed.hostname:
        return None
    return text


def _error_message(raw: bytes) -> str:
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
        for key in ("message", "detail", "error", "info"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return _clip(value, 300)
        errors = data.get("errors")
        if isinstance(errors, list):
            parts: list[str] = []
            for item in errors:
                if isinstance(item, Mapping):
                    message = item.get("message")
                    if isinstance(message, str) and message.strip():
                        parts.append(message)
                elif isinstance(item, str) and item.strip():
                    parts.append(item)
            if parts:
                return _clip("; ".join(parts), 300)
        for key in ("title", "type"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return _clip(value, 300)
    return _clip(text, 300)


# ── validation ────────────────────────────────────────────────────────────────


def _validate_code(raw: Any) -> str:
    if not isinstance(raw, str):
        raise CountryError("code must be a 2- or 3-letter or 3-digit country code.", reason="invalid_code")
    text = raw.strip()
    if not _CODE_RE.fullmatch(text):
        raise CountryError(
            f"Invalid country code {text!r}; use ISO 3166-1 alpha-2 (CA), alpha-3 (CAN) or "
            "numeric ccn3 (124).",
            reason="invalid_code",
        )
    return text.upper() if not text.isdigit() else text


def _validate_name(raw: Any) -> str:
    if not isinstance(raw, str):
        raise CountryError("name must be a string.", reason="invalid_name")
    text = _clean(raw)
    if not text:
        raise CountryError("name must not be empty.", reason="invalid_name")
    if len(text) > MAX_NAME_CHARS:
        raise CountryError(f"name must be at most {MAX_NAME_CHARS} characters.", reason="invalid_name")
    if any(ord(ch) < 32 for ch in text):
        raise CountryError("name contains control characters.", reason="invalid_name")
    return text


def _validate_optional_query(raw: Any) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise CountryError("query must be a string.", reason="invalid_query")
    text = _clean(raw)
    if not text:
        raise CountryError("query must not be empty (omit it to skip the name filter).", reason="invalid_query")
    if len(text) > MAX_QUERY_CHARS:
        raise CountryError(f"query must be at most {MAX_QUERY_CHARS} characters.", reason="invalid_query")
    if any(ord(ch) < 32 for ch in text):
        raise CountryError("query contains control characters.", reason="invalid_query")
    return text


def _validate_optional_region(raw: Any) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise CountryError("region must be a string.", reason="invalid_region")
    text = _clean(raw)
    if not text:
        raise CountryError("region must not be empty (omit it to skip the region filter).", reason="invalid_region")
    if len(text) > MAX_REGION_CHARS:
        raise CountryError(f"region must be at most {MAX_REGION_CHARS} characters.", reason="invalid_region")
    if any(ord(ch) < 32 for ch in text):
        raise CountryError("region contains control characters.", reason="invalid_region")
    return text


def _validate_limit(limit: Any) -> int:
    if isinstance(limit, bool) or (isinstance(limit, float) and not limit.is_integer()):
        raise CountryError(
            f"limit must be between 1 and {MAX_SEARCH_LIMIT} (default {DEFAULT_SEARCH_LIMIT}).",
            reason="invalid_limit",
        )
    try:
        value = int(limit)
    except (TypeError, ValueError) as exc:
        raise CountryError(
            f"limit must be between 1 and {MAX_SEARCH_LIMIT} (default {DEFAULT_SEARCH_LIMIT}).",
            reason="invalid_limit",
        ) from exc
    if value < 1 or value > MAX_SEARCH_LIMIT:
        raise CountryError(
            f"limit must be between 1 and {MAX_SEARCH_LIMIT} (default {DEFAULT_SEARCH_LIMIT}).",
            reason="invalid_limit",
        )
    return value


def _validate_postal_code(raw: Any) -> str:
    if not isinstance(raw, str):
        raise CountryError("postal_code must be a string.", reason="invalid_postal")
    text = " ".join(raw.split()).upper()
    if not text:
        raise CountryError("postal_code must not be empty.", reason="invalid_postal")
    if len(text) > MAX_POSTAL_CHARS:
        raise CountryError(f"postal_code must be at most {MAX_POSTAL_CHARS} characters.", reason="invalid_postal")
    if not _POSTAL_RE.fullmatch(text) or text.endswith("-"):
        raise CountryError(
            "postal_code may contain only letters, digits, spaces and hyphens "
            "(e.g. 90210, M5V, SW1A, 100 00).",
            reason="invalid_postal",
        )
    return text


# ── HTTP ──────────────────────────────────────────────────────────────────────


def _allowed_url(url: str) -> bool:
    try:
        parsed = urllib.parse.urlsplit(str(url or ""))
        port = parsed.port
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    if (
        parsed.scheme != "https"
        or not host
        or parsed.username
        or parsed.password
        or port not in (None, 443)
    ):
        return False
    if host == "raw.githubusercontent.com":
        return parsed.path == DATASET_PATH and not parsed.query and not parsed.fragment
    if host == "cdn.jsdelivr.net":
        return parsed.path == DATASET_FALLBACK_PATH and not parsed.query and not parsed.fragment
    if host == "api.zippopotam.us":
        return bool(_POSTAL_PATH_RE.fullmatch(parsed.path)) and not parsed.fragment
    return False


def fetch_json(url: str, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> Any:
    """Send one HTTPS GET to an allowlisted country/postal source and parse JSON."""
    if not _allowed_url(url):
        raise CountryError(
            "Refusing a request that is not HTTPS to an allowlisted country/postal source.",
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
        detail = _error_message(error_raw) or str(getattr(exc, "reason", "") or "request failed")
        if status == 404:
            reason = "not_found"
        elif status == 429:
            reason = "rate_limited"
        else:
            reason = "http_error"
        raise CountryError(
            f"Country/postal source request failed (HTTP {status}): {detail}",
            reason=reason,
            status=status,
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        detail = str(getattr(exc, "reason", exc) or type(exc).__name__)
        raise CountryError(
            f"Country/postal source request failed (network error): {detail}",
            reason="network_error",
        ) from exc
    if len(raw) > MAX_BODY_BYTES:
        raise CountryError(
            "Country/postal response exceeded the size cap.", reason="response_too_large"
        )
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CountryError(
            "Country/postal source returned invalid JSON.", reason="invalid_response"
        ) from exc


def _fetch_dataset(services: Services) -> tuple[list[Mapping[str, Any]], str]:
    timeout = _timeout(services)
    last_error: CountryError | None = None
    for url in (DATASET_URL, DATASET_FALLBACK_URL):
        try:
            data = fetch_json(url, timeout)
        except CountryError as exc:
            last_error = exc
            continue
        if not isinstance(data, list) or not data:
            last_error = CountryError(
                "REST Countries dataset returned an unexpected payload.",
                reason="invalid_response",
            )
            continue
        records = [item for item in data if isinstance(item, Mapping)]
        if not records:
            last_error = CountryError(
                "REST Countries dataset contained no usable records.",
                reason="invalid_response",
            )
            continue
        return records, url
    raise last_error or CountryError(
        "Could not load the REST Countries dataset.", reason="network_error"
    )


# ── normalization ─────────────────────────────────────────────────────────────


def _calling_code(record: Mapping[str, Any]) -> str | None:
    idd = record.get("idd")
    if not isinstance(idd, Mapping):
        return None
    root = _clean(idd.get("root"))
    if not root.startswith("+") or len(root) > 3:
        return None
    raw_suffixes = idd.get("suffixes")
    suffixes = [_clean(s) for s in raw_suffixes if _clean(s)] if isinstance(raw_suffixes, list) else []
    if not suffixes:
        return root
    if len(suffixes) == 1:
        return root + suffixes[0]
    # Shared country roots (NANP +1, Russia/Kazakhstan +7) list many area codes.
    if root in ("+1", "+7"):
        return root
    lengths = {len(item) for item in suffixes}
    if len(lengths) > 1:
        return root + min(suffixes, key=len)
    return root + sorted(suffixes)[0]


def _normalize_country(record: Mapping[str, Any]) -> dict[str, Any] | None:
    name_block = record.get("name")
    if not isinstance(name_block, Mapping):
        return None
    name = _clean(name_block.get("common")) or _clean(name_block.get("official"))
    if not name:
        return None
    result: dict[str, Any] = {"name": name}
    official = _clean(name_block.get("official"))
    if official:
        result["official_name"] = official

    codes: dict[str, str] = {}
    cca2 = _clean(record.get("cca2")).upper()
    cca3 = _clean(record.get("cca3")).upper()
    ccn3 = _clean(record.get("ccn3"))
    if cca2:
        codes["cca2"] = cca2
    if cca3:
        codes["cca3"] = cca3
    if ccn3:
        codes["ccn3"] = ccn3
    result["codes"] = codes

    raw_capitals = record.get("capital")
    result["capital"] = (
        [_clean(item) for item in raw_capitals if _clean(item)]
        if isinstance(raw_capitals, list)
        else []
    )
    result["region"] = _clean(record.get("region"))
    subregion = _clean(record.get("subregion"))
    if subregion:
        result["subregion"] = subregion

    population = _as_int(record.get("population"))
    result["population"] = population if population is not None else 0
    area = _as_number(record.get("area"))
    result["area_km2"] = area if area is not None else 0

    raw_languages = record.get("languages")
    languages: list[str] = []
    if isinstance(raw_languages, Mapping):
        languages = sorted({_clean(v) for v in raw_languages.values() if _clean(v)})
    result["languages"] = languages

    currencies: list[dict[str, Any]] = []
    raw_currencies = record.get("currencies")
    if isinstance(raw_currencies, Mapping):
        for code in sorted(raw_currencies, key=lambda item: str(item).upper()):
            info = raw_currencies[code]
            if not isinstance(info, Mapping):
                continue
            item: dict[str, Any] = {
                "code": str(code).upper(),
                "name": _clean(info.get("name")) or str(code).upper(),
            }
            symbol = _clean(info.get("symbol"))
            if symbol:
                item["symbol"] = symbol
            currencies.append(item)
    result["currencies"] = currencies

    raw_timezones = record.get("timezones")
    result["timezones"] = (
        [_clean(item) for item in raw_timezones if _clean(item)]
        if isinstance(raw_timezones, list)
        else []
    )
    raw_borders = record.get("borders")
    result["borders"] = (
        [_clean(item).upper() for item in raw_borders if _clean(item)]
        if isinstance(raw_borders, list)
        else []
    )

    raw_latlng = record.get("latlng")
    if isinstance(raw_latlng, list) and len(raw_latlng) == 2:
        values = [_as_number(item) for item in raw_latlng]
        if all(value is not None for value in values):
            result["latlng"] = values

    flags = record.get("flags")
    if isinstance(flags, Mapping):
        png = _safe_https(flags.get("png"))
        svg = _safe_https(flags.get("svg"))
        if png:
            result["flag_png"] = png
        if svg:
            result["flag_svg"] = svg
    maps = record.get("maps")
    if isinstance(maps, Mapping):
        map_url = _safe_https(maps.get("googleMaps")) or _safe_https(
            maps.get("openStreetMaps")
        )
        if map_url:
            result["map_url"] = map_url
    car = record.get("car")
    if isinstance(car, Mapping):
        side = _clean(car.get("side")).lower()
        if side in ("left", "right"):
            result["driving_side"] = side
    calling_code = _calling_code(record)
    if calling_code:
        result["calling_code"] = calling_code
    return result


def _summary(record: Mapping[str, Any]) -> dict[str, Any] | None:
    name_block = record.get("name")
    if not isinstance(name_block, Mapping):
        return None
    name = _clean(name_block.get("common")) or _clean(name_block.get("official"))
    if not name:
        return None
    summary: dict[str, Any] = {
        "name": name,
        "cca2": _clean(record.get("cca2")).upper(),
        "cca3": _clean(record.get("cca3")).upper(),
    }
    raw_capitals = record.get("capital")
    summary["capital"] = (
        [_clean(item) for item in raw_capitals if _clean(item)]
        if isinstance(raw_capitals, list)
        else []
    )
    summary["region"] = _clean(record.get("region"))
    subregion = _clean(record.get("subregion"))
    if subregion:
        summary["subregion"] = subregion
    population = _as_int(record.get("population"))
    summary["population"] = population if population is not None else 0
    return summary


# ── lookup ────────────────────────────────────────────────────────────────────


def lookup(services: Services, code: Any = None, name: Any = None) -> dict[str, Any]:
    """Look up one country by ISO code (alpha-2, alpha-3, ccn3) or by name."""
    if code is None and name is None:
        raise CountryError("Provide a country code or name.", reason="invalid_input")
    if code is not None and name is not None:
        raise CountryError("Provide either code or name, not both.", reason="invalid_input")
    token: str | None = None
    wanted = ""
    if code is not None:
        token = _validate_code(code)
    else:
        wanted = _validate_name(name)

    records, source_url = _fetch_dataset(services)
    match: Mapping[str, Any] | None = None
    if token is not None:
        for record in records:
            cca2 = _clean(record.get("cca2")).upper()
            cca3 = _clean(record.get("cca3")).upper()
            ccn3 = _clean(record.get("ccn3"))
            if token in (cca2, cca3, ccn3) and token:
                match = record
                break
    else:
        needle = _fold(wanted)
        exact: list[Mapping[str, Any]] = []
        partial: list[Mapping[str, Any]] = []
        for record in records:
            name_block = record.get("name")
            if not isinstance(name_block, Mapping):
                continue
            common = _clean(name_block.get("common"))
            official = _clean(name_block.get("official"))
            folded = [key for key in (_fold(common), _fold(official)) if key]
            if needle in folded:
                exact.append(record)
            elif any(needle in key for key in folded):
                partial.append(record)
        candidates = exact or partial
        if not candidates:
            raise CountryError(f"Country not found: {wanted!r}.", reason="not_found")
        if len(candidates) > 1:
            common_exact = [
                record
                for record in candidates
                if _fold((record.get("name") or {}).get("common")) == needle
            ]
            if len(common_exact) == 1:
                candidates = common_exact
            else:
                names = sorted(
                    {
                        _clean((record.get("name") or {}).get("common"))
                        for record in candidates
                        if isinstance(record.get("name"), Mapping)
                        and _clean((record.get("name") or {}).get("common"))
                    }
                )
                shown = ", ".join(names[:5])
                more = f" (+{len(names) - 5} more)" if len(names) > 5 else ""
                raise CountryError(
                    f"Ambiguous country name {wanted!r}; matches: {shown}{more}. "
                    "Use a country code or a fuller name.",
                    reason="ambiguous",
                )
        match = candidates[0]

    if match is None:
        raise CountryError(f"Country not found: {token or wanted!r}.", reason="not_found")
    normalized = _normalize_country(match)
    if normalized is None:
        raise CountryError(
            "REST Countries dataset record was malformed.", reason="invalid_response"
        )
    result: dict[str, Any] = {
        "ok": True,
        "service": "lookup",
        **normalized,
        "source": "restcountries-dataset",
        "source_url": source_url,
    }
    return result


# ── search ────────────────────────────────────────────────────────────────────


def search(
    services: Services,
    query: Any = None,
    region: Any = None,
    limit: Any = DEFAULT_SEARCH_LIMIT,
) -> dict[str, Any]:
    """Search countries by name substring and/or region, capped at 50 results."""
    query_text = _validate_optional_query(query)
    region_text = _validate_optional_region(region)
    capped = _validate_limit(limit)
    records, source_url = _fetch_dataset(services)
    needle = _fold(query_text) if query_text else None
    region_key = _fold(region_text) if region_text else None

    matched: list[dict[str, Any]] = []
    for record in records:
        name_block = record.get("name")
        if not isinstance(name_block, Mapping):
            continue
        common = _clean(name_block.get("common"))
        official = _clean(name_block.get("official"))
        if needle is not None and needle not in _fold(common) and needle not in _fold(official):
            continue
        if region_key is not None and _fold(record.get("region")) != region_key:
            continue
        summary = _summary(record)
        if summary is not None:
            matched.append(summary)
    matched.sort(key=lambda item: (_fold(item["name"]), item["cca2"]))
    total_matched = len(matched)
    results = matched[:capped]
    result: dict[str, Any] = {
        "ok": True,
        "service": "search",
        "query": query_text,
        "region": region_text,
        "limit": capped,
        "count": len(results),
        "total_matched": total_matched,
        "results": results,
        "source": "restcountries-dataset",
        "source_url": source_url,
    }
    if not results:
        result["note"] = "No countries matched these filters."
    return result


# ── postal ────────────────────────────────────────────────────────────────────


def postal_lookup(services: Services, country_code: Any, postal_code: Any) -> dict[str, Any]:
    """Look up places for a postal code with Zippopotam.us (70-country allowlist)."""
    if not isinstance(country_code, str):
        raise CountryError(
            "country_code must be a two-letter country code (e.g. US, CA, GB, MX).",
            reason="invalid_country",
        )
    code = country_code.strip().upper()
    if len(code) != 2 or not code.isalpha() or code not in POSTAL_COUNTRIES:
        raise CountryError(
            f"Unsupported country code {code or country_code!r} for postal lookup; "
            f"Zippopotam.us covers {len(POSTAL_COUNTRIES)} country codes "
            "(use country_status for the allowlist).",
            reason="invalid_country",
        )
    normalized_code = _validate_postal_code(postal_code)
    url = f"{POSTAL_BASE_URL}/{code.lower()}/{urllib.parse.quote(normalized_code, safe='')}"
    try:
        data = fetch_json(url, _timeout(services))
    except CountryError as exc:
        if exc.reason == "not_found":
            raise CountryError(
                f"No places found for postal code {normalized_code!r} in {code}.",
                reason="not_found",
                status=exc.status or 404,
            ) from exc
        raise
    if not isinstance(data, Mapping):
        raise CountryError(
            "Zippopotam.us returned an unexpected payload.", reason="invalid_response"
        )
    raw_places = data.get("places")
    if not isinstance(raw_places, list):
        raise CountryError(
            "Zippopotam.us returned an unexpected payload.", reason="invalid_response"
        )
    places: list[dict[str, Any]] = []
    for item in raw_places:
        if not isinstance(item, Mapping):
            continue
        place_name = _clean(item.get("place name") or item.get("name"))
        if not place_name:
            continue
        place: dict[str, Any] = {"name": place_name}
        state = _clean(item.get("state"))
        if state:
            place["state"] = state
        state_abbr = _clean(item.get("state abbreviation"))
        if state_abbr:
            place["state_abbr"] = state_abbr
        latitude = _as_float(item.get("latitude"))
        if latitude is not None:
            place["lat"] = latitude
        longitude = _as_float(item.get("longitude"))
        if longitude is not None:
            place["lon"] = longitude
        places.append(place)
    if not places:
        raise CountryError(
            f"No places found for postal code {normalized_code!r} in {code}.",
            reason="not_found",
            status=404,
        )
    truncated = len(places) > MAX_POSTAL_PLACES
    if truncated:
        places = places[:MAX_POSTAL_PLACES]
    country_name = _clean(data.get("country")) or POSTAL_COUNTRIES[code]
    post_code = _clean(data.get("post code")) or normalized_code
    result: dict[str, Any] = {
        "ok": True,
        "service": "postal",
        "country": country_name,
        "country_code": code,
        "postal_code": post_code,
        "count": len(places),
        "places": places,
        "source": "zippopotam",
        "source_url": url,
    }
    if truncated:
        result["note"] = (
            f"Showing the first {MAX_POSTAL_PLACES} of {len(raw_places)} places."
        )
    return result


# ── status ────────────────────────────────────────────────────────────────────


def status(services: Services) -> dict[str, Any]:
    """Report endpoints, coverage, limits and caveats (no network)."""
    return {
        "ok": True,
        "plugin": PLUGIN,
        "keyless": True,
        "timeout_seconds": _timeout(services),
        "sources": {
            "countries": DATASET_URL,
            "countries_fallback": DATASET_FALLBACK_URL,
            "countries_legacy_api": f"{LEGACY_API_URL} (retired; returns countries.version_deprecated)",
            "countries_v5": f"{V5_API_URL} (requires an API key)",
            "postal": POSTAL_URL_TEMPLATE,
        },
        "coverage": {
            "countries": "250 records (REST Countries v3.1 dataset snapshot)",
            "postal_countries": len(POSTAL_COUNTRIES),
            "postal_country_codes": sorted(POSTAL_COUNTRIES),
        },
        "limits": {
            "search_default_limit": DEFAULT_SEARCH_LIMIT,
            "search_max_limit": MAX_SEARCH_LIMIT,
            "max_query_chars": MAX_QUERY_CHARS,
            "max_name_chars": MAX_NAME_CHARS,
            "max_region_chars": MAX_REGION_CHARS,
            "postal_max_chars": MAX_POSTAL_CHARS,
            "postal_max_places": MAX_POSTAL_PLACES,
            "max_body_bytes": MAX_BODY_BYTES,
        },
        "caveats": list(CAVEATS),
        "verified": VERIFIED_ON,
        "verified_notes": _verified_notes(),
        "notes": [
            "Read-only HTTPS GET requests using Python stdlib urllib to raw.githubusercontent.com / "
            "cdn.jsdelivr.net (REST Countries v3.1 dataset) and api.zippopotam.us with a descriptive "
            f"User-Agent ({USER_AGENT}), per-request timeout and 8 MiB response cap; no API keys, "
            "telemetry, subprocesses or disk writes.",
            "country_lookup accepts alpha-2, alpha-3 or numeric ccn3 codes, or a common/official "
            "name (exact match first, then a unique substring; ambiguous names return "
            "reason=ambiguous and list the candidates).",
            "country_search matches name substrings case- and accent-insensitively, filters by "
            "exact region name (Africa, Americas, Antarctic, Asia, Europe, Oceania) and caps at "
            f"{MAX_SEARCH_LIMIT} results (default {DEFAULT_SEARCH_LIMIT}).",
            "postal_lookup validates the country against the embedded 70-code Zippopotam.us "
            "allowlist, uppercases and URL-encodes the postal code, and caps places at "
            f"{MAX_POSTAL_PLACES}; unknown codes return reason=not_found.",
        ],
    }
