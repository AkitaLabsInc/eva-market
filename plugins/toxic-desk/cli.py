"""CLI for ``eva toxic status|facilities|releases|superfund``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import ToxicError, ToxicStore

ROOT_HELP = (
    "Usage: eva toxic status [--json]\n"
    "       eva toxic facilities <STATE> [--query NAME] [--limit N] [--json]\n"
    "       eva toxic releases <STATE> [--chemical NAME] [--year YYYY] [--limit N] [--json]\n"
    "       eva toxic superfund <STATE> [--query NAME] [--limit N] [--json]\n"
    "\n"
    "  status     Verified EPA Envirofacts tables, coverage, limits and caveats (no network)\n"
    "  facilities TRI facilities in a state (optional name substring, limit <= 25)\n"
    "  releases   Top annual TRI on-site release quantities for a state/year/chemical\n"
    "  superfund  EPA SEMS (Superfund/CERCLA) sites in a state\n"
    "\n"
    "STATE is a 2-letter USPS code (CA, NJ, PR, ...). TRI data is self-reported annual data,\n"
    "not real-time, and is not exposure or medical advice. SEMS includes non-NPL and\n"
    "archived sites; check EPA's current site page before relying on a status.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _int_or(args: Mapping[str, Any], key: str, default: int | None) -> int | None:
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


def _qty(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, (int, float)):
        return f"{value:,}"
    return str(value)


def register(plugin) -> None:
    @plugin.cli_command("toxic", "Toxic Desk — EPA Envirofacts TRI and Superfund data")
    def toxic_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "toxic status",
        "EPA Envirofacts verified tables, limits and caveats",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def toxic_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = ToxicStore(ctx.services).status()
        except ToxicError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"toxic status failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"Toxic Desk: verified {result['verified_at']} · "
            f"settings {json.dumps(result.get('settings'), sort_keys=True)}",
        ]
        for key in ("envirofacts", "dmap"):
            entry = result["sources"].get(key) or {}
            lines.append(f"  {key}: {entry.get('status', '?')} — {entry.get('label', '')}")
        limits = result.get("limits") or {}
        lines.append(
            f"  rows<= {limits.get('rows_max')} · default TRI year {limits.get('default_tri_year')}"
        )
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "toxic facilities",
        "TRI facilities in a US state",
        arguments=(
            CliArgument("state", "2-letter state code (e.g. CA, NJ, PR)"),
            CliArgument("--query", "Facility name substring filter"),
            CliArgument("--limit", "Max facilities (1-25, default 15)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def toxic_facilities_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = ToxicStore(ctx.services).facilities(
                state=args.get("state"),
                query=args.get("query"),
                limit=_int_or(args, "limit", 15),
            )
        except ToxicError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"toxic facilities lookup failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"TRI facilities in {result['state']} — {result['count']} shown "
            f"(query={result.get('query') or 'none'}, limit {result['limit']})"
        ]
        for item in result.get("facilities") or []:
            place = ", ".join(
                part
                for part in (item.get("city"), item.get("state"), item.get("zip"))
                if part
            )
            coords = ""
            if item.get("lat") is not None and item.get("lon") is not None:
                coords = f" · ({_fmt(item.get('lat'))}, {_fmt(item.get('lon'))})"
            closed = " [closed]" if item.get("closed") else ""
            lines.append(f"  {item.get('id')} {item.get('name')} — {place or '—'}{coords}{closed}")
        if not result.get("facilities"):
            lines.append("  No TRI facilities matched.")
        lines.append("")
        lines.append(str(result.get("note", "")))
        return CliResult("\n".join(lines).rstrip())

    @plugin.cli_command(
        "toxic releases",
        "Top TRI release records for a state",
        arguments=(
            CliArgument("state", "2-letter state code (e.g. CA, NJ, PR)"),
            CliArgument("--chemical", "Chemical name substring filter"),
            CliArgument("--year", "TRI reporting year (default 2025)", kind=int),
            CliArgument("--limit", "Max release rows (1-25, default 15)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def toxic_releases_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = ToxicStore(ctx.services).releases(
                state=args.get("state"),
                chemical=args.get("chemical"),
                year=_int_or(args, "year", None),
                limit=_int_or(args, "limit", 15),
            )
        except ToxicError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"toxic releases lookup failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"TRI releases {result['state']} {result['year']} "
            f"(chemical={result.get('chemical') or 'all'}): {result['count']} record(s)"
        ]
        for item in result.get("releases") or []:
            facility = item.get("facility") or item.get("facility_id")
            lines.append(
                f"  {facility} — {item.get('chemical')} [{item.get('medium')}]: "
                f"{_qty(item.get('total_release'))} ({item.get('basis') or '—'})"
            )
        if not result.get("releases"):
            lines.append("  No applicable numeric release rows matched.")
        lines.append("")
        lines.append(str(result.get("note", "")))
        return CliResult("\n".join(lines).rstrip())

    @plugin.cli_command(
        "toxic superfund",
        "EPA SEMS/Superfund sites in a US state",
        arguments=(
            CliArgument("state", "2-letter state code (e.g. CA, NJ, PR)"),
            CliArgument("--query", "Site name substring filter"),
            CliArgument("--limit", "Max sites (1-25, default 15)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def toxic_superfund_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = ToxicStore(ctx.services).superfund(
                state=args.get("state"),
                query=args.get("query"),
                limit=_int_or(args, "limit", 15),
            )
        except ToxicError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"toxic superfund lookup failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"SEMS sites in {result['state']} — {result['count']} shown "
            f"(query={result.get('query') or 'none'}, limit {result['limit']})"
        ]
        for item in result.get("sites") or []:
            place = ", ".join(
                part for part in (item.get("city"), item.get("state")) if part
            )
            archived = " [archived]" if item.get("archived") else ""
            lines.append(
                f"  {item.get('site_id')} {item.get('name')} — {place or '—'} · "
                f"{item.get('status') or '—'}{archived}"
            )
        if not result.get("sites"):
            lines.append("  No SEMS sites matched.")
        lines.append("")
        lines.append(str(result.get("note", "")))
        return CliResult("\n".join(lines).rstrip())
