"""CLI for ``eva civic status|roads|services|requests``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import CivicError, CivicStore

ROOT_HELP = (
    "Usage: eva civic status [--json]\n"
    "       eva civic roads [--jurisdiction bc|all|ID] [--bbox MIN_LON,MIN_LAT,MAX_LON,MAX_LAT]\n"
    "                        [--limit N] [--json]\n"
    "       eva civic services --city CITY [--json]\n"
    "       eva civic requests --city CITY [--status open|closed|all] [--service-code CODE]\n"
    "                           [--limit N] [--json]\n"
    "\n"
    "  status    Open511/Open311 endpoints, city registry and settings (no network)\n"
    "  roads     Active Open511 road events (DriveBC by default)\n"
    "  services  Open311 service codes for a verified city\n"
    "  requests  Open311 service requests for a verified city\n"
    "\n"
    "Not every city has Open311; link_only/unavailable cities return an error.\n"
    "Public feeds are informational, not official advice.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def register(plugin) -> None:
    @plugin.cli_command("civic", "Open511 road events and Open311 city service requests")
    def civic_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "civic status",
        "Civic 311 endpoints, city registry and availability",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def civic_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = CivicStore(ctx.services).status()
        except CivicError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"civic status failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        open511 = result["open511"]
        lines = [
            f"Civic 311: Open511 {open511['base_url']} "
            f"{'✓ verified' if open511['verified'] else 'custom/unverified'} · "
            f"timeout {result['timeout_seconds']:.0f}s",
            f"  verified: {', '.join(result['verified_cities']) or '—'}",
            f"  link_only: {', '.join(result['link_only_cities']) or '—'}",
            f"  unavailable: {', '.join(result['unavailable_cities']) or '—'}",
        ]
        for error in result.get("settings_errors") or []:
            lines.append(f"  ! {error}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "civic roads",
        "Active Open511 road events (DriveBC by default)",
        arguments=(
            CliArgument("--jurisdiction", "Open511 jurisdiction: bc, all or a jurisdiction id", default="bc"),
            CliArgument("--bbox", "Bounding box min_lon,min_lat,max_lon,max_lat"),
            CliArgument("--limit", "Maximum events (1-50)", kind=int, default=20),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def civic_roads_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = CivicStore(ctx.services).road_events(
                jurisdiction=args.get("jurisdiction") or "bc",
                bbox=args.get("bbox"),
                limit=int(args["limit"]) if args.get("limit") is not None else 20,
            )
        except CivicError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"civic roads failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"Road events ({result['jurisdiction']}): {result['count']} item(s) — "
            f"fetched {result['fetched_at']}"
        ]
        for event in result.get("events") or []:
            line = f"  [{event.get('severity', 'unknown')}] {event.get('id', '?')}"
            if event.get("road"):
                line += f" · {event['road']}"
            line += f" — {event.get('title', '')}"
            lines.append(line)
            if event.get("description"):
                lines.append(f"      {event['description'][:240]}")
        if not result.get("events"):
            lines.append("  No matching active events in the queried Open511 feed.")
        if result.get("note"):
            lines.append("")
            lines.append(str(result["note"]))
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "civic services",
        "Open311 service list for a verified city",
        arguments=(
            CliArgument("--city", "City registry key (e.g. boston, chicago, san-francisco)"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def civic_services_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        city = args.get("city")
        if not city:
            return CliResult("✗ --city is required.", 1)
        try:
            result = CivicStore(ctx.services).services(str(city))
        except CivicError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"civic services failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        lines = [f"{result['label']}: {result['count']} service(s) — fetched {result['fetched_at']}"]
        for service in result.get("services") or []:
            line = f"  {service['service_code']} — {service['name']}"
            if service.get("group"):
                line += f" [{service['group']}]"
            lines.append(line)
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "civic requests",
        "Open311 service requests for a verified city",
        arguments=(
            CliArgument("--city", "City registry key (e.g. boston, chicago, san-francisco)"),
            CliArgument(
                "--status",
                "Request status: open, closed or all",
                choices=("open", "closed", "all"),
                default="open",
            ),
            CliArgument("--service-code", "Optional service code filter"),
            CliArgument("--limit", "Maximum requests (1-50)", kind=int, default=20),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def civic_requests_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        city = args.get("city")
        if not city:
            return CliResult("✗ --city is required.", 1)
        try:
            result = CivicStore(ctx.services).requests(
                str(city),
                status=str(args.get("status") or "open"),
                service_code=args.get("service_code"),
                limit=int(args["limit"]) if args.get("limit") is not None else 20,
            )
        except CivicError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"civic requests failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"{result['label']}: {result['count']} {result['status']} request(s) — "
            f"fetched {result['fetched_at']}"
        ]
        for item in result.get("requests") or []:
            line = f"  {item['id']} [{item['status']}] {item.get('requested_at') or '—'}"
            if item.get("service_name"):
                line += f" · {item['service_name']}"
            elif item.get("service_code"):
                line += f" · {item['service_code']}"
            if item.get("address"):
                line += f" — {item['address']}"
            lines.append(line)
        if not result.get("requests"):
            lines.append("  No matching requests in the queried Open311 feed.")
        return CliResult("\n".join(lines))
