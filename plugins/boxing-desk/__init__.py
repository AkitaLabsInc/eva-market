"""Boxing Desk for Eva — professional boxing schedule, results and boxer profiles via Boxerbook."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import BoxerParams, ResultsParams, ScheduleParams

plugin = Plugin()
TOOLSET = "boxing-desk"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🥊",
    summary="Boxerbook source, key readiness, limits and caveats (no network)",
)
def boxing_status(ctx: ToolCall) -> object:
    """Report boxing-desk's verified source, key readiness, limits and caveats. No network.

    Source: https://boxerbook.com/v1 (OpenAPI 3.1 at /v1/openapi.json; docs at
    https://boxerbook.com/developers and https://boxerbook.ai/developers/boxing-api),
    live-verified on 2027-01-02. Keyless: /v1/status, /v1/schedule, /v1/results,
    /v1/boxers/search, /v1/rankings/{division}. Key-required: /v1/boxers/{id},
    /v1/boxers/{id}/bouts, /v1/bouts/{id}, /v1/events/{id} (free key at
    https://boxerbook.com/developers/account). Keyless limits: 60 requests/min and 50/day
    (UTC) per IP; lists max 50 rows; schedule/results window capped at 400 bouts
    (truncated=true). Schedule only supports when=today|tonight|weekend|30d; results only
    days=1..14.

    Returns {ok, plugin, version, checked_at, source, verified, verified_at, base_url,
    host, docs, auth, rate_limits, endpoints, limits, coverage, division_names,
    verification, unverified, timeout_seconds, settings, caveats, notes}. Caveats include
    varying sanctioning bodies, lagging records, confirmation status/sources on results,
    broadcaster/affiliate-link changes, no arbitrary date ranges, and not betting advice.
    """
    return _tools.status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📅",
    summary="Upcoming boxing cards via Boxerbook (UTC start times, broadcasters)",
)
def boxing_schedule(ctx: ToolCall, args: ScheduleParams) -> object:
    """List upcoming professional boxing bouts from Boxerbook GET /v1/schedule.

    `when` is today, tonight, weekend or 30d (default 30d; Boxerbook does not support
    arbitrary date ranges). Optional `country` (ISO 3166-1 alpha-2, e.g. US, GB) and
    `division` (Boxerbook code, e.g. hea, wel, w_fea) narrow the list. `limit` is 1-25
    (default 10).

    Returns {ok, fetched_at, source, base_url, when, from, to, country, division,
    truncated, limit, count, total_bouts, events_total, bouts, source_url, attribution,
    as_of, note, caveats}. Each bout is normalized to {date, start_utc, fighters: [{name,
    record, country}], title, division, weight_class, scheduled_rounds, main_event,
    status, venue, city, country, promoter, broadcaster, broadcasts, url, event_id,
    event_url}. Fighters follow Boxerbook's display order; missing values are null;
    start_utc is UTC and date is the local card date. truncated=true means the 400-bout
    cap may have dropped bouts.
    """
    return _tools.schedule(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📋",
    summary="Recent boxing results with sources and confirmation status",
)
def boxing_results(ctx: ToolCall, args: ResultsParams) -> object:
    """List recent completed boxing bouts from Boxerbook GET /v1/results.

    `days` is 1-14 UTC calendar days ending today (default 2; Boxerbook's maximum is 14).
    Optional `country` (ISO 3166-1 alpha-2) and `division` filters; `limit` is 1-25
    (default 10).

    Returns {ok, fetched_at, source, base_url, days, from, to, country, division,
    truncated, limit, count, total_results, bouts, source_url, attribution, as_of, note,
    caveats}. Each bout is normalized to {date, fighters: [{name, record, country}],
    winner, outcome (a|b|draw|nc), result (e.g. 'KO (round 4, 2:25)'), method, round, time,
    title, division, weight_class, confirmation, sources (first 5), sources_total, url,
    event_id}. single_source results are provisional; confirmation reflects Boxerbook's
    source status. truncated=true means the 400-bout cap may have dropped bouts. Not
    betting advice.
    """
    return _tools.results(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="👊",
    summary="Boxer search (keyless) or full boxer card (Boxerbook key required)",
)
def boxing_boxer(ctx: ToolCall, args: BoxerParams) -> object:
    """Find a boxer via Boxerbook search, or fetch one boxer's full card by id/slug.

    Provide `query` (name, 2-80 chars) or `id` (numeric id or slug), not both; `limit`
    caps search candidates (1-25, default 10). With `query`, GET /v1/boxers/search is
    keyless and works without a key (basic fields only: name, record, division, country,
    profile_url; detail_limited=true explains what is missing). With `query` plus a
    configured key, or with `id` (which requires a key), the full card is fetched from
    GET /v1/boxers/{id}. Without a key, `id` becomes ToolError reason key_required
    (free key: https://boxerbook.com/developers/account; setting boxerbook_api_key or
    env BOXERBOOK_API_KEY).

    Returns {ok, fetched_at, source, base_url, query, id, key_configured, key_source,
    detail_limited, matched_by, count, boxer, candidates, source_url or source_urls, note,
    caveats}. `boxer` is normalized to {id, slug, name, nickname, record, record_detail,
    record_source, bouts_without_result, division, weight_class, country, sex, stance,
    height_cm, reach_cm, height, reach, birth_date, profile_url, next_fight, last_result,
    rating, attribution, as_of}; unavailable fields are null on keyless search results.
    """
    return _tools.boxer(ctx.services, args)


_cli.register(plugin)


__all__ = [
    "TOOLSET",
    "BoxerParams",
    "ResultsParams",
    "ScheduleParams",
    "boxing_boxer",
    "boxing_results",
    "boxing_schedule",
    "boxing_status",
    "plugin",
]
