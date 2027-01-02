"""CLI for ``eva wec status|news|races|race|standings|results``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import (
    DEFAULT_NEWS_LIMIT,
    DEFAULT_RACES_LIMIT,
    MAX_NEWS_LIMIT,
    MAX_RACES_LIMIT,
    WecDeskError,
    WecDeskStore,
)

ROOT_HELP = (
    "Usage: eva wec status [--json]\n"
    "       eva wec news [--limit N] [--json]\n"
    "       eva wec races [query] [--limit N] [--json]\n"
    "       eva wec race <slug|url> [--json]\n"
    "       eva wec standings [--json]\n"
    "       eva wec results [--json]\n"
    "\n"
    "  status     WEC Desk sources, availability, limits and caveats (no network)\n"
    "  news       Official fiawec.com news headlines (limit 1-15, default 10)\n"
    "  races      Current-season race links parsed from the official site nav\n"
    "  race       Official race page details (dates, circuit, schedule, summary)\n"
    "  standings  Official standings HTML tables (default season view)\n"
    "  results    Official results HTML table (default selection view)\n"
    "\n"
    "FIA World Endurance Championship official pages only; keyless HTML parsing.\n"
    "OpenWEC API is proprietary and not used; live timing is a paid service and\n"
    "is not bypassed. Verify on fiawec.com.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _unexpected(what: str, exc: BaseException) -> CliResult:
    return CliResult(f"✗ WEC Desk {what} failed ({type(exc).__name__}).", 1)


def register(plugin) -> None:
    @plugin.cli_command("wec", "FIA WEC official pages (wec-desk)")
    def wec_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "wec status",
        "Show WEC Desk sources, availability, limits and caveats",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def wec_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = WecDeskStore(ctx.services).status()
        except WecDeskError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("status", exc)
        if args.get("json"):
            return CliResult(_json(result))
        limits = result["limits"]
        return CliResult(
            f"WEC Desk: fiawec.com official pages (keyless, verified {result['verified_on']}) · "
            f"news ≤{limits['news_limit_max']} · races ≤{limits['races_limit_max']} · "
            "standings/results HTML tables (default view) · OpenWEC API not used"
        )

    @plugin.cli_command(
        "wec news",
        "Official WEC news headlines",
        arguments=(
            CliArgument("--limit", "Max items (1-15, default 10)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def wec_news_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = WecDeskStore(ctx.services).news(
                limit=args["limit"] if args.get("limit") is not None else DEFAULT_NEWS_LIMIT
            )
        except WecDeskError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("news", exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [f"WEC news: {result['count']} item(s) from {result['url']}"]
        for index, item in enumerate(result["results"], 1):
            lines.append(f"  {index}. {item['title']}\n     {item['url']}")
        if result.get("note"):
            lines.append(str(result["note"]))
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "wec races",
        "Current-season race links from the official site navigation",
        arguments=(
            CliArgument("query", "Optional name, slug or country-code filter", optional=True),
            CliArgument("--limit", "Max races (1-30, default 20)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def wec_races_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = WecDeskStore(ctx.services).races(
                query=args.get("query"),
                limit=args["limit"] if args.get("limit") is not None else DEFAULT_RACES_LIMIT,
            )
        except WecDeskError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("races", exc)
        if args.get("json"):
            return CliResult(_json(result))
        header = (
            f"WEC races ({result['season'] or 'current season'}): {result['count']} shown "
            f"of {result['matched']} matching ({result['total']} total)"
        )
        lines = [header]
        for index, item in enumerate(result["results"], 1):
            date_text = item.get("date") or "date n/a"
            code = f" [{item['country_code']}]" if item.get("country_code") else ""
            lines.append(f"  {index}. {date_text}  {item['name']}{code}\n     {item['url']}")
        if result.get("note"):
            lines.append(str(result["note"]))
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "wec race",
        "Official WEC race page details",
        arguments=(
            CliArgument("race", "Race slug or official race page URL"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def wec_race_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = WecDeskStore(ctx.services).race(race=args.get("race") or "")
        except WecDeskError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("race", exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [f"{result['name']} — {result['date_text'] or result.get('date') or 'dates n/a'}"]
        if result.get("circuit"):
            lines.append(f"Circuit: {result['circuit']}" + (f" ({result['address']})" if result.get("address") else ""))
        if result.get("description_short"):
            lines.append(str(result["description_short"]))
        if result.get("schedule"):
            lines.append("Sessions:")
            for session in result["schedule"]:
                lines.append(f"  - {session['name']}" + (f" ({session['start']})" if session.get("start") else ""))
        lines.append(result["url"])
        if result.get("note"):
            lines.append(str(result["note"]))
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "wec standings",
        "Official WEC standings HTML tables (default season)",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def wec_standings_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = WecDeskStore(ctx.services).standings()
        except WecDeskError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("standings", exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [f"WEC standings ({result['season'] or 'season n/a'}): {result['count']} table(s)"]
        for table in result["tables"]:
            lines.append(f"\n{table['title']} ({table['row_count']} rows)")
            for row in table["rows"][:3]:
                lines.append(
                    f"  {row['pos']}. {row['name']} — {row.get('total_points')} pts"
                )
            if table["row_count"] > 3:
                lines.append(f"  … {table['row_count'] - 3} more (use --json for all rows)")
        if result.get("note"):
            lines.append(str(result["note"]))
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "wec results",
        "Official WEC results HTML table (default selection)",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def wec_results_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = WecDeskStore(ctx.services).results()
        except WecDeskError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("results", exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"WEC results — {result.get('season') or '?'} {result.get('event') or '?'} "
            f"{result.get('session') or '?'} {result.get('category') or '?'} "
            f"({result.get('table_title') or 'table'}): {result['count']} row(s)"
        ]
        for row in result["results"][:5]:
            lines.append(
                f"  {row['pos']}. {row.get('number') or ''} {row.get('team') or ''} — "
                f"{row.get('total_time') or row.get('laps') or ''}"
            )
        if result["count"] > 5:
            lines.append(f"  … {result['count'] - 5} more (use --json for all rows)")
        if result.get("note"):
            lines.append(str(result["note"]))
        return CliResult("\n".join(lines))
