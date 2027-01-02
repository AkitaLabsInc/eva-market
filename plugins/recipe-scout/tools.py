"""Parameter models and handlers for the recipe-scout plugin."""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import RecipeError, RecipeStore


class RecipeSearchParams(ToolParams):
    query: str | None = Field(
        default=None,
        description="Recipe name search text, e.g. 'arrabiata' or 'chicken curry'.",
    )
    ingredient: str | None = Field(
        default=None,
        description="Ingredient filter, e.g. 'chicken breast' or 'vodka'. Give query, ingredient or both.",
    )
    kind: str = Field(
        default="all",
        description="meal, cocktail or all (default all).",
    )


class RecipeDetailParams(ToolParams):
    id: str | int = Field(
        ...,
        description="Recipe id from recipe_search (1-12 digits).",
    )
    kind: str = Field(
        ...,
        description="meal (TheMealDB) or cocktail (TheCocktailDB). Required.",
    )


class RecipeRandomParams(ToolParams):
    kind: str = Field(
        default="meal",
        description="meal or cocktail (default meal).",
    )


def _error(exc: RecipeError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def status(services: Services) -> object:
    try:
        return RecipeStore(services).status()
    except RecipeError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Recipe Scout status failed ({type(exc).__name__}).",
            {"reason": "error"},
        )


def search(services: Services, args: RecipeSearchParams) -> object:
    try:
        return RecipeStore(services).search(
            query=args.query, ingredient=args.ingredient, kind=args.kind
        )
    except RecipeError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Recipe Scout search failed ({type(exc).__name__}).",
            {"reason": "error"},
        )


def detail(services: Services, args: RecipeDetailParams) -> object:
    try:
        return RecipeStore(services).detail(args.id, args.kind)
    except RecipeError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Recipe Scout detail failed ({type(exc).__name__}).",
            {"reason": "error"},
        )


def random(services: Services, args: RecipeRandomParams) -> object:
    try:
        return RecipeStore(services).random(args.kind)
    except RecipeError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Recipe Scout random failed ({type(exc).__name__}).",
            {"reason": "error"},
        )
