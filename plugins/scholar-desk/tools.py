"""Parameter models and tool handlers for the scholar-desk plugin."""
from __future__ import annotations

import logging
from typing import Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import (
    DETAIL_SOURCES,
    MAX_LIMIT,
    MAX_QUERY_CHARS,
    MIN_YEAR,
    MAX_YEAR,
    SOURCES,
    SORTS,
    ScholarError,
    ScholarStore,
)

logger = logging.getLogger(__name__)

SourceChoice = Literal["all", "openalex", "pubmed", "europepmc"]
DetailSourceChoice = Literal["openalex", "pubmed", "europepmc"]
SortChoice = Literal["relevance", "cited"]


class ScholarSearchParams(ToolParams):
    query: str = Field(
        ...,
        min_length=1,
        max_length=MAX_QUERY_CHARS,
        description=(
            "Literature search text, e.g. 'large language models radiology' (1-256 chars). "
            "Searched across OpenAlex, PubMed and/or Europe PMC."
        ),
    )
    source: SourceChoice = Field(
        default="all",
        description=(
            "'all' (default) queries OpenAlex, PubMed and Europe PMC, then merges and "
            "deduplicates by DOI/PMID; or one of 'openalex', 'pubmed', 'europepmc'."
        ),
    )
    from_year: int | None = Field(
        default=None,
        ge=MIN_YEAR,
        le=MAX_YEAR,
        description="Optional inclusive lower publication year (1800-2100).",
    )
    to_year: int | None = Field(
        default=None,
        ge=MIN_YEAR,
        le=MAX_YEAR,
        description="Optional inclusive upper publication year (1800-2100).",
    )
    sort: SortChoice = Field(
        default="relevance",
        description=(
            "'relevance' (default) or 'cited' (most cited first where the source or "
            "client-side merge provides citation counts; PubMed counts are null)."
        ),
    )
    limit: int | None = Field(
        default=None,
        ge=1,
        le=MAX_LIMIT,
        description=(
            f"Maximum results to return (1-{MAX_LIMIT}). Omit to use the plugin's "
            "default_search_limit setting (default 10)."
        ),
    )


class ScholarDetailParams(ToolParams):
    id: str = Field(
        ...,
        min_length=1,
        max_length=256,
        description=(
            "Record identifier: OpenAlex work id (W4396721167), DOI (10.1038/... or "
            "https://doi.org/...), PubMed PMID (numeric), or a Europe PMC id (PPR.../PMC...)."
        ),
    )
    source: DetailSourceChoice | None = Field(
        default=None,
        description=(
            "Optional source hint: 'openalex', 'pubmed' or 'europepmc'. When omitted the "
            "source is inferred (DOI or W id -> openalex; digits -> pubmed; otherwise "
            "europepmc)."
        ),
    )


class ScholarAuthorParams(ToolParams):
    author_id: str | None = Field(
        default=None,
        max_length=128,
        description=(
            "OpenAlex author id (A5086198262 or https://openalex.org/A5086198262). "
            "Provide this or query (exactly one)."
        ),
    )
    query: str | None = Field(
        default=None,
        max_length=MAX_QUERY_CHARS,
        description=(
            "Author name to search on OpenAlex, e.g. 'Yoshua Bengio'. "
            "Provide this or author_id (exactly one)."
        ),
    )
    limit: int | None = Field(
        default=None,
        ge=1,
        le=MAX_LIMIT,
        description=(
            f"Maximum author matches or top works (1-{MAX_LIMIT}); omit for the "
            "default_search_limit setting (default 10)."
        ),
    )
    include_works: bool = Field(
        default=True,
        description=(
            "When author_id is given, also fetch the author's most-cited works "
            "(default true)."
        ),
    )


def _error(exc: ScholarError) -> ToolError:
    details: dict[str, str | int | None] = {"reason": exc.reason}
    if exc.status is not None:
        details["status"] = exc.status
    return ToolError(str(exc), details)


def _internal(name: str, exc: BaseException) -> ToolError:
    logger.error("%s failed (%s)", name, type(exc).__name__)
    return ToolError(f"{name} failed ({type(exc).__name__}).", {"reason": "internal"})


def status(services: Services) -> object:
    try:
        return ScholarStore(services).status()
    except ScholarError as exc:
        return _error(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("scholar_status", exc)


def search(services: Services, args: ScholarSearchParams) -> object:
    try:
        return ScholarStore(services).search(
            args.query,
            source=args.source,
            from_year=args.from_year,
            to_year=args.to_year,
            sort=args.sort,
            limit=args.limit,
        )
    except ScholarError as exc:
        return _error(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("scholar_search", exc)


def detail(services: Services, args: ScholarDetailParams) -> object:
    try:
        return ScholarStore(services).detail(args.id, source=args.source)
    except ScholarError as exc:
        return _error(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("scholar_detail", exc)


def author(services: Services, args: ScholarAuthorParams) -> object:
    try:
        return ScholarStore(services).author(
            args.author_id,
            query=args.query,
            limit=args.limit,
            include_works=args.include_works,
        )
    except ScholarError as exc:
        return _error(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("scholar_author", exc)


__all__ = [
    "ScholarAuthorParams",
    "ScholarDetailParams",
    "ScholarSearchParams",
    "author",
    "detail",
    "search",
    "status",
]
