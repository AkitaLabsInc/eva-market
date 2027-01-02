"""Parameter models and tool handlers for the dining-inspections plugin."""

from __future__ import annotations

import logging

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import DiningStore, StoreError

logger = logging.getLogger(__name__)


class StatusParams(ToolParams):
    probe: bool = Field(
        default=False,
        description=(
            "When true, query the latest inspection row from each city and report reachability. "
            "Default false (local only, no network)."
        ),
    )


class SearchParams(ToolParams):
    city: str = Field(description="City to search: 'nyc' or 'chicago'.")
    query: str = Field(
        description=(
            "Restaurant name or address substring (case-insensitive, 1-80 characters; "
            "no %, _ or \\ wildcards)."
        )
    )
    limit: int = Field(default=10, description="Maximum establishments returned (1-25, default 10).")


class DetailParams(ToolParams):
    city: str = Field(description="City: 'nyc' or 'chicago'.")
    id: str = Field(
        description="Establishment id: NYC CAMIS number or Chicago license number (digits only)."
    )
    limit: int = Field(
        default=5, description="Maximum recent inspections returned (1-20, default 5)."
    )


class RecentParams(ToolParams):
    city: str = Field(description="City: 'nyc' or 'chicago'.")
    limit: int = Field(default=10, description="Maximum establishments returned (1-25, default 10).")


def _fail(exc: StoreError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def _internal(name: str, exc: BaseException) -> ToolError:
    logger.error("%s failed (%s)", name, type(exc).__name__)
    return ToolError(f"{name} failed ({type(exc).__name__}).", {"reason": "internal"})


def handle_status(services: Services, args: StatusParams) -> object:
    try:
        return DiningStore(services).status(probe=bool(args.probe))
    except StoreError as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("dining_status", exc)


def handle_search(services: Services, args: SearchParams) -> object:
    try:
        return DiningStore(services).search(args.city, args.query, args.limit)
    except StoreError as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("dining_search", exc)


def handle_detail(services: Services, args: DetailParams) -> object:
    try:
        return DiningStore(services).detail(args.city, args.id, args.limit)
    except StoreError as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("dining_detail", exc)


def handle_recent(services: Services, args: RecentParams) -> object:
    try:
        return DiningStore(services).recent(args.city, args.limit)
    except StoreError as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("dining_recent", exc)
