"""Spending Desk for Eva — keyless US federal spending transparency.

Tools (toolset ``spending-desk``):
- ``spending_status``    endpoints, limits, caveats and live-verification notes
- ``spending_search``    normalized award search (contracts, grants or both)
- ``spending_by_agency`` awarding-agency totals for a date range
- ``spending_detail``    one award's normalized detail

CLI: ``eva spending status | search | by-agency | detail``.
"""

from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import ByAgencyParams, DetailParams, SearchParams

plugin = Plugin()
_cli.register(plugin)

TOOLSET = "spending-desk"


@plugin.tool(
    toolset=TOOLSET,
    emoji="💵",
    summary="Show spending desk endpoints, limits and caveats",
)
def spending_status(ctx: ToolCall) -> object:
    """Report USAspending API endpoints, limits, caveats and verification notes.

    No network request. Returns {ok, plugin, version, toolset, keyless,
    verified_on, source, endpoints, award_type_codes, coverage, limits,
    timeout_seconds, attribution, caveats, notes}. Amounts are reported
    obligations for prime awards, not outlays, and data lags real-world
    activity.
    """
    return _tools.handle_status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🔎",
    summary="Search US federal awards (USAspending)",
)
def spending_search(ctx: ToolCall, args: SearchParams) -> object:
    """Search federal prime awards via USAspending spending_by_award.

    All filters are optional: `query` (keywords), `recipient` (recipient name
    text), `agency` (toptier awarding agency name), `award_type` (contracts,
    grants or both; default contracts), `state` (2-letter place-of-performance
    code), `start_date`/`end_date` (YYYY-MM-DD, default last 90 days, earliest
    2007-10-01) and `limit` (1-25, default 10). Returns {ok, filters, dates,
    count, has_next, results, notes, ...}; each result is {award_id, detail_id,
    recipient, amount, agency, sub_agency, description_short, start_date,
    end_date, url}. Amounts are obligations (not outlays) for prime awards.
    award_type=both issues two requests (USAspending rejects mixed code
    groups) and merges by amount descending. Zero matches return count 0 with a
    note; use detail_id or award_id with spending_detail.
    """
    return _tools.handle_search(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🏛️",
    summary="Federal spending totals by awarding agency",
)
def spending_by_agency(ctx: ToolCall, args: ByAgencyParams) -> object:
    """Sum federal obligations by awarding agency via spending_by_category.

    Arguments: `award_type` (contracts, grants or both; default contracts),
    optional `start_date`/`end_date` (YYYY-MM-DD, default last 90 days) and
    `limit` (1-15, default 10). Returns {ok, award_type, start_date, end_date,
    limit, count, has_next, spending_level, results, notes, ...}; each result
    is {agency, code, amount}. The category endpoint reports obligations
    (spending_level 'transactions') and does not provide award counts or
    outlays.
    """
    return _tools.handle_by_agency(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🧾",
    summary="Fetch one federal award's details",
)
def spending_detail(ctx: ToolCall, args: DetailParams) -> object:
    """Fetch one award's detail from USAspending /api/v2/awards/{id}/.

    `award_id` is either the generated detail_id from spending_search (e.g.
    CONT_AWD_… or ASST_NON_…) or a plain Award ID (PIID/FAIN such as
    'HT940216C0001' or 'NY-2024-057'), which is resolved through an award_ids
    search first. Returns {award_id, detail_id, category, recipient,
    recipient_uei, amount, agency, sub_agency, description, dates, place,
    naics, psc, cfda, resolved_via, url, attribution, fetched_at}. Missing
    awards return a not_found tool error.
    """
    return _tools.handle_detail(ctx.services, args)


__all__ = [
    "ByAgencyParams",
    "DetailParams",
    "SearchParams",
    "TOOLSET",
    "plugin",
    "spending_by_agency",
    "spending_detail",
    "spending_search",
    "spending_status",
]
