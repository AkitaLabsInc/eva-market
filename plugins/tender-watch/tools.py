"""Parameter models and handlers for the tender-watch plugin."""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import TenderError, TenderStore


class TenderEuParams(ToolParams):
    query: str = Field(description="Full-text search terms for EU TED notices (max 200 characters).")
    country: str | None = Field(
        default=None, description="Optional 3-letter buyer country code (ISO 3166-1 alpha-3, e.g. FRA, DEU, POL)."
    )
    cpv: str | None = Field(
        default=None, description="Optional CPV code or prefix (2-8 digits, e.g. 45 or 45000000); short prefixes match by wildcard."
    )
    limit: int = Field(default=10, description="Maximum notices to return (clamped to 1-100).")


class TenderUsParams(ToolParams):
    keyword: str = Field(description="Keyword phrase for awarded federal contract spending (max 200 characters).")
    limit: int = Field(default=10, description="Maximum awards to return (clamped to 1-100).")


def _error(exc: TenderError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def status(services: Services) -> object:
    try:
        return TenderStore(services).status()
    except TenderError as exc:
        return _error(exc)


def eu(services: Services, args: TenderEuParams) -> object:
    try:
        return TenderStore(services).eu(
            query=args.query, country=args.country, cpv=args.cpv, limit=args.limit
        )
    except TenderError as exc:
        return _error(exc)


def us(services: Services, args: TenderUsParams) -> object:
    try:
        return TenderStore(services).us(keyword=args.keyword, limit=args.limit)
    except TenderError as exc:
        return _error(exc)
