"""Drought Desk for Eva — US Drought Monitor state, history and county statistics."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import CountyParams, HistoryParams, StateParams

plugin = Plugin()
TOOLSET = "drought-desk"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🌾",
    summary="Drought sources, coverage, limits and disclaimers",
)
def drought_status(ctx: ToolCall) -> object:
    """US Drought Monitor source details, coverage, limits and caveats (no network).

    Returns {ok, plugin, version, verified_at, checked_at, coverage, limits, sources,
    settings, caveats, disclaimers}. Sources:
    - usdm: keyless statistics API at https://usdmdataservices.unl.edu/api (verified
      2027-01-02; swagger 114 paths). StateStatistics / CountyStatistics
      GetDroughtSeverityStatisticsByAreaPercent and GetDSCI; dates M/D/YYYY;
      statisticsType=1 is traditional cumulative (d0 = D0 or worse), 2 is categorical.
      Coverage: 50 states, DC and Puerto Rico (AS/GU/MP/VI returned no rows). Weekly
      maps dated Tuesday and released Thursday; latest map at check was 2026-12-29.
      The CurrentDroughtConditions routes returned HTTP 404 and are not in the swagger.
    - canada: Agriculture and Agri-Food Canada Drought Watch is link-only; no keyless
      API is implemented and the host timed out on 2027-01-02.
    USDM statistics are weekly aggregates, not a forecast; official drought
    declarations and water restrictions prevail. Map courtesy of NDMC.
    """
    return _tools.status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🌵",
    summary="Latest US Drought Monitor statistics for a state",
)
def drought_state(ctx: ToolCall, args: StateParams) -> object:
    """Latest weekly U.S. Drought Monitor statistics for a US state, DC or Puerto Rico.

    `state` accepts a 2-letter USPS code (CA), full name (California) or 2-digit FIPS
    (06). Queries StateStatistics/GetDroughtSeverityStatisticsByAreaPercent with
    statisticsType=1 over the last 45 days, selects the newest mapDate, and merges the
    Drought Severity and Coverage Index from StateStatistics/GetDSCI when available.

    Returns {ok, fetched_at, source, state, state_name, state_fips, date, valid_start,
    valid_end, categories:{d0,d1,d2,d3,d4}, none_percent, any_drought_percent,
    severe_plus_percent, dsci, source_url, note}. `categories` are USDM traditional
    cumulative percentages of state area: d0 = D0 or worse (any drought), d1 = D1 or
    worse, d2 = severe or worse (severe_plus_percent), ..., d4 = exceptional.
    `dsci` is 0-500 (None if the DSCI request failed; dsci_error explains). Maps are
    weekly Tuesday snapshots released Thursdays — not a forecast; local conditions
    vary inside a state. Invalid state -> ToolError reason invalid_state.
    """
    return _tools.state(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📈",
    summary="Weekly US Drought Monitor history for a state",
)
def drought_history(ctx: ToolCall, args: HistoryParams) -> object:
    """Weekly U.S. Drought Monitor history for a state (up to 52 weeks).

    `state` is a 2-letter code, name or 2-digit FIPS; `weeks` 1-52 (default 12).
    Queries StateStatistics/GetDroughtSeverityStatisticsByAreaPercent with
    statisticsType=1 over the requested range and merges StateStatistics/GetDSCI by
    map date when available.

    Returns {ok, fetched_at, source, state, state_name, state_fips, weeks, count,
    first_date, last_date, points, source_url, note}. Each point is {date, d0, d1, d2,
    d3, d4, none_percent, dsci}, oldest to newest. d0..d4 are cumulative percent of
    state area (d0 = D0 or worse; d2 = severe or worse). Weekly snapshots, not a
    forecast. Empty range -> ToolError reason not_found.
    """
    return _tools.history(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📍",
    summary="Latest USDM statistics for a county or state counties",
)
def drought_county(ctx: ToolCall, args: CountyParams) -> object:
    """Latest weekly U.S. Drought Monitor statistics for counties.

    Provide `county_fips` (5-digit county FIPS, e.g. 06037) for one county, OR
    `state` (2-letter code, name or 2-digit FIPS) to list that state's counties on the
    latest USDM map (optionally filter with `county`, a case-insensitive name
    substring, and cap with `limit` 1-25, default 15). Do not pass both county_fips
    and state.

    Single county returns {ok, fetched_at, source, county_fips, county, state,
    state_name, date, valid_start, valid_end, categories, none_percent,
    any_drought_percent, severe_plus_percent, dsci, source_url, note}. State listing
    returns {ok, ..., state, state_name, state_fips, date, county_filter, count,
    total_counties, truncated, counties:[{county_fips, county, state, date,
    categories, none_percent, any_drought_percent, severe_plus_percent, dsci}], note}
    sorted by severity then county name. D0-D4 are cumulative percentages of county
    area. Weekly Tuesday snapshots released Thursdays — not a forecast; local
    conditions vary inside a county. County DSCI from CountyStatistics/GetDSCI is
    merged when available.
    """
    return _tools.county(ctx.services, args)


_cli.register(plugin)


__all__ = [
    "TOOLSET",
    "CountyParams",
    "HistoryParams",
    "StateParams",
    "drought_county",
    "drought_history",
    "drought_state",
    "drought_status",
    "plugin",
]
