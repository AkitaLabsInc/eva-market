"""Jail Time Machine for Eva — ZFS snapshots, rollback and pruning for FreeBSD jails.

Resolves a jail to its dataset (running path from jls, else the jail.conf path),
then takes ``rewind-<timestamp>`` snapshots, lists them, rolls the dataset back
(stopping and restarting the jail if it was running) and prunes old ones.
Pairs with Jail Warden's ``snapshot_before_stop``.

Tools (toolset ``jail-rewind``): jail_snapshots, jail_snapshot, jail_restore.
CLI: ``eva jail-rewind snapshots|snapshot|timeline|restore|prune``.
"""

from __future__ import annotations

from hermes_sdk import Plugin, Services, ToolCall

from . import jail_core as jc
from . import jail_rewind_tools as _t
from .jail_rewind_cli import register as _register_cli

plugin = Plugin()
_register_cli(plugin)

TOOLSET = "jail-rewind"


def _available(services: Services) -> bool:
    try:
        return jc.is_freebsd() and jc.have("zfs")
    except Exception:
        return False


@plugin.tool(toolset=TOOLSET, available=_available, emoji="⏪", summary="List jail snapshots")
def jail_snapshots(ctx: ToolCall, args: _t.JailNameParams) -> object:
    """List the ZFS snapshots of a jail's dataset, oldest first, with rewind snapshots flagged and notes."""
    return _t.snapshots(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, available=_available, emoji="📸", summary="Snapshot a jail")
def jail_snapshot(ctx: ToolCall, args: _t.SnapshotParams) -> object:
    """Take a rewind-<timestamp> ZFS snapshot of the jail's dataset (optional note stored with it)."""
    return _t.snapshot(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, available=_available, emoji="⏪", summary="Roll a jail back")
def jail_restore(ctx: ToolCall, args: _t.RestoreParams) -> object:
    """Roll the jail's dataset back to a snapshot. Destructive: newer snapshots are destroyed.

    Stops the jail first when it is running and starts it again afterwards.
    """
    return _t.restore(ctx.services, args.model_dump(exclude_none=True))
