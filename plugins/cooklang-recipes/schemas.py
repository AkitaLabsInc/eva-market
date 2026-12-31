"""Tool inputs the model reads: strict ``ToolParams`` objects with the old field descriptions.

The public argument names and their meaning are unchanged from the legacy JSON schemas. Ranges and
enums that the legacy handler checked itself (``kind``, ``max_missing``, ``limit``, ``offset``,
``servings`` and ``scale``) stay plain types here so the handler can return its original, clearer
error text through ``ToolError``.
"""

from __future__ import annotations

from hermes_sdk import ToolParams
from pydantic import Field

_COLLECTION_DESCRIPTION = (
    "Which recipe collection (a name from cook_search's collections). Needed only to narrow "
    "things down when more than one is configured."
)

_RECIPE_DESCRIPTION = (
    "A recipe or menu: its id from cook_search (\"collection/folder/Name\"), its path in the "
    "collection, its title or its file name."
)

_SERVINGS_DESCRIPTION = (
    "Scale to this many servings (the recipe's servings metadata says what it is written for)."
)

_SCALE_DESCRIPTION = (
    "Scale by this factor instead (2 = double). Give servings or scale, not both."
)


class SearchParams(ToolParams, extra="ignore"):
    """Arguments for cook_search."""

    collection: str | None = Field(default=None, description=_COLLECTION_DESCRIPTION)
    query: str | None = Field(default=None, description="Words to look for.")
    ingredients: list[str] | None = Field(
        default=None,
        description="Keep recipes that use all of these ingredients (part of a name matches).",
    )
    tag: str | None = Field(default=None, description="Keep recipes with this tag.")
    kind: str | None = Field(default=None, description='Only recipes or only menus: "recipe" or "menu".')
    have: list[str] | None = Field(
        default=None,
        description="Ingredients the user has on hand (names), for matching.",
    )
    use_pantry: bool = Field(
        default=False,
        description="Match against the collection's pantry.conf, comparing amounts where the units agree.",
    )
    max_missing: int | None = Field(
        default=None,
        description="When matching: keep recipes missing at most this many ingredients.",
    )
    limit: int = Field(default=20, description="Recipes per call (default 20).")
    offset: int = Field(default=0, description="Skip this many recipes (from next_offset).")


class RecipeParams(ToolParams, extra="ignore"):
    """Arguments for cook_recipe."""

    recipe: str = Field(description=_RECIPE_DESCRIPTION)
    collection: str | None = Field(default=None, description=_COLLECTION_DESCRIPTION)
    servings: float | None = Field(default=None, description=_SERVINGS_DESCRIPTION)
    scale: float | None = Field(default=None, description=_SCALE_DESCRIPTION)


class ShoppingItem(ToolParams, extra="ignore"):
    """One recipe or menu in a cook_shopping_list request."""

    recipe: str = Field(description=_RECIPE_DESCRIPTION)
    servings: float | None = Field(default=None, description=_SERVINGS_DESCRIPTION)
    scale: float | None = Field(default=None, description=_SCALE_DESCRIPTION)


class ShoppingListParams(ToolParams, extra="ignore"):
    """Arguments for cook_shopping_list."""

    recipes: list[ShoppingItem | str] = Field(
        description="The recipes and menus to shop for.",
    )
    collection: str | None = Field(default=None, description=_COLLECTION_DESCRIPTION)
    include_optional: bool = Field(
        default=False,
        description="Put optional ingredients on the list too (default false).",
    )
    use_pantry: bool = Field(
        default=True,
        description="Show what pantry.conf holds of each item (default true).",
    )
