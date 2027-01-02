"""CLI handlers for ``eva meshtastic status|send|messages|nodes|channels|swarm|sim|listen``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import MeshError, MeshService, iso
from .transports import TransportError, listen as listen_transport

ROOT_HELP = (
    "Usage: eva meshtastic status [--json]\n"
    "       eva meshtastic send --to DEST --text TEXT [--channel C] [--kind K] [--priority P] [--ack]\n"
    "       eva meshtastic messages [--direction in|out] [--kind K] [--status S] [--limit N] [--json]\n"
    "       eva meshtastic nodes|channels [--json]\n"
    "       eva meshtastic swarm inbox|outbox|status [--type T] [--limit N] [--json]\n"
    "       eva meshtastic swarm send --type T --to DEST [--data JSON] [--ttl N] [--priority P]\n"
    "       eva meshtastic swarm ack --to DEST --about UID [--status ok]\n"
    "       eva meshtastic sim inject --from NODE --text TEXT [--channel C] [--kind K]\n"
    "       eva meshtastic listen --seconds N [--json]\n"
    "\n"
    "Transport is 'sim' by default; serial/tcp use the optional meshtastic package."
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def register(plugin) -> None:
    @plugin.cli_command("meshtastic", "Meshtastic — messages, nodes, channels and swarm over LoRa")
    def mesh_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command("meshtastic status", "Radio transport, message and node counts",
                        arguments=(CliArgument("--json", "Machine-readable output", flag=True),))
    def mesh_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = MeshService(ctx.services).status()
        except MeshError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(
            f"Meshtastic: transport {result['transport']} "
            f"({'available' if result['transport_available'] else 'unavailable'}) · "
            f"messages in {result['messages'].get('in', 0)} / out {result['messages'].get('out', 0)} · "
            f"queued {result['queued']} · failed {result['failed']} · nodes {result['nodes']} · "
            f"swarm {result['swarm_messages']}")

    @plugin.cli_command(
        "meshtastic send", "Send a message",
        arguments=(
            CliArgument("--to", "Destination node id/name or ^all"),
            CliArgument("--text", "Message text"),
            CliArgument("--channel", "Channel name"),
            CliArgument("--kind", "text|alert|status|cmd|telemetry|position", default="text"),
            CliArgument("--priority", "emergency|high|normal|low", default="normal"),
            CliArgument("--ack", "Ask for acknowledgement", flag=True),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def mesh_send_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = MeshService(ctx.services).send(
                to=str(args.get("to") or ""), text=str(args.get("text") or ""),
                channel=args.get("channel"), kind=str(args.get("kind") or "text"),
                priority=str(args.get("priority") or "normal"), want_ack=bool(args.get("ack")))
        except MeshError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        msg = result["message"]
        suffix = f" ({result['error']})" if result.get("error") else ""
        return CliResult(f"{'✓' if result.get('ok') else '✗'} #{msg['id']} → {msg['recipient']} "
                         f"[{msg['status']}]{suffix}")

    @plugin.cli_command(
        "meshtastic messages", "List messages",
        arguments=(
            CliArgument("--direction", "in|out"),
            CliArgument("--kind", "Kind filter"),
            CliArgument("--status", "Status filter"),
            CliArgument("--channel", "Channel filter"),
            CliArgument("--since", "Lower time bound"),
            CliArgument("--limit", "Max messages", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def mesh_messages_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            rows = MeshService(ctx.services).messages(
                direction=args.get("direction"), kind=args.get("kind"), status=args.get("status"),
                channel=args.get("channel"), since=args.get("since"),
                limit=int(args["limit"]) if args.get("limit") is not None else 50)
        except MeshError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json({"count": len(rows), "messages": rows}))
        if not rows:
            return CliResult("No messages.")
        return CliResult("\n".join(
            f"  #{m['id']} {iso(m['at'])} {m['direction']} {m['sender']}→{m['recipient']} "
            f"[{m['kind']}/{m['status']}]: {m['body'][:120]}" for m in rows))

    @plugin.cli_command("meshtastic nodes", "List known nodes",
                        arguments=(CliArgument("--json", "Machine-readable output", flag=True),))
    def mesh_nodes_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            rows = MeshService(ctx.services).nodes()
        except MeshError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json({"count": len(rows), "nodes": rows}))
        if not rows:
            return CliResult("No nodes heard yet.")
        return CliResult("\n".join(
            f"  {n['node_id']} {n['long_name'] or n['short_name'] or '?'} "
            f"(last heard {n.get('last_heard_iso') or '—'})" for n in rows))

    @plugin.cli_command("meshtastic channels", "List configured channels",
                        arguments=(CliArgument("--json", "Machine-readable output", flag=True),))
    def mesh_channels_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            rows = MeshService(ctx.services).channels()
        except MeshError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json({"count": len(rows), "channels": rows}))
        return CliResult("\n".join(f"  {c['index']}: {c['name']}{' (default)' if c['default'] else ''}"
                                   for c in rows))

    @plugin.cli_command(
        "meshtastic swarm", "Swarm envelopes",
        arguments=(
            CliArgument("action", "inbox|outbox|status|send|ack", default="inbox"),
            CliArgument("--type", "Envelope type"),
            CliArgument("--to", "Destination"),
            CliArgument("--data", "JSON data for send"),
            CliArgument("--ttl", "Hop TTL", kind=int, default=3),
            CliArgument("--priority", "emergency|high|normal|low", default="normal"),
            CliArgument("--about", "Envelope uid for ack"),
            CliArgument("--status", "Ack status or filter"),
            CliArgument("--limit", "Max envelopes", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def mesh_swarm_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        payload: dict[str, Any] = {}
        if args.get("data"):
            try:
                payload = json.loads(str(args["data"]))
            except ValueError:
                return CliResult("✗ --data must be valid JSON", 1)
            if not isinstance(payload, dict):
                return CliResult("✗ --data must be a JSON object", 1)
        try:
            result = MeshService(ctx.services).swarm(
                action=str(args.get("action") or "inbox"), type=args.get("type"), to=args.get("to"),
                payload=payload, ttl=int(args.get("ttl") or 3),
                priority=str(args.get("priority") or "normal"), about=args.get("about"),
                status=args.get("status"),
                limit=int(args["limit"]) if args.get("limit") is not None else 50)
        except MeshError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        if args.get("action") in ("send", "ack"):
            return CliResult(f"{'✓' if result.get('ok') else '✗'} sent envelope (#{result.get('message', {}).get('id')})")
        if "messages" in result:
            lines = [f"{result['count']} swarm envelope(s):"]
            for item in result["messages"]:
                lines.append(f"  {item['type']} {item['direction']} {item['sender']}→{item['recipient']} "
                             f"{item['uid']}: {json.dumps(item['payload'], ensure_ascii=False)[:100]}")
            return CliResult("\n".join(lines))
        return CliResult(_json(result))

    @plugin.cli_command("meshtastic sim", "Simulator helpers")
    def mesh_sim_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult("Usage: eva meshtastic sim inject --from NODE --text TEXT [--channel C] [--kind K]")

    @plugin.cli_command(
        "meshtastic sim inject", "Inject a simulated inbound packet (sim transport only)",
        arguments=(
            CliArgument("--from", "Sender node id/name"),
            CliArgument("--to", "Recipient (default ^all)", default="^all"),
            CliArgument("--text", "Message text", default=""),
            CliArgument("--channel", "Channel", default="primary"),
            CliArgument("--kind", "Message kind", default="text"),
            CliArgument("--long-name", "Sender long name"),
            CliArgument("--short-name", "Sender short name"),
            CliArgument("--lat", "Sender latitude", kind=float),
            CliArgument("--lon", "Sender longitude", kind=float),
            CliArgument("--snr", "SNR", kind=float),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def mesh_sim_inject(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        record: dict[str, Any] = {"from": str(args.get("from") or ""), "to": str(args.get("to") or "^all"),
                                  "body": str(args.get("text") or ""), "channel": str(args.get("channel") or ""),
                                  "kind": str(args.get("kind") or "text")}
        for key in ("long_name", "short_name", "lat", "lon", "snr"):
            if args.get(key) is not None:
                record[key] = args[key]
        try:
            result = MeshService(ctx.services).inject_sim(**record)
        except MeshError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(f"✓ injected message #{result['message']['id']} from {result['message']['sender']}")

    @plugin.cli_command(
        "meshtastic listen", "Listen for incoming packets with the real radio transport",
        arguments=(CliArgument("--seconds", "How long to listen", kind=float, default=30.0),
                   CliArgument("--json", "Machine-readable output", flag=True)),
    )
    def mesh_listen(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = listen_transport(MeshService(ctx.services), float(args.get("seconds") or 30.0))
        except MeshError as exc:
            return _fail(exc)
        except TransportError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(f"✓ listened {result['seconds']}s · received {result['received']} message(s)")
