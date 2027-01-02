"""Court Desk for Eva — U.S. court records via the CourtListener REST API v4.

Tools (toolset ``court-desk``):
- ``court_status``  source, token configuration, coverage, limits and caveats
- ``court_search``  case-law opinion or PACER/RECAP docket search
- ``court_detail``  one opinion cluster (metadata + text excerpt) or docket
- ``court_courts``  CourtListener court registry lookup (keyless)

CLI: ``eva court status | search | detail | courts``.
"""

from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import CourtsParams, DetailParams, SearchParams

plugin = Plugin()
_cli.register(plugin)

TOOLSET = "court-desk"


@plugin.tool(
    toolset=TOOLSET,
    emoji="⚖️",
    summary="Show court desk source, token status, limits and legal-research caveats",
)
def court_status(ctx: ToolCall) -> object:
    """Report CourtListener API v4 endpoints, token configuration and caveats.

    No network request. Returns {ok, plugin, version, toolset, tools,
    verified_on, keyless, key_required, auth_required, auth_configured,
    auth_source, auth, source, endpoints, coverage, limits, rate_limits,
    timeout_seconds, attribution, caveats, notes}. A CourtListener API token
    (courtlistener_api_key setting or COURTLISTENER_API_KEY) is required for
    court_search and court_detail; court_courts and court_status are keyless.
    Never includes the token value. Not legal advice — verify official court
    records.
    """
    return _tools.handle_status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🔎",
    summary="Search U.S. court opinions or dockets (CourtListener v4)",
)
def court_search(ctx: ToolCall, args: SearchParams) -> object:
    """Search U.S. case law or PACER/RECAP dockets via CourtListener v4.

    Requires a CourtListener API token. `query` (required) is search text;
    optional `type` is 'opinions' (default, case law) or 'dockets';
    `court` is a court id (parent ids include child courts); `filed_after`
    and `filed_before` are YYYY-MM-DD; `order_by` is 'newest' (default),
    'oldest' or 'relevance'; `limit` is 1-20 (default 10). Returns {ok, query,
    type, court, filed_after, filed_before, order_by, limit, count,
    total_results, has_more, results, notes, attribution, fetched_at}. Each
    result is {id, kind, case_name, court, court_id, date_filed, citations,
    citation, summary_short, docket_number, url, source:'CourtListener'};
    opinion rows add docket_id (id is the cluster id used by court_detail),
    docket rows add date_terminated and suit_nature. summary_short is a
    stripped search snippet, not the holding. Opinion search covers published
    statuses only by default. Errors: invalid_query, invalid_type,
    invalid_court, invalid_date, invalid_date_range, invalid_order_by,
    invalid_limit, auth_required, rate_limited, not_found, http_error,
    network_error, invalid_response, response_too_large, internal_error.
    """
    return _tools.handle_search(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📄",
    summary="Fetch an opinion cluster with a text excerpt, or a docket",
)
def court_detail(ctx: ToolCall, args: DetailParams) -> object:
    """Fetch one CourtListener opinion cluster or docket by id.

    Requires a CourtListener API token. `id` is a positive integer; `kind` is
    'opinion' (default; id is an opinion-cluster id as returned by
    court_search type=opinions) or 'docket' (id is a docket id from
    court_search type=dockets). Opinion detail returns {ok, id, kind,
    case_name, court, court_id, court_homepage, date_filed, citations,
    citation, judges, precedential_status, citation_count, syllabus,
    text_excerpt, text_truncated, text_chars, text_source, opinion_id,
    docket_id, docket_number, url, notes, attribution, fetched_at};
    text_excerpt comes from the first sub-opinion (html_with_citations
    preferred), is capped at 3000 characters, and is null if no opinion text
    could be read. Docket detail returns {ok, id, kind, case_name, court,
    court_id, court_homepage, date_filed, date_terminated, docket_number,
    judges, nature_of_suit, cause, pacer_case_id, cluster_ids, text_excerpt:
    null, url, notes, attribution, fetched_at}. Opinion detail makes up to 4
    requests (cluster, opinion, docket, court) and degrades gracefully with
    notes when later lookups fail. Not legal advice.
    """
    return _tools.handle_detail(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🏛️",
    summary="Look up CourtListener courts (keyless)",
)
def court_courts(ctx: ToolCall, args: CourtsParams) -> object:
    """List or prefix-search the CourtListener court registry (no token needed).

    Optional `query` matches court names by prefix against short_name and
    full_name (two prefix queries merged and de-duplicated); optional
    `jurisdiction` is a jurisdiction code (F, FD, FB, FBP, FS, S, SA, ST, SS,
    SAG, TRS, TRA, TRT, TRX, TS, TA, TT, TSP, MA, MT, C, I, T); `limit` is
    1-20 (default 10) and trims the page; `page` is 1-200 (default 1; the API
    serves 20 courts per page). Returns {ok, query, jurisdiction, page, limit,
    count, total_results, api_counts, results, notes, attribution,
    fetched_at}; total_results is null when query is set and api_counts gives
    each prefix query's API total instead. Each court is {id, short_name,
    full_name, jurisdiction, jurisdiction_label, citation_string, in_use, url
    (CourtListener API resource URL), homepage}. Errors: invalid_query,
    invalid_jurisdiction, invalid_limit, invalid_page, rate_limited,
    http_error, network_error, invalid_response, response_too_large.
    """
    return _tools.handle_courts(ctx.services, args)


__all__ = [
    "CourtsParams",
    "DetailParams",
    "SearchParams",
    "TOOLSET",
    "court_courts",
    "court_detail",
    "court_search",
    "court_status",
    "plugin",
]
