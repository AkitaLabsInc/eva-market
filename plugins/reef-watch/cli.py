"""CLI for ``eva reef status|point|sst|legend``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import BAA_DATASET, ReefError, ReefStore

ROOT_HELP = (
    "Usage: eva reef status [--json]\n"
    "       eva reef point --lat LAT --lon LON [--json]\n"
    "       eva reef sst --lat LAT --lon LON [--json]\n"
    "       eva reef legend [--json]\n"
    "\n"
    "  status  NOAA Coral Reef Watch ERDDAP datasets, grid and caveats (offline)\n"
    "  point   Latest Bleaching Alert Area value for the nearest 0.05-degree cell\n"
    "  sst     Latest SST anomaly (degree_C) for the nearest 0.05-degree cell\n"
    "  legend  Static Bleaching Alert Area category, mask and threshold legend\n"
    "\n"
    "NOAA CoastWatch ERDDAP is keyless. Satellite-derived heat stress is not a\n"
    "field survey; local reef conditions may differ. Unofficial for navigation.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _latlon(args: Mapping[str, Any]) -> tuple[float, float] | None:
    lat = args.get("lat")
    lon = args.get("lon")
    if lat is None or lon is None:
        return None
    try:
        return float(lat), float(lon)
    except (TypeError, ValueError):
        return None


def _format_status(result: Mapping[str, Any]) -> str:
    datasets = result.get("source", {}).get("datasets") or {}
    grid = result.get("grid") or {}
    limits = result.get("limits") or {}
    return (
        f"Reef Watch: {result.get('source', {}).get('name', 'NOAA CRW ERDDAP')} (keyless) · "
        f"verified {result.get('source', {}).get('verified_live', '—')} · "
        f"{len(datasets)} dataset(s)\n"
        f"  grid: {grid.get('resolution_degrees', '—')}° (~{grid.get('approx_resolution_km', '—')}) · "
        f"lat {grid.get('lat_range', '—')} · lon {grid.get('lon_range', '—')}\n"
        f"  coverage: {result.get('coverage', '—')}\n"
        f"  timeout {limits.get('request_timeout_seconds', '—')}s · latest step via [last]"
    )


def _format_point(result: Mapping[str, Any]) -> str:
    value = result.get("bleaching_alert_area")
    if value is None:
        shown = f"— ({result.get('pixel') or 'no data'} pixel, no value)"
    else:
        shown = f"{value} ({result.get('label') or 'unknown'})"
        if not result.get("known"):
            shown = f"{value} (unknown category)"
    lines = [
        f"Reef point: {result.get('lat')}, {result.get('lon')} "
        f"(grid {result.get('grid_lat')}, {result.get('grid_lon')}) · "
        f"{result.get('time', '—')}",
        f"  Bleaching Alert Area: {shown} · pixel {result.get('pixel') or 'unknown'}",
    ]
    if result.get("note"):
        lines.append(f"  {result['note']}")
    if result.get("source_url"):
        lines.append(f"  source: {result['source_url']}")
    return "\n".join(lines)


def _format_sst(result: Mapping[str, Any]) -> str:
    value = result.get("sst_anomaly_c")
    if value is None:
        shown = f"— ({result.get('pixel') or 'no data'} pixel, no value)"
    else:
        shown = f"{value} {result.get('units') or 'degree_C'}"
    lines = [
        f"Reef SST anomaly: {result.get('lat')}, {result.get('lon')} "
        f"(grid {result.get('grid_lat')}, {result.get('grid_lon')}) · "
        f"{result.get('time', '—')}",
        f"  SST anomaly: {shown} · pixel {result.get('pixel') or 'unknown'}",
    ]
    if result.get("note"):
        lines.append(f"  {result['note']}")
    if result.get("source_url"):
        lines.append(f"  source: {result['source_url']}")
    return "\n".join(lines)


def _format_legend(result: Mapping[str, Any]) -> str:
    lines = [
        f"Bleaching Alert Area legend ({result.get('dataset', BAA_DATASET)}, "
        f"range {result.get('dataset_range', {}).get('min', 0)}-"
        f"{result.get('dataset_range', {}).get('max', 4)})"
    ]
    for item in result.get("dataset_categories") or []:
        lines.append(
            f"  {item.get('value')}: {item.get('label')} "
            f"({item.get('short')})"
            + (
                f" — {item.get('potential_bleaching_mortality')}"
                if item.get("potential_bleaching_mortality")
                else ""
            )
        )
    masks = ", ".join(
        f"{item.get('value')}={item.get('label')}"
        for item in result.get("mask_categories") or []
    )
    lines.append(f"  mask: {masks}")
    if result.get("unknown_handling"):
        lines.append(f"  unknown values: {result['unknown_handling']}")
    extended = result.get("noaa_2023_scale") or {}
    if extended.get("mismatch_note"):
        lines.append(f"  NOAA 2023 scale: {extended['mismatch_note']}")
    return "\n".join(lines)


def register(plugin) -> None:
    @plugin.cli_command("reef", "NOAA Coral Reef Watch bleaching heat stress")
    def reef_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "reef status",
        "NOAA Coral Reef Watch ERDDAP datasets, grid and caveats",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def reef_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = ReefStore(ctx.services).status()
        except ReefError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(f"✗ reef status failed ({type(exc).__name__}).", 1)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_status(result))

    @plugin.cli_command(
        "reef legend",
        "Bleaching Alert Area category, mask and threshold legend",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def reef_legend_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = ReefStore(ctx.services).legend()
        except ReefError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(f"✗ reef legend failed ({type(exc).__name__}).", 1)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_legend(result))

    @plugin.cli_command(
        "reef point",
        "Latest Bleaching Alert Area value for a point's grid cell",
        arguments=(
            CliArgument("--lat", "Latitude in decimal degrees (-90 to 90)", kind=float),
            CliArgument("--lon", "Longitude in decimal degrees (-180 to 180)", kind=float),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def reef_point_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        point = _latlon(args)
        if point is None:
            return CliResult("✗ --lat and --lon are required.", 1)
        try:
            result = ReefStore(ctx.services).point(point[0], point[1])
        except ReefError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(f"✗ reef point lookup failed ({type(exc).__name__}).", 1)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_point(result))

    @plugin.cli_command(
        "reef sst",
        "Latest SST anomaly for a point's grid cell",
        arguments=(
            CliArgument("--lat", "Latitude in decimal degrees (-90 to 90)", kind=float),
            CliArgument("--lon", "Longitude in decimal degrees (-180 to 180)", kind=float),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def reef_sst_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        point = _latlon(args)
        if point is None:
            return CliResult("✗ --lat and --lon are required.", 1)
        try:
            result = ReefStore(ctx.services).sst(point[0], point[1])
        except ReefError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(f"✗ reef SST lookup failed ({type(exc).__name__}).", 1)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_sst(result))
