"""CLI for ``eva eu-macro status|eurostat|ecb``."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import EuMacroStore, StoreError

ROOT_HELP = (
    "Usage: eva eu-macro status [--json]\n"
    "       eva eu-macro eurostat <dataset> [--geo CODES] [--time PERIODS] [--since PERIOD]\n"
    "              [--until PERIOD] [--last-periods N] [--filters JSON] [--limit N] [--json]\n"
    "       eva eu-macro ecb <flow_ref> <key> [--start PERIOD] [--end PERIOD]\n"
    "              [--limit N] [--max-series N] [--json]"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def register(plugin) -> None:
    @plugin.cli_command("eu-macro", "Eurostat and ECB macro data desk")
    def eu_macro_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "eu-macro status", "Sources, verification notes, settings and limits",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def eu_macro_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = EuMacroStore(ctx.services).status()
        except StoreError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(
            "EU Macro Desk: Eurostat (live-verified) · ECB Data Portal (live-verified) · "
            f"max {result['limits']['max_observations']} observations, "
            f"{result['limits']['max_series']} series"
        )

    @plugin.cli_command(
        "eu-macro eurostat", "Query a Eurostat dataset (JSON-stat)",
        arguments=(
            CliArgument("dataset", "Eurostat dataset code (e.g. une_rt_m)"),
            CliArgument("--geo", "Geo codes, comma-separated (e.g. DE,FR)"),
            CliArgument("--time", "Time period(s)"),
            CliArgument("--since", "sinceTimePeriod (e.g. 2025-01)"),
            CliArgument("--until", "untilTimePeriod"),
            CliArgument("--last-periods", "lastTimePeriod (1-120)", kind=int),
            CliArgument("--filters", "Additional filters as a JSON object"),
            CliArgument("--limit", "Max observations (1-100)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def eu_macro_eurostat_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        filters: dict[str, str] = {}
        raw_filters = args.get("filters")
        if raw_filters:
            try:
                parsed = json.loads(str(raw_filters))
            except ValueError:
                return CliResult("✗ --filters must be a JSON object", 1)
            if not isinstance(parsed, dict):
                return CliResult("✗ --filters must be a JSON object", 1)
            filters.update({str(k): str(v) for k, v in parsed.items()})
        if args.get("geo"):
            filters["geo"] = str(args["geo"])
        if args.get("time"):
            filters["time"] = str(args["time"])
        if args.get("since"):
            filters["sinceTimePeriod"] = str(args["since"])
        if args.get("until"):
            filters["untilTimePeriod"] = str(args["until"])
        if args.get("last_periods") is not None:
            filters["lastTimePeriod"] = str(args["last_periods"])
        try:
            result = EuMacroStore(ctx.services).eurostat_dataset(
                str(args.get("dataset") or ""), filters,
                int(args["limit"]) if args.get("limit") is not None else None,
            )
        except StoreError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [f"{result['dataset']} — {result.get('label') or ''} (updated {result.get('updated') or '—'})",
                 f"{result['count']} of {result['total']} observation(s), filters {result['filters']}"]
        for row in result["observations"]:
            lines.append(f"  {row['period']}: {row['value']}")
        if result["count"] == 0:
            lines.append("  no values returned for this filter combination")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "eu-macro ecb", "Query an ECB Data Portal series (SDMX-JSON)",
        arguments=(
            CliArgument("flow_ref", "ECB flow reference (e.g. EXR)"),
            CliArgument("key", "ECB dimension key (e.g. D.USD.EUR.SP00.A)"),
            CliArgument("--start", "Start period (YYYY, YYYY-MM or YYYY-MM-DD)"),
            CliArgument("--end", "End period"),
            CliArgument("--limit", "Max observations per series (1-100)", kind=int),
            CliArgument("--max-series", "Max series (1-20)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def eu_macro_ecb_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = EuMacroStore(ctx.services).ecb_series(
                str(args.get("flow_ref") or ""),
                str(args.get("key") or ""),
                args.get("start"),
                args.get("end"),
                int(args["limit"]) if args.get("limit") is not None else None,
                int(args["max_series"]) if args.get("max_series") is not None else None,
            )
        except StoreError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [f"{result['flow_ref']} {result['key']} — {result.get('title') or ''}",
                 f"{result['series_returned']} of {result['series_total']} series"]
        for entry in result["observations"][:5]:
            dims = " ".join(f"{k}={v}" for k, v in entry["series"].items())
            points = ", ".join(f"{p['period']}={p['value']}" for p in entry["points"][-5:])
            lines.append(f"  [{dims}] {points}")
        if result["series_total"] == 0:
            lines.append("  no series matched this flow/key/period")
        return CliResult("\n".join(lines))
