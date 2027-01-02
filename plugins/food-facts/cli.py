"""CLI for ``eva food status|product|search``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import FoodError, FoodStore

ROOT_HELP = (
    "Usage: eva food status [--json]\n"
    "       eva food product BARCODE [--json]\n"
    "       eva food search QUERY [--page N] [--limit N] [--json]\n"
    "\n"
    "  status    Open Food Facts endpoints, limits, timeout and licence note (no network)\n"
    "  product   Look up one packaged food by an 8-14 digit barcode\n"
    "  search    Search Open Food Facts products (Search-a-licious, max 20 per page)\n"
    "\n"
    "Keyless. Data is crowd-sourced (ODbL 1.0; images CC BY-SA). Allergen and\n"
    "nutrition data are not authoritative — the package label is authoritative.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _dash(value: Any) -> str:
    return "—" if value in (None, "", []) else str(value)


def _format_nutriments(nutriments: Mapping[str, Any]) -> str:
    parts: list[str] = []
    energy_kj = nutriments.get("energy_kj")
    energy_kcal = nutriments.get("energy_kcal")
    if energy_kj is not None or energy_kcal is not None:
        energy = []
        if energy_kj is not None:
            energy.append(f"{energy_kj} kJ")
        if energy_kcal is not None:
            energy.append(f"{energy_kcal} kcal")
        parts.append(" / ".join(energy))
    for key, label in (
        ("fat_g", "fat"),
        ("saturated_fat_g", "sat fat"),
        ("carbohydrates_g", "carbs"),
        ("sugars_g", "sugars"),
        ("fiber_g", "fiber"),
        ("proteins_g", "protein"),
        ("salt_g", "salt"),
        ("sodium_g", "sodium"),
    ):
        value = nutriments.get(key)
        if value is not None:
            parts.append(f"{label} {value} g")
    return " · ".join(parts) or "—"


def _format_product(product: Mapping[str, Any]) -> str:
    name = product.get("name") or f"Product {product.get('barcode')}"
    lines = [f"{name} — {_dash(product.get('brand'))}"]
    meta = [f"barcode {product.get('barcode')}"]
    if product.get("quantity"):
        meta.append(str(product["quantity"]))
    lines.append("  " + " · ".join(meta))

    grade = product.get("nutriscore_grade")
    score = product.get("nutriscore_score")
    nova = product.get("nova_group")
    score_bits = []
    if grade:
        score_bits.append(f"Nutri-Score {grade.upper()}" + (f" ({score})" if score is not None else ""))
    if nova is not None:
        score_bits.append(f"NOVA {nova}")
    if product.get("nutri_score_data_quality"):
        score_bits.append(f"nutrition data {product['nutri_score_data_quality']}")
    if score_bits:
        lines.append("  " + " · ".join(score_bits))

    if product.get("categories"):
        lines.append("  categories: " + ", ".join(str(c) for c in product["categories"]))
    lines.append("  per 100 g: " + _format_nutriments(product.get("nutriments_per_100g") or {}))
    if product.get("allergens") or product.get("traces"):
        lines.append(
            f"  allergens: {_dash(', '.join(product.get('allergens') or []))}"
            f" · traces: {_dash(', '.join(product.get('traces') or []))}"
        )
    if product.get("ingredients_text"):
        lines.append(f"  ingredients: {product['ingredients_text']}")
    if product.get("labels") or product.get("countries") or product.get("serving_size"):
        lines.append(
            f"  labels: {_dash(', '.join(product.get('labels') or []))}"
            f" · countries: {_dash(', '.join(product.get('countries') or []))}"
            f" · serving: {_dash(product.get('serving_size'))}"
        )
    lines.append(f"  source: {product.get('source_url')}")
    return "\n".join(lines)


def register(plugin) -> None:
    @plugin.cli_command("food", "Open Food Facts barcode lookup and product search")
    def food_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "food status",
        "Open Food Facts endpoints, limits, timeout and licence note",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def food_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = FoodStore(ctx.services).status()
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(
            f"Food Facts (Open Food Facts, keyless) · timeout {result['timeout_seconds']}s · "
            f"page size ≤{result['limits']['search_page_size_max']} · barcode "
            f"{result['limits']['barcode_digits']}\n"
            f"  product: {result['sources']['product']['endpoint']}\n"
            f"  search:  {result['sources']['search']['endpoint']} "
            f"(q, page_size, page)\n"
            f"  licence: data ODbL 1.0 · images CC BY-SA · code MIT — attribute "
            f"Open Food Facts (https://world.openfoodfacts.org)\n"
            f"  caveat:  crowd-sourced; allergens and nutrition are not authoritative "
            f"— read the package label."
        )

    @plugin.cli_command(
        "food product",
        "Look up one packaged food by barcode",
        arguments=(
            CliArgument("barcode", "8-14 digit barcode (EAN/UPC/GTIN)"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def food_product_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = FoodStore(ctx.services).product(args.get("barcode"))
        except FoodError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_product(result))

    @plugin.cli_command(
        "food search",
        "Search Open Food Facts products",
        arguments=(
            CliArgument("query", "Search terms"),
            CliArgument("--page", "Result page (1-1000)", kind=int),
            CliArgument("--limit", "Results per page (1-20)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def food_search_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = FoodStore(ctx.services).search(
                args.get("query"),
                page=args.get("page"),
                limit=args.get("limit"),
            )
        except FoodError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        if not result["results"]:
            return CliResult(
                f"No products found for {result['query']!r} on page {result['page']}."
            )
        lines = [
            f"Search {result['query']!r}: {result['count']} match(es), "
            f"page {result['page']} · {result['limit']} per page"
        ]
        for row in result["results"]:
            title = row.get("name") or "(unnamed)"
            bits = [str(row.get("barcode") or "—"), title]
            if row.get("brand"):
                bits.append(str(row["brand"]))
            if row.get("quantity"):
                bits.append(str(row["quantity"]))
            if row.get("nutriscore_grade"):
                bits.append(f"Nutri-Score {row['nutriscore_grade'].upper()}")
            lines.append("  " + " · ".join(bits))
        lines.append("  Data: Open Food Facts (ODbL 1.0; images CC BY-SA) — "
                     "crowd-sourced; read the package label for allergens.")
        return CliResult("\n".join(lines))
