"""CLI for ``eva flight status|lookup|board|delays``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import FlightError, FlightStore

ROOT_HELP = (
    "Usage: eva flight status [--json]\n"
    "       eva flight lookup <ident> [--provider flightaware|aviationstack] [--json]\n"
    "       eva flight board <airport> --direction arrivals|departures [--limit N]\n"
    "                         [--provider flightaware|aviationstack] [--json]\n"
    "       eva flight delays <airport> [--json]\n"
    "\n"
    "  status   Configured FlightAware AeroAPI / Aviationstack providers and keys present\n"
    "  lookup   One flight by ident (AC101), registration or fa_flight_id\n"
    "  board    Airport arrivals or departures (limit 1-50)\n"
    "  delays   Airport-level delay reasons (FlightAware AeroAPI only)\n"
    "\n"
    "Keys come from settings or FLIGHTAWARE_API_KEY / AVIATIONSTACK_API_KEY and are never shown.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _format_flight(row: Mapping[str, Any]) -> str:
    route = f"{row.get('origin') or '?'} → {row.get('destination') or '?'}"
    gate = row.get("gate")
    terminal = row.get("terminal")
    extras = []
    if gate:
        extras.append(f"gate {gate}")
    if terminal:
        extras.append(f"terminal {terminal}")
    if row.get("delay_minutes") is not None:
        extras.append(f"delay {row['delay_minutes']} min")
    suffix = f" ({', '.join(extras)})" if extras else ""
    return (
        f"  {row.get('ident') or '?'}  {route}  {row.get('status') or '—'}  "
        f"dep {row.get('scheduled_departure') or '—'}  arr {row.get('scheduled_arrival') or '—'}"
        f"{suffix}"
    )


def register(plugin) -> None:
    @plugin.cli_command("flight", "Flight Desk — FlightAware AeroAPI with Aviationstack fallback")
    def flight_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "flight status",
        "Configured flight providers and key availability",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def flight_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = FlightStore(ctx.services).status()
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(f"✗ status failed ({type(exc).__name__}).", 1)
        if args.get("json"):
            return CliResult(_json(result))
        flightaware = result["providers"]["flightaware"]
        aviationstack = result["providers"]["aviationstack"]
        return CliResult(
            f"Flight Desk: FlightAware "
            f"{'configured' if flightaware['configured'] else 'not configured'} · "
            f"Aviationstack {'configured' if aviationstack['configured'] else 'not configured'} · "
            f"default {result['default_provider'] or '—'} · "
            f"timeout {result['settings']['request_timeout_seconds']}s"
        )

    @plugin.cli_command(
        "flight lookup",
        "Look up a flight by ident, registration or fa_flight_id",
        arguments=(
            CliArgument("ident", "Flight ident (e.g. AC101), registration or fa_flight_id"),
            CliArgument("--provider", "flightaware or aviationstack"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def flightdesk_lookup_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        ident = args.get("ident")
        if not isinstance(ident, str) or not ident.strip():
            return CliResult("✗ ident is required.", 1)
        try:
            result = FlightStore(ctx.services).lookup(
                ident, provider=args.get("provider") or None
            )
        except FlightError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(f"✗ lookup failed ({type(exc).__name__}).", 1)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult("Flight:\n" + _format_flight(result))

    @plugin.cli_command(
        "flight board",
        "Airport arrivals or departures board",
        arguments=(
            CliArgument("airport", "Airport IATA or ICAO code (e.g. YYZ, CYYZ)"),
            CliArgument("--direction", "arrivals or departures"),
            CliArgument("--limit", "Maximum rows (1-50)", kind=int),
            CliArgument("--provider", "flightaware or aviationstack"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def flight_board_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        airport = args.get("airport")
        if not isinstance(airport, str) or not airport.strip():
            return CliResult("✗ airport is required.", 1)
        direction = args.get("direction")
        if not direction:
            return CliResult("✗ --direction arrivals|departures is required.", 1)
        try:
            result = FlightStore(ctx.services).board(
                airport,
                str(direction),
                limit=int(args["limit"]) if args.get("limit") is not None else 20,
                provider=args.get("provider") or None,
            )
        except FlightError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(f"✗ board lookup failed ({type(exc).__name__}).", 1)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"Flight board: {result.get('airport')} {result.get('direction')} — "
            f"{result.get('count', 0)} of {result.get('matched', 0)} row(s) from {result.get('provider')}"
        ]
        lines.extend(_format_flight(row) for row in result.get("flights") or [])
        if not result.get("flights"):
            lines.append("  (no flights in the requested window)")
        if result.get("note"):
            lines.extend(["", str(result["note"])])
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "flight delays",
        "Airport-level delay reasons (FlightAware AeroAPI)",
        arguments=(
            CliArgument("airport", "Airport IATA or ICAO code (e.g. YYZ, CYYZ)"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def flight_delays_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        airport = args.get("airport")
        if not isinstance(airport, str) or not airport.strip():
            return CliResult("✗ airport is required.", 1)
        try:
            result = FlightStore(ctx.services).delays(airport)
        except FlightError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(f"✗ delays lookup failed ({type(exc).__name__}).", 1)
        if args.get("json"):
            return CliResult(_json(result))
        color = result.get("color") or "—"
        category = result.get("category") or "—"
        lines = [
            f"Airport delays: {result.get('airport')} — {category} ({color}), "
            f"{result.get('delay_minutes', '—')} min"
        ]
        for reason in result.get("reasons") or []:
            lines.append(
                f"  {reason.get('category') or '?'}: {reason.get('reason') or '—'} "
                f"({reason.get('delay_minutes', '—')} min, {reason.get('color') or '—'})"
            )
        if result.get("note"):
            lines.extend(["", str(result["note"])])
        return CliResult("\n".join(lines))
