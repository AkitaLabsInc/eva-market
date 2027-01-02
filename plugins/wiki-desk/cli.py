"""CLI for ``eva wiki status|summary|search|today|random``."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import (
    WikiError,
    on_this_day,
    random_page,
    search,
    status,
    summary,
)

ROOT_HELP = (
    "Usage: eva wiki status [--json]\n"
    "       eva wiki summary <title> [--lang LANG] [--no-resolve] [--html] [--json]\n"
    "       eva wiki search <query> [--lang LANG] [--limit N] [--json]\n"
    "       eva wiki today [--month N] [--day N] [--lang LANG] [--json]\n"
    "       eva wiki random [--lang LANG] [--json]\n"
    "\n"
    "Wikipedia/Wikimedia public knowledge: summaries, search, on-this-day and random "
    "articles.\n"
    "Text is CC BY-SA 4.0 — quote the source URL; Wikipedia is a tertiary source."
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _unexpected(what: str, exc: Exception) -> CliResult:
    return CliResult(f"✗ unexpected {what} error ({type(exc).__name__}): {exc}", 1)


def register(plugin) -> None:
    @plugin.cli_command("wiki", "Wikipedia/Wikimedia summaries, search and on-this-day")
    def wiki_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "wiki status",
        "Show Wikipedia desk endpoints, languages and attribution notes",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def wiki_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = status(ctx.services)
        except WikiError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("status", exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(
            f"Wiki desk: keyless · default {result['default_language']} · "
            f"timeout {result['timeout_seconds']}s · languages "
            f"{','.join(result['languages'])} · CC BY-SA 4.0 (quote the source URL; "
            "Wikipedia is a tertiary source)"
        )

    @plugin.cli_command(
        "wiki summary",
        "Fetch a Wikipedia article summary",
        arguments=(
            CliArgument("title", "Article title or topic"),
            CliArgument("--lang", "Language code (default en)"),
            CliArgument(
                "--no-resolve",
                "Do not fall back to search when the exact title is missing",
                flag=True,
            ),
            CliArgument("--html", "Include extract_html in JSON output", flag=True),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def wiki_summary_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = summary(
                ctx.services,
                args.get("title") or "",
                lang=args.get("lang"),
                resolve=not args.get("no_resolve"),
                include_html=bool(args.get("html")),
            )
        except WikiError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("summary", exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [f"{result['title']} [{result['lang']} · {result['type']}]"]
        if result.get("resolved_from"):
            lines.append(f"Resolved from: {result['resolved_from']}")
        if result.get("description"):
            lines.append(str(result["description"]))
        if result.get("note"):
            lines.append(f"Note: {result['note']}")
        lines.append(result.get("extract") or "(no extract)")
        lines.append(str(result["url"]))
        lines.append(
            "License: CC BY-SA 4.0 — quote the source URL. Wikipedia is a tertiary source."
        )
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "wiki search",
        "Search Wikipedia articles",
        arguments=(
            CliArgument("query", "Search query"),
            CliArgument("--lang", "Language code (default en)"),
            CliArgument("--limit", "Maximum results (1-20, default 10)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def wiki_search_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = search(
                ctx.services,
                args.get("query") or "",
                lang=args.get("lang"),
                limit=int(args["limit"]) if args.get("limit") is not None else 10,
            )
        except WikiError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("search", exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"Wikipedia search '{result['query']}' ({result['lang']}): "
            f"{result['count']} result(s)"
        ]
        for index, item in enumerate(result["results"], 1):
            line = f"  {index}. {item['title']}"
            if item.get("description"):
                line += f" — {item['description']}"
            lines.append(line)
            if item.get("excerpt"):
                lines.append(f"     {item['excerpt']}")
            lines.append(f"     {item['url']}")
        if not result["results"]:
            lines.append(str(result.get("note") or "No results."))
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "wiki today",
        "Wikipedia on-this-day events",
        arguments=(
            CliArgument("--month", "Month 1-12 (default today)", kind=int),
            CliArgument("--day", "Day 1-31 (default today)", kind=int),
            CliArgument("--lang", "Language code (default en)"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def wiki_today_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = on_this_day(
                ctx.services,
                month=args.get("month"),
                day=args.get("day"),
                lang=args.get("lang"),
            )
        except WikiError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("on-this-day", exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"On this day, {result['date']} ({result['lang']}): "
            f"{result['count']} event(s)"
        ]
        for event in result["events"]:
            prefix = f"{event['year']} — " if event.get("year") is not None else ""
            lines.append(f"  - {prefix}{event['text']}")
            for page in event.get("pages") or []:
                lines.append(f"      {page['title']} — {page['url']}")
        if not result["events"]:
            lines.append(str(result.get("note") or "No events."))
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "wiki random",
        "Fetch a random Wikipedia article summary",
        arguments=(
            CliArgument("--lang", "Language code (default en)"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def wiki_random_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = random_page(ctx.services, lang=args.get("lang"))
        except WikiError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("random", exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [f"Random article [{result['lang']} · {result['type']}]: {result['title']}"]
        if result.get("description"):
            lines.append(str(result["description"]))
        if result.get("note"):
            lines.append(f"Note: {result['note']}")
        lines.append(result.get("extract") or "(no extract)")
        lines.append(str(result["url"]))
        lines.append(
            "License: CC BY-SA 4.0 — quote the source URL. Wikipedia is a tertiary source."
        )
        return CliResult("\n".join(lines))
