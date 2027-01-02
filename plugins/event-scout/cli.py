"""CLI for ``eva event status|search|detail|venues``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import (
    DEFAULT_LIMIT,
    KEY_SIGNUP_URL,
    MAX_LIMIT,
    EventError,
    EventStore,
)

ROOT_HELP = (
    "Usage: eva event status [--json]\n"
    "       eva event search [--keyword TEXT] [--city CITY] [--state CODE]\n"
    "                         [--country CODE] [--classification NAME]\n"
    "                         [--start-date YYYY-MM-DD] [--end-date YYYY-MM-DD]\n"
    "                         [--limit N] [--page N] [--json]\n"
    "       eva event detail --id ID [--json]\n"
    "       eva event venues [--keyword TEXT] [--city CITY] [--limit N]\n"
    "                         [--page N] [--json]\n"
    "\n"
    "  status   Ticketmaster key configuration, endpoints and limits\n"
    "  search   Live events (concerts, sports, theatre) sorted by date\n"
    "  detail   One event by its Ticketmaster id\n"
    "  venues   Venues by keyword and/or city\n"
    "\n"
    "Requires a free Ticketmaster Discovery API key: ticketmaster_api_key setting or\n"
    "TICKETMASTER_API_KEY environment variable (register at\n"
    f"{KEY_SIGNUP_URL}). Event data may change or be cancelled; confirm on the\n"
    "official venue or ticket link. Ticketmaster terms and attribution apply.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _fmt_price(price: Mapping[str, Any]) -> str:
    minimum = price.get("min")
    maximum = price.get("max")
    currency = price.get("currency") or ""
    if minimum is not None and maximum is not None and minimum != maximum:
        amount = f"{minimum}–{maximum}"
    elif minimum is not None:
        amount = str(minimum)
    elif maximum is not None:
        amount = str(maximum)
    else:
        amount = "price TBA"
    return f"{amount} {currency}".strip()


def _format_event_line(event: Mapping[str, Any], indent: str = "  - ") -> str:
    when = str(event.get("date_local") or "Date TBA")
    if event.get("time_local"):
        when += f" {event['time_local']}"
    name = str(event.get("name") or "Untitled event")
    bits = [f"{when} — {name}"]
    if event.get("classification"):
        bits.append(str(event["classification"]))
    if event.get("status"):
        bits.append(str(event["status"]))
    line = indent + " · ".join(bits)
    venue = event.get("venue")
    if isinstance(venue, Mapping):
        place_bits = [
            str(part)
            for part in (
                venue.get("name"),
                venue.get("city"),
                venue.get("state"),
                venue.get("country"),
            )
            if part
        ]
        if place_bits:
            line += "\n      venue: " + ", ".join(place_bits)
    price = event.get("price_range")
    if isinstance(price, Mapping):
        line += "\n      price: " + _fmt_price(price)
    if event.get("url"):
        line += f"\n      tickets: {event['url']}"
    return line


def _format_query(query: Mapping[str, Any]) -> str:
    parts = []
    for key in (
        "keyword",
        "city",
        "state",
        "country",
        "classification",
        "start_date",
        "end_date",
    ):
        if query.get(key):
            parts.append(f"{key}={query[key]}")
    parts.append(f"limit={query.get('limit')}")
    parts.append(f"page={query.get('page')}")
    return ", ".join(parts)


def _format_status(result: Mapping[str, Any]) -> str:
    if result.get("key_configured"):
        key_state = f"key configured ({result.get('key_source')})"
    else:
        key_state = (
            "API key not configured — set ticketmaster_api_key or "
            f"TICKETMASTER_API_KEY (free key: {KEY_SIGNUP_URL})"
        )
    settings = result.get("settings") or {}
    limits = result.get("limits") or {}
    return (
        f"Event Scout: {key_state} · base {result.get('base_url')} · "
        f"timeout {settings.get('request_timeout_seconds')}s · "
        f"limit ≤ {limits.get('search_limit_max')} · "
        f"deep paging limit*page < {limits.get('deep_paging_max_items')}"
    )


def _format_search(result: Mapping[str, Any]) -> str:
    query = result.get("query") or {}
    header = (
        f"Event Scout: {result.get('count', 0)} event(s) "
        f"[{_format_query(query)}] (fetched {result.get('fetched_at')})"
    )
    events = result.get("events") or []
    if not events:
        return f"{header}\n  {result.get('note') or 'No events matched this search.'}"
    lines = [header]
    for event in events:
        lines.append(_format_event_line(event))
    lines.append("  " + str(result.get("attribution") or ""))
    lines.append("  " + str(result.get("note") or ""))
    return "\n".join(lines)


def _format_detail(result: Mapping[str, Any]) -> str:
    event = result.get("event") or {}
    when = str(event.get("date_local") or "Date TBA")
    if event.get("time_local"):
        when += f" {event['time_local']}"
    lines = [f"{event.get('name')} ({event.get('id')})"]
    bits = [when]
    if event.get("classification"):
        bits.append(str(event["classification"]))
    if event.get("status"):
        bits.append(str(event["status"]))
    lines.append("  " + " · ".join(bits))
    if event.get("date_utc"):
        lines.append(f"  UTC: {event['date_utc']}")
    if event.get("timezone"):
        lines.append(f"  timezone: {event['timezone']}")
    venue = event.get("venue")
    if isinstance(venue, Mapping):
        place_bits = [
            str(part)
            for part in (
                venue.get("name"),
                venue.get("address"),
                venue.get("city"),
                venue.get("state"),
                venue.get("country"),
            )
            if part
        ]
        if place_bits:
            lines.append("  venue: " + ", ".join(place_bits))
        if venue.get("lat") is not None and venue.get("lon") is not None:
            lines.append(f"  location: {venue['lat']}, {venue['lon']}")
    for label, key in (
        ("description", "description"),
        ("info", "info"),
        ("note", "please_note"),
    ):
        if event.get(key):
            lines.append(f"  {label}: {event[key]}")
    attractions = event.get("attractions") or []
    names = [
        str(item.get("name"))
        for item in attractions
        if isinstance(item, Mapping) and item.get("name")
    ]
    if names:
        lines.append("  attractions: " + ", ".join(names))
    for price in event.get("price_ranges") or []:
        if isinstance(price, Mapping):
            lines.append(f"  price: {_fmt_price(price)}")
    if event.get("url"):
        lines.append(f"  tickets: {event['url']}")
    if event.get("image"):
        lines.append(f"  image: {event['image']}")
    lines.append("  " + str(result.get("attribution") or ""))
    lines.append("  " + str(result.get("note") or ""))
    return "\n".join(lines)


def _format_venues(result: Mapping[str, Any]) -> str:
    query = result.get("query") or {}
    header = (
        f"Event Scout: {result.get('count', 0)} venue(s) "
        f"[{_format_query(query)}] (fetched {result.get('fetched_at')})"
    )
    venues = result.get("venues") or []
    if not venues:
        return f"{header}\n  {result.get('note') or 'No venues matched this search.'}"
    lines = [header]
    for venue in venues:
        bits = [str(venue.get("name") or "Unnamed venue")]
        if venue.get("id"):
            bits.append(f"({venue['id']})")
        place_bits = [
            str(part)
            for part in (
                venue.get("address"),
                venue.get("city"),
                venue.get("state"),
                venue.get("country"),
            )
            if part
        ]
        line = "  - " + " ".join(bits)
        if place_bits:
            line += " — " + ", ".join(place_bits)
        if venue.get("lat") is not None and venue.get("lon") is not None:
            line += f"\n      location: {venue['lat']}, {venue['lon']}"
        if venue.get("url"):
            line += f"\n      url: {venue['url']}"
        if venue.get("upcoming_events") is not None:
            line += f"\n      upcoming events: {venue['upcoming_events']}"
        lines.append(line)
    lines.append("  " + str(result.get("attribution") or ""))
    lines.append("  " + str(result.get("note") or ""))
    return "\n".join(lines)


def register(plugin) -> None:
    @plugin.cli_command(
        "event", "Event Scout — live events and venues via Ticketmaster Discovery API v2"
    )
    def event_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "event status",
        "Ticketmaster key configuration, endpoints and limits",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def event_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = EventStore(ctx.services).status()
        except EventError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(
                f"✗ Event Scout status failed ({type(exc).__name__}).", 1
            )
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_status(result))

    @plugin.cli_command(
        "event search",
        "Search live events (concerts, sports, theatre) by date",
        arguments=(
            CliArgument("--keyword", "Keyword to search events, attractions and venues"),
            CliArgument("--city", "City filter, e.g. Toronto"),
            CliArgument("--state", "State/province code, e.g. ON or NY"),
            CliArgument("--country", "Two-letter country code, e.g. US or CA"),
            CliArgument(
                "--classification",
                "music|sports|arts&theatre|family|film|miscellaneous or a name",
            ),
            CliArgument("--start-date", "Start date YYYY-MM-DD (UTC day start)"),
            CliArgument("--end-date", "End date YYYY-MM-DD (UTC day end)"),
            CliArgument(
                "--limit", f"Max events (1-{MAX_LIMIT}, default {DEFAULT_LIMIT})", kind=int
            ),
            CliArgument("--page", "Zero-based page number", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def event_search_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = EventStore(ctx.services).search(
                keyword=args.get("keyword"),
                city=args.get("city"),
                state=args.get("state"),
                country=args.get("country"),
                classification=args.get("classification"),
                start_date=args.get("start_date"),
                end_date=args.get("end_date"),
                limit=args.get("limit"),
                page=args.get("page"),
            )
        except EventError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(
                f"✗ Event search failed ({type(exc).__name__}).", 1
            )
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_search(result))

    @plugin.cli_command(
        "event detail",
        "One event by its Ticketmaster id",
        arguments=(
            CliArgument("--id", "Ticketmaster event id"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def event_detail_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        event_id = args.get("id")
        if not event_id:
            return CliResult("✗ --id is required.", 1)
        try:
            result = EventStore(ctx.services).detail(event_id)
        except EventError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(
                f"✗ Event detail lookup failed ({type(exc).__name__}).", 1
            )
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_detail(result))

    @plugin.cli_command(
        "event venues",
        "Venues by keyword and/or city",
        arguments=(
            CliArgument("--keyword", "Venue name keyword"),
            CliArgument("--city", "City filter, e.g. Toronto"),
            CliArgument(
                "--limit", f"Max venues (1-{MAX_LIMIT}, default {DEFAULT_LIMIT})", kind=int
            ),
            CliArgument("--page", "Zero-based page number", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def event_venues_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        if not args.get("keyword") and not args.get("city"):
            return CliResult("✗ --keyword or --city is required.", 1)
        try:
            result = EventStore(ctx.services).venues(
                keyword=args.get("keyword"),
                city=args.get("city"),
                limit=args.get("limit"),
                page=args.get("page"),
            )
        except EventError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(
                f"✗ Venue search failed ({type(exc).__name__}).", 1
            )
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_venues(result))
