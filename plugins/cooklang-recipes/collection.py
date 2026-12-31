"""Cooklang recipe collections: finding recipes, scaling, shopping lists and pantry matching.

The rules come from the Cooklang specification and its conventions
(https://github.com/cooklang/spec, README.md and conventions.md):

* Scaling: a recipe is written for its ``servings`` (the leading number counts; 1 when it has
  none). Ingredient quantities scale linearly, a range scales both ends, a quantity locked with
  ``=`` doesn't scale, and timers and cookware never scale.
* Adding up: the same ingredient (and the same optional-ness) adds up per unit, a range adds end
  to end and a plain number adds to both ends; amounts in different units, and text amounts, are
  listed separately. Optional amounts are kept apart from required ones.
* Recipe references (``@./path{...}``): the path is relative to the collection's root (and, failing
  that, to the recipe's own folder). ``{n}`` makes n times the recipe, ``{n%servings}`` scales it to
  n servings, ``{n%unit}`` scales it by its ``yield`` in that unit. An optional reference makes all
  of the referenced recipe's ingredients optional.
* Shopping lists leave optional ingredients off unless asked, and group items by ``aisle.conf``
  (``[category]`` lines, synonyms joined with ``|``).
* Pantry (``pantry.conf``, TOML): a recipe whose only absent ingredients are optional is a full
  match, and a range is compared against its upper end.

Files are only read: nothing is cached between calls, written, or fetched over the network.
"""
from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path

from . import cooklang
from .cooklang import Quantity

MAX_FILES = 20_000
MAX_FILE_BYTES = 1_000_000
MAX_READ_BYTES = 200_000_000
MAX_FOLDER_DEPTH = 32
MAX_REFERENCE_DEPTH = 8
MAX_LIMIT = 100
CONFIG_FOLDERS = ("config", ".cooklang", "")


class SettingsError(Exception):
    pass


class LookupFailed(Exception):
    pass


def configured_paths(value) -> list[Path]:
    if value in (None, "", []):
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        raise SettingsError("collections must be a list of folders")
    return [Path(v.strip()).expanduser() for v in value]


def fold(name: str) -> str:
    return " ".join(name.split()).casefold()


# --- numbers -------------------------------------------------------------------------------------

def to_fraction(value) -> Fraction:
    if isinstance(value, Fraction):
        return value
    if isinstance(value, bool):
        raise ValueError("not a number")
    if isinstance(value, int):
        return Fraction(value)
    if isinstance(value, float):
        return Fraction(repr(value))
    raise ValueError("not a number")


def format_number(value: Fraction) -> str:
    if value.denominator == 1:
        return str(value.numerator)
    if value.denominator in (2, 3, 4, 8):
        whole, rest = divmod(value.numerator, value.denominator)
        return f"{whole} {rest}/{value.denominator}" if whole else f"{rest}/{value.denominator}"
    text = f"{float(value):.3f}".rstrip("0").rstrip(".")
    return text if text not in ("0", "-0") else f"{float(value):.2g}"


def format_value(value) -> str:
    if isinstance(value, tuple):
        return f"{format_number(value[0])}–{format_number(value[1])}"
    if isinstance(value, Fraction):
        return format_number(value)
    return str(value)


def format_amount(value, unit) -> str:
    text = format_value(value)
    return f"{text} {unit}" if unit else text


def json_number(value: Fraction):
    return value.numerator if value.denominator == 1 else round(float(value), 6)


def json_value(value):
    if isinstance(value, tuple):
        return {"start": json_number(value[0]), "end": json_number(value[1])}
    if isinstance(value, Fraction):
        return json_number(value)
    return value


def add_values(left, right):
    if left is None:
        return right
    if isinstance(left, tuple) or isinstance(right, tuple):
        a = left if isinstance(left, tuple) else (left, left)
        b = right if isinstance(right, tuple) else (right, right)
        return (a[0] + b[0], a[1] + b[1])
    return left + right


def upper(value) -> Fraction:
    return value[1] if isinstance(value, tuple) else value


def lower(value) -> Fraction:
    return value[0] if isinstance(value, tuple) else value


