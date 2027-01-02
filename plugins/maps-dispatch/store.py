"""Core service for the maps-dispatch plugin.

Mapbox geocoding and driving directions over fixed HTTPS base URLs, using the
standard library only. The access token resolves from the plugin setting
``mapbox_token`` first, then environment variables ``MAPBOX_TOKEN`` /
``MAPBOX_ACCESS_TOKEN``, then the profile's declared secrets; it is never logged,
returned by status or echoed in errors.
"""

from __future__ import annotations

import json
import math
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Mapping

from hermes_sdk import Services

DEFAULT_TIMEOUT_SECONDS = 15
MIN_TIMEOUT_SECONDS = 5
MAX_TIMEOUT_SECONDS = 120

MAX_BODY_BYTES = 4 * 1024 * 1024
USER_AGENT = "EvaMapsDispatch/0.1 (+https://github.com/AkitaLabsInc/eva-market)"

GEOCODE_BASE_URL = "https://api.mapbox.com/geocoding/v5/mapbox.places"
DIRECTIONS_BASE_URL = "https://api.mapbox.com/directions/v5/mapbox/driving"

DEFAULT_GEOCODE_LIMIT = 5
MIN_GEOCODE_LIMIT = 1
MAX_GEOCODE_LIMIT = 10

_TOKEN_ENV_NAMES = ("MAPBOX_TOKEN", "MAPBOX_ACCESS_TOKEN")
_COORD_RE = re.compile(r"^\s*([+-]?\d+(?:\.\d+)?)\s*,\s*([+-]?\d+(?:\.\d+)?)\s*$")


class MapsError(RuntimeError):
    """One Mapbox request that could not be answered."""

    def __init__(self, message: str, *, reason: str = "error", status: int | None = None) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status


# ── settings and secrets ───────────────────────────────────────────────────────


def _setting(services: Services, key: str, default: Any = None) -> Any:
    try:
        value = services.settings.get(key, default)
    except Exception:
        return default
    return default if value is None else value


def _setting_str(services: Services, key: str, default: str = "") -> str:
    value = _setting(services, key, default)
    return str(value).strip() if value is not None else str(default).strip()


def _setting_int(services: Services, key: str, default: int, low: int, high: int) -> int:
    raw = _setting(services, key, default)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = int(default)
    return max(low, min(high, value))


def resolve_token(services: Services) -> tuple[str, str | None]:
    """Return ``(token, source)`` from setting, environment, then profile secrets."""
    value = _setting_str(services, "mapbox_token", "")
    if value:
        return value, "settings.mapbox_token"
    for env_name in _TOKEN_ENV_NAMES:
        value = os.environ.get(env_name, "").strip()
        if value:
            return value, f"env:{env_name}"
    secrets = getattr(services, "secrets", None)
    if secrets is not None:
        for env_name in _TOKEN_ENV_NAMES:
            try:
                value = str(secrets.get(env_name) or "").strip()
            except Exception:
                value = ""
            if value:
                return value, f"secrets:{env_name}"
    return "", None


def _require_token(services: Services) -> tuple[str, str]:
    token, source = resolve_token(services)
    if not token:
        raise MapsError(
            "Mapbox access token is not configured. Set the plugin setting "
            "`mapbox_token` (eva config set --force plugins.entries.maps-dispatch."
            "settings.mapbox_token <token>) or the MAPBOX_TOKEN environment variable.",
            reason="missing_token",
        )
    return token, source or ""


# ── helpers ────────────────────────────────────────────────────────────────────


def _clip(value: Any, limit: int) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _redact(text: str, secrets: tuple[str, ...]) -> str:
    out = str(text)
    for secret in secrets:
        if secret and secret in out:
            out = out.replace(secret, "[REDACTED]")
    return out


def _as_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _error_message(raw: bytes) -> str:
    if not raw:
        return ""
    text = raw[:4096].decode("utf-8", "replace").strip()
    try:
        data = json.loads(text)
    except Exception:
        return _clip(text, 300)
    if isinstance(data, dict):
        for key in ("message", "error", "detail"):
            value = data.get(key)
            if isinstance(value, dict):
                value = value.get("message")
            if value:
                return _clip(str(value), 300)
    return _clip(text, 300)


def _validate_text(value: str, label: str, limit: int = 256) -> str:
    text = str(value or "").strip()
    if not text:
        raise MapsError(f"{label} must not be blank.", reason="invalid_argument")
    if len(text) > limit or any(ord(ch) < 32 for ch in text):
        raise MapsError(
            f"{label} is invalid or too long (max {limit} characters).",
            reason="invalid_argument",
        )
    return text


def _validate_limit(limit: Any) -> int:
    if isinstance(limit, bool):
        raise MapsError("limit must be an integer between 1 and 10.", reason="invalid_limit")
    try:
        value = int(limit)
    except (TypeError, ValueError) as exc:
        raise MapsError(
            "limit must be an integer between 1 and 10.", reason="invalid_limit"
        ) from exc
    if value < MIN_GEOCODE_LIMIT or value > MAX_GEOCODE_LIMIT:
        raise MapsError(
            f"limit must be between {MIN_GEOCODE_LIMIT} and {MAX_GEOCODE_LIMIT}.",
            reason="invalid_limit",
        )
    return value


