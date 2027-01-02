"""Global Stats for Eva — World Bank and WHO Global Health Observatory indicators."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import GlobalCountriesParams, GlobalDataParams, GlobalIndicatorsParams

plugin = Plugin()
TOOLSET = "global-stats"


@plugin.tool(toolset=TOOLSET, emoji="🌍", summary="Global Stats sources, limits, caveats and live-probe notes")
def global_status(ctx: ToolCall) -> object:
    """Report World Bank and WHO GHO endpoints, limits, timeouts, attribution and caveats (no network).

    Returns {ok, plugin, version, keyless, probed_on, sources, limits, settings,
    timeout_seconds, attribution, caveats, notes}. Keyless: World Bank Indicators API v2
    (https://api.worldbank.org/v2) and WHO Global Health Observatory OData API
    (https://ghoapi.azureedge.net/api). Both publish annual/periodic data with lag —
    not real-time. World Bank data is generally CC BY 4.0; WHO GHO data is © WHO and the
    GHO API page states no licence (verify WHO terms; generally non-commercial reuse).
    """
    return _tools.status(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="🗺️", summary="List World Bank countries and aggregates")
def global_countries(ctx: ToolCall, args: GlobalCountriesParams) -> object:
    """List World Bank countries/aggregates, optionally filtered (keyless).

    Returns {ok, source, query, count, total_matched, total_countries, limit, countries,
    attribution, note}. `source` defaults to 'wb' (only the World Bank country list is
    supported). Each country is {iso2, iso3, name, region, income_level}; missing
    values are null. `query` filters case-insensitively over ISO2/ISO3, name, region and
    income level; `limit` is 1-100 (default from plugin setting, 20). The World Bank list
    includes regional and income aggregates (region "Aggregates") as well as countries.
    """
    return _tools.countries(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📚", summary="Find World Bank or WHO indicator codes")
def global_indicators(ctx: ToolCall, args: GlobalIndicatorsParams) -> object:
    """Find indicator codes in the World Bank or WHO GHO catalogs (keyless).

    Returns {ok, source, query, count, total_matched, limit, indicators, attribution,
    note} plus total_catalog when known; each indicator is {code, name, source, topic}
    (topic is null when unknown). `source` is 'wb' or 'who'.

    World Bank: the API has no server-side text search across its ~29,544-indicator
    catalog (q/search are ignored). With no query, the first catalog page is returned.
    A query that matches an indicator-code token is looked up live via
    /indicator/{code}; otherwise (and in addition) it is matched against a curated
    snapshot of common World Bank indicators. Unknown text returns an empty list with a
    note. WHO GHO: fetches the full ~3,099-indicator catalog and filters case-insensitively
    by IndicatorCode/IndicatorName, ranking exact/prefix code matches first. WHO and
    World Bank codespaces differ.
    """
    return _tools.indicators(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📈", summary="Fetch indicator observations for one country")
def global_data(ctx: ToolCall, args: GlobalDataParams) -> object:
    """Fetch indicator observations for one ISO3 country from World Bank or WHO GHO (keyless).

    `source` is 'wb' or 'who'; `country` must be a 3-letter ISO3 code (e.g. CAN);
    `indicator` is a single indicator code valid for that source (World Bank codes look
    like NY.GDP.MKTP.CD; WHO GHO codes look like WHOSIS_000001 — they are not
    interchangeable). `year_from`/`year_to` are optional (1900-2100); `limit` is 1-20
    most-recent observations (default from plugin setting, capped at 20).

    Returns {ok, source, country, iso3, indicator_code, indicator_name, values, count,
    limit, year_from, year_to, meta, attribution, caveats, note} (WHO also returns
    notes). Each value is {year, value, unit, status}; WHO values may also carry
    display (WHO Value string, sometimes with an uncertainty range), low, high and dim1
    (for disaggregated rows such as sex). Values are sorted newest-first; World Bank null
    rows are skipped. Unknown or cross-source codes return a ToolError explaining which
    codespace to use. Data are annual/periodic and lagged — not real-time.
    """
    return _tools.data(ctx.services, args)


_cli.register(plugin)

__all__ = [
    "TOOLSET",
    "GlobalCountriesParams",
    "GlobalDataParams",
    "GlobalIndicatorsParams",
    "global_countries",
    "global_data",
    "global_indicators",
    "global_status",
    "plugin",
]
