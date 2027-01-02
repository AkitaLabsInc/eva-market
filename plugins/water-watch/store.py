"""Keyless water levels, streamflow and marine observations for Eva.

Sources (all public HTTPS, no API keys, standard library ``urllib`` only)
------------------------------------------------------------------------
* USGS Water Services NWIS instantaneous values (WaterML JSON), plus the NWIS
  site service (RDB) for site metadata and nearby site lookup.
  ``GET https://waterservices.usgs.gov/nwis/iv/?format=json&sites=<id>
  &parameterCd=00060,00065&siteStatus=all``.
  Codes: ``00060`` discharge ft3/s (cfs), ``00065`` gage height ft, ``00010``
  water temperature degC, ``00300`` dissolved oxygen mg/L, ``63680`` turbidity
  FNU, ``00045`` precipitation in. Values are provisional and may be revised.
* ECCC MSC GeoMet OGC API (Canada):
  ``/collections/hydrometric-realtime/items`` (LEVEL m, DISCHARGE m3/s,
  DATETIME UTC; supports ``STATION_NUMBER`` and ``sortby=-DATETIME``),
  ``/collections/hydrometric-stations/items`` (station metadata, bbox) and
  ``/collections/hydrometric-daily-mean/items`` (historical daily means; used
  only as a fallback and labelled ``data_kind: daily_mean`` because it lags).
* NOAA NDBC realtime2 observations (fixed-width 18-column text file):
  ``https://www.ndbc.noaa.gov/data/realtime2/<station>.txt``. Speeds are m/s in
  the file and converted to knots (x 1.9438444924406); heights are m, periods
  s, pressure hPa, temperatures degC. ``MM`` means missing. Observations are
  not quality-controlled. ``/data/latest_obs/<station>.txt`` was a short
  human-readable summary (not fixed-width) when checked 2027-01-02, so it is
  not parsed here.

Live checks on 2027-01-02
-------------------------
* USGS NWIS iv and site services: HTTP 200, verified shapes and values.
* NDBC realtime2 44025 and 41009: HTTP 200, verified fixed-width table.
* ECCC ``api.weather.gc.ca``: shapes verified from MSC GeoMet documentation and
  endpoint responses (including ``sortby=-DATETIME`` / ``sortby=-DATE``);
  direct HTTPS from this host timed out (TCP connect), so ECCC calls fail with
  an honest ``unreachable`` error here until the network path works.

Safety limits: HTTPS only to an allowlist of four public hosts built from
validated ids/bboxes, 2 MiB response cap, 5-60 s timeout (default 15), at most
15 nearby gauges, at most 15 ECCC detail requests per nearby call, no
subprocesses, no telemetry, no files.
"""
from __future__ import annotations

import errno
import json
import math
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any, Callable

USER_AGENT = "EvaWaterWatch/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
MAX_BODY_BYTES = 2 * 1024 * 1024
DEFAULT_TIMEOUT_SECONDS = 15
MIN_TIMEOUT_SECONDS = 5
MAX_TIMEOUT_SECONDS = 60
DEFAULT_RADIUS_KM = 25.0
MAX_RADIUS_KM = 100.0
DEFAULT_LIMIT = 10
MAX_LIMIT = 15
MAX_ECCC_ENRICH = 15
STATION_LIST_LIMIT = 100
MS_TO_KNOTS = 1.9438444924406

USGS_IV_URL = "https://waterservices.usgs.gov/nwis/iv/"
USGS_SITE_URL = "https://waterservices.usgs.gov/nwis/site/"
ECCC_STATIONS_URL = "https://api.weather.gc.ca/collections/hydrometric-stations/items"
ECCC_REALTIME_URL = "https://api.weather.gc.ca/collections/hydrometric-realtime/items"
ECCC_DAILY_URL = "https://api.weather.gc.ca/collections/hydrometric-daily-mean/items"
NDBC_REALTIME_URL = "https://www.ndbc.noaa.gov/data/realtime2/{station}.txt"
NDBC_LATEST_OBS_URL = "https://www.ndbc.noaa.gov/data/latest_obs/{station}.txt"

CHECKED_ON = "2027-01-02"
DEFAULTS: dict[str, Any] = {"request_timeout_seconds": DEFAULT_TIMEOUT_SECONDS}

USGS_PARAMS: dict[str, dict[str, str]] = {
    "00060": {"name": "discharge", "unit": "ft3/s", "description": "Discharge, cubic feet per second (cfs)"},
    "00065": {"name": "gage_height", "unit": "ft", "description": "Gage height, feet"},
    "00010": {"name": "water_temperature", "unit": "degC", "description": "Temperature, water, degrees Celsius"},
    "00300": {"name": "dissolved_oxygen", "unit": "mg/L", "description": "Dissolved oxygen, mg/L"},
    "63680": {"name": "turbidity", "unit": "FNU", "description": "Turbidity, formazin nephelometric units"},
    "00045": {"name": "precipitation", "unit": "in", "description": "Precipitation, inches"},
}
USGS_PARAM_ALIASES: dict[str, str] = {
    "discharge": "00060",
    "flow": "00060",
    "streamflow": "00060",
    "gage_height": "00065",
    "gageheight": "00065",
    "height": "00065",
    "water_level": "00065",
    "water_temperature": "00010",
    "temperature": "00010",
    "dissolved_oxygen": "00300",
    "turbidity": "63680",
    "precipitation": "00045",
}
CANADA_PARAM_ALIASES: dict[str, str] = {
    "level": "level",
    "water_level": "level",
    "gage_height": "level",
    "height": "level",
    "00065": "level",
    "discharge": "discharge",
    "flow": "discharge",
    "00060": "discharge",
}
ID_PATTERNS = {
    "usgs": re.compile(r"^[0-9A-Za-z]{1,20}$"),
    "canada": re.compile(r"^[0-9A-Z]{2,20}$"),
    "ndbc": re.compile(r"^[A-Z0-9]{5}$"),
}
_PARAM_CODE_RE = re.compile(r"^[0-9]{5}$")
_DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")

