"""Fuel Desk for Eva — U.S. weekly retail fuel prices via the EIA API v2."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import FuelPricesParams, FuelRegionsParams

plugin = Plugin()
_cli.register(plugin)
TOOLSET = "fuel-desk"


@plugin.tool(toolset=TOOLSET, emoji="⛽", summary="Fuel Desk source, key status and caveats")
def fuel_status(ctx: ToolCall) -> object:
    """Fuel Desk source, API-key configuration, coverage and caveats (no network).

    Returns {ok, plugin, version, verified_date, key_configured, key_source
    (settings|env|none), key_setting, key_env, signup_url, docs_url, source,
    coverage, unit ('$/gal'), frequency ('weekly'), fuels, regions, geography_note,
    demo_key_note, canada_note, cache, timeout_seconds, limits, caveats, notes}.
    Never returns the API key value.

    An EIA API v2 key is required for fuel_prices and fuel_regions (keyless
    requests return HTTP 403 API_KEY_MISSING). Set plugins.entries.fuel-desk.settings
    .eia_api_key or EIA_API_KEY; register free at
    https://www.eia.gov/opendata/register.php. EIA weekly prices are regional
    survey averages (not station prices), lag the survey week, and cover the US
    only. DEMO_KEY works briefly but is shared and rate-limited (HTTP 429).
    """
    return _tools.status(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="💵", summary="Weekly U.S. retail fuel prices")
def fuel_prices(ctx: ToolCall, args: FuelPricesParams) -> object:
    """Get EIA weekly retail fuel prices ($/gal) for a fuel and verified geography.

    `fuel` is regular, midgrade, premium or diesel (default regular). `region` is
    one of the verified geographies: us (default), east_coast (PADD 1), midwest
    (PADD 2), gulf_coast (PADD 3), rocky_mountain (PADD 4) or west_coast (PADD 5).
    `weeks` is 1-12 (default 1); points are returned newest first.

    Reads the EIA API v2 dataset petroleum/pri/gnd live (requires eia_api_key or
    EIA_API_KEY). Returns {ok, fuel, fuel_label, region, region_name, padd, unit:
    '$/gal', frequency: 'weekly', series_id, series_description, weeks, count,
    points: [{period, value, series_id}], latest: {period, value, series_id},
    period, value, source, dataset, docs_url, retrieved_at, note}. `period` is the
    survey week-ending date (YYYY-MM-DD) and value is a float in dollars per
    gallon rounded by EIA to three decimals. `latest` is the newest point.

    Errors (ToolError): missing_key (with signup_url), invalid_key,
    invalid_fuel, invalid_region, invalid_weeks, no_data, rate_limited (HTTP 429),
    network, http, bad_upstream_response, too_large. Values are regional survey
    averages, not station prices, and lag the current week.
    """
    return _tools.prices(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🗺️", summary="Latest fuel prices by US region")
def fuel_regions(ctx: ToolCall, args: FuelRegionsParams) -> object:
    """Get the latest EIA weekly retail price for each verified US region for one fuel.

    `fuel` is regular, midgrade, premium or diesel (default regular).

    One authenticated EIA API v2 request fetches the six verified series (US +
    five PADDs) and picks each region's newest point. Returns {ok, fuel,
    fuel_label, unit: '$/gal', frequency: 'weekly', count, regions: [{region,
    name, padd, series_id, period, value}], missing: [region keys with no data],
    latest_period, source, dataset, docs_url, retrieved_at, note}. Regions are
    ordered us, east_coast, midwest, gulf_coast, rocky_mountain, west_coast.
    Values are regional survey averages, not station prices, and regions can lag.

    Errors (ToolError): missing_key (with signup_url), invalid_key, invalid_fuel,
    no_data, rate_limited, network, http, bad_upstream_response, too_large.
    """
    return _tools.regions(ctx.services, args)


__all__ = [
    "TOOLSET",
    "FuelPricesParams",
    "FuelRegionsParams",
    "fuel_prices",
    "fuel_regions",
    "fuel_status",
    "plugin",
]
