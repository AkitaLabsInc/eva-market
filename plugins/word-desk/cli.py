"""CLI for ``eva word status|define|related|suggest``."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import (
    DEFAULT_DEFINE_LIMIT,
    DEFAULT_RELATED_LIMIT,
    DEFAULT_SUGGEST_LIMIT,
    MAX_DEFINE_LIMIT,
    MAX_RELATED_LIMIT,
    MAX_SUGGEST_LIMIT,
    DATAMUSE_KEY_REQUIRED_FROM,
    WordError,
    define,
    related,
    status,
    suggest,
)

ROOT_HELP = (
    "Usage: eva word status [--json]\n"
    "       eva word define <word> [--limit N] [--json]\n"
    "       eva word related <word> [--kind synonyms|antonyms|rhymes|means_like] [--limit N] [--json]\n"
    "       eva word suggest <prefix> [--limit N] [--json]\n"
    "\n"
    "Keyless dictionary definitions (Free Dictionary API) and related words / prefix "
    "suggestions (Datamuse).\n"
    f"Limits: define 1-{MAX_DEFINE_LIMIT} definitions per part of speech, related 1-"
    f"{MAX_RELATED_LIMIT}, suggest 1-{MAX_SUGGEST_LIMIT}.\n"
    f"Datamuse is keyless through 2027-01-31; from {DATAMUSE_KEY_REQUIRED_FROM} its docs "
    "require an API key (not implemented here).\n"
    "Not authoritative; results are not offensive-content filtered.\n"
)

FOOTER = "Not authoritative; not offensive-content filtered. Sources: Free Dictionary API + Datamuse."


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _unexpected(what: str, exc: Exception) -> CliResult:
    return CliResult(f"✗ unexpected {what} error ({type(exc).__name__}): {exc}", 1)


def _result_line(row: Mapping[str, Any]) -> str:
    line = f"  - {row['word']}"
    if "score" in row:
        line += f" (score {row['score']})"
    return line


def register(plugin) -> None:
    @plugin.cli_command("word", "Dictionary, thesaurus, rhymes and suggestions")
    def word_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "word status",
        "Show word desk sources, limits, key deadline and caveats",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def word_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = status(ctx.services)
        except WordError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("status", exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(
            f"Word Desk 0.1.0 — Free Dictionary API + Datamuse (keyless)\n"
            f"Limits: define 1-{result['limits']['define_max_limit']} per part of speech · "
            f"related 1-{result['limits']['related_max_limit']} · suggest 1-"
            f"{result['limits']['suggest_max_limit']} · timeout {result['timeout_seconds']}s\n"
            f"Datamuse: keyless through 2027-01-31; from {DATAMUSE_KEY_REQUIRED_FROM} an API key "
            "is required per its docs (not implemented in this plugin).\n"
            f"{FOOTER}"
        )

    @plugin.cli_command(
        "word define",
        "Define a word (Free Dictionary API)",
        arguments=(
            CliArgument("word", "Word to define (letters, hyphens, apostrophes)"),
            CliArgument(
                "--limit",
                f"Max definitions per part of speech, 1-{MAX_DEFINE_LIMIT} (default {DEFAULT_DEFINE_LIMIT})",
                kind=int,
            ),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def word_define_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = define(
                ctx.services,
                word=args.get("word"),
                limit=args["limit"] if args.get("limit") is not None else DEFAULT_DEFINE_LIMIT,
            )
        except WordError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("define", exc)
        if args.get("json"):
            return CliResult(_json(result))
        header = result["word"]
        if result.get("phonetic"):
            header += f"  {result['phonetic']}"
        lines = [header]
        for group in result["meanings"]:
            lines.append(str(group["part_of_speech"]))
            for index, item in enumerate(group["definitions"], start=1):
                lines.append(f"  {index}. {item['definition']}")
                if item.get("example"):
                    lines.append(f"     e.g. {item['example']}")
                if item.get("synonyms"):
                    lines.append("     synonyms: " + ", ".join(item["synonyms"]))
        if result.get("source_urls"):
            lines.append("Sources: " + ", ".join(result["source_urls"]))
        if result.get("audio"):
            lines.append(f"Audio: {result['audio']}")
        lines.append(FOOTER)
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "word related",
        "Find synonyms, antonyms, rhymes or similar words (Datamuse)",
        arguments=(
            CliArgument("word", "Word to look up"),
            CliArgument("--kind", "synonyms|antonyms|rhymes|means_like (default synonyms)"),
            CliArgument(
                "--limit",
                f"Max results, 1-{MAX_RELATED_LIMIT} (default {DEFAULT_RELATED_LIMIT})",
                kind=int,
            ),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def word_related_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = related(
                ctx.services,
                word=args.get("word"),
                kind=args.get("kind"),
                limit=args["limit"] if args.get("limit") is not None else DEFAULT_RELATED_LIMIT,
            )
        except WordError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("related", exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [f"{result['word']} — {result['kind']} ({result['count']}):"]
        lines.extend(_result_line(row) for row in result["results"])
        if result.get("note"):
            lines.append(str(result["note"]))
        lines.append(FOOTER)
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "word suggest",
        "Suggest words from a prefix (Datamuse /sug)",
        arguments=(
            CliArgument("prefix", "Word prefix to autocomplete (e.g. seren)"),
            CliArgument(
                "--limit",
                f"Max suggestions, 1-{MAX_SUGGEST_LIMIT} (default {DEFAULT_SUGGEST_LIMIT})",
                kind=int,
            ),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def word_suggest_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = suggest(
                ctx.services,
                prefix=args.get("prefix"),
                limit=args["limit"] if args.get("limit") is not None else DEFAULT_SUGGEST_LIMIT,
            )
        except WordError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("suggest", exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [f"{result['prefix']} — suggestions ({result['count']}):"]
        lines.extend(_result_line(row) for row in result["results"])
        if result.get("note"):
            lines.append(str(result["note"]))
        lines.append(FOOTER)
        return CliResult("\n".join(lines))
