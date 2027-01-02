"""NOAA Coral Reef Watch bleaching heat stress for the reef-watch plugin.

Keyless NOAA CoastWatch ERDDAP datasets verified live on 2027-01-02:

- ``noaacrwbaa7dDaily``: NOAA Coral Reef Watch Daily Global 5km Satellite
  Bleaching Alert Area 7-day Maximum Composite (product v3.1). DDS dimensions:
  ``time[15251]``, ``latitude[3600]``, ``longitude[7200]`` with variables
  ``mask`` and ``bleaching_alert_area`` (Byte, unsigned). The axis attributes
  are ``latitude`` -89.975..89.975 (descending, 0.05 degree spacing) and
  ``longitude`` -179.975..179.975 (0.05 degree spacing, -180..180 convention,
  not 0..360). Time coverage is 1985-03-31T12:00:00Z to 2026-12-31T12:00:00Z
  (daily; 15,251 steps) on the check date; ``time`` is the reference time of
  the ending day of the 7-day period. ``bleaching_alert_area`` metadata
  documents values 0 No Stress, 1 Bleaching Watch, 2 Bleaching Warning,
  3 Bleaching Alert Level 1, 4 Bleaching Alert Level 2, with valid_min 0,
  valid_max 4 and fill value 251 unsigned (-5 signed; ERDDAP returns JSON
  null). ``mask`` has flag_values 0 valid-water, 1 land, 2 missing, 4 ice
  (fill value 251 unsigned). A gridded query of a single point and time works
  as ``?bleaching_alert_area[last][(18.475)][(-66.125)]`` and returns
  ``{"table": {"columnNames": [...], "columnTypes": [...], "columnUnits":
  [...], "rows": [["2026-12-31T12:00:00Z", 18.475, -66.125, 0]]}}``. San Juan
  (18.4655, -66.1057) snapped to 18.475, -66.125 -> 0 on 2027-01-02; Florida
  Keys (24.555, -81.78) snapped to 24.575, -81.775 -> 0. A strided global
  latest subsample (2,592 cells) only contained values 0-4.

- ``noaacrwsstanomalyDaily``: Sea Surface Temperature Anomaly, NOAA Coral Reef
  Watch Daily Global 5km Satellite SST Anomaly, 1985-present, Daily. Variable
  ``sea_surface_temperature_anomaly`` (degree_C, valid -15..15, fill -327.68)
  plus ``mask`` on the same grid. Time coverage is 1985-01-01T12:00:00Z to
  2026-12-31T12:00:00Z (daily; 15,340 steps) on the check date. San Juan's
  grid cell (18.475, -66.125) returned 1.64 degree_C on 2027-01-02.

NOAA's Coral Reef Watch product page for the Bleaching Alert Area was updated
in December 2023 and defines extended Bleaching Alert Levels 3-5 (DHW 12-16,
16-20 and >=20 with HotSpot >= 1), but the ERDDAP dataset's metadata and live
values on the check date still publish only numeric 0-4 with the original
labels. This plugin decodes only the dataset's published 0-4 values and labels
any other numeric value honestly as unknown rather than guessing.

The store accepts an injected ``fetcher(url, headers)`` returning decoded JSON
(or JSON bytes/str) so offline tests never touch the network. Production uses
stdlib ``urllib`` only: HTTPS, a timeout, a descriptive User-Agent and fixed
base URLs. No cache, files, telemetry, subprocesses or extra dependencies.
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

PLUGIN_NAME = "reef-watch"
PLUGIN_VERSION = "0.1.0"
TOOLSET = "reef-watch"
USER_AGENT = "EvaReefWatch/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
CHECKED_ON = "2027-01-02"

ERDDAP_BASE = "https://coastwatch.noaa.gov/erddap"
BAA_DATASET = "noaacrwbaa7dDaily"
SST_ANOMALY_DATASET = "noaacrwsstanomalyDaily"
BAA_VARIABLE = "bleaching_alert_area"
SST_ANOMALY_VARIABLE = "sea_surface_temperature_anomaly"
MASK_VARIABLE = "mask"

BAA_GRID_URL = f"{ERDDAP_BASE}/griddap/{BAA_DATASET}.json"
BAA_HTML_URL = f"{ERDDAP_BASE}/griddap/{BAA_DATASET}.html"
BAA_INFO_URL = f"{ERDDAP_BASE}/info/{BAA_DATASET}/index.json"
SST_GRID_URL = f"{ERDDAP_BASE}/griddap/{SST_ANOMALY_DATASET}.json"
SST_HTML_URL = f"{ERDDAP_BASE}/griddap/{SST_ANOMALY_DATASET}.html"
SST_INFO_URL = f"{ERDDAP_BASE}/info/{SST_ANOMALY_DATASET}/index.json"
PRODUCT_DOCS_URL = "https://coralreefwatch.noaa.gov/product/5km/index.php"
METHODOLOGY_URL = "https://coralreefwatch.noaa.gov/product/5km/methodology.php"
BAA_EXTENDED_DOCS_URL = (
    "https://coralreefwatch.noaa.gov/product/5km/index_5km_baa-max-7d.php"
)
CORALWATCH_URL = "https://coralwatch.org/"

ATTRIBUTION = "NOAA Coral Reef Watch Program (NOAA/NESDIS/STAR)"
CAVEAT = (
    "Satellite-derived coral bleaching heat stress at ~5 km (0.05 degree) "
    "resolution, not a field survey; local reef conditions may differ. "
    "Bleaching Alert Area is a 7-day maximum composite; unofficial for "
    "navigation. Informational only."
)

MAX_BODY_BYTES = 8 * 1024 * 1024
DEFAULT_TIMEOUT_SECONDS = 25
MIN_TIMEOUT_SECONDS = 1
MAX_TIMEOUT_SECONDS = 120

GRID_RESOLUTION_DEGREES = 0.05
LAT_MIN = -89.975
LAT_MAX = 89.975
LON_MIN = -179.975
LON_MAX = 179.975
LAT_POINTS = 3600
LON_POINTS = 7200
GRID_APPROX_KM = "~5 km at the equator"

DEFAULTS: dict[str, Any] = {"request_timeout_seconds": DEFAULT_TIMEOUT_SECONDS}

# Values and labels as published in the noaacrwbaa7dDaily metadata comment.
BAA_CATEGORIES: dict[int, dict[str, Any]] = {
    0: {
        "label": "No Stress",
        "short": "no_stress",
        "potential": "No Bleaching",
        "description": "No active coral bleaching heat stress.",
    },
    1: {
        "label": "Bleaching Watch",
        "short": "bleaching_watch",
        "potential": None,
        "description": "Heat stress is present but below the bleaching threshold for accumulating DHW.",
    },
    2: {
        "label": "Bleaching Warning",
        "short": "bleaching_warning",
        "potential": "Risk of Possible Bleaching",
        "description": "Accumulating heat stress may cause possible bleaching.",
    },
    3: {
        "label": "Bleaching Alert Level 1",
        "short": "alert_level_1",
        "potential": "Risk of Reef-Wide Bleaching",
        "description": "Heat stress is at Bleaching Alert Level 1.",
    },
    4: {
        "label": "Bleaching Alert Level 2",
        "short": "alert_level_2",
        "potential": "Risk of Reef-Wide Bleaching with Mortality of Heat-Sensitive Corals",
        "description": "Heat stress is at Bleaching Alert Level 2.",
    },
}

# NOAA CRW product-page table (updated December 2023) for context. The current
# ERDDAP dataset publishes only the original 0-4 numeric map above.
NOAA_2023_SCALE: list[dict[str, Any]] = [
    {
        "label": "No Stress",
        "condition": "HotSpot <= 0",
        "potential_bleaching_mortality": "No Bleaching",
    },
    {
        "label": "Bleaching Watch",
        "condition": "0 < HotSpot < 1",
        "potential_bleaching_mortality": None,
    },
    {
        "label": "Bleaching Warning",
        "condition": "HotSpot >= 1 and 0 < DHW < 4",
        "potential_bleaching_mortality": "Risk of Possible Bleaching",
    },
    {
        "label": "Bleaching Alert Level 1",
        "condition": "HotSpot >= 1 and 4 <= DHW < 8",
        "potential_bleaching_mortality": "Risk of Reef-Wide Bleaching",
    },
    {
        "label": "Bleaching Alert Level 2",
        "condition": "HotSpot >= 1 and 8 <= DHW < 12",
        "potential_bleaching_mortality": (
            "Risk of Reef-Wide Bleaching with Mortality of Heat-Sensitive Corals"
        ),
    },
    {
        "label": "Bleaching Alert Level 3",
        "condition": "HotSpot >= 1 and 12 <= DHW < 16",
        "potential_bleaching_mortality": "Risk of Multi-Species Mortality",
    },
    {
        "label": "Bleaching Alert Level 4",
        "condition": "HotSpot >= 1 and 16 <= DHW < 20",
        "potential_bleaching_mortality": (
            "Risk of Severe, Multi-Species Mortality (> 50% of corals)"
        ),
    },
    {
        "label": "Bleaching Alert Level 5",
        "condition": "HotSpot >= 1 and 20 <= DHW",
        "potential_bleaching_mortality": (
            "Risk of Near Complete Mortality (> 80% of corals)"
        ),
    },
]

MASK_CATEGORIES: dict[int, dict[str, str]] = {
    0: {"label": "valid_water", "description": "Valid ocean water pixel with a data value."},
    1: {"label": "land", "description": "Land pixel; no ocean value."},
    2: {"label": "missing", "description": "Missing satellite data pixel."},
    4: {"label": "ice", "description": "Ice pixel; no ocean value."},
}

CAVEATS = [
    (
        "Satellite-derived coral bleaching heat stress at ~5 km (0.05 degree) "
        "resolution, not a field survey or confirmation that coral bleaching is "
        "occurring."
    ),
    (
        "Local reef conditions may differ from the satellite pixel (depth, "
        "currents, species, weather); use in-water monitoring and local reef "
        "management for ground truth."
    ),
    (
        "Bleaching Alert Area is a 7-day maximum composite of daily heat stress "
        "ending at the dataset time; data can lag real time (latest "
        "2026-12-31T12:00:00Z when probed 2027-01-02)."
    ),
    (
        "Unofficial for navigation and marine safety; not a substitute for "
        "official NOAA CRW, reef management or meteorological warnings."
    ),
    (
        "Citizen reporting (e.g. CoralWatch https://coralwatch.org/) is "
        "separate and not integrated; this plugin does not collect observations."
    ),
]

Fetcher = Callable[[str, dict[str, str]], Any]


class ReefError(RuntimeError):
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


def _coord(value: Any, label: str, low: float, high: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ReefError(
            f"{label} must be a number between {low:g} and {high:g}.",
            reason="invalid_arguments",
        )
    number = float(value)
    if not math.isfinite(number) or number < low or number > high:
        raise ReefError(
            f"{label} must be between {low:g} and {high:g}.",
            reason="invalid_arguments",
        )
    return number


def nearest_grid_cell(lat: Any, lon: Any) -> tuple[float, float]:
    """Snap a point to the nearest 0.05-degree NOAA CRW grid-cell center."""
    lat_f = _coord(lat, "lat", -90.0, 90.0)
    lon_f = _coord(lon, "lon", -180.0, 180.0)
    lat_clamped = max(LAT_MIN, min(LAT_MAX, lat_f))
    lat_idx = int(
        math.floor((lat_clamped - LAT_MIN) / GRID_RESOLUTION_DEGREES + 0.5 + 1e-9)
    )
    lat_idx = max(0, min(LAT_POINTS - 1, lat_idx))
    lon_norm = ((lon_f + 180.0) % 360.0) - 180.0
    lon_idx = int(
        math.floor((lon_norm - LON_MIN) / GRID_RESOLUTION_DEGREES + 0.5 + 1e-9)
    ) % LON_POINTS
    grid_lat = round(LAT_MIN + lat_idx * GRID_RESOLUTION_DEGREES, 3)
    grid_lon = round(LON_MIN + lon_idx * GRID_RESOLUTION_DEGREES, 3)
    return grid_lat, grid_lon


def _query_url(
    dataset: str, variables: list[str], grid_lat: float, grid_lon: float
) -> str:
    parts: list[str] = []
    for variable in variables:
        raw = f"{variable}[last][({grid_lat:.3f})][({grid_lon:.3f})]"
        parts.append(urllib.parse.quote(raw, safe="(),.-"))
    return f"{ERDDAP_BASE}/griddap/{dataset}.json?{','.join(parts)}"


def _baa_number(raw: Any, source: str) -> float | int | None:
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise ReefError(
            f"NOAA ERDDAP ({source}): invalid bleaching_alert_area value",
            reason="bad_upstream_response",
        )
    if isinstance(raw, str):
        text = raw.strip()
        if text == "" or text.lower() in ("null", "nan", "none"):
            return None
        try:
            number = float(text)
        except ValueError as exc:
            raise ReefError(
                f"NOAA ERDDAP ({source}): invalid bleaching_alert_area value",
                reason="bad_upstream_response",
            ) from exc
    elif isinstance(raw, (int, float)):
        number = float(raw)
    else:
        raise ReefError(
            f"NOAA ERDDAP ({source}): invalid bleaching_alert_area value",
            reason="bad_upstream_response",
        )
    if not math.isfinite(number):
        raise ReefError(
            f"NOAA ERDDAP ({source}): invalid bleaching_alert_area value",
            reason="bad_upstream_response",
        )
    if number in (251.0, -5.0):
        return None
    return int(number) if number.is_integer() else number


def _sst_number(raw: Any, source: str) -> float | None:
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise ReefError(
            f"NOAA ERDDAP ({source}): invalid sea_surface_temperature_anomaly value",
            reason="bad_upstream_response",
        )
    if isinstance(raw, str):
        text = raw.strip()
        if text == "" or text.lower() in ("null", "nan", "none"):
            return None
        try:
            number = float(text)
        except ValueError as exc:
            raise ReefError(
                f"NOAA ERDDAP ({source}): invalid sea_surface_temperature_anomaly value",
                reason="bad_upstream_response",
            ) from exc
    elif isinstance(raw, (int, float)):
        number = float(raw)
    else:
        raise ReefError(
            f"NOAA ERDDAP ({source}): invalid sea_surface_temperature_anomaly value",
            reason="bad_upstream_response",
        )
    if not math.isfinite(number):
        raise ReefError(
            f"NOAA ERDDAP ({source}): invalid sea_surface_temperature_anomaly value",
            reason="bad_upstream_response",
        )
    if abs(number - (-327.68)) < 1e-6:
        return None
    return round(number, 4)


def _mask_number(raw: Any, source: str) -> int | None:
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise ReefError(
            f"NOAA ERDDAP ({source}): invalid mask value",
            reason="bad_upstream_response",
        )
    if isinstance(raw, str):
        text = raw.strip()
        if text == "" or text.lower() in ("null", "nan", "none"):
            return None
        try:
            number = float(text)
        except ValueError as exc:
            raise ReefError(
                f"NOAA ERDDAP ({source}): invalid mask value",
                reason="bad_upstream_response",
            ) from exc
    elif isinstance(raw, (int, float)):
        number = float(raw)
    else:
        raise ReefError(
            f"NOAA ERDDAP ({source}): invalid mask value",
            reason="bad_upstream_response",
        )
    if not math.isfinite(number) or not number.is_integer():
        raise ReefError(
            f"NOAA ERDDAP ({source}): invalid mask value",
            reason="bad_upstream_response",
        )
    value = int(number)
    if value in (251, 255, -5, -1):
        return None
    return value


def _pixel_label(mask: int | None) -> str | None:
    if mask is None:
        return None
    category = MASK_CATEGORIES.get(mask)
    return category["label"] if category else "unknown"


def _baa_label(value: float | int | None) -> tuple[str | None, bool]:
    if value is None:
        return None, False
    if isinstance(value, int) and value in BAA_CATEGORIES:
        return str(BAA_CATEGORIES[value]["label"]), True
    return f"Unknown BAA value ({value})", False


class ReefStore:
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

    def _timeout(self) -> float:
        raw = self._settings.get("request_timeout_seconds")
        try:
            value = int(raw)
        except (TypeError, ValueError):
            value = DEFAULT_TIMEOUT_SECONDS
        return float(max(MIN_TIMEOUT_SECONDS, min(MAX_TIMEOUT_SECONDS, value)))

    # -- HTTP -----------------------------------------------------------------

    def _fetch_json(self, source: str, url: str) -> Any:
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if self._fetcher is not None:
            try:
                payload = self._fetcher(url, headers)
            except ReefError:
                raise
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise ReefError(
                    f"NOAA ERDDAP ({source}): request failed "
                    f"({type(exc).__name__})",
                    reason="network",
                ) from exc
            if payload is None:
                raise ReefError(
                    f"NOAA ERDDAP ({source}): response was empty",
                    reason="bad_upstream_response",
                )
            if isinstance(payload, (bytes, bytearray)):
                if not payload.strip():
                    raise ReefError(
                        f"NOAA ERDDAP ({source}): response was empty",
                        reason="bad_upstream_response",
                    )
                try:
                    return json.loads(payload.decode("utf-8", "replace"))
                except (ValueError, TypeError) as exc:
                    raise ReefError(
                        f"NOAA ERDDAP ({source}): response was not valid JSON",
                        reason="bad_upstream_response",
                    ) from exc
            if isinstance(payload, str):
                if not payload.strip():
                    raise ReefError(
                        f"NOAA ERDDAP ({source}): response was empty",
                        reason="bad_upstream_response",
                    )
                try:
                    return json.loads(payload)
                except (ValueError, TypeError) as exc:
                    raise ReefError(
                        f"NOAA ERDDAP ({source}): response was not valid JSON",
                        reason="bad_upstream_response",
                    ) from exc
            return payload

        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=self._timeout()) as response:
                body = response.read(MAX_BODY_BYTES + 1)
        except urllib.error.HTTPError as exc:
            raise ReefError(
                f"NOAA ERDDAP ({source}): HTTP {int(exc.code)}", reason="http"
            ) from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise ReefError(
                f"NOAA ERDDAP ({source}): network error "
                f"({type(exc).__name__})",
                reason="network",
            ) from exc
        if len(body) > MAX_BODY_BYTES:
            raise ReefError(
                f"NOAA ERDDAP ({source}): response too large", reason="too_large"
            )
        if not body.strip():
            raise ReefError(
                f"NOAA ERDDAP ({source}): response was empty",
                reason="bad_upstream_response",
            )
        try:
            return json.loads(body.decode("utf-8", "replace"))
        except (ValueError, TypeError) as exc:
            raise ReefError(
                f"NOAA ERDDAP ({source}): response was not valid JSON",
                reason="bad_upstream_response",
            ) from exc

    # -- ERDDAP table helpers -------------------------------------------------

    def _parse_table(
        self, source: str, payload: Any
    ) -> tuple[list[str], list[Any], dict[str, str]]:
        if not isinstance(payload, dict):
            raise ReefError(
                f"NOAA ERDDAP ({source}): unexpected response format "
                "(expected a JSON object)",
                reason="bad_upstream_response",
            )
        table = payload.get("table")
        if not isinstance(table, dict):
            raise ReefError(
                f"NOAA ERDDAP ({source}): unexpected response format "
                "(missing table)",
                reason="bad_upstream_response",
            )
        columns = table.get("columnNames")
        rows = table.get("rows")
        if not isinstance(columns, list) or not isinstance(rows, list):
            raise ReefError(
                f"NOAA ERDDAP ({source}): unexpected response format "
                "(missing columnNames or rows)",
                reason="bad_upstream_response",
            )
        names = [str(column) for column in columns]
        units_raw = table.get("columnUnits")
        units: dict[str, str] = {}
        if isinstance(units_raw, list):
            for name, unit in zip(names, units_raw):
                if unit is not None:
                    units[name] = str(unit)
        return names, rows, units

    def _pick_row(
        self,
        source: str,
        columns: list[str],
        rows: list[Any],
        grid_lat: float,
        grid_lon: float,
    ) -> dict[str, Any]:
        if not rows:
            raise ReefError(
                f"NOAA ERDDAP ({source}): response had no data rows",
                reason="bad_upstream_response",
            )
        best: dict[str, Any] | None = None
        best_distance: float | None = None
        for row in rows:
            if not isinstance(row, list):
                continue
            record = dict(zip(columns, row))
            lat_value = _num(record.get("latitude"))
            lon_value = _num(record.get("longitude"))
            if lat_value is None or lon_value is None:
                distance = 0.0
            else:
                distance = abs(float(lat_value) - grid_lat) + abs(
                    float(lon_value) - grid_lon
                )
            if best is None or best_distance is None or distance < best_distance:
                best = record
                best_distance = distance
        if best is None:
            raise ReefError(
                f"NOAA ERDDAP ({source}): response had no usable data rows",
                reason="bad_upstream_response",
            )
        return best

    # -- data calls -----------------------------------------------------------

    def point(self, lat: Any, lon: Any) -> dict[str, Any]:
        lat_f = _coord(lat, "lat", -90.0, 90.0)
        lon_f = _coord(lon, "lon", -180.0, 180.0)
        grid_lat, grid_lon = nearest_grid_cell(lat_f, lon_f)
        url = _query_url(
            BAA_DATASET, [BAA_VARIABLE, MASK_VARIABLE], grid_lat, grid_lon
        )
        payload = self._fetch_json(BAA_VARIABLE, url)
        columns, rows, units = self._parse_table(BAA_VARIABLE, payload)
        if "time" not in columns or BAA_VARIABLE not in columns:
            raise ReefError(
                "NOAA ERDDAP (bleaching_alert_area): response is missing "
                "time or bleaching_alert_area columns",
                reason="bad_upstream_response",
            )
        row = self._pick_row(
            BAA_VARIABLE, columns, rows, grid_lat, grid_lon
        )
        time_text = _clean(row.get("time"))
        if time_text is None:
            raise ReefError(
                "NOAA ERDDAP (bleaching_alert_area): row is missing time",
                reason="bad_upstream_response",
            )
        raw_value = _baa_number(row.get(BAA_VARIABLE), BAA_VARIABLE)
        mask = (
            _mask_number(row.get(MASK_VARIABLE), BAA_VARIABLE)
            if MASK_VARIABLE in columns
            else None
        )
        pixel = _pixel_label(mask)
        water_or_unknown = pixel in (None, "valid_water")
        value = raw_value if water_or_unknown else None
        label, known = _baa_label(value)
        data_available = value is not None
        if value is None:
            if pixel in ("land", "ice", "missing"):
                note = f"Grid cell is {pixel}; no ocean bleaching-alert value."
            else:
                note = "No bleaching-alert value was returned for this grid cell."
        elif not known:
            note = (
                f"Dataset returned numeric value {value}, which is outside the "
                "published 0-4 categories; no label was guessed."
            )
        else:
            note = (
                "Bleaching Alert Area is a 7-day maximum composite of NOAA "
                "CRW satellite heat stress; satellite-derived, not a field survey."
            )
        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "source": "NOAA Coral Reef Watch via NOAA CoastWatch ERDDAP",
            "dataset": BAA_DATASET,
            "variable": BAA_VARIABLE,
            "lat": lat_f,
            "lon": lon_f,
            "grid_lat": grid_lat,
            "grid_lon": grid_lon,
            "grid_resolution_degrees": GRID_RESOLUTION_DEGREES,
            "grid_note": (
                "Nearest 0.05-degree grid-cell center; the value describes the "
                "~5 km cell, not an exact point."
            ),
            "time": time_text,
            "bleaching_alert_area": value,
            "label": label,
            "known": known,
            "mask": mask,
            "pixel": pixel,
            "data_available": data_available,
            "units": "stress_level",
            "source_url": url,
            "dataset_url": BAA_HTML_URL,
            "info_url": BAA_INFO_URL,
            "attribution": ATTRIBUTION,
            "caveat": CAVEAT,
            "note": note,
        }

    def sst(self, lat: Any, lon: Any) -> dict[str, Any]:
        lat_f = _coord(lat, "lat", -90.0, 90.0)
        lon_f = _coord(lon, "lon", -180.0, 180.0)
        grid_lat, grid_lon = nearest_grid_cell(lat_f, lon_f)
        url = _query_url(
            SST_ANOMALY_DATASET,
            [SST_ANOMALY_VARIABLE, MASK_VARIABLE],
            grid_lat,
            grid_lon,
        )
        payload = self._fetch_json(SST_ANOMALY_VARIABLE, url)
        columns, rows, units = self._parse_table(SST_ANOMALY_VARIABLE, payload)
        if "time" not in columns or SST_ANOMALY_VARIABLE not in columns:
            raise ReefError(
                "NOAA ERDDAP (sea_surface_temperature_anomaly): response is "
                "missing time or sea_surface_temperature_anomaly columns",
                reason="bad_upstream_response",
            )
        row = self._pick_row(
            SST_ANOMALY_VARIABLE, columns, rows, grid_lat, grid_lon
        )
        time_text = _clean(row.get("time"))
        if time_text is None:
            raise ReefError(
                "NOAA ERDDAP (sea_surface_temperature_anomaly): row is "
                "missing time",
                reason="bad_upstream_response",
            )
        raw_value = _sst_number(
            row.get(SST_ANOMALY_VARIABLE), SST_ANOMALY_VARIABLE
        )
        mask = (
            _mask_number(row.get(MASK_VARIABLE), SST_ANOMALY_VARIABLE)
            if MASK_VARIABLE in columns
            else None
        )
        pixel = _pixel_label(mask)
        water_or_unknown = pixel in (None, "valid_water")
        value = raw_value if water_or_unknown else None
        if value is None:
            if pixel in ("land", "ice", "missing"):
                note = f"Grid cell is {pixel}; no ocean SST anomaly value."
            else:
                note = "No SST anomaly value was returned for this grid cell."
        else:
            note = (
                "Daily sea surface temperature anomaly in degrees Celsius "
                "relative to the dataset climatology (NOAA CRW CoralTemp "
                "v3.1); not a bleaching alert category."
            )
        unit = units.get(SST_ANOMALY_VARIABLE) or "degree_C"
        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "source": "NOAA Coral Reef Watch via NOAA CoastWatch ERDDAP",
            "dataset": SST_ANOMALY_DATASET,
            "variable": SST_ANOMALY_VARIABLE,
            "lat": lat_f,
            "lon": lon_f,
            "grid_lat": grid_lat,
            "grid_lon": grid_lon,
            "grid_resolution_degrees": GRID_RESOLUTION_DEGREES,
            "grid_note": (
                "Nearest 0.05-degree grid-cell center; the value describes the "
                "~5 km cell, not an exact point."
            ),
            "time": time_text,
            "sst_anomaly_c": value,
            "units": unit,
            "mask": mask,
            "pixel": pixel,
            "data_available": value is not None,
            "source_url": url,
            "dataset_url": SST_HTML_URL,
            "info_url": SST_INFO_URL,
            "attribution": ATTRIBUTION,
            "caveat": CAVEAT,
            "note": note,
        }

    # -- static metadata ------------------------------------------------------

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "plugin": PLUGIN_NAME,
            "version": PLUGIN_VERSION,
            "source": {
                "name": "NOAA Coral Reef Watch via NOAA CoastWatch ERDDAP",
                "provider": "NOAA/NESDIS/STAR Coral Reef Watch Program",
                "keyless": True,
                "requires_key": False,
                "verified_live": CHECKED_ON,
                "erddap_base": ERDDAP_BASE,
                "datasets": {
                    "bleaching_alert_area": {
                        "dataset_id": BAA_DATASET,
                        "variable": BAA_VARIABLE,
                        "mask_variable": MASK_VARIABLE,
                        "title": (
                            "NOAA Coral Reef Watch Daily Global 5km Satellite "
                            "Bleaching Alert Area 7-day Maximum Composite"
                        ),
                        "product_version": "3.1",
                        "units": "stress_level",
                        "grid_url": BAA_GRID_URL,
                        "docs_url": BAA_HTML_URL,
                        "info_url": BAA_INFO_URL,
                        "time_coverage_start": "1985-03-31T12:00:00Z",
                        "time_coverage_end": "2026-12-31T12:00:00Z",
                        "time_steps": 15251,
                        "cadence": "daily",
                        "time_long_name": (
                            "reference time of the ending day of the 7-day period"
                        ),
                        "value_range": [0, 4],
                        "fill_value": (
                            "251 unsigned (-5 signed); ERDDAP returns JSON null"
                        ),
                        "mask_flag_values": {
                            "0": "valid-water",
                            "1": "land",
                            "2": "missing",
                            "4": "ice",
                        },
                    },
                    "sst_anomaly": {
                        "dataset_id": SST_ANOMALY_DATASET,
                        "variable": SST_ANOMALY_VARIABLE,
                        "mask_variable": MASK_VARIABLE,
                        "title": (
                            "Sea Surface Temperature Anomaly, NOAA Coral Reef "
                            "Watch Daily Global 5km Satellite SST Anomaly, "
                            "1985-present, Daily"
                        ),
                        "product_version": "3.1",
                        "units": "degree_C",
                        "grid_url": SST_GRID_URL,
                        "docs_url": SST_HTML_URL,
                        "info_url": SST_INFO_URL,
                        "time_coverage_start": "1985-01-01T12:00:00Z",
                        "time_coverage_end": "2026-12-31T12:00:00Z",
                        "time_steps": 15340,
                        "cadence": "daily",
                        "value_range": [-15, 15],
                        "fill_value": (
                            "-327.68; ERDDAP returns JSON null for masked pixels"
                        ),
                    },
                },
                "live_probe_2027_01_02": {
                    "latest_time": "2026-12-31T12:00:00Z",
                    "san_juan": {
                        "requested": {"lat": 18.4655, "lon": -66.1057},
                        "grid": {"lat": 18.475, "lon": -66.125},
                        "bleaching_alert_area": 0,
                        "sst_anomaly_c": 1.64,
                    },
                    "florida_keys": {
                        "requested": {"lat": 24.555, "lon": -81.78},
                        "grid": {"lat": 24.575, "lon": -81.775},
                        "bleaching_alert_area": 0,
                    },
                    "global_latest_subsample": {
                        "cells": 2592,
                        "values_seen": [0, 1, 2, 3, 4],
                        "max": 4,
                    },
                },
                "note": (
                    "Both datasets are queried through ERDDAP griddap with "
                    "[last] and exact grid-cell coordinates, returning a "
                    "columnNames/rows JSON table. Rows for land, ice and "
                    "missing pixels have a null data value and a mask code."
                ),
            },
            "grid": {
                "resolution_degrees": GRID_RESOLUTION_DEGREES,
                "approx_resolution_km": GRID_APPROX_KM,
                "lat_range": [LAT_MIN, LAT_MAX],
                "lon_range": [LON_MIN, LON_MAX],
                "lat_points": LAT_POINTS,
                "lon_points": LON_POINTS,
                "cell_centers": (
                    "0.05-degree grid centers; longitude uses -180..180 (not "
                    "0..360); latitude is stored descending but queried by "
                    "coordinate"
                ),
                "point_snapping": (
                    "reef_point and reef_sst snap the requested point to the "
                    "nearest valid grid-cell center and report both the "
                    "requested coordinates and grid_lat/grid_lon"
                ),
            },
            "coverage": (
                "Global ocean on a 0.05-degree (~5 km at the equator) grid, "
                "including Caribbean and Florida reef areas; land, ice and "
                "missing pixels are masked. Point lookups only — no regional "
                "aggregation or time-series endpoint."
            ),
            "limits": {
                "request_timeout_seconds": int(self._timeout()),
                "max_body_bytes": MAX_BODY_BYTES,
                "lat_range": [-90, 90],
                "lon_range": [-180, 180],
                "time_selection": "latest available step only ([last])",
            },
            "caveats": list(CAVEATS),
            "legend_tool": "reef_legend returns the numeric category map, mask codes and NOAA's 2023 threshold table.",
            "links": {
                "baa_dataset": BAA_HTML_URL,
                "sst_anomaly_dataset": SST_HTML_URL,
                "product_docs": PRODUCT_DOCS_URL,
                "methodology": METHODOLOGY_URL,
                "coralwatch": CORALWATCH_URL,
            },
            "notes": [
                "Offline metadata: no network request is made by reef_status.",
                (
                    "No files, cache, telemetry, subprocesses or background "
                    "polling; each data call fetches live over HTTPS."
                ),
                (
                    "Satellite-derived heat stress is not a field survey and "
                    "does not confirm coral bleaching; local reef conditions "
                    "may differ. Unofficial for navigation."
                ),
            ],
        }

    def legend(self) -> dict[str, Any]:
        return {
            "ok": True,
            "plugin": PLUGIN_NAME,
            "dataset": BAA_DATASET,
            "variable": BAA_VARIABLE,
            "units": "stress_level",
            "dataset_range": {"min": 0, "max": 4},
            "dataset_categories": [
                {
                    "value": value,
                    "label": category["label"],
                    "short": category["short"],
                    "potential_bleaching_mortality": category["potential"],
                    "description": category["description"],
                }
                for value, category in sorted(BAA_CATEGORIES.items())
            ],
            "dataset_categories_note": (
                "Values and labels are as published in the noaacrwbaa7dDaily "
                "bleaching_alert_area metadata comment (NOAA CRW product v3.1, "
                "original numeric 0-4 scale)."
            ),
            "fill_value": {
                "unsigned": 251,
                "signed": -5,
                "meaning": (
                    "missing/land/ice pixel; ERDDAP griddap returns JSON null"
                ),
            },
            "mask_categories": [
                {
                    "value": value,
                    "label": category["label"],
                    "description": category["description"],
                }
                for value, category in sorted(MASK_CATEGORIES.items())
            ],
            "unknown_handling": (
                "Numeric values outside 0-4 are returned as "
                "bleaching_alert_area=<n>, known=false, label='Unknown BAA "
                "value (<n>)'; no category is guessed. Masked pixels "
                "(land/ice/missing) return bleaching_alert_area=null, "
                "label=null, data_available=false and pixel=<mask label>."
            ),
            "noaa_2023_scale": {
                "note": (
                    "NOAA Coral Reef Watch's Bleaching Alert Area product page "
                    "(updated December 2023) defines Bleaching Alert Levels "
                    "0-5 including extended Alert Levels 3-5 based on HotSpot "
                    "and DHW thresholds."
                ),
                "source_url": BAA_EXTENDED_DOCS_URL,
                "methodology_url": METHODOLOGY_URL,
                "scale": NOAA_2023_SCALE,
                "mismatch_note": (
                    "The ERDDAP dataset noaacrwbaa7dDaily's metadata and live "
                    "subsample on 2027-01-02 still publish only numeric 0-4 "
                    "(0 No Stress, 1 Bleaching Watch, 2 Bleaching Warning, "
                    "3 Bleaching Alert Level 1, 4 Bleaching Alert Level 2). "
                    "This plugin maps the dataset's published 0-4 values only "
                    "and marks anything above 4 unknown; it does not map 5 to "
                    "Alert Level 3."
                ),
            },
            "links": {
                "baa_dataset": BAA_HTML_URL,
                "baa_info": BAA_INFO_URL,
                "product_docs": PRODUCT_DOCS_URL,
                "methodology": METHODOLOGY_URL,
                "coralwatch": CORALWATCH_URL,
            },
            "sst_anomaly_note": (
                "The companion dataset noaacrwsstanomalyDaily reports "
                "sea_surface_temperature_anomaly in degree_C (CoralTemp v3.1); "
                "it is not a bleaching alert category."
            ),
            "note": (
                "Static legend: no network request is made by reef_legend. "
                "Bleaching Alert Area heat stress is satellite-derived and "
                "not a field survey or confirmation of bleaching."
            ),
        }
