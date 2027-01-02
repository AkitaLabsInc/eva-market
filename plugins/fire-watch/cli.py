"""CLI for ``eva fire status|active|firms``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import FireError, FireStore

ROOT_HELP = (
    "Usage: eva fire status [--json]\n"
    "       eva fire active [--source nifc|bc|nasa|all] [--lat LAT --lon LON]\n"
    "                        [--radius-km KM] [--limit N] [--json]\n"
    "       eva fire firms [--dataset VIIRS_SNPP_NRT|MODIS_NRT]\n"
    "                       [--bbox W,S,E,N | --lat LAT --lon LON [--radius-km KM]]\n"
    "                       [--days N] [--limit N] [--json]\n"
    "\n"
    "  status  Source configuration, verification notes and limits\n"
    "  active  Current wildfires from NIFC and BC (plus FIRMS with lat/lon + MAP_KEY)\n"
    "  firms   NASA FIRMS satellite hotspot detections (requires MAP_KEY; days 1-5)\n"
    "\n"
    "Satellite detections are not official perimeters; evacuation info only from officials.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _format_status(result: Mapping[str, Any]) -> str:
    sources = result.get("sources") or {}
    nasa = sources.get("nasa") or {}
    key_state = (
        f"configured ({nasa.get('key_source')})" if nasa.get("configured") else "not configured"
    )
    lines = [
        f"Fire Watch: NIFC configured · BC configured · NASA FIRMS key {key_state} · "
        f"verified {result.get('checked_on', '—')} · timeout "
        f"{result.get('settings', {}).get('request_timeout_seconds', '—')}s"
    ]
    for name in ("nifc", "bc", "nasa"):
        source = sources.get(name) or {}
        lines.append(f"  {name}: {source.get('endpoint')}")
    for note in result.get("notes") or []:
        lines.append(f"  · {note}")
    return "\n".join(lines)


def _format_record(record: Mapping[str, Any]) -> str:
    source = record.get("source") or "?"
    lat = record.get("lat")
    lon = record.get("lon")
    if record.get("kind") == "satellite_detection":
        bits = [f"brightness {record.get('brightness')} K"]
        if record.get("confidence") is not None:
            bits.append(f"confidence {record.get('confidence')}")
        if record.get("frp") is not None:
            bits.append(f"FRP {record.get('frp')} MW")
        if record.get("discovered_at"):
            bits.append(str(record.get("discovered_at")))
        return f"  [nasa] detection at {lat}, {lon} · " + " · ".join(bits)
    name = record.get("name") or "Unnamed fire"
    identifier = record.get("id")
    label = f"{name} ({identifier})" if identifier else str(name)
    bits = [f"at {lat}, {lon}"]
    if record.get("area_acres") is not None:
        bits.append(f"{record.get('area_acres')} ac")
    if record.get("area_ha") is not None:
        bits.append(f"{record.get('area_ha')} ha")
    if record.get("containment_percent") is not None:
        bits.append(f"containment {record.get('containment_percent')}%")
    if record.get("status"):
        bits.append(str(record.get("status")))
    if record.get("discovered_at"):
        bits.append(f"discovered {record.get('discovered_at')}")
    return f"  [{source}] {label} · " + " · ".join(bits)


def _format_active(result: Mapping[str, Any]) -> str:
    lines = [
        f"Active fires (source={result.get('source')}): {result.get('count', 0)} returned of "
        f"{result.get('total_before_limit', 0)} · succeeded "
        f"{', '.join(result.get('sources_succeeded') or []) or '—'}"
    ]
    fires = result.get("fires") or []
    if not fires:
        lines.append("  No matching fires returned.")
    for record in fires:
        lines.append(_format_record(record))
    for item in result.get("skipped") or []:
        lines.append(f"  ! skipped {item.get('source')}: {item.get('error')}")
    for item in result.get("errors") or []:
        lines.append(f"  ! {item.get('source')}: {item.get('error')}")
    if result.get("note"):
        lines.append("")
        lines.append(str(result["note"]))
    return "\n".join(lines)


def _format_firms(result: Mapping[str, Any]) -> str:
    query = result.get("query") or {}
    lines = [
        f"NASA FIRMS {result.get('dataset')}: {result.get('count', 0)} of "
        f"{result.get('total_detections', 0)} detection(s) · bbox "
        f"{query.get('bbox')} · days {query.get('days')}"
        + (" · truncated" if result.get("truncated") else "")
    ]
    detections = result.get("detections") or []
    if not detections:
        lines.append("  No satellite detections returned for this area and day range.")
    for record in detections:
        lines.append(_format_record(record))
    if result.get("note"):
        lines.append("")
        lines.append(str(result["note"]))
    return "\n".join(lines)


def register(plugin) -> None:
    @plugin.cli_command("fire", "Fire Watch — active wildfires and satellite hotspots")
    def fire_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "fire status",
        "Fire source configuration, verification notes and limits",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def fire_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = FireStore(ctx.services).status()
        except FireError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"fire status failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_status(result))

    @plugin.cli_command(
        "fire active",
        "Current wildfires from NIFC and BC (plus FIRMS with location + MAP_KEY)",
        arguments=(
            CliArgument(
                "--source",
                "Source: nifc, bc, nasa or all (default all)",
                choices=("nifc", "bc", "nasa", "all"),
                default="all",
            ),
            CliArgument("--lat", "Latitude in decimal degrees (-90 to 90)", kind=float),
            CliArgument("--lon", "Longitude in decimal degrees (-180 to 180)", kind=float),
            CliArgument("--radius-km", "Radius around lat/lon in km (1-1000)", kind=float),
            CliArgument("--limit", "Maximum fires (1-50, default 50)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def fire_active_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = FireStore(ctx.services).active(
                source=args.get("source") or "all",
                lat=args.get("lat"),
                lon=args.get("lon"),
                radius_km=args.get("radius_km"),
                limit=args["limit"] if args.get("limit") is not None else 50,
            )
        except FireError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"fire active failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_active(result))

    @plugin.cli_command(
        "fire firms",
        "NASA FIRMS satellite hotspot detections (requires MAP_KEY)",
        arguments=(
            CliArgument(
                "--dataset",
                "FIRMS dataset: VIIRS_SNPP_NRT or MODIS_NRT",
                choices=("VIIRS_SNPP_NRT", "MODIS_NRT"),
                default="VIIRS_SNPP_NRT",
            ),
            CliArgument("--bbox", "Bounding box west,south,east,north"),
            CliArgument("--lat", "Latitude in decimal degrees (-90 to 90)", kind=float),
            CliArgument("--lon", "Longitude in decimal degrees (-180 to 180)", kind=float),
            CliArgument("--radius-km", "Radius around lat/lon in km (1-1000)", kind=float),
            CliArgument("--days", "Day range (1-5, default 1)", kind=int),
            CliArgument("--limit", "Maximum detections (1-200, default 100)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def fire_firms_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = FireStore(ctx.services).firms(
                dataset=args.get("dataset") or "VIIRS_SNPP_NRT",
                bbox=args.get("bbox"),
                lat=args.get("lat"),
                lon=args.get("lon"),
                radius_km=args.get("radius_km"),
                days=args["days"] if args.get("days") is not None else 1,
                limit=args["limit"] if args.get("limit") is not None else 100,
            )
        except FireError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"fire firms failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_firms(result))
