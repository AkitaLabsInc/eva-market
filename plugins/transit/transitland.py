"""Transitland v2 REST client and payload normalisers.

Every request goes to ``https://transit.land/api/v2/rest`` with the free API key in the
documented ``apikey`` request **header** (never in the URL, so it cannot leak through a
logged URL or an error string). Endpoints used:

- ``GET /feeds``                       feed search (name, Onestop ID, spec, realtime URLs)
- ``GET /stops?lat&lon&radius``        nearby stops (``include_routes=true`` adds route_stops)
- ``GET /stops/{stop_key}/departures`` scheduled + real-time departures for one stop
- ``GET /feeds/{feed_key}/download_latest_rt/alerts.json``  cached GTFS-RT alerts snapshot

The plugin never calls Transitland without a configured ``TRANSITLAND_API_KEY``; the
service raises a ``missing_api_key`` error with a sign-up hint instead.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping
from urllib.parse import quote, urlencode

from . import gtfsrt
from .transport import FetchError, HttpTransport

HOST = "transit.land"
BASE_URL = "https://transit.land/api/v2/rest"
PROVIDER = "Transitland"
ATTRIBUTION = "Transitland (https://transit.land) — feed data as published by each agency"

MAX_NEARBY_RADIUS_M = 10000
MAX_NEARBY_LIMIT = 50
MAX_DEPARTURE_LIMIT = 50
MAX_FEED_LIMIT = 50


def _list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def _text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _point(geometry: Any) -> tuple[float | None, float | None]:
    """GeoJSON Point ``{"type":"Point","coordinates":[lon,lat]}`` -> (lat, lon)."""
    if not isinstance(geometry, Mapping):
        return None, None
    coordinates = geometry.get("coordinates")
    if not isinstance(coordinates, (list, tuple)) or len(coordinates) < 2:
        return None, None
    try:
        lon = float(coordinates[0])
        lat = float(coordinates[1])
    except (TypeError, ValueError):
        return None, None
    return lat, lon


def _iso(value: Any) -> str | None:
    """Normalise a Transitland UTC datetime string to ``...Z``; keep unparseable input."""
    text = _text(value)
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return text
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _get(
    transport: HttpTransport,
    api_key: str,
    path: str,
    params: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    query = {
        key: value
        for key, value in (params or {}).items()
        if value is not None and value != ""
    }
    url = f"{BASE_URL}{path}"
    if query:
        url = f"{url}?{urlencode(query)}"
    payload = transport.get_json(
        PROVIDER,
        url,
        headers={"apikey": api_key, "Accept": "application/json"},
        allowed_hosts={HOST},
    )
    if not isinstance(payload, dict):
        raise FetchError(
            "Transitland: response was not a JSON object", provider=PROVIDER, kind="parse"
        )
    return payload


# ── feeds ──────────────────────────────────────────────────────────────────────


def normalize_feed(raw: Mapping[str, Any]) -> dict[str, Any]:
    urls = raw.get("urls") if isinstance(raw.get("urls"), Mapping) else {}
    license_block = raw.get("license") if isinstance(raw.get("license"), Mapping) else {}
    auth = raw.get("authorization") if isinstance(raw.get("authorization"), Mapping) else {}
    state = raw.get("feed_state") if isinstance(raw.get("feed_state"), Mapping) else {}
    active = state.get("feed_version") if isinstance(state.get("feed_version"), Mapping) else {}
    return {
        "source": "transitland",
        "onestop_id": _text(raw.get("onestop_id")),
        "id": _int(raw.get("id")),
        "name": _text(raw.get("name")),
        "spec": _text(raw.get("spec")),
        "urls": {k: _text(v) for k, v in urls.items() if v},
        "license": {k: v for k, v in license_block.items() if v not in (None, "")},
        "authorization": {
            "type": _text(auth.get("type")),
            "param_name": _text(auth.get("param_name")),
            "info_url": _text(auth.get("info_url")),
        }
        if auth
        else None,
        "active_feed_version": {
            "sha1": _text(active.get("sha1")),
            "fetched_at": _iso(active.get("fetched_at")),
        }
        if active
        else None,
        "languages": raw.get("languages") if isinstance(raw.get("languages"), list) else None,
    }


def search_feeds(
    transport: HttpTransport,
    api_key: str,
    *,
    query: str | None = None,
    spec: str | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    payload = _get(
        transport,
        api_key,
        "/feeds",
        {"search": query, "spec": spec, "limit": limit},
    )
    return [
        normalize_feed(item)
        for item in _list(payload.get("feeds"))
        if isinstance(item, Mapping)
    ]


# ── stops ──────────────────────────────────────────────────────────────────────


def normalize_alert(raw: Mapping[str, Any], now: float | None = None) -> dict[str, Any]:
    return gtfsrt.normalize_alert(raw.get("entity_id") or raw.get("id"), raw, now)


def _normalize_route(raw: Mapping[str, Any]) -> dict[str, Any]:
    agency = raw.get("agency") if isinstance(raw.get("agency"), Mapping) else {}
    return {
        "route_id": _text(raw.get("route_id")),
        "onestop_id": _text(raw.get("onestop_id")),
        "short_name": _text(raw.get("route_short_name")),
        "long_name": _text(raw.get("route_long_name")),
        "type": _int(raw.get("route_type")),
        "type_basic": _int(raw.get("route_type_basic")),
        "color": _text(raw.get("route_color")),
        "description": _text(raw.get("route_desc")),
        "agency_id": _text(agency.get("agency_id")),
        "agency_name": _text(agency.get("agency_name")),
    }


def normalize_stop(raw: Mapping[str, Any], now: float | None = None) -> dict[str, Any]:
    lat, lon = _point(raw.get("geometry"))
    place = raw.get("place") if isinstance(raw.get("place"), Mapping) else {}
    feed_version = raw.get("feed_version") if isinstance(raw.get("feed_version"), Mapping) else {}
    feed = feed_version.get("feed") if isinstance(feed_version.get("feed"), Mapping) else {}
    routes: list[dict[str, Any]] = []
    for item in _list(raw.get("route_stops")):
        route = item.get("route") if isinstance(item, Mapping) else None
        if isinstance(route, Mapping):
            routes.append(_normalize_route(route))
    if not routes:
        for route in _list(raw.get("routes")):
            if isinstance(route, Mapping):
                routes.append(_normalize_route(route))
    return {
        "stop_id": _text(raw.get("stop_id")),
        "onestop_id": _text(raw.get("onestop_id")),
        "name": _text(raw.get("stop_name")),
        "code": _text(raw.get("stop_code")),
        "description": _text(raw.get("stop_desc")),
        "location_type": _int(raw.get("location_type")),
        "platform_code": _text(raw.get("platform_code")),
        "wheelchair_boarding": _int(raw.get("wheelchair_boarding")),
        "timezone": _text(raw.get("stop_timezone")),
        "latitude": lat,
        "longitude": lon,
        "place": {
            "country": _text(place.get("adm0_name")),
            "country_code": _text(place.get("adm0_iso")),
            "state": _text(place.get("adm1_name")),
            "state_code": _text(place.get("adm1_iso")),
        }
        if place
        else None,
        "feed_onestop_id": _text(feed.get("onestop_id")),
        "routes": routes,
        "alerts": [
            normalize_alert(alert, now)
            for alert in _list(raw.get("alerts"))
            if isinstance(alert, Mapping)
        ],
    }


def stops_near(
    transport: HttpTransport,
    api_key: str,
    *,
    lat: float,
    lon: float,
    radius_m: int,
    limit: int,
    include_routes: bool = True,
    include_alerts: bool = False,
) -> list[dict[str, Any]]:
    payload = _get(
        transport,
        api_key,
        "/stops",
        {
            "lat": lat,
            "lon": lon,
            "radius": radius_m,
            "limit": limit,
            "include_routes": "true" if include_routes else None,
            "include_alerts": "true" if include_alerts else None,
        },
    )
    return [
        normalize_stop(item)
        for item in _list(payload.get("stops"))
        if isinstance(item, Mapping)
    ]


# ── departures ─────────────────────────────────────────────────────────────────


def _event_block(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        return {}
    return {
        "scheduled": _text(raw.get("scheduled")),
        "scheduled_utc": _iso(raw.get("scheduled_utc")),
        "scheduled_local": _text(raw.get("scheduled_local")),
        "estimated": _text(raw.get("estimated")),
        "estimated_utc": _iso(raw.get("estimated_utc")),
        "estimated_local": _text(raw.get("estimated_local")),
        "estimated_delay_seconds": _int(raw.get("estimated_delay")),
        "delay_seconds": _int(raw.get("delay")),
        "uncertainty_seconds": _int(raw.get("uncertainty")),
    }


def normalize_departure(raw: Mapping[str, Any], now: float | None = None) -> dict[str, Any]:
    trip = raw.get("trip") if isinstance(raw.get("trip"), Mapping) else {}
    route = trip.get("route") if isinstance(trip.get("route"), Mapping) else {}
    agency = route.get("agency") if isinstance(route.get("agency"), Mapping) else {}
    departure = _event_block(raw.get("departure"))
    arrival = _event_block(raw.get("arrival"))
    alerts: list[dict[str, Any]] = []
    seen: set[str] = set()
    for source in (trip.get("alerts"), route.get("alerts")):
        for alert in _list(source):
            if isinstance(alert, Mapping):
                normalized = normalize_alert(alert, now)
                ident = str(normalized.get("entity_id") or "")
                if ident not in seen:
                    seen.add(ident)
                    alerts.append(normalized)
    return {
        "trip_id": _text(trip.get("trip_id")),
        "trip_headsign": _text(trip.get("trip_headsign")) or _text(raw.get("stop_headsign")),
        "trip_short_name": _text(trip.get("trip_short_name")),
        "direction_id": _int(trip.get("direction_id")),
        "route_id": _text(route.get("route_id")),
        "route_short_name": _text(route.get("route_short_name")),
        "route_long_name": _text(route.get("route_long_name")),
        "route_type": _int(route.get("route_type")),
        "route_color": _text(route.get("route_color")),
        "agency_id": _text(agency.get("agency_id")),
        "agency_name": _text(agency.get("agency_name")),
        "stop_sequence": _int(raw.get("stop_sequence")),
        "stop_headsign": _text(raw.get("stop_headsign")),
        "scheduled": departure.get("scheduled"),
        "scheduled_utc": departure.get("scheduled_utc"),
        "scheduled_local": departure.get("scheduled_local"),
        "estimated": departure.get("estimated"),
        "estimated_utc": departure.get("estimated_utc"),
        "estimated_local": departure.get("estimated_local"),
        "estimated_delay_seconds": departure.get("estimated_delay_seconds"),
        "delay_seconds": departure.get("delay_seconds"),
        "uncertainty_seconds": departure.get("uncertainty_seconds"),
        "arrival_scheduled_utc": arrival.get("scheduled_utc"),
        "arrival_estimated_utc": arrival.get("estimated_utc"),
        "schedule_relationship": _text(raw.get("schedule_relationship"))
        or _text(trip.get("schedule_relationship")),
        "pickup_type": _int(raw.get("pickup_type")),
        "drop_off_type": _int(raw.get("drop_off_type")),
        "service_date": _text(raw.get("service_date")),
        "date": _text(raw.get("date")),
        "alert_count": len(alerts),
        "alerts": alerts,
    }


def departures(
    transport: HttpTransport,
    api_key: str,
    *,
    stop_key: str,
    limit: int = 10,
    next_seconds: int = 3600,
    include_alerts: bool = True,
    relative_date: str | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    path = f"/stops/{quote(stop_key, safe='')}/departures"
    payload = _get(
        transport,
        api_key,
        path,
        {
            "limit": limit,
            "next": next_seconds,
            "include_alerts": "true" if include_alerts else None,
            "relative_date": relative_date,
        },
    )
    stops = [s for s in _list(payload.get("stops")) if isinstance(s, Mapping)]
    if not stops:
        raise FetchError(
            "Transitland: stop not found or has no departures window",
            provider=PROVIDER,
            kind="not_found",
        )
    stop = stops[0]
    lat, lon = _point(stop.get("geometry"))
    departures_list = [
        normalize_departure(item, now)
        for item in _list(stop.get("departures"))
        if isinstance(item, Mapping)
    ]
    departures_list.sort(
        key=lambda item: (
            item.get("estimated_utc") or item.get("scheduled_utc") or "9999",
            item.get("scheduled_utc") or "9999",
        )
    )
    return {
        "stop": {
            "stop_id": _text(stop.get("stop_id")),
            "onestop_id": _text(stop.get("onestop_id")),
            "name": _text(stop.get("stop_name")),
            "code": _text(stop.get("stop_code")),
            "timezone": _text(stop.get("stop_timezone")),
            "latitude": lat,
            "longitude": lon,
        },
        "stop_alerts": [
            normalize_alert(alert, now)
            for alert in _list(stop.get("alerts"))
            if isinstance(alert, Mapping)
        ],
        "departures": departures_list,
    }


# ── realtime alerts snapshot ───────────────────────────────────────────────────


def feed_rt_alerts(
    transport: HttpTransport,
    api_key: str,
    *,
    feed_key: str,
    now: float | None = None,
) -> dict[str, Any]:
    path = f"/feeds/{quote(feed_key, safe='')}/download_latest_rt/alerts.json"
    payload = _get(transport, api_key, path)
    try:
        return gtfsrt.normalize_feed(payload, now)
    except ValueError as exc:
        raise FetchError(
            f"Transitland: alerts payload was not GTFS-RT JSON ({exc})",
            provider=PROVIDER,
            kind="parse",
        ) from exc


__all__ = [
    "BASE_URL",
    "HOST",
    "MAX_DEPARTURE_LIMIT",
    "MAX_FEED_LIMIT",
    "MAX_NEARBY_LIMIT",
    "MAX_NEARBY_RADIUS_M",
    "PROVIDER",
    "departures",
    "feed_rt_alerts",
    "normalize_departure",
    "normalize_feed",
    "normalize_stop",
    "search_feeds",
    "stops_near",
]
