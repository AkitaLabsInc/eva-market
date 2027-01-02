"""CLI for ``eva poetry status|authors|search|random``."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import (
    AUTHORS_MAX_LIMIT,
    RANDOM_MAX_COUNT,
    SEARCH_MAX_LIMIT,
    PoetryStore,
)

ROOT_HELP = (
    "Usage: eva poetry status [--json]\n"
    "       eva poetry authors [--query TEXT] [--limit N] [--json]\n"
    "       eva poetry search [--author TEXT] [--title TEXT] [--text WORD]\n"
    "                          [--limit N] [--json]\n"
    "       eva poetry random [--count N] [--json]\n"
    "\n"
    "PoetryDB (https://poetrydb.org) keyless poetry discovery.\n"
    f"authors limit 1-{AUTHORS_MAX_LIMIT}; search limit 1-{SEARCH_MAX_LIMIT} and needs at\n"
    "least one of --author, --title or --text (--text is a single word matched\n"
    f"whole-word in lines); random count 1-{RANDOM_MAX_COUNT}. PoetryDB data is\n"
    "CC BY 4.0; poem texts are public domain. Corpus coverage is uneven."
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    detail = str(exc).strip() or type(exc).__name__
    return CliResult(f"✗ {detail}", 1)


def _format_status(result: Mapping[str, Any]) -> str:
    limits = result["limits"]
    corpus = result["corpus"]
    return "\n".join(
        [
            f"Poetry Desk: {result['provider']} ({result['source']}) · keyless",
            f"  search limit 1-{limits['search_max_limit']} "
            f"(default {limits['search_default_limit']}) · authors limit "
            f"1-{limits['authors_max_limit']} · random "
            f"{limits['random_min_count']}-{limits['random_max_count']}",
            f"  timeout {result['timeout_seconds']}s · response cap "
            f"{result['response_bytes_max']} bytes · live verified "
            f"{result['live_verified']}",
            f"  corpus: {corpus['scope']}",
            f"  lines: {corpus['lines']}",
            f"  licence: {result['license']}",
            "  caveats:",
            *[f"   - {item}" for item in result["caveats"]],
        ]
    )


def _format_authors(result: Mapping[str, Any]) -> str:
    lines = [f"{result['count']} of {result['total']} authors:"]
    for name in result["authors"]:
        lines.append(f"  - {name}")
    if not result["authors"]:
        lines = ["No authors matched."]
    return "\n".join(lines)


def _format_poems(poems: list[Mapping[str, Any]]) -> list[str]:
    lines: list[str] = []
    for index, poem in enumerate(poems, 1):
        lines.append(
            f"{index}. {poem['title']} — {poem['author']} "
            f"({poem['linecount']} lines)"
        )
        for line in poem["lines"]:
            lines.append(f"   {line}" if line else "   ")
    return lines


def _format_search(result: Mapping[str, Any]) -> str:
    if not result["poems"]:
        return "No poems matched those filters."
    lines = _format_poems(result["poems"])
    lines.append("")
    lines.append(result["attribution"])
    return "\n".join(lines)


def _format_random(result: Mapping[str, Any]) -> str:
    if not result["poems"]:
        return "No random poem returned."
    lines = _format_poems(result["poems"])
    lines.append("")
    lines.append(result["attribution"])
    return "\n".join(lines)


def register(plugin) -> None:
    @plugin.cli_command("poetry", "Poetry Desk — PoetryDB poetry discovery")
    def poetry_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "poetry status",
        "Show PoetryDB source, limits, licence and caveats",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def poetry_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = PoetryStore(ctx.services).status()
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_status(result))

    @plugin.cli_command(
        "poetry authors",
        "List PoetryDB authors with an optional substring filter",
        arguments=(
            CliArgument("--query", "Case-insensitive substring filter"),
            CliArgument("--limit", f"Max authors (1-{AUTHORS_MAX_LIMIT})", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def poetry_authors_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = PoetryStore(ctx.services).authors(
                query=args.get("query"), limit=args.get("limit")
            )
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_authors(result))

    @plugin.cli_command(
        "poetry search",
        "Search PoetryDB by author, title and/or a single word of text",
        arguments=(
            CliArgument("--author", "Author name or substring"),
            CliArgument("--title", "Title or substring"),
            CliArgument("--text", "Single word matched whole-word in lines"),
            CliArgument("--limit", f"Max poems (1-{SEARCH_MAX_LIMIT})", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def poetry_search_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = PoetryStore(ctx.services).search(
                author=args.get("author"),
                title=args.get("title"),
                text=args.get("text"),
                limit=args.get("limit"),
            )
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_search(result))

    @plugin.cli_command(
        "poetry random",
        "Return random poem(s) from PoetryDB",
        arguments=(
            CliArgument("--count", f"Number of poems (1-{RANDOM_MAX_COUNT})", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def poetry_random_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = PoetryStore(ctx.services).random_poems(count=args.get("count"))
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_random(result))
