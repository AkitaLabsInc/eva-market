"""Food Facts for Eva — Open Food Facts barcode lookup and product search."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import FoodProductParams, FoodSearchParams

plugin = Plugin()
TOOLSET = "food-facts"


@plugin.tool(toolset=TOOLSET, emoji="🥫", summary="Open Food Facts sources, limits and licence")
def food_status(ctx: ToolCall) -> object:
    """Open Food Facts endpoints, limits, timeout and licence note (no network).

    Returns {ok, plugin, version, keyless, sources, limits, settings, timeout_seconds,
    licence, caveats, notes}. The service is keyless. Data from Open Food Facts is
    crowd-sourced: the database is ODbL 1.0, images are CC BY-SA, and allergen/nutrition
    values are not authoritative for medical decisions — read the package label.
    """
    return _tools.status(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="📦", summary="Look up a packaged food by barcode")
def food_product(ctx: ToolCall, args: FoodProductParams) -> object:
    """Look up one packaged food by barcode on Open Food Facts (keyless).

    `barcode` must be 8-14 digits (EAN-8, UPC-A, EAN-13 or GTIN-14); spaces and hyphens
    are removed before validation. Invalid barcodes return a ToolError with
    `reason: "invalid_barcode"`; barcodes unknown to Open Food Facts return a ToolError
    with `reason: "not_found"`.

    Queries https://world.openfoodfacts.org/api/v2/product/{barcode}.json with a field
    list. Returns {barcode, name, brand, quantity, categories, ingredients_text,
    allergens, traces, nutriscore_grade, nutriscore_score, nova_group,
    nutri_score_data_quality, nutriments_per_100g, labels, countries, serving_size,
    image_url, source_url}. Missing scalar fields are null and missing lists are [].
    `nutri_score_data_quality` is derived from the completeness of the per-100g panel
    ("complete" | "partial" | "missing") unless upstream supplies an explicit value; it
    is not an official Open Food Facts field.

    Data is crowd-sourced (ODbL 1.0; images CC BY-SA). Allergen, trace and nutrition
    fields are not authoritative — the package label is authoritative.
    """
    return _tools.product(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🔍", summary="Search Open Food Facts products")
def food_search(ctx: ToolCall, args: FoodSearchParams) -> object:
    """Search packaged foods on Open Food Facts via Search-a-licious (keyless).

    `query` is the search text; `page` is 1-1000 (default 1); `limit` is 1-20 (omit it
    to use the plugin's default_search_limit setting). Returns {ok, query, page, limit,
    count, page_count, results, attribution}. Each result is {barcode, name, brand,
    quantity, categories, nutriscore_grade, image_url} with missing fields null or [].

    Queries https://search.openfoodfacts.org/search?q=&page_size=&page= (the legacy
    Open Food Facts cgi/search.pl endpoint is deprecated/unreliable). The service's count
    is capped by its result window (observed 10000). Crowd-sourced data (ODbL 1.0;
    images CC BY-SA); allergen data is not authoritative — read the package label.
    """
    return _tools.search(ctx.services, args)


_cli.register(plugin)

__all__ = [
    "TOOLSET",
    "FoodProductParams",
    "FoodSearchParams",
    "food_product",
    "food_search",
    "food_status",
    "plugin",
]
