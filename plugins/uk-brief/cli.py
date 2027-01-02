"""CLI for ``eva uk status|gov|company|flood|crime``."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import StoreError, UkBriefStore

ROOT_HELP = (
    "Usage: eva uk status [--probe] [--json]\n"
    "       eva uk gov <query> [--limit N] [--json]\n"
    "       eva uk company <query> [--limit N] [--json]\n"
    "       eva uk flood [--lat F --lon F] [--radius KM] [--min-severity 1-4] [--limit N] [--json]\n"
    "       eva uk crime --lat F --lng F [--month YYYY-MM] [--sample-limit N] [--json]"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def register(plugin) -> None:
    @plugin.cli_command("uk", "UK brief: GOV.UK, Companies House, flood warnings, crime")
    def uk_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "uk status", "Sources, settings and optional reachability probe",
        arguments=(CliArgument("--probe", "Probe configured sources live", flag=True),
                   CliArgument("--json", "Machine-readable output", flag=True)),
    )
    def uk_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = UkBriefStore(ctx.services).status(probe=bool(args.get("probe")))
        except StoreError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = ["UK Brief: GOV.UK · Companies House · EA flood-monitoring · UK Police (OGL v3.0)",
                 "  companies_house_api_key: "
                 + ("configured" if result["settings"]["companies_house_api_key_configured"] else "not configured")]
        for name, probe in (result.get("probe") or {}).items():
            if probe.get("reachable") is None:
                state = "not configured"
            elif probe.get("reachable"):
                state = "reachable"
            else:
                state = f"unreachable ({probe.get('error', '?')})"
            lines.append(f"  probe {name}: {state}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "uk gov", "Search GOV.UK guidance and publications",
        arguments=(CliArgument("query", "Search keywords"),
                   CliArgument("--limit", "Max results (1-25)", kind=int),
                   CliArgument("--json", "Machine-readable output", flag=True)),
    )
    def uk_gov_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = UkBriefStore(ctx.services).gov_search(
                str(args.get("query") or ""),
                int(args["limit"]) if args.get("limit") is not None else 5,
            )
        except StoreError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [f"{result['count']} of {result['total']} GOV.UK result(s) for “{result['query']}”"]
        for row in result["results"]:
            lines.append(f"  {row['title']} — {row.get('url') or '—'} [{row.get('format') or '—'}]")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "uk company", "Search Companies House",
        arguments=(CliArgument("query", "Company name or number"),
                   CliArgument("--limit", "Max results (1-25)", kind=int),
                   CliArgument("--json", "Machine-readable output", flag=True)),
    )
    def uk_company_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = UkBriefStore(ctx.services).company_search(
                str(args.get("query") or ""),
                int(args["limit"]) if args.get("limit") is not None else 5,
            )
        except StoreError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [f"{result['count']} of {result['total']} compan(y/ies) for “{result['query']}”"]
        for row in result["results"]:
            lines.append(
                f"  {row['name']} ({row['company_number']}) — {row.get('status') or '—'} · {row.get('url') or ''}"
            )
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "uk flood", "Environment Agency flood warnings",
        arguments=(CliArgument("--lat", "Latitude (with --lon)", kind=float),
                   CliArgument("--lon", "Longitude (with --lat)", kind=float),
                   CliArgument("--radius", "Radius in km (1-100)", kind=float),
                   CliArgument("--min-severity", "Minimum severity level 1-4", kind=int),
                   CliArgument("--limit", "Max areas (1-50)", kind=int),
                   CliArgument("--json", "Machine-readable output", flag=True)),
    )
    def uk_flood_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = UkBriefStore(ctx.services).flood(
                args.get("lat"),
                args.get("lon"),
                args.get("radius"),
                args.get("min_severity"),
                int(args["limit"]) if args.get("limit") is not None else None,
            )
        except StoreError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [f"{result['count']} of {result['total']} flood area(s)"
                 + (f" near {result['location']['lat']}, {result['location']['lon']}"
                    f" within {result['location']['radius_km']:g} km" if result.get("location") else "")]
        for row in result["flooded_areas"]:
            lines.append(
                f"  [{row.get('severity_level')}] {row.get('severity') or '—'}: {row.get('description')} "
                f"({row.get('area') or '—'}) raised {row.get('raised') or '—'}"
            )
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "uk crime", "Street-level crime summary near a point",
        arguments=(CliArgument("--lat", "Latitude", kind=float),
                   CliArgument("--lng", "Longitude", kind=float),
                   CliArgument("--month", "Month YYYY-MM (omit for latest)"),
                   CliArgument("--sample-limit", "Sample records 0-10", kind=int),
                   CliArgument("--json", "Machine-readable output", flag=True)),
    )
    def uk_crime_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        if args.get("lat") is None or args.get("lng") is None:
            return CliResult("✗ --lat and --lng are required", 1)
        try:
            result = UkBriefStore(ctx.services).crime(
                args.get("lat"), args.get("lng"), args.get("month"), args.get("sample_limit"),
            )
        except StoreError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [f"{result['total']} crime(s) near {result['latitude']}, {result['longitude']} "
                 f"for {result.get('month') or 'latest month'}"]
        for row in result["by_category"][:8]:
            lines.append(f"  {row['category']}: {row['count']}")
        return CliResult("\n".join(lines))
