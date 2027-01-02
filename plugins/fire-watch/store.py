"""Active wildfire, smoke and satellite-hotspot feeds for the fire-watch plugin.

Keyless official sources verified live on 2027-01-02:

- NIFC WFIGS current incident locations (ArcGIS REST, layer 0 "Incidents",
  point geometry, 97 fields):
  https://services3.arcgis.com/T4QMspbfLg3qTGWY/arcgis/rest/services/WFIGS_Incident_Locations_Current/FeatureServer/0/query
  ``where=IncidentTypeCategory='WF'`` returned 110 active-wildfire rows of 513
  current rows (403 prescribed RX excluded); ``f=json`` with
  ``returnGeometry=false`` and attribute fields works without a token. The
  older service name ``Current_WildlandFire_Perimeters`` now answers HTTP 200
  with an embedded ``{"error":{"code":499,"message":"Token Required"}}``; the
  verified current services are ``WFIGS_Incident_Locations_Current`` and
  ``WFIGS_Interagency_Perimeters_Current`` (15 current perimeter polygons on
  the check date; not queried by this plugin). Incident attributes used:
  IncidentName, IncidentTypeCategory, IncidentSize (acres), PercentContained,
  FireDiscoveryDateTime, ModifiedOnDateTime_dt, FireOutDateTime,
  ContainmentDateTime, InitialLatitude, InitialLongitude, POOState, POOCounty,
  IrwinID, UniqueFireIdentifier.

- BC Wildfire Service "BC Wildfire Fire Locations - Current"
  (PROT_CURRENT_FIRE_PNTS_SP) through DataBC WFS, verified HTTP 200
  application/json:
  https://openmaps.gov.bc.ca/geo/pub/WHSE_LAND_AND_NATURAL_RESOURCE.PROT_CURRENT_FIRE_PNTS_SP/ows
  WFS 2.0 with outputFormat=application/json, srsName=EPSG:4326 and
  server-side CQL_FILTER=FIRE_STATUS<>'Out' returned 4 current non-Out fires
  of 1,482 current-season points on the check date. Sizes are hectares
  (CURRENT_SIZE); features carry LATITUDE/LONGITUDE and FIRE_URL.

- NASA FIRMS active fire detections (API v4.3.2 docs verified 2027-01-02):
  https://firms.modaps.eosdis.nasa.gov/api/area/csv/{MAP_KEY}/{SOURCE}/{west,south,east,north}/{DAY_RANGE}
  Sources used: VIIRS_SNPP_NRT and MODIS_NRT; DAY_RANGE 1-5. The key is read
  from the ``firms_map_key`` setting or the ``FIRMS_MAP_KEY`` environment
  variable and is sent only in the URL path to firms.modaps.eosdis.nasa.gov.
  Without or with an invalid key the API answered HTTP 400
  "Invalid MAP_KEY." The country endpoint /api/country/csv/... answered HTTP
  400 "Invalid API call." and the docs mark country "Feature currently not
  available", so only the area bounding-box endpoint is implemented.

- EFFIS was probed (https://maps.effis.emergency.copernicus.eu/effis and
  /effis/rest/services) and exposes a MapServer CGI without a verified simple
  keyless JSON/ArcGIS endpoint; it is link-only and not implemented.

The store accepts an injected ``fetcher(url, headers)`` returning decoded JSON,
text or bytes so tests never touch the network. Production uses stdlib
``urllib`` with a timeout, a descriptive User-Agent and urlencode. No cache,
files, telemetry, subprocesses or extra dependencies are used. The FIRMS key
is never echoed in results, status output or error messages.
"""
from __future__ import annotations

import csv
import io
import json
import math
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from typing import Any, Callable

PLUGIN_NAME = "fire-watch"
PLUGIN_VERSION = "0.1.0"
TOOLSET = "fire-watch"
USER_AGENT = "EvaFireWatch/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
CHECKED_ON = "2027-01-02"

NIFC_ARCGIS = "https://services3.arcgis.com/T4QMspbfLg3qTGWY/arcgis/rest/services"
NIFC_INCIDENTS_LAYER = f"{NIFC_ARCGIS}/WFIGS_Incident_Locations_Current/FeatureServer/0"
NIFC_INCIDENTS_URL = f"{NIFC_INCIDENTS_LAYER}/query"
NIFC_PERIMETERS_LAYER = f"{NIFC_ARCGIS}/WFIGS_Interagency_Perimeters_Current/FeatureServer/0"
NIFC_PERIMETERS_URL = f"{NIFC_PERIMETERS_LAYER}/query"
BC_LAYER_NAME = "WHSE_LAND_AND_NATURAL_RESOURCE.PROT_CURRENT_FIRE_PNTS_SP"
BC_WFS_URL = f"https://openmaps.gov.bc.ca/geo/pub/{BC_LAYER_NAME}/ows"
BC_ALLOWED_HOSTS = frozenset({"wildfiresituation.nrs.gov.bc.ca"})

FIRMS_AREA_BASE = "https://firms.modaps.eosdis.nasa.gov/api/area/csv"
FIRMS_DOCS_URL = "https://firms.modaps.eosdis.nasa.gov/api/area/"
FIRMS_MAP_KEY_URL = "https://firms.modaps.eosdis.nasa.gov/api/map_key/"
FIRMS_SOURCES = ("VIIRS_SNPP_NRT", "MODIS_NRT")
FIRMS_DAY_RANGE_MAX = 5
KEY_SETTING = "firms_map_key"
KEY_ENV = "FIRMS_MAP_KEY"

