"""What the three tools return: recipe search (with pantry matching), one recipe scaled, and a
shopping list."""
from __future__ import annotations

import re
from fractions import Fraction

from . import cooklang
from .collection import (Expansion, Library, LookupFailed, Total, coverage, fold, format_amount, meta_get,
                         scale_factor, summary_fields, tags)

SAFE_SCHEMES = ("http:", "https:", "mailto:")


def _jsonable(value):
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_jsonable(v) for v in value]
    if isinstance(value, float) and value != value:
        return None
    return value


def collections_info(library: Library) -> list:
    out = []
    for c in library.collections.values():
        aisle, pantry = c.config_file("aisle.conf"), c.config_file("pantry.conf")
        info = {"collection": c.name, "path": str(c.root),
                "recipes": sum(1 for e in c.entries if e.kind == "recipe"),
                "menus": sum(1 for e in c.entries if e.kind == "menu"),
                "aisle_conf": aisle.relative_to(c.root).as_posix() if aisle else None,
                "pantry_conf": pantry.relative_to(c.root).as_posix() if pantry else None}
        if c.problems:
            info["problems"] = c.problems
        out.append(info)
    return out


# --- search --------------------------------------------------------------------------------------

def _haystack(library, entry, recipe) -> str:
    parts = [library.title(entry, recipe), entry.rel, " ".join(tags(recipe.metadata))]
    for key in ("course", "category", "cuisine", "diet", "description", "introduction"):
        value = meta_get(recipe.metadata, key)
        if isinstance(value, (str, int, float)):
            parts.append(str(value))
        elif isinstance(value, list):
            parts.extend(str(v) for v in value)
    parts.extend(i.name for i in recipe.ingredients)
    return fold(" ".join(parts))


def search(library: Library, collection, query, ingredients, tag, kind, have, use_pantry, max_missing,
           limit, offset) -> dict:
    words = fold(query).split() if query else []
    wanted = [fold(i) for i in ingredients or []]
    tag_folded = fold(tag) if tag else None
    have_set = {fold(h) for h in have or []}
    matching = use_pantry or bool(have_set)
    results = []
    problems = list(library.problems)
    for entry in library.entries(collection, "recipe" if matching else kind):
        try:
            recipe = library.load(entry)
        except LookupFailed as exc:
            problems.append(str(exc))
            continue
        if words:
            hay = _haystack(library, entry, recipe)
            if not all(w in hay for w in words):
                continue
        if wanted:
            names = [fold(i.name.rsplit("/", 1)[-1]) for i in recipe.ingredients]
            if not all(any(w in n for n in names) for w in wanted):
                continue
        if tag_folded and tag_folded not in [fold(t) for t in tags(recipe.metadata)]:
            continue
        row = {"id": entry.id, "title": library.title(entry, recipe), "kind": entry.kind}
        row.update(_jsonable(summary_fields(recipe.metadata)))
        recipe_tags = tags(recipe.metadata)
        if recipe_tags:
            row["tags"] = recipe_tags
        if matching:
            match = _pantry_match(library, entry, have_set, use_pantry)
            if max_missing is not None and len(match["missing"]) > max_missing:
                continue
            row.update(match)
        results.append(row)
    if matching:
        results.sort(key=lambda r: (len(r["missing"]), len(r["short"]), -r["covered"], fold(r["title"])))
    page = results[offset:offset + limit]
    out = {"collections": collections_info(library), "total": len(results), "offset": offset, "recipes": page}
    if offset + limit < len(results):
        out["next_offset"] = offset + limit
    if problems:
        out["problems"] = problems
    return out


