"""CLI for ``eva comics status|latest|get|random``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import ComicsError, ComicsStore

ROOT_HELP = (
    "Usage: eva comics status [--json]\n"
    "       eva comics latest [--json]\n"
    "       eva comics get <NUM> [--json]\n"
    "       eva comics random [--json]\n"
    "\n"
    "  status   xkcd source status, latest verified number, attribution and caveats (no network)\n"
    "  latest   Fetch the latest xkcd comic (info.0.json)\n"
    "  get      Fetch one xkcd comic by number (missing numbers -> not_found)\n"
    "  random   Fetch a random xkcd comic between #1 and the current latest\n"
    "\n"
    "xkcd has no search API — only the latest JSON and per-number JSON exist. xkcd is by\n"
    "Randall Munroe under CC BY-NC 2.5: credit xkcd and do not use commercially without\n"
    "permission. explain_url points to the community wiki explain xkcd.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _comic_lines(result: Mapping[str, Any], heading: str | None = None) -> list[str]:
    lines: list[str] = []
    if heading:
        lines.append(heading)
    lines.append(
        f"xkcd #{result.get('num')}: {result.get('title')} "
        f"({result.get('date') or 'date unknown'})"
    )
    if result.get("alt"):
        lines.append(f"  alt: {result.get('alt')}")
    if result.get("transcript"):
        transcript = str(result["transcript"]).replace("\n", "\n    ")
        lines.append(f"  transcript: {transcript}")
    lines.append(f"  {result.get('url')}")
    lines.append(f"  explain: {result.get('explain_url')}")
    return lines


def register(plugin) -> None:
    @plugin.cli_command("comics", "Comics Desk — xkcd latest, lookup and random comics")
    def comics_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "comics status",
        "xkcd source status, latest verified number and caveats",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def comics_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = ComicsStore(ctx.services).status()
        except ComicsError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"comics status failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        latest = result.get("latest_verified") or {}
        lines = [
            f"Comics Desk: verified {result['verified_at']} · latest "
            f"#{latest.get('num')} {latest.get('title')} ({latest.get('date')}) · "
            f"{result.get('license')}",
            "  xkcd: "
            f"{(result.get('sources') or {}).get('xkcd', {}).get('status', '?')} — "
            f"{(result.get('sources') or {}).get('xkcd', {}).get('label', '')}",
            "  search: none (only latest and per-number JSON endpoints exist)",
        ]
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "comics latest",
        "Fetch the latest xkcd comic",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def comics_latest_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = ComicsStore(ctx.services).latest()
        except ComicsError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"comics latest lookup failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult("\n".join(_comic_lines(result, "Latest xkcd:")))

    @plugin.cli_command(
        "comics get",
        "Fetch one xkcd comic by number",
        arguments=(
            CliArgument("num", "xkcd comic number (1 or greater)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def comics_get_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = ComicsStore(ctx.services).get(args.get("num"))
        except ComicsError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"comics lookup failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult("\n".join(_comic_lines(result)))

    @plugin.cli_command(
        "comics random",
        "Fetch a random xkcd comic",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def comics_random_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = ComicsStore(ctx.services).random()
        except ComicsError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"comics random lookup failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        heading = f"Random xkcd (1..{result.get('latest_num')}):"
        return CliResult("\n".join(_comic_lines(result, heading)))
