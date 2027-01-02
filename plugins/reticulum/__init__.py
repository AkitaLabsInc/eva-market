"""Reticulum for Eva — LXMF messaging, identities and announcements (simulator default)."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import IdentitiesParams, MessagesParams, SendParams

plugin = Plugin()
_cli.register(plugin)
TOOLSET = "reticulum"


@plugin.tool(toolset=TOOLSET, emoji="🌐", summary="Send a Reticulum message")
def rns_send(ctx: ToolCall, args: SendParams) -> object:
    """Send a message to a Reticulum/LXMF destination (hex hash or known identity name).

    Stored in the local database with status queued → sent/failed and returned with its
    local message id. Simulator mode stores the message without any network activity.
    """
    return _tools.send(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📜", summary="List Reticulum messages")
def rns_messages(ctx: ToolCall, args: MessagesParams) -> object:
    """Query stored inbound and outbound messages by direction, kind, status, time or id."""
    return _tools.messages(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🪪", summary="Manage Reticulum identities")
def rns_identities(ctx: ToolCall, args: IdentitiesParams) -> object:
    """List known identities, or add/remove a peer identity (hash, display name, trusted flag)."""
    return _tools.identities(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📢", summary="Announce the local Reticulum identity")
def rns_announce(ctx: ToolCall) -> object:
    """Register the local identity/compute its address and announce it when transport=rns."""
    return _tools.announce(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="📊", summary="Reticulum status")
def rns_status(ctx: ToolCall) -> object:
    """Transport availability, local identity hash/name, message/identity counts and DB path."""
    return _tools.status(ctx.services)
