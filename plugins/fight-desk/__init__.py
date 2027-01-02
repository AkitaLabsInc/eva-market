"""Fight Desk for Eva — UFC + WWE/AEW/TNA events, cards, news and wrestler profiles."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import CardParams, EventsParams, NewsParams, WrestlerParams

plugin = Plugin()
TOOLSET = "fight-desk"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🥊",
    summary="Combat sports sources, coverage, limits and caveats (no network)",
)
def fight_status(ctx: ToolCall) -> object:
    """Report fight-desk's verified sources, coverage, limits and caveats. No network.

    Sources: ESPN UFC scoreboard/news (keyless, site.web.api.espn.com — site.api.espn.com
    returned HTTP 403 from this host on 2027-01-02) and the unofficial keyless
    smackdownonyou.com wrestling API (OpenAPI 3.1 at /api/openapi.json) for WWE, AEW and
    TNA events, wrestler profiles and posts. Boxing is not covered (use boxing-desk).

    Returns {ok, plugin, version, checked_at, source, verified, verified_at, sources,
    coverage, host_note, limits, verification, unverified, timeout_seconds, settings,
    caveats, notes}. Caveats include card changes, provisional results, third-party
    smackdownonyou availability, no match card in wrestling event detail, broad wrestler
    promotion matching and indexed-match-only stats.
    """
    return _tools.status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📅",
    summary="UFC + WWE/AEW/TNA dated event listings",
)
def fight_events(ctx: ToolCall, args: EventsParams) -> object:
    """List dated combat sports events from ESPN UFC and smackdownonyou (WWE/AEW/TNA).

    `promotion` is ufc, wwe, aew, tna or all (default all). The window starts at
    `from_date` (YYYY-MM-DD, default today's UTC date) and ends at `to_date`
    (YYYY-MM-DD) or `days` later (1-90, default 30; max window 366 days). `limit` is
    1-25 (default 10). UFC requests GET .../mma/ufc/scoreboard?dates=YYYYMMDD-YYYYMMDD&
    limit=1000; wrestling requests GET /api/v1/events?promotion=&from=&to=&per_page=100.

    Returns {ok, fetched_at, source, promotion, from_date, to_date, days, limit, count,
    total, events, sources_queried, source_urls, note, caveats}. Each event is normalized
    to {promotion, name, date, start_utc (UFC), venue, city, region (UFC), country (UFC),
    url, status, source} plus wrestling extras {id, slug, time_label, time_context,
    official_url, ticket_url, stale, last_verified_at}. Missing values are null. Wrestling
    dates are organizer calendar dates and time_label is not a confirmed broadcast time.
    """
    return _tools.events(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🃏",
    summary="UFC card (bouts/fighters) or wrestling event listing",
)
def fight_card(ctx: ToolCall, args: CardParams) -> object:
    """Fetch one UFC event card or one WWE/AEW/TNA event listing.

    `promotion` is ufc, wwe, aew or tna. For UFC, `event` is the ESPN event id (e.g.
    600062421) or a substring of the event name; the plugin searches the current and
    previous year's ESPN scoreboard. Bouts are normalized to {order, main_event,
    weight_class, fighters: [{name, record, country, winner}], status, state, completed,
    result, broadcast}. For WWE/AEW/TNA, `event` is the smackdownonyou event slug or a
    title/slug-token substring (upcoming 12 months searched first, then previous 12
    months; multiple matches return the earliest upcoming with `candidates` and
    `match_note`); the event detail endpoint has no match card, so `bouts` is [] and
    `matches_available` is false (no matches are invented).

    Returns {ok, fetched_at, source, promotion, event, bout_count, bouts,
    matches_available, source_url, note, caveats} (plus matched_by, candidates,
    match_note, source_urls for wrestling). An unknown or ambiguous UFC event becomes a
    ToolError with reason not_found or ambiguous_event; unknown wrestling events become
    not_found.
    """
    return _tools.card(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📰",
    summary="UFC news + WWE/AEW/TNA editorial posts",
)
def fight_news(ctx: ToolCall, args: NewsParams) -> object:
    """List recent combat sports news from ESPN UFC and smackdownonyou posts.

    `promotion` is ufc, wwe, aew, tna or all (default all); `limit` is 1-15 (default 8).
    UFC items come from GET .../mma/ufc/news?limit=N; WWE/AEW/TNA items come from
    GET /api/v1/posts?category=<promo>&per_page=N. For all, sources are merged and sorted
    by date descending then trimmed to limit.

    Returns {ok, fetched_at, source, promotion, limit, count, total, news,
    sources_queried, source_urls, note, caveats}. Each item is {promotion, title, date,
    summary_short, url, source, category (wrestling)}. Wrestling posts are third-party
    editorial content, not official announcements.
    """
    return _tools.news(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🤼",
    summary="Wrestler profile, stats and recent indexed matches",
)
def fight_wrestler(ctx: ToolCall, args: WrestlerParams) -> object:
    """Look up a WWE/AEW/TNA wrestler profile via the smackdownonyou API.

    `promotion` is wwe, aew or tna (default wwe). Provide `query` (name search, e.g.
    'Roman Reigns') or `slug` (exact slug, e.g. roman-reigns). With query, the plugin
    searches /api/v1/wrestlers?promotion=&q= then fetches the best match's detail from
    /api/v1/wrestlers/{slug}?per_page=<limit>. `limit` caps recent_matches (1-25, default
    10). Note: the promotion filter matches legacy/historic promotions too; check
    current_promotions.

    Returns {ok, fetched_at, source, promotion, query, slug, matched_by, wrestler, count,
    candidates, source_urls, notes, caveats}. `wrestler` is normalized to {name,
    promotion, legacy_promotion, nickname, slug, profile_url, image_url, bio, facts,
    current_promotions, promotions, aliases, stats, matches_total, recent_matches:
    [{date, event, promotion, opponents, result, url}], official_url, updated_at,
    source_checked_at}. stats cover only the indexed match sample (scope
    indexed_matches). Unknown wrestlers become ToolError with reason not_found.
    """
    return _tools.wrestler(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🏟️",
    summary="Covered promotions and official links (no network)",
)
def fight_promotions(ctx: ToolCall) -> object:
    """List the promotions fight-desk covers with sources and official links. No network.

    Returns {ok, fetched_at, promotions: [{slug, name, full_name, type, source,
    official_url, events_url}], not_covered: [{name, note}], notes, caveats}. UFC is
    covered through ESPN; WWE, AEW and TNA through the unofficial smackdownonyou API;
    official_url/events_url are link-only official pages. Boxing is not covered — use
    boxing-desk.
    """
    return _tools.promotions(ctx.services)


_cli.register(plugin)


__all__ = [
    "TOOLSET",
    "CardParams",
    "EventsParams",
    "NewsParams",
    "WrestlerParams",
    "fight_card",
    "fight_events",
    "fight_news",
    "fight_promotions",
    "fight_status",
    "fight_wrestler",
    "plugin",
]
