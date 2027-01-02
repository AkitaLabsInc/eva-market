"""CLI for ``eva art status|search|detail``."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import (
    DEFAULT_LIMIT,
    SOURCES,
    VERIFIED_ON,
    ArtError,
    detail,
    search,
    status,
)

ROOT_HELP = (
    "Usage: eva art status [--json]\n"
    "       eva art search <query> [--source met|aic|cleveland|all] "
    "[--limit N] [--json]\n"
    "       eva art detail <source> <id> [--json]\n"
    "\n"
    "Museum collection discovery across the Met Collection API, Art Institute\n"
    "of Chicago API and Cleveland Museum of Art Open Access API (keyless).\n"
    "Always cite the object URL; open-access status varies per object — check\n"
    "the object page before reusing an image or text."
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _unexpected(what: str, exc: Exception) -> CliResult:
    return CliResult(
        f"✗ unexpected {what} error ({type(exc).__name__}): {exc}", 1
    )


def _rights_label(public_domain: Any) -> str:
    if public_domain is True:
        return "public domain"
    if public_domain is False:
        return "not public domain"
    return "rights unknown"


def register(plugin) -> None:
    @plugin.cli_command(
        "art", "Museum collection discovery: Met, Art Institute of Chicago, Cleveland"
    )
    def art_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "art status",
        "Show art desk sources, limits, verification and licensing notes",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def art_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = status(ctx.services)
        except ArtError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("status", exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(
            f"Art desk: keyless · sources {','.join(SOURCES)} · timeout "
            f"{result['timeout_seconds']}s · limits {result['limits']['default_limit']}"
            f"/{result['limits']['max_limit']} · verified {VERIFIED_ON} · cite the "
            "object URL and check licensing per object"
        )

    @plugin.cli_command(
        "art search",
        "Search museum collections for artworks",
        arguments=(
            CliArgument("query", "Search text (e.g. 'Claude Monet')"),
            CliArgument(
                "--source", "met|aic|cleveland|all (default all)"
            ),
            CliArgument(
                "--limit", "Maximum results (1-25, default 10)", kind=int
            ),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def art_search_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = search(
                ctx.services,
                args.get("query") or "",
                source=args.get("source") or "all",
                limit=int(args["limit"])
                if args.get("limit") is not None
                else DEFAULT_LIMIT,
            )
        except ArtError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("search", exc)
        if args.get("json"):
            return CliResult(_json(result))
        header = (
            f"Art search '{result['query']}' [{result['source']}]: "
            f"{result['count']} result(s)"
        )
        if result.get("partial"):
            header += " (partial)"
        lines = [header]
        for item in result["results"]:
            line = (
                f"  [{item['source']}] {item['id']} — {item['title'] or '(untitled)'}"
                f" · {item['artist'] or 'unknown artist'}"
                f" · {item['date'] or '—'}"
                f" · {item['medium'] or '—'}"
                f" · {_rights_label(item['public_domain'])}"
            )
            lines.append(line)
            if item.get("object_url"):
                lines.append(f"     {item['object_url']}")
        for note in result.get("notes") or []:
            lines.append(f"Note: {note}")
        if not result["results"]:
            lines.append("No artworks found.")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "art detail",
        "Show one artwork's normalized details",
        arguments=(
            CliArgument("source", "Source: met, aic or cleveland"),
            CliArgument("id", "Numeric artwork id from art search"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def art_detail_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = detail(
                ctx.services,
                args.get("source") or "",
                args.get("id") or "",
            )
        except ArtError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("detail", exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"{result['title'] or '(untitled)'} ({result['date'] or '—'}) — "
            f"{result['artist'] or 'unknown artist'}",
            f"  source: {result['source']} · id {result['id']} · "
            f"{result.get('medium') or '—'} · {result.get('department') or '—'}"
            f" · {result.get('classification') or '—'}",
            f"  rights: {_rights_label(result.get('public_domain'))} — "
            f"{result.get('license_note') or 'check the object page'}",
        ]
        if result.get("credit_line"):
            lines.append(f"  credit: {result['credit_line']}")
        if result.get("dimensions"):
            lines.append(f"  dimensions: {result['dimensions']}")
        if result.get("image_url"):
            lines.append(f"  image: {result['image_url']}")
        if result.get("object_url"):
            lines.append(f"  object: {result['object_url']}")
        return CliResult("\n".join(lines))
