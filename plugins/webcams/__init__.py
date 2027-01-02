"""Webcams for Eva — USB/UVC webcam discovery, probe, snapshot and short clips."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import WebcamClipParams, WebcamInfoParams, WebcamSnapshotParams

plugin = Plugin()
_cli.register(plugin)
TOOLSET = "webcams"


@plugin.tool(toolset=TOOLSET, emoji="📷", summary="List USB/UVC webcams")
def webcam_list(ctx: ToolCall) -> object:
    """List USB/UVC webcam devices for this OS (Linux/BSD /dev/video* + v4l2-ctl when
    present; macOS avfoundation and Windows dshow via ffmpeg -list_devices). Also reports
    which capture backends this ffmpeg build has. Never opens a camera."""
    return _tools.list_devices(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="🔍", summary="Probe a webcam")
def webcam_info(ctx: ToolCall, args: WebcamInfoParams) -> object:
    """Probe one device: v4l2-ctl --all when available, else an ffmpeg -i probe summary
    (codec, resolution, fps)."""
    return _tools.info(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📸", summary="Grab a webcam snapshot")
def webcam_snapshot(ctx: ToolCall, args: WebcamSnapshotParams) -> object:
    """Grab a single PNG frame from a webcam to the plugin captures directory.
    Capture happens only on this explicit call."""
    return _tools.snapshot(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🎬", summary="Record a short webcam clip")
def webcam_clip(ctx: ToolCall, args: WebcamClipParams) -> object:
    """Record a timed MP4 clip (1-60 seconds, libx264) to the plugin clips directory."""
    return _tools.clip(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="❤️", summary="Webcam/ffmpeg status")
def webcam_status(ctx: ToolCall) -> object:
    """ffmpeg presence/version, per-OS backend availability, devices found, and the
    last captures recorded by this plugin."""
    return _tools.status(ctx.services)
