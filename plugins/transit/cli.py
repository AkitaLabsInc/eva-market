"""CLI handlers for ``eva transit feeds|nearby|departures|ttc|alerts|realtime``."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliContext, CliResult

from .service import (
    DEFAULT_AGENCY_LIMIT,
    DEFAULT_ALERT_LIMIT,
    DEFAULT_DEPARTURE_LIMIT,
    DEFAULT_FEED_LIMIT,
    DEFAULT_NEARBY_LIMIT,
    DEFAULT_NEXT_SECONDS,
    DEFAULT_RADIUS_M,
    DEFAULT_TTC_LIMIT,
    TransitService,
    TransitServiceError,
)
from .transport import FetchError

ROOT_HELP = (
    "Usage: eva transit feeds [QUERY] [--country CC] [--type all|gtfs|gtfs_rt]\n"
    "                            [--entity vp|tu|sa] [--mdb-id N] [--status STATUS]\n"
    "                            [--source mobility_database|transitland] [--limit N]\n"
    "                            [--offset N] [--refresh] [--json]\n"
    "       eva transit nearby [PLACE] [--lat LAT --lon LON] [--radius-m M]\n"
    "                            [--limit N] [--no-routes] [--alerts] [--json]\n"
    "       eva transit departures STOP [--source transitland|tfl] [--limit N]\n"
    "                            [--next SECONDS] [--route R] [--relative-date DAY]\n"
    "                            [--no-alerts] [--json]\n"
    "       eva transit ttc [KIND] [--route R] [--vehicle V] [--stop S]\n"
    "                            [--lat LAT --lon LON] [--radius-km KM] [--query TEXT]\n"
    "                            [--all] [--limit N] [--offset N] [--json]\n"
    "       eva transit alerts [--source ttc|transitland|go|translink|tfl] [--feed FEED]\n"
    "                            [--mode MODES] [--route R] [--stop S] [--query TEXT]\n"
    "                            [--all] [--limit N] [--offset N] [--json]\n"
    "       eva transit realtime AGENCY [KIND] [--route R] [--vehicle V] [--stop S]\n"
    "                            [--query TEXT] [--all] [--limit N] [--offset N] [--json]\n"
    "\n"
    "  feeds       Mobility Database catalog discovery (keyless, world-wide) or Transitland\n"
    "  nearby      Stops within a radius of a place or coordinate (Transitland key)\n"
    "  departures  Departures for one stop (Transitland key, or TfL keyless arrivals)\n"
    "  ttc         Keyless TTC GTFS-RT textproto: vehicles, trips or alerts\n"
    "  alerts      Service alerts from TTC, Transitland, GO, TransLink or TfL\n"
    "  realtime    GO / STM / TransLink realtime feeds (GO_API_KEY, STM_API_KEY,\n"
    "              TRANSLINK_API_KEY)\n"
    "\n"
    "Keys: TRANSITLAND_API_KEY (Transitland), GO_API_KEY (Metrolinx), STM_API_KEY,\n"
    "TRANSLINK_API_KEY; set them with `eva secrets set NAME`.\n"
)


def _fmt(value: Any) -> str:
    if value is None:
        return "—"
    text = str(value)
    return text if text else "—"


def _table(headers: list[str], rows: list[list[str]]) -> str:
    widths = [len(header) for header in headers]
    for row in rows:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))
    lines = ["  ".join(header.ljust(widths[i]) for i, header in enumerate(headers))]
    lines.append("  ".join("-" * width for width in widths))
    for row in rows:
        lines.append("  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)))
    return "\n".join(lines)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False)


def _catalog_note(result: Mapping[str, Any]) -> str:
    meta = result.get("catalog") or {}
    parts = [f"catalog: {meta.get('source', '?')}"]
    if meta.get("fetched_at"):
        parts.append(f"fetched {meta['fetched_at']}")
    if meta.get("cached"):
        parts.append("cached")
    if meta.get("stale"):
        parts.append(f"STALE: {meta.get('cache_error') or 'refresh failed'}")
    if meta.get("truncated"):
        parts.append("truncated")
    if meta.get("notice"):
        parts.append(f"note: {meta['notice']}")
    return "; ".join(parts)


def _feed_note(result: Mapping[str, Any]) -> str:
    feed = result.get("feed") or {}
    text = f"fetched {feed.get('fetched_at', '?')}"
    header = feed.get("header") or {}
    if header.get("timestamp"):
        text += f" (feed header {header['timestamp']})"
    return text


def _fail(exc: BaseException, action: str) -> CliResult:
    if isinstance(exc, (TransitServiceError, FetchError, ValueError)):
        return CliResult(f"Error: {exc}", 1)
    return CliResult(f"Could not {action} ({type(exc).__name__}).", 1)


def root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    return CliResult(ROOT_HELP, 0)


def feeds(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    try:
        result = TransitService(ctx.services).feeds(
            query=args.get("query"),
            country=args.get("country"),
            data_type=args.get("type") or "all",
            entity_type=args.get("entity"),
            mdb_id=args.get("mdb_id"),
            status=args.get("status") or "any",
            source=args.get("source") or "mobility_database",
            limit=int(args.get("limit") or DEFAULT_FEED_LIMIT),
            offset=int(args.get("offset") or 0),
            refresh=bool(args.get("refresh")),
        )
    except (TransitServiceError, FetchError, ValueError) as exc:
        return _fail(exc, "search transit feeds")
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return _fail(exc, "search transit feeds")
    if args.get("json"):
        return CliResult(_json(result), 0)
    rows = []
    for feed in result["feeds"]:
        auth = feed.get("authentication") or "none"
        if feed.get("api_key_parameter_name"):
            auth += f" ({feed['api_key_parameter_name']})"
        rows.append(
            [
                _fmt(feed.get("mdb_source_id") or feed.get("id") or feed.get("onestop_id")),
                _fmt(feed.get("data_type")),
                _fmt(",".join(feed.get("entity_types") or ()) or feed.get("spec")),
                _fmt(feed.get("country_code")),
                _fmt(feed.get("provider") or feed.get("name")),
                _fmt(feed.get("status")),
                auth,
                _fmt(feed.get("direct_download") or feed.get("urls", {}).get("static_current")),
            ]
        )
    body = (
        _table(["ID", "TYPE", "ENT", "CC", "PROVIDER", "STATUS", "AUTH", "URL"], rows)
        if rows
        else "No feeds matched."
    )
    lines = [
        body,
        "",
        f"{result['count']} shown of {result['total']} matching feed(s).",
        _catalog_note(result),
        result["attribution"],
    ]
    return CliResult("\n".join(lines), 0)


def nearby(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    try:
        result = TransitService(ctx.services).nearby(
            place=args.get("place"),
            lat=args.get("lat"),
            lon=args.get("lon"),
            radius_m=int(args.get("radius_m") or DEFAULT_RADIUS_M),
            limit=int(args.get("limit") or DEFAULT_NEARBY_LIMIT),
            routes=not bool(args.get("no_routes")),
            alerts=bool(args.get("alerts")),
            refresh=bool(args.get("refresh")),
        )
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return _fail(exc, "search transit stops near that place")
    if args.get("json"):
        return CliResult(_json(result), 0)
    resolved = result.get("resolved_place")
    if resolved:
        heading = (
            f"Near {resolved['display_name']} ({result['latitude']:.5f}, "
            f"{result['longitude']:.5f}) — radius {result['radius_m']} m"
        )
    else:
        heading = (
            f"Near {result['latitude']:.5f}, {result['longitude']:.5f} — "
            f"radius {result['radius_m']} m"
        )
    rows = []
    for stop in result["stops"]:
        route_names = ", ".join(
            filter(
                None,
                (
                    route.get("short_name") or route.get("long_name") or route.get("route_id")
                    for route in stop.get("routes") or ()
                ),
            )
        )
        rows.append(
            [
                _fmt(stop.get("onestop_id") or stop.get("stop_id")),
                _fmt(stop.get("name")),
                _fmt(stop.get("distance_m")),
                _fmt(route_names),
            ]
        )
    body = (
        _table(["STOP", "NAME", "DIST M", "ROUTES"], rows)
        if rows
        else "No stops within the radius."
    )
    lines = [heading, "", body, "", f"{result['count']} stop(s) within radius."]
    if resolved:
        lines.append(f"geocoding: OpenStreetMap Nominatim ({result['geocode_attribution']})")
    lines.append(result["attribution"])
    return CliResult("\n".join(lines), 0)


def departures(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    try:
        result = TransitService(ctx.services).departures(
            stop=args.get("stop"),
            limit=int(args.get("limit") or DEFAULT_DEPARTURE_LIMIT),
            next_seconds=int(args.get("next") or DEFAULT_NEXT_SECONDS),
            route=args.get("route"),
            relative_date=args.get("relative_date"),
            alerts=not bool(args.get("no_alerts")),
            source=args.get("source") or "transitland",
        )
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return _fail(exc, "look up departures")
    if args.get("json"):
        return CliResult(_json(result), 0)
    stop = result["stop"]
    heading = f"{_fmt(stop.get('name'))} — {_fmt(stop.get('onestop_id') or stop.get('stop_id'))}"
    rows = []
    for item in result["departures"]:
        when = item.get("estimated") or item.get("scheduled") or "—"
        if item.get("estimated_utc"):
            when += f" ({item['estimated_utc']})"
        route = item.get("route_short_name") or item.get("route_id") or "—"
        delay = item.get("estimated_delay_seconds")
        rows.append(
            [
                route,
                _fmt(item.get("trip_headsign")),
                when,
                _fmt(f"{delay:+d}s" if isinstance(delay, int) else None),
                _fmt(item.get("schedule_relationship")),
                _fmt(item.get("alert_count")),
            ]
        )
    body = (
        _table(["ROUTE", "HEADSIGN", "DEPARTURE", "DELAY", "STATUS", "ALERTS"], rows)
        if rows
        else "No departures in the window."
    )
    lines = [
        heading,
        f"window: next {result['window_seconds']} s"
        + (f" · relative date {result['relative_date']}" if result.get("relative_date") else ""),
        "",
        body,
        "",
        f"{result['count']} departure(s).",
    ]
    if result.get("source") == "tfl":
        lines.append(
            "source: tfl (live predictions only; scheduled times and alerts are not included)"
        )
        for note in result.get("notes") or []:
            lines.append(f"note: {note}")
    lines.append(result["attribution"])
    return CliResult("\n".join(lines), 0)


def ttc(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    try:
        result = TransitService(ctx.services).ttc(
            kind=args.get("kind") or "vehicles",
            route=args.get("route"),
            vehicle=args.get("vehicle"),
            stop=args.get("stop"),
            lat=args.get("lat"),
            lon=args.get("lon"),
            radius_km=args.get("radius_km"),
            query=args.get("query"),
            active_only=not bool(args.get("all")),
            limit=int(args.get("limit") or DEFAULT_TTC_LIMIT),
            offset=int(args.get("offset") or 0),
        )
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return _fail(exc, "read the TTC feed")
    if args.get("json"):
        return CliResult(_json(result), 0)
    kind = result["kind"]
    rows: list[list[str]] = []
    headers: list[str]
    if kind == "vehicles":
        headers = ["VEHICLE", "ROUTE", "TRIP", "STOP", "STATUS", "LAT", "LON", "OCC", "AGE S"]
        for item in result["vehicles"]:
            rows.append(
                [
                    _fmt(item.get("vehicle_id") or item.get("label")),
                    _fmt(item.get("route_id")),
                    _fmt(item.get("trip_id")),
                    _fmt(item.get("stop_id")),
                    _fmt(item.get("current_status")),
                    _fmt(item.get("latitude")),
                    _fmt(item.get("longitude")),
                    _fmt(item.get("occupancy_status")),
                    _fmt(item.get("age_seconds")),
                ]
            )
        empty = "No vehicles matched."
    elif kind in ("subway_trips", "bus_trips"):
        headers = ["ROUTE", "TRIP", "VEHICLE", "DIR", "UPDATES", "FIRST STOP", "NEXT TIME"]
        for item in result["trip_updates"]:
            updates = item.get("stop_time_updates") or []
            first = updates[0] if updates else {}
            rows.append(
                [
                    _fmt(item.get("route_id")),
                    _fmt(item.get("trip_id")),
                    _fmt(item.get("vehicle_id") or item.get("vehicle_label")),
                    _fmt(item.get("direction_id")),
                    str(len(updates)),
                    _fmt(first.get("stop_id")),
                    _fmt(first.get("arrival_time") or first.get("departure_time")),
                ]
            )
        empty = "No trip updates matched."
    else:
        headers = ["ID", "EFFECT", "CAUSE", "ROUTES", "STOPS", "HEADER"]
        for item in result["alerts"]:
            entities = item.get("informed_entities") or []
            routes = sorted({e["route_id"] for e in entities if e.get("route_id")})
            stops = sorted({e["stop_id"] for e in entities if e.get("stop_id")})
            rows.append(
                [
                    _fmt(item.get("entity_id")),
                    _fmt(item.get("effect")),
                    _fmt(item.get("cause")),
                    _fmt(",".join(routes[:4]) + ("…" if len(routes) > 4 else "")) if routes else "—",
                    _fmt(",".join(stops[:3]) + ("…" if len(stops) > 3 else "")) if stops else "—",
                    _fmt((item.get("header_text") or "")[:70]),
                ]
            )
        empty = "No alerts matched."
    body = _table(headers, rows) if rows else empty
    lines = [
        f"TTC {kind.replace('_', ' ')}",
        f"{result['count']} shown of {result['total']} matching item(s).",
        "",
        body,
        "",
        _feed_note(result),
        result["attribution"],
    ]
    return CliResult("\n".join(lines), 0)


def alerts(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    try:
        result = TransitService(ctx.services).alerts(
            source=args.get("source") or "ttc",
            feed=args.get("feed"),
            route=args.get("route"),
            stop=args.get("stop"),
            query=args.get("query"),
            active_only=not bool(args.get("all")),
            limit=int(args.get("limit") or DEFAULT_ALERT_LIMIT),
            offset=int(args.get("offset") or 0),
            mode=args.get("mode"),
        )
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return _fail(exc, "read transit alerts")
    if args.get("json"):
        return CliResult(_json(result), 0)
    rows = []
    for item in result["alerts"]:
        entities = item.get("informed_entities") or []
        routes = sorted({e["route_id"] for e in entities if e.get("route_id")})
        stops = sorted({e["stop_id"] for e in entities if e.get("stop_id")})
        when = ""
        if item.get("active_periods"):
            when = _fmt(item["active_periods"][0].get("start"))
        rows.append(
            [
                _fmt(item.get("entity_id")),
                "yes" if item.get("active") else "no",
                _fmt(item.get("effect")),
                _fmt(item.get("cause")),
                _fmt(",".join(routes[:4])) if routes else "—",
                _fmt(",".join(stops[:3])) if stops else "—",
                _fmt(when),
                _fmt((item.get("header_text") or "")[:80]),
            ]
        )
    body = (
        _table(["ID", "ACTIVE", "EFFECT", "CAUSE", "ROUTES", "STOPS", "START", "HEADER"], rows)
        if rows
        else "No alerts matched."
    )
    lines = [
        f"{result['source']} alerts",
        f"{result['count']} shown of {result['total']} matching alert(s).",
        "",
        body,
        "",
        _feed_note(result),
        result["attribution"],
    ]
    return CliResult("\n".join(lines), 0)


def realtime(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    try:
        result = TransitService(ctx.services).realtime(
            agency=args.get("agency"),
            kind=args.get("kind") or "vehicles",
            route=args.get("route"),
            vehicle=args.get("vehicle"),
            stop=args.get("stop"),
            query=args.get("query"),
            active_only=not bool(args.get("all")),
            limit=int(args.get("limit") or DEFAULT_AGENCY_LIMIT),
            offset=int(args.get("offset") or 0),
        )
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return _fail(exc, "read the agency realtime feed")
    if args.get("json"):
        return CliResult(_json(result), 0)
    payload_key = result["kind"]
    items = result.get(payload_key) or []
    if payload_key == "vehicles":
        headers = ["VEHICLE", "ROUTE", "TRIP", "STOP", "STATUS", "LAT", "LON", "AGE S"]
        rows = [
            [
                _fmt(item.get("vehicle_id") or item.get("label")),
                _fmt(item.get("route_id")),
                _fmt(item.get("trip_id")),
                _fmt(item.get("stop_id")),
                _fmt(item.get("current_status")),
                _fmt(item.get("latitude")),
                _fmt(item.get("longitude")),
                _fmt(item.get("age_seconds")),
            ]
            for item in items
        ]
        empty = "No vehicles matched."
    elif payload_key == "trip_updates":
        headers = ["ROUTE", "TRIP", "VEHICLE", "UPDATES", "FIRST STOP", "NEXT TIME"]
        rows = []
        for item in items:
            updates = item.get("stop_time_updates") or []
            first = updates[0] if updates else {}
            rows.append(
                [
                    _fmt(item.get("route_id")),
                    _fmt(item.get("trip_id")),
                    _fmt(item.get("vehicle_id") or item.get("vehicle_label")),
                    str(len(updates)),
                    _fmt(first.get("stop_id")),
                    _fmt(first.get("arrival_time") or first.get("departure_time")),
                ]
            )
        empty = "No trip updates matched."
    else:
        headers = ["ID", "ACTIVE", "EFFECT", "CAUSE", "ROUTES", "STOPS", "HEADER"]
        rows = []
        for item in items:
            entities = item.get("informed_entities") or []
            routes = sorted({e["route_id"] for e in entities if e.get("route_id")})
            stops = sorted({e["stop_id"] for e in entities if e.get("stop_id")})
            rows.append(
                [
                    _fmt(item.get("entity_id")),
                    "yes" if item.get("active") else "no",
                    _fmt(item.get("effect")),
                    _fmt(item.get("cause")),
                    _fmt(",".join(routes[:4])) if routes else "—",
                    _fmt(",".join(stops[:3])) if stops else "—",
                    _fmt((item.get("header_text") or "")[:80]),
                ]
            )
        empty = "No alerts matched."
    body = _table(headers, rows) if rows else empty
    lines = [
        f"{result['agency']} {result['kind'].replace('_', ' ')}",
        f"{result['count']} shown of {result['total']} matching item(s).",
        "",
        body,
        "",
        _feed_note(result),
        result["attribution"],
    ]
    return CliResult("\n".join(lines), 0)
