"""Mullvad for Eva — Mullvad VPN through the official CLI or a generated WireGuard config.

With the ``mullvad`` CLI installed (Adamantium ships it in its signed catalog) the plugin
drives the daemon: account, relay selection, connect/disconnect, JSON status.  Without it,
the plugin uses Mullvad's public API the way router guides do: exchange the account number
for a token, register this host's WireGuard public key as a device, pick a relay from the
public relays list, render a ``wg-quick`` config (kept ``0600`` beside a ``0600`` private
key), and bring the interface up or down.

Tools (toolset ``mullvad``): mullvad_status, mullvad_servers, mullvad_setup, mullvad_up,
mullvad_down.  The account number is read from plugin settings; access tokens are never
stored or printed.
"""

from __future__ import annotations

from hermes_sdk import Plugin, Services, ToolCall

from . import mullvad_service as svc
from . import mullvad_tools as _t
from .mullvad_cli import register as _register_cli

plugin = Plugin()
_register_cli(plugin)

TOOLSET = "mullvad"


def _available(services: Services) -> bool:
    try:
        return svc.have("mullvad") or (svc.have("wg") and svc.have("wg-quick"))
    except Exception:
        return False


@plugin.tool(toolset=TOOLSET, available=_available, emoji="🔒", summary="Mullvad status")
def mullvad_status(ctx: ToolCall) -> object:
    """Show the Mullvad backend (cli or wireguard), connection state, device and configured relay."""
    return _t.status(ctx.services)


@plugin.tool(toolset=TOOLSET, available=_available, emoji="🌍", summary="List Mullvad relay countries")
def mullvad_servers(ctx: ToolCall, args: _t.ServersParams) -> object:
    """List relay countries and cities with active relay counts (cached; refresh refetches)."""
    return _t.servers(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, available=_available, emoji="🔒", summary="Set up Mullvad")
def mullvad_setup(ctx: ToolCall, args: _t.SetupParams) -> object:
    """Set up Mullvad for this host.

    CLI backend (mullvad binary present): sets the account number and relay selection.
    WireGuard backend: exchanges the account number for a token, registers this host's
    WireGuard key as a Mullvad device, picks a relay, and writes the wg-quick config.
    Country/city/hostname override the settings when given.
    """
    return _t.setup(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, available=_available, emoji="🔒", summary="Connect Mullvad")
def mullvad_up(ctx: ToolCall) -> object:
    """Connect: `mullvad connect` on the CLI backend, `wg-quick up` on the WireGuard backend."""
    return _t.up(ctx.services)


@plugin.tool(toolset=TOOLSET, available=_available, emoji="🔓", summary="Disconnect Mullvad")
def mullvad_down(ctx: ToolCall) -> object:
    """Disconnect: `mullvad disconnect` on the CLI backend, `wg-quick down` on the WireGuard backend."""
    return _t.down(ctx.services)
