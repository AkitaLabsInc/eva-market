"""Air Watch for Eva — Open-Meteo air quality plus optional AirNow and PurpleAir."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import AirCurrentParams, AirForecastParams

plugin = Plugin()
TOOLSET = "air-watch"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🌬️",
    summary="Air quality sources status and configuration",
)
def air_status(ctx: ToolCall) -> object:
    """Configured air quality sources, key availability and settings (no network).

    Returns {ok, plugin, version, sources, settings, notes}. `configured` shows whether
    the optional AirNow/PurpleAir API keys are present without revealing them.
    Open-Meteo is always available and keyless.
    """
    return _tools.status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🫁",
    summary="Current air quality near a point",
)
def air_current(ctx: ToolCall, args: AirCurrentParams) -> object:
    """Current air quality observations near a point from up to three sources.

    Open-Meteo (keyless, always available) returns current PM2.5, PM10, US AQI, CO,
    NO2 and O3 from https://air-quality-api.open-meteo.com/v1/air-quality. AirNow
    observations (optional `airnow_api_key` setting) come from
    https://www.airnowapi.org/aq/observation/latLong/current/ within 25 miles and are
    grouped per reporting area/observation hour with the maximum AQI across reported
    parameters. PurpleAir nearby sensors (optional `purpleair_api_key` setting, sent
    as X-API-Key) come from https://api.purpleair.com/v1/sensors over a bbox around
    the point (`radius_km` or purpleair_radius_km setting) and report raw PM2.5
    (µg/m³), not a regulatory AQI.

    `sources` (comma string or list) limits the query to 'open-meteo', 'airnow' and/or
    'purpleair'; omit it to use Open-Meteo plus every keyed source that has a key
    configured. Missing optional keys never break Open-Meteo: they appear in `skipped`
    when `sources` is omitted, or in `errors` when explicitly requested. A ToolError is
    returned only when no requested source succeeds (for example explicitly requesting
    AirNow with no key).

    Returns {ok, fetched_at, count, observations, sources, errors, skipped, query, note}.
    """
    return _tools.current(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📈",
    summary="2-day hourly air quality forecast",
)
def air_forecast(ctx: ToolCall, args: AirForecastParams) -> object:
    """Open-Meteo 2-day hourly PM2.5 and US AQI forecast for a point (no key).

    Queries https://air-quality-api.open-meteo.com/v1/air-quality with
    hourly=pm2_5,us_aqi and forecast_days=2, timezone UTC.

    Returns {ok, source, fetched_at, location, timezone, units, count, hours, errors,
    note}. Each hour is {time, pm2_5, us_aqi, category} where `category` is the US EPA
    AQI category derived from `us_aqi` (Good, Moderate, Unhealthy for Sensitive Groups,
    Unhealthy, Very Unhealthy, Hazardous).
    """
    return _tools.forecast(ctx.services, args)


_cli.register(plugin)


__all__ = [
    "TOOLSET",
    "AirCurrentParams",
    "AirForecastParams",
    "air_current",
    "air_forecast",
    "air_status",
    "plugin",
]
