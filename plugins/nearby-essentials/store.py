"""Nearby public infrastructure lookup for the nearby-essentials plugin.

Data comes from the keyless OpenStreetMap Overpass API. A search builds a
small Overpass QL query from a validated numeric latitude/longitude, radius and
an allowlisted category tag filter, POSTs it (form field ``data``) to
``https://overpass-api.de/api/interpreter`` and optionally tries the mirror
``https://overpass.kumi.systems/api/interpreter`` if the primary fails.

Production transport is stdlib ``urllib`` only: HTTPS, a descriptive
User-Agent, a per-request timeout and an 8 MiB response cap. Tests inject a
``fetcher(url, headers, body)`` returning decoded JSON or monkeypatch
``urllib.request.urlopen`` so no test touches the network.

OpenStreetMap data is © OpenStreetMap contributors and available under the
Open Database License (ODbL) 1.0. Data completeness varies; this is not an
emergency service.
"""
from __future__ import annotations

import gzip
import json
import math
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

VERSION = "0.1.0"
USER_AGENT = "Eva Nearby Essentials/0.1"
PLUGIN_NAME = "nearby-essentials"

PRIMARY_NAME = "overpass-api.de"
PRIMARY_ENDPOINT = "https://overpass-api.de/api/interpreter"
FALLBACK_NAME = "overpass.kumi.systems"
FALLBACK_ENDPOINT = "https://overpass.kumi.systems/api/interpreter"

# Overpass QL timeout (seconds) and HTTP request timeout default.
QUERY_TIMEOUT_SECONDS = 25
MAX_BODY_BYTES = 8 * 1024 * 1024
SERVER_CANDIDATE_CAP = 50

MIN_RADIUS_M = 100
MAX_RADIUS_M = 5000
DEFAULT_RADIUS_M = 700
MIN_LIMIT = 1
MAX_LIMIT = 50
DEFAULT_LIMIT = 20

DEFAULTS: dict[str, Any] = {
    "request_timeout_seconds": 25,
    "default_radius_m": DEFAULT_RADIUS_M,
    "default_limit": DEFAULT_LIMIT,
    "use_mirror_fallback": True,
}

# Curated allowlist: the only strings that can reach an Overpass QL query.
# Tag choices were verified against the live Overpass API on 2027-01-02 where
# noted; ``aed`` uses emergency=defibrillator because Taginfo showed ~183k uses
# of emergency=defibrillator and 0 uses of emergency=aed on that date.
CATEGORIES: dict[str, dict[str, Any]] = {
    "hospital": {
        "label": "Hospital",
        "osm_tags": ["amenity=hospital"],
        "filters": (("amenity", "hospital"),),
        "note": "General hospitals and hospital campuses tagged amenity=hospital.",
    },
    "clinic": {
        "label": "Clinic",
        "osm_tags": ["amenity=clinic"],
        "filters": (("amenity", "clinic"),),
        "note": "Clinics tagged amenity=clinic; doctors' offices may instead be tagged amenity=doctors.",
    },
    "pharmacy": {
        "label": "Pharmacy",
        "osm_tags": ["amenity=pharmacy"],
        "filters": (("amenity", "pharmacy"),),
        "note": "Community pharmacies tagged amenity=pharmacy (live probe around Toronto found 9 within 500 m).",
    },
    "aed": {
        "label": "Automated external defibrillator (AED)",
        "osm_tags": ["emergency=defibrillator"],
        "filters": (("emergency", "defibrillator"),),
        "note": (
            "OSM tags AEDs emergency=defibrillator. Taginfo probe 2027-01-02: "
            "emergency=defibrillator ~183,701 uses; emergency=aed 0 uses — so the "
            "aed category filters emergency=defibrillator."
        ),
    },
    "fire_station": {
        "label": "Fire station",
        "osm_tags": ["amenity=fire_station"],
        "filters": (("amenity", "fire_station"),),
        "note": "Fire stations tagged amenity=fire_station.",
    },
    "police": {
        "label": "Police station",
        "osm_tags": ["amenity=police"],
        "filters": (("amenity", "police"),),
        "note": "Police stations tagged amenity=police.",
    },
    "toilets": {
        "label": "Public toilets",
        "osm_tags": ["amenity=toilets"],
        "filters": (("amenity", "toilets"),),
        "note": "Public toilets tagged amenity=toilets; access and fee details vary in OSM tags.",
    },
    "drinking_water": {
        "label": "Drinking water",
        "osm_tags": ["amenity=drinking_water"],
        "filters": (("amenity", "drinking_water"),),
        "note": "Drinking water points tagged amenity=drinking_water.",
    },
    "playground": {
        "label": "Playground",
        "osm_tags": ["leisure=playground"],
        "filters": (("leisure", "playground"),),
        "note": "Playgrounds tagged leisure=playground.",
    },
    "charging_station": {
        "label": "EV charging station",
        "osm_tags": ["amenity=charging_station"],
        "filters": (("amenity", "charging_station"),),
        "note": "EV charging stations tagged amenity=charging_station; connector, power and availability vary.",
    },
    "shelter": {
        "label": "Shelter",
        "osm_tags": ["amenity=shelter"],
        "filters": (("amenity", "shelter"),),
        "note": "Shelters tagged amenity=shelter (bus shelters, weather shelters, etc.); check tags/description for purpose.",
    },
    "bicycle_repair": {
        "label": "Bicycle repair station",
        "osm_tags": ["amenity=bicycle_repair_station"],
        "filters": (("amenity", "bicycle_repair_station"),),
        "note": "Public bicycle repair stations tagged amenity=bicycle_repair_station.",
    },
}

