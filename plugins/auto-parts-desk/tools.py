"""Parameter models and handlers for the auto-parts-desk plugin."""
from __future__ import annotations

from typing import Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import DEFAULT_LIMIT, MAX_LIMIT, PartsDesk, PartsError


class SearchParams(ToolParams):
    query: str = Field(
        description=(
            "Part number or keywords to search on Amazon (e.g. 'MKD658' or "
            "'2018 Toyota Camry brake pads'). Required; max 200 characters."
        ),
    )
    market: Literal["ca", "com", "both"] = Field(
        default="both",
        description=(
            "Which Amazon marketplace(s) to search: 'ca' (Amazon.ca), 'com' "
            "(Amazon.com) or 'both' (default)."
        ),
    )
    limit: int = Field(
        default=DEFAULT_LIMIT,
        description=(
            f"Maximum results returned per market ({1} to {MAX_LIMIT}, default "
            f"{DEFAULT_LIMIT}). Applied after client-side price filtering."
        ),
    )
    min_price: float | None = Field(
        default=None,
        description=(
            "Optional client-side minimum price filter on each item's displayed "
            "price (no currency conversion). Items without a price are excluded "
            "when a price filter is set."
        ),
    )
    max_price: float | None = Field(
        default=None,
        description=(
            "Optional client-side maximum price filter on each item's displayed "
            "price (no currency conversion). Items without a price are excluded "
            "when a price filter is set."
        ),
    )


class LinksParams(ToolParams):
    part_number: str | None = Field(
        default=None,
        description=(
            "OEM or aftermarket part number (e.g. 'MKD658'). Supply part_number "
            "or query; both may be combined. RockAuto uses a part-number search "
            "when this is supplied."
        ),
    )
    query: str | None = Field(
        default=None,
        description=(
            "Keywords describing the part (e.g. 'front brake pads'). Supply "
            "part_number or query."
        ),
    )
    year: int | None = Field(
        default=None,
        description=(
            "Optional vehicle model year (1900-2100); appended to search "
            "keywords and used for the RockAuto catalog link when make and "
            "model are also supplied."
        ),
    )
    make: str | None = Field(
        default=None,
        description="Optional vehicle make (e.g. 'Toyota'); appended to search keywords.",
    )
    model: str | None = Field(
        default=None,
        description="Optional vehicle model (e.g. 'Camry'); appended to search keywords.",
    )


def _error(exc: PartsError) -> ToolError:
    details: dict[str, object] = {"reason": exc.reason}
    for key, value in exc.details.items():
        details.setdefault(key, value)
    return ToolError(str(exc), details)


def _guard(name: str, call: object) -> object:
    try:
        return call()  # type: ignore[operator]
    except PartsError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Auto Parts Desk {name} failed ({type(exc).__name__}).",
            {"reason": "error"},
        )


def status(services: Services) -> object:
    def call() -> object:
        return PartsDesk(services).status()

    return _guard("status", call)


def search(services: Services, args: SearchParams) -> object:
    def call() -> object:
        return PartsDesk(services).search(
            args.query,
            market=args.market,
            limit=args.limit,
            min_price=args.min_price,
            max_price=args.max_price,
        )

    return _guard("search", call)


def links(services: Services, args: LinksParams) -> object:
    def call() -> object:
        return PartsDesk(services).links(
            part_number=args.part_number,
            query=args.query,
            year=args.year,
            make=args.make,
            model=args.model,
        )

    return _guard("links", call)