MAX_BODY_BYTES = 8 * 1024 * 1024
DEFAULT_TIMEOUT_SECONDS = 20
MIN_TIMEOUT_SECONDS = 1
MAX_TIMEOUT_SECONDS = 120
FIRE_ACTIVE_MAX_LIMIT = 50
FIRE_FIRMS_DEFAULT_LIMIT = 100
FIRE_FIRMS_MAX_LIMIT = 200
DEFAULT_RADIUS_KM = 50.0
MIN_RADIUS_KM = 1.0
MAX_RADIUS_KM = 1000.0
EARTH_KM_PER_DEG_LAT = 110.574
EARTH_KM_PER_DEG_LON_EQUATOR = 111.320
ACRE_TO_HA = 0.40468564224
HA_TO_ACRE = 2.471053814671653

NIFC_QUERY_FIELDS = (
    "OBJECTID",
    "IncidentName",
    "IncidentTypeCategory",
    "IncidentSize",
    "PercentContained",
    "FireDiscoveryDateTime",
    "ModifiedOnDateTime_dt",
    "POOState",
    "POOCounty",
    "IrwinID",
    "UniqueFireIdentifier",
    "FireOutDateTime",
    "ContainmentDateTime",
    "InitialLatitude",
    "InitialLongitude",
)
NIFC_WHERE = "IncidentTypeCategory='WF'"
BC_LIMIT = 500
NIFC_LIMIT = 500

DEFAULTS: dict[str, Any] = {
    KEY_SETTING: "",
    "request_timeout_seconds": DEFAULT_TIMEOUT_SECONDS,
}

INCIDENT_NOTE = (
    "Official incident layers list current wildfires; perimeter geometry and "
    "containment can lag or differ from local incident reports. Area units: "
    "NIFC publishes acres (IncidentSize), BC publishes hectares (CURRENT_SIZE); "
    "the other unit is a derived conversion. NIFC `status` is derived from "
    "PercentContained / ContainmentDateTime / FireOutDateTime (status_derived=true); "
    "BC `status` is published FIRE_STATUS."
)
SATELLITE_NOTE = (
    "Satellite detections are thermal hotspots (NASA FIRMS VIIRS/MODIS), not "
    "official fire perimeters, incident names or evacuation information. "
    "False positives are possible (industrial heat, flares, agricultural burns); "
    "confirm with official incident sources. brightness is brightness temperature "
    "in kelvin; confidence is as published (VIIRS L/N/H or MODIS 0-100); frp is "
    "fire radiative power in MW; discovered_at is the UTC acquisition time."
)
CAVEAT_NOTE = (
    "Informational only. For evacuation orders, closures and life-safety "
    "decisions follow local emergency officials and official wildfire agencies."
)

Fetcher = Callable[[str, dict[str, str]], Any]


class FireError(RuntimeError):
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


def _int_or_none(value: Any) -> int | None:
    number = _num(value)
    return int(number) if number is not None and float(number).is_integer() else None


def _parse_iso_epoch(value: Any) -> float | None:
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
    ts = _parse_iso_epoch(value)
    if ts is None:
        return None
    return iso_utc(ts)


def _ms_iso(value: Any) -> str | None:
    """Convert WFIGS epoch milliseconds to ISO UTC."""
    number = _num(value)
    if number is None:
        return None
    try:
        return datetime.fromtimestamp(float(number) / 1000.0, tz=UTC).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
    except (OverflowError, OSError, ValueError):
        return None


def _validated_int(value: Any, name: str, default: int, low: int, high: int) -> int:
    if value is None:
        return default
    if isinstance(value, bool):
        raise FireError(
            f"{name} must be an integer between {low} and {high}", reason="invalid_arguments"
        )
    if isinstance(value, float) and not value.is_integer():
        raise FireError(
            f"{name} must be an integer between {low} and {high}", reason="invalid_arguments"
        )
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise FireError(
            f"{name} must be an integer between {low} and {high}", reason="invalid_arguments"
        ) from exc
    if number < low or number > high:
        raise FireError(
            f"{name} must be between {low} and {high} (got {number})", reason="invalid_arguments"
        )
    return number


def _validated_float(value: Any, name: str, low: float, high: float) -> float:
    if isinstance(value, bool) or value is None:
        raise FireError(
            f"{name} must be a number between {low:g} and {high:g}",
            reason="invalid_arguments",
        )
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise FireError(
            f"{name} must be a number between {low:g} and {high:g}",
            reason="invalid_arguments",
        ) from exc
    if number != number or number < low or number > high:
        raise FireError(
            f"{name} must be between {low:g} and {high:g}", reason="invalid_arguments"
        )
    return number


def _allowed_bc_url(value: Any) -> str | None:
    text = _clean(value)
    if not text:
        return None
    try:
        parts = urllib.parse.urlsplit(text)
    except ValueError:
        return None
    if parts.scheme != "https" or parts.hostname not in BC_ALLOWED_HOSTS:
        return None
    if parts.username or parts.password or parts.port:
        return None
    return text


def _fmt_coord(value: float) -> str:
    number = round(float(value), 5)
    if number == 0:
        number = 0.0
    text = f"{number:.5f}".rstrip("0").rstrip(".")
    return text or "0"


def _bbox_from_radius(lat: float, lon: float, radius_km: float) -> tuple[float, float, float, float]:
    """Approximate the radius as a lat/lon bounding box (clamped at poles/±180)."""
    dlat = radius_km / EARTH_KM_PER_DEG_LAT
    cos_lat = max(math.cos(math.radians(lat)), 0.01)
    dlon = radius_km / (EARTH_KM_PER_DEG_LON_EQUATOR * cos_lat)
    south = max(-90.0, lat - dlat)
    north = min(90.0, lat + dlat)
    west = max(-180.0, lon - dlon)
    east = min(180.0, lon + dlon)
    if west >= east:
        west, east = -180.0, 180.0
    if south >= north:
        south, north = -90.0, 90.0
    return round(west, 5), round(south, 5), round(east, 5), round(north, 5)