def quantity_from_text(text: str) -> Quantity | None:
    """A "quantity%unit" string as pantry.conf, yield and the like write them."""
    text = text.strip()
    if not text:
        return None
    if "%" in text:
        amount, _, unit = text.partition("%")
        unit = unit.strip() or None
    else:
        amount, unit = text, None
    value = cooklang.parse_quantity(amount.strip())
    if isinstance(value, str) and unit is None:
        m = re.fullmatch(r"(\S+)\s+(\S.*)", text)
        if m and not isinstance(cooklang.parse_quantity(m.group(1)), str):
            value, unit = cooklang.parse_quantity(m.group(1)), m.group(2).strip()
    return Quantity(value, unit)


# --- metadata ------------------------------------------------------------------------------------

def meta_get(metadata: dict, *keys):
    """The first of the keys present (case-insensitive), following "a.b" into nested mappings."""
    lowered = {str(k).casefold(): v for k, v in metadata.items()}
    for key in keys:
        if key in lowered:
            return lowered[key]
        head, _, tail = key.partition(".")
        if tail and isinstance(lowered.get(head), dict):
            inner = {str(k).casefold(): v for k, v in lowered[head].items()}
            if tail in inner:
                return inner[tail]
    return None


def base_servings(metadata: dict) -> Fraction | None:
    value = meta_get(metadata, "servings", "serves")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        number = to_fraction(value)
        return number if number > 0 else None
    if isinstance(value, str):
        m = re.match(r"\s*([0-9]+(?:\.[0-9]+)?|[0-9]+\s*/\s*[0-9]+)", value)
        if m:
            number = cooklang.parse_quantity(m.group(1))
            if isinstance(number, Fraction) and number > 0:
                return number
    return None


def yields(metadata: dict) -> list:
    value = meta_get(metadata, "yield")
    if value is None:
        return []
    entries = value if isinstance(value, list) else [value]
    found = []
    for entry in entries:
        if isinstance(entry, (int, float)) and not isinstance(entry, bool):
            found.append((to_fraction(entry), None))
        elif isinstance(entry, str):
            quantity = quantity_from_text(entry)
            if quantity is not None and isinstance(quantity.value, Fraction) and quantity.value > 0:
                found.append((quantity.value, quantity.unit))
    return found


def tags(metadata: dict) -> list:
    value = meta_get(metadata, "tags", "tag")
    if isinstance(value, list):
        return [str(t).strip() for t in value if t is not None and str(t).strip()]
    if isinstance(value, str):
        return [t.strip() for t in value.split(",") if t.strip()]
    return []


def summary_fields(metadata: dict) -> dict:
    out = {}
    for name, keys in (("servings", ("servings", "serves")),
                       ("time", ("time required", "time", "duration", "total time")),
                       ("prep_time", ("prep time", "time.prep")), ("cook_time", ("cook time", "time.cook")),
                       ("course", ("course", "category")), ("cuisine", ("cuisine",)), ("diet", ("diet",)),
                       ("difficulty", ("difficulty",))):
        value = meta_get(metadata, *keys)
        if value is not None and not isinstance(value, dict) and value != "":
            out[name] = value
    return out


# --- discovery -----------------------------------------------------------------------------------

@dataclass
class Entry:
    collection: str
    rel: str  # path inside the collection, "/"-separated, with the extension
    path: Path

    @property
    def kind(self) -> str:
        return "menu" if self.rel.lower().endswith(".menu") else "recipe"

    @property
    def id(self) -> str:
        rel = self.rel[:-5] if self.kind == "recipe" else self.rel
        return f"{self.collection}/{rel}"

    @property
    def stem(self) -> str:
        return self.rel.rsplit("/", 1)[-1].rsplit(".", 1)[0]


@dataclass
class Collection:
    name: str
    root: Path
    entries: list = field(default_factory=list)
    by_rel: dict = field(default_factory=dict)
    by_rel_folded: dict = field(default_factory=dict)
    problems: list = field(default_factory=list)

    def config_file(self, name: str) -> Path | None:
        for folder in CONFIG_FOLDERS:
            candidate = self.root / folder / name if folder else self.root / name
            try:
                if candidate.is_file() and _inside(candidate, self.root):
                    return candidate
            except OSError:
                continue
        return None


