"""CLI for ``eva water status|gauge|nearby|marine``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import WaterError, WaterStore

ROOT_HELP = (
    "Usage: eva water status [--json]\n"
    "       eva water gauge --source usgs|canada SITE_ID [--params LIST] [--json]\n"
    "       eva water nearby --lat LAT --lon LON [--radius-km KM] [--source usgs|canada|both]\n"
    "                        [--limit N] [--params LIST] [--json]\n"
    "       eva water marine STATION_ID [--json]\n"
    "\n"
    "  status   Verified sources, USGS parameter codes/units, limits and caveats\n"
    "  gauge    Latest normalized values for one USGS site or ECCC station\n"
    "  nearby   Gauges within radius_km (<=100) of lat/lon, nearest first (limit <=15)\n"
    "  marine   Latest NOAA NDBC buoy observation (5-character station id)\n"
    "\n"
    "USGS: 00060 discharge ft3/s (cfs), 00065 gage height ft. ECCC: LEVEL m, DISCHARGE m3/s.\n"
    "NDBC: m/s converted to knots. Provisional / not quality-controlled data; official\n"
    "warnings always prevail. No API keys required.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _format_value(value: Mapping[str, Any]) -> str:
    text = f"{value.get('parameter')} {value.get('value')} {value.get('unit') or ''}".strip()
    qualifiers = value.get("qualifiers")
    if isinstance(qualifiers, list) and qualifiers:
        text += f" [{','.join(str(q) for q in qualifiers)}]"
    return text


def _format_status(result: Mapping[str, Any]) -> str:
    limits = result.get("limits") or {}
    lines = [
        f"Water Watch: 3 keyless sources (USGS NWIS, ECCC MSC GeoMet, NOAA NDBC) · "
        f"timeout {limits.get('request_timeout_seconds')}s · checked {result.get('checked_on')}"
    ]
    for name in ("usgs", "canada", "ndbc"):
        source = (result.get("sources") or {}).get(name) or {}
        lines.append(f"  {name}: {source.get('name')} — {source.get('verified')}")
    if result.get("ndbc_format_note"):
        lines.append(f"NDBC format: {result['ndbc_format_note']}")
    for caveat in result.get("caveats") or []:
        lines.append(f"  · {caveat}")
    return "\n".join(lines)


def _format_gauge(result: Mapping[str, Any]) -> str:
    lines = [
        f"{result.get('site_id')} [{result.get('source')}] {result.get('name') or '(unnamed)'}"
    ]
    meta: list[str] = []
    if result.get("lat") is not None and result.get("lon") is not None:
        meta.append(f"{result.get('lat')}, {result.get('lon')}")
    if result.get("observed_at"):
        meta.append(f"observed {result.get('observed_at')}")
    if result.get("data_kind"):
        meta.append(str(result.get("data_kind")))
    if meta:
        lines.append("  " + " · ".join(meta))
    values = result.get("values") or []
    if values:
        for value in values:
            lines.append("  " + _format_value(value))
    else:
        lines.append("  no values returned")
    if result.get("note"):
        lines.append(f"  Note: {result['note']}")
    return "\n".join(lines)


def _format_nearby(result: Mapping[str, Any]) -> str:
    lines = [
        f"Nearby water gauges: {result.get('count', 0)} shown of "
        f"{result.get('total_before_limit', result.get('count', 0))} · "
        f"radius {result.get('radius_km')} km · source={result.get('source')} · "
        f"at {result.get('lat')}, {result.get('lon')}"
    ]
    for gauge in result.get("gauges") or []:
        bits = [
            f"{gauge.get('site_id')} [{gauge.get('source')}] {gauge.get('name') or '(unnamed)'}",
            f"{gauge.get('distance_km')} km",
        ]
        if gauge.get("observed_at"):
            bits.append(f"observed {gauge.get('observed_at')}")
        for value in gauge.get("values") or []:
            bits.append(_format_value(value))
        lines.append("  " + " · ".join(bits))
        if gauge.get("note"):
            lines.append(f"    note: {gauge['note']}")
    for error in result.get("errors") or []:
        lines.append(f"  ! {error.get('source')}: {error.get('error')}")
    return "\n".join(lines)


def _format_marine(result: Mapping[str, Any]) -> str:
    bits: list[str] = []
    wind_dir = result.get("wind_dir_deg")
    wind_speed = result.get("wind_speed_kt")
    if wind_speed is not None:
        bits.append(
            f"wind {wind_dir}° at {wind_speed} kt" if wind_dir is not None else f"wind {wind_speed} kt"
        )
    elif wind_dir is not None:
        bits.append(f"wind from {wind_dir}°")
    if result.get("gust_kt") is not None:
        bits.append(f"gust {result['gust_kt']} kt")
    if result.get("wave_height_m") is not None:
        bits.append(f"wave {result['wave_height_m']} m")
    if result.get("dominant_period_s") is not None:
        bits.append(f"period {result['dominant_period_s']} s")
    if result.get("pressure_hpa") is not None:
        bits.append(f"pressure {result['pressure_hpa']} hPa")
    if result.get("air_temp_c") is not None:
        bits.append(f"air {result['air_temp_c']} °C")
    if result.get("water_temp_c") is not None:
        bits.append(f"water {result['water_temp_c']} °C")
    head = f"NDBC {result.get('station')} at {result.get('time_utc')}"
    lines = [head + (" · " + " · ".join(bits) if bits else " · no measurements")]
    if result.get("note"):
        lines.append(f"  Note: {result['note']}")
    return "\n".join(lines)


def register(plugin) -> None:
    @plugin.cli_command("water", "Water Watch — keyless USGS, ECCC and NDBC observations")
    def water_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "water status",
        "Water Watch sources, limits and caveats",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def water_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = WaterStore(ctx.services).status()
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(f"✗ Water Watch status failed ({type(exc).__name__}).", 1)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_status(result))

    @plugin.cli_command(
        "water gauge",
        "Latest values for one USGS site or ECCC station",
        arguments=(
            CliArgument("site_id", "USGS site number or ECCC station number"),
            CliArgument("--source", "Data source", choices=("usgs", "canada")),
            CliArgument("--params", "Comma list: USGS codes (00060,00065) or Canada fields (level,discharge)"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def water_gauge_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = WaterStore(ctx.services).gauge(
                str(args.get("source") or ""),
                str(args.get("site_id") or ""),
                params=args.get("params"),
            )
        except WaterError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(f"✗ Water gauge lookup failed ({type(exc).__name__}).", 1)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_gauge(result))

    @plugin.cli_command(
        "water nearby",
        "Find gauges within a radius of lat/lon",
        arguments=(
            CliArgument("--lat", "Latitude -90..90", kind=float),
            CliArgument("--lon", "Longitude -180..180", kind=float),
            CliArgument("--radius-km", "Radius in km (<=100, default 25)", kind=float, default=25.0),
            CliArgument("--source", "usgs, canada or both", choices=("usgs", "canada", "both"), default="both"),
            CliArgument("--limit", "Max gauges (1-15, default 10)", kind=int, default=10),
            CliArgument("--params", "Comma list: USGS codes or Canada fields"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def water_nearby_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        lat = args.get("lat")
        lon = args.get("lon")
        try:
            result = WaterStore(ctx.services).nearby(
                lat if lat is not None else float("nan"),
                lon if lon is not None else float("nan"),
                radius_km=args.get("radius_km") if args.get("radius_km") is not None else 25.0,
                source=args.get("source") or "both",
                limit=args.get("limit") if args.get("limit") is not None else 10,
                params=args.get("params"),
            )
        except WaterError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(f"✗ Nearby water gauge search failed ({type(exc).__name__}).", 1)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_nearby(result))

    @plugin.cli_command(
        "water marine",
        "Latest NOAA NDBC buoy observation",
        arguments=(
            CliArgument("station_id", "NDBC 5-character station id, e.g. 44025"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def water_marine_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = WaterStore(ctx.services).marine(str(args.get("station_id") or ""))
        except WaterError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(f"✗ Marine observation lookup failed ({type(exc).__name__}).", 1)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_marine(result))
