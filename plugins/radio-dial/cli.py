"""CLI for ``eva radio status|search|top|station``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import (
    DEFAULT_SEARCH_LIMIT,
    DEFAULT_TOP_LIMIT,
    RadioDialStore,
    RadioError,
)

ROOT_HELP = (
    "Usage: eva radio status [--json]\n"
    "       eva radio search [QUERY] [--country XX] [--tag TAG] [--language LANG]\n"
    "                          [--limit N] [--json]\n"
    "       eva radio top [--country XX] [--limit N] [--json]\n"
    "       eva radio station UUID [--json]\n"
    "\n"
    "  status    Radio Browser base URL, mirrors, timeout and limits (no network)\n"
    "  search    Search stations by name, country code, tag and language\n"
    "  top       Most-clicked stations, optionally filtered by country\n"
    "  station   Station details and a validated stream URL\n"
    "\n"
    "Keyless community Radio Browser API (default https://all.api.radio-browser.info).\n"
    "Stations are community-maintained and may be offline or geo-restricted. This CLI\n"
    "returns stream URLs for your own player; it never proxies or plays audio.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _format_station_row(station: Mapping[str, Any]) -> str:
    extras = []
    if station.get("countrycode"):
        extras.append(str(station["countrycode"]))
    if station.get("codec"):
        extras.append(str(station["codec"]))
    if station.get("bitrate"):
        extras.append(f"{station['bitrate']} kbps")
    suffix = f" ({', '.join(extras)})" if extras else ""
    return (
        f"  {station.get('name', '—')}{suffix} · clicks {station.get('clickcount', 0)} · "
        f"votes {station.get('votes', 0)} · {station.get('uuid', '—')}"
    )


def _format_status(result: Mapping[str, Any]) -> str:
    return "\n".join(
        [
            f"Radio Dial — keyless Radio Browser directory ({result.get('version', '0.1.0')})",
            f"  base_url: {result.get('base_url', '—')}",
            f"  timeout {result.get('request_timeout_seconds', '—')}s · "
            f"max limit {result.get('limits', {}).get('max_limit', 50)}",
            f"  mirrors: {', '.join(result.get('mirrors') or []) or '—'}",
            "",
            "  " + str(result.get("mirrors_note") or ""),
            "  " + str(result.get("note") or ""),
        ]
    )


def _format_search(result: Mapping[str, Any]) -> str:
    rows = result.get("stations") or []
    filters = []
    for key in ("query", "country", "tag", "language"):
        if result.get(key):
            filters.append(f"{key}={result[key]}")
    label = ", ".join(filters) if filters else "no filters"
    lines = [f"Radio stations ({label}): {result.get('count', len(rows))} result(s)"]
    if not rows:
        lines.append("  No stations matched.")
    lines.extend(_format_station_row(row) for row in rows)
    if result.get("note"):
        lines.extend(["", str(result["note"])])
    return "\n".join(lines)


def _format_top(result: Mapping[str, Any]) -> str:
    rows = result.get("stations") or []
    scope = f" in {result['country']}" if result.get("country") else ""
    lines = [f"Top radio stations{scope}: {result.get('count', len(rows))} result(s)"]
    if not rows:
        lines.append("  No stations returned.")
    for index, row in enumerate(rows, start=1):
        lines.append(f"{index}. {_format_station_row(row).strip()}")
    if result.get("note"):
        lines.extend(["", str(result["note"])])
    return "\n".join(lines)


def _format_station(result: Mapping[str, Any]) -> str:
    station = result.get("station") or {}
    lines = [
        f"{station.get('name', '—')} ({station.get('uuid', result.get('uuid', '—'))})",
        f"  country: {station.get('country') or '—'} ({station.get('countrycode') or '—'}) · "
        f"language: {station.get('language') or '—'}",
        f"  tags: {station.get('tags') or '—'}",
        f"  codec: {station.get('codec') or '—'} · bitrate: {station.get('bitrate', 0)} kbps · "
        f"votes {station.get('votes', 0)} · clicks {station.get('clickcount', 0)}",
        f"  stream: {station.get('stream_url') or '— (no valid http/https URL)'}",
    ]
    if station.get("homepage"):
        lines.append(f"  homepage: {station['homepage']}")
    if station.get("favicon"):
        lines.append(f"  favicon: {station['favicon']}")
    if result.get("note"):
        lines.extend(["", str(result["note"])])
    return "\n".join(lines)


def register(plugin) -> None:
    @plugin.cli_command("radio", "Radio Dial — Radio Browser station directory")
    def radio_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "radio status",
        "Radio Browser base URL, mirrors, timeout and limits",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def radio_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = RadioDialStore(ctx.services).status()
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_status(result))

    @plugin.cli_command(
        "radio search",
        "Search Radio Browser stations",
        arguments=(
            CliArgument("query", "Optional station name text", optional=True),
            CliArgument("--country", "ISO 3166-1 alpha-2 country code (e.g. US, CA, GB)"),
            CliArgument("--tag", "Tag/genre filter (e.g. jazz)"),
            CliArgument("--language", "Station language filter (e.g. english)"),
            CliArgument("--limit", "Maximum stations (1-50)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def radio_search_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            limit = (
                int(args["limit"])
                if args.get("limit") is not None
                else DEFAULT_SEARCH_LIMIT
            )
            result = RadioDialStore(ctx.services).search(
                query=args.get("query"),
                country=args.get("country"),
                tag=args.get("tag"),
                language=args.get("language"),
                limit=limit,
            )
        except RadioError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_search(result))

    @plugin.cli_command(
        "radio top",
        "Most-clicked Radio Browser stations",
        arguments=(
            CliArgument("--country", "Optional ISO 3166-1 alpha-2 country code"),
            CliArgument("--limit", "Maximum stations (1-50)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def radio_top_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            limit = (
                int(args["limit"])
                if args.get("limit") is not None
                else DEFAULT_TOP_LIMIT
            )
            result = RadioDialStore(ctx.services).top(
                country=args.get("country"), limit=limit
            )
        except RadioError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_top(result))

    @plugin.cli_command(
        "radio station",
        "Radio Browser station details and stream URL",
        arguments=(
            CliArgument("uuid", "Radio Browser station UUID"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def radio_station_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        uuid = args.get("uuid")
        if not isinstance(uuid, str) or not uuid.strip():
            return CliResult("✗ uuid is required.", 1)
        try:
            result = RadioDialStore(ctx.services).station(uuid=uuid)
        except RadioError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_station(result))
