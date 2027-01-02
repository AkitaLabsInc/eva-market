"""Parameter models and handlers for the osint-desk plugin."""
from __future__ import annotations

from typing import Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import (
    ALLOWED_ARCHIVE_MODES,
    ALLOWED_GITHUB_MODES,
    ALLOWED_GITHUB_SORTS,
    ALLOWED_NEWS_SOURCES,
    ALLOWED_SEARCH_PROVIDERS,
    ALLOWED_TIMESPANS,
    ALLOWED_GOV_PORTALS,
    DEFAULT_GITHUB_SORT,
    DEFAULT_LIMIT,
    DEFAULT_TIMESPAN,
    DEEP_DEFAULT_LIMIT,
    DEEP_MAX_LIMIT,
    MAX_GOVDATA_QUERY_LENGTH,
    MAX_LIMIT,
    MAX_QUERY_LENGTH,
    MAX_WIKI_ENTITIES,
    WIKI_MAX_LIMIT,
    MAX_WIKI_QUERY_LENGTH,
    WIKI_DEFAULT_LIMIT,
    OsintError,
    OsintStore,
)


class SearchParams(ToolParams):
    query: str = Field(
        ...,
        min_length=1,
        max_length=MAX_QUERY_LENGTH,
        description="Web search query (1-500 characters).",
    )
    provider: Literal["auto", "duckduckgo", "brave", "tavily"] = Field(
        default="auto",
        description=(
            "Search provider: auto (DuckDuckGo Lite plus Brave/Tavily when their keys are "
            "configured), duckduckgo (keyless Lite HTML), brave or tavily (key required)."
        ),
    )
    limit: int = Field(
        default=DEFAULT_LIMIT,
        ge=1,
        le=MAX_LIMIT,
        description=f"Maximum merged results (1-{MAX_LIMIT}, default {DEFAULT_LIMIT}).",
    )


class NewsParams(ToolParams):
    query: str = Field(
        ...,
        min_length=1,
        max_length=MAX_QUERY_LENGTH,
        description="News search query (1-500 characters).",
    )
    source: Literal["auto", "gdelt", "google"] = Field(
        default="auto",
        description="News source: auto (GDELT DOC 2.0 + Google News RSS), gdelt or google.",
    )
    limit: int = Field(
        default=DEFAULT_LIMIT,
        ge=1,
        le=MAX_LIMIT,
        description=f"Maximum deduplicated articles (1-{MAX_LIMIT}, default {DEFAULT_LIMIT}).",
    )
    timespan: Literal["15min", "1h", "24h", "7d"] = Field(
        default=DEFAULT_TIMESPAN,
        description="GDELT look-back window: 15min, 1h, 24h (default) or 7d. Google News RSS ignores it.",
    )


class WikiParams(ToolParams):
    query: str = Field(
        ...,
        min_length=1,
        max_length=MAX_WIKI_QUERY_LENGTH,
        description="Wikipedia/Wikidata search term (1-300 characters).",
    )
    limit: int = Field(
        default=WIKI_DEFAULT_LIMIT,
        ge=1,
        le=WIKI_MAX_LIMIT,
        description=f"Maximum Wikipedia results and summaries (1-{WIKI_MAX_LIMIT}, default {WIKI_DEFAULT_LIMIT}).",
    )
    depth: int = Field(
        default=1,
        ge=0,
        le=2,
        description=(
            "Wikidata rabbit-hole expansion depth 0-2 (default 1). Expansion follows item-valued "
            f"claims breadth-first and is capped at {MAX_WIKI_ENTITIES} entities."
        ),
    )


class GovDataParams(ToolParams):
    query: str | None = Field(
        default=None,
        max_length=MAX_GOVDATA_QUERY_LENGTH,
        description="Dataset search query (required unless dataset_id is given).",
    )
    portal: Literal["auto", "canada", "us"] = Field(
        default="auto",
        description=(
            "Gov-data portal: auto (Canada CKAN + catalog.data.gov), canada (open.canada.ca CKAN), "
            "or us (catalog.data.gov replacement JSON search; its CKAN API was retired)."
        ),
    )
    dataset_id: str | None = Field(
        default=None,
        max_length=200,
        description="Dataset id/name (Canada) or slug/id (US) for detail mode; requires portal canada or us.",
    )
    limit: int = Field(
        default=DEFAULT_LIMIT,
        ge=1,
        le=MAX_LIMIT,
        description=f"Maximum datasets per portal search (1-{MAX_LIMIT}, default {DEFAULT_LIMIT}).",
    )
    start: int = Field(
        default=0,
        ge=0,
        le=10000,
        description="Canada CKAN package_search offset (default 0); ignored for the US portal.",
    )


class ArchiveParams(ToolParams):
    query: str = Field(
        ...,
        min_length=1,
        max_length=MAX_QUERY_LENGTH,
        description=(
            "For cdx/availability: a host or URL such as example.com or example.com/page. "
            "For ia: an Internet Archive advancedsearch query."
        ),
    )
    mode: Literal["cdx", "availability", "ia"] = Field(
        default="cdx",
        description="Archive mode: cdx (Wayback CDX captures), availability (nearest snapshot) or ia (Internet Archive search).",
    )
    limit: int = Field(
        default=DEFAULT_LIMIT,
        ge=1,
        le=MAX_LIMIT,
        description=f"Maximum captures/documents (1-{MAX_LIMIT}, default {DEFAULT_LIMIT}).",
    )
    from_year: int | None = Field(
        default=None,
        ge=1900,
        le=2100,
        description="CDX from-year filter (cdx mode only).",
    )
    to_year: int | None = Field(
        default=None,
        ge=1900,
        le=2100,
        description="CDX to-year filter (cdx mode only).",
    )
    timestamp: str | None = Field(
        default=None,
        max_length=14,
        description="Wayback timestamp (4-14 digits, YYYYMMDDhhmmss style) for availability mode.",
    )