def _inside(path: Path, root: Path) -> bool:
    try:
        return path.resolve().is_relative_to(root.resolve())
    except OSError:
        return False


def _scan(collection: Collection):
    root = collection.root
    root_resolved = root.resolve()
    count = 0
    for folder, dirs, files in os.walk(root, followlinks=False):
        here = Path(folder)
        depth = len(here.relative_to(root).parts)
        dirs[:] = sorted(d for d in dirs if not d.startswith(".")) if depth < MAX_FOLDER_DEPTH else []
        for name in sorted(files):
            if name.startswith(".") or not name.lower().endswith((".cook", ".menu")):
                continue
            path = here / name
            if path.is_symlink():
                try:
                    if not path.resolve().is_relative_to(root_resolved) or not path.resolve().is_file():
                        continue
                except OSError:
                    continue
            count += 1
            if count > MAX_FILES:
                collection.problems.append(f"more than {MAX_FILES} recipe files; the rest are left out")
                return
            rel = path.relative_to(root).as_posix()
            entry = Entry(collection.name, rel, path)
            collection.entries.append(entry)
            collection.by_rel[rel] = entry
            collection.by_rel_folded.setdefault(rel.casefold(), []).append(entry)


class Library:
    """The configured collections, read afresh for each tool call."""

    def __init__(self, paths: list[Path]):
        self.collections: dict[str, Collection] = {}
        self.problems: list[str] = []
        self._recipes: dict[str, cooklang.Recipe] = {}
        self._read = 0
        for path in paths:
            if not path.is_dir():
                self.problems.append(f"{path}: {'not a folder' if path.exists() else 'not found'}")
                continue
            name = path.resolve().name or str(path)
            if name in self.collections:
                if self.collections[name].root.resolve() != path.resolve():
                    self.problems.append(f"{path}: another collection is already called {name!r}; skipped")
                continue
            collection = Collection(name, path)
            _scan(collection)
            self.collections[name] = collection
        if not self.collections:
            raise SettingsError("none of the configured recipe collections could be opened: " + "; ".join(self.problems))

    # entries

    def collection(self, name: str | None) -> list[Collection]:
        if name is None:
            return list(self.collections.values())
        if name in self.collections:
            return [self.collections[name]]
        folded = [c for n, c in self.collections.items() if n.casefold() == name.casefold()]
        if folded:
            return folded
        raise LookupFailed(f"no collection called {name!r}; the collections are: " + ", ".join(self.collections))

    def entries(self, collection: str | None = None, kind: str | None = None) -> list[Entry]:
        found = []
        for c in self.collection(collection):
            found.extend(e for e in c.entries if kind in (None, e.kind))
        return found

    def load(self, entry: Entry) -> cooklang.Recipe:
        key = entry.id
        if key in self._recipes:
            return self._recipes[key]
        try:
            size = entry.path.stat().st_size
            if size > MAX_FILE_BYTES:
                raise LookupFailed(f"{entry.id}: the file is larger than {MAX_FILE_BYTES} bytes")
            self._read += size
            if self._read > MAX_READ_BYTES:
                raise LookupFailed(f"read more than {MAX_READ_BYTES} bytes of recipes in one call; narrow it down")
            data = entry.path.read_bytes()[:MAX_FILE_BYTES]
        except OSError as exc:
            raise LookupFailed(f"{entry.id}: could not read the file ({exc.strerror or exc})") from None
        text = data.decode("utf-8", errors="replace")
        recipe = cooklang.parse(text)
        if "�" in text and "�" not in data.decode("utf-8", errors="ignore"):
            recipe.warnings.append("the file is not valid UTF-8; unreadable bytes were replaced")
        self._recipes[key] = recipe
        return recipe

    def title(self, entry: Entry, recipe: cooklang.Recipe | None = None) -> str:
        recipe = recipe or self.load(entry)
        value = meta_get(recipe.metadata, "title", "name")
        return value.strip() if isinstance(value, str) and value.strip() else entry.stem

    def find(self, ref: str, collection: str | None = None) -> Entry:
        """A recipe by id ("collection/path"), path inside its collection, title or file name."""
        text = ref.strip().replace("\\", "/")
        pool = self.entries(collection)

        def unique(matches, what):
            matches = list({e.id: e for e in matches}.values())
            if len(matches) > 1:
                raise LookupFailed(f"{ref!r} matches more than one {what}: " +
                                   ", ".join(e.id for e in matches[:10]) + "; give the recipe id")
            return matches[0] if matches else None

        rel = text[2:] if text.startswith("./") else text
        names = [rel] if rel.lower().endswith((".cook", ".menu")) else [rel + ".cook", rel + ".menu"]
        folded_names = [n.casefold() for n in names]
        steps = (
            ("recipe id", lambda e: text in (e.id, e.id + ".cook")),
            ("recipe id", lambda e: text.casefold() in (e.id.casefold(), e.id.casefold() + ".cook")),
            ("recipe path", lambda e: e.rel in names),
            ("recipe path", lambda e: e.rel.casefold() in folded_names),
            ("recipe title", lambda e: fold(self.title(e)) == fold(text)),
            ("recipe file name", lambda e: fold(e.stem) == fold(text)),
        )
        for what, test in steps:
            found = unique([e for e in pool if test(e)], what)
            if found:
                return found
        raise LookupFailed(f"no recipe {ref!r}" + (f" in {collection!r}" if collection else "") +
                           "; cook_search lists the recipes and their ids")

    def resolve_reference(self, entry: Entry, path_text: str) -> Entry | None:
        """The recipe a "./path" or "../path" reference names: from the collection's root, then
        from the recipe's own folder; never outside the collection."""
        collection = self.collections[entry.collection]
        text = path_text.strip()
        here = entry.rel.rsplit("/", 1)[0] if "/" in entry.rel else ""
        bases = [""] if not here else ["", here]
        for base in bases:
            joined = os.path.normpath(os.path.join(base, text)).replace("\\", "/")
            if joined.startswith("../") or joined == ".." or joined.startswith("/"):
                continue
            names = [joined] if joined.lower().endswith((".cook", ".menu")) else [joined + ".cook", joined + ".menu"]
            for name in names:
                if name in collection.by_rel:
                    return collection.by_rel[name]
            for name in names:
                matches = collection.by_rel_folded.get(name.casefold(), [])
                if len(matches) == 1:
                    return matches[0]
        return None

    # configuration files

    def aisles(self, collection: str) -> "Aisles":
        path = self.collections[collection].config_file("aisle.conf")
        return Aisles.read(path) if path else Aisles()

    def pantry(self, collection: str) -> "Pantry":
        path = self.collections[collection].config_file("pantry.conf")
        return Pantry.read(path) if path else Pantry()


