"""CLI for ``eva bikeshare status|cities|stations|station``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import BikeShareError, BikeShareStore, CITIES

ROOT_HELP = (
    "Usage: eva bikeshare status [--json]\n"
    "       eva bikeshare cities [--json]\n"
    "       eva bikeshare stations --city CITY [--query TEXT] [--lat LAT --lon LON]\n"
    "                               [--radius-m M] [--limit N] [--json]\n"
    "       eva bikeshare station --city CITY --station-id ID [--json]\n"
    "\n"
    "  status     Sources, verified cities, feed versions, cache TTL note and caveats\n"
    "  cities     List supported city keys, names and operators\n"
    "  stations   List station availability (optional name search + nearby radius)\n"
    "  station    One station's normalized availability\n"
    "\n"
    "Cities: " + ", ".join(CITIES) + " (London uses TfL BikePoint ids like BikePoints_1).\n"
    "Availability changes minute by minute; data comes from the system operators.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _dash(value: Any) -> str:
    return "—" if value in (None, "", []) else str(value)


def _format_status(result: Mapping[str, Any]) -> str:
    lines = [
        f"Bike Share Desk {result['version']} · keyless · timeout {result['timeout_seconds']}s",
        f"  coverage: {result['coverage']}",
        "  cities:",
    ]
    for city in result.get("cities") or []:
        version = city.get("feed_version") or "version n/a"
        ttl = city.get("feed_ttl_observed_seconds")
        lines.append(
            f"    {city['key']:<9} {city['name']} — {city['source']} {version} · "
            f"{city.get('stations_observed', '—')} stations · ttl {ttl if ttl is not None else '—'}s"
        )
    lines.append(f"  cache: {result['cache']['ttl_note']}")
    lines.append("  caveats:")
    for caveat in result.get("caveats") or []:
        lines.append(f"    - {caveat}")
    return "\n".join(lines)


def _format_cities(result: Mapping[str, Any]) -> str:
    lines = [f"{result['count']} supported city key(s) · verified {result['verified_date']}"]
    for city in result.get("cities") or []:
        lines.append(
            f"  {city['key']:<9} {city['name']} · {city['operator']} · {city['source']} "
            f"{city.get('feed_version') or 'version n/a'}"
        )
    return "\n".join(lines)


def _format_station(station: Mapping[str, Any]) -> str:
    bits = [
        f"{station.get('name')} [{station.get('station_id')}]",
        f"bikes {_dash(station.get('bikes_available'))}",
    ]
    if station.get("ebikes_available") is not None:
        bits.append(f"e-bikes {station['ebikes_available']}")
    bits.append(f"docks {_dash(station.get('docks_available'))}")
    if station.get("distance_m") is not None:
        bits.append(f"{station['distance_m']} m")
    if station.get("renting") is not None:
        bits.append(f"renting={'yes' if station['renting'] else 'no'}")
    if station.get("last_reported"):
        bits.append(f"reported {station['last_reported']}")
    return "  " + " · ".join(bits)


def _format_stations(result: Mapping[str, Any]) -> str:
    head = (
        f"{result['count']} of {result['matched']} station(s) · {result['city_name']} · "
        f"{result['source']} {result.get('feed_version') or ''}".rstrip()
    )
    lines = [head]
    for station in result.get("stations") or []:
        lines.append(_format_station(station))
    if result.get("empty_note"):
        lines.append(f"  note: {result['empty_note']}")
    lines.append(f"  note: {result.get('note', '')}")
    return "\n".join(lines)


def _format_station_detail(result: Mapping[str, Any]) -> str:
    station = result.get("station") or {}
    lines = [
        f"{result.get('city_name')} · {result.get('operator')} · {result.get('source')} "
        f"{result.get('feed_version') or ''}".rstrip(),
        _format_station(station),
        f"  note: {result.get('note', '')}",
    ]
    return "\n".join(lines)


def register(plugin) -> None:
    @plugin.cli_command("bikeshare", "Bike Share Desk — public GBFS and TfL BikePoint availability")
    def bikeshare_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "bikeshare status",
        "Bike Share Desk sources, cities, feed versions and caveats",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def bikeshare_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = BikeShareStore(ctx.services).status()
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_status(result))

    @plugin.cli_command(
        "bikeshare cities",
        "List supported bike-share cities and operators",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def bikeshare_cities_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = BikeShareStore(ctx.services).cities()
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_cities(result))

    @plugin.cli_command(
        "bikeshare stations",
        "List station availability for a city",
        arguments=(
            CliArgument("--city", "City key: nyc, toronto, montreal, chicago, vancouver, london"),
            CliArgument("--query", "Case-insensitive station name substring"),
            CliArgument("--lat", "Latitude for nearby sort/filter (-90 to 90)", kind=float),
            CliArgument("--lon", "Longitude for nearby sort/filter (-180 to 180)", kind=float),
            CliArgument("--radius-m", "Radius in metres around lat/lon (1-100000)", kind=int),
            CliArgument("--limit", "Max stations (1-30, default 10)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def bikeshare_stations_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = BikeShareStore(ctx.services).stations(
                args.get("city"),
                query=args.get("query"),
                lat=args.get("lat"),
                lon=args.get("lon"),
                radius_m=args.get("radius_m"),
                limit=args.get("limit"),
            )
        except BikeShareError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_stations(result))

    @plugin.cli_command(
        "bikeshare station",
        "One station's normalized availability",
        arguments=(
            CliArgument("--city", "City key: nyc, toronto, montreal, chicago, vancouver, london"),
            CliArgument("--station-id", "Station id (London: BikePoints_1 or 1)"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def bikeshare_station_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = BikeShareStore(ctx.services).station(
                args.get("city"), args.get("station_id")
            )
        except BikeShareError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_station_detail(result))