def _parse_bbox(bbox: Any) -> tuple[float, float, float, float]:
    if isinstance(bbox, (list, tuple)):
        if len(bbox) != 4:
            raise FireError(
                "bbox must be 'west,south,east,north' (4 numbers)",
                reason="invalid_arguments",
            )
        parts = list(bbox)
    elif isinstance(bbox, str):
        parts = [part.strip() for part in bbox.split(",")]
        if len(parts) != 4 or any(not part for part in parts):
            raise FireError(
                "bbox must be 'west,south,east,north' (4 comma-separated numbers)",
                reason="invalid_arguments",
            )
    else:
        raise FireError(
            "bbox must be 'west,south,east,north'", reason="invalid_arguments"
        )
    values: list[float] = []
    for part in parts:
        if isinstance(part, bool):
            raise FireError("bbox values must be numbers", reason="invalid_arguments")
        try:
            values.append(float(part))
        except (TypeError, ValueError) as exc:
            raise FireError(
                "bbox values must be numbers", reason="invalid_arguments"
            ) from exc
    west, south, east, north = values
    if any(not math.isfinite(value) for value in values):
        raise FireError("bbox values must be finite numbers", reason="invalid_arguments")
    if not (-180.0 <= west < east <= 180.0):
        raise FireError(
            "bbox must satisfy -180 <= west < east <= 180 (antimeridian-crossing boxes are not supported)",
            reason="invalid_arguments",
        )
    if not (-90.0 <= south < north <= 90.0):
        raise FireError(
            "bbox must satisfy -90 <= south < north <= 90", reason="invalid_arguments"
        )
    return west, south, east, north


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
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


def _fire_sort_key(record: dict[str, Any]) -> tuple[Any, ...]:
    ts = _parse_iso_epoch(record.get("discovered_at"))
    return (
        0 if ts is not None else 1,
        -(ts or 0.0),
        (record.get("name") or "").lower(),
        record.get("source") or "",
        float(record.get("lat") or 0.0),
        float(record.get("lon") or 0.0),
    )


def _normalize_nifc_feature(
    attrs: dict[str, Any], geometry: Any = None
) -> dict[str, Any] | None:
    category = _clean(attrs.get("IncidentTypeCategory"))
    if category and category.upper() != "WF":
        return None
    lat = _num(attrs.get("InitialLatitude"))
    lon = _num(attrs.get("InitialLongitude"))
    if (lat is None or lon is None) and isinstance(geometry, dict):
        # Query uses returnGeometry=true&outSR=4326: ArcGIS point geometry is
        # {"x": lon, "y": lat}; GeoJSON-style {"coordinates": [lon, lat]} is
        # handled too.
        gx = _num(geometry.get("x"))
        gy = _num(geometry.get("y"))
        if gx is None or gy is None:
            coords = geometry.get("coordinates")
            if isinstance(coords, (list, tuple)) and len(coords) >= 2:
                gx = _num(coords[0])
                gy = _num(coords[1])
        if gx is not None and gy is not None:
            lon, lat = gx, gy
    if lat is None or lon is None:
        return None
    if not (-90.0 <= float(lat) <= 90.0 and -180.0 <= float(lon) <= 180.0):
        return None
    acres = _num(attrs.get("IncidentSize"))
    if acres is not None and float(acres) < 0:
        acres = None
    area_ha = round(float(acres) * ACRE_TO_HA, 2) if acres is not None else None
    percent = _num(attrs.get("PercentContained"))
    if percent is not None and not (0.0 <= float(percent) <= 100.0):
        percent = None
    discovered = _ms_iso(attrs.get("FireDiscoveryDateTime"))
    updated = _ms_iso(attrs.get("ModifiedOnDateTime_dt"))
    fired_out = _ms_iso(attrs.get("FireOutDateTime"))
    containment_dt = _ms_iso(attrs.get("ContainmentDateTime"))
    if fired_out:
        status = "out"
    elif containment_dt or (percent is not None and float(percent) >= 100.0):
        status = "contained"
    else:
        status = "active"
    identifier = (
        _clean(attrs.get("UniqueFireIdentifier"))
        or _clean(attrs.get("IrwinID"))
        or _clean(attrs.get("OBJECTID"))
    )
    name = (
        _clean(attrs.get("IncidentName"))
        or identifier
        or "Unnamed incident"
    )
    return {
        "source": "nifc",
        "kind": "incident",
        "id": identifier,
        "name": name,
        "lat": round(float(lat), 6),
        "lon": round(float(lon), 6),
        "brightness": None,
        "confidence": None,
        "frp": None,
        "area_acres": acres,
        "area_ha": area_ha,
        "containment_percent": percent,
        "status": status,
        "status_derived": True,
        "discovered_at": discovered,
        "updated_at": updated,
        "url": None,
        "incident_type": category or "WF",
        "state": _clean(attrs.get("POOState")),
        "county": _clean(attrs.get("POOCounty")),
    }


