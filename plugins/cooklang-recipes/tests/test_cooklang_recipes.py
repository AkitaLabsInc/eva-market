"""Tests for the Cooklang parser and the three Eva SDK tools.

The parser runs the Cooklang specification's own canonical tests (tests/canonical.json, from
github.com/cooklang/spec at 585b139, MIT). The collection tests use a small recipe collection
written here, whose expected answers are worked out by hand from the specification and its
conventions: scaling by servings with locked (=) quantities left alone, ranges scaled and added end
to end, recipe references scaled by {n}, {n%servings} and the referenced recipe's yield, optional
ingredients kept apart, aisle.conf grouping with synonyms, and pantry.conf matching that compares a
range's upper end.

The tools are exercised through the Eva SDK's ``TestHost``/``FakeServices``; no subprocesses and no
network are used. Set ``COOKLANG_RECIPES_REAL`` to recipe collection folders (separated by the OS
path separator) to also run every tool on every recipe of real collections.
"""
import importlib
import json
import os
import socket
import textwrap
from fractions import Fraction
from pathlib import Path

import pytest

from hermes_sdk import ToolError
from hermes_sdk.testing import FakePolicy, FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from conftest import PLUGIN_ID, ROOT, load_plugin

HERE = Path(__file__).resolve().parent


@pytest.fixture(scope="session")
def plugin():
    return load_plugin()


@pytest.fixture(scope="session")
def cooklang(plugin):
    return importlib.import_module(plugin.__name__ + ".cooklang")


@pytest.fixture(scope="session")
def collection(plugin):
    return importlib.import_module(plugin.__name__ + ".collection")


class _Tools:
    """One plugin settings profile exercised through TestHost/FakeServices."""

    def __init__(self, settings, *, policy_factory=None):
        self.settings = dict(settings)
        self.policy_factory = policy_factory

    def _services(self):
        policy = self.policy_factory() if self.policy_factory is not None else None
        return FakeServices(settings=self.settings, policy=policy)

    def raw(self, name, args=None):
        services = self._services()
        with TestHost(load_plugin().plugin, services=services, plugin_id=PLUGIN_ID) as host:
            return host.call_tool(name, args if args is not None else {})

    def call(self, name, args=None):
        value = self.raw(name, args)
        if isinstance(value, ToolError):
            return {"error": value.message}
        return json.loads(json.dumps(value, ensure_ascii=False))

    def available(self, name):
        services = self._services()
        with TestHost(load_plugin().plugin, services=services, plugin_id=PLUGIN_ID) as host:
            return host.is_tool_available(name)


def make_tools(plugin, settings):
    return _Tools(settings)


def call(tools, tool, **args):
    return tools.call(tool, args)


def write(root: Path, files: dict):
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text).lstrip("\n"), encoding="utf-8")


KITCHEN = {
    "config/aisle.conf": """
        [produce]
        basil|fresh basil
        garlic|garlic clove

        [dairy]
        parmesan
        """,
    "config/pantry.conf": """
        garlic = "2%cloves"

        [fridge]
        parmesan = { quantity = "100%g", expire = "2027-01-01" }
        milk = "1%l"
        """,
    "Sauces/Pesto.cook": """
        ---
        title: Basil pesto
        servings: 4
        yield: [200%g]
        tags: [sauce, quick]
        ---
        Blend @fresh basil{2%cups}, @garlic{2-3%cloves}, @parmesan{50%g} and @?pine nuts{30%g}
        with @salt{=1%tsp}.
        """,
    "Sauces/Green.cook": """
        Mix @./Pesto{1} with @yogurt{100%g}.
        """,
    "Pasta.cook": """
        ---
        servings: 2
        tags: [dinner]
        ---
        = Pasta
        Boil @spaghetti{200%g} in #pot{} for ~{10%minutes}.

        = Sauce
        Stir in @./Sauces/Pesto{100%g} and @garlic{1%cloves}(minced).
        Top with @?chilli flakes{1%pinch} and @salt{=1%tsp}.

        > Serve with [the salad](<./Salad.cook>) or see [this](https://example.com/pasta). Bad [x](javascript:alert(1)).
        """,
    "Salad.cook": """
        Toss @lettuce{1} with @olive oil{1-2%tbsp}.
        """,
    "Menu.menu": """
        ---
        servings: 2
        ---
        == Monday (2026-03-09) ==

        @./Pasta{4%servings} \\
        @./Salad{2}
        """,
    "Loop/A.cook": "Make @./Loop/B{}.\n",
    "Loop/B.cook": "Make @./Loop/A{} with @sugar{1%g}.\n",
    "Escape.cook": "Add @../outside{1}.\n",
    "Fancy.cook": "Serve @bread{1} with @?./Sauces/Pesto{}.\n",
}


@pytest.fixture
def kitchen(tmp_path):
    root = tmp_path / "kitchen"
    write(root, KITCHEN)
    return root


@pytest.fixture
def tools(plugin, kitchen):
    return make_tools(plugin, {"collections": [str(kitchen)]})


# --- Registration, schemas, availability and policy ---------------------------------------------

