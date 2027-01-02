"""CLI for ``eva chess status|profile|top|puzzle``."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import ChessError, profile, puzzle, status, top

ROOT_HELP = (
    "Usage: eva chess status [--json]\n"
    "       eva chess profile <username> [--json]\n"
    "       eva chess top [--perf blitz] [--limit N] [--json]\n"
    "       eva chess puzzle [id] [--json]\n"
    "\n"
    "Chess data: Lichess public API (profiles, ratings, leaderboards, puzzles).\n"
    "Keyless; one request at a time; HTTP 429 means wait about a minute. Ratings\n"
    "are Lichess Glicko-2 ratings as published, not official FIDE Elo. No account\n"
    "actions and no engine analysis."
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _unexpected(what: str, exc: Exception) -> CliResult:
    return CliResult(f"✗ unexpected {what} error ({type(exc).__name__}): {exc}", 1)


def _perf_summary(perfs: Mapping[str, Any]) -> str:
    parts = []
    for key in ("bullet", "blitz", "rapid", "classical", "puzzle", "correspondence"):
        entry = perfs.get(key)
        if not isinstance(entry, Mapping):
            continue
        rating = entry.get("rating")
        if rating is None:
            continue
        piece = f"{key}={rating}"
        if entry.get("provisional"):
            piece += "?"
        parts.append(piece)
    return " · ".join(parts) or "no ratings published"


def register(plugin) -> None:
    @plugin.cli_command("chess", "Chess Desk — Lichess profiles, leaderboards and puzzles")
    def chess_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "chess status",
        "Show chess desk source, coverage and rate limits",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def chess_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = status(ctx.services)
        except ChessError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("status", exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(
            "Chess desk: Lichess only · keyless · "
            f"timeout {result['timeout_seconds']}s · pace "
            f"{result['min_interval_seconds']}s · ratings as published (not FIDE) · "
            "one request at a time, HTTP 429 = wait a minute · no account actions"
        )

    @plugin.cli_command(
        "chess profile",
        "Fetch a Lichess player profile",
        arguments=(
            CliArgument("username", "Lichess username"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def chess_profile_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = profile(ctx.services, args.get("username"))
        except ChessError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("profile", exc)
        if args.get("json"):
            return CliResult(_json(result))
        head = result["username"]
        if result.get("title"):
            head = f"{result['title']} {head}"
        if result.get("name"):
            head += f" ({result['name']})"
        country = f" · {result['country']}" if result.get("country") else ""
        online = ""
        if result.get("online") is True:
            online = " · online"
        elif result.get("online") is False:
            online = " · offline"
        lines = [
            f"Lichess profile: {head}{country}{online}",
            f"  Perfs: {_perf_summary(result.get('perfs') or {})}",
        ]
        counts = result.get("counts") or {}
        if counts:
            parts = [
                f"{key}={counts[key]}"
                for key in ("games", "wins", "losses", "draws", "puzzle")
                if key in counts
            ]
            lines.append("  Counts: " + " · ".join(parts))
        if result.get("created_at"):
            lines.append(f"  Created: {result['created_at']}")
        if result.get("last_seen"):
            lines.append(f"  Last seen: {result['last_seen']}")
        lines.append(f"  {result['url']}")
        for note in result.get("notes") or []:
            lines.append(f"  Note: {note}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "chess top",
        "Fetch a Lichess leaderboard",
        arguments=(
            CliArgument("--perf", "Perf type (default blitz)"),
            CliArgument("--limit", "Max players 1-20 (default 10)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def chess_top_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = top(
                ctx.services,
                perf=args.get("perf") if args.get("perf") is not None else None,
                limit=args.get("limit") if args.get("limit") is not None else None,
            )
        except ChessError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("top", exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [f"Lichess top {result['limit']} {result['perf']}: {result['count']} player(s)"]
        for row in result["players"]:
            label = f"{row['username']}"
            if row.get("title"):
                label = f"{row['title']} {label}"
            rating = f" — {row['rating']}" if row.get("rating") is not None else ""
            online = " · online" if row.get("online") else ""
            lines.append(f"  {row['rank']}. {label}{rating}{online}")
        if not result["players"]:
            lines.append("No players returned.")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "chess puzzle",
        "Fetch the daily Lichess puzzle or one by id",
        arguments=(
            CliArgument("id", "Puzzle ID (omit for the daily puzzle)", optional=True),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def chess_puzzle_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = puzzle(ctx.services, args.get("id"))
        except ChessError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("puzzle", exc)
        if args.get("json"):
            return CliResult(_json(result))
        kind = "Daily" if result["source"] == "daily" else "Lichess"
        rating = f" · rating {result['rating']}" if result.get("rating") is not None else ""
        themes = ", ".join(result.get("themes") or []) or "—"
        lines = [
            f"{kind} puzzle {result['id']}{rating}",
            f"  Themes: {themes}",
            f"  FEN: {result.get('initial_fen') or '—'}",
            f"  First move (spoiler): {result.get('solution_first') or '—'}",
            f"  {result['url']}",
        ]
        if result.get("game_url"):
            lines.append(f"  Game: {result['game_url']}")
        return CliResult("\n".join(lines))
