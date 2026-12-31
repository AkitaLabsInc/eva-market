"""Cooklang recipes for Eva: the user's .cook recipes and .menu meal plans, offline.

Configure ``plugins.entries.cooklang-recipes.settings.collections`` with the folders that hold the
recipes (each folder is a collection; its subfolders are read too). The plugin declares three fixed
tools, ``cook_search``, ``cook_recipe`` and ``cook_shopping_list``, offered to the model only while
at least one folder is configured and allowed by Eva's read policy. Recipes are parsed by the
Cooklang specification with the standard library and never written; nothing goes over the network.
"""

from __future__ import annotations

import logging
import os
from typing import Any

from hermes_sdk import Plugin, Services, ToolCall, ToolError

from . import collection, schemas, views
from .cooklang import CooklangError

logger = logging.getLogger(__name__)

plugin = Plugin()

TOOLSET = "cooklang_recipes"
_MAX_TEXT = 500


# ── settings, read policy and error handling ────────────────────────────────────


def _configured_paths(services: Services) -> list:
    """Read and validate the configured collections, failing closed on policy refusal."""
    try:
        configured = services.settings.get("collections", [])
    except Exception as exc:
        raise collection.SettingsError(f"cannot read settings.collections: {exc}") from None
    paths = collection.configured_paths(configured)
    if not paths:
        raise collection.SettingsError(
            "no recipe collections are configured (plugins.entries.cooklang-recipes.settings.collections)")
    policy = getattr(services, "policy", None)
    check_read = getattr(policy, "check_read", None)
    if not callable(check_read):
        raise collection.SettingsError("this profile cannot check read access to recipe collections")
    for path in paths:
        absolute = os.path.abspath(path)
        try:
            refusal = check_read(absolute)
        except Exception as exc:
            raise collection.SettingsError(f"cannot check read access to {path}: {exc}") from None
        if refusal:
            raise collection.SettingsError(f"{path}: {refusal}")
    return paths


def _open_library(services: Services):
    return collection.Library(_configured_paths(services))


def _run(name: str, work) -> Any:
    try:
        return work()
    except (collection.SettingsError, collection.LookupFailed, CooklangError) as exc:
        return ToolError(str(exc))
    except Exception as exc:
        logger.warning("%s failed: %s", name, exc)
        return ToolError(f"{name} failed: {exc}")


# ── argument checks (kept from the legacy handlers so messages stay the same) ──


def _string(args: dict, key: str):
    """(value, error): absent is None; present must be a non-empty string."""
    value = args.get(key)
    if value is None:
        return None, None
    if not isinstance(value, str) or not value.strip():
        return None, f"{key} must be a non-empty string"
    if len(value) > _MAX_TEXT:
        return None, f"{key} must be at most {_MAX_TEXT} characters"
    return value.strip(), None


def _strings(args: dict, key: str, most: int):
    value = args.get(key)
    if value is None:
        return None, None
    if not isinstance(value, list) or len(value) > most or not all(
            isinstance(v, str) and v.strip() and len(v) <= _MAX_TEXT for v in value):
        return None, f"{key} must be a list of at most {most} non-empty strings"
    return [v.strip() for v in value], None


def _integer(args: dict, key: str, default, low: int, high: int):
    value = args.get(key, default)
    if value is None and default is None:
        return None, None
    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
        return None, f"{key} must be an integer from {low} to {high}"
    return value, None


def _boolean(args: dict, key: str, default: bool):
    value = args.get(key, default)
    if not isinstance(value, bool):
        return None, f"{key} must be true or false"
    return value, None


def _scaling(args: dict, where: str = ""):
    """(servings, scale, error)"""
    found = {}
    for key, high in (("servings", 10000), ("scale", 1000)):
        value = args.get(key)
        if value is None:
            continue
        if not isinstance(value, (int, float)) or isinstance(value, bool) or not 0 < value <= high \
                or value != value:
            return None, None, f"{where}{key} must be a number above 0 and at most {high}"
        found[key] = value
    if len(found) == 2:
        return None, None, f"{where}give servings or scale, not both"
    return found.get("servings"), found.get("scale"), None


# ── tool handlers ───────────────────────────────────────────────────────────────


