"""Canada Cities Desk for Eva — 19 Canadian cities, open data and news."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import (
    CityInfoParams,
    CityNewsParams,
    CityPermitsParams,
    DigestParams,
    OpenDataParams,
    RecreationParams,
)

plugin = Plugin()
TOOLSET = "canada-cities"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🏙️",
    summary="Per-city reachability + portal-type matrix for all 19 Canadian cities",
)
def canada_status(ctx: ToolCall) -> object:
    """Live per-city reachability matrix for the 19 supported Canadian cities.

    Fetches each city homepage on its own domain (results cached per
    cache_ttl_seconds, default 300 s) and returns {ok, plugin, version,
    checked_at, fetched_at, source, verified_at, allowed_hosts, reachable,
    summary{total, reachable, unreachable, by_portal_type, with_searchable_api,
    with_ckan, with_socrata, with_arcgis_hub, with_ods}, cities[{slug, name,
    domain, base_url, homepage_url, reachable, page_title, phone_found,
    portal_type, portal_label, opendata_landing_url, ckan_org,
    ckan_dataset_count, socrata_domain, socrata_dataset_count, hub_url,
    ods_base, error}], supported_cities, errors, settings{cache_ttl_seconds,
    request_timeout_seconds, socrata_app_token_configured}, settings_errors,
    note, caveats}. A city that cannot be fetched is labelled
    reachable=false with its error instead of raising; CKAN/Socrata counts
    come from a rows=1/limit=1 probe per configured portal. The optional
    Socrata app token is reported only as a configured boolean.
    """
    return _tools.status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="☎️",
    summary="City hall address/phone/hours parsed live from the city's contact page",
)
def city_info(ctx: ToolCall, args: CityInfoParams) -> object:
    """City hall contact details parsed live from the city's contact page.

    Args: city (required slug or forgiving alias — e.g. toronto, 'Québec',
    Georgetown for Halton Hills, 'city of toronto'; punctuation/case are
    forgiving; unknown cities return a clean error listing the slugs).
    Reads the city's configured contact page (homepage/footer extraction
    as fallback when the contact page is unavailable or publishes no
    phone/address).

    Returns {ok, fetched_at, source, source_url, source_urls, cached,
    stale, cache_age_seconds, city, name, domain, base_url, page_title,
    address, phone, fax, email, hours, contact_url, note, caveats}.
    Unknown fields are null, never guessed; no personal data is hardcoded —
    everything is read from the live page at fetch time.
    """
    return _tools.info(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📰",
    summary="Latest news from a city's news listing (or RSS feed)",
)
def city_news(ctx: ToolCall, args: CityNewsParams) -> object:
    """Latest news items for one Canadian city.

    Args: city (required slug/alias), limit (1-25, default 5). Parses the
    city's public news listing live (linked headings/article cards/news
    anchors, stdlib html.parser), or its RSS/Atom feed when the listing
    URL serves a feed or links one. Calgary news comes from its Newsroom
    (newsroom.calgary.ca).

    Returns {ok, fetched_at, source, source_url, cached, stale,
    cache_age_seconds, city, name, limit, total_on_page, count, news,
    note, caveats}. Each item is {title, url, date, date_label, excerpt};
    date comes only from <time datetime> or explicit date text on the
    listing (null otherwise). An empty listing yields an empty list with a
    note — items are never invented.
    """
    return _tools.news(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🏊",
    summary="Recreation registration portal deep link + facility highlights (never logged in)",
)
def city_recreation(ctx: ToolCall, args: RecreationParams) -> object:
    """Recreation registration deep link and facility highlights for a city.

    Args: city (required slug/alias), limit (1-20, default 10). Returns
    {ok, fetched_at, source, source_url, cached, stale, cache_age_seconds,
    city, name, limit, registration_landing_url,
    registration_portal_url, account_required, account_note,
    facility_highlights, facility_count, facilities_fetched_at,
    facility_errors, errors, partial, note, caveats}.

    Registration portals are account-based (ActiveNet/Active Communities,
    PerfectMind/Xplor, RecDesk style): this tool exposes the portal deep
    link (extracted live from the city's recreation landing page when
    possible, else the configured public portal URL) and NEVER attempts
    logged-in booking. For ArcGIS Hub cities, facility highlights come
    from a bounded live Hub records search (q=facility, filtered to
    facility-named items); other cities report an empty list.
    """
    return _tools.recreation(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📋",
    summary="Permit search deep link + live open permit datasets/records (deep link only)",
)
def city_permits(ctx: ToolCall, args: CityPermitsParams) -> object:
    """Permit search deep link and open permit datasets/records for a city.

    Args: city (required slug/alias), query (optional address/street text).
    Returns {ok, fetched_at, source, city, name, query, permit_search_url,
    deep_link_only:true, portal_type, portal_label, ckan_org,
    socrata_dataset, permits_api_url, permit_records, permit_record_count,
    count, datasets, errors, partial, note, caveats}.

    The permit search/apply flow itself is a deep link to the city's
    permit pages — never performed through this plugin. Live open data:
    Socrata cities (Calgary c2es-76ed, Edmonton 24uj-dj8v) run a bounded
    SODA records query (newest first; with query, an address-contains
    $where filter); CKAN cities (Toronto/Montreal/Regina) search permit
    datasets by metadata; ArcGIS Hub/ODS cities (Mississauga/Brampton/
    London/Barrie/Milton/Victoria/Vancouver) search permit-named items.
    Cities with no verified permit dataset report an empty list.
    """
    return _tools.permits(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🗂️",
    summary="Per-city open-data datasets (CKAN/Socrata/ArcGIS Hub/ODS/directory) normalized",
)
def city_opendata(ctx: ToolCall, args: OpenDataParams) -> object:
    """Open-data datasets for one city via its configured portal API.

    Args: city (required slug/alias), query (optional search terms),
    limit (1-50, default 10). Returns {ok, fetched_at, source, city, name,
    query, limit, portal{type,label,configured,base_url,landing_url,
    search_url}, portal_type, ckan{...}, arcgis_hub{...}, socrata{...},
    ods{...}, directory{...}, datasets[], dataset_count, datasets_total,
    errors, partial, note, caveats}.

    Every dataset is normalized to {title, name, organization, url,
    updated, notes_excerpt, formats, resources[], source}. Portals:
    CKAN (Toronto, Montreal, Regina), Socrata catalog (Calgary,
    Edmonton), Huwise ODS (Vancouver), ArcGIS Hub records search
    (Mississauga, Brampton, London, Barrie, Milton, Victoria),
    Whitehorse download directory, Kamloops via the BC Transit
    open-data page. Quebec City, Yellowknife, Caledon, Halton Hills and
    Sarnia had no verifiable searchable API on 2027-01-02 and return an
    explicit empty list with a landing deep link.
    """
    return _tools.opendata(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🍁",
    summary="Combined latest news across all 19 Canadian cities (errors tolerated)",
)
def canada_digest(ctx: ToolCall, args: DigestParams) -> object:
    """Combined latest-news digest across all 19 supported cities.

    Args: limit_per_city (1-10, default 3). Returns {ok, fetched_at,
    source, limit_per_city, total_items, cities_ok, cities_failed,
    cities[{city, name, ok, source_url, fetched_at, count, news, error}],
    errors, partial, supported_cities, note, caveats}. A city whose news
    listing cannot be fetched is labelled in errors with partial=true and
    contributes no invented entries; if every city fails the tool returns
    a ToolError.
    """
    return _tools.digest(ctx.services, args)


_cli.register(plugin)


__all__ = [
    "TOOLSET",
    "CityInfoParams",
    "CityNewsParams",
    "CityPermitsParams",
    "DigestParams",
    "OpenDataParams",
    "RecreationParams",
    "canada_digest",
    "canada_status",
    "city_info",
    "city_news",
    "city_opendata",
    "city_permits",
    "city_recreation",
    "plugin",
]
