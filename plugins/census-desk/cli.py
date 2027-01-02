"""CLI for ``eva census status|indicators|profile``."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import CensusStore, StoreError

ROOT_HELP = (
    "Usage: eva census status [--probe] [--json]\n"
    "       eva census indicators [--json]\n"
    "       eva census profile [--level state|county|place] [--state XX] [--county FFF]\n"
    "                           [--place PPPPP] [--year YYYY] [--limit N] [--json]\n"
    "ACS 5-year vintages: 2021-2024 (default 2024). Data queries require census_api_key or CENSUS_API_KEY."
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _int_or_none(value: Any) -> int | None:
    return int(value) if value is not None else None


def _num(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int):
        return f"{value:,}"
    try:
        return f"{float(value):,.1f}"
    except (TypeError, ValueError):
        return str(value)


def _geo_label(row: Mapping[str, Any]) -> str:
    bits = [f"state {row['state']}"] if row.get("state") else []
    if row.get("county"):
        bits.append(f"county {row['county']}")
    if row.get("place"):
        bits.append(f"place {row['place']}")
    return f" ({', '.join(bits)})" if bits else ""


def _profile_lines(result: Mapping[str, Any]) -> list[str]:
    rows = result["rows"]
    period = result.get("period") or ""
    head = (f"ACS 5-year {result['year']} ({period}) · {result['level']} · "
            f"{result['count']} of {result['matched']} row(s)")
    if result.get("truncated"):
        head += " (truncated)"
    lines = [head]
    if len(rows) == 1:
        row = rows[0]
        lines[0] = f"{row['name']}{_geo_label(row)} — {head}"
        for key, item in row["variables"].items():
            value = _num(item.get("value"))
            moe = item.get("moe")
            text = f"  {key.replace('_', ' ')}: {value}"
            if moe is not None:
                text += f" ± {_num(moe)}"
            if item.get("derived"):
                text += " (derived)"
            if item.get("note"):
                text += f" — {item['note']}"
            lines.append(text)
        return lines
    for row in rows[:15]:
        variables = row["variables"]
        lines.append(
            f"  {row['name']}{_geo_label(row)} — population={_num(variables['population'].get('value'))} · "
            f"median_household_income={_num(variables['median_household_income'].get('value'))} · "
            f"median_age={_num(variables['median_age'].get('value'))} · "
            f"pct_bachelors_or_higher={_num(variables['pct_bachelors_or_higher'].get('value'))} · "
            f"unemployment_rate={_num(variables['unemployment_rate'].get('value'))}"
        )
    if len(rows) > 15:
        lines.append(f"  … {len(rows) - 15} more row(s) in --json output")
    return lines


def register(plugin) -> None:
    @plugin.cli_command("census", "U.S. Census ACS 5-year demographics")
    def census_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "census status", "Census API status, available years, key status and caveats",
        arguments=(
            CliArgument("--probe", "Probe metadata and (with a key) a data query", flag=True),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def census_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = CensusStore(ctx.services).status(probe=bool(args.get("probe")))
        except StoreError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        years = ", ".join(str(y) for y in result["available_years"])
        key_state = f"configured ({result['key_source']})" if result["key_configured"] else "not configured"
        lines = [
            f"Census Desk: {result['base_url']} · dataset {result['dataset']} · years {years} (default {result['latest_verified_year']})",
            f"API key: {key_state} · key required for data queries (since May 2026) · signup: {result['key_signup_url']}",
            "ACS 5-year estimates are survey estimates with margins of error, not counts.",
        ]
        for name, probe in (result.get("probe") or {}).items():
            if probe.get("reachable"):
                lines.append(f"  probe {name}: reachable")
            elif probe.get("reason") == "key_required" and name == "data_query":
                lines.append("  probe data_query: skipped (no API key configured)")
            else:
                lines.append(f"  probe {name}: unreachable ({probe.get('error') or probe.get('reason') or '?'})")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "census indicators", "Curated ACS indicators and variable codes",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def census_indicators_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = CensusStore(ctx.services).indicators()
        except StoreError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [f"Curated ACS 5-year indicators (default year {result['year_default']})"]
        for item in result["variables"]:
            lines.append(
                f"  {item['key']}: {item['label']} — {item['estimate']} / {item['moe']} ({item['unit']})"
            )
        lines.append("  Derived:")
        for item in result["derived"]:
            lines.append(f"    {item['key']}: {item['label']} ({item['unit']})")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "census profile", "ACS 5-year estimates and margins of error",
        arguments=(
            CliArgument("--level", "Geography level", choices=("state", "county", "place")),
            CliArgument("--state", "State abbreviation (CA) or 2-digit FIPS (06)"),
            CliArgument("--county", "County FIPS (1-3 digits) for level=county"),
            CliArgument("--place", "Place FIPS (1-5 digits) for level=place"),
            CliArgument("--year", "ACS 5-year vintage (2021-2024)", kind=int),
            CliArgument("--limit", "Max rows (1-100)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def census_profile_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = CensusStore(ctx.services).profile(
                level=str(args.get("level") or "state"),
                state=args.get("state"),
                county=args.get("county"),
                place=args.get("place"),
                year=_int_or_none(args.get("year")),
                limit=_int_or_none(args.get("limit")),
            )
        except StoreError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult("\n".join(_profile_lines(result)))
