"""Time Desk for Eva — timezone lookup, conversion and meeting overlap planning.

Tools (toolset ``time-desk``):
- ``time_status``   sources, tz database availability, limits and caveats (no network)
- ``time_lookup``   geocode a place to {name, admin1, country, ..., timezone}
- ``time_now``      current time in an IANA timezone
- ``time_convert``  convert a datetime from one zone to up to eight zones
- ``time_overlap``  intersect 09:00-17:00 local Mon-Fri windows for 2-6 zones

CLI: ``eva time status | lookup | now | convert | overlap``.
"""

from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import ConvertParams, LookupParams, NowParams, OverlapParams

plugin = Plugin()
_cli.register(plugin)

TOOLSET = "time-desk"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🕰️",
    summary="Show Time Desk sources, tz database and caveats",
)
def time_status(ctx: ToolCall) -> object:
    """Report Time Desk sources, tz database availability, limits and caveats.

    Makes no network request. Returns {ok, plugin, version, keyless, sources,
    limits, settings, timeout_seconds, response_bytes_max, attribution,
    geocoding_live_probe, caveats, live_verified, notes}. Timezone math uses
    Python zoneinfo with the host IANA tz database (no DST rules are invented;
    invalid zone names are rejected and DST gaps are handled explicitly).
    Geocoding uses the keyless Open-Meteo Geocoding API (location data based
    on GeoNames; free for non-commercial use). Caveats: timezone boundaries and
    political changes depend on the host's tzdata; geocoded timezones are
    approximations; business-hour overlap ignores holidays.
    """
    return _tools.status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📍",
    summary="Geocode a place and return its IANA timezone",
)
def time_lookup(ctx: ToolCall, args: LookupParams) -> object:
    """Geocode a place name with the keyless Open-Meteo API and return its timezone.

    `place` is a place name or postal code, at least 2 characters (append
    ', Country' or ', Region' to disambiguate, e.g. 'Toronto, Canada').
    `limit` is 1-10 candidate places (omit for the default_lookup_limit
    setting, 5). Calls GET https://geocoding-api.open-meteo.com/v1/search with
    name/count/language/format=json (one request). Returns {ok, provider,
    place, limit, count, results, source_url, attribution, note}. Each result
    is normalized to {name, admin1, country, country_code, lat, lon, timezone,
    population} (missing fields are null). Results are candidate matches and
    the timezone is a representative zone for the place, not a boundary
    guarantee; unknown places return count 0.
    """
    return _tools.lookup(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🕒",
    summary="Current time in an IANA timezone",
)
def time_now(ctx: ToolCall, args: NowParams) -> object:
    """Show the current local time in an IANA timezone (no network).

    `zone` is an IANA name such as 'America/Toronto' or 'UTC'. Invalid names
    return a ToolError with reason invalid_zone. Returns {ok, zone,
    local_time, utc_time, utc_offset, offset_minutes, abbreviation, date,
    weekday}; local_time/utc_time are ISO 8601 with explicit offsets and
    weekday is the full English name (Monday..Sunday).
    """
    return _tools.now(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🌐",
    summary="Convert a datetime across timezones",
)
def time_convert(ctx: ToolCall, args: ConvertParams) -> object:
    """Convert an ISO 8601 datetime from one IANA zone to up to eight target zones.

    `when` is an ISO 8601 datetime: a naive value like '2027-01-02T09:00' is
    interpreted as wall time in `from_zone`; a value with Z or an explicit
    offset is an absolute instant (from_zone only normalizes the `from` view).
    Date-only values are rejected. `from_zone` is the source IANA zone.
    Provide `to_zone` (one zone) or `to_zones` (list); at most 8 targets.
    Runs locally (no network). Returns {ok, from: {zone, local_time, utc,
    utc_offset, abbreviation, date, weekday, ambiguous}, to: [{zone,
    local_time, utc, utc_offset, abbreviation, date, weekday, day_shift}],
    count, notes}. day_shift is the target's local calendar date minus the
    from local date in days (e.g. +1). A naive time inside a DST spring-forward
    gap returns a ToolError (reason nonexistent_local_time); an ambiguous
    fall-back time uses the earlier occurrence (fold=0), sets from.ambiguous
    true and adds a note. Invalid zones return ToolError (invalid_zone).
    """
    return _tools.convert(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🗓️",
    summary="Find common weekday business-hour overlaps",
)
def time_overlap(ctx: ToolCall, args: OverlapParams) -> object:
    """Find overlapping 09:00-17:00 local weekday business hours across 2-6 zones.

    `zones` is a list of 2-6 IANA timezone names; `date` is an optional UTC
    calendar date (YYYY-MM-DD, default today's UTC date — the result's
    `date_basis` is always 'UTC calendar date'). Each zone's local Mon-Fri
    weekday is checked and its business windows [09:00, 17:00) local are
    converted to UTC and intersected within that UTC day. Runs locally (no
    network). Returns {ok, date, date_basis, date_defaulted, business_hours,
    zones: [{zone, local_9_17, offset}], overlap_hours: [{start_utc, end_utc,
    duration_minutes, local_times: {zone: 'HH:MM'}}], none, note}. `offset` is
    each zone's UTC offset at 12:00 UTC on that date; local_times are local
    clocks at start_utc. `none` is true when no common window exists; holidays
    are not considered. Invalid zones/dates return ToolError.
    """
    return _tools.overlap(ctx.services, args)


__all__ = [
    "ConvertParams",
    "LookupParams",
    "NowParams",
    "OverlapParams",
    "TOOLSET",
    "plugin",
    "time_convert",
    "time_lookup",
    "time_now",
    "time_overlap",
    "time_status",
]