def _pantry_match(library, entry, have_set, use_pantry) -> dict:
    aisles = library.aisles(entry.collection)
    pantry = library.pantry(entry.collection) if use_pantry else None
    expansion = Expansion(library, aisles, include_optional=False)
    expansion.add(entry, Fraction(1))
    missing, short, covered = [], [], 0
    for total in expansion.totals.items.values():
        names = {fold(n) for n in total.spellings} | {fold(total.name)}
        have = bool(names & have_set)
        stock = None
        if pantry is not None:
            for name in [total.name] + total.spellings:
                stock = pantry.find(name, aisles)
                if stock:
                    break
        result = coverage(total, stock, have) if stock is not None else {"status": "covered" if have else "missing"}
        if result["status"] == "missing":
            missing.append(total.name)
        elif result["status"] == "short":
            short.append({"ingredient": total.name, **result["short"][0]})
        else:
            covered += 1
    out = {"missing": missing, "short": short, "covered": covered}
    if expansion.skipped_optional:
        out["optional_not_counted"] = [t.name for t in expansion.skipped_optional.values()]
    if expansion.warnings:
        out["warnings"] = expansion.warnings[:10]
    return out


# --- one recipe ----------------------------------------------------------------------------------

def _amount(quantity):
    return format_amount(quantity.value, quantity.unit) if quantity is not None else None


def _link(library, entry, dest: str, text: str):
    dest = dest.strip()
    if dest.casefold().startswith(SAFE_SCHEMES):
        return {"text": text, "url": dest}
    if dest and not dest.startswith("//") and not re.match(r"[A-Za-z][A-Za-z0-9+.-]*:", dest):
        target = library.resolve_reference(entry, dest)
        if target is not None:
            return {"text": text, "recipe": target.id}
    return None


def _note(library, entry, note: cooklang.Note) -> dict:
    out = {"note": note.text}
    links = []
    run_links = [(run.get("link"), run["value"]) for run in note.runs]
    k = 0
    while k < len(run_links):
        dest, _ = run_links[k]
        if dest is None:
            k += 1
            continue
        text = ""
        while k < len(run_links) and run_links[k][0] == dest:
            text += run_links[k][1]
            k += 1
        link = _link(library, entry, dest, text)
        if link and link not in links:
            links.append(link)
    if links:
        out["links"] = links
    return out


def _step_text(recipe, step, factor) -> str:
    parts = []
    for kind, value in step.items:
        if kind == "text":
            parts.append(value)
        elif kind == "ingredient":
            ingredient = recipe.ingredients[value]
            name = ingredient.name.rsplit("/", 1)[-1] if ingredient.reference else ingredient.name
            quantity = ingredient.quantity.scaled(factor) if ingredient.quantity else None
            detail = [a for a in (_amount(quantity), ingredient.note) if a]
            if ingredient.optional:
                detail.append("optional")
            parts.append(f"{name} ({', '.join(detail)})" if detail else name)
        elif kind == "cookware":
            cookware = recipe.cookware[value]
            detail = [a for a in (_amount(cookware.quantity),) if a]
            if cookware.optional:
                detail.append("optional")
            parts.append(f"{cookware.name} ({', '.join(detail)})" if detail else cookware.name)
        else:
            timer = recipe.timers[value]
            amount = _amount(timer.quantity)
            parts.append(f"{timer.name} ({amount})" if timer.name and amount else timer.name or amount or "")
    return "".join(parts)


