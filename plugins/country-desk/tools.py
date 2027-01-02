"""Parameter models and handlers for the country-desk plugin."""

from __future__ import annotations

from typing import Any

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import (
    DEFAULT_SEARCH_LIMIT,
    MAX_SEARCH_LIMIT,
    CountryError,
    lookup as _lookup,
    postal_lookup as _postal_lookup,
    search as _search,
    status as _status,
)


class LookupParams(ToolParams):
    code: str | None = Field(
        default=None,
        description=(
            "Country code: ISO 3166-1 alpha-2 (CA), alpha-3 (CAN) or numeric ccn3 "
            "(124). Supply code or name, not both."
        ),
    )
    name: str | None = Field(
        default=None,
        description=(
            "Country common or official name (e.g. 'Canada' or 'United States of "
            "America'); exact case/accent-insensitive match first, then a unique "
            "substring. Supply code or name, not both."
        ),
    )


class SearchParams(ToolParams):
    query: str | None = Field(
        default=None,
        description=(
            "Optional case/accent-insensitive substring matched against country "
            "common and official names (e.g. 'can', 'guinea')."
        ),
    )
    region: str | None = Field(
        default=None,
        description=(
            "Optional exact region filter, case-insensitive: Africa, Americas, "
            "Antarctic, Asia, Europe or Oceania."
        ),
    )
    limit: int = Field(
        default=DEFAULT_SEARCH_LIMIT,
        description=f"Maximum results to return (1-{MAX_SEARCH_LIMIT}, default {DEFAULT_SEARCH_LIMIT}).",
    )


class PostalParams(ToolParams):
    country_code: str = Field(
        description=(
            "Two-letter country code supported by Zippopotam.us (e.g. US, CA, GB, "
            "MX, DE, FR, AU, JP); see country_status for the 70-code allowlist."
        ),
    )
    postal_code: str = Field(
        description=(
            "Postal code in the form the service stores, up to 16 characters: US "
            "90210, CA M5V, GB SW1A, CZ '100 00'. Spaces and hyphens are allowed."
        ),
    )


def _error(exc: CountryError) -> ToolError:
    details: dict[str, str | int | float | bool | None] = {"reason": exc.reason}
    if exc.status is not None:
        details["status"] = exc.status
    return ToolError(str(exc), details)


def _unexpected(what: str, exc: BaseException) -> ToolError:
    return ToolError(
        f"Country desk {what} failed ({type(exc).__name__}).",
        {"reason": "internal_error"},
    )


def handle_status(services: Services) -> Any:
    try:
        return _status(services)
    except CountryError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("status", exc)


def handle_lookup(services: Services, args: LookupParams) -> Any:
    try:
        return _lookup(services, code=args.code, name=args.name)
    except CountryError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("lookup", exc)


def handle_search(services: Services, args: SearchParams) -> Any:
    try:
        return _search(services, query=args.query, region=args.region, limit=args.limit)
    except CountryError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("search", exc)


def handle_postal(services: Services, args: PostalParams) -> Any:
    try:
        return _postal_lookup(services, args.country_code, args.postal_code)
    except CountryError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("postal lookup", exc)
