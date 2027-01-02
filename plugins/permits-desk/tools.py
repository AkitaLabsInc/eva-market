"""Parameter models and tool handlers for the permits-desk plugin."""
from __future__ import annotations

import logging
from typing import Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import (
    MAX_LIMIT,
    MAX_QUERY_CHARS,
    MAX_SINCE_DAYS,
    PermitsError,
    PermitsStore,
)

logger = logging.getLogger(__name__)

CityChoice = Literal["nyc", "chicago"]


class PermitsSearchParams(ToolParams):
    city: CityChoice = Field(
        description="City open-data source: 'nyc' (DOB Job Application Filings) or 'chicago' (Building Permits)."
    )
    query: str | None = Field(
        default=None,
        max_length=MAX_QUERY_CHARS,
        description=(
            "Optional search text: an address/street (e.g. '2103 N HOYNE' or 'BROADWAY') "
            "or an applicant/contractor/description term (max 120 chars; no %, _ or \\ "
            "wildcards)."
        ),
    )
    borough: str | None = Field(
        default=None,
        max_length=40,
        description=(
            "Optional NYC borough filter: BRONX, BROOKLYN, MANHATTAN, QUEENS or STATEN "
            "ISLAND (aliases like 'new york' accepted). Only valid for city='nyc'."
        ),
    )
    since_days: int | None = Field(
        default=None,
        ge=1,
        le=MAX_SINCE_DAYS,
        description=(
            f"Look-back window in days (1-{MAX_SINCE_DAYS}). Omit for the plugin's "
            "default_since_days setting (default 30)."
        ),
    )
    limit: int | None = Field(
        default=None,
        ge=1,
        le=MAX_LIMIT,
        description=(
            f"Maximum results (1-{MAX_LIMIT}). Omit for the plugin's default_search_limit "
            "setting (default 10)."
        ),
    )


class PermitsDetailParams(ToolParams):
    city: CityChoice = Field(description="City: 'nyc' or 'chicago'.")
    id: str = Field(
        ...,
        min_length=1,
        max_length=64,
        description=(
            "Record id: NYC job number (job__ e.g. 421846541), NYC job_s1_no, Chicago "
            "record id (e.g. N3013000) or Chicago permit number (e.g. B200520841)."
        ),
    )


class PermitsRecentParams(ToolParams):
    city: CityChoice = Field(description="City: 'nyc' or 'chicago'.")
    limit: int | None = Field(
        default=None,
        ge=1,
        le=MAX_LIMIT,
        description=(
            f"Maximum results (1-{MAX_LIMIT}). Omit for the plugin's default_search_limit "
            "setting (default 10)."
        ),
    )


def _error(exc: PermitsError) -> ToolError:
    details: dict[str, str | int | None] = {"reason": exc.reason}
    if exc.status is not None:
        details["status"] = exc.status
    return ToolError(str(exc), details)


def _internal(name: str, exc: BaseException) -> ToolError:
    logger.error("%s failed (%s)", name, type(exc).__name__)
    return ToolError(f"{name} failed ({type(exc).__name__}).", {"reason": "internal"})


def status(services: Services) -> object:
    try:
        return PermitsStore(services).status()
    except PermitsError as exc:
        return _error(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("permits_status", exc)


def search(services: Services, args: PermitsSearchParams) -> object:
    try:
        return PermitsStore(services).search(
            args.city,
            args.query,
            borough=args.borough,
            since_days=args.since_days,
            limit=args.limit,
        )
    except PermitsError as exc:
        return _error(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("permits_search", exc)


def detail(services: Services, args: PermitsDetailParams) -> object:
    try:
        return PermitsStore(services).detail(args.city, args.id)
    except PermitsError as exc:
        return _error(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("permits_detail", exc)


def recent(services: Services, args: PermitsRecentParams) -> object:
    try:
        return PermitsStore(services).recent(args.city, args.limit)
    except PermitsError as exc:
        return _error(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("permits_recent", exc)


__all__ = [
    "PermitsDetailParams",
    "PermitsRecentParams",
    "PermitsSearchParams",
    "detail",
    "recent",
    "search",
    "status",
]
