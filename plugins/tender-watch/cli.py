"""CLI for ``eva tender status|eu|us``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import TenderError, TenderStore

ROOT_HELP = (
    "Usage: eva tender status [--json]\n"
    "       eva tender eu QUERY [--country FRA] [--cpv 45] [--limit N] [--json]\n"
    "       eva tender us KEYWORD [--limit N] [--json]\n"
    "\n"
    "  status  Sources, limits and settings (no network)\n"
    "  eu      EU TED notice search (full text, optional buyer country and CPV code)\n"
    "  us      USAspending awarded federal contract search by keyword\n"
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
    @plugin.cli_command("tender", "Tender Watch — EU TED notices and USAspending awards")
    def tender_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "tender status", "Tender Watch sources, limits and settings",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def tender_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = TenderStore(ctx.services).status()
        except TenderError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        key = "configured" if result["settings"]["ted_api_key_configured"] else "not set"
        return CliResult(
            f"Tender Watch: EU TED notices (keyless) · USAspending awards (keyless) · "
            f"timeout {result['limits']['request_timeout_seconds']}s · TED key {key}"
        )

    @plugin.cli_command(
        "tender eu", "Search EU TED tender notices",
        arguments=(
            CliArgument("query", "Full-text search terms"),
            CliArgument("--country", "3-letter buyer country code (e.g. FRA)"),
            CliArgument("--cpv", "CPV code or prefix (e.g. 45 or 45000000)"),
            CliArgument("--limit", "Max notices (1-100)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def tender_eu_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = TenderStore(ctx.services).eu(
                query=str(args.get("query") or ""),
                country=args.get("country"),
                cpv=args.get("cpv"),
                limit=_int_arg(args, "limit", 10) or 10,
            )
        except TenderError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        query = result["query"]
        filters = []
        if query["country"]:
            filters.append(f"country={query['country']}")
        if query["cpv"]:
            filters.append(f"cpv={query['cpv']}")
        header = (
            f"EU TED notices — {result['count']} of {result['total']} for {query['text']!r}"
            + (f" ({', '.join(filters)})" if filters else "")
        )
        if not result["notices"]:
            return CliResult(header + "\n  No notices matched.")
        lines = [header]
        for notice in result["notices"]:
            countries = ",".join(notice["buyer_countries"]) or "—"
            lines.append(
                f"  {notice['publication_number'] or '—'} · {notice['publication_date'] or '—'} · "
                f"{notice['notice_type'] or '—'} · {notice['buyer'] or '—'} ({countries})"
            )
            lines.append(f"    {_clip(notice['title'], 140)}")
            if notice.get("deadline_date"):
                lines.append(f"    deadline: {notice['deadline_date']}")
            if notice.get("url"):
                lines.append(f"    {notice['url']}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "tender us", "Search awarded US federal contracts (USAspending)",
        arguments=(
            CliArgument("keyword", "Keyword phrase"),
            CliArgument("--limit", "Max awards (1-100)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def tender_us_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = TenderStore(ctx.services).us(
                keyword=str(args.get("keyword") or ""),
                limit=_int_arg(args, "limit", 10) or 10,
            )
        except TenderError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        header = f"USAspending awards — {result['count']} for {result['keyword']!r}"
        if not result["awards"]:
            return CliResult(header + "\n  No awards matched.")
        lines = [header]
        for award in result["awards"]:
            amount = award.get("award_amount")
            amount_text = f"${amount:,.0f}" if isinstance(amount, (int, float)) else "—"
            lines.append(
                f"  {award['award_id'] or '—'} · {amount_text} · "
                f"{award['recipient_name'] or '—'} · {award['awarding_agency'] or '—'}"
            )
            lines.append(f"    {_clip(award['description'], 140)}")
        if result.get("has_more"):
            lines.append("  (more results available upstream)")
        return CliResult("\n".join(lines))
