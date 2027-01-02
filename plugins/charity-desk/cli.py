"""CLI for ``eva charity status|search|detail``."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import (
    DEFAULT_LIMIT,
    DEFAULT_PAGE,
    VERIFIED_ON,
    CharityError,
    detail,
    search,
    status,
)

ROOT_HELP = (
    "Usage: eva charity status [--json]\n"
    "       eva charity search <query> [--state XX] [--page N] [--limit N] [--json]\n"
    "       eva charity detail <ein> [--json]\n"
    "\n"
    "US nonprofit lookup via the keyless ProPublica Nonprofit Explorer API v2\n"
    "(IRS Form 990 data). Search hits carry no financial data; use detail with\n"
    "the EIN. Figures are self-reported and not audited; this is not legal or\n"
    "tax advice — verify the EIN and official filings before donating.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _unexpected(what: str, exc: Exception) -> CliResult:
    return CliResult(
        f"✗ unexpected {what} error ({type(exc).__name__}): {exc}", 1
    )


def _money(value: Any) -> str:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if float(value).is_integer():
            return f"${value:,.0f}"
        return f"${value:,.2f}"
    return "—"


def _address_line(result: Mapping[str, Any]) -> str | None:
    city_state = ", ".join(
        part for part in (result.get("city"), result.get("state")) if part
    )
    tail = " ".join(part for part in (city_state, result.get("zip")) if part)
    parts = [part for part in (result.get("address"), tail) if part]
    return ", ".join(parts) if parts else None


def register(plugin) -> None:
    @plugin.cli_command(
        "charity",
        "US nonprofit lookup via ProPublica Nonprofit Explorer (keyless)",
    )
    def charity_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "charity status",
        "Show charity desk source, coverage, limits and due-diligence caveats",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def charity_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = status(ctx.services)
        except CharityError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("status", exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(
            f"Charity desk: keyless · source ProPublica Nonprofit Explorer API v2 · "
            f"timeout {result['timeout_seconds']}s · limits "
            f"{result['limits']['default_search_limit']}/"
            f"{result['limits']['max_search_limit']} · verified {VERIFIED_ON} · "
            "U.S. 990 filers; figures self-reported, not legal/tax advice"
        )

    @plugin.cli_command(
        "charity search",
        "Search US nonprofits by name, city or keyword",
        arguments=(
            CliArgument("query", "Search text (e.g. 'Pro Publica' or 'food bank')"),
            CliArgument("--state", "Optional 2-letter USPS state code (e.g. NY)"),
            CliArgument(
                "--page",
                "Zero-indexed result page (default 0; 25 rows/page)",
                kind=int,
            ),
            CliArgument(
                "--limit", "Maximum results (1-25, default 10)", kind=int
            ),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def charity_search_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = search(
                ctx.services,
                query=args.get("query") or "",
                state=args.get("state"),
                page=int(args["page"])
                if args.get("page") is not None
                else DEFAULT_PAGE,
                limit=int(args["limit"])
                if args.get("limit") is not None
                else DEFAULT_LIMIT,
            )
        except CharityError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("search", exc)
        if args.get("json"):
            return CliResult(_json(result))
        header = f"Charity search '{result['query']}'"
        if result.get("state"):
            header += f" [{result['state']}]"
        header += (
            f": {result['count']} shown of {result['total_results']} total "
            f"(page {result['page']}, limit {result['limit']})"
        )
        lines = [header]
        for item in result["results"]:
            lines.append(
                f"  {item['ein'] or '—'} — {item['name'] or '(unnamed)'} · "
                f"{item['city'] or '—'}, {item['state'] or '—'} · "
                f"NTEE {item['ntee_code'] or '—'}"
            )
            if item.get("url"):
                lines.append(f"     {item['url']}")
        for note in result.get("notes") or []:
            lines.append(f"Note: {note}")
        if not result["results"] and not result.get("notes"):
            lines.append("No organizations matched.")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "charity detail",
        "Show one nonprofit's profile and Form 990 filings",
        arguments=(
            CliArgument("ein", "9-digit EIN (e.g. 142007220 or 14-2007220)"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def charity_detail_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = detail(ctx.services, args.get("ein") or "")
        except CharityError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("detail", exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"{result['name'] or '(unnamed)'} (EIN {result['ein']})"
            + (
                f" — {result['subsection']}"
                if result.get("subsection")
                else (
                    f" — subsection {result['subsection_code']}"
                    if result.get("subsection_code") is not None
                    else ""
                )
            )
        ]
        address = _address_line(result)
        if address:
            lines.append(f"  address: {address}")
        meta = []
        if result.get("ntee_code"):
            meta.append(f"NTEE {result['ntee_code']}")
        if result.get("ruling_date"):
            meta.append(f"IRS ruling {result['ruling_date']}")
        if meta:
            lines.append("  " + " · ".join(meta))
        lines.append(
            f"  filings: {result['filing_count']} "
            f"({result['filings_with_figures']} with financial figures, "
            f"{result['filings_pdf_only']} PDF-only)"
        )
        for filing in result["filings"]:
            lines.append(
                f"  {filing['year'] or '—'} {filing['form'] or '—'} — "
                f"revenue {_money(filing['revenue'])} · "
                f"expenses {_money(filing['expenses'])} · "
                f"assets {_money(filing['assets'])} · "
                f"liabilities {_money(filing['liabilities'])}"
            )
            if filing.get("pdf_url"):
                lines.append(f"     {filing['pdf_url']}")
        for note in result.get("notes") or []:
            lines.append(f"Note: {note}")
        if result.get("url"):
            lines.append(f"  page: {result['url']}")
        lines.append(f"  source: {result.get('attribution')}")
        return CliResult("\n".join(lines))
