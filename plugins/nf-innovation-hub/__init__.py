"""Rankin Hub for Eva — Niagara Falls Rankin Innovation Hub front-desk reader."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import EventsParams, NewsParams, SearchParams

plugin = Plugin()
TOOLSET = "nf-innovation-hub"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🏛️",
    summary="Rankin Innovation Hub site reachability and counts",
)
def hub_status(ctx: ToolCall) -> object:
    """Live nfinnovationhub.ca reachability plus upcoming-events, program and latest-news counts.

    Fetches the Hub site through Eva's HttpService (allowed host
    nfinnovationhub.ca only; results cached per cache_ttl_seconds, default
    300 s) and returns {ok, plugin, version, checked_at, fetched_at, source,
    base_url, allowed_hosts, reachable, verified_at, upcoming_events,
    programs, latest_news_date, sections, errors, settings, settings_errors,
    endpoints, note, caveats}. Unlike the data tools, a section that cannot
    be fetched is reported with a null count in sections/errors instead of
    raising; reachable is true when at least one section succeeded.
    """
    return _tools.status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📅",
    summary="Upcoming Hub events parsed from the /events/ MEC cards",
)
def hub_events(ctx: ToolCall, args: EventsParams) -> object:
    """Events from the MEC cards server-rendered on https://nfinnovationhub.ca/events/.

    The MEC mec/v1 REST API returns [] on this site and is not used; the
    article cards (class mec-event-article) are parsed live with stdlib
    html.parser. Args: upcoming_only (default true; events with a parseable
    start before now are excluded, unparseable dates are kept) and limit
    (1-50, default 10). Cards are sorted by start date when parseable.

    Returns {ok, fetched_at, source, cached, stale, cache_age_seconds,
    upcoming_only, limit, total_on_page, unparseable_dates, count, events,
    note, caveats}. Each event is {title, url, date_label, starts_at,
    time_label, venue, excerpt, organizer, image_url}; starts_at is ISO 8601
    America/Toronto or null when the date label cannot be parsed. An empty
    page yields an empty list with a note — events are never invented.
    """
    return _tools.events(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🚀",
    summary="Hub programs (Ignite, Elevate, Bloom by MWM, E=STEAM, ...) with apply links",
)
def hub_programs(ctx: ToolCall) -> object:
    """Programs from wp-json pages plus the /programs/ page structure.

    Reads GET /wp-json/wp/v2/pages: children of the programs page (Ignite,
    Elevate, Bloom by MWM) plus top-level E=STEAM / Blue Ocean Angels pages
    when present. Returns {ok, fetched_at, source, cached, stale,
    cache_age_seconds, count, programs, note, caveats}. Each program is
    {name, tagline, excerpt, url, apply_url, slug}; tagline and excerpt are
    the same live wp-json excerpt text, and apply_url is the program's
    apply child page link or null when none exists.
    """
    return _tools.programs(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="☎️",
    summary="Hub hours, phone, address, department contacts and form categories",
)
def hub_contact(ctx: ToolCall) -> object:
    """Contact details parsed live from https://nfinnovationhub.ca/contact/.

    Returns {ok, fetched_at, source, cached, stale, cache_age_seconds,
    hours, phone, address, departments, form_categories, socials, note,
    caveats}. departments is [{name, role, email}] read from the page's
    image-box widgets and their mailto: links at fetch time — staff names
    and emails are never hardcoded in this plugin. form_categories are the
    contact form's "How can we help?" options; socials is
    [{network, url}]. Missing items are null/empty, never guessed.
    """
    return _tools.contact(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🧭",
    summary="Tour booking page: spaces, time options and form fields (read-only)",
)
def hub_tour(ctx: ToolCall) -> object:
    """Tour-booking details parsed live from https://nfinnovationhub.ca/book-a-tour/.

    Returns {ok, fetched_at, source, cached, stale, cache_age_seconds,
    booking_url, spaces, preferred_time_options, form_fields, note,
    caveats}. spaces are the tour form's space-interest options (e.g.
    Coworking, Makerspace), preferred_time_options its time-of-day select
    options, and form_fields the visible form fields [{name, label, type,
    required, options?}] with hidden/honeypot fields excluded. This plugin
    is read-only and never submits the form — booking happens on the Hub
    site at booking_url.
    """
    return _tools.tour(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📰",
    summary="Latest Hub media-article news from wp-json",
)
def hub_news(ctx: ToolCall, args: NewsParams) -> object:
    """Latest media-article posts via GET /wp-json/wp/v2/media-article.

    Args: limit (1-50, default 5). Returns {ok, fetched_at, source, cached,
    stale, cache_age_seconds, limit, count, news, note, caveats}. Each item
    is {title, date, link, excerpt} with HTML stripped from title/excerpt,
    newest first.
    """
    return _tools.news(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🌅",
    summary="Morning-brief digest: next 3 events + latest 3 news",
)
def hub_updates(ctx: ToolCall) -> object:
    """Combined digest for morning briefs: next 3 upcoming events + latest 3 news.

    Returns {ok, fetched_at, source, events_fetched_at, news_fetched_at,
    next_events, latest_news, errors, partial, note, caveats}. If one
    section fails, the other still returns with partial=true and the failure
    in errors; if both fail the tool returns a ToolError. Entries are never
    invented for a failing section.
    """
    return _tools.updates(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🔍",
    summary="Search the Hub site via the wp-json search endpoint",
)
def hub_search(ctx: ToolCall, args: SearchParams) -> object:
    """Search nfinnovationhub.ca via GET /wp-json/wp/v2/search.

    Args: query (required, 1-300 chars) and limit (1-100, default 10).
    Returns {ok, fetched_at, source, cached:false, stale:false,
    cache_age_seconds:0, query, limit, count, results, source_url, note,
    caveats}. Each result is {id, title, url, type, subtype} with HTML
    stripped from the title. Search results are not cached.
    """
    return _tools.search(ctx.services, args)


_cli.register(plugin)


__all__ = [
    "TOOLSET",
    "EventsParams",
    "NewsParams",
    "SearchParams",
    "hub_contact",
    "hub_events",
    "hub_news",
    "hub_programs",
    "hub_search",
    "hub_status",
    "hub_tour",
    "hub_updates",
    "plugin",
]
