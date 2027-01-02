"""CLI for ``eva filings status|recent|facts``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import FilingsError, FilingsStore

ROOT_HELP = (
    "Usage: eva filings status [--json]\n"
    "       eva filings recent TICKER [--forms 10-K,8-K] [--limit N] [--json]\n"
    "       eva filings facts TICKER [--concept Revenues] [--limit N] [--json]\n"
    "\n"
    "  status  Source URLs, User-Agent state, ticker cache and limits (no network)\n"
    "  recent  Recent SEC EDGAR filings (submissions), optional form filter\n"
    "  facts   SEC XBRL company facts; without --concept lists available concepts\n"
    "\n"
    "SEC requests send the sec_user_agent setting (default is a placeholder — replace it\n"
    "with a real contact before heavy use). Tickers resolve via SEC company_tickers.json,\n"
    "cached under the plugin data directory.\n"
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
    @plugin.cli_command("filings", "Filings Watch — SEC EDGAR recent filings and company facts")
    def filings_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "filings status", "Filings Watch sources, ticker cache and limits",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def filings_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = FilingsStore(ctx.services).status()
        except FilingsError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        cache = result["ticker_cache"]
        cache_text = (
            f"{cache['count']} tickers cached (fetched {cache['fetched_at']})"
            if cache["cached"]
            else "ticker cache empty"
        )
        ua_text = "default placeholder" if result["settings"]["sec_user_agent_is_default"] else "custom"
        return CliResult(
            f"Filings Watch: SEC EDGAR (keyless) · User-Agent {ua_text} · {cache_text} · "
            f"timeout {result['limits']['request_timeout_seconds']}s"
        )

    @plugin.cli_command(
        "filings recent", "List recent SEC EDGAR filings for a ticker",
        arguments=(
            CliArgument("ticker", "Company ticker (e.g. AAPL)"),
            CliArgument("--forms", "Comma-separated form types (e.g. 10-K,10-Q,8-K)"),
            CliArgument("--limit", "Max filings (1-100)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def filings_recent_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = FilingsStore(ctx.services).recent(
                ticker=str(args.get("ticker") or ""),
                forms=str(args.get("forms") or ""),
                limit=_int_arg(args, "limit", 10) or 10,
            )
        except FilingsError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        header = (
            f"SEC filings — {result['company']} ({result['ticker']}, CIK {result['cik']}) — "
            f"{result['count']} of {result['matched']} matching ({result['total_recent']} recent)"
        )
        if not result["filings"]:
            return CliResult(header + "\n  No filings matched.")
        lines = [header]
        for filing in result["filings"]:
            lines.append(
                f"  {filing['form'] or '—'} · filed {filing['filing_date'] or '—'} · "
                f"period {filing['report_date'] or '—'} · {filing['accession_number'] or '—'}"
                + (f" — {_clip(filing['primary_doc_description'], 60)}" if filing.get("primary_doc_description") else "")
            )
            if filing.get("url"):
                lines.append(f"    {filing['url']}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "filings facts", "Read SEC XBRL company facts for a ticker",
        arguments=(
            CliArgument("ticker", "Company ticker (e.g. AAPL)"),
            CliArgument("--concept", "XBRL concept name (e.g. Revenues)"),
            CliArgument("--limit", "Max fact rows (1-100)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def filings_facts_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = FilingsStore(ctx.services).facts(
                ticker=str(args.get("ticker") or ""),
                concept=str(args.get("concept") or ""),
                limit=_int_arg(args, "limit", 12) or 12,
            )
        except FilingsError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        if result["found"] is None:
            taxonomies = ", ".join(f"{name}={count}" for name, count in result["taxonomies"].items()) or "none"
            return CliResult(
                f"SEC facts — {result['company']} ({result['ticker']}) — "
                f"{result['concept_count']} concept(s): {taxonomies}. "
                "Pass --concept NAME to read facts."
            )
        if result["found"] is False:
            hint = ", ".join(result.get("suggestions") or []) or "none"
            return CliResult(
                f"SEC facts — {result['company']} ({result['ticker']}) — concept "
                f"{result['concept']!r} not found. Suggestions: {hint}"
            )
        header = (
            f"SEC facts — {result['company']} ({result['ticker']}) — {result['concept']} "
            f"({result['taxonomy']}) — {result['count']} of {result['total']} fact(s)"
        )
        if not result["facts"]:
            return CliResult(header + "\n  No facts recorded.")
        lines = [header]
        for fact in result["facts"]:
            period = fact.get("end") or fact.get("start") or "—"
            period_start = f" ({fact['start']} to {fact['end']})" if fact.get("start") else ""
            lines.append(
                f"  {period}{period_start} · {fact.get('val')} {fact.get('unit')} · "
                f"{fact.get('form') or '—'} filed {fact.get('filed') or '—'}"
            )
        return CliResult("\n".join(lines))