Fetcher = Callable[[urllib.request.Request, float], Any]


class WaterError(RuntimeError):
    """An expected failure surfaced to the model as a ToolError or CLI error."""

    def __init__(self, message: str, *, reason: str = "error") -> None:
        super().__init__(message)
        self.reason = reason


# -- small helpers ------------------------------------------------------------


def _as_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("1", "true", "yes", "on"):
            return True
        if text in ("0", "false", "no", "off", ""):
            return False
    return default


def _num(value: Any) -> int | float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text or text in ("MM", "M", "NA", "N/A", "-"):
            return None
        value = text
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(number):
        return None
    return int(number) if number.is_integer() else number


def _clean_text(value: Any, limit: int = 200) -> str | None:
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())
    if not text:
        return None
    return text[:limit]


def _parse_iso_utc(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _net_detail(exc: BaseException) -> str:
    reason: Any = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    if isinstance(reason, (TimeoutError, socket.timeout)):
        return "timed out"
    if isinstance(reason, socket.gaierror):
        return "name could not be resolved"
    if isinstance(reason, ConnectionRefusedError):
        return "connection refused"
    if isinstance(reason, ConnectionResetError):
        return "connection reset"
    if isinstance(reason, OSError):
        code = getattr(reason, "errno", None)
        if code == errno.ECONNREFUSED:
            return "connection refused"
        if code in (errno.EHOSTUNREACH, errno.ENETUNREACH):
            return "host unreachable"
        if code == errno.ETIMEDOUT:
            return "timed out"
        return "network error"
    return "network error"


# -- request validation -------------------------------------------------------


def _param_list(params: Any) -> list[str]:
    if params is None:
        return []
    if isinstance(params, str):
        return [part.strip() for part in params.split(",") if part.strip()]
    if isinstance(params, (list, tuple)):
        out: list[str] = []
        for item in params:
            if not isinstance(item, str):
                raise WaterError("params must be a list of strings or a comma-separated string.", reason="invalid_args")
            out.extend(part.strip() for part in item.split(",") if part.strip())
        return out
    raise WaterError("params must be a list of strings or a comma-separated string.", reason="invalid_args")


def normalize_usgs_params(params: Any) -> list[str]:
    items = _param_list(params)
    if not items:
        return ["00060", "00065"]
    codes: list[str] = []
    for item in items:
        lowered = item.lower()
        if lowered in USGS_PARAM_ALIASES:
            code = USGS_PARAM_ALIASES[lowered]
        elif _PARAM_CODE_RE.fullmatch(item):
            code = item
        else:
            raise WaterError(
                f"Unknown USGS parameter '{item[:20]}'. Use 5-digit parameter codes "
                "(00060 discharge, 00065 gage height) or names such as discharge / gage_height.",
                reason="invalid_args",
            )
        if code not in codes:
            codes.append(code)
    return codes


def normalize_canada_params(params: Any) -> list[str]:
    items = _param_list(params)
    if not items:
        return ["level", "discharge"]
    fields: list[str] = []
    for item in items:
        lowered = item.lower()
        if lowered not in CANADA_PARAM_ALIASES:
            raise WaterError(
                f"Unknown Canada hydrometric field '{item[:20]}'. Use level (water level, m) "
                "or discharge (m3/s).",
                reason="invalid_args",
            )
        field = CANADA_PARAM_ALIASES[lowered]
        if field not in fields:
            fields.append(field)
    return fields


def _require_id(kind: str, value: Any) -> str:
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        raise WaterError(f"{kind} site id must be a string.", reason="invalid_args")
    text = str(value).strip()
    if not text:
        raise WaterError(f"{kind} site id is required.", reason="invalid_args")
    if kind == "canada":
        text = text.upper()
    if kind == "ndbc":
        text = text.upper()
    if not ID_PATTERNS[kind].fullmatch(text):
        if kind == "usgs":
            raise WaterError(
                "USGS site_id must be 1-20 letters/digits (e.g. '01646500').", reason="invalid_args"
            )
        if kind == "canada":
            raise WaterError(
                "Canada station id must be 2-20 letters/digits (e.g. '02GA016').", reason="invalid_args"
            )
        raise WaterError(
            "NDBC station_id must be exactly 5 letters/digits (e.g. '44025').", reason="invalid_args"
        )
    return text


def _require_lat(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise WaterError("lat must be a number between -90 and 90.", reason="invalid_args")
    number = float(value)
    if not math.isfinite(number) or not (-90.0 <= number <= 90.0):
        raise WaterError("lat must be a number between -90 and 90.", reason="invalid_args")
    return number


def _require_lon(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise WaterError("lon must be a number between -180 and 180.", reason="invalid_args")
    number = float(value)
    if not math.isfinite(number) or not (-180.0 <= number <= 180.0):
        raise WaterError("lon must be a number between -180 and 180.", reason="invalid_args")
    return number


def _require_radius(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise WaterError(
            f"radius_km must be a number greater than 0 and at most {int(MAX_RADIUS_KM)}.",
            reason="invalid_args",
        )
    number = float(value)
    if not math.isfinite(number) or number <= 0 or number > MAX_RADIUS_KM:
        raise WaterError(
            f"radius_km must be greater than 0 and at most {int(MAX_RADIUS_KM)}.",
            reason="invalid_args",
        )
    return number


def _require_limit(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not (1 <= value <= MAX_LIMIT):
        raise WaterError(f"limit must be an integer from 1 to {MAX_LIMIT}.", reason="invalid_args")
    return value


def bbox_for(lat: float, lon: float, radius_km: float) -> tuple[float, float, float, float]:
    """Return (min_lon, min_lat, max_lon, max_lat) for a lat/lon radius."""
    lat_delta = radius_km / 111.32
    cos_lat = max(0.01, math.cos(math.radians(lat)))
    lon_delta = radius_km / (111.32 * cos_lat)
    min_lat = max(-90.0, lat - lat_delta)
    max_lat = min(90.0, lat + lat_delta)
    min_lon = max(-180.0, lon - lon_delta)
    max_lon = min(180.0, lon + lon_delta)
    return (min_lon, min_lat, max_lon, max_lat)


def _bbox_param(bbox: tuple[float, float, float, float]) -> str:
    return ",".join(f"{value:.6f}" for value in bbox)


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in km between two WGS84 points."""
    radius = 6371.0088
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return 2 * radius * math.asin(min(1.0, math.sqrt(a)))


# -- parsers ------------------------------------------------------------------


def parse_rdb(text: str) -> list[dict[str, str]]:
    """Parse a USGS RDB (tab-delimited) table into row dicts."""
    if not isinstance(text, str):
        return []
    lines = [line for line in text.splitlines() if line.strip() and not line.startswith("#")]
    if len(lines) < 2:
        return []
    header = [cell.strip() for cell in lines[0].split("\t")]
    rows = lines[1:]
    first_cells = [cell.strip() for cell in rows[0].split("\t") if cell.strip()]
    if first_cells and all(re.fullmatch(r"[0-9]+[A-Za-z]{0,2}", cell) for cell in first_cells):
        # Width-descriptor row such as "5s\t15s\t50s ...".
        rows = rows[1:]
    out: list[dict[str, str]] = []
    for line in rows:
        cells = line.split("\t")
        if len(cells) < len(header):
            cells = cells + [""] * (len(header) - len(cells))
        out.append({key: value.strip() for key, value in zip(header, cells)})
    return out


def _usgs_site_code(source_info: dict[str, Any]) -> str:
    codes = source_info.get("siteCode")
    if isinstance(codes, list) and codes and isinstance(codes[0], dict):
        value = codes[0].get("value")
        if isinstance(value, (str, int)) and not isinstance(value, bool):
            return str(value).strip()
    return ""


def parse_usgs_iv(body: Any) -> dict[str, dict[str, Any]]:
    """Parse a USGS NWIS instantaneous-values JSON payload into per-site records.

    Returns ``{site_id: {name, lat, lon, observed_at, values}}``. Raises
    ``WaterError`` on an unexpected envelope.
    """
    if not isinstance(body, dict):
        raise WaterError("USGS returned an unexpected response envelope.", reason="protocol")
    value = body.get("value")
    if not isinstance(value, dict):
        raise WaterError("USGS response is missing its value object.", reason="protocol")
    series_list = value.get("timeSeries")
    if not isinstance(series_list, list):
        raise WaterError("USGS response is missing its timeSeries list.", reason="protocol")
    sites: dict[str, dict[str, Any]] = {}
    for series in series_list:
        if not isinstance(series, dict):
            continue
        source_info = series.get("sourceInfo") if isinstance(series.get("sourceInfo"), dict) else {}
        site_id = _usgs_site_code(source_info)
        if not site_id:
            continue
        rec = sites.setdefault(
            site_id,
            {"name": None, "lat": None, "lon": None, "params": {}},
        )
        name = _clean_text(source_info.get("siteName"))
        if name and not rec["name"]:
            rec["name"] = name
        geo_container = source_info.get("geoLocation")
        geo = geo_container.get("geogLocation") if isinstance(geo_container, dict) else None
        if isinstance(geo, dict):
            lat = _num(geo.get("latitude"))
            lon = _num(geo.get("longitude"))
            if rec["lat"] is None and lat is not None:
                rec["lat"] = lat
            if rec["lon"] is None and lon is not None:
                rec["lon"] = lon
        variable = series.get("variable") if isinstance(series.get("variable"), dict) else {}
        code = ""
        var_codes = variable.get("variableCode")
        if isinstance(var_codes, list) and var_codes and isinstance(var_codes[0], dict):
            code = str(var_codes[0].get("value") or "").strip()
        spec = USGS_PARAMS.get(code, {})
        parameter = (spec.get("name") or f"param_{code}") if code else "unknown"
        unit_obj = variable.get("unit") if isinstance(variable.get("unit"), dict) else {}
        unit = _clean_text(unit_obj.get("unitCode"), 32) or spec.get("unit") or ""
        best: dict[str, Any] | None = None
        best_dt: str | None = None
        for block in series.get("values") or []:
            if not isinstance(block, dict):
                continue
            items = block.get("value")
            if not isinstance(items, list):
                continue
            for item in items:
                if not isinstance(item, dict):
                    continue
                numeric = _num(item.get("value"))
                if numeric is None:
                    continue
                dt = _parse_iso_utc(item.get("dateTime"))
                if best is None or (dt is not None and (best_dt is None or dt > best_dt)):
                    entry: dict[str, Any] = {"parameter": parameter, "value": numeric, "unit": unit}
                    quals = item.get("qualifiers")
                    if isinstance(quals, list):
                        cleaned = [str(q).strip() for q in quals if isinstance(q, (str, int)) and str(q).strip()]
                        if cleaned:
                            entry["qualifiers"] = cleaned
                    best = entry
                    best_dt = dt
        if best is None:
            continue
        key = code or parameter
        existing = rec["params"].get(key)
        if existing is None or (best_dt is not None and (existing["dt"] is None or best_dt > existing["dt"])):
            rec["params"][key] = {"entry": best, "dt": best_dt}
    out: dict[str, dict[str, Any]] = {}
    for site_id, rec in sites.items():
        entries = list(rec["params"].values())
        observed = [item["dt"] for item in entries if item["dt"]]
        out[site_id] = {
            "name": rec["name"],
            "lat": rec["lat"],
            "lon": rec["lon"],
            "observed_at": max(observed) if observed else None,
            "values": [item["entry"] for item in entries],
        }
    return out


def _features(body: Any, source: str) -> list[dict[str, Any]]:
    if not isinstance(body, dict) or not isinstance(body.get("features"), list):
        raise WaterError(f"{source} returned an unexpected feature collection.", reason="protocol")
    return [feature for feature in body["features"] if isinstance(feature, dict)]


def _feature_lat_lon(feature: dict[str, Any]) -> tuple[float | None, float | None]:
    geometry = feature.get("geometry")
    coords = geometry.get("coordinates") if isinstance(geometry, dict) else None
    if not isinstance(coords, list) or len(coords) < 2:
        return None, None
    lon = _num(coords[0])
    lat = _num(coords[1])
    return lat, lon


def _realized(record: dict[str, Any]) -> dict[str, Any]:
    """Drop optional keys that are None while keeping required keys and values."""
    return {key: value for key, value in record.items() if value is not None}


def parse_ndbc_realtime(text: str, station: str, source_url: str) -> dict[str, Any]:
    """Parse an NDBC realtime2 fixed-width report into the normalized latest obs."""
    if not isinstance(text, str):
        raise WaterError("NOAA NDBC returned an unexpected response.", reason="protocol")
    header: list[str] | None = None
    data_rows: list[list[str]] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            cols = stripped.lstrip("#").strip().split()
            if "YY" in cols and "WDIR" in cols and "WSPD" in cols:
                header = cols
            continue
        data_rows.append(stripped.split())
    if header is None:
        raise WaterError(
            f"NOAA NDBC station {station}: report format not recognised (missing column header).",
            reason="protocol",
        )
    if not data_rows:
        raise WaterError(
            f"NOAA NDBC station {station}: report has no observation rows.", reason="no_data"
        )
    latest = data_rows[0]
    if len(latest) < 6:
        raise WaterError(
            f"NOAA NDBC station {station}: latest report row is malformed.", reason="protocol"
        )
    values = dict(zip(header, latest))
    try:
        yy = int(values["YY"])
        month = int(values["MM"])
        day = int(values["DD"])
        hour = int(values["hh"])
        minute = int(values["mm"])
    except (KeyError, TypeError, ValueError):
        raise WaterError(
            f"NOAA NDBC station {station}: latest report has an invalid timestamp.",
            reason="protocol",
        ) from None
    year = yy if yy >= 1000 else 2000 + yy
    try:
        datetime(year, month, day, hour, minute, tzinfo=timezone.utc)
    except ValueError:
        raise WaterError(
            f"NOAA NDBC station {station}: latest report has an invalid timestamp.",
            reason="protocol",
        ) from None
    time_utc = f"{year:04d}-{month:02d}-{day:02d}T{hour:02d}:{minute:02d}:00Z"

    def numeric(column: str) -> int | float | None:
        return _num(values.get(column))

    out: dict[str, Any] = {"station": station, "time_utc": time_utc}
    wind_dir = numeric("WDIR")
    if wind_dir is not None:
        out["wind_dir_deg"] = wind_dir
    wind_speed = numeric("WSPD")
    if wind_speed is not None:
        out["wind_speed_kt"] = round(float(wind_speed) * MS_TO_KNOTS, 1)
    gust = numeric("GST")
    if gust is not None:
        out["gust_kt"] = round(float(gust) * MS_TO_KNOTS, 1)
    wave_height = numeric("WVHT")
    if wave_height is not None:
        out["wave_height_m"] = wave_height
    period = numeric("DPD")
    if period is not None:
        out["dominant_period_s"] = period
    pressure = numeric("PRES")
    if pressure is not None:
        out["pressure_hpa"] = pressure
    air_temp = numeric("ATMP")
    if air_temp is not None:
        out["air_temp_c"] = air_temp
    water_temp = numeric("WTMP")
    if water_temp is not None:
        out["water_temp_c"] = water_temp
    out["source_url"] = source_url
    if len(out) == 3:  # station, time_utc, source_url only
        out["note"] = f"Latest report from {station} has no measurements (all fields missing)."
    return out


# -- store --------------------------------------------------------------------


class WaterStore:
    """Settings, HTTP transport, source clients and tools for water-watch."""

    def __init__(self, services: Any, *, fetcher: Fetcher | None = None) -> None:
        self._services = services
        self._fetcher = fetcher
        self._settings = self._read_settings()
        self._timeout = float(self._settings["request_timeout_seconds"])

    # -- settings -------------------------------------------------------------

    def _read_settings(self) -> dict[str, Any]:
        out = dict(DEFAULTS)
        settings = getattr(self._services, "settings", None)
        if settings is not None:
            for key, default in DEFAULTS.items():
                try:
                    value = settings.get(key, default)
                except Exception:
                    continue
                if value is not None:
                    out[key] = value
        try:
            timeout = int(out.get("request_timeout_seconds", DEFAULT_TIMEOUT_SECONDS))
        except (TypeError, ValueError):
            timeout = DEFAULT_TIMEOUT_SECONDS
        out["request_timeout_seconds"] = max(MIN_TIMEOUT_SECONDS, min(timeout, MAX_TIMEOUT_SECONDS))
        return out

    # -- status ---------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "checked_on": CHECKED_ON,
            "sources": {
                "usgs": {
                    "name": "USGS Water Services NWIS — instantaneous values",
                    "endpoint": USGS_IV_URL,
                    "site_lookup": USGS_SITE_URL,
                    "auth": "none (public HTTPS, keyless)",
                    "verified": (
                        "live 2027-01-02: HTTP 200 for site 01646500 (00060 25500 ft3/s, "
                        "00065 5.35 ft) and for multi-site queries"
                    ),
                    "notes": [
                        "Values are provisional and may be revised or discontinued.",
                        "NWIS iv uses WaterML JSON with a value.timeSeries list.",
                        "The newer USGS OGC API (api.waterdata.usgs.gov/ogcapi/v0) also "
                        "answered on 2027-01-02; this plugin uses NWIS iv because one "
                        "response carries site name, coordinates and units per parameter.",
                    ],
                },
                "canada": {
                    "name": "ECCC MSC GeoMet OGC API — hydrometric",
                    "realtime": ECCC_REALTIME_URL,
                    "stations": ECCC_STATIONS_URL,
                    "daily_mean": ECCC_DAILY_URL,
                    "auth": "none (public HTTPS, keyless)",
                    "verified": (
                        "shapes verified 2027-01-02 from MSC GeoMet docs and endpoint responses "
                        "(hydrometric-realtime, hydrometric-stations, hydrometric-daily-mean; "
                        "sortby=-DATETIME and sortby=-DATE work); direct HTTPS from this host "
                        "to api.weather.gc.ca timed out on 2027-01-02, so calls return an "
                        "honest unreachable error when the API cannot be reached"
                    ),
                    "notes": [
                        "Real-time fields: LEVEL (m), DISCHARGE (m3/s), DATETIME (UTC).",
                        "Daily mean is historical and can lag substantially; used only as a "
                        "fallback and labelled data_kind=daily_mean with a note.",
                    ],
                },
                "ndbc": {
                    "name": "NOAA NDBC realtime2 observations",
                    "endpoint": NDBC_REALTIME_URL,
                    "latest_obs_summary": NDBC_LATEST_OBS_URL,
                    "auth": "none (public HTTPS, keyless)",
                    "verified": (
                        "live 2027-01-02: HTTP 200 for /data/realtime2/44025.txt and "
                        "41009.txt; fixed-width 18-column table parsed"
                    ),
                    "notes": [
                        "Fixed-width file: WDIR degT, WSPD/GST m/s (converted to knots), "
                        "WVHT m, DPD s, PRES hPa, ATMP/WTMP degC; MM means missing.",
                        "Observations are not quality-controlled.",
                    ],
                },
            },
            "usgs_parameter_codes": {
                code: {"name": spec["name"], "unit": spec["unit"], "description": spec["description"]}
                for code, spec in USGS_PARAMS.items()
            },
            "units": {
                "usgs": {
                    "discharge": "ft3/s (cfs)",
                    "gage_height": "ft",
                    "water_temperature": "degC",
                    "dissolved_oxygen": "mg/L",
                    "turbidity": "FNU",
                    "precipitation": "in",
                },
                "canada": {"water_level": "m", "discharge": "m3/s"},
                "ndbc": {
                    "wind_dir_deg": "degrees true",
                    "wind_speed_kt": "knots (from m/s)",
                    "gust_kt": "knots (from m/s)",
                    "wave_height_m": "m",
                    "dominant_period_s": "s",
                    "pressure_hpa": "hPa",
                    "air_temp_c": "degC",
                    "water_temp_c": "degC",
                },
            },
            "limits": {
                "request_timeout_seconds": self._settings["request_timeout_seconds"],
                "default_radius_km": DEFAULT_RADIUS_KM,
                "max_radius_km": MAX_RADIUS_KM,
                "default_limit": DEFAULT_LIMIT,
                "max_limit": MAX_LIMIT,
                "max_eccc_detail_requests_per_nearby_call": MAX_ECCC_ENRICH,
                "eccc_station_list_limit": STATION_LIST_LIMIT,
                "max_body_bytes": MAX_BODY_BYTES,
            },
            "ndbc_format_note": (
                "https://www.ndbc.noaa.gov/data/latest_obs/<station>.txt returned a short "
                "human-readable summary on 2027-01-02 (not fixed-width); water_marine parses "
                "the fixed-width realtime2 file instead and converts m/s to knots."
            ),
            "caveats": [
                "USGS instantaneous values are provisional and subject to revision.",
                "ECCC real-time hydrometric data may lag; daily means are historical and lag much more.",
                "NDBC observations are not quality-controlled; missing fields (MM) are omitted.",
                "Observed data can be delayed, frozen or missing; check the observation time.",
                "For floods, storm surge, marine warnings and evacuation decisions, official "
                "agency warnings always prevail over these raw observations.",
            ],
        }

    # -- HTTP -----------------------------------------------------------------

    def _http_error(self, source: str, code: int) -> WaterError:
        if code == 404:
            return WaterError(f"{source}: returned HTTP 404 (not found).", reason="not_found")
        if code in (401, 403):
            return WaterError(f"{source}: rejected the request (HTTP {code}).", reason="auth")
        if code == 429:
            return WaterError(f"{source}: rate limited (HTTP 429); try again later.", reason="rate_limited")
        if code in (400, 422):
            return WaterError(f"{source}: rejected the request parameters (HTTP {code}).", reason="bad_request")
        return WaterError(f"{source}: returned HTTP {code}.", reason="http")

    def _get_text(self, source: str, url: str, params: dict[str, Any] | None = None) -> str:
        full_url = url
        if params:
            full_url = url + "?" + urllib.parse.urlencode(params, safe=",")
        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "application/json, text/plain;q=0.9, */*;q=0.5",
        }
        request = urllib.request.Request(full_url, headers=headers, method="GET")
        timeout = self._timeout
        try:
            if self._fetcher is not None:
                response = self._fetcher(request, timeout)
            else:
                response = _default_fetch(request, timeout)
        except WaterError:
            raise
        except urllib.error.HTTPError as exc:
            raise self._http_error(source, int(getattr(exc, "code", 0) or 0)) from None
        except (urllib.error.URLError, TimeoutError, socket.timeout, OSError) as exc:
            detail = _net_detail(exc)
            reason = "timeout" if detail == "timed out" else "unreachable"
            raise WaterError(f"{source}: could not reach the service ({detail}).", reason=reason) from None
        try:
            status = int(getattr(response, "status", None) or getattr(response, "code", None) or 200)
        except (TypeError, ValueError):
            status = 200
        try:
            if status >= 400:
                raise self._http_error(source, status)
            raw = response.read(MAX_BODY_BYTES + 1)
        finally:
            close = getattr(response, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass
        if isinstance(raw, str):
            raw = raw.encode("utf-8")
        if not isinstance(raw, (bytes, bytearray)):
            raise WaterError(f"{source}: unexpected response body type.", reason="protocol")
        if len(raw) > MAX_BODY_BYTES:
            raise WaterError(f"{source}: response exceeds {MAX_BODY_BYTES} bytes.", reason="protocol")
        return bytes(raw).decode("utf-8", "replace")

    def _request_json(self, source: str, url: str, params: dict[str, Any]) -> Any:
        text = self._get_text(source, url, params).strip()
        if not text:
            raise WaterError(f"{source}: returned an empty response.", reason="protocol")
        try:
            return json.loads(text)
        except (ValueError, TypeError):
            raise WaterError(f"{source}: returned a non-JSON response.", reason="protocol") from None

    # -- USGS -----------------------------------------------------------------

    def _usgs_iv_url(self, site_ids: list[str], codes: list[str]) -> str:
        query = {
            "format": "json",
            "sites": ",".join(site_ids),
            "parameterCd": ",".join(codes),
            "siteStatus": "all",
        }
        return USGS_IV_URL + "?" + urllib.parse.urlencode(query, safe=",")

    def _usgs_site_lookup(self, site_id: str) -> dict[str, Any] | None:
        params = {"format": "rdb", "sites": site_id, "siteOutput": "basic"}
        text = self._get_text("USGS site service", USGS_SITE_URL, params)
        for row in parse_rdb(text):
            row_id = _clean_text(row.get("site_no"), 32)
            if row_id != site_id:
                continue
            return {
                "site_id": row_id,
                "name": _clean_text(row.get("station_nm")),
                "lat": _num(row.get("dec_lat_va")),
                "lon": _num(row.get("dec_long_va")),
            }
        return None

    def _usgs_gauge(self, site_id: str, params: Any) -> dict[str, Any]:
        site = _require_id("usgs", site_id)
        codes = normalize_usgs_params(params)
        url = self._usgs_iv_url([site], codes)
        body = self._request_json(
            "USGS Water Services",
            USGS_IV_URL,
            {"format": "json", "sites": site, "parameterCd": ",".join(codes), "siteStatus": "all"},
        )
        sites = parse_usgs_iv(body)
        rec = sites.get(site)
        if rec and (rec["values"] or rec.get("name")):
            out = {
                "source": "usgs",
                "site_id": site,
                "name": rec.get("name"),
                "lat": rec.get("lat"),
                "lon": rec.get("lon"),
                "observed_at": rec.get("observed_at"),
                "values": rec.get("values") or [],
                "url": url,
            }
            return _realized(out)
        meta = self._usgs_site_lookup(site)
        if meta is None:
            raise WaterError(
                f"USGS site '{site}' was not found (no site metadata or instantaneous values).",
                reason="not_found",
            )
        out = {
            "source": "usgs",
            "site_id": site,
            "name": meta.get("name"),
            "lat": meta.get("lat"),
            "lon": meta.get("lon"),
            "values": [],
            "url": url,
            "note": (
                "No instantaneous values matched the requested parameters for this site "
                "(it may be inactive or not report these parameters)."
            ),
        }
        return _realized(out)

    def _usgs_nearby(
        self, lat: float, lon: float, radius_km: float, limit: int, params: Any
    ) -> list[dict[str, Any]]:
        codes = normalize_usgs_params(params)
        bbox = bbox_for(lat, lon, radius_km)
        text = self._get_text(
            "USGS site service",
            USGS_SITE_URL,
            {
                "format": "rdb",
                "bBox": _bbox_param(bbox),
                "siteStatus": "active",
                "hasDataTypeCd": "iv",
                "parameterCd": ",".join(codes),
                "siteOutput": "basic",
            },
        )
        candidates: list[dict[str, Any]] = []
        for row in parse_rdb(text):
            site_id = _clean_text(row.get("site_no"), 32)
            if not site_id:
                continue
            site_lat = _num(row.get("dec_lat_va"))
            site_lon = _num(row.get("dec_long_va"))
            if site_lat is None or site_lon is None:
                continue
            distance = haversine_km(lat, lon, float(site_lat), float(site_lon))
            if distance > radius_km:
                continue
            candidates.append(
                {
                    "site_id": site_id,
                    "name": _clean_text(row.get("station_nm")),
                    "lat": site_lat,
                    "lon": site_lon,
                    "distance_km": distance,
                }
            )
        candidates.sort(key=lambda item: (item["distance_km"], item["site_id"]))
        selected = candidates[:limit]
        if not selected:
            return []
        site_ids = [item["site_id"] for item in selected]
        values_by_site: dict[str, dict[str, Any]] = {}
        iv_error: str | None = None
        try:
            body = self._request_json(
                "USGS Water Services",
                USGS_IV_URL,
                {
                    "format": "json",
                    "sites": ",".join(site_ids),
                    "parameterCd": ",".join(codes),
                    "siteStatus": "all",
                },
            )
            values_by_site = parse_usgs_iv(body)
        except WaterError as exc:
            iv_error = str(exc)
        gauges: list[dict[str, Any]] = []
        for candidate in selected:
            rec: dict[str, Any] = {
                "source": "usgs",
                "site_id": candidate["site_id"],
                "name": candidate["name"],
                "lat": candidate["lat"],
                "lon": candidate["lon"],
                "distance_km": round(candidate["distance_km"], 1),
                "values": [],
                "url": self._usgs_iv_url([candidate["site_id"]], codes),
            }
            found = values_by_site.get(candidate["site_id"])
            if found:
                if found.get("observed_at"):
                    rec["observed_at"] = found["observed_at"]
                rec["values"] = found.get("values") or []
                if not rec.get("name") and found.get("name"):
                    rec["name"] = found["name"]
            elif iv_error:
                rec["note"] = f"latest values unavailable: {iv_error}"
            else:
                rec["note"] = "No instantaneous values returned for these parameters."
            gauges.append(_realized(rec))
        return gauges

    # -- ECCC -----------------------------------------------------------------

    def _eccc_realtime_url(self, station: str) -> str:
        query = {"f": "json", "STATION_NUMBER": station, "sortby": "-DATETIME", "limit": "1"}
        return ECCC_REALTIME_URL + "?" + urllib.parse.urlencode(query, safe=",")

    def _eccc_daily_url(self, station: str) -> str:
        query = {"f": "json", "STATION_NUMBER": station, "sortby": "-DATE", "limit": "1"}
        return ECCC_DAILY_URL + "?" + urllib.parse.urlencode(query, safe=",")

    def _eccc_record(
        self, feature: dict[str, Any], station_id: str, fields: list[str], url: str
    ) -> dict[str, Any]:
        props = feature.get("properties") if isinstance(feature.get("properties"), dict) else {}
        lat, lon = _feature_lat_lon(feature)
        name = _clean_text(props.get("STATION_NAME"))
        observed_at = _parse_iso_utc(props.get("DATETIME"))
        if observed_at is None:
            date_text = props.get("DATE")
            if isinstance(date_text, str) and _DATE_RE.fullmatch(date_text.strip()):
                observed_at = date_text.strip()
        values: list[dict[str, Any]] = []
        if "level" in fields:
            level = _num(props.get("LEVEL"))
            if level is not None:
                entry: dict[str, Any] = {"parameter": "water_level", "value": level, "unit": "m"}
                symbol = _clean_text(props.get("LEVEL_SYMBOL_EN"), 64)
                if symbol:
                    entry["qualifiers"] = [symbol]
                values.append(entry)
        if "discharge" in fields:
            discharge = _num(props.get("DISCHARGE"))
            if discharge is not None:
                entry = {"parameter": "discharge", "value": discharge, "unit": "m3/s"}
                symbol = _clean_text(props.get("DISCHARGE_SYMBOL_EN"), 64)
                if symbol:
                    entry["qualifiers"] = [symbol]
                values.append(entry)
        return {
            "source": "canada",
            "site_id": station_id,
            "name": name,
            "lat": lat,
            "lon": lon,
            "observed_at": observed_at,
            "values": values,
            "url": url,
        }

    def _eccc_gauge(self, station_id: str, params: Any) -> dict[str, Any]:
        station = _require_id("canada", station_id)
        fields = normalize_canada_params(params)
        realtime_url = self._eccc_realtime_url(station)
        body = self._request_json(
            "ECCC MSC GeoMet (hydrometric realtime)",
            ECCC_REALTIME_URL,
            {"f": "json", "STATION_NUMBER": station, "sortby": "-DATETIME", "limit": "1"},
        )
        features = _features(body, "ECCC MSC GeoMet (hydrometric realtime)")
        if features:
            rec = self._eccc_record(features[0], station, fields, realtime_url)
            rec["data_kind"] = "realtime"
            return _realized(rec)
        # No real-time rows: try the latest daily mean, disclosing the lag.
        daily_url = self._eccc_daily_url(station)
        daily_body = self._request_json(
            "ECCC MSC GeoMet (hydrometric daily mean)",
            ECCC_DAILY_URL,
            {"f": "json", "STATION_NUMBER": station, "sortby": "-DATE", "limit": "1"},
        )
        daily_features = _features(daily_body, "ECCC MSC GeoMet (hydrometric daily mean)")
        if daily_features:
            rec = self._eccc_record(daily_features[0], station, fields, daily_url)
            rec["data_kind"] = "daily_mean"
            rec["note"] = (
                "No real-time rows were returned for this station; this is the latest daily "
                "mean instead (historical and lagged, not a real-time observation)."
            )
            return _realized(rec)
        # Neither dataset has rows: return station metadata if the station exists.
        meta_body = self._request_json(
            "ECCC MSC GeoMet (hydrometric stations)",
            ECCC_STATIONS_URL,
            {"f": "json", "STATION_NUMBER": station, "limit": "1"},
        )
        meta_features = _features(meta_body, "ECCC MSC GeoMet (hydrometric stations)")
        if not meta_features:
            raise WaterError(f"ECCC station '{station}' was not found.", reason="not_found")
        rec = self._eccc_record(meta_features[0], station, fields, realtime_url)
        rec["values"] = []
        rec["observed_at"] = None
        rec["data_kind"] = "metadata_only"
        rec["note"] = "No real-time or daily values were returned for this station; station metadata only."
        return _realized(rec)

    def _eccc_nearby(
        self, lat: float, lon: float, radius_km: float, limit: int, params: Any
    ) -> list[dict[str, Any]]:
        fields = normalize_canada_params(params)
        bbox = bbox_for(lat, lon, radius_km)
        body = self._request_json(
            "ECCC MSC GeoMet (hydrometric stations)",
            ECCC_STATIONS_URL,
            {"f": "json", "bbox": _bbox_param(bbox), "limit": str(STATION_LIST_LIMIT)},
        )
        candidates: list[dict[str, Any]] = []
        for feature in _features(body, "ECCC MSC GeoMet (hydrometric stations)"):
            props = feature.get("properties") if isinstance(feature.get("properties"), dict) else {}
            station = _clean_text(props.get("STATION_NUMBER"), 32)
            if not station:
                continue
            station = station.upper()
            if not ID_PATTERNS["canada"].fullmatch(station):
                continue
            site_lat, site_lon = _feature_lat_lon(feature)
            if site_lat is None or site_lon is None:
                continue
            distance = haversine_km(lat, lon, float(site_lat), float(site_lon))
            if distance > radius_km:
                continue
            realtime_flag = props.get("REAL_TIME")
            candidates.append(
                {
                    "site_id": station,
                    "name": _clean_text(props.get("STATION_NAME")),
                    "lat": site_lat,
                    "lon": site_lon,
                    "distance_km": distance,
                    "realtime": realtime_flag in (1, True, "1"),
                    "active": str(props.get("STATUS_EN") or "").strip().lower() == "active",
                }
            )
        realtime_pool = [item for item in candidates if item["realtime"]]
        if realtime_pool:
            pool = realtime_pool
        else:
            active_pool = [item for item in candidates if item["active"]]
            pool = active_pool if active_pool else candidates
        pool.sort(key=lambda item: (item["distance_km"], item["site_id"]))
        selected = pool[: min(limit, MAX_ECCC_ENRICH)]
        gauges: list[dict[str, Any]] = []
        for candidate in selected:
            url = self._eccc_realtime_url(candidate["site_id"])
            item: dict[str, Any] = {
                "source": "canada",
                "site_id": candidate["site_id"],
                "name": candidate["name"],
                "lat": candidate["lat"],
                "lon": candidate["lon"],
                "distance_km": round(candidate["distance_km"], 1),
                "values": [],
                "url": url,
            }
            try:
                detail = self._request_json(
                    "ECCC MSC GeoMet (hydrometric realtime)",
                    ECCC_REALTIME_URL,
                    {
                        "f": "json",
                        "STATION_NUMBER": candidate["site_id"],
                        "sortby": "-DATETIME",
                        "limit": "1",
                    },
                )
                detail_features = _features(detail, "ECCC MSC GeoMet (hydrometric realtime)")
                if detail_features:
                    rec = self._eccc_record(detail_features[0], candidate["site_id"], fields, url)
                    if rec.get("observed_at"):
                        item["observed_at"] = rec["observed_at"]
                    item["values"] = rec["values"]
                    if rec.get("name"):
                        item["name"] = rec["name"]
                    item["data_kind"] = "realtime"
                else:
                    item["note"] = (
                        "No real-time rows returned for this station (it may report only "
                        "daily means or be inactive)."
                    )
            except WaterError as exc:
                item["note"] = f"latest values unavailable: {exc}"
            gauges.append(_realized(item))
        return gauges

    # -- public tools ---------------------------------------------------------

    def gauge(self, source: Any, site_id: Any, params: Any = None) -> dict[str, Any]:
        src = str(source or "").strip().lower()
        if src == "usgs":
            return self._usgs_gauge(site_id, params)
        if src == "canada":
            return self._eccc_gauge(site_id, params)
        raise WaterError("source must be 'usgs' or 'canada'.", reason="invalid_args")

    def nearby(
        self,
        lat: Any,
        lon: Any,
        *,
        radius_km: Any = DEFAULT_RADIUS_KM,
        source: Any = "both",
        limit: Any = DEFAULT_LIMIT,
        params: Any = None,
    ) -> dict[str, Any]:
        latitude = _require_lat(lat)
        longitude = _require_lon(lon)
        radius = _require_radius(radius_km)
        max_rows = _require_limit(limit)
        src = str(source or "both").strip().lower()
        if src not in ("usgs", "canada", "both"):
            raise WaterError("source must be 'usgs', 'canada' or 'both'.", reason="invalid_args")
        bbox = bbox_for(latitude, longitude, radius)
        requested = ("usgs", "canada") if src == "both" else (src,)
        gauges: list[dict[str, Any]] = []
        errors: list[dict[str, str]] = []
        succeeded: list[str] = []
        for name in requested:
            try:
                if name == "usgs":
                    rows = self._usgs_nearby(latitude, longitude, radius, max_rows, params)
                else:
                    rows = self._eccc_nearby(latitude, longitude, radius, max_rows, params)
            except WaterError as exc:
                errors.append({"source": name, "error": str(exc), "reason": exc.reason})
                continue
            gauges.extend(rows)
            succeeded.append(name)
        if not succeeded:
            detail = "; ".join(f"{item['source']}: {item['error']}" for item in errors) or "no source succeeded"
            reason = errors[0]["reason"] if errors else "error"
            raise WaterError(f"Nearby water gauges unavailable: {detail}", reason=reason)
        gauges.sort(key=lambda row: (float(row.get("distance_km", 1e9)), str(row.get("source", "")), str(row.get("site_id", ""))))
        total = len(gauges)
        gauges = gauges[:max_rows]
        return {
            "ok": True,
            "lat": latitude,
            "lon": longitude,
            "radius_km": radius,
            "source": src,
            "bbox": [round(value, 6) for value in bbox],
            "count": len(gauges),
            "total_before_limit": total,
            "gauges": gauges,
            "sources_succeeded": succeeded,
            "errors": errors,
        }

    def marine(self, station_id: Any) -> dict[str, Any]:
        station = _require_id("ndbc", station_id)
        url = NDBC_REALTIME_URL.format(station=station)
        text = self._get_text("NOAA NDBC", url)
        return parse_ndbc_realtime(text, station, url)


# -- transport ----------------------------------------------------------------


def _default_fetch(request: urllib.request.Request, timeout: float) -> Any:
    return urllib.request.urlopen(request, timeout=timeout)
