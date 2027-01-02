"""Recipe Scout for Eva — TheMealDB and TheCocktailDB recipe search and lookup."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import RecipeDetailParams, RecipeRandomParams, RecipeSearchParams

plugin = Plugin()
TOOLSET = "recipe-scout"


@plugin.tool(toolset=TOOLSET, emoji="🧭", summary="Recipe Scout sources, test key and limits")
def recipe_status(ctx: ToolCall) -> object:
    """TheMealDB/TheCocktailDB sources, test key, rate limits and timeout (no network).

    Returns {ok, plugin, version, test_key, key_note, sources, limits, settings,
    timeout_seconds, rate_limits, attribution, licence, caveats, notes, config_errors}.
    Both services are used through their public demo APIs with the shared test key '1'
    in the API path (.../api/json/v1/1/...). The key is for development and educational
    use, has no uptime SLA and no published numeric rate limit; keep request volume low.
    Configured base URLs must be https:// and already include the key segment. No API-key
    header, telemetry, subprocesses or media downloads are used.
    """
    return _tools.status(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="🍽️", summary="Search TheMealDB and TheCocktailDB")
def recipe_search(ctx: ToolCall, args: RecipeSearchParams) -> object:
    """Search meals and/or cocktails by name query and/or ingredient.

    Give `query` (name text), `ingredient`, or both; at least one is required. `kind` is
    `meal`, `cocktail` or `all` (default `all`). Name queries call search.php?s=; ingredient
    filters call filter.php?i= (spaces become underscores as documented by both APIs). When
    both are supplied, name-search records are filtered client-side to those whose ingredient
    list contains that ingredient name (case-insensitive exact match). Returns {ok, kind,
    query?, ingredient?, count, total, truncated, results, note?, attribution}. Each result
    is a summary {kind, id, name, category?, area?, alcoholic?, glass?, tags?, image_url?}.
    Empty matches return ok with count 0 and a note (not an error). Failures return ToolError
    with reason invalid_query, invalid_kind, network, rate_limited, http, bad_upstream_response
    or invalid_config. Search hits can be summaries; call recipe_detail before presenting a
    full recipe. Data is from the public demo APIs (test key '1'); recipes are informational
    and not allergen or food-safety advice.
    """
    return _tools.search(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📖", summary="Look up one meal or cocktail recipe")
def recipe_detail(ctx: ToolCall, args: RecipeDetailParams) -> object:
    """Look up one full recipe by id from TheMealDB (meal) or TheCocktailDB (cocktail).

    `id` is the 1-12 digit id from recipe_search and `kind` is required: `meal` or
    `cocktail`. Returns {kind, id, name, category?, area?|alcoholic?, tags?, glass?,
    instructions, instructions_truncated, ingredients, image_url?, youtube_url?,
    source_url}. `ingredients` pairs strIngredientN with strMeasureN in order, skipping
    blank slots (up to 20 for meals, 15 for cocktails); `measure` is omitted when blank.
    Instructions are capped at 4000 characters with `instructions_truncated: true` and a
    trailing ellipsis when cut. Image and YouTube URLs are validated https links only —
    they are never downloaded. Unknown ids return ToolError reason not_found; bad ids return
    invalid_id; bad kind returns invalid_kind. Recipes are informational; verify allergens
    and food safety against the original provider page.
    """
    return _tools.detail(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🎲", summary="Fetch a random meal or cocktail")
def recipe_random(ctx: ToolCall, args: RecipeRandomParams) -> object:
    """Fetch one random recipe from random.php for a meal or cocktail.

    `kind` is `meal` (default) or `cocktail`. Returns the same normalized detail shape as
    recipe_detail: {kind, id, name, category?, area?|alcoholic?, tags?, glass?, instructions,
    instructions_truncated, ingredients, image_url?, youtube_url?, source_url}. An empty
    upstream result returns ToolError reason not_found. Recipes come from the public demo
    APIs (test key '1'); they are informational and not allergen or food-safety advice.
    """
    return _tools.random(ctx.services, args)


_cli.register(plugin)

__all__ = [
    "TOOLSET",
    "RecipeDetailParams",
    "RecipeRandomParams",
    "RecipeSearchParams",
    "recipe_detail",
    "recipe_random",
    "recipe_search",
    "recipe_status",
    "plugin",
]
