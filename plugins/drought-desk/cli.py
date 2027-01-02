"""CLI for ``eva drought status|state|history|county``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import DroughtError, DroughtStore

ROOT_HELP = (
    "Usage: eva drought status [--json]\n"
    "       eva drought state <STATE> [--json]\n"
    "       eva drought history <STATE> [--weeks N] [--json]\n"
    "       eva drought county [COUNTY_FIPS] [--state STATE] [--county NAME]\n"
    "                           [--limit N] [--json]\n"
    "\n"
    "  status    Verified USDM source, coverage, limits and caveats (no network)\n"
    "  state     Latest USDM weekly drought statistics for a US state, DC or PR\n"
    "  history   Weekly D0-D4 area percentages and DSCI for a state (weeks <= 52)\n"
    "  county    Latest USDM statistics for one county FIPS or all counties in a state\n"
    "\n"
    "State accepts a 2-letter code (CA), full name (California) or 2-digit FIPS (06).\n"
    "D0-D4 are traditional cumulative categories: d0 = D0 or worse (any drought),\n"
    "d2 = severe or worse. USDM maps are weekly Tuesday snapshots released Thursdays.\n"
    "Statistics are aggregates, not a forecast; official drought declarations prevail.\n"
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


def _fmt(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, float):
        return f"{value:g}"
    return str(value)


def _categories_line(categories: Mapping[str, Any]) -> str:
    return " · ".join(
        f"{level.upper()} {_fmt(categories.get(level))}%" for level in ("d0", "d1", "d2", "d3", "d4")
    )


def register(plugin) -> None:
    @plugin.cli_command("drought", "Drought Desk — US Drought Monitor statistics")
    def drought_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "drought status",
        "USDM source, coverage, limits and caveats",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def drought_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = DroughtStore(ctx.services).status()
        except DroughtError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"drought status failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"Drought Desk: verified {result['verified_at']} · "
            f"settings {json.dumps(result.get('settings'), sort_keys=True)}",
        ]
        for key in ("usdm", "canada"):
            entry = result["sources"].get(key) or {}
            lines.append(f"  {key}: {entry.get('status', '?')} — {entry.get('label', '')}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "drought state",
        "Latest USDM weekly drought statistics for a state",
        arguments=(
            CliArgument("state", "US state code, name or 2-digit FIPS (e.g. CA, California, 06)"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def drought_state_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = DroughtStore(ctx.services).state(state=args.get("state"))
        except DroughtError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"drought state lookup failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"USDM {result['state_name']} ({result['state']}, FIPS {result['state_fips']}) — "
            f"map {result['date']}: any drought {_fmt(result['any_drought_percent'])}% · "
            f"severe+ {_fmt(result['severe_plus_percent'])}% · DSCI {_fmt(result.get('dsci'))}",
            f"  {_categories_line(result['categories'])} · none {_fmt(result['none_percent'])}%",
            f"  {result['note']}",
        ]
        if result.get("dsci_error"):
            lines.append(f"  DSCI unavailable: {result['dsci_error']}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "drought history",
        "Weekly USDM drought history for a state",
        arguments=(
            CliArgument("state", "US state code, name or 2-digit FIPS"),
            CliArgument("--weeks", "Number of weekly maps (1-52, default 12)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def drought_history_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = DroughtStore(ctx.services).history(
                state=args.get("state"), weeks=_int_or(args, "weeks", 12)
            )
        except DroughtError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"drought history lookup failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"USDM {result['state_name']} history: {result['count']} week(s) "
            f"{result['first_date']}..{result['last_date']} — fetched {result['fetched_at']}"
        ]
        for point in result.get("points") or []:
            lines.append(
                f"  {point['date']}: D0 {_fmt(point.get('d0'))}% · "
                f"D1 {_fmt(point.get('d1'))}% · D2 {_fmt(point.get('d2'))}% · "
                f"D3 {_fmt(point.get('d3'))}% · D4 {_fmt(point.get('d4'))}% · "
                f"DSCI {_fmt(point.get('dsci'))}"
            )
        lines.append("")
        lines.append(str(result.get("note", "")))
        return CliResult("\n".join(lines).rstrip())

    @plugin.cli_command(
        "drought county",
        "Latest USDM statistics for a county or a state's counties",
        arguments=(
            CliArgument("county_fips", "5-digit county FIPS (e.g. 06037)", optional=True),
            CliArgument("--state", "State code, name or FIPS to list all its counties"),
            CliArgument("--county", "County name substring filter (with --state)"),
            CliArgument("--limit", "Max counties when listing a state (1-25, default 15)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def drought_county_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = DroughtStore(ctx.services).county(
                county_fips=args.get("county_fips"),
                state=args.get("state"),
                county=args.get("county"),
                limit=_int_or(args, "limit", 15),
            )
        except DroughtError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"drought county lookup failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        if "counties" in result:
            lines = [
                f"USDM {result['state_name']} counties — map {result['date']}: "
                f"{result['count']} shown of {result['total_counties']} "
                f"(filter={result.get('county_filter') or 'none'})"
            ]
            for item in result.get("counties") or []:
                lines.append(
                    f"  {item.get('county_fips')} {item.get('county')} ({item.get('state')}): "
                    f"any drought {_fmt(item.get('any_drought_percent'))}% · "
                    f"severe+ {_fmt(item.get('severe_plus_percent'))}% · "
                    f"DSCI {_fmt(item.get('dsci'))}"
                )
            if not result.get("counties"):
                lines.append("  No counties matched.")
        else:
            lines = [
                f"USDM {result['county']} ({result['state'] or '—'}, FIPS "
                f"{result['county_fips']}) — map {result['date']}: any drought "
                f"{_fmt(result['any_drought_percent'])}% · severe+ "
                f"{_fmt(result['severe_plus_percent'])}% · DSCI {_fmt(result.get('dsci'))}",
                f"  {_categories_line(result['categories'])} · none {_fmt(result['none_percent'])}%",
            ]
        lines.append("")
        lines.append(str(result.get("note", "")))
        return CliResult("\n".join(lines).rstrip())
