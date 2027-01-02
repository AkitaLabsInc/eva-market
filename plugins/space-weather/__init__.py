"""Space Weather for Eva — keyless NOAA SWPC monitoring (Kp, solar wind, alerts, aurora)."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import (
    SpaceAlertsParams,
    SpaceAuroraParams,
    SpaceKpParams,
    SpaceSolarWindParams,
)

plugin = Plugin()
TOOLSET = "space-weather"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🛰️",
    summary="Space weather source registry and limits",
)
def space_status(ctx: ToolCall) -> object:
    """NOAA SWPC source registry, live-verification notes and tool limits.

    Offline metadata (no network call): lists the four keyless SWPC endpoints
    (planetary Kp, real-time RTSW solar wind plasma, alerts, OVATION aurora),
    what was verified live on 2027-01-02, configured settings, limits
    (Kp hours<=48, solar wind hours<=24 sampled to 120 points, alerts limit<=20,
    aurora 1-degree nearest-grid lookup) and informational-only caveats.
    """
    return _tools.status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🌍",
    summary="Planetary Kp index and derived G scale",
)
def space_kp(ctx: ToolCall, args: SpaceKpParams) -> object:
    """Planetary Kp-index rows from NOAA SWPC with derived geomagnetic G scale.

    `hours` is 1-48 (default 24). Fetches the SWPC planetary K-index JSON
    (3-hour rows, UTC) and returns {ok, fetched_at, hours, count, points,
    current, latest_kp, latest_time_utc, max_kp, max_kp_time_utc, max_g_scale,
    storm_rows, summary, g_scale_basis, source, note}. Each point is
    {time_utc, kp, g_scale, g_scale_derived, a_running, station_count};
    g_scale is derived from Kp (Kp 5=G1 ... 9=G5) and labelled derived, not
    an official NOAA scale product. ToolError on upstream/argument failure.
    """
    return _tools.kp(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="☀️",
    summary="Real-time solar wind plasma summary",
)
def space_solar_wind(ctx: ToolCall, args: SpaceSolarWindParams) -> object:
    """Real-time solar wind plasma (speed, density, temperature) from NOAA SWPC.

    `hours` is 1-24 (default 24). Fetches the verified SWPC RTSW 1-minute
    product (the legacy /products/solar-wind/plasma-1-day.json returned HTTP
    404 on 2027-01-02). Prefers rows with active=true when present. Returns
    {ok, fetched_at, hours, count, returned_points, downsampled, max_points,
    points, latest, metrics, sources, active_only, source, note}. `points` is
    evenly sampled to at most 120 rows of {time_utc, speed_km_s,
    density_p_cm3, temperature_k, source}; `metrics` has latest/min/max/avg
    for speed_km_s, density_p_cm3 and temperature_k over every row in the
    window. ToolError on upstream/argument failure.
    """
    return _tools.solar_wind(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="⚠️",
    summary="Recent NOAA SWPC space weather alerts",
)
def space_alerts(ctx: ToolCall, args: SpaceAlertsParams) -> object:
    """Recent NOAA SWPC alerts, warnings and watches newest first.

    `limit` is 1-20 (default 10). Returns {ok, fetched_at, limit, count, total,
    alerts, source, note}; each alert is {issued, product, message} with
    message reproduced as published. The feed mixes product types and can
    include older items; check `issued`. ToolError on upstream/argument failure.
    """
    return _tools.alerts(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🌌",
    summary="OVATION aurora grid and nearest-grid probability",
)
def space_aurora(ctx: ToolCall, args: SpaceAuroraParams) -> object:
    """NOAA SWPC OVATION aurora grid summary or nearest-cell probability.

    Provide both `lat` and `lon` for a nearest-grid lookup, or omit both for the
    grid summary. Fetches the OVATION latest JSON (65,160 one-degree triples
    [lon 0-359, lat -90..90, aurora]). Returns {ok, fetched_at,
    observation_time, forecast_time, data_format, grid, query, source, note}.
    `query` is null without coordinates or {lat, lon, grid_lon, grid_lat,
    distance_degrees, probability_percent} when given. Grid is 1-degree;
    lookup snaps to the nearest cell with longitude wrap-around and does not
    interpolate; probability_percent is the published OVATION value (0-100
    scale; NOAA describes it as aurora intensity and notes viewing probability
    can be derived linearly), not an official local forecast. ToolError on
    upstream/argument failure.
    """
    return _tools.aurora(ctx.services, args)


_cli.register(plugin)


__all__ = [
    "TOOLSET",
    "SpaceAlertsParams",
    "SpaceAuroraParams",
    "SpaceKpParams",
    "SpaceSolarWindParams",
    "plugin",
    "space_alerts",
    "space_aurora",
    "space_kp",
    "space_solar_wind",
    "space_status",
]
