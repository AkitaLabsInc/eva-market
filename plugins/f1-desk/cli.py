"""CLI for ``eva f1 status|schedule|standings|race|drivers|sessions|live``."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import (
    F1Error,
    drivers,
    race,
    schedule,
    session_data,
    sessions,
    standings,
    status,
)

ROOT_HELP = (
    "Usage: eva f1 status [--json]\n"
    "       eva f1 schedule [--season N] [--json]\n"
    "       eva f1 standings [--season N] [--kind drivers|constructors] [--json]\n"
    "       eva f1 race <round> [--season N] [--json]\n"
    "       eva f1 drivers [--season N] [--json]\n"
    "       eva f1 sessions [--year N] [--meeting-key N] [--limit N] [--json]\n"
    "       eva f1 live [--session-key KEY] [--meeting-key N] [--json]\n"
    "\n"
    "Formula 1 data: Jolpica F1 (schedule, results, qualifying, standings) and\n"
    "OpenF1 (sessions, drivers, positions, laps, race control, weather). Keyless;\n"
    "OpenF1 live sessions (in progress or ended <30 min ago) need a paid OpenF1\n"
    "subscription. Third-party data, not official FIA timing."
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _unexpected(what: str, exc: Exception) -> CliResult:
    return CliResult(f"✗ unexpected {what} error ({type(exc).__name__}): {exc}", 1)


def register(plugin) -> None:
    @plugin.cli_command("f1", "Formula 1 schedule, results, standings and OpenF1 session data")
    def f1_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "f1 status",
        "Show F1 desk sources, rate limits and timing caveats",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def f1_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = status(ctx.services)
        except F1Error as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("status", exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(
            f"F1 desk: keyless · current season {result['current_season']} · "
            f"timeout {result['timeout_seconds']}s · Jolpica 4 req/s burst, "
            "500 req/hour · OpenF1 free 3 req/s, 30 req/min · OpenF1 live data "
            "needs a paid subscription · third-party data, not official FIA timing"
        )

    @plugin.cli_command(
        "f1 schedule",
        "Fetch a Formula 1 season schedule",
        arguments=(
            CliArgument("--season", "Season year (default current year)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def f1_schedule_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = schedule(
                ctx.services,
                season=int(args["season"]) if args.get("season") is not None else None,
            )
        except F1Error as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("schedule", exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [f"F1 {result['season']} schedule: {result['count']} race(s)"]
        for item in result["races"]:
            when = " ".join(part for part in (item.get("date"), item.get("time")) if part)
            place = ", ".join(
                part
                for part in (item.get("circuit"), item.get("locality"), item.get("country"))
                if part
            )
            sprint = " [Sprint]" if item.get("has_sprint") else ""
            lines.append(
                f"  R{item.get('round')}: {when or 'TBC'} — {item['name']}"
                f"{sprint}" + (f" ({place})" if place else "")
            )
        if not result["races"]:
            lines.append(str(result.get("note") or "No races listed."))
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "f1 standings",
        "Fetch F1 driver or constructor standings",
        arguments=(
            CliArgument("--season", "Season year (default current year)", kind=int),
            CliArgument(
                "--kind",
                "drivers or constructors (default drivers)",
                choices=("drivers", "constructors"),
            ),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def f1_standings_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = standings(
                ctx.services,
                season=int(args["season"]) if args.get("season") is not None else None,
                kind=args.get("kind") or "drivers",
            )
        except F1Error as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("standings", exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"F1 {result['season']} {result['kind']} standings"
            + (f" after round {result['round']}" if result.get("round") else "")
            + f": {result['count']} row(s)"
        ]
        for row in result["standings"]:
            line = f"  P{row.get('position')}. {row['name']}"
            if row.get("code"):
                line += f" ({row['code']})"
            if row.get("team"):
                line += f" — {row['team']}"
            line += f" — {row.get('points')} pts"
            if row.get("wins") is not None:
                line += f", {row['wins']} win(s)"
            lines.append(line)
        if not result["standings"]:
            lines.append(str(result.get("note") or "No standings published."))
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "f1 race",
        "Fetch F1 race results and qualifying",
        arguments=(
            CliArgument("round", "Round number (1-30)", kind=int),
            CliArgument("--season", "Season year (default current year)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def f1_race_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = race(
                ctx.services,
                season=int(args["season"]) if args.get("season") is not None else None,
                round_no=args.get("round"),
            )
        except F1Error as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("race", exc)
        if args.get("json"):
            return CliResult(_json(result))
        race_meta = result.get("race") or {}
        lines = [
            f"F1 {result['season']} round {result['round']} — "
            f"{race_meta.get('name') or 'Race'}: {result['count']} classified"
        ]
        for row in result["results"]:
            outcome = row.get("time") or row.get("status") or "—"
            line = (
                f"  P{row.get('position')}. {row['driver']}"
                + (f" ({row['code']})" if row.get("code") else "")
                + (f" — {row['team']}" if row.get("team") else "")
                + f" — {outcome} · {row.get('points')} pts"
            )
            lines.append(line)
        if not result["results"]:
            lines.append(str(result.get("note") or "No results."))
        if result.get("qualifying"):
            lines.append(f"Qualifying: {result['qualifying_count']} row(s)")
            for row in result["qualifying"][:3]:
                lines.append(
                    f"  P{row.get('position')}. {row['driver']} — "
                    f"{row.get('q3') or row.get('q2') or row.get('q1') or '—'}"
                )
        elif result.get("qualifying_note"):
            lines.append(f"Qualifying: {result['qualifying_note']}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "f1 drivers",
        "Fetch an F1 season driver list",
        arguments=(
            CliArgument("--season", "Season year (default current year)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def f1_drivers_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = drivers(
                ctx.services,
                season=int(args["season"]) if args.get("season") is not None else None,
            )
        except F1Error as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("drivers", exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [f"F1 {result['season']} drivers: {result['count']} listed"]
        for row in result["drivers"]:
            line = f"  {row.get('number') if row.get('number') is not None else '—'} "
            line += row["name"]
            if row.get("code"):
                line += f" ({row['code']})"
            if row.get("team"):
                line += f" — {row['team']}"
            if row.get("nationality"):
                line += f" — {row['nationality']}"
            lines.append(line)
        if not result["drivers"]:
            lines.append(str(result.get("note") or "No drivers listed."))
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "f1 sessions",
        "List OpenF1 sessions for a year or meeting",
        arguments=(
            CliArgument("--year", "Season year (2023+; default current year)", kind=int),
            CliArgument("--meeting-key", "Filter to one OpenF1 meeting", kind=int),
            CliArgument("--limit", "Maximum sessions (1-20, default 10)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def f1_sessions_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = sessions(
                ctx.services,
                year=int(args["year"]) if args.get("year") is not None else None,
                limit=int(args["limit"]) if args.get("limit") is not None else 10,
                meeting_key=(
                    int(args["meeting_key"])
                    if args.get("meeting_key") is not None
                    else None
                ),
            )
        except F1Error as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("sessions", exc)
        if args.get("json"):
            return CliResult(_json(result))
        scope = (
            f"meeting {result['meeting_key']}"
            if result.get("meeting_key")
            else str(result.get("year"))
        )
        lines = [
            f"OpenF1 sessions ({scope}, {result['selection']}): "
            f"{result['count']} of {result['total']} (limit {result['limit']})"
        ]
        for row in result["sessions"]:
            lines.append(
                f"  {row['session_key']}  {row.get('date_start') or '—'}  "
                f"{row.get('session_name') or row.get('session_type') or 'session'}"
                f" — {row.get('circuit_short_name') or '—'}, "
                f"{row.get('location') or '—'}"
                + (" [cancelled]" if row.get("is_cancelled") else "")
            )
        if not result["sessions"]:
            lines.append(str(result.get("note") or "No sessions."))
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "f1 live",
        "Fetch OpenF1 session data (drivers, positions, laps, race control, weather)",
        arguments=(
            CliArgument(
                "--session-key",
                "OpenF1 session key or 'latest' (default latest)",
            ),
            CliArgument(
                "--meeting-key",
                "OpenF1 meeting key (selects its latest session when no session key)",
                kind=int,
            ),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def f1_live_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = session_data(
                ctx.services,
                session_key=args.get("session_key"),
                meeting_key=(
                    int(args["meeting_key"])
                    if args.get("meeting_key") is not None
                    else None
                ),
            )
        except F1Error as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("live", exc)
        if args.get("json"):
            return CliResult(_json(result))
        session = result["session"]
        lines = [
            f"OpenF1 session {result['session_key']} — "
            f"{session.get('session_name') or session.get('session_type')} · "
            f"{session.get('circuit_short_name')} ({session.get('location')}) · "
            f"{session.get('date_start')} · live={result['is_live']} · "
            f"upcoming={result['is_upcoming']}"
        ]
        lines.append(f"Drivers: {result['count']}")
        for row in result["drivers"][:10]:
            lap = row.get("last_lap") or {}
            lap_text = (
                f" · lap {lap.get('lap_number')} {lap.get('lap_duration')}s"
                if lap.get("lap_duration") is not None
                else ""
            )
            pos = f"P{row['position']} " if row.get("position") is not None else ""
            lines.append(
                f"  {pos}#{row['driver_number']} {row['name']}"
                + (f" ({row['code']})" if row.get("code") else "")
                + (f" — {row['team']}" if row.get("team") else "")
                + lap_text
            )
        if result["race_control"]:
            lines.append("Race control (last messages):")
            for item in result["race_control"][-5:]:
                lines.append(
                    f"  {item.get('date') or '—'} [{item.get('category') or '—'}] "
                    f"{item.get('message')}"
                )
        if result.get("weather"):
            weather = result["weather"]
            lines.append(
                f"Weather: air {weather.get('air_temperature')}°C · track "
                f"{weather.get('track_temperature')}°C · humidity "
                f"{weather.get('humidity')}% · rain {weather.get('rainfall')}"
            )
        for note in result.get("notes") or []:
            lines.append(f"Note: {note}")
        return CliResult("\n".join(lines))