class GithubParams(ToolParams):
    query: str = Field(
        ...,
        min_length=1,
        max_length=MAX_QUERY_LENGTH,
        description="GitHub search query (1-500 characters) in GitHub search syntax.",
    )
    mode: Literal["repositories", "code"] = Field(
        default="repositories",
        description="GitHub search kind: repositories (works without a token) or code (requires a token).",
    )
    limit: int = Field(
        default=DEFAULT_LIMIT,
        ge=1,
        le=MAX_LIMIT,
        description=f"Maximum results (1-{MAX_LIMIT}, default {DEFAULT_LIMIT}).",
    )
    sort: Literal["best-match", "stars", "forks", "updated"] = Field(
        default=DEFAULT_GITHUB_SORT,
        description="Repository sort (repositories mode only): best-match (default), stars, forks or updated.",
    )
    language: str | None = Field(
        default=None,
        max_length=30,
        description="Optional language filter appended as language:<value> to the query.",
    )


class DeepParams(ToolParams):
    query: str = Field(
        ...,
        min_length=1,
        max_length=MAX_QUERY_LENGTH,
        description="Entity/query to build the evidence dossier for (1-500 characters).",
    )
    limit: int = Field(
        default=DEEP_DEFAULT_LIMIT,
        ge=1,
        le=DEEP_MAX_LIMIT,
        description=f"Maximum items per evidence section (1-{DEEP_MAX_LIMIT}, default {DEEP_DEFAULT_LIMIT}).",
    )
    depth: int = Field(
        default=1,
        ge=0,
        le=2,
        description="Wikidata expansion depth for the wiki section (0-2, default 1).",
    )


def _store(services: Services) -> OsintStore:
    return OsintStore(services)


def _error(exc: OsintError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def status(services: Services) -> object:
    try:
        return _store(services).status()
    except OsintError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"OSINT status failed ({type(exc).__name__}).", {"reason": "error"})


def search(services: Services, args: SearchParams) -> object:
    try:
        return _store(services).search(args.query, provider=args.provider, limit=args.limit)
    except OsintError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"Web search failed ({type(exc).__name__}).", {"reason": "error"})


def news(services: Services, args: NewsParams) -> object:
    try:
        return _store(services).news(
            args.query, source=args.source, limit=args.limit, timespan=args.timespan
        )
    except OsintError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"News search failed ({type(exc).__name__}).", {"reason": "error"})


def wiki(services: Services, args: WikiParams) -> object:
    try:
        return _store(services).wiki(args.query, limit=args.limit, depth=args.depth)
    except OsintError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"Wiki lookup failed ({type(exc).__name__}).", {"reason": "error"})


def govdata(services: Services, args: GovDataParams) -> object:
    try:
        return _store(services).govdata(
            args.query,
            portal=args.portal,
            limit=args.limit,
            dataset_id=args.dataset_id,
            start=args.start,
        )
    except OsintError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"Gov-data lookup failed ({type(exc).__name__}).", {"reason": "error"})


def archive(services: Services, args: ArchiveParams) -> object:
    try:
        return _store(services).archive(
            args.query,
            mode=args.mode,
            limit=args.limit,
            from_year=args.from_year,
            to_year=args.to_year,
            timestamp=args.timestamp,
        )
    except OsintError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"Archive lookup failed ({type(exc).__name__}).", {"reason": "error"})


def github(services: Services, args: GithubParams) -> object:
    try:
        return _store(services).github(
            args.query,
            mode=args.mode,
            limit=args.limit,
            sort=args.sort,
            language=args.language,
        )
    except OsintError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"GitHub search failed ({type(exc).__name__}).", {"reason": "error"})


def deep(services: Services, args: DeepParams) -> object:
    try:
        return _store(services).deep(args.query, limit=args.limit, depth=args.depth)
    except OsintError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"OSINT deep dossier failed ({type(exc).__name__}).", {"reason": "error"})


# Friendly aliases matching the tool names.
osint_search = search
osint_news = news
osint_wiki = wiki
osint_govdata = govdata
osint_archive = archive
osint_github = github
osint_deep = deep
osint_status = status

# Re-exported choice tuples (handy for cli/tests; sourced from store).
__all__ = [
    "ALLOWED_ARCHIVE_MODES",
    "ALLOWED_GITHUB_MODES",
    "ALLOWED_GITHUB_SORTS",
    "ALLOWED_NEWS_SOURCES",
    "ALLOWED_SEARCH_PROVIDERS",
    "ALLOWED_TIMESPANS",
    "ALLOWED_GOV_PORTALS",
    "ArchiveParams",
    "DeepParams",
    "GithubParams",
    "GovDataParams",
    "NewsParams",
    "SearchParams",
    "WikiParams",
    "archive",
    "deep",
    "github",
    "govdata",
    "news",
    "osint_archive",
    "osint_deep",
    "osint_github",
    "osint_govdata",
    "osint_news",
    "osint_search",
    "osint_status",
    "osint_wiki",
    "search",
    "status",
    "wiki",
]
