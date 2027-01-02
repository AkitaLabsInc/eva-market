"""CLI for ``eva niagara-region status|routes|stops|next|route|realtime|waste|opendata|news``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .service import (
    DEFAULT_NEWS_LIMIT,
    DEFAULT_NEXT_LIMIT,
    DEFAULT_NEAR_LIMIT,
    DEFAULT_OPENDATA_LIMIT,
    DEFAULT_REALTIME_LIMIT,
    DEFAULT_ROUTE_LIMIT,
    MAX_NEWS_LIMIT,
    MAX_NEXT_LIMIT,
    MAX_NEAR_LIMIT,
    MAX_OPENDATA_LIMIT,
    MAX_REALTIME_LIMIT,
    MAX_ROUTE_LIMIT,
    NiagaraError,
    NiagaraService,
)

ROOT_HELP = (
    "Usage: eva niagara-region status [--no-probe] [--json]\n"
    "       eva niagara-region routes [QUERY] [--limit N] [--offset N] [--refresh] [--json]\n"
    "       eva niagara-region stops --lat LAT --lon LON [--radius-km KM]\n"
    "                         [--limit N] [--refresh] [--json]\n"
    "       eva niagara-region next STOP [--limit N] [--date YYYY-MM-DD] [--refresh] [--json]\n"
    "       eva niagara-region route ROUTE [--date YYYY-MM-DD] [--refresh] [--json]\n"
    "       eva niagara-region realtime [--lat LAT --lon LON] [--radius-km KM]\n"
    "                         [--route R] [--limit N] [--json]\n"
    "       eva niagara-region waste [--address TEXT] [--municipality NAME] [--json]\n"
    "       eva niagara-region opendata [QUERY] [--org SLUG] [--limit N] [--offset N] [--json]\n"
    "       eva niagara-region news [--limit N] [--json]\n"
    "\n"
    "  status    Feed reachability/sizes/dates, cache state and settings\n"
    "  routes    List/search Niagara Region Transit routes from static GTFS\n"
    "  stops     Stops near a latitude/longitude (haversine, default radius 2 km)\n"
    "  next      Next scheduled departures today for a stop (America/Toronto)\n"
    "  route     One route's stops in trip order\n"
    "  realtime  Live GTFS-RT vehicle positions near a point (health-only if undecodable)\n"
    "  waste     Guide-based Week A/B garbage cycle for a municipality/address\n"
    "  opendata  Search Niagara Open Data (CKAN package_search)\n"
    "  news      Latest Region news posts\n"
    "\n"
    "Every subcommand supports --json. Waste results are guide-based (2027 Waste\n"
    "Collection Guide); confirm your exact day in the Region finder/app.\n"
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
    @plugin.cli_command("niagara-region", "Niagara Region transit, waste, open data and news")
    def niagara_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "niagara-region status",
        "Feed reachability/sizes/dates, cache state and settings",
        arguments=(
            CliArgument("--no-probe", "Skip live network probes (cache state + verification notes only)", flag=True),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = NiagaraService(ctx.services).status(probe=not bool(args.get("no_probe")))
        except NiagaraError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"niagara-region status failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        cache = result.get("cache") or {}
        lines = [
            f"Niagara Region Desk {result['version']}: verified {result['verified_at']} · "
            f"cache TTL {result['settings']['cache_ttl_seconds']}s · timeout {result['settings']['request_timeout_seconds']}s",
            f"  GTFS cache: {'present' if cache.get('present') else 'cold'} · fetched {_fmt(cache.get('fetched_at'))} · "
            f"counts {_fmt(cache.get('counts'))} · zip {_fmt(cache.get('zip_bytes'))} bytes",
        ]
        for probe in result.get("probes") or []:
            state = "ok" if probe.get("ok") else "FAILED"
            detail = probe.get("error") or probe.get("counts") or probe.get("organization_dataset_count") or probe.get("posts_on_page")
            extra = f" · {probe.get('bytes')} bytes" if probe.get("bytes") is not None else ""
            lines.append(f"  [{state}] {probe.get('name')}{extra}" + (f" · {detail}" if detail is not None else ""))
        if not result.get("probes"):
            lines.append("  probes: skipped (--no-probe)")
        lines.append("  waste: Week A = Fort Erie, Niagara-on-the-Lake, Pelham, St. Catharines, Thorold, Wainfleet, West Lincoln; Week B = Grimsby, Lincoln, Niagara Falls, Port Colborne, Welland")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "niagara-region routes",
        "List/search Niagara Region Transit routes from static GTFS",
        arguments=(
            CliArgument("query", "Free-text match over route_id/short/long name", optional=True),
            CliArgument("--limit", f"Maximum routes (1-{MAX_ROUTE_LIMIT})", kind=int, default=DEFAULT_ROUTE_LIMIT),
            CliArgument("--offset", "Routes to skip", kind=int, default=0),
            CliArgument("--refresh", "Re-download the GTFS feed, bypassing cache", flag=True),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def routes_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = NiagaraService(ctx.services).transit_routes(
                args.get("query"),
                limit=args.get("limit") if args.get("limit") is not None else DEFAULT_ROUTE_LIMIT,
                offset=args.get("offset") or 0,
                refresh=bool(args.get("refresh")),
            )
        except NiagaraError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001
            return _fail(f"niagara-region routes failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        feed = result.get("feed") or {}
        lines = [
            f"Niagara routes: {result['count']} shown of {result['total']} matching · "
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
        "niagara-region stops",
        "Stops near a latitude/longitude (haversine over stops.txt)",
        arguments=(
            CliArgument("--lat", "Latitude (required)"),
            CliArgument("--lon", "Longitude (required)"),
            CliArgument("--radius-km", "Search radius in km (default 2)", kind=float, default=2.0),
            CliArgument("--limit", f"Maximum stops (1-{MAX_NEAR_LIMIT})", kind=int, default=DEFAULT_NEAR_LIMIT),
            CliArgument("--refresh", "Re-download the GTFS feed, bypassing cache", flag=True),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def stops_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        if args.get("lat") is None or args.get("lon") is None:
            return CliResult("✗ --lat and --lon are required.", 1)
        try:
            result = NiagaraService(ctx.services).transit_stops_near(
                args.get("lat"),
                args.get("lon"),
                radius_km=args.get("radius_km") if args.get("radius_km") is not None else 2.0,
                limit=args.get("limit") if args.get("limit") is not None else DEFAULT_NEAR_LIMIT,
                refresh=bool(args.get("refresh")),
            )
        except NiagaraError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001
            return _fail(f"niagara-region stops failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        lines = [f"Stops within {result['radius_km']} km of ({result['latitude']}, {result['longitude']}): {result['count']} shown of {result['total']}"]
        for stop in result.get("stops") or []:
            lines.append(f"  [{stop.get('distance_km')} km] {_fmt(stop.get('stop_name'))} (id {_fmt(stop.get('stop_id'))}, code {_fmt(stop.get('stop_code'))})")
        if not result.get("stops"):
            lines.append("  No stops within that radius.")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "niagara-region next",
        "Next scheduled departures today for a stop (America/Toronto service day)",
        arguments=(
            CliArgument("stop", "Stop id/code/name"),
            CliArgument("--limit", f"Maximum departures (1-{MAX_NEXT_LIMIT})", kind=int, default=DEFAULT_NEXT_LIMIT),
            CliArgument("--date", "Service date YYYY-MM-DD (default today, America/Toronto)"),
            CliArgument("--refresh", "Re-download the GTFS feed, bypassing cache", flag=True),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def next_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        stop = args.get("stop") or args.get("stop_id")
        if not stop:
            return CliResult("✗ --stop is required (stop_id, stop_code or stop name).", 1)
        try:
            result = NiagaraService(ctx.services).transit_next(
                stop,
                limit=args.get("limit") if args.get("limit") is not None else DEFAULT_NEXT_LIMIT,
                date_value=args.get("date"),
                refresh=bool(args.get("refresh")),
            )
        except NiagaraError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001
            return _fail(f"niagara-region next failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        stop_info = result.get("stop") or {}
        lines = [
            f"Next departures from {_fmt(stop_info.get('stop_name'))} (id {_fmt(stop_info.get('stop_id'))}) "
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
        "niagara-region route",
        "One route's stops in trip order",
        arguments=(
            CliArgument("route", "route_id, short name or long name"),
            CliArgument("--date", "Service date YYYY-MM-DD (default today, America/Toronto)"),
            CliArgument("--refresh", "Re-download the GTFS feed, bypassing cache", flag=True),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def route_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        route_query = args.get("route")
        if not route_query:
            return CliResult("✗ --route is required.", 1)
        try:
            result = NiagaraService(ctx.services).transit_route_detail(route_query, date_value=args.get("date"), refresh=bool(args.get("refresh")))
        except NiagaraError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001
            return _fail(f"niagara-region route failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        route = result.get("route") or {}
        lines = [
            f"Route {_fmt(route.get('route_short_name') or route.get('route_id'))} [{_fmt(route.get('route_id'))}] {_fmt(route.get('route_long_name'))} — "
            f"trip {_fmt(result.get('trip_id'))} → {_fmt(result.get('trip_headsign'))} on {result['date']}: {result['count']} stop(s)"
        ]
        for stop in result.get("stops") or []:
            lines.append(f"  {_fmt(stop.get('stop_sequence'))}. {_fmt(stop.get('stop_name'))} (id {_fmt(stop.get('stop_id'))}) @ {_fmt(stop.get('departure_time') or stop.get('arrival_time'))}")
        if not result.get("stops"):
            lines.append("  No stop_times found for this route in the cached feed.")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "niagara-region realtime",
        "Live GTFS-RT vehicle positions (health-only if undecodable)",
        arguments=(
            CliArgument("--lat", "Latitude for proximity filter (with --lon)"),
            CliArgument("--lon", "Longitude for proximity filter (with --lat)"),
            CliArgument("--radius-km", "Proximity radius in km (default 2 when lat/lon given)", kind=float),
            CliArgument("--route", "Optional route_id filter"),
            CliArgument("--limit", f"Maximum vehicles (1-{MAX_REALTIME_LIMIT})", kind=int, default=DEFAULT_REALTIME_LIMIT),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def realtime_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = NiagaraService(ctx.services).transit_realtime(
                args.get("lat"),
                args.get("lon"),
                radius_km=args.get("radius_km"),
                route=args.get("route"),
                limit=args.get("limit") if args.get("limit") is not None else DEFAULT_REALTIME_LIMIT,
            )
        except NiagaraError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001
            return _fail(f"niagara-region realtime failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        vp = result.get("vehiclepositions") or {}
        lines = [
            f"Niagara GTFS-RT: decoded={result.get('decoded')} · vehicles {result.get('count')} shown of {result.get('total')} "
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

    @plugin.cli_command(
        "niagara-region waste",
        "Guide-based Week A/B garbage cycle for a municipality/address",
        arguments=(
            CliArgument("--address", "Address text (municipality detected when named)"),
            CliArgument("--municipality", "Municipality name, e.g. 'St. Catharines'"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def waste_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = NiagaraService(ctx.services).waste_lookup(args.get("address"), args.get("municipality"))
        except NiagaraError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001
            return _fail(f"niagara-region waste failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        lines = ["Waste collection (guide-based, 2027 Waste Collection Guide):"]
        muni = result.get("municipality")
        if muni:
            lines.append(f"  {muni['name']}: garbage {muni['garbage_week']} (biweekly)")
        else:
            lines.append("  No municipality recognised — full mapping:")
            lines.append(f"  Week A: {', '.join(result['week_a'])}")
            lines.append(f"  Week B: {', '.join(result['week_b'])}")
        lines.append("  Green bin (organics): weekly · curb by 7:00 a.m.")
        lines.append(f"  Finder: {result['finder_url']}")
        lines.append(f"  Guide: {result['guide_url']}")
        lines.append(result.get("note") or "")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "niagara-region opendata",
        "Search Niagara Open Data (CKAN package_search)",
        arguments=(
            CliArgument("query", "CKAN free-text query", optional=True),
            CliArgument("--org", "Organization slug filter, e.g. niagara-region"),
            CliArgument("--limit", f"CKAN rows (1-{MAX_OPENDATA_LIMIT})", kind=int, default=DEFAULT_OPENDATA_LIMIT),
            CliArgument("--offset", "CKAN start offset", kind=int, default=0),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def opendata_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = NiagaraService(ctx.services).opendata_search(
                args.get("query"),
                org=args.get("org"),
                limit=args.get("limit") if args.get("limit") is not None else DEFAULT_OPENDATA_LIMIT,
                offset=args.get("offset") or 0,
            )
        except NiagaraError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001
            return _fail(f"niagara-region opendata failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        lines = [f"Niagara Open Data: {result['count']} shown of {result.get('total')} datasets (query={_fmt(result.get('query'))}, org={_fmt(result.get('org'))})"]
        for ds in result.get("datasets") or []:
            lines.append(f"  {_fmt(ds.get('title') or ds.get('name'))} · {_fmt(ds.get('num_resources'))} resources · modified {_fmt(ds.get('metadata_modified'))}")
        if not result.get("datasets"):
            lines.append("  No matching datasets.")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "niagara-region news",
        "Latest Region news posts",
        arguments=(
            CliArgument("--limit", f"Maximum posts (1-{MAX_NEWS_LIMIT})", kind=int, default=DEFAULT_NEWS_LIMIT),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def news_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = NiagaraService(ctx.services).region_news(args.get("limit") if args.get("limit") is not None else DEFAULT_NEWS_LIMIT)
        except NiagaraError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001
            return _fail(f"niagara-region news failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        lines = [f"Niagara Region news: {result['count']} post(s) from the listing page"]
        for post in result.get("posts") or []:
            lines.append(f"  {post['title']}")
            lines.append(f"      {post['url']}")
        if not result.get("posts"):
            lines.append("  No posts parsed from the listing page.")
        return CliResult("\n".join(lines))
