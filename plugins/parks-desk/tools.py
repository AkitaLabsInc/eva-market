"""Parameter models and tool handlers for the parks-desk plugin."""

from __future__ import annotations

import logging
from typing import Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import DEFAULT_LIMIT, StoreError, ParksStore

logger = logging.getLogger(__name__)


class SearchParams(ToolParams):
    query: str | None = Field(
        default=None,
        max_length=120,
        description=(
            "Optional search text (park name, activity, keyword). NPS uses q= and "
            "RIDB uses query=."
        ),
    )
    state: str | None = Field(
        default=None,
        max_length=2,
        description="Optional 2-letter US state code (e.g. 'CA'); US only.",
    )
    country: Literal["us", "ca"] = Field(
        default="us",
        description="us = NPS/RIDB search, ca = Parks Canada link-only registry entries.",
    )
    source: Literal["all", "nps", "ridb"] = Field(
        default="all",
        description=(
            "Which US provider(s) to query: all (configured providers), nps or ridb. "
            "Ignored for country='ca'."
        ),
    )
    limit: int = Field(
        default=DEFAULT_LIMIT, ge=1, le=25, description="Maximum results (1-25)."
    )


class DetailParams(ToolParams):
    source: Literal["nps", "ridb"] = Field(
        description="nps = NPS park by parkCode (e.g. 'yose'); ridb = recreation area or facility id."
    )
    id: str = Field(
        min_length=1,
        max_length=80,
        description=(
            "NPS parkCode (e.g. 'yose', not the UUID) or numeric RIDB recreation "
            "area / facility id."
        ),
    )


class AlertsParams(ToolParams):
    country: Literal["us", "ca"] = Field(
        default="us",
        description="us = NPS alerts; ca = Parks Canada link-only note (no alerts feed).",
    )
    state: str | None = Field(
        default=None,
        max_length=2,
        description="Optional 2-letter US state code (e.g. 'CA'); provide state or park_code for US.",
    )
    park_code: str | None = Field(
        default=None,
        max_length=20,
        description="Optional NPS park code (e.g. 'yose'); provide state or park_code for US.",
    )
    limit: int = Field(
        default=DEFAULT_LIMIT, ge=1, le=25, description="Maximum alerts (1-25)."
    )


class CampgroundsParams(ToolParams):
    query: str | None = Field(
        default=None,
        max_length=120,
        description="Optional search text (campground or park keyword).",
    )
    state: str | None = Field(
        default=None,
        max_length=2,
        description="Optional 2-letter US state code (e.g. 'CA'); US only.",
    )
    country: Literal["us", "ca"] = Field(
        default="us",
        description="us = NPS/RIDB campgrounds; ca = Parks Canada link-only note.",
    )
    source: Literal["all", "nps", "ridb"] = Field(
        default="all",
        description=(
            "Which US provider(s) to query: all (configured providers), nps or ridb. "
            "Ignored for country='ca'."
        ),
    )
    limit: int = Field(
        default=DEFAULT_LIMIT, ge=1, le=25, description="Maximum campgrounds (1-25)."
    )


def _fail(exc: StoreError) -> ToolError:
    details: dict[str, str | int] = {"reason": exc.reason}
    if exc.status is not None:
        details["status"] = exc.status
    return ToolError(str(exc), details)


def _internal(name: str, exc: BaseException) -> ToolError:
    logger.error("%s failed (%s)", name, type(exc).__name__)
    return ToolError(f"{name} failed ({type(exc).__name__}).", {"reason": "internal"})


def handle_status(services: Services) -> object:
    try:
        return ParksStore(services).status()
    except StoreError as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("parks_status", exc)


def handle_search(services: Services, args: SearchParams) -> object:
    try:
        return ParksStore(services).search(
            args.query,
            state=args.state,
            country=args.country,
            source=args.source,
            limit=args.limit,
        )
    except StoreError as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("parks_search", exc)


def handle_detail(services: Services, args: DetailParams) -> object:
    try:
        return ParksStore(services).detail(args.source, args.id)
    except StoreError as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("parks_detail", exc)


def handle_alerts(services: Services, args: AlertsParams) -> object:
    try:
        return ParksStore(services).alerts(
            country=args.country,
            state=args.state,
            park_code=args.park_code,
            limit=args.limit,
        )
    except StoreError as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("parks_alerts", exc)


def handle_campgrounds(services: Services, args: CampgroundsParams) -> object:
    try:
        return ParksStore(services).campgrounds(
            args.query,
            state=args.state,
            country=args.country,
            source=args.source,
            limit=args.limit,
        )
    except StoreError as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("parks_campgrounds", exc)
