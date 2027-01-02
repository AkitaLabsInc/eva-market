"""CLI for ``eva tide status|stations|predictions|now|marine``."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import (
    DEFAULT_STATIONS,
    MAX_PREDICTION_DAYS,
    MAX_STATIONS,
    TideError,
    current,
    marine,
    predictions,
    stations,
    status,
)

ROOT_HELP = (
    "Usage: eva tide status [--json]\n"
    "       eva tide stations (--query TEXT | --lat LAT --lon LON) [--limit N] [--json]\n"
    "       eva tide predictions --station ID [--date YYYY-MM-DD]\n"
    "                            [--start-date YYYY-MM-DD] [--end-date YYYY-MM-DD]\n"
    "                            [--days N] [--high-low] [--json]\n"
    "       eva tide now --station ID [--json]\n"
    "       eva tide marine --lat LAT --lon LON [--json]\n"
    "\n"
    "  status       Sources, coverage notes, timeout and limits (no network)\n"
    "  stations     NOAA tide stations by name/state/id or nearest to a point\n"
    "  predictions  NOAA tide predictions (MLLW; station local time; max 7 days)\n"
    "  now          Latest NOAA observed water level\n"
    "  marine       Open-Meteo marine forecast: current + next 24 hours\n"
    "\n"
    "Keyless NOAA Tides & Currents (primarily US coasts and US territories, plus\n"
    "a few TEC stations) and Open-Meteo Marine (global). Informational only — not\n"
    "for navigation or safety decisions; official Coast Guard and agency notices\n"
    "prevail.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _number(value: Any, digits: int = 2) -> str:
    if value is None:
        return "—"
    try:
        return f"{float(value):.{digits}f}"
    except (TypeError, ValueError):
        return str(value)


def _format_status(result: Mapping[str, Any]) -> str:
    coverage = result.get("coverage") or {}
    return "\n".join(
        [
            "Tide Watch — keyless tides, water levels and marine conditions",
            f"  NOAA Tides & Currents: {coverage.get('noaa_tides', '—')}",
            f"  Open-Meteo Marine: {coverage.get('open_meteo_marine', '—')}",
            f"  timeout {result.get('request_timeout_seconds', '—')}s · "
            f"datum {result.get('datum', '—')} · "
            f"predictions max {MAX_PREDICTION_DAYS} days · "
            f"stations max {MAX_STATIONS}",
            "",
            "  Informational only — not for navigation or safety decisions; "
            "official Coast Guard and agency notices prevail.",
        ]
    )


def _format_stations(result: Mapping[str, Any]) -> str:
    rows = result.get("stations") or []
    if not rows:
        return "No NOAA tide stations matched."
    lines = [
        f"NOAA tide stations: {result.get('returned', len(rows))} of "
        f"{result.get('matched', len(rows))} matched (limit {result.get('limit', '—')})"
    ]
    for station in rows:
        label = station.get("name") or "—"
        if station.get("state"):
            label += f", {station['state']}"
        lat = station.get("lat")
        lon = station.get("lon")
        coords = (
            f"{_number(lat, 4)}, {_number(lon, 4)}"
            if lat is not None and lon is not None
            else "no coordinates"
        )
        line = f"  {station.get('id', '—')} {label} · {coords}"
        if station.get("distance_km") is not None:
            line += f" · {_number(station['distance_km'], 1)} km"
        lines.append(line)
    if result.get("note"):
        lines.append("")
        lines.append(str(result["note"]))
    return "\n".join(lines)


def _format_predictions(result: Mapping[str, Any]) -> str:
    rows = result.get("predictions") or []
    header = (
        f"Tides {result.get('station')} {result.get('start_date')}..{result.get('end_date')} "
        f"({result.get('datum')}, station local time, {result.get('count', len(rows))} "
        f"prediction(s))"
    )
    lines = [header]
    if not rows:
        lines.append("  No predictions returned.")
    for row in rows:
        kind = f"  {row['type']}" if row.get("type") else ""
        lines.append(
            f"  {row.get('time', '—')}{kind}  "
            f"{_number(row.get('value_ft'), 3)} ft "
            f"({_number(row.get('value_m'), 3)} m)"
        )
    if result.get("time_note"):
        lines.append("")
        lines.append(str(result["time_note"]))
    if result.get("note"):
        lines.append(str(result["note"]))
    return "\n".join(lines)


def _format_current(result: Mapping[str, Any]) -> str:
    station = result.get("station") or {}
    label = station.get("name") or "—"
    if station.get("state"):
        label += f", {station['state']}"
    lines = [f"Water level {label} ({station.get('id', '—')})"]
    latest = result.get("latest")
    if latest:
        line = (
            f"  {latest.get('time', '—')}  "
            f"{_number(latest.get('value_ft'), 3)} ft "
            f"({_number(latest.get('value_m'), 3)} m) {result.get('datum', 'MLLW')}"
        )
        quality = latest.get("quality")
        if quality:
            line += f" · quality {quality}"
            if latest.get("quality_label"):
                line += f" ({latest['quality_label']})"
        if latest.get("sigma_ft") is not None:
            line += f" · sigma {_number(latest.get('sigma_ft'), 3)} ft"
        lines.append(line)
    else:
        lines.append(f"  {result.get('message') or 'No water level observation available.'}")
    if result.get("time_note"):
        lines.append("")
        lines.append(str(result["time_note"]))
    if result.get("note"):
        lines.append(str(result["note"]))
    return "\n".join(lines)


def _format_marine(result: Mapping[str, Any]) -> str:
    location = result.get("location") or {}
    requested = location.get("requested") or {}
    lines = [
        f"Marine {_number(requested.get('lat'), 3)}, {_number(requested.get('lon'), 3)} "
        f"— Open-Meteo marine forecast ({result.get('timezone') or 'GMT'})"
    ]
    current = result.get("current")
    if current:
        line = f"  now {current.get('time') or '—'}: "
        if current.get("wave_height_m") is not None:
            line += (
                f"waves {_number(current.get('wave_height_m'), 2)} m "
                f"({_number(current.get('wave_height_ft'), 1)} ft)"
            )
        if current.get("wave_period_s") is not None:
            line += f" · period {_number(current.get('wave_period_s'), 1)} s"
        if current.get("sea_surface_temperature_c") is not None:
            line += (
                f" · SST {_number(current.get('sea_surface_temperature_c'), 1)} °C "
                f"({_number(current.get('sea_surface_temperature_f'), 1)} °F)"
            )
        lines.append(line)
    else:
        lines.append("  now: no current marine values returned.")
    summary = result.get("summary") or {}
    if summary.get("hours"):
        lines.append(
            f"  next {summary['hours']}h: waves {_number(summary.get('wave_height_m_min'), 2)}"
            f"–{_number(summary.get('wave_height_m_max'), 2)} m "
            f"(max {_number(summary.get('wave_height_ft_max'), 1)} ft) · "
            f"period max {_number(summary.get('wave_period_s_max'), 1)} s · "
            f"SST mean {_number(summary.get('sea_surface_temperature_c_mean'), 1)} °C"
        )
    else:
        lines.append("  next 24h: no hourly values returned.")
    if result.get("note"):
        lines.append("")
        lines.append(str(result["note"]))
    return "\n".join(lines)


def register(plugin) -> None:
    @plugin.cli_command("tide", "Tide Watch — coastal tides, water levels and marine forecast")
    def tide_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "tide status",
        "Tide Watch sources, coverage notes and settings",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def tide_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = status(ctx.services)
        except TideError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"tide status failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_status(result))

    @plugin.cli_command(
        "tide stations",
        "Find NOAA tide stations by query or nearest coordinates",
        arguments=(
            CliArgument("--query", "Name, state code or station id"),
            CliArgument("--lat", "Latitude in decimal degrees", kind=float),
            CliArgument("--lon", "Longitude in decimal degrees", kind=float),
            CliArgument(
                "--limit",
                f"Maximum stations (1-{MAX_STATIONS}, default {DEFAULT_STATIONS})",
                kind=int,
                default=DEFAULT_STATIONS,
            ),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def tide_stations_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = stations(
                ctx.services,
                query=args.get("query"),
                lat=args.get("lat"),
                lon=args.get("lon"),
                limit=args.get("limit", DEFAULT_STATIONS),
            )
        except TideError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"tide stations failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_stations(result))

    @plugin.cli_command(
        "tide predictions",
        "NOAA tide predictions for a station (MLLW, max 7 days)",
        arguments=(
            CliArgument("--station", "NOAA station id (e.g. 8518750)"),
            CliArgument("--date", "Single date YYYY-MM-DD"),
            CliArgument("--start-date", "Range start YYYY-MM-DD"),
            CliArgument("--end-date", "Range end YYYY-MM-DD"),
            CliArgument("--days", f"Days from start_date (1-{MAX_PREDICTION_DAYS})", kind=int),
            CliArgument("--high-low", "Only high and low tide events", flag=True),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def tide_predictions_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        station = args.get("station")
        if not station:
            return CliResult("✗ --station is required (NOAA station id).", 1)
        try:
            result = predictions(
                ctx.services,
                str(station),
                date=args.get("date"),
                start_date=args.get("start_date"),
                end_date=args.get("end_date"),
                days=args.get("days"),
                high_low=bool(args.get("high_low")),
            )
        except TideError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"tide predictions failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_predictions(result))

    @plugin.cli_command(
        "tide now",
        "Latest NOAA observed water level for a station",
        arguments=(
            CliArgument("--station", "NOAA station id (e.g. 8518750)"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def tide_now_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        station = args.get("station")
        if not station:
            return CliResult("✗ --station is required (NOAA station id).", 1)
        try:
            result = current(ctx.services, str(station))
        except TideError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"tide now failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_current(result))

    @plugin.cli_command(
        "tide marine",
        "Open-Meteo marine forecast: current plus next 24 hours",
        arguments=(
            CliArgument("--lat", "Latitude in decimal degrees", kind=float),
            CliArgument("--lon", "Longitude in decimal degrees", kind=float),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def tide_marine_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        lat = args.get("lat")
        lon = args.get("lon")
        if lat is None or lon is None:
            return CliResult("✗ --lat and --lon are both required.", 1)
        try:
            result = marine(ctx.services, lat, lon)
        except TideError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"tide marine failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_marine(result))
