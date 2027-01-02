"""Camera Gateway for Eva — camera registry, frame capture and health (simulator friendly)."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import AddCameraParams, CameraIdParams, FramesParams, PruneParams

plugin = Plugin()
_cli.register(plugin)
TOOLSET = "camera"


@plugin.tool(toolset=TOOLSET, emoji="📷", summary="Register a camera")
def camera_add(ctx: ToolCall, args: AddCameraParams) -> object:
    """Register a camera source: sim (synthetic frames), file (image file), rtsp or device."""
    return _tools.add(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🎥", summary="List cameras")
def camera_list(ctx: ToolCall) -> object:
    """List registered cameras with kind, uri, zone, last frame and last error."""
    return _tools.cameras(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="🗑️", summary="Remove a camera")
def camera_remove(ctx: ToolCall, args: CameraIdParams) -> object:
    """Remove a camera and its stored frames/files."""
    return _tools.remove(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📸", summary="Capture a frame")
def camera_snapshot(ctx: ToolCall, args: CameraIdParams) -> object:
    """Capture one frame from the camera (sim generates a PPM; file copies; rtsp/device uses ffmpeg)."""
    return _tools.snapshot(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🖼️", summary="List captured frames")
def camera_frames(ctx: ToolCall, args: FramesParams) -> object:
    """List stored frames by camera, time and limit."""
    return _tools.frames(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="❤️", summary="Camera health")
def camera_health(ctx: ToolCall) -> object:
    """Per-camera age, stale flags, last error and capture status."""
    return _tools.health(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="🧹", summary="Prune old frames")
def camera_prune(ctx: ToolCall, args: PruneParams) -> object:
    """Delete frames (and files) older than retention hours."""
    return _tools.prune(ctx.services, args)
