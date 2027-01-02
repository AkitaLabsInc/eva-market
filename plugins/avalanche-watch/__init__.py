"""Avalanche Watch for Eva — Avalanche Canada forecast regions, forecasts and mountain weather."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import AvalancheForecastParams, AvalancheRegionsParams, AvalancheWeatherParams

plugin = Plugin()
_cli.register(plugin)
TOOLSET = "avalanche-watch"


@plugin.tool(toolset=TOOLSET, emoji="🏔️", summary="Avalanche Watch sources and safety notes")
def avalanche_status(ctx: ToolCall) -> object:
    """Avalanche Watch sources, coverage, limits and safety disclaimer (no network).

    Returns {ok, plugin, version, keyless, coverage, sources, timeout_seconds, limits,
    safety, disclaimers, caveats, notes}. Sources: Avalanche Canada Products API
    (api.avalanche.ca/forecasts/en — keyless; /areas, /metadata, /products,
    /products/{slug}, /products/point) and Open-Meteo (keyless, CC BY 4.0 attribution).

    Safety: forecasts are guidance only and can change quickly — always check the
    current official forecast at avalanche.ca, carry a transceiver, probe and shovel,
    get avalanche training, and treat weather output as context only.
    """
    return _tools.status(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="🗺️", summary="List Avalanche Canada forecast regions")
def avalanche_regions(ctx: ToolCall, args: AvalancheRegionsParams) -> object:
    """List Avalanche Canada forecast regions, optionally filtered by `query`.

    `query` (optional) matches region name, agency, owner, id or slug as a
    case-insensitive substring (exact for id/slug). Reads
    https://api.avalanche.ca/forecasts/en/metadata (keyless, ~38 KB).

    Returns {ok, query, count, regions, source, url, attribution, note, safety}. Each
    region is {id, slug, name, province, agency, owner, url, highest_danger,
    highest_danger_display, ratings, centroid, bbox, source}. `province` is always
    null — the API does not expose a province field; use `agency` (e.g. "Parks
    Canada", "Avalanche Québec", "Kananaskis") and `name`. `ratings` is the current
    {alpine, treeline, below_treeline} summary from the metadata icons, or null.

    No match → ToolError `not_found`; overlong query → `invalid_query`.
    """
    return _tools.regions(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="⚠️", summary="Avalanche Canada forecast for a region")
def avalanche_forecast(ctx: ToolCall, args: AvalancheForecastParams) -> object:
    """Get the current Avalanche Canada avalanche forecast for one region.

    `region` is a slug, area id, or a name/substring (e.g. 'banff', 'Chic-Chocs',
    'Waterton'). Resolution uses the metadata list: exact id/slug/name first, then
    name substring, then agency substring. If several regions match, the result is
    {ok: true, ambiguous: true, query, count, choices: [{id, slug, name, agency, url}],
    note, safety} instead of a forecast — ask the caller to pick one.

    Otherwise reads https://api.avalanche.ca/forecasts/en/products/{slug} and returns
    {ok, region: {id, slug, name, agency, url}, issued, valid_until, timezone, forecaster,
    danger: {alpine, treeline, below_treeline}, danger_days: [{date, day, alpine,
    treeline, below_treeline}], problems: [{type, type_value, likelihood, size, aspects,
    elevation, description}], confidence: {rating, display, statements}, highlights,
    summaries: [{type, title, content}], terrain_advice, url, source, attribution,
    safety}. `danger` is the first day in danger_days; ratings are values such as
    "low", "moderate", "considerable", "high", "extreme", "norating" or "earlyseason".

    Unknown region or missing product (e.g. out of season) → ToolError `not_found`.

    SAFETY: forecasts are guidance only. Always check the current official forecast at
    avalanche.ca, carry a transceiver, probe and shovel, travel with trained partners
    and get avalanche training. Not a substitute for training or official advice.
    """
    return _tools.forecast(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="❄️", summary="3-day mountain weather and freezing level")
def avalanche_weather(ctx: ToolCall, args: AvalancheWeatherParams) -> object:
    """Get 3-day mountain weather context for a latitude/longitude (Open-Meteo, keyless).

    `lat` (-90..90) and `lon` (-180..180) are decimal degrees. Returns {ok, requested,
    latitude, longitude, elevation_m, timezone, daily: [{date, tmax_c, tmin_c,
    snowfall_cm, wind_max_kmh, freezing_level_max_m}], freezing_level_max_m,
    freezing_level_by_day, source, url, attribution, note, safety}.

    `daily` has three entries (forecast_days=3) from Open-Meteo: max/min 2 m
    temperature (°C), snowfall sum (cm), max 10 m wind (km/h) and the day's maximum
    hourly freezing level (m). `freezing_level_max_m` is the maximum over the three
    days. Attribution: "Weather data by Open-Meteo.com (CC BY 4.0)".

    Weather is context only — NOT an avalanche forecast. Pair it with
    avalanche_forecast for the region. Invalid coordinates → ToolError
    `invalid_coordinates` (the schema also bounds lat/lon).
    """
    return _tools.weather(ctx.services, args)


__all__ = [
    "TOOLSET",
    "AvalancheForecastParams",
    "AvalancheRegionsParams",
    "AvalancheWeatherParams",
    "avalanche_forecast",
    "avalanche_regions",
    "avalanche_status",
    "avalanche_weather",
    "plugin",
]