ATTRIBUTION = {
    "text": "© OpenStreetMap contributors",
    "licence": "ODbL 1.0 (Open Database License)",
    "url": "https://www.openstreetmap.org/copyright",
    "note": "Attribution required; share-alike applies to derived databases.",
}
ATTRIBUTION_TEXT = "© OpenStreetMap contributors · ODbL 1.0 · https://www.openstreetmap.org/copyright"

CAVEATS = [
    "OpenStreetMap is crowd-sourced: coverage, names, phone numbers, opening hours and accessibility tags vary and may be missing or stale.",
    "Overpass results are limited to the 50 nearest-by-id candidates returned in the server cap, then sorted by Haversine distance; very dense areas or a large radius may omit some places.",
    "Not an emergency service and not a substitute for local emergency numbers, official facility directories or live availability (e.g. AED status, charger occupancy).",
    "Wheelchair, opening_hours and phone fields are passed through as tagged in OSM and are not verified.",
]

POLICY_NOTES = [
    "Overpass API is a shared, best-effort community service with no keyless quota; follow the usage policy: small radius, one query at a time, no polling or bulk harvesting, and cache results.",
    "Each search makes at most 2 HTTP requests: the primary endpoint plus one mirror attempt only if the primary fails (network, timeout, 429 or 5xx).",
    "The Overpass QL query uses timeout 25 seconds and requests at most 50 candidates (out center 50); numeric coordinates and radius are validated and the category tag filter comes from a fixed allowlist.",
    "The descriptive User-Agent 'Eva Nearby Essentials/0.1' is sent on every request; responses over 8 MiB are rejected.",
    "Live probe 2027-01-02: POST https://overpass-api.de/api/interpreter returned HTTP 200 for a 500 m pharmacy query around Toronto (43.6532, -79.3832), 9 elements in ~4.8 KB. The kumi.systems mirror answered HTTP 504 'server is probably too busy' for the same probe; it is kept only as an optional fallback and is not guaranteed.",
]

Fetcher = Callable[[str, dict[str, str], bytes], Any]


class NearbyError(RuntimeError):
    """An expected failure returned to the model as a ToolError."""

    def __init__(self, message: str, *, reason: str = "error") -> None:
        super().__init__(message)
        self.reason = reason


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _num(value: Any) -> float | int | None:
    """Parse a number defensively; reject bools and non-finite values."""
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


