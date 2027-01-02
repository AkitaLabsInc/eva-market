"""Permits Desk for Eva — keyless NYC and Chicago building permit search via Socrata.

Tools (toolset ``permits-desk``):
- ``permits_status``  datasets, verified columns, coverage, update lag and caveats (no network)
- ``permits_search``  search permits by address or text in NYC or Chicago
- ``permits_detail``  full normalized record for one NYC job filing or Chicago permit
- ``permits_recent``  latest permits for a city

No API key is required. HTTP is HTTPS-only to fixed allowlisted Socrata hosts with a
descriptive User-Agent, timeout and 8 MiB body cap; no cache, telemetry or subprocess
is used.
"""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import PermitsDetailParams, PermitsRecentParams, PermitsSearchParams

plugin = Plugin()
TOOLSET = "permits-desk"


@plugin.tool(toolset=TOOLSET, emoji="🏗️", summary="Permits Desk datasets, columns and caveats")
def permits_status(ctx: ToolCall) -> object:
    """Report permit data sources, live-verified columns, coverage, lag and caveats (no network).

    Returns {ok, plugin, version, keyless, verified_on, sources (nyc and chicago),
    limits, settings, timeout_seconds, user_agent, caveats, notes}. Documents the actual
    live Socrata column names (NYC ic3t-wcy2 uses pre__filing_date, job__, house__,
    zip, not pre_filing_date; Chicago ydr8-5enu uses id, permit_, issue_date,
    work_description, reported_cost and contact_1..15_type/name), coverage, update-lag
    notes, and caveats: public records are not zoning/legal advice, statuses can lag,
    and NYC excludes DOB NOW filings. Keyless; makes no network request.
    """
    return _tools.status(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="🔎", summary="Search NYC or Chicago building permits")
def permits_search(ctx: ToolCall, args: PermitsSearchParams) -> object:
    """Search NYC DOB job filings or Chicago building permits in a look-back window.

    `city` is 'nyc' or 'chicago'. `query` is optional: a street/address substring
    (matched with SoQL LIKE on the address fields) or a name/description term
    (matched with Socrata full-text $q). `borough` optionally filters NYC rows to
    BRONX, BROOKLYN, MANHATTAN, QUEENS or STATEN ISLAND (rejected for Chicago).
    `since_days` is 1-365 (omit for default_since_days=30); `limit` is 1-25 (omit for
    default_search_limit=10).

    Returns {ok, plugin, city, query, borough, since_days, since_date, limit, count,
    matched, returned, truncated, results, source, source_url, verified_on, notes}.
    Each result is {city, id, type, status, address, borough, description_short,
    filed_date, issue_date, cost, applicant, contractor, lat, lon, url}. NYC `id` is
    the job number (job__); Chicago `id` is the record id (use permits_detail for the
    permit number and contact slots).

    NYC's pre__filing_date is stored as M/D/YYYY text, so the plugin matches month
    LIKE patterns, then parses/filters/sorts client-side from a capped sample (<=500
    fetched rows) and discloses any truncation. Chicago uses ISO issue_date filters
    server-side. Permit records are public filings, not zoning or legal advice;
    statuses may lag or be amended.
    """
    return _tools.search(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📋", summary="Full NYC job filing or Chicago permit record")
def permits_detail(ctx: ToolCall, args: PermitsDetailParams) -> object:
    """Fetch one normalized NYC DOB job filing or Chicago building permit by id.

    `city` is 'nyc' or 'chicago'. `id` is the NYC job number (job__), the NYC internal
    job_s1_no, the Chicago record id (id, e.g. N3013000) or the Chicago permit number
    (permit_, e.g. B200520841). Returns {ok, plugin, city, id, type, status, address,
    borough, description, description_short, filed_date, issue_date, cost, applicant,
    contractor, lat, lon, url, ...} with source-specific fields: NYC also carries
    job_number, job_s1_no, doc, job_status/job_status_descrp, latest_action_date,
    signoff_date, applicant_name/title/license, owner, block, lot, bin, bbl, zip,
    community_board, landmarked, dwelling units; Chicago carries permit_number,
    permit_status/permit_milestone, work_type, contacts (contact slots 1-15), owner,
    community_area and ward. Also includes records_matched, duplicate_rows, source,
    source_url and verified_on.

    Duplicate NYC rows observed upstream are collapsed. Unknown ids return a not_found
    ToolError. Records are public filings and may be amended later; not zoning or legal
    advice.
    """
    return _tools.detail(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🕒", summary="Latest building permits by city")
def permits_recent(ctx: ToolCall, args: PermitsRecentParams) -> object:
    """Return the latest NYC job filings or Chicago building permits.

    `city` is 'nyc' or 'chicago'; `limit` is 1-25 (omit for default_search_limit=10).
    Returns {ok, plugin, city, limit, count, matched, returned, truncated, results,
    source, source_url, verified_on, notes} using the same item shape as
    permits_search. NYC latest rows are found by matching the last 90 days' month
    patterns and sorting client-side (widening to 365 days if empty); Chicago uses
    $order=issue_date DESC. Public records only; statuses may lag and are not zoning or
    legal advice.
    """
    return _tools.recent(ctx.services, args)


_cli.register(plugin)

__all__ = [
    "TOOLSET",
    "PermitsDetailParams",
    "PermitsRecentParams",
    "PermitsSearchParams",
    "permits_detail",
    "permits_recent",
    "permits_search",
    "permits_status",
    "plugin",
]
