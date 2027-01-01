"""Memory Atlas for Eva — a holographic mind-map over the library and Eva Echo.

Files (markdown, text, HTML, Office/OpenDocument, EPUB, PDF, images via OCR
when tesseract exists) are extracted to editable text, chunked, and linked
into a graph with entity nodes, exact dedupe and near-duplicate flagging.
Clusters get stable 3D coordinates on a sphere. Recall fuses four channels
— FTS5 keyword, entity/alias, graph-walk neighbours, recency — with
reciprocal-rank fusion, behind a precache layer that ingest invalidates.

Tools (toolset ``memory_atlas``): atlas_search, atlas_node, atlas_ingest,
atlas_stats, atlas_map, atlas_precache.  CLI: ``eva atlas ...``.
Complements Eva Echo (``archive_*``): Echo stores; Atlas maps and recalls.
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
    """Recall from the holographic memory map: FTS + entity + graph-walk + recency channels, fused."""
    return _t.search(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, available=_available, emoji="🗺️", summary="Atlas node")
def atlas_node(ctx: ToolCall, args: _t.NodeParams) -> object:
    """Show one atlas node (by id, title, alias or unique prefix), its map position and neighbours."""
    return _t.node(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, available=_available, emoji="🗺️", summary="Ingest library into atlas")
def atlas_ingest(ctx: ToolCall, args: _t.IngestParams) -> object:
    """Extract library files to text, chunk, link entities, dedupe, lay out clusters and precache.

    Imports Eva Echo archive notes by default (settings.include_archive);
    extra roots extend the configured library roots for this run.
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