def _normalize_bc_feature(feature: dict[str, Any]) -> dict[str, Any] | None:
    props = feature.get("properties")
    if not isinstance(props, dict):
        return None
    status = _clean(props.get("FIRE_STATUS"))
    if status and status.lower() == "out":
        return None
    lat = _num(props.get("LATITUDE"))
    lon = _num(props.get("LONGITUDE"))
    if lat is None or lon is None:
        geometry = feature.get("geometry")
        coords = geometry.get("coordinates") if isinstance(geometry, dict) else None
        if isinstance(coords, (list, tuple)) and len(coords) >= 2:
            lon = _num(coords[0])
            lat = _num(coords[1])
    if lat is None or lon is None:
        return None
    if not (-90.0 <= float(lat) <= 90.0 and -180.0 <= float(lon) <= 180.0):
        return None
    size_ha = _num(props.get("CURRENT_SIZE"))
    if size_ha is not None and float(size_ha) < 0:
        size_ha = None
    area_acres = round(float(size_ha) * HA_TO_ACRE, 2) if size_ha is not None else None
    identifier = _clean(props.get("FIRE_NUMBER")) or _clean(props.get("OBJECTID"))
    name = _clean(props.get("INCIDENT_NAME")) or identifier or "Unnamed fire"
    discovery = _iso_z(props.get("IGNITION_DATE"))
    fire_of_note = str(props.get("FIRE_OF_NOTE_IND") or "").strip().upper() == "Y"
    return {
        "source": "bc",
        "kind": "incident",
        "id": identifier,
        "name": name,
        "lat": round(float(lat), 6),
        "lon": round(float(lon), 6),
        "brightness": None,
        "confidence": None,
        "frp": None,
        "area_ha": size_ha,
        "area_acres": area_acres,
        "containment_percent": None,
        "status": status or "unknown",
        "status_derived": False,
        "discovered_at": discovery,
        "updated_at": None,
        "url": _allowed_bc_url(props.get("FIRE_URL")),
        "incident_type": _clean(props.get("FIRE_TYPE")),
        "cause": _clean(props.get("FIRE_CAUSE")),
        "response_type": _clean(props.get("RESPONSE_TYPE_DESC")),
        "fire_of_note": fire_of_note,
        "description": _clean(props.get("GEOGRAPHIC_DESCRIPTION")),
    }


