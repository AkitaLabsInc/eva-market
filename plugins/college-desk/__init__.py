"""College Desk for Eva — US college data through the College Scorecard API."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import DetailParams, SearchParams

plugin = Plugin()
TOOLSET = "college-desk"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🎓",
    summary="College Scorecard endpoint, key status, limits and data caveats",
)
def college_status(ctx: ToolCall) -> object:
    """College Scorecard API source status, key readiness, limits and caveats. No network.

    Returns {ok, plugin, version, checked_at, source, verified, verified_at, endpoint,
    detail_filter, path_style_endpoint, auth, rate_limits, limits, fields, verification,
    unverified, timeout_seconds, settings, settings_errors, caveats, notes}. `auth`
    reports whether a Scorecard key is configured (scorecard_api_key setting or
    SCORECARD_API_KEY / COLLEGE_SCORECARD_API_KEY in the profile env; the key itself is
    never returned) and whether the low-limited DEMO_KEY fallback is in use. Outcome
    fields are historical cohorts, not rankings; missing values are null, not zero.
    """
    return _tools.status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🏫",
    summary="Search US colleges via the College Scorecard API",
)
def college_search(ctx: ToolCall, args: SearchParams) -> object:
    """Search US institutions via GET https://api.data.gov/ed/collegescorecard/v1/schools.

    Provide at least one of `query` (school name, sent as school.name), `state`
    (2-letter USPS code, sent as school.state) or `ownership` (public,
    private_nonprofit, private_forprofit -> school.ownership 1, 2, 3). `limit` is 1-20
    (default 10) sent as per_page; `page` is zero-indexed 0-100 (default 0). The request
    always names the verified field list explicitly via fields=.

    Returns {ok, fetched_at, source, endpoint, query, state, ownership, ownership_code,
    limit, page, requested_page, total, per_page, retrieved, skipped, count, schools,
    source_url, api_key_source, note, caveats}. Each school is normalized to {id, name,
    city, state, zip, ownership, ownership_code, url, size, admission_rate,
    tuition_in_state, tuition_out_state, median_earnings, completion_rate}; missing
    values are null. latest.* metrics are the most recent data per metric (not
    necessarily the same year); not a ranking.
    """
    return _tools.search(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📊",
    summary="US college detail (cost, admissions, earnings, debt) by id",
)
def college_detail(ctx: ToolCall, args: DetailParams) -> object:
    """Fetch one institution's detail via GET /v1/schools?id=<id>&fields=...

    Uses the verified id-filter endpoint (the path-style /v1/schools/{id} endpoint
    returned HTTP 404 on 2027-01-02). `id` is the College Scorecard numeric school id
    (e.g. 166027).

    Returns {ok, fetched_at, source, endpoint, id, retrieved, total, school, source_url,
    api_key_source, note, caveats}. The school includes the search fields plus {locale,
    sat_average, attendance_cost, median_debt_completers, pell_grant_rate,
    retention_rate}; missing values are null. An unknown id becomes a ToolError with
    reason not_found. Outcomes are historical cohorts, not rankings; verify with the
    school and College Navigator.
    """
    return _tools.detail(ctx.services, args)


_cli.register(plugin)


__all__ = [
    "TOOLSET",
    "DetailParams",
    "SearchParams",
    "college_detail",
    "college_search",
    "college_status",
    "plugin",
]
