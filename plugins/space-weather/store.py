"""NOAA SWPC space weather data for the space-weather plugin.

Keyless public HTTPS sources verified live on 2027-01-02:

- Planetary K-index: https://services.swpc.noaa.gov/products/noaa-planetary-k-index.json
  HTTP 200, JSON list of rows {time_tag, Kp, a_running, station_count}, 3-hour
  cadence covering the last 7 days. ``time_tag`` is UTC without a suffix.
- Real-time solar wind plasma:
  https://services.swpc.noaa.gov/json/rtsw/rtsw_wind_1m.json
  HTTP 200, ~2.8 MB, 3,979 one-minute rows covering 24 hours (newest first).
  Keys include time_tag, active, source, proton_speed, proton_density,
  proton_temperature. The legacy product
  https://services.swpc.noaa.gov/products/solar-wind/plasma-1-day.json and the
  whole /products/solar-wind/ directory returned HTTP 404 on 2027-01-02, so
  this verified RTSW equivalent is used instead. Rows with ``active: true``
  (SOLAR1 on the check date) are preferred; rows carry proton_speed in km/s,
  proton_density in p/cm^3 and proton_temperature in kelvin.
- Alerts: https://services.swpc.noaa.gov/products/alerts.json
  HTTP 200, JSON list of {product_id, issue_datetime, message}, newest first
  (86 entries on the check date, mixing alerts, warnings, watches and
  summaries; issue_datetime is UTC "YYYY-MM-DD HH:MM:SS.mmm").
- OVATION aurora: https://services.swpc.noaa.gov/json/ovation_aurora_latest.json
  HTTP 200, ~0.9 MB JSON object with Observation Time, Forecast Time,
  Data Format ("[Longitude, Latitude, Aurora]") and coordinates: 65,160
  one-degree grid triples [lon 0..359, lat -90..90, aurora]. Point lookup is
  a nearest-grid-cell lookup with longitude wrap-around; no interpolation.

G1-G5 geomagnetic scale is derived from Kp (Kp 5=G1 ... 9=G5) and is labelled
derived in every result; official NOAA advisories prevail.

The store accepts an injected ``fetcher(url, headers)`` returning decoded JSON,
text or bytes so tests never touch the network. Production uses stdlib
``urllib`` with a timeout and a descriptive User-Agent. No API keys, cache,
files, subprocesses or telemetry are used.
"""
from __future__ import annotations

import json
import math
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from typing import Any, Callable

PLUGIN_NAME = "space-weather"
PLUGIN_VERSION = "0.1.0"
TOOLSET = "space-weather"
USER_AGENT = "EvaSpaceWeather/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
CHECKED_ON = "2027-01-02"

KP_URL = "https://services.swpc.noaa.gov/products/noaa-planetary-k-index.json"
SOLAR_WIND_URL = "https://services.swpc.noaa.gov/json/rtsw/rtsw_wind_1m.json"
LEGACY_SOLAR_WIND_URL = (
    "https://services.swpc.noaa.gov/products/solar-wind/plasma-1-day.json"
)
ALERTS_URL = "https://services.swpc.noaa.gov/products/alerts.json"
AURORA_URL = "https://services.swpc.noaa.gov/json/ovation_aurora_latest.json"

MAX_BODY_BYTES = 8 * 1024 * 1024
DEFAULT_TIMEOUT_SECONDS = 15
MIN_TIMEOUT_SECONDS = 1
MAX_TIMEOUT_SECONDS = 120

KP_DEFAULT_HOURS = 24
KP_MAX_HOURS = 48
WIND_DEFAULT_HOURS = 24
WIND_MAX_HOURS = 24
WIND_MAX_POINTS = 120
ALERTS_DEFAULT_LIMIT = 10
ALERTS_MAX_LIMIT = 20
AURORA_GRID_RESOLUTION_DEGREES = 1
AURORA_EXPECTED_POINTS = 65160

G_SCALE_BASIS = (
    "g_scale derived from Kp (Kp 5=G1, 6=G2, 7=G3, 8=G4, 9=G5); derived label, "
    "not an official NOAA scale product; official NOAA advisories prevail"
)

DEFAULTS: dict[str, Any] = {
    "request_timeout_seconds": DEFAULT_TIMEOUT_SECONDS,
}

