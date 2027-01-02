"""CLI for ``eva housing status|fmr|income-limits|search``."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import HousingError, HousingStore

ROOT_HELP = (
    "Usage: eva housing status [--json]\n"
    "       eva housing fmr STATE [--year YYYY] [--limit N] [--json]\n"
    "       eva housing income-limits STATE [--year YYYY] [--limit N] [--json]\n"
    "       eva housing search [--state XX] [--query TEXT] [--year YYYY] [--limit N] [--json]\n"
    "HUD USER Fair Market Rents and Income Limits API. Requires hud_api_token or HUD_API_TOKEN.\n"
    "Without --state, `search` lists HUD state/territory codes without a network call."
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _int_or_none(value: Any) -> int | None:
    return int(value) if value is not None else None


def _money(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, int):
        return f"${value:,}"
    try:
        return f"${float(value):,.2f}"
    except (TypeError, ValueError):
        return str(value)


def _fmr_line(area: Mapping[str, Any]) -> str:
    rents = area.get("rents") or {}
    bits = " ".join(f"{key}={_money(rents.get(key))}" for key in ("br0", "br1", "br2", "br3", "br4"))
    label = area.get("code") or "—"
    return f"  [{area.get('area_type', 'area')}] {label} {area.get('name') or '(unnamed)'} — {bits}"


def _income_line(area: Mapping[str, Any]) -> str:
    limits = area.get("limits") or {}
    bits = []
    for tier, label in (("extremely_low_30", "30%"), ("very_low_50", "50%"), ("low_80", "80%")):
        values = limits.get(tier) or {}
        p1, p4 = values.get("1"), values.get("4")
        bits.append(f"{label}: p1={_money(p1)} p4={_money(p4)}")
    return (
        f"  [{area.get('area_type', 'area')}] {area.get('code') or '—'} "
        f"{area.get('name') or '(unnamed)'} — median_family_income="
        f"{_money(area.get('median_family_income'))} · " + " · ".join(bits)
    )


def _guarded(command: str, fn) -> CliResult:
    try:
        return fn()
    except HousingError as exc:
        return _fail(exc)
    except Exception as exc:  # noqa: BLE001 - CLI boundary must not leak secrets or tracebacks
        return CliResult(f"✗ {command} failed ({type(exc).__name__})", 1)


def register(plugin) -> None:
    @plugin.cli_command("housing", "HUD USER Fair Market Rents and Income Limits")
    def housing_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "housing status", "HUD USER API status, token readiness and caveats",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def housing_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return _guarded("housing status", lambda: _status(ctx, args))

    @plugin.cli_command(
        "housing fmr", "Fair Market Rents for a state (br0-br4)",
        arguments=(
            CliArgument("state", "Two-letter HUD state/territory code (e.g. CA)"),
            CliArgument("--year", "HUD data year (four digits)", kind=int),
            CliArgument("--limit", "Max areas to print (1-200)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def housing_fmr_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return _guarded("housing fmr", lambda: _fmr(ctx, args))

    @plugin.cli_command(
        "housing income-limits", "Income limits for a state by household size",
        arguments=(
            CliArgument("state", "Two-letter HUD state/territory code (e.g. CA)"),
            CliArgument("--year", "HUD data year (four digits)", kind=int),
            CliArgument("--limit", "Max areas to print (1-200)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def housing_income_limits_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return _guarded("housing income-limits", lambda: _income(ctx, args))

    @plugin.cli_command(
        "housing search", "List states or filter a state's FMR areas",
        arguments=(
            CliArgument("--state", "Two-letter state code; omit to list states"),
            CliArgument("--query", "Case-insensitive words to match area names"),
            CliArgument("--year", "HUD data year (four digits)", kind=int),
            CliArgument("--limit", "Max rows to return (1-200)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def housing_search_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return _guarded("housing search", lambda: _search(ctx, args))


def _status(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    result = HousingStore(ctx.services).status()
    if args.get("json"):
        return CliResult(_json(result))
    key_state = (
        f"configured ({result['key_source']})" if result["key_configured"] else "not configured"
    )
    return CliResult(
        f"Housing Desk: {result['api_base']} · token {key_state} · verified {result['verified_on']}\n"
        "  HUD FMRs and income limits require hud_api_token or HUD_API_TOKEN; keyless calls "
        "return HTTP 401 {\"error\":\"Unauthenticated\"}."
    )


def _fmr(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    result = HousingStore(ctx.services).fmr(
        state=str(args.get("state") or ""), year=_int_or_none(args.get("year"))
    )
    return _emit_fmr(result, args)


def _income(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    result = HousingStore(ctx.services).income_limits(
        state=str(args.get("state") or ""), year=_int_or_none(args.get("year"))
    )
    if args.get("json"):
        return CliResult(_json(result))
    lines = [
        f"HUD income limits · {result['state']} {result.get('state_name') or ''} · year "
        f"{result.get('year') or '—'} · {result['count']} area(s)"
    ]
    limit = _int_or_none(args.get("limit")) or 20
    for area in result["areas"][:limit]:
        lines.append(_income_line(area))
    if len(result["areas"]) > limit:
        lines.append(f"  … {len(result['areas']) - limit} more area(s) (use --json)")
    for note in result.get("notes") or []:
        lines.append(f"  note: {note}")
    return CliResult("\n".join(lines))


def _emit_fmr(result: Mapping[str, Any], args: Mapping[str, Any]) -> CliResult:
    if args.get("json"):
        return CliResult(_json(result))
    lines = [
        f"HUD FMRs · {result['state']} {result.get('state_name') or ''} · year "
        f"{result.get('year') or '—'} · {result['count']} area(s)"
    ]
    limit = _int_or_none(args.get("limit")) or 20
    for area in result["areas"][:limit]:
        lines.append(_fmr_line(area))
    if len(result["areas"]) > limit:
        lines.append(f"  … {len(result['areas']) - limit} more area(s) (use --json)")
    for note in result.get("notes") or []:
        lines.append(f"  note: {note}")
    return CliResult("\n".join(lines))


def _search(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    result = HousingStore(ctx.services).search(
        state=args.get("state"),
        query=args.get("query"),
        year=_int_or_none(args.get("year")),
        limit=_int_or_none(args.get("limit")),
    )
    if args.get("json"):
        return CliResult(_json(result))
    if result["mode"] == "states":
        lines = [f"HUD states/territories: {result['count']} matched"]
        for row in result["states"]:
            lines.append(f"  {row['code']} — {row['name']}")
        if result["truncated"]:
            lines.append(f"  … {result['count'] - result['returned']} more (raise --limit)")
        return CliResult("\n".join(lines))
    lines = [
        f"HUD FMR search · {result['state']} · year {result.get('year') or '—'} · "
        f"query {result.get('query') or '—'} · {result['count']} matched"
    ]
    for area in result["areas"]:
        lines.append(_fmr_line(area))
    if result["truncated"]:
        lines.append(f"  … {result['count'] - result['returned']} more (raise --limit)")
    for note in result.get("notes") or []:
        lines.append(f"  note: {note}")
    return CliResult("\n".join(lines))
