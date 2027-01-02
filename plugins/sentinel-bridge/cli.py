"""CLI for ``eva bridge status|outbox|scan|drain|poll``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import BridgeError, BridgeStore, iso

ROOT_HELP = (
    "Usage: eva bridge status [--json]\n"
    "       eva bridge outbox [--status pending|delivered|failed|dry_run] [--limit N] [--json]\n"
    "       eva bridge scan [--max-pages N] [--json]\n"
    "       eva bridge drain [--limit N] [--json]\n"
    "       eva bridge poll [--max-pages N] [--drain-limit N] [--json]"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def register(plugin) -> None:
    @plugin.cli_command("bridge", "Sentinel Bridge — perception apps into Sentinel events")
    def bridge_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command("bridge status", "Bridge status, policy and counts",
                        arguments=(CliArgument("--json", "Machine-readable output", flag=True),))
    def bridge_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        result = BridgeStore(ctx.services).status()
        if args.get("json"):
            return CliResult(_json(result))
        outbox = " ".join(f"{k}={v}" for k, v in sorted(result["outbox"].items())) or "empty"
        return CliResult(f"Bridge: sources {','.join(result['enabled_sources']) or '—'} · outbox {outbox} · "
                         f"suppressed {result['suppressed']} · dry_run={result['dry_run']} · "
                         f"last_scan={result.get('last_scan') or '—'}")

    @plugin.cli_command(
        "bridge outbox", "List bridge outbox events",
        arguments=(CliArgument("--status", "pending|delivered|failed|dry_run"),
                   CliArgument("--limit", "Max rows", kind=int),
                   CliArgument("--json", "Machine-readable output", flag=True)),
    )
    def bridge_outbox_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        rows = BridgeStore(ctx.services).events(
            status=args.get("status"), limit=int(args["limit"]) if args.get("limit") is not None else 50)
        if args.get("json"):
            return CliResult(_json({"count": len(rows), "events": rows}))
        if not rows:
            return CliResult("Outbox is empty.")
        return CliResult("\n".join(
            f"  #{e['id']} [{e['status']}] {iso(e['created_at'])} {e['kind']} — {e['summary']}" for e in rows))

    @plugin.cli_command(
        "bridge scan", "Path B: scan perception stores for new rows",
        arguments=(CliArgument("--max-pages", "Max pages", kind=int),
                   CliArgument("--json", "Machine-readable output", flag=True)),
    )
    def bridge_scan_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = BridgeStore(ctx.services).scan(
                max_pages=int(args["max_pages"]) if args.get("max_pages") is not None else 25)
        except BridgeError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(f"✓ scanned {result['scanned']} row(s), pending {result['pending']}")

    @plugin.cli_command(
        "bridge drain", "Deliver pending events to Sentinel",
        arguments=(CliArgument("--limit", "Max events", kind=int),
                   CliArgument("--json", "Machine-readable output", flag=True)),
    )
    def bridge_drain_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = BridgeStore(ctx.services).drain(
                limit=int(args["limit"]) if args.get("limit") is not None else 100)
        except BridgeError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(f"✓ delivered {result['delivered']} · failed {result['failed']}")

    @plugin.cli_command(
        "bridge poll", "Path B runner: scan then drain",
        arguments=(CliArgument("--max-pages", "Max pages", kind=int),
                   CliArgument("--drain-limit", "Max events to deliver", kind=int),
                   CliArgument("--json", "Machine-readable output", flag=True)),
    )
    def bridge_poll_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        store = BridgeStore(ctx.services)
        try:
            scanned = store.scan(max_pages=int(args["max_pages"]) if args.get("max_pages") is not None else 25)
            drained = store.drain(limit=int(args["drain_limit"]) if args.get("drain_limit") is not None else 100)
        except BridgeError as exc:
            return _fail(exc)
        result = {"ok": True, "scanned": scanned["scanned"], "pending": drained["delivered"] + drained["failed"],
                  "delivered": drained["delivered"], "failed": drained["failed"]}
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(f"✓ scanned {result['scanned']} · delivered {result['delivered']} · failed {result['failed']}")