def _search(services: Services, args: dict) -> object:
    values = {}
    for key in ("collection", "query", "tag", "kind"):
        values[key], problem = _string(args, key)
        if problem:
            return ToolError(problem)
    if values["kind"] not in (None, "recipe", "menu"):
        return ToolError("kind must be recipe or menu")
    ingredients, problem = _strings(args, "ingredients", 30)
    if problem:
        return ToolError(problem)
    have, problem = _strings(args, "have", 200)
    if problem:
        return ToolError(problem)
    use_pantry, problem = _boolean(args, "use_pantry", False)
    if problem:
        return ToolError(problem)
    max_missing, problem = _integer(args, "max_missing", None, 0, 100)
    if problem:
        return ToolError(problem)
    if max_missing is not None and not (have or use_pantry):
        return ToolError("max_missing goes with have or use_pantry")
    limit, problem = _integer(args, "limit", 20, 1, collection.MAX_LIMIT)
    if problem:
        return ToolError(problem)
    offset, problem = _integer(args, "offset", 0, 0, 10**9)
    if problem:
        return ToolError(problem)
    return _run("cook_search", lambda: views.search(
        _open_library(services), values["collection"], values["query"], ingredients, values["tag"],
        values["kind"], have, use_pantry, max_missing, limit, offset))


def _recipe(services: Services, args: dict) -> object:
    ref, problem = _string(args, "recipe")
    if problem:
        return ToolError(problem)
    if ref is None:
        return ToolError("recipe is required")
    name, problem = _string(args, "collection")
    if problem:
        return ToolError(problem)
    servings, scale, problem = _scaling(args)
    if problem:
        return ToolError(problem)
    return _run("cook_recipe", lambda: views.recipe_view(_open_library(services), ref, name, servings, scale))


def _shopping(services: Services, args: dict) -> object:
    items = args.get("recipes")
    if not isinstance(items, list) or not 1 <= len(items) <= 50:
        return ToolError("recipes must be a list of 1 to 50 recipes")
    requests = []
    for k, item in enumerate(items, 1):
        if isinstance(item, str):
            item = {"recipe": item}
        if not isinstance(item, dict):
            return ToolError(f"recipes item {k} must be an object with recipe")
        ref, problem = _string(item, "recipe")
        if problem or ref is None:
            return ToolError(f"recipes item {k}: " + (problem or "recipe is required"))
        servings, scale, problem = _scaling(item, f"recipes item {k}: ")
        if problem:
            return ToolError(problem)
        requests.append({"recipe": ref, "servings": servings, "scale": scale})
    name, problem = _string(args, "collection")
    if problem:
        return ToolError(problem)
    include_optional, problem = _boolean(args, "include_optional", False)
    if problem:
        return ToolError(problem)
    use_pantry, problem = _boolean(args, "use_pantry", True)
    if problem:
        return ToolError(problem)
    return _run("cook_shopping_list", lambda: views.shopping_list(
        _open_library(services), requests, name, include_optional, use_pantry))


def _available(services: Services) -> bool:
    try:
        return bool(_configured_paths(services))
    except Exception:
        return False


# ── tools (toolset name kept: `cooklang_recipes`) ──────────────────────────────


@plugin.tool(
    toolset=TOOLSET,
    available=_available,
    emoji="🔎",
    summary="Search Cooklang recipes; what can I cook",
)
def cook_search(ctx: ToolCall, args: schemas.SearchParams) -> object:
    """Search the user's Cooklang recipe collections (.cook recipes and .menu meal plans). Lists
    recipes with id, title, tags, servings and times; query words must all appear in the title,
    path, tags, course, cuisine, description or ingredients (case ignored). With have and/or
    use_pantry it answers "what can I cook?": each recipe's required ingredients (recipe
    references expanded) are checked against the given ingredients and the collection's
    pantry.conf, and recipes are sorted by what is missing. Optional ingredients don't count as
    missing, and a range like 2-3 cloves needs the upper end. Also lists the collections.
    Read-only; works offline."""
    return _search(ctx.services, args.model_dump())


@plugin.tool(
    toolset=TOOLSET,
    available=_available,
    emoji="📖",
    summary="Read a Cooklang recipe, scaled",
)
def cook_recipe(ctx: ToolCall, args: schemas.RecipeParams) -> object:
    """Read one Cooklang recipe or menu, optionally scaled: metadata, the ingredient list added up
    (same ingredient and unit summed, ranges end to end; optional ones marked, amounts locked with
    = not scaled), cookware, and the sections with numbered steps written out with their amounts,
    timers and notes (with links; links to other recipes give their id). Recipe references give
    the referenced recipe's id. Timers and cookware are never scaled."""
    return _recipe(ctx.services, args.model_dump())


@plugin.tool(
    toolset=TOOLSET,
    available=_available,
    emoji="🛒",
    summary="Shopping list for Cooklang recipes",
)
def cook_shopping_list(ctx: ToolCall, args: schemas.ShoppingListParams) -> object:
    """A shopping list for one or more recipes or menus, each optionally scaled: ingredients added
    up across them (referenced recipes such as @./sauces/Pesto{2} and menus expanded and scaled by
    the Cooklang rules), grouped by the collection's aisle.conf in its order, with what the
    pantry.conf holds. Optional ingredients are left off and listed separately unless
    include_optional is true. Read-only: nothing is written."""
    return _shopping(ctx.services, args.model_dump())


__all__ = ["plugin"]
