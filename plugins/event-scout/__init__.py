"""Event Scout for Eva — live events, concerts, sports, theatre and venues via Ticketmaster Discovery API v2."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import DetailParams, SearchParams, VenuesParams

plugin = Plugin()
_cli.register(plugin)
TOOLSET = "event-scout"


@plugin.tool(toolset=TOOLSET, emoji="🎟️", summary="Event Scout status and limits")
def event_status(ctx: ToolCall) -> object:
    """Ticketmaster Discovery API key readiness, base URL, limits, attribution and terms.

    Makes no network request. Returns {ok, plugin, version, toolset, tools, provider,
    api_name, api_version, base_url, endpoints, key_configured, key_source, requires_key,
    key_setting, key_env_var, key_signup_url, docs_url, terms_url, settings, limits,
    attribution, notes}. `key_configured` reflects the ticketmaster_api_key plugin setting
    or the TICKETMASTER_API_KEY environment variable; the key itself is never returned.
    """
    return _tools.status(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="🔎", summary="Search live events and concerts")
def event_search(ctx: ToolCall, args: SearchParams) -> object:
    """Search live events (concerts, sports, theatre, family, film) via Ticketmaster.

    Calls GET https://app.ticketmaster.com/discovery/v2/events.json with apikey and any
    supplied filters: keyword, city, state (stateCode), country (countryCode, no default),
    classification (music|sports|arts&theatre|family|film|miscellaneous or a direct
    Ticketmaster classification name, sent as classificationName), start_date/end_date
    (ISO YYYY-MM-DD, sent as startDateTime/endDateTime UTC day bounds), limit (1-50,
    default 20) and page (0-based; limit * page must be below 1000 for Ticketmaster deep
    paging). Results are always sorted date,asc.

    Returns {ok, source, api_version, query, count, returned_by_api, skipped, events, page,
    fetched_at, attribution, terms_url, note}. Each event is normalized to {id, name, type,
    classification, date_local, time_local, date_utc, timezone, status, venue: {name, city,
    state, country, lat, lon} | null, attractions: [names], price_range: {min, max, currency,
    type} | null, url, image}. Empty results are a normal success with events: [] and an
    honest note. Event data may change or be cancelled; confirm on the official venue or
    ticket link. Returns ToolError (never raises) with details.reason (missing_key,
    invalid_arguments, http, network, too_large, bad_upstream_response, error).
    """
    return _tools.search(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📄", summary="Event details by Ticketmaster id")
def event_detail(ctx: ToolCall, args: DetailParams) -> object:
    """Fetch one event's details from GET /discovery/v2/events/{id}.json.

    `id` is a Ticketmaster event id (letters, digits, hyphen or underscore, up to 64
    chars). Returns {ok, source, api_version, event, fetched_at, attribution, terms_url,
    note}. The normalized event includes the search fields plus description, info,
    please_note, rich dates ({start, end, timezone, status, span_multiple_days}), full venue
    (id, address, city, state, state_name, country, country_name, postal_code, lat, lon,
    timezone, url, upcoming_events), attractions as objects ({id, name, url,
    classification}), price_ranges, images and classifications. A missing event returns
    ToolError with details.reason "not_found". Event details may change or be cancelled;
    confirm on the official venue or ticket link.
    """
    return _tools.detail(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🏟️", summary="Search venues by keyword or city")
def event_venues(ctx: ToolCall, args: VenuesParams) -> object:
    """Search venues via GET https://app.ticketmaster.com/discovery/v2/venues.json.

    Provide keyword and/or city (at least one is required), plus optional limit (1-50,
    default 20) and page (0-based; limit * page < 1000). Note: the official Ticketmaster
    venue-search parameter table (checked 2027-01-02) does not document `city`; this plugin
    sends city and also keeps only venues whose city matches client-side. Returns {ok,
    source, api_version, query, count, returned_by_api, filtered_out, skipped, venues, page,
    fetched_at, attribution, terms_url, note}. Each venue is normalized to {id, name, type,
    url, address, city, state, state_name, country, country_name, postal_code, lat, lon,
    timezone, upcoming_events}. Empty results are a normal success with venues: [] and an
    honest note. Returns ToolError (never raises).
    """
    return _tools.venues(ctx.services, args)


__all__ = [
    "TOOLSET",
    "DetailParams",
    "SearchParams",
    "VenuesParams",
    "event_detail",
    "event_search",
    "event_status",
    "event_venues",
    "plugin",
]
