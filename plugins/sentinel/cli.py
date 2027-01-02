"""CLI handlers for ``eva sentinel status|emit|events|zones|rules|incidents|notifications|prune``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import SentinelError, SentinelStore, iso

ROOT_HELP = (
    "Usage: eva sentinel status [--json]\n"
    "       eva sentinel emit --source S --kind K --summary TEXT [--severity SEV] [--zone Z]\n"
    "                         [--details JSON] [--dedupe-key KEY] [--json]\n"
    "       eva sentinel events [--source S] [--kind K] [--zone Z] [--severity SEV]\n"
    "                          [--since TIME] [--limit N] [--json]\n"
    "       eva sentinel zones [--json]\n"
    "       eva sentinel rules [--json]\n"
    "       eva sentinel incidents [--status STATUS] [--json]\n"
    "       eva sentinel notifications [--status STATUS] [--channel C] [--json]\n"
    "       eva sentinel prune [--json]\n"
    "\n"
    "General, source-agnostic event/zone/rule/incident control plane. Local SQLite only."
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: SentinelError) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def register(plugin) -> None:
    @plugin.cli_command("sentinel", "Sentinel — events, zones, rules and incidents")
    def sentinel_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command("sentinel status", "Sentinel counts, rules and database",
                        arguments=(CliArgument("--json", "Machine-readable output", flag=True),))
    def sentinel_status(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        result = SentinelStore(ctx.services).status()
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(
            f"Sentinel: {result['events']} events ({result['events_24h']} in 24h) · "
            f"{result['open_incidents']} open incident(s) · {result['queued_notifications']} queued notification(s)\n"
            f"  zones {result['zones']} · rules {result['enabled_rules']}/{result['rules']} enabled · "
            f"retention {result['retention_days']}d · db {result['db']}")

    @plugin.cli_command(
        "sentinel emit", "Record an event and evaluate rules",
        arguments=(
            CliArgument("--source", "Event source (required)"),
            CliArgument("--kind", "Event kind (required)"),
            CliArgument("--summary", "One-line event summary (required)"),
            CliArgument("--severity", "debug|info|notice|warning|critical", default="info"),
            CliArgument("--zone", "Zone id"),
            CliArgument("--details", "Structured fields as JSON"),
            CliArgument("--at", "ISO-8601 or epoch seconds"),
            CliArgument("--dedupe-key", "Dedupe key"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def sentinel_emit(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        details: dict[str, Any] = {}
        if args.get("details"):
            try:
                details = json.loads(str(args["details"]))
            except ValueError:
                return CliResult("✗ --details must be valid JSON", 1)
            if not isinstance(details, dict):
                return CliResult("✗ --details must be a JSON object", 1)
        try:
            result = SentinelStore(ctx.services).emit(
                source=str(args.get("source") or ""), kind=str(args.get("kind") or ""),
                summary=str(args.get("summary") or ""), severity=str(args.get("severity") or "info"),
                zone=args.get("zone"), details=details, at=args.get("at"),
                dedupe_key=args.get("dedupe_key"))
        except SentinelError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        suffix = " (deduplicated)" if result.get("deduplicated") else ""
        extra = ""
        if result.get("rules_fired"):
            extra = f" · rules {', '.join(result['rules_fired'])}"
        if result.get("incident_ids"):
            extra += " · incidents " + ", ".join(f"#{i}" for i in result["incident_ids"])
        return CliResult(f"✓ event #{result['id']}{suffix}{extra}")

    @plugin.cli_command(
        "sentinel events", "List events",
        arguments=(
            CliArgument("--source", "Source filter"),
            CliArgument("--kind", "Kind filter (glob allowed)"),
            CliArgument("--zone", "Zone filter"),
            CliArgument("--severity", "Exact severity"),
            CliArgument("--min-severity", "Minimum severity"),
            CliArgument("--text", "Search summary/details"),
            CliArgument("--since", "Lower time bound"),
            CliArgument("--until", "Upper time bound"),
            CliArgument("--limit", "Max events", kind=int),
            CliArgument("--order", "newest|oldest", default="newest"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def sentinel_events(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            rows = SentinelStore(ctx.services).events(
                source=args.get("source"), kind=args.get("kind"), zone=args.get("zone"),
                severity=args.get("severity"), min_severity=args.get("min_severity"),
                text=args.get("text"), since=args.get("since"), until=args.get("until"),
                limit=int(args["limit"]) if args.get("limit") is not None else None,
                order=str(args.get("order") or "newest"))
        except SentinelError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json({"count": len(rows), "events": rows}))
        if not rows:
            return CliResult("No events.")
        lines = [f"{len(rows)} event(s):"]
        for row in rows:
            lines.append(f"  #{row['id']} {iso(row['at'])} [{row['severity']}] {row['source']} "
                         f"{row['kind']} {row['zone']}: {row['summary']}")
        return CliResult("\n".join(lines))

    @plugin.cli_command("sentinel zones", "List zones",
                        arguments=(CliArgument("--json", "Machine-readable output", flag=True),))
    def sentinel_zones(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        rows = SentinelStore(ctx.services).zone_list()
        if args.get("json"):
            return CliResult(_json({"count": len(rows), "zones": rows}))
        if not rows:
            return CliResult("No zones.")
        return CliResult("\n".join(f"  {z['id']} ({z['kind']}): {z['name']}" for z in rows))

    @plugin.cli_command("sentinel rules", "List rules",
                        arguments=(CliArgument("--json", "Machine-readable output", flag=True),))
    def sentinel_rules(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        rows = SentinelStore(ctx.services).rule_list()
        if args.get("json"):
            return CliResult(_json({"count": len(rows), "rules": rows}))
        if not rows:
            return CliResult("No rules.")
        return CliResult("\n".join(
            f"  {r['id']} {'on' if r['enabled'] else 'off'}: {r['name']}" for r in rows))

    @plugin.cli_command("sentinel incidents", "List incidents",
                        arguments=(CliArgument("--status", "open|acknowledged|resolved"),
                                   CliArgument("--limit", "Max incidents", kind=int),
                                   CliArgument("--json", "Machine-readable output", flag=True)))
    def sentinel_incidents(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            rows = SentinelStore(ctx.services).incident_list(
                status=args.get("status"),
                limit=int(args["limit"]) if args.get("limit") is not None else None)
        except SentinelError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json({"count": len(rows), "incidents": rows}))
        if not rows:
            return CliResult("No incidents.")
        return CliResult("\n".join(
            f"  #{i['id']} [{i['status']}] {i['severity']} {i['title']}" for i in rows))

    @plugin.cli_command("sentinel notifications", "List notifications",
                        arguments=(CliArgument("--status", "queued|acked|cancelled"),
                                   CliArgument("--channel", "Channel filter"),
                                   CliArgument("--limit", "Max items", kind=int),
                                   CliArgument("--json", "Machine-readable output", flag=True)))
    def sentinel_notifications(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        rows = SentinelStore(ctx.services).notification_list(
            status=args.get("status"), channel=args.get("channel"),
            limit=int(args["limit"]) if args.get("limit") is not None else 100)
        if args.get("json"):
            return CliResult(_json({"count": len(rows), "notifications": rows}))
        if not rows:
            return CliResult("No notifications.")
        return CliResult("\n".join(
            f"  #{n['id']} [{n['status']}] {n['channel']}→{n['recipient'] or '-'}: {n['subject']}" for n in rows))

    @plugin.cli_command("sentinel prune", "Delete expired events and acked notifications",
                        arguments=(CliArgument("--json", "Machine-readable output", flag=True),))
    def sentinel_prune(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        result = SentinelStore(ctx.services).prune()
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(
            f"✓ pruned {result['events_removed']} event(s) and "
            f"{result['notifications_removed']} notification(s) older than {result['retention_days']}d")
