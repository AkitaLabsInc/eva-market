"""Canadian emergency-room wait times and closures for the er-wait plugin.

Two sources are used:

* **Alberta Health Services (AHS)** — official, keyless JSON feed at
  ``https://www.albertahealthservices.ca/Webapps/WaitTimes/api/waittimes``.
  Verified live 2027-01-02: an object keyed by seven city zones, each holding
  ``Emergency`` and ``Urgent`` lists of rows with ``Name``, ``Category``
  (row values ``Emergency`` or ``Urgent Care``),
  ``WaitTime`` ("X hr Y min" or "Wait times unavailable"), ``URL``, ``Note``,
  ``TimesUnavailable``, ``Address``, ``GoogleMapsLinkDirection``,
  ``SiteId``, ``SplitFacility``, ``SiteClosingSoon`` and ``SiteOpen``.
  ``SiteOpen`` was false for every row when probed and is ignored.
* **ERstat API v1** — third-party public API (not an official health
  authority) at ``https://erstat.ca/api/v1``. Its OpenAPI document
  (``/api/v1/openapi.json``) lists ``GET /closures`` and ``GET /coverage``
  (free key), ``GET /waits`` (research or commercial key) and
  ``GET /history`` (commercial licence). Keyless probes on 2027-01-02 returned
  HTTP 401 for closures/coverage and HTTP 403 for waits. Wait rows carry
  ``name``, ``city``, ``province``, ``lat``, ``lng``, ``status``,
  ``status_message``, ``basis`` and ``wait_minutes``.

Ontario Health's time-spent reporting page is a web page with no clean public
JSON API found, so it is linked in status only and never scraped.

Production transport is stdlib ``urllib`` only (HTTPS GET, per-request timeout,
descriptive User-Agent, ``urlencode``, 4 MiB response cap). Tests inject a
``fetcher(url, headers)`` returning decoded JSON or monkeypatch
``urllib.request.urlopen``. Data is informational, never medical advice.
"""
from __future__ import annotations

import gzip
import hashlib
import html
import json
import math
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from typing import Any, Callable

VERSION = "0.1.0"
USER_AGENT = "Eva ER Wait/0.1 (contact@example.invalid)"
VERIFIED_ON = "2027-01-02"

AHS_URL = "https://www.albertahealthservices.ca/Webapps/WaitTimes/api/waittimes"
AHS_PAGE = "https://www.albertahealthservices.ca/waittimes/waittimes.aspx"
ERSTAT_BASE = "https://erstat.ca/api/v1"
ERSTAT_SITE = "https://erstat.ca"
ERSTAT_OPENAPI = f"{ERSTAT_BASE}/openapi.json"
ERSTAT_DEVELOPERS = "https://erstat.ca/developers"
ERSTAT_ACCOUNT = "https://erstat.ca/account"
ERSTAT_LICENSING = "https://erstat.ca/licensing"
ERSTAT_EMBED = "https://erstat.ca/embed"
ONTARIO_URL = (
    "https://ontariohealth.ca/system/reporting/performance/"
    "time-spent-in-emergency-departments"
)

KEY_SETTING = "erstat_api_key"
KEY_ENV = "ERSTAT_API_KEY"

MAX_BODY_BYTES = 4 * 1024 * 1024
MAX_HOSPITALS_LIMIT = 25
MAX_CLOSURES_LIMIT = 50
MAX_RADIUS_KM = 100.0
DEFAULT_NOW_RADIUS_KM = 50.0
DEFAULT_TIMEOUT_SECONDS = 15
DEFAULT_CACHE_TTL_SECONDS = 60

PROVINCES = (
    "AB", "BC", "MB", "NB", "NL", "NS", "NT", "NU", "ON", "PE", "QC", "SK", "YT",
)
PROVINCE_NAMES = {
    "AB": "Alberta",
    "BC": "British Columbia",
    "MB": "Manitoba",
    "NB": "New Brunswick",
    "NL": "Newfoundland and Labrador",
    "NS": "Nova Scotia",
    "NT": "Northwest Territories",
    "NU": "Nunavut",
    "ON": "Ontario",
    "PE": "Prince Edward Island",
    "QC": "Quebec",
    "SK": "Saskatchewan",
    "YT": "Yukon",
}
PROVINCE_ALIASES = {name.casefold(): code for code, name in PROVINCE_NAMES.items()}
PROVINCE_ALIASES.update({
    "p.e.i.": "PE",
    "pei": "PE",
    "newfoundland": "NL",
    "labrador": "NL",
    "northwest territories": "NT",
    "nwt": "NT",
})

CITY_BY_ZONE = {
    "Calgary": "Calgary",
    "Edmonton": "Edmonton",
    "RedDeer": "Red Deer",
    "Lethbridge": "Lethbridge",
    "MedicineHat": "Medicine Hat",
    "GrandePrairie": "Grande Prairie",
    "FortMcMurray": "Fort McMurray",
}

ERSTAT_STATUSES = {"open", "closed", "disruption", "unknown"}
ERSTAT_BASIS = {"live", "predicted", "typical", "closed", "none"}
CLOSURE_STATUSES = {"closed", "disruption"}

DEFAULTS: dict[str, Any] = {
    "request_timeout_seconds": DEFAULT_TIMEOUT_SECONDS,
    "cache_ttl_seconds": DEFAULT_CACHE_TTL_SECONDS,
    KEY_SETTING: "",
}

AHS_ATTRIBUTION = (
    "Alberta Health Services — Emergency Department Wait Times "
    f"({AHS_URL})"
)
DEFAULT_ERSTAT_ATTRIBUTION = (
    "Data from ERstat (https://erstat.ca). Free for non-commercial use with "
    "attribution."
)
DISCLAIMERS = [
    "Not medical advice. In an emergency call 911 (or 811 for health advice in Canada).",
    "Wait times are estimates: they may lag, be unavailable or change quickly, and triage decides who is seen first.",
    "Alberta Health Services estimates run from triage assessment to being seen by a physician — not total ED time — and do not apply to critically ill or injured patients.",
    "ERstat is a third-party public API, not an official health authority; it requires an API key and modelled waits are flagged by basis.",
    "Ontario Health data is link-only (not scraped) and is not included in results.",
]

