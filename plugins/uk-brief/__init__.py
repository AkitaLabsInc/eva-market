"""UK Brief for Eva — GOV.UK search, Companies House, EA flood warnings and police crime.

Tools (toolset ``uk-brief``):
- ``uk_status``      endpoints, settings, attribution and optional reachability probe
- ``uk_gov_search``  GOV.UK search API results
- ``uk_company``     Companies House company search (requires companies_house_api_key)
- ``uk_flood``       Environment Agency flood warnings by location or severity
- ``uk_crime``       UK Police street-level crime summary for a point and month

HTTPS only, fixed base URLs, timeout and size caps; no telemetry, cache or subprocesses.
Attribution: Open Government Licence v3.0 (GOV.UK, Companies House, Environment Agency,
data.police.uk).
"""

from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from .tools import (
    CompanyParams,
    CrimeParams,
    FloodParams,
    GovSearchParams,
    StatusParams,
    handle_company,
    handle_crime,
    handle_flood,
    handle_gov_search,
    handle_status,
)

plugin = Plugin()
_cli.register(plugin)

TOOLSET = "uk-brief"


@plugin.tool(toolset=TOOLSET, emoji="🇬🇧", summary="UK public-data sources status and settings")
def uk_status(ctx: ToolCall, args: StatusParams) -> object:
    """Report uk-brief sources, settings, attribution and optional reachability probe.

    Without `probe` this is local only: base URLs, auth notes, the verification note for
    each source, timeout, default_flood_radius_km and whether companies_house_api_key is
    configured (the key itself is never shown). With `probe: true` the tool makes one
    light request to GOV.UK search, EA flood-monitoring, data.police.uk forces and, if
    configured, Companies House, returning {probe: {source: {reachable, error?}}}.
    Probe failures are reported inside `probe`, not raised.
    """
    return handle_status(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📰", summary="Search GOV.UK guidance, publications and news")
def uk_gov_search(ctx: ToolCall, args: GovSearchParams) -> object:
    """Search GOV.UK through its public search API.

    `query` is the keyword text (1-200 characters); `limit` caps results (1-25, default
    5). Returns {query, total, count, results, source, source_url, attribution,
    licence_url, fetched_at, notes}. Each result has title, url (https://www.gov.uk/...),
    description (up to 300 characters), format, updated (public_timestamp),
    organisations and document_type. `total` is GOV.UK's match count. Results are public
    sector information under the Open Government Licence v3.0.
    """
    return handle_gov_search(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🏢", summary="Search Companies House company records")
def uk_company(ctx: ToolCall, args: CompanyParams) -> object:
    """Search Companies House for companies by name or number.

    Requires the `companies_house_api_key` plugin setting (sent as the HTTP Basic username
    with a blank password; never returned or echoed). `query` is the company name or
    number (1-200 characters); `limit` caps results (1-25, default 5).

    Returns {query, total, count, results, source, source_url, attribution, licence_url,
    fetched_at, notes}. Each result has name, company_number, status, type, created,
    ceased, address, description and url (the Companies House public company page).
    Missing API key returns a missing_setting tool error; a rejected key returns
    unauthorized.
    """
    return handle_company(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🌊", summary="Environment Agency flood warnings")
def uk_flood(ctx: ToolCall, args: FloodParams) -> object:
    """List Environment Agency flood warnings/alerts, optionally near a point.

    `lat` and `lon` (decimal degrees) select warnings within `radius_km` (1-100, default
    20); provide both or omit both for all warnings. `min_severity` optionally keeps
    levels 1-4 (1 severe flood warning, 2 flood warning, 3 flood alert, 4 no longer in
    force) via the API's `min-severity` parameter (note the hyphen; `lon` is sent as
    `long`). `limit` caps returned areas (1-50, default 20), most severe first.

    Returns {location, min_severity, total, count, flooded_areas, meta, source,
    source_url, attribution, licence_url, fetched_at, notes}. Each area has id,
    description, severity, severity_level, area, region, county, river_or_sea, tidal,
    raised, message_changed, severity_changed, message (up to 600 characters) and url.
    EA flood-monitoring covers England only and is labelled Beta.
    """
    return handle_flood(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🚨", summary="UK street-level crime summary for a point")
def uk_crime(ctx: ToolCall, args: CrimeParams) -> object:
    """Summarize street-level crime near a latitude/longitude from the UK Police API.

    `lat` and `lng` are decimal degrees (England, Wales and Northern Ireland; not
    Scotland). `month` is an optional YYYY-MM (omit for the API's latest available month;
    future months are rejected). `sample_limit` bounds the sample records (0-10, default
    3). The upstream response can be large, so the tool returns a summary instead of all
    crimes.

    Returns {latitude, longitude, month, months, total, by_category, top_streets,
    sample, source, source_url, attribution, licence_url, fetched_at, notes}. `total` is
    the number of crimes returned by the API; `by_category` and `top_streets` are sorted
    counts; `sample` holds a few anonymized crime records (category, month, street,
    latitude, longitude, outcome). Data is provided by data.police.uk under the Open
    Government Licence v3.0.
    """
    return handle_crime(ctx.services, args)


__all__ = [
    "CompanyParams",
    "CrimeParams",
    "FloodParams",
    "GovSearchParams",
    "StatusParams",
    "TOOLSET",
    "plugin",
    "uk_company",
    "uk_crime",
    "uk_flood",
    "uk_gov_search",
    "uk_status",
]
