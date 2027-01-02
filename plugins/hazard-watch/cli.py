"""CLI for ``eva hazard status|alerts|flood|quakes|global``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import HazardError, HazardStore

ROOT_HELP = (
    "Usage: eva hazard status [--json]\n"
    "       eva hazard alerts --lat LAT --lon LON [--country us|ca|all] [--json]\n"
    "       eva hazard flood --lat LAT --lon LON [--country uk|ca|all] [--json]\n"
    "       eva hazard quakes --lat LAT --lon LON [--radius-km N] [--min-magnitude M]\n"
    "                         [--days N] [--json]\n"
    "       eva hazard global [--type EQ|TC|FL|VO|WF|DR|all]\n"
    "                         [--min-alert Green|Orange|Red] [--limit N] [--days N]\n"
    "                         [--json]\n"
    "\n"
    "  status   Configured hazard feeds and settings\n"
    "  alerts   NWS (US) and ECCC GeoMet (Canada) active alerts for a point\n"
    "  flood    UK EA flood warnings and ECCC hydrometric stations near a point\n"
    "  quakes   USGS earthquakes near a point\n"
    "  global   GDACS global disaster alerts (earthquakes, cyclones, floods, etc.)\n"
    "\n"
    "Public feeds are informational, not official safety advice.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"Error: {exc}", 1)


def _format_items(result: Mapping[str, Any], key: str, label: str) -> str:
    lines = [
        f"{label}: {result.get('count', 0)} item(s) — fetched {result.get('fetched_at', '—')}"
    ]
    for item in result.get(key) or []:
        line = f"  [{item.get('severity', 'unknown')}] {item.get('source', '?')} {item.get('title', '')}"
        if item.get("area"):
            line += f" — {item['area']}"
        if item.get("expires"):
            line += f" (expires {item['expires']})"
        lines.append(line)
        if item.get("url"):
            lines.append(f"      {item['url']}")
    for err in result.get("errors") or []:
        lines.append(f"  ! {err.get('source', '?')}: {err.get('error', 'failed')}")
    if result.get("note"):
        lines.append("")
        lines.append(str(result["note"]))
    return "\n".join(lines)


def _require_latlon(args: Mapping[str, Any]) -> tuple[float, float] | None:
    lat = args.get("lat")
    lon = args.get("lon")
    if lat is None or lon is None:
        return None
    return float(lat), float(lon)


def register(plugin) -> None:
    @plugin.cli_command("hazard", "Public hazard alerts, floods, earthquakes and global disasters")
    def hazard_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "hazard status",
        "Hazard feeds configuration and availability",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def hazard_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        result = HazardStore(ctx.services).status()
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(
            "Hazard Watch: "
            + ", ".join(sorted(result["sources"]))
            + f" · timeout {result['settings']['request_timeout_seconds']}s"
            + f" · max_results {result['settings']['max_results']}"
            + " · keyless public feeds"
        )

    @plugin.cli_command(
        "hazard alerts",
        "Active public hazard alerts for a point",
        arguments=(
            CliArgument("--lat", "Latitude in decimal degrees", kind=float),
            CliArgument("--lon", "Longitude in decimal degrees", kind=float),
            CliArgument(
                "--country",
                "Authority: us, ca or all",
                choices=("us", "ca", "all"),
                default="all",
            ),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def hazard_alerts_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        point = _require_latlon(args)
        if point is None:
            return CliResult("Error: --lat and --lon are required.", 1)
        try:
            result = HazardStore(ctx.services).alerts(
                lat=point[0], lon=point[1], country=args.get("country") or "all"
            )
        except HazardError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(
                f"Error: hazard alerts failed ({type(exc).__name__}).", 1
            )
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_items(result, "alerts", "Hazard alerts"))

    @plugin.cli_command(
        "hazard flood",
        "Flood warnings and hydrometric stations near a point",
        arguments=(
            CliArgument("--lat", "Latitude in decimal degrees", kind=float),
            CliArgument("--lon", "Longitude in decimal degrees", kind=float),
            CliArgument(
                "--country",
                "Source: uk, ca or all",
                choices=("uk", "ca", "all"),
                default="all",
            ),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def hazard_flood_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        point = _require_latlon(args)
        if point is None:
            return CliResult("Error: --lat and --lon are required.", 1)
        try:
            result = HazardStore(ctx.services).flood(
                lat=point[0], lon=point[1], country=args.get("country") or "all"
            )
        except HazardError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(
                f"Error: hazard flood lookup failed ({type(exc).__name__}).", 1
            )
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_items(result, "floods", "Flood hazards"))

    @plugin.cli_command(
        "hazard quakes",
        "Recent earthquakes near a point from USGS",
        arguments=(
            CliArgument("--lat", "Latitude in decimal degrees", kind=float),
            CliArgument("--lon", "Longitude in decimal degrees", kind=float),
            CliArgument(
                "--radius-km", "Search radius in km (1-2000)", kind=float, default=100.0
            ),
            CliArgument(
                "--min-magnitude",
                "Minimum magnitude (0-10)",
                kind=float,
                default=2.5,
            ),
            CliArgument("--days", "Look-back window in days (1-90)", kind=int, default=7),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def hazard_quakes_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        point = _require_latlon(args)
        if point is None:
            return CliResult("Error: --lat and --lon are required.", 1)
        try:
            result = HazardStore(ctx.services).quakes(
                lat=point[0],
                lon=point[1],
                radius_km=float(args.get("radius_km") or 100.0),
                min_magnitude=float(args.get("min_magnitude") if args.get("min_magnitude") is not None else 2.5),
                days=int(args.get("days") or 7),
            )
        except HazardError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(
                f"Error: hazard earthquake lookup failed ({type(exc).__name__}).", 1
            )
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_items(result, "quakes", "Earthquakes"))

    @plugin.cli_command(
        "hazard global",
        "Global disaster alerts from GDACS",
        arguments=(
            CliArgument(
                "--type",
                "Event type: EQ, TC, FL, VO, WF, DR or all",
                choices=("EQ", "TC", "FL", "VO", "WF", "DR", "all"),
                default="all",
            ),
            CliArgument(
                "--min-alert",
                "Minimum alert level: Green, Orange or Red",
                choices=("Green", "Orange", "Red"),
                default="Orange",
            ),
            CliArgument(
                "--limit", "Maximum results (1-25)", kind=int, default=25
            ),
            CliArgument(
                "--days", "Look-back window in days (1-30)", kind=int, default=7
            ),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def hazard_global_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = HazardStore(ctx.services).global_alerts(
                type=args.get("type") or "all",
                min_alert=args.get("min_alert") or "Orange",
                limit=int(args.get("limit") if args.get("limit") is not None else 25),
                days=int(args.get("days") if args.get("days") is not None else 7),
            )
        except HazardError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(
                f"Error: hazard global alert lookup failed ({type(exc).__name__}).", 1
            )
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_items(result, "alerts", "Global disaster alerts"))
