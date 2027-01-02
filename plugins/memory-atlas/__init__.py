"""Memory Atlas for Eva maps a profile’s library and optional Echo archive.

The memory_atlas toolset exposes ingest, search, node, map, stats, precache,
path and export. The CLI also supports viz, merge and conflicts.
"""

from __future__ import annotations

from hermes_sdk import Plugin, Services, ToolCall

from . import atlas_service as svc
from . import atlas_tools as _t
from .atlas_cli import register as _register_cli

plugin = Plugin()
_register_cli(plugin)

TOOLSET = "memory_atlas"


def _available(services: Services) -> bool:
    return True


@plugin.tool(toolset=TOOLSET, available=_available, emoji="🗺️", summary="Atlas recall")
def atlas_search(ctx: ToolCall, args: _t.SearchParams) -> object:
    """Find current evidence using keywords, TF-IDF similarity, aliases, graph neighbours and recency."""
    return _t.search(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, available=_available, emoji="🗺️", summary="Atlas node")
def atlas_node(ctx: ToolCall, args: _t.NodeParams) -> object:
    """Show an Atlas node, aliases, outgoing links, backlinks, unresolved targets, position and neighbours."""
    return _t.node(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, available=_available, emoji="🗺️", summary="Ingest library into atlas")
def atlas_ingest(ctx: ToolCall, args: _t.IngestParams) -> object:
    """Refresh files, chunks, entity links, clusters and caches for the selected roots.

    Imports Eva Echo notes and version history by default (settings.include_archive).
    Extra roots extend the configured library roots for this run.
    """
    return _t.ingest(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, available=_available, emoji="🗺️", summary="Atlas stats")
def atlas_stats(ctx: ToolCall) -> object:
    """Atlas size: nodes by kind, edges, clusters, cache entries, plus top clusters."""
    return _t.stats(ctx.services)


@plugin.tool(toolset=TOOLSET, available=_available, emoji="🗺️", summary="Atlas map points")
def atlas_map(ctx: ToolCall, args: _t.MapParams) -> object:
    """Export holographic map points (x/y/z + cluster per node) for visualization."""
    return _t.map_points(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, available=_available, emoji="🗺️", summary="Precache atlas")
def atlas_precache(ctx: ToolCall) -> object:
    """Precompute per-node context packs (self + neighbour titles) for fast recall."""
    return _t.precache(ctx.services)


@plugin.tool(toolset=TOOLSET, available=_available, emoji="🗺️", summary="Atlas path")
def atlas_path(ctx: ToolCall, args: _t.PathParams) -> object:
    """Shortest path between two atlas nodes — how two things are connected, with edge kinds."""
    return _t.path(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, available=_available, emoji="🗺️", summary="Export atlas as vault")
def atlas_export(ctx: ToolCall, args: _t.ExportParams) -> object:
    """Export the atlas as a folder of markdown notes with wikilinks and frontmatter (Obsidian-style)."""
    return _t.export_obsidian(ctx.services, args.model_dump(exclude_none=True))
