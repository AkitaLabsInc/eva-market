"""CLI for ``eva city status|311|waste``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import CityError, CityStore

ROOT_HELP = (
    "Usage: eva city status [--json]\n"
    "       eva city requests --city nyc|vancouver|toronto [--query TEXT] [--days N]\n"
    "                          [--limit N] [--json]\n"
    "       eva city waste --city toronto|calgary [--query TEXT] [--limit N] [--json]\n"
    "\n"
    "  status    Registered cities, verified datasets, fields and caveats (no network)\n"
    "  requests  Recent 311 service requests (nyc and vancouver verified; toronto unavailable)\n"
    "  waste     Residential waste schedule (toronto area/calendar rows; calgary address/community)\n"
    "\n"
    "The 311 subcommand is spelled `requests` because the Eva SDK rejects all-digit CLI\n"
    "command words such as `311`.\n"
    "\n"
    "Toronto's collection calendar is published by area (e.g. Tuesday1), not by address;\n"
    "Calgary publishes collection weekdays and season windows, not per-date schedules.\n"
    "Public feeds can lag; results are informational, not official municipal advice.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def register(plugin) -> None:
    @plugin.cli_command("city", "Multi-city 311 requests and residential waste schedules")
    def city_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "city status",
        "Registered cities and verified 311/waste datasets",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def city_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = CityStore(ctx.services).status()
        except CityError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"city status failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"City services: verified {result['verified_at']} · "
            f"311: {', '.join(result['capabilities']['city_311'])} · "
            f"waste: {', '.join(result['capabilities']['city_waste'])}",
        ]
        for slug in result["capabilities"]["registered_cities"]:
            entry = result["cities"].get(slug) or {}
            s311 = entry.get("311") or {}
            waste = entry.get("waste") or {}
            lines.append(
                f"  {slug}: 311={s311.get('status', '?')} · waste={waste.get('status', '?')}"
            )
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "city requests",
        "Recent 311 service requests (NYC, Vancouver)",
        arguments=(
            CliArgument("--city", "City key: nyc, vancouver or toronto"),
            CliArgument("--query", "Optional free-text filter"),
            CliArgument("--days", "Look back N days (1-30, default 7)", kind=int),
            CliArgument("--limit", "Maximum records (1-25, default 15)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def city_311_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        city = args.get("city")
        if not city:
            return CliResult("✗ --city is required.", 1)
        try:
            result = CityStore(ctx.services).records_311(
                str(city),
                query=args.get("query"),
                days=int(args["days"]) if args.get("days") is not None else 7,
                limit=int(args["limit"]) if args.get("limit") is not None else 15,
            )
        except CityError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"city requests failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"{result['label']} 311: {result['count']} request(s) — "
            f"days={result['days']} · fetched {result['fetched_at']}"
        ]
        for record in result.get("records") or []:
            line = f"  {record.get('id') or '—'} · {record.get('type') or 'Unknown'}"
            if record.get("descriptor"):
                line += f" ({record['descriptor']})"
            if record.get("created"):
                line += f" · {record['created']}"
            if record.get("address"):
                line += f" — {record['address']}"
            lines.append(line)
        if not result.get("records"):
            lines.append("  No matching requests in the queried window.")
        if result.get("note"):
            lines.append("")
            lines.append(str(result["note"]))
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "city waste",
        "Residential waste collection schedule (Toronto, Calgary)",
        arguments=(
            CliArgument("--city", "City key: toronto or calgary"),
            CliArgument("--query", "Toronto area (e.g. Tuesday1) or Calgary address/community"),
            CliArgument("--limit", "Maximum rows (1-25, default 25)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def city_waste_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        city = args.get("city")
        if not city:
            return CliResult("✗ --city is required.", 1)
        try:
            result = CityStore(ctx.services).waste(
                str(city),
                query=args.get("query"),
                limit=int(args["limit"]) if args.get("limit") is not None else 25,
            )
        except CityError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"city waste failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"{result['label']} waste: {result['count']} row(s) — fetched {result['fetched_at']}"
        ]
        for row in result.get("records") or []:
            line = f"  {row.get('area') or row.get('address') or '—'}"
            if row.get("address") and row.get("area"):
                line = f"  {row['address']} [{row['area']}]"
            line += f" · {row.get('collection_type')}"
            if row.get("day"):
                line += f" · {row['day']}"
            if row.get("date"):
                line += f" · {row['date']}"
            if row.get("season"):
                line += f" · {row['season']}"
            lines.append(line)
        if not result.get("records"):
            lines.append("  No matching schedule rows.")
        if result.get("note"):
            lines.append("")
            lines.append(str(result["note"]))
        return CliResult("\n".join(lines))
