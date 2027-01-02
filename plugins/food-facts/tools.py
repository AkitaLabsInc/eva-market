"""Parameter models and handlers for the food-facts plugin."""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import FoodError, FoodStore


class FoodProductParams(ToolParams):
    barcode: str = Field(
        ...,
        description=(
            "Product barcode: 8-14 digits (EAN-8, UPC-A, EAN-13 or GTIN-14). "
            "Spaces and hyphens are ignored."
        ),
    )


class FoodSearchParams(ToolParams):
    query: str = Field(
        ...,
        description="Search terms, e.g. 'nutella' or 'organic peanut butter'.",
    )
    page: int = Field(
        default=1,
        ge=1,
        le=1000,
        description="Result page (1-1000, default 1).",
    )
    limit: int | None = Field(
        default=None,
        ge=1,
        le=20,
        description=(
            "Results per page (1-20). Omit to use the plugin's "
            "default_search_limit setting."
        ),
    )


def _error(exc: FoodError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def status(services: Services) -> object:
    try:
        return FoodStore(services).status()
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Food Facts status failed ({type(exc).__name__}).",
            {"reason": "error"},
        )


def product(services: Services, args: FoodProductParams) -> object:
    try:
        return FoodStore(services).product(args.barcode)
    except FoodError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Food Facts product lookup failed ({type(exc).__name__}).",
            {"reason": "error"},
        )


def search(services: Services, args: FoodSearchParams) -> object:
    try:
        return FoodStore(services).search(
            args.query, page=args.page, limit=args.limit
        )
    except FoodError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Food Facts search failed ({type(exc).__name__}).",
            {"reason": "error"},
        )
