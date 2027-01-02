"""Census Desk for Eva — U.S. Census ACS 5-year demographics from api.census.gov.

Tools (toolset ``census-desk``):
- ``census_status``      source, available years, key status, limits and caveats (optional probe)
- ``census_indicators``  curated ACS indicator list with variable codes and descriptions
- ``census_profile``     ACS 5-year estimates and margins of error for states/counties/places

Data queries require an API key (Census Bureau policy since May 2026), read from the
``census_api_key`` setting, the ``CENSUS_API_KEY`` environment variable or profile
secret. Metadata endpoints are keyless. HTTP is HTTPS-only with fixed base URL, timeout
and 8 MB body caps; the key is redacted from errors and omitted from source_url. No
cache, telemetry or subprocess is used.
"""

from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from .tools import (
    ProfileParams,
    StatusParams,
    handle_indicators,
    handle_profile,
    handle_status,
)

plugin = Plugin()
_cli.register(plugin)

TOOLSET = "census-desk"


@plugin.tool(toolset=TOOLSET, emoji="🏛️", summary="U.S. Census ACS source status and limits")
def census_status(ctx: ToolCall, args: StatusParams) -> object:
    """Report census-desk source details, available ACS 5-year years, key status and caveats.

    Without `probe` this is local only: base URL, dataset acs/acs5, available years
    (2021-2024 verified; 2024 is the default), whether an API key is configured (the key
    value is never returned), limits and ACS caveats. With `probe: true` it checks the
    keyless variable-metadata endpoint and, when a key is configured, runs a one-row
    state data query; results are reported under `probe`, not raised. Without a key the
    data probe reports reason key_required because the Census Data API requires an API
    key for data queries since May 2026.
    """
    return handle_status(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📚", summary="Curated ACS indicators and variable codes")
def census_indicators(ctx: ToolCall) -> object:
    """List the curated ACS 5-year indicators used by census_profile (no network, no key).

    Returns {ok, dataset, year_default, available_years, count, derived_count, variables,
    education_components, derived, caveats, source, notes}. Each variable entry has {key,
    label, estimate, moe, unit, concept, table}: population (B01003_001E), median_age
    (B01002_001E), median_household_income (B19013_001E), households (B25003_001E),
    owner_occupied (B25003_002E), renter_occupied (B25003_003E), labor_force
    (B23025_003E), unemployed (B23025_005E), adults_25_plus (B15003_001E). Derived
    indicators: bachelors_or_higher (sum of B15003_022E..025E), pct_bachelors_or_higher,
    owner_occupied_pct, renter_occupied_pct and unemployment_rate.
    """
    return handle_indicators(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="📊", summary="ACS 5-year demographic profile")
def census_profile(ctx: ToolCall, args: ProfileParams) -> object:
    """Fetch ACS 5-year estimates with margins of error for a state, county or place.

    `level` is 'state' (default), 'county' or 'place'. For level='state', `state` is a
    2-letter abbreviation (CA) or 2-digit FIPS (06); omit it for all states. For county
    and place, `state` is required and `county` (1-3 digit FIPS, e.g. 061) or `place`
    (1-5 digit FIPS, e.g. 51000) optionally narrows to one geography; omit it for all
    counties/places in the state. `year` is 2021-2024 (default 2024). `limit` caps rows
    (1-100; default 60 for all states, 25 otherwise).

    Returns {ok, level, year, dataset, dataset_title, period, geography, count, matched,
    limit, truncated, rows, source, source_url, fetched_at, notes}. Each row is {name,
    level, state, county?, place?, variables}. Every variable in `variables` is {value,
    moe} (values may be null with a note when the Census Bureau suppresses them);
    derived entries also carry derived=true and a null moe. All data queries require an
    API key (setting census_api_key or CENSUS_API_KEY): without one this returns a
    key_required tool error. ACS 5-year figures are survey estimates with sampling error,
    not counts; margins of error are at 90% confidence.
    """
    return handle_profile(ctx.services, args)


__all__ = [
    "ProfileParams",
    "StatusParams",
    "TOOLSET",
    "census_indicators",
    "census_profile",
    "census_status",
    "plugin",
]
