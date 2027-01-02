"""CLI for ``eva motogp status|schedule|results|standings|riders``."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import (
    MotoGpError,
    results,
    riders,
    schedule,
    standings,
    status,
)

ROOT_HELP = (
    "Usage: eva motogp status [--json]\n"
    "       eva motogp schedule [--season N] [--json]\n"
    "       eva motogp results [event] [--season N] [--class MotoGP|Moto2|Moto3] [--session SESSION] [--json]\n"
    "       eva motogp standings [--season N] [--class MotoGP|Moto2|Moto3] [--json]\n"
    "       eva motogp riders [--season N] [--class MotoGP|Moto2|Moto3] [--json]\n"
    "\n"
    "MotoGP/Moto2/Moto3 results, standings and rider directory from the public\n"
    "Pulselive JSON API used by motogp.com (unofficial; live timing subscription\n"
    "is not bypassed)."
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _unexpected(what: str, exc: Exception) -> CliResult:
    return CliResult(f"✗ unexpected {what} error ({type(exc).__name__}): {exc}", 1)


def register(plugin) -> None:
    @plugin.cli_command(
        "motogp",
        "MotoGP schedule, results, standings and riders (Pulselive public API)",
    )
    def motogp_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "motogp status",
        "Show MotoGP desk coverage, limits and caveats",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def motogp_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = status(ctx.services)
        except MotoGpError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("status", exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(
            f"MotoGP desk: keyless · current season {result['current_season']} · "
            f"timeout {result['timeout_seconds']}s · seasons 1949-2027 · "
            "classes MotoGP/Moto2/Moto3 · Pulselive rate-limit header "
            "1000 req/60s · unofficial API, live timing not bypassed"
        )

    @plugin.cli_command(
        "motogp schedule",
        "Fetch a MotoGP season schedule",
        arguments=(
            CliArgument("--season", "Season year (default current year)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def motogp_schedule_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = schedule(
                ctx.services,
                season=int(args["season"]) if args.get("season") is not None else None,
            )
        except MotoGpError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("schedule", exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"MotoGP {result['season']} schedule: {result['count']} event(s) "
            f"({result['grand_prix_count']} Grand Prix, {result['test_count']} test)"
        ]
        for event in result["events"]:
            tag = " [TEST]" if event.get("test") else ""
            place = ", ".join(
                part
                for part in (event.get("circuit"), event.get("location"), event.get("country"))
                if part
            )
            lines.append(
                f"  {event.get('date_start') or '—'} → {event.get('date_end') or '—'}  "
                f"{event['name']}{tag}"
                + (f" ({place})" if place else "")
                + f" · {event.get('status') or '—'}"
            )
        if not result["events"]:
            lines.append(str(result.get("note") or "No events listed."))
        elif result.get("note"):
            lines.append(f"Note: {result['note']}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "motogp results",
        "Fetch MotoGP event sessions and classification",
        arguments=(
            CliArgument(
                "event",
                "Event name substring or event_uuid (default latest finished GP)",
                optional=True,
            ),
            CliArgument("--season", "Season year (default current year)", kind=int),
            CliArgument("--class", "MotoGP, Moto2 or Moto3 (default MotoGP)"),
            CliArgument(
                "--session",
                "race, sprint, qualifying, practice, warmup or session UUID (default race)",
            ),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def motogp_results_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = results(
                ctx.services,
                event=args.get("event"),
                season=int(args["season"]) if args.get("season") is not None else None,
                cls=args.get("class") or "MotoGP",
                session=args.get("session") or "race",
            )
        except MotoGpError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("results", exc)
        if args.get("json"):
            return CliResult(_json(result))
        event = result["event"]
        session = result["session"]
        lines = [
            f"MotoGP {result['season']} {result['class']} — {event['name']} · "
            f"{session['label']} ({session.get('date') or 'date TBD'}) · "
            f"{result['count']} classified"
        ]
        for row in result["classification"]:
            outcome = row.get("time") or row.get("status") or "—"
            line = (
                f"  P{row.get('position')}. {row['rider']}"
                + (f" #{row['number']}" if row.get("number") is not None else "")
                + (f" — {row['team']}" if row.get("team") else "")
                + (f" / {row['manufacturer']}" if row.get("manufacturer") else "")
                + f" — {outcome}"
            )
            if row.get("gap") not in (None, "0.000"):
                line += f" (gap {row['gap']})"
            if row.get("points") is not None:
                line += f" · {row['points']} pts"
            lines.append(line)
        if not result["classification"]:
            lines.append(str(result.get("note") or "No classification available."))
        if result.get("sessions"):
            lines.append(
                "Sessions: "
                + ", ".join(
                    f"{item['label']} ({item['session_uuid']})"
                    for item in result["sessions"]
                )
            )
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "motogp standings",
        "Fetch MotoGP rider world standings",
        arguments=(
            CliArgument("--season", "Season year (default current year)", kind=int),
            CliArgument("--class", "MotoGP, Moto2 or Moto3 (default MotoGP)"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def motogp_standings_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = standings(
                ctx.services,
                season=int(args["season"]) if args.get("season") is not None else None,
                cls=args.get("class") or "MotoGP",
            )
        except MotoGpError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("standings", exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"MotoGP {result['season']} {result['class']} standings: "
            f"{result['count']} rider(s)"
        ]
        for row in result["standings"]:
            line = f"  P{row.get('position')}. {row['rider']}"
            if row.get("number") is not None:
                line += f" #{row['number']}"
            if row.get("team"):
                line += f" — {row['team']}"
            if row.get("manufacturer"):
                line += f" / {row['manufacturer']}"
            line += f" — {row.get('points')} pts"
            lines.append(line)
        if not result["standings"]:
            lines.append(str(result.get("note") or "No standings published."))
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "motogp riders",
        "Fetch MotoGP riders for a season and class",
        arguments=(
            CliArgument("--season", "Season year (default current year)", kind=int),
            CliArgument("--class", "MotoGP, Moto2 or Moto3 (default MotoGP)"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def motogp_riders_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = riders(
                ctx.services,
                season=int(args["season"]) if args.get("season") is not None else None,
                cls=args.get("class") or "MotoGP",
            )
        except MotoGpError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("riders", exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"MotoGP {result['season']} {result['class']} riders: "
            f"{result['count']} listed ({result['source']})"
        ]
        for row in result["riders"]:
            line = f"  {row.get('number') if row.get('number') is not None else '—'} "
            line += row["name"]
            if row.get("team"):
                line += f" — {row['team']}"
            if row.get("manufacturer"):
                line += f" / {row['manufacturer']}"
            if row.get("nationality"):
                line += f" — {row['nationality']}"
            lines.append(line)
        if not result["riders"]:
            lines.append(str(result.get("note") or "No riders listed."))
        elif result.get("note"):
            lines.append(f"Note: {result['note']}")
        return CliResult("\n".join(lines))
