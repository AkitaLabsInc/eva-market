"""CLI for ``eva vessel status|lookup|nearby``."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import (
    AREA_EXPORT_VERSION,
    DEFAULT_LOOKUP_LIMIT,
    DEFAULT_NEARBY_LIMIT,
    EXPORTVESSEL_VERSION,
    VesselError,
    lookup,
    nearby,
    status,
)

ROOT_HELP = (
    "Usage: eva vessel status [--json]\n"
    "       eva vessel lookup QUERY [--kind auto|name|mmsi|imo] [--limit N]\n"
    "              [--timespan-minutes N] [--no-position] [--json]\n"
    "       eva vessel nearby LAMIN LOMIN LAMAX LOMAX [--limit N]\n"
    "              [--timespan-minutes N] [--json]\n"
    "       eva vessel nearby --lat LAT --lon LON [--radius-km KM] [--limit N]\n"
    "              [--timespan-minutes N] [--json]\n"
    "\n"
    "MarineTraffic AIS vessel lookup and area watch (paid API; set the\n"
    "marinetraffic_api_key setting or MARINETRAFFIC_API_KEY).\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _notes_lines(notes: list[str]) -> list[str]:
    return [f"Note: {note}" for note in notes]


def _vessel_line(vessel: Mapping[str, Any], *, distance: bool = False) -> str:
    name = vessel.get("name") or "—"
    ident = f"MMSI {vessel.get('mmsi') or '—'}"
    if vessel.get("imo"):
        ident += f" IMO {vessel['imo']}"
    if vessel.get("lat") is not None and vessel.get("lon") is not None:
        position = f"{vessel['lat']:.5f},{vessel['lon']:.5f}"
    else:
        position = "position unknown"
    parts = [f"  {name} ({ident})"]
    if distance and vessel.get("distance_km") is not None:
        parts.append(f"{vessel['distance_km']} km")
    parts.append(position)
    if vessel.get("speed") is not None:
        parts.append(f"{vessel['speed']} kn")
    if vessel.get("course") is not None:
        parts.append(f"course {vessel['course']:g}°")
    if vessel.get("destination"):
        parts.append(f"→ {vessel['destination']}")
    if vessel.get("last_seen"):
        parts.append(f"seen {vessel['last_seen']}")
    return " · ".join(parts)


def register(plugin) -> None:
    @plugin.cli_command("vessel", "MarineTraffic AIS vessel lookup and area watch")
    def vessel_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "vessel status",
        "Show MarineTraffic key configuration, endpoints and limits",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def vessel_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = status(ctx.services)
        except VesselError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        if result["configured"]:
            key_text = f"key configured ({result['api_key_source']})"
        else:
            key_text = "key not configured"
        limits = result["limits"]
        lines = [
            f"Vessel Watch: {key_text} · provider {result['provider']} (paid API) · "
            f"timeout {result['request_timeout_seconds']}s · max_limit {limits['max_limit']}",
            f"Endpoints: shipsearch · exportvessel v{EXPORTVESSEL_VERSION} · "
            f"exportvessels bbox v{AREA_EXPORT_VERSION} (all under "
            f"{result['endpoints']['base_url']})",
        ]
        if not result["configured"]:
            lines.append(
                "Set the marinetraffic_api_key plugin setting or MARINETRAFFIC_API_KEY "
                "to enable vessel_lookup and vessel_nearby."
            )
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "vessel lookup",
        "Look up a vessel by name, 7-digit IMO or 9-digit MMSI",
        arguments=(
            CliArgument("query", help="Vessel name, 7-digit IMO or 9-digit MMSI"),
            CliArgument(
                "--kind",
                choices=("auto", "name", "mmsi", "imo"),
                default="auto",
                help="How to read the query (default auto)",
            ),
            CliArgument(
                "--limit", kind=int, default=DEFAULT_LOOKUP_LIMIT,
                help="Maximum vessels/positions (default 5, max 50)",
            ),
            CliArgument(
                "--timespan-minutes", kind=int,
                help="Maximum position age in minutes (1-2880; API default 5)",
            ),
            CliArgument(
                "--no-position", flag=True,
                help="Skip position requests; return search identities only",
            ),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def vessel_lookup_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = lookup(
                ctx.services,
                query=args.get("query") or "",
                kind=args.get("kind") or "auto",
                limit=int(args["limit"]) if args.get("limit") is not None else DEFAULT_LOOKUP_LIMIT,
                timespan_minutes=args.get("timespan_minutes"),
                include_position=not bool(args.get("no_position")),
            )
        except VesselError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        query = result["query"]
        if not result["found"]:
            lines = [f"No vessels found for {query['kind']} '{query['value']}'."]
            lines.extend(_notes_lines(result["notes"]))
            return CliResult("\n".join(lines))
        summary = (
            f"{result['count']} vessel(s) for {query['kind']} '{query['value']}'"
            f" (matched {result['matched']}"
            + (", truncated" if result["truncated"] else "")
            + ")"
        )
        lines = [summary]
        lines.extend(_vessel_line(vessel) for vessel in result["vessels"])
        lines.extend(_notes_lines(result["notes"]))
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "vessel nearby",
        "Vessels in a bounding box or within a radius of a point",
        arguments=(
            CliArgument("lamin", optional=True, kind=float, help="Southern latitude bound"),
            CliArgument("lomin", optional=True, kind=float, help="Western longitude bound"),
            CliArgument("lamax", optional=True, kind=float, help="Northern latitude bound"),
            CliArgument("lomax", optional=True, kind=float, help="Eastern longitude bound"),
            CliArgument("--lat", kind=float, help="Centre latitude for a radius search"),
            CliArgument("--lon", kind=float, help="Centre longitude for a radius search"),
            CliArgument(
                "--radius-km", kind=float,
                help="Radius in km around --lat/--lon (default 25, max 250)",
            ),
            CliArgument(
                "--limit", kind=int, default=DEFAULT_NEARBY_LIMIT,
                help="Maximum vessels, nearest first (default 25, max 50)",
            ),
            CliArgument(
                "--timespan-minutes", kind=int,
                help="Maximum position age in minutes (1-2880; API default 5)",
            ),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def vessel_nearby_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = nearby(
                ctx.services,
                lamin=args.get("lamin"),
                lomin=args.get("lomin"),
                lamax=args.get("lamax"),
                lomax=args.get("lomax"),
                lat=args.get("lat"),
                lon=args.get("lon"),
                radius_km=args.get("radius_km"),
                limit=int(args["limit"]) if args.get("limit") is not None else DEFAULT_NEARBY_LIMIT,
                timespan_minutes=args.get("timespan_minutes"),
            )
        except VesselError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        query = result["query"]
        if query["mode"] == "radius":
            header = (
                f"{result['count']} vessel(s) within {query['radius_km']:g} km of "
                f"{query['lat']:.5f},{query['lon']:.5f}"
            )
        else:
            header = (
                f"{result['count']} vessel(s) in bbox "
                f"[{query['lamin']:.4f},{query['lomin']:.4f},"
                f"{query['lamax']:.4f},{query['lomax']:.4f}]"
            )
        if result["truncated"]:
            header += f" (showing {result['count']} of {result['matched']}, nearest first)"
        lines = [header]
        if not result["vessels"]:
            lines.append("No vessels with a usable position were returned.")
        lines.extend(_vessel_line(vessel, distance=True) for vessel in result["vessels"])
        lines.extend(_notes_lines(result["notes"]))
        return CliResult("\n".join(lines))
