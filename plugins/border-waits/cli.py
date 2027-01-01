"""CLI handlers for ``eva border-waits crossings|waits|summary``."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliContext, CliResult

from .service import DEFAULT_LIMIT, BorderError, BorderService

ROOT_HELP = (
    "Usage: eva border-waits crossings [--direction into-us|into-canada|both] [--border canada|mexico|all]\n"
    "                                [--query TEXT] [--limit N] [--refresh] [--json]\n"
    "       eva border-waits waits DIRECTION CROSSING [--vehicle passenger|commercial|pedestrian]\n"
    "                                [--lane standard|nexus|fast|ready|all] [--refresh] [--json]\n"
    "       eva border-waits summary [--direction ...] [--border ...] [--vehicle ...]\n"
    "                                [--lane standard|nexus|fast|ready] [--top N] [--refresh] [--json]\n"
    "\n"
    "  crossings  List CBP ports (into-us) and CBSA customs offices (into-canada)\n"
    "  waits      Wait time for one named crossing, vehicle group and lane\n"
    "  summary    Counts, delay bands and worst crossings per direction"
)


def _fmt(value: Any) -> str:
    if value is None:
        return "—"
    text = str(value)
    return text if text else "—"


def _table(headers: list[str], rows: list[list[str]]) -> str:
    widths = [len(header) for header in headers]
    for row in rows:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))
    lines = ["  ".join(header.ljust(widths[i]) for i, header in enumerate(headers))]
    lines.append("  ".join("-" * width for width in widths))
    for row in rows:
        lines.append("  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)))
    return "\n".join(lines)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False)


def root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    return CliResult(ROOT_HELP, 0)


def crossings(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    try:
        result = BorderService(ctx.services).crossings(
            direction=str(args.get("direction") or "both"),
            border=str(args.get("border") or "all"),
            query=args.get("query"),
            limit=int(args.get("limit") or DEFAULT_LIMIT),
            refresh=bool(args.get("refresh")),
        )
    except BorderError as exc:
        return CliResult(f"Error: {exc}", 1)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return CliResult(f"Could not list border crossings ({type(exc).__name__}).", 1)

    if args.get("json"):
        return CliResult(_json(result), 0)

    rows = [
        [
            _fmt(item.get("direction")),
            _fmt(item.get("border")),
            _fmt(item.get("name")),
            _fmt(item.get("location")),
            _fmt(item.get("hours")),
            _fmt(item.get("port_status")),
            _fmt(item.get("updated_text")),
        ]
        for item in result["crossings"]
    ]
    body = (
        _table(["DIRECTION", "BORDER", "NAME", "LOCATION", "HOURS", "STATUS", "UPDATED"], rows)
        if rows
        else "No crossings matched."
    )
    lines = [body, "", f"{result['count']} shown of {result['total']} crossing(s)"]
    for name, meta in result["sources"].items():
        suffix = f" — stale cache used: {meta['error']}" if meta.get("error") else ""
        lines.append(f"source {name} [{meta['source']}]: fetched {meta['fetched_at']}{suffix}")
    return CliResult("\n".join(lines), 0)


def waits(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    try:
        result = BorderService(ctx.services).waits(
            direction=str(args.get("direction") or ""),
            crossing=str(args.get("crossing") or ""),
            vehicle=str(args.get("vehicle") or "passenger"),
            lane=str(args.get("lane") or "standard"),
            refresh=bool(args.get("refresh")),
        )
    except BorderError as exc:
        return CliResult(f"Error: {exc}", 1)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return CliResult(f"Could not read the border wait ({type(exc).__name__}).", 1)

    if args.get("json"):
        return CliResult(_json(result), 0)

    lanes = " · ".join(
        f"{lane['lane']}={lane['delay_text']}" for lane in result.get("lanes") or ()
    )
    lines = [
        f"{result['name']}",
        f"  direction: {result['direction']} ({result['source_label']})",
        f"  vehicle/lane: {result['vehicle']} / {result['lane']}",
        f"  status: {result['status']} (raw: {result['raw_status']})",
        f"  delay: {result['delay_text']}"
        + (f" ({result['delay_minutes']} min)" if result["delay_minutes"] is not None else ""),
    ]
    if result.get("lanes_open") is not None or result.get("maximum_lanes") is not None:
        lines.append(
            f"  lanes open: {_fmt(result.get('lanes_open'))} of {_fmt(result.get('maximum_lanes'))}"
        )
    if result.get("port_status"):
        lines.append(
            f"  port status: {result['port_status']}"
            + (f" · hours {result['hours']}" if result.get("hours") else "")
        )
    lines.append(
        f"  updated: {_fmt(result.get('updated_text'))}"
        + (f" ({result['updated_utc']})" if result.get("updated_utc") else "")
    )
    if result.get("location"):
        lines.append(f"  location: {result['location']}")
    lines.append(f"  lanes: {lanes or '—'}")
    if result.get("stale"):
        lines.append(f"  STALE cache used: {result.get('cache_error') or 'refresh failed'}")
    lines.append(f"  fetched: {result['fetched_at']}")
    return CliResult("\n".join(lines), 0)


def summary(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    try:
        result = BorderService(ctx.services).summary(
            direction=str(args.get("direction") or "both"),
            border=str(args.get("border") or "all"),
            vehicle=str(args.get("vehicle") or "passenger"),
            lane=str(args.get("lane") or "standard"),
            top=int(args.get("top") or 5),
            refresh=bool(args.get("refresh")),
        )
    except BorderError as exc:
        return CliResult(f"Error: {exc}", 1)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return CliResult(f"Could not build the border summary ({type(exc).__name__}).", 1)

    if args.get("json"):
        return CliResult(_json(result), 0)

    lines = [
        f"Border summary — {result['vehicle']} / {result['lane']} lane"
        f" (bands: 0 none · 1-{result['thresholds']['minor'] - 1} minor · "
        f"{result['thresholds']['minor']}-{result['thresholds']['moderate'] - 1} moderate · "
        f"{result['thresholds']['moderate']}-{result['thresholds']['major'] - 1} major · "
        f"{result['thresholds']['major']}+ severe)",
    ]
    for name, section in result["directions"].items():
        bands = section["bands"]
        lines += [
            "",
            f"{name} — {section['source_label']}",
            f"  crossings {section['crossings']} · with lane {section['with_lane']} · "
            f"reporting {section['reporting']}",
            f"  no delay {section['no_delay']} · delayed {section['delayed']} · "
            f"closed {section['closed']} · n/a {section['not_applicable']} · "
            f"no data {section['no_data']}",
            f"  bands: none {bands['no_delay']} · minor {bands['minor']} · "
            f"moderate {bands['moderate']} · major {bands['major']} · severe {bands['severe']}",
            f"  average {_fmt(section['average_delay_minutes'])} min · "
            f"max {_fmt(section['max_delay_minutes'])} min",
        ]
        if section["worst"]:
            lines.append("  worst:")
            for item in section["worst"]:
                lines.append(
                    f"    {item['delay_minutes']:>4} min  {item['name']} ({item['border']})"
                )
        for border_name, digest in (section.get("by_border") or {}).items():
            lines.append(
                f"  by border {border_name}: crossings {digest['crossings']} · "
                f"reporting {digest['reporting']} · avg {_fmt(digest['average_delay_minutes'])} · "
                f"max {_fmt(digest['max_delay_minutes'])}"
            )
        stale = f" · STALE: {section['cache_error']}" if section.get("stale") else ""
        lines.append(
            f"  updated {_fmt(section.get('updated_utc'))} · fetched "
            f"{section['fetched_at']}{stale}"
        )
    return CliResult("\n".join(lines), 0)
