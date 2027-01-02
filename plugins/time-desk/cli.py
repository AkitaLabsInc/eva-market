"""CLI for ``eva time status|lookup|now|convert|overlap``."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import (
    CONVERT_MAX_ZONES,
    LOOKUP_MAX_LIMIT,
    OVERLAP_MAX_ZONES,
    OVERLAP_MIN_ZONES,
    TimeDesk,
)

ROOT_HELP = (
    "Usage: eva time status [--json]\n"
    "       eva time lookup --place PLACE [--limit N] [--json]\n"
    "       eva time now --zone IANA_ZONE [--json]\n"
    "       eva time convert --when ISO --from IANA_ZONE --to ZONE[,ZONE...] [--json]\n"
    "       eva time overlap --zones ZONE[,ZONE...] [--date YYYY-MM-DD] [--json]\n"
    "\n"
    "Timezone and meeting-planning helper. lookup geocodes a place via the\n"
    f"keyless Open-Meteo API (limit 1-{LOOKUP_MAX_LIMIT}); now/convert/overlap use\n"
    "Python zoneinfo with the host IANA tz database (no network). convert takes\n"
    f"at most {CONVERT_MAX_ZONES} comma-separated target zones; when is ISO 8601\n"
    "(naive local in --from, or with Z/offset as an absolute instant). overlap\n"
    f"intersects 09:00-17:00 local Mon-Fri windows for {OVERLAP_MIN_ZONES}-{OVERLAP_MAX_ZONES} zones\n"
    "within a UTC calendar date."
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    detail = str(exc).strip() or type(exc).__name__
    return CliResult(f"✗ {detail}", 1)


def _split_zones(value: Any) -> list[str]:
    if value is None:
        return []
    return [part.strip() for part in str(value).split(",") if part.strip()]


def _format_status(result: Mapping[str, Any]) -> str:
    tz = result["sources"]["timezones"]
    limits = result["limits"]
    version = tz.get("tzdb_version") or "unknown"
    return "\n".join(
        [
            f"Time Desk: geocoding {result['sources']['geocoding']['endpoint']} · keyless",
            f"  tz backend {tz['backend']} · {tz['zone_count']} zones · "
            f"version {version} · available={tz['available']}",
            f"  lookup limit 1-{limits['lookup_max_limit']} "
            f"(default {limits['lookup_default_limit']}) · convert max "
            f"{limits['convert_max_zones']} zones · overlap "
            f"{limits['overlap_min_zones']}-{limits['overlap_max_zones']} zones · "
            f"business hours {limits['business_hours_local']} local Mon-Fri",
            f"  timeout {result['timeout_seconds']}s · response cap "
            f"{result['response_bytes_max']} bytes · live verified "
            f"{result['live_verified']}",
            "  caveats:",
            *[f"   - {item}" for item in result["caveats"]],
        ]
    )


def _format_lookup(result: Mapping[str, Any]) -> str:
    if not result["results"]:
        return f"No places found for '{result['place']}'."
    lines = [f"{result['count']} place(s) for '{result['place']}':"]
    for row in result["results"]:
        where = ", ".join(
            part
            for part in (row["name"], row["admin1"], row["country"])
            if part
        )
        code = f" ({row['country_code']})" if row["country_code"] else ""
        coords = (
            f" · {row['lat']:.4f}, {row['lon']:.4f}"
            if row["lat"] is not None and row["lon"] is not None
            else ""
        )
        population = (
            f" · pop. {row['population']}" if row["population"] is not None else ""
        )
        lines.append(
            f"  - {where}{code} · {row['timezone'] or 'unknown timezone'}"
            f"{coords}{population}"
        )
    lines.append(result["attribution"])
    return "\n".join(lines)


def _format_now(result: Mapping[str, Any]) -> str:
    return (
        f"{result['zone']}: {result['local_time']} ({result['weekday']}, "
        f"{result['abbreviation']}, UTC{result['utc_offset']}) — "
        f"UTC {result['utc_time']}"
    )


def _format_convert(result: Mapping[str, Any]) -> str:
    src = result["from"]
    lines = [
        f"From {src['zone']}: {src['local_time']} ({src['weekday']}, "
        f"UTC{src['utc_offset']}) — UTC {src['utc']}"
    ]
    for row in result["to"]:
        shift = row.get("day_shift", 0)
        if shift > 0:
            shift_text = f" (+{shift} day)"
        elif shift < 0:
            shift_text = f" ({shift} day)"
        else:
            shift_text = ""
        lines.append(
            f"  → {row['zone']}: {row['local_time']} ({row['weekday']}, "
            f"UTC{row['utc_offset']}){shift_text}"
        )
    for note in result.get("notes", []):
        lines.append(f"Note: {note}")
    return "\n".join(lines)


def _format_overlap(result: Mapping[str, Any]) -> str:
    lines = [
        f"Business-hour overlap for UTC date {result['date']} "
        f"({result['business_hours']['days']} "
        f"{result['business_hours']['local_start']}-"
        f"{result['business_hours']['local_end']} local):"
    ]
    for zone in result["zones"]:
        lines.append(f"  · {zone['zone']} (UTC{zone['offset']})")
    if result["none"]:
        lines.append("  no common window — " + result["note"])
        return "\n".join(lines)
    for window in result["overlap_hours"]:
        local = " · ".join(
            f"{zone} {clock}" for zone, clock in window["local_times"].items()
        )
        lines.append(
            f"  {window['start_utc']} → {window['end_utc']} UTC "
            f"({window['duration_minutes']} min) · {local}"
        )
    return "\n".join(lines)


def register(plugin) -> None:
    @plugin.cli_command("time", "Time Desk — timezone lookup, conversion and meeting overlap")
    def time_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "time status",
        "Show Time Desk sources, tz database and caveats",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def time_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = TimeDesk(ctx.services).status()
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_status(result))

    @plugin.cli_command(
        "time lookup",
        "Geocode a place and return its IANA timezone",
        arguments=(
            CliArgument("--place", "Place name or postal code"),
            CliArgument("--limit", f"Max results (1-{LOOKUP_MAX_LIMIT})", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def time_lookup_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = TimeDesk(ctx.services).lookup(
                args.get("place"), limit=args.get("limit")
            )
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_lookup(result))

    @plugin.cli_command(
        "time now",
        "Current local time in an IANA timezone",
        arguments=(
            CliArgument("--zone", "IANA timezone name, e.g. America/Toronto"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def time_now_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = TimeDesk(ctx.services).now(args.get("zone"))
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_now(result))

    @plugin.cli_command(
        "time convert",
        "Convert a datetime across IANA timezones",
        arguments=(
            CliArgument("--when", "ISO 8601 datetime (local in --from, or Z/offset)"),
            CliArgument("--from", "Source IANA timezone"),
            CliArgument(
                "--to",
                f"Comma-separated target IANA zones (max {CONVERT_MAX_ZONES})",
            ),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def time_convert_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = TimeDesk(ctx.services).convert(
                args.get("when"),
                args.get("from"),
                to_zones=_split_zones(args.get("to")),
            )
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_convert(result))

    @plugin.cli_command(
        "time overlap",
        "Find common weekday 09:00-17:00 business-hour overlaps",
        arguments=(
            CliArgument(
                "--zones",
                f"Comma-separated IANA zones ({OVERLAP_MIN_ZONES}-{OVERLAP_MAX_ZONES})",
            ),
            CliArgument("--date", "UTC calendar date YYYY-MM-DD (default today UTC)"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def time_overlap_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = TimeDesk(ctx.services).overlap(
                _split_zones(args.get("zones")), date=args.get("date")
            )
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_overlap(result))
