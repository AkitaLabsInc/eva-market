"""CLI for ``eva disaster status|declarations|alerts|reports|shelters``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import DisasterError, DisasterStore

ROOT_HELP = (
    "Usage: eva disaster status [--json]\n"
    "       eva disaster declarations [--state XX] [--incident-type TYPE]\n"
    "                               [--since-days N] [--limit N] [--json]\n"
    "       eva disaster alerts [--type EQ|TC|FL|VO|DR|WF|all]\n"
    "                           [--min-alert Green|Orange|Red] [--days N]\n"
    "                           [--limit N] [--json]\n"
    "       eva disaster reports [--query TEXT] [--country CODE|NAME]\n"
    "                            [--limit N] [--json]\n"
    "       eva disaster shelters [--state XX] [--lat LAT --lon LON --radius-km KM]\n"
    "                             [--include-closed] [--limit N] [--json]\n"
    "\n"
    "  status         Verified disaster sources, layers, limits and disclaimers (no network)\n"
    "  declarations   OpenFEMA v2 US disaster declarations (state/incident/date filters)\n"
    "  alerts         GDACS global hazard alerts (alert level and type filters)\n"
    "  reports        ReliefWeb v2 disasters (requires an approved reliefweb_appname)\n"
    "  shelters       FEMA National Shelter System (open shelters; --include-closed for\n"
    "                 the broader mostly-closed locations registry)\n"
    "\n"
    "Official emergency instructions and evacuation orders always prevail; data may lag.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _int_or(args: Mapping[str, Any], key: str, default: int) -> int:
    value = args.get(key)
    if value is None:
        return default
    return int(value)


def register(plugin) -> None:
    @plugin.cli_command("disaster", "US and global disaster declarations, alerts and shelters")
    def disaster_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "disaster status",
        "Disaster sources, layers, limits and disclaimers",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def disaster_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = DisasterStore(ctx.services).status()
        except DisasterError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"disaster status failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"Disaster desk: verified {result['verified_at']} · "
            f"settings {json.dumps(result.get('settings'), sort_keys=True)}",
        ]
        for key in ("openfema", "gdacs", "reliefweb", "fema_nss"):
            entry = result["sources"].get(key) or {}
            lines.append(f"  {key}: {entry.get('status', '?')} — {entry.get('label', '')}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "disaster declarations",
        "US FEMA disaster declarations (OpenFEMA v2)",
        arguments=(
            CliArgument("--state", "2-letter US state/DC/territory code"),
            CliArgument("--incident-type", "Optional incident type substring"),
            CliArgument("--since-days", "Lookback days (1-90, default 30)", kind=int),
            CliArgument("--limit", "Maximum declarations (1-25, default 15)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def disaster_declarations_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = DisasterStore(ctx.services).declarations(
                state=args.get("state"),
                incident_type=args.get("incident_type"),
                since_days=_int_or(args, "since_days", 30),
                limit=_int_or(args, "limit", 15),
            )
        except DisasterError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"disaster declarations failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"FEMA declarations: {result['count']} shown "
            f"({result['rows_scanned']} rows scanned) — fetched {result['fetched_at']}"
        ]
        for item in result.get("declarations") or []:
            lines.append(
                f"  {item.get('id')} · {item.get('state')} · {item.get('type')} · "
                f"{item.get('incident_type')} — {item.get('title')} "
                f"({item.get('declaration_date')})"
            )
        if not result.get("declarations"):
            lines.append("  No declarations matched.")
        lines.append("")
        lines.append(str(result.get("note", "")))
        return CliResult("\n".join(lines).rstrip())

    @plugin.cli_command(
        "disaster alerts",
        "GDACS global hazard alerts",
        arguments=(
            CliArgument("--type", "Event type: EQ, TC, FL, VO, DR, WF or all"),
            CliArgument("--min-alert", "Minimum alert level: Green, Orange or Red"),
            CliArgument("--days", "Event window days (1-90, default 30)", kind=int),
            CliArgument("--limit", "Maximum alerts (1-25, default 15)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def disaster_alerts_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = DisasterStore(ctx.services).alerts(
                event_type=args.get("type"),
                min_alert=args.get("min_alert") or "Orange",
                days=_int_or(args, "days", 30),
                limit=_int_or(args, "limit", 15),
            )
        except DisasterError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"disaster alerts failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"GDACS alerts: {result['count']} shown — fetched {result['fetched_at']}"
        ]
        for item in result.get("alerts") or []:
            lines.append(
                f"  [{item.get('alert_level')}] {item.get('id')} {item.get('type')} — "
                f"{item.get('title')} ({item.get('country') or '—'})"
            )
        if not result.get("alerts"):
            lines.append("  No alerts matched.")
        lines.append("")
        lines.append(str(result.get("note", "")))
        return CliResult("\n".join(lines).rstrip())

    @plugin.cli_command(
        "disaster reports",
        "ReliefWeb v2 humanitarian disasters (needs approved appname)",
        arguments=(
            CliArgument("--query", "Optional full-text query"),
            CliArgument("--country", "ISO3 code or country name"),
            CliArgument("--limit", "Maximum items (1-20, default 15)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def disaster_reports_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = DisasterStore(ctx.services).reports(
                query=args.get("query"),
                country=args.get("country"),
                limit=_int_or(args, "limit", 15),
            )
        except DisasterError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"disaster reports failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"ReliefWeb items: {result['count']} shown — fetched {result['fetched_at']}"
        ]
        for item in result.get("reports") or []:
            lines.append(
                f"  {item.get('id') or '—'} · {item.get('title')} "
                f"[{item.get('country') or '—'} / {item.get('status') or '—'}]"
            )
        if not result.get("reports"):
            lines.append("  No ReliefWeb items matched.")
        lines.append("")
        lines.append(str(result.get("note", "")))
        return CliResult("\n".join(lines).rstrip())

    @plugin.cli_command(
        "disaster shelters",
        "FEMA National Shelter System lookup",
        arguments=(
            CliArgument("--state", "2-letter US state/DC/territory code"),
            CliArgument("--lat", "Latitude for radius search", kind=float),
            CliArgument("--lon", "Longitude for radius search", kind=float),
            CliArgument("--radius-km", "Search radius km (1-500)", kind=float),
            CliArgument("--include-closed", "Query all locations incl. closed (layer 5)", flag=True),
            CliArgument("--limit", "Maximum shelters (1-25, default 15)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def disaster_shelters_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = DisasterStore(ctx.services).shelters(
                state=args.get("state"),
                lat=args.get("lat"),
                lon=args.get("lon"),
                radius_km=args.get("radius_km"),
                open_only=not bool(args.get("include_closed")),
                limit=_int_or(args, "limit", 15),
            )
        except DisasterError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"disaster shelters failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"FEMA NSS {result['layer_name']}: {result['count']} shelter(s) "
            f"(open_only={result['open_only']}) — fetched {result['fetched_at']}"
        ]
        for item in result.get("shelters") or []:
            lines.append(
                f"  {item.get('name')} [{item.get('status') or '—'}] — "
                f"{', '.join(x for x in (item.get('address'), item.get('city'), item.get('state')) if x) or '—'}"
            )
        if not result.get("shelters"):
            lines.append("  No shelters matched.")
        lines.append("")
        lines.append(str(result.get("note", "")))
        return CliResult("\n".join(lines).rstrip())
