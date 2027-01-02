"""CLI for ``eva fuel status|prices|regions``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import DOCS_URL, FUELS, REGIONS, SIGNUP_URL, FuelError, FuelStore

ROOT_HELP = (
    "Usage: eva fuel status [--json]\n"
    "       eva fuel prices [--fuel regular|midgrade|premium|diesel]\n"
    "                        [--region us|east_coast|midwest|gulf_coast|rocky_mountain|west_coast]\n"
    "                        [--weeks N] [--json]\n"
    "       eva fuel regions [--fuel regular|midgrade|premium|diesel] [--json]\n"
    "\n"
    "  status    EIA source, key configuration, coverage and caveats (no network)\n"
    "  prices    Weekly retail average price ($/gal) for one fuel and region (weeks 1-12)\n"
    "  regions   Latest price per verified region (US + five PADDs) for one fuel\n"
    "\n"
    "Requires a free EIA API v2 key: eia_api_key setting or EIA_API_KEY environment\n"
    "variable (register at " + SIGNUP_URL + "). EIA weekly prices are regional survey\n"
    "averages, not station prices, lag the survey week, and cover the US only.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _dash(value: Any) -> str:
    return "—" if value in (None, "", []) else str(value)


def _format_status(result: Mapping[str, Any]) -> str:
    source = result.get("source") or {}
    key_state = (
        f"configured ({result.get('key_source')})" if result.get("key_configured") else "not configured"
    )
    lines = [
        f"Fuel Desk {result['version']} · EIA API v2 · key {key_state} · unit {result['unit']} · {result['frequency']}",
        f"  dataset:  {source.get('dataset')}",
        f"  data URL: {source.get('data_url')}",
        f"  docs:     {result.get('docs_url')} · key signup: {result.get('signup_url')}",
        f"  coverage: {result['coverage']}",
        "  fuels:    "
        + ", ".join(f"{name} ({meta['label']})" for name, meta in FUELS.items()),
        "  regions:  "
        + ", ".join(f"{name} ({meta['label']})" for name, meta in REGIONS.items()),
        f"  limits:   weeks {result['limits']['weeks_default']} default / "
        f"{result['limits']['weeks_max']} max · timeout {result['timeout_seconds']}s",
        "  caveats:",
    ]
    for caveat in result.get("caveats") or []:
        lines.append(f"    - {caveat}")
    return "\n".join(lines)


def _format_prices(result: Mapping[str, Any]) -> str:
    lines = [
        f"{result['fuel_label']} · {result['region_name']} · $/gal · {result['series_id']}",
        f"  latest: {_dash(result['latest'].get('period'))}  ${float(result['latest']['value']):.3f}/gal",
    ]
    for point in result.get("points") or []:
        lines.append(f"  {point['period']}  ${float(point['value']):.3f}/gal")
    lines.append(f"  note: {result.get('note', '')}")
    return "\n".join(lines)


def _format_regions(result: Mapping[str, Any]) -> str:
    lines = [
        f"{result['fuel_label']} · latest price per region ($/gal) · {result['latest_period']}",
    ]
    for entry in result.get("regions") or []:
        lines.append(
            f"  {entry['region']:<15} {entry['name']:<26} "
            f"${float(entry['value']):.3f}/gal  ({entry['period']})"
        )
    if result.get("missing"):
        lines.append("  missing: " + ", ".join(result["missing"]))
    lines.append(f"  note: {result.get('note', '')}")
    return "\n".join(lines)


def register(plugin) -> None:
    @plugin.cli_command("fuel", "Fuel Desk — U.S. weekly retail fuel prices via the EIA API v2")
    def fuel_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "fuel status",
        "Fuel Desk source, key configuration, coverage and caveats",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def fuel_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = FuelStore(ctx.services).status()
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_status(result))

    @plugin.cli_command(
        "fuel prices",
        "Weekly retail fuel price for one fuel and region",
        arguments=(
            CliArgument("--fuel", "Fuel type", choices=tuple(FUELS)),
            CliArgument("--region", "Verified region", choices=tuple(REGIONS)),
            CliArgument("--weeks", "Number of weekly points (1-12, default 1)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def fuel_prices_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = FuelStore(ctx.services).prices(
                args.get("fuel"), args.get("region"), args.get("weeks")
            )
        except FuelError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_prices(result))

    @plugin.cli_command(
        "fuel regions",
        "Latest fuel price per verified region",
        arguments=(
            CliArgument("--fuel", "Fuel type", choices=tuple(FUELS)),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def fuel_regions_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = FuelStore(ctx.services).regions(args.get("fuel"))
        except FuelError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_regions(result))
