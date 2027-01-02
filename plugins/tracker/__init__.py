"""Object Tracker for Eva — multi-object tracking from per-frame detections."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import ListParams, ResetParams, SummaryParams, TrackIdParams, UpdateParams

plugin = Plugin()
_cli.register(plugin)
TOOLSET = "tracker"


@plugin.tool(toolset=TOOLSET, emoji="🎯", summary="Update tracks with frame detections")
def track_update(ctx: ToolCall, args: UpdateParams) -> object:
    """Associate detections for one frame with active tracks (IoU / centroid distance).

    Returns matched pairs, newly created track ids, tracks that missed this frame and tracks
    that became lost after max_age missed frame updates.
    """
    return _tools.update(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📋", summary="List tracks")
def track_list(ctx: ToolCall, args: ListParams) -> object:
    """List tracks with label, camera, state, hit/missed counts, bbox, centroid path and dwell."""
    return _tools.tracks(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🔎", summary="Show one track")
def track_get(ctx: ToolCall, args: TrackIdParams) -> object:
    """Show a track with its full path, state and timestamps."""
    return _tools.track(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📊", summary="Track summary")
def track_summary(ctx: ToolCall, args: SummaryParams) -> object:
    """Counts by state and label, active/lost totals and average dwell seconds."""
    return _tools.summary(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🧹", summary="Reset tracks")
def track_reset(ctx: ToolCall, args: ResetParams) -> object:
    """Remove stored tracks (optionally for one camera or state)."""
    return _tools.reset(ctx.services, args)
