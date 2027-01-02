"""Sun, Moon and ISS sky data for Eva.

Sources (all keyless, verified live 2027-01-02)
------------------------------------------------
- USNO Astronomical Applications Department "Complete Sun and Moon Data for One
  Day": ``GET https://aa.usno.navy.mil/api/rstt/oneday?date=YYYY-MM-DD&coords=lat,lon&tz=0``
  Returns GeoJSON with ``properties.data`` holding an object (not a text table):
  ``{apiversion, geometry:{coordinates:[lon,lat]}, properties:{data:{sundata:[{phen,time}],
  moondata:[...], curphase, fracillum, day, month, year, tz}}, type:"Feature"}``.
  Polar day/night are reported as ``"Object continuously above/below the Horizon"``
  entries whose ``time`` is null; there is no Rise/Set then. Invalid input returns
  HTTP 400 ``{"error": "..."}``. Dates are limited to 1700-2100; ``tz`` is
  east-positive local time minus UT1 in hours (-12..+14).
- USNO "Dates of Primary Phases of the Moon":
  ``GET https://aa.usno.navy.mil/api/moon/phases/date?date=YYYY-MM-DD&nump=N``
  (nump 1-99) returns ``{apiversion, day, month, numphases, phasedata:[{phase, year,
  month, day, time}], year}``. Phase times are in Universal Time and have minute
  precision ("HH:MM").
- Fallback sunrise/sunset: ``GET https://api.sunrise-sunset.org/json?lat=&lng=&date=&formatted=0``
  returns ``{results:{sunrise, sunset, solar_noon, day_length, civil_twilight_begin,
  civil_twilight_end, ...}, status:"OK", tzid:"UTC"}``. On polar day/night it returns
  placeholder ``1970-01-01T00:00:00/01+00:00`` timestamps and ``day_length: 0`` while
  still reporting ``status: "OK"``, so placeholders are normalised to null.
- ISS primary: ``http://api.open-notify.org/iss-now.json`` returns
  ``{iss_position:{latitude, longitude}, timestamp, message:"success"}``. HTTPS on
  api.open-notify.org was unreachable when verified 2027-01-02 (connection refused),
  so the exact HTTP URL is explicitly allowlisted (``allow_http_iss``). The
  ``astros.json`` endpoint is NOT used: its crew list was stale (still listing 2024
  crews) when verified 2027-01-02.
- ISS fallback: ``https://api.wheretheiss.at/v1/satellites/25544`` returns
  ``{latitude, longitude, altitude, velocity, visibility, timestamp, units:"kilometers"}``
  over HTTPS.

Moon phase name, age and illumination are computed locally from the bracketing USNO
new-moon times at 12:00 UTC on the requested date (cosine illumination model). If
USNO is unavailable they fall back to a mean synodic month from the 2000-01-06 18:14
UTC reference new moon and the result is labelled ``local_approximation``.

Transport: Python standard library only (``urllib`` over HTTPS, except the single
explicitly allowlisted keyless HTTP Open Notify URL, with timeouts, urlencode and a
descriptive User-Agent). The store accepts an injected ``fetcher(url, headers)``
returning decoded JSON so offline tests never touch the network. No files, cache,
telemetry, subprocesses or extra dependencies.
"""
from __future__ import annotations

import json
import math
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, date as date_cls, datetime, time as time_cls, timedelta, timezone
from typing import Any, Callable

PLUGIN_NAME = "sky-desk"
PLUGIN_VERSION = "0.1.0"
TOOLSET = "sky-desk"
VERIFIED_ON = "2027-01-02"
USER_AGENT = (
    "EvaSkyDesk/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
)

USNO_HOST = "aa.usno.navy.mil"
USNO_ONEDAY_URL = "https://aa.usno.navy.mil/api/rstt/oneday"
USNO_PHASES_URL = "https://aa.usno.navy.mil/api/moon/phases/date"
SUNRISE_SUNSET_URL = "https://api.sunrise-sunset.org/json"
OPEN_NOTIFY_ISS_URL = "http://api.open-notify.org/iss-now.json"
OPEN_NOTIFY_HTTPS_URL = "https://api.open-notify.org/iss-now.json"
OPEN_NOTIFY_ASTROS_URL = "http://api.open-notify.org/astros.json"
WHERETHEISS_URL = "https://api.wheretheiss.at/v1/satellites/25544"

MAX_BODY_BYTES = 2 * 1024 * 1024
DEFAULT_TIMEOUT_SECONDS = 15
MIN_TIMEOUT_SECONDS = 1
MAX_TIMEOUT_SECONDS = 60
MIN_YEAR = 1700
MAX_YEAR = 2100
MIN_TZ_HOURS = -12.0
MAX_TZ_HOURS = 14.0
MOON_LOOKBACK_DAYS = 40
MOON_PHASE_REQUEST_COUNT = 12

SYNODIC_MONTH_DAYS = 29.530588853
REFERENCE_NEW_MOON = datetime(2000, 1, 6, 18, 14, tzinfo=UTC)

DEFAULTS: dict[str, Any] = {
    "request_timeout_seconds": DEFAULT_TIMEOUT_SECONDS,
    "allow_http_iss": True,
}