def test_registers_exactly_the_declared_tools(plugin):
    manifest = (ROOT / "plugin.yaml").read_text()
    registered = {tool.name: tool for tool in plugin.plugin.tools}
    assert sorted(registered) == ["cook_recipe", "cook_search", "cook_shopping_list"]
    for name, tool in registered.items():
        assert f"  - {name}" in manifest
        assert tool.toolset == "cooklang_recipes"
    assert plugin.plugin.declarations()["provides_tools"] == [
        "cook_recipe", "cook_search", "cook_shopping_list"]
    for name in registered:
        assert not _Tools({}).available(name)


def test_tool_schemas_keep_the_old_input_names_and_required_fields(plugin):
    tools = {tool.name: tool for tool in plugin.plugin.tools}
    search = tools["cook_search"].schema["parameters"]
    assert set(search["properties"]) == {
        "collection", "query", "ingredients", "tag", "kind", "have", "use_pantry", "max_missing",
        "limit", "offset"}
    assert search["required"] == []
    assert search["properties"]["limit"]["default"] == 20
    assert search["properties"]["use_pantry"]["default"] is False
    recipe = tools["cook_recipe"].schema["parameters"]
    assert set(recipe["properties"]) == {"recipe", "collection", "servings", "scale"}
    assert recipe["required"] == ["recipe"]
    shopping = tools["cook_shopping_list"].schema["parameters"]
    assert set(shopping["properties"]) == {"recipes", "collection", "include_optional", "use_pantry"}
    assert shopping["required"] == ["recipes"]
    assert shopping["properties"]["use_pantry"]["default"] is True
    assert "what can I cook" in tools["cook_search"].description
    assert "never scaled" in tools["cook_recipe"].description
    assert "Read-only" in tools["cook_shopping_list"].description


def test_unconfigured_and_missing_collections(plugin, tmp_path):
    tools = make_tools(plugin, {})
    assert "no recipe collections are configured" in call(tools, "cook_search")["error"]
    tools = make_tools(plugin, {"collections": [str(tmp_path / "nope")]})
    assert tools.available("cook_search") is True
    assert "not found" in call(tools, "cook_search")["error"]
    assert "must be a list of folders" in call(make_tools(plugin, {"collections": [3]}), "cook_search")["error"]


def test_policy_denied_collection_is_refused_and_not_offered(kitchen):
    denied = os.path.abspath(str(kitchen))
    tools = _Tools({"collections": [str(kitchen)]},
                   policy_factory=lambda: FakePolicy(denied_reads={denied}))
    result = call(tools, "cook_search")
    assert "Read denied" in result["error"]
    assert not tools.available("cook_search")


def test_policy_check_receives_absolute_configured_paths(kitchen):
    seen = []

    class RecordingPolicy(FakePolicy):
        def check_read(self, path):
            seen.append(str(path))
            return super().check_read(path)

    services = FakeServices(settings={"collections": [str(kitchen)]}, policy=RecordingPolicy())
    with TestHost(load_plugin().plugin, services=services, plugin_id=PLUGIN_ID) as host:
        result = host.call_tool("cook_search", {})
    assert isinstance(result, dict) and result["total"] == 9
    assert seen and all(Path(path).is_absolute() for path in seen)
    assert os.path.abspath(str(kitchen)) in seen


def test_policy_failure_fails_closed(kitchen):
    class BrokenPolicy(FakePolicy):
        def check_read(self, path):
            raise RuntimeError("policy unavailable")

    tools = _Tools({"collections": [str(kitchen)]}, policy_factory=BrokenPolicy)
    result = call(tools, "cook_search")
    assert "cannot check read access" in result["error"]
    assert not tools.available("cook_search")


# --- The specification's canonical tests ----------------------------------------------------------

CANONICAL = json.loads((HERE / "canonical.json").read_text(encoding="utf-8"))

# The canonical test "testMetadataBreak" expects "hello --- sourced: babooshka ---", which the grammar
# itself rules out: "--" starts a line comment anywhere after the front matter (EBNF.md, "line
# comment"), so "hello ---" is "hello " and the line "---" is a blank line. cooklang-rs reads it the
# same way. The parser follows the grammar.
GRAMMAR_OVER_TEST = {
    "testMetadataBreak": {"steps": [[{"type": "text", "value": "hello  sourced: babooshka"}]], "metadata": {}},
}


def _canonical(cooklang, recipe):
    def amount(q, default_quantity, default_units):
        if q is None:
            return default_quantity, default_units
        value = q.value
        if isinstance(value, tuple):
            value = {"start": value[0], "end": value[1]}
        return value, q.unit if q.unit is not None else default_units

    steps, notes = [], []
    for section in recipe.sections:
        for block in section.content:
            if isinstance(block, cooklang.Note):
                notes.append([{"type": "text", **run} for run in block.runs])
                continue
            items = []
            for kind, value in block.items:
                if kind == "text":
                    items.append({"type": "text", "value": value})
                    continue
                if kind == "ingredient":
                    c = recipe.ingredients[value]
                    q, u = amount(c.quantity, "some", "")
                elif kind == "cookware":
                    c = recipe.cookware[value]
                    q, u = amount(c.quantity, 1, "")
                else:
                    c = recipe.timers[value]
                    q, u = amount(c.quantity, "", "")
                item = {"type": kind, "name": c.name, "quantity": q, "units": u}
                if getattr(c, "optional", False):
                    item["optional"] = True
                items.append(item)
            steps.append(items)
    result = {"steps": steps, "metadata": recipe.metadata}
    if notes:
        result["notes"] = notes
    return result


