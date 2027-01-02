"""Tide Watch for Eva — coastal water levels, tide predictions and marine conditions.

Tools (toolset ``tide-watch``):
- ``tide_status``       sources, timeouts, coverage notes and limits (no network)
- ``tide_stations``     NOAA tide prediction stations by name/state/id or nearest
- ``tide_predictions``  NOAA tide predictions for a station and date range (max 7 days)
- ``tide_current``      latest NOAA observed water level and station metadata
- ``marine_forecast``   Open-Meteo marine forecast: current plus next 24 hours

CLI: ``eva tide status | stations | predictions | now | marine``.
"""

from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import (
    MarineForecastParams,
    TideCurrentParams,
    TidePredictionsParams,
    TideStationsParams,
)

plugin = Plugin()
TOOLSET = "tide-watch"


@plugin.tool(
    toolset=TOOLSET,
    emoji="📡",
    summary="Tide Watch sources, coverage and settings",
)
def tide_status(ctx: ToolCall) -> object:
    """Report Tide Watch sources, timeouts, coverage notes and limits.

    No network request. Returns {ok, configured, plugin, sources, providers,
    coverage, request_timeout_seconds, timeouts, datum, limits, notes,
    disclaimer}. NOAA Tides & Currents is primarily US coasts and US territories
    (including Puerto Rico and the US Virgin Islands), with a few non-US
    subordinate TEC prediction stations; most other Caribbean islands are not
    covered. Open-Meteo Marine is global but provides waves, period, direction
    and sea surface temperature only. Keyless public APIs; informational only,
    not for navigation or safety decisions.
    """
    return _tools.handle_status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📍",
    summary="Find NOAA tide stations by name or nearest point",
)
def tide_stations(ctx: ToolCall, args: TideStationsParams) -> object:
    """Search NOAA tide prediction stations by query or coordinates.

    Provide `query` (name, US state/territory code or station id; all words must
    match, case-insensitive) OR both `lat` and `lon` (nearest stations by
    haversine distance, with `distance_km` on each result). `limit` is 1-20
    (default 10). Returns {ok, service, provider, query, center, limit, matched,
    returned, truncated, stations, note, disclaimer, fetched_at}. Each station
    carries {id, name, state, lat, lon, type, tide_type, time_meridian,
    timezone_correction_hours, reference_id} plus distance_km in nearest mode.
    NOAA stations are primarily US coasts and US territories, with a few non-US
    subordinate TEC prediction stations; most other Caribbean islands have none.
    Invalid query/limit/location and NOAA errors return a ToolError with a reason.
    """
    return _tools.handle_stations(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📈",
    summary="Fetch NOAA tide predictions for a station",
)
def tide_predictions(ctx: ToolCall, args: TidePredictionsParams) -> object:
    """Fetch NOAA tide predictions referenced to MLLW for a station and date range.

    `station` is a NOAA station id. Date selection: `date` for a single day;
    `start_date` and optional `end_date`; or `start_date` plus `days` (1-7); omit
    all date fields for today (UTC), default 1 day. The whole range may span at
    most 7 calendar days. `high_low: true` requests only high/low events
    (NOAA interval=hilo) and adds a `type` of H or L to each row. Returns {ok,
    service, provider, station, datum, start_date, end_date, time_zone, units,
    high_low, interval, count, predictions, time_note, note, disclaimer,
    fetched_at}. Each prediction is {time, value_ft, value_m} (plus type when
    high_low). Times are station local time (lst_ldt) as published by NOAA; no
    UTC offset is supplied. Invalid station/dates and NOAA errors return a
    ToolError with a reason.
    """
    return _tools.handle_predictions(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="💧",
    summary="Latest NOAA observed water level for a station",
)
def tide_current(ctx: ToolCall, args: TideCurrentParams) -> object:
    """Fetch the latest observed NOAA water level for a station.

    `station` is a NOAA station id with a water level sensor. Fetches a window
    around today (UTC) and returns the latest valid observation. Returns {ok,
    service, provider, station, datum, units, window, count, latest, time_note,
    note, disclaimer, fetched_at}; `station` carries {id, name, lat, lon} from
    NOAA metadata and `latest` is {time, value_ft, value_m, sigma_ft, sigma_m,
    flags, quality, quality_label} or null when no observation is available
    (with `message`). Times are station local time (lst_ldt). Quality p is
    preliminary and subject to revision; v is verified. Invalid station and NOAA
    errors return a ToolError with a reason.
    """
    return _tools.handle_current(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🌊",
    summary="Open-Meteo marine forecast for a point",
)
def marine_forecast(ctx: ToolCall, args: MarineForecastParams) -> object:
    """Fetch Open-Meteo marine conditions for a latitude/longitude.

    `latitude` (-90 to 90) and `longitude` (-180 to 180) are required. Requests
    current wave height, wave period and sea surface temperature plus 3 days of
    hourly wave height, wave period, wave direction and sea surface temperature;
    returns the next 24 hourly points from the current time (or the first 24 if
    no current time is present) with a 24-hour summary. Returns {ok, service,
    provider, location, timezone, timezone_abbreviation, utc_offset_seconds,
    forecast_days, units, current, hourly, hourly_available,
    hourly_window_hours, summary, note, disclaimer, fetched_at}. Values are
    normalized to wave_height_m/wave_height_ft, wave_period_s,
    wave_direction_deg, sea_surface_temperature_c/f; missing model values are
    null. Global coverage including the Caribbean; model forecast, not an
    observation or navigation advice. Invalid coordinates and provider errors
    return a ToolError with a reason.
    """
    return _tools.handle_marine(ctx.services, args)


_cli.register(plugin)


__all__ = [
    "MarineForecastParams",
    "TOOLSET",
    "TideCurrentParams",
    "TidePredictionsParams",
    "TideStationsParams",
    "marine_forecast",
    "plugin",
    "tide_current",
    "tide_predictions",
    "tide_status",
    "tide_stations",
]