def _strict_int(value: Any, name: str, low: int, high: int) -> int:
    number = _num(value)
    if number is None or not float(number).is_integer():
        raise NearbyError(f"{name} must be an integer between {low} and {high}.", reason="invalid_args")
    ivalue = int(number)
    if not low <= ivalue <= high:
        raise NearbyError(f"{name} must be between {low} and {high} (got {ivalue}).", reason="invalid_args")
    return ivalue


def _coord(value: Any, name: str, low: float, high: float) -> float:
    number = _num(value)
    if number is None or not low <= float(number) <= high:
        raise NearbyError(
            f"{name} must be a number between {low:g} and {high:g} (got {value!r}).",
            reason="invalid_args",
        )
    return float(number)


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in metres between two WGS84 points."""
    radius_m = 6371008.8
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    return 2.0 * radius_m * math.asin(min(1.0, math.sqrt(a)))


def _first_tag(tags: dict[str, Any], *keys: str) -> str | None:
    for key in keys:
        text = _clean(tags.get(key))
        if text:
            return text
    return None


def _website(value: Any) -> str | None:
    text = _clean(value)
    if not text:
        return None
    lowered = text.lower()
    if lowered.startswith("https://") or lowered.startswith("http://"):
        return text
    return None


def _address_short(tags: dict[str, Any]) -> str | None:
    line = _clean(
        " ".join(part for part in (tags.get("addr:housenumber"), tags.get("addr:street")) if _clean(part))
    ) or _clean(tags.get("addr:full"))
    parts: list[str] = []
    if line:
        parts.append(line)
    for key in ("addr:city", "addr:postcode"):
        value = _clean(tags.get(key))
        if value:
            parts.append(value)
    return ", ".join(parts) or None


def _lat_lon(element: dict[str, Any]) -> tuple[float, float] | None:
    etype = element.get("type")
    if etype == "node":
        raw_lat, raw_lon = element.get("lat"), element.get("lon")
    elif etype in ("way", "relation"):
        center = element.get("center")
        if not isinstance(center, dict):
            return None
        raw_lat, raw_lon = center.get("lat"), center.get("lon")
    else:
        return None
    lat = _num(raw_lat)
    lon = _num(raw_lon)
    if lat is None or lon is None:
        return None
    if not -90.0 <= float(lat) <= 90.0 or not -180.0 <= float(lon) <= 180.0:
        return None
    return float(lat), float(lon)


def normalize_element(
    element: Any, category: str, origin_lat: float, origin_lon: float
) -> dict[str, Any] | None:
    """Normalize one Overpass element; return None if unusable."""
    if not isinstance(element, dict):
        return None
    etype = element.get("type")
    eid = element.get("id")
    if etype not in ("node", "way", "relation"):
        return None
    if isinstance(eid, bool) or not isinstance(eid, int):
        return None
    coords = _lat_lon(element)
    if coords is None:
        return None
    lat, lon = coords
    tags = element.get("tags") if isinstance(element.get("tags"), dict) else {}
    distance = haversine_m(origin_lat, origin_lon, lat, lon)
    return {
        "osm_type": etype,
        "osm_id": eid,
        "name": _first_tag(tags, "name", "brand", "operator"),
        "category": category,
        "lat": lat,
        "lon": lon,
        "address_short": _address_short(tags),
        "phone": _first_tag(tags, "phone", "contact:phone", "contact:mobile"),
        "opening_hours": _clean(tags.get("opening_hours")),
        "wheelchair": _clean(tags.get("wheelchair")),
        "website": _website(_first_tag(tags, "website", "contact:website")),
        "osm_url": f"https://www.openstreetmap.org/{etype}/{eid}",
        "distance_m": round(distance, 1),
    }


def build_query(category: str, lat: float, lon: float, radius_m: int, limit: int = DEFAULT_LIMIT) -> str:
    """Build a safe Overpass QL query from validated values and an allowlisted category.

    No caller-supplied text other than the allowlisted category tag pair and
    validated numbers reaches the query. ``limit`` is accepted for signature
    clarity; the server candidate cap is fixed at 50 and results are trimmed
    after distance sorting.
    """
    if category not in CATEGORIES:
        raise ValueError(f"unsupported category: {category!r}")
    lat_f = _coord(lat, "lat", -90.0, 90.0)
    lon_f = _coord(lon, "lon", -180.0, 180.0)
    radius = _strict_int(radius_m, "radius_m", MIN_RADIUS_M, MAX_RADIUS_M)
    _strict_int(limit, "limit", MIN_LIMIT, MAX_LIMIT)
    clauses = []
    for key, value in CATEGORIES[category]["filters"]:
        clauses.append(f'nwr["{key}"="{value}"](around:{radius},{lat_f:.6f},{lon_f:.6f});')
    return (
        f"[out:json][timeout:{QUERY_TIMEOUT_SECONDS}];"
        f"({''.join(clauses)});"
        f"out center {SERVER_CANDIDATE_CAP};"
    )


def _decode_json(body: bytes) -> Any:
    if body[:2] == b"\x1f\x8b":
        try:
            body = gzip.decompress(body)
        except OSError as exc:
            raise NearbyError("Upstream sent an unreadable gzip response.", reason="bad_upstream_response") from exc
    if len(body) > MAX_BODY_BYTES:
        raise NearbyError("Response too large.", reason="too_large")
    try:
        return json.loads(body.decode("utf-8", "replace"))
    except (ValueError, TypeError) as exc:
        raise NearbyError("Overpass response was not valid JSON.", reason="bad_upstream_response") from exc


def _http_detail(exc: urllib.error.HTTPError) -> str:
    try:
        raw = exc.read(2048)
    except Exception:  # noqa: BLE001 - error body is best effort
        return ""
    if not raw:
        return ""
    text = raw.decode("utf-8", "replace")
    text = re.sub(r"<[^>]+>", " ", text)
    text = " ".join(text.split())
    return f": {text[:240]}" if text else ""


class NearbyStore:
    def __init__(self, services: Any, *, fetcher: Fetcher | None = None) -> None:
        self._services = services
        self._fetcher = fetcher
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
            except Exception:  # noqa: BLE001 - tolerate odd settings hosts
                continue
            if value is not None:
                out[key] = value
        return out

    def _int_setting(self, key: str, default: int, low: int, high: int) -> int:
        raw = _num(self._settings.get(key))
        if raw is None or not float(raw).is_integer():
            return default
        return max(low, min(high, int(raw)))

    def _bool_setting(self, key: str, default: bool) -> bool:
        value = self._settings.get(key, default)
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            low = value.strip().lower()
            if low in ("1", "true", "yes", "on"):
                return True
            if low in ("0", "false", "no", "off"):
                return False
        if isinstance(value, (int, float)) and value in (0, 1):
            return bool(value)
        return default

    def _timeout(self) -> float:
        return float(self._int_setting("request_timeout_seconds", 25, 5, 60))

    def _default_radius(self) -> int:
        return self._int_setting("default_radius_m", DEFAULT_RADIUS_M, MIN_RADIUS_M, MAX_RADIUS_M)

    def _default_limit(self) -> int:
        return self._int_setting("default_limit", DEFAULT_LIMIT, MIN_LIMIT, MAX_LIMIT)

    def _fallback_enabled(self) -> bool:
        return self._bool_setting("use_mirror_fallback", True)

    def _endpoints(self) -> list[dict[str, str]]:
        endpoints = [{"name": PRIMARY_NAME, "url": PRIMARY_ENDPOINT, "role": "primary"}]
        if self._fallback_enabled():
            endpoints.append({"name": FALLBACK_NAME, "url": FALLBACK_ENDPOINT, "role": "fallback"})
        return endpoints

    # -- HTTP -----------------------------------------------------------------

    def _fetch_json(self, source: str, url: str, body: bytes) -> Any:
        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
            "Content-Type": "application/x-www-form-urlencoded",
        }
        if self._fetcher is not None:
            try:
                return self._fetcher(url, dict(headers), body)
            except NearbyError:
                raise
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise NearbyError(f"{source}: request failed ({type(exc).__name__})", reason="network") from exc
        request = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=self._timeout()) as response:
                raw = response.read(MAX_BODY_BYTES + 1)
                if len(raw) > MAX_BODY_BYTES:
                    raise NearbyError(f"{source}: response too large", reason="too_large")
                return _decode_json(raw)
        except NearbyError:
            raise
        except urllib.error.HTTPError as exc:
            code = int(exc.code)
            detail = _http_detail(exc)
            if code == 429:
                raise NearbyError(
                    f"{source}: Overpass rate limit hit (HTTP 429); wait before retrying{detail}",
                    reason="rate_limited",
                ) from exc
            if code in (500, 502, 503, 504):
                raise NearbyError(
                    f"{source}: Overpass server unavailable or busy (HTTP {code}){detail}",
                    reason="busy",
                ) from exc
            if code == 400:
                raise NearbyError(
                    f"{source}: Overpass rejected the query (HTTP 400){detail}",
                    reason="bad_request",
                ) from exc
            raise NearbyError(f"{source}: HTTP {code}{detail}", reason="http") from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise NearbyError(f"{source}: network error ({type(exc).__name__})", reason="network") from exc
        except (ValueError, TypeError) as exc:
            raise NearbyError(f"{source}: response was not valid JSON", reason="bad_upstream_response") from exc

    @staticmethod
    def _validate_payload(source: str, payload: Any) -> None:
        if not isinstance(payload, dict):
            raise NearbyError(f"{source}: unexpected response shape", reason="bad_upstream_response")
        remark = payload.get("remark")
        if isinstance(remark, str) and remark.strip():
            low = remark.lower()
            if "error" in low or "timed out" in low or "timeout" in low:
                raise NearbyError(
                    f"{source}: Overpass runtime error: {remark.strip()[:200]}",
                    reason="upstream_error",
                )
        if not isinstance(payload.get("elements"), list):
            raise NearbyError(f"{source}: response missing elements list", reason="bad_upstream_response")

    def _post_query(self, query: str) -> tuple[dict[str, Any], str, bool, int]:
        body = urllib.parse.urlencode({"data": query}).encode("utf-8")
        endpoints = self._endpoints()
        errors: list[tuple[str, NearbyError]] = []
        for index, endpoint in enumerate(endpoints):
            try:
                payload = self._fetch_json(endpoint["name"], endpoint["url"], body)
                self._validate_payload(endpoint["name"], payload)
                return payload, endpoint["url"], index > 0, index + 1
            except NearbyError as exc:
                errors.append((endpoint["name"], exc))
                retryable = exc.reason in {
                    "network",
                    "busy",
                    "rate_limited",
                    "http",
                    "bad_upstream_response",
                    "upstream_error",
                    "too_large",
                }
                if not retryable or index == len(endpoints) - 1:
                    break
        if not errors:
            raise NearbyError("Overpass request failed.", reason="error")
        last = errors[-1][1]
        if len(errors) > 1:
            first_name, first_exc = errors[0]
            last_name = errors[-1][0]
            raise NearbyError(
                f"All Overpass endpoints failed — {first_name}: {first_exc}; {last_name}: {last}",
                reason=last.reason,
            ) from last
        raise last

    # -- status / categories --------------------------------------------------

    def status(self) -> dict[str, Any]:
        fallback_enabled = self._fallback_enabled()
        return {
            "ok": True,
            "plugin": PLUGIN_NAME,
            "version": VERSION,
            "keyless": True,
            "sources": {
                "primary": {
                    "name": "OpenStreetMap Overpass API",
                    "endpoint": PRIMARY_ENDPOINT,
                    "method": "POST",
                    "form_field": "data",
                    "role": "primary",
                },
                "fallback": {
                    "name": "Overpass Kumi Systems mirror",
                    "endpoint": FALLBACK_ENDPOINT,
                    "method": "POST",
                    "form_field": "data",
                    "role": "fallback",
                    "enabled": fallback_enabled,
                },
            },
            "policy": {
                "user_agent": USER_AGENT,
                "query_timeout_seconds": QUERY_TIMEOUT_SECONDS,
                "request_timeout_seconds": self._timeout(),
                "response_bytes_max": MAX_BODY_BYTES,
                "radius_m": {
                    "min": MIN_RADIUS_M,
                    "max": MAX_RADIUS_M,
                    "default": self._default_radius(),
                },
                "limit": {
                    "min": MIN_LIMIT,
                    "max": MAX_LIMIT,
                    "default": self._default_limit(),
                },
                "server_candidate_cap": SERVER_CANDIDATE_CAP,
                "max_http_requests_per_search": 2 if fallback_enabled else 1,
                "rate_limit_notes": list(POLICY_NOTES),
            },
            "categories": list(CATEGORIES.keys()),
            "category_count": len(CATEGORIES),
            "timeout_seconds": self._timeout(),
            "attribution": dict(ATTRIBUTION),
            "caveats": list(CAVEATS),
            "notes": [
                "Keyless; no API key, telemetry, subprocesses or local files. Requests contact only overpass-api.de and (on fallback) overpass.kumi.systems over HTTPS.",
                "Live probe 2027-01-02: primary returned HTTP 200 for a Toronto 500 m pharmacy query; kumi.systems returned HTTP 504 'server is probably too busy' at probe time, so the mirror is a best-effort fallback only.",
            ],
        }

    def categories(self) -> dict[str, Any]:
        rows = []
        for name, spec in CATEGORIES.items():
            rows.append({
                "id": name,
                "label": spec["label"],
                "osm_tags": list(spec["osm_tags"]),
                "note": spec["note"],
            })
        return {
            "ok": True,
            "count": len(rows),
            "categories": rows,
            "attribution": dict(ATTRIBUTION),
            "caveats": list(CAVEATS),
            "notes": [
                "Category tags are a fixed allowlist mapped to Overpass QL filters; no caller-supplied tag text is used.",
                "The aed category uses OSM tag emergency=defibrillator (verified via Taginfo 2027-01-02; emergency=aed had zero uses).",
            ],
        }

    # -- search ---------------------------------------------------------------

    def search(
        self,
        lat: Any,
        lon: Any,
        category: Any,
        radius_m: Any = None,
        limit: Any = None,
    ) -> dict[str, Any]:
        lat_f = _coord(lat, "lat", -90.0, 90.0)
        lon_f = _coord(lon, "lon", -180.0, 180.0)
        if not isinstance(category, str) or not category.strip():
            raise NearbyError(
                f"category is required; supported: {', '.join(CATEGORIES)}.",
                reason="invalid_category",
            )
        category_id = category.strip().lower()
        if category_id not in CATEGORIES:
            raise NearbyError(
                f"Unsupported category '{category.strip()}'. Supported: {', '.join(CATEGORIES)}.",
                reason="invalid_category",
            )
        radius = self._default_radius() if radius_m is None else _strict_int(
            radius_m, "radius_m", MIN_RADIUS_M, MAX_RADIUS_M
        )
        max_limit = self._default_limit() if limit is None else _strict_int(
            limit, "limit", MIN_LIMIT, MAX_LIMIT
        )
        query = build_query(category_id, lat_f, lon_f, radius, max_limit)
        payload, endpoint, fallback_used, attempts = self._post_query(query)
        elements = payload.get("elements", [])
        rows: list[dict[str, Any]] = []
        for element in elements:
            row = normalize_element(element, category_id, lat_f, lon_f)
            if row is not None:
                rows.append(row)
        rows.sort(key=lambda row: (row["distance_m"], row["osm_type"], row["osm_id"]))
        selected = rows[:max_limit]
        return {
            "ok": True,
            "query": {
                "lat": lat_f,
                "lon": lon_f,
                "category": category_id,
                "radius_m": radius,
                "limit": max_limit,
            },
            "count": len(selected),
            "candidates": len(elements),
            "results": selected,
            "endpoint": endpoint,
            "fallback_used": fallback_used,
            "http_attempts": attempts,
            "attribution": ATTRIBUTION_TEXT,
            "caveats": list(CAVEATS),
            "note": (
                "Results are sorted by Haversine distance from the query point; at most 50 candidates "
                "are requested from Overpass and trimmed to limit. OpenStreetMap data completeness "
                "varies; phone, opening_hours and wheelchair tags may be missing or stale."
            ),
        }
