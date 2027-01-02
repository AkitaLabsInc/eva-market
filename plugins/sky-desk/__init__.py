"""Sky Desk for Eva — sun, moon and ISS data from keyless public sources."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import MoonParams, SunParams

plugin = Plugin()
_cli.register(plugin)
TOOLSET = "sky-desk"


@plugin.tool(toolset=TOOLSET, emoji="🌅", summary="Sky Desk sources, fallbacks and caveats")
def sky_status(ctx: ToolCall) -> object:
    """Report Sky Desk sources, fallbacks, timeout and caveats (no network).

    Returns {ok, plugin, version, toolset, tools, verified_on, timeout_seconds,
    settings, endpoints, sources, limits, caveats, notes}. Sources: USNO
    rise/set/transit (primary sun; fallback sunrise-sunset.org), USNO primary moon
    phases (next new/full moon; local phase calculation; local mean-lunation
    fallback), Open Notify iss-now over an explicit keyless HTTP allowlist
    (fallback wheretheiss.at over HTTPS; astros.json is stale and not used).
    """
    return _tools.status(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="🌞", summary="Sunrise/sunset, noon, twilight, day length")
def sky_sun(ctx: ToolCall, args: SunParams) -> object:
    """Sunrise/sunset, solar noon, civil twilight and day length for a place and date.

    Calls the USNO Astronomical Applications API
    GET https://aa.usno.navy.mil/api/rstt/oneday?date=YYYY-MM-DD&coords=lat,lon&tz=0
    (the live response is GeoJSON whose properties.data is an object with a
    sundata list). If USNO fails, falls back to sunrise-sunset.org
    GET https://api.sunrise-sunset.org/json?lat=&lng=&date=&formatted=0.

    lat (-90..90) and lon (-180..180, east-positive) are required. date is
    YYYY-MM-DD (1700-2100, default today UTC). timezone is a fixed UTC offset in
    hours (-12..14, default 0, no DST rules); all *_utc fields are UTC and
    *_local fields use that offset.

    Returns {ok, source, fallback_from, date, lat, lon, timezone_offset_hours,
    sunrise_utc, sunset_utc, solar_noon_utc, sunrise_local, sunset_local,
    solar_noon_local, day_length_minutes, civil_twilight_begin,
    civil_twilight_end, civil_twilight_begin_utc, civil_twilight_end_utc,
    civil_twilight_begin_local, civil_twilight_end_local, polar_day, polar_night,
    precision, fetched_at, note, notes}.

    On polar day/night sunrise/sunset are null, polar_day or polar_night is true
    and day_length_minutes is 1440 or 0. USNO times have minute precision, the
    fallback has second precision. Rise/set follow the USNO convention (upper
    limb on the horizon, average refraction, sea level, level terrain) and are
    approximate for photography, travel or legal purposes.
    """
    return _tools.sun(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🌙", summary="Moon phase, age, illumination, next phases")
def sky_moon(ctx: ToolCall, args: MoonParams) -> object:
    """Moon phase for a date plus next new and full moon times.

    Fetches USNO primary moon phases
    GET https://aa.usno.navy.mil/api/moon/phases/date?date=<date-40d>&nump=12
    (times are Universal Time, minute precision) and finds the bracketing new
    moons around 12:00 UTC on the requested date. phase_name, illumination_percent
    and age_days are computed locally from those USNO new-moon times (cosine
    illumination model; approximate). If USNO fails, a mean-synodic-month
    calculation from the 2000-01-06 reference new moon is used.

    date is YYYY-MM-DD (1700-2100, default today UTC); values describe 12:00 UTC
    on that date.

    Returns {ok, source ('usno+local' or 'local_approximation'), fallback_from,
    date, phase_name, illumination_percent, age_days, next_full, next_new,
    previous_new, calculated_for, fetched_at, note, notes}. Times are UTC ISO-8601.
    """
    return _tools.moon(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🛰️", summary="Current ISS position")
def sky_iss(ctx: ToolCall) -> object:
    """Current International Space Station position from keyless public APIs.

    Primary: Open Notify GET http://api.open-notify.org/iss-now.json over an
    explicit keyless HTTP allowlist (Open Notify's HTTPS endpoint was unreachable
    when verified 2027-01-02; set allow_http_iss=false to require HTTPS).
    Fallback: wheretheiss.at GET https://api.wheretheiss.at/v1/satellites/25544
    (HTTPS), which also provides altitude, velocity and sunlit visibility.

    Returns {ok, source ('open-notify-http' or 'wheretheiss.at'), lat, lon,
    timestamp, timestamp_unix, altitude_km, velocity_kmh, visibility, fetched_at,
    endpoint, note, notes}. Latitude/longitude are the sub-satellite point in
    decimal degrees (east-positive). The position is already stale (ISS moves
    ~7.7 km/s); this is not a pass or visibility prediction. No people-in-space
    data is exposed because Open Notify's astros.json crew list was stale.
    """
    return _tools.iss(ctx.services)


__all__ = [
    "TOOLSET",
    "MoonParams",
    "SunParams",
    "plugin",
    "sky_iss",
    "sky_moon",
    "sky_status",
    "sky_sun",
]
