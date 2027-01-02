"""Parameter models and handlers for the search-scout plugin."""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import SearchError, SearchScout


class WebParams(ToolParams):
    query: str = Field(..., description="Search query (1-600 characters).")
    providers: str | None = Field(
        default=None,
        description=(
            "Optional comma-separated providers: tavily, brave, perplexity. "
            "Omit to query every configured provider."
        ),
    )
    limit: int = Field(
        default=10,
        ge=1,
        le=20,
        description="Maximum merged results to return (1-20, default 10).",
    )
    freshness: str | None = Field(
        default=None,
        description="Optional recency filter: day, week, month or year.",
    )


class NewsParams(ToolParams):
    query: str = Field(..., description="News search query (1-400 characters).")
    providers: str | None = Field(
        default=None,
        description=(
            "Optional comma-separated providers: tavily, brave, perplexity. "
            "Omit to query every configured provider."
        ),
    )
    limit: int = Field(
        default=10,
        ge=1,
        le=20,
        description="Maximum merged results to return (1-20, default 10).",
    )
    days: int | None = Field(
        default=7,
        ge=1,
        le=365,
        description=(
            "Look-back window in days (1-365, default 7); set null to let "
            "providers use their default recency."
        ),
    )


class AnswerParams(ToolParams):
    query: str = Field(
        ..., description="Question or prompt for Perplexity (1-2000 characters)."
    )
    freshness: str | None = Field(
        default=None,
        description="Optional recency filter: day, week, month or year.",
    )


def _error(exc: SearchError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def _store(services: Services) -> SearchScout:
    return SearchScout(services)


def status(services: Services) -> object:
    try:
        return _store(services).status()
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Search status failed ({type(exc).__name__}).", {"reason": "error"}
        )


def web(services: Services, args: WebParams) -> object:
    try:
        return _store(services).search_web(
            args.query,
            providers=args.providers,
            limit=args.limit,
            freshness=args.freshness,
        )
    except SearchError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Web search failed ({type(exc).__name__}).", {"reason": "error"}
        )


def news(services: Services, args: NewsParams) -> object:
    try:
        return _store(services).search_news(
            args.query,
            providers=args.providers,
            limit=args.limit,
            days=args.days,
        )
    except SearchError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"News search failed ({type(exc).__name__}).", {"reason": "error"}
        )


def answer(services: Services, args: AnswerParams) -> object:
    try:
        return _store(services).search_answer(args.query, freshness=args.freshness)
    except SearchError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Answer lookup failed ({type(exc).__name__}).", {"reason": "error"}
        )