# ── HTTP ───────────────────────────────────────────────────────────────────────


def fetch_json(
    method: str,
    url: str,
    *,
    headers: Mapping[str, str] | None = None,
    body: bytes | None = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    redact: tuple[str, ...] = (),
) -> Any:
    """Send one HTTPS request and return parsed JSON, or raise :class:`MapsError`."""
    parsed = urllib.parse.urlsplit(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        raise MapsError("Refusing a request that is not HTTPS", reason="invalid_url")
    request_headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if headers:
        request_headers.update({str(k): str(v) for k, v in headers.items()})
    request = urllib.request.Request(
        url, data=body, headers=request_headers, method=method.upper()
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
        detail = _redact(detail, redact)
        reason = (
            "rate_limited"
            if status == 429
            else ("auth" if status in (401, 403) else "http_error")
        )
        raise MapsError(
            f"Mapbox request failed (HTTP {status}): {detail}",
            reason=reason,
            status=status,
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        detail = _redact(
            str(getattr(exc, "reason", exc) or type(exc).__name__), redact
        )
        raise MapsError(
            f"Mapbox request failed (network error): {detail}",
            reason="network_error",
        ) from exc
    if len(raw) > MAX_BODY_BYTES:
        raise MapsError(
            "Mapbox response exceeded the size cap", reason="response_too_large"
        )
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise MapsError(
            "Mapbox returned invalid JSON", reason="invalid_response"
        ) from exc


# ── geocoding ──────────────────────────────────────────────────────────────────


def _normalize_feature(feature: Any) -> dict[str, Any] | None:
    if not isinstance(feature, dict):
        return None
    center = feature.get("center")
    if not isinstance(center, (list, tuple)) or len(center) < 2:
        geometry = feature.get("geometry")
        if isinstance(geometry, dict):
            center = geometry.get("coordinates")
    if not isinstance(center, (list, tuple)) or len(center) < 2:
        return None
    lon = _as_float(center[0])
    lat = _as_float(center[1])
    if lon is None or lat is None or not (-180 <= lon <= 180) or not (-90 <= lat <= 90):
        return None
    name = _clip(feature.get("text") or feature.get("place_name") or "", 200)
    full_name = _clip(feature.get("place_name") or name, 400)
    properties = feature.get("properties") if isinstance(feature.get("properties"), dict) else {}
    address = _clip(properties.get("address") or feature.get("address") or "", 200) or None
    place_type_raw = feature.get("place_type")
    place_type = [
        _clip(item, 40)
        for item in (place_type_raw if isinstance(place_type_raw, list) else [])
        if str(item or "").strip()
    ][:10]
    relevance = _as_float(feature.get("relevance"))
    return {
        "id": _clip(feature.get("id") or "", 200),
        "name": name,
        "full_name": full_name,
        "address": address,
        "lat": round(lat, 6),
        "lon": round(lon, 6),
        "place_type": place_type,
        "relevance": round(relevance, 4) if relevance is not None else None,
    }


def geocode(
    services: Services,
    query: str,
    limit: int = DEFAULT_GEOCODE_LIMIT,
    *,
    _token: str | None = None,
) -> dict[str, Any]:
    """Forward-geocode a place name or address with Mapbox."""
    text = _validate_text(query, "query")
    count = _validate_limit(limit)
    if _token is None:
        token, _source = _require_token(services)
    else:
        token = _token
    encoded_query = urllib.parse.quote(text, safe="")
    params = urllib.parse.urlencode({"access_token": token, "limit": count})
    url = f"{GEOCODE_BASE_URL}/{encoded_query}.json?{params}"
    timeout = _setting_int(
        services, "request_timeout_seconds", DEFAULT_TIMEOUT_SECONDS,
        MIN_TIMEOUT_SECONDS, MAX_TIMEOUT_SECONDS,
    )
    data = fetch_json("GET", url, timeout=timeout, redact=(token,))
    if not isinstance(data, dict):
        raise MapsError(
            "Mapbox geocoding returned an unexpected response",
            reason="invalid_response",
        )
    features = data.get("features")
    if features is None and data.get("message"):
        raise MapsError(
            f"Mapbox geocoding error: {_clip(data.get('message'), 300)}",
            reason="provider_error",
        )
    if not isinstance(features, list):
        raise MapsError(
            "Mapbox geocoding response did not include features",
            reason="invalid_response",
        )
    places: list[dict[str, Any]] = []
    for feature in features:
        place = _normalize_feature(feature)
        if place is not None:
            places.append(place)
        if len(places) >= count:
            break
    return {
        "ok": True,
        "query": text,
        "count": len(places),
        "places": places,
        "provider": "Mapbox Geocoding",
    }


# ── directions ─────────────────────────────────────────────────────────────────


def _parse_lat_lon(text: str, label: str) -> tuple[float, float] | None:
    match = _COORD_RE.match(text)
    if not match:
        return None
    lat = float(match.group(1))
    lon = float(match.group(2))
    if not (math.isfinite(lat) and math.isfinite(lon)):
        raise MapsError(
            f"{label} coordinates are not finite; expected 'lat,lon'.",
            reason="invalid_coordinates",
        )
    if not (-90 <= lat <= 90) or not (-180 <= lon <= 180):
        raise MapsError(
            f"{label} coordinates are out of range; expected 'lat,lon' with "
            "lat -90..90 and lon -180..180.",
            reason="invalid_coordinates",
        )
    return lat, lon


def _format_number(value: float) -> str:
    text = f"{value:.6f}".rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def _resolve_endpoint(
    services: Services,
    value: str,
    label: str,
    token: str,
) -> tuple[dict[str, Any], float, float]:
    text = _validate_text(value, label)
    parsed = _parse_lat_lon(text, label)
    if parsed is not None:
        lat, lon = parsed
        return (
            {
                "input": text,
                "name": f"{_format_number(lat)},{_format_number(lon)}",
                "lat": round(lat, 6),
                "lon": round(lon, 6),
                "resolved": "coordinates",
            },
            lat,
            lon,
        )
    result = geocode(services, text, limit=1, _token=token)
    places = result["places"]
    if not places:
        raise MapsError(
            f"Could not geocode {label}: no matches for '{_clip(text, 80)}'.",
            reason="place_not_found",
        )
    place = places[0]
    return (
        {
            "input": text,
            "name": place["full_name"] or place["name"],
            "lat": place["lat"],
            "lon": place["lon"],
            "resolved": "geocoded",
            "place_id": place["id"] or None,
            "place_type": place["place_type"],
        },
        float(place["lat"]),
        float(place["lon"]),
    )


def route(services: Services, origin: str, destination: str) -> dict[str, Any]:
    """Driving distance and duration between two coordinates or place names."""
    token, _source = _require_token(services)
    origin_info, origin_lat, origin_lon = _resolve_endpoint(
        services, origin, "origin", token
    )
    destination_info, dest_lat, dest_lon = _resolve_endpoint(
        services, destination, "destination", token
    )
    pair = (
        f"{_format_number(origin_lon)},{_format_number(origin_lat)};"
        f"{_format_number(dest_lon)},{_format_number(dest_lat)}"
    )
    params = urllib.parse.urlencode(
        {"access_token": token, "geometries": "geojson", "overview": "false"}
    )
    url = f"{DIRECTIONS_BASE_URL}/{pair}?{params}"
    timeout = _setting_int(
        services, "request_timeout_seconds", DEFAULT_TIMEOUT_SECONDS,
        MIN_TIMEOUT_SECONDS, MAX_TIMEOUT_SECONDS,
    )
    data = fetch_json("GET", url, timeout=timeout, redact=(token,))
    if not isinstance(data, dict):
        raise MapsError(
            "Mapbox directions returned an unexpected response",
            reason="invalid_response",
        )
    code = str(data.get("code") or "").strip()
    if code and code != "Ok":
        detail = _clip(data.get("message") or code, 200)
        reason = (
            "no_route"
            if code in ("NoRoute", "NoSegment", "NoMatch")
            else "provider_error"
        )
        raise MapsError(f"Mapbox directions error: {detail}", reason=reason)
    routes = data.get("routes")
    if not isinstance(routes, list) or not routes or not isinstance(routes[0], dict):
        raise MapsError(
            "Mapbox directions returned no route.", reason="no_route"
        )
    distance = _as_float(routes[0].get("distance"))
    duration = _as_float(routes[0].get("duration"))
    if distance is None or duration is None or distance < 0 or duration < 0:
        raise MapsError(
            "Mapbox directions response is missing distance or duration",
            reason="invalid_response",
        )
    return {
        "ok": True,
        "profile": "driving",
        "origin": origin_info,
        "destination": destination_info,
        "distance_km": round(distance / 1000.0, 2),
        "duration_min": round(duration / 60.0, 1),
        "distance_m": round(distance, 1),
        "duration_s": round(duration, 1),
        "geometry": None,
        "provider": "Mapbox Directions",
    }


def status(services: Services) -> dict[str, Any]:
    """Report whether a Mapbox token is configured, without revealing it."""
    token, source = resolve_token(services)
    return {
        "ok": True,
        "configured": bool(token),
        "token_present": bool(token),
        "token_source": source,
        "services": ["geocoding", "directions"],
        "profile": "driving",
        "default_geocode_limit": DEFAULT_GEOCODE_LIMIT,
        "max_geocode_limit": MAX_GEOCODE_LIMIT,
        "request_timeout_seconds": _setting_int(
            services, "request_timeout_seconds", DEFAULT_TIMEOUT_SECONDS,
            MIN_TIMEOUT_SECONDS, MAX_TIMEOUT_SECONDS,
        ),
        "endpoints": {
            "geocoding": GEOCODE_BASE_URL + "/{encoded-query}.json",
            "directions": DIRECTIONS_BASE_URL + "/{lon1,lat1;lon2,lat2}",
        },
        "privacy": (
            "Query text and coordinates are sent to api.mapbox.com only when a tool is "
            "called. Review Mapbox terms and attribution requirements before use."
        ),
    }
