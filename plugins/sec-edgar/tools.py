"""Model-facing parameter models and tool handlers for the sec-edgar plugin.

All network times go through :class:`~client.EdgarClient` (rate-limited, cached, host-pinned).
Handlers return JSON-ready dicts or :class:`~hermes_sdk.ToolError` with a machine-readable
``reason`` plus the underlying SEC explanation; credentials are never included.
"""

from __future__ import annotations

from typing import Any, Literal

from hermes_sdk import ToolError, ToolParams
from pydantic import Field

from . import filings as _f
from .client import EdgarClient, EdgarError, EdgarHTTPError, EdgarInputError, EdgarNotFound

Statement = Literal["income", "balance", "cashflow"]
Periodic = Literal["annual", "quarterly"]


class CompanyParams(ToolParams):
    company: str = Field(
        description=(
            "Ticker (AAPL), company name ('Apple Inc'), or SEC CIK ('0000320193'). "
            "Tickers are resolved via the official SEC company_tickers.json index."
        ),
    )


class FilingsParams(ToolParams):
    company: str = Field(description="Ticker, company name or CIK.")
    forms: str | list[str] | None = Field(
        default=None,
        description=(
            "Form type or comma-separated list: '10-K', '10-Q,8-K', '4', '13F-HR', etc. "
            "Omit to get 10-K, 10-Q and 8-K."
        ),
    )
    limit: int = Field(
        default=25,
        ge=1,
        le=200,
        description="Maximum number of most recent matching filings (1-200).",
    )


class SearchParams(ToolParams):
    query: str = Field(
        description="Full-text search query: words, a quoted phrase, or EDGAR Boolean syntax.",
    )
    forms: str | list[str] | None = Field(
        default=None,
        description="Optional form filter, e.g. '8-K' or ['10-K', '10-Q'].",
    )
    company: str | None = Field(
        default=None,
        description="Optional ticker/name/CIK to restrict the search to one filer.",
    )
    date_from: str | None = Field(
        default=None, description="Optional YYYY-MM-DD start filing date."
    )
    date_to: str | None = Field(
        default=None, description="Optional YYYY-MM-DD end filing date."
    )
    limit: int = Field(default=20, ge=1, le=100, description="Maximum hits (1-100).")


class FinancialsParams(ToolParams):
    company: str = Field(description="Ticker, company name or CIK.")
    statement: Statement = Field(
        default="income",
        description="Which statement: 'income', 'balance', or 'cashflow'.",
    )
    periodic: Periodic = Field(
        default="annual",
        description="'annual' (annual periods) or 'quarterly' (quarterly periods).",
    )
    limit: int = Field(default=8, ge=1, le=20, description="Number of periods (1-20).")


class ConceptParams(ToolParams):
    company: str = Field(description="Ticker, company name or CIK.")
    tag: str = Field(
        description="XBRL tag name, e.g. 'Revenues' or 'NetIncomeLoss'.",
    )
    taxonomy: str = Field(
        default="us-gaap",
        description="XBRL taxonomy, usually 'us-gaap' (also 'ifrs-full', 'dei', 'srt').",
    )


class DocumentParams(ToolParams):
    document: str = Field(
        description=(
            "A filing or document URL on www.sec.gov, an accession number "
            "(0000320193-25-000073 or 000032019325000073), or CIK:ACCESSION. "
            "A filing index URL lists the documents; a document URL returns its text."
        ),
    )
    max_chars: int = Field(
        default=12000,
        ge=500,
        le=200000,
        description="Characters of text to return (500-200000).",
    )
    offset: int = Field(
        default=0,
        ge=0,
        description="Character offset to start at, for paging through long documents.",
    )


class InsiderParams(ToolParams):
    company: str = Field(description="Ticker, company name or CIK.")
    limit: int = Field(
        default=25,
        ge=1,
        le=100,
        description="Maximum number of recent Form 4 filings to parse (1-100).",
    )


class ChangesParams(ToolParams):
    company: str = Field(description="Ticker, company name or CIK.")
    since_days: int = Field(
        default=7,
        ge=1,
        le=365,
        description="Look back this many days (1-365) for new filings.",
    )


def _client(services: Any) -> EdgarClient:
    return EdgarClient(services)


def _error(exc: EdgarError) -> ToolError:
    if isinstance(exc, EdgarHTTPError):
        details: dict[str, Any] = {"reason": exc.reason, "status": int(exc.status)}
        return ToolError(str(exc), details)
    return ToolError(str(exc), {"reason": exc.reason})


def _call(fn, services: Any, *args: Any, **kwargs: Any) -> object:
    try:
        client = _client(services)
        return fn(client, *args, **kwargs)
    except EdgarInputError as exc:
        return _error(exc)
    except EdgarNotFound as exc:
        return _error(exc)
    except EdgarHTTPError as exc:
        return _error(exc)
    except EdgarError as exc:
        return _error(exc)


def handle_company(services: Any, args: CompanyParams) -> object:
    return _call(_f.get_company, services, args.company)


def handle_filings(services: Any, args: FilingsParams) -> object:
    return _call(_f.get_filings, services, args.company, args.forms, args.limit)


def handle_search(services: Any, args: SearchParams) -> object:
    return _call(
        _f.search,
        services,
        args.query,
        args.forms,
        args.company,
        args.date_from,
        args.date_to,
        args.limit,
    )


def handle_financials(services: Any, args: FinancialsParams) -> object:
    return _call(_f.get_financials, services, args.company, args.statement, args.periodic, args.limit)


def handle_concept(services: Any, args: ConceptParams) -> object:
    return _call(_f.get_concept, services, args.company, args.tag, args.taxonomy)


def handle_document(services: Any, args: DocumentParams) -> object:
    return _call(_f.get_document, services, args.document, args.max_chars, args.offset)


def handle_insider(services: Any, args: InsiderParams) -> object:
    return _call(_f.get_insider_trades, services, args.company, args.limit)


def handle_changes(services: Any, args: ChangesParams) -> object:
    return _call(_f.get_filing_changes, services, args.company, args.since_days)
