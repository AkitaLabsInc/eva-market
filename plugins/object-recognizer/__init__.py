"""Object Recognizer for Eva — pluggable object detections stored and queried locally."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import DetectParams, EventsParams, SummaryParams

plugin = Plugin()
_cli.register(plugin)
TOOLSET = "objects"


@plugin.tool(toolset=TOOLSET, emoji="🔍", summary="Record object detections")
def object_detect(ctx: ToolCall, args: DetectParams) -> object:
    """Store object detections from supplied JSON or an HTTP detector backend.

    Each detection is {label, confidence, bbox:[x,y,w,h], attributes}. Detections below
    min_confidence or outside allowed_labels are skipped; stored rows return ids and timestamps.
    """
    return _tools.detect(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📜", summary="Query object detections")
def object_events(ctx: ToolCall, args: EventsParams) -> object:
    """List detections filtered by camera, label, minimum confidence and time window."""
    return _tools.events(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📊", summary="Summarize object detections")
def object_summary(ctx: ToolCall, args: SummaryParams) -> object:
    """Counts per label, average confidence, last seen and total detections (optionally since a time)."""
    return _tools.summary(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="⚙️", summary="Object recognizer status")
def object_status(ctx: ToolCall) -> object:
    """Backend configuration, confidence/label filters, stored labels and database path."""
    return _tools.status(ctx.services)
