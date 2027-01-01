"""CLI handlers for ``eva seaway-bridges status|closures|lookup``."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliContext, CliResult

from .service import SeawayError, SeawayService

GROUP_CHOICES = (
    "all",
    "st-catharines-thorold",
    "port-colborne",
    "salaberry-beauharnois-suroit",
    "montreal-south-shore",
    "kahnawake",
    "sct",
    "pc",
    "sbs",
    "m",
    "k",
)

ROOT_HELP = (
    "Usage: eva seaway-bridges status [--group GROUP] [--refresh] [--json]\n"
    "       eva seaway-bridges closures [--group GROUP] [--refresh] [--json]\n"
    "       eva seaway-bridges lookup QUERY [--group GROUP] [--refresh] [--json]\n"
    "\n"
    "  status    Current status of the official St. Lawrence Seaway bridges\n"
    "  closures  Planned bridge-closure notices published on the pages\n"
    "  lookup    Find bridges by a name substring\n"
    "\n"
    "Groups: all | st-catharines-thorold | port-colborne | salaberry-beauharnois-suroit |\n"
    "        montreal-south-shore | kahnawake   (short aliases: sct, pc, sbs, m, k)\n"
    "The pages are HTML, cached for 45 s by default; --refresh fetches them now."
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False)


def _fmt(value: Any) -> str:
    if value is None:
        return "—"
    text = str(value)
    return text if text else "—"


def _bridge_line(bridge: Mapping[str, Any]) -> str:
    status = bridge.get("status") or "status not published"
    line = f"  {bridge.get('name')} — {status}"
    if bridge.get("next_arrival"):
        line += f" · next arrival {bridge['next_arrival']}"
    elif bridge.get("lift_forecast"):
        line += f" · {bridge['lift_forecast']}"
    if not bridge.get("status"):
        line += f" [state: {bridge.get('state')}]"
    return line


def _group_source_line(meta: Mapping[str, Any]) -> str:
    if not meta.get("ok", True):
        return f"  source: unavailable — {meta.get('error') or 'fetch failed'}"
    when = "STALE cache" if meta.get("stale") else "fetched"
    line = (
        f"  source: {meta.get('url')} — {when} {meta.get('fetched_at')}"
        f" · cache age {meta.get('cache_age_seconds')}s"
    )
    if meta.get("error"):
        line += f" · refresh failed: {meta['error']}"
    return line


def root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    return CliResult(ROOT_HELP, 0)


def status(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    try:
        result = SeawayService(ctx.services).status(
            group=str(args.get("group") or "all"), refresh=bool(args.get("refresh"))
        )
    except SeawayError as exc:
        return CliResult(f"Error: {exc}", 1)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return CliResult(f"Could not read bridge status ({type(exc).__name__}).", 1)

    if args.get("json"):
        return CliResult(_json(result), 0)

    counts = result["counts"]
    lines = [
        f"Seaway bridges — {result['bridge_count']} bridge(s) in {len(result['groups'])} group(s)"
        f" · available {counts['available']} · raising soon {counts['raising_soon']}"
        f" · unavailable {counts['unavailable']} · unknown {counts['unknown']}",
        f"planned closure notices: {result['closure_count']}"
        + ("" if result.get("complete") else " · INCOMPLETE (some groups could not be fetched)"),
    ]
    for gid, meta in result["groups"].items():
        lines.append("")
        lines.append(
            f"{meta['label']} [{gid}] — {meta.get('bridge_count', 0)} bridge(s)"
            f" · {meta.get('closure_count', 0)} closure(s)"
        )
        if not meta.get("ok", True):
            lines.append(f"  ERROR: {meta.get('error') or 'fetch failed'}")
            continue
        group_bridges = [b for b in result["bridges"] if b.get("group") == gid]
        for bridge in group_bridges:
            lines.append(_bridge_line(bridge))
        for closure in (c for c in result["closures"] if c.get("group") == gid):
            lines.append(f"  closure: {closure.get('text')}")
        lines.append(_group_source_line(meta))
    return CliResult("\n".join(lines), 0)


def closures(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    try:
        result = SeawayService(ctx.services).closures(
            group=str(args.get("group") or "all"), refresh=bool(args.get("refresh"))
        )
    except SeawayError as exc:
        return CliResult(f"Error: {exc}", 1)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return CliResult(f"Could not read bridge closures ({type(exc).__name__}).", 1)

    if args.get("json"):
        return CliResult(_json(result), 0)

    lines = [
        f"Planned bridge closures — {result['count']} notice(s) in "
        f"{len(result['groups'])} group(s)"
        + ("" if result.get("complete") else " · INCOMPLETE (some groups could not be fetched)")
    ]
    for gid, meta in result["groups"].items():
        lines.append("")
        lines.append(f"{meta['label']} [{gid}]")
        if not meta.get("ok", True):
            lines.append(f"  ERROR: {meta.get('error') or 'fetch failed'}")
            continue
        group_closures = [c for c in result["closures"] if c.get("group") == gid]
        if not group_closures:
            lines.append("  no planned closures posted")
        for closure in group_closures:
            lines.append(f"  • {closure.get('text') or 'closure notice'}")
            if closure.get("url"):
                lines.append(f"    {closure['url']}")
        lines.append(_group_source_line(meta))
    return CliResult("\n".join(lines), 0)


def lookup(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    try:
        result = SeawayService(ctx.services).lookup(
            query=str(args.get("query") or ""),
            group=str(args.get("group") or "all"),
            refresh=bool(args.get("refresh")),
        )
    except SeawayError as exc:
        return CliResult(f"Error: {exc}", 1)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return CliResult(f"Could not look up the bridge ({type(exc).__name__}).", 1)

    if args.get("json"):
        return CliResult(_json(result), 0)

    lines = [f"Bridge lookup '{result['query']}' — {result['count']} match(es)"]
    if not result["matches"]:
        lines.append("  No bridge name contains that substring.")
    for bridge in result["matches"]:
        lines.append(
            f"  {bridge['name']} — {bridge.get('group_label')} — "
            f"{bridge.get('status') or 'status not published'}"
        )
        lines.append(f"    group: {bridge.get('group')} · id: {bridge['id']}")
    for gid, meta in result["groups"].items():
        if not meta.get("ok", True):
            lines.append(f"  failed group {gid}: {meta.get('error') or 'fetch failed'}")
        elif meta.get("stale"):
            lines.append(f"  stale group {gid}: {meta.get('error') or 'refresh failed'}")
    return CliResult("\n".join(lines), 0)