_HTML_BR_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
_TAG_RE = re.compile(r"<[^>]+>")
_LATLON_RE = re.compile(r"query=(-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?)")
_HOURS_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:hours?|hrs?|h)\b")
_MINUTES_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:minutes?|mins?)\b")
_NONWORD_RE = re.compile(r"[^a-z0-9]+")

Fetcher = Callable[[str, dict[str, str]], Any]
_MISSING = object()
_CACHE: dict[str, tuple[float, Any]] = {}
_CACHE_LOCK = threading.Lock()


class ERWaitError(RuntimeError):
    """An expected failure returned to the model as a ToolError."""

    def __init__(
        self,
        message: str,
        *,
        reason: str = "error",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.details = details or {}


def clear_cache() -> None:
    """Drop every in-process cached payload (used by tests and manual refresh)."""
    with _CACHE_LOCK:
        _CACHE.clear()


def iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _num(value: Any) -> float | int | None:
    """Parse a number defensively; accept numeric strings and comma decimals."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if text.count(",") == 1 and "." not in text:
            text = text.replace(",", ".")
        value = text
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return int(number) if number.is_integer() else number


def _int_or_none(value: Any) -> int | None:
    number = _num(value)
    if number is None or not float(number).is_integer():
        return None
    return int(number)


def _bool_text(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    text = _clean(value)
    if text is None:
        return None
    lowered = text.lower()
    if lowered in ("true", "1", "yes", "y"):
        return True
    if lowered in ("false", "0", "no", "n"):
        return False
    return None


def _html_text(value: Any) -> str | None:
    text = "" if value is None else str(value)
    text = _HTML_BR_RE.sub("; ", text)
    text = _TAG_RE.sub(" ", text)
    return _clean(html.unescape(text))


def _coord_or_none(value: Any, low: float, high: float) -> float | None:
    number = _num(value)
    if number is None:
        return None
    f = float(number)
    if low <= f <= high:
        return f
    return None


def normalize_province(value: Any) -> str | None:
    """Return a two-letter Canadian province/territory code, or None if empty."""
    text = _clean(value)
    if not text:
        return None
    upper = text.upper()
    if upper in PROVINCES:
        return upper
    key = " ".join(text.casefold().replace(".", "").split())
    return PROVINCE_ALIASES.get(key)


def _province_param(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str) and not value.strip():
        return None
    code = normalize_province(value)
    if code is None:
        raise ERWaitError(
            "province must be a two-letter Canadian province/territory code "
            "(e.g. AB, ON, BC, QC), or a full province name.",
            reason="invalid_province",
        )
    return code


def _facility_key(row: dict[str, Any]) -> str:
    province = _clean(row.get("province")) or ""
    name = _NONWORD_RE.sub("", (_clean(row.get("facility_name")) or "").casefold())
    return f"{province}|{name}"


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in kilometres between two WGS84 points."""
    radius = 6371.0088
    p1 = math.radians(float(lat1))
    p2 = math.radians(float(lat2))
    dp = p2 - p1
    dl = math.radians(float(lon2) - float(lon1))
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    a = min(1.0, max(0.0, a))
    return 2 * radius * math.asin(math.sqrt(a))


def _parse_ahs_wait(value: Any) -> int | None:
    """Parse AHS ``WaitTime`` like ``"1 hr 29 min"`` into minutes.

    ``"Wait times unavailable"`` (and anything unparseable) becomes None; the
    plugin never invents a wait time.
    """
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        number = _num(value)
        return int(number) if number is not None and number >= 0 else None
    text = _clean(value)
    if not text:
        return None
    lowered = text.lower()
    if "unavailable" in lowered or lowered in ("n/a", "na", "none", "--"):
        return None
    # Treat a comma decimal ("1,5 hr") as a decimal point before matching.
    lowered = re.sub(r"(\d),(\d)", r"\1.\2", lowered)
    hours = 0.0
    minutes = 0.0
    found = False
    hours_match = _HOURS_RE.search(lowered)
    if hours_match:
        hours = float(hours_match.group(1))
        found = True
    minutes_match = _MINUTES_RE.search(lowered)
    if minutes_match:
        minutes = float(minutes_match.group(1))
        found = True
    if not found:
        number = _num(lowered)
        if number is not None and number >= 0:
            return int(round(number))
        return None
    total = hours * 60.0 + minutes
    if total < 0:
        return None
    return int(round(total))


def _parse_latlon(link: Any) -> tuple[float | None, float | None]:
    text = urllib.parse.unquote(str(link or ""))
    match = _LATLON_RE.search(text)
    if not match:
        return None, None
    lat = _coord_or_none(match.group(1), -90.0, 90.0)
    lon = _coord_or_none(match.group(2), -180.0, 180.0)
    return lat, lon


def _safe_source_url(value: Any, fallback: str) -> str:
    text = _clean(value)
    if text and text.lower().startswith("https://"):
        return text
    return fallback


def _is_urgent(row: dict[str, Any]) -> bool:
    """True for AHS urgent-care rows (Category is "Urgent Care" live)."""
    category = _clean(row.get("category")) or ""
    return "urgent" in category.casefold()


def normalize_ahs_row(zone: str, row: dict[str, Any]) -> dict[str, Any] | None:
    """Normalize one AHS wait-times row into the plugin's stable shape."""
    name = _clean(row.get("Name"))
    if not name:
        return None
    lat, lon = _parse_latlon(row.get("GoogleMapsLinkDirection"))
    wait = _parse_ahs_wait(row.get("WaitTime"))
    unavailable = _bool_text(row.get("TimesUnavailable")) is True
    status = "open" if wait is not None else "unknown"
    note = _html_text(row.get("Note"))
    notes_parts: list[str] = []
    if note:
        notes_parts.append(note)
    if wait is None and (unavailable or "unavailable" not in (note or "").casefold()):
        if "unavailable" not in " ".join(notes_parts).casefold():
            notes_parts.append("Wait times unavailable")
    category = _clean(row.get("Category"))
    return {
        "province": "AB",
        "facility_name": name,
        "city": CITY_BY_ZONE.get(zone, zone),
        "lat": lat,
        "lon": lon,
        "distance_km": None,
        "wait_minutes": wait,
        "status": status,
        "category": category,
        "basis": "published" if wait is not None else None,
        "notes": "; ".join(notes_parts) or None,
        "updated": None,
        "source": "ahs",
        "source_url": _safe_source_url(row.get("URL"), AHS_PAGE),
    }


def parse_ahs_payload(payload: Any) -> list[dict[str, Any]]:
    """Validate and normalize the AHS wait-times JSON document."""
    if not isinstance(payload, dict):
        raise ERWaitError(
            "ahs wait times: unexpected response format (expected a JSON object).",
            reason="bad_upstream_response",
        )
    rows: list[dict[str, Any]] = []
    saw_list = False
    for zone, categories in payload.items():
        if not isinstance(categories, dict):
            continue
        for _category, items in categories.items():
            if not isinstance(items, list):
                continue
            saw_list = True
            for item in items:
                if isinstance(item, dict):
                    normalized = normalize_ahs_row(str(zone), item)
                    if normalized is not None:
                        rows.append(normalized)
    if not saw_list and payload:
        raise ERWaitError(
            "ahs wait times: unexpected response format (no category lists found).",
            reason="bad_upstream_response",
        )
    return rows


def normalize_erstat_wait(row: dict[str, Any]) -> dict[str, Any] | None:
    """Normalize one ERstat ``/waits`` row into the plugin's stable shape."""
    name = _clean(row.get("name"))
    if not name:
        return None
    province = normalize_province(row.get("province"))
    if province is None:
        raw_province = _clean(row.get("province"))
        province = raw_province.upper() if raw_province else None
    status = (_clean(row.get("status")) or "unknown").lower()
    if status not in ERSTAT_STATUSES:
        status = "unknown"
    basis = _clean(row.get("basis"))
    basis = basis.lower() if basis else None
    if basis not in ERSTAT_BASIS:
        basis = None
    wait = _int_or_none(row.get("wait_minutes"))
    if wait is not None and wait < 0:
        wait = None
    if status in CLOSURE_STATUSES:
        wait = None
    notes = _clean(row.get("status_message"))
    if wait is None and status not in CLOSURE_STATUSES and not notes:
        notes = (
            f"No current wait published (basis {basis})."
            if basis
            else "No current wait published."
        )
    updated = (
        _clean(row.get("updated_at"))
        or _clean(row.get("live_updated_at"))
        or _clean(row.get("predicted_at"))
    )
    return {
        "province": province,
        "facility_name": name,
        "city": _clean(row.get("city")),
        "lat": _coord_or_none(row.get("lat"), -90.0, 90.0),
        "lon": _coord_or_none(row.get("lng"), -180.0, 180.0),
        "distance_km": None,
        "wait_minutes": wait,
        "status": status,
        "category": None,
        "basis": basis,
        "notes": notes,
        "updated": updated,
        "source": "erstat",
        "source_url": f"{ERSTAT_SITE}/",
    }


def normalize_erstat_closure(row: dict[str, Any]) -> dict[str, Any] | None:
    name = _clean(row.get("name"))
    if not name:
        return None
    province = normalize_province(row.get("province"))
    if province is None:
        raw_province = _clean(row.get("province"))
        province = raw_province.upper() if raw_province else None
    status = (_clean(row.get("status")) or "disruption").lower()
    if status not in CLOSURE_STATUSES:
        status = "disruption"
    return {
        "facility_name": name,
        "province": province,
        "city": _clean(row.get("city")),
        "status": status,
        "details": _clean(row.get("message")),
        "updated": _clean(row.get("updated_at")),
        "expected_reopen": _clean(row.get("expected_reopen")),
        "source": "erstat",
        "source_url": f"{ERSTAT_SITE}/",
    }


def _decode_json(body: bytes) -> Any:
    if body[:2] == b"\x1f\x8b":
        try:
            body = gzip.decompress(body)
        except OSError as exc:
            raise ERWaitError(
                "Upstream sent an unreadable gzip response.",
                reason="bad_upstream_response",
            ) from exc
    if len(body) > MAX_BODY_BYTES:
        raise ERWaitError("Response too large.", reason="too_large")
    try:
        return json.loads(body.decode("utf-8", "replace"))
    except (ValueError, TypeError) as exc:
        raise ERWaitError(
            "Upstream response was not valid JSON.",
            reason="bad_upstream_response",
        ) from exc


def _redact(text: Any, key: str) -> str:
    out = str(text)
    if key:
        out = out.replace(key, "[redacted]")
    return out


class ERWaitStore:
    def __init__(
        self,
        services: Any,
        *,
        fetcher: Fetcher | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._services = services
        self._fetcher = fetcher
        self._clock = clock
        self._settings = self._read_settings()

    # -- settings -------------------------------------------------------------

    def _read_settings(self) -> dict[str, Any]:
        out = dict(DEFAULTS)
        settings = getattr(self._services, "settings", None)
        if settings is None:
            return out
        for key, default in DEFAULTS.items():
            try:
                value = settings.get(key, default)
            except Exception:  # noqa: BLE001 - settings boundary
                continue
            if value is not None:
                out[key] = value
        return out

    def _setting(self, key: str) -> Any:
        return self._settings.get(key, DEFAULTS[key])

    def _int_setting(self, key: str, default: int, low: int, high: int) -> int:
        raw = _num(self._setting(key))
        if raw is None or not float(raw).is_integer():
            value = default
        else:
            value = int(raw)
        return max(low, min(high, value))

    def _timeout(self) -> float:
        return float(
            self._int_setting(
                "request_timeout_seconds", DEFAULT_TIMEOUT_SECONDS, 1, 120
            )
        )

    def _cache_ttl(self) -> int:
        return self._int_setting(
            "cache_ttl_seconds", DEFAULT_CACHE_TTL_SECONDS, 0, 3600
        )

    def _api_key_info(self) -> tuple[str, str]:
        """Return ``(key, source)`` without exposing the key in status output."""
        setting = str(self._setting(KEY_SETTING) or "").strip()
        if setting:
            return setting, "settings"
        try:
            env = str(os.environ.get(KEY_ENV) or "").strip()
        except Exception:  # noqa: BLE001 - environment boundary
            env = ""
        if env:
            return env, "env"
        return "", "none"

    def _require_erstat_key(self) -> str:
        key, _source = self._api_key_info()
        if not key:
            raise ERWaitError(
                "ERstat API key not configured. ERstat (third-party) needs a "
                "free key for closures/coverage and a research or commercial "
                f"key for live waits: create one at {ERSTAT_ACCOUNT}, then set "
                f"{KEY_SETTING} in plugin settings or {KEY_ENV}.",
                reason="erstat_key_missing",
            )
        return key

    # -- cache ----------------------------------------------------------------

    def _url_cache_key(self, url: str, key: str = "") -> str:
        if not key:
            return f"url:{url}"
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]
        return f"url:{url}|k:{digest}"

    def _cache_get(self, key: str) -> Any:
        if self._cache_ttl() <= 0:
            return _MISSING
        with _CACHE_LOCK:
            entry = _CACHE.get(key)
            if entry is None:
                return _MISSING
            expires, value = entry
            if expires <= self._clock():
                _CACHE.pop(key, None)
                return _MISSING
            return value

    def _cache_put(self, key: str, value: Any) -> None:
        if self._cache_ttl() <= 0:
            return
        with _CACHE_LOCK:
            _CACHE[key] = (self._clock() + self._cache_ttl(), value)

    # -- HTTP -----------------------------------------------------------------

    def _http_error(self, source: str, code: int) -> ERWaitError:
        if source.startswith("erstat"):
            if code == 401:
                return ERWaitError(
                    "ERstat rejected the API key (HTTP 401). Check "
                    f"{KEY_SETTING} / {KEY_ENV}; free keys: {ERSTAT_ACCOUNT}.",
                    reason="erstat_key_invalid",
                )
            if code == 403:
                return ERWaitError(
                    "ERstat requires a research or commercial key for this "
                    f"endpoint (HTTP 403). See {ERSTAT_LICENSING}.",
                    reason="erstat_key_insufficient",
                )
            if code == 429:
                return ERWaitError(
                    "ERstat rate limit exceeded (HTTP 429); slow down requests "
                    "and retry later.",
                    reason="rate_limited",
                )
        if code == 404:
            return ERWaitError(f"{source}: HTTP 404 (not found)", reason="http")
        return ERWaitError(f"{source}: HTTP {code}", reason="http")

    def _fetch_json(self, source: str, url: str, *, key: str = "") -> Any:
        cache_key = self._url_cache_key(url, key)
        cached = self._cache_get(cache_key)
        if cached is not _MISSING:
            return cached

        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if key:
            headers["X-API-Key"] = key

        if self._fetcher is not None:
            try:
                payload = self._fetcher(url, dict(headers))
            except ERWaitError as exc:
                raise ERWaitError(
                    _redact(str(exc), key), reason=exc.reason, details=exc.details
                ) from exc
            except urllib.error.HTTPError as exc:
                raise self._http_error(source, int(exc.code)) from exc
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise ERWaitError(
                    _redact(f"{source}: request failed ({type(exc).__name__})", key),
                    reason="network",
                ) from exc
        else:
            request = urllib.request.Request(url, headers=headers, method="GET")
            try:
                with urllib.request.urlopen(
                    request, timeout=self._timeout()
                ) as response:
                    body = response.read(MAX_BODY_BYTES + 1)
                    if len(body) > MAX_BODY_BYTES:
                        raise ERWaitError(
                            f"{source}: response too large", reason="too_large"
                        )
                    payload = _decode_json(body)
            except ERWaitError:
                raise
            except urllib.error.HTTPError as exc:
                raise self._http_error(source, int(exc.code)) from exc
            except (urllib.error.URLError, OSError, TimeoutError) as exc:
                raise ERWaitError(
                    _redact(f"{source}: network error ({type(exc).__name__})", key),
                    reason="network",
                ) from exc
            except (ValueError, TypeError) as exc:
                raise ERWaitError(
                    f"{source}: response was not valid JSON",
                    reason="bad_upstream_response",
                ) from exc

        self._cache_put(cache_key, payload)
        return payload

    # -- AHS ------------------------------------------------------------------

    def ahs_hospitals(self) -> list[dict[str, Any]]:
        payload = self._fetch_json("ahs wait times", AHS_URL)
        return parse_ahs_payload(payload)

    # -- ERstat ---------------------------------------------------------------

    def erstat_waits(
        self, province: str | None = None
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        key = self._require_erstat_key()
        params = {"province": province} if province else {}
        url = f"{ERSTAT_BASE}/waits"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        payload = self._fetch_json("erstat waits", url, key=key)
        if not isinstance(payload, dict) or not isinstance(
            payload.get("hospitals"), list
        ):
            raise ERWaitError(
                "erstat waits: unexpected response format (missing hospitals list).",
                reason="bad_upstream_response",
            )
        rows = [
            normalized
            for normalized in (
                normalize_erstat_wait(item)
                for item in payload["hospitals"]
                if isinstance(item, dict)
            )
            if normalized is not None
        ]
        meta = {
            "attribution": _clean(payload.get("attribution")),
            "generated_at": _clean(payload.get("generated_at")),
            "count": _int_or_none(payload.get("count")),
        }
        return rows, meta

    def erstat_closures(
        self, province: str | None = None
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        key = self._require_erstat_key()
        params = {"province": province} if province else {}
        url = f"{ERSTAT_BASE}/closures"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        payload = self._fetch_json("erstat closures", url, key=key)
        if not isinstance(payload, dict) or not isinstance(
            payload.get("closures"), list
        ):
            raise ERWaitError(
                "erstat closures: unexpected response format (missing closures list).",
                reason="bad_upstream_response",
            )
        rows = [
            normalized
            for normalized in (
                normalize_erstat_closure(item)
                for item in payload["closures"]
                if isinstance(item, dict)
            )
            if normalized is not None
        ]
        meta = {
            "attribution": _clean(payload.get("attribution")),
            "generated_at": _clean(payload.get("generated_at")),
            "count": _int_or_none(payload.get("count")),
        }
        return rows, meta

    def erstat_coverage(self) -> dict[str, Any]:
        """Fetch ERstat per-province coverage (free key). Not used by tools."""
        key = self._require_erstat_key()
        payload = self._fetch_json("erstat coverage", f"{ERSTAT_BASE}/coverage", key=key)
        if not isinstance(payload, dict) or not isinstance(
            payload.get("provinces"), list
        ):
            raise ERWaitError(
                "erstat coverage: unexpected response format (missing provinces list).",
                reason="bad_upstream_response",
            )
        provinces: list[dict[str, Any]] = []
        for item in payload["provinces"]:
            if not isinstance(item, dict):
                continue
            code = normalize_province(item.get("province"))
            if code is None:
                continue
            provinces.append(
                {
                    "province": code,
                    "ers": _int_or_none(item.get("ers")),
                    "reporting_live": _int_or_none(item.get("reporting_live")),
                    "pct": _int_or_none(item.get("pct")),
                }
            )
        national = payload.get("national")
        return {
            "provinces": provinces,
            "national": (
                {
                    "ers": _int_or_none(national.get("ers")),
                    "reporting_live": _int_or_none(national.get("reporting_live")),
                }
                if isinstance(national, dict)
                else None
            ),
            "attribution": _clean(payload.get("attribution")),
            "generated_at": _clean(payload.get("generated_at")),
        }

    # -- gathering ------------------------------------------------------------

    def _gather_hospitals(self, province: str | None) -> dict[str, Any]:
        errors: list[str] = []
        sources: list[str] = []
        attributions: list[str] = []
        notes: list[str] = []
        rows: list[dict[str, Any]] = []
        closures_by_key: dict[str, dict[str, Any]] = {}
        has_wait_source = False
        has_closure_source = False
        erstat_key, _source = self._api_key_info()
        erstat_waits_error: ERWaitError | None = None

        include_ahs = province in (None, "AB")
        if include_ahs:
            try:
                ahs_rows = self.ahs_hospitals()
                rows.extend(ahs_rows)
                has_wait_source = True
                sources.append("ahs")
                attributions.append(AHS_ATTRIBUTION)
            except ERWaitError as exc:
                errors.append(f"AHS wait times: {exc}")

        if erstat_key:
            try:
                closures, closure_meta = self.erstat_closures(province)
                has_closure_source = True
                sources.append("erstat_closures")
                attributions.append(
                    closure_meta.get("attribution") or DEFAULT_ERSTAT_ATTRIBUTION
                )
                for closure in closures:
                    closures_by_key[_facility_key(closure)] = closure
            except ERWaitError as exc:
                errors.append(f"ERstat closures: {exc}")

            try:
                waits, wait_meta = self.erstat_waits(province)
                rows.extend(waits)
                has_wait_source = True
                sources.append("erstat_waits")
                attributions.append(
                    wait_meta.get("attribution") or DEFAULT_ERSTAT_ATTRIBUTION
                )
            except ERWaitError as exc:
                erstat_waits_error = exc
                errors.append(f"ERstat waits: {exc}")
        else:
            if province == "AB":
                errors.append(
                    "ERstat API key not configured — ERstat closure status is "
                    f"unavailable (set {KEY_SETTING} or {KEY_ENV}; free key: "
                    f"{ERSTAT_ACCOUNT})."
                )
            else:
                errors.append(
                    "ERstat API key not configured — ERstat closures and "
                    "coverage outside Alberta are unavailable (set "
                    f"{KEY_SETTING} or {KEY_ENV}; free key: {ERSTAT_ACCOUNT})."
                )

        # Merge AHS + ERstat rows: AHS (official) wins for Alberta waits, while
        # ERstat fills gaps (coordinates, closure status).
        merged: dict[str, dict[str, Any]] = {}
        for row in rows:
            key = _facility_key(row)
            if key not in merged:
                merged[key] = row
                continue
            existing = merged[key]
            if existing.get("source") == "erstat" and row.get("source") == "ahs":
                combined = dict(row)
                for field in ("lat", "lon", "category", "notes", "updated"):
                    if combined.get(field) in (None, "") and existing.get(field) not in (
                        None,
                        "",
                    ):
                        combined[field] = existing[field]
                if existing.get("status") in CLOSURE_STATUSES and combined.get(
                    "status"
                ) not in CLOSURE_STATUSES:
                    combined["status"] = existing["status"]
                    combined["wait_minutes"] = None
                    if existing.get("notes"):
                        combined["notes"] = existing["notes"]
                merged[key] = combined
            else:
                for field in (
                    "lat",
                    "lon",
                    "city",
                    "category",
                    "notes",
                    "updated",
                    "wait_minutes",
                    "status",
                ):
                    if existing.get(field) in (None, "") and row.get(field) not in (
                        None,
                        "",
                    ):
                        existing[field] = row[field]

        # Apply ERstat closure status to matching rows, and include closures
        # that have no wait row (e.g. free ERstat key without /waits access).
        closure_only = 0
        for key, closure in closures_by_key.items():
            if key in merged:
                row = merged[key]
                if row.get("status") not in CLOSURE_STATUSES:
                    row["status"] = closure.get("status") or "disruption"
                    row["wait_minutes"] = None
                if closure.get("details"):
                    row["notes"] = closure["details"]
                if closure.get("updated") and not row.get("updated"):
                    row["updated"] = closure["updated"]
            else:
                merged[key] = {
                    "province": closure.get("province"),
                    "facility_name": closure.get("facility_name"),
                    "city": closure.get("city"),
                    "lat": None,
                    "lon": None,
                    "distance_km": None,
                    "wait_minutes": None,
                    "status": closure.get("status") or "disruption",
                    "category": None,
                    "basis": None,
                    "notes": closure.get("details") or "Closure reported by ERstat",
                    "updated": closure.get("updated"),
                    "source": "erstat",
                    "source_url": closure.get("source_url") or f"{ERSTAT_SITE}/",
                }
                closure_only += 1

        final_rows = list(merged.values())
        if province:
            final_rows = [r for r in final_rows if r.get("province") == province]
        if closure_only:
            notes.append(
                f"{closure_only} ERstat closure(s) had no wait row and are included "
                "without coordinates or wait time."
            )

        if not has_wait_source:
            if not has_closure_source or not final_rows:
                if erstat_waits_error is not None:
                    raise erstat_waits_error
                if province and province != "AB" and not erstat_key:
                    raise ERWaitError(
                        f"No ER source covers {province} without an ERstat API "
                        "key. AHS covers Alberta only; create a free ERstat key "
                        f"at {ERSTAT_ACCOUNT} and set {KEY_SETTING} or {KEY_ENV}.",
                        reason="erstat_key_missing",
                    )
                raise ERWaitError(
                    "No ER source available: " + "; ".join(errors),
                    reason="source_unavailable",
                    details={"errors": errors},
                )
            errors.append(
                "No live wait-time source succeeded; only ERstat closure rows are "
                "shown."
            )

        # De-duplicate attribution strings while keeping order.
        unique_attribution: list[str] = []
        for item in attributions:
            if item and item not in unique_attribution:
                unique_attribution.append(item)
        return {
            "rows": final_rows,
            "partial": bool(errors),
            "errors": errors,
            "sources": sorted(set(sources)),
            "attribution": " · ".join(unique_attribution),
            "notes": notes,
            "has_wait_source": has_wait_source,
            "has_closure_source": has_closure_source,
        }

    # -- limits / coordinates -------------------------------------------------

    def _limit(self, value: Any, default: int, maximum: int) -> int:
        if value is None:
            return default
        number = _num(value)
        if number is None:
            return default
        return max(1, min(maximum, int(number)))

    def _coords(
        self, lat: Any, lon: Any, *, required: bool
    ) -> tuple[float, float] | None:
        if lat is None and lon is None:
            if required:
                raise ERWaitError(
                    "lat and lon are required (decimal degrees) to locate nearby ERs.",
                    reason="invalid_location",
                )
            return None
        if lat is None or lon is None:
            raise ERWaitError(
                "lat and lon must be supplied together (decimal degrees).",
                reason="invalid_location",
            )
        if isinstance(lat, bool) or isinstance(lon, bool):
            raise ERWaitError(
                "lat and lon must be numbers (decimal degrees).",
                reason="invalid_location",
            )
        lat_num = _num(lat)
        lon_num = _num(lon)
        if lat_num is None or lon_num is None:
            raise ERWaitError(
                "lat and lon must be numbers (decimal degrees).",
                reason="invalid_location",
            )
        flat = float(lat_num)
        flon = float(lon_num)
        if not (-90.0 <= flat <= 90.0) or not (-180.0 <= flon <= 180.0):
            raise ERWaitError(
                "lat must be between -90 and 90 and lon between -180 and 180.",
                reason="invalid_location",
            )
        return flat, flon

    def _radius(
        self, value: Any, *, default: float | None
    ) -> float | None:
        if value is None:
            return default
        number = _num(value)
        if number is None:
            return default
        return max(1.0, min(MAX_RADIUS_KM, float(number)))

    @staticmethod
    def _distance_sort_key(row: dict[str, Any]) -> tuple[Any, ...]:
        distance = row.get("distance_km")
        wait = row.get("wait_minutes")
        return (
            distance is None,
            float(distance) if distance is not None else float("inf"),
            wait is None,
            int(wait) if wait is not None else 10**9,
            (row.get("facility_name") or "").casefold(),
        )

    # -- public operations ----------------------------------------------------

    def status(self) -> dict[str, Any]:
        key, key_source = self._api_key_info()
        return {
            "ok": True,
            "plugin": "er-wait",
            "version": VERSION,
            "keyless": False,
            "keyless_note": (
                "Alberta Health Services is keyless; ERstat requires an API key "
                "(free key for /closures and /coverage; research/commercial key "
                "for /waits)."
            ),
            "verified_on": VERIFIED_ON,
            "sources": {
                "ahs": {
                    "name": "Alberta Health Services — Emergency Department Wait Times",
                    "endpoint": AHS_URL,
                    "page": AHS_PAGE,
                    "method": "GET",
                    "auth": "none",
                    "coverage": "Alberta: 7 zones (Calgary, Edmonton, RedDeer, Lethbridge, MedicineHat, GrandePrairie, FortMcMurray), Emergency and Urgent category keys (row Category values: Emergency, Urgent Care)",
                    "fields": [
                        "Name",
                        "Category",
                        "WaitTime",
                        "URL",
                        "Note",
                        "TimesUnavailable",
                        "Address",
                        "GoogleMapsLinkDirection",
                        "SiteId",
                        "SplitFacility",
                        "SiteClosingSoon",
                        "SiteOpen",
                    ],
                    "status": "live-verified",
                    "third_party": False,
                    "notes": [
                        "GET without a key returned HTTP 200 JSON on 2027-01-02 (7 zones, 29 rows).",
                        "SiteOpen was false for every row when probed and is not used.",
                        "WaitTime is 'X hr Y min' or 'Wait times unavailable'; the feed has no per-row timestamp.",
                        "Wait times are AHS estimates from triage assessment to physician assessment, not total ED time.",
                    ],
                },
                "erstat": {
                    "name": "ERstat API v1",
                    "endpoint": f"{ERSTAT_BASE}/waits",
                    "base_url": ERSTAT_BASE,
                    "openapi": ERSTAT_OPENAPI,
                    "developers": ERSTAT_DEVELOPERS,
                    "method": "GET",
                    "auth": "X-API-Key header (or ?key=); free key for /closures and /coverage, research/commercial key for /waits",
                    "key_configured": bool(key),
                    "key_source": key_source,
                    "third_party": True,
                    "terms": ERSTAT_LICENSING,
                    "account": ERSTAT_ACCOUNT,
                    "embed_widget": ERSTAT_EMBED,
                    "endpoints": {
                        "closures": f"{ERSTAT_BASE}/closures?province=XX",
                        "coverage": f"{ERSTAT_BASE}/coverage",
                        "waits": f"{ERSTAT_BASE}/waits?province=XX&basis=",
                        "history": f"{ERSTAT_BASE}/history",
                    },
                    "edge_cache": {
                        "closures": "~60s",
                        "coverage": "~5 min",
                        "waits": "~30s",
                        "history": "~5 min",
                    },
                    "status": "live-verified key requirement; third-party",
                    "notes": [
                        "Keyless probe on 2027-01-02: GET /closures and /coverage returned HTTP 401 api_key_required; GET /waits returned HTTP 403 commercial_license_required.",
                        "OpenAPI lists /closures, /coverage, /waits and /history; there is no separate facility-directory endpoint — waits rows carry name, city, province, lat and lng.",
                        "Free tier is non-commercial and requires a visible link to erstat.ca (surface the attribution).",
                        "Wait rows carry basis: live, predicted, typical, closed or none; only live readings are published waits and modelled numbers are flagged.",
                        "Keyless embeddable widget (not used here): https://erstat.ca/embed.",
                    ],
                },
                "ontario_health": {
                    "name": "Ontario Health — Time Spent in Emergency Departments",
                    "url": ONTARIO_URL,
                    "scraped": False,
                    "note": (
                        "Reporting web page; no clean public JSON API found. Link "
                        "only — the plugin does not scrape it and its data is not "
                        "included in results."
                    ),
                },
            },
            "coverage": {
                "province_codes": list(PROVINCES),
                "province_names": dict(PROVINCE_NAMES),
                "live_wait_source_without_key": ["AB"],
                "with_erstat_key": (
                    "Canada-wide according to ERstat's /coverage endpoint; "
                    "per-province ER counts need a free ERstat key"
                ),
                "notes": [
                    "AHS is official and keyless but covers Alberta only.",
                    "ERstat is national in scope but third-party; coverage varies by province and by endpoint tier.",
                    "Ontario Health is link-only in this plugin.",
                ],
            },
            "limits": {
                "hospitals_limit_max": MAX_HOSPITALS_LIMIT,
                "closures_limit_max": MAX_CLOSURES_LIMIT,
                "radius_km_max": MAX_RADIUS_KM,
                "now_default_radius_km": DEFAULT_NOW_RADIUS_KM,
                "response_bytes_max": MAX_BODY_BYTES,
            },
            "settings": {
                "request_timeout_seconds": self._timeout(),
                "cache_ttl_seconds": float(self._cache_ttl()),
                "erstat_api_key_configured": bool(key),
            },
            "timeout_seconds": self._timeout(),
            "cache_ttl_seconds": self._cache_ttl(),
            "attribution": {
                "ahs": AHS_ATTRIBUTION,
                "erstat": DEFAULT_ERSTAT_ATTRIBUTION,
                "ontario": "Ontario Health — Time Spent in Emergency Departments",
            },
            "disclaimers": list(DISCLAIMERS),
            "notes": [
                "Production transport is stdlib urllib only: HTTPS GET, per-request timeout, descriptive User-Agent, urlencode and a 4 MiB response cap.",
                "In-process cache honours cache_ttl_seconds (default 60, 0 disables) as a courtesy to both feeds.",
                "No telemetry, subprocesses or local files; calls contact only www.albertahealthservices.ca and erstat.ca.",
                "ERstat's free tier requires a visible link to erstat.ca; the API key is sent only as the X-API-Key header to erstat.ca and is never returned.",
            ],
        }

    def hospitals(
        self,
        province: Any = None,
        *,
        lat: Any = None,
        lon: Any = None,
        radius_km: Any = None,
        limit: Any = None,
    ) -> dict[str, Any]:
        prov = _province_param(province)
        coords = self._coords(lat, lon, required=False)
        radius = self._radius(radius_km, default=None)
        if radius is not None and coords is None:
            raise ERWaitError(
                "radius_km requires both lat and lon.",
                reason="invalid_location",
            )
        limit_n = self._limit(limit, MAX_HOSPITALS_LIMIT, MAX_HOSPITALS_LIMIT)
        gathered = self._gather_hospitals(prov)
        rows = list(gathered["rows"])
        notes = list(gathered["notes"])

        if coords is not None:
            center_lat, center_lon = coords
            for row in rows:
                row_lat = row.get("lat")
                row_lon = row.get("lon")
                if row_lat is not None and row_lon is not None:
                    row["distance_km"] = round(
                        haversine_km(center_lat, center_lon, row_lat, row_lon), 1
                    )
                else:
                    row["distance_km"] = None
            if radius is not None:
                rows = [
                    row
                    for row in rows
                    if row.get("distance_km") is not None
                    and row["distance_km"] <= radius
                ]
            rows.sort(key=self._distance_sort_key)
            location: dict[str, float] | None = {
                "lat": center_lat,
                "lon": center_lon,
            }
        else:
            rows.sort(
                key=lambda row: (
                    row.get("province") or "",
                    (row.get("facility_name") or "").casefold(),
                )
            )
            location = None

        total = len(rows)
        results = rows[:limit_n]
        if gathered["has_wait_source"] and not results:
            notes.append(
                "No tracked ERs matched the request"
                + (f" within {radius:g} km" if radius is not None else "")
                + "."
            )
        return {
            "ok": True,
            "province": prov,
            "location": location,
            "radius_km": radius,
            "limit": limit_n,
            "total": total,
            "count": len(results),
            "results": results,
            "partial": gathered["partial"],
            "errors": gathered["errors"],
            "sources": gathered["sources"],
            "attribution": gathered["attribution"],
            "disclaimers": list(DISCLAIMERS),
            "notes": notes,
            "retrieved_at": iso_utc(self._clock()),
        }

    def now(
        self,
        lat: Any,
        lon: Any,
        *,
        radius_km: Any = None,
        province: Any = None,
        limit: Any = None,
    ) -> dict[str, Any]:
        coords = self._coords(lat, lon, required=True)
        assert coords is not None
        center_lat, center_lon = coords
        prov = _province_param(province)
        radius = self._radius(
            radius_km, default=DEFAULT_NOW_RADIUS_KM
        )
        assert radius is not None
        limit_n = self._limit(limit, MAX_HOSPITALS_LIMIT, MAX_HOSPITALS_LIMIT)
        gathered = self._gather_hospitals(prov)
        if not gathered["has_wait_source"]:
            raise ERWaitError(
                "No open-ER wait source is available for this location: "
                + "; ".join(gathered["errors"]),
                reason="source_unavailable",
                details={"errors": gathered["errors"]},
            )
        notes = list(gathered["notes"])
        located: list[dict[str, Any]] = []
        unlocated = 0
        for row in gathered["rows"]:
            row_lat = row.get("lat")
            row_lon = row.get("lon")
            if row_lat is None or row_lon is None:
                unlocated += 1
                continue
            distance = round(
                haversine_km(center_lat, center_lon, row_lat, row_lon), 1
            )
            if distance > radius:
                continue
            copy = dict(row)
            copy["distance_km"] = distance
            located.append(copy)

        open_rows = [
            row
            for row in located
            if row.get("status") not in CLOSURE_STATUSES and not _is_urgent(row)
        ]
        closure_rows = [
            row for row in located if row.get("status") in CLOSURE_STATUSES
        ]
        urgent_excluded = sum(1 for row in located if _is_urgent(row))
        open_rows.sort(key=self._distance_sort_key)
        closure_rows.sort(key=self._distance_sort_key)
        total_open = len(open_rows)
        total_closures = len(closure_rows)
        open_rows = open_rows[:limit_n]
        closure_rows = closure_rows[:limit_n]
        if urgent_excluded:
            notes.append(
                f"{urgent_excluded} AHS urgent-care centre row(s) were excluded "
                "from these ER results; use er_hospitals to list them."
            )
        if unlocated:
            notes.append(
                f"{unlocated} row(s) lacked coordinates (for example closure-only "
                "ERstat records) and could not be ranked by distance."
            )
        if not located:
            notes.append(f"No tracked ERs were found within {radius:g} km.")
        return {
            "ok": True,
            "location": {"lat": center_lat, "lon": center_lon},
            "radius_km": radius,
            "province": prov,
            "limit": limit_n,
            "count": len(open_rows),
            "total": total_open,
            "results": open_rows,
            "closures": closure_rows,
            "closure_count": len(closure_rows),
            "closure_total": total_closures,
            "partial": gathered["partial"],
            "errors": gathered["errors"],
            "sources": gathered["sources"],
            "attribution": gathered["attribution"],
            "disclaimers": list(DISCLAIMERS),
            "notes": notes,
            "retrieved_at": iso_utc(self._clock()),
        }

    def closures(
        self, province: Any = None, *, limit: Any = None
    ) -> dict[str, Any]:
        prov = _province_param(province)
        limit_n = self._limit(limit, MAX_CLOSURES_LIMIT, MAX_CLOSURES_LIMIT)
        rows, meta = self.erstat_closures(prov)
        rows.sort(
            key=lambda row: (
                row.get("province") or "",
                (row.get("facility_name") or "").casefold(),
            )
        )
        total = len(rows)
        results = rows[:limit_n]
        return {
            "ok": True,
            "province": prov,
            "limit": limit_n,
            "total": total,
            "count": len(results),
            "results": results,
            "partial": False,
            "errors": [],
            "attribution": meta.get("attribution") or DEFAULT_ERSTAT_ATTRIBUTION,
            "disclaimers": list(DISCLAIMERS),
            "notes": [
                "ERstat closures are third-party reports and may lag; call the "
                "facility or 911 in an emergency."
            ],
            "retrieved_at": iso_utc(self._clock()),
            "generated_at": meta.get("generated_at"),
        }
