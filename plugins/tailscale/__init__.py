"""Tailscale for Eva — tailnet status, devices, ping, serve, up/down, exit node, file send.

Every command drives the installed ``tailscale`` CLI (as root or through passwordless
``sudo -n``), reading the local tailscaled socket.  The plugin stores nothing itself:
tailscaled owns the configuration and every state change is read back from
``tailscale status --json``.

Tools (toolset ``tailscale``): tailscale_status, tailscale_devices, tailscale_ping,
tailscale_serve, tailscale_up, tailscale_down, tailscale_exit_node, tailscale_send.
Hidden when no ``tailscale`` binary is installed.
"""

from __future__ import annotations

from hermes_sdk import Plugin, Services, ToolCall

from . import tailscale_service as svc
from . import tailscale_tools as _t
from .tailscale_cli import register as _register_cli

plugin = Plugin()
_register_cli(plugin)

TOOLSET = "tailscale"


def _available(services: Services) -> bool:
    try:
        return svc.have("tailscale")
    except Exception:
        return False


@plugin.tool(toolset=TOOLSET, available=_available, emoji="🔗", summary="Tailscale status")
def tailscale_status(ctx: ToolCall) -> object:
    """Show tailnet state: backend state, this device, IPs, exit node, health and peer counts.

    Never fails on a stopped daemon: returns installed/error fields instead.
    """
    return _t.status(ctx.services)


@plugin.tool(toolset=TOOLSET, available=_available, emoji="💻", summary="List tailnet devices")
def tailscale_devices(ctx: ToolCall, args: _t.DevicesParams) -> object:
    """List this device and every tailnet peer with IPs, OS, online state, tags and exit-node flags.

    Filter with online_only, tag (e.g. tag:server), query (hostname/DNS/IP substring), or
    include_self=false to list only remote peers.
    """
    return _t.devices(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, available=_available, emoji="📡", summary="Ping a tailnet peer")
def tailscale_ping(ctx: ToolCall, args: _t.PingParams) -> object:
    """Ping a peer at the Tailscale layer and report the route (direct vs DERP relay) and latency.

    Returns ok=false with an error when there is no reply; raises only when the command
    itself cannot run (missing binary, bad target, permissions).
    """
    return _t.ping(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, available=_available, emoji="🌐", summary="Tailscale Serve")
def tailscale_serve(ctx: ToolCall, args: _t.ServeParams) -> object:
    """Manage Tailscale Serve: status (default), serve a local target in the background, or reset.

    serve exposes a local port/directory to devices on your tailnet only (not the public
    internet; Funnel is not offered).  The handler runs in the background (--bg).
    """
    return _t.serve(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, available=_available, emoji="🔗", summary="Connect Tailscale")
def tailscale_up(ctx: ToolCall, args: _t.UpParams) -> object:
    """Connect this host to the tailnet with `tailscale up`, pulling defaults from plugin settings.

    Settings and arguments cover hostname, accept_routes, exit_node, advertise_exit_node,
    advertise_routes, advertise_tags, ssh, shields_up and reset.  When an auth key is stored
    (EVA_TAILSCALE_AUTHKEY) it is passed through a 0600 temp file removed after the call.
    Starts tailscaled via systemctl/service when the daemon is down.  Note: changing
    settings via `tailscale up` requires all non-default flags unless reset=true.
    """
    return _t.up(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, available=_available, emoji="🔌", summary="Disconnect Tailscale")
def tailscale_down(ctx: ToolCall) -> object:
    """Disconnect from the tailnet with `tailscale down` and read back the backend state."""
    return _t.down(ctx.services)


@plugin.tool(toolset=TOOLSET, available=_available, emoji="🚪", summary="Tailscale exit node")
def tailscale_exit_node(ctx: ToolCall, args: _t.ExitNodeParams) -> object:
    """List exit-node candidates (and the current exit node), select one, or clear it.

    use/clear run `tailscale set --exit-node=...` (no need to re-specify every `up` flag) and
    verify the selection by reading status back.  Routing all host internet traffic through an
    exit node changes this machine's egress path.
    """
    return _t.exit_node(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, available=_available, emoji="📤", summary="Send a file over Taildrop")
def tailscale_send(ctx: ToolCall, args: _t.SendParams) -> object:
    """Send one local file to a tailnet device with `tailscale file cp` (Taildrop).

    The target device must accept files (Taildrop enabled).  The file's contents travel over
    the tailnet through tailscaled; the path must be a regular file.
    """
    return _t.send(ctx.services, args.model_dump(exclude_none=True))