# --- aisle.conf and pantry.conf ------------------------------------------------------------------

@dataclass
class Aisles:
    path: Path | None = None
    categories: list = field(default_factory=list)
    lookup: dict = field(default_factory=dict)  # folded name -> (category, canonical name)
    problems: list = field(default_factory=list)

    @classmethod
    def read(cls, path: Path) -> "Aisles":
        aisles = cls(path)
        try:
            text = path.read_bytes()[:MAX_FILE_BYTES].decode("utf-8", errors="replace")
        except OSError as exc:
            aisles.problems.append(f"aisle.conf could not be read ({exc.strerror or exc})")
            return aisles
        category = None
        for number, line in enumerate(text.splitlines(), 1):
            s = line.strip()
            if not s or s.startswith("#") or s.startswith("--"):
                continue
            m = re.fullmatch(r"\[(.+)\]", s)
            if m:
                category = m.group(1).strip()
                if category not in aisles.categories:
                    aisles.categories.append(category)
                continue
            if category is None:
                aisles.problems.append(f"aisle.conf line {number}: an ingredient before any [category]")
                continue
            names = [n.strip() for n in s.split("|") if n.strip()]
            for name in names:
                aisles.lookup.setdefault(fold(name), (category, names[0]))
        return aisles

    def place(self, name: str):
        return self.lookup.get(fold(name))


