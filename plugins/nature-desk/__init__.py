"""Nature Desk for Eva — keyless biodiversity observations via iNaturalist.

Tools (toolset ``nature-desk``):
- ``nature_status``       sources, limits, licence notes and caveats (no network)
- ``nature_nearby``       recent observations within a radius (km) of a point
- ``nature_taxon``        taxon search by name or numeric id
- ``nature_observation``  one observation's normalized detail and photos

No API key is required. HTTP is HTTPS-only to api.inaturalist.org with a
descriptive User-Agent, timeout and 8 MiB body cap; no cache, telemetry or
subprocess is used. iNaturalist observations are citizen science: IDs can be
wrong or tentative and each observer/photo licence varies (null means no open
licence).
"""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import NatureNearbyParams, NatureObservationParams, NatureTaxonParams

plugin = Plugin()
TOOLSET = "nature-desk"


@plugin.tool(toolset=TOOLSET, emoji="🌿", summary="Nature Desk sources, limits and caveats")
def nature_status(ctx: ToolCall) -> object:
    """Report iNaturalist endpoints, limits, licence notes and caveats (no network).

    Returns {ok, plugin, version, keyless, verified_on, sources, coverage, limits,
    settings, timeout_seconds, user_agent, attribution, licence, caveats, notes}.
    Sources cover observation search/detail, taxon search/detail and place
    autocomplete (/v1/places?q= is 404 upstream). Caveats state that observations
    are citizen science with IDs that may be wrong or tentative, coordinates may
    be obscured for sensitive taxa, and observation/photo licences vary per
    observer (null licence = all rights reserved). Keyless; makes no request.
    """
    return _tools.status(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="🦜", summary="Recent observations near a point")
def nature_nearby(ctx: ToolCall, args: NatureNearbyParams) -> object:
    """List recent iNaturalist observations within a radius of a latitude/longitude.

    `lat` (-90..90) and `lon` (-180..180) are required. `radius_km` is 0.1-50 km
    (default 5; iNaturalist's radius parameter is kilometres). Optional
    `taxon_name` filters by scientific or common name. `quality` is 'research'
    (default), 'casual', 'needs_id', or 'all' (omits the upstream quality_grade
    filter). `limit` is 1-25 (omit for default_nearby_limit, default 15).

    Returns {ok, plugin, lat, lon, radius_km, taxon_name, quality, limit, count,
    total_results, results, source, verified_on, attribution, caveats}. Each
    result is {id, observed_on, common_name, scientific_name, iconic_taxon,
    place_guess, lat, lon, user, url, photo_url, quality_grade, licence, obscured}
    where url is https://www.inaturalist.org/observations/{id} and photo_url is a
    medium-size photo URL when present. `licence` is the observation's upstream
    license_code (null = no open licence).

    Observations are citizen science: community IDs may be wrong or tentative,
    coordinates may be obscured for sensitive taxa, and licences vary per record.
    Errors include invalid_coordinate, invalid_radius, invalid_quality,
    invalid_taxon, invalid_limit, rate_limit (HTTP 429), network, http,
    not_found, too_large and bad_upstream_response.
    """
    return _tools.nearby(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🔎", summary="Search iNaturalist taxa by name")
def nature_taxon(ctx: ToolCall, args: NatureTaxonParams) -> object:
    """Search iNaturalist taxa by name (or exact numeric taxon id).

    `query` is required (1-256 chars); upstream matches names starting with the
    query (or an exact numeric taxon id) ranked by observations_count. `limit` is
    1-20 (omit for default_taxon_limit, default 10).

    Returns {ok, plugin, query, limit, count, total_results, results, source,
    verified_on, attribution, notes}. Each result is {id, name, common_name,
    rank, observations_count, iconic_taxon, url} where url is
    https://www.inaturalist.org/taxa/{id}. Common names depend on locale.

    Errors include invalid_query, rate_limit (HTTP 429), network, http,
    too_large and bad_upstream_response.
    """
    return _tools.taxon(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📸", summary="One iNaturalist observation detail")
def nature_observation(ctx: ToolCall, args: NatureObservationParams) -> object:
    """Fetch one iNaturalist observation by its positive integer id.

    Returns normalized detail {id, species_guess, taxon, observed_on,
    place_guess, description_short, description_truncated, photos, url, licence,
    quality_grade, lat, lon, user, obscured, source, verified_on}. `taxon` is
    {id, name, common_name, rank, iconic_taxon} or null. `description_short` is
    HTML-stripped and capped at 1000 chars; `photos` is a list of {url, licence,
    attribution} using medium-size HTTPS URLs. `url` is
    https://www.inaturalist.org/observations/{id}. `licence` is the observation's
    upstream license_code (null = no open licence).

    Unknown observation ids (upstream HTTP 200 with an empty results list) return
    ToolError reason 'not_found'. Errors also include invalid_id, rate_limit
    (HTTP 429), network, http, too_large and bad_upstream_response.
    """
    return _tools.observation(ctx.services, args)


_cli.register(plugin)

__all__ = [
    "TOOLSET",
    "NatureNearbyParams",
    "NatureObservationParams",
    "NatureTaxonParams",
    "plugin",
    "nature_nearby",
    "nature_observation",
    "nature_status",
    "nature_taxon",
]
