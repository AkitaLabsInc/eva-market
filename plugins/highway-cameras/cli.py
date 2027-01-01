"""CLI handlers for ``eva highway-cameras search|near|info|snapshot``."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliContext, CliResult

from .service import (
    DEFAULT_NEAR_LIMIT,
    DEFAULT_RADIUS_KM,
    DEFAULT_SEARCH_LIMIT,
    CameraService,
    CameraServiceError,
)
from .transport import FetchError

ROOT_HELP = (
    "Usage: eva highway-cameras search [QUERY] [--roadway TEXT] [--location TEXT]\n"
    "                                   [--region NAME] [--county TEXT] [--limit N]\n"
    "                                   [--offset N] [--refresh] [--json]\n"
    "       eva highway-cameras near [PLACE] [--lat LAT --lon LON] [--radius-km KM]\n"
    "                                   [--limit N] [--refresh] [--json]\n"
    "       eva highway-cameras info CAMERA [--refresh] [--json]\n"
    "       eva highway-cameras snapshot CAMERA [--image-id N] [--view TEXT]\n"
    "                                   [--refresh] [--json]\n"
    "\n"
    "  search    Search Ontario 511 cameras by roadway, location words or free text\n"
    "  near      Cameras near a place name or a latitude/longitude\n"
    "  info      Details and views for one camera (site id, source id, image id or name)\n"
    "  snapshot  Download a camera view as a JPEG into the plugin data directory\n"
    "\n"
    "Source: Ontario 511 (https://511on.ca) — Open Government Licence - Ontario.\n"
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
    catalog = result.get("catalog") or {}
    text = f"catalogue {catalog.get('record_count', '?')} cameras from {catalog.get('source', '?')}"
    if catalog.get("fetched_at"):
        text += f", fetched {catalog['fetched_at']}"
    if catalog.get("stale"):
        text += f" — STALE cache used: {catalog.get('cache_error') or 'refresh failed'}"
    elif catalog.get("notice"):
        text += f" — note: {catalog['notice']}"
    return text


def root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    return CliResult(ROOT_HELP, 0)


def search(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    try:
        result = CameraService(ctx.services).search(
            query=args.get("query"),
            roadway=args.get("roadway"),
            location=args.get("location"),
            region=args.get("region"),
            county=args.get("county"),
            limit=int(args.get("limit") or DEFAULT_SEARCH_LIMIT),
            offset=int(args.get("offset") or 0),
            refresh=bool(args.get("refresh")),
        )
    except CameraServiceError as exc:
        return CliResult(f"Error: {exc}", 1)
    except FetchError as exc:
        return CliResult(f"Error: {exc}", 1)
    except ValueError as exc:
        return CliResult(f"Error: {exc}", 1)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return CliResult(f"Could not search Ontario 511 cameras ({type(exc).__name__}).", 1)

    if args.get("json"):
        return CliResult(_json(result), 0)

    rows = [
        [
            _fmt(camera.get("id")),
            _fmt(camera.get("roadway")),
            _fmt(camera.get("location")),
            _fmt(camera.get("county")),
            _fmt(camera.get("region")),
            str(camera.get("available_view_count", 0)),
        ]
        for camera in result["cameras"]
    ]
    body = (
        _table(["ID", "ROADWAY", "LOCATION", "COUNTY", "REGION", "VIEWS"], rows)
        if rows
        else "No cameras matched."
    )
    lines = [
        body,
        "",
        f"{result['count']} shown of {result['total']} matching camera(s); "
        f"{result['total_catalog']} in the catalogue.",
        _catalog_note(result),
        result["attribution"],
    ]
    return CliResult("\n".join(lines), 0)


def near(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    try:
        result = CameraService(ctx.services).near(
            place=args.get("place"),
            lat=args.get("lat"),
            lon=args.get("lon"),
            radius_km=args.get("radius_km") if args.get("radius_km") is not None else DEFAULT_RADIUS_KM,
            limit=int(args.get("limit") or DEFAULT_NEAR_LIMIT),
            refresh=bool(args.get("refresh")),
        )
    except CameraServiceError as exc:
        return CliResult(f"Error: {exc}", 1)
    except FetchError as exc:
        return CliResult(f"Error: {exc}", 1)
    except ValueError as exc:
        return CliResult(f"Error: {exc}", 1)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return CliResult(f"Could not search cameras near that place ({type(exc).__name__}).", 1)

    if args.get("json"):
        return CliResult(_json(result), 0)

    resolved = result.get("resolved_place")
    if resolved:
        heading = (
            f"Near {resolved['display_name']} ({resolved['latitude']:.5f}, "
            f"{resolved['longitude']:.5f}) — radius {result['radius_km']:g} km"
        )
    else:
        heading = (
            f"Near {result['latitude']:.5f}, {result['longitude']:.5f} — "
            f"radius {result['radius_km']:g} km"
        )
    rows = [
        [
            _fmt(camera.get("id")),
            f"{camera.get('distance_km', 0):.1f}",
            _fmt(camera.get("roadway")),
            _fmt(camera.get("location")),
            _fmt(camera.get("county")),
        ]
        for camera in result["cameras"]
    ]
    body = (
        _table(["ID", "KM", "ROADWAY", "LOCATION", "COUNTY"], rows)
        if rows
        else "No cameras within the radius."
    )
    lines = [heading, "", body, "", f"{result['count']} shown of {result['total']} within radius."]
    if resolved:
        lines.append(f"geocoding: OpenStreetMap Nominatim ({result['geocode_attribution']})")
    lines.append(_catalog_note(result))
    lines.append(result["attribution"])
    return CliResult("\n".join(lines), 0)


def info(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    try:
        result = CameraService(ctx.services).info(
            args.get("camera"), refresh=bool(args.get("refresh"))
        )
    except CameraServiceError as exc:
        return CliResult(f"Error: {exc}", 1)
    except FetchError as exc:
        return CliResult(f"Error: {exc}", 1)
    except ValueError as exc:
        return CliResult(f"Error: {exc}", 1)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return CliResult(f"Could not read that camera ({type(exc).__name__}).", 1)

    if args.get("json"):
        return CliResult(_json(result), 0)

    lines = [
        f"#{result['id']} {_fmt(result.get('location'))}",
        f"  roadway: {_fmt(result.get('roadway'))} · source id: {_fmt(result.get('source_id'))}"
        f" · feed source: {_fmt(result.get('source'))}",
        f"  region: {_fmt(result.get('region'))} · county: {_fmt(result.get('county'))}"
        f" · type: {_fmt(result.get('type'))}",
        f"  coordinates: {_fmt(result.get('latitude'))}, {_fmt(result.get('longitude'))}",
        f"  matched by: {result.get('matched_by')}",
        "  views:",
    ]
    for view in result.get("views") or ():
        state = "available" if view.get("available") else "unavailable"
        lines.append(
            f"    image {view.get('image_id')}  "
            f"{_fmt(view.get('description'))}  {_fmt(view.get('image_url'))}  [{state}]"
        )
    lines.append(_catalog_note(result))
    lines.append(result["attribution"])
    return CliResult("\n".join(lines), 0)


def snapshot(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    try:
        result = CameraService(ctx.services).snapshot(
            args.get("camera"),
            image_id=args.get("image_id"),
            view=args.get("view"),
            refresh=bool(args.get("refresh")),
        )
    except CameraServiceError as exc:
        return CliResult(f"Error: {exc}", 1)
    except FetchError as exc:
        return CliResult(f"Error: {exc}", 1)
    except ValueError as exc:
        return CliResult(f"Error: {exc}", 1)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return CliResult(f"Could not save a camera snapshot ({type(exc).__name__}).", 1)

    if args.get("json"):
        return CliResult(_json(result), 0)

    lines = [
        f"Saved snapshot: {result['path']}",
        f"  camera: #{result['camera_id']} {_fmt(result.get('location'))}",
        f"  view: image {result['image_id']} ({_fmt(result.get('view_description'))})",
        f"  source: {result['image_url']}",
        f"  bytes: {result['bytes']} · fetched: {result['fetched_at']}",
        result["attribution"],
    ]
    return CliResult("\n".join(lines), 0)
