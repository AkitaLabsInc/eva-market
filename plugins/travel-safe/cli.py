"""CLI for ``eva travel status|countries|advice|warnings``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import (
    DEFAULT_COUNTRIES_LIMIT,
    MAX_COUNTRIES_LIMIT,
    TravelSafeError,
    TravelSafeStore,
)

ROOT_HELP = (
    "Usage: eva travel status [--json]\n"
    "       eva travel countries [--query TEXT] [--limit N] [--json]\n"
    "       eva travel advice COUNTRY [--json]\n"
    "       eva travel warnings COUNTRY [--json]\n"
    "\n"
    "  status     UK FCDO/GOV.UK Content API sources, coverage, other-government\n"
    "             links and caveats (no network)\n"
    "  countries  Searchable index of FCDO travel advice pages (limit 1-200,\n"
    f"             default {DEFAULT_COUNTRIES_LIMIT}); query matches names, slugs and synonyms\n"
    "  advice     One country's advice: updates, official alert_status, summary and\n"
    "             plain-text sections (each capped at 2000 characters)\n"
    "  warnings   Exact quoted 'advise against' / 'warning' excerpts plus official\n"
    "             alert flags; no invented risk score\n"
    "\n"
    "COUNTRY may be a slug (france, usa) or a name/synonym (United States, UAE, Dubai).\n"
    "Advice is written for UK nationals; the official GOV.UK page prevails.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _unexpected(what: str, exc: BaseException) -> CliResult:
    return CliResult(f"✗ Travel Safe {what} failed ({type(exc).__name__}).", 1)


def _value_text(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, list):
        return ", ".join(str(item) for item in value) or "[]"
    return str(value)


def _clip(text: str, limit: int = 600) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _format_status(result: Mapping[str, Any]) -> str:
    sources = result.get("sources") or {}
    uk = sources.get("uk_fcdo") or {}
    others = sources.get("other_governments") or {}
    us = others.get("us_state_dept") or {}
    ca = others.get("canada") or {}
    lines = [
        f"Travel Safe {result.get('version', '0.1.0')} — timeout "
        f"{result.get('timeout_seconds', '—')}s · verified "
        f"{result.get('verified_on', '—')}",
        f"  UK FCDO: {uk.get('name', '—')} [{uk.get('protocol', '—')}] · coverage: "
        f"{uk.get('coverage', '—')}",
        f"  US State Dept (link-only): {us.get('url', '—')} · {us.get('api_status', '—')}",
        f"  Canada (link-only): {ca.get('url', '—')} · {ca.get('api_status', '—')}",
    ]
    for note in result.get("notes") or []:
        lines.append(f"  · {note}")
    for caveat in result.get("caveats") or []:
        lines.append(f"  ! {caveat}")
    return "\n".join(lines)


def _format_countries(result: Mapping[str, Any]) -> str:
    rows = result.get("results") or []
    header = (
        f"FCDO travel advice countries: showing {result.get('count', len(rows))} of "
        f"{result.get('matched', len(rows))} matched / {result.get('total', '?')} total"
    )
    query = result.get("query")
    if query:
        header += f" · query {query!r}"
    lines = [header]
    if not rows:
        lines.append("  No countries matched.")
    for row in rows:
        lines.append(f"  {row.get('slug', '—'):<32} {row.get('name', '—')} · {row.get('url', '—')}")
    return "\n".join(lines)


def _format_advice(result: Mapping[str, Any]) -> str:
    lines = [
        f"{result.get('title', '—')} ({result.get('country_slug', '—')})",
        f"  updated: {_value_text(result.get('updated'))} · reviewed: "
        f"{_value_text(result.get('reviewed_at'))} · source: {result.get('source_url', '—')}",
    ]
    alert_status = result.get("alert_status") or []
    lines.append(f"  official alert_status: {_value_text(alert_status)}")
    if result.get("warnings_hint"):
        lines.append(f"  warnings_hint (quoted): {result['warnings_hint']}")
    if result.get("summary_short"):
        lines.append("  summary: " + _clip(str(result["summary_short"]), 700))
    sections = result.get("sections") or []
    lines.append(
        f"  sections ({len(sections)}; text capped at 2000 chars each — open section url "
        "for full text):"
    )
    for section in sections:
        lines.append(f"  — {section.get('title', '—')} [{section.get('slug') or '—'}]")
        lines.append(f"    {section.get('url', '—')}")
        text = str(section.get("text_short") or "")
        if text:
            lines.append("    " + _clip(text, 600).replace("\n", "\n    "))
    if result.get("change_description"):
        lines.append(f"  latest change: {result['change_description']}")
    return "\n".join(lines)


def _format_warnings(result: Mapping[str, Any]) -> str:
    alert_status = result.get("alert_status") or []
    lines = [
        f"{result.get('country', '—')} ({result.get('country_slug', '—')}) — "
        f"{result.get('count', 0)} excerpt(s) · advisory {result.get('advisory_count', 0)} · "
        f"warning mentions {result.get('warning_count', 0)}",
        f"  official alert_status: {_value_text(alert_status)} · "
        f"official page: {result.get('source_url', '—')}",
    ]
    for item in result.get("excerpts") or []:
        lines.append(
            f"  [{item.get('kind', '—')}] {item.get('section', '—')}"
            f" ({item.get('url', '—')})"
        )
        lines.append(f"    “{item.get('text', '')}”")
    lines.append(f"  {result.get('note', '')}")
    return "\n".join(lines)


def register(plugin) -> None:
    @plugin.cli_command("travel", "Travel Safe — UK FCDO government travel advice")
    def travel_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "travel status",
        "Sources, coverage, other-government links and caveats (no network)",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def travel_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = TravelSafeStore(ctx.services).status()
        except TravelSafeError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("status", exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_status(result))

    @plugin.cli_command(
        "travel countries",
        "Searchable index of FCDO travel advice pages",
        arguments=(
            CliArgument("--query", "Filter by name, slug or synonym"),
            CliArgument(
                "--limit",
                f"Max countries (1-{MAX_COUNTRIES_LIMIT}, default "
                f"{DEFAULT_COUNTRIES_LIMIT})",
                kind=int,
            ),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def travel_countries_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = TravelSafeStore(ctx.services).countries(
                query=args.get("query"), limit=args.get("limit")
            )
        except TravelSafeError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("countries", exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_countries(result))

    @plugin.cli_command(
        "travel advice",
        "Full FCDO travel advice page for a country",
        arguments=(
            CliArgument("country", "Country slug or name (e.g. france, United States)"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def travel_advice_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        country = args.get("country")
        if country is None or (isinstance(country, str) and not country.strip()):
            return CliResult("✗ country is required.", 1)
        try:
            result = TravelSafeStore(ctx.services).advice(country=country)
        except TravelSafeError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("advice", exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_advice(result))

    @plugin.cli_command(
        "travel warnings",
        "Quoted advisory/warning excerpts and official alert flags",
        arguments=(
            CliArgument("country", "Country slug or name (e.g. russia, United States)"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def travel_warnings_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        country = args.get("country")
        if country is None or (isinstance(country, str) and not country.strip()):
            return CliResult("✗ country is required.", 1)
        try:
            result = TravelSafeStore(ctx.services).warnings(country=country)
        except TravelSafeError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("warnings", exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_warnings(result))
