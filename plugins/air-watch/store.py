"""Air quality sources for the air-watch plugin.

- Open-Meteo Air Quality API (keyless; current pollutants/US AQI and 2-day hourly forecast)
- US EPA AirNow current observations by latitude/longitude (optional ``airnow_api_key``)
- PurpleAir nearby sensors by bounding box (optional ``purpleair_api_key``, X-API-Key)

The store accepts an injected ``fetcher(url, headers)`` returning decoded JSON so tests
never touch the network. Production uses stdlib ``urllib`` with a timeout and a
descriptive User-Agent. API keys come from plugin settings, are sent only to their own
service, and are never echoed in results or error messages.
"""
from __future__ import annotations

import json
import math
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from typing import Any, Callable

USER_AGENT = "EvaAirWatch/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
MAX_BODY_BYTES = 4 * 1024 * 1024

OPEN_METEO_BASE = "https://air-quality-api.open-meteo.com/v1/air-quality"
AIRNOW_BASE = "https://www.airnowapi.org/aq/observation/latLong/current/"
PURPLEAIR_BASE = "https://api.purpleair.com/v1/sensors"

CURRENT_FIELDS = "pm2_5,pm10,us_aqi,carbon_monoxide,nitrogen_dioxide,ozone"
HOURLY_FIELDS = "pm2_5,us_aqi"
PURPLEAIR_FIELDS = "name,pm2.5_10minute,latitude,longitude"
AIRNOW_DISTANCE_MILES = 25
ALLOWED_SOURCES = ("open-meteo", "airnow", "purpleair")

DEFAULTS: dict[str, Any] = {
    "airnow_api_key": "",
    "purpleair_api_key": "",
    "request_timeout_seconds": 15,
    "purpleair_radius_km": 10.0,
    "max_results": 50,
}

Fetcher = Callable[[str, dict[str, str]], Any]


class AirError(RuntimeError):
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


def aqi_category(value: Any) -> str | None:
    """US EPA AQI category label for a numeric AQI value."""
    aqi = _num(value)
    if aqi is None:
        return None
    if aqi <= 50:
        return "Good"
    if aqi <= 100:
        return "Moderate"
    if aqi <= 150:
        return "Unhealthy for Sensitive Groups"
    if aqi <= 200:
        return "Unhealthy"
    if aqi <= 300:
        return "Very Unhealthy"
    return "Hazardous"


