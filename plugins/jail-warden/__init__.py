"""Jail Warden for Eva — see and manage every FreeBSD jail on the host.

Reads live state from jls(8) and configured-but-stopped jails from jail.conf /
jail.conf.d, and starts, stops, restarts or execs into jails through the
system's ``service jail`` script (falling back to ``jail -c`` / ``jail -r``).
Optional ZFS snapshot before stopping a jail (``snapshot_before_stop``).

Tools (toolset ``jail``): jail_list, jail_status, jail_start, jail_stop,
jail_restart, jail_exec.  CLI: ``eva jail-warden list|status|start|stop|restart|
exec|doctor``.
"""

from __future__ import annotations

from hermes_sdk import Plugin, Services, ToolCall

from . import jail_core as jc
from . import jail_warden_tools as _t
from .jail_warden_cli import register as _register_cli

plugin = Plugin()
_register_cli(plugin)

TOOLSET = "jail"


def _available(services: Services) -> bool:
    try:
        return jc.is_freebsd() and jc.have("jail") and jc.have("jls")
    except Exception:
        return False


@plugin.tool(toolset=TOOLSET, available=_available, emoji="⛓️", summary="List FreeBSD jails")
def jail_list(ctx: ToolCall) -> object:
    """List FreeBSD jails: running ones from jls and configured-but-stopped ones from jail.conf."""
    return _t.list_jails(ctx.services)


@plugin.tool(toolset=TOOLSET, available=_available, emoji="⛓️", summary="Show one jail")
def jail_status(ctx: ToolCall, args: _t.JailNameParams) -> object:
    """Show one jail's state (running or stopped), jid, hostname, path, addresses and ZFS usage."""
    return _t.jail_status(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, available=_available, emoji="▶️", summary="Start a jail")
def jail_start(ctx: ToolCall, args: _t.JailNameParams) -> object:
    """Start a configured jail by name (service jail start NAME, falling back to jail -c NAME)."""
    return _t.jail_start(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, available=_available, emoji="⏹️", summary="Stop a jail")
def jail_stop(ctx: ToolCall, args: _t.JailNameParams) -> object:
    """Stop a running jail by name (service jail stop NAME, falling back to jail -r NAME)."""
    return _t.jail_stop(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, available=_available, emoji="🔁", summary="Restart a jail")
def jail_restart(ctx: ToolCall, args: _t.JailNameParams) -> object:
    """Restart a jail (stop then start) by name."""
    return _t.jail_restart(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, available=_available, emoji="📟", summary="Run a command in a jail")
def jail_exec(ctx: ToolCall, args: _t.JailExecParams) -> object:
    """Run a shell command inside a running jail with jexec NAME /bin/sh -c COMMAND.

    Returns exit_code, stdout, stderr and timed_out. The command runs as the jail's root.
    """
    return _t.jail_exec(ctx.services, args.model_dump(exclude_none=True))
