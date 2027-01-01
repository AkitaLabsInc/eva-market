"""CLI handlers for ``eva traffic events|construction|conditions|alerts``."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliContext, CliResult

from .service import (
    DEFAULT_LIMIT,
    TrafficService,
    TrafficServiceError,
)
from .transport import FetchError

ROOT_HELP = (
    "Usage: eva traffic events [--highway TEXT] [--region NAME] [--kind KIND]\n"
    "                           [--query TEXT] [--limit N] [--offset N] [--refresh] [--json]\n"
    "       eva traffic construction [--kind KIND] [--highway TEXT] [--region NAME]\n"
    "                           [--query TEXT] [--limit N] [--offset N] [--refresh] [--json]\n"
    "       eva traffic conditions [--highway TEXT] [--region NAME] [--condition TEXT]\n"
    "                           [--query TEXT] [--limit N] [--offset N] [--refresh] [--json]\n"
    "       eva traffic alerts [--region NAME] [--high-importance] [--query TEXT]\n"
    "                           [--limit N] [--offset N] [--refresh] [--json]\n"
    "\n"
    "  events        Active Ontario 511 incidents and incident closures\n"
    "  construction  Roadwork notices (kind: roadwork, projects or all)\n"
    "  conditions    Road and visibility conditions by highway\n"
    "  alerts        Site-wide alerts and the emergency banner\n"
    "\n"
    "Source: Ontario 511 (https://511on.ca) — Open Government Licence - Ontario.\n"
)


def _fmt(value: Any) -> str:
    if value is None:
        return "—"
    text = str(value)
    return text if text else "—"


def _clip(value: Any, limit: int = 70) -> str:
    if value is None:
        return "—"
    text = " ".join(str(value).split())
    if not text:
        return "—"
    return text if len(text) <= limit else text[: limit - 1] + "…"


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


def _feed_note(result: Mapping[str, Any]) -> str:
    feed = result.get("feed") or {}
    text = (
        f"feed {feed.get('record_count', '?')} record(s) from "
        f"{feed.get('source', '?')}"
    )
    if feed.get("fetched_at"):
        text += f", fetched {feed['fetched_at']}"
    if feed.get("stale"):
        text += f" — STALE cache used: {feed.get('cache_error') or 'refresh failed'}"
    elif feed.get("notice"):
        text += f" — note: {feed['notice']}"
    return text


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"Error: {exc}", 1)


def root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    return CliResult(ROOT_HELP, 0)


def events(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    try:
        result = TrafficService(ctx.services).events(
            highway=args.get("highway"),
            region=args.get("region"),
            kind=args.get("kind") or "all",
            query=args.get("query"),
            limit=int(args.get("limit") or DEFAULT_LIMIT),
            offset=int(args.get("offset") or 0),
            refresh=bool(args.get("refresh")),
        )
    except (TrafficServiceError, FetchError, ValueError) as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return CliResult(f"Could not read Ontario 511 incidents ({type(exc).__name__}).", 1)

    if args.get("json"):
        return CliResult(_json(result), 0)

    rows = [
        [
            _fmt(event.get("id")),
            _fmt(event.get("kind")),
            _fmt(event.get("roadway")),
            _fmt(event.get("direction")),
            _fmt(event.get("region")),
            _fmt(event.get("last_updated")),
            _clip(event.get("description")),
        ]
        for event in result["events"]
    ]
    body = (
        _table(["ID", "KIND", "ROADWAY", "DIRECTION", "REGION", "UPDATED", "DESCRIPTION"], rows)
        if rows
        else "No incidents or closures matched."
    )
    lines = [
        body,
        "",
        f"{result['count']} shown of {result['total']} matching event(s).",
        _feed_note(result),
        result["attribution"],
    ]
    return CliResult("\n".join(lines), 0)


def construction(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    try:
        result = TrafficService(ctx.services).construction(
            kind=args.get("kind") or "roadwork",
            highway=args.get("highway"),
            region=args.get("region"),
            query=args.get("query"),
            limit=int(args.get("limit") or DEFAULT_LIMIT),
            offset=int(args.get("offset") or 0),
            refresh=bool(args.get("refresh")),
        )
    except (TrafficServiceError, FetchError, ValueError) as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return CliResult(f"Could not read Ontario 511 construction ({type(exc).__name__}).", 1)

    if args.get("json"):
        return CliResult(_json(result), 0)

    rows = [
        [
            _fmt(record.get("id")),
            _fmt(record.get("kind")),
            _fmt(record.get("type")),
            _fmt(record.get("roadway")),
            _fmt(record.get("region")),
            _fmt(record.get("last_updated")),
            _clip(record.get("description")),
        ]
        for record in result["construction"]
    ]
    body = (
        _table(["ID", "KIND", "TYPE", "ROADWAY", "REGION", "UPDATED", "DESCRIPTION"], rows)
        if rows
        else "No roadwork or construction projects matched."
    )
    lines = [
        body,
        "",
        f"{result['count']} shown of {result['total']} matching record(s).",
        _feed_note(result),
        result["attribution"],
    ]
    return CliResult("\n".join(lines), 0)


def conditions(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    try:
        result = TrafficService(ctx.services).conditions(
            highway=args.get("highway"),
            region=args.get("region"),
            condition=args.get("condition"),
            query=args.get("query"),
            limit=int(args.get("limit") or DEFAULT_LIMIT),
            offset=int(args.get("offset") or 0),
            refresh=bool(args.get("refresh")),
        )
    except (TrafficServiceError, FetchError, ValueError) as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return CliResult(
            f"Could not read Ontario 511 road conditions ({type(exc).__name__}).", 1
        )

    if args.get("json"):
        return CliResult(_json(result), 0)

    rows = [
        [
            _fmt(row.get("roadway")),
            _fmt(row.get("region")),
            _fmt(row.get("condition")),
            _fmt("; ".join(row.get("secondary_conditions") or ()) or None),
            _fmt(row.get("visibility")),
            _fmt(row.get("drifting")),
            "yes" if row.get("stale") else "no",
            _fmt(row.get("last_updated")),
            _clip(row.get("description")),
        ]
        for row in result["conditions"]
    ]
    body = (
        _table(
            ["HIGHWAY", "REGION", "CONDITION", "ALSO", "VIS", "DRIFT", "STALE", "UPDATED", "DESCRIPTION"],
            rows,
        )
        if rows
        else "No road conditions matched."
    )
    lines = [
        body,
        "",
        f"{result['count']} shown of {result['total']} matching row(s).",
        _feed_note(result),
        result["attribution"],
    ]
    return CliResult("\n".join(lines), 0)


def alerts(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    try:
        result = TrafficService(ctx.services).alerts(
            region=args.get("region"),
            high_importance_only=bool(args.get("high_importance")),
            query=args.get("query"),
            limit=int(args.get("limit") or DEFAULT_LIMIT),
            offset=int(args.get("offset") or 0),
            refresh=bool(args.get("refresh")),
        )
    except (TrafficServiceError, FetchError, ValueError) as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return CliResult(f"Could not read Ontario 511 alerts ({type(exc).__name__}).", 1)

    if args.get("json"):
        return CliResult(_json(result), 0)

    emergency = result.get("emergency") or {}
    lines: list[str] = []
    if emergency.get("active"):
        lines.append(f"EMERGENCY: {_fmt(emergency.get('content'))}")
        lines.append("")
    rows = [
        [
            _fmt(alert.get("id")),
            "yes" if alert.get("high_importance") else "no",
            _fmt(", ".join(alert.get("regions") or ()) or None),
            _clip(alert.get("message"), 100),
        ]
        for alert in result["alerts"]
    ]
    body = (
        _table(["ID", "IMPORTANT", "REGIONS", "MESSAGE"], rows)
        if rows
        else "No alerts at this time."
    )
    lines.extend(
        [
            body,
            "",
            f"{result['count']} shown of {result['total']} alert(s).",
            _feed_note(result),
            result["attribution"],
        ]
    )
    return CliResult("\n".join(lines), 0)
