"""Art Desk for Eva — keyless museum collection discovery across the Met, AIC and Cleveland.

Tools (toolset ``art-desk``):
- ``art_status``  sources, limits, verification and licensing notes (no network)
- ``art_search``  normalized artwork search (met, aic, cleveland or all)
- ``art_detail``  one artwork's normalized details from a single source

CLI: ``eva art status | search | detail``.
"""

from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import DetailParams, SearchParams

plugin = Plugin()
_cli.register(plugin)

TOOLSET = "art-desk"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🖼️",
    summary="Show art desk sources, limits and licensing",
)
def art_status(ctx: ToolCall) -> object:
    """Report museum API sources, limits, live-verification notes and licensing.

    No network request. Returns {ok, plugin, version, toolset, keyless,
    verified_on, sources, limits, timeout_seconds, attribution, licensing_notes,
    notes}. Open access varies per object: check the object page before reuse.
    """
    return _tools.handle_status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🔎",
    summary="Search museum collections (Met, AIC, Cleveland)",
)
def art_search(ctx: ToolCall, args: SearchParams) -> object:
    """Search the Met, Art Institute of Chicago and Cleveland Museum of Art APIs.

    `query` is the search text (1-200 chars). `source` is met, aic, cleveland or
    all (default all). `limit` is 1-25 (default 10). Each result is normalized to
    {source, id, title, artist, date, medium, department, classification,
    public_domain, image_url, object_url}. The Met search returns IDs only, so
    details are fetched for the top 8 hits per call (more IDs are skipped with a
    note). Source failures are reported per source in `errors` with
    `partial=true`; other sources' results are kept, and an error is returned
    only when every requested source fails. Always cite the object_url.
    """
    return _tools.handle_search(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🏛️",
    summary="Fetch one artwork's details",
)
def art_detail(ctx: ToolCall, args: DetailParams) -> object:
    """Fetch one artwork's fuller details from met, aic or cleveland by id.

    `source` is met, aic or cleveland. `id` is the numeric artwork id returned by
    art_search. Adds credit_line, dimensions, classification, accession_number
    and license_note to the normalized fields, with image_url and object_url.
    Missing ids return a not_found tool error. Always cite the object_url and
    check the object page before reuse.
    """
    return _tools.handle_detail(ctx.services, args)


__all__ = [
    "DetailParams",
    "SearchParams",
    "TOOLSET",
    "art_detail",
    "art_search",
    "art_status",
    "plugin",
]