Fetcher = Callable[[str, dict[str, str]], Any]


class SpaceError(RuntimeError):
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


def _clean_message(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).replace("\r\n", "\n").replace("\r", "\n").strip()
    return text or None


def _num(value: Any) -> float | int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return int(number) if number.is_integer() else number


def _int_or_none(value: Any) -> int | None:
    number = _num(value)
    return int(number) if number is not None and float(number).is_integer() else None


def _parse_utc(value: Any) -> float | None:
    """Parse an SWPC timestamp (UTC, with or without suffix) to epoch seconds."""
    text = _clean(value)
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).timestamp()


def _iso_z(value: Any) -> str | None:
    ts = _parse_utc(value)
    if ts is None:
        return None
    return iso_utc(ts)


def g_scale_from_kp(kp: Any) -> str | None:
    """Derive the NOAA G scale from Kp: Kp 5=G1 ... 9=G5 (below 5 -> None)."""
    number = _num(kp)
    if number is None:
        return None
    value = float(number)
    if value < 5.0:
        return None
    return f"G{max(1, min(5, int(value) - 4))}"


def normalize_kp_row(raw: dict[str, Any]) -> dict[str, Any] | None:
    ts = _parse_utc(raw.get("time_tag"))
    kp = _num(raw.get("Kp"))
    if kp is None:
        kp = _num(raw.get("kp"))
    if ts is None or kp is None:
        return None
    g_scale = g_scale_from_kp(kp)
    return {
        "time_utc": iso_utc(ts),
        "kp": round(float(kp), 2),
        "g_scale": g_scale,
        "g_scale_derived": g_scale is not None,
        "a_running": _int_or_none(raw.get("a_running")),
        "station_count": _int_or_none(raw.get("station_count")),
    }


def normalize_wind_row(raw: dict[str, Any]) -> dict[str, Any] | None:
    ts = _parse_utc(raw.get("time_tag"))
    if ts is None:
        return None
    speed = _num(raw.get("proton_speed"))
    density = _num(raw.get("proton_density"))
    temperature = _num(raw.get("proton_temperature"))
    if speed is None and density is None and temperature is None:
        return None
    return {
        "time_utc": iso_utc(ts),
        "speed_km_s": speed,
        "density_p_cm3": density,
        "temperature_k": temperature,
        "source": _clean(raw.get("source")),
        "active": raw.get("active") is True,
    }


def _sample_evenly(points: list[dict[str, Any]], max_points: int) -> list[dict[str, Any]]:
    if len(points) <= max_points:
        return list(points)
    if max_points <= 1:
        return [points[-1]]
    step = (len(points) - 1) / (max_points - 1)
    indices = sorted({min(len(points) - 1, int(round(i * step))) for i in range(max_points)})
    return [points[index] for index in indices]


def _metric_stats(points: list[dict[str, Any]], key: str) -> dict[str, Any]:
    values = [float(point[key]) for point in points if point.get(key) is not None]
    if not values:
        return {"latest": None, "min": None, "max": None, "avg": None}
    latest = None
    for point in reversed(points):
        if point.get(key) is not None:
            latest = point[key]
            break
    return {
        "latest": latest,
        "min": min(values),
        "max": max(values),
        "avg": round(sum(values) / len(values), 2),
    }


def _public_wind_point(point: dict[str, Any]) -> dict[str, Any]:
    return {
        "time_utc": point["time_utc"],
        "speed_km_s": point["speed_km_s"],
        "density_p_cm3": point["density_p_cm3"],
        "temperature_k": point["temperature_k"],
        "source": point["source"],
    }


def _validated_int(value: Any, name: str, default: int, low: int, high: int) -> int:
    if value is None:
        return default
    if isinstance(value, bool):
        raise SpaceError(f"{name} must be an integer between {low} and {high}", reason="invalid_arguments")
    if isinstance(value, float) and not value.is_integer():
        raise SpaceError(f"{name} must be an integer between {low} and {high}", reason="invalid_arguments")
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise SpaceError(
            f"{name} must be an integer between {low} and {high}", reason="invalid_arguments"
        ) from exc
    if number < low or number > high:
        raise SpaceError(
            f"{name} must be between {low} and {high} (got {number})", reason="invalid_arguments"
        )
    return number


