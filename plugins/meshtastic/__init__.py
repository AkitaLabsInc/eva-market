"""Meshtastic Radio for Eva — messages, nodes, channels and swarm envelopes over LoRa/simulator."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .store import MeshError
from .tools import MessagesParams, SendParams, SwarmParams

plugin = Plugin()
_cli.register(plugin)
TOOLSET = "mesh"


@plugin.tool(toolset=TOOLSET, emoji="📡", summary="Send a Meshtastic message")
def mesh_send(ctx: ToolCall, args: SendParams) -> object:
    """Send a text/alert/status/cmd/telemetry/position message to a node or broadcast.

    `to` can be a node id, a known node's long/short name, or `^all`. Messages are stored
    locally with status queued → sent → delivered (or failed); in simulator mode nothing
    leaves the machine and want_ack is acknowledged immediately.
    """
    return _tools.send(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📨", summary="List Meshtastic messages")
def mesh_messages(ctx: ToolCall, args: MessagesParams) -> object:
    """Query stored inbound and outbound messages (filters: direction, kind, status, channel, since)."""
    return _tools.messages(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🛰️", summary="List Meshtastic nodes")
def mesh_nodes(ctx: ToolCall) -> object:
    """List nodes heard by the radio with names, hardware model, last heard, SNR and telemetry."""
    return _tools.nodes(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="📻", summary="List Meshtastic channels")
def mesh_channels(ctx: ToolCall) -> object:
    """List configured local channel names and their default flag."""
    return _tools.channels(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="🧩", summary="Send or read swarm envelopes")
def mesh_swarm(ctx: ToolCall, args: SwarmParams) -> object:
    """Send/ack swarm envelopes or read the swarm inbox/outbox/status.

    Envelope JSON: {id, type, from, to, ttl, t, data}; types: msg, task, ack, status,
    alert, pos, telemetry, cmd, file. `action='send'` needs `to`, `type`, optional
    `payload`/`ttl`/`priority`; `action='ack'` needs `to` and `about` (an envelope uid);
    `action='inbox'` returns received envelopes; `action='status'` counts by direction/type.
    """
    return _tools.swarm(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📊", summary="Meshtastic status")
def mesh_status(ctx: ToolCall) -> object:
    """Transport name and availability, message/node/swarm counts, queue depth and DB path."""
    return _tools.status(ctx.services)
