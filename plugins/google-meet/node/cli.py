"""``eva meet node ...`` subcommands: run / list / approve / remove / status / ping.

Each handler is an SDK CLI action receiving the parsed ``CliArgument`` values and the profile's
``Services`` through ``CliContext``.
"""

from __future__ import annotations

import asyncio
import json
import sys

from hermes_sdk import CliContext, CliResult

from .. import process_manager as pm
from .client import NodeClient
from .registry import NodeRegistry
from .server import NodeServer


def registry_for(services) -> NodeRegistry:
    """The serving profile's node registry, with the pre-SDK file as a read fallback."""
    return NodeRegistry(pm.meetings_root(services) / "nodes.json",
                        legacy_path=pm.legacy_root(services) / "nodes.json")


def node_run(ctx: CliContext, args) -> CliResult:
    services = ctx.services
    host = args.get("host") or "0.0.0.0"
    port = int(args.get("port") or 18789)
    display_name = args.get("display_name") or "eva-meet-node"
    server = NodeServer(host=host, port=port, display_name=display_name,
                        token_path=pm.meetings_root(services) / "node_token.json", services=services)
    try:
        token = server.ensure_token()
    except Exception as exc:
        return CliResult(f"[meet-node] error: {exc}", 2)
    ctx.echo(f"[meet-node] display_name={server.display_name}\n"
             f"[meet-node] listening on ws://{host}:{port}\n"
             f"[meet-node] token (copy to gateway): {token}\n[meet-node] approve with:\n"
             f"             eva meet node approve <name> ws://<host>:{port} {token}")
    try:
        asyncio.run(server.serve())
    except KeyboardInterrupt:
        pass
    except RuntimeError as exc:
        print(f"[meet-node] error: {exc}", file=sys.stderr)
        return CliResult("", 2)
    return CliResult("", 0)


def node_list(ctx: CliContext, args) -> CliResult:
    nodes = registry_for(ctx.services).list_all()
    if not nodes:
        return CliResult("no nodes registered", 0)
    lines = [f"{n['name']}\t{n['url']}\ttoken={str(n['token'])[:6]}…" for n in nodes]
    return CliResult("\n".join(lines), 0)


def node_approve(ctx: CliContext, args) -> CliResult:
    name, url, token = args.get("name"), args.get("url"), args.get("token")
    try:
        registry_for(ctx.services).add(name, url, token)
    except ValueError as exc:
        return CliResult(f"refusing: {exc}", 2)
    return CliResult(f"approved node {name!r} at {url}", 0)


def node_remove(ctx: CliContext, args) -> CliResult:
    name = args.get("name")
    ok = registry_for(ctx.services).remove(name)
    return CliResult(f"removed {name!r}" if ok else f"no such node: {name!r}", 0 if ok else 1)


def node_ping(ctx: CliContext, args) -> CliResult:
    """Ping a registered node (``status`` is an alias)."""
    name = args.get("name")
    entry = registry_for(ctx.services).get(name)
    if entry is None:
        print(f"no such node: {name!r}", file=sys.stderr)
        return CliResult("", 1)
    try:
        result = NodeClient(entry["url"], entry["token"]).ping()
    except Exception as exc:
        return CliResult(json.dumps({"ok": False, "error": str(exc)}), 1)
    return CliResult(json.dumps({"ok": True, "node": name, **result}), 0)


def node_group(ctx: CliContext, args) -> CliResult:
    """``eva meet node`` without a subcommand prints the available actions."""
    return CliResult("usage: eva meet node {run,list,approve,remove,status,ping}", 2)
