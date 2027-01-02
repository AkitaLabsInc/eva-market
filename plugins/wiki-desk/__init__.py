"""Wiki Desk for Eva — keyless Wikipedia summaries, search, on-this-day and random articles.

Tools (toolset ``wiki``):
- ``wiki_status``       endpoints, languages, timeout and attribution notes (no network)
- ``wiki_summary``      Wikipedia page summary for a title/topic
- ``wiki_search``       Wikipedia article search (max 20 results)
- ``wiki_on_this_day``  Wikipedia on-this-day events for a month/day (default today UTC)
- ``wiki_random``       random Wikipedia page summary

CLI: ``eva wiki status | summary | search | today | random``.
"""

from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import RandomParams, SearchParams, SummaryParams, TodayParams

plugin = Plugin()
_cli.register(plugin)

TOOLSET = "wiki"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🧭",
    summary="Show Wikipedia desk status and endpoints",
)
def wiki_status(ctx: ToolCall) -> object:
    """Report Wikipedia/Wikimedia endpoints, supported languages, timeout and attribution.

    No network request. Returns {ok, plugin, keyless, default_language, languages,
    language_pattern, timeout_seconds, sources, attribution, verified, verified_notes,
    notes}. Text is CC BY-SA 4.0 and Wikipedia is a tertiary source.
    """
    return _tools.handle_status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📖",
    summary="Fetch a Wikipedia article summary",
)
def wiki_summary(ctx: ToolCall, args: SummaryParams) -> object:
    """Fetch a Wikipedia page summary for a title or topic.

    `title` is the article title or topic. `lang` is an optional language code
    (default: the plugin's default_language setting, usually en; validated against
    ^[a-z-]{2,12}$). When the exact title is missing, `resolve=true` (default) searches
    and retries the first match; set `resolve=false` for a not_found error instead.
    `include_html=true` adds the API's `extract_html`. Returns {ok, service, title,
    description, extract, url, lang, type, pageid, thumbnail, attribution,
    resolved_from?, note?}. Disambiguation pages return type=disambiguation with a
    note. Missing pages return a tool error with reason not_found.
    """
    return _tools.handle_summary(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🔍",
    summary="Search Wikipedia articles",
)
def wiki_search(ctx: ToolCall, args: SearchParams) -> object:
    """Search Wikipedia articles and return normalized results.

    `query` is the search text. `lang` is an optional language code (default: the
    plugin's default_language setting, usually en). `limit` is 1-20 (default 10).
    Returns {ok, service, lang, query, limit, count, total_hits, results, source,
    request_url, attribution, note?}; each result is {title, description, excerpt,
    url, pageid?}. Excerpts are plain text (HTML snippets stripped).
    """
    return _tools.handle_search(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📅",
    summary="Wikipedia events on this day",
)
def wiki_on_this_day(ctx: ToolCall, args: TodayParams) -> object:
    """Fetch Wikipedia on-this-day events for a month and day (default today, UTC).

    `month` (1-12) and `day` (1-31, valid for the month) must be supplied together or
    both omitted for today's date (UTC). `lang` is an optional language code (default:
    the plugin's default_language setting, usually en). Returns {ok, service, lang,
    month, day, date, defaulted_to_today, count, events, source, request_url,
    attribution, note?}; each event is {year, text, pages: [{title, url}]}. Languages
    without an on-this-day feed (nl, ht and ja returned 404 on 2027-01-02) return a
    not_found tool error.
    """
    return _tools.handle_on_this_day(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🎲",
    summary="Fetch a random Wikipedia summary",
)
def wiki_random(ctx: ToolCall, args: RandomParams) -> object:
    """Fetch a random Wikipedia article summary.

    `lang` is an optional language code (default: the plugin's default_language
    setting, usually en). Returns the same normalized summary shape as wiki_summary
    with service=random: {ok, service, title, description, extract, url, lang, type,
    pageid, thumbnail, attribution, note?}.
    """
    return _tools.handle_random(ctx.services, args)


__all__ = [
    "RandomParams",
    "SearchParams",
    "SummaryParams",
    "TOOLSET",
    "TodayParams",
    "plugin",
    "wiki_on_this_day",
    "wiki_random",
    "wiki_search",
    "wiki_status",
    "wiki_summary",
]