@dataclass
class Pantry:
    path: Path | None = None
    items: dict = field(default_factory=dict)  # folded name -> dict
    problems: list = field(default_factory=list)

    @classmethod
    def read(cls, path: Path) -> "Pantry":
        pantry = cls(path)
        try:
            data = tomllib.loads(path.read_bytes()[:MAX_FILE_BYTES].decode("utf-8", errors="replace"))
        except (OSError, tomllib.TOMLDecodeError) as exc:
            pantry.problems.append(f"pantry.conf could not be read: {exc}")
            return pantry
        def is_item(value):
            return isinstance(value, dict) and value and set(value) <= {"quantity", "expire", "bought", "low"}

        for key, value in data.items():
            if isinstance(value, dict) and not is_item(value):
                for name, item in value.items():
                    pantry._add(str(name), item, str(key))
            else:
                pantry._add(str(key), value, None)
        return pantry

    def _add(self, name: str, value, location):
        item = {"name": name, "location": location}
        if isinstance(value, dict):
            for key in ("quantity", "expire", "bought", "low"):
                if key in value and value[key] is not None:
                    item[key] = str(value[key])
        elif value is not None:
            item["quantity"] = str(value)
        quantity = quantity_from_text(item["quantity"]) if item.get("quantity") else None
        item["parsed"] = quantity
        self.items[fold(name)] = item

    def find(self, name: str, aisles: Aisles):
        item = self.items.get(fold(name))
        if item is None:
            place = aisles.place(name)
            if place:
                synonyms = [n for n, p in aisles.lookup.items() if p == place]
                item = next((self.items[n] for n in synonyms if n in self.items), None)
        return item


# --- adding up -----------------------------------------------------------------------------------

@dataclass
class Total:
    name: str
    optional: bool
    numbers: dict = field(default_factory=dict)  # unit (None for none) -> Fraction or (start, end)
    texts: list = field(default_factory=list)  # (text, unit)
    unspecified: bool = False
    spellings: list = field(default_factory=list)
    recipes: list = field(default_factory=list)
    notes: list = field(default_factory=list)

    def add(self, quantity: Quantity | None):
        if quantity is None:
            self.unspecified = True
        elif quantity.numeric:
            unit = quantity.unit or None
            self.numbers[unit] = add_values(self.numbers.get(unit), quantity.value)
        else:
            self.texts.append((quantity.value, quantity.unit or None))

    def amounts(self) -> list:
        out = [format_amount(v, u) for u, v in self.numbers.items()]
        out.extend(format_amount(t, u) for t, u in self.texts)
        return out


class Totals:
    def __init__(self, aisles: Aisles | None = None):
        self.items: dict = {}
        self.aisles = aisles

    def add(self, name: str, optional: bool, quantity: Quantity | None, recipe_id: str | None = None,
            note: str | None = None) -> Total:
        display = name
        if self.aisles is not None:
            place = self.aisles.place(name)
            if place:
                display = place[1]
        key = (fold(display), optional)
        total = self.items.get(key)
        if total is None:
            total = self.items[key] = Total(display, optional)
        total.add(quantity)
        if name not in total.spellings:
            total.spellings.append(name)
        if recipe_id and recipe_id not in total.recipes:
            total.recipes.append(recipe_id)
        if note and note not in total.notes:
            total.notes.append(note)
        return total


# --- scaling -------------------------------------------------------------------------------------

def scale_factor(recipe: cooklang.Recipe, servings=None, scale=None) -> tuple[Fraction, dict]:
    base = base_servings(recipe.metadata)
    info = {"recipe_servings": meta_get(recipe.metadata, "servings", "serves")}
    if servings is not None:
        target = to_fraction(servings)
        factor = target / (base or 1)
        info["servings"] = json_number(target)
        if base is None:
            info["note"] = "the recipe doesn't say how many it serves, so it counts as 1 serving"
    elif scale is not None:
        factor = to_fraction(scale)
        if base is not None:
            info["servings"] = json_number(base * factor)
    else:
        factor = Fraction(1)
        if base is not None:
            info["servings"] = json_number(base)
    info["scale"] = json_number(factor)
    return factor, {k: v for k, v in info.items() if v is not None}


