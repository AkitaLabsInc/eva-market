"""Jailbox for Eva — throwaway FreeBSD jail sandboxes cloned from ZFS templates.

``eva jailbox init`` builds a template dataset from FreeBSD's base.txz and
snapshots it (``@base``).  ``eva jailbox run`` clones that snapshot to a fresh
dataset, starts a persistent jail on it (VNET with no interfaces by default, so
no network; pass --network to share the host stack), optionally nullfs-mounts
host directories, runs the command with ``jexec``, then removes the jail and
destroys the clone.

Tools: ``jailbox_run``, ``jailbox_templates``, ``jailbox_status``, ``jailbox_gc``.
Needs FreeBSD with ZFS and jail(8); the tool is hidden on other systems.
"""

from __future__ import annotations

from hermes_sdk import Plugin, Services, ToolCall

from . import jail_core as jc
from . import jailbox_tools as _t
from .jailbox_cli import register as _register_cli
from .jailbox_service import read_config

plugin = Plugin()
_register_cli(plugin)

TOOLSET = "jailbox"


def _available(services: Services) -> bool:
    try:
        cfg = read_config(services)
    except Exception:
        return False
    return jc.is_freebsd() and jc.have("jail") and jc.have("zfs") and bool(cfg.dataset)


@plugin.tool(toolset=TOOLSET, available=_available, emoji="📦", summary="Run a command in a throwaway FreeBSD jail")
def jailbox_run(ctx: ToolCall, args: _t.RunParams) -> object:
    """Run a shell command inside a fresh FreeBSD jail cloned from a ZFS template snapshot.

    The jail is created for this call, the command runs through jexec, and the jail and its
    ZFS clone are destroyed afterwards — unless keep is true. network defaults to false: the
    jail gets its own VNET stack with no interfaces (no connectivity). Pass network=true to
    share the host network stack. mounts lists host paths to nullfs-mount at /mnt/<basename>
    ('PATH' read-only by default, 'PATH:rw' for writable); the command then starts in the
    first mounted directory. Returns exit_code, stdout, stderr, seconds, timed_out, jail name
    and warnings.
    """
    return _t.run(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, available=_available, emoji="📦", summary="List Jailbox templates")
def jailbox_templates(ctx: ToolCall) -> object:
    """List the sandbox templates (ZFS datasets under the jailbox dataset's templates/)."""
    return _t.templates(ctx.services)


@plugin.tool(toolset=TOOLSET, available=_available, emoji="📦", summary="Jailbox status")
def jailbox_status(ctx: ToolCall) -> object:
    """Show the configured dataset, templates, running sandbox jails and leftover clones."""
    return _t.status(ctx.services)


@plugin.tool(toolset=TOOLSET, available=_available, emoji="🧹", summary="Clean up Jailbox leftovers")
def jailbox_gc(ctx: ToolCall) -> object:
    """Remove leftover sandbox jails (jb-*) and every clone dataset under runs/."""
    return _t.gc(ctx.services)
