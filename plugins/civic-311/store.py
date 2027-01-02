"""Open511 road events and Open311 city 311 service requests for the civic-311 plugin.

Every source is a public HTTPS JSON endpoint (the built-in Chicago registry entry is
HTTP only because its HTTPS certificate does not match the hostname) queried with
``urllib`` and ``urllib.parse.urlencode``:

- Open511 road events, default DriveBC ``https://api.open511.gov.bc.ca/events?format=json``
  (verified live 2027-01-02). ``open511_base`` can point at another Open511 endpoint.
- Open311 GeoReport v2 service lists and service requests for cities in the registry
  (``/services.json`` and ``/requests.json?status=&service_code=&page=&page_size=``).
  Built-in registry: Boston, Chicago and San Francisco verified live on 2027-01-02;
  Toronto, Ottawa and Surrey are listed unavailable (probed endpoints failed);
  Montreal and Vancouver are link_only (no confirmed Open311 endpoint).

Tool arguments never carry URLs: base URLs come from built-in constants or validated
plugin settings, and registry portal URLs are only echoed in status/errors. The store
accepts an injected ``fetcher(url, headers)`` returning decoded JSON so offline tests
never touch the network. No API keys, files, databases, telemetry or subprocesses.
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from typing import Any, Callable

VERSION = "0.1.0"
USER_AGENT = "EvaCivic311/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
MAX_BODY_BYTES = 4 * 1024 * 1024
VERIFIED_AT = "2027-01-02"

OPEN511_DEFAULT_BASE = "https://api.open511.gov.bc.ca"
OPEN511_DEFAULT_JURISDICTION = "bc"
OPEN511_JURISDICTIONS: dict[str, dict[str, str]] = {
    "bc": {"id": "drivebc.ca", "label": "British Columbia (DriveBC)"},
}
OPEN511_MAX_LIMIT = 50
OPEN311_MAX_LIMIT = 50
OPEN311_VALID_STATUSES = ("open", "closed", "all")

DEFAULTS: dict[str, Any] = {
    "open511_base": OPEN511_DEFAULT_BASE,
    "cities": "",
    "request_timeout_seconds": 15,
}

# Built-in city registry. Only entries whose Open311 GeoReport v2 endpoints returned
# valid JSON in a live check on VERIFIED_AT are marked "verified". Entries without a
# confirmed endpoint stay honest as "link_only" or "unavailable" and are never fetched.
BUILTIN_CITIES: dict[str, dict[str, Any]] = {
    "boston": {
        "label": "Boston, MA",
        "country": "US",
        "status": "verified",
        "base_url": "https://311.boston.gov/open311/v2",
        "jurisdiction_id": None,
        "portal_url": "https://311.boston.gov/",
        "aliases": ["boston-ma", "bos"],
        "verified_at": VERIFIED_AT,
        "verification": (
            "GET https://311.boston.gov/open311/v2/services.json and "
            "/requests.json?status=open returned HTTP 200 JSON on 2027-01-02 "
            "(2 services, 50 requests; page/page_size supported; reads need no key)."
        ),
        "notes": "Read endpoints answer without an API key; page and page_size work.",
    },
    "chicago": {
        "label": "Chicago, IL",
        "country": "US",
        "status": "verified",
        "base_url": "http://311api.cityofchicago.org/open311/v2",
        "jurisdiction_id": None,
        "portal_url": "https://www.chicago.gov/city/en/depts/311.html",
        "aliases": ["chicago-il", "chi"],
        "verified_at": VERIFIED_AT,
        "verification": (
            "GET http://311api.cityofchicago.org/open311/v2/services.json and "
            "/requests.json?status=open returned HTTP 200 JSON on 2027-01-02 "
            "(124 services, 50 requests). HTTP only: the HTTPS certificate does not "
            "match 311api.cityofchicago.org."
        ),
        "notes": (
            "HTTP only (HTTPS certificate hostname mismatch); read endpoints answer "
            "without a key; some requests omit description."
        ),
    },
    "montreal": {
        "label": "Montreal, QC",
        "country": "CA",
        "status": "link_only",
        "base_url": None,
        "jurisdiction_id": None,
        "portal_url": "https://donnees.montreal.ca/dataset/requete-311",
        "aliases": ["montréal", "montreal-qc", "ville-de-montreal"],
        "verified_at": None,
        "verification": None,
        "notes": (
            "No confirmed Open311 endpoint; 311 requests are published as a CKAN/CSV "
            "dataset on donnees.montreal.ca (not Open311 GeoReport v2)."
        ),
    },
    "ottawa": {
        "label": "Ottawa, ON",
        "country": "CA",
        "status": "unavailable",
        "base_url": None,
        "jurisdiction_id": None,
        "portal_url": "https://ottawa.ca/en/open311-api-key-registration-form",
        "aliases": ["ottawa-on"],
        "verified_at": None,
        "verification": None,
        "notes": (
            "The Open311 wiki lists https://city-of-ottawa-prod.apigee.net/open311/v2/ "
            "but that host did not resolve on 2027-01-02; no working endpoint verified."
        ),
    },
    "san-francisco": {
        "label": "San Francisco, CA",
        "country": "US",
        "status": "verified",
        "base_url": "https://mobile311.sfgov.org/open311/v2",
        "jurisdiction_id": None,
        "portal_url": "https://www.sf.gov/departments/311-customer-service-center",
        "aliases": ["sf", "san francisco", "san-francisco-ca", "sfgov"],
        "verified_at": VERIFIED_AT,
        "verification": (
            "GET https://mobile311.sfgov.org/open311/v2/services.json and "
            "/requests.json?status=open returned HTTP 200 JSON on 2027-01-02 "
            "(20 services, 50 requests; page/page_size supported)."
        ),
        "notes": (
            "Omit jurisdiction_id: sending sfgov.org returns HTTP 404 'Invalid "
            "jurisdiction id'; the registry entry intentionally has no jurisdiction_id."
        ),
    },
    "surrey": {
        "label": "Surrey, BC",
        "country": "CA",
        "status": "unavailable",
        "base_url": None,
        "jurisdiction_id": None,
        "portal_url": "http://cosmos.surrey.ca/",
        "aliases": ["surrey-bc"],
        "verified_at": None,
        "verification": None,
        "notes": (
            "The discovery file at /api/open311/discovery.json resolves, but documented "
            "endpoints under /SR and /api/open311 returned HTTP 404 on 2027-01-02."
        ),
    },
    "toronto": {
        "label": "Toronto, ON",
        "country": "CA",
        "status": "unavailable",
        "base_url": None,
        "jurisdiction_id": None,
        "portal_url": "https://www.toronto.ca/home/311-toronto-at-your-service/",
        "aliases": ["toronto-on"],
        "verified_at": None,
        "verification": None,
        "notes": (
            "The Open311 wiki lists https://secure.toronto.ca/webwizard/ws/ but its "
            "services and requests JSON/XML paths returned HTTP 404 on production and "
            "test hosts on 2027-01-02; the 2011 discovery document still resolves."
        ),
    },
    "vancouver": {
        "label": "Vancouver, BC",
        "country": "CA",
        "status": "link_only",
        "base_url": None,
        "jurisdiction_id": None,
        "portal_url": "https://opendata.vancouver.ca/explore/dataset/3-1-1-service-requests/",
        "aliases": ["vancouver-bc", "city-of-vancouver"],
        "verified_at": None,
        "verification": None,
        "notes": (
            "No confirmed Open311 endpoint; 311 service requests are published through "
            "the city open data portal (OpenDataSoft API/CSV, not Open311)."
        ),
    },
}

SEVERITY_RANK = {"extreme": 0, "severe": 1, "major": 1, "moderate": 2, "minor": 3, "unknown": 4}
VALID_SEVERITIES = {"extreme", "severe", "major", "moderate", "minor", "unknown"}

_HOST_RE = re.compile(
    r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$"
)
_JURISDICTION_RE = re.compile(r"^[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?$")
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_PATH_RE = re.compile(r"^[A-Za-z0-9._~!$&'()*+,;=:@%/-]*$")

Fetcher = Callable[[str, dict[str, str]], Any]


class CivicError(RuntimeError):
    """An expected failure returned to the model as a ToolError."""

    def __init__(self, message: str, *, reason: str = "error") -> None:
        super().__init__(message)
        self.reason = reason


def iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def _int_or_none(value: Any) -> int | None:
    number = _num(value)
    if number is None or not number.is_integer():
        return None
    return int(number)


def _city_key(value: Any) -> str:
    text = str(value or "").strip().lower()
    text = re.sub(r"[\s_]+", "-", text)
    text = re.sub(r"-+", "-", text).strip("-")
    return text


def _validate_http_url(value: Any, *, field: str, allow_http: bool = False) -> str:
    text = str(value or "").strip()
    if not text:
        raise CivicError(f"{field}: URL is required.", reason="invalid_settings")
    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError as exc:
        raise CivicError(f"{field}: invalid URL ({exc}).", reason="invalid_settings") from exc
    schemes = ("https", "http") if allow_http else ("https",)
    scheme = parsed.scheme.lower()
    if scheme not in schemes:
        expected = "https or http" if allow_http else "https"
        raise CivicError(f"{field}: URL must use {expected}.", reason="invalid_settings")
    if parsed.username or parsed.password:
        raise CivicError(f"{field}: URL must not include credentials.", reason="invalid_settings")
    if parsed.query or parsed.fragment:
        raise CivicError(
            f"{field}: URL must not include a query string or fragment.", reason="invalid_settings"
        )
    host = (parsed.hostname or "").lower()
    if not _HOST_RE.match(host):
        raise CivicError(
            f"{field}: host {host!r} is not a valid public hostname.", reason="invalid_settings"
        )
    try:
        port = parsed.port
    except ValueError as exc:
        raise CivicError(f"{field}: invalid port ({exc}).", reason="invalid_settings") from exc
    path = parsed.path or ""
    if path and not _PATH_RE.match(path):
        raise CivicError(
            f"{field}: URL path contains unsupported characters.", reason="invalid_settings"
        )
    path = path.rstrip("/")
    netloc = host if port is None else f"{host}:{port}"
    return f"{scheme}://{netloc}{path}"


def _is_http_url(value: Any) -> bool:
    text = _clean(value)
    if not text:
        return False
    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError:
        return False
    return parsed.scheme.lower() in ("http", "https") and bool(parsed.netloc)


def _normalize_bbox(value: Any) -> str:
    parts = [part.strip() for part in str(value or "").split(",")]
    if len(parts) != 4:
        raise CivicError(
            "bbox must be four comma-separated numbers: min_lon,min_lat,max_lon,max_lat.",
            reason="invalid_bbox",
        )
    numbers: list[float] = []
    for part in parts:
        number = _num(part)
        if number is None:
            raise CivicError(f"bbox contains a non-numeric value: {part!r}.", reason="invalid_bbox")
        numbers.append(number)
    min_lon, min_lat, max_lon, max_lat = numbers
    if not (-180.0 <= min_lon <= 180.0 and -180.0 <= max_lon <= 180.0):
        raise CivicError("bbox longitudes must be within -180..180.", reason="invalid_bbox")
    if not (-90.0 <= min_lat <= 90.0 and -90.0 <= max_lat <= 90.0):
        raise CivicError("bbox latitudes must be within -90..90.", reason="invalid_bbox")
    if min_lon >= max_lon or min_lat >= max_lat:
        raise CivicError(
            "bbox must have min_lon < max_lon and min_lat < max_lat.", reason="invalid_bbox"
        )
    return f"{min_lon:.4f},{min_lat:.4f},{max_lon:.4f},{max_lat:.4f}"


def _resolve_jurisdiction(value: Any) -> str:
    text = str(value or "").strip().lower()
    aliases = {
        "bc": "drivebc.ca",
        "british-columbia": "drivebc.ca",
        "british columbia": "drivebc.ca",
        "drivebc": "drivebc.ca",
        "drivebc.ca": "drivebc.ca",
    }
    if text in aliases:
        return aliases[text]
    if "." not in text or len(text) > 253 or not _JURISDICTION_RE.match(text) or ".." in text:
        raise CivicError(
            f"Invalid Open511 jurisdiction {value!r}; use 'bc', 'all' or an Open511 "
            "jurisdiction id such as 'drivebc.ca'.",
            reason="invalid_jurisdiction",
        )
    return text


def _coord_pair(lat_raw: Any, lon_raw: Any) -> tuple[float | None, float | None]:
    lat = _num(lat_raw)
    lon = _num(lon_raw)
    if lat is None or lon is None:
        return None, None
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None, None
    return round(lat, 6), round(lon, 6)


def _collect_lonlat(coords: Any) -> list[tuple[float, float]]:
    """Collect (lon, lat) pairs from GeoJSON-style nested coordinate arrays."""
    if not isinstance(coords, (list, tuple)) or not coords:
        return []
    if len(coords) >= 2 and all(
        isinstance(item, (int, float)) and not isinstance(item, bool) for item in coords[:2]
    ):
        lon = _num(coords[0])
        lat = _num(coords[1])
        if lon is None or lat is None:
            return []
        if not (-180.0 <= lon <= 180.0 and -90.0 <= lat <= 90.0):
            return []
        return [(lon, lat)]
    points: list[tuple[float, float]] = []
    for item in coords:
        points.extend(_collect_lonlat(item))
    return points


def _geometry_center(geometry: Any) -> tuple[float | None, float | None]:
    """Return a representative (lat, lon) for an Open511 geometry.

    Points use their coordinate; lines and polygons use the centre of their bounding
    box so a single normalized lat/lon exists for every event.
    """
    if not isinstance(geometry, dict):
        return None, None
    gtype = str(geometry.get("type") or "").strip()
    if gtype.lower() not in ("point", "linestring", "polygon", "multilinestring", "multipolygon"):
        return None, None
    points = _collect_lonlat(geometry.get("coordinates"))
    if not points:
        return None, None
    if len(points) == 1:
        lon, lat = points[0]
        return round(lat, 6), round(lon, 6)
    lons = [p[0] for p in points]
    lats = [p[1] for p in points]
    lat = (min(lats) + max(lats)) / 2.0
    lon = (min(lons) + max(lons)) / 2.0
    return round(lat, 6), round(lon, 6)


def _iso_key(value: Any) -> float:
    text = _clean(value)
    if not text:
        return 0.0
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(text).timestamp()
    except ValueError:
        return 0.0


def _normalize_road_event(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    event_id = _clean(raw.get("id"))
    if not event_id:
        return None
    road_names: list[str] = []
    roads = raw.get("roads")
    if isinstance(roads, list):
        for road in roads:
            if isinstance(road, dict):
                name = _clean(road.get("name"))
                if name and name not in road_names:
                    road_names.append(name)
    title = _clean(raw.get("headline")) or _clean(raw.get("event_type")) or "Road event"
    status_raw = _clean(raw.get("status")) or "unknown"
    severity_raw = _clean(raw.get("severity")) or "unknown"
    severity = severity_raw.lower()
    if severity not in VALID_SEVERITIES:
        severity = "unknown"
    lat, lon = _geometry_center(raw.get("geography"))
    url = _clean(raw.get("url"))
    event_type = _clean(raw.get("event_type"))
    item: dict[str, Any] = {
        "id": event_id,
        "road": ", ".join(road_names) if road_names else None,
        "title": title,
        "description": _clean(raw.get("description")),
        "status": status_raw.lower(),
        "severity": severity,
        "lat": lat,
        "lon": lon,
        "updated": _clean(raw.get("updated")) or _clean(raw.get("created")),
        "url": url if _is_http_url(url) else None,
    }
    if event_type:
        item["event_type"] = event_type.lower()
    return item


def _normalize_service(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    code = _clean(raw.get("service_code"))
    if not code:
        return None
    name = _clean(raw.get("service_name")) or _clean(raw.get("name")) or code
    item: dict[str, Any] = {
        "service_code": code,
        "name": name,
        "description": _clean(raw.get("description")),
    }
    group = _clean(raw.get("group"))
    if group:
        item["group"] = group
    service_type = _clean(raw.get("type"))
    if service_type:
        item["type"] = service_type.lower()
    if isinstance(raw.get("metadata"), bool):
        item["metadata"] = raw["metadata"]
    keywords = _clean(raw.get("keywords"))
    if keywords:
        item["keywords"] = keywords
    return item


def _normalize_request(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    request_id = _clean(raw.get("service_request_id")) or _clean(raw.get("id"))
    if not request_id:
        return None
    lat_raw = raw.get("lat")
    lon_raw = raw.get("long") if raw.get("long") is not None else raw.get("lon")
    lat, lon = _coord_pair(lat_raw, lon_raw)
    requested_at = _clean(raw.get("requested_datetime")) or _clean(raw.get("requested_at"))
    updated_at = _clean(raw.get("updated_datetime")) or _clean(raw.get("updated_at"))
    status_raw = _clean(raw.get("status")) or "unknown"
    item: dict[str, Any] = {
        "id": request_id,
        "service_code": _clean(raw.get("service_code")) or "",
        "status": status_raw.lower(),
        "address": _clean(raw.get("address")),
        "lat": lat,
        "lon": lon,
        "requested_at": requested_at,
        "updated_at": updated_at or requested_at,
        "description": _clean(raw.get("description")),
    }
    service_name = _clean(raw.get("service_name"))
    if service_name:
        item["service_name"] = service_name
    return item


def _open311_list(payload: Any, source: str) -> list[Any]:
    if isinstance(payload, dict):
        if "code" in payload and "description" in payload:
            raise CivicError(
                f"{source}: Open311 error {payload.get('code')}: {payload.get('description')}",
                reason="upstream_error",
            )
        for key in ("services", "service_requests", "requests"):
            if isinstance(payload.get(key), list):
                payload = payload[key]
                break
        else:
            raise CivicError(
                f"{source}: unexpected Open311 response (expected a JSON list).",
                reason="bad_upstream_response",
            )
    if not isinstance(payload, list):
        raise CivicError(
            f"{source}: unexpected Open311 response (expected a JSON list).",
            reason="bad_upstream_response",
        )
    if payload and all(
        isinstance(item, dict)
        and "description" in item
        and ("code" in item or "status" in item)
        and "service_request_id" not in item
        and "service_code" not in item
        for item in payload
    ):
        first = payload[0]
        raise CivicError(
            f"{source}: Open311 error {first.get('code', first.get('status'))}: "
            f"{first.get('description')}",
            reason="upstream_error",
        )
    return payload


class CivicStore:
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
            except Exception:
                continue
            if value is not None:
                out[key] = value
        return out

    def _setting(self, key: str) -> Any:
        return self._settings.get(key, DEFAULTS[key])

    def _int_setting(self, key: str, default: int, low: int, high: int) -> int:
        value = _int_or_none(self._setting(key))
        if value is None:
            value = default
        return max(low, min(high, value))

    def _timeout(self) -> float:
        return float(self._int_setting("request_timeout_seconds", 15, 1, 120))

    def _open511_base(self) -> str:
        raw = str(self._setting("open511_base") or OPEN511_DEFAULT_BASE).strip()
        return _validate_http_url(raw, field="open511_base", allow_http=False)

    def _cities(self) -> dict[str, dict[str, Any]]:
        registry: dict[str, dict[str, Any]] = {}
        for slug, builtin in BUILTIN_CITIES.items():
            entry = dict(builtin)
            entry["aliases"] = list(builtin.get("aliases") or [])
            registry[slug] = entry
        raw = str(self._setting("cities") or "").strip()
        if not raw:
            return registry
        try:
            parsed = json.loads(raw)
        except ValueError as exc:
            raise CivicError(f"cities setting is not valid JSON: {exc}", reason="invalid_settings") from exc
        if not isinstance(parsed, dict):
            raise CivicError(
                "cities setting must be a JSON object keyed by city slug.", reason="invalid_settings"
            )
        for raw_key, value in parsed.items():
            slug = _city_key(raw_key)
            if not _SLUG_RE.match(slug):
                raise CivicError(f"cities: invalid city key {raw_key!r}.", reason="invalid_settings")
            if value is None:
                registry.pop(slug, None)
                continue
            if not isinstance(value, dict):
                raise CivicError(
                    f"cities[{raw_key!r}]: entry must be an object or null.", reason="invalid_settings"
                )
            status = str(value.get("status") or ("verified" if value.get("base_url") else "link_only")).strip().lower()
            if status not in ("verified", "link_only", "unavailable"):
                raise CivicError(
                    f"cities[{raw_key!r}]: status must be verified, link_only or unavailable.",
                    reason="invalid_settings",
                )
            base_url = value.get("base_url")
            if status == "verified":
                if not base_url:
                    raise CivicError(
                        f"cities[{raw_key!r}]: verified entries require base_url.",
                        reason="invalid_settings",
                    )
                base_url = _validate_http_url(
                    base_url, field=f"cities[{raw_key!r}].base_url", allow_http=False
                )
            else:
                base_url = None
            portal_url = value.get("portal_url")
            if portal_url:
                portal_url = _validate_http_url(
                    portal_url, field=f"cities[{raw_key!r}].portal_url", allow_http=True
                )
            else:
                portal_url = None
            jurisdiction_id = value.get("jurisdiction_id")
            if jurisdiction_id:
                jurisdiction_id = str(jurisdiction_id).strip().lower()
                if not _JURISDICTION_RE.match(jurisdiction_id) or ".." in jurisdiction_id:
                    raise CivicError(
                        f"cities[{raw_key!r}]: invalid jurisdiction_id {jurisdiction_id!r}.",
                        reason="invalid_settings",
                    )
            else:
                jurisdiction_id = None
            aliases = value.get("aliases")
            if not isinstance(aliases, list):
                aliases = []
            entry = {
                "label": str(value.get("label") or raw_key),
                "country": str(value.get("country") or ""),
                "status": status,
                "base_url": base_url,
                "jurisdiction_id": jurisdiction_id,
                "portal_url": portal_url,
                "aliases": [str(alias) for alias in aliases if str(alias).strip()],
                "verified_at": value.get("verified_at") if status == "verified" else None,
                "verification": value.get("verification") if status == "verified" else None,
                "notes": str(value.get("notes") or ""),
            }
            registry[slug] = entry
        return registry

    def _resolve_city(self, city: Any) -> tuple[str, dict[str, Any]]:
        key = _city_key(city)
        if not key:
            raise CivicError("city is required.", reason="invalid_city")
        registry = self._cities()
        if key in registry:
            return key, registry[key]
        for slug, entry in registry.items():
            for alias in entry.get("aliases") or []:
                if _city_key(alias) == key:
                    return slug, entry
        verified = sorted(slug for slug, entry in registry.items() if entry.get("status") == "verified")
        link_only = sorted(slug for slug, entry in registry.items() if entry.get("status") == "link_only")
        unavailable = sorted(slug for slug, entry in registry.items() if entry.get("status") == "unavailable")
        raise CivicError(
            f"Unknown city {str(city)!r}. Known cities: {', '.join(sorted(registry)) or 'none'} "
            f"(verified: {', '.join(verified) or 'none'}; link_only: {', '.join(link_only) or 'none'}; "
            f"unavailable: {', '.join(unavailable) or 'none'}).",
            reason="unknown_city",
        )

    def _require_verified(self, slug: str, entry: dict[str, Any]) -> str:
        status = str(entry.get("status") or "unavailable")
        label = str(entry.get("label") or slug)
        if status != "verified" or not entry.get("base_url"):
            reason = status if status in ("link_only", "unavailable") else "no_endpoint"
            notes = str(entry.get("notes") or "").strip()
            portal = entry.get("portal_url")
            detail = f" {notes}" if notes else ""
            link = f" Portal/dataset: {portal}" if portal else ""
            raise CivicError(
                f"{label}: Open311 is {status} — no confirmed endpoint.{detail}{link}",
                reason=reason,
            )
        return label

    # -- HTTP -----------------------------------------------------------------

    def _fetch_json(
        self,
        source: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
    ) -> Any:
        merged = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if headers:
            merged.update({str(k): str(v) for k, v in headers.items()})
        if self._fetcher is not None:
            try:
                payload = self._fetcher(url, merged)
            except CivicError:
                raise
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise CivicError(
                    f"{source}: request failed ({type(exc).__name__}).", reason="network"
                ) from exc
            if isinstance(payload, (bytes, bytearray, str)):
                try:
                    return json.loads(payload.decode("utf-8", "replace") if isinstance(payload, (bytes, bytearray)) else payload)
                except (ValueError, TypeError) as exc:
                    raise CivicError(
                        f"{source}: response was not valid JSON.", reason="bad_upstream_response"
                    ) from exc
            return payload
        request = urllib.request.Request(url, headers=merged, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=self._timeout()) as response:
                body = response.read(MAX_BODY_BYTES + 1)
                if len(body) > MAX_BODY_BYTES:
                    raise CivicError(f"{source}: response too large.", reason="too_large")
                return json.loads(body.decode("utf-8", "replace"))
        except CivicError:
            raise
        except urllib.error.HTTPError as exc:
            raise CivicError(f"{source}: HTTP {int(exc.code)}.", reason="http") from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise CivicError(
                f"{source}: network error ({type(exc).__name__}).", reason="network"
            ) from exc
        except (ValueError, TypeError) as exc:
            raise CivicError(
                f"{source}: response was not valid JSON.", reason="bad_upstream_response"
            ) from exc

    def _open311_url(self, entry: dict[str, Any], resource: str, params: dict[str, str]) -> str:
        base = str(entry["base_url"]).rstrip("/")
        query = dict(params)
        jurisdiction_id = entry.get("jurisdiction_id")
        if jurisdiction_id:
            query["jurisdiction_id"] = str(jurisdiction_id)
        url = f"{base}/{resource}"
        if query:
            url += "?" + urllib.parse.urlencode(query)
        return url

    # -- Open511 road events --------------------------------------------------

    def road_events(
        self,
        *,
        jurisdiction: str | None = None,
        bbox: str | None = None,
        limit: int = 20,
    ) -> dict[str, Any]:
        limit_value = max(1, min(int(limit if limit is not None else 20), OPEN511_MAX_LIMIT))
        base = self._open511_base()
        explicit = jurisdiction is not None and str(jurisdiction).strip() != ""
        raw_jurisdiction = str(jurisdiction).strip().lower() if explicit else ""
        jurisdiction_id: str | None = None
        if not explicit:
            if base == OPEN511_DEFAULT_BASE:
                jurisdiction_id = OPEN511_JURISDICTIONS[OPEN511_DEFAULT_JURISDICTION]["id"]
                selected = OPEN511_DEFAULT_JURISDICTION
            else:
                selected = "all"
        elif raw_jurisdiction in ("all", "*"):
            selected = "all"
        else:
            jurisdiction_id = _resolve_jurisdiction(raw_jurisdiction)
            selected = jurisdiction_id
        norm_bbox = _normalize_bbox(bbox) if bbox not in (None, "") else None
        params: dict[str, str] = {
            "format": "json",
            "status": "ACTIVE",
            "limit": str(limit_value),
        }
        if jurisdiction_id:
            params["jurisdiction"] = jurisdiction_id
        if norm_bbox:
            params["bbox"] = norm_bbox
        url = f"{base}/events?{urllib.parse.urlencode(params)}"
        if base == OPEN511_DEFAULT_BASE:
            source = "DriveBC Open511"
        else:
            source = f"Open511 ({urllib.parse.urlsplit(base).hostname})"
        payload = self._fetch_json(source, url, headers={"Accept": "application/json"})
        if not isinstance(payload, dict) or not isinstance(payload.get("events"), list):
            raise CivicError(
                f"{source}: unexpected response (missing events list).",
                reason="bad_upstream_response",
            )
        raw_events = payload["events"]
        by_id: dict[str, dict[str, Any]] = {}
        skipped = 0
        for raw in raw_events:
            item = _normalize_road_event(raw)
            if item is None:
                skipped += 1
                continue
            by_id.setdefault(item["id"], item)
        events = list(by_id.values())
        events.sort(key=lambda item: (SEVERITY_RANK.get(item["severity"], 4), -_iso_key(item["updated"])))
        events = events[:limit_value]
        if base == OPEN511_DEFAULT_BASE:
            attribution = (
                "Open511 data from DriveBC (Open Government Licence - British Columbia)."
            )
        else:
            attribution = f"Open511 data from {urllib.parse.urlsplit(base).hostname}."
        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "source": "open511",
            "base_url": base,
            "jurisdiction": selected,
            "count": len(events),
            "retrieved": len(raw_events),
            "skipped": skipped,
            "events": events,
            "query": {
                "format": "json",
                "status": "ACTIVE",
                "jurisdiction": jurisdiction_id,
                "bbox": norm_bbox,
                "limit": limit_value,
            },
            "note": (
                f"{attribution} Active road events only (status=ACTIVE); title is the "
                "published headline, severity and status are lower-cased, and LineString/"
                "Polygon events use their bounding-box centre for lat/lon. Feeds may lag or "
                "omit updates — informational only, not for safety-critical or legal use."
            ),
        }

    # -- Open311 services -----------------------------------------------------

    def services(self, city: Any) -> dict[str, Any]:
        slug, entry = self._resolve_city(city)
        label = self._require_verified(slug, entry)
        url = self._open311_url(entry, "services.json", {})
        source = f"{label} Open311"
        payload = self._fetch_json(source, url, headers={"Accept": "application/json"})
        raw_items = _open311_list(payload, source)
        services: list[dict[str, Any]] = []
        seen: set[str] = set()
        skipped = 0
        for raw in raw_items:
            item = _normalize_service(raw)
            if item is None:
                skipped += 1
                continue
            if item["service_code"] in seen:
                continue
            seen.add(item["service_code"])
            services.append(item)
        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "source": "open311",
            "city": slug,
            "label": label,
            "count": len(services),
            "services": services,
            "skipped": skipped,
            "source_url": url,
            "query": {},
            "note": (
                f"Open311 GeoReport v2 service list published by {label}. Codes, names and "
                "descriptions are the city's own; services with metadata=true may define "
                "extra request form fields not returned here."
            ),
        }

    # -- Open311 requests -----------------------------------------------------

    def requests(
        self,
        city: Any,
        *,
        status: str | None = "open",
        service_code: str | None = None,
        limit: int = 20,
    ) -> dict[str, Any]:
        slug, entry = self._resolve_city(city)
        label = self._require_verified(slug, entry)
        status_value = str(status).strip().lower() if status is not None else "open"
        if not status_value:
            status_value = "open"
        if status_value not in OPEN311_VALID_STATUSES:
            raise CivicError(
                "status must be 'open', 'closed' or 'all'.", reason="invalid_status"
            )
        limit_value = max(1, min(int(limit if limit is not None else 20), OPEN311_MAX_LIMIT))
        code = _clean(service_code)
        if code is not None and (len(code) > 200 or any(ord(ch) < 32 for ch in code)):
            raise CivicError(
                "service_code must be a single code of at most 200 characters.",
                reason="invalid_service_code",
            )
        params: dict[str, str] = {}
        if status_value != "all":
            params["status"] = status_value
        if code:
            params["service_code"] = code
        params["page"] = "1"
        params["page_size"] = str(limit_value)
        url = self._open311_url(entry, "requests.json", params)
        source = f"{label} Open311"
        payload = self._fetch_json(source, url, headers={"Accept": "application/json"})
        raw_items = _open311_list(payload, source)
        requests: list[dict[str, Any]] = []
        seen: set[str] = set()
        skipped = 0
        for raw in raw_items:
            item = _normalize_request(raw)
            if item is None:
                skipped += 1
                continue
            if item["id"] in seen:
                continue
            seen.add(item["id"])
            requests.append(item)
        requests = requests[:limit_value]
        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "source": "open311",
            "city": slug,
            "label": label,
            "count": len(requests),
            "retrieved": len(raw_items),
            "skipped": skipped,
            "status": status_value,
            "requests": requests,
            "query": {
                "status": status_value,
                "service_code": code,
                "page": 1,
                "page_size": limit_value,
                "limit": limit_value,
            },
            "source_url": url,
            "note": (
                f"Open311 GeoReport v2 service requests published by {label}. Servers "
                "usually cover only the most recent 90 days and cap rows; page=1 and "
                "page_size=limit are sent, and results are sliced to limit. Missing "
                "coordinates are null. Informational only — confirm with the city's 311 service."
            ),
        }

    # -- status ---------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        settings_errors: list[str] = []
        base_raw = str(self._setting("open511_base") or OPEN511_DEFAULT_BASE).strip()
        try:
            base = self._open511_base()
            base_valid = True
        except CivicError as exc:
            base = base_raw
            base_valid = False
            settings_errors.append(str(exc))
        try:
            registry = self._cities()
        except CivicError as exc:
            registry = {}
            for slug, builtin in BUILTIN_CITIES.items():
                entry = dict(builtin)
                entry["aliases"] = list(builtin.get("aliases") or [])
                registry[slug] = entry
            settings_errors.append(str(exc))
        cities: dict[str, dict[str, Any]] = {}
        for slug, entry in sorted(registry.items()):
            item = {
                "label": entry.get("label") or slug,
                "country": entry.get("country") or "",
                "status": entry.get("status") or "link_only",
                "verified": bool(entry.get("status") == "verified" and entry.get("base_url")),
                "verified_at": entry.get("verified_at"),
                "base_url": entry.get("base_url"),
                "jurisdiction_id": entry.get("jurisdiction_id"),
                "portal_url": entry.get("portal_url"),
                "notes": entry.get("notes") or "",
            }
            if entry.get("verification"):
                item["verification"] = entry["verification"]
            cities[slug] = item
        verified = sorted(slug for slug, item in cities.items() if item["status"] == "verified" and item["verified"])
        link_only = sorted(slug for slug, item in cities.items() if item["status"] == "link_only")
        unavailable = sorted(slug for slug, item in cities.items() if item["status"] == "unavailable")
        default_endpoint = f"{OPEN511_DEFAULT_BASE}/events"
        is_default_base = base_valid and base == OPEN511_DEFAULT_BASE
        return {
            "ok": True,
            "plugin": "civic-311",
            "version": VERSION,
            "checked_at": iso_utc(self._clock()),
            "open511": {
                "base_url": base,
                "valid": base_valid,
                "endpoint": f"{base}/events" if base_valid else None,
                "default_jurisdiction": OPEN511_DEFAULT_JURISDICTION,
                "jurisdiction_id": OPEN511_JURISDICTIONS[OPEN511_DEFAULT_JURISDICTION]["id"]
                if is_default_base
                else None,
                "max_limit": OPEN511_MAX_LIMIT,
                "verified": is_default_base,
                "verified_at": VERIFIED_AT if is_default_base else None,
                "verification": (
                    "GET https://api.open511.gov.bc.ca/events?format=json returned HTTP 200 "
                    "JSON on 2027-01-02 (299 active events; Point and LineString geometries; "
                    "limit, jurisdiction and bbox filters confirmed)."
                )
                if is_default_base
                else None,
                "query": "format=json&status=ACTIVE&limit=N[&jurisdiction=...][&bbox=...]",
                "default_endpoint": default_endpoint,
            },
            "cities": cities,
            "verified_cities": verified,
            "link_only_cities": link_only,
            "unavailable_cities": unavailable,
            "settings": {
                "open511_base": base_raw,
                "request_timeout_seconds": self._timeout(),
                "cities_override": bool(str(self._setting("cities") or "").strip()),
            },
            "timeout_seconds": self._timeout(),
            "settings_errors": settings_errors,
            "notes": [
                "Registry status: 'verified' means a live HTTP check returned valid Open311 "
                "JSON on 2027-01-02; 'link_only' means no confirmed Open311 endpoint (portal "
                "or dataset link only); 'unavailable' means a previously listed endpoint "
                "failed a live probe. No endpoint URL is invented for link_only/unavailable cities.",
                "Road events depend on Open511. Only DriveBC is built in; set open511_base "
                "to another Open511 jurisdiction endpoint (https) and pass jurisdiction='all' "
                "or that endpoint's jurisdiction id.",
                "No API keys, files, cache, telemetry, subprocesses or background polling; "
                "responses are fetched live on each call. Public feeds may lag or be unavailable.",
                "Informational only — not official advice and not for safety-critical decisions.",
            ],
        }
