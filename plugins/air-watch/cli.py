"""CLI for ``eva air status|current|forecast``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import AirError, AirStore

ROOT_HELP = (
    "Usage: eva air status [--json]\n"
    "       eva air current --lat LAT --lon LON [--sources open-meteo,airnow,purpleair]\n"
    "                       [--radius-km N] [--json]\n"
    "       eva air forecast --lat LAT --lon LON [--json]\n"
    "\n"
    "  status    Configured air quality sources and which API keys are set\n"
    "  current   Current pollutants/US AQI (Open-Meteo) plus optional AirNow and\n"
    "            PurpleAir observations when their API keys are configured\n"
    "  forecast  Open-Meteo 2-day hourly PM2.5 and US AQI forecast\n"
    "\n"
    "Open-Meteo needs no key. Informational only, not medical advice.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"Error: {exc}", 1)


def _require_latlon(args: Mapping[str, Any]) -> tuple[float, float] | None:
    lat = args.get("lat")
    lon = args.get("lon")
    if lat is None or lon is None:
        return None
    return float(lat), float(lon)


def _format_current(result: Mapping[str, Any]) -> str:
    lines = [
        f"Air current: {result.get('count', 0)} observation(s) — fetched {result.get('fetched_at', '—')}"
    ]
    for obs in result.get("observations") or []:
        source = obs.get("source", "?")
        if source == "open-meteo":
            lines.append(
                f"  open-meteo: US AQI {obs.get('us_aqi', '—')} ({obs.get('category') or '—'}), "
                f"PM2.5 {obs.get('pm2_5', '—')} {obs.get('units', {}).get('pm2_5', 'µg/m³')}, "
                f"PM10 {obs.get('pm10', '—')}, O3 {obs.get('ozone', '—')} at {obs.get('time') or '—'}"
            )
        elif source == "airnow":
            params = ", ".join(
                f"{name} AQI {values.get('aqi', '—')}"
                for name, values in (obs.get("parameters") or {}).items()
            )
            lines.append(
                f"  airnow: {obs.get('reporting_area', '?')} "
                f"({obs.get('state_code') or '—'}) — {params or 'no parameters'}"
            )
        elif source == "purpleair":
            lines.append(
                f"  purpleair: {obs.get('name', '?')} — PM2.5 {obs.get('pm2_5', '—')} "
                f"{obs.get('unit', 'µg/m³')} ({obs.get('distance_km', '—')} km)"
            )
        else:
            lines.append(f"  {source}: {obs}")
    for err in result.get("errors") or []:
        lines.append(f"  ! {err.get('source', '?')}: {err.get('error', 'failed')}")
    for skip in result.get("skipped") or []:
        lines.append(f"  - {skip.get('source', '?')} skipped: {skip.get('reason', '')}")
    if result.get("note"):
        lines.append("")
        lines.append(str(result["note"]))
    return "\n".join(lines)


def _format_forecast(result: Mapping[str, Any]) -> str:
    lines = [
        f"Air forecast: {result.get('count', 0)} hour(s) from {result.get('source', '?')} — "
        f"fetched {result.get('fetched_at', '—')}",
        f"  units: PM2.5 {result.get('units', {}).get('pm2_5', 'µg/m³')}, "
        f"US AQI {result.get('units', {}).get('us_aqi', 'US AQI')}",
    ]
    for hour in result.get("hours") or []:
        lines.append(
            f"  {hour.get('time') or '—'}  PM2.5 {hour.get('pm2_5', '—')}  "
            f"US AQI {hour.get('us_aqi', '—')} ({hour.get('category') or '—'})"
        )
    if result.get("note"):
        lines.append("")
        lines.append(str(result["note"]))
    return "\n".join(lines)


def register(plugin) -> None:
    @plugin.cli_command("air", "Air quality observations, forecasts and nearby sensors")
    def air_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "air status",
        "Air quality source configuration and key availability",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def air_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        result = AirStore(ctx.services).status()
        if args.get("json"):
            return CliResult(_json(result))
        configured = [
            name for name, info in result["sources"].items() if info.get("configured")
        ]
        missing = [
            name for name, info in result["sources"].items() if not info.get("configured")
        ]
        return CliResult(
            f"Air Watch: configured {', '.join(configured) or '—'} · "
            f"not configured {', '.join(missing) or '—'} · "
            f"timeout {result['settings']['request_timeout_seconds']}s"
        )

    @plugin.cli_command(
        "air current",
        "Current air quality near a point",
        arguments=(
            CliArgument("--lat", "Latitude in decimal degrees", kind=float),
            CliArgument("--lon", "Longitude in decimal degrees", kind=float),
            CliArgument(
                "--sources",
                "Comma list: open-meteo, airnow, purpleair (default: all configured)",
            ),
            CliArgument(
                "--radius-km", "PurpleAir search radius in km (1-100)", kind=float
            ),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def air_current_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        point = _require_latlon(args)
        if point is None:
            return CliResult("Error: --lat and --lon are required.", 1)
        try:
            result = AirStore(ctx.services).current(
                lat=point[0],
                lon=point[1],
                sources=args.get("sources"),
                radius_km=float(args["radius_km"])
                if args.get("radius_km") is not None
                else None,
            )
        except AirError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(
                f"Error: air quality lookup failed ({type(exc).__name__}).", 1
            )
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_current(result))

    @plugin.cli_command(
        "air forecast",
        "Open-Meteo 2-day hourly air quality forecast",
        arguments=(
            CliArgument("--lat", "Latitude in decimal degrees", kind=float),
            CliArgument("--lon", "Longitude in decimal degrees", kind=float),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def air_forecast_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        point = _require_latlon(args)
        if point is None:
            return CliResult("Error: --lat and --lon are required.", 1)
        try:
            result = AirStore(ctx.services).open_meteo_forecast(point[0], point[1])
        except AirError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(
                f"Error: air quality forecast failed ({type(exc).__name__}).", 1
            )
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_forecast(result))
