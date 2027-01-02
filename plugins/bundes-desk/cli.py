"""CLI for ``eva bundes status|holidays|autobahn|warnings``."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import BundesStore, StoreError

ROOT_HELP = (
    "Usage: eva bundes status [--json]\n"
    "       eva bundes holidays <year> [--state CODE] [--json]\n"
    "       eva bundes autobahn <road> [roadworks|warnings|closures|webcams|charging]\n"
    "                               [--limit N] [--json]\n"
    "       eva bundes warnings [--state CODE] [--limit N] [--json]"
)

_SERVICES = ("roadworks", "warnings", "closures", "webcams", "charging")


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _limit(args: Mapping[str, Any]) -> int | None:
    return int(args["limit"]) if args.get("limit") is not None else None


def register(plugin) -> None:
    @plugin.cli_command("bundes", "Bundes Desk — German public data (holidays, Autobahn, DWD warnings)")
    def bundes_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "bundes status", "Verified sources, limits and notes",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def bundes_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = BundesStore(ctx.services).status()
        except StoreError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(
            "Bundes Desk: feiertage-api.de (live-verified) · Autobahn App API (live-verified) · "
            "DWD warnings (live-verified, JSONP) · "
            f"limits {result['limits']['max_limit']} items, years "
            f"{result['limits']['holiday_year_min']}-{result['limits']['holiday_year_max']}"
        )

    @plugin.cli_command(
        "bundes holidays", "German public holidays for a year",
        arguments=(
            CliArgument("year", "Calendar year (2020-2035)", kind=int),
            CliArgument("--state", "Two-letter state code (e.g. BE, BY, NW); omit for nationwide"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def bundes_holidays_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = BundesStore(ctx.services).holidays(args.get("year"), args.get("state"))
        except StoreError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        title = f"Holidays {result['year']} — {result['state']}" if result.get("state") else (
            f"Holidays {result['year']} — nationwide (NATIONAL)"
        )
        lines = [f"{title}: {result['count']} holiday(s)"]
        for row in result["holidays"]:
            note = f" ({row['note']})" if row.get("note") else ""
            lines.append(f"  {row['date']} {row['name']}{note}")
        if not result["holidays"]:
            lines.append("  no holidays returned")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "bundes autobahn", "Live Autobahn roadworks, warnings, closures, webcams or charging",
        arguments=(
            CliArgument("road", "Autobahn id (e.g. A1, A3, A99)"),
            CliArgument("service", "roadworks (default), warnings, closures, webcams or charging",
                        choices=_SERVICES, optional=True),
            CliArgument("--limit", "Max items (1-25)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def bundes_autobahn_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = BundesStore(ctx.services).autobahn(
                args.get("road"), str(args.get("service") or "roadworks"), _limit(args)
            )
        except StoreError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [f"Autobahn {result['road']} — {result['service']}: "
                 f"{result['count']} of {result['total']} item(s)"]
        for row in result["items"]:
            coords = ""
            if row.get("lat") is not None and row.get("lon") is not None:
                coords = f" [{row['lat']:.4f},{row['lon']:.4f}]"
            lines.append(
                f"  {(row.get('title') or row.get('id') or '—')} — "
                f"{(row.get('subtitle') or '')}{coords} "
                f"{'BLOCKED ' if row.get('is_blocked') else ''}".rstrip()
            )
        if not result["items"]:
            lines.append("  no entries reported")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "bundes warnings", "Current DWD weather warnings",
        arguments=(
            CliArgument("--state", "Two-letter state code (e.g. BE, BY, NW); omit for all of Germany"),
            CliArgument("--limit", "Max warnings (1-25)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def bundes_warnings_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = BundesStore(ctx.services).warnings(args.get("state"), _limit(args))
        except StoreError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        scope = f"state {result['state']}" if result.get("state") else "all states"
        lines = [f"DWD warnings — {scope}: {result['count']} of {result['matched']} matched "
                 f"(issued {result.get('issued') or '—'})"]
        for row in result["warnings"]:
            where = " ".join(part for part in (row.get("state_short"), row.get("region")) if part)
            lines.append(
                f"  [level {row.get('level') if row.get('level') is not None else '—'}] "
                f"{where} — {row.get('event') or '—'}: {row.get('headline') or ''}"
                f"{' (advance)' if row.get('advance') else ''}"
            )
        if not result["warnings"]:
            lines.append("  no warnings matched")
        return CliResult("\n".join(lines))