def _same(got, want):
    if isinstance(want, dict) and isinstance(got, dict):
        return got.keys() == want.keys() and all(_same(got[k], want[k]) for k in want)
    if isinstance(want, list) and isinstance(got, list):
        return len(got) == len(want) and all(_same(g, w) for g, w in zip(got, want))
    if isinstance(got, Fraction):
        return not isinstance(want, (str, bool)) and got == Fraction(str(want))
    return got == want


@pytest.mark.parametrize("name", sorted(CANONICAL["tests"]))
def test_canonical(cooklang, name):
    test = CANONICAL["tests"][name]
    want = json.loads(json.dumps(GRAMMAR_OVER_TEST.get(name, test["result"])))
    for step in want["steps"]:
        for item in step:
            if item["type"] == "cookware" and not item.get("units"):
                item["units"] = ""  # the canonical tests leave out a cookware's (empty) units, or give ""
    got = _canonical(cooklang, cooklang.parse(test["source"]))
    assert _same(got, want), (got, want)


def test_canonical_file_is_the_specifications():
    assert CANONICAL["version"] == 10 and len(CANONICAL["tests"]) == 99
    assert "585b13966189112ddcdceeadb37bfdbf64d6dc6a" in CANONICAL["_source"]


# --- More parsing -------------------------------------------------------------------------------

def _items(cooklang, source):
    recipe = cooklang.parse(source)
    out = []
    for section in recipe.sections:
        for block in section.content:
            if isinstance(block, cooklang.Step):
                row = []
                for kind, value in block.items:
                    if kind == "text":
                        row.append(value)
                    else:
                        component = getattr(recipe, {"ingredient": "ingredients", "cookware": "cookware",
                                                     "timer": "timers"}[kind])[value]
                        row.append((kind, component.name))
                out.append((section.name, row))
            else:
                out.append((section.name, "note: " + block.text))
    return recipe, out


def test_hard_breaks_sections_and_paragraphs(cooklang):
    recipe, items = _items(cooklang, (
        "= Dough\n\n"
        "Lay out @rice paper{1}.\\\nTop with @avocado{1/2}(sliced),\n"
        "@cucumber{1/2}(julienned).\n\n"
        "== Filling ==\n"
        "Combine @cheese{100%g}\n"
        "=\n"
        "= a = b\n"
        "after\n"))
    assert items == [
        ("Dough", ["Lay out ", ("ingredient", "rice paper"), ".\nTop with ", ("ingredient", "avocado"), ", ",
                   ("ingredient", "cucumber"), "."]),
        ("Filling", ["Combine ", ("ingredient", "cheese")]),
        (None, ["= a = b"]),
        (None, ["after"]),
    ]
    assert [s.name for s in recipe.sections] == ["Dough", "Filling", None]
    assert recipe.ingredients[1].note == "sliced"
    assert recipe.ingredients[1].quantity.value == Fraction(1, 2)


def test_escapes_and_comments(cooklang):
    recipe, items = _items(cooklang, (
        "\\@salt and @sea salt\\{x{} a\\--b [- gone\nstill gone -] kept -- dropped\n"
        "\n\\= Tips\n\n\\> Tip\n\n"
        "-- a comment-only line is a blank line\n"
        "one\n-- \ntwo [- unclosed\n"))
    assert items == [
        (None, ["@salt and ", ("ingredient", "sea salt{x"), " a--b  kept"]),
        (None, ["= Tips"]),
        (None, ["> Tip"]),
        (None, ["one"]),
        (None, ["two [- unclosed"]),
    ]


def test_component_names(cooklang):
    recipe, items = _items(cooklang, "Season with @salt and @ground\nblack pepper{} in a #cast\niron pan{}.\n")
    # A multiword name stops at no other component and runs over a line break, read as a space.
    assert items == [(None, ["Season with ", ("ingredient", "salt"), " and ", ("ingredient", "ground black pepper"),
                             " in a ", ("cookware", "cast iron pan"), "."])]


def test_quantities(cooklang):
    recipe = cooklang.parse("@a{=1-2%tsp} @b{2 — 3} @c{1 1/2} @d{1/0} @e{0.5} @f{2%} @g{%g} @h{=}\n")
    q = [i.quantity for i in recipe.ingredients]
    assert (q[0].value, q[0].unit, q[0].fixed) == ((1, 2), "tsp", True)
    assert q[1].value == (2, 3) and q[1].unit is None
    assert q[2].value == Fraction(3, 2)
    assert q[3].value == "1/0"
    assert q[4].value == Fraction(1, 2)
    assert (q[5].value, q[5].unit) == (2, "")
    # "{%g}" and "{=}" hold no quantity, so they are no amount: one-word ingredients with text after.
    assert [i.name for i in recipe.ingredients][6:] == ["g", "h"] and q[6] is None and q[7] is None


