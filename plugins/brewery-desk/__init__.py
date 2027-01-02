"""Brewery Desk for Eva — keyless Open Brewery DB discovery.

Tools (toolset ``brewery``):
- ``brewery_status``   source, coverage, limits and caveats (no network)
- ``brewery_search``   find breweries by name or location/type filters
- ``brewery_detail``   one brewery's full directory entry
- ``brewery_types``    static list of brewery type values (no network)

CLI: ``eva brewery status | search | detail | types``.
"""

from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import DetailParams, SearchParams

plugin = Plugin()
_cli.register(plugin)

TOOLSET = "brewery"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🍻",
    summary="Show brewery desk source, coverage and caveats",
)
def brewery_status(ctx: ToolCall) -> object:
    """Report the Open Brewery DB source, coverage, limits and caveats.

    No network request. Covers dataset size and US-heavy/international-uneven
    coverage, the community-maintained data caveats (no hours, menus or bar/cafe
    inventory; verify before visiting), redirect behaviour on invalid filter
    values, and responsible-use notes.
    """
    return _tools.handle_status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🔎",
    summary="Search Open Brewery DB for breweries",
)
def brewery_search(ctx: ToolCall, args: SearchParams) -> object:
    """Search breweries by name, city, state, country, type or postal code.

    At least one filter is required. `query` matches brewery names (partial,
    case-insensitive). `state` must be a full state/province name (no two-letter
    abbreviations). `type` must be a value from brewery_types. `limit` is 1-25
    (default 10). Returns {source, endpoint, filters, count, limit, has_more,
    results: [{id, name, type?, address?, city?, state?, postal?, country?,
    lat?, lon?, phone?, website?}], fetched_at, notes}.
    """
    return _tools.handle_search(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📍",
    summary="Fetch one Open Brewery DB brewery",
)
def brewery_detail(ctx: ToolCall, args: DetailParams) -> object:
    """Fetch one brewery's directory entry by id.

    Returns {id, name, type?, address?, address_2?, address_3?, city?, state?,
    state_province?, postal?, country?, lat?, lon?, phone?, website?, api_url,
    source, fetched_at, notes}. An unknown id returns a not_found tool error.
    """
    return _tools.handle_detail(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🏷️",
    summary="List Open Brewery DB brewery types",
)
def brewery_types(ctx: ToolCall) -> object:
    """List the brewery type values accepted by brewery_search.

    No network request. Returns the ten values documented for by_type plus
    taproom, cidery and beergarden (observed live and accepted by the filter),
    with descriptions, deprecated flags and a note that large/bar are deprecated
    in the docs.
    """
    return _tools.handle_types(ctx.services)


__all__ = [
    "DetailParams",
    "SearchParams",
    "TOOLSET",
    "brewery_detail",
    "brewery_search",
    "brewery_status",
    "brewery_types",
    "plugin",
]
