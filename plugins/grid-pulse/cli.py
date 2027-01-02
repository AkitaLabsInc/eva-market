"""CLI for ``eva grid status|intensity|mix|price|us-region``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import GridError, GridStore

ROOT_HELP = (
    "Usage: eva grid status [--json]\n"
    "       eva grid intensity --zone ZONE [--json]\n"
    "       eva grid mix --zone ZONE [--json]\n"
    "       eva grid price --zone ZONE [--json]\n"
    "       eva grid us-region [--region US48]\n"
    "                           [--metric demand|forecast|net_generation|total_interchange]\n"
    "                           [--limit N] [--json]\n"
    "\n"
    "  status     Provider configuration and which API keys are set\n"
    "  intensity  Electricity Maps carbon intensity (gCO2eq/kWh) for a zone\n"
    "  mix        Electricity Maps electricity mix (MW) and flows for a zone\n"
    "  price      Electricity Maps day-ahead price for a zone\n"
    "  us-region  EIA-930 hourly balancing-authority series (MWh)\n"
    "\n"
    "Requires electricitymaps_auth_token and/or eia_api_key in plugin settings.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"Error: {exc}", 1)


def _format_intensity(result: Mapping[str, Any]) -> str:
    return (
        f"Grid intensity: {result.get('zone')} {result.get('carbon_intensity')} "
        f"{result.get('unit')} at {result.get('datetime') or '—'} "
        f"(estimated={result.get('is_estimated')}, fetched {result.get('fetched_at')})"
    )


def _format_mix(result: Mapping[str, Any]) -> str:
    parts = []
    for name, value in (result.get("mix") or {}).items():
        if isinstance(value, dict):
            parts.append(
                f"{name} charge={value.get('charge')} discharge={value.get('discharge')}"
            )
        else:
            parts.append(f"{name}={value}")
    flows = result.get("flows") or {}
    lines = [
        f"Grid mix: {result.get('zone')} at {result.get('datetime') or '—'} "
        f"({result.get('unit')}, breakdown {result.get('breakdown_type')})",
        "  " + (", ".join(parts) or "no generation values"),
        f"  flows: imports={flows.get('imports')} exports={flows.get('exports')}",
    ]
    return "\n".join(lines)


def _format_price(result: Mapping[str, Any]) -> str:
    return (
        f"Grid price: {result.get('zone')} {result.get('price')} {result.get('unit')} "
        f"(currency={result.get('currency') or '—'}) at {result.get('datetime') or '—'}"
    )


def _format_us_region(result: Mapping[str, Any]) -> str:
    lines = [
        f"EIA {result.get('route')}: {result.get('region')} {result.get('metric')} "
        f"— {result.get('count', 0)} row(s) in {result.get('unit')}, "
        f"fetched {result.get('fetched_at')}"
    ]
    for row in result.get("observations") or []:
        lines.append(
            f"  {row.get('period') or '—'}  {row.get('value')} {row.get('unit')}  "
            f"({row.get('type_name') or row.get('type') or ''})"
        )
    return "\n".join(lines)


def register(plugin) -> None:
    @plugin.cli_command("grid", "Electricity grid carbon, mix, price and US demand")
    def grid_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "grid status",
        "Grid data provider configuration and key availability",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def grid_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        result = GridStore(ctx.services).status()
        if args.get("json"):
            return CliResult(_json(result))
        providers = result.get("providers") or {}
        configured = [
            name for name, info in providers.items() if info.get("configured")
        ]
        missing = [
            name
            for name, info in providers.items()
            if info.get("requires_key") and not info.get("configured")
        ]
        return CliResult(
            f"Grid Pulse: configured {', '.join(configured) or '—'} · "
            f"keys missing {', '.join(missing) or '—'} · "
            f"timeout {result['settings']['request_timeout_seconds']}s"
        )

    @plugin.cli_command(
        "grid intensity",
        "Electricity Maps carbon intensity for a zone",
        arguments=(
            CliArgument("--zone", "Electricity Maps zone key, e.g. DE"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def grid_intensity_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        zone = args.get("zone")
        if not zone:
            return CliResult("Error: --zone is required.", 1)
        try:
            result = GridStore(ctx.services).intensity(str(zone))
        except GridError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(
                f"Error: grid carbon intensity lookup failed ({type(exc).__name__}).",
                1,
            )
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_intensity(result))

    @plugin.cli_command(
        "grid mix",
        "Electricity Maps electricity mix for a zone",
        arguments=(
            CliArgument("--zone", "Electricity Maps zone key, e.g. DE"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def grid_mix_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        zone = args.get("zone")
        if not zone:
            return CliResult("Error: --zone is required.", 1)
        try:
            result = GridStore(ctx.services).mix(str(zone))
        except GridError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(
                f"Error: grid mix lookup failed ({type(exc).__name__}).", 1
            )
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_mix(result))

    @plugin.cli_command(
        "grid price",
        "Electricity Maps day-ahead price for a zone",
        arguments=(
            CliArgument("--zone", "Electricity Maps zone key, e.g. DE"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def grid_price_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        zone = args.get("zone")
        if not zone:
            return CliResult("Error: --zone is required.", 1)
        try:
            result = GridStore(ctx.services).price(str(zone))
        except GridError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(
                f"Error: grid price lookup failed ({type(exc).__name__}).", 1
            )
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_price(result))

    @plugin.cli_command(
        "grid us-region",
        "EIA-930 hourly balancing-authority series",
        arguments=(
            CliArgument("--region", "EIA region code, e.g. US48, CISO, PJM"),
            CliArgument(
                "--metric",
                "Metric: demand, forecast, net_generation or total_interchange",
                choices=(
                    "demand",
                    "forecast",
                    "net_generation",
                    "total_interchange",
                ),
                default="demand",
            ),
            CliArgument("--limit", "Number of hourly rows (1-168)", kind=int, default=24),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def grid_us_region_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = GridStore(ctx.services).us_region(
                region_code=str(args.get("region") or "US48"),
                metric=str(args.get("metric") or "demand"),
                limit=int(args.get("limit") or 24),
            )
        except GridError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(
                f"Error: EIA regional grid series lookup failed ({type(exc).__name__}).",
                1,
            )
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_us_region(result))
