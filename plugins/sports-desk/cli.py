"""CLI for ``eva sports status|scores|standings|teams``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import (
    DEFAULT_STANDINGS_LIMIT,
    LEAGUES,
    VERIFIED_ON,
    SportsError,
    scoreboard,
    standings,
    status,
    teams,
)

ROOT_HELP = (
    "Usage: eva sports status [--json]\n"
    "       eva sports scores --league KEY [--date YYYY-MM-DD] [--json]\n"
    "       eva sports standings --league KEY [--limit N] [--json]\n"
    "       eva sports teams --league KEY [--json]\n"
    "\n"
    "Keyless sports scores, schedules, standings and teams for major leagues.\n"
    "League keys: " + ", ".join(LEAGUES) + "."
)

_STAT_PRIORITY = (
    "wins",
    "losses",
    "ties",
    "points",
    "winPercent",
    "winPctg",
    "gamesPlayed",
    "gamesBehind",
    "divisionRank",
    "leagueRank",
    "conferenceRank",
    "playoffSeed",
    "pointsFor",
    "pointsAgainst",
    "goalFor",
    "goalAgainst",
    "goalDifferential",
    "streak",
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _league_value(args: Mapping[str, Any]) -> str:
    value = args.get("league")
    if value is None or not str(value).strip():
        raise SportsError(
            f"--league is required. Supported leagues: {', '.join(LEAGUES)}.",
            reason="invalid_league",
        )
    return str(value)


def _stat_summary(stats: Mapping[str, Any], limit: int = 6) -> str:
    parts: list[str] = []
    for key in _STAT_PRIORITY:
        if key in stats and str(stats[key]) != "":
            parts.append(f"{key} {stats[key]}")
            if len(parts) >= limit:
                break
    if not parts:
        for key, value in list(stats.items())[:limit]:
            if str(value) != "":
                parts.append(f"{key} {value}")
    return ", ".join(parts)


def _format_scoreboard(result: Mapping[str, Any]) -> str:
    lines = [
        f"{result['label']} · {result['date']} · {result['count']} game(s) · {result['source']}"
    ]
    for game in result.get("games") or []:
        away = game.get("away") or {}
        home = game.get("home") or {}
        if away or home:
            away_score = away.get("score")
            home_score = home.get("score")
            away_label = away.get("abbr") or away.get("name") or "TBD"
            home_label = home.get("abbr") or home.get("name") or "TBD"
            away_value = "-" if away_score is None else str(away_score)
            home_value = "-" if home_score is None else str(home_score)
            line = f"  [{game.get('status')}] {away_label} {away_value} @ {home_label} {home_value}"
        else:
            line = f"  [{game.get('status')}] {game.get('name') or 'Event'}"
        if game.get("venue"):
            line += f" — {game['venue']}"
        line += f" ({game.get('date') or 'date TBD'}; {game.get('status_detail') or '—'})"
        lines.append(line)
    if result.get("note"):
        lines.append(f"Note: {result['note']}")
    return "\n".join(lines)


def _format_standings(result: Mapping[str, Any]) -> str:
    season = result.get("season") or "—"
    lines = [
        f"{result['label']} standings · season {season} · {result['count']} row(s) · {result['source']}"
    ]
    for group in result.get("groups") or []:
        header = group.get("name") or "Standings"
        if group.get("abbr"):
            header = f"{header} ({group['abbr']})"
        lines.append(f"  {header}")
        for index, row in enumerate(group.get("rows") or [], 1):
            team = row.get("team") or "—"
            abbr = row.get("abbr")
            label = f"{team} ({abbr})" if abbr else team
            summary = _stat_summary(row.get("stats") or {})
            lines.append(f"    {index}. {label}" + (f" — {summary}" if summary else ""))
    if result.get("note"):
        lines.append(f"Note: {result['note']}")
    return "\n".join(lines)


def _format_teams(result: Mapping[str, Any]) -> str:
    lines = [f"{result['label']} teams · {result['count']} · {result['source']}"]
    for team in result.get("teams") or []:
        abbr = team.get("abbr")
        name = team.get("name") or "—"
        lines.append(f"  {abbr + ' — ' if abbr else ''}{name}")
    if result.get("note"):
        lines.append(f"Note: {result['note']}")
    return "\n".join(lines)


def register(plugin) -> None:
    @plugin.cli_command("sports", "Sports Desk — scores, standings, teams and schedules")
    def sports_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "sports status",
        "Supported leagues, sources, timeout and verification notes",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def sports_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = status(ctx.services)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(
            f"Sports desk: leagues {','.join(result['supported_leagues'])} · "
            f"timeout {result['timeout_seconds']}s · sources ESPN primary; "
            f"MLB StatsAPI + NHL API fallbacks · verified {VERIFIED_ON}"
        )

    @plugin.cli_command(
        "sports scores",
        "Fetch scores or schedules for a league and optional date",
        arguments=(
            CliArgument("--league", "League key (nfl, nba, ...)"),
            CliArgument("--date", "UTC date YYYY-MM-DD (default today)"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def sports_scores_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = scoreboard(ctx.services, _league_value(args), args.get("date"))
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_scoreboard(result))

    @plugin.cli_command(
        "sports standings",
        "Fetch standings for a league",
        arguments=(
            CliArgument("--league", "League key (nfl, nba, ...)"),
            CliArgument("--limit", "Maximum rows (1-400)", kind=int, default=DEFAULT_STANDINGS_LIMIT),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def sports_standings_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            limit = args.get("limit")
            result = standings(
                ctx.services,
                _league_value(args),
                DEFAULT_STANDINGS_LIMIT if limit is None else limit,
            )
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_standings(result))

    @plugin.cli_command(
        "sports teams",
        "List teams for a league",
        arguments=(
            CliArgument("--league", "League key (nfl, nba, ...)"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def sports_teams_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = teams(ctx.services, _league_value(args))
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_teams(result))
