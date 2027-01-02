"""Country Desk for Eva — keyless country profiles and postal lookups.

Tools (toolset ``country``):
- ``country_status``   endpoints, coverage, limits and caveats (no network)
- ``country_lookup``   one country by code (alpha-2/alpha-3/ccn3) or name
- ``country_search``   countries by name substring and/or region (max 50)
- ``postal_lookup``    places for a postal code via Zippopotam.us

CLI: ``eva country status | lookup | search | postal``.
"""

from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import LookupParams, PostalParams, SearchParams

plugin = Plugin()
_cli.register(plugin)

TOOLSET = "country"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🌍",
    summary="Show country desk sources and limits",
)
def country_status(ctx: ToolCall) -> object:
    """Report country and postal sources, coverage, limits, caveats and probe notes.

    No network request. Returns {ok, plugin, keyless, timeout_seconds, sources,
    coverage, limits, caveats, verified, verified_notes, notes}. REST Countries
    data is community-maintained and not authoritative; the legacy restcountries.com
    v3.1 HTTP API was retired in 2027 (it returns countries.version_deprecated) and
    v5 requires an API key, so the plugin reads the 250-record v3.1 dataset JSON from
    the restcountries/restcountries GitHub repository. Postal data comes from
    Zippopotam.us (70-country allowlist), also community data.
    """
    return _tools.handle_status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🗺️",
    summary="Look up a country by code or name",
)
def country_lookup(ctx: ToolCall, args: LookupParams) -> object:
    """Look up one country by ISO code or name and return a normalized profile.

    Supply exactly one of `code` (alpha-2 such as CA, alpha-3 such as CAN, or
    numeric ccn3 such as 124; case-insensitive) or `name` (common or official
    name; exact case/accent-insensitive match first, then a unique substring;
    ambiguous matches return reason=ambiguous). Returns {ok, service, name,
    official_name?, codes:{cca2, cca3, ccn3?}, capital[], region, subregion?,
    population, area_km2, languages[], currencies[{code, name, symbol?}],
    timezones[], borders[], latlng?, flag_png?, flag_svg?, map_url?,
    driving_side?, calling_code?, source, source_url}. Unknown countries return
    a tool error with reason not_found.
    """
    return _tools.handle_lookup(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🔎",
    summary="Search countries by name or region",
)
def country_search(ctx: ToolCall, args: SearchParams) -> object:
    """Search countries by name substring and/or region.

    `query` matches common and official names case- and accent-insensitively;
    `region` is an exact case-insensitive filter (Africa, Americas, Antarctic,
    Asia, Europe, Oceania); omit both to list countries. `limit` is 1-50
    (default 20). Returns {ok, service, query, region, limit, count,
    total_matched, results, source, source_url, note?}; each result is {name,
    cca2, cca3, capital[], region, subregion?, population}, sorted by name.
    """
    return _tools.handle_search(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📮",
    summary="Look up places by postal code",
)
def postal_lookup(ctx: ToolCall, args: PostalParams) -> object:
    """Look up places for a postal code with Zippopotam.us.

    `country_code` must be one of the 70 Zippopotam.us country codes (US, CA,
    GB, MX, DE, FR, AU, JP and others; see country_status). `postal_code` is
    trimmed, uppercased and URL-encoded; spaces and hyphens are allowed (up to
    16 chars). Formats vary: US 5-digit ZIP, CA first-3 FSA (M5V), GB outward
    code (SW1A), CZ codes with a space (100 00); full UK/CA codes return
    not_found. Returns {ok, service, country, country_code, postal_code,
    count, places, source, source_url, note?}; each place is {name, state?,
    state_abbr?, lat?, lon?}. Places are capped at 50. Unsupported countries
    return reason=invalid_country; unknowns return reason=not_found.
    """
    return _tools.handle_postal(ctx.services, args)


__all__ = [
    "LookupParams",
    "PostalParams",
    "SearchParams",
    "TOOLSET",
    "country_lookup",
    "country_search",
    "country_status",
    "plugin",
    "postal_lookup",
]
