"""CLI for ``eva music status|search|artist|releases``."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import (
    DEFAULT_LIMIT,
    VERIFIED_ON,
    MusicError,
    artist,
    releases,
    search,
    status,
)

ROOT_HELP = (
    "Usage: eva music status [--json]\n"
    "       eva music search <query> [--entity artist|release|recording] "
    "[--limit N] [--json]\n"
    "       eva music artist <mbid> [--json]\n"
    "       eva music releases <query> [--limit N] [--json]\n"
    "\n"
    "Music metadata from MusicBrainz (requests paced >=1.1s apart with a\n"
    "meaningful User-Agent) and Cover Art Archive URL construction. Core\n"
    "MusicBrainz data is CC0; cover art images are copyrighted by their\n"
    "respective owners. Cite MBIDs and credit MusicBrainz."
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _unexpected(what: str, exc: Exception) -> CliResult:
    return CliResult(
        f"✗ unexpected {what} error ({type(exc).__name__}): {exc}", 1
    )


def _life_span_text(span: Any) -> str:
    if not isinstance(span, dict):
        return "—"
    begin = span.get("begin") or "?"
    end = span.get("end") or ("?" if span.get("ended") else "")
    return f"{begin}–{end}" if end else str(begin)


def register(plugin) -> None:
    @plugin.cli_command(
        "music", "Music metadata via MusicBrainz and Cover Art Archive URLs"
    )
    def music_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "music status",
        "Show music desk sources, rate limit, timeout and attribution",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def music_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = status(ctx.services)
        except MusicError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("status", exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(
            f"Music desk: keyless · sources musicbrainz,cover_art_archive · "
            f"timeout {result['timeout_seconds']}s · pacing "
            f"{result['rate_limit']['min_interval_seconds']:.1f}s · limits "
            f"{result['limits']['default_limit']}/{result['limits']['max_limit']}"
            f" · verified {VERIFIED_ON} · MusicBrainz core data CC0; cover art "
            "copyright its owners"
        )

    @plugin.cli_command(
        "music search",
        "Search MusicBrainz artists, releases or recordings",
        arguments=(
            CliArgument("query", "Search text (e.g. 'Miles Davis')"),
            CliArgument(
                "--entity", "artist|release|recording (default artist)"
            ),
            CliArgument(
                "--limit", "Maximum results (1-25, default 10)", kind=int
            ),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def music_search_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = search(
                ctx.services,
                args.get("query") or "",
                entity=args.get("entity") or "artist",
                limit=int(args["limit"])
                if args.get("limit") is not None
                else DEFAULT_LIMIT,
            )
        except MusicError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("search", exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"MusicBrainz {result['entity']} search '{result['query']}': "
            f"{result['count']} result(s) of {result['total']}"
        ]
        for item in result["results"]:
            if item["entity"] == "artist":
                line = (
                    f"  [artist] {item['name']} — {item['type'] or '—'}"
                    f" · {item['country'] or '—'}"
                    f" · {item['disambiguation'] or '—'}"
                    f" · mbid {item['mbid']}"
                )
            elif item["entity"] == "release":
                line = (
                    f"  [release] {item['title']} — {item['artist'] or '—'}"
                    f" · {item['type'] or '—'} · {item['date'] or '—'}"
                    f" · {item['status'] or '—'} · mbid {item['mbid']}"
                )
            else:
                line = (
                    f"  [recording] {item['title']} — {item['artist'] or '—'}"
                    f" · {item['date'] or '—'}"
                    f" · {item['length_ms'] or '—'} ms · mbid {item['mbid']}"
                )
            lines.append(line)
        if not result["results"]:
            lines.append("No results.")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "music artist",
        "Look up a MusicBrainz artist and release groups",
        arguments=(
            CliArgument("mbid", "MusicBrainz artist MBID (UUID)"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def music_artist_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = artist(ctx.services, args.get("mbid") or "")
        except MusicError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("artist", exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"{result['name']} ({result['type'] or '—'}) · "
            f"{result['country'] or '—'} · {result['area'] or '—'} · "
            f"active {_life_span_text(result['life_span'])} · mbid "
            f"{result['mbid']}",
        ]
        if result.get("disambiguation"):
            lines.append(str(result["disambiguation"]))
        lines.append(
            f"Release groups ({result['release_groups_count']} shown):"
        )
        for group in result["release_groups"]:
            lines.append(
                f"  {group['date'] or '—'} · {group['title']} "
                f"({group['type'] or '—'}) · mbid {group['mbid']}"
            )
            if group.get("cover_url"):
                lines.append(f"     cover: {group['cover_url']}")
        if result.get("url_rels"):
            lines.append("Links:")
            for rel in result["url_rels"]:
                lines.append(f"  {rel.get('type') or 'link'}: {rel['url']}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "music releases",
        "Search MusicBrainz release groups with Cover Art Archive URLs",
        arguments=(
            CliArgument("query", "Release-group search text"),
            CliArgument(
                "--limit", "Maximum results (1-25, default 10)", kind=int
            ),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def music_releases_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = releases(
                ctx.services,
                args.get("query") or "",
                limit=int(args["limit"])
                if args.get("limit") is not None
                else DEFAULT_LIMIT,
            )
        except MusicError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("releases", exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"MusicBrainz release groups '{result['query']}': "
            f"{result['count']} result(s) of {result['total']}"
        ]
        for item in result["results"]:
            lines.append(
                f"  {item['title']} — {item['artist'] or '—'}"
                f" · {item['primary_type'] or '—'}"
                f" · {item['first_release_date'] or '—'}"
                f" · mbid {item['mbid']}"
            )
            if item.get("cover_url"):
                lines.append(f"     cover: {item['cover_url']}")
        if not result["results"]:
            lines.append("No results.")
        return CliResult("\n".join(lines))
