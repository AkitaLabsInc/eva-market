"""Lobby Desk for Eva — U.S. federal lobbying disclosures via the Senate LDA API v1.

Tools (toolset ``lobby-desk``):
- ``lobby_status``       source, auth configuration, coverage, limits and caveats
- ``lobby_search``       search LD1/LD2 filings by client, registrant or lobbyist
- ``lobby_detail``       one filing with lobbyists, issues and amounts
- ``lobby_registrants``  registrant (lobbying firm) lookup

CLI: ``eva lobby status | search | detail | registrants``.
"""

from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import DetailParams, RegistrantsParams, SearchParams

plugin = Plugin()
_cli.register(plugin)

TOOLSET = "lobby-desk"


@plugin.tool(
    toolset=TOOLSET,
    emoji="📋",
    summary="Show lobby desk source, auth status, limits and money-in-politics caveats",
)
def lobby_status(ctx: ToolCall) -> object:
    """Report Senate LDA API v1 endpoints, auth configuration and caveats.

    No network request. Returns {ok, plugin, version, toolset, tools,
    verified_on, keyless, key_required, auth_required, auth_configured,
    auth_source, auth, source, endpoints, coverage, limits, rate_limits,
    timeout_seconds, attribution, caveats, notes}. The API is keyless; the
    optional lda_api_key setting or LDA_API_KEY environment variable raises
    the throttle from 15 to 120 requests/minute and is never echoed. Caveats:
    self-reported filings, frequent amendments, null amounts mean not reported
    (not zero), U.S. federal LDA only, not legal advice.
    """
    return _tools.handle_status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🔎",
    summary="Search U.S. federal lobbying disclosures (Senate LDA filings)",
)
def lobby_search(ctx: ToolCall, args: SearchParams) -> object:
    """Search U.S. federal LDA filings via the Senate LDA API (keyless).

    Optional `query` is name text matched per `match`: 'any' (default; merges
    client_name, registrant_name and lobbyist_name searches in three
    requests), 'client', 'registrant' or 'lobbyist'. Optional `year` is 2019
    through the current year; `filing_type` is an LDA code (RR, RA, Q1-Q4,
    MM, YY, ...); `limit` is 1-25 (default 10); `page` is 1-100 (default 1; an
    explicit page, even 1, requires a filter, so unfiltered first-page searches
    omit it; page > 1 needs a filter). Results are newest-posted first
    (ordering=-dt_posted). Returns {ok, query, match, year, filing_type,
    limit, page, count, total_results, has_more, api_counts, results, notes,
    attribution, fetched_at}. Each result is {id (filing UUID), client_name,
    client_id, registrant_name, registrant_id, filing_year, filing_period,
    filing_period_label, filing_type, filing_type_label, income, expenses,
    dt_posted, url (official filing document)}. With match='any', total_results
    is null and api_counts gives each name query's per-field API total.
    """
    return _tools.handle_search(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📄",
    summary="Fetch one lobbying disclosure filing (lobbyists, issues, amounts)",
)
def lobby_detail(ctx: ToolCall, args: DetailParams) -> object:
    """Fetch one Senate LDA filing by filing UUID.

    `id` is the filing UUID returned by lobby_search in `id`. Returns {ok, id,
    client, client_id, client_description, client_state, client_country,
    registrant, registrant_id, house_registrant_id, registrant_description,
    year, period, period_label, type, type_label, income, expenses,
    expenses_method, expenses_method_label, lobbyists, lobbyist_count, issues
    ([{code, name, description}]), issue_count, posted_by, dt_posted,
    termination_date, foreign_entities, affiliated_organizations,
    conviction_disclosures, url, api_url, notes, attribution, fetched_at}.
    Amounts are self-reported; null means not reported (never zero). Notes
    flag amendment and no-activity filings. Not legal advice.
    """
    return _tools.handle_detail(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🏢",
    summary="Look up LDA registrants (lobbying firms)",
)
def lobby_registrants(ctx: ToolCall, args: RegistrantsParams) -> object:
    """Look up Senate LDA registrants (lobbying firms), keyless.

    Optional `query` filters by registrant name; `limit` is 1-25 (default 10);
    `page` is 1-100 (default 1). Returns {ok, query, limit, page, count,
    total_results, has_more, results, notes, attribution, fetched_at}. Each
    registrant is {id, name, house_registrant_id, description, city, state,
    country, contact_name, dt_updated, url (API resource URL)}.
    """
    return _tools.handle_registrants(ctx.services, args)


__all__ = [
    "DetailParams",
    "RegistrantsParams",
    "SearchParams",
    "TOOLSET",
    "lobby_detail",
    "lobby_registrants",
    "lobby_search",
    "lobby_status",
    "plugin",
]
