"""CLI for ``eva wrc status|schedule|standings|rally``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import (
    DEFAULT_RALLY_LIMIT,
    DEFAULT_STANDINGS_LIMIT,
    KINDS,
    MAX_RALLY_RESULTS,
    MAX_STANDINGS_LIMIT,
    WrcError,
    WrcStore,
)

ROOT_HELP = (
    "Usage: eva wrc status [--json]\n"
    "       eva wrc schedule [--season YEAR] [--json]\n"
    "       eva wrc standings [--kind drivers|co-drivers|manufacturers]\n"
    "                         [--season YEAR] [--limit N] [--json]\n"
    "       eva wrc rally [--event-id N | --name TEXT] [--season YEAR]\n"
    "                     [--limit N] [--json]\n"
    "\n"
    "  status      Sources, coverage, limits and caveats (no network)\n"
    "  schedule    Season calendar from /seasons.json + /season-detail.json?seasonId=\n"
    "  standings   WRC1 drivers, co-drivers or manufacturers standings\n"
    "  rally       Rally details and classification by event id, name or latest completed\n"
    "\n"
    "Keyless WRC Live Integration widget API (p-p.redbull.com); unofficial endpoints\n"
    "may change. Results are post-stage/final (no live stage timing) and can be\n"
    "provisional during a rally. News is omitted (www.wrc.com returned HTTP 403 on\n"
    "2027-01-02; api.wrc.com is dead).\n"
)

KIND_CHOICES = KINDS


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _unexpected(what: str, exc: BaseException) -> CliResult:
    return CliResult(f"✗ unexpected {what} error ({type(exc).__name__}): {exc}", 1)


def _rally_line(rally: Mapping[str, Any]) -> str:
    label = f"R{rally['round']}" if rally.get("round") is not None else "R?"
    dates = " → ".join(part for part in (rally.get("date_start"), rally.get("date_end")) if part)
    parts = [label, f"#{rally.get('id')} {rally.get('name') or 'Unknown rally'}"]
    if rally.get("country"):
        parts.append(str(rally["country"]))
    if rally.get("location"):
        parts.append(str(rally["location"]))
    if dates:
        parts.append(dates)
    return "  " + " · ".join(parts) + f" [{rally.get('status') or 'unknown'}]"


def _standing_line(row: Mapping[str, Any]) -> str:
    line = f"  {row.get('position')}. {row.get('name')}"
    extras: list[str] = []
    if row.get("points") is not None:
        extras.append(f"{row['points']} pts")
    if row.get("team"):
        extras.append(str(row["team"]))
    if row.get("manufacturer"):
        extras.append(str(row["manufacturer"]))
    if row.get("country"):
        extras.append(str(row["country"]))
    if extras:
        line += f" — {' · '.join(extras)}"
    return line


def _result_line(row: Mapping[str, Any]) -> str:
    crew = row.get("driver") or "Unknown driver"
    if row.get("co_driver"):
        crew += f" / {row['co_driver']}"
    line = f"  P{row.get('position')}  {crew}"
    extras: list[str] = []
    if row.get("car"):
        extras.append(str(row["car"]))
    if row.get("team"):
        extras.append(str(row["team"]))
    if row.get("class"):
        extras.append(str(row["class"]))
    if row.get("time"):
        extras.append(str(row["time"]))
    if row.get("gap"):
        extras.append(str(row["gap"]))
    if extras:
        line += f" — {' · '.join(extras)}"
    return line


def register(plugin) -> None:
    @plugin.cli_command("wrc", "World Rally Championship calendar, standings and results")
    def wrc_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "wrc status",
        "WRC API sources, coverage, limits and caveats",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def wrc_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = WrcStore(ctx.services).status()
        except WrcError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("status", exc)
        if args.get("json"):
            return CliResult(_json(result))
        coverage = result["coverage"]
        lines = [
            f"WRC Desk {result['version']} — {result['source']} · verified {result['verified_at']}",
            f"  base: {result['base_url']}",
            f"  coverage: WRC seasons {coverage['wrc_seasons_verified']} "
            f"({coverage['seasons_listed']} listed; latest {coverage['latest_verified_season']}, "
            f"{coverage['latest_verified_rounds']} rounds) · current year {coverage['current_year']}",
            f"  kinds: {', '.join(result['kinds'])} · standings max {result['limits']['standings_max']} · "
            f"rally results max {result['limits']['rally_results_max']}",
            f"  timeout: {result['timeout_seconds']:.0f}s",
            f"  dead: api.wrc.com — {result['dead_endpoints']['api_wrc_com']}",
            f"  omitted: wrc_news — {result['omitted_tools']['wrc_news']}",
            "  caveats:",
        ]
        for caveat in result["caveats"]:
            lines.append(f"    - {caveat}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "wrc schedule",
        "WRC season calendar by year",
        arguments=(
            CliArgument("--season", "Season year (e.g. 2027)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def wrc_schedule_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        season = int(args["season"]) if args.get("season") is not None else None
        try:
            result = WrcStore(ctx.services).schedule(season=season)
        except WrcError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("schedule", exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"WRC {result['season']} {result['name']}: {result['count']} rally(ies) — "
            f"fetched {result['fetched_at']}"
        ]
        for rally in result.get("rallies") or []:
            lines.append(_rally_line(rally))
        if not result.get("rallies"):
            lines.append("  No rallies listed.")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "wrc standings",
        "WRC championship standings",
        arguments=(
            CliArgument(
                "--kind",
                "Championship: drivers, co-drivers or manufacturers",
                choices=KIND_CHOICES,
                default="drivers",
            ),
            CliArgument("--season", "Season year (e.g. 2026)", kind=int),
            CliArgument(
                "--limit",
                f"Number of entries (1-{MAX_STANDINGS_LIMIT}, default {DEFAULT_STANDINGS_LIMIT})",
                kind=int,
                default=DEFAULT_STANDINGS_LIMIT,
            ),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def wrc_standings_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        kind = args.get("kind") or "drivers"
        season = int(args["season"]) if args.get("season") is not None else None
        limit = int(args["limit"]) if args.get("limit") is not None else DEFAULT_STANDINGS_LIMIT
        try:
            result = WrcStore(ctx.services).standings(season=season, kind=kind, limit=limit)
        except WrcError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("standings", exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"WRC {result['season']} {result['kind']} standings "
            f"({result['championship'].get('name') or 'championship'}): "
            f"{result['count']} of {result['total']} — fetched {result['fetched_at']}"
        ]
        for row in result.get("standings") or []:
            lines.append(_standing_line(row))
        if not result.get("standings"):
            lines.append("  No standings published yet.")
        if result.get("note"):
            lines.append(f"  Note: {result['note']}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "wrc rally",
        "WRC rally details and classification",
        arguments=(
            CliArgument("--event-id", "WRC event id from the calendar", kind=int),
            CliArgument("--name", "Rally name or substring (e.g. Monte-Carlo, Sardegna)"),
            CliArgument("--season", "Season year to search", kind=int),
            CliArgument(
                "--limit",
                f"Max classification rows (1-{MAX_RALLY_RESULTS}, default {DEFAULT_RALLY_LIMIT})",
                kind=int,
                default=DEFAULT_RALLY_LIMIT,
            ),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def wrc_rally_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        event_id = int(args["event_id"]) if args.get("event_id") is not None else None
        name = args.get("name")
        season = int(args["season"]) if args.get("season") is not None else None
        limit = int(args["limit"]) if args.get("limit") is not None else DEFAULT_RALLY_LIMIT
        try:
            result = WrcStore(ctx.services).rally(
                event_id=event_id, name=name, season=season, limit=limit
            )
        except WrcError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("rally", exc)
        if args.get("json"):
            return CliResult(_json(result))
        header_parts = []
        if result.get("round") is not None:
            header_parts.append(f"R{result['round']}")
        header_parts.append(result["name"])
        if result.get("country"):
            header_parts.append(str(result["country"]))
        if result.get("location"):
            header_parts.append(str(result["location"]))
        dates = " → ".join(
            part for part in (result.get("date_start"), result.get("date_end")) if part
        )
        lines = [
            f"WRC {result['season']} {' · '.join(header_parts)}"
            + (f" · {dates}" if dates else "")
            + f" — {result['status']} · fetched {result['fetched_at']}"
        ]
        for row in result.get("results") or []:
            lines.append(_result_line(row))
        if not result.get("results"):
            lines.append("  No results published yet.")
        lines.append(
            f"  Showing {result['count']} of {result['total']} classified crew(s)"
        )
        if result.get("note"):
            lines.append(f"  Note: {result['note']}")
        return CliResult("\n".join(lines))
