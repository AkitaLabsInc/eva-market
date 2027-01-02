"""Parameter models and tool handlers for the carib-open-data plugin."""

from __future__ import annotations

import logging

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import CaribStore, StoreError

logger = logging.getLogger(__name__)


class SearchParams(ToolParams):
    query: str = Field(
        min_length=1,
        max_length=200,
        description="Keywords to search for across the selected Caribbean open-data portals.",
    )
    portal: str | None = Field(
        default=None,
        description=(
            "Optional portal id to search only that portal: tt (Trinidad and Tobago), "
            "jm (Jamaica), bb (Barbados), bs (Bahamas) or caricom. Omit to fan out across "
            "all enabled portals. Link-only portals return a portal link instead of results."
        ),
    )
    limit: int = Field(
        default=10,
        ge=1,
        le=50,
        description="Maximum results requested per portal (1-50, default 10).",
    )


class PortalsParams(ToolParams):
    include_disabled: bool = Field(
        default=False,
        description="Include portals disabled through the portals_json override (default false).",
    )


class DatasetParams(ToolParams):
    portal: str = Field(
        min_length=1,
        max_length=60,
        description="Portal id that produced the dataset: tt, jm, bb, bs or caricom.",
    )
    id: str = Field(
        min_length=1,
        max_length=300,
        description="Dataset identifier as returned by carib_search (CKAN name, DKAN UUID, ArcGIS item id).",
    )


def _fail(exc: StoreError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def _internal(name: str, exc: BaseException) -> ToolError:
    logger.error("%s failed (%s)", name, type(exc).__name__)
    return ToolError(f"{name} failed ({type(exc).__name__}).", {"reason": "internal"})


def handle_status(services: Services) -> object:
    try:
        return CaribStore(services).status()
    except StoreError as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("carib_status", exc)


def handle_portals(services: Services, args: PortalsParams) -> object:
    try:
        return CaribStore(services).portals(include_disabled=bool(args.include_disabled))
    except StoreError as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("carib_portals", exc)


def handle_search(services: Services, args: SearchParams) -> object:
    try:
        return CaribStore(services).search(args.query, args.portal, args.limit)
    except StoreError as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("carib_search", exc)


def handle_dataset(services: Services, args: DatasetParams) -> object:
    try:
        return CaribStore(services).dataset(args.portal, args.id)
    except StoreError as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("carib_dataset", exc)
