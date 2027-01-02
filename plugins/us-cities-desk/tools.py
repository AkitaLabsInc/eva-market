"""Parameter models and handlers for the us-cities-desk plugin."""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import (
    DEFAULT_DIGEST_LIMIT,
    DEFAULT_FACILITY_LIMIT,
    DEFAULT_NEWS_LIMIT,
    DEFAULT_OPENDATA_LIMIT,
    MAX_DIGEST_LIMIT,
    MAX_FACILITY_LIMIT,
    MAX_NEWS_LIMIT,
    MAX_OPENDATA_LIMIT,
    MAX_QUERY_LENGTH,
    SUPPORTED_SLUGS,
    UsCitiesStore,
    UsCitiesError,
)

_CITY_DESC = (
    "US city slug: " + ", ".join(SUPPORTED_SLUGS)
    + ". Forgiving aliases also work (e.g. 'NYC', 'New York City', 'Philly', 'DC')."
)


class CityInfoParams(ToolParams):
    city: str = Field(..., min_length=1, max_length=80, description=_CITY_DESC)


class CityNewsParams(ToolParams):
    city: str = Field(..., min_length=1, max_length=80, description=_CITY_DESC)
    limit: int = Field(
        default=DEFAULT_NEWS_LIMIT,
        ge=1,
        le=MAX_NEWS_LIMIT,
        description=f"Maximum news items to return (1-{MAX_NEWS_LIMIT}, default {DEFAULT_NEWS_LIMIT}).",
    )


class RecreationParams(ToolParams):
    city: str = Field(..., min_length=1, max_length=80, description=_CITY_DESC)
    limit: int = Field(
        default=DEFAULT_FACILITY_LIMIT,
        ge=1,
        le=MAX_FACILITY_LIMIT,
        description=f"Maximum facility highlights to return (1-{MAX_FACILITY_LIMIT}, default {DEFAULT_FACILITY_LIMIT}; only cities with a searchable portal run a bounded facility search).",
    )


class CityPermitsParams(ToolParams):
    city: str = Field(..., min_length=1, max_length=80, description=_CITY_DESC)
    query: str = Field(
        default="",
        max_length=MAX_QUERY_LENGTH,
        description="Optional address/street text: bounded SODA $where address-contains filter for verified Socrata permit datasets (Chicago/Austin/Seattle); metadata search terms elsewhere.",
    )


class OpenDataParams(ToolParams):
    city: str = Field(..., min_length=1, max_length=80, description=_CITY_DESC)
    query: str = Field(
        default="",
        max_length=MAX_QUERY_LENGTH,
        description="Optional dataset search terms for the city's portal (CKAN q, Socrata catalog q, ArcGIS Hub q).",
    )
    limit: int = Field(
        default=DEFAULT_OPENDATA_LIMIT,
        ge=1,
        le=MAX_OPENDATA_LIMIT,
        description=f"Maximum datasets/items per source (1-{MAX_OPENDATA_LIMIT}, default {DEFAULT_OPENDATA_LIMIT}).",
    )


class City311Params(ToolParams):
    city: str = Field(..., min_length=1, max_length=80, description=_CITY_DESC)
    service_request_id: str = Field(
        default="",
        max_length=120,
        description="Optional 311 service request id to look up (omit when using query). Read-only: this never submits a request.",
    )
    query: str = Field(
        default="",
        max_length=MAX_QUERY_LENGTH,
        description="Optional bounded address/service text to search recent requests (omit when using service_request_id).",
    )


class DigestParams(ToolParams):
    limit_per_city: int = Field(
        default=DEFAULT_DIGEST_LIMIT,
        ge=1,
        le=MAX_DIGEST_LIMIT,
        description=f"Latest news items per city (1-{MAX_DIGEST_LIMIT}, default {DEFAULT_DIGEST_LIMIT}).",
    )


def _store(services: Services) -> UsCitiesStore:
    return UsCitiesStore(services)


def _error(exc: UsCitiesError) -> ToolError:
    details: dict[str, object] = {"reason": exc.reason}
    if getattr(exc, "supported_cities", None):
        details["supported_cities"] = exc.supported_cities
    return ToolError(str(exc), details)


def status(services: Services) -> object:
    try:
        return _store(services).status()
    except UsCitiesError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"US Cities status failed ({type(exc).__name__}).", {"reason": "error"})


def info(services: Services, args: CityInfoParams) -> object:
    try:
        return _store(services).info(args.city)
    except UsCitiesError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"US Cities info failed ({type(exc).__name__}).", {"reason": "error"})


def news(services: Services, args: CityNewsParams) -> object:
    try:
        return _store(services).news(args.city, limit=args.limit)
    except UsCitiesError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"US Cities news failed ({type(exc).__name__}).", {"reason": "error"})


def recreation(services: Services, args: RecreationParams) -> object:
    try:
        return _store(services).recreation(args.city, limit=args.limit)
    except UsCitiesError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"US Cities recreation failed ({type(exc).__name__}).", {"reason": "error"})


def permits(services: Services, args: CityPermitsParams) -> object:
    try:
        return _store(services).permits(args.city, query=args.query)
    except UsCitiesError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"US Cities permits failed ({type(exc).__name__}).", {"reason": "error"})


def opendata(services: Services, args: OpenDataParams) -> object:
    try:
        return _store(services).opendata(args.city, query=args.query, limit=args.limit)
    except UsCitiesError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"US Cities open data failed ({type(exc).__name__}).", {"reason": "error"})


def city_311(services: Services, args: City311Params) -> object:
    try:
        return _store(services).city_311(
            args.city, service_request_id=args.service_request_id, query=args.query
        )
    except UsCitiesError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"US Cities 311 lookup failed ({type(exc).__name__}).", {"reason": "error"})


def digest(services: Services, args: DigestParams) -> object:
    try:
        return _store(services).digest(limit_per_city=args.limit_per_city)
    except UsCitiesError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"US Cities digest failed ({type(exc).__name__}).", {"reason": "error"})


# Friendly aliases matching the tool names.
us_status = status
cities_status = status
city_info = info
city_news = news
city_recreation = recreation
city_permits = permits
city_opendata = opendata
us_digest = digest
cities_digest = digest
