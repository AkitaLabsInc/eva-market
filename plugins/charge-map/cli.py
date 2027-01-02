"""CLI for ``eva charge status|nearby|detail``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import ChargeError, ChargeStore

ROOT_HELP = (
    "Usage: eva charge status [--json]\n"
    "       eva charge nearby --lat LAT --lon LON [--radius-km KM]\n"
    "                           [--connector FILTER] [--limit N] [--json]\n"
    "       eva charge detail --id ID [--json]\n"
    "\n"
    "  status   OpenChargeMap key configuration, endpoint and limits\n"
    "  nearby   EV charging stations within a radius of a point\n"
    "  detail   One OpenChargeMap POI (station) by id\n"
    "\n"
    "Requires a free OpenChargeMap API key: openchargemap_api_key setting or\n"
    "OPENCHARGEMAP_API_KEY environment variable. Data is crowd-sourced and may be\n"
    "stale; confirm live status in the operator's app.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _format_connection(conn: Mapping[str, Any]) -> str:
    label = str(conn.get("type") or "unknown connector")
    power = conn.get("power_kw")
    if power is not None:
        label += f" {power} kW"
    extras = []
    if conn.get("amps") is not None:
        extras.append(f"{conn['amps']} A")
    if conn.get("voltage") is not None:
        extras.append(f"{conn['voltage']} V")
    if extras:
        label += f" ({', '.join(extras)})"
    if conn.get("quantity") is not None:
        label += f" ×{conn['quantity']}"
    return label


def _format_station_line(station: Mapping[str, Any]) -> str:
    bits = [f"{station.get('name')} (OCM {station.get('id')})"]
    if station.get("distance_km") is not None:
        bits.append(f"{station.get('distance_km')} km")
    if station.get("operator"):
        bits.append(str(station["operator"]))
    if station.get("status"):
        bits.append(str(station["status"]))
    if station.get("usage_cost"):
        bits.append(str(station["usage_cost"]))
    line = " — ".join(bits)
    connections = station.get("connections") or []
    if connections:
        line += "\n    connectors: " + "; ".join(_format_connection(c) for c in connections)
    if station.get("address"):
        line += f"\n    address: {station['address']}"
    return line


def _format_status(result: Mapping[str, Any]) -> str:
    if result.get("key_configured"):
        key_state = f"key configured ({result.get('key_source')})"
    else:
        key_state = (
            "API key not configured — set openchargemap_api_key or "
            "OPENCHARGEMAP_API_KEY (free key: "
            "https://openchargemap.org/profile/applications)"
        )
    settings = result.get("settings") or {}
    limits = result.get("limits") or {}
    return (
        f"Charge Map: {key_state} · endpoint {result.get('endpoint')} · "
        f"timeout {settings.get('request_timeout_seconds')}s · "
        f"max_results {settings.get('max_results')} · "
        f"radius ≤ {limits.get('radius_km_max')} km · "
        f"nearby limit ≤ {limits.get('nearby_limit_max')}"
    )


def _format_nearby(result: Mapping[str, Any]) -> str:
    query = result.get("query") or {}
    header = (
        f"Charge Map: {result.get('count', 0)} station(s) within "
        f"{query.get('radius_km')} km of {query.get('latitude')}, {query.get('longitude')}"
        f" (fetched {result.get('fetched_at')})"
    )
    stations = result.get("stations") or []
    if not stations:
        return (
            f"{header}\n  No charging stations returned for this search. "
            "OpenChargeMap is crowd-sourced; try a larger radius or no connector filter."
        )
    lines = [header]
    for station in stations:
        lines.append("  - " + _format_station_line(station))
    lines.append("  " + str(result.get("attribution") or ""))
    return "\n".join(lines)


def _format_detail(result: Mapping[str, Any]) -> str:
    station = result.get("station") or {}
    lines = [str(_format_station_line(station))]
    if station.get("lat") is not None and station.get("lon") is not None:
        lines.append(f"    location: {station['lat']}, {station['lon']}")
    if station.get("last_verified"):
        lines.append(f"    last verified: {station['last_verified']}")
    if station.get("last_status_update"):
        lines.append(f"    last status update: {station['last_status_update']}")
    if station.get("source_url"):
        lines.append(f"    source: {station['source_url']}")
    lines.append("  " + str(result.get("attribution") or ""))
    return "\n".join(lines)


def register(plugin) -> None:
    @plugin.cli_command("charge", "Charge Map — OpenChargeMap EV charging station lookup")
    def charge_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "charge status",
        "OpenChargeMap key configuration, endpoint and limits",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def charge_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = ChargeStore(ctx.services).status()
        except ChargeError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(
                f"✗ Charge Map status failed ({type(exc).__name__}).", 1
            )
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_status(result))

    @plugin.cli_command(
        "charge nearby",
        "EV charging stations near a latitude/longitude",
        arguments=(
            CliArgument("--lat", "Latitude in decimal degrees (-90 to 90)", kind=float),
            CliArgument("--lon", "Longitude in decimal degrees (-180 to 180)", kind=float),
            CliArgument("--radius-km", "Search radius in km (0.1-100, default 25)", kind=float),
            CliArgument("--connector", "Connector type code(s) or name substring"),
            CliArgument("--limit", "Max stations (1-25)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def charge_nearby_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        lat = args.get("lat")
        lon = args.get("lon")
        if lat is None or lon is None:
            return CliResult("✗ --lat and --lon are required.", 1)
        try:
            result = ChargeStore(ctx.services).nearby(
                latitude=lat,
                longitude=lon,
                radius_km=(
                    args.get("radius_km")
                    if args.get("radius_km") is not None
                    else 25.0
                ),
                connector=args.get("connector"),
                limit=args.get("limit"),
            )
        except ChargeError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(
                f"✗ OpenChargeMap station lookup failed ({type(exc).__name__}).", 1
            )
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_nearby(result))

    @plugin.cli_command(
        "charge detail",
        "One OpenChargeMap POI (station) by id",
        arguments=(
            CliArgument("--id", "OpenChargeMap POI id", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def charge_detail_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        poi_id = args.get("id")
        if poi_id is None:
            return CliResult("✗ --id is required.", 1)
        try:
            result = ChargeStore(ctx.services).detail(poi_id)
        except ChargeError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(
                f"✗ OpenChargeMap station detail lookup failed ({type(exc).__name__}).", 1
            )
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_detail(result))
