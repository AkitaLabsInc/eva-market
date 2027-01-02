"""CLI for ``eva water-quality status|search|stations|results``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import WQError, WaterQualityStore

ROOT_HELP = (
    "Usage: eva water-quality status [--json]\n"
    "       eva water-quality search --lat LAT --lon LON [--radius-m N]\n"
    "                               [--characteristic NAME] [--limit N] [--json]\n"
    "       eva water-quality stations --lat LAT --lon LON [--radius-m N]\n"
    "                                 [--characteristic NAME] [--limit N] [--json]\n"
    "       eva water-quality results --site-id ID [--characteristic NAME]\n"
    "                                 [--start-date YYYY-MM-DD] [--end-date YYYY-MM-DD]\n"
    "                                 [--limit N] [--json]\n"
    "\n"
    "  status     WQP source, coverage, limits and caveats (no network)\n"
    "  search     Nearby stations plus recent matching results (needs --characteristic)\n"
    "  stations   Monitoring stations within radius_m of lat/lon, nearest first\n"
    "  results    Sample results for one WQP site, newest first\n"
    "\n"
    "WQP retired JSON downloads (HTTP 406); stations use GeoJSON and results use CSV.\n"
    "Values are reported sample data, often unscreened volunteer/agency data — not a\n"
    "drinking-water compliance determination; official advisories always prevail.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _int_or(args: Mapping[str, Any], key: str, default: int) -> int:
    value = args.get(key)
    if value is None:
        return default
    return int(value)


def _format_value(item: Mapping[str, Any]) -> str:
    value = item.get("value")
    text = f"{value if value is not None else '—'} {item.get('unit') or ''}".strip()
    extras = []
    if item.get("detection_condition"):
        extras.append(str(item["detection_condition"]))
    if item.get("result_status"):
        extras.append(str(item["result_status"]))
    if item.get("qualifier"):
        extras.append(f"qualifier {item['qualifier']}")
    return text + (f" [{'; '.join(extras)}]" if extras else "")


def _format_stations(result: Mapping[str, Any]) -> str:
    lines = [
        f"WQP stations: {result.get('count', 0)} shown of "
        f"{result.get('total_in_radius', result.get('count', 0))} in radius · "
        f"radius {result.get('query', {}).get('radius_m')} m · "
        f"fetched {result.get('fetched_at')}"
    ]
    for item in result.get("stations") or []:
        location = ", ".join(
            str(part)
            for part in (item.get("county"), item.get("state"))
            if part
        )
        lines.append(
            f"  {item.get('site_id')} — {item.get('name')} "
            f"({item.get('distance_km')} km)"
            + (f" [{location}]" if location else "")
            + (f" {item.get('url')}" if item.get("url") else "")
        )
    if not result.get("stations"):
        lines.append("  No stations matched.")
    lines.append("")
    lines.append(str(result.get("note", "")))
    return "\n".join(lines).rstrip()


def _format_results(result: Mapping[str, Any]) -> str:
    lines = [
        f"WQP results for {result.get('site_id')}: {result.get('count', 0)} shown of "
        f"{result.get('retrieved', result.get('count', 0))} · "
        f"fetched {result.get('fetched_at')}"
    ]
    for item in result.get("results") or []:
        lines.append(
            f"  {item.get('date') or '—'} · {item.get('characteristic')} = "
            f"{_format_value(item)}"
        )
    if not result.get("results"):
        lines.append("  No results matched.")
    lines.append("")
    lines.append(str(result.get("note", "")))
    return "\n".join(lines).rstrip()


def register(plugin) -> None:
    @plugin.cli_command("water-quality", "Water Quality Desk — EPA/USGS WQP stations and results")
    def water_quality_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "water-quality status",
        "WQP source, coverage, limits and caveats",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def water_quality_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = WaterQualityStore(ctx.services).status()
        except WQError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"water-quality status failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"Water Quality Desk: verified {result['verified_at']} · "
            f"settings {json.dumps(result.get('settings'), sort_keys=True)}",
        ]
        for key in ("wqp", "usgs_ogc", "wqx3_beta"):
            entry = result["sources"].get(key) or {}
            lines.append(f"  {key}: {entry.get('status', '?')} — {entry.get('label', '')}")
        limits = result.get("limits") or {}
        lines.append(
            f"  limits: radius_m<={limits.get('radius_m_max')} · limit<={limits.get('limit_max')} "
            f"· timeout {limits.get('request_timeout_seconds')}s"
        )
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "water-quality search",
        "Nearby stations plus recent matching results",
        arguments=(
            CliArgument("--lat", "Latitude (-90..90)", kind=float),
            CliArgument("--lon", "Longitude (-180..180)", kind=float),
            CliArgument("--radius-m", "Radius in metres (1-25000, default 5000)", kind=int),
            CliArgument("--characteristic", "WQP characteristic name (e.g. Escherichia coli, Nitrate, pH)"),
            CliArgument("--limit", "Max stations and results (1-25, default 10)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def water_quality_search_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = WaterQualityStore(ctx.services).search(
                lat=args.get("lat"),
                lon=args.get("lon"),
                radius_m=_int_or(args, "radius_m", 5000),
                characteristic=args.get("characteristic"),
                limit=_int_or(args, "limit", 10),
            )
        except WQError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"water-quality search failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"WQP search: {result.get('station_count', 0)} station(s) · "
            f"{result.get('result_count', 0)} result(s) · fetched {result.get('fetched_at')}"
        ]
        for item in result.get("stations") or []:
            lines.append(
                f"  {item.get('site_id')} — {item.get('name')} ({item.get('distance_km')} km)"
            )
        for item in result.get("results") or []:
            lines.append(
                f"    {item.get('date') or '—'} · {item.get('site_id')} · "
                f"{item.get('characteristic')} = {_format_value(item)}"
            )
        if result.get("result_error"):
            lines.append(f"  results error: {result['result_error']}")
        lines.append("")
        lines.append(str(result.get("note", "")))
        return CliResult("\n".join(lines).rstrip())

    @plugin.cli_command(
        "water-quality stations",
        "WQP monitoring stations within a radius of lat/lon",
        arguments=(
            CliArgument("--lat", "Latitude (-90..90)", kind=float),
            CliArgument("--lon", "Longitude (-180..180)", kind=float),
            CliArgument("--radius-m", "Radius in metres (1-25000, default 5000)", kind=int),
            CliArgument("--characteristic", "Optional WQP characteristic name filter"),
            CliArgument("--limit", "Max stations (1-25, default 10)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def water_quality_stations_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = WaterQualityStore(ctx.services).stations(
                lat=args.get("lat"),
                lon=args.get("lon"),
                radius_m=_int_or(args, "radius_m", 5000),
                characteristic=args.get("characteristic"),
                limit=_int_or(args, "limit", 10),
            )
        except WQError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"water-quality stations failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_stations(result))

    @plugin.cli_command(
        "water-quality results",
        "WQP sample results for one monitoring site",
        arguments=(
            CliArgument("--site-id", "Exact WQP MonitoringLocationIdentifier (e.g. USGS-01647595)"),
            CliArgument("--characteristic", "Optional WQP characteristic name"),
            CliArgument("--start-date", "Optional earliest date YYYY-MM-DD"),
            CliArgument("--end-date", "Optional latest date YYYY-MM-DD"),
            CliArgument("--limit", "Max results, newest first (1-25, default 10)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def water_quality_results_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = WaterQualityStore(ctx.services).results(
                site_id=args.get("site_id"),
                characteristic=args.get("characteristic"),
                start_date=args.get("start_date"),
                end_date=args.get("end_date"),
                limit=_int_or(args, "limit", 10),
            )
        except WQError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"water-quality results failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_results(result))
