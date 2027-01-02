"""Historical climate data for the climate-desk plugin.

Keyless historical weather/climate data from NASA POWER
(``https://power.larc.nasa.gov/api/temporal``):

- Daily point time series (``/daily/point``)
- Monthly and annual point time series (``/monthly/point``)
- Monthly and annual climatologies (``/climatology/point``)

Production transport is stdlib ``urllib`` only: HTTPS, a descriptive
User-Agent, a per-request timeout and a response size cap. Tests inject a
``fetcher(url, headers)`` returning decoded JSON or monkeypatch
``urllib.request.urlopen`` so no test touches the network.

NASA POWER meteorology is reanalysis/model data (MERRA-2, with GEOS-IT
near-real-time values appended) on a 0.5° latitude × 0.625° longitude grid —
grid-cell averages, not station measurements and not forecasts. Recent values
can be fill (-999.0) until processed and MERRA-2 values replace near-real-time
data within 2–3 months.
"""
from __future__ import annotations

import calendar
import gzip
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable

VERSION = "0.1.0"
USER_AGENT = "Eva Climate Desk/0.1 (contact@example.invalid)"
API_BASE = "https://power.larc.nasa.gov/api/temporal"
VERIFIED_ON = "2027-01-02"

MAX_BODY_BYTES = 4 * 1024 * 1024
MAX_DAILY_DAYS = 366
DEFAULT_DAILY_DAYS = 30
MAX_MONTHLY_YEARS = 10
MAX_NORMALS_YEARS = 30
MIN_YEAR = 1981
DEFAULT_NORMALS_START = 1991
DEFAULT_NORMALS_END = 2020

DEFAULT_PARAMETERS: tuple[str, ...] = (
    "T2M",
    "T2M_MAX",
    "T2M_MIN",
    "PRECTOTCORR",
    "RH2M",
    "WS2M",
)

# code -> normalized field, unit, upstream long name (verified live 2027-01-02)
PARAMETERS: dict[str, dict[str, str]] = {
    "T2M": {
        "field": "tmean_c",
        "units": "C",
        "long_name": "Temperature at 2 Meters",
    },
    "T2M_MAX": {
        "field": "tmax_c",
        "units": "C",
        "long_name": "Temperature at 2 Meters Maximum",
    },
    "T2M_MIN": {
        "field": "tmin_c",
        "units": "C",
        "long_name": "Temperature at 2 Meters Minimum",
    },
    "PRECTOTCORR": {
        "field": "precip_mm",
        "units": "mm/day",
        "long_name": "Precipitation Corrected",
    },
    "RH2M": {
        "field": "humidity_pct",
        "units": "%",
        "long_name": "Relative Humidity at 2 Meters",
    },
    "WS2M": {
        "field": "wind_ms",
        "units": "m/s",
        "long_name": "Wind Speed at 2 Meters",
    },
}

DEFAULTS: dict[str, Any] = {
    "request_timeout_seconds": 30,
}

Fetcher = Callable[[str, dict[str, str]], Any]

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_MONTHS = (
    "JAN",
    "FEB",
    "MAR",
    "APR",
    "MAY",
    "JUN",
    "JUL",
    "AUG",
    "SEP",
    "OCT",
    "NOV",
    "DEC",
)

FIELD_NOTES_DAILY: dict[str, str] = {
    "tmean_c": "Daily mean 2 m temperature (C).",
    "tmax_c": "Daily maximum 2 m temperature (C).",
    "tmin_c": "Daily minimum 2 m temperature (C).",
    "precip_mm": "Daily bias-corrected precipitation (mm).",
    "humidity_pct": "Daily mean relative humidity at 2 m (%).",
    "wind_ms": "Daily mean wind speed at 2 m (m/s).",
}

FIELD_NOTES_MONTHLY: dict[str, str] = {
    "tmean_c": "Monthly mean 2 m temperature (C).",
    "tmax_extreme_c": (
        "Upstream T2M_MAX: highest daily maximum temperature in the month/year (C) — "
        "an extreme, not the average daily maximum."
    ),
    "tmin_extreme_c": (
        "Upstream T2M_MIN: lowest daily minimum temperature in the month/year (C) — "
        "an extreme, not the average daily minimum."
    ),
    "precip_mm": (
        "Derived total precipitation (mm) = upstream mean daily rate (mm/day) × "
        "calendar days in the month/year."
    ),
    "precip_mm_per_day": "Upstream PRECTOTCORR: mean daily precipitation rate (mm/day).",
    "humidity_pct": "Monthly mean relative humidity at 2 m (%).",
    "wind_ms": "Monthly mean wind speed at 2 m (m/s).",
}