def reference_factor(quantity: Quantity | None, target: cooklang.Recipe):
    """(factor, problem) for a recipe reference's amount, already scaled with its recipe."""
    if quantity is None:
        return Fraction(1), None
    value = quantity.value
    if isinstance(value, str):
        return None, f"the amount {value!r} is not a number"
    if isinstance(value, tuple):
        value = value[1]
        note = "a range; its upper end is used"
    else:
        note = None
    unit = (quantity.unit or "").strip()
    if not unit:
        return value, note
    if unit.casefold() in ("serving", "servings"):
        base = base_servings(target.metadata) or Fraction(1)
        return value / base, note
    for amount, yield_unit in yields(target.metadata):
        if yield_unit and yield_unit.casefold() == unit.casefold():
            return value / amount, note
    return None, f"{format_amount(quantity.value, unit)}: the recipe has no yield in {unit!r}"


class Expansion:
    """Ingredients of recipes with their references expanded, added up."""

    def __init__(self, library: Library, aisles: Aisles | None, include_optional: bool):
        self.library = library
        self.totals = Totals(aisles)
        self.include_optional = include_optional
        self.skipped_optional: dict = {}
        self.warnings: list = []
        self.used: list = []

    def add(self, entry: Entry, factor: Fraction, optional: bool = False, stack: tuple = ()):
        if entry.id in stack:
            self.warnings.append(f"{entry.id}: refers back to itself through {' -> '.join(stack)}; not expanded again")
            return
        if len(stack) >= MAX_REFERENCE_DEPTH:
            self.warnings.append(f"{entry.id}: recipe references go deeper than {MAX_REFERENCE_DEPTH}; not expanded")
            return
        recipe = self.library.load(entry)
        if entry.id not in self.used:
            self.used.append(entry.id)
        for warning in recipe.warnings:
            self.warnings.append(f"{entry.id}: {warning}")
        for ingredient in recipe.ingredients:
            quantity = ingredient.quantity.scaled(factor) if ingredient.quantity else None
            is_optional = optional or ingredient.optional
            if ingredient.reference:
                target = self.library.resolve_reference(entry, ingredient.reference)
                if target is None:
                    self.warnings.append(f"{entry.id}: no recipe {ingredient.reference!r} in the collection; "
                                         "listed as an ingredient")
                    self._ingredient(ingredient.reference.rsplit("/", 1)[-1], is_optional, quantity, entry.id, None)
                    continue
                if is_optional and not self.include_optional:
                    self._skip(target.stem, quantity, entry.id)
                    continue
                sub, problem = reference_factor(quantity, self.library.load(target))
                if problem:
                    self.warnings.append(f"{entry.id} -> {target.id}: {problem}")
                if sub is None:
                    self._ingredient(target.stem, is_optional, quantity, entry.id, None)
                    continue
                self.add(target, sub, is_optional, stack + (entry.id,))
            else:
                self._ingredient(ingredient.name, is_optional, quantity, entry.id, ingredient.note)

    def _skip(self, name, quantity, recipe_id):
        total = self.skipped_optional.setdefault(fold(name), Total(name, True))
        total.add(quantity)
        if recipe_id not in total.recipes:
            total.recipes.append(recipe_id)

    def _ingredient(self, name, optional, quantity, recipe_id, note):
        if optional and not self.include_optional:
            self._skip(name, quantity, recipe_id)
            return
        self.totals.add(name, optional, quantity, recipe_id, note)


# --- pantry coverage -----------------------------------------------------------------------------

def coverage(total: Total, stock: dict | None, have: bool) -> dict:
    """How the pantry (or the "have" list) covers what a recipe needs of one ingredient."""
    if stock is None:
        return {"status": "covered" if have else "missing"}
    parsed = stock.get("parsed")
    if not total.numbers or parsed is None or not parsed.numeric:
        return {"status": "covered", "compared": False}
    stock_unit = (parsed.unit or "").casefold()
    stock_value = upper(parsed.value)
    shortfalls = []
    compared = False
    for unit, need in total.numbers.items():
        if (unit or "").casefold() != stock_unit:
            continue
        compared = True
        if stock_value < upper(need):
            shortfalls.append({"need": format_amount(need, unit), "have": format_amount(parsed.value, parsed.unit),
                               "enough_for_lower_end": isinstance(need, tuple) and stock_value >= lower(need)})
    if shortfalls:
        return {"status": "short", "short": shortfalls}
    return {"status": "covered", "compared": compared}
