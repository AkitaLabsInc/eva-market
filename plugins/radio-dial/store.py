"""Core Radio Browser directory service for the radio-dial plugin.

Keyless public HTTPS endpoints (verified live on 2027-01-02 against
``https://all.api.radio-browser.info`` and mirrors):

- Search: ``/json/stations/search?name=&countrycode=&tag=&language=&limit=&hidebroken=true&order=clickcount&reverse=true``
- Top clicked: ``/json/stations/topclick/{limit}``. The topclick endpoint ignores
  a ``countrycode`` query parameter (verified live), so a country-filtered top
  list uses the search endpoint with ``order=clickcount&reverse=true`` instead.
- Station by UUID: ``/json/stations/byuuid/{uuid}`` (an unknown UUID returns an
  empty JSON array with HTTP 200).

Radio Browser requires a meaningful ``User-Agent``; requests without one are
rejected by the project. The plugin sends a descriptive Eva User-Agent. It never
proxies, fetches or plays audio streams: directory data supplies stream URLs,
which are validated to be http/https before being returned.

Tests can inject ``fetcher(url, headers)`` returning decoded JSON, or
monkeypatch ``urllib.request.urlopen``. Production uses only the Python standard
library with timeouts, fixed HTTPS paths, ``urlencode`` and a response cap. No
API key, telemetry, subprocesses, files, cache or background work are used.
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from typing import Any, Callable, Mapping

PLUGIN_NAME = "radio-dial"
VERSION = "0.1.0"
USER_AGENT = "EvaRadioDial/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"

DEFAULT_BASE_URL = "https://all.api.radio-browser.info"
MIRRORS = [
    "https://all.api.radio-browser.info",
    "https://de1.api.radio-browser.info",
    "https://de2.api.radio-browser.info",
    "https://at1.api.radio-browser.info",
    "https://fi1.api.radio-browser.info",
]
MIRRORS_NOTE = (
    "Radio Browser is a community project with multiple mirrors; the default "
    "https://all.api.radio-browser.info resolves across mirrors. Override base_url "
    "with another HTTPS mirror if a node is slow or unavailable. Servers exchange "
    "data every few minutes and answers are cached for up to 10 minutes, so lists "
    "can differ slightly between mirrors."
)
ETIQUETTE_NOTE = (
    "Radio Browser requires a descriptive User-Agent; the plugin sends "
    "EvaRadioDial/0.1. Do not hammer the public mirrors: results are limited and "
    "each tool call makes a single directory request."
)
SAFETY_NOTE = (
    "Stream URLs come from community-maintained directory data and are validated "
    "to use http or https before being returned. The plugin never proxies, "
    "downloads or auto-plays audio; pass stream_url to the operator's own player. "
    "Stations may be offline, geo-restricted or rebroadcasting copyrighted "
    "material; respect broadcaster rights and local law."
)

MAX_BODY_BYTES = 8 * 1024 * 1024
DEFAULT_TIMEOUT_SECONDS = 15
MIN_TIMEOUT_SECONDS = 1
MAX_TIMEOUT_SECONDS = 120
MAX_LIMIT = 50
DEFAULT_SEARCH_LIMIT = 20
DEFAULT_TOP_LIMIT = 20

DEFAULTS: dict[str, Any] = {
    "base_url": DEFAULT_BASE_URL,
    "request_timeout_seconds": DEFAULT_TIMEOUT_SECONDS,
}

_COUNTRY_RE = re.compile(r"^[A-Za-z]{2}$")
_UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)

Fetcher = Callable[[str, Mapping[str, str]], Any]


class RadioError(RuntimeError):
    """An expected radio-dial failure returned to the model as a ToolError."""

    def __init__(self, message: str, *, reason: str = "error", status: int | None = None) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status


# ── settings and value helpers ────────────────────────────────────────────────


def _setting(services: Any, key: str, default: Any = None) -> Any:
    settings = getattr(services, "settings", None)
    if settings is None:
        return default
    try:
        value = settings.get(key, default)
    except Exception:
        return default
    return default if value is None else value


def _timeout(services: Any) -> int:
    raw = _setting(services, "request_timeout_seconds", DEFAULT_TIMEOUT_SECONDS)
    if isinstance(raw, bool):
        value = DEFAULT_TIMEOUT_SECONDS
    else:
        try:
            value = int(raw)
        except (TypeError, ValueError):
            value = DEFAULT_TIMEOUT_SECONDS
    return max(MIN_TIMEOUT_SECONDS, min(MAX_TIMEOUT_SECONDS, value))


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _as_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool) or value is None:
        return default
    if isinstance(value, float):
        return int(value) if value.is_integer() else default
    try:
        text = str(value).strip()
        if not text:
            return default
        number = float(text)
        if not number.is_integer():
            return default
        return int(number)
    except (TypeError, ValueError):
        return default


def _iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clock_timestamp(clock: Any) -> float:
    try:
        raw = clock() if callable(clock) else clock
    except Exception:
        return time.time()
    if isinstance(raw, datetime):
        dt = raw if raw.tzinfo is not None else raw.replace(tzinfo=UTC)
        return dt.timestamp()
    try:
        return float(raw)
    except (TypeError, ValueError):
        return time.time()


def _clip_error(value: Any, limit: int = 300) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


# ── validation ────────────────────────────────────────────────────────────────


def _validate_base_url(value: Any) -> str:
    raw = _clean(value) or DEFAULT_BASE_URL
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in str(value or "")):
        raise RadioError("base_url must be a clean HTTPS Radio Browser mirror URL.", reason="invalid_base_url")
    try:
        parts = urllib.parse.urlsplit(raw)
    except ValueError as exc:
        raise RadioError("base_url is not a valid URL.", reason="invalid_base_url") from exc
    if (
        parts.scheme.lower() != "https"
        or not parts.hostname
        or parts.username
        or parts.password
        or parts.query
        or parts.fragment
    ):
        raise RadioError(
            "base_url must be an HTTPS Radio Browser mirror URL without credentials, query or fragment.",
            reason="invalid_base_url",
        )
    # Keep a mirror path prefix if one is supplied, but drop a trailing slash.
    base = f"https://{parts.netloc}{parts.path}".rstrip("/")
    return base or DEFAULT_BASE_URL


def _base_url(services: Any) -> str:
    return _validate_base_url(_setting(services, "base_url", DEFAULT_BASE_URL))


def _validate_limit(limit: Any, *, default: int) -> int:
    if limit is None:
        return default
    if isinstance(limit, bool):
        raise RadioError(f"limit must be an integer between 1 and {MAX_LIMIT}.", reason="invalid_limit")
    if isinstance(limit, float) and not limit.is_integer():
        raise RadioError(f"limit must be an integer between 1 and {MAX_LIMIT}.", reason="invalid_limit")
    try:
        value = int(limit)
    except (TypeError, ValueError) as exc:
        raise RadioError(
            f"limit must be an integer between 1 and {MAX_LIMIT}.",
            reason="invalid_limit",
        ) from exc
    if value < 1 or value > MAX_LIMIT:
        raise RadioError(f"limit must be between 1 and {MAX_LIMIT}.", reason="invalid_limit")
    return value


def _validate_country(country: Any) -> str | None:
    if country is None or (isinstance(country, str) and not country.strip()):
        return None
    if not isinstance(country, str):
        raise RadioError(
            "country must be a two-letter ISO 3166-1 alpha-2 code (e.g. US, CA, GB).",
            reason="invalid_country",
        )
    code = country.strip().upper()
    if code == "UK":
        raise RadioError(
            "country must be an ISO 3166-1 alpha-2 code; use GB for the United Kingdom.",
            reason="invalid_country",
        )
    if not _COUNTRY_RE.fullmatch(code):
        raise RadioError(
            "country must be a two-letter ISO 3166-1 alpha-2 code (e.g. US, CA, GB).",
            reason="invalid_country",
        )
    return code


def _optional_text(value: Any, *, field: str, maximum: int = 200) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise RadioError(f"{field} must be a string.", reason="invalid_arguments")
    text = " ".join(value.split())
    if not text:
        return None
    if len(text) > maximum:
        raise RadioError(f"{field} must be {maximum} characters or fewer.", reason="invalid_arguments")
    return text


def _validate_uuid(uuid: Any) -> str:
    if not isinstance(uuid, str) or not uuid.strip():
        raise RadioError("uuid must be a station UUID.", reason="invalid_uuid")
    text = uuid.strip().lower()
    if not _UUID_RE.fullmatch(text):
        raise RadioError(
            "uuid must be a canonical UUID (8-4-4-4-12 hex digits).",
            reason="invalid_uuid",
        )
    return text


# ── HTTP ──────────────────────────────────────────────────────────────────────


def _error_message(raw: bytes) -> str:
    if not raw:
        return ""
    text = raw[:4096].decode("utf-8", "replace").strip()
    try:
        data = json.loads(text)
    except Exception:
        return _clip_error(text)
    if isinstance(data, dict):
        for key in ("message", "error", "detail", "reason", "msg"):
            value = data.get(key)
            if isinstance(value, dict):
                value = value.get("message") or value.get("code")
            if value:
                return _clip_error(value)
    return _clip_error(text)


def fetch_json(
    url: str,
    headers: Mapping[str, str] | None = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> Any:
    """Send one HTTPS GET to Radio Browser and return parsed JSON, or raise RadioError."""
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError as exc:
        raise RadioError("Refusing a malformed Radio Browser URL.", reason="invalid_url") from exc
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        raise RadioError("Refusing a request that is not HTTPS.", reason="invalid_url")

    request_headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if headers:
        request_headers.update({str(k): str(v) for k, v in headers.items()})
    request = urllib.request.Request(url, headers=request_headers, method="GET")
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
        if status == 429:
            reason = "rate_limited"
        elif status in (401, 403):
            reason = "auth"
        elif status == 404:
            reason = "not_found"
        elif status == 400:
            reason = "bad_request"
        else:
            reason = "http_error"
        raise RadioError(
            f"Radio Browser request failed (HTTP {status}): {detail}",
            reason=reason,
            status=status,
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        detail = str(getattr(exc, "reason", exc) or type(exc).__name__)
        raise RadioError(
            f"Radio Browser request failed (network error): {detail}",
            reason="network_error",
        ) from exc
    if len(raw) > MAX_BODY_BYTES:
        raise RadioError("Radio Browser response exceeded the size cap.", reason="response_too_large")
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RadioError("Radio Browser returned invalid JSON.", reason="invalid_response") from exc


# ── normalization ─────────────────────────────────────────────────────────────


def _safe_http_url(value: Any) -> str | None:
    """Return a URL only when it is an absolute http/https URL with a host."""
    if value is None:
        return None
    text = str(value).strip()
    if not text or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in text):
        return None
    try:
        parts = urllib.parse.urlsplit(text)
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        return None
    return text


def normalize_station(raw: Any) -> dict[str, Any] | None:
    """Normalize one Radio Browser station record; return None for malformed rows."""
    if not isinstance(raw, dict):
        return None
    uuid_raw = _clean(raw.get("stationuuid")) or _clean(raw.get("uuid"))
    if not uuid_raw:
        return None
    uuid = uuid_raw.lower()
    name = _clean(raw.get("name")) or "Unnamed station"
    raw_resolved = raw.get("url_resolved")
    stream_url = _safe_http_url(raw_resolved)
    # If url_resolved is absent, accept the directory's original url when valid.
    # If url_resolved is present but unsafe (e.g. javascript:), never fall back.
    if not _clean(raw_resolved):
        stream_url = _safe_http_url(raw.get("url"))
    return {
        "uuid": uuid,
        "name": name,
        "country": _clean(raw.get("country")) or "",
        "countrycode": (_clean(raw.get("countrycode")) or "").upper(),
        "language": _clean(raw.get("language")) or "",
        "tags": _clean(raw.get("tags")) or "",
        "codec": _clean(raw.get("codec")) or "",
        "bitrate": _as_int(raw.get("bitrate"), 0),
        "homepage": _safe_http_url(raw.get("homepage")),
        "favicon": _safe_http_url(raw.get("favicon")),
        "stream_url": stream_url,
        "votes": _as_int(raw.get("votes"), 0),
        "clickcount": _as_int(raw.get("clickcount"), 0),
    }


def _normalize_list(data: Any) -> tuple[list[dict[str, Any]], int]:
    if not isinstance(data, list):
        raise RadioError(
            "Radio Browser returned an unexpected response format.",
            reason="bad_upstream_response",
        )
    stations: list[dict[str, Any]] = []
    skipped = 0
    for row in data:
        station = normalize_station(row)
        if station is None:
            skipped += 1
            continue
        stations.append(station)
    return stations, skipped


# ── service ───────────────────────────────────────────────────────────────────


class RadioDialStore:
    def __init__(
        self,
        services: Any,
        *,
        fetcher: Fetcher | None = None,
        clock: Any = time.time,
    ) -> None:
        self.services = services
        self._fetcher = fetcher
        self._clock = clock

    def _base(self) -> str:
        return _base_url(self.services)

    def _fetch(self, url: str) -> Any:
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if self._fetcher is not None:
            return self._fetcher(url, headers)
        return fetch_json(url, headers, timeout=_timeout(self.services))

    def _now_iso(self) -> str:
        return _iso_utc(_clock_timestamp(self._clock))

    def status(self) -> dict[str, Any]:
        base = self._base()
        timeout = _timeout(self.services)
        return {
            "ok": True,
            "configured": True,
            "plugin": PLUGIN_NAME,
            "version": VERSION,
            "key_required": False,
            "base_url": base,
            "default_base_url": DEFAULT_BASE_URL,
            "mirrors": list(MIRRORS),
            "mirrors_note": MIRRORS_NOTE,
            "sources": {
                "api": base,
                "search": f"{base}/json/stations/search",
                "topclick": f"{base}/json/stations/topclick/{{limit}}",
                "byuuid": f"{base}/json/stations/byuuid/{{uuid}}",
            },
            "request_timeout_seconds": timeout,
            "timeouts": {
                "request_timeout_seconds": timeout,
                "connect_seconds": timeout,
            },
            "limits": {
                "max_limit": MAX_LIMIT,
                "default_search_limit": DEFAULT_SEARCH_LIMIT,
                "default_top_limit": DEFAULT_TOP_LIMIT,
            },
            "user_agent": USER_AGENT,
            "notes": [MIRRORS_NOTE, ETIQUETTE_NOTE, SAFETY_NOTE],
            "note": SAFETY_NOTE,
        }

    def search(
        self,
        query: Any = None,
        country: Any = None,
        tag: Any = None,
        language: Any = None,
        limit: Any = DEFAULT_SEARCH_LIMIT,
    ) -> dict[str, Any]:
        query_text = _optional_text(query, field="query")
        country_code = _validate_country(country)
        tag_text = _optional_text(tag, field="tag")
        language_text = _optional_text(language, field="language")
        limit_value = _validate_limit(limit, default=DEFAULT_SEARCH_LIMIT)
        base = self._base()
        params: dict[str, Any] = {}
        if query_text is not None:
            params["name"] = query_text
        if country_code is not None:
            params["countrycode"] = country_code
        if tag_text is not None:
            params["tag"] = tag_text
        if language_text is not None:
            params["language"] = language_text
        params["limit"] = limit_value
        params["hidebroken"] = "true"
        params["order"] = "clickcount"
        params["reverse"] = "true"
        url = f"{base}/json/stations/search?{urllib.parse.urlencode(params)}"
        data = self._fetch(url)
        stations_all, skipped = _normalize_list(data)
        stations = stations_all[:limit_value]
        return {
            "ok": True,
            "plugin": PLUGIN_NAME,
            "service": "Radio Browser station search",
            "base_url": base,
            "query": query_text,
            "name": query_text,
            "country": country_code,
            "countrycode": country_code,
            "tag": tag_text,
            "language": language_text,
            "limit": limit_value,
            "count": len(stations),
            "matched": len(stations_all),
            "total": len(data),
            "skipped": skipped,
            "stations": stations,
            "items": stations,
            "source": url,
            "fetched_at": self._now_iso(),
            "note": "Results follow Radio Browser click-count ordering; stations are community-maintained and may be offline, geo-restricted or rebroadcasting copyrighted material. Stream URLs are returned for the operator's player and are never fetched by this plugin.",
        }

    def top(self, country: Any = None, limit: Any = DEFAULT_TOP_LIMIT) -> dict[str, Any]:
        country_code = _validate_country(country)
        limit_value = _validate_limit(limit, default=DEFAULT_TOP_LIMIT)
        base = self._base()
        if country_code is not None:
            params = {
                "countrycode": country_code,
                "limit": limit_value,
                "hidebroken": "true",
                "order": "clickcount",
                "reverse": "true",
            }
            url = f"{base}/json/stations/search?{urllib.parse.urlencode(params)}"
            ordering_note = (
                "Country-filtered top stations use /json/stations/search with "
                "order=clickcount&reverse=true because the topclick endpoint ignores countrycode."
            )
        else:
            url = f"{base}/json/stations/topclick/{limit_value}"
            ordering_note = "Top stations use Radio Browser's topclick endpoint."
        data = self._fetch(url)
        stations_all, skipped = _normalize_list(data)
        stations_all.sort(key=lambda station: (-station["clickcount"], -station["votes"]))
        stations = stations_all[:limit_value]
        return {
            "ok": True,
            "plugin": PLUGIN_NAME,
            "service": "Radio Browser top stations",
            "base_url": base,
            "country": country_code,
            "countrycode": country_code,
            "limit": limit_value,
            "count": len(stations),
            "matched": len(stations_all),
            "total": len(data),
            "skipped": skipped,
            "order": "clickcount",
            "stations": stations,
            "items": stations,
            "source": url,
            "fetched_at": self._now_iso(),
            "note": f"{ordering_note} Stations are community-maintained and may be offline, geo-restricted or rebroadcasting copyrighted material. Stream URLs are returned for the operator's player and are never fetched or auto-played by this plugin.",
        }

    def station(self, uuid: Any) -> dict[str, Any]:
        uuid_value = _validate_uuid(uuid)
        base = self._base()
        url = f"{base}/json/stations/byuuid/{uuid_value}"
        data = self._fetch(url)
        stations_all, _skipped = _normalize_list(data)
        if not stations_all:
            if data:
                raise RadioError(
                    "Radio Browser station lookup returned an unexpected response format.",
                    reason="bad_upstream_response",
                )
            raise RadioError(
                f"Radio Browser station {uuid_value} was not found.",
                reason="not_found",
            )
        station = stations_all[0]
        return {
            "ok": True,
            "plugin": PLUGIN_NAME,
            "service": "Radio Browser station details",
            "base_url": base,
            "uuid": uuid_value,
            "station": station,
            "stream_url": station["stream_url"],
            "source": url,
            "fetched_at": self._now_iso(),
            "note": "stream_url is directory data validated as http/https; it is not fetched, proxied or auto-played. Station availability and geo-restrictions vary, and broadcasters' copyright terms apply.",
        }


# ── module-level facade ───────────────────────────────────────────────────────


def status(services: Any) -> dict[str, Any]:
    return RadioDialStore(services).status()


def search(
    services: Any,
    query: Any = None,
    country: Any = None,
    tag: Any = None,
    language: Any = None,
    limit: Any = DEFAULT_SEARCH_LIMIT,
) -> dict[str, Any]:
    return RadioDialStore(services).search(
        query=query, country=country, tag=tag, language=language, limit=limit
    )


def top(
    services: Any,
    country: Any = None,
    limit: Any = DEFAULT_TOP_LIMIT,
) -> dict[str, Any]:
    return RadioDialStore(services).top(country=country, limit=limit)


def station(services: Any, uuid: Any) -> dict[str, Any]:
    return RadioDialStore(services).station(uuid=uuid)


# Convenience aliases for callers preferring alternate names.
RadioBrowserStore = RadioDialStore
RadioStore = RadioDialStore
RADIO_BROWSER_DEFAULT_BASE_URL = DEFAULT_BASE_URL
radio_status = status
radio_search = search
radio_top = top
radio_station = station
