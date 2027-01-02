"""Parameter models and handlers for the filings-watch plugin."""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import FilingsError, FilingsStore


class RecentParams(ToolParams):
    ticker: str = Field(description="Company ticker as listed in SEC company_tickers.json (e.g. AAPL).")
    forms: str = Field(default="", description="Optional comma-separated form types, e.g. '10-K,10-Q,8-K'; amendments such as 10-K/A match their base form.")
    limit: int = Field(default=10, description="Maximum filings to return (clamped to 1-100).")


class FactsParams(ToolParams):
    ticker: str = Field(description="Company ticker as listed in SEC company_tickers.json (e.g. AAPL).")
    concept: str = Field(default="", description="Optional XBRL concept name (e.g. Revenues, NetIncomeLoss); empty lists available concepts.")
    limit: int = Field(default=12, description="Maximum fact rows to return (clamped to 1-100).")


def _error(exc: FilingsError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def status(services: Services) -> object:
    try:
        return FilingsStore(services).status()
    except FilingsError as exc:
        return _error(exc)


def recent(services: Services, args: RecentParams) -> object:
    try:
        return FilingsStore(services).recent(ticker=args.ticker, forms=args.forms, limit=args.limit)
    except FilingsError as exc:
        return _error(exc)


def facts(services: Services, args: FactsParams) -> object:
    try:
        return FilingsStore(services).facts(ticker=args.ticker, concept=args.concept, limit=args.limit)
    except FilingsError as exc:
        return _error(exc)
