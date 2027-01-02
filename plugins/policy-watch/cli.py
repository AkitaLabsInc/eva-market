"""CLI for ``eva policy status|search``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import PolicyError, PolicyStore

ROOT_HELP = (
    "Usage: eva policy status [--json]\n"
    "       eva policy search QUERY [--sources federal_register,congress,govuk] [--limit N] [--json]\n"
    "\n"
    "  status  Sources, limits and whether the Congress.gov key is configured (no network)\n"
    "  search  Search Federal Register documents, Congress.gov bills and GOV.UK content\n"
    "\n"
    "Sources: federal_register (alias fr), congress, govuk (alias uk), all. The congress\n"
    "source needs a free API key in the congress_api_key setting; the others are keyless.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _clip(text: Any, limit: int = 120) -> str:
    value = " ".join(str(text or "").split())
    return value if len(value) <= limit else value[: limit - 1] + "…"


def _int_arg(args: Mapping[str, Any], key: str, default: int | None = None) -> int | None:
    value = args.get(key)
    if value is None:
        return default
    return int(value)


def register(plugin) -> None:
    @plugin.cli_command("policy", "Policy Watch — Federal Register, Congress.gov and GOV.UK search")
    def policy_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "policy status", "Policy Watch sources, limits and settings",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def policy_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = PolicyStore(ctx.services).status()
        except PolicyError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        key = "configured" if result["settings"]["congress_api_key_configured"] else "not set"
        return CliResult(
            f"Policy Watch: Federal Register (keyless) · GOV.UK (keyless) · Congress.gov "
            f"(key {key}) · timeout {result['limits']['request_timeout_seconds']}s · "
            f"limit ≤ {result['limits']['max_limit']} per source"
        )

    @plugin.cli_command(
        "policy search", "Search US and UK policy sources",
        arguments=(
            CliArgument("query", "Keyword or phrase"),
            CliArgument("--sources", "CSV: federal_register,congress,govuk (or all)"),
            CliArgument("--limit", "Max results per source (1-100)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def policy_search_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = PolicyStore(ctx.services).search(
                query=str(args.get("query") or ""),
                sources=str(args.get("sources") or ""),
                limit=_int_arg(args, "limit", 10) or 10,
            )
        except PolicyError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        header = (
            f"Policy search {result['query']!r} — {result['count']} result(s) from "
            f"{len(result['sources_ok'])}/{len(result['sources_requested'])} source(s)"
        )
        lines = [header]
        if not result["results"]:
            lines.append("  No results matched.")
        for item in result["results"]:
            lines.append(
                f"  [{item['source']}] {item['id'] or '—'} · {item['date'] or '—'} · "
                f"{item['type'] or '—'} — {_clip(item['title'], 120)}"
            )
            details = []
            agencies = (item.get("meta") or {}).get("agencies")
            if agencies:
                details.append("agencies: " + ", ".join(agencies[:3]))
            orgs = (item.get("meta") or {}).get("organisations")
            if orgs:
                details.append("orgs: " + ", ".join(orgs[:3]))
            if item.get("summary"):
                details.append(_clip(item["summary"], 140))
            if details:
                lines.append("    " + " · ".join(details))
            if item.get("url"):
                lines.append(f"    {item['url']}")
        for name, error in result.get("errors", {}).items():
            lines.append(f"  ! {name}: {error.get('message') or error.get('reason')}")
        for name, note in result.get("notes", {}).items():
            lines.append(f"  note ({name}): {_clip(note, 180)}")
        return CliResult("\n".join(lines))
