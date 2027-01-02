"""CLI for ``eva podcast status|search|episodes|trending``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import (
    APPLE_TERMS_URL,
    MAX_LIMIT,
    PODCAST_INDEX_TOS_URL,
    PodcastError,
    PodcastStore,
)

ROOT_HELP = (
    "Usage: eva podcast status [--json]\n"
    "       eva podcast search QUERY [--limit N] [--json]\n"
    "       eva podcast episodes FEED_URL [--limit N] [--json]\n"
    "       eva podcast episodes --id PODCAST_ID [--limit N] [--json]\n"
    "       eva podcast trending [--limit N] [--json]\n"
    "\n"
    "  status     Providers, credentials, limits and attribution (no network)\n"
    "  search     Discover podcasts via Apple iTunes Search (Podcast Index\n"
    "             results are merged when credentials are configured)\n"
    "  episodes   Latest episodes from a podcast RSS feed (feed_url or Apple id)\n"
    "  trending   Trending podcasts from Podcast Index (requires key + secret)\n"
    "\n"
    "Apple iTunes Search is keyless. Podcast Index is optional: set both\n"
    "podcast_index_api_key and podcast_index_api_secret, or PODCASTINDEX_API_KEY\n"
    "and PODCASTINDEX_API_SECRET. Podcast Index terms:\n"
    f"{PODCAST_INDEX_TOS_URL}\n"
    "Feeds may be private/404; audio is never downloaded.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _dash(value: Any) -> str:
    return "—" if value in (None, "", []) else str(value)


def _fmt_duration(seconds: Any) -> str:
    if not isinstance(seconds, int) or isinstance(seconds, bool) or seconds < 0:
        return "—"
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def _format_status(result: Mapping[str, Any]) -> str:
    configured = result.get("podcast_index_configured")
    pi_state = (
        f"configured ({result.get('providers', {}).get('podcast_index', {}).get('credential_source')})"
        if configured
        else "not configured (optional)"
    )
    limits = result.get("limits") or {}
    return (
        f"Podcast Scout: Apple iTunes keyless ✓ · Podcast Index {pi_state} · "
        f"timeout {result.get('timeout_seconds')}s · limit ≤ {limits.get('search_limit_max')}\n"
        f"  Apple: {APPLE_TERMS_URL}\n"
        f"  Podcast Index: {PODCAST_INDEX_TOS_URL}\n"
        "  No audio downloads; feed URLs must be http/https and feeds are capped at 4 MiB."
    )


def _format_search(result: Mapping[str, Any]) -> str:
    header = (
        f"Podcast Scout: {result.get('count', 0)} result(s) for "
        f"{result.get('query')!r} (limit {result.get('limit')})"
    )
    rows = result.get("results") or []
    if not rows:
        lines = [header]
        for note in result.get("notes") or []:
            lines.append("  " + str(note))
        lines.append("  " + str(result.get("attribution") or ""))
        return "\n".join(line for line in lines if line.strip())
    lines = [header]
    for row in rows:
        line = f"  - {_dash(row.get('title'))} — {_dash(row.get('artist'))}"
        bits = []
        if row.get("genres"):
            bits.append(", ".join(str(g) for g in row["genres"]))
        if row.get("episode_count") is not None:
            bits.append(f"{row['episode_count']} episodes")
        if row.get("source"):
            bits.append(str(row["source"]))
        if bits:
            line += " · " + " · ".join(bits)
        if row.get("feed_url"):
            line += f"\n      feed: {row['feed_url']}"
        lines.append(line)
    for note in result.get("notes") or []:
        lines.append("  " + str(note))
    lines.append("  " + str(result.get("attribution") or ""))
    return "\n".join(line for line in lines if line.strip())


def _format_episodes(result: Mapping[str, Any]) -> str:
    title = result.get("podcast_title") or "(untitled feed)"
    header = (
        f"Podcast Scout: {title} — {result.get('count', 0)} of "
        f"{result.get('total_items', 0)} episode(s) from {result.get('feed_url')}"
    )
    rows = result.get("episodes") or []
    if not rows:
        return f"{header}\n  No episodes with titles were parsed from this feed."
    lines = [header]
    for row in rows:
        when = _dash(row.get("published"))
        duration = _fmt_duration(row.get("duration_seconds"))
        lines.append(f"  - {when} — {_dash(row.get('title'))} ({duration})")
        if row.get("audio_url"):
            lines.append(f"      audio: {row['audio_url']}")
    for note in result.get("notes") or []:
        lines.append("  " + str(note))
    lines.append("  " + str(result.get("attribution") or ""))
    return "\n".join(line for line in lines if line.strip())


def _format_trending(result: Mapping[str, Any]) -> str:
    header = (
        f"Podcast Scout: {result.get('count', 0)} trending podcast(s) "
        f"(limit {result.get('limit')})"
    )
    rows = result.get("results") or []
    if not rows:
        return f"{header}\n  No trending feeds returned."
    lines = [header]
    for row in rows:
        line = f"  - {_dash(row.get('title'))} — {_dash(row.get('artist'))}"
        if row.get("trend_score") is not None:
            line += f" · trend #{row['trend_score']}"
        if row.get("feed_url"):
            line += f"\n      feed: {row['feed_url']}"
        lines.append(line)
    lines.append("  " + str(result.get("attribution") or ""))
    return "\n".join(line for line in lines if line.strip())


def register(plugin) -> None:
    @plugin.cli_command("podcast", "Podcast Scout — podcast discovery and RSS episodes")
    def podcast_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "podcast status",
        "Providers, credentials, limits and attribution (no network)",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def podcast_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = PodcastStore(ctx.services).status()
        except PodcastError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(
                f"✗ Podcast Scout status failed ({type(exc).__name__}).", 1
            )
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_status(result))

    @plugin.cli_command(
        "podcast search",
        "Discover podcasts (Apple iTunes Search, optional Podcast Index merge)",
        arguments=(
            CliArgument("query", "Search terms"),
            CliArgument(
                "--limit", f"Max results (1-{MAX_LIMIT}, default 10)", kind=int
            ),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def podcast_search_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = PodcastStore(ctx.services).search(
                args.get("query"), limit=args.get("limit")
            )
        except PodcastError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(
                f"✗ Podcast Scout search failed ({type(exc).__name__}).", 1
            )
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_search(result))

    @plugin.cli_command(
        "podcast episodes",
        "Latest episodes from a podcast RSS feed (feed URL or Apple id)",
        arguments=(
            CliArgument(
                "feed_url", "RSS feed URL (omit when using --id)", optional=True
            ),
            CliArgument(
                "--id", "Numeric Apple Podcasts collection id", kind=str
            ),
            CliArgument(
                "--limit", f"Max episodes (1-{MAX_LIMIT}, default 10)", kind=int
            ),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def podcast_episodes_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = PodcastStore(ctx.services).episodes(
                feed_url=args.get("feed_url"),
                podcast_id=args.get("id"),
                limit=args.get("limit"),
            )
        except PodcastError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(
                f"✗ Podcast Scout episode lookup failed ({type(exc).__name__}).", 1
            )
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_episodes(result))

    @plugin.cli_command(
        "podcast trending",
        "Trending podcasts from Podcast Index (requires API key and secret)",
        arguments=(
            CliArgument(
                "--limit", f"Max results (1-{MAX_LIMIT}, default 10)", kind=int
            ),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def podcast_trending_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = PodcastStore(ctx.services).trending(limit=args.get("limit"))
        except PodcastError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(
                f"✗ Podcast Scout trending failed ({type(exc).__name__}).", 1
            )
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_trending(result))
