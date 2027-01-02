"""Holiday Desk for Eva — keyless Nager.Date public holidays, next dates and long weekends.

Tools (toolset ``holiday``):
- ``holiday_status``        Nager.Date endpoints, coverage, limits and caveats (no network)
- ``holiday_countries``     supported country/territory codes (optional name/code filter)
- ``holiday_list``          public holidays for one country and year (2020-2035), sorted
- ``holiday_next``          upcoming holidays worldwide or for one country (max 10)
- ``holiday_long_weekend``  long-weekend suggestions for one country and year

CLI: ``eva holiday status | countries | list | next | long-weekend``.
"""

from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import CountriesParams, ListParams, LongWeekendParams, NextParams

plugin = Plugin()
_cli.register(plugin)

TOOLSET = "holiday"


@plugin.tool(
    toolset=TOOLSET,
    emoji="📅",
    summary="Show Nager.Date holiday desk status and endpoints",
)
def holiday_status(ctx: ToolCall) -> object:
    """Report Nager.Date endpoints, coverage, limits, caveats and verification notes.

    No network request. Returns {ok, plugin, keyless, source, api_base, coverage, limits,
    timeout_seconds, sources, caveats, verified, verified_notes, notes}. Nager.Date is a
    community-maintained open-source project, not an official government source;
    regional/local holidays vary and important dates should be verified officially.
    """
    return _tools.handle_status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🌍",
    summary="List Nager.Date countries and codes",
)
def holiday_countries(ctx: ToolCall, args: CountriesParams) -> object:
    """List countries/territories supported by Nager.Date.

    `query` optionally filters by case-insensitive name substring or exact ISO
    3166-1 alpha-2 code (e.g. 'CA'); `limit` is 1-200 (default 200). AvailableCountries
    listed 205 entries on 2027-01-02, so the 200-row cap means a complete sweep needs
    a query filter. Returns {ok, service, query, limit, count, matched, total,
    countries, source, request_url, note?}; each country is {code, name}.
    """
    return _tools.handle_countries(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🎉",
    summary="List public holidays for a country and year",
)
def holiday_list(ctx: ToolCall, args: ListParams) -> object:
    """List Nager.Date public holidays for one country and year.

    `country` is a 2-letter ISO 3166-1 alpha-2 code (required); `year` is 2020-2035
    (default: current UTC year). Returns {ok, service, country, year, count,
    regional_count, holidays, source, request_url, note?}; each holiday is {date,
    name, local_name?, global?, types?, counties?}, sorted by date. Rows with
    global=false are regional/local holidays applying only in the listed counties
    (ISO 3166-2 subdivision codes). Community-maintained data — verify official
    sources for legal, payroll or travel decisions.
    """
    return _tools.handle_list(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="⏭️",
    summary="List upcoming public holidays",
)
def holiday_next(ctx: ToolCall, args: NextParams) -> object:
    """List upcoming Nager.Date public holidays worldwide or for one country.

    `country` is an optional ISO 3166-1 alpha-2 code; omit it for worldwide results
    (NextPublicHolidaysWorldwide covers today through the next 7 days inclusive).
    `limit` is 1-10 (default 10). Returns {ok, service, scope, country, limit, count,
    total, holidays, source, request_url, note?}; each holiday is {date, name,
    local_name?, global?, types?, counties?, country_code, country_name?}, sorted by
    date then country then name. Upstream ordering is not guaranteed, so the plugin
    sorts client-side.
    """
    return _tools.handle_next(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🗓️",
    summary="Find long-weekend opportunities",
)
def holiday_long_weekend(ctx: ToolCall, args: LongWeekendParams) -> object:
    """List Nager.Date long-weekend suggestions for one country and year.

    `country` is a 2-letter ISO 3166-1 alpha-2 code (required); `year` is 2020-2035
    (default: current UTC year). Returns {ok, service, country, year, count,
    long_weekends, source, request_url, note?}; each suggestion is {start_date,
    end_date, day_count, need_bridge_day, bridge_days}, sorted by start date.
    Bridge days are Nager.Date's own suggestion — confirm they are non-working days
    for the relevant office before booking.
    """
    return _tools.handle_long_weekend(ctx.services, args)


__all__ = [
    "CountriesParams",
    "ListParams",
    "LongWeekendParams",
    "NextParams",
    "TOOLSET",
    "holiday_countries",
    "holiday_list",
    "holiday_long_weekend",
    "holiday_next",
    "holiday_status",
    "plugin",
]