def test_legacy_metadata_lines(cooklang):
    recipe, items = _items(cooklang, ">> servings: 4\n>> Just a title line\nstep\n>> source: book\nmore\n")
    assert recipe.metadata == {"servings": "4", "source": "book"}
    assert items == [(None, [">> Just a title line"]), (None, ["step"]), (None, ["more"])]
    recipe = cooklang.parse("---\nsource: front\n---\n>> source: legacy\n>> cuisine: Thai\n")
    assert recipe.metadata == {"source": "front", "cuisine": "Thai"}


def test_front_matter(cooklang):
    recipe = cooklang.parse(textwrap.dedent("""\
        ---
        title: "Uzbek \\"Manti\\""
        servings: 6
        price: 2.5
        vegan: false
        missing: ~
        tags:
          - dumplings  # a comment
          - 'steamed, with '' quote'
        source:
          name: Book
          url: https://example.org/a#b
        nutrition: {fat: 10g, carbs: [1, 2]}
        yield: [500%ml, 350%g]
        description: |
          Line one
            indented

          after a blank
        summary: >
          folded
          text
        long: plain
          continued
        - not a key
        cooking time    :30 mins
        title: twice
        ---
        Mix.
        """))
    assert recipe.metadata == {
        "title": "twice", "servings": 6, "price": 2.5, "vegan": False, "missing": None,
        "tags": ["dumplings", "steamed, with ' quote"],
        "source": {"name": "Book", "url": "https://example.org/a#b"},
        "nutrition": {"fat": "10g", "carbs": [1, 2]}, "yield": ["500%ml", "350%g"],
        "description": "Line one\n  indented\n\nafter a blank\n", "summary": "folded text\n",
        "long": "plain continued", "cooking time": "30 mins"}
    assert type(recipe.metadata["servings"]) is int and type(recipe.metadata["price"]) is float
    assert any("more than once" in w for w in recipe.warnings)
    assert any("line 25 doesn't fit here" in w for w in recipe.warnings)
    # Without a closing fence there is no front matter: "---" is a comment and the rest is steps.
    recipe, items = _items(cooklang, "---\ntitle: x\n")
    assert recipe.metadata == {} and items == [(None, ["title: x"])]


def test_new_lines_and_byte_order_mark(cooklang):
    for nl in ("\r\n", "\r", "\u2028", "\x85"):
        _, items = _items(cooklang, f"\ufeff---{nl}a: 1{nl}---{nl}one{nl}two{nl}{nl}three")
        assert items == [(None, ["one two"]), (None, ["three"])]


def test_note_links_and_formatting(cooklang):
    recipe = cooklang.parse("> **Tip:** see [*the* guide](https://x.org/a_(b) 'title') and ![img](p.jpg)\n"
                            "lazy line \\\n> kept\n")
    runs = recipe.sections[0].content[0].runs
    assert runs == [
        {"value": "Tip:", "strong": True}, {"value": " see "},
        {"value": "the", "emphasis": True, "link": "https://x.org/a_(b)"},
        {"value": " guide", "link": "https://x.org/a_(b)"}, {"value": " and !"},
        {"value": "img", "link": "p.jpg"}, {"value": " lazy line \n> kept"}]


@pytest.mark.parametrize("source, runs", [
    # CommonMark 0.31.2 examples 413 and 411: the "rule of 3" and nested delimiters.
    ("*foo**bar*", [{"value": "foo**bar", "emphasis": True}]),
    ("*foo**bar**baz*", [{"value": "foo", "emphasis": True}, {"value": "bar", "emphasis": True, "strong": True},
                         {"value": "baz", "emphasis": True}]),
    # Example 360-ish: "_" inside a word neither opens nor closes.
    ("foo_bar_", [{"value": "foo_bar_"}]),
    # No links inside links: the inner one wins (example 518).
    ("[a [b](c) d](e)", [{"value": "[a "}, {"value": "b", "link": "c"}, {"value": " d](e)"}]),
    # A destination's parentheses must balance.
    ("[a](b(c )", [{"value": "[a](b(c )"}]),
    # Up to 32 nested parentheses in a destination, as cmark allows; past that it is not a link.
    ("[a](" + "(" * 32 + ")" * 32 + ")", [{"value": "a", "link": "(" * 32 + ")" * 32}]),
    ("[a](" + "(" * 33 + ")" * 33 + ")", [{"value": "[a](" + "(" * 33 + ")" * 33 + ")"}]),
])
def test_note_commonmark_rules(cooklang, source, runs):
    assert cooklang.parse("> " + source + "\n").sections[0].content[0].runs == runs


