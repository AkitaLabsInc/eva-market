"""Core service for the tide-watch plugin.

Keyless coastal water level, tide prediction and marine conditions data over fixed
HTTPS endpoints:

- NOAA Tides & Currents CO-OPS datagetter (tide predictions, observed water level)
- NOAA CO-OPS metadata API (tide prediction station catalog)
- Open-Meteo Marine API (wave height, period, direction and sea surface temperature)

Uses the Python standard library only, with a per-request timeout, a response
size cap and no disk writes. No API keys are required.
"""

from __future__ import annotations

import json
import math
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import date as Date, datetime, timedelta, timezone
from typing import Any, Mapping

from hermes_sdk import Services

DEFAULT_TIMEOUT_SECONDS = 20
MIN_TIMEOUT_SECONDS = 5
MAX_TIMEOUT_SECONDS = 120
MAX_BODY_BYTES = 8 * 1024 * 1024
USER_AGENT = "EvaTideWatch/0.1 (+https://github.com/AkitaLabsInc/eva-market)"

NOAA_API_BASE = "https://api.tidesandcurrents.noaa.gov/api/prod/datagetter"
NOAA_STATIONS_URL = (
    "https://api.tidesandcurrents.noaa.gov/mdapi/prod/webapi/stations.json"
)
MARINE_URL = "https://marine-api.open-meteo.com/v1/marine"
APPLICATION = "Eva"
DEFAULT_DATUM = "MLLW"
TIME_ZONE = "lst_ldt"
REQUEST_UNITS = "english"

MAX_PREDICTION_DAYS = 7
DEFAULT_PREDICTION_DAYS = 1
MAX_STATIONS = 20
DEFAULT_STATIONS = 10
MARINE_FORECAST_DAYS = 3
MARINE_HOURLY_HOURS = 24
MARINE_HOURLY_VARS = "wave_height,wave_period,wave_direction,sea_surface_temperature"
MARINE_CURRENT_VARS = "wave_height,wave_period,sea_surface_temperature"
METERS_PER_FOOT = 0.3048
FEET_PER_METER = 3.280839895013123
EARTH_RADIUS_KM = 6371.0088