def _distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    radius = 6371.0088
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = phi2 - phi1
    dlambda = math.radians(lon2 - lon1)
    a = (
        math.sin(dphi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    )
    return 2.0 * radius * math.asin(min(1.0, math.sqrt(a)))


class AirStore:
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
        raw = _num(self._setting(key))
        value = int(raw) if raw is not None and float(raw).is_integer() else default
        return max(low, min(high, value))

    def _float_setting(self, key: str, default: float, low: float, high: float) -> float:
        raw = _num(self._setting(key))
        value = float(raw) if raw is not None else default
        return max(low, min(high, value))

    def _timeout(self) -> float:
        return float(self._int_setting("request_timeout_seconds", 15, 1, 120))

    def _max_results(self) -> int:
        return self._int_setting("max_results", 50, 1, 200)

    def _api_key(self, key: str) -> str:
        return str(self._setting(key) or "").strip()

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
                return self._fetcher(url, merged)
            except AirError:
                raise
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise AirError(
                    f"{source}: request failed ({type(exc).__name__})", reason="network"
                ) from exc
        request = urllib.request.Request(url, headers=merged, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=self._timeout()) as response:
                body = response.read(MAX_BODY_BYTES + 1)
                if len(body) > MAX_BODY_BYTES:
                    raise AirError(f"{source}: response too large", reason="too_large")
                return json.loads(body.decode("utf-8", "replace"))
        except AirError:
            raise
        except urllib.error.HTTPError as exc:
            # Never include the request URL: AirNow carries API_KEY in its query string.
            raise AirError(f"{source}: HTTP {int(exc.code)}", reason="http") from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise AirError(
                f"{source}: network error ({type(exc).__name__})", reason="network"
            ) from exc
        except (ValueError, TypeError) as exc:
            raise AirError(
                f"{source}: response was not valid JSON", reason="bad_upstream_response"
            ) from exc

    # -- Open-Meteo -----------------------------------------------------------

    def _open_meteo_params(self, lat: float, lon: float) -> list[tuple[str, str]]:
        return [
            ("latitude", f"{lat:.4f}"),
            ("longitude", f"{lon:.4f}"),
            ("current", CURRENT_FIELDS),
            ("hourly", HOURLY_FIELDS),
            ("forecast_days", "2"),
            ("timezone", "UTC"),
        ]

    def _open_meteo_payload(self, lat: float, lon: float) -> dict[str, Any]:
        query = urllib.parse.urlencode(self._open_meteo_params(lat, lon), safe=",")
        url = f"{OPEN_METEO_BASE}?{query}"
        payload = self._fetch_json("open-meteo", url)
        if not isinstance(payload, dict):
            raise AirError(
                "open-meteo: unexpected response format", reason="bad_upstream_response"
            )
        return payload

    def open_meteo_current(self, lat: float, lon: float) -> dict[str, Any]:
        payload = self._open_meteo_payload(lat, lon)
        current = payload.get("current") if isinstance(payload.get("current"), dict) else {}
        if not current:
            raise AirError(
                "open-meteo: response had no current observations",
                reason="bad_upstream_response",
            )
        units_in = (
            payload.get("current_units")
            if isinstance(payload.get("current_units"), dict)
            else {}
        )
        aqi = _num(current.get("us_aqi"))
        payload_lat = _num(payload.get("latitude"))
        payload_lon = _num(payload.get("longitude"))
        return {
            "source": "open-meteo",
            "time": _clean(current.get("time")),
            "us_aqi": aqi,
            "category": aqi_category(aqi),
            "pm2_5": _num(current.get("pm2_5")),
            "pm10": _num(current.get("pm10")),
            "carbon_monoxide": _num(current.get("carbon_monoxide")),
            "nitrogen_dioxide": _num(current.get("nitrogen_dioxide")),
            "ozone": _num(current.get("ozone")),
            "units": {
                "pm2_5": units_in.get("pm2_5") or "µg/m³",
                "pm10": units_in.get("pm10") or "µg/m³",
                "carbon_monoxide": units_in.get("carbon_monoxide") or "µg/m³",
                "nitrogen_dioxide": units_in.get("nitrogen_dioxide") or "µg/m³",
                "ozone": units_in.get("ozone") or "µg/m³",
                "us_aqi": units_in.get("us_aqi") or "US AQI",
            },
            "location": {
                "lat": payload_lat if payload_lat is not None else lat,
                "lon": payload_lon if payload_lon is not None else lon,
            },
        }

    def open_meteo_forecast(self, lat: float, lon: float) -> dict[str, Any]:
        payload = self._open_meteo_payload(lat, lon)
        hourly = payload.get("hourly") if isinstance(payload.get("hourly"), dict) else {}
        times = hourly.get("time") if isinstance(hourly.get("time"), list) else []
        if not times:
            raise AirError(
                "open-meteo: response had no hourly forecast",
                reason="bad_upstream_response",
            )
        pm_values = hourly.get("pm2_5") if isinstance(hourly.get("pm2_5"), list) else []
        aqi_values = hourly.get("us_aqi") if isinstance(hourly.get("us_aqi"), list) else []
        units_in = (
            payload.get("hourly_units")
            if isinstance(payload.get("hourly_units"), dict)
            else {}
        )
        hours: list[dict[str, Any]] = []
        for index, stamp in enumerate(times[: self._max_results()]):
            pm = _num(pm_values[index]) if index < len(pm_values) else None
            aqi = _num(aqi_values[index]) if index < len(aqi_values) else None
            hours.append(
                {
                    "time": _clean(stamp),
                    "pm2_5": pm,
                    "us_aqi": aqi,
                    "category": aqi_category(aqi),
                }
            )
        payload_lat = _num(payload.get("latitude"))
        payload_lon = _num(payload.get("longitude"))
        return {
            "ok": True,
            "source": "open-meteo",
            "fetched_at": iso_utc(self._clock()),
            "location": {
                "lat": payload_lat if payload_lat is not None else lat,
                "lon": payload_lon if payload_lon is not None else lon,
            },
            "timezone": payload.get("timezone") or "UTC",
            "units": {
                "pm2_5": units_in.get("pm2_5") or "µg/m³",
                "us_aqi": units_in.get("us_aqi") or "US AQI",
            },
            "count": len(hours),
            "hours": hours,
            "errors": [],
            "note": (
                "Open-Meteo hourly forecast for 2 days (UTC). US AQI category is derived "
                "from the numeric US AQI value."
            ),
        }

    # -- AirNow ---------------------------------------------------------------

    def airnow_current(self, lat: float, lon: float) -> list[dict[str, Any]]:
        key = self._api_key("airnow_api_key")
        if not key:
            raise AirError(
                "AirNow API key not configured (set airnow_api_key in plugin settings).",
                reason="missing_key",
            )
        query = urllib.parse.urlencode(
            [
                ("format", "application/json"),
                ("latitude", f"{lat:.4f}"),
                ("longitude", f"{lon:.4f}"),
                ("distance", str(AIRNOW_DISTANCE_MILES)),
                ("API_KEY", key),
            ]
        )
        url = f"{AIRNOW_BASE}?{query}"
        payload = self._fetch_json("airnow", url)
        if not isinstance(payload, list):
            raise AirError(
                "airnow: unexpected response format", reason="bad_upstream_response"
            )
        groups: dict[tuple[Any, ...], dict[str, Any]] = {}
        for row in payload:
            if not isinstance(row, dict):
                continue
            area = _clean(row.get("ReportingArea")) or "Unknown area"
            state = _clean(row.get("StateCode"))
            date_observed = _clean(row.get("DateObserved"))
            hour_observed = row.get("HourObserved")
            time_zone = _clean(row.get("LocalTimeZone"))
            group_key = (area, state, date_observed, hour_observed, time_zone)
            group = groups.get(group_key)
            if group is None:
                group = {
                    "source": "airnow",
                    "reporting_area": area,
                    "state_code": state,
                    "date_observed": date_observed,
                    "hour_observed": hour_observed,
                    "time_zone": time_zone,
                    "latitude": _num(row.get("Latitude")),
                    "longitude": _num(row.get("Longitude")),
                    "parameters": {},
                    "us_aqi": None,
                    "category": None,
                    "units": {"aqi": "US AQI"},
                }
                groups[group_key] = group
            parameter = _clean(row.get("ParameterName")) or "Unknown"
            aqi = _num(row.get("AQI"))
            category = row.get("Category") if isinstance(row.get("Category"), dict) else {}
            category_name = _clean(category.get("Name"))
            group["parameters"][parameter] = {
                "aqi": aqi,
                "category": category_name,
            }
            current_max = group.get("us_aqi")
            if aqi is not None and (current_max is None or aqi > current_max):
                group["us_aqi"] = aqi
                group["category"] = category_name
        return list(groups.values())

    # -- PurpleAir ------------------------------------------------------------

    def purpleair_current(
        self, lat: float, lon: float, radius_km: float | None = None
    ) -> list[dict[str, Any]]:
        key = self._api_key("purpleair_api_key")
        if not key:
            raise AirError(
                "PurpleAir API key not configured (set purpleair_api_key in plugin settings).",
                reason="missing_key",
            )
        radius = (
            float(radius_km)
            if radius_km is not None
            else self._float_setting("purpleair_radius_km", 10.0, 1.0, 100.0)
        )
        radius = max(1.0, min(radius, 100.0))
        delta_lat = radius / 111.0
        cos_lat = max(0.1, math.cos(math.radians(lat)))
        delta_lon = radius / (111.0 * cos_lat)
        nwlat = min(90.0, lat + delta_lat)
        selat = max(-90.0, lat - delta_lat)
        nwlng = max(-180.0, lon - delta_lon)
        selng = min(180.0, lon + delta_lon)
        query = urllib.parse.urlencode(
            [
                ("fields", PURPLEAIR_FIELDS),
                ("nwlng", f"{nwlng:.5f}"),
                ("nwlat", f"{nwlat:.5f}"),
                ("selng", f"{selng:.5f}"),
                ("selat", f"{selat:.5f}"),
            ],
            safe=",.",
        )
        url = f"{PURPLEAIR_BASE}?{query}"
        payload = self._fetch_json(
            "purpleair", url, headers={"X-API-Key": key}
        )
        if not isinstance(payload, dict):
            raise AirError(
                "purpleair: unexpected response format", reason="bad_upstream_response"
            )
        fields = payload.get("fields") if isinstance(payload.get("fields"), list) else []
        rows = payload.get("data") if isinstance(payload.get("data"), list) else []
        if not fields or not isinstance(rows, list):
            raise AirError(
                "purpleair: response had no sensor rows",
                reason="bad_upstream_response",
            )
        field_names = [str(name) for name in fields]
        sensors: list[dict[str, Any]] = []
        for index, row in enumerate(rows, start=1):
            if not isinstance(row, list):
                continue
            record = dict(zip(field_names, row))
            pm = _num(record.get("pm2.5_10minute"))
            sensor_lat = _num(record.get("latitude"))
            sensor_lon = _num(record.get("longitude"))
            if pm is None or sensor_lat is None or sensor_lon is None:
                continue
            sensor_id = record.get("sensor_index")
            if sensor_id is None:
                sensor_id = record.get("index", index)
            name = _clean(record.get("name")) or f"Sensor {sensor_id}"
            distance = _distance_km(lat, lon, float(sensor_lat), float(sensor_lon))
            sensors.append(
                {
                    "source": "purpleair",
                    "sensor_id": sensor_id,
                    "name": name,
                    "pm2_5": pm,
                    "pm2_5_10minute": pm,
                    "unit": "µg/m³",
                    "latitude": sensor_lat,
                    "longitude": sensor_lon,
                    "distance_km": round(distance, 1),
                    "location": {"lat": sensor_lat, "lon": sensor_lon},
                }
            )
        sensors.sort(key=lambda item: (item["distance_km"], str(item["name"])))
        return sensors[: self._max_results()]

    # -- aggregation ----------------------------------------------------------

    def _parse_sources(self, sources: Any) -> list[str] | None:
        if sources is None:
            return None
        if isinstance(sources, str):
            raw = [part.strip().lower() for part in sources.split(",") if part.strip()]
        elif isinstance(sources, (list, tuple)):
            raw = [str(part).strip().lower() for part in sources if str(part).strip()]
        else:
            raise AirError(
                "sources must be a comma-separated string or list of source names",
                reason="invalid_arguments",
            )
        if not raw:
            return None
        unknown = [name for name in raw if name not in ALLOWED_SOURCES]
        if unknown:
            raise AirError(
                f"unknown air source(s): {', '.join(unknown)}; allowed: "
                f"{', '.join(ALLOWED_SOURCES)}",
                reason="invalid_arguments",
            )
        selected: list[str] = []
        for name in raw:
            if name not in selected:
                selected.append(name)
        return selected

    def current(
        self,
        *,
        lat: float,
        lon: float,
        sources: Any = None,
        radius_km: float | None = None,
    ) -> dict[str, Any]:
        requested = self._parse_sources(sources)
        skipped: list[dict[str, str]] = []
        if requested is None:
            selected = ["open-meteo"]
            if self._api_key("airnow_api_key"):
                selected.append("airnow")
            else:
                skipped.append(
                    {"source": "airnow", "reason": "airnow_api_key not configured"}
                )
            if self._api_key("purpleair_api_key"):
                selected.append("purpleair")
            else:
                skipped.append(
                    {"source": "purpleair", "reason": "purpleair_api_key not configured"}
                )
        else:
            selected = requested
        observations: list[dict[str, Any]] = []
        errors: list[dict[str, str]] = []
        succeeded: list[str] = []
        last_exc: AirError | None = None
        for source in selected:
            try:
                if source == "open-meteo":
                    observations.append(self.open_meteo_current(lat, lon))
                elif source == "airnow":
                    if not self._api_key("airnow_api_key"):
                        raise AirError(
                            "AirNow API key not configured (set airnow_api_key in plugin settings).",
                            reason="missing_key",
                        )
                    observations.extend(self.airnow_current(lat, lon))
                elif source == "purpleair":
                    if not self._api_key("purpleair_api_key"):
                        raise AirError(
                            "PurpleAir API key not configured (set purpleair_api_key in plugin settings).",
                            reason="missing_key",
                        )
                    observations.extend(
                        self.purpleair_current(lat, lon, radius_km=radius_km)
                    )
                succeeded.append(source)
            except AirError as exc:
                errors.append({"source": source, "error": str(exc)})
                last_exc = exc
        if not succeeded:
            if len(selected) == 1 and last_exc is not None:
                raise last_exc
            detail = (
                "; ".join(f"{err['source']}: {err['error']}" for err in errors)
                or "no sources selected"
            )
            raise AirError(f"air current failed: {detail}", reason="upstream")
        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "count": len(observations),
            "observations": observations,
            "sources": succeeded,
            "errors": errors,
            "skipped": skipped,
            "query": {
                "lat": lat,
                "lon": lon,
                "sources": selected,
                "radius_km": radius_km
                if radius_km is not None
                else self._float_setting("purpleair_radius_km", 10.0, 1.0, 100.0),
            },
            "note": (
                "Open-Meteo is keyless; AirNow and PurpleAir require their own API keys. "
                "Missing optional keys are listed in `skipped` when sources is omitted. "
                "AirNow `us_aqi` is the maximum AQI among reported parameters for an area. "
                "PurpleAir reports raw sensor PM2.5, not a regulatory AQI. Informational only."
            ),
        }

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "plugin": "air-watch",
            "version": "0.1.0",
            "sources": {
                "open-meteo": {
                    "configured": True,
                    "requires_key": False,
                    "setting": None,
                    "endpoint": OPEN_METEO_BASE,
                },
                "airnow": {
                    "configured": bool(self._api_key("airnow_api_key")),
                    "requires_key": True,
                    "setting": "airnow_api_key",
                    "endpoint": AIRNOW_BASE,
                },
                "purpleair": {
                    "configured": bool(self._api_key("purpleair_api_key")),
                    "requires_key": True,
                    "setting": "purpleair_api_key",
                    "endpoint": PURPLEAIR_BASE,
                },
            },
            "settings": {
                "request_timeout_seconds": self._int_setting(
                    "request_timeout_seconds", 15, 1, 120
                ),
                "purpleair_radius_km": self._float_setting(
                    "purpleair_radius_km", 10.0, 1.0, 100.0
                ),
                "max_results": self._max_results(),
            },
            "notes": [
                "Open-Meteo works without any key; AirNow and PurpleAir are optional and "
                "degrade gracefully when their keys are missing.",
                "No files, cache, telemetry or background polling; each call fetches live.",
                "Air quality feeds are informational, not medical or emergency advice.",
            ],
        }