def _validated_float(value: Any, name: str, low: float, high: float) -> float:
    if isinstance(value, bool) or value is None:
        raise SpaceError(f"{name} must be a number between {low:g} and {high:g}", reason="invalid_arguments")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise SpaceError(
            f"{name} must be a number between {low:g} and {high:g}", reason="invalid_arguments"
        ) from exc
    if number != number or number < low or number > high:
        raise SpaceError(
            f"{name} must be between {low:g} and {high:g}", reason="invalid_arguments"
        )
    return number


def _signed_lon(grid_lon: float) -> float:
    return ((float(grid_lon) + 180.0) % 360.0) - 180.0


class SpaceStore:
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

    def _int_setting(self, key: str, default: int, low: int, high: int) -> int:
        value = _int_or_none(self._settings.get(key, DEFAULTS[key]))
        if value is None:
            value = default
        return max(low, min(high, value))

    def _timeout(self) -> float:
        return float(
            self._int_setting(
                "request_timeout_seconds",
                DEFAULT_TIMEOUT_SECONDS,
                MIN_TIMEOUT_SECONDS,
                MAX_TIMEOUT_SECONDS,
            )
        )

    def _now(self) -> float:
        return float(self._clock())

    # -- HTTP -----------------------------------------------------------------

    def _request(
        self,
        source: str,
        url: str,
        *,
        accept: str,
        max_bytes: int | None = None,
    ) -> bytes:
        limit = MAX_BODY_BYTES if max_bytes is None else max_bytes
        headers = {"User-Agent": USER_AGENT, "Accept": accept}
        if self._fetcher is not None:
            try:
                result = self._fetcher(url, headers)
            except SpaceError:
                raise
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise SpaceError(
                    f"{source}: request failed ({type(exc).__name__})", reason="network"
                ) from exc
            if isinstance(result, bytes):
                body = result
            elif isinstance(result, bytearray):
                body = bytes(result)
            elif isinstance(result, str):
                body = result.encode("utf-8")
            elif result is None:
                body = b""
            else:
                body = json.dumps(result).encode("utf-8")
            if len(body) > limit:
                raise SpaceError(f"{source}: response too large", reason="too_large")
            return body
        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=self._timeout()) as response:
                body = response.read(limit + 1)
                if len(body) > limit:
                    raise SpaceError(f"{source}: response too large", reason="too_large")
                return body
        except SpaceError:
            raise
        except urllib.error.HTTPError as exc:
            raise SpaceError(f"{source}: HTTP {int(exc.code)}", reason="http") from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise SpaceError(
                f"{source}: network error ({type(exc).__name__})", reason="network"
            ) from exc

    def _fetch_json(self, source: str, url: str, *, accept: str = "application/json") -> Any:
        body = self._request(source, url, accept=accept)
        try:
            return json.loads(body.decode("utf-8", "replace"))
        except (ValueError, TypeError) as exc:
            raise SpaceError(
                f"{source}: response was not valid JSON", reason="bad_upstream_response"
            ) from exc

    # -- source readers -------------------------------------------------------

    def _fetch_kp_rows(self) -> list[dict[str, Any]]:
        payload = self._fetch_json("kp", KP_URL)
        if not isinstance(payload, list):
            raise SpaceError("kp: unexpected response format", reason="bad_upstream_response")
        rows: list[dict[str, Any]] = []
        for raw in payload:
            if not isinstance(raw, dict):
                continue
            row = normalize_kp_row(raw)
            if row is not None:
                rows.append(row)
        if not rows:
            raise SpaceError("kp: response contained no usable Kp rows", reason="bad_upstream_response")
        rows.sort(key=lambda row: row["time_utc"])
        return rows

    def _fetch_wind_rows(self) -> list[dict[str, Any]]:
        payload = self._fetch_json("solar-wind", SOLAR_WIND_URL)
        if not isinstance(payload, list):
            raise SpaceError(
                "solar-wind: unexpected response format", reason="bad_upstream_response"
            )
        rows: list[dict[str, Any]] = []
        for raw in payload:
            if not isinstance(raw, dict):
                continue
            row = normalize_wind_row(raw)
            if row is not None:
                rows.append(row)
        if not rows:
            raise SpaceError(
                "solar-wind: response contained no usable solar wind rows",
                reason="bad_upstream_response",
            )
        rows.sort(key=lambda row: row["time_utc"])
        return rows

    # -- public operations ----------------------------------------------------

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "plugin": PLUGIN_NAME,
            "version": PLUGIN_VERSION,
            "checked_on": CHECKED_ON,
            "fetched_at": iso_utc(self._now()),
            "sources": {
                "kp": {
                    "name": "NOAA SWPC planetary K-index",
                    "endpoint": KP_URL,
                    "keyless": True,
                    "verified_on": CHECKED_ON,
                    "last_check": (
                        "HTTP 200 JSON list of {time_tag, Kp, a_running, station_count} rows "
                        "at 3-hour cadence covering 7 days (61 rows on 2027-01-02)."
                    ),
                },
                "solar_wind": {
                    "name": "NOAA SWPC real-time solar wind plasma (RTSW)",
                    "endpoint": SOLAR_WIND_URL,
                    "keyless": True,
                    "verified_on": CHECKED_ON,
                    "last_check": (
                        "HTTP 200 ~2.8 MB JSON list of 1-minute rows covering 24 hours "
                        "(3,979 rows on 2027-01-02; active spacecraft SOLAR1 plus ACE/IMAP). "
                        "Legacy /products/solar-wind/plasma-1-day.json returned HTTP 404 "
                        "(the /products/solar-wind/ directory is gone)."
                    ),
                },
                "alerts": {
                    "name": "NOAA SWPC alerts feed",
                    "endpoint": ALERTS_URL,
                    "keyless": True,
                    "verified_on": CHECKED_ON,
                    "last_check": (
                        "HTTP 200 JSON list of {product_id, issue_datetime, message}, newest "
                        "first (86 entries on 2027-01-02, mixing alerts/warnings/watches)."
                    ),
                },
                "aurora": {
                    "name": "NOAA SWPC OVATION aurora latest",
                    "endpoint": AURORA_URL,
                    "keyless": True,
                    "verified_on": CHECKED_ON,
                    "last_check": (
                        "HTTP 200 ~0.9 MB JSON object with Observation Time, Forecast Time "
                        "and coordinates: 65,160 one-degree triples [lon 0-359, lat -90..90, "
                        "aurora] on 2027-01-02."
                    ),
                },
            },
            "limits": {
                "kp_hours_min": 1,
                "kp_hours_max": KP_MAX_HOURS,
                "kp_default_hours": KP_DEFAULT_HOURS,
                "solar_wind_hours_min": 1,
                "solar_wind_hours_max": WIND_MAX_HOURS,
                "solar_wind_default_hours": WIND_DEFAULT_HOURS,
                "solar_wind_max_points": WIND_MAX_POINTS,
                "alerts_limit_min": 1,
                "alerts_limit_max": ALERTS_MAX_LIMIT,
                "alerts_default_limit": ALERTS_DEFAULT_LIMIT,
                "aurora_grid_resolution_degrees": AURORA_GRID_RESOLUTION_DEGREES,
            },
            "settings": {
                "request_timeout_seconds": self._int_setting(
                    "request_timeout_seconds",
                    DEFAULT_TIMEOUT_SECONDS,
                    MIN_TIMEOUT_SECONDS,
                    MAX_TIMEOUT_SECONDS,
                ),
            },
            "notes": [
                "All four feeds are keyless NOAA SWPC public HTTPS endpoints; every data call fetches live.",
                "G1-G5 geomagnetic scale is derived from Kp (Kp 5=G1 ... 9=G5) and labelled derived; official NOAA advisories prevail.",
                "Solar wind points are sampled to at most 120 rows per call (metrics cover every row in the window).",
                "Aurora lookup snaps to the nearest 1-degree grid cell; it is not an interpolated local forecast.",
                "Informational only; no cache, files, telemetry, subprocesses or safety guarantee.",
            ],
        }

    def kp(self, *, hours: Any = KP_DEFAULT_HOURS) -> dict[str, Any]:
        hours = _validated_int(hours, "hours", KP_DEFAULT_HOURS, 1, KP_MAX_HOURS)
        rows = self._fetch_kp_rows()
        now = self._now()
        cutoff = now - hours * 3600
        points: list[dict[str, Any]] = []
        for row in rows:
            ts = _parse_utc(row["time_utc"])
            if ts is not None and ts >= cutoff:
                points.append(row)
        latest = points[-1] if points else None
        max_point = max(points, key=lambda row: row["kp"]) if points else None
        storm_rows = sum(1 for row in points if row.get("g_scale"))
        max_g_scale = max_point.get("g_scale") if max_point else None
        if points and latest is not None and max_point is not None:
            summary = (
                f"Kp {latest['kp']:g} at {latest['time_utc']}; max Kp {max_point['kp']:g} "
                f"at {max_point['time_utc']} over the last {hours}h; "
                + (
                    f"{storm_rows} storm-level (Kp>=5) row(s)"
                    if storm_rows
                    else "no storm-level Kp (>=5)"
                )
            )
        else:
            summary = f"No Kp rows in the last {hours}h."
        return {
            "ok": True,
            "fetched_at": iso_utc(now),
            "hours": hours,
            "count": len(points),
            "points": points,
            "current": latest,
            "latest_kp": latest["kp"] if latest else None,
            "latest_time_utc": latest["time_utc"] if latest else None,
            "max_kp": max_point["kp"] if max_point else None,
            "max_kp_time_utc": max_point["time_utc"] if max_point else None,
            "max_g_scale": max_g_scale,
            "storm_rows": storm_rows,
            "summary": summary,
            "g_scale_basis": G_SCALE_BASIS,
            "source": KP_URL,
            "note": (
                "Planetary Kp rows are published every 3 hours in UTC and filtered to the "
                "last `hours` hours of available data. g_scale is derived from Kp, not an "
                "official NOAA scale product."
            ),
        }

    def solar_wind(self, *, hours: Any = WIND_DEFAULT_HOURS) -> dict[str, Any]:
        hours = _validated_int(hours, "hours", WIND_DEFAULT_HOURS, 1, WIND_MAX_HOURS)
        rows = self._fetch_wind_rows()
        active_rows = [row for row in rows if row.get("active")]
        usable = active_rows if active_rows else rows
        now = self._now()
        cutoff = now - hours * 3600
        window: list[dict[str, Any]] = []
        for row in usable:
            ts = _parse_utc(row["time_utc"])
            if ts is not None and ts >= cutoff:
                window.append(row)
        sampled = _sample_evenly(window, WIND_MAX_POINTS)
        sources = sorted({row["source"] for row in usable if row.get("source")})
        latest = window[-1] if window else None
        metrics = {
            "speed_km_s": _metric_stats(window, "speed_km_s"),
            "density_p_cm3": _metric_stats(window, "density_p_cm3"),
            "temperature_k": _metric_stats(window, "temperature_k"),
        }
        downsampled = len(sampled) < len(window)
        active_only = bool(active_rows)
        return {
            "ok": True,
            "fetched_at": iso_utc(now),
            "hours": hours,
            "count": len(window),
            "returned_points": len(sampled),
            "downsampled": downsampled,
            "max_points": WIND_MAX_POINTS,
            "points": [_public_wind_point(point) for point in sampled],
            "latest": _public_wind_point(latest) if latest else None,
            "metrics": metrics,
            "sources": sources,
            "active_only": active_only,
            "source": SOLAR_WIND_URL,
            "note": (
                "1-minute real-time solar wind (RTSW) rows. When rows with active=true are "
                "present only those spacecraft rows are used; otherwise all rows are used. "
                "Points are evenly sampled to at most 120 rows; metrics summarize every row "
                "in the window. Speed km/s, density p/cm^3, temperature K. The legacy "
                "/products/solar-wind/plasma-1-day.json product returned HTTP 404 on "
                f"{CHECKED_ON}; this verified RTSW endpoint replaces it."
            ),
        }

    def alerts(self, *, limit: Any = ALERTS_DEFAULT_LIMIT) -> dict[str, Any]:
        limit = _validated_int(limit, "limit", ALERTS_DEFAULT_LIMIT, 1, ALERTS_MAX_LIMIT)
        payload = self._fetch_json("alerts", ALERTS_URL)
        if not isinstance(payload, list):
            raise SpaceError("alerts: unexpected response format", reason="bad_upstream_response")
        normalized: list[dict[str, Any]] = []
        for raw in payload:
            if not isinstance(raw, dict):
                continue
            message = _clean_message(raw.get("message"))
            if not message:
                continue
            issued_raw = raw.get("issue_datetime")
            normalized.append(
                {
                    "issued": _iso_z(issued_raw) or _clean(issued_raw),
                    "product": _clean(raw.get("product_id")),
                    "message": message,
                }
            )
        selected = normalized[:limit]
        return {
            "ok": True,
            "fetched_at": iso_utc(self._now()),
            "limit": limit,
            "count": len(selected),
            "total": len(normalized),
            "alerts": selected,
            "source": ALERTS_URL,
            "note": (
                "SWPC alerts feed newest first; messages are reproduced as published with "
                "line endings normalized. The feed mixes alerts, warnings, watches and "
                "summaries and can include older items; check `issued` and official SWPC "
                "products for current advisories."
            ),
        }

    def aurora(self, *, lat: Any = None, lon: Any = None) -> dict[str, Any]:
        if (lat is None) != (lon is None):
            raise SpaceError("provide both lat and lon, or neither", reason="invalid_arguments")
        lat_value: float | None = None
        lon_value: float | None = None
        if lat is not None:
            lat_value = _validated_float(lat, "lat", -90.0, 90.0)
            lon_value = _validated_float(lon, "lon", -180.0, 180.0)
        payload = self._fetch_json("aurora", AURORA_URL)
        if not isinstance(payload, dict) or not isinstance(payload.get("coordinates"), list):
            raise SpaceError("aurora: unexpected response format", reason="bad_upstream_response")
        grid: list[tuple[float, float, float]] = []
        for item in payload["coordinates"]:
            if not isinstance(item, (list, tuple)) or len(item) < 3:
                continue
            grid_lon = _num(item[0])
            grid_lat = _num(item[1])
            value = _num(item[2])
            if grid_lon is None or grid_lat is None or value is None:
                continue
            grid.append((float(grid_lon) % 360.0, float(grid_lat), float(value)))
        if not grid:
            raise SpaceError(
                "aurora: response contained no usable grid points", reason="bad_upstream_response"
            )
        max_cell = max(grid, key=lambda cell: cell[2])
        nonzero = sum(1 for cell in grid if cell[2] > 0)
        result: dict[str, Any] = {
            "ok": True,
            "fetched_at": iso_utc(self._now()),
            "observation_time": _iso_z(payload.get("Observation Time")),
            "forecast_time": _iso_z(payload.get("Forecast Time")),
            "data_format": _clean(payload.get("Data Format")),
            "grid": {
                "points": len(grid),
                "resolution_degrees": AURORA_GRID_RESOLUTION_DEGREES,
                "longitude_range": [0, 359],
                "latitude_range": [-90, 90],
                "nonzero_points": nonzero,
                "max_probability_percent": max_cell[2],
                "max_at": {
                    "grid_lon": max_cell[0],
                    "lon": round(_signed_lon(max_cell[0]), 2),
                    "grid_lat": max_cell[1],
                    "lat": max_cell[1],
                },
            },
            "query": None,
            "source": AURORA_URL,
            "note": (
                "OVATION aurora grid values are as published by NOAA (0-100 scale; "
                "NOAA describes OVATION as aurora intensity and notes viewing probability "
                "can be derived from it by a linear relationship). probability_percent is "
                "the published grid value at the nearest 1-degree cell with longitude "
                "wrap-around; no conversion or interpolation is applied, and it is not an "
                "official local aurora forecast."
            ),
        }
        if lat_value is not None and lon_value is not None:
            target_lon = lon_value % 360.0
            best_cell = grid[0]
            best_distance2: float | None = None
            for cell in grid:
                dlon = abs(cell[0] - target_lon)
                dlon = min(dlon, 360.0 - dlon)
                dlat = cell[1] - lat_value
                distance2 = dlon * dlon + dlat * dlat
                if best_distance2 is None or distance2 < best_distance2:
                    best_distance2 = distance2
                    best_cell = cell
            distance = math.sqrt(best_distance2 or 0.0)
            result["query"] = {
                "lat": lat_value,
                "lon": lon_value,
                "grid_lon": best_cell[0],
                "grid_lat": best_cell[1],
                "distance_degrees": round(distance, 2),
                "probability_percent": best_cell[2],
            }
        return result
