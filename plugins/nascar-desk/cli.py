"""CLI for ``eva nascar status|schedule|race|standings``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import (
    DEFAULT_STANDINGS_LIMIT,
    MAX_LIMIT,
    NascarError,
    NascarStore,
)

ROOT_HELP = (
    "Usage: eva nascar status [--json]\n"
    "       eva nascar schedule [--series cup|xfinity|trucks] [--season YEAR] [--json]\n"
    "       eva nascar race [--series cup|xfinity|trucks] [--race-id N | --latest]\n"
    "                       [--season YEAR] [--limit N] [--json]\n"
    "       eva nascar standings [--series cup|xfinity|trucks] [--season YEAR]\n"
    "                            [--limit N] [--json]\n"
    "\n"
    "  status      Sources, series ids (cup=1, xfinity=2, trucks=3), limits and caveats (no network)\n"
    "  schedule    Season schedule from cf.nascar.com/cacher/{season}/{series_id}/race_list_basic.json\n"
    "  race        Race results from the weekend-feed.json for a race_id or the latest completed race\n"
    "  standings   Driver points standings (points-feed.json, final file fallback); 1-100 rows\n"
    "\n"
    "Keyless, unofficial public cacher JSON on cf.nascar.com; endpoints may change and\n"
    "results can be provisional until NASCAR marks inspection complete. No live timing.\n"
    "News is omitted (www.nascar.com/feed returned HTTP 403 on 2027-01-02).\n"
)

SERIES_CHOICES = ("cup", "xfinity", "trucks")


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _unexpected(what: str, exc: BaseException) -> CliResult:
    return CliResult(f"✗ unexpected {what} error ({type(exc).__name__}): {exc}", 1)


def _num(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, int):
        return f"{value:,}"
    return f"{value:g}"


def _race_line(race: Mapping[str, Any]) -> str:
    parts = [str(race.get("date_scheduled") or "date TBD"), f"#{race.get('race_id')} {race.get('name') or 'Unknown race'}"]
    if race.get("track"):
        parts.append(str(race["track"]))
    line = "  " + " · ".join(parts)
    extras: list[str] = []
    if race.get("tv"):
        extras.append(f"TV {race['tv']}")
    if race.get("radio"):
        extras.append(f"radio {race['radio']}")
    if race.get("laps") is not None:
        extras.append(f"{race['laps']} laps")
    if race.get("distance") is not None:
        extras.append(f"{_num(race['distance'])} mi")
    extras.append(str(race.get("status") or "unknown"))
    return f"{line} [{', '.join(extras)}]"


def _result_line(row: Mapping[str, Any]) -> str:
    number = f"#{row['number']} " if row.get("number") else ""
    line = f"  P{row.get('finish')}  {number}{row.get('driver')}"
    extras: list[str] = []
    if row.get("team"):
        extras.append(str(row["team"]))
    if row.get("manufacturer"):
        extras.append(str(row["manufacturer"]))
    if row.get("start") is not None:
        extras.append(f"start P{row['start']}")
    if row.get("laps_led") is not None:
        extras.append(f"{row['laps_led']} led")
    if row.get("status"):
        extras.append(str(row["status"]))
    if row.get("points") is not None:
        extras.append(f"{row['points']} pts")
    if extras:
        line += f" — {' · '.join(extras)}"
    return line


def _standing_line(row: Mapping[str, Any]) -> str:
    line = f"  {row.get('position')}. {row.get('driver')}"
    extras: list[str] = []
    if row.get("points") is not None:
        extras.append(f"{_num(row['points'])} pts")
    if row.get("behind_leader") is not None:
        extras.append(f"behind {_num(row['behind_leader'])}")
    if row.get("wins") is not None:
        extras.append(f"{row['wins']} wins")
    if row.get("top_5") is not None:
        extras.append(f"{row['top_5']} top-5")
    if row.get("top_10") is not None:
        extras.append(f"{row['top_10']} top-10")
    if row.get("playoff_rank") is not None and row.get("playoff_rank"):
        extras.append(f"playoff rank {row['playoff_rank']}")
    if extras:
        line += f" — {' · '.join(extras)}"
    return line


def register(plugin) -> None:
    @plugin.cli_command("nascar", "NASCAR schedules, results and standings (cf.nascar.com cacher JSON)")
    def nascar_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "nascar status",
        "NASCAR cacher sources, series ids, limits and caveats",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def nascar_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = NascarStore(ctx.services).status()
        except NascarError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("status", exc)
        if args.get("json"):
            return CliResult(_json(result))
        series = ", ".join(
            f"{s['key']}={s['series_id']} ({s['label']})" for s in result["series"]
        )
        lines = [
            f"NASCAR Desk {result['version']} — {result['source']} · verified {result['verified_at']}",
            f"  series: {series}",
            f"  schedule: {result['endpoints']['schedule']}",
            f"  race results: {result['endpoints']['race_results']}",
            f"  standings: {result['endpoints']['standings']} "
            f"(fallback {result['endpoints']['standings_final']})",
            f"  default season: {result['default_season']} · timeout {result['timeout_seconds']:.0f}s · "
            f"standings default {result['limits']['standings_default']}, max {result['limits']['max_limit']}",
            f"  omitted: nascar_news — {result['omitted_tools']['nascar_news']}",
            "  caveats:",
        ]
        for caveat in result["caveats"]:
            lines.append(f"    - {caveat}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "nascar schedule",
        "NASCAR season schedule by series",
        arguments=(
            CliArgument("--series", "Series: cup, xfinity or trucks", choices=SERIES_CHOICES, default="cup"),
            CliArgument("--season", "Season year (e.g. 2027)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def nascar_schedule_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        series = args.get("series") or "cup"
        season = int(args["season"]) if args.get("season") is not None else None
        try:
            result = NascarStore(ctx.services).schedule(series=series, season=season)
        except NascarError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("schedule", exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"NASCAR {result['series_label']} {result['season']}: {result['count']} race(s) — "
            f"fetched {result['fetched_at']}"
        ]
        for race in result.get("races") or []:
            lines.append(_race_line(race))
        if not result.get("races"):
            lines.append("  No races listed.")
        if result.get("note"):
            lines.append(f"  Note: {result['note']}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "nascar race",
        "NASCAR race results by race_id or latest completed race",
        arguments=(
            CliArgument("--series", "Series: cup, xfinity or trucks", choices=SERIES_CHOICES, default="cup"),
            CliArgument("--race-id", "NASCAR race_id from the schedule", kind=int),
            CliArgument("--latest", "Use the latest completed race", flag=True),
            CliArgument("--season", "Season year", kind=int),
            CliArgument("--limit", f"Max result rows (1-{MAX_LIMIT})", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def nascar_race_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        series = args.get("series") or "cup"
        race_id = int(args["race_id"]) if args.get("race_id") is not None else None
        season = int(args["season"]) if args.get("season") is not None else None
        limit = int(args["limit"]) if args.get("limit") is not None else None
        try:
            result = NascarStore(ctx.services).race(
                series=series,
                race_id=race_id,
                latest=bool(args.get("latest")),
                season=season,
                limit=limit,
            )
        except NascarError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("race", exc)
        if args.get("json"):
            return CliResult(_json(result))
        header = [f"#{result['race_id']} {result['name']}"]
        if result.get("track"):
            header.append(str(result["track"]))
        if result.get("date_scheduled"):
            header.append(str(result["date_scheduled"]))
        header.append(f"{result['season']} {result['series_label']}")
        lines = ["NASCAR " + " · ".join(header) + f" — {result['status']}"]
        for row in result.get("results") or []:
            lines.append(_result_line(row))
        if not result.get("results"):
            lines.append("  No results published yet.")
        if result.get("winner"):
            lines.append(f"  Winner: {result['winner']}")
        lines.append(
            f"  Showing {result['count']} of {result['total']} result(s) · fetched {result['fetched_at']}"
        )
        if result.get("note"):
            lines.append(f"  Note: {result['note']}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "nascar standings",
        "NASCAR driver points standings by series and season",
        arguments=(
            CliArgument("--series", "Series: cup, xfinity or trucks", choices=SERIES_CHOICES, default="cup"),
            CliArgument("--season", "Season year (e.g. 2026)", kind=int),
            CliArgument(
                "--limit",
                f"Number of drivers (1-{MAX_LIMIT}, default {DEFAULT_STANDINGS_LIMIT})",
                kind=int,
                default=DEFAULT_STANDINGS_LIMIT,
            ),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def nascar_standings_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        series = args.get("series") or "cup"
        season = int(args["season"]) if args.get("season") is not None else None
        limit = int(args["limit"]) if args.get("limit") is not None else DEFAULT_STANDINGS_LIMIT
        try:
            result = NascarStore(ctx.services).standings(
                series=series, season=season, limit=limit
            )
        except NascarError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("standings", exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"NASCAR {result['series_label']} {result['season']} driver standings: "
            f"{result['count']} of {result['total']} driver(s) — fetched {result['fetched_at']}"
        ]
        for row in result.get("standings") or []:
            lines.append(_standing_line(row))
        if not result.get("standings"):
            lines.append("  No standings published yet.")
        if result.get("note"):
            lines.append(f"  Note: {result['note']}")
        return CliResult("\n".join(lines))
