"""Grid Pulse for Eva — Electricity Maps grid signals and EIA US regional series."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import (
    GridIntensityParams,
    GridMixParams,
    GridPriceParams,
    GridUsRegionParams,
)

plugin = Plugin()
TOOLSET = "grid-pulse"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🔌",
    summary="Grid data providers status and configuration",
)
def grid_status(ctx: ToolCall) -> object:
    """Configured grid providers, key availability, endpoints and settings (no network).

    Returns {ok, plugin, version, providers, settings, notes}. Electricity Maps uses
    the verified API v5 base (https://api.electricitymaps.com/v5) with the
    `electricitymaps_auth_token` setting sent as the `auth-token` header; EIA uses API
    v2 route electricity/rto/region-data with `eia_api_key`. IESO is not implemented
    (no clean keyless JSON API verified; scraping avoided). Key values are never echoed.
    """
    return _tools.status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🌱",
    summary="Grid carbon intensity for a zone",
)
def grid_intensity(ctx: ToolCall, args: GridIntensityParams) -> object:
    """Latest Electricity Maps carbon intensity for a zone.

    Queries GET https://api.electricitymaps.com/v5/carbon-intensity/actuals/latest?zone=ZONE
    with the `auth-token` header from the `electricitymaps_auth_token` setting
    (API v5 verified current; v3/v4 are deprecated by Electricity Maps). Returns a
    ToolError with a clear message when the token is missing or upstream fails.

    Returns {ok, source, api_version, zone, carbon_intensity, unit (gCO2eq/kWh),
    datetime, updated_at, is_estimated, estimation_method, emission_factor_type,
    flow_traced, temporal_granularity, fetched_at}.
    """
    return _tools.intensity(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="⚡",
    summary="Electricity generation mix for a zone",
)
def grid_mix(ctx: ToolCall, args: GridMixParams) -> object:
    """Latest Electricity Maps electricity mix and flows for a zone.

    Queries GET https://api.electricitymaps.com/v5/electricity-mix/actuals/latest?zone=ZONE
    with the `auth-token` header. The response `data.mix` entries are flattened to
    {source: value_mw} for generation and {source: {charge, discharge}} for storage
    entries, and `data.mix.flows` becomes {imports, exports} in MW.

    Returns {ok, source, api_version, zone, unit (MW), datetime, updated_at,
    breakdown_type, temporal_granularity, mix, flows, is_estimated, fetched_at}.
    """
    return _tools.mix(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="💶",
    summary="Day-ahead electricity price for a zone",
)
def grid_price(ctx: ToolCall, args: GridPriceParams) -> object:
    """Latest Electricity Maps day-ahead price for a zone (mostly Europe).

    Queries GET https://api.electricitymaps.com/v5/day-ahead-price/actuals/latest?zone=ZONE
    with the `auth-token` header. US day-ahead prices are node-based (LMP), not
    zone-based, so zones outside the EU price market may return no data; that becomes
    a ToolError explaining the limitation.

    Returns {ok, source, api_version, zone, price, unit (EUR/MWh), currency, datetime,
    updated_at, is_estimated, fetched_at}.
    """
    return _tools.price(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🇺🇸",
    summary="EIA hourly regional demand, generation or interchange",
)
def grid_us_region(ctx: ToolCall, args: GridUsRegionParams) -> object:
    """Hourly EIA-930 series for a US balancing authority or region.

    Queries the verified EIA API v2 route
    https://api.eia.gov/v2/electricity/rto/region-data/data/ with `api_key` from the
    `eia_api_key` setting, frequency=hourly, data[0]=value, facets[respondent][],
    facets[type][] (D/DF/NG/TI), sorted newest-first. `region_code` defaults to US48
    (valid EIA respondent; examples CISO, PJM, ERCO, MISO, ISNE, NYIS); `metric`
    selects demand, forecast, net_generation or total_interchange; `limit` 1-168
    (default 24).

    Returns {ok, source, route, region, metric, metric_code, unit (MWh), total, count,
    observations, fetched_at, note}. Each observation is {period, value, unit,
    respondent, respondent_name, type, type_name}. ToolError when the EIA key is
    missing or no rows are returned.
    """
    return _tools.us_region(ctx.services, args)


_cli.register(plugin)


__all__ = [
    "TOOLSET",
    "GridIntensityParams",
    "GridMixParams",
    "GridPriceParams",
    "GridUsRegionParams",
    "grid_intensity",
    "grid_mix",
    "grid_price",
    "grid_status",
    "grid_us_region",
    "plugin",
]