def _firms_timestamp(acq_date: Any, acq_time: Any) -> str | None:
    date_text = _clean(acq_date)
    if not date_text:
        return None
    try:
        day = datetime.strptime(date_text, "%Y-%m-%d")
    except ValueError:
        return None
    hour = 0
    minute = 0
    time_text = _clean(acq_time)
    if time_text:
        digits = time_text.split(".")[0].strip()
        if digits.isdigit():
            digits = digits.zfill(4)
            if len(digits) == 4:
                hour = int(digits[:2])
                minute = int(digits[2:])
            elif len(digits) == 3:
                hour = int(digits[:1])
                minute = int(digits[1:])
            else:
                hour = 99
    if hour > 23 or minute > 59:
        return None
    return day.replace(hour=hour, minute=minute, tzinfo=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _normalize_firms_row(row: dict[str, Any], dataset: str) -> dict[str, Any] | None:
    lat = _num(row.get("latitude"))
    lon = _num(row.get("longitude"))
    if lat is None or lon is None:
        return None
    if not (-90.0 <= float(lat) <= 90.0 and -180.0 <= float(lon) <= 180.0):
        return None
    brightness = _num(row.get("bright_ti4"))
    if brightness is None:
        brightness = _num(row.get("brightness"))
    confidence_raw = _clean(row.get("confidence"))
    confidence: Any = None
    if confidence_raw is not None:
        numeric = _num(confidence_raw)
        confidence = numeric if numeric is not None else confidence_raw.upper()
    detected_at = _firms_timestamp(row.get("acq_date"), row.get("acq_time"))
    return {
        "source": "nasa",
        "kind": "satellite_detection",
        "id": None,
        "name": None,
        "lat": round(float(lat), 6),
        "lon": round(float(lon), 6),
        "brightness": brightness,
        "confidence": confidence,
        "frp": _num(row.get("frp")),
        "area_acres": None,
        "area_ha": None,
        "containment_percent": None,
        "status": None,
        "status_derived": False,
        "discovered_at": detected_at,
        "updated_at": None,
        "url": None,
        "dataset": dataset,
        "satellite": _clean(row.get("satellite")),
        "instrument": _clean(row.get("instrument")),
        "daynight": _clean(row.get("daynight")),
    }


class FireStore:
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
        return self._settings.get(key, DEFAULTS.get(key))

    def _int_setting(self, key: str, default: int, low: int, high: int) -> int:
        value = _int_or_none(self._setting(key))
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

    def _api_key_info(self) -> tuple[str, str]:
        """Return ``(key, source)`` without ever exposing the key in output."""
        setting = str(self._setting(KEY_SETTING) or "").strip()
        if setting:
            return setting, "settings"
        try:
            env = str(os.environ.get(KEY_ENV) or "").strip()
        except Exception:
            env = ""
        if env:
            return env, "env"
        return "", "none"

    def _require_key(self) -> str:
        key, _source = self._api_key_info()
        if not key:
            raise FireError(
                "NASA FIRMS MAP_KEY not configured (set "
                f"{KEY_SETTING} in plugin settings or {KEY_ENV}; free key: "
                f"{FIRMS_MAP_KEY_URL}).",
                reason="missing_key",
            )
        return key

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
            except FireError:
                raise
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise FireError(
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
                raise FireError(f"{source}: response too large", reason="too_large")
            return body
        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=self._timeout()) as response:
                body = response.read(limit + 1)
                if len(body) > limit:
                    raise FireError(f"{source}: response too large", reason="too_large")
                return body
        except FireError:
            raise
        except urllib.error.HTTPError as exc:
            raise FireError(f"{source}: HTTP {int(exc.code)}", reason="http") from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise FireError(
                f"{source}: network error ({type(exc).__name__})", reason="network"
            ) from exc

    def _fetch_json(self, source: str, url: str, *, accept: str = "application/json") -> Any:
        body = self._request(source, url, accept=accept)
        try:
            return json.loads(body.decode("utf-8", "replace"))
        except (ValueError, TypeError) as exc:
            raise FireError(
                f"{source}: response was not valid JSON", reason="bad_upstream_response"
            ) from exc

    # -- location / bbox helpers ---------------------------------------------

    def _resolve_location(
        self, lat: Any, lon: Any, radius_km: Any
    ) -> dict[str, Any] | None:
        if lat is None and lon is None:
            if radius_km is not None:
                raise FireError(
                    "radius_km requires lat and lon", reason="invalid_arguments"
                )
            return None
        if lat is None or lon is None:
            raise FireError("provide both lat and lon", reason="invalid_arguments")
        lat_value = _validated_float(lat, "lat", -90.0, 90.0)
        lon_value = _validated_float(lon, "lon", -180.0, 180.0)
        radius = (
            _validated_float(radius_km, "radius_km", MIN_RADIUS_KM, MAX_RADIUS_KM)
            if radius_km is not None
            else DEFAULT_RADIUS_KM
        )
        bbox = _bbox_from_radius(lat_value, lon_value, radius)
        return {
            "lat": lat_value,
            "lon": lon_value,
            "radius_km": radius,
            "bbox": [bbox[0], bbox[1], bbox[2], bbox[3]],
        }

    def _resolve_bbox(
        self, bbox: Any, lat: Any, lon: Any, radius_km: Any
    ) -> tuple[float, float, float, float]:
        if bbox is not None:
            if lat is not None or lon is not None or radius_km is not None:
                raise FireError(
                    "provide either bbox or lat/lon/radius_km, not both",
                    reason="invalid_arguments",
                )
            return _parse_bbox(bbox)
        if lat is None and lon is None:
            raise FireError(
                "provide bbox 'west,south,east,north' or lat and lon (with optional radius_km)",
                reason="invalid_arguments",
            )
        if lat is None or lon is None:
            raise FireError("provide both lat and lon", reason="invalid_arguments")
        lat_value = _validated_float(lat, "lat", -90.0, 90.0)
        lon_value = _validated_float(lon, "lon", -180.0, 180.0)
        radius = (
            _validated_float(radius_km, "radius_km", MIN_RADIUS_KM, MAX_RADIUS_KM)
            if radius_km is not None
            else DEFAULT_RADIUS_KM
        )
        return _bbox_from_radius(lat_value, lon_value, radius)

    # -- source readers -------------------------------------------------------

    def _nifc_records(self) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        params = {
            "where": NIFC_WHERE,
            "outFields": ",".join(NIFC_QUERY_FIELDS),
            "returnGeometry": "true",
            "outSR": "4326",
            "orderByFields": "ModifiedOnDateTime_dt DESC",
            "resultRecordCount": str(NIFC_LIMIT),
            "f": "json",
        }
        url = f"{NIFC_INCIDENTS_URL}?{urllib.parse.urlencode(params)}"
        payload = self._fetch_json("nifc", url)
        if not isinstance(payload, dict):
            raise FireError("nifc: unexpected response format", reason="bad_upstream_response")
        if isinstance(payload.get("error"), dict):
            error = payload["error"]
            raise FireError(
                f"nifc: ArcGIS error {error.get('code', '?')} {error.get('message', 'unknown')}",
                reason="bad_upstream_response",
            )
        features = payload.get("features")
        if not isinstance(features, list):
            raise FireError("nifc: unexpected response format", reason="bad_upstream_response")
        records: list[dict[str, Any]] = []
        skipped = 0
        geometry_fallback = 0
        for feature in features:
            attrs = feature.get("attributes") if isinstance(feature, dict) else None
            if not isinstance(attrs, dict):
                skipped += 1
                continue
            geometry = feature.get("geometry") if isinstance(feature, dict) else None
            normalized = _normalize_nifc_feature(attrs, geometry)
            if normalized is None:
                skipped += 1
                continue
            if (
                _num(attrs.get("InitialLatitude")) is None
                or _num(attrs.get("InitialLongitude")) is None
            ):
                geometry_fallback += 1
            records.append(normalized)
        meta = {
            "endpoint": NIFC_INCIDENTS_URL,
            "layer": NIFC_INCIDENTS_LAYER,
            "where": NIFC_WHERE,
            "received": len(features),
            "skipped": skipped,
            "truncated": bool(payload.get("exceededTransferLimit")),
            "result_record_count": NIFC_LIMIT,
            "geometry_fallback": geometry_fallback,
        }
        return records, meta

    def _bc_records(self) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        params = {
            "service": "WFS",
            "version": "2.0.0",
            "request": "GetFeature",
            "typeNames": BC_LAYER_NAME,
            "outputFormat": "application/json",
            "srsName": "EPSG:4326",
            "CQL_FILTER": "FIRE_STATUS<>'Out'",
            "count": str(BC_LIMIT),
        }
        url = f"{BC_WFS_URL}?{urllib.parse.urlencode(params)}"
        payload = self._fetch_json("bc", url)
        if not isinstance(payload, dict) or not isinstance(payload.get("features"), list):
            raise FireError("bc: unexpected response format", reason="bad_upstream_response")
        features = payload["features"]
        records: list[dict[str, Any]] = []
        skipped = 0
        for feature in features:
            if not isinstance(feature, dict):
                skipped += 1
                continue
            normalized = _normalize_bc_feature(feature)
            if normalized is None:
                skipped += 1
                continue
            records.append(normalized)
        matched = _int_or_none(payload.get("numberMatched"))
        returned = _int_or_none(payload.get("numberReturned"))
        truncated = bool(
            (matched is not None and matched > len(features))
            or len(features) >= BC_LIMIT
        )
        meta = {
            "endpoint": BC_WFS_URL,
            "layer": BC_LAYER_NAME,
            "cql_filter": "FIRE_STATUS<>'Out'",
            "received": len(features),
            "number_matched": matched,
            "number_returned": returned,
            "skipped": skipped,
            "truncated": truncated,
            "count_cap": BC_LIMIT,
        }
        return records, meta

    def _firms_query(
        self, dataset: str, bbox: tuple[float, float, float, float], days: int
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        key, key_source = self._api_key_info()
        if not key:
            raise FireError(
                "NASA FIRMS MAP_KEY not configured (set "
                f"{KEY_SETTING} in plugin settings or {KEY_ENV}; free key: "
                f"{FIRMS_MAP_KEY_URL}).",
                reason="missing_key",
            )
        west, south, east, north = bbox
        bbox_text = ",".join(_fmt_coord(value) for value in (west, south, east, north))
        safe_key = urllib.parse.quote(key, safe="")
        url = f"{FIRMS_AREA_BASE}/{safe_key}/{dataset}/{bbox_text}/{days}"
        try:
            body = self._request(
                "nasa-firms",
                url,
                accept="text/csv, text/plain;q=0.9, */*;q=0.1",
            )
        except FireError as exc:
            if exc.reason == "http" and "HTTP 400" in str(exc):
                raise FireError(
                    "NASA FIRMS rejected the request (HTTP 400); check MAP_KEY, "
                    "dataset, bbox and day range.",
                    reason="invalid_key",
                ) from exc
            raise
        text = body.decode("utf-8", "replace").lstrip("\ufeff").strip()
        raw_rows: list[dict[str, Any]] = []
        if text:
            first_line = text.splitlines()[0].strip().lower()
            if (
                "invalid map_key" in first_line
                or first_line.startswith("invalid")
                or first_line.startswith("error")
            ):
                raise FireError(
                    "NASA FIRMS rejected MAP_KEY (check firms_map_key / FIRMS_MAP_KEY).",
                    reason="invalid_key",
                )
            reader = csv.DictReader(io.StringIO(text))
            fieldnames = [(name or "").strip().lower() for name in (reader.fieldnames or [])]
            if (
                "latitude" not in fieldnames
                or "longitude" not in fieldnames
                or "acq_date" not in fieldnames
            ):
                raise FireError(
                    "nasa-firms: unexpected response format",
                    reason="bad_upstream_response",
                )
            for row in reader:
                lower_row = {
                    (key_name or "").strip().lower(): value
                    for key_name, value in row.items()
                    if key_name is not None
                }
                raw_rows.append(lower_row)
        records: list[dict[str, Any]] = []
        skipped = 0
        for row in raw_rows:
            normalized = _normalize_firms_row(row, dataset)
            if normalized is None:
                skipped += 1
                continue
            records.append(normalized)
        meta = {
            "dataset": dataset,
            "bbox": [west, south, east, north],
            "days": days,
            "rows": len(raw_rows),
            "skipped": skipped,
            "key_source": key_source,
        }
        return records, meta

    # -- public operations ----------------------------------------------------

    def status(self) -> dict[str, Any]:
        key, key_source = self._api_key_info()
        return {
            "ok": True,
            "plugin": PLUGIN_NAME,
            "version": PLUGIN_VERSION,
            "checked_on": CHECKED_ON,
            "fetched_at": iso_utc(self._now()),
            "sources": {
                "nifc": {
                    "name": "NIFC WFIGS current wildfire incident locations",
                    "configured": True,
                    "requires_key": False,
                    "setting": None,
                    "endpoint": NIFC_INCIDENTS_URL,
                    "verified_on": CHECKED_ON,
                    "last_check": (
                        "HTTP 200 ArcGIS layer 0 'Incidents' (points, 97 fields); "
                        "where=IncidentTypeCategory='WF' returned 110 wildfire rows of "
                        "513 current rows (403 RX prescribed fires excluded). 78 of the "
                        "110 WF rows had null InitialLatitude/Longitude but valid point "
                        "geometry, so the query uses returnGeometry=true&outSR=4326 and "
                        "falls back to geometry {x: lon, y: lat} (all 110 normalized on "
                        "2027-01-02). WFIGS_Interagency_Perimeters_Current layer 0 "
                        "(polygons) is public with 15 current perimeters; older "
                        "Current_WildlandFire_* service names answer HTTP 200 with "
                        "embedded code 499 Token Required."
                    ),
                    "notes": [
                        "Only IncidentTypeCategory='WF' is queried; prescribed RX burns are excluded.",
                        "Coordinates come from InitialLatitude/InitialLongitude, falling back to point geometry (outSR=4326) when those attributes are null.",
                        "IncidentSize is acres; area_ha is derived (x0.40468564224).",
                        "status is derived from PercentContained / ContainmentDateTime / FireOutDateTime; the layer has no status column.",
                        "Current list includes year-round and not-yet-declared-out incidents; check discovered_at/updated_at.",
                    ],
                },
                "bc": {
                    "name": "BC Wildfire Service current fire locations (DataBC WFS)",
                    "configured": True,
                    "requires_key": False,
                    "setting": None,
                    "endpoint": BC_WFS_URL,
                    "verified_on": CHECKED_ON,
                    "last_check": (
                        "HTTP 200 application/json WFS 2.0 GetFeature with "
                        "outputFormat=application/json, srsName=EPSG:4326 and "
                        "CQL_FILTER=FIRE_STATUS<>'Out' returned 4 current non-Out fires "
                        "(all 'Under Control') of 1,482 current-season points."
                    ),
                    "notes": [
                        "CQL_FILTER=FIRE_STATUS<>'Out' is applied server-side and 'Out' rows are also skipped client-side.",
                        "CURRENT_SIZE is hectares; area_acres is derived (x2.471053814671653).",
                        "status is the published FIRE_STATUS (e.g. Active, Being Held, Under Control, Contained).",
                        "FIRE_URL is kept only for https://wildfiresituation.nrs.gov.bc.ca; the layer has no percent containment.",
                        "Returned features are capped at 500 per call; truncated is reported when capped.",
                    ],
                },
                "nasa": {
                    "name": "NASA FIRMS active fire detections (VIIRS/MODIS NRT)",
                    "configured": bool(key),
                    "key_source": key_source,
                    "requires_key": True,
                    "setting": KEY_SETTING,
                    "env": KEY_ENV,
                    "endpoint": (
                        "https://firms.modaps.eosdis.nasa.gov/api/area/csv/"
                        "{MAP_KEY}/{SOURCE}/{west,south,east,north}/{day_range}"
                    ),
                    "docs_url": FIRMS_DOCS_URL,
                    "key_url": FIRMS_MAP_KEY_URL,
                    "verified_on": CHECKED_ON,
                    "last_check": (
                        "API v4.3.2 docs verified 2027-01-02: area CSV path is "
                        "/api/area/csv/[MAP_KEY]/[SOURCE]/[west,south,east,north]/[DAY_RANGE] "
                        "(DAY_RANGE 1-5); sources include VIIRS_SNPP_NRT and MODIS_NRT. "
                        "Without/invalid key the API returned HTTP 400 'Invalid MAP_KEY.'; "
                        "mapkey_status with an invalid key returned HTTP 403. Authenticated "
                        "CSV rows were not live-probed without a key; columns follow the "
                        "published VIIRS/MODIS attribute tables."
                    ),
                    "notes": [
                        "The MAP_KEY is sent only in the URL path to firms.modaps.eosdis.nasa.gov and is redacted from all output and errors.",
                        f"The country endpoint /api/country/csv/... returned HTTP 400 'Invalid API call.' and docs mark country 'Feature currently not available'; only the area bbox endpoint is implemented.",
                        "FIRMS detections are satellite hotspots, not official fire perimeters.",
                        "Response body is capped at 8 MiB; narrow the bbox or lower days if too_large is returned.",
                    ],
                },
            },
            "limits": {
                "fire_active_limit_min": 1,
                "fire_active_limit_max": FIRE_ACTIVE_MAX_LIMIT,
                "fire_firms_days_min": 1,
                "fire_firms_days_max": FIRMS_DAY_RANGE_MAX,
                "fire_firms_limit_min": 1,
                "fire_firms_limit_max": FIRE_FIRMS_MAX_LIMIT,
                "fire_firms_default_limit": FIRE_FIRMS_DEFAULT_LIMIT,
                "radius_km_min": MIN_RADIUS_KM,
                "radius_km_max": MAX_RADIUS_KM,
                "radius_km_default": DEFAULT_RADIUS_KM,
                "nifc_result_record_count": NIFC_LIMIT,
                "bc_count_cap": BC_LIMIT,
                "max_body_bytes": MAX_BODY_BYTES,
            },
            "settings": {
                "request_timeout_seconds": self._int_setting(
                    "request_timeout_seconds",
                    DEFAULT_TIMEOUT_SECONDS,
                    MIN_TIMEOUT_SECONDS,
                    MAX_TIMEOUT_SECONDS,
                ),
                "firms_map_key_configured": bool(key),
                "firms_map_key_source": key_source,
            },
            "notes": [
                "NIFC WFIGS and BC Wildfire Service are keyless; NASA FIRMS needs a free MAP_KEY.",
                "Satellite detections are not official perimeters; evacuation information only from officials.",
                "EFFIS was probed and exposes MapServer CGI only (no verified simple keyless JSON/ArcGIS endpoint); link-only, not implemented.",
                "No cache, files, telemetry, subprocesses or extra dependencies; every call fetches live.",
                CAVEAT_NOTE,
            ],
        }

    def active(
        self,
        *,
        source: Any = "all",
        lat: Any = None,
        lon: Any = None,
        radius_km: Any = None,
        limit: Any = FIRE_ACTIVE_MAX_LIMIT,
    ) -> dict[str, Any]:
        if isinstance(source, str) and source.strip():
            source_name = source.strip().lower()
        else:
            raise FireError(
                "source must be nifc, bc, nasa or all", reason="invalid_arguments"
            )
        if source_name not in ("nifc", "bc", "nasa", "all"):
            raise FireError(
                "source must be nifc, bc, nasa or all", reason="invalid_arguments"
            )
        limit_value = _validated_int(limit, "limit", FIRE_ACTIVE_MAX_LIMIT, 1, FIRE_ACTIVE_MAX_LIMIT)
        location = self._resolve_location(lat, lon, radius_km)
        requested = ["nifc", "bc", "nasa"] if source_name == "all" else [source_name]
        fires: list[dict[str, Any]] = []
        succeeded: list[str] = []
        errors: list[dict[str, str]] = []
        skipped: list[dict[str, str]] = []
        source_meta: dict[str, Any] = {}
        last_exc: FireError | None = None

        for name in requested:
            if name == "nifc":
                try:
                    records, meta = self._nifc_records()
                    fires.extend(records)
                    succeeded.append("nifc")
                    source_meta["nifc"] = meta
                except FireError as exc:
                    errors.append({"source": "nifc", "error": str(exc)})
                    last_exc = exc
            elif name == "bc":
                try:
                    records, meta = self._bc_records()
                    fires.extend(records)
                    succeeded.append("bc")
                    source_meta["bc"] = meta
                except FireError as exc:
                    errors.append({"source": "bc", "error": str(exc)})
                    last_exc = exc
            elif name == "nasa":
                key, _key_source = self._api_key_info()
                if not key:
                    if source_name == "nasa":
                        raise FireError(
                            "NASA FIRMS MAP_KEY not configured (set "
                            f"{KEY_SETTING} in plugin settings or {KEY_ENV}; free key: "
                            f"{FIRMS_MAP_KEY_URL}).",
                            reason="missing_key",
                        )
                    skipped.append(
                        {
                            "source": "nasa",
                            "reason": "missing_key",
                            "error": "firms_map_key / FIRMS_MAP_KEY not configured",
                        }
                    )
                    continue
                if location is None:
                    if source_name == "nasa":
                        raise FireError(
                            "fire_active with source=nasa needs lat and lon (optional "
                            "radius_km) to build a FIRMS bounding box; use fire_firms "
                            "for an explicit bbox",
                            reason="invalid_arguments",
                        )
                    skipped.append(
                        {
                            "source": "nasa",
                            "reason": "location_required",
                            "error": "provide lat/lon/radius_km or use fire_firms",
                        }
                    )
                    continue
                try:
                    records, meta = self._firms_query(
                        "VIIRS_SNPP_NRT",
                        (
                            float(location["bbox"][0]),
                            float(location["bbox"][1]),
                            float(location["bbox"][2]),
                            float(location["bbox"][3]),
                        ),
                        1,
                    )
                    fires.extend(records)
                    succeeded.append("nasa")
                    source_meta["nasa"] = meta
                except FireError as exc:
                    if source_name == "nasa":
                        raise
                    errors.append({"source": "nasa", "error": str(exc)})
                    last_exc = exc

        if not succeeded:
            if len(requested) == 1 and last_exc is not None:
                raise last_exc
            detail = "; ".join(
                f"{item['source']}: {item['error']}" for item in errors
            ) or "no sources available"
            raise FireError(f"fire active failed: {detail}", reason="upstream")

        if location is not None:
            fires = [
                record
                for record in fires
                if _haversine_km(
                    float(location["lat"]),
                    float(location["lon"]),
                    float(record["lat"]),
                    float(record["lon"]),
                )
                <= float(location["radius_km"]) + 1e-9
            ]
        total_before_limit = len(fires)
        fires.sort(key=_fire_sort_key)
        selected = fires[:limit_value]
        by_source: dict[str, int] = {}
        for record in selected:
            key_name = str(record.get("source") or "unknown")
            by_source[key_name] = by_source.get(key_name, 0) + 1
        query = {
            "source": source_name,
            "limit": limit_value,
            "lat": location["lat"] if location else None,
            "lon": location["lon"] if location else None,
            "radius_km": location["radius_km"] if location else None,
            "bbox": location["bbox"] if location else None,
        }
        return {
            "ok": True,
            "fetched_at": iso_utc(self._now()),
            "source": source_name,
            "sources_requested": requested,
            "sources_succeeded": succeeded,
            "count": len(selected),
            "total_before_limit": total_before_limit,
            "by_source": by_source,
            "fires": selected,
            "errors": errors,
            "skipped": skipped,
            "source_meta": source_meta,
            "query": query,
            "attribution": "NIFC WFIGS; BC Wildfire Service (DataBC); NASA FIRMS",
            "note": INCIDENT_NOTE + " " + SATELLITE_NOTE + " " + CAVEAT_NOTE,
        }

    def firms(
        self,
        *,
        dataset: Any = "VIIRS_SNPP_NRT",
        bbox: Any = None,
        lat: Any = None,
        lon: Any = None,
        radius_km: Any = None,
        days: Any = 1,
        limit: Any = FIRE_FIRMS_DEFAULT_LIMIT,
    ) -> dict[str, Any]:
        if not isinstance(dataset, str) or dataset not in FIRMS_SOURCES:
            raise FireError(
                f"dataset must be one of: {', '.join(FIRMS_SOURCES)}",
                reason="invalid_arguments",
            )
        days_value = _validated_int(days, "days", 1, 1, FIRMS_DAY_RANGE_MAX)
        limit_value = _validated_int(
            limit, "limit", FIRE_FIRMS_DEFAULT_LIMIT, 1, FIRE_FIRMS_MAX_LIMIT
        )
        bbox_value = self._resolve_bbox(bbox, lat, lon, radius_km)
        records, meta = self._firms_query(dataset, bbox_value, days_value)
        records.sort(key=_fire_sort_key)
        total = len(records)
        selected = records[:limit_value]
        return {
            "ok": True,
            "fetched_at": iso_utc(self._now()),
            "source": "nasa",
            "dataset": dataset,
            "count": len(selected),
            "total_detections": total,
            "limit": limit_value,
            "truncated": total > len(selected),
            "detections": selected,
            "query": {
                "bbox": [bbox_value[0], bbox_value[1], bbox_value[2], bbox_value[3]],
                "days": days_value,
                "dataset": dataset,
            },
            "source_meta": meta,
            "source_url": FIRMS_DOCS_URL,
            "attribution": "NASA FIRMS (MODIS/VIIRS active fire detections)",
            "note": SATELLITE_NOTE + " " + CAVEAT_NOTE,
        }
