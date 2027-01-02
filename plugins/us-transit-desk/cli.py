"""CLI for ``eva us-transit status|routes|stops|next|route|realtime``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .service import (
    DEFAULT_NEXT_LIMIT,
    DEFAULT_NEAR_LIMIT,
    DEFAULT_REALTIME_LIMIT,
    DEFAULT_ROUTE_LIMIT,
    MAX_NEXT_LIMIT,
    MAX_NEAR_LIMIT,
    MAX_REALTIME_LIMIT,
    MAX_ROUTE_LIMIT,
    UsTransitError,
    UsTransitService,
)

ROOT_HELP = (
    "Usage: eva us-transit status [--agency AGENCY] [--no-probe] [--json]\n"
    "       eva us-transit routes AGENCY [QUERY] [--limit N] [--offset N] [--refresh] [--json]\n"
    "       eva us-transit stops AGENCY --lat LAT --lon LON [--radius-km KM]\n"
    "                         [--limit N] [--refresh] [--json]\n"
    "       eva us-transit next AGENCY STOP [--limit N] [--date YYYY-MM-DD] [--refresh] [--json]\n"
    "       eva us-transit route AGENCY ROUTE [--date YYYY-MM-DD] [--refresh] [--json]\n"
    "       eva us-transit realtime AGENCY [--lat LAT --lon LON] [--radius-km KM]\n"
    "                         [--route R] [--limit N] [--json]\n"
    "\n"
    "  status    Per-agency feed verification, cache state and settings (keys never shown)\n"
    "  routes    List/search an agency's routes from static GTFS\n"
    "  stops     Stops near a latitude/longitude (haversine, default radius 2 km)\n"
    "  next      Next scheduled departures today for a stop (agency feed timezone)\n"
    "  route     One route's stops in trip order\n"
    "  realtime  Live GTFS-RT vehicle positions (labelled key-missing/health-only where applicable)\n"
    "\n"
    "Agencies: mta-nyc septa-bus septa-rail king-county-metro la-metro-bus la-metro-rail\n"
    "          capmetro mbta cta wmata-bus wmata-rail bart sf-muni rtd-denver dart-dallas\n"
    "          marta-atlanta valley-metro-phoenix via-san-antonio mts-san-diego metro-houston\n"
    "          trimet-portland\n"
    "Every subcommand supports --json. CTA realtime needs cta_api_key (or CTA_API_KEY env);\n"
    "WMATA (bus+rail, incl. static GTFS) needs wmata_api_key (or WMATA_API_KEY env, api_key\n"
    "header); SF Muni realtime needs sf511_api_key (or SF511_API_KEY env). MBTA's\n"
    "mbta_api_key is optional — its standard .pb feeds are keyless. LA Metro (Swiftly),\n"
    "MTS, Houston, TriMet, Dallas DART, Valley Metro and BART realtime are health-only.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _fmt(value: Any) -> str:
    if value is None:
        return "—"
    text = str(value)
    return text if text else "—"


def register(plugin) -> None:
    @plugin.cli_command("us-transit", "US transit GTFS + GTFS-Realtime (21 agencies)")
    def us_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "us-transit status",
        "Per-agency feed verification, cache state and settings",
        arguments=(
            CliArgument("--agency", "Single agency key (default: all agencies)"),
            CliArgument("--no-probe", "Skip live network probes (verification notes + cache state only)", flag=True),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = UsTransitService(ctx.services).status(args.get("agency"), probe=not bool(args.get("no_probe")))
        except UsTransitError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"us-transit status failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        settings = result.get("settings") or {}
        def _kp(name):
            return "set" if (settings.get(name) or {}).get("present") else "missing"
        lines = [
            f"US Transit Desk {result['version']}: verified {result['verified_at']} · "
            f"cache TTL {settings.get('cache_ttl_seconds')}s · timeout {settings.get('request_timeout_seconds')}s · "
            f"cta_api_key {_kp('cta_api_key')} · wmata_api_key {_kp('wmata_api_key')} · "
            f"sf511_api_key {_kp('sf511_api_key')} · mbta_api_key {_kp('mbta_api_key')} (optional)"
        ]
        for entry in result.get("agencies") or []:
            static = entry.get("static") or {}
            cache = static.get("cache") or {}
            realtime = entry.get("realtime") or {}
            lines.append(
                f"  {entry.get('agency')}: realtime={realtime.get('mode')} · static-cache "
                f"{'present' if cache.get('present') else 'cold'} · counts {_fmt(cache.get('counts'))}"
            )
        for probe in result.get("probes") or []:
            state = "ok" if probe.get("ok") else "FAILED"
            detail = probe.get("error") or probe.get("counts") or probe.get("reason")
            extra = f" · {probe.get('bytes')} bytes" if probe.get("bytes") is not None else ""
            lines.append(f"  [{state}] {probe.get('name')}{extra}" + (f" · {detail}" if detail is not None else ""))
        if not result.get("probes"):
            lines.append("  probes: skipped (--no-probe)")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "us-transit routes",
        "List/search an agency's routes from static GTFS",
        arguments=(
            CliArgument("agency", "Agency key (mta-nyc, mbta, septa-bus, ...)"),
            CliArgument("query", "Free-text match over route_id/short/long name", optional=True),
            CliArgument("--limit", f"Maximum routes (1-{MAX_ROUTE_LIMIT})", kind=int, default=DEFAULT_ROUTE_LIMIT),
            CliArgument("--offset", "Routes to skip", kind=int, default=0),
            CliArgument("--refresh", "Re-download the GTFS feed, bypassing cache", flag=True),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def routes_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        agency = args.get("agency")
        if not agency:
            return CliResult("✗ agency is required (e.g. mta-nyc, mbta, septa-bus).", 1)
        try:
            result = UsTransitService(ctx.services).transit_routes(
                agency,
                args.get("query"),
                limit=args.get("limit") if args.get("limit") is not None else DEFAULT_ROUTE_LIMIT,
                offset=args.get("offset") or 0,
                refresh=bool(args.get("refresh")),
            )
        except UsTransitError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001
            return _fail(f"us-transit routes failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        feed = result.get("feed") or {}
        lines = [
            f"{result.get('label')} routes: {result['count']} shown of {result['total']} matching · "
            f"feed {_fmt(feed.get('fetched_at'))} ({'cached' if feed.get('cached') else 'fresh'}) · counts {_fmt(feed.get('counts'))}"
        ]
        for route in result.get("routes") or []:
            lines.append(
                f"  {_fmt(route.get('route_short_name') or route.get('route_id'))} [{_fmt(route.get('route_id'))}] "
                f"{_fmt(route.get('route_long_name'))} · type {_fmt(route.get('route_type'))}"
            )
        if not result.get("routes"):
            lines.append("  No matching routes.")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "us-transit stops",
        "Stops near a latitude/longitude (haversine over stops.txt)",
        arguments=(
            CliArgument("agency", "Agency key (mta-nyc, mbta, septa-bus, ...)"),
            CliArgument("--lat", "Latitude (required)"),
            CliArgument("--lon", "Longitude (required)"),
            CliArgument("--radius-km", "Search radius in km (default 2)", kind=float, default=2.0),
            CliArgument("--limit", f"Maximum stops (1-{MAX_NEAR_LIMIT})", kind=int, default=DEFAULT_NEAR_LIMIT),
            CliArgument("--refresh", "Re-download the GTFS feed, bypassing cache", flag=True),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def stops_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        agency = args.get("agency")
        if not agency:
            return CliResult("✗ agency is required (e.g. mta-nyc, mbta, septa-bus).", 1)
        if args.get("lat") is None or args.get("lon") is None:
            return CliResult("✗ --lat and --lon are required.", 1)
        try:
            result = UsTransitService(ctx.services).transit_stops_near(
                agency,
                args.get("lat"),
                args.get("lon"),
                radius_km=args.get("radius_km") if args.get("radius_km") is not None else 2.0,
                limit=args.get("limit") if args.get("limit") is not None else DEFAULT_NEAR_LIMIT,
                refresh=bool(args.get("refresh")),
            )
        except UsTransitError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001
            return _fail(f"us-transit stops failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        lines = [f"{result.get('label')} stops within {result['radius_km']} km of ({result['latitude']}, {result['longitude']}): {result['count']} shown of {result['total']}"]
        for stop in result.get("stops") or []:
            lines.append(f"  [{stop.get('distance_km')} km] {_fmt(stop.get('stop_name'))} (id {_fmt(stop.get('stop_id'))}, code {_fmt(stop.get('stop_code'))})")
        if not result.get("stops"):
            lines.append("  No stops within that radius.")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "us-transit next",
        "Next scheduled departures today for a stop (agency feed timezone)",
        arguments=(
            CliArgument("agency", "Agency key (mta-nyc, mbta, septa-bus, ...)"),
            CliArgument("stop", "Stop id/code/name"),
            CliArgument("--limit", f"Maximum departures (1-{MAX_NEXT_LIMIT})", kind=int, default=DEFAULT_NEXT_LIMIT),
            CliArgument("--date", "Service date YYYY-MM-DD (default today, agency feed timezone)"),
            CliArgument("--refresh", "Re-download the GTFS feed, bypassing cache", flag=True),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def next_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        agency = args.get("agency")
        stop = args.get("stop") or args.get("stop_id")
        if not agency:
            return CliResult("✗ agency is required (e.g. mta-nyc, mbta, septa-bus).", 1)
        if not stop:
            return CliResult("✗ stop is required (stop_id, stop_code or stop name).", 1)
        try:
            result = UsTransitService(ctx.services).transit_next(
                agency,
                stop,
                limit=args.get("limit") if args.get("limit") is not None else DEFAULT_NEXT_LIMIT,
                date_value=args.get("date"),
                refresh=bool(args.get("refresh")),
            )
        except UsTransitError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001
            return _fail(f"us-transit next failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        stop_info = result.get("stop") or {}
        lines = [
            f"Next departures from {_fmt(stop_info.get('stop_name'))} (id {_fmt(stop_info.get('stop_id'))}, {result.get('label')}) "
            f"on {result['date']} ({result['timezone']}, from {result['reference_now']}): {result['count']}"
        ]
        if result.get("matched_stop_count", 1) > 1:
            lines.append(f"  note: {result['matched_stop_count']} stops matched; showing the first — pass an exact stop_id to be precise.")
        for dep in result.get("departures") or []:
            when = dep.get("in_minutes")
            when_text = f" in {when} min" if when is not None else ""
            lines.append(
                f"  {_fmt(dep.get('scheduled_time_local'))}{when_text} · route {_fmt(dep.get('route_short_name') or dep.get('route_id'))} "
                f"({_fmt(dep.get('route_long_name'))}) → {_fmt(dep.get('trip_headsign'))} · trip {_fmt(dep.get('trip_id'))}"
            )
        if not result.get("departures"):
            lines.append("  No departures remaining for that service date in the cached feed (check the date/feed range).")
        lines.append("  Scheduled times, not realtime-adjusted.")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "us-transit route",
        "One route's stops in trip order",
        arguments=(
            CliArgument("agency", "Agency key (mta-nyc, mbta, septa-bus, ...)"),
            CliArgument("route", "route_id, short name or long name"),
            CliArgument("--date", "Service date YYYY-MM-DD (default today, agency feed timezone)"),
            CliArgument("--refresh", "Re-download the GTFS feed, bypassing cache", flag=True),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def route_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        agency = args.get("agency")
        route_query = args.get("route")
        if not agency:
            return CliResult("✗ agency is required (e.g. mta-nyc, mbta, septa-bus).", 1)
        if not route_query:
            return CliResult("✗ route is required.", 1)
        try:
            result = UsTransitService(ctx.services).transit_route_detail(agency, route_query, date_value=args.get("date"), refresh=bool(args.get("refresh")))
        except UsTransitError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001
            return _fail(f"us-transit route failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        route = result.get("route") or {}
        lines = [
            f"Route {_fmt(route.get('route_short_name') or route.get('route_id'))} [{_fmt(route.get('route_id'))}] {_fmt(route.get('route_long_name'))} ({result.get('label')}) — "
            f"trip {_fmt(result.get('trip_id'))} → {_fmt(result.get('trip_headsign'))} on {result['date']}: {result['count']} stop(s)"
        ]
        for stop in result.get("stops") or []:
            lines.append(f"  {_fmt(stop.get('stop_sequence'))}. {_fmt(stop.get('stop_name'))} (id {_fmt(stop.get('stop_id'))}) @ {_fmt(stop.get('departure_time') or stop.get('arrival_time'))}")
        if not result.get("stops"):
            lines.append("  No stop_times found for this route in the cached feed.")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "us-transit realtime",
        "Live GTFS-RT vehicle positions (labelled health result where applicable)",
        arguments=(
            CliArgument("agency", "Agency key (mta-nyc, mbta, septa-bus, ...)"),
            CliArgument("--lat", "Latitude for proximity filter (with --lon)"),
            CliArgument("--lon", "Longitude for proximity filter (with --lat)"),
            CliArgument("--radius-km", "Proximity radius in km (default 2 when lat/lon given)", kind=float),
            CliArgument("--route", "Optional route_id filter"),
            CliArgument("--limit", f"Maximum vehicles (1-{MAX_REALTIME_LIMIT})", kind=int, default=DEFAULT_REALTIME_LIMIT),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def realtime_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        agency = args.get("agency")
        if not agency:
            return CliResult("✗ agency is required (e.g. mta-nyc, mbta, septa-bus).", 1)
        try:
            result = UsTransitService(ctx.services).transit_realtime(
                agency,
                args.get("lat"),
                args.get("lon"),
                radius_km=args.get("radius_km"),
                route=args.get("route"),
                limit=args.get("limit") if args.get("limit") is not None else DEFAULT_REALTIME_LIMIT,
            )
        except UsTransitError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001
            return _fail(f"us-transit realtime failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        vp = result.get("vehiclepositions") or {}
        lines = [
            f"{result.get('label')} GTFS-RT [{result.get('mode')}]: decoded={result.get('decoded')} · vehicles {result.get('count')} shown of {result.get('total')} "
            f"(skipped {result.get('skipped')}) · VP {_fmt(vp.get('bytes'))} bytes · fetched {result.get('fetched_at')}"
        ]
        for label in ("tripupdates", "alerts"):
            health = result.get(label) or {}
            lines.append(f"  {label}: {'ok' if health.get('ok') else 'FAILED'} · {_fmt(health.get('bytes'))} bytes · {_fmt(health.get('entities'))} entities")
        for vehicle in result.get("vehicles") or []:
            dist = f" · {vehicle.get('distance_km')} km" if vehicle.get("distance_km") is not None else ""
            lines.append(
                f"  vehicle {_fmt(vehicle.get('vehicle_id'))} route {_fmt(vehicle.get('route_id'))} trip {_fmt(vehicle.get('trip_id'))} "
                f"at ({vehicle.get('latitude')}, {vehicle.get('longitude')}){dist} · {_fmt(vehicle.get('timestamp_iso'))}"
            )
        if not result.get("vehicles"):
            lines.append(f"  No vehicles to show. {result.get('note')}")
        return CliResult("\n".join(lines))