def recipe_view(library: Library, ref, collection, servings, scale) -> dict:
    entry = library.find(ref, collection)
    recipe = library.load(entry)
    factor, scaling = scale_factor(recipe, servings, scale)
    ingredients = {}
    for ingredient in recipe.ingredients:
        quantity = ingredient.quantity.scaled(factor) if ingredient.quantity else None
        if ingredient.reference:
            target = library.resolve_reference(entry, ingredient.reference)
            name = ingredient.reference.rsplit("/", 1)[-1]
            key = ("ref", ingredient.reference, ingredient.optional)
        else:
            target, name = None, ingredient.name
            key = (fold(ingredient.name), ingredient.optional)
        row = ingredients.get(key)
        if row is None:
            row = ingredients[key] = {"total": Total(name, ingredient.optional), "fixed": True}
            if ingredient.reference:
                row["recipe"] = target.id if target else None
        row["total"].add(quantity)
        if ingredient.note and ingredient.note not in row["total"].notes:
            row["total"].notes.append(ingredient.note)
        if quantity is None or not ingredient.quantity.fixed or not quantity.numeric:
            row["fixed"] = False
    ingredient_rows = []
    for row in ingredients.values():
        total = row["total"]
        item = {"name": total.name, "amounts": total.amounts()}
        if total.unspecified:
            item["amount_unspecified"] = True
        if total.optional:
            item["optional"] = True
        if total.notes:
            item["notes"] = total.notes
        if row["fixed"] and total.numbers:
            item["fixed"] = True
        if "recipe" in row:
            item["recipe"] = row["recipe"]
            if row["recipe"] is None:
                item["recipe_not_found"] = True
        ingredient_rows.append(item)
    cookware = {}
    for item in recipe.cookware:
        key = (fold(item.name), item.optional)
        total = cookware.setdefault(key, Total(item.name, item.optional))
        total.add(item.quantity)
    cookware_rows = []
    for total in cookware.values():
        row = {"name": total.name}
        amounts = total.amounts()
        if amounts:
            row["amounts"] = amounts
        if total.optional:
            row["optional"] = True
        cookware_rows.append(row)
    sections = []
    for section in recipe.sections:
        content = []
        number = 0
        for block in section.content:
            if isinstance(block, cooklang.Step):
                number += 1
                content.append({"step": number, "text": _step_text(recipe, block, factor)})
            else:
                content.append(_note(library, entry, block))
        sections.append({"name": section.name, "content": content})
    out = {"id": entry.id, "kind": entry.kind, "title": library.title(entry, recipe), "path": str(entry.path),
           "metadata": _jsonable(recipe.metadata), **scaling, "ingredients": ingredient_rows,
           "cookware": cookware_rows, "sections": sections}
    if recipe.warnings:
        out["warnings"] = recipe.warnings
    return out


# --- shopping list -------------------------------------------------------------------------------

def shopping_list(library: Library, requests, collection, include_optional, use_pantry) -> dict:
    entries = []
    for request in requests:
        entry = library.find(request["recipe"], collection)
        factor, scaling = scale_factor(library.load(entry), request.get("servings"), request.get("scale"))
        entries.append((entry, factor, scaling))
    home = library.collection(collection)[0].name if collection else entries[0][0].collection
    aisles = library.aisles(home)
    pantry = library.pantry(home) if use_pantry else None
    expansion = Expansion(library, aisles, include_optional)
    for entry, factor, _ in entries:
        expansion.add(entry, factor)
    groups = {category: [] for category in aisles.categories}
    other = []
    for total in sorted(expansion.totals.items.values(), key=lambda t: (t.optional, fold(t.name))):
        item = {"name": total.name, "amounts": total.amounts()}
        if total.unspecified:
            item["amount_unspecified"] = True
        if total.optional:
            item["optional"] = True
        if [s for s in total.spellings if s != total.name]:
            item["as_written"] = total.spellings
        item["recipes"] = total.recipes
        if pantry is not None:
            stock = next((s for s in (pantry.find(n, aisles) for n in [total.name] + total.spellings) if s), None)
            if stock is not None:
                item["pantry"] = {k: v for k, v in stock.items() if k in ("location", "quantity", "expire", "low") and v}
                item["pantry"].update(coverage(total, stock, True))
        place = aisles.place(total.name)
        (groups[place[0]] if place else other).append(item)
    out = {"recipes": [{"id": e.id, "title": library.title(e), **s} for e, _, s in entries],
           "aisles": [{"aisle": name, "items": items} for name, items in groups.items() if items]}
    if other:
        out["aisles"].append({"aisle": None, "items": other})
    if len(expansion.used) > len(entries):
        out["included_recipes"] = [i for i in expansion.used if i not in {e.id for e, _, _ in entries}]
    if expansion.skipped_optional:
        out["optional_left_off"] = [
            {"name": t.name, "amounts": t.amounts(), "recipes": t.recipes}
            for t in expansion.skipped_optional.values()]
    config = {"aisle_conf": str(aisles.path) if aisles.path else None}
    if pantry is not None:
        config["pantry_conf"] = str(pantry.path) if pantry.path else None
    out["config"] = config
    problems = expansion.warnings + aisles.problems + (pantry.problems if pantry else [])
    if problems:
        out["warnings"] = problems
    return out
