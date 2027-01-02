"""CLI for ``eva space status|kp|wind|alerts|aurora``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import SpaceError, SpaceStore

ROOT_HELP = (
    "Usage: eva space status [--json]\n"
    "       eva space kp [--hours N] [--json]\n"
    "       eva space wind [--hours N] [--json]\n"
    "       eva space alerts [--limit N] [--json]\n"
    "       eva space aurora [--lat LAT --lon LON] [--json]\n"
    "\n"
    "  status  Source registry, verification notes and limits\n"
    "  kp      Planetary K-index rows with derived G scale (hours 1-48, default 24)\n"
    "  wind    Real-time solar wind plasma (hours 1-24, default 24)\n"
    "  alerts  Recent SWPC alerts newest first (limit 1-20, default 10)\n"
    "  aurora  OVATION aurora grid summary or nearest-grid probability (lat/lon)\n"
    "\n"
    "Keyless NOAA SWPC public feeds; informational only, official NOAA advisories prevail.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _format_status(result: Mapping[str, Any]) -> str:
    lines = [
        f"Space Weather: {len(result.get('sources') or {})} keyless NOAA SWPC source(s) "
        f"(verified {result.get('checked_on', '—')}) · timeout "
        f"{result.get('settings', {}).get('request_timeout_seconds', '—')}s"
    ]
    for name, source in (result.get("sources") or {}).items():
        lines.append(f"  {name}: {source.get('endpoint')}")
    for note in result.get("notes") or []:
        lines.append(f"  · {note}")
    return "\n".join(lines)


def _format_kp(result: Mapping[str, Any]) -> str:
    current = result.get("current") or {}
    scale = current.get("g_scale")
    scale_text = f"{scale} (derived)" if scale else "none"
    lines = [
        f"Kp (last {result.get('hours')}h): current "
        f"{current.get('kp', '—')} at {current.get('time_utc', '—')} · derived G scale: "
        f"{scale_text} · max {result.get('max_kp', '—')} at "
        f"{result.get('max_kp_time_utc', '—')}"
    ]
    for point in result.get("points") or []:
        row_scale = point.get("g_scale")
        suffix = f" · {row_scale} (derived)" if row_scale else ""
        lines.append(f"  {point.get('time_utc')}  Kp {point.get('kp'):g}{suffix}")
    if not result.get("points"):
        lines.append("  No Kp rows in this window.")
    lines.append(f"  {result.get('summary', '')}")
    lines.append("  Note: G scale is derived from Kp; official NOAA advisories prevail.")
    return "\n".join(lines)


def _format_wind(result: Mapping[str, Any]) -> str:
    latest = result.get("latest") or {}
    lines = [
        f"Solar wind (last {result.get('hours')}h): {result.get('count', 0)} row(s) · "
        f"returned {result.get('returned_points', 0)}"
        + (" (sampled)" if result.get("downsampled") else "")
    ]
    if latest:
        lines.append(
            f"  latest {latest.get('time_utc')}: speed {latest.get('speed_km_s')} km/s · "
            f"density {latest.get('density_p_cm3')} p/cm³ · temp {latest.get('temperature_k')} K "
            f"({latest.get('source') or '—'})"
        )
    metrics = result.get("metrics") or {}
    for key, label, unit in (
        ("speed_km_s", "speed", "km/s"),
        ("density_p_cm3", "density", "p/cm³"),
        ("temperature_k", "temperature", "K"),
    ):
        stats = metrics.get(key) or {}
        if stats.get("latest") is not None:
            lines.append(
                f"  {label}: min {stats.get('min')} · avg {stats.get('avg')} · "
                f"max {stats.get('max')} {unit}"
            )
    if not latest:
        lines.append("  No solar wind rows in this window.")
    lines.append(f"  Sources: {', '.join(result.get('sources') or []) or '—'}")
    return "\n".join(lines)


def _format_alerts(result: Mapping[str, Any]) -> str:
    lines = [
        f"SWPC alerts: {result.get('count', 0)} of {result.get('total', 0)} "
        f"(newest first, limit {result.get('limit')})"
    ]
    alerts = result.get("alerts") or []
    if not alerts:
        lines.append("  No alerts in the feed.")
    for alert in alerts:
        product = alert.get("product") or "—"
        lines.append(f"  [{alert.get('issued') or '—'}] {product}")
        for line in str(alert.get("message") or "").splitlines():
            lines.append(f"      {line}")
    return "\n".join(lines)


def _format_aurora(result: Mapping[str, Any]) -> str:
    grid = result.get("grid") or {}
    lines = [
        f"OVATION aurora grid: {grid.get('points', 0)} point(s) at "
        f"{grid.get('resolution_degrees', 1)}° · observed {result.get('observation_time') or '—'} · "
        f"forecast {result.get('forecast_time') or '—'}"
    ]
    lines.append(
        f"  max probability {float(grid.get('max_probability_percent') or 0):g} at "
        f"{(grid.get('max_at') or {}).get('lat')}, {(grid.get('max_at') or {}).get('lon')}"
    )
    query = result.get("query")
    if query:
        lines.append(
            f"  nearest grid cell to {query.get('lat')}, {query.get('lon')}: "
            f"grid {query.get('grid_lat')}, {query.get('grid_lon')} · "
            f"probability {float(query.get('probability_percent') or 0):g}% · "
            f"distance {query.get('distance_degrees')}°"
        )
    else:
        lines.append("  No lat/lon given; grid summary only.")
    lines.append("  Nearest 1-degree cell, no interpolation; not an official local forecast.")
    return "\n".join(lines)


def register(plugin) -> None:
    @plugin.cli_command("space", "Space Weather — keyless NOAA SWPC monitoring")
    def space_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "space status",
        "Space weather source registry, verification notes and limits",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def space_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = SpaceStore(ctx.services).status()
        except SpaceError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"space status failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_status(result))

    @plugin.cli_command(
        "space kp",
        "Planetary K-index rows with derived G scale",
        arguments=(
            CliArgument("--hours", "Hours of history (1-48, default 24)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def space_kp_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = SpaceStore(ctx.services).kp(
                hours=args["hours"] if args.get("hours") is not None else 24
            )
        except SpaceError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"space kp failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_kp(result))

    @plugin.cli_command(
        "space wind",
        "Real-time solar wind plasma",
        arguments=(
            CliArgument("--hours", "Hours of history (1-24, default 24)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def space_wind_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = SpaceStore(ctx.services).solar_wind(
                hours=args["hours"] if args.get("hours") is not None else 24
            )
        except SpaceError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"space wind failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_wind(result))

    @plugin.cli_command(
        "space alerts",
        "Recent SWPC alerts newest first",
        arguments=(
            CliArgument("--limit", "Maximum alerts (1-20, default 10)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def space_alerts_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = SpaceStore(ctx.services).alerts(
                limit=args["limit"] if args.get("limit") is not None else 10
            )
        except SpaceError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"space alerts failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_alerts(result))

    @plugin.cli_command(
        "space aurora",
        "OVATION aurora grid summary or nearest-grid probability",
        arguments=(
            CliArgument("--lat", "Latitude in decimal degrees (-90 to 90)", kind=float),
            CliArgument("--lon", "Longitude in decimal degrees (-180 to 180)", kind=float),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def space_aurora_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = SpaceStore(ctx.services).aurora(
                lat=args.get("lat"), lon=args.get("lon")
            )
        except SpaceError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"space aurora failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_aurora(result))
