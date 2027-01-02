"""Housing Desk for Eva — HUD USER Fair Market Rents and Income Limits.

Tools (toolset ``housing-desk``):
- ``housing_status``         source, endpoints, token status, limits and caveats (no network)
- ``housing_fmr``            state Fair Market Rents normalized to br0..br4 rents
- ``housing_income_limits``  state income limits normalized to median family income + 1-8 person limits
- ``housing_search``         list states (no network) or filter a state's FMR areas by name

All HUD data calls require a HUD USER API token from the ``hud_api_token`` setting
or ``HUD_API_TOKEN`` environment variable, sent as ``Authorization: Bearer <token>``
to https://www.huduser.gov/hudapi/public/fmr. Read-only HTTPS GETs with a fixed host
allowlist, timeout and response-size cap; the token is never echoed, logged or
included in errors/source URLs. No telemetry, subprocesses or extra dependencies.
"""

from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from .tools import (
    FmrParams,
    IncomeLimitsParams,
    SearchParams,
    handle_fmr,
    handle_income_limits,
    handle_search,
    handle_status,
)

plugin = Plugin()
_cli.register(plugin)

TOOLSET = "housing-desk"


@plugin.tool(toolset=TOOLSET, emoji="🏘️", summary="HUD USER API status and caveats")
def housing_status(ctx: ToolCall) -> object:
    """Report housing-desk source details, endpoints, token readiness, limits and caveats.

    No network request is made. Returns {ok, plugin, source, api_base, endpoints, docs_url,
    token_url, key_configured (boolean), key_source ("setting"/"env"/"secret"/null),
    auth_scheme, verified_on, verified_notes, limits, caveats, notes}. The HUD token value is
    never returned; only whether one is configured and where it came from. Keyless HUD calls
    were verified live on 2027-01-02 to return HTTP 401 {"error":"Unauthenticated"}.
    """
    return handle_status(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="🏠", summary="State Fair Market Rents (br0-br4)")
def housing_fmr(ctx: ToolCall, args: FmrParams) -> object:
    """Fetch HUD Fair Market Rents for a state, normalized into br0..br4 rents.

    `state` is a two-letter HUD code (e.g. CA, NY, DC, PR). `year` is optional (four digits,
    e.g. 2026); omit it for HUD's latest data year. Calls HUD GET
    /hudapi/public/fmr/statedata/{STATE}?year= with an Authorization: Bearer token and returns
    {ok, service:"fmr", state, state_name, year, count, counts:{metroareas,counties}, areas,
    source, source_url, caveats, notes}. Each area is {area_type ("metro"|"county"), code, name,
    county_name, town_name, metro_name, state, state_name, small_area, fmr_percentile,
    rents:{br0,br1,br2,br3,br4}} where br0 is the Efficiency (studio) FMR and br1..br4 are the
    1- to 4-bedroom FMRs in USD. FMRs are HUD gross-rent estimates (rent plus utility
    allowance), not market listings. Without a token this returns a ToolError with
    details.reason="missing_key".
    """
    return handle_fmr(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="💵", summary="State income limits by household size")
def housing_income_limits(ctx: ToolCall, args: IncomeLimitsParams) -> object:
    """Fetch HUD income limits for a state, normalized by median family income and household size.

    `state` is a two-letter HUD code (e.g. CA, NY, DC, PR). `year` is optional (four digits);
    omit it for HUD's latest data year. Calls HUD GET /hudapi/public/il/statedata/{STATE}?year=
    with an Authorization: Bearer token and returns {ok, service:"income_limits", state,
    state_name, year, household_sizes:[1..8], count, areas, source, source_url, caveats, notes}.
    Each area is {area_type ("state"|"metro"|"county"), code, name, county_name, town_name,
    metro_name, state, state_name, median_family_income, limits}. `limits` has three tiers
    ("extremely_low_30", "very_low_50", "low_80"), each a map of household size "1".."8" to a
    USD income limit (null if HUD did not publish a value). These are HUD program eligibility
    ceilings, not general affordability thresholds. Without a token this returns a ToolError
    with details.reason="missing_key".
    """
    return handle_income_limits(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🔎", summary="Search HUD states or FMR areas")
def housing_search(ctx: ToolCall, args: SearchParams) -> object:
    """List HUD state/territory codes or filter a state's Fair Market Rent areas by name.

    With `state` omitted this returns {ok, service:"search", mode:"states", query, count,
    returned, truncated, limit, states:[{code,name}], source, notes} from the built-in
    50-states-plus-DC-and-territories table and makes no network call. `query` optionally
    filters the state list by code/name.

    With `state` set it fetches that state's FMR data (same call as housing_fmr, honoring
    optional `year`) and returns {ok, service:"search", mode:"areas", state, year, query,
    count, returned, truncated, limit, areas:[...same shape as housing_fmr...], source,
    source_url, caveats, notes}. `query` matches case-insensitively against area code, name,
    county_name, town_name, metro_name and state_name; every whitespace-separated word must
    appear. `limit` is 1-200 (default 100). Without a token this returns a ToolError with
    details.reason="missing_key" whenever a state is supplied.
    """
    return handle_search(ctx.services, args)


__all__ = [
    "FmrParams",
    "IncomeLimitsParams",
    "SearchParams",
    "TOOLSET",
    "housing_fmr",
    "housing_income_limits",
    "housing_search",
    "housing_status",
    "plugin",
]
