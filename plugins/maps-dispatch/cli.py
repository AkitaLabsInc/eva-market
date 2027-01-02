"""CLI for ``eva maps-dispatch status|geocode|route``."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import MapsError, geocode, route, status

ROOT_HELP = (
    "Usage: eva maps-dispatch status [--json]\n"
    "       eva maps-dispatch geocode QUERY [--limit N] [--json]\n"
    "       eva maps-dispatch route ORIGIN DESTINATION [--json]\n"
    "\n"
    "Uses Mapbox geocoding and driving directions. Provide ORIGIN/DESTINATION as "
    "'lat,lon' or place names. Set the mapbox_token setting or MAPBOX_TOKEN."
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def register(plugin) -> None:
    @plugin.cli_command("maps-dispatch", "Mapbox geocoding and driving directions")
    def maps_dispatch_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "maps-dispatch status",
        "Show whether a Mapbox token is configured",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def maps_dispatch_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = status(ctx.services)
        except MapsError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        state = "configured" if result["configured"] else "not configured"
        source = result["token_source"] or "—"
        return CliResult(
            f"Maps dispatch: Mapbox token {state} (source {source}) · services "
            f"{','.join(result['services'])} · profile {result['profile']}"
        )

    @plugin.cli_command(
        "maps-dispatch geocode",
        "Forward-geocode a place name or address",
        arguments=(
            CliArgument("query", help="Place name or address"),
            CliArgument("--limit", "Maximum places (1-10)", kind=int, default=5),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def maps_dispatch_geocode_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = geocode(ctx.services, str(args.get("query") or ""), int(args.get("limit", 5)))
        except MapsError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        if not result["places"]:
            return CliResult(f"No places found for '{result['query']}'.")
        lines = []
        for place in result["places"]:
            lines.append(
                f"{place['full_name'] or place['name']} ({place['lat']}, {place['lon']})"
            )
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "maps-dispatch route",
        "Driving distance and duration between two points",
        arguments=(
            CliArgument("origin", help="Origin 'lat,lon' or place name"),
            CliArgument("destination", help="Destination 'lat,lon' or place name"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def maps_dispatch_route_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = route(
                ctx.services,
                str(args.get("origin") or ""),
                str(args.get("destination") or ""),
            )
        except MapsError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(
            f"{result['origin']['name']} → {result['destination']['name']}: "
            f"{result['distance_km']} km, {result['duration_min']} min (driving)"
        )