SUN_DEFINITION_NOTE = (
    "Sunrise/sunset follow the USNO convention: the upper edge of the Sun's disk is on "
    "the horizon with average atmospheric refraction and an observer at sea level on "
    "level terrain. Elevation, terrain, weather and unusual refraction can shift actual "
    "times by minutes; treat rise/set times as approximate for photography or travel."
)
SUN_TIME_NOTE = (
    "All *_utc times are UTC ISO-8601. *_local times use the fixed timezone offset "
    "supplied (east-positive hours, no DST rules). The date is the UTC calendar date "
    "used for the primary request, so local times can fall on the neighbouring day."
)
POLAR_DAY_NOTE = (
    "Sun is continuously above the horizon on this date: there is no sunrise or sunset "
    "and day_length_minutes is 1440."
)
POLAR_NIGHT_NOTE = (
    "Sun is continuously below the horizon on this date: there is no sunrise or sunset "
    "and day_length_minutes is 0."
)
MOON_NOTE = (
    "Phase name, age_days and illumination_percent are computed locally for 12:00 UTC on "
    "the requested date from the bracketing USNO new-moon times (cosine illumination "
    "model); illumination can differ by a few percentage points from USNO's fracillum. "
    "next_full/next_new are USNO primary-phase times in UTC with minute precision."
)
MOON_FALLBACK_NOTE = (
    "USNO moon phases were unavailable, so phase values use a mean synodic month "
    "(29.530588853 days) from the 2000-01-06 18:14 UTC reference new moon. Phase times "
    "can be off by roughly half a day to a day and illumination by a few percent."
)
ISS_NOTE = (
    "Position is the ISS sub-satellite point (decimal degrees, east-positive longitude) "
    "at the source timestamp. The ISS moves about 7.7 km/s, so a fetched position is "
    "already stale; this is not a pass or visibility prediction. visibility (when "
    "reported) says whether the satellite is sunlit, not whether it can be seen from "
    "your location."
)
OPEN_NOTIFY_HTTP_NOTE = (
    "Source is the keyless Open Notify iss-now endpoint over plain HTTP: Open Notify's "
    "HTTPS endpoint was unreachable when verified 2027-01-02. Only this exact URL is "
    "allowlisted over HTTP; set allow_http_iss=false to require HTTPS (wheretheiss.at)."
)
WHERETHEISS_NOTE = (
    "Source is wheretheiss.at over HTTPS (public keyless service; keep requests to about "
    "one per second at most)."
)
ISS_ASTROS_NOTE = (
    "Open Notify astros.json is not used: its crew list was stale (still listing 2024 "
    "crews) when verified 2027-01-02, so no people-in-space data is exposed."
)

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_HHMM_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")

Fetcher = Callable[[str, dict[str, str]], Any]


