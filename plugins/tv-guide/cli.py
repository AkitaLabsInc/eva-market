"""CLI for ``eva tv status|schedule|search|show``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import (
    DEFAULT_SCHEDULE_LIMIT,
    DEFAULT_SEARCH_LIMIT,
    TvGuideError,
    TvGuideStore,
)

ROOT_HELP = (
    "Usage: eva tv status [--json]\n"
    "       eva tv schedule [--country US] [--date YYYY-MM-DD] [--genre TEXT]\n"
    "                        [--limit N] [--json]\n"
    "       eva tv search QUERY [--limit N] [--json]\n"
    "       eva tv show SHOW_ID [--json]\n"
    "\n"
    "  status     TVmaze sources, supported-country note, timeout and limits\n"
    "  schedule   TVmaze web/streaming schedule for one date (default today UTC)\n"
    "  search     Search TVmaze shows by name\n"
    "  show       Show details with next/last episode when available\n"
    "\n"
    "tv_schedule uses TVmaze's /schedule/web endpoint: web-channel/streaming listings,\n"
    "not a full cable/broadcast EPG. Country codes are ISO 3166-1 alpha-2 (US, CA, GB;\n"
    "use GB for the United Kingdom). Keyless public API; no API key required.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _format_status(result: Mapping[str, Any]) -> str:
    sources = result.get("sources") or {}
    return "\n".join(
        [
            f"TV Guide — keyless TVmaze API ({result.get('version', '0.1.0')})",
            f"  web schedule: {sources.get('web_schedule', '—')}",
            f"  search:       {sources.get('search', '—')}",
            f"  timeout {result.get('request_timeout_seconds', '—')}s · "
            f"schedule max {result.get('limits', {}).get('max_schedule_limit', 50)} · "
            f"search max {result.get('limits', {}).get('max_search_limit', 20)}",
            "",
            "  " + str(result.get("countries_note") or ""),
            "  " + str(result.get("note") or ""),
        ]
    )


def _format_schedule(result: Mapping[str, Any]) -> str:
    rows = result.get("items") or []
    header = (
        f"TV schedule {result.get('country')} {result.get('date')} — "
        f"{result.get('count', len(rows))} of {result.get('matched', len(rows))} "
        f"web-channel listing(s)"
    )
    lines = [header]
    if not rows:
        lines.append("  No listings returned for this date/country.")
    for item in rows:
        outlet = item.get("channel") or item.get("network") or "—"
        episode = item.get("episode_title") or "—"
        season = item.get("season")
        number = item.get("number")
        label = f"S{season:02d}E{number:02d}" if isinstance(season, int) and isinstance(number, int) else ""
        stamp = item.get("airstamp") or item.get("airtime") or "—"
        suffix = f" · {label}" if label else ""
        lines.append(f"  {stamp}  {item.get('title', '—')} — {episode}{suffix} [{outlet}]")
    if result.get("note"):
        lines.extend(["", str(result["note"])])
    return "\n".join(lines)


def _format_search(result: Mapping[str, Any]) -> str:
    rows = result.get("results") or []
    lines = [
        f"TVmaze show search for {result.get('query')!r}: "
        f"{result.get('count', len(rows))} result(s)"
    ]
    if not rows:
        lines.append("  No shows matched.")
    for show in rows:
        network = show.get("network") or "—"
        status = show.get("status") or "—"
        premiered = show.get("premiered") or "—"
        lines.append(
            f"  #{show.get('id', '—')}  {show.get('name', '—')} · {network} · "
            f"{status} · premiered {premiered}"
        )
    if result.get("note"):
        lines.extend(["", str(result["note"])])
    return "\n".join(lines)


def _format_episode(label: str, episode: Mapping[str, Any] | None) -> str:
    if not episode:
        return f"  {label}: —"
    title = episode.get("episode_title") or "—"
    stamp = episode.get("airstamp") or episode.get("airdate") or "—"
    return f"  {label}: {title} ({stamp})"


def _format_show(result: Mapping[str, Any]) -> str:
    show = result.get("show") or {}
    lines = [
        f"{show.get('name', '—')} (#{show.get('id', result.get('show_id', '—'))})",
        f"  {show.get('type') or '—'} · {show.get('status') or '—'} · "
        f"premiered {show.get('premiered') or '—'} · "
        f"network {show.get('network') or show.get('channel') or '—'}",
        f"  genres: {', '.join(show.get('genres') or []) or '—'}",
    ]
    if show.get("summary_short"):
        lines.append(f"  {show['summary_short']}")
    lines.append(_format_episode("next", result.get("next_episode")))
    lines.append(_format_episode("last", result.get("last_episode")))
    if show.get("url"):
        lines.append(f"  {show['url']}")
    return "\n".join(lines)


def register(plugin) -> None:
    @plugin.cli_command("tv", "TV Guide — TVmaze schedules, search and show details")
    def tv_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "tv status",
        "TVmaze sources, supported countries, timeout and limits",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def tv_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = TvGuideStore(ctx.services).status()
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_status(result))

    @plugin.cli_command(
        "tv schedule",
        "TVmaze web/streaming schedule for a date and country",
        arguments=(
            CliArgument("--country", "ISO 3166-1 alpha-2 country code (default US; GB for UK)"),
            CliArgument("--date", "Date YYYY-MM-DD (default today UTC)"),
            CliArgument("--genre", "Optional case-insensitive genre filter"),
            CliArgument("--limit", "Maximum items (1-50)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def tv_schedule_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            limit = (
                int(args["limit"])
                if args.get("limit") is not None
                else DEFAULT_SCHEDULE_LIMIT
            )
            result = TvGuideStore(ctx.services).schedule(
                country=args.get("country") or "US",
                date=args.get("date"),
                genre=args.get("genre"),
                limit=limit,
            )
        except TvGuideError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_schedule(result))

    @plugin.cli_command(
        "tv search",
        "Search TVmaze shows by name",
        arguments=(
            CliArgument("query", "Show name or partial name"),
            CliArgument("--limit", "Maximum results (1-20)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def tv_search_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        query = args.get("query")
        if not isinstance(query, str) or not query.strip():
            return CliResult("✗ query is required.", 1)
        try:
            limit = (
                int(args["limit"])
                if args.get("limit") is not None
                else DEFAULT_SEARCH_LIMIT
            )
            result = TvGuideStore(ctx.services).search(query=query, limit=limit)
        except TvGuideError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_search(result))

    @plugin.cli_command(
        "tv show",
        "TVmaze show details with next/last episode",
        arguments=(
            CliArgument("show_id", "TVmaze show id"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def tv_show_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        raw_id = args.get("show_id")
        try:
            show_id = int(str(raw_id).strip())
        except (TypeError, ValueError):
            return CliResult("✗ show_id must be a positive TVmaze show id.", 1)
        try:
            result = TvGuideStore(ctx.services).show(show_id=show_id)
        except TvGuideError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_show(result))