_STATION_RE = re.compile(r"^[A-Za-z0-9]{4,16}$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

TIME_NOTE = (
    "Times are station local time as published by NOAA (time_zone=lst_ldt); "
    "NOAA does not include a UTC offset in the response."
)
DISCLAIMER = (
    "Informational only; not for navigation or safety decisions. Use official "
    "Coast Guard, NOAA and local authority notices for marine safety."
)


class TideError(RuntimeError):
    """One tide-watch request that could not be answered."""

    def __init__(
        self, message: str, *, reason: str = "error", status: int | None = None
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status


# ── settings and helpers ───────────────────────────────────────────────────────


def _setting(services: Services, key: str, default: Any = None) -> Any:
    try:
        value = services.settings.get(key, default)
    except Exception:
        return default
    return default if value is None else value


def _setting_int(services: Services, key: str, default: int, low: int, high: int) -> int:
    raw = _setting(services, key, default)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = int(default)
    return max(low, min(high, value))


def _timeout(services: Services) -> int:
    return _setting_int(
        services,
        "request_timeout_seconds",
        DEFAULT_TIMEOUT_SECONDS,
        MIN_TIMEOUT_SECONDS,
        MAX_TIMEOUT_SECONDS,
    )


def _clip(value: Any, limit: int) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _as_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _utc_today() -> Date:
    return datetime.now(timezone.utc).date()


def _now_iso() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


def _error_message(raw: bytes) -> str:
    if not raw:
        return ""
    text = raw[:4096].decode("utf-8", "replace").strip()
    try:
        data = json.loads(text)
    except Exception:
        return _clip(text, 300)
    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict):
            msg = err.get("message") or err.get("code")
            if msg:
                return _clip(msg, 300)
        if isinstance(err, str) and err.strip():
            return _clip(err, 300)
        for key in ("reason", "message", "msg", "detail"):
            if data.get(key):
                return _clip(str(data.get(key)), 300)
    return _clip(text, 300)


def _provider_problem(data: Mapping[str, Any]) -> str | None:
    """Return a provider error message from a JSON body, if present."""
    err = data.get("error")
    if isinstance(err, dict):
        msg = err.get("message") or err.get("code")
        if msg:
            return _clip(msg, 300)
    if isinstance(err, str) and err.strip():
        return _clip(err, 300)
    if err is True:
        for key in ("reason", "message", "msg", "detail"):
            if data.get(key):
                return _clip(str(data.get(key)), 300)
    for key in ("reason", "message", "msg", "detail"):
        value = data.get(key)
        if isinstance(value, str) and value.strip() and not isinstance(err, bool):
            return _clip(value, 300)
    return None


# ── HTTP ───────────────────────────────────────────────────────────────────────


def fetch_json(
    method: str,
    url: str,
    *,
    headers: Mapping[str, str] | None = None,
    body: bytes | None = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> Any:
    """Send one HTTPS request and return parsed JSON, or raise :class:`TideError`."""
    parsed = urllib.parse.urlsplit(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        raise TideError("Refusing a request that is not HTTPS", reason="invalid_url")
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
        reason = (
            "rate_limited"
            if status == 429
            else (
                "auth"
                if status in (401, 403)
                else (
                    "not_found"
                    if status == 404
                    else ("bad_request" if status == 400 else "http_error")
                )
            )
        )
        raise TideError(
            f"Tide request failed (HTTP {status}): {detail}",
            reason=reason,
            status=status,
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        detail = str(getattr(exc, "reason", exc) or type(exc).__name__)
        raise TideError(
            f"Tide request failed (network error): {detail}",
            reason="network_error",
        ) from exc
    if len(raw) > MAX_BODY_BYTES:
        raise TideError(
            "Tide response exceeded the size cap", reason="response_too_large"
        )
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise TideError(
            "Tide provider returned invalid JSON", reason="invalid_response"
        ) from exc


# ── validation ─────────────────────────────────────────────────────────────────


def _validate_station(station: Any) -> str:
    text = str(station or "").strip()
    if not _STATION_RE.match(text):
        raise TideError(
            "station must be a NOAA station id (4-16 letters/digits, e.g. 8518750).",
            reason="invalid_station",
        )
    return text


def _validate_coord(value: Any, label: str, low: float, high: float) -> float:
    number = _as_float(value)
    if number is None:
        raise TideError(
            f"{label} must be a number between {low:g} and {high:g}.",
            reason="invalid_location",
        )
    if number < low or number > high:
        raise TideError(
            f"{label} must be between {low:g} and {high:g}.",
            reason="invalid_location",
        )
    return number


def _validate_limit(limit: Any, *, low: int, high: int, default: int) -> int:
    if limit is None:
        return default
    if isinstance(limit, bool):
        raise TideError(
            f"limit must be an integer between {low} and {high}.",
            reason="invalid_limit",
        )
    if isinstance(limit, float) and not limit.is_integer():
        raise TideError(
            f"limit must be an integer between {low} and {high}.",
            reason="invalid_limit",
        )
    try:
        value = int(limit)
    except (TypeError, ValueError) as exc:
        raise TideError(
            f"limit must be an integer between {low} and {high}.",
            reason="invalid_limit",
        ) from exc
    if value < low or value > high:
        raise TideError(
            f"limit must be an integer between {low} and {high}.",
            reason="invalid_limit",
        )
    return value


def _parse_date(value: Any, field: str) -> Date:
    text = str(value or "").strip()
    if not _DATE_RE.match(text):
        raise TideError(f"{field} must be YYYY-MM-DD.", reason="invalid_date")
    try:
        return Date.fromisoformat(text)
    except ValueError as exc:
        raise TideError(
            f"{field} is not a valid calendar date.", reason="invalid_date"
        ) from exc


def _validate_days(days: Any) -> int:
    if days is None:
        return DEFAULT_PREDICTION_DAYS
    if isinstance(days, bool):
        raise TideError(
            f"days must be an integer between 1 and {MAX_PREDICTION_DAYS}.",
            reason="invalid_days",
        )
    if isinstance(days, float) and not days.is_integer():
        raise TideError(
            f"days must be an integer between 1 and {MAX_PREDICTION_DAYS}.",
            reason="invalid_days",
        )
    try:
        value = int(days)
    except (TypeError, ValueError) as exc:
        raise TideError(
            f"days must be an integer between 1 and {MAX_PREDICTION_DAYS}.",
            reason="invalid_days",
        ) from exc
    if value < 1 or value > MAX_PREDICTION_DAYS:
        raise TideError(
            f"days must be between 1 and {MAX_PREDICTION_DAYS}.",
            reason="invalid_days",
        )
    return value


def _format_coord(value: float) -> str:
    number = 0.0 if value == 0 else value
    text = f"{number:.6f}".rstrip("0").rstrip(".")
    return text or "0"


def _resolve_range(
    date_value: Any,
    start_date: Any,
    end_date: Any,
    days: Any,
) -> tuple[Date, Date]:
    day_text = str(date_value or "").strip()
    start_text = str(start_date or "").strip()
    end_text = str(end_date or "").strip()
    parsed_day = _parse_date(day_text, "date") if day_text else None
    parsed_start = _parse_date(start_text, "start_date") if start_text else None
    parsed_end = _parse_date(end_text, "end_date") if end_text else None
    days_value = _validate_days(days) if days is not None else None
    if parsed_day is not None:
        if parsed_start is not None or parsed_end is not None or days_value is not None:
            raise TideError(
                "date cannot be combined with start_date, end_date or days.",
                reason="invalid_request",
            )
        return parsed_day, parsed_day
    if parsed_end is not None and days_value is not None:
        raise TideError(
            "Use end_date or days, not both.", reason="invalid_request"
        )
    if parsed_start is not None:
        start = parsed_start
    elif parsed_end is not None:
        start = parsed_end
    else:
        start = _utc_today()
    if parsed_end is not None:
        end = parsed_end
    else:
        end = start + timedelta(days=(days_value or DEFAULT_PREDICTION_DAYS) - 1)
    if end < start:
        raise TideError(
            "end_date must be on or after start_date.", reason="invalid_date"
        )
    span_days = (end - start).days + 1
    if span_days > MAX_PREDICTION_DAYS:
        raise TideError(
            f"Date range must be {MAX_PREDICTION_DAYS} days or fewer.",
            reason="invalid_date",
        )
    return start, end


# ── status ─────────────────────────────────────────────────────────────────────


def status(services: Services) -> dict[str, Any]:
    timeout = _timeout(services)
    return {
        "ok": True,
        "configured": True,
        "plugin": "tide-watch",
        "sources": {
            "noaa_datagetter": NOAA_API_BASE,
            "noaa_stations": NOAA_STATIONS_URL,
            "open_meteo_marine": MARINE_URL,
        },
        "providers": {
            "noaa_tides": {
                "name": "NOAA Tides & Currents (CO-OPS)",
                "base_url": NOAA_API_BASE,
                "stations_url": NOAA_STATIONS_URL,
                "products": ["predictions", "water_level"],
                "datum": DEFAULT_DATUM,
                "time_zone": TIME_ZONE,
                "units": "english (feet; meters derived)",
                "key_required": False,
            },
            "open_meteo_marine": {
                "name": "Open-Meteo Marine API",
                "url": MARINE_URL,
                "variables": [
                    "wave_height",
                    "wave_period",
                    "wave_direction",
                    "sea_surface_temperature",
                ],
                "forecast_days": MARINE_FORECAST_DAYS,
                "units": "m and s and degrees and °C (ft/°F derived)",
                "key_required": False,
            },
        },
        "coverage": {
            "noaa_tides": (
                "US coasts and US territories, including Puerto Rico and the US "
                "Virgin Islands. NOAA's station catalog also lists a few subordinate "
                "TEC prediction stations outside US territories (e.g. Nassau, "
                "Bahamas); most other Caribbean islands have no NOAA tide stations, "
                "and observed water levels are US stations only."
            ),
            "open_meteo_marine": (
                "Global ocean including the Caribbean; waves, period, direction and "
                "sea surface temperature only (no tide predictions)."
            ),
        },
        "request_timeout_seconds": timeout,
        "timeouts": {"request_timeout_seconds": timeout},
        "datum": DEFAULT_DATUM,
        "limits": {
            "max_prediction_days": MAX_PREDICTION_DAYS,
            "max_stations": MAX_STATIONS,
            "default_stations": DEFAULT_STATIONS,
            "marine_forecast_days": MARINE_FORECAST_DAYS,
            "marine_hourly_hours": MARINE_HOURLY_HOURS,
            "max_body_bytes": MAX_BODY_BYTES,
        },
        "notes": (
            "Keyless public APIs; no API key required. NOAA Tides & Currents is "
            "primarily US coasts and US territories (a few non-US subordinate TEC "
            "prediction stations exist; most other Caribbean islands are "
            "uncovered). Open-Meteo Marine is global but forecasts waves/sea "
            "surface temperature only. Informational only; not for navigation or "
            "safety decisions — official Coast Guard and agency notices prevail."
        ),
        "disclaimer": DISCLAIMER,
    }


# ── stations ───────────────────────────────────────────────────────────────────


def _normalize_station(raw: Mapping[str, Any]) -> dict[str, Any] | None:
    station_id = _clip(raw.get("id"), 20)
    if not station_id:
        return None
    return {
        "id": station_id,
        "name": _clip(raw.get("name"), 120) or None,
        "state": _clip(raw.get("state"), 10) or None,
        "lat": _as_float(raw.get("lat")),
        "lon": _as_float(raw.get("lng")),
        "type": _clip(raw.get("type"), 8) or None,
        "tide_type": _clip(raw.get("tideType"), 40) or None,
        "time_meridian": _as_int(raw.get("timemeridian")),
        "timezone_correction_hours": _as_float(raw.get("timezonecorr")),
        "reference_id": _clip(raw.get("reference_id"), 20) or None,
    }


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = phi2 - phi1
    dlambda = math.radians(lon2 - lon1)
    a = (
        math.sin(dphi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    )
    return 2 * EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(a)))


def _station_matches(station: Mapping[str, Any], tokens: list[str]) -> bool:
    haystack = " ".join(
        str(part or "")
        for part in (
            station.get("name"),
            station.get("state"),
            station.get("id"),
            station.get("tide_type"),
        )
    ).casefold()
    return all(token in haystack for token in tokens)


def stations(
    services: Services,
    query: str | None = None,
    lat: Any = None,
    lon: Any = None,
    limit: Any = DEFAULT_STATIONS,
) -> dict[str, Any]:
    """Search NOAA tide prediction stations by name/state/id or nearest to a point."""
    count = _validate_limit(
        limit, low=1, high=MAX_STATIONS, default=DEFAULT_STATIONS
    )
    query_text = ""
    if query is not None and not isinstance(query, bool):
        query_text = str(query).strip()
    has_lat = lat is not None
    has_lon = lon is not None
    if has_lat != has_lon:
        raise TideError("Provide both lat and lon.", reason="invalid_location")
    center: tuple[float, float] | None = None
    if has_lat and has_lon:
        center = (
            _validate_coord(lat, "lat", -90.0, 90.0),
            _validate_coord(lon, "lon", -180.0, 180.0),
        )
    if not query_text and center is None:
        raise TideError(
            "Provide query or both lat and lon.", reason="invalid_request"
        )
    url = NOAA_STATIONS_URL + "?" + urllib.parse.urlencode(
        {"type": "tidepredictions"}
    )
    data = fetch_json("GET", url, timeout=_timeout(services))
    if not isinstance(data, dict):
        raise TideError(
            "NOAA station catalog returned an unexpected response",
            reason="invalid_response",
        )
    problem = _provider_problem(data)
    if problem:
        raise TideError(f"NOAA station catalog error: {problem}", reason="provider_error")
    raw_stations = data.get("stations")
    if not isinstance(raw_stations, list):
        raise TideError(
            "NOAA station catalog did not include stations",
            reason="invalid_response",
        )
    catalog: list[dict[str, Any]] = []
    for raw in raw_stations:
        if isinstance(raw, dict):
            normalized = _normalize_station(raw)
            if normalized is not None:
                catalog.append(normalized)
    tokens = [token for token in query_text.casefold().split() if token]
    matched = [
        station
        for station in catalog
        if not tokens or _station_matches(station, tokens)
    ]
    if center is not None:
        center_lat, center_lon = center
        ranked: list[tuple[float | None, dict[str, Any]]] = []
        for station in matched:
            station_lat = station.get("lat")
            station_lon = station.get("lon")
            if station_lat is None or station_lon is None:
                ranked.append((None, dict(station, distance_km=None)))
                continue
            distance = _haversine_km(
                center_lat, center_lon, float(station_lat), float(station_lon)
            )
            ranked.append((distance, dict(station, distance_km=round(distance, 2))))
        ranked.sort(
            key=lambda item: (
                0 if item[0] is not None else 1,
                item[0] if item[0] is not None else 0.0,
                str(item[1].get("name") or "").casefold(),
                str(item[1].get("id") or ""),
            )
        )
        ordered = [item[1] for item in ranked]
    else:
        ordered = sorted(
            matched,
            key=lambda station: (
                str(station.get("name") or "").casefold(),
                str(station.get("state") or ""),
                str(station.get("id") or ""),
            ),
        )
    selected = ordered[:count]
    total = len(ordered)
    return {
        "ok": True,
        "service": "stations",
        "provider": "NOAA Tides & Currents (metadata API)",
        "query": query_text or None,
        "center": (
            {"lat": center[0], "lon": center[1]} if center is not None else None
        ),
        "limit": count,
        "matched": total,
        "returned": len(selected),
        "truncated": total > len(selected),
        "stations": selected,
        "note": (
            "NOAA tide prediction stations cover US coasts and US territories "
            "(including Puerto Rico and the US Virgin Islands), plus a few "
            "subordinate TEC prediction stations outside US territories; most "
            "other Caribbean islands have no NOAA stations. Distances are "
            "straight-line (haversine) kilometres from the given point."
        ),
        "disclaimer": DISCLAIMER,
        "fetched_at": _now_iso(),
    }


# ── predictions ────────────────────────────────────────────────────────────────


def _normalize_prediction_row(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    time_text = _clip(raw.get("t"), 40)
    value_ft = _as_float(raw.get("v"))
    if not time_text or value_ft is None:
        return None
    item: dict[str, Any] = {
        "time": time_text,
        "value_ft": round(value_ft, 3),
        "value_m": round(value_ft * METERS_PER_FOOT, 3),
    }
    kind = _clip(raw.get("type"), 4).upper()
    if kind in ("H", "L"):
        item["type"] = kind
    return item


def predictions(
    services: Services,
    station: Any,
    *,
    date: Any = None,
    start_date: Any = None,
    end_date: Any = None,
    days: Any = None,
    high_low: Any = False,
) -> dict[str, Any]:
    """Fetch NOAA tide predictions for a station and a date range (max 7 days)."""
    station_id = _validate_station(station)
    start, end = _resolve_range(date, start_date, end_date, days)
    params: dict[str, str] = {
        "product": "predictions",
        "application": APPLICATION,
        "begin_date": start.strftime("%Y%m%d"),
        "end_date": end.strftime("%Y%m%d"),
        "datum": DEFAULT_DATUM,
        "station": station_id,
        "time_zone": TIME_ZONE,
        "units": REQUEST_UNITS,
        "format": "json",
    }
    if bool(high_low):
        params["interval"] = "hilo"
    url = NOAA_API_BASE + "?" + urllib.parse.urlencode(params)
    data = fetch_json("GET", url, timeout=_timeout(services))
    if not isinstance(data, dict):
        raise TideError(
            "NOAA predictions returned an unexpected response",
            reason="invalid_response",
        )
    problem = _provider_problem(data)
    if problem:
        raise TideError(f"NOAA predictions error: {problem}", reason="provider_error")
    raw_predictions = data.get("predictions")
    if not isinstance(raw_predictions, list):
        raise TideError(
            "NOAA predictions response did not include predictions",
            reason="invalid_response",
        )
    rows: list[dict[str, Any]] = []
    for raw in raw_predictions:
        normalized = _normalize_prediction_row(raw)
        if normalized is not None:
            rows.append(normalized)
    return {
        "ok": True,
        "service": "predictions",
        "provider": "NOAA Tides & Currents",
        "station": station_id,
        "datum": DEFAULT_DATUM,
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "time_zone": TIME_ZONE,
        "units": {
            "value_ft": "ft",
            "value_m": "m",
            "datum": DEFAULT_DATUM,
            "requested": REQUEST_UNITS,
        },
        "high_low": bool(high_low),
        "interval": "hilo" if bool(high_low) else "default",
        "count": len(rows),
        "predictions": rows,
        "time_note": TIME_NOTE,
        "note": (
            "Astronomical tide predictions referenced to MLLW; they do not "
            "include storm surge, wind setup or river flow."
        ),
        "disclaimer": DISCLAIMER,
        "fetched_at": _now_iso(),
    }


# ── current water level ────────────────────────────────────────────────────────


def current(services: Services, station: Any) -> dict[str, Any]:
    """Return the latest observed water level for a NOAA station."""
    station_id = _validate_station(station)
    today = _utc_today()
    begin = today - timedelta(days=1)
    end = today + timedelta(days=1)
    params = {
        "product": "water_level",
        "application": APPLICATION,
        "begin_date": begin.strftime("%Y%m%d"),
        "end_date": end.strftime("%Y%m%d"),
        "datum": DEFAULT_DATUM,
        "station": station_id,
        "time_zone": TIME_ZONE,
        "units": REQUEST_UNITS,
        "format": "json",
    }
    url = NOAA_API_BASE + "?" + urllib.parse.urlencode(params)
    data = fetch_json("GET", url, timeout=_timeout(services))
    if not isinstance(data, dict):
        raise TideError(
            "NOAA water level returned an unexpected response",
            reason="invalid_response",
        )
    problem = _provider_problem(data)
    if problem:
        raise TideError(f"NOAA water level error: {problem}", reason="provider_error")
    meta = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
    raw_rows = data.get("data")
    observations: list[tuple[str, dict[str, Any], float]] = []
    if isinstance(raw_rows, list):
        for row in raw_rows:
            if not isinstance(row, dict):
                continue
            time_text = _clip(row.get("t"), 40)
            value_ft = _as_float(row.get("v"))
            if time_text and value_ft is not None:
                observations.append((time_text, row, value_ft))
    observations.sort(key=lambda item: item[0])
    latest: dict[str, Any] | None = None
    if observations:
        time_text, row, value_ft = observations[-1]
        sigma_ft = _as_float(row.get("s"))
        quality = _clip(row.get("q"), 4) or None
        latest = {
            "time": time_text,
            "value_ft": round(value_ft, 3),
            "value_m": round(value_ft * METERS_PER_FOOT, 3),
            "sigma_ft": round(sigma_ft, 3) if sigma_ft is not None else None,
            "sigma_m": (
                round(sigma_ft * METERS_PER_FOOT, 3)
                if sigma_ft is not None
                else None
            ),
            "flags": _clip(row.get("f"), 60) or None,
            "quality": quality,
            "quality_label": {"p": "preliminary", "v": "verified"}.get(
                quality or ""
            ),
        }
    result: dict[str, Any] = {
        "ok": True,
        "service": "water_level",
        "provider": "NOAA Tides & Currents",
        "station": {
            "id": _clip(meta.get("id") or station_id, 20),
            "name": _clip(meta.get("name"), 120) or None,
            "lat": _as_float(meta.get("lat")),
            "lon": _as_float(meta.get("lon")),
        },
        "datum": DEFAULT_DATUM,
        "units": {
            "value_ft": "ft",
            "value_m": "m",
            "sigma_ft": "ft",
            "sigma_m": "m",
            "datum": DEFAULT_DATUM,
            "requested": REQUEST_UNITS,
        },
        "window": {
            "begin_date": begin.isoformat(),
            "end_date": end.isoformat(),
        },
        "count": len(observations),
        "latest": latest,
        "time_note": TIME_NOTE,
        "note": (
            "Latest observed water level in the query window, referenced to MLLW. "
            "Quality flag p = preliminary (subject to revision); v = verified. "
            "Stations without a water level sensor return no observations."
        ),
        "disclaimer": DISCLAIMER,
        "fetched_at": _now_iso(),
    }
    if latest is None:
        result["message"] = (
            "No water level observations returned for this station in the query window."
        )
    return result


# ── marine forecast ────────────────────────────────────────────────────────────


def _parse_iso(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def _not_before(candidate: datetime, reference: datetime) -> bool:
    if (candidate.tzinfo is None) != (reference.tzinfo is None):
        candidate = candidate.replace(tzinfo=None)
        reference = reference.replace(tzinfo=None)
    return candidate >= reference


def _marine_point(
    time_value: Any,
    wave_height: Any,
    wave_period: Any,
    wave_direction: Any,
    sea_temperature: Any,
    *,
    include_direction: bool,
) -> dict[str, Any]:
    wave_m = _as_float(wave_height)
    period_s = _as_float(wave_period)
    direction = _as_float(wave_direction) if include_direction else None
    sea_c = _as_float(sea_temperature)
    point: dict[str, Any] = {
        "time": _clip(time_value, 40) or None,
        "wave_height_m": wave_m,
        "wave_height_ft": (
            round(wave_m * FEET_PER_METER, 2) if wave_m is not None else None
        ),
        "wave_period_s": period_s,
        "sea_surface_temperature_c": sea_c,
        "sea_surface_temperature_f": (
            round(sea_c * 9 / 5 + 32, 1) if sea_c is not None else None
        ),
    }
    if include_direction:
        point["wave_direction_deg"] = direction
    return point


def _marine_summary(points: list[dict[str, Any]]) -> dict[str, Any]:
    waves = [
        float(point["wave_height_m"])
        for point in points
        if point.get("wave_height_m") is not None
    ]
    periods = [
        float(point["wave_period_s"])
        for point in points
        if point.get("wave_period_s") is not None
    ]
    temps = [
        float(point["sea_surface_temperature_c"])
        for point in points
        if point.get("sea_surface_temperature_c") is not None
    ]
    return {
        "hours": len(points),
        "wave_height_m_min": min(waves) if waves else None,
        "wave_height_m_max": max(waves) if waves else None,
        "wave_height_ft_max": (
            round(max(waves) * FEET_PER_METER, 2) if waves else None
        ),
        "wave_period_s_min": min(periods) if periods else None,
        "wave_period_s_max": max(periods) if periods else None,
        "sea_surface_temperature_c_min": min(temps) if temps else None,
        "sea_surface_temperature_c_max": max(temps) if temps else None,
        "sea_surface_temperature_c_mean": (
            round(sum(temps) / len(temps), 2) if temps else None
        ),
    }


def marine(services: Services, latitude: Any, longitude: Any) -> dict[str, Any]:
    """Fetch Open-Meteo marine forecast: current conditions plus next 24 hours."""
    lat_value = _validate_coord(latitude, "latitude", -90.0, 90.0)
    lon_value = _validate_coord(longitude, "longitude", -180.0, 180.0)
    params = {
        "latitude": _format_coord(lat_value),
        "longitude": _format_coord(lon_value),
        "hourly": MARINE_HOURLY_VARS,
        "current": MARINE_CURRENT_VARS,
        "forecast_days": str(MARINE_FORECAST_DAYS),
    }
    url = MARINE_URL + "?" + urllib.parse.urlencode(params)
    data = fetch_json("GET", url, timeout=_timeout(services))
    if not isinstance(data, dict):
        raise TideError(
            "Open-Meteo Marine returned an unexpected response",
            reason="invalid_response",
        )
    problem = _provider_problem(data)
    if problem:
        raise TideError(f"Open-Meteo Marine error: {problem}", reason="provider_error")
    hourly = data.get("hourly")
    if not isinstance(hourly, dict):
        raise TideError(
            "Open-Meteo Marine response did not include hourly data",
            reason="invalid_response",
        )
    raw_current = data.get("current") if isinstance(data.get("current"), dict) else {}
    current_time = raw_current.get("time") if raw_current else None
    current_out: dict[str, Any] | None = None
    if raw_current:
        current_out = _marine_point(
            raw_current.get("time"),
            raw_current.get("wave_height"),
            raw_current.get("wave_period"),
            None,
            raw_current.get("sea_surface_temperature"),
            include_direction=False,
        )
    times = hourly.get("time") if isinstance(hourly.get("time"), list) else []
    wave_heights = (
        hourly.get("wave_height") if isinstance(hourly.get("wave_height"), list) else []
    )
    wave_periods = (
        hourly.get("wave_period") if isinstance(hourly.get("wave_period"), list) else []
    )
    wave_directions = (
        hourly.get("wave_direction")
        if isinstance(hourly.get("wave_direction"), list)
        else []
    )
    sea_temps = (
        hourly.get("sea_surface_temperature")
        if isinstance(hourly.get("sea_surface_temperature"), list)
        else []
    )

    def _at(values: list[Any], index: int) -> Any:
        return values[index] if index < len(values) else None

    points: list[dict[str, Any]] = []
    for index, time_value in enumerate(times):
        time_text = _clip(time_value, 40)
        if not time_text:
            continue
        points.append(
            _marine_point(
                time_text,
                _at(wave_heights, index),
                _at(wave_periods, index),
                _at(wave_directions, index),
                _at(sea_temps, index),
                include_direction=True,
            )
        )
    current_dt = _parse_iso(current_time)
    if current_dt is not None:
        selected: list[dict[str, Any]] = []
        for point in points:
            point_dt = _parse_iso(point.get("time"))
            if point_dt is None or _not_before(point_dt, current_dt):
                selected.append(point)
    else:
        selected = points
    window = selected[:MARINE_HOURLY_HOURS]
    returned_lat = _as_float(data.get("latitude"))
    returned_lon = _as_float(data.get("longitude"))
    return {
        "ok": True,
        "service": "marine",
        "provider": "Open-Meteo Marine API",
        "location": {
            "requested": {"lat": lat_value, "lon": lon_value},
            "returned": {"lat": returned_lat, "lon": returned_lon},
        },
        "timezone": _clip(data.get("timezone"), 20) or None,
        "timezone_abbreviation": _clip(data.get("timezone_abbreviation"), 20) or None,
        "utc_offset_seconds": _as_int(data.get("utc_offset_seconds")),
        "forecast_days": MARINE_FORECAST_DAYS,
        "units": {
            "wave_height_m": "m",
            "wave_height_ft": "ft (derived)",
            "wave_period_s": "s",
            "wave_direction_deg": "degrees",
            "sea_surface_temperature_c": "°C",
            "sea_surface_temperature_f": "°F (derived)",
        },
        "current": current_out,
        "hourly": window,
        "hourly_available": len(points),
        "hourly_window_hours": len(window),
        "summary": _marine_summary(window),
        "note": (
            "Open-Meteo marine model forecast for the grid point nearest the "
            "requested coordinates (global coverage including the Caribbean). "
            "wave_height is significant wave height; times are in the returned "
            "timezone (GMT/UTC by default). Model forecast, not an observation or "
            "navigation advice."
        ),
        "disclaimer": DISCLAIMER,
        "fetched_at": _now_iso(),
    }
