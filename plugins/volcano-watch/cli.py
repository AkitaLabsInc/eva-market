"""CLI for ``eva volcano status|elevated|list|detail``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import LIST_LIMIT_DEFAULT, VolcanoError, VolcanoStore

ROOT_HELP = (
    "Usage: eva volcano status [--json]\n"
    "       eva volcano elevated [--json]\n"
    "       eva volcano list [--query TEXT] [--region TEXT] [--limit N] [--json]\n"
    "       eva volcano detail VNUM [--json]\n"
    "\n"
    "  status    USGS HANS source metadata, endpoints, coverage and caveats (offline)\n"
    "  elevated  Volcanoes currently at ADVISORY/WATCH/WARNING or YELLOW/ORANGE/RED\n"
    "  list      US volcanoes and territories, optionally filtered by name or region\n"
    "  detail    Fuller detail and latest notice for one Smithsonian vnum\n"
    "\n"
    "USGS HANS is keyless. Informational only: follow the official observatory for\n"
    "eruptions; not for aviation decisions.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _format_status(result: Mapping[str, Any]) -> str:
    limits = result.get("limits") or {}
    endpoints = result.get("source", {}).get("endpoints") or {}
    return (
        f"Volcano Watch: USGS HANS (keyless) · verified {result.get('source', {}).get('verified_live', '—')} · "
        f"{len(endpoints)} endpoint(s) · list limit ≤ {limits.get('list_limit_max', '—')} · "
        f"timeout {limits.get('request_timeout_seconds', '—')}s\n"
        f"  coverage: {result.get('coverage', '—')}\n"
        f"  global context: Smithsonian GVP {result.get('global_context', {}).get('url', '—')} "
        "(link-only, not integrated)"
    )


def _format_elevated(result: Mapping[str, Any]) -> str:
    lines = [
        f"Elevated volcanoes: {result.get('count', 0)} — fetched {result.get('fetched_at', '—')}"
    ]
    for item in result.get("volcanoes") or []:
        lines.append(
            f"  {item.get('name', '?')} ({item.get('vnum', '?')}) — "
            f"{item.get('alert_level') or '—'}/{item.get('color_code') or '—'} · "
            f"{item.get('observatory') or '—'} · updated {item.get('updated') or '—'}"
        )
    if not result.get("volcanoes"):
        lines.append("  none currently elevated")
    if result.get("note"):
        lines.append("")
        lines.append(str(result["note"]))
    return "\n".join(lines)


def _format_list(result: Mapping[str, Any]) -> str:
    lines = [
        f"Volcano list: {result.get('count', 0)} of {result.get('total', 0)} matching — "
        f"fetched {result.get('fetched_at', '—')}"
    ]
    for item in result.get("volcanoes") or []:
        status = (
            f"{item.get('alert_level') or '—'}/{item.get('color_code') or '—'}"
            if item.get("alert_level") or item.get("color_code")
            else "no status row"
        )
        lines.append(
            f"  {item.get('name', '?')} ({item.get('vnum', '?')}) — {status} · "
            f"{item.get('region') or '—'} · {item.get('observatory') or '—'}"
        )
    if result.get("truncated"):
        lines.append(
            f"  … {result.get('total', 0) - result.get('count', 0)} more not shown "
            "(raise --limit, max 100)"
        )
    for err in result.get("errors") or []:
        lines.append(f"  ! {err.get('source', '?')}: {err.get('error', 'failed')}")
    return "\n".join(lines)


def _format_detail(result: Mapping[str, Any]) -> str:
    volcano = result.get("volcano") or {}
    if volcano.get("status_available"):
        status = (
            f"{volcano.get('alert_level') or '—'}/{volcano.get('color_code') or '—'} "
            f"(updated {volcano.get('updated') or '—'})"
        )
    else:
        status = "no current USGS status row"
    lines = [
        f"{volcano.get('name', '?')} (vnum {volcano.get('vnum', '?')}) — {status}",
        f"  observatory: {volcano.get('observatory') or '—'} ({volcano.get('observatory_abbr') or '—'})",
        f"  location: lat {volcano.get('lat') if volcano.get('lat') is not None else '—'}, "
        f"lon {volcano.get('lon') if volcano.get('lon') is not None else '—'} · "
        f"elevation {volcano.get('elevation_m') if volcano.get('elevation_m') is not None else '—'} m · "
        f"region {volcano.get('region') or '—'}",
    ]
    if volcano.get("description"):
        lines.append(f"  description: {volcano['description']}")
    notice = volcano.get("latest_notice")
    if notice:
        lines.append(
            f"  latest notice: {notice.get('title') or '—'} "
            f"[{notice.get('type_code') or '—'}] sent {notice.get('sent_utc') or '—'}"
        )
        if notice.get("summary"):
            lines.append(f"    {notice['summary']}")
        if notice.get("url"):
            lines.append(f"    {notice['url']}")
    else:
        lines.append("  latest notice: none returned by HANS")
    if volcano.get("url"):
        lines.append(f"  url: {volcano['url']}")
    for warning in result.get("warnings") or []:
        lines.append(f"  ! {warning.get('source', '?')}: {warning.get('error', 'failed')}")
    return "\n".join(lines)


def register(plugin) -> None:
    @plugin.cli_command("volcano", "USGS volcano alert status and notices")
    def volcano_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "volcano status",
        "USGS HANS source metadata, coverage and caveats",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def volcano_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = VolcanoStore(ctx.services).status()
        except VolcanoError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(
                f"✗ volcano status failed ({type(exc).__name__}).", 1
            )
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_status(result))

    @plugin.cli_command(
        "volcano elevated",
        "Volcanoes currently at elevated alert levels or color codes",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def volcano_elevated_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = VolcanoStore(ctx.services).elevated()
        except VolcanoError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(
                f"✗ volcano elevated lookup failed ({type(exc).__name__}).", 1
            )
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_elevated(result))

    @plugin.cli_command(
        "volcano list",
        "List US volcanoes and territories with current alert status",
        arguments=(
            CliArgument("--query", "Case-insensitive volcano name substring"),
            CliArgument("--region", "Case-insensitive USGS region substring"),
            CliArgument("--limit", "Maximum rows (1-100)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def volcano_list_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        limit = args.get("limit")
        try:
            result = VolcanoStore(ctx.services).list_volcanoes(
                query=args.get("query"),
                region=args.get("region"),
                limit=limit if limit is not None else LIST_LIMIT_DEFAULT,
            )
        except VolcanoError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(
                f"✗ volcano list lookup failed ({type(exc).__name__}).", 1
            )
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_list(result))

    @plugin.cli_command(
        "volcano detail",
        "Detail and latest notice for one Smithsonian volcano number",
        arguments=(
            CliArgument("vnum", "Smithsonian volcano number (digits, e.g. 311120)"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def volcano_detail_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        vnum = args.get("vnum")
        if vnum is None or str(vnum).strip() == "":
            return CliResult(
                "✗ vnum is required (e.g. eva volcano detail 311120).", 1
            )
        try:
            result = VolcanoStore(ctx.services).detail(str(vnum))
        except VolcanoError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(
                f"✗ volcano detail lookup failed ({type(exc).__name__}).", 1
            )
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_detail(result))