class SkyDeskError(RuntimeError):
    """An expected failure returned to the model as a ToolError."""

    def __init__(
        self, message: str, *, reason: str = "error", status: int | None = None
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status


# -- small helpers ------------------------------------------------------------


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _int(value: Any) -> int | None:
    number = _num(value)
    if number is None or not float(number).is_integer():
        return None
    return int(number)


def _iso_utc(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _iso_from_ts(ts: float) -> str:
    return _iso_utc(datetime.fromtimestamp(float(ts), tz=UTC))


def _iso_local(dt: datetime, tz_hours: float) -> str:
    if tz_hours == 0:
        return _iso_utc(dt)
    local = dt.astimezone(timezone(timedelta(hours=tz_hours)))
    return local.isoformat(timespec="seconds")


def _parse_iso(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _coord_text(value: float) -> str:
    text = f"{float(value):.6f}".rstrip("0").rstrip(".")
    if text in ("", "-0"):
        return "0"
    return text


def _parse_hhmm(raw: Any) -> tuple[int, int] | None:
    if not isinstance(raw, str):
        return None
    match = _HHMM_RE.match(raw.strip())
    if match is None:
        return None
    return int(match.group(1)), int(match.group(2))


def _date_text(value: Any, *, clock: Callable[[], float]) -> str:
    """Validate a YYYY-MM-DD date or default to today's UTC date."""
    if value is None:
        return datetime.fromtimestamp(float(clock()), tz=UTC).strftime("%Y-%m-%d")
    if not isinstance(value, str):
        raise SkyDeskError("date must be YYYY-MM-DD text", reason="invalid_arguments")
    text = value.strip()
    if not text:
        return datetime.fromtimestamp(float(clock()), tz=UTC).strftime("%Y-%m-%d")
    if not _DATE_RE.fullmatch(text):
        raise SkyDeskError(
            "date must be in YYYY-MM-DD format (e.g. 2027-01-02).",
            reason="invalid_arguments",
        )
    try:
        parsed = date_cls.fromisoformat(text)
    except ValueError as exc:
        raise SkyDeskError(
            f"date is not a real calendar date: {text}.",
            reason="invalid_arguments",
        ) from exc
    if not MIN_YEAR <= parsed.year <= MAX_YEAR:
        raise SkyDeskError(
            f"date must be between {MIN_YEAR}-01-01 and {MAX_YEAR}-12-31 "
            "(the USNO API range).",
            reason="invalid_arguments",
        )
    return parsed.isoformat()


# -- astronomy helpers --------------------------------------------------------


def _phase_name_for_illumination(illumination_percent: float, angle: float) -> str:
    """Name the phase using USNO curphase-style thresholds.

    USNO's one-day ``curphase`` labels the day New Moon at ~0% illuminated, Full
    Moon at ~100%, First/Last Quarter at ~50%, and otherwise waxing/waning
    crescent or gibbous. Mirrored here so the names track USNO's own wording
    (e.g. 2027-01-08 is New Moon at 0%, 2027-01-09 is Waxing Crescent at 2%).
    """
    illum = round(illumination_percent)
    waxing = (angle % 360.0) < 180.0
    if illum <= 0:
        return "New Moon"
    if illum >= 100:
        return "Full Moon"
    if illum == 50:
        return "First Quarter" if waxing else "Last Quarter"
    if illum < 50:
        return "Waxing Crescent" if waxing else "Waning Crescent"
    return "Waxing Gibbous" if waxing else "Waning Gibbous"


_PRINCIPAL_PHASE_ANGLES = {
    "new moon": 0.0,
    "first quarter": 90.0,
    "full moon": 180.0,
    "last quarter": 270.0,
}


def _interpolated_phase_angle(
    target: datetime, phases: list[tuple[str, datetime]]
) -> float | None:
    """Estimate the phase angle by interpolating between bracketing principal phases.

    Lunar motion is not uniform in time, so linear interpolation of the angle
    between consecutive USNO primary phases is more accurate than treating the
    time since new moon as a fraction of 360 degrees.
    """
    points: list[tuple[datetime, float]] = []
    for name, when in phases:
        angle = _PRINCIPAL_PHASE_ANGLES.get(name.casefold())
        if angle is not None:
            points.append((when, angle))
    points.sort(key=lambda item: item[0])
    before = [point for point in points if point[0] <= target]
    after = [point for point in points if point[0] > target]
    if not before or not after:
        return None
    prev_time, prev_angle = before[-1]
    next_time, next_angle = after[0]
    if next_angle <= prev_angle:
        next_angle += 360.0
    span = (next_time - prev_time).total_seconds()
    if span <= 0:
        return None
    fraction = (target - prev_time).total_seconds() / span
    return (prev_angle + (next_angle - prev_angle) * fraction) % 360.0


def _moon_metrics(
    target: datetime,
    previous_new: datetime,
    next_new: datetime,
    phases: list[tuple[str, datetime]] | None = None,
) -> dict[str, Any]:
    """Compute phase name, age, illumination and next full from bracketing new moons."""
    span = (next_new - previous_new).total_seconds()
    elapsed = (target - previous_new).total_seconds()
    fraction = elapsed / span if span > 0 else 0.0
    fraction = min(1.0, max(0.0, fraction))
    age_days = elapsed / 86400.0
    angle = _interpolated_phase_angle(target, phases or [])
    if angle is None:
        angle = fraction * 360.0
    illumination = (1.0 - math.cos(math.radians(angle))) / 2.0 * 100.0
    return {
        "phase_name": _phase_name_for_illumination(illumination, angle),
        "illumination_percent": round(illumination, 1),
        "age_days": round(age_days, 1),
    }


def _solar_declination_deg(day: date_cls) -> float:
    """Cooper's approximation of solar declination in degrees (good to ~0.5 deg)."""
    n = day.timetuple().tm_yday
    return 23.45 * math.sin(math.radians(360.0 / 365.0 * (284 + n)))


def _approx_polar_state(day: date_cls, lat: float) -> str:
    """Approximate whether the sun stays up or down all day: 'day' or 'night'."""
    elevation = 90.0 - abs(float(lat) - _solar_declination_deg(day))
    return "day" if elevation > 0.0 else "night"


# -- store --------------------------------------------------------------------


class SkyDeskStore:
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

    # -- settings ------------------------------------------------------------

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
        raw_value = self._setting(key)
        raw = _num(raw_value)
        if raw is None or isinstance(raw_value, bool) or not float(raw).is_integer():
            value = default
        else:
            value = int(raw)
        return max(low, min(high, value))

    def _bool_setting(self, key: str, default: bool) -> bool:
        raw = self._setting(key)
        if isinstance(raw, bool):
            return raw
        if isinstance(raw, str):
            text = raw.strip().lower()
            if text in ("1", "true", "yes", "on"):
                return True
            if text in ("0", "false", "no", "off"):
                return False
        return default

    def _timeout_seconds(self) -> float:
        return float(
            self._int_setting(
                "request_timeout_seconds",
                DEFAULT_TIMEOUT_SECONDS,
                MIN_TIMEOUT_SECONDS,
                MAX_TIMEOUT_SECONDS,
            )
        )

    # -- HTTP ----------------------------------------------------------------

    def _check_url(self, url: str, *, allow_http_iss: bool) -> None:
        """Only allow the fixed public endpoints this plugin is written against."""
        try:
            parsed = urllib.parse.urlsplit(url)
            port = parsed.port
        except ValueError as exc:
            raise SkyDeskError(
                "refusing request to an unexpected URL", reason="invalid_arguments"
            ) from exc
        if (
            not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or port not in (None, 443)
            or parsed.fragment
        ):
            raise SkyDeskError(
                "refusing request to an unexpected URL", reason="invalid_arguments"
            )
        host = parsed.hostname.lower()
        path = parsed.path or ""
        scheme = parsed.scheme
        allowed = False
        if scheme == "https" and host == USNO_HOST:
            allowed = path in ("/api/rstt/oneday", "/api/moon/phases/date")
        elif scheme == "https" and host == "api.sunrise-sunset.org":
            allowed = path == "/json"
        elif scheme == "https" and host == "api.wheretheiss.at":
            allowed = path == "/v1/satellites/25544"
        elif (
            allow_http_iss
            and scheme == "http"
            and host == "api.open-notify.org"
            and path == "/iss-now.json"
        ):
            allowed = port in (None, 80)
        if not allowed:
            raise SkyDeskError(
                "refusing request to an unexpected URL", reason="invalid_arguments"
            )

    @staticmethod
    def _http_detail(exc: urllib.error.HTTPError) -> str | None:
        try:
            raw = exc.read(4096)
        except Exception:
            return None
        if not raw:
            return None
        try:
            payload = json.loads(raw.decode("utf-8", "replace"))
        except (ValueError, TypeError):
            text = raw.decode("utf-8", "replace").strip()
            return " ".join(text.split())[:200] or None
        if isinstance(payload, dict):
            for key in ("error", "message", "detail"):
                value = payload.get(key)
                if isinstance(value, str) and value.strip():
                    return " ".join(value.split())[:200]
        return None

    def _fetch_json(
        self, source: str, url: str, *, allow_http_iss: bool = False
    ) -> Any:
        self._check_url(url, allow_http_iss=allow_http_iss)
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if self._fetcher is not None:
            try:
                return self._fetcher(url, headers)
            except SkyDeskError:
                raise
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise SkyDeskError(
                    f"{source}: request failed ({type(exc).__name__})",
                    reason="network",
                ) from exc

        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(
                request, timeout=self._timeout_seconds()
            ) as response:
                body = response.read(MAX_BODY_BYTES + 1)
        except SkyDeskError:
            raise
        except urllib.error.HTTPError as exc:
            code = int(exc.code)
            detail = self._http_detail(exc)
            message = f"{source}: HTTP {code}"
            if detail:
                message += f" ({detail})"
            if code == 429:
                message += " — rate limited, wait before retrying"
                reason = "rate_limited"
            elif code == 404:
                message += " — not found"
                reason = "not_found"
            elif code in (401, 403):
                message += " — access denied"
                reason = "http"
            elif code >= 500:
                message += " — upstream server error"
                reason = "http"
            else:
                reason = "http"
            raise SkyDeskError(message, reason=reason, status=code) from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise SkyDeskError(
                f"{source}: network error ({type(exc).__name__})",
                reason="network",
            ) from exc
        if len(body) > MAX_BODY_BYTES:
            raise SkyDeskError(f"{source}: response too large", reason="too_large")
        try:
            return json.loads(body.decode("utf-8", "replace"))
        except (ValueError, TypeError) as exc:
            raise SkyDeskError(
                f"{source}: response was not valid JSON",
                reason="bad_upstream_response",
            ) from exc

    # -- argument validation --------------------------------------------------

    def _lat_lon(self, lat: Any, lon: Any) -> tuple[float, float]:
        lat_num = _num(lat)
        lon_num = _num(lon)
        if lat_num is None or lon_num is None:
            raise SkyDeskError(
                "lat and lon must be finite numbers in decimal degrees",
                reason="invalid_arguments",
            )
        if not -90.0 <= lat_num <= 90.0:
            raise SkyDeskError(
                "lat must be between -90 and 90 degrees.", reason="invalid_arguments"
            )
        if not -180.0 <= lon_num <= 180.0:
            raise SkyDeskError(
                "lon must be between -180 and 180 degrees (east-positive).",
                reason="invalid_arguments",
            )
        return lat_num, lon_num

    def _tz_offset(self, timezone_hours: Any) -> float:
        if timezone_hours is None:
            return 0.0
        tz = _num(timezone_hours)
        if tz is None:
            raise SkyDeskError(
                "timezone must be a finite number of hours from UTC.",
                reason="invalid_arguments",
            )
        if not MIN_TZ_HOURS <= tz <= MAX_TZ_HOURS:
            raise SkyDeskError(
                f"timezone must be between {MIN_TZ_HOURS:g} and {MAX_TZ_HOURS:g} "
                "hours from UTC (east-positive).",
                reason="invalid_arguments",
            )
        return tz

    # -- sun ------------------------------------------------------------------

    def _sun_usno(
        self, lat: float, lon: float, date_text: str
    ) -> tuple[dict[str, datetime | None], bool, bool]:
        params = urllib.parse.urlencode(
            {
                "date": date_text,
                "coords": f"{_coord_text(lat)},{_coord_text(lon)}",
                "tz": "0",
            }
        )
        url = f"{USNO_ONEDAY_URL}?{params}"
        payload = self._fetch_json("USNO rise/set", url)
        if not isinstance(payload, dict):
            raise SkyDeskError(
                "USNO rise/set: unexpected response format",
                reason="bad_upstream_response",
            )
        properties = payload.get("properties")
        data = properties.get("data") if isinstance(properties, dict) else None
        if not isinstance(data, dict):
            raise SkyDeskError(
                "USNO rise/set: unexpected response format (properties.data is not "
                "an object)",
                reason="bad_upstream_response",
            )
        sundata = data.get("sundata")
        if not isinstance(sundata, list) or not sundata:
            raise SkyDeskError(
                "USNO rise/set: response did not include sundata",
                reason="bad_upstream_response",
            )
        day = date_cls.fromisoformat(date_text)
        events: dict[str, datetime | None] = {
            "sunrise": None,
            "sunset": None,
            "solar_noon": None,
            "civil_twilight_begin": None,
            "civil_twilight_end": None,
        }
        phen_map = {
            "rise": "sunrise",
            "set": "sunset",
            "upper transit": "solar_noon",
            "begin civil twilight": "civil_twilight_begin",
            "end civil twilight": "civil_twilight_end",
        }
        polar_day = False
        polar_night = False
        seen = 0
        for entry in sundata:
            if not isinstance(entry, dict):
                continue
            phen = _clean(entry.get("phen"))
            if not phen:
                continue
            seen += 1
            key = phen.casefold()
            if key in phen_map:
                hhmm = _parse_hhmm(entry.get("time"))
                if hhmm is not None:
                    events[phen_map[key]] = datetime(
                        day.year,
                        day.month,
                        day.day,
                        hhmm[0],
                        hhmm[1],
                        tzinfo=UTC,
                    )
                continue
            if "continuously above the horizon" in key:
                polar_day = True
            elif "continuously below the horizon" in key:
                polar_night = True
        if not seen:
            raise SkyDeskError(
                "USNO rise/set: response contained no usable sun events",
                reason="bad_upstream_response",
            )
        if not any(value is not None for value in events.values()) and not (
            polar_day or polar_night
        ):
            raise SkyDeskError(
                "USNO rise/set: response contained no sunrise, sunset, transit or "
                "polar status",
                reason="bad_upstream_response",
            )
        return events, polar_day, polar_night

    def _sun_fallback(
        self, lat: float, lon: float, date_text: str
    ) -> tuple[dict[str, datetime | None], bool, bool, float | None]:
        params = urllib.parse.urlencode(
            {
                "lat": _coord_text(lat),
                "lng": _coord_text(lon),
                "date": date_text,
                "formatted": "0",
            }
        )
        url = f"{SUNRISE_SUNSET_URL}?{params}"
        payload = self._fetch_json("sunrise-sunset.org", url)
        if not isinstance(payload, dict):
            raise SkyDeskError(
                "sunrise-sunset.org: unexpected response format",
                reason="bad_upstream_response",
            )
        status = _clean(payload.get("status"))
        if status != "OK":
            raise SkyDeskError(
                f"sunrise-sunset.org rejected the request ({status or 'no status'})",
                reason="bad_upstream_response",
            )
        results = payload.get("results")
        if not isinstance(results, dict):
            raise SkyDeskError(
                "sunrise-sunset.org: response did not include results",
                reason="bad_upstream_response",
            )

        def result_time(key: str) -> datetime | None:
            raw = results.get(key)
            if raw is None:
                return None
            if not isinstance(raw, str):
                raise SkyDeskError(
                    f"sunrise-sunset.org: {key} is not a timestamp",
                    reason="bad_upstream_response",
                )
            parsed = _parse_iso(raw)
            if parsed is None:
                raise SkyDeskError(
                    f"sunrise-sunset.org: unparseable {key} timestamp",
                    reason="bad_upstream_response",
                )
            # Polar day/night placeholders are emitted as 1970-01-01T00:00:00/01Z.
            if parsed.year <= 1970:
                return None
            return parsed

        events: dict[str, datetime | None] = {
            "sunrise": result_time("sunrise"),
            "sunset": result_time("sunset"),
            "solar_noon": result_time("solar_noon"),
            "civil_twilight_begin": result_time("civil_twilight_begin"),
            "civil_twilight_end": result_time("civil_twilight_end"),
        }
        polar_day = False
        polar_night = False
        day_length_minutes: float | None = None
        sunrise, sunset = events["sunrise"], events["sunset"]
        if sunrise is not None and sunset is not None:
            seconds = (sunset - sunrise).total_seconds()
            if seconds >= 0:
                day_length_minutes = round(seconds / 60.0, 1)
        elif sunrise is None and sunset is None:
            if events["solar_noon"] is None:
                raise SkyDeskError(
                    "sunrise-sunset.org: response contained no usable solar events",
                    reason="bad_upstream_response",
                )
            state = _approx_polar_state(date_cls.fromisoformat(date_text), lat)
            if state == "day":
                polar_day = True
                day_length_minutes = 1440.0
            else:
                polar_night = True
                day_length_minutes = 0.0
        if day_length_minutes is None:
            raw_length = _num(results.get("day_length"))
            if raw_length is not None and raw_length > 0:
                day_length_minutes = round(raw_length / 60.0, 1)
        return events, polar_day, polar_night, day_length_minutes

    def sun(
        self,
        *,
        lat: Any,
        lon: Any,
        date: Any = None,
        timezone: Any = 0.0,
    ) -> dict[str, Any]:
        lat_num, lon_num = self._lat_lon(lat, lon)
        tz = self._tz_offset(timezone)
        date_text = _date_text(date, clock=self._clock)
        fetched_at = _iso_from_ts(self._clock())
        fallback_from: str | None = None
        notes: list[str] = []
        try:
            events, polar_day, polar_night = self._sun_usno(lat_num, lon_num, date_text)
            source = "usno"
            precision = "minute"
            day_length_minutes: float | None = None
            if events.get("sunrise") is not None and events.get("sunset") is not None:
                seconds = (
                    events["sunset"] - events["sunrise"]  # type: ignore[operator]
                ).total_seconds()
                if seconds >= 0:
                    day_length_minutes = round(seconds / 60.0, 1)
            elif polar_day:
                day_length_minutes = 1440.0
            elif polar_night:
                day_length_minutes = 0.0
        except SkyDeskError as primary_exc:
            if primary_exc.reason == "invalid_arguments":
                raise
            try:
                events, polar_day, polar_night, day_length_minutes = (
                    self._sun_fallback(lat_num, lon_num, date_text)
                )
            except SkyDeskError as fallback_exc:
                raise SkyDeskError(
                    f"Sun data unavailable: USNO failed ({primary_exc}); "
                    f"sunrise-sunset.org fallback failed ({fallback_exc}).",
                    reason=fallback_exc.reason,
                    status=fallback_exc.status,
                ) from fallback_exc
            source = "sunrise-sunset.org"
            precision = "second"
            fallback_from = f"usno: {primary_exc}"
            notes.append(
                "USNO was unavailable, so these times come from sunrise-sunset.org "
                "(seconds precision, same upper-limb/refraction convention assumed)."
            )

        if polar_day:
            notes.append(POLAR_DAY_NOTE)
        elif polar_night:
            notes.append(POLAR_NIGHT_NOTE)
        notes.extend([SUN_DEFINITION_NOTE, SUN_TIME_NOTE])

        def utc(key: str) -> str | None:
            value = events.get(key)
            return _iso_utc(value) if value is not None else None

        def local(key: str) -> str | None:
            value = events.get(key)
            return _iso_local(value, tz) if value is not None else None

        return {
            "ok": True,
            "source": source,
            "fallback_from": fallback_from,
            "date": date_text,
            "lat": lat_num,
            "lon": lon_num,
            "timezone_offset_hours": tz,
            "sunrise_utc": utc("sunrise"),
            "sunset_utc": utc("sunset"),
            "solar_noon_utc": utc("solar_noon"),
            "sunrise_local": local("sunrise"),
            "sunset_local": local("sunset"),
            "solar_noon_local": local("solar_noon"),
            "day_length_minutes": day_length_minutes,
            "civil_twilight_begin": utc("civil_twilight_begin"),
            "civil_twilight_end": utc("civil_twilight_end"),
            "civil_twilight_begin_utc": utc("civil_twilight_begin"),
            "civil_twilight_end_utc": utc("civil_twilight_end"),
            "civil_twilight_begin_local": local("civil_twilight_begin"),
            "civil_twilight_end_local": local("civil_twilight_end"),
            "polar_day": polar_day,
            "polar_night": polar_night,
            "precision": precision,
            "fetched_at": fetched_at,
            "note": SUN_DEFINITION_NOTE,
            "notes": notes,
        }

    # -- moon -----------------------------------------------------------------

    def _moon_usno(self, date_text: str) -> dict[str, Any]:
        day = date_cls.fromisoformat(date_text)
        target = datetime(day.year, day.month, day.day, 12, 0, tzinfo=UTC)
        start = day - timedelta(days=MOON_LOOKBACK_DAYS)
        if start.year < MIN_YEAR:
            start = date_cls(MIN_YEAR, 1, 1)
        params = urllib.parse.urlencode(
            {"date": start.isoformat(), "nump": str(MOON_PHASE_REQUEST_COUNT)}
        )
        url = f"{USNO_PHASES_URL}?{params}"
        payload = self._fetch_json("USNO moon phases", url)
        if not isinstance(payload, dict):
            raise SkyDeskError(
                "USNO moon phases: unexpected response format",
                reason="bad_upstream_response",
            )
        phasedata = payload.get("phasedata")
        if not isinstance(phasedata, list) or not phasedata:
            raise SkyDeskError(
                "USNO moon phases: response did not include phasedata",
                reason="bad_upstream_response",
            )
        phases: list[tuple[str, datetime]] = []
        for entry in phasedata:
            if not isinstance(entry, dict):
                continue
            name = _clean(entry.get("phase"))
            hhmm = _parse_hhmm(entry.get("time"))
            year = _int(entry.get("year"))
            month = _int(entry.get("month"))
            dom = _int(entry.get("day"))
            if name is None or hhmm is None or None in (year, month, dom):
                continue
            try:
                when = datetime(
                    int(year), int(month), int(dom), hhmm[0], hhmm[1], tzinfo=UTC
                )
            except ValueError:
                continue
            phases.append((name, when))
        if not phases:
            raise SkyDeskError(
                "USNO moon phases: response contained no usable phase entries",
                reason="bad_upstream_response",
            )
        new_moons = [when for name, when in phases if name.casefold() == "new moon"]
        full_moons = [when for name, when in phases if name.casefold() == "full moon"]
        previous_new = max((when for when in new_moons if when <= target), default=None)
        next_new = min((when for when in new_moons if when > target), default=None)
        next_full = min((when for when in full_moons if when > target), default=None)
        if previous_new is None or next_new is None or next_full is None:
            raise SkyDeskError(
                "USNO moon phases: response did not bracket the date with new and "
                "full moons",
                reason="bad_upstream_response",
            )
        metrics = _moon_metrics(target, previous_new, next_new, phases)
        return {
            "target": target,
            "previous_new": previous_new,
            "next_new": next_new,
            "next_full": next_full,
            **metrics,
        }

    def _moon_local(self, date_text: str) -> dict[str, Any]:
        day = date_cls.fromisoformat(date_text)
        target = datetime(day.year, day.month, day.day, 12, 0, tzinfo=UTC)
        days = (target - REFERENCE_NEW_MOON).total_seconds() / 86400.0
        cycles = math.floor(days / SYNODIC_MONTH_DAYS)
        previous_new = REFERENCE_NEW_MOON + timedelta(
            days=cycles * SYNODIC_MONTH_DAYS
        )
        next_new = previous_new + timedelta(days=SYNODIC_MONTH_DAYS)
        full_cycles = math.floor(
            (days - SYNODIC_MONTH_DAYS / 2.0) / SYNODIC_MONTH_DAYS
        ) + 1
        next_full = REFERENCE_NEW_MOON + timedelta(
            days=(full_cycles + 0.5) * SYNODIC_MONTH_DAYS
        )
        metrics = _moon_metrics(target, previous_new, next_new)
        return {
            "target": target,
            "previous_new": previous_new,
            "next_new": next_new,
            "next_full": next_full,
            **metrics,
        }

    def moon(self, *, date: Any = None) -> dict[str, Any]:
        date_text = _date_text(date, clock=self._clock)
        fetched_at = _iso_from_ts(self._clock())
        notes: list[str] = []
        fallback_from: str | None = None
        try:
            data = self._moon_usno(date_text)
            source = "usno+local"
        except SkyDeskError as primary_exc:
            if primary_exc.reason == "invalid_arguments":
                raise
            data = self._moon_local(date_text)
            source = "local_approximation"
            fallback_from = f"usno: {primary_exc}"
            notes.append(MOON_FALLBACK_NOTE)
        notes.append(MOON_NOTE)
        return {
            "ok": True,
            "source": source,
            "fallback_from": fallback_from,
            "date": date_text,
            "phase_name": data["phase_name"],
            "illumination_percent": data["illumination_percent"],
            "age_days": data["age_days"],
            "next_full": _iso_utc(data["next_full"]),
            "next_new": _iso_utc(data["next_new"]),
            "previous_new": _iso_utc(data["previous_new"]),
            "calculated_for": _iso_utc(data["target"]),
            "fetched_at": fetched_at,
            "note": MOON_NOTE,
            "notes": notes,
        }

    # -- ISS ------------------------------------------------------------------

    def _iss_open_notify(self) -> dict[str, Any]:
        fetched_at = _iso_from_ts(self._clock())
        payload = self._fetch_json(
            "Open Notify ISS", OPEN_NOTIFY_ISS_URL, allow_http_iss=True
        )
        if not isinstance(payload, dict):
            raise SkyDeskError(
                "Open Notify ISS: unexpected response format",
                reason="bad_upstream_response",
            )
        if payload.get("message") != "success":
            raise SkyDeskError(
                f"Open Notify ISS: API reported {payload.get('message')!r}",
                reason="bad_upstream_response",
            )
        position = payload.get("iss_position")
        if not isinstance(position, dict):
            raise SkyDeskError(
                "Open Notify ISS: response did not include iss_position",
                reason="bad_upstream_response",
            )
        lat = _num(position.get("latitude"))
        lon = _num(position.get("longitude"))
        if lat is None or lon is None or not (-90 <= lat <= 90) or not (-180 <= lon <= 180):
            raise SkyDeskError(
                "Open Notify ISS: response contained an invalid position",
                reason="bad_upstream_response",
            )
        ts = _num(payload.get("timestamp"))
        timestamp = _iso_from_ts(ts) if ts is not None and ts > 0 else None
        return {
            "ok": True,
            "source": "open-notify-http",
            "lat": lat,
            "lon": lon,
            "timestamp": timestamp,
            "timestamp_unix": int(ts) if ts is not None and ts > 0 else None,
            "altitude_km": None,
            "velocity_kmh": None,
            "visibility": None,
            "fetched_at": fetched_at,
            "endpoint": OPEN_NOTIFY_ISS_URL,
            "note": ISS_NOTE,
            "notes": [ISS_NOTE, OPEN_NOTIFY_HTTP_NOTE],
        }

    def _iss_wheretheiss(self) -> dict[str, Any]:
        fetched_at = _iso_from_ts(self._clock())
        payload = self._fetch_json("wheretheiss.at ISS", WHERETHEISS_URL)
        if not isinstance(payload, dict):
            raise SkyDeskError(
                "wheretheiss.at ISS: unexpected response format",
                reason="bad_upstream_response",
            )
        lat = _num(payload.get("latitude"))
        lon = _num(payload.get("longitude"))
        if lat is None or lon is None or not (-90 <= lat <= 90) or not (-180 <= lon <= 180):
            raise SkyDeskError(
                "wheretheiss.at ISS: response contained an invalid position",
                reason="bad_upstream_response",
            )
        ts = _num(payload.get("timestamp"))
        timestamp = _iso_from_ts(ts) if ts is not None and ts > 0 else None
        altitude = _num(payload.get("altitude"))
        velocity = _num(payload.get("velocity"))
        visibility = _clean(payload.get("visibility"))
        return {
            "ok": True,
            "source": "wheretheiss.at",
            "lat": lat,
            "lon": lon,
            "timestamp": timestamp,
            "timestamp_unix": int(ts) if ts is not None and ts > 0 else None,
            "altitude_km": round(altitude, 2) if altitude is not None else None,
            "velocity_kmh": round(velocity, 2) if velocity is not None else None,
            "visibility": visibility,
            "fetched_at": fetched_at,
            "endpoint": WHERETHEISS_URL,
            "note": ISS_NOTE,
            "notes": [ISS_NOTE, WHERETHEISS_NOTE],
        }

    def iss(self) -> dict[str, Any]:
        allow_http = self._bool_setting("allow_http_iss", True)
        errors: list[str] = []
        if allow_http:
            try:
                return self._iss_open_notify()
            except SkyDeskError as exc:
                if exc.reason == "invalid_arguments":
                    raise
                errors.append(f"open-notify: {exc}")
        try:
            result = self._iss_wheretheiss()
        except SkyDeskError as exc:
            errors.append(f"wheretheiss.at: {exc}")
            raise SkyDeskError(
                "ISS position unavailable (" + "; ".join(errors) + ").",
                reason=exc.reason,
                status=exc.status,
            ) from exc
        notes = list(result["notes"])
        if allow_http:
            notes.append(
                "The HTTP Open Notify source failed, so the HTTPS wheretheiss.at "
                "fallback was used."
            )
        else:
            notes.append(
                "Open Notify's HTTP endpoint was skipped because allow_http_iss is "
                "false."
            )
        notes.append(ISS_ASTROS_NOTE)
        result["notes"] = notes
        return result

    # -- status ---------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        timeout = self._int_setting(
            "request_timeout_seconds",
            DEFAULT_TIMEOUT_SECONDS,
            MIN_TIMEOUT_SECONDS,
            MAX_TIMEOUT_SECONDS,
        )
        allow_http = self._bool_setting("allow_http_iss", True)
        sources = {
            "sun": {
                "primary": {
                    "name": "USNO Astronomical Applications Department — Complete Sun "
                    "and Moon Data for One Day",
                    "publisher": "United States Naval Observatory",
                    "url": USNO_ONEDAY_URL,
                    "protocol": "https",
                    "keyless": True,
                    "verified": True,
                    "verified_on": VERIFIED_ON,
                    "request": "GET ?date=YYYY-MM-DD&coords=lat,lon&tz=0",
                    "response_shape": "GeoJSON; properties.data is an object with "
                    "sundata [{phen,time}], moondata, curphase, fracillum",
                },
                "fallback": {
                    "name": "sunrise-sunset.org",
                    "url": SUNRISE_SUNSET_URL,
                    "protocol": "https",
                    "keyless": True,
                    "verified": True,
                    "verified_on": VERIFIED_ON,
                    "request": "GET ?lat=&lng=&date=YYYY-MM-DD&formatted=0",
                    "response_shape": "{results:{sunrise,sunset,solar_noon,day_length,"
                    "civil_twilight_begin,civil_twilight_end}, status:'OK'}",
                },
                "selection": "USNO primary; sunrise-sunset.org on any USNO failure "
                "(network, HTTP error or unexpected shape).",
                "precision": {"usno": "minute", "sunrise-sunset.org": "second"},
            },
            "moon": {
                "primary": {
                    "name": "USNO — Dates of Primary Phases of the Moon",
                    "publisher": "United States Naval Observatory",
                    "url": USNO_PHASES_URL,
                    "protocol": "https",
                    "keyless": True,
                    "verified": True,
                    "verified_on": VERIFIED_ON,
                    "request": "GET ?date=YYYY-MM-DD&nump=12 (1-99 allowed)",
                    "response_shape": "{phasedata:[{phase,year,month,day,time}], "
                    "numphases, year}; times are Universal Time (HH:MM)",
                },
                "fallback": {
                    "name": "Local mean-synodic-month approximation",
                    "protocol": "computed locally (no network)",
                    "keyless": True,
                    "note": "Mean synodic month 29.530588853 days from the "
                    "2000-01-06 18:14 UTC reference new moon; approximate to about "
                    "half a day to a day.",
                },
                "selection": "USNO supplies next_new/next_full and anchors the local "
                "age/illumination calculation; the local mean-lunation model is used "
                "if USNO fails.",
            },
            "iss": {
                "primary": {
                    "name": "Open Notify ISS Now",
                    "url": OPEN_NOTIFY_ISS_URL,
                    "protocol": "http",
                    "explicit_http_allowlist": True,
                    "https_url": OPEN_NOTIFY_HTTPS_URL,
                    "https_available": False,
                    "https_checked_on": VERIFIED_ON,
                    "keyless": True,
                    "verified": True,
                    "verified_on": VERIFIED_ON,
                    "response_shape": "{iss_position:{latitude,longitude}, timestamp, "
                    "message:'success'}",
                },
                "fallback": {
                    "name": "Where the ISS at?",
                    "url": WHERETHEISS_URL,
                    "protocol": "https",
                    "keyless": True,
                    "verified": True,
                    "verified_on": VERIFIED_ON,
                    "response_shape": "{latitude, longitude, altitude, velocity, "
                    "visibility, timestamp, units:'kilometers'}",
                },
                "selection": "Open Notify over its explicit HTTP allowlist when "
                "allow_http_iss is true; otherwise wheretheiss.at over HTTPS, which is "
                "also the fallback if Open Notify fails.",
                "not_used": {
                    "name": "Open Notify People in Space",
                    "url": OPEN_NOTIFY_ASTROS_URL,
                    "reason": "Crew list was stale (still listing 2024 crews) when "
                    "verified 2027-01-02; no people-in-space data is exposed.",
                },
            },
        }
        endpoints = {
            "sun_usno": f"{USNO_ONEDAY_URL}?date={{date}}&coords={{lat}},{{lon}}&tz=0",
            "moon_usno": f"{USNO_PHASES_URL}?date={{date}}&nump={MOON_PHASE_REQUEST_COUNT}",
            "sun_fallback": f"{SUNRISE_SUNSET_URL}?lat={{lat}}&lng={{lon}}&date={{date}}&formatted=0",
            "iss_open_notify": OPEN_NOTIFY_ISS_URL,
            "iss_wheretheiss": WHERETHEISS_URL,
        }
        caveats = [
            SUN_DEFINITION_NOTE,
            "Polar day/night: rise/set are null and polar_day/polar_night are true; "
            "day_length_minutes is 1440 for polar day and 0 for polar night. When the "
            "sunrise-sunset.org fallback detects a placeholder (1970 timestamp, "
            "day_length 0), the polar state is inferred from an approximate solar "
            "declination.",
            SUN_TIME_NOTE,
            "Moon phase_name, age_days and illumination_percent are local approximations "
            "for 12:00 UTC on the date; next_full/next_new are USNO primary-phase times "
            "with minute precision. If USNO fails, the mean-lunation fallback can be "
            "off by about half a day to a day.",
            ISS_NOTE,
            OPEN_NOTIFY_HTTP_NOTE,
            ISS_ASTROS_NOTE,
        ]
        notes = [
            f"Verified live {VERIFIED_ON}: USNO rstt/oneday returned HTTP 200 GeoJSON "
            "with properties.data as an object (sundata list, polar entries with null "
            "time); HTTP 400 returned {'error': '...'} for bad coords/date and years "
            f"outside {MIN_YEAR}-{MAX_YEAR}. USNO moon phases/date returned HTTP 200 "
            "with phasedata times in UT (nump 1-99; 100 returned HTTP 400).",
            f"Verified live {VERIFIED_ON}: sunrise-sunset.org returned HTTP 200 "
            "{results, status:'OK'}; at polar day/night it returns 1970-01-01 "
            "placeholder timestamps with day_length 0 while status is still OK.",
            f"Verified live {VERIFIED_ON}: {OPEN_NOTIFY_HTTPS_URL} failed to connect "
            "(connection refused); the plain-HTTP iss-now.json URL returned HTTP 200. "
            f"{OPEN_NOTIFY_ASTROS_URL} returned HTTP 200 but its crew list matched "
            "2024 crews (stale), so it is not used.",
            f"Verified live {VERIFIED_ON}: {WHERETHEISS_URL} returned HTTP 200 JSON "
            "with latitude, longitude, altitude, velocity, visibility and timestamp "
            "(responses took a few seconds; be gentle).",
            "No API keys, telemetry, subprocesses, cache or extra dependencies; "
            "production uses the Python standard library urllib only. No published "
            "numeric rate limits were found for these public endpoints — requests are "
            "made per tool call, so keep usage modest.",
        ]
        return {
            "ok": True,
            "plugin": PLUGIN_NAME,
            "version": PLUGIN_VERSION,
            "toolset": TOOLSET,
            "tools": ["sky_iss", "sky_moon", "sky_status", "sky_sun"],
            "verified_on": VERIFIED_ON,
            "timeout_seconds": timeout,
            "settings": {
                "request_timeout_seconds": timeout,
                "allow_http_iss": allow_http,
            },
            "endpoints": endpoints,
            "sources": sources,
            "limits": {
                "timeout_seconds_min": MIN_TIMEOUT_SECONDS,
                "timeout_seconds_max": MAX_TIMEOUT_SECONDS,
                "lat_min": -90,
                "lat_max": 90,
                "lon_min": -180,
                "lon_max": 180,
                "timezone_min": MIN_TZ_HOURS,
                "timezone_max": MAX_TZ_HOURS,
                "date_min": f"{MIN_YEAR}-01-01",
                "date_max": f"{MAX_YEAR}-12-31",
                "moon_lookback_days": MOON_LOOKBACK_DAYS,
                "moon_phases_requested": MOON_PHASE_REQUEST_COUNT,
                "max_body_bytes": MAX_BODY_BYTES,
            },
            "caveats": caveats,
            "notes": notes,
        }
