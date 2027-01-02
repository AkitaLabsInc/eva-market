"""Parameter models and handlers for the recall-watch plugin."""
from __future__ import annotations

from typing import Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import RecallError, RecallStore


class FdaParams(ToolParams):
    category: Literal["food", "drug"] = Field(
        default="food", description="openFDA enforcement category: food or drug."
    )
    search: str = Field(
        default="",
        description='Optional openFDA search expression, e.g. product_description:"water" or recalling_firm:"Acme". Empty returns recent recalls.',
    )
    limit: int = Field(default=10, description="Maximum recalls to return (clamped to 1-100).")


class VinParams(ToolParams):
    vin: str = Field(description="17-character Vehicle Identification Number (letters I, O and Q are not used).")


class VehicleParams(ToolParams):
    make: str = Field(description="Vehicle make, e.g. Toyota.")
    model: str = Field(description="Vehicle model, e.g. Camry.")
    year: int = Field(description="Model year, e.g. 2020.")
    limit: int = Field(default=20, description="Maximum recalls to return (clamped to 1-100).")


class WatchlistParams(ToolParams):
    action: Literal["list", "add", "remove", "check"] = Field(
        default="list", description="list saved watch items, add one, remove one by id, or check them all for recalls."
    )
    kind: Literal["fda", "vehicle"] | None = Field(
        default=None, description="Watch item kind when adding: fda or vehicle."
    )
    category: Literal["food", "drug"] = Field(
        default="food", description="openFDA category for an fda watch item."
    )
    search: str = Field(default="", description="openFDA search expression for an fda watch item.")
    make: str = Field(default="", description="Vehicle make for a vehicle watch item.")
    model: str = Field(default="", description="Vehicle model for a vehicle watch item.")
    year: int | None = Field(default=None, description="Model year for a vehicle watch item.")
    label: str = Field(default="", description="Optional short label for the watch item.")
    id: int | None = Field(default=None, description="Watch item id when removing.")
    limit: int = Field(default=5, description="Maximum matches per watch item when checking (1-25).")


def _error(exc: RecallError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def status(services: Services) -> object:
    try:
        return RecallStore(services).status()
    except RecallError as exc:
        return _error(exc)


def fda(services: Services, args: FdaParams) -> object:
    try:
        return RecallStore(services).fda(category=args.category, search=args.search, limit=args.limit)
    except RecallError as exc:
        return _error(exc)


def vin(services: Services, args: VinParams) -> object:
    try:
        return RecallStore(services).vin(args.vin)
    except RecallError as exc:
        return _error(exc)


def vehicle(services: Services, args: VehicleParams) -> object:
    try:
        return RecallStore(services).vehicle(
            make=args.make, model=args.model, year=args.year, limit=args.limit
        )
    except RecallError as exc:
        return _error(exc)


def watchlist(services: Services, args: WatchlistParams) -> object:
    try:
        return RecallStore(services).watchlist(
            action=args.action,
            kind=args.kind,
            category=args.category,
            search=args.search,
            make=args.make,
            model=args.model,
            year=args.year,
            label=args.label,
            item_id=args.id,
            limit=args.limit,
        )
    except RecallError as exc:
        return _error(exc)
