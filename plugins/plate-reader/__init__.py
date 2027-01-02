"""Plate Reader for Eva — privacy-first license plate records and local watchlists."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import DetectParams, ReadsParams, RecordParams, SummaryParams, WatchlistParams

plugin = Plugin()
_cli.register(plugin)
TOOLSET = "plates"


@plugin.tool(toolset=TOOLSET, emoji="🚗", summary="Record a plate read")
def plate_record(ctx: ToolCall, args: RecordParams) -> object:
    """Record a license plate occurrence (normalized; hashed/masked unless watchlisted or plain mode)."""
    return _tools.record(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🔤", summary="Detect plates from an image")
def plate_detect(ctx: ToolCall, args: DetectParams) -> object:
    """Run local tesseract OCR on an image, or record supplied manual plate strings."""
    return _tools.detect(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📜", summary="Query plate reads")
def plate_reads(ctx: ToolCall, args: ReadsParams) -> object:
    """List reads filtered by camera, plate, watchlist hit or time window."""
    return _tools.reads(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📊", summary="Plate read summary")
def plate_summary(ctx: ToolCall, args: SummaryParams) -> object:
    """Totals, unique plates, watchlist hits, repeat passes and per-camera counts."""
    return _tools.summary(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📋", summary="Manage the plate watchlist")
def plate_watchlist(ctx: ToolCall, args: WatchlistParams) -> object:
    """List, add or remove local watch/allow/block list plates."""
    return _tools.watchlist(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="⚙️", summary="Plate reader status")
def plate_status(ctx: ToolCall) -> object:
    """Storage mode, tesseract availability, counts and database path."""
    return _tools.status(ctx.services)
