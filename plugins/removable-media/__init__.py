"""Removable media for Eva — enumerate, mount (gated, read-only), inventory and analyse USB/SD media."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import (AnalyzeParams, InfoParams, InventoryParams, ListParams,
                    MountParams, StatusParams, UnmountParams)

plugin = Plugin()
_cli.register(plugin)
TOOLSET = "removable_media"


@plugin.tool(toolset=TOOLSET, emoji="💾", summary="List disks, partitions and mounts")
def media_list(ctx: ToolCall, args: ListParams) -> object:
    """Enumerate disks/partitions and mounted volumes.

    NetBSD/FreeBSD: sysctl kern.disks/hw.disknames + disklabel; Linux: lsblk -J when
    present; macOS: diskutil when present. Always includes the parsed mount table and
    the boot-disk names derived from the root mount.
    """
    return _tools.media_list(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="ℹ️", summary="Info for a mountpoint or device")
def media_info(ctx: ToolCall, args: InfoParams) -> object:
    """Filesystem type, label (when the host reports it), size/used/free for a mountpoint or device."""
    return _tools.media_info(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🔌", summary="Mount a device (confirm-gated, read-only default)")
def media_mount(ctx: ToolCall, args: MountParams) -> object:
    """Mount a /dev/... device on an existing directory. Requires confirm=true.

    Read-only unless read_only=false. Refuses system mountpoints (/, /srv, home ...),
    mounting over an already-mounted path, and any device that is (or sits on) the boot
    disk. Runs ``mount`` as an argv list; never formats, partitions or fscks.
    """
    return _tools.media_mount(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="⏏️", summary="Sync then unmount (confirm-gated)")
def media_unmount(ctx: ToolCall, args: UnmountParams) -> object:
    """Sync, then unmount a mountpoint or device. Requires confirm=true; system mounts and the boot disk are refused."""
    return _tools.media_unmount(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🌲", summary="Inventory a mounted tree")
def media_inventory(ctx: ToolCall, args: InventoryParams) -> object:
    """Walk a mounted tree (capped by entries and seconds, unreadable entries skipped):
    total files/dirs, bytes and counts by extension, newest/oldest file."""
    return _tools.media_inventory(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🎞️", summary="Probe media, flag suspicious files, optional hash manifest")
def media_analyze(ctx: ToolCall, args: AnalyzeParams) -> object:
    """ffprobe a capped subset of audio/video files (duration/streams/resolution).

    Suspicious extensions and executable bits are reported only — never executed,
    deleted or quarantined. With hash_manifest=true, SHA-256s the probed files and
    writes a dedupe manifest under the plugin data directory.
    """
    return _tools.media_analyze(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📊", summary="Removable-media tool availability")
def media_status(ctx: ToolCall, args: StatusParams) -> object:
    """Which enumeration/mount/probe tools exist on this host (lsblk, diskutil, mount helpers, ffprobe ...)."""
    return _tools.media_status(ctx.services, args)
