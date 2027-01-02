"""CLI for ``eva iptv status|search|countries|channel|streams``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import (
    DEFAULT_COUNTRIES_LIMIT,
    DEFAULT_SEARCH_LIMIT,
    MAX_COUNTRIES_LIMIT,
    MAX_SEARCH_LIMIT,
    GuideError,
    GuideStore,
)

ROOT_HELP = (
    "Usage: eva iptv status [--json]\n"
    "       eva iptv search [--query TEXT] [--country CC] [--category CAT]\n"
    "                       [--limit N] [--refresh] [--json]\n"
    "       eva iptv countries [--limit N] [--refresh] [--json]\n"
    "       eva iptv channel (--channel-id ID | --name NAME) [--country CC]\n"
    "                        [--refresh] [--json]\n"
    "       eva iptv streams (--channel-id ID | --query TEXT) [--country CC]\n"
    "                        [--category CAT] [--limit N] [--refresh] [--json]\n"
    "\n"
    "  status     Sources, cache state/age, dataset counts and notes (no network)\n"
    "  search     Search live TV channels by query, ISO2 country and/or category\n"
    "  countries  List IPTV-org countries with cached playlist counts\n"
    "  channel    One channel's detail and all its listed stream links (id or exact name)\n"
    "  streams    Resolve multiple stream links for a channel or a search\n"
    "\n"
    "  --channel-id also accepts --id. Country GB is accepted as an alias for UK.\n"
    "\n"
    "IPTV-org (https://iptv-org.github.io/) is a keyless public directory of\n"
    "publicly available live TV stream links, cached locally with cache_ttl_hours\n"
    "(default 24). Stream links are returned only — the plugin never fetches or\n"
    "proxies video. Many streams are unofficial, geo-restricted, offline or low\n"
    "quality; respect broadcaster rights, terms of service and local law.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _age_text(info: Mapping[str, Any]) -> str:
    if not info.get("present", True):
        return "missing"
    if info.get("state") == "fresh":
        hours = info.get("age_hours")
        suffix = f" (~{hours} h old)" if hours is not None else ""
        return f"fresh{suffix}"
    if info.get("state") == "stale":
        hours = info.get("age_hours")
        suffix = f" (~{hours} h old, stale)" if hours is not None else " (stale)"
        return f"cached{suffix}"
    return str(info.get("state") or "missing")


def _format_status(result: Mapping[str, Any]) -> str:
    cache = result.get("cache") or {}
    meta = cache.get("metadata") or {}
    global_info = cache.get("global_playlist") or {}
    playlists = cache.get("country_playlists") or {}
    settings = result.get("settings") or {}
    lines = [
        "IPTV Guide — IPTV-org free public live TV directory (keys: none)",
        f"  Metadata: {_age_text(meta)} · countries={meta.get('countries') or '—'} · "
        f"categories={meta.get('categories') or '—'}",
        f"  Global playlist (index.m3u): {_age_text(global_info)} · "
        f"entries={global_info.get('entries') or '—'} · skipped={global_info.get('skipped') if global_info.get('skipped') is not None else '—'}",
        f"  Country playlists cached: {playlists.get('cached', 0)} "
        f"(fresh {playlists.get('fresh', 0)}, not found {playlists.get('not_found', 0)}, "
        f"entries {playlists.get('total_entries', 0)})",
    ]
    items = playlists.get("items") or []
    if items:
        shown = " ".join(
            f"{item.get('code')}={item.get('entries') if not item.get('not_found') else '404'}"
            for item in items[:12]
        )
        if len(items) > 12:
            shown += f" … +{len(items) - 12}"
        lines.append(f"  Cached: {shown}")
    lines.append(
        f"  Cache: {cache.get('dir', '—')} · TTL {settings.get('cache_ttl_hours', '—')} h · "
        f"timeout {settings.get('request_timeout_seconds', '—')} s · "
        f"max results {settings.get('max_results', '—')} · "
        f"include_adult={settings.get('include_adult')}"
    )
    lines.append("")
    lines.append(
        "  Links only — IPTV-org indexes publicly available streams; many are unofficial, "
        "geo-restricted, offline or low quality. Respect broadcaster rights and local law."
    )
    return "\n".join(lines)


def _format_search(result: Mapping[str, Any]) -> str:
    rows = result.get("results") or []
    scope = result.get("scope")
    scope_text = f"country {result.get('country')}" if scope == "country" else "global playlist"
    header = (
        f"IPTV-org channels: {result.get('returned', len(rows))} returned of "
        f"{result.get('matched', len(rows))} matched ({result.get('streams_matched', 0)} streams) "
        f"· {scope_text} · limit {result.get('limit', '—')}"
    )
    lines = [header]
    if not rows and any("404" in str(note) for note in (result.get("notes") or [])):
        lines.append("  IPTV-org publishes no playlist for that country (HTTP 404).")
    elif not rows:
        lines.append("  No channels matched.")
    for row in rows:
        parts = [f"{row.get('name') or '—'} ({row.get('channel_id') or '—'})"]
        if row.get("country"):
            parts.append(str(row["country"]))
        if row.get("category"):
            parts.append(str(row["category"]))
        if row.get("quality"):
            parts.append(str(row["quality"]))
        parts.append(f"{row.get('stream_count', 1)} stream(s)")
        lines.append("  " + " · ".join(parts))
        lines.append(f"    {row.get('stream_url')}")
        notes = row.get("source_notes") or []
        if notes:
            lines.append(f"    notes: {'; '.join(str(note) for note in notes)}")
    if result.get("truncated"):
        lines.append(f"  … truncated at limit {result.get('limit')}")
    cache = result.get("cache") or {}
    lines.append(
        f"  cache: {cache.get('state', '—')} · fetched {cache.get('fetched_at') or '—'} · "
        f"age {cache.get('age_hours', '—')} h"
    )
    return "\n".join(lines)


def _format_countries(result: Mapping[str, Any]) -> str:
    rows = result.get("countries") or []
    lines = [
        f"IPTV-org countries: {result.get('returned', len(rows))} of {result.get('total', len(rows))} "
        f"(limit {result.get('limit', '—')})"
    ]
    for row in rows:
        line = f"  {row.get('code', '—')} {row.get('name', '—')}"
        if row.get("flag"):
            line += f" {row['flag']}"
        langs = row.get("languages") or []
        if langs:
            line += f" · langs {','.join(str(lang) for lang in langs)}"
        if row.get("cached"):
            if row.get("playlist_not_found"):
                line += " · playlist not found (404)"
            else:
                line += f" · cached {row.get('channel_count')} channels"
        lines.append(line)
        lines.append(f"    {row.get('playlist_url')}")
    if result.get("truncated"):
        lines.append(f"  … truncated at limit {result.get('limit')}")
    return "\n".join(lines)


def _format_channel(result: Mapping[str, Any]) -> str:
    lines = [
        f"{result.get('name', '—')} ({result.get('channel_id') or '—'}) — "
        f"{result.get('country') or '—'} {result.get('country_name') or ''} · "
        f"{','.join(result.get('categories') or []) or 'no category'} · "
        f"{result.get('stream_count', 0)} stream(s)"
    ]
    for index, stream in enumerate(result.get("streams") or [], start=1):
        parts = [f"{index}. {stream.get('stream_url')}"]
        if stream.get("quality"):
            parts.append(str(stream["quality"]))
        if stream.get("feed"):
            parts.append(f"feed {stream['feed']}")
        headers = [
            name
            for name in ("http_user_agent", "http_referrer")
            if stream.get(name)
        ]
        if headers:
            parts.append("headers: " + ", ".join(headers))
        lines.append("  " + " · ".join(parts))
        notes = stream.get("source_notes") or []
        if notes:
            lines.append(f"     notes: {'; '.join(str(note) for note in notes)}")
    if result.get("other_matches"):
        lines.append(f"  other channels with this name: {', '.join(result['other_matches'])}")
    return "\n".join(lines)


def _format_streams(result: Mapping[str, Any]) -> str:
    rows = result.get("streams") or []
    lines = [
        f"IPTV-org streams: {result.get('returned', len(rows))} returned of "
        f"{result.get('matched', len(rows))} matched across {result.get('matched_channels', 0)} "
        f"channel(s) · limit {result.get('limit', '—')}"
    ]
    if not rows:
        lines.append("  No stream links matched.")
    for index, row in enumerate(rows, start=1):
        parts = [
            f"{index}. {row.get('name') or '—'} ({row.get('channel_id') or '—'}, {row.get('country') or '—'})",
            str(row.get("stream_url")),
        ]
        if row.get("quality"):
            parts.append(str(row["quality"]))
        if row.get("feed"):
            parts.append(f"feed {row['feed']}")
        lines.append("  " + " · ".join(parts))
        notes = row.get("source_notes") or []
        if notes:
            lines.append(f"     notes: {'; '.join(str(note) for note in notes)}")
    if result.get("truncated"):
        lines.append(f"  … truncated at limit {result.get('limit')}")
    return "\n".join(lines)


def register(plugin) -> None:
    @plugin.cli_command("iptv", "IPTV Guide — IPTV-org free public live TV directory")
    def iptv_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "iptv status",
        "IPTV Guide sources, cache state/age and dataset counts (no network)",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def iptv_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = GuideStore(ctx.services).status()
        except GuideError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"iptv status failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_status(result))

    @plugin.cli_command(
        "iptv search",
        "Search IPTV-org live TV channels by query, country and/or category",
        arguments=(
            CliArgument("--query", "Channel name or id text (all words must match)"),
            CliArgument("--country", "ISO2 country code (GB accepted for UK)"),
            CliArgument("--category", "IPTV-org category id, e.g. news, sports, music"),
            CliArgument(
                "--limit",
                f"Maximum channels (1-{MAX_SEARCH_LIMIT}, default {DEFAULT_SEARCH_LIMIT})",
                kind=int,
                default=DEFAULT_SEARCH_LIMIT,
            ),
            CliArgument("--refresh", "Ignore cached metadata/playlist and refetch", flag=True),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def iptv_search_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = GuideStore(ctx.services).search(
                query=args.get("query"),
                country=args.get("country"),
                category=args.get("category"),
                limit=args.get("limit", DEFAULT_SEARCH_LIMIT),
                refresh=bool(args.get("refresh")),
            )
        except GuideError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"iptv search failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_search(result))

    @plugin.cli_command(
        "iptv countries",
        "List IPTV-org countries with cached playlist counts",
        arguments=(
            CliArgument(
                "--limit",
                f"Maximum countries (1-{MAX_COUNTRIES_LIMIT}, default {DEFAULT_COUNTRIES_LIMIT})",
                kind=int,
                default=DEFAULT_COUNTRIES_LIMIT,
            ),
            CliArgument("--refresh", "Ignore cached metadata and refetch", flag=True),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def iptv_countries_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = GuideStore(ctx.services).countries(
                limit=args.get("limit", DEFAULT_COUNTRIES_LIMIT),
                refresh=bool(args.get("refresh")),
            )
        except GuideError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"iptv countries failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_countries(result))

    @plugin.cli_command(
        "iptv channel",
        "Show one channel's detail and all its listed stream links",
        arguments=(
            CliArgument(
                "--channel-id",
                "IPTV-org channel id (e.g. Fox.us), optional @feed",
                aliases=("--id",),
            ),
            CliArgument("--name", "Exact channel name (case-insensitive)"),
            CliArgument("--country", "ISO2 country code (GB accepted for UK)"),
            CliArgument("--refresh", "Ignore cached metadata/playlist and refetch", flag=True),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def iptv_channel_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        channel_id = args.get("channel_id") or args.get("id")
        name = args.get("name")
        if not channel_id and not name:
            return CliResult("✗ --channel-id or --name is required.", 1)
        try:
            result = GuideStore(ctx.services).channel(
                channel_id=channel_id,
                name=name,
                country=args.get("country"),
                refresh=bool(args.get("refresh")),
            )
        except GuideError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"iptv channel failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_channel(result))

    @plugin.cli_command(
        "iptv streams",
        "Resolve multiple IPTV-org stream links for a channel or search",
        arguments=(
            CliArgument(
                "--channel-id",
                "IPTV-org channel id, optional @feed",
                aliases=("--id",),
            ),
            CliArgument("--query", "Search text for channels when --channel-id is omitted"),
            CliArgument("--country", "ISO2 country code (GB accepted for UK)"),
            CliArgument("--category", "IPTV-org category id filter"),
            CliArgument(
                "--limit",
                f"Maximum streams (1-{MAX_SEARCH_LIMIT}, default {DEFAULT_SEARCH_LIMIT})",
                kind=int,
                default=DEFAULT_SEARCH_LIMIT,
            ),
            CliArgument("--refresh", "Ignore cached metadata/playlist and refetch", flag=True),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def iptv_streams_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        channel_id = args.get("channel_id") or args.get("id")
        query = args.get("query")
        if not channel_id and not query:
            return CliResult("✗ --channel-id or --query is required.", 1)
        try:
            result = GuideStore(ctx.services).streams(
                channel_id=channel_id,
                query=query,
                country=args.get("country"),
                category=args.get("category"),
                limit=args.get("limit", DEFAULT_SEARCH_LIMIT),
                refresh=bool(args.get("refresh")),
            )
        except GuideError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"iptv streams failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_streams(result))