def test_hostile_input_stays_fast(cooklang):
    # Each of these took quadratic time (or overflowed the stack) in a naive parser. A recipe file
    # may be up to 1 MB; 200 KB keeps the test quick and still fails clearly if a scan repeats.
    import time
    n = 200_000
    cases = {
        "unclosed braces": "@a{" * (n // 3), "unclosed timers": "~{" * (n // 2), "open preparations": "@a(" * (n // 3),
        # A string search per opener is fast in C, so this one needs the full 1 MB to show.
        "unclosed block comments": "[- " * 333_333, "note emphasis": "> " + "*a" * (n // 2),
        "note nested emphasis": "> " + "*a " * (n // 6) + "a* " * (n // 6), "note closers": "> " + "a* " * (n // 3),
        "note link openers": "> " + "[a](" * (n // 4), "note brackets": "> " + "*a" * (n // 4) + "]" * (n // 4),
        "note spent brackets": "> " + "[" * (n // 12) + "[a](b)" * (n // 12),
    }
    for name, source in cases.items():
        start = time.perf_counter()
        cooklang.parse(source)
        assert time.perf_counter() - start < 10, name


# --- Scaling and adding up ----------------------------------------------------------------------

def test_number_formatting(collection):
    f = collection.format_number
    assert [f(Fraction(x)) for x in ("3", "3/2", "1/3", "9/8", "2/15", "1/1000", "1/10000", "5/2")] == [
        "3", "1 1/2", "1/3", "1 1/8", "0.133", "0.001", "0.0001", "2 1/2"]
    assert collection.format_amount((Fraction(1, 2), Fraction(1)), "tsp") == "1/2–1 tsp"


def test_adding_up(plugin, tmp_path):
    write(tmp_path / "c", {"Garlic.cook": "@garlic{2} and @garlic{1-2}, @Garlic{1%clove} and @garlic{a little}.\n"
                                          "@oil{1/3%cup} @oil{1/3%cup} @oil{1/3%cup} @oil @?oil{1%tbsp}\n"})
    view = call(make_tools(plugin, {"collections": [str(tmp_path / "c")]}), "cook_recipe", recipe="Garlic")
    # The specification's example: @garlic{2} and @garlic{1-2} need 3-4 garlic; other units and text apart.
    assert view["ingredients"] == [
        {"name": "garlic", "amounts": ["3\u20134", "1 clove", "a little"]},
        {"name": "oil", "amounts": ["1 cup"], "amount_unspecified": True},
        {"name": "oil", "amounts": ["1 tbsp"], "optional": True}]


def test_recipe_scaled_by_servings(tools):
    pasta = call(tools, "cook_recipe", recipe="Pasta", servings=4)
    assert (pasta["id"], pasta["scale"], pasta["servings"], pasta["recipe_servings"]) == ("kitchen/Pasta", 2, 4, 2)
    assert pasta["ingredients"] == [
        {"name": "spaghetti", "amounts": ["400 g"]},
        {"name": "Pesto", "amounts": ["200 g"], "recipe": "kitchen/Sauces/Pesto"},
        {"name": "garlic", "amounts": ["2 cloves"], "notes": ["minced"]},
        {"name": "chilli flakes", "amounts": ["2 pinch"], "optional": True},
        {"name": "salt", "amounts": ["1 tsp"], "fixed": True},
    ]
    assert pasta["cookware"] == [{"name": "pot"}]
    assert pasta["sections"] == [
        {"name": "Pasta", "content": [{"step": 1, "text": "Boil spaghetti (400 g) in pot for 10 minutes."}]},
        {"name": "Sauce", "content": [
            {"step": 1, "text": "Stir in Pesto (200 g) and garlic (2 cloves, minced). "
                                "Top with chilli flakes (2 pinch, optional) and salt (1 tsp)."},
            {"note": "Serve with the salad or see this. Bad x.",
             "links": [{"text": "the salad", "recipe": "kitchen/Salad"},
                       {"text": "this", "url": "https://example.com/pasta"}]}]},
    ]


def test_recipe_scaled_by_factor_and_unscaled(tools):
    pesto = call(tools, "cook_recipe", recipe="basil PESTO", scale=1.5)
    assert (pesto["title"], pesto["servings"], pesto["scale"]) == ("Basil pesto", 6, 1.5)
    assert [(i["name"], i["amounts"], i.get("optional", False)) for i in pesto["ingredients"]] == [
        ("fresh basil", ["3 cups"], False), ("garlic", ["3–4 1/2 cloves"], False),
        ("parmesan", ["75 g"], False), ("pine nuts", ["45 g"], True), ("salt", ["1 tsp"], False)]
    assert pesto["metadata"]["yield"] == ["200%g"] and pesto["metadata"]["tags"] == ["sauce", "quick"]
    salad = call(tools, "cook_recipe", recipe="kitchen/Salad", servings=3)
    assert salad["scale"] == 3 and "1 serving" in salad["note"]
    assert salad["ingredients"][1] == {"name": "olive oil", "amounts": ["3–6 tbsp"]}
    assert "servings or scale, not both" in call(tools, "cook_recipe", recipe="Salad", servings=2, scale=2)["error"]
    assert "above 0" in call(tools, "cook_recipe", recipe="Salad", scale=0)["error"]


def test_shopping_list(tools):
    result = call(tools, "cook_shopping_list", recipes=[{"recipe": "Pasta", "servings": 4}])
    assert result["recipes"] == [{"id": "kitchen/Pasta", "title": "Pasta", "recipe_servings": 2, "servings": 4,
                                  "scale": 2}]
    assert result["included_recipes"] == ["kitchen/Sauces/Pesto"]
    aisles = {a["aisle"]: a["items"] for a in result["aisles"]}
    assert [a["aisle"] for a in result["aisles"]] == ["produce", "dairy", None]
    basil, garlic = aisles["produce"]
    assert (basil["name"], basil["amounts"], basil["as_written"]) == ("basil", ["2 cups"], ["fresh basil"])
    assert (garlic["name"], garlic["amounts"]) == ("garlic", ["4–5 cloves"])
    assert garlic["recipes"] == ["kitchen/Sauces/Pesto", "kitchen/Pasta"]
    assert garlic["pantry"] == {"quantity": "2%cloves", "status": "short", "short": [
        {"need": "4–5 cloves", "have": "2 cloves", "enough_for_lower_end": False}]}
    assert aisles["dairy"][0]["pantry"] == {"location": "fridge", "quantity": "100%g", "expire": "2027-01-01",
                                            "status": "covered", "compared": True}
    assert [(i["name"], i["amounts"]) for i in aisles[None]] == [("salt", ["2 tsp"]), ("spaghetti", ["400 g"])]
    assert result["optional_left_off"] == [
        {"name": "pine nuts", "amounts": ["30 g"], "recipes": ["kitchen/Sauces/Pesto"]},
        {"name": "chilli flakes", "amounts": ["2 pinch"], "recipes": ["kitchen/Pasta"]}]
    assert "warnings" not in result

    with_optional = call(tools, "cook_shopping_list", recipes=["Pasta"], include_optional=True, use_pantry=False)
    items = [i for a in with_optional["aisles"] for i in a["items"]]
    assert [(i["name"], i["amounts"], i.get("optional", False)) for i in items] == [
        ("basil", ["1 cups"], False), ("garlic", ["2–2 1/2 cloves"], False), ("parmesan", ["25 g"], False),
        ("salt", ["2 tsp"], False), ("spaghetti", ["200 g"], False),
        ("chilli flakes", ["1 pinch"], True), ("pine nuts", ["15 g"], True)]
    assert "optional_left_off" not in with_optional and "pantry" not in items[1]


def test_menu_and_reference_scaling(tools):
    menu = call(tools, "cook_shopping_list", recipes=[{"recipe": "Menu", "servings": 4}], use_pantry=False)
    items = {i["name"]: i["amounts"] for a in menu["aisles"] for i in a["items"]}
    # Menu x2: Pasta {4%servings} -> 8 servings = x4, its Pesto {100%g} -> 400 g = 2 yields; Salad {2} -> x4.
    assert items == {"basil": ["4 cups"], "garlic": ["8–10 cloves"], "parmesan": ["100 g"],
                     "lettuce": ["4"], "olive oil": ["4–8 tbsp"], "salt": ["2 tsp"], "spaghetti": ["800 g"]}
    assert menu["included_recipes"] == ["kitchen/Pasta", "kitchen/Sauces/Pesto", "kitchen/Salad"]
    green = call(tools, "cook_shopping_list", recipes=["Sauces/Green"], use_pantry=False)
    # "./Pesto" is not at the collection's root, so it is read from the recipe's own folder.
    assert green["included_recipes"] == ["kitchen/Sauces/Pesto"]
    assert {i["name"] for a in green["aisles"] for i in a["items"]} == {"basil", "garlic", "parmesan", "salt", "yogurt"}


def test_optional_reference(tools):
    plain = call(tools, "cook_shopping_list", recipes=["Fancy"], use_pantry=False)
    assert [i["name"] for a in plain["aisles"] for i in a["items"]] == ["bread"]
    assert [i["name"] for i in plain["optional_left_off"]] == ["Pesto"]
    # An optional reference makes every ingredient of the referenced recipe optional.
    everything = call(tools, "cook_shopping_list", recipes=["Fancy"], include_optional=True, use_pantry=False)
    assert [(i["name"], i.get("optional", False)) for a in everything["aisles"] for i in a["items"]] == [
        ("basil", True), ("garlic", True), ("parmesan", True), ("bread", False), ("pine nuts", True), ("salt", True)]


def test_reference_cycles_and_paths_outside_the_collection(tools, kitchen):
    (kitchen.parent / "outside.cook").write_text("@gold{1%kg}\n")
    loop = call(tools, "cook_shopping_list", recipes=["Loop/A"])
    assert [i["name"] for a in loop["aisles"] for i in a["items"]] == ["sugar"]
    assert any("refers back to itself" in w for w in loop["warnings"])
    escape = call(tools, "cook_shopping_list", recipes=["Escape"])
    assert [(i["name"], i["amounts"]) for a in escape["aisles"] for i in a["items"]] == [("outside", ["1"])]
    assert any("no recipe '../outside'" in w for w in escape["warnings"])


def test_yield_unit_mismatch_and_text_reference(plugin, tmp_path):
    write(tmp_path / "c", {
        "Stock.cook": "---\nyield: 1%l\n---\n@bones{1%kg}\n",
        "Soup.cook": "@./Stock{500%ml} @./Stock{a splash} @./Stock{1/2%l}\n"})
    result = call(make_tools(plugin, {"collections": [str(tmp_path / "c")]}), "cook_shopping_list", recipes=["Soup"])
    items = [(i["name"], i["amounts"]) for a in result["aisles"] for i in a["items"]]
    assert items == [("bones", ["1/2 kg"]), ("Stock", ["500 ml", "a splash"])]
    assert any("no yield in 'ml'" in w for w in result["warnings"])
    assert any("'a splash' is not a number" in w for w in result["warnings"])


# --- Search and pantry matching -----------------------------------------------------------------

def test_search(tools):
    listing = call(tools, "cook_search")
    assert listing["collections"] == [{"collection": "kitchen", "path": listing["collections"][0]["path"],
                                       "recipes": 8, "menus": 1, "aisle_conf": "config/aisle.conf",
                                       "pantry_conf": "config/pantry.conf"}]
    assert listing["total"] == 9
    ids = lambda r: [x["id"] for x in r["recipes"]]
    # Fancy, Green and Pasta use @./...Pesto; Pesto is it.
    assert ids(call(tools, "cook_search", query="pesto")) == ["kitchen/Fancy", "kitchen/Pasta",
                                                              "kitchen/Sauces/Green", "kitchen/Sauces/Pesto"]
    assert ids(call(tools, "cook_search", tag="QUICK")) == ["kitchen/Sauces/Pesto"]
    assert ids(call(tools, "cook_search", ingredients=["garl"])) == ["kitchen/Pasta", "kitchen/Sauces/Pesto"]
    assert ids(call(tools, "cook_search", kind="menu")) == ["kitchen/Menu.menu"]
    page = call(tools, "cook_search", limit=2, offset=2)
    assert len(page["recipes"]) == 2 and page["next_offset"] == 4
    pesto = call(tools, "cook_search", query="basil")["recipes"][0]
    assert pesto == {"id": "kitchen/Sauces/Pesto", "title": "Basil pesto", "kind": "recipe", "servings": 4,
                     "tags": ["sauce", "quick"]}


def test_what_can_i_cook(tools):
    result = call(tools, "cook_search", have=["Spaghetti", "basil", "salt"], use_pantry=True)
    rows = [(r["id"], r["missing"], [s["ingredient"] for s in r["short"]], r["covered"]) for r in result["recipes"]]
    assert rows == [
        ("kitchen/Pasta", [], ["garlic"], 4),
        ("kitchen/Sauces/Pesto", [], ["garlic"], 3),
        ("kitchen/Loop/A", ["sugar"], [], 0),
        ("kitchen/Loop/B", ["sugar"], [], 0),
        ("kitchen/Escape", ["outside"], [], 0),
        ("kitchen/Fancy", ["bread"], [], 0),
        ("kitchen/Sauces/Green", ["yogurt"], ["garlic"], 3),
        ("kitchen/Salad", ["lettuce", "olive oil"], [], 0),
    ]
    pasta = result["recipes"][0]
    # Pasta for 2 needs 1 clove of its own and its Pesto (100 g = half a batch) 1-1 1/2: 2-2 1/2 cloves.
    assert pasta["short"] == [{"ingredient": "garlic", "need": "2–2 1/2 cloves", "have": "2 cloves",
                               "enough_for_lower_end": True}]
    assert pasta["optional_not_counted"] == ["pine nuts", "chilli flakes"]
    best = call(tools, "cook_search", have=["spaghetti", "basil", "salt"], use_pantry=True, max_missing=0)
    assert [r["id"] for r in best["recipes"]] == ["kitchen/Pasta", "kitchen/Sauces/Pesto"]
    only_have = call(tools, "cook_search", have=["lettuce", "olive oil"])
    assert only_have["recipes"][0]["id"] == "kitchen/Salad" and only_have["recipes"][0]["missing"] == []
    assert "goes with have" in call(tools, "cook_search", max_missing=1)["error"]


# --- Finding recipes ----------------------------------------------------------------------------

def test_finding_recipes_across_collections(plugin, kitchen, tmp_path):
    write(tmp_path / "garden", {"Salad.cook": "@tomato{2}\n", "Herbs/Mint tea.cook": "@mint{1%bunch}\n"})
    tools = make_tools(plugin, {"collections": [str(kitchen), str(tmp_path / "garden")]})
    for ref in ("kitchen/Sauces/Pesto", "Sauces/Pesto", "./Sauces/Pesto.cook", "sauces/pesto", "Basil Pesto",
                "pesto"):
        assert call(tools, "cook_recipe", recipe=ref)["id"] == "kitchen/Sauces/Pesto", ref
    assert call(tools, "cook_recipe", recipe="mint tea")["id"] == "garden/Herbs/Mint tea"
    ambiguous = call(tools, "cook_recipe", recipe="Salad")["error"]
    assert "more than one" in ambiguous and "garden/Salad" in ambiguous and "kitchen/Salad" in ambiguous
    assert call(tools, "cook_recipe", recipe="Salad", collection="garden")["id"] == "garden/Salad"
    assert "no recipe 'Lasagne'" in call(tools, "cook_recipe", recipe="Lasagne")["error"]
    assert "no collection called" in call(tools, "cook_search", collection="attic")["error"]
    assert call(tools, "cook_search")["total"] == 11


def test_hidden_files_symlinks_and_size_limit(plugin, kitchen, tmp_path, collection):
    write(tmp_path / "elsewhere", {"Secret.cook": "@gold{1}\n"})
    (kitchen / ".hidden").mkdir()
    (kitchen / ".hidden" / "X.cook").write_text("@x\n")
    (kitchen / ".Draft.cook").write_text("@x\n")
    (kitchen / "linked").symlink_to(tmp_path / "elsewhere", target_is_directory=True)
    (kitchen / "Secret.cook").symlink_to(tmp_path / "elsewhere" / "Secret.cook")
    (kitchen / "Inside.cook").symlink_to(kitchen / "Salad.cook")
    (kitchen / "Huge.cook").write_text("x" * (collection.MAX_FILE_BYTES + 1))
    tools = make_tools(plugin, {"collections": [str(kitchen)]})
    ids = [r["id"] for r in call(tools, "cook_search", limit=100)["recipes"]]
    assert "kitchen/Inside" in ids and not any("Secret" in i or "X" == i[-1] or "Draft" in i for i in ids)
    search = call(tools, "cook_search", limit=100)
    assert any("larger than" in p for p in search["problems"])
    assert "larger than" in call(tools, "cook_recipe", recipe="Huge")["error"]


def test_missing_required_arguments_are_refused_by_schema(tools):
    with pytest.raises(ArgumentError):
        tools.raw("cook_recipe", {})
    with pytest.raises(ArgumentError):
        tools.raw("cook_shopping_list", {})
    with pytest.raises(ArgumentError):
        tools.raw("cook_shopping_list", {"recipes": [{"scale": 2}]})


def test_wrong_types_are_refused_by_schema(tools):
    with pytest.raises(ArgumentError):
        tools.raw("cook_search", {"have": "eggs"})
    with pytest.raises(ArgumentError):
        tools.raw("cook_search", {"limit": "20"})
    with pytest.raises(ArgumentError):
        tools.raw("cook_recipe", {"recipe": "Pasta", "servings": "4"})


def test_tool_errors_are_returned_as_tool_error(tools):
    value = tools.raw("cook_search", {"kind": "drink"})
    assert isinstance(value, ToolError)
    assert "kind must be recipe or menu" in value.message
    ok = tools.raw("cook_search", {})
    assert isinstance(ok, dict) and ok["total"] == 9


def test_bad_arguments(tools):
    assert "1 to 50" in call(tools, "cook_shopping_list", recipes=[])["error"]
    assert "item 1" in call(tools, "cook_shopping_list", recipes=[{"recipe": "Pasta", "scale": -1}])["error"]
    assert "kind must be" in call(tools, "cook_search", kind="drink")["error"]
    assert "limit must be" in call(tools, "cook_search", limit=1000)["error"]
    assert "must be a non-empty string" in call(tools, "cook_search", query="   ")["error"]


def test_no_network_and_no_writes(plugin, kitchen, monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("the plugin opened a network connection")

    monkeypatch.setattr(socket, "socket", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)

    def snapshot():
        return sorted((str(p.relative_to(kitchen)), p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else b"")
                      for p in kitchen.rglob("*"))

    before = snapshot()
    tools = make_tools(plugin, {"collections": [str(kitchen)]})
    results = [call(tools, "cook_search", have=["salt"], use_pantry=True),
               call(tools, "cook_recipe", recipe="Pasta", servings=3),
               call(tools, "cook_shopping_list", recipes=["Menu", "Salad"], include_optional=True)]
    assert not any("error" in r for r in results)
    assert snapshot() == before


# --- Real collections (opt-in) ------------------------------------------------------------------

@pytest.mark.skipif(not os.environ.get("COOKLANG_RECIPES_REAL"), reason="set COOKLANG_RECIPES_REAL to recipe folders")
def test_real_collections(plugin):
    paths = [p for p in os.environ["COOKLANG_RECIPES_REAL"].split(os.pathsep) if p]
    tools = make_tools(plugin, {"collections": paths})
    listing = call(tools, "cook_search", limit=100)
    assert listing["total"] > 0, listing
    offset, ids = 0, []
    while True:
        page = call(tools, "cook_search", limit=100, offset=offset)
        ids.extend(r["id"] for r in page["recipes"])
        if "next_offset" not in page:
            break
        offset = page["next_offset"]
    for recipe_id in ids:
        for args in ({}, {"scale": 2}):
            payload = call(tools, "cook_recipe", recipe=recipe_id, **args)
            assert "error" not in payload, (recipe_id, payload)
        payload = call(tools, "cook_shopping_list", recipes=[recipe_id])
        assert "error" not in payload, (recipe_id, payload)
    assert "error" not in call(tools, "cook_search", use_pantry=True, have=["salt", "eggs"])