FIELD_NOTES_NORMALS: dict[str, str] = {
    "tmean_c": "Baseline mean 2 m temperature for the calendar month (C).",
    "tmax_extreme_c": (
        "Upstream T2M_MAX climatology: highest daily maximum in the baseline for this "
        "calendar month (C) — an extreme, not the normal average daily maximum."
    ),
    "tmin_extreme_c": (
        "Upstream T2M_MIN climatology: lowest daily minimum in the baseline for this "
        "calendar month (C) — an extreme, not the normal average daily minimum."
    ),
    "precip_mm_per_day": "Baseline mean daily precipitation rate (mm/day).",
    "humidity_pct": "Baseline mean relative humidity at 2 m (%).",
    "wind_ms": "Baseline mean wind speed at 2 m (m/s).",
}


class ClimateError(RuntimeError):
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
    """Parse a number defensively; reject booleans, NaN and infinities."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        value = text
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return int(number) if number.is_integer() else number


def _int_or_none(value: Any) -> int | None:
    number = _num(value)
    if number is None or not float(number).is_integer():
        return None
    return int(number)


def _utc_today() -> date:
    return datetime.now(timezone.utc).date()


def _avg(values: list[float], digits: int = 2) -> float | None:
    if not values:
        return None
    return round(sum(values) / len(values), digits)


def _decode_json(body: bytes) -> Any:
    if body[:2] == b"\x1f\x8b":
        try:
            body = gzip.decompress(body)
        except OSError as exc:
            raise ClimateError(
                "Upstream sent an unreadable gzip response.",
                reason="bad_upstream_response",
            ) from exc
    if len(body) > MAX_BODY_BYTES:
        raise ClimateError("Response too large.", reason="too_large")
    try:
        return json.loads(body.decode("utf-8", "replace"))
    except (ValueError, TypeError) as exc:
        raise ClimateError(
            "Upstream response was not valid JSON.", reason="bad_upstream_response"
        ) from exc


def _http_error_detail(body: bytes) -> str | None:
    try:
        payload = json.loads(body.decode("utf-8", "replace"))
    except (ValueError, TypeError):
        return None
    if not isinstance(payload, dict):
        return None
    messages = payload.get("messages")
    if isinstance(messages, list) and messages:
        return "; ".join(str(item) for item in messages)
    detail = payload.get("detail")
    if isinstance(detail, str):
        return detail
    if isinstance(detail, list):
        parts: list[str] = []
        for item in detail:
            if isinstance(item, dict):
                loc = ".".join(str(x) for x in item.get("loc", []) if x != "body")
                msg = item.get("msg") or item.get("message") or ""
                parts.append(f"{loc}: {msg}" if loc else str(msg))
            else:
                parts.append(str(item))
        if parts:
            return "; ".join(parts)
    return None


def _field_for(code: str, period_kind: str) -> str:
    if period_kind == "daily":
        return PARAMETERS[code]["field"]
    if code == "T2M_MAX":
        return "tmax_extreme_c"
    if code == "T2M_MIN":
        return "tmin_extreme_c"
    if code == "PRECTOTCORR":
        return "precip_mm_per_day"
    return PARAMETERS[code]["field"]


class ClimateStore:
    def __init__(self, services: Any = None, *, fetcher: Fetcher | None = None) -> None:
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
            except Exception:
                continue
            if value is not None:
                out[key] = value
        return out

    def _int_setting(self, key: str, default: int, low: int, high: int) -> int:
        raw = _num(self._settings.get(key))
        if raw is None or not float(raw).is_integer():
            return default
        return max(low, min(high, int(raw)))

    def _timeout(self) -> float:
        return float(self._int_setting("request_timeout_seconds", 30, 1, 120))

    # -- HTTP -----------------------------------------------------------------

    def _fetch_json(self, source: str, url: str) -> Any:
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if self._fetcher is not None:
            try:
                return self._fetcher(url, dict(headers))
            except ClimateError:
                raise
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise ClimateError(
                    f"{source}: request failed ({type(exc).__name__})",
                    reason="network",
                ) from exc
        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=self._timeout()) as response:
                body = response.read(MAX_BODY_BYTES + 1)
                if len(body) > MAX_BODY_BYTES:
                    raise ClimateError(f"{source}: response too large", reason="too_large")
                return _decode_json(body)
        except ClimateError:
            raise
        except urllib.error.HTTPError as exc:
            code = int(exc.code)
            detail = None
            try:
                detail = _http_error_detail(exc.read())
            except Exception:  # noqa: BLE001 - error body is best-effort
                detail = None
            if code == 429:
                raise ClimateError(
                    f"{source}: rate limit exceeded (HTTP 429); retry later",
                    reason="rate_limit",
                ) from exc
            if code in (400, 422):
                message = f"{source}: NASA POWER rejected the request (HTTP {code})"
                if detail:
                    message += f": {detail}"
                raise ClimateError(message, reason="upstream_error") from exc
            message = f"{source}: HTTP {code}"
            if detail:
                message += f" — {detail}"
            raise ClimateError(message, reason="http") from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise ClimateError(
                f"{source}: network error ({type(exc).__name__})", reason="network"
            ) from exc
        except (ValueError, TypeError) as exc:
            raise ClimateError(
                f"{source}: response was not valid JSON",
                reason="bad_upstream_response",
            ) from exc

    # -- validation -----------------------------------------------------------

    @staticmethod
    def _coordinate(value: Any, name: str, low: float, high: float) -> float:
        number = _num(value)
        if number is None or not low <= float(number) <= high:
            raise ClimateError(
                f"{name} must be a number between {low:g} and {high:g}.",
                reason="invalid_coordinate",
            )
        return float(number)

    @staticmethod
    def _parameters(value: Any) -> list[str]:
        if value is None:
            return list(DEFAULT_PARAMETERS)
        if isinstance(value, str):
            raw_items: list[Any] = value.split(",")
        elif isinstance(value, (list, tuple)):
            raw_items = list(value)
        else:
            raise ClimateError(
                "parameters must be a comma-separated string or list of parameter codes.",
                reason="invalid_parameters",
            )
        params: list[str] = []
        seen: set[str] = set()
        for item in raw_items:
            if not isinstance(item, str):
                raise ClimateError(
                    "parameters entries must be strings.", reason="invalid_parameters"
                )
            code = item.strip().upper()
            if not code:
                continue
            if code not in PARAMETERS:
                raise ClimateError(
                    f"Unsupported parameter {code!r}; supported: {', '.join(DEFAULT_PARAMETERS)}.",
                    reason="invalid_parameters",
                )
            if code not in seen:
                seen.add(code)
                params.append(code)
        if not params:
            raise ClimateError(
                f"At least one parameter is required; supported: {', '.join(DEFAULT_PARAMETERS)}.",
                reason="invalid_parameters",
            )
        return params

    @staticmethod
    def _parse_date(value: Any, name: str) -> date:
        text = value.strip() if isinstance(value, str) else ""
        if not _DATE_RE.match(text):
            raise ClimateError(f"{name} must be YYYY-MM-DD.", reason="invalid_date")
        try:
            return datetime.strptime(text, "%Y-%m-%d").date()
        except ValueError as exc:
            raise ClimateError(
                f"{name} is not a valid calendar date (use YYYY-MM-DD).",
                reason="invalid_date",
            ) from exc

    def _daily_dates(
        self, start_date: Any, end_date: Any
    ) -> tuple[date, date, date]:
        today = _utc_today()
        if start_date is None and end_date is None:
            end = today
            start = end - timedelta(days=DEFAULT_DAILY_DAYS - 1)
        else:
            if start_date is None or end_date is None:
                raise ClimateError(
                    "Provide both start_date and end_date, or neither for the last 30 days.",
                    reason="invalid_date",
                )
            start = self._parse_date(start_date, "start_date")
            end = self._parse_date(end_date, "end_date")
        if end < start:
            raise ClimateError(
                "start_date must be on or before end_date.", reason="invalid_range"
            )
        if start < date(MIN_YEAR, 1, 1):
            raise ClimateError(
                f"Daily data starts {MIN_YEAR}-01-01.", reason="invalid_date"
            )
        if end > today:
            raise ClimateError(
                f"end_date cannot be in the future (UTC today is {today.isoformat()}).",
                reason="invalid_date",
            )
        days = (end - start).days + 1
        if days > MAX_DAILY_DAYS:
            raise ClimateError(
                f"Daily range is {days} days; maximum is {MAX_DAILY_DAYS} days.",
                reason="invalid_range",
            )
        return start, end, today

    @staticmethod
    def _year_value(value: Any, name: str) -> int:
        number = _int_or_none(value)
        if number is None:
            raise ClimateError(f"{name} must be an integer year.", reason="invalid_year")
        if number < MIN_YEAR:
            raise ClimateError(
                f"{name} must be {MIN_YEAR} or later.", reason="invalid_year"
            )
        return number

    def _monthly_years(
        self, year: Any, start_year: Any, end_year: Any
    ) -> tuple[int, int]:
        today_year = _utc_today().year
        if year is not None:
            if start_year is not None or end_year is not None:
                raise ClimateError(
                    "Provide either year or start_year/end_year, not both.",
                    reason="invalid_range",
                )
            start = end = self._year_value(year, "year")
        elif start_year is None and end_year is None:
            start = end = today_year - 1
        elif start_year is None or end_year is None:
            raise ClimateError(
                "Provide both start_year and end_year (or year, or neither).",
                reason="invalid_range",
            )
        else:
            start = self._year_value(start_year, "start_year")
            end = self._year_value(end_year, "end_year")
        if start > end:
            raise ClimateError(
                "start_year must be on or before end_year.", reason="invalid_range"
            )
        if end > today_year:
            raise ClimateError(
                f"end_year cannot be in the future (UTC year is {today_year}).",
                reason="invalid_year",
            )
        years = end - start + 1
        if years > MAX_MONTHLY_YEARS:
            raise ClimateError(
                f"Monthly range is {years} years; maximum is {MAX_MONTHLY_YEARS} years.",
                reason="invalid_range",
            )
        return start, end

    def _normals_years(
        self, baseline_start: Any, baseline_end: Any
    ) -> tuple[int, int]:
        today_year = _utc_today().year
        start_raw = DEFAULT_NORMALS_START if baseline_start is None else baseline_start
        end_raw = DEFAULT_NORMALS_END if baseline_end is None else baseline_end
        start = self._year_value(start_raw, "baseline_start")
        end = self._year_value(end_raw, "baseline_end")
        if start > end:
            raise ClimateError(
                "baseline_start must be on or before baseline_end.",
                reason="invalid_range",
            )
        if end > today_year:
            raise ClimateError(
                f"baseline_end cannot be in the future (UTC year is {today_year}).",
                reason="invalid_year",
            )
        years = end - start + 1
        if years > MAX_NORMALS_YEARS:
            raise ClimateError(
                f"Climatology baseline is {years} years; maximum is {MAX_NORMALS_YEARS} years.",
                reason="invalid_range",
            )
        return start, end

    # -- response parsing -----------------------------------------------------

    @staticmethod
    def _require_payload(source: str, payload: Any) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise ClimateError(
                f"{source}: unexpected response format", reason="bad_upstream_response"
            )
        properties = payload.get("properties")
        if not isinstance(properties, dict):
            messages = payload.get("messages")
            if isinstance(messages, list) and messages:
                raise ClimateError(
                    f"{source}: NASA POWER error: {'; '.join(str(m) for m in messages)}",
                    reason="upstream_error",
                )
            raise ClimateError(
                f"{source}: response did not include properties",
                reason="bad_upstream_response",
            )
        parameter = properties.get("parameter")
        if not isinstance(parameter, dict):
            raise ClimateError(
                f"{source}: response did not include properties.parameter",
                reason="bad_upstream_response",
            )
        return payload

    @staticmethod
    def _fill_value(payload: dict[str, Any]) -> float:
        header = payload.get("header") if isinstance(payload.get("header"), dict) else {}
        fill = _num(header.get("fill_value"))
        return float(fill) if fill is not None else -999.0

    def _series(
        self, source: str, payload: dict[str, Any], params: list[str]
    ) -> tuple[dict[str, dict[str, float | None]], float]:
        parameter = payload["properties"]["parameter"]
        fill = self._fill_value(payload)
        out: dict[str, dict[str, float | None]] = {}
        for code in params:
            raw = parameter.get(code)
            if not isinstance(raw, dict):
                raise ClimateError(
                    f"{source}: NASA POWER response did not include requested parameter {code}.",
                    reason="bad_upstream_response",
                )
            series: dict[str, float | None] = {}
            for key, value in raw.items():
                number = _num(value)
                if number is None or abs(float(number) - fill) < 0.01:
                    series[str(key)] = None
                else:
                    series[str(key)] = float(number)
            out[code] = series
        return out, fill

    @staticmethod
    def _grid_cell(payload: dict[str, Any]) -> dict[str, float | None] | None:
        geometry = payload.get("geometry")
        if not isinstance(geometry, dict):
            return None
        coords = geometry.get("coordinates")
        if not isinstance(coords, (list, tuple)) or len(coords) < 2:
            return None
        lon = _num(coords[0])
        lat = _num(coords[1])
        elev = _num(coords[2]) if len(coords) > 2 else None
        return {
            "lat": float(lat) if lat is not None else None,
            "lon": float(lon) if lon is not None else None,
            "elevation_m": float(elev) if elev is not None else None,
        }

    @staticmethod
    def _header_value(payload: dict[str, Any], key: str) -> Any:
        header = payload.get("header")
        return header.get(key) if isinstance(header, dict) else None

    @staticmethod
    def _upstream_sources(payload: dict[str, Any]) -> list[str]:
        raw = ClimateStore._header_value(payload, "sources")
        if isinstance(raw, list):
            return [str(item) for item in raw]
        return []

    @staticmethod
    def _messages(payload: dict[str, Any]) -> list[str]:
        raw = payload.get("messages")
        if isinstance(raw, list):
            return [str(item) for item in raw]
        return []

    @staticmethod
    def _row_values(
        series: dict[str, dict[str, float | None]],
        key: str,
        params: list[str],
        period_kind: str,
        *,
        year: int | None = None,
        month: int | None = None,
    ) -> dict[str, Any]:
        row: dict[str, Any] = {}
        for code in params:
            value = series.get(code, {}).get(key)
            field = _field_for(code, period_kind)
            if code == "PRECTOTCORR":
                if period_kind == "daily":
                    row["precip_mm"] = value
                else:
                    row["precip_mm_per_day"] = value
                    if period_kind == "monthly" and year is not None and month is not None:
                        days = calendar.monthrange(year, month)[1]
                        row["precip_mm"] = (
                            round(value * days, 2) if value is not None else None
                        )
                    elif period_kind == "monthly_annual" and year is not None:
                        days = 366 if calendar.isleap(year) else 365
                        row["precip_mm"] = (
                            round(value * days, 2) if value is not None else None
                        )
            else:
                row[field] = value
        return row

    @staticmethod
    def _row_has_data(row: dict[str, Any]) -> bool:
        skip = {"date", "month", "year"}
        return any(value is not None for key, value in row.items() if key not in skip)

    # -- status ---------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "plugin": "climate-desk",
            "version": VERSION,
            "keyless": True,
            "verified_on": VERIFIED_ON,
            "sources": {
                "daily": {
                    "name": "NASA POWER Daily API",
                    "endpoint": f"{API_BASE}/daily/point",
                    "method": "GET",
                    "params": [
                        "parameters",
                        "community",
                        "longitude",
                        "latitude",
                        "start",
                        "end",
                        "format",
                        "time-standard",
                    ],
                    "date_format": "YYYYMMDD",
                },
                "monthly": {
                    "name": "NASA POWER Monthly and Annual API",
                    "endpoint": f"{API_BASE}/monthly/point",
                    "method": "GET",
                    "params": [
                        "parameters",
                        "community",
                        "longitude",
                        "latitude",
                        "start",
                        "end",
                        "format",
                        "time-standard",
                    ],
                    "date_format": "YYYY (years); response keys YYYYMM plus YYYY13 annual",
                },
                "climatology": {
                    "name": "NASA POWER Climatology API",
                    "endpoint": f"{API_BASE}/climatology/point",
                    "method": "GET",
                    "params": [
                        "parameters",
                        "community",
                        "longitude",
                        "latitude",
                        "start",
                        "end",
                        "format",
                    ],
                    "date_format": "YYYY baseline years (optional); keys JAN..DEC + ANN",
                },
            },
            "coverage": {
                "spatial": "Global gridded meteorology (MERRA-2 / GEOS-IT reanalysis).",
                "temporal": (
                    "Daily from 1981-01-01 to near-real-time; monthly from 1981; "
                    "custom climatology baselines from 1981 (default plugin baseline 1991-2020)."
                ),
            },
            "resolution": {
                "meteorology": "0.5° latitude × 0.625° longitude native MERRA-2/GEOS-IT grid",
                "solar": "1° × 1° (not used by this plugin)",
                "note": (
                    "Requested lat/lon resolves to the containing grid cell; the response "
                    "geometry shows the grid-cell centre and elevation."
                ),
            },
            "latency": (
                "GEOS-IT near-real-time values are appended with ~2 day latency; recent "
                "days/months can be fill (-999.0) until processed, and MERRA-2 "
                "climate-quality values replace near-real-time data within 2–3 months."
            ),
            "parameters": {
                code: {
                    "field_daily": PARAMETERS[code]["field"],
                    "field_monthly": _field_for(code, "monthly"),
                    "field_normals": _field_for(code, "normals"),
                    "units": PARAMETERS[code]["units"],
                    "long_name": PARAMETERS[code]["long_name"],
                }
                for code in DEFAULT_PARAMETERS
            },
            "limits": {
                "daily_days_max": MAX_DAILY_DAYS,
                "daily_default_days": DEFAULT_DAILY_DAYS,
                "monthly_years_max": MAX_MONTHLY_YEARS,
                "normals_years_max": MAX_NORMALS_YEARS,
                "parameters_max": len(DEFAULT_PARAMETERS),
                "response_bytes_max": MAX_BODY_BYTES,
                "fill_value": -999.0,
            },
            "settings": {"request_timeout_seconds": self._timeout()},
            "timeout_seconds": self._timeout(),
            "user_agent": USER_AGENT,
            "attribution": (
                "NASA POWER (NASA Langley Research Center) — https://power.larc.nasa.gov"
            ),
            "licence": {
                "data": (
                    "NASA POWER data are freely provided by NASA for use with attribution; "
                    "cite NASA POWER (https://power.larc.nasa.gov) and consult the POWER "
                    "website for terms."
                ),
                "code": "MIT",
            },
            "field_notes": {
                "daily": FIELD_NOTES_DAILY,
                "monthly": FIELD_NOTES_MONTHLY,
                "normals": FIELD_NOTES_NORMALS,
            },
            "caveats": [
                "Reanalysis/model data, not station measurements: values are grid-cell averages on a 0.5° latitude × 0.625° longitude grid (~50 km); local microclimates, elevation and station readings can differ.",
                "Historical/reanalysis data, not a forecast: use a weather forecast service for future conditions.",
                "Recent days/months can be missing (fill -999.0) until near-real-time processing; GEOS-IT values are replaced by MERRA-2 within 2–3 months and data can be revised.",
                "Upstream T2M_MAX/T2M_MIN for monthly and climatology endpoints are period extremes (highest/lowest daily value in the month or baseline), not average daily maximum/minimum; the plugin names them tmax_extreme_c/tmin_extreme_c.",
                "PRECTOTCORR is modelled bias-corrected precipitation; monthly/climatology values are mean daily rates (mm/day). Monthly precip_mm is derived by multiplying by calendar days.",
                "Gridded values are not suitable for site-specific engineering, legal, safety, insurance or medical decisions without local validation.",
            ],
            "notes": [
                "Verified live 2027-01-02: daily values are at properties.parameter.<PARAM>.<YYYYMMDD>; header.fill_value is -999.0; time-standard=UTC is accepted; recent days returned fill until processed.",
                "Verified live 2027-01-02: monthly start/end are years (YYYY); response includes months YYYYMM plus a YYYY13 annual aggregate; time-standard=UTC is accepted.",
                "Verified live 2027-01-02: /climatology/point accepts start/end baseline years (1991-2020 verified) and precomputed 2001-2025 without dates; keys are JAN..DEC + ANN; header time_standard is LST.",
                "/v1/places-style geocoding is not included: callers supply lat/lon; use maps, country-desk or time-desk for place lookup.",
                "No API key, telemetry, subprocesses or local files; calls contact only power.larc.nasa.gov over HTTPS.",
                "NASA POWER is the only data source; no Open-Meteo or other fallback is used.",
            ],
        }

    # -- daily ----------------------------------------------------------------

    def daily(
        self,
        lat: Any,
        lon: Any,
        *,
        start_date: Any = None,
        end_date: Any = None,
        parameters: Any = None,
    ) -> dict[str, Any]:
        lat_f = self._coordinate(lat, "lat", -90.0, 90.0)
        lon_f = self._coordinate(lon, "lon", -180.0, 180.0)
        params = self._parameters(parameters)
        start, end, _today = self._daily_dates(start_date, end_date)

        query = {
            "parameters": ",".join(params),
            "community": "RE",
            "longitude": lon_f,
            "latitude": lat_f,
            "start": start.strftime("%Y%m%d"),
            "end": end.strftime("%Y%m%d"),
            "format": "JSON",
            "time-standard": "UTC",
        }
        url = f"{API_BASE}/daily/point?{urllib.parse.urlencode(query, safe=',')}"
        payload = self._require_payload("daily", self._fetch_json("daily", url))
        series, _fill = self._series("daily", payload, params)

        days: list[dict[str, Any]] = []
        values: dict[str, list[float]] = {code: [] for code in params}
        requested = (end - start).days + 1
        with_data = 0
        missing_dates: list[str] = []
        cursor = start
        while cursor <= end:
            key = cursor.strftime("%Y%m%d")
            row = self._row_values(series, key, params, "daily")
            entry: dict[str, Any] = {"date": cursor.isoformat()}
            entry.update(row)
            any_value = False
            for code in params:
                field = _field_for(code, "daily")
                value = row.get(field)
                if value is not None:
                    any_value = True
                    values[code].append(float(value))
            if any_value:
                with_data += 1
            else:
                missing_dates.append(cursor.isoformat())
            days.append(entry)
            cursor += timedelta(days=1)

        summary: dict[str, Any] = {
            "days": len(days),
            "requested_days": requested,
            "days_with_data": with_data,
            "missing_days": requested - with_data,
        }
        summary_units: dict[str, str] = {}
        if "T2M_MAX" in params:
            summary["tmax_avg"] = _avg(values["T2M_MAX"])
            summary_units["tmax_avg"] = "C"
        if "T2M_MIN" in params:
            summary["tmin_avg"] = _avg(values["T2M_MIN"])
            summary_units["tmin_avg"] = "C"
        if "T2M" in params:
            summary["tmean_avg"] = _avg(values["T2M"])
            summary_units["tmean_avg"] = "C"
        if "PRECTOTCORR" in params:
            precip = values["PRECTOTCORR"]
            summary["precip_total_mm"] = round(sum(precip), 2) if precip else None
            summary["precip_days"] = len(precip)
            summary_units["precip_total_mm"] = "mm"
        if "RH2M" in params:
            summary["humidity_avg"] = _avg(values["RH2M"])
            summary_units["humidity_avg"] = "%"
        if "WS2M" in params:
            summary["wind_avg"] = _avg(values["WS2M"])
            summary_units["wind_avg"] = "m/s"

        notes = [
            "NASA POWER daily reanalysis values are grid-cell averages, not station observations.",
        ]
        if summary["missing_days"]:
            notes.append(
                f"{summary['missing_days']} day(s) had only fill values (recent dates may lag near-real-time processing)."
            )

        return {
            "ok": True,
            "plugin": "climate-desk",
            "lat": lat_f,
            "lon": lon_f,
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "parameters": params,
            "days": days,
            "summary": summary,
            "summary_units": summary_units,
            "missing_dates": missing_dates,
            "field_notes": {k: v for k, v in FIELD_NOTES_DAILY.items() if k in days[0]} if days else {},
            "grid_cell": self._grid_cell(payload),
            "source": "NASA POWER",
            "upstream_sources": self._upstream_sources(payload),
            "time_standard": _clean(self._header_value(payload, "time_standard")) or "UTC",
            "verified_on": VERIFIED_ON,
            "attribution": "NASA POWER — https://power.larc.nasa.gov",
            "notes": notes,
        }

    # -- monthly --------------------------------------------------------------

    def monthly(
        self,
        lat: Any,
        lon: Any,
        *,
        year: Any = None,
        start_year: Any = None,
        end_year: Any = None,
        parameters: Any = None,
    ) -> dict[str, Any]:
        lat_f = self._coordinate(lat, "lat", -90.0, 90.0)
        lon_f = self._coordinate(lon, "lon", -180.0, 180.0)
        params = self._parameters(parameters)
        start_y, end_y = self._monthly_years(year, start_year, end_year)

        query = {
            "parameters": ",".join(params),
            "community": "RE",
            "longitude": lon_f,
            "latitude": lat_f,
            "start": start_y,
            "end": end_y,
            "format": "JSON",
            "time-standard": "UTC",
        }
        url = f"{API_BASE}/monthly/point?{urllib.parse.urlencode(query, safe=',')}"
        payload = self._require_payload("monthly", self._fetch_json("monthly", url))
        series, _fill = self._series("monthly", payload, params)

        months: list[dict[str, Any]] = []
        annual: list[dict[str, Any]] = []
        months_with_data = 0
        for y in range(start_y, end_y + 1):
            for month in range(1, 13):
                key = f"{y}{month:02d}"
                row = self._row_values(
                    series, key, params, "monthly", year=y, month=month
                )
                entry: dict[str, Any] = {"month": f"{y}-{month:02d}"}
                entry.update(row)
                if self._row_has_data(row):
                    months_with_data += 1
                months.append(entry)
            annual_key = f"{y}13"
            annual_row = self._row_values(
                series, annual_key, params, "monthly_annual", year=y
            )
            annual_entry: dict[str, Any] = {"year": str(y)}
            annual_entry.update(annual_row)
            annual.append(annual_entry)

        total_months = len(months)
        missing_months = total_months - months_with_data
        notes = [
            "NASA POWER monthly values are grid-cell reanalysis averages, not station observations.",
            "Monthly precip_mm is derived from upstream PRECTOTCORR mean daily rate (mm/day) × calendar days; upstream rate is preserved as precip_mm_per_day.",
            "Monthly T2M_MAX/T2M_MIN are period extremes (highest/lowest daily value in the month), exposed as tmax_extreme_c/tmin_extreme_c.",
        ]
        if missing_months:
            notes.append(
                f"{missing_months} month(s) had only fill values (recent months may lag processing)."
            )

        return {
            "ok": True,
            "plugin": "climate-desk",
            "lat": lat_f,
            "lon": lon_f,
            "start_year": start_y,
            "end_year": end_y,
            "parameters": params,
            "months": months,
            "annual": annual,
            "summary": {
                "months": total_months,
                "months_with_data": months_with_data,
                "missing_months": missing_months,
            },
            "field_notes": {
                k: v for k, v in FIELD_NOTES_MONTHLY.items() if k in (months[0] if months else {})
            },
            "grid_cell": self._grid_cell(payload),
            "source": "NASA POWER",
            "upstream_sources": self._upstream_sources(payload),
            "time_standard": _clean(self._header_value(payload, "time_standard")) or "UTC",
            "verified_on": VERIFIED_ON,
            "attribution": "NASA POWER — https://power.larc.nasa.gov",
            "notes": notes,
        }

    # -- normals / climatology ------------------------------------------------

    def normals(
        self,
        lat: Any,
        lon: Any,
        *,
        baseline_start: Any = None,
        baseline_end: Any = None,
        parameters: Any = None,
    ) -> dict[str, Any]:
        lat_f = self._coordinate(lat, "lat", -90.0, 90.0)
        lon_f = self._coordinate(lon, "lon", -180.0, 180.0)
        params = self._parameters(parameters)
        start_y, end_y = self._normals_years(baseline_start, baseline_end)

        query = {
            "parameters": ",".join(params),
            "community": "RE",
            "longitude": lon_f,
            "latitude": lat_f,
            "start": start_y,
            "end": end_y,
            "format": "JSON",
        }
        url = f"{API_BASE}/climatology/point?{urllib.parse.urlencode(query, safe=',')}"
        payload = self._require_payload("climatology", self._fetch_json("climatology", url))
        series, _fill = self._series("climatology", payload, params)

        months: list[dict[str, Any]] = []
        for month_name in _MONTHS:
            row = self._row_values(series, month_name, params, "normals")
            entry: dict[str, Any] = {"month": month_name}
            entry.update(row)
            months.append(entry)
        annual_row = self._row_values(series, "ANN", params, "normals")
        annual = dict(annual_row)

        baseline = f"{start_y}-{end_y}"
        header_range = _clean(self._header_value(payload, "range"))
        notes = [
            "NASA POWER climatologies are grid-cell reanalysis baselines, not station normals.",
            "T2M_MAX/T2M_MIN climatology values are period extremes (highest/lowest daily value in the baseline), exposed as tmax_extreme_c/tmin_extreme_c — not average daily maximum/minimum.",
            "Monthly/climatology PRECTOTCORR is a mean daily precipitation rate (mm/day); multiply by calendar days to estimate a monthly total.",
            "Climatology header time_standard is reported as LST by POWER (unlike the daily/monthly calls, which request UTC).",
        ]
        messages = self._messages(payload)
        if messages:
            notes.extend(messages)

        return {
            "ok": True,
            "plugin": "climate-desk",
            "lat": lat_f,
            "lon": lon_f,
            "baseline": baseline,
            "baseline_start": start_y,
            "baseline_end": end_y,
            "parameters": params,
            "months": months,
            "annual": annual,
            "field_notes": {
                k: v for k, v in FIELD_NOTES_NORMALS.items() if k in (months[0] if months else {})
            },
            "grid_cell": self._grid_cell(payload),
            "source": "NASA POWER",
            "upstream_sources": self._upstream_sources(payload),
            "time_standard": _clean(self._header_value(payload, "time_standard")) or "LST",
            "header_range": header_range,
            "verified_on": VERIFIED_ON,
            "attribution": "NASA POWER — https://power.larc.nasa.gov",
            "notes": notes,
        }
