"""CLI for ``eva launch status|upcoming|detail|previous``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import (
    DEFAULT_PREVIOUS_LIMIT,
    DEFAULT_UPCOMING_LIMIT,
    LL2_ATTRIBUTION,
    MAX_PREVIOUS_LIMIT,
    MAX_UPCOMING_LIMIT,
    LaunchDeskError,
    LaunchDeskStore,
)

ROOT_HELP = (
    "Usage: eva launch status [--json]\n"
    "       eva launch upcoming [--limit N] [--provider TEXT] [--country TEXT] [--json]\n"
    "       eva launch detail ID [--json]\n"
    "       eva launch previous [--limit N] [--json]\n"
    "\n"
    "  status    Launch Library 2 base, rate limits, timeout and attribution (no network)\n"
    "  upcoming  Next launches from LL2 (limit 1-15, default 10; local provider/country filters)\n"
    "  detail    Full LL2 details for one launch id (UUID from upcoming)\n"
    "  previous  Recent past launches from LL2 (limit 1-10, default 10)\n"
    "\n"
    "Times are UTC ISO-8601; launch NET times slip frequently, so re-check before a\n"
    "countdown. Production LL2 allows about 15 anonymous requests/hour — configure\n"
    "ll2_base_url for the development API if you need more. HTTP 429 is reported as\n"
    "a rate-limit error.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _unexpected(what: str, exc: BaseException) -> CliResult:
    return CliResult(f"✗ Launch Desk {what} failed ({type(exc).__name__}).", 1)


def _format_status(result: Mapping[str, Any]) -> str:
    rate = result.get("rate_limit") or {}
    prod = rate.get("production") or {}
    dev = rate.get("development") or {}
    lines = [
        f"Launch Desk {result.get('version', '0.1.0')} — base {result.get('base_url', '—')} "
        f"({result.get('base_source', 'production')}"
        f"{', development' if result.get('is_dev') else ''}) · "
        f"timeout {result.get('timeout_seconds', '—')}s",
        f"  production rate limit: ~{prod.get('anonymous_requests_per_hour', 15)} "
        "requests/hour anonymous (HTTP 429 -> rate_limited)",
        f"  development base: {dev.get('base_url', '—')} (no strict limit, may lag)",
        f"  {result.get('attribution', LL2_ATTRIBUTION)}",
    ]
    for note in result.get("notes") or []:
        lines.append(f"  - {note}")
    return "\n".join(lines)


def _format_launch_line(item: Mapping[str, Any]) -> str:
    when = item.get("net_utc") or "NET TBA"
    status = item.get("status") or "status unknown"
    provider = item.get("provider") or "provider unknown"
    rocket = item.get("rocket") or "rocket unknown"
    pad = item.get("pad") or "pad unknown"
    location = item.get("location")
    place = f"{pad}, {location}" if location else pad
    return f"  {when} [{status}] {item.get('name', '—')}\n      {provider} · {rocket} · {place}"


def _format_list(result: Mapping[str, Any], title: str) -> str:
    rows = result.get("results") or []
    query = result.get("query") or {}
    lines = [
        f"{title}: {result.get('count', len(rows))} launch(es) "
        f"(retrieved {result.get('returned_by_api', len(rows))}, "
        f"total {result.get('total_upcoming', result.get('total_previous', '?'))}, "
        f"fetched {result.get('fetched_at')})"
    ]
    filters = []
    if query.get("provider"):
        filters.append(f"provider={query['provider']!r}")
    if query.get("country"):
        filters.append(f"country={query['country']!r}")
    if filters:
        lines.append("  filters: " + " ".join(filters) + f" · matched {result.get('matched', len(rows))}")
    if not rows:
        lines.append("  No launches matched.")
    for item in rows:
        lines.append(_format_launch_line(item))
        if item.get("livestream_url"):
            lines.append(f"      stream: {item['livestream_url']}")
        lines.append(f"      id: {item.get('id', '—')}")
    lines.append("  " + str(result.get("note") or ""))
    return "\n".join(lines)


def _format_detail(result: Mapping[str, Any]) -> str:
    item = result.get("result") or {}
    lines = [f"{item.get('name', '—')} (launch id {item.get('id', '—')})"]
    when = item.get("net_utc") or "NET TBA"
    precision = f" (precision {item['net_precision']})" if item.get("net_precision") else ""
    lines.append(
        f"  NET: {when}{precision}"
        + (f" · unix {item['net_timestamp']}" if item.get("net_timestamp") is not None else "")
    )
    if item.get("window_end_utc") and item.get("window_end_utc") != item.get("net_utc"):
        lines.append(
            f"  window: {item.get('window_start_utc') or '—'} → {item.get('window_end_utc')}"
        )
    lines.append(
        f"  status: {item.get('status') or 'unknown'}"
        + (f" ({item['status_abbrev']})" if item.get("status_abbrev") else "")
    )
    if item.get("status_description"):
        lines.append(f"  {item['status_description']}")
    provider = item.get("provider") or "—"
    if item.get("provider_abbrev"):
        provider += f" ({item['provider_abbrev']})"
    if item.get("provider_country"):
        provider += f" · {item['provider_country']}"
    lines.append(f"  provider: {provider}")
    rocket = item.get("rocket") or "—"
    if item.get("rocket_family"):
        rocket += f" · family {item['rocket_family']}"
    if item.get("rocket_manufacturer"):
        rocket += f" · {item['rocket_manufacturer']}"
    lines.append(f"  rocket: {rocket}")
    pad = item.get("pad") or "—"
    if item.get("pad_country"):
        pad += f" · {item['pad_country']}"
    if item.get("pad_latitude") is not None and item.get("pad_longitude") is not None:
        pad += f" · ({item['pad_latitude']}, {item['pad_longitude']})"
    lines.append(f"  pad: {pad}")
    lines.append(f"  location: {item.get('location') or '—'}")
    mission_bits = [str(item.get("mission_name") or "—")]
    if item.get("mission_type"):
        mission_bits.append(str(item["mission_type"]))
    if item.get("orbit"):
        mission_bits.append(str(item["orbit"]))
    lines.append("  mission: " + " · ".join(mission_bits))
    if item.get("mission_description"):
        lines.append(f"  description: {item['mission_description']}")
    if item.get("program"):
        lines.append("  program: " + ", ".join(item["program"]))
    if item.get("probability") is not None:
        lines.append(f"  probability: {item['probability']}")
    if item.get("weather_concerns"):
        lines.append(f"  weather concerns: {item['weather_concerns']}")
    if item.get("failreason"):
        lines.append(f"  fail reason: {item['failreason']}")
    if item.get("livestream_url"):
        lines.append(f"  stream: {item['livestream_url']}")
    for url in item.get("info_urls") or []:
        lines.append(f"  info: {url}")
    if item.get("webcast_live") is not None:
        lines.append(f"  webcast live: {item['webcast_live']}")
    if item.get("last_updated"):
        lines.append(f"  last updated: {item['last_updated']}")
    lines.append(f"  api url: {item.get('url') or '—'}")
    lines.append("  " + str(result.get("note") or ""))
    return "\n".join(lines)


def register(plugin) -> None:
    @plugin.cli_command(
        "launch", "Launch Desk — rocket launch schedules via Launch Library 2"
    )
    def launch_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "launch status",
        "Launch Library 2 base, rate limits, timeout and attribution (no network)",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def launch_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = LaunchDeskStore(ctx.services).status()
        except LaunchDeskError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("status", exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_status(result))

    @plugin.cli_command(
        "launch upcoming",
        "Upcoming rocket launches from Launch Library 2",
        arguments=(
            CliArgument(
                "--limit",
                f"Max launches (1-{MAX_UPCOMING_LIMIT}, default {DEFAULT_UPCOMING_LIMIT})",
                kind=int,
            ),
            CliArgument("--provider", "Optional provider filter (local, e.g. SpaceX)"),
            CliArgument("--country", "Optional country/location filter (local, e.g. US)"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def launch_upcoming_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = LaunchDeskStore(ctx.services).upcoming(
                limit=args.get("limit"),
                provider=args.get("provider"),
                country=args.get("country"),
            )
        except LaunchDeskError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("upcoming", exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_list(result, "Upcoming launches"))

    @plugin.cli_command(
        "launch detail",
        "Full Launch Library 2 details for one launch id",
        arguments=(
            CliArgument("id", "Launch Library 2 launch id (UUID)"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def launch_detail_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        ident = args.get("id")
        if ident is None or (isinstance(ident, str) and not ident.strip()):
            return CliResult("✗ id is required.", 1)
        try:
            result = LaunchDeskStore(ctx.services).detail(id=ident)
        except LaunchDeskError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("detail", exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_detail(result))

    @plugin.cli_command(
        "launch previous",
        "Recent past rocket launches from Launch Library 2",
        arguments=(
            CliArgument(
                "--limit",
                f"Max launches (1-{MAX_PREVIOUS_LIMIT}, default {DEFAULT_PREVIOUS_LIMIT})",
                kind=int,
            ),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def launch_previous_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = LaunchDeskStore(ctx.services).previous(limit=args.get("limit"))
        except LaunchDeskError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("previous", exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_list(result, "Previous launches"))
