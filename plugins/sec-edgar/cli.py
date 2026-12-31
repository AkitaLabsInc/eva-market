"""CLI handlers for ``eva edgar …`` (keyless SEC EDGAR)."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliContext, CliResult

from . import filings as _f
from .client import EdgarClient, EdgarError

ROOT_HELP = (
    "Usage: eva edgar company|filings|search|financials|insider|document|changes …\n"
    "  company TICKER                 Company profile from EDGAR submissions\n"
    "  filings TICKER [--forms F]     Recent filings (default 10-K,10-Q,8-K)\n"
    "  search \"QUERY\"                 Full-text search across EDGAR filings\n"
    "  financials TICKER              XBRL statement metrics (income/balance/cashflow)\n"
    "  insider TICKER                 Recent Form 4 insider trades\n"
    "  document URL|ACCESSION         Read a filing's text or list its documents\n"
    "  changes TICKER [--since-days]  Filings in the last N days\n"
    "All data comes from data.sec.gov / www.sec.gov / efts.sec.gov without a key. Automated\n"
    "use requires a descriptive User-Agent; set EVA_SEC_USER_AGENT (name + contact email)."
)


def _dump(value: Any) -> CliResult:
    return CliResult(json.dumps(value, indent=2, ensure_ascii=False), 0)


def _fail(exc: EdgarError) -> CliResult:
    return CliResult(str(exc), 1)


def root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    return CliResult(ROOT_HELP, 0)


def company(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    try:
        data = _f.get_company(EdgarClient(ctx.services), str(args.get("ticker") or ""))
    except EdgarError as exc:
        return _fail(exc)
    return CliResult(
        "\n".join(
            [
                f"{data.get('name')}  (CIK {data.get('cik')})",
                f"  tickers: {', '.join(data.get('tickers') or []) or '—'}",
                f"  exch:    {', '.join(data.get('exchanges') or []) or '—'}",
                f"  SIC:     {data.get('sic')} {data.get('sic_description') or ''}".rstrip(),
                f"  filings last 12m: {data.get('filings_last_12_months')} (latest {data.get('latest_filing_date') or '—'})",
                f"  source:  {data.get('source_url')}",
            ]
        ),
        0,
    )


def filings(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    try:
        data = _f.get_filings(
            EdgarClient(ctx.services),
            str(args.get("ticker") or ""),
            args.get("forms"),
            int(args.get("limit") or 25),
        )
    except EdgarError as exc:
        return _fail(exc)
    lines = [f"{data.get('name') or data.get('company') or ''}".rstrip()]
    for row in data.get("filings") or []:
        lines.append(
            f"{row.get('filed', ''):10}  {row.get('form', ''):8}  {row.get('accession', '')}  {row.get('url') or ''}"
        )
    return CliResult("\n".join(lines).strip(), 0)


def search(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    try:
        data = _f.search(
            EdgarClient(ctx.services),
            str(args.get("query") or ""),
            args.get("forms"),
            args.get("company"),
            args.get("date_from"),
            args.get("date_to"),
            int(args.get("limit") or 20),
        )
    except EdgarError as exc:
        return _fail(exc)
    lines = [f"{data.get('total', '?')} hits for {data.get('query')!r}"]
    for row in data.get("hits") or data.get("results") or []:
        lines.append(
            f"{row.get('filed', '')}  {row.get('form', ''):8}  {row.get('company', '')[:48]:48}  {row.get('url') or row.get('accession') or ''}"
        )
    return CliResult("\n".join(lines), 0)


def financials(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    try:
        data = _f.get_financials(
            EdgarClient(ctx.services),
            str(args.get("ticker") or ""),
            str(args.get("statement") or "income"),
            str(args.get("periodic") or "annual"),
            int(args.get("limit") or 8),
        )
    except EdgarError as exc:
        return _fail(exc)
    return CliResult(json.dumps(data, indent=2, ensure_ascii=False)[:16000], 0)


def insider(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    try:
        data = _f.get_insider_trades(
            EdgarClient(ctx.services), str(args.get("ticker") or ""), int(args.get("limit") or 25)
        )
    except EdgarError as exc:
        return _fail(exc)
    return CliResult(json.dumps(data, indent=2, ensure_ascii=False)[:16000], 0)


def document(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    try:
        data = _f.get_document(
            EdgarClient(ctx.services),
            str(args.get("reference") or ""),
            int(args.get("max_chars") or 12000),
            int(args.get("offset") or 0),
        )
    except EdgarError as exc:
        return _fail(exc)
    text = data.get("text")
    if isinstance(text, str):
        return CliResult(text, 0)
    return _dump(data)


def changes(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    try:
        data = _f.get_filing_changes(
            EdgarClient(ctx.services), str(args.get("ticker") or ""), int(args.get("since_days") or 7)
        )
    except EdgarError as exc:
        return _fail(exc)
    return _dump(data)
