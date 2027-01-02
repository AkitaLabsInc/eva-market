"""CLI for ``eva recipe status|search|detail|random``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import RecipeError, RecipeStore

ROOT_HELP = (
    "Usage: eva recipe status [--json]\n"
    "       eva recipe search [QUERY] [--ingredient INGREDIENT] [--kind meal|cocktail|all] [--json]\n"
    "       eva recipe detail ID --kind meal|cocktail [--json]\n"
    "       eva recipe random [--kind meal|cocktail] [--json]\n"
    "\n"
    "  status    TheMealDB/TheCocktailDB sources, test key, rate-limit notes and timeout (no network)\n"
    "  search    Search recipes by name and/or ingredient\n"
    "  detail    Full recipe by id from TheMealDB (meal) or TheCocktailDB (cocktail)\n"
    "  random    One random recipe (default meal)\n"
    "\n"
    "Public demo APIs with test key '1' — development/educational use, no SLA.\n"
    "Recipes are informational; check allergens and food safety yourself.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _dash(value: Any) -> str:
    return "—" if value in (None, "", []) else str(value)


def _format_detail(result: Mapping[str, Any]) -> str:
    lines = [f"{result.get('name') or '(unnamed)'} [{result.get('kind')} {result.get('id')}]"]
    meta: list[str] = []
    if result.get("category"):
        meta.append(str(result["category"]))
    if result.get("area"):
        meta.append(str(result["area"]))
    if result.get("alcoholic"):
        meta.append(str(result["alcoholic"]))
    if result.get("glass"):
        meta.append(f"glass: {result['glass']}")
    if result.get("tags"):
        meta.append("tags: " + ", ".join(str(t) for t in result["tags"]))
    if meta:
        lines.append("  " + " · ".join(meta))
    ingredients = result.get("ingredients") or []
    if ingredients:
        lines.append("  ingredients:")
        for item in ingredients:
            measure = item.get("measure")
            lines.append(
                f"    - {str(measure) + ' ' if measure else ''}{item.get('name')}"
            )
    else:
        lines.append("  ingredients: —")
    instructions = result.get("instructions") or ""
    if instructions:
        lines.append("  instructions:")
        for line in str(instructions).splitlines():
            lines.append(f"    {line}" if line else "")
        if result.get("instructions_truncated"):
            lines.append("    (truncated at 4000 characters — open source_url for the full text)")
    else:
        lines.append("  instructions: —")
    if result.get("image_url"):
        lines.append(f"  image: {result['image_url']}")
    if result.get("youtube_url"):
        lines.append(f"  video: {result['youtube_url']}")
    lines.append(f"  source: {result.get('source_url')}")
    return "\n".join(lines)


def register(plugin) -> None:
    @plugin.cli_command("recipe", "TheMealDB and TheCocktailDB recipe search and lookup")
    def recipe_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "recipe status",
        "TheMealDB/TheCocktailDB sources, test key, rate-limit notes and timeout",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def recipe_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = RecipeStore(ctx.services).status()
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"Recipe Scout {result['version']} — TheMealDB + TheCocktailDB "
            f"(public test key '{result['test_key']}', timeout {result['timeout_seconds']}s)",
            f"  themealdb:     {result['sources']['themealdb']['base_url']}",
            f"  thecocktaildb: {result['sources']['thecocktaildb']['base_url']}",
            f"  key/limits:    {result['key_note']}",
            f"  rate limits:   {result['rate_limits']}",
            f"  licence:       code MIT · {result['licence']['data']}",
            f"  attribution:   {result['attribution']}",
            "  caveat:        recipes are informational — verify allergens and food safety; "
            "never download media from recipe URLs.",
        ]
        for error in result.get("config_errors") or []:
            lines.append(f"  config error:  {error}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "recipe search",
        "Search recipes by name and/or ingredient",
        arguments=(
            CliArgument("query", "Recipe name search text", optional=True),
            CliArgument("--ingredient", "Ingredient to filter by"),
            CliArgument(
                "--kind",
                "meal, cocktail or all (default all)",
                choices=("meal", "cocktail", "all"),
                default="all",
            ),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def recipe_search_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = RecipeStore(ctx.services).search(
                query=args.get("query"),
                ingredient=args.get("ingredient"),
                kind=args.get("kind") or "all",
            )
        except RecipeError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        if not result["results"]:
            return CliResult(result.get("note") or "No recipes found.")
        label = result.get("query") or result.get("ingredient") or ""
        lines = [
            f"Recipes for {label!r} ({result['kind']}): {result['count']} match(es)"
            + (" — truncated" if result.get("truncated") else "")
        ]
        for row in result["results"]:
            meta = []
            if row.get("category"):
                meta.append(str(row["category"]))
            if row.get("area"):
                meta.append(str(row["area"]))
            if row.get("alcoholic"):
                meta.append(str(row["alcoholic"]))
            if row.get("glass"):
                meta.append(str(row["glass"]))
            if row.get("tags"):
                meta.append("tags: " + ", ".join(str(t) for t in row["tags"]))
            suffix = f" · {' · '.join(meta)}" if meta else ""
            lines.append(f"  [{row['kind']}] {row['id']} — {row['name']}{suffix}")
        if result.get("note"):
            lines.append(f"  note: {result['note']}")
        lines.append(f"  {result['attribution']}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "recipe detail",
        "Look up one full recipe by id",
        arguments=(
            CliArgument("id", "Recipe id from recipe search"),
            CliArgument(
                "--kind",
                "meal (TheMealDB) or cocktail (TheCocktailDB); required",
                choices=("meal", "cocktail"),
            ),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def recipe_detail_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        kind = args.get("kind")
        if not kind:
            return CliResult("✗ --kind meal or cocktail is required.", 1)
        try:
            result = RecipeStore(ctx.services).detail(args.get("id"), kind)
        except RecipeError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_detail(result))

    @plugin.cli_command(
        "recipe random",
        "Fetch one random recipe",
        arguments=(
            CliArgument(
                "--kind",
                "meal or cocktail (default meal)",
                choices=("meal", "cocktail"),
                default="meal",
            ),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def recipe_random_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = RecipeStore(ctx.services).random(args.get("kind") or "meal")
        except RecipeError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_detail(result))
