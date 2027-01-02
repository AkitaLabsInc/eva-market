"""CLI for ``eva climate status|daily|monthly|normals``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import ClimateError, ClimateStore

ROOT_HELP = (
    "Usage: eva climate status [--json]\n"
    "       eva climate daily LAT LON [--start-date YYYY-MM-DD] [--end-date YYYY-MM-DD]\n"
    "              [--parameters T2M,T2M_MAX,...] [--json]\n"
    "       eva climate monthly LAT LON [--year YYYY]\n"
    "              [--start-year YYYY --end-year YYYY] [--parameters ...] [--json]\n"
    "       eva climate normals LAT LON [--baseline-start YYYY] [--baseline-end YYYY]\n"
    "              [--parameters ...] [--json]\n"
    "\n"
    "  status    NASA POWER endpoints, resolution, parameter definitions and caveats (no network)\n"
    "  daily     Daily history (default last 30 days UTC, max 366 days)\n"
    "  monthly   Monthly and annual history (year or range, max 10 years)\n"
    "  normals   Monthly/annual climatology for a baseline (default 1991-2020, max 30 years)\n"
    "\n"
    "Keyless. Values are NASA POWER reanalysis/model grid-cell data (0.5° × 0.625°),\n"
    "not station measurements or forecasts; recent values may lag or be fill.\n"
    "Monthly/climatology T2M_MAX/T2M_MIN are period extremes (tmax_extreme_c/\n"
    "tmin_extreme_c), not average daily maxima/minima.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _dash(value: Any) -> str:
    return "—" if value in (None, "", []) else str(value)


def _fmt(value: Any, suffix: str = "") -> str:
    if value is None:
        return "—"
    return f"{value}{suffix}"


def _format_status(result: Mapping[str, Any]) -> str:
    limits = result["limits"]
    lines = [
        f"Climate Desk (NASA POWER, keyless) · timeout {result['timeout_seconds']}s · "
        f"daily ≤{limits['daily_days_max']} days (default {limits['daily_default_days']}) · "
        f"monthly ≤{limits['monthly_years_max']} years · normals ≤{limits['normals_years_max']} years",
        f"  daily:       {result['sources']['daily']['endpoint']}",
        f"  monthly:     {result['sources']['monthly']['endpoint']}",
        f"  climatology: {result['sources']['climatology']['endpoint']}",
        f"  resolution:  {result['resolution']['meteorology']}",
        f"  parameters:  " + ", ".join(
            f"{code}->{info['field_daily']}/{info['field_monthly']}"
            for code, info in result["parameters"].items()
        ),
        f"  latency:     {result['latency']}",
        "  caveats:     reanalysis grid-cell data, not station measurements or forecasts; "
        "recent values can be fill; monthly/climatology T2M_MAX/T2M_MIN are period extremes.",
    ]
    return "\n".join(lines)


def _format_daily(result: Mapping[str, Any]) -> str:
    lines = [
        f"Daily climate · {result['lat']}, {result['lon']} · "
        f"{result['start_date']}..{result['end_date']} · source {result['source']} "
        f"({result.get('time_standard')})"
    ]
    if not result["days"]:
        lines.append("  No days returned.")
    for row in result["days"]:
        bits = [row["date"]]
        if "tmax_c" in row:
            bits.append(f"Tmax {_fmt(row.get('tmax_c'), '°C')}")
        if "tmin_c" in row:
            bits.append(f"Tmin {_fmt(row.get('tmin_c'), '°C')}")
        if "tmean_c" in row:
            bits.append(f"mean {_fmt(row.get('tmean_c'), '°C')}")
        if "precip_mm" in row:
            bits.append(f"precip {_fmt(row.get('precip_mm'), ' mm')}")
        if "humidity_pct" in row:
            bits.append(f"RH {_fmt(row.get('humidity_pct'), '%')}")
        if "wind_ms" in row:
            bits.append(f"wind {_fmt(row.get('wind_ms'), ' m/s')}")
        lines.append("  " + " · ".join(bits))
    summary = result["summary"]
    sum_bits = [
        f"days {summary.get('days_with_data')}/{summary.get('requested_days')}",
        f"missing {summary.get('missing_days')}",
    ]
    if "tmax_avg" in summary:
        sum_bits.append(f"Tmax avg {_fmt(summary.get('tmax_avg'), '°C')}")
    if "tmin_avg" in summary:
        sum_bits.append(f"Tmin avg {_fmt(summary.get('tmin_avg'), '°C')}")
    if "tmean_avg" in summary:
        sum_bits.append(f"mean {_fmt(summary.get('tmean_avg'), '°C')}")
    if "precip_total_mm" in summary:
        sum_bits.append(f"precip total {_fmt(summary.get('precip_total_mm'), ' mm')}")
    if "humidity_avg" in summary:
        sum_bits.append(f"RH avg {_fmt(summary.get('humidity_avg'), '%')}")
    if "wind_avg" in summary:
        sum_bits.append(f"wind avg {_fmt(summary.get('wind_avg'), ' m/s')}")
    lines.append("  summary: " + " · ".join(sum_bits))
    cell = result.get("grid_cell") or {}
    if cell.get("lat") is not None:
        lines.append(
            f"  grid cell: {cell.get('lat')}, {cell.get('lon')}"
            + (
                f" · elevation {cell.get('elevation_m')} m"
                if cell.get("elevation_m") is not None
                else ""
            )
        )
    lines.append("  NASA POWER reanalysis grid-cell data, not station measurements or forecasts.")
    return "\n".join(lines)


def _format_monthly(result: Mapping[str, Any]) -> str:
    lines = [
        f"Monthly climate · {result['lat']}, {result['lon']} · "
        f"{result['start_year']}–{result['end_year']} · source {result['source']} "
        f"({result.get('time_standard')})"
    ]
    for row in result["months"]:
        bits = [row["month"]]
        if "tmean_c" in row:
            bits.append(f"mean {_fmt(row.get('tmean_c'), '°C')}")
        if "tmax_extreme_c" in row:
            bits.append(f"Tmax extreme {_fmt(row.get('tmax_extreme_c'), '°C')}")
        if "tmin_extreme_c" in row:
            bits.append(f"Tmin extreme {_fmt(row.get('tmin_extreme_c'), '°C')}")
        if "precip_mm" in row:
            bits.append(
                f"precip {_fmt(row.get('precip_mm'), ' mm')} "
                f"(rate {_fmt(row.get('precip_mm_per_day'), ' mm/day')})"
            )
        if "humidity_pct" in row:
            bits.append(f"RH {_fmt(row.get('humidity_pct'), '%')}")
        if "wind_ms" in row:
            bits.append(f"wind {_fmt(row.get('wind_ms'), ' m/s')}")
        lines.append("  " + " · ".join(bits))
    summary = result.get("summary") or {}
    lines.append(
        f"  months: {summary.get('months_with_data', '—')}/{summary.get('months', '—')} with data "
        f"· missing {summary.get('missing_months', '—')}"
    )
    for row in result.get("annual") or []:
        bits = [f"annual {row.get('year')}"]
        if "tmean_c" in row:
            bits.append(f"mean {_fmt(row.get('tmean_c'), '°C')}")
        if "precip_mm" in row:
            bits.append(f"precip {_fmt(row.get('precip_mm'), ' mm')}")
        if "precip_mm_per_day" in row:
            bits.append(f"rate {_fmt(row.get('precip_mm_per_day'), ' mm/day')}")
        lines.append("  " + " · ".join(bits))
    lines.append(
        "  T2M_MAX/T2M_MIN monthly values are period extremes; precip_mm is derived "
        "(rate × days). Reanalysis grid-cell data, not station measurements."
    )
    return "\n".join(lines)


def _format_normals(result: Mapping[str, Any]) -> str:
    lines = [
        f"Climate normals {result['baseline']} · {result['lat']}, {result['lon']} · "
        f"source {result['source']} ({result.get('time_standard')})"
    ]
    if result.get("header_range"):
        lines.append(f"  POWER: {result['header_range']}")
    for row in result["months"]:
        bits = [row["month"]]
        if "tmean_c" in row:
            bits.append(f"mean {_fmt(row.get('tmean_c'), '°C')}")
        if "tmax_extreme_c" in row:
            bits.append(f"extreme max {_fmt(row.get('tmax_extreme_c'), '°C')}")
        if "tmin_extreme_c" in row:
            bits.append(f"extreme min {_fmt(row.get('tmin_extreme_c'), '°C')}")
        if "precip_mm_per_day" in row:
            bits.append(f"precip {_fmt(row.get('precip_mm_per_day'), ' mm/day')}")
        if "humidity_pct" in row:
            bits.append(f"RH {_fmt(row.get('humidity_pct'), '%')}")
        if "wind_ms" in row:
            bits.append(f"wind {_fmt(row.get('wind_ms'), ' m/s')}")
        lines.append("  " + " · ".join(bits))
    annual = result.get("annual") or {}
    if annual:
        bits = ["annual"]
        if "tmean_c" in annual:
            bits.append(f"mean {_fmt(annual.get('tmean_c'), '°C')}")
        if "tmax_extreme_c" in annual:
            bits.append(f"extreme max {_fmt(annual.get('tmax_extreme_c'), '°C')}")
        if "tmin_extreme_c" in annual:
            bits.append(f"extreme min {_fmt(annual.get('tmin_extreme_c'), '°C')}")
        if "precip_mm_per_day" in annual:
            bits.append(f"precip {_fmt(annual.get('precip_mm_per_day'), ' mm/day')}")
        lines.append("  " + " · ".join(bits))
    lines.append(
        "  Climatology T2M_MAX/T2M_MIN are baseline extremes, not normal daily "
        "maxima/minima; precip is a mean daily rate (mm/day). Reanalysis grid-cell data."
    )
    return "\n".join(lines)


def register(plugin) -> None:
    @plugin.cli_command("climate", "NASA POWER historical climate data (keyless)")
    def climate_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "climate status",
        "Climate Desk endpoints, resolution, parameters and caveats",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def climate_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = ClimateStore(ctx.services).status()
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_status(result))

    @plugin.cli_command(
        "climate daily",
        "Daily NASA POWER history (default last 30 days UTC)",
        arguments=(
            CliArgument("lat", "Latitude (-90 to 90)", kind=float),
            CliArgument("lon", "Longitude (-180 to 180)", kind=float),
            CliArgument("--start-date", "Start date YYYY-MM-DD"),
            CliArgument("--end-date", "End date YYYY-MM-DD"),
            CliArgument("--parameters", "Comma-separated parameter codes"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def climate_daily_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = ClimateStore(ctx.services).daily(
                args.get("lat"),
                args.get("lon"),
                start_date=args.get("start_date"),
                end_date=args.get("end_date"),
                parameters=args.get("parameters"),
            )
        except ClimateError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_daily(result))

    @plugin.cli_command(
        "climate monthly",
        "Monthly and annual NASA POWER history",
        arguments=(
            CliArgument("lat", "Latitude (-90 to 90)", kind=float),
            CliArgument("lon", "Longitude (-180 to 180)", kind=float),
            CliArgument("--year", "Single year YYYY", kind=int),
            CliArgument("--start-year", "First year of a range", kind=int),
            CliArgument("--end-year", "Last year of a range", kind=int),
            CliArgument("--parameters", "Comma-separated parameter codes"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def climate_monthly_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = ClimateStore(ctx.services).monthly(
                args.get("lat"),
                args.get("lon"),
                year=args.get("year"),
                start_year=args.get("start_year"),
                end_year=args.get("end_year"),
                parameters=args.get("parameters"),
            )
        except ClimateError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_monthly(result))

    @plugin.cli_command(
        "climate normals",
        "Monthly/annual NASA POWER climatology for a baseline",
        arguments=(
            CliArgument("lat", "Latitude (-90 to 90)", kind=float),
            CliArgument("lon", "Longitude (-180 to 180)", kind=float),
            CliArgument("--baseline-start", "First baseline year (default 1991)", kind=int),
            CliArgument("--baseline-end", "Last baseline year (default 2020)", kind=int),
            CliArgument("--parameters", "Comma-separated parameter codes"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def climate_normals_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = ClimateStore(ctx.services).normals(
                args.get("lat"),
                args.get("lon"),
                baseline_start=args.get("baseline_start"),
                baseline_end=args.get("baseline_end"),
                parameters=args.get("parameters"),
            )
        except ClimateError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_normals(result))
