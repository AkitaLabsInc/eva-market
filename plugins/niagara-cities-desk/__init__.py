"""Niagara Cities Desk for Eva — 12 Niagara municipalities, open data and news."""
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
TOOLSET = "niagara-cities"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🏙️",
    summary="Per-city reachability matrix for all 12 Niagara municipalities",
)
def cities_status(ctx: ToolCall) -> object:
    """Live per-city reachability matrix for the 12 Niagara municipalities.

    Fetches each city homepage on its own domain (welland.ca,
    stcatharines.ca, niagarafalls.ca, thorold.ca, portcolborne.ca,
    forterie.ca, notl.org, grimsby.ca, lincoln.ca, pelham.ca, wainfleet.ca,
    westlincoln.ca; results cached per cache_ttl_seconds, default 300 s)
    and returns {ok, plugin, version, checked_at, fetched_at, source,
    verified_at, allowed_hosts, reachable, summary{total, reachable,
    unreachable, with_ckan_org, with_arcgis_hub}, cities[{slug, name,
    domain, base_url, homepage_url, reachable, page_title, phone_found,
    ckan_org, ckan_dataset_count, hub_url, error}], supported_cities,
    errors, settings, settings_errors, note, caveats}. A city that cannot
    be fetched is labelled reachable=false with its error instead of
    raising; CKAN counts come from a rows=1 package_search per configured
    organization.
    """
    return _tools.status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="☎️",
    summary="City hall address/phone/hours parsed live from the city's contact page",
)
def city_info(ctx: ToolCall, args: CityInfoParams) -> object:
    """City hall contact details parsed live from the city's contact page.

    Args: city (required slug or forgiving alias — e.g. welland,
    'St. Catharines', NOTL, 'city of welland'; unknown cities return a
    clean error listing the supported slugs). Reads the city's configured
    contact page (homepage/footer extraction as fallback when the contact
    page is unavailable or publishes no phone/address).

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
    """Latest news items for one Niagara municipality.

    Args: city (required slug/alias), limit (1-25, default 5). Parses the
    city's public news listing live (linked headings/article cards/news
    anchors, stdlib html.parser), or its RSS/Atom feed when the listing
    URL serves a feed or links one. Welland (/news/), St. Catharines
    (/news/) and Niagara Falls (/news/) were live-verified first; the same
    parser serves the other nine municipalities.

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

    Registration portals are account-based (Welland 'Active in Welland',
    St. Catharines ActiveSTC, Niagara Falls ActiveNet, Thorold RecDesk —
    all Active Communities style; Port Colborne leisure-guide style): this
    tool exposes the portal deep link (extracted live from the city's
    recreation landing page when possible, else the configured public
    portal URL) and NEVER attempts logged-in booking. For Welland, facility
    highlights come from a bounded live ArcGIS FeatureServer query
    (OPENDATA_Active_Municipal_Facilities + OPENDATA_Parks, where=1=1);
    other cities report an empty list rather than invented facilities.
    """
    return _tools.recreation(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📋",
    summary="Permit search deep link + open permit datasets via CKAN (deep link only)",
)
def city_permits(ctx: ToolCall, args: CityPermitsParams) -> object:
    """Permit search deep link and open permit datasets for a city.

    Args: city (required slug/alias). Returns {ok, fetched_at, source,
    city, name, permit_search_url, deep_link_only:true,
    service_request_portal_url, ckan_org, ckan_total_count, count,
    datasets, errors, partial, note, caveats}.

    The permit search itself is a deep link to the city's CityView/
    CloudPermit-style permit pages — searching/applying happens on the city
    site, never through this plugin. Open permit datasets are found via
    Niagara Open Data CKAN (e.g. organization:city-of-st-catharines, whose
    Building Permits dataset updates nightly); Welland also links its
    pre-May-2019 ArcGIS building-permits layer. For St. Catharines,
    service_request_portal_url deep-links the Service Request Portal
    (lookup by request number + last name happens on the city site only).
    """
    return _tools.permits(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🗂️",
    summary="Niagara Open Data (CKAN) + ArcGIS Hub datasets for a city",
)
def city_opendata(ctx: ToolCall, args: OpenDataParams) -> object:
    """Open-data datasets for one municipality (CKAN org search + ArcGIS Hub).

    Args: city (required slug/alias), query (optional search terms,
    combined with the city's CKAN organization filter), limit (1-50,
    default 10). Returns {ok, fetched_at, source, city, name, query,
    limit, ckan{configured, organization, count, search_url, datasets},
    arcgis_hub{configured, base_url, count, items}, dataset_count,
    hub_count, errors, partial, note, caveats}.

    CKAN runs on niagaraopendata.ca (organizations: city-of-welland,
    city-of-st-catharines — including its nightly Building Permits and
    Ontario 511 Events datasets — city-of-niagara-falls, town-of-fort-erie,
    town-of-lincoln, niagara-on-the-lake). ArcGIS Hub search
    (/api/search/v1/collections/all/items) covers the three hub cities:
    Welland (open-welland.hub.arcgis.com), St. Catharines
    (st-catharines-open-data-2-stcatharines.hub.arcgis.com) and Niagara
    Falls (open.niagarafalls.ca). Municipalities with no CKAN org/hub
    report that explicitly instead of invented datasets.
    """
    return _tools.opendata(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🌅",
    summary="Combined latest news across all 12 Niagara cities (errors tolerated)",
)
def cities_digest(ctx: ToolCall, args: DigestParams) -> object:
    """Combined latest-news digest across all 12 supported cities.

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
    "cities_digest",
    "cities_status",
    "city_info",
    "city_news",
    "city_opendata",
    "city_permits",
    "city_recreation",
    "plugin",
]
