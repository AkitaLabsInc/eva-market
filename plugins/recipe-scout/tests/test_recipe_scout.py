"""Recipe Scout: TheMealDB/TheCocktailDB search, detail, random, errors and CLI (offline)."""
from __future__ import annotations

import gzip
import json
import urllib.error
import urllib.parse

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost

from recipe_scout_test_support import ROOT, load_package, submodule

FIXTURES = ROOT / "tests" / "fixtures"

USER_AGENT = "Eva Recipe Scout/0.1 (contact@example.invalid)"

SUMMARY_MEAL_KEYS = {"kind", "id", "name", "category", "area", "tags", "image_url"}
SUMMARY_COCKTAIL_KEYS = {"kind", "id", "name", "category", "alcoholic", "tags", "glass", "image_url"}
DETAIL_COMMON_KEYS = {
    "kind",
    "id",
    "name",
    "category",
    "tags",
    "instructions",
    "instructions_truncated",
    "ingredients",
    "source_url",
}
DETAIL_MEAL_KEYS = DETAIL_COMMON_KEYS | {"area", "image_url", "youtube_url"}
DETAIL_COCKTAIL_KEYS = DETAIL_COMMON_KEYS | {"alcoholic", "glass", "image_url"}


def _fixture(name: str):
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def _services(tmp_path, **settings):
    base = {"request_timeout_seconds": 15}
    base.update(settings)
    return FakeServices(profile_home=tmp_path, settings=base).to_services()


def _host(tmp_path, **settings):
    return TestHost(
        load_package().plugin,
        services=FakeServices(profile_home=tmp_path, settings=settings),
        plugin_id="recipe-scout",
    )


def _fetcher(routes):
    calls = []

    def fetch(url, headers):
        calls.append((url, dict(headers)))
        for marker, value in routes:
            if marker in url:
                if isinstance(value, BaseException):
                    raise value
                return value
        raise AssertionError(f"unexpected URL: {url}")

    return fetch, calls


class _FakeResponse:
    def __init__(self, payload=None, *, raw: bytes | None = None):
        self._body = raw if raw is not None else json.dumps(payload).encode("utf-8")

    def read(self, size=-1):
        return self._body if size is None or size < 0 else self._body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _error_reason(fn):
    with pytest.raises(submodule("store").RecipeError) as info:
        fn()
    return info.value.reason


# -- manifest, status and settings --------------------------------------------


def test_manifest_tools_cli_and_config():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == ["recipe_detail", "recipe_random", "recipe_search", "recipe_status"]
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: recipe-scout" in text
    assert "label: Recipe Scout" in text
    assert "kind: standalone" in text
    assert "version: 0.1.0" in text
    assert "author: Akita Labs" in text
    assert "license: MIT" in text
    assert "manifest_version: 2" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert "provides_hooks: []" in text and "provides_middleware: []" in text
    assert "  themealdb_base_url:" in text
    assert "  thecocktaildb_base_url:" in text
    assert "  request_timeout_seconds:" in text
    assert "www.themealdb.com/api/json/v1/1" in text
    assert "www.thecocktaildb.com/api/json/v1/1" in text
    lowered = " ".join(text.lower().split())
    assert "test key '1'" in lowered
    assert "no published numeric rate limit" in lowered
    assert "urllib" in lowered
    assert "never fetches images, audio or video" in lowered
    assert "telemetry" in lowered

    cli_names = sorted(
        item.name
        for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == [
        "recipe",
        "recipe detail",
        "recipe random",
        "recipe search",
        "recipe status",
    ]
    assert not any(name.startswith("recipe-scout") for name in cli_names)


def test_status_reports_sources_key_limits_and_licence_without_network(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher([])
    services = _services(tmp_path, request_timeout_seconds=7)
    result = store_mod.RecipeStore(services, fetcher=fetch).status()
    assert calls == []

    assert result["ok"] is True
    assert result["plugin"] == "recipe-scout"
    assert result["version"] == "0.1.0"
    assert result["test_key"] == "1"
    assert result["timeout_seconds"] == 7.0
    assert result["settings"] == {
        "themealdb_base_url": "https://www.themealdb.com/api/json/v1/1",
        "thecocktaildb_base_url": "https://www.thecocktaildb.com/api/json/v1/1",
        "request_timeout_seconds": 7.0,
    }
    assert result["sources"]["themealdb"]["base_url"] == (
        "https://www.themealdb.com/api/json/v1/1"
    )
    assert result["sources"]["themealdb"]["endpoints"]["search"] == (
        "https://www.themealdb.com/api/json/v1/1/search.php?s={query}"
    )
    assert result["sources"]["thecocktaildb"]["endpoints"]["filter"] == (
        "https://www.thecocktaildb.com/api/json/v1/1/filter.php?i={ingredient}"
    )
    assert result["limits"]["meal_ingredient_slots"] == 20
    assert result["limits"]["cocktail_ingredient_slots"] == 15
    assert result["limits"]["max_instructions_chars"] == 4000
    assert result["limits"]["max_search_results"] == 200
    assert result["limits"]["response_bytes_max"] == 4 * 1024 * 1024
    assert "test key '1'" in result["key_note"]
    assert "development and educational use" in result["key_note"]
    assert "rate limit" in result["key_note"].lower()
    assert "SLA" in result["key_note"]
    assert "429" in result["rate_limits"] and "rate_limited" in result["rate_limits"]
    assert result["licence"]["code"] == "MIT"
    assert "TheMealDB" in result["attribution"] and "TheCocktailDB" in result["attribution"]
    caveats = " ".join(result["caveats"]).lower()
    for needle in ("informational", "allergen", "food-safety", "alcoholic", "test key '1'"):
        assert needle in caveats
    notes = " ".join(result["notes"])
    assert "2027-01-02" in notes
    assert "no data found" in notes
    assert "https://" in notes
    assert result["config_errors"] == []


def test_timeout_default_clamp_and_invalid_values(tmp_path):
    store_mod = submodule("store")
    fetch, _ = _fetcher([])
    for raw, expected in ((None, 15.0), ("30", 30.0), (999, 120.0), (0, 1.0), ("bogus", 15.0)):
        services = _services(tmp_path, request_timeout_seconds=raw)
        assert store_mod.RecipeStore(services, fetcher=fetch)._timeout() == expected

    # Missing settings mapping falls back to defaults.
    assert store_mod.RecipeStore(object(), fetcher=fetch).status()["timeout_seconds"] == 15.0


def test_custom_base_urls_are_trimmed_and_validated(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(
        [
            ("https://staging.example/api/json/v1/1/search.php", _fixture("meal_search")),
            ("https://cocktail.example/api/json/v1/1/search.php", _fixture("cocktail_search")),
        ]
    )
    services = _services(
        tmp_path,
        themealdb_base_url=" https://staging.example/api/json/v1/1/ ",
        thecocktaildb_base_url="https://cocktail.example/api/json/v1/1",
    )
    store = store_mod.RecipeStore(services, fetcher=fetch)
    status = store.status()
    assert status["config_errors"] == []
    assert status["sources"]["themealdb"]["base_url"] == "https://staging.example/api/json/v1/1"
    result = store.search(query="arrabiata", kind="all")
    assert len(result["results"]) == 3
    urls = [url for url, _ in calls]
    assert urls[0].startswith("https://staging.example/api/json/v1/1/search.php?s=arrabiata")
    assert urls[1].startswith("https://cocktail.example/api/json/v1/1/search.php?s=arrabiata")

    for bad in (
        "http://www.themealdb.com/api/json/v1/1",
        "ftp://www.themealdb.com/api/json/v1/1",
        "www.themealdb.com/api/json/v1/1",
        "https://user:pass@www.themealdb.com/api/json/v1/1",
        "https://www.themealdb.com/api/json/v1/1?x=1",
        "https://www.themealdb.com/api/json/v1/1#frag",
        "   ",
    ):
        services = _services(tmp_path, themealdb_base_url=bad)
        bad_store = store_mod.RecipeStore(services, fetcher=fetch)
        status = bad_store.status()
        if bad.strip():
            assert status["config_errors"], bad
            assert status["sources"]["themealdb"]["base_url"] == store_mod.THEMEALDB_BASE
            assert _error_reason(lambda: bad_store.search(query="x", kind="meal")) == "invalid_config"
        else:
            assert status["config_errors"] == []
            assert status["sources"]["themealdb"]["base_url"] == store_mod.THEMEALDB_BASE


# -- search -------------------------------------------------------------------


def test_search_by_query_all_combines_meal_and_cocktail(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(
        [
            ("https://www.themealdb.com/api/json/v1/1/search.php", _fixture("meal_search")),
            ("https://www.thecocktaildb.com/api/json/v1/1/search.php", _fixture("cocktail_search")),
        ]
    )
    store = store_mod.RecipeStore(_services(tmp_path), fetcher=fetch)
    result = store.search(query="  arrabiata  ")

    assert result["ok"] is True
    assert result["kind"] == "all"
    assert result["query"] == "arrabiata"
    assert "ingredient" not in result
    assert result["count"] == 3
    assert result["total"] == 3
    assert result["truncated"] is False
    assert len(calls) == 2
    for url, headers in calls:
        assert headers["User-Agent"] == USER_AGENT
        assert headers["Accept"] == "application/json"
        parsed = urllib.parse.urlparse(url)
        assert parsed.scheme == "https"
        assert urllib.parse.parse_qs(parsed.query) == {"s": ["arrabiata"]}

    meal = result["results"][0]
    assert set(meal) == SUMMARY_MEAL_KEYS
    assert meal == {
        "kind": "meal",
        "id": "52771",
        "name": "Spicy Arrabiata Penne",
        "category": "Vegetarian",
        "area": "Italian",
        "tags": ["Pasta", "Curry"],
        "image_url": "https://www.themealdb.com/images/media/meals/ustsqw1468250014.jpg",
    }
    cocktail = result["results"][1]
    assert set(cocktail) == SUMMARY_COCKTAIL_KEYS
    assert cocktail["kind"] == "cocktail"
    assert cocktail["id"] == "11007"
    assert cocktail["name"] == "Margarita"
    assert cocktail["category"] == "Ordinary Drink"
    assert cocktail["alcoholic"] == "Alcoholic"
    assert cocktail["tags"] == ["IBA", "ContemporaryClassic"]
    assert cocktail["glass"] == "Cocktail glass"
    # Second cocktail (Blue Margarita) has null strTags upstream, so tags is omitted.
    assert "tags" not in result["results"][2]
    assert "https://www.themealdb.com" in result["attribution"]
    assert "https://www.thecocktaildb.com" in result["attribution"]


def test_search_kind_filters_each_source(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(
        [
            ("https://www.themealdb.com/api/json/v1/1/search.php", _fixture("meal_search")),
            ("https://www.thecocktaildb.com/api/json/v1/1/search.php", _fixture("cocktail_search")),
        ]
    )
    store = store_mod.RecipeStore(_services(tmp_path), fetcher=fetch)

    meal_only = store.search(query="arrabiata", kind="meal")
    assert meal_only["kind"] == "meal"
    assert [row["kind"] for row in meal_only["results"]] == ["meal"]
    assert len(calls) == 1

    calls.clear()
    cocktail_only = store.search(query="margarita", kind=" COCKTAIL ")
    assert cocktail_only["kind"] == "cocktail"
    assert {row["kind"] for row in cocktail_only["results"]} == {"cocktail"}
    assert len(calls) == 1
    assert len(cocktail_only["results"]) == 2


def test_search_by_ingredient_uses_filter_endpoint(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(
        [
            ("https://www.themealdb.com/api/json/v1/1/filter.php", _fixture("meal_filter")),
            ("https://www.thecocktaildb.com/api/json/v1/1/filter.php", _fixture("cocktail_filter")),
        ]
    )
    store = store_mod.RecipeStore(_services(tmp_path), fetcher=fetch)
    result = store.search(ingredient="  chicken   breast ")

    assert result["ok"] is True
    assert result["kind"] == "all"
    assert result["ingredient"] == "chicken breast"
    assert "query" not in result
    assert result["count"] == 18
    assert result["total"] == 18
    assert result["truncated"] is False
    # Both calls used filter.php with whitespace collapsed to underscores.
    assert len(calls) == 2
    for url, _ in calls:
        assert "/filter.php" in url
        assert urllib.parse.parse_qs(urllib.parse.urlparse(url).query) == {
            "i": ["chicken_breast"]
        }
    first = result["results"][0]
    assert first == {
        "kind": "meal",
        "id": "53466",
        "name": "Belgian Waterzooi Chicken",
        "image_url": "https://www.themealdb.com/images/media/meals/nmxec11782498644.jpg",
    }
    # Live meal filter rows have strArea null -> area omitted; no category in filter shape.
    assert "area" not in first and "category" not in first

    cocktail_rows = [row for row in result["results"] if row["kind"] == "cocktail"]
    assert cocktail_rows == [
        {
            "kind": "cocktail",
            "id": "15346",
            "name": "155 Belmont",
            "image_url": "https://www.thecocktaildb.com/images/media/drink/yqvvqs1475667388.jpg",
        }
    ]


def test_search_empty_results_are_not_errors_with_note(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(
        [
            ("https://www.themealdb.com/api/json/v1/1/search.php", _fixture("meal_null")),
            ("https://www.thecocktaildb.com/api/json/v1/1/search.php", _fixture("cocktail_null")),
            ("https://www.themealdb.com/api/json/v1/1/filter.php", _fixture("meal_null")),
            ("https://www.thecocktaildb.com/api/json/v1/1/filter.php", _fixture("cocktail_no_data")),
        ]
    )
    store = store_mod.RecipeStore(_services(tmp_path), fetcher=fetch)

    by_name = store.search(query="zzzznope")
    assert by_name["ok"] is True
    assert by_name["count"] == 0 and by_name["total"] == 0
    assert by_name["results"] == []
    assert "No recipes found" in by_name["note"]
    assert by_name["truncated"] is False

    by_ingredient = store.search(ingredient="zzzznope", kind="cocktail")
    assert by_ingredient["ok"] is True
    assert by_ingredient["count"] == 0
    assert by_ingredient["results"] == []
    assert "No recipes found" in by_ingredient["note"]


def test_search_input_validation(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher([])
    store = store_mod.RecipeStore(_services(tmp_path), fetcher=fetch)

    assert _error_reason(lambda: store.search()) == "invalid_query"
    assert _error_reason(lambda: store.search(query="   ")) == "invalid_query"
    assert _error_reason(lambda: store.search(ingredient="  ")) == "invalid_query"
    assert _error_reason(lambda: store.search(query="x" * (store_mod.MAX_QUERY_CHARS + 1))) == "invalid_query"
    assert _error_reason(lambda: store.search(ingredient="x" * (store_mod.MAX_INGREDIENT_CHARS + 1))) == "invalid_query"
    assert _error_reason(lambda: store.search(query="x", kind="drink")) == "invalid_kind"
    assert _error_reason(lambda: store.search(query=42)) == "invalid_query"
    assert calls == []


def test_search_query_and_ingredient_filters_client_side(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(
        [
            ("https://www.themealdb.com/api/json/v1/1/search.php", _fixture("meal_search")),
            ("https://www.thecocktaildb.com/api/json/v1/1/search.php", _fixture("cocktail_search")),
        ]
    )
    store = store_mod.RecipeStore(_services(tmp_path), fetcher=fetch)
    both = store.search(query="arrabiata", ingredient="olive_oil", kind="all")

    assert both["query"] == "arrabiata"
    assert both["ingredient"] == "olive_oil"
    # Only the meal record contains "olive oil"; both cocktail hits are filtered out.
    assert [row["id"] for row in both["results"]] == ["52771"]
    assert "match the name query" in both["note"]
    assert all(url.endswith("search.php?s=arrabiata") for url, _ in calls)
    assert not any("filter.php" in url for url, _ in calls)

    # Cocktail Margarita lists "Lime juice"; underscore/space normalization matches too.
    lime = store.search(query="margarita", ingredient="lime juice", kind="cocktail")
    assert [row["id"] for row in lime["results"]] == ["11007", "11118"]

    missing = store.search(query="arrabiata", ingredient="beef", kind="meal")
    assert missing["count"] == 0
    assert "No recipes found" in missing["note"]


def test_search_results_are_capped(tmp_path):
    store_mod = submodule("store")
    many = {
        "meals": [
            {
                "idMeal": str(index),
                "strMeal": f"Meal {index}",
                "strMealThumb": f"https://www.themealdb.com/images/media/meals/{index}.jpg",
            }
            for index in range(1, 251)
        ]
    }
    fetch, _ = _fetcher([("search.php", many)])
    result = store_mod.RecipeStore(_services(tmp_path), fetcher=fetch).search(
        query="meal", kind="meal"
    )
    assert result["count"] == 200
    assert result["total"] == 250
    assert result["truncated"] is True
    assert len(result["results"]) == 200
    assert result["results"][-1]["id"] == "200"


# -- detail and random --------------------------------------------------------


def test_detail_normalizes_meal(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(
        [("https://www.themealdb.com/api/json/v1/1/lookup.php", _fixture("meal_lookup"))]
    )
    result = store_mod.RecipeStore(_services(tmp_path), fetcher=fetch).detail("52772", "meal")

    assert set(result) == DETAIL_MEAL_KEYS
    assert result["kind"] == "meal"
    assert result["id"] == "52772"
    assert result["name"] == "Teriyaki Chicken Casserole"
    assert result["category"] == "Chicken"
    assert result["area"] == "Japanese"
    assert result["tags"] == ["Meat", "Casserole"]
    assert result["instructions_truncated"] is False
    assert "\r" not in result["instructions"]
    assert result["instructions"].startswith("Preheat oven to 350° F.")
    assert result["instructions"].endswith("Enjoy!")
    assert result["ingredients"] == [
        {"name": "soy sauce", "measure": "3/4 cup"},
        {"name": "water", "measure": "1/2 cup"},
        {"name": "brown sugar", "measure": "1/4 cup"},
        {"name": "ground ginger", "measure": "1/2 teaspoon"},
        {"name": "minced garlic", "measure": "1/2 teaspoon"},
        {"name": "cornstarch", "measure": "4 Tablespoons"},
        {"name": "chicken breasts", "measure": "2"},
        {"name": "stir-fry vegetables", "measure": "1 (12 oz.)"},
        {"name": "brown rice", "measure": "3 cups"},
    ]
    assert result["image_url"] == (
        "https://www.themealdb.com/images/media/meals/wvpsxx1468256321.jpg"
    )
    assert result["youtube_url"] == "https://www.youtube.com/watch?v=4aZr5hZXP_s"
    assert result["source_url"] == "https://www.themealdb.com/meal/52772"

    assert len(calls) == 1
    url, headers = calls[0]
    assert urllib.parse.parse_qs(urllib.parse.urlparse(url).query) == {"i": ["52772"]}
    assert headers["User-Agent"] == USER_AGENT


def test_detail_normalizes_cocktail(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(
        [("https://www.thecocktaildb.com/api/json/v1/1/lookup.php", _fixture("cocktail_lookup"))]
    )
    result = store_mod.RecipeStore(_services(tmp_path), fetcher=fetch).detail(11007, "cocktail")

    assert set(result) == DETAIL_COCKTAIL_KEYS
    assert result["kind"] == "cocktail"
    assert result["id"] == "11007"
    assert result["name"] == "Margarita"
    assert result["category"] == "Ordinary Drink"
    assert result["alcoholic"] == "Alcoholic"
    assert result["tags"] == ["IBA", "ContemporaryClassic"]
    assert result["glass"] == "Cocktail glass"
    assert result["instructions_truncated"] is False
    assert result["instructions"].startswith("Rub the rim of the glass")
    assert result["ingredients"] == [
        {"name": "Tequila", "measure": "1 1/2 oz"},
        {"name": "Triple sec", "measure": "1/2 oz"},
        {"name": "Lime juice", "measure": "1 oz"},
        {"name": "Salt"},
    ]
    assert result["image_url"] == (
        "https://www.thecocktaildb.com/images/media/drink/5noda61589575158.jpg"
    )
    assert "youtube_url" not in result
    assert "area" not in result
    assert result["source_url"] == "https://www.thecocktaildb.com/drink/11007"
    assert calls[0][0].endswith("/lookup.php?i=11007")


@pytest.mark.parametrize(
    "payload, kind",
    [
        ({"meals": None}, "meal"),
        ({"drinks": "no data found"}, "cocktail"),
        ({"drinks": None}, "cocktail"),
    ],
)
def test_detail_missing_upstream_is_not_found(tmp_path, payload, kind):
    store_mod = submodule("store")
    fetch, _ = _fetcher([("lookup.php", payload)])
    store = store_mod.RecipeStore(_services(tmp_path), fetcher=fetch)
    message = ""
    with pytest.raises(store_mod.RecipeError) as info:
        store.detail("999", kind)
    assert info.value.reason == "not_found"
    message = str(info.value)
    assert "999" in message
    assert ("TheMealDB" if kind == "meal" else "TheCocktailDB") in message


def test_detail_validates_id_and_kind(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher([("lookup.php", _fixture("meal_lookup"))])
    store = store_mod.RecipeStore(_services(tmp_path), fetcher=fetch)

    assert _error_reason(lambda: store.detail("abc", "meal")) == "invalid_id"
    assert _error_reason(lambda: store.detail("", "meal")) == "invalid_id"
    assert _error_reason(lambda: store.detail("-12", "meal")) == "invalid_id"
    assert _error_reason(lambda: store.detail(12.5, "meal")) == "invalid_id"
    assert _error_reason(lambda: store.detail(True, "meal")) == "invalid_id"
    assert _error_reason(lambda: store.detail("1" * 13, "meal")) == "invalid_id"
    assert _error_reason(lambda: store.detail("52772")) == "invalid_kind"
    assert _error_reason(lambda: store.detail("52772", "")) == "invalid_kind"
    assert _error_reason(lambda: store.detail("52772", "all")) == "invalid_kind"
    assert _error_reason(lambda: store.detail("52772", "drink")) == "invalid_kind"
    assert calls == []

    # Leading zeros are preserved literally in the lookup request; the returned
    # record id still comes from upstream (the route fixture always answers 52772).
    assert store.detail(52772, " MEAL ")["id"] == "52772"
    assert "/lookup.php?i=52772" in calls[-1][0]
    store.detail("052772", "meal")
    assert "/lookup.php?i=052772" in calls[-1][0]


def test_random_defaults_to_meal_and_supports_cocktail(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(
        [
            ("https://www.themealdb.com/api/json/v1/1/random.php", _fixture("meal_random")),
            ("https://www.thecocktaildb.com/api/json/v1/1/random.php", _fixture("cocktail_random")),
        ]
    )
    store = store_mod.RecipeStore(_services(tmp_path), fetcher=fetch)

    meal = store.random()
    assert meal["kind"] == "meal"
    assert meal["id"] == "53396"
    assert meal["name"] == "Baghlaw-e-Khanagi"
    assert meal["category"] == "Dessert"
    assert "area" not in meal  # strArea was null upstream
    assert "tags" not in meal
    assert "youtube_url" not in meal  # strYoutube was empty
    assert meal["source_url"] == "https://www.themealdb.com/meal/53396"
    assert len(meal["ingredients"]) == 9
    assert meal["ingredients"][3] == {"name": "Vegetable Oil", "measure": "75 ml"}
    assert meal["instructions_truncated"] is False
    assert calls[0][0].endswith("/random.php")

    cocktail = store.random(" COCKTAIL ")
    assert cocktail["kind"] == "cocktail"
    assert cocktail["id"] == "11028"
    assert cocktail["name"] == "Amaretto Stinger"
    assert cocktail["alcoholic"] == "Alcoholic"
    assert cocktail["glass"] == "Cocktail glass"
    assert cocktail["ingredients"] == [
        {"name": "Amaretto", "measure": "1 1/2 oz"},
        {"name": "White Creme de Menthe", "measure": "3/4 oz"},
    ]

    assert _error_reason(lambda: store.random("all")) == "invalid_kind"
    assert _error_reason(lambda: store.random("beer")) == "invalid_kind"


def test_random_empty_is_not_found(tmp_path):
    store_mod = submodule("store")
    fetch, _ = _fetcher([("random.php", {"meals": None})])
    store = store_mod.RecipeStore(_services(tmp_path), fetcher=fetch)
    with pytest.raises(store_mod.RecipeError) as info:
        store.random("meal")
    assert info.value.reason == "not_found"
    assert "random" in str(info.value).lower()


# -- normalization details ----------------------------------------------------


def test_ingredient_slot_limits_and_blank_measures(tmp_path):
    store_mod = submodule("store")
    meal_record = {
        "idMeal": "42",
        "strMeal": "Slot Test",
        "strInstructions": "Mix.",
        "strIngredient1": " salt ",
        "strMeasure1": "   ",
        "strIngredient2": " ",
        "strMeasure2": "1 tsp",
        "strIngredient20": "pepper",
        "strMeasure20": "1 pinch",
        "strIngredient21": "ignored-one",
        "strMeasure21": "1",
        "strIngredient25": "ignored-five",
        "strMeasure25": "1",
    }
    fetch, _ = _fetcher([("lookup.php", {"meals": [meal_record]})])
    result = store_mod.RecipeStore(_services(tmp_path), fetcher=fetch).detail("42", "meal")
    assert result["ingredients"] == [
        {"name": "salt"},
        {"name": "pepper", "measure": "1 pinch"},
    ]

    cocktail_record = {
        "idDrink": "43",
        "strDrink": "Limit Test",
        "strInstructions": "Stir.",
        "strIngredient1": "Gin",
        "strMeasure1": "50 ml",
        "strIngredient15": "Olive",
        "strMeasure15": "1",
        "strIngredient16": "Past Fifteen",
        "strMeasure16": "2",
        "strIngredient30": "Past Fifteen Two",
        "strMeasure30": "3",
    }
    fetch, _ = _fetcher([("lookup.php", {"drinks": [cocktail_record]})])
    result = store_mod.RecipeStore(_services(tmp_path), fetcher=fetch).detail("43", "cocktail")
    assert result["ingredients"] == [
        {"name": "Gin", "measure": "50 ml"},
        {"name": "Olive", "measure": "1"},
    ]


def test_tags_and_url_sanitization(tmp_path):
    store_mod = submodule("store")
    meal_record = {
        "idMeal": "7",
        "strMeal": "Link Test",
        "strTags": "Meat, Casserole, meat, ,",
        "strMealThumb": "http://insecure.example/img.jpg",
        "strYoutube": "javascript:alert(1)",
        "strInstructions": "Cook.",
    }
    fetch, _ = _fetcher([("lookup.php", {"meals": [meal_record]})])
    result = store_mod.RecipeStore(_services(tmp_path), fetcher=fetch).detail("7", "meal")
    assert result["tags"] == ["Meat", "Casserole"]
    assert "image_url" not in result
    assert "youtube_url" not in result

    upgraded = dict(meal_record, strMealThumb="//cdn.example.com/img.jpg",
                    strYoutube="https://youtu.be/abc123")
    fetch, _ = _fetcher([("lookup.php", {"meals": [upgraded]})])
    result = store_mod.RecipeStore(_services(tmp_path), fetcher=fetch).detail("7", "meal")
    assert result["image_url"] == "https://cdn.example.com/img.jpg"
    assert result["youtube_url"] == "https://youtu.be/abc123"

    # Cocktails map strVideo to youtube_url only when it is an https link.
    cocktail_record = {
        "idDrink": "8",
        "strDrink": "Video Test",
        "strVideo": "https://www.youtube.com/watch?v=abc",
        "strInstructions": "Shake.",
    }
    fetch, _ = _fetcher([("lookup.php", {"drinks": [cocktail_record]})])
    result = store_mod.RecipeStore(_services(tmp_path), fetcher=fetch).detail("8", "cocktail")
    assert result["youtube_url"] == "https://www.youtube.com/watch?v=abc"


def test_instructions_are_normalized_and_bounded(tmp_path):
    store_mod = submodule("store")
    record = {
        "idMeal": "9",
        "strMeal": "Long Text",
        "strInstructions": "  Step one.  \r\n\r\nStep two.   \r",
    }
    fetch, _ = _fetcher([("lookup.php", {"meals": [record]})])
    result = store_mod.RecipeStore(_services(tmp_path), fetcher=fetch).detail("9", "meal")
    assert result["instructions"] == "Step one.\n\nStep two."
    assert result["instructions_truncated"] is False

    long_text = "word " * 1500  # 7500 characters
    record["strInstructions"] = long_text
    fetch, _ = _fetcher([("lookup.php", {"meals": [record]})])
    result = store_mod.RecipeStore(_services(tmp_path), fetcher=fetch).detail("9", "meal")
    assert len(result["instructions"]) <= store_mod.MAX_INSTRUCTIONS_CHARS
    assert result["instructions"].endswith("…")
    assert result["instructions_truncated"] is True
    assert store_mod.MAX_INSTRUCTIONS_CHARS == 4000


@pytest.mark.parametrize(
    "payload, kind, rid",
    [
        ([], "meal", "10"),
        ({"meals": {"not": "a list"}}, "meal", "10"),
        ({"meals": "unexpected"}, "meal", "10"),
        ({"meals": [{"strMeal": "missing id"}]}, "meal", "10"),
        ({"meals": [{"idMeal": "10"}]}, "meal", "10"),
        ({"drinks": [{"strDrink": "missing id"}]}, "cocktail", "11"),
        ({"drinks": [{"idDrink": "11"}]}, "cocktail", "11"),
    ],
)
def test_upstream_shape_errors(tmp_path, payload, kind, rid):
    store_mod = submodule("store")
    fetch, _ = _fetcher([("lookup.php", payload)])
    store = store_mod.RecipeStore(_services(tmp_path), fetcher=fetch)
    reason = _error_reason(lambda: store.detail(rid, kind))
    assert reason == "bad_upstream_response"

    # Search list entries that are not dicts are skipped; malformed item shapes fail loudly.
    fetch, _ = _fetcher(
        [("search.php", {"meals": [None, {"idMeal": "12", "strMeal": "Ok"}, "junk"]})]
    )
    result = store_mod.RecipeStore(_services(tmp_path), fetcher=fetch).search(query="x", kind="meal")
    assert [row["id"] for row in result["results"]] == ["12"]

    fetch, _ = _fetcher([("search.php", {"meals": [{"strMeal": "no id"}]})])
    assert _error_reason(
        lambda: store_mod.RecipeStore(_services(tmp_path), fetcher=fetch).search(query="x", kind="meal")
    ) == "bad_upstream_response"


def test_fetcher_errors_map_to_reasons(tmp_path):
    store_mod = submodule("store")
    for exc, expected in (
        (TimeoutError("slow"), "network"),
        (RuntimeError("boom"), "network"),
        (store_mod.RecipeError("custom", reason="custom"), "custom"),
    ):
        fetch, _ = _fetcher([("search.php", exc)])
        store = store_mod.RecipeStore(_services(tmp_path), fetcher=fetch)
        assert _error_reason(lambda: store.search(query="x", kind="meal")) == expected


# -- production transport via monkeypatched urlopen ---------------------------

def test_urlopen_uses_https_headers_and_timeout(tmp_path, monkeypatch):
    store_mod = submodule("store")
    seen = []

    def fake_urlopen(request, timeout=None):
        seen.append(
            {
                "url": request.full_url,
                "method": request.get_method(),
                "headers": {k.lower(): v for k, v in request.headers.items()},
                "timeout": timeout,
            }
        )
        return _FakeResponse({"meals": _fixture("meal_search")["meals"]})

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    services = _services(tmp_path, request_timeout_seconds=7)
    result = store_mod.RecipeStore(services).search(query="arrabiata", kind="meal")
    assert result["count"] == 1
    assert len(seen) == 1
    assert seen[0]["url"] == (
        "https://www.themealdb.com/api/json/v1/1/search.php?s=arrabiata"
    )
    assert seen[0]["method"] == "GET"
    assert seen[0]["timeout"] == 7.0
    assert seen[0]["headers"]["user-agent"] == USER_AGENT
    assert seen[0]["headers"]["accept"] == "application/json"


def test_urlopen_gzip_json_and_error_paths(tmp_path, monkeypatch):
    store_mod = submodule("store")

    # gzip response is decoded.
    payload = _fixture("cocktail_lookup")
    def gzip_urlopen(request, timeout=None):
        return _FakeResponse(raw=gzip.compress(json.dumps(payload).encode("utf-8")))

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", gzip_urlopen)
    result = store_mod.RecipeStore(_services(tmp_path)).detail("11007", "cocktail")
    assert result["name"] == "Margarita"

    # HTTP 429 -> rate_limited; other statuses -> http.
    for code, expected in ((429, "rate_limited"), (500, "http"), (404, "http")):
        def failing(request, timeout=None, code=code):
            raise urllib.error.HTTPError(request.full_url, code, "err", {}, None)

        monkeypatch.setattr(store_mod.urllib.request, "urlopen", failing)
        assert _error_reason(lambda: store_mod.RecipeStore(_services(tmp_path)).detail("11007", "cocktail")) == expected

    # URLError/OSError -> network.
    def offline(request, timeout=None):
        raise urllib.error.URLError("no route")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", offline)
    assert _error_reason(lambda: store_mod.RecipeStore(_services(tmp_path)).detail("11007", "cocktail")) == "network"

    # Invalid JSON -> bad_upstream_response.
    monkeypatch.setattr(
        store_mod.urllib.request, "urlopen", lambda request, timeout=None: _FakeResponse(raw=b"not json")
    )
    assert _error_reason(lambda: store_mod.RecipeStore(_services(tmp_path)).detail("11007", "cocktail")) == "bad_upstream_response"

    # Oversized bodies -> too_large (cap lowered for the test).
    monkeypatch.setattr(store_mod, "MAX_BODY_BYTES", 64)
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(raw=b"x" * 65),
    )
    assert _error_reason(lambda: store_mod.RecipeStore(_services(tmp_path)).detail("11007", "cocktail")) == "too_large"


# -- tool boundary and CLI ----------------------------------------------------


def test_host_tool_boundary(tmp_path, monkeypatch):
    store_mod = submodule("store")

    def fake_urlopen(request, timeout=None):
        url = request.full_url
        if "themealdb.com" in url and "search.php" in url:
            return _FakeResponse(_fixture("meal_search"))
        if "thecocktaildb.com" in url and "search.php" in url:
            return _FakeResponse(_fixture("cocktail_search"))
        if "themealdb.com" in url and "lookup.php?i=99999" in url:
            return _FakeResponse(_fixture("meal_null"))
        if "themealdb.com" in url and "lookup.php" in url:
            return _FakeResponse(_fixture("meal_lookup"))
        if "thecocktaildb.com" in url and "lookup.php" in url:
            return _FakeResponse(_fixture("cocktail_lookup"))
        if "themealdb.com" in url and "random.php" in url:
            return _FakeResponse(_fixture("meal_random"))
        if "thecocktaildb.com" in url and "random.php" in url:
            return _FakeResponse(_fixture("cocktail_random"))
        return _FakeResponse(_fixture("meal_null"))

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    host = _host(tmp_path)
    with host:
        status = host.call_tool("recipe_status", {})
        assert status["ok"] is True and status["plugin"] == "recipe-scout"

        search = host.call_tool("recipe_search", {"query": "arrabiata"})
        assert search["count"] == 3 and len(search["results"]) == 3

        detail = host.call_tool("recipe_detail", {"id": "52772", "kind": "meal"})
        assert detail["name"] == "Teriyaki Chicken Casserole"
        assert detail["source_url"] == "https://www.themealdb.com/meal/52772"

        rnd = host.call_tool("recipe_random", {})
        assert rnd["kind"] == "meal" and rnd["id"] == "53396"

        bad_kind = host.call_tool("recipe_search", {"query": "x", "kind": "drink"})
        assert isinstance(bad_kind, ToolError)
        assert bad_kind.details["reason"] == "invalid_kind"

        bad_id = host.call_tool("recipe_detail", {"id": "nope", "kind": "meal"})
        assert isinstance(bad_id, ToolError)
        assert bad_id.details["reason"] == "invalid_id"

        missing = host.call_tool("recipe_detail", {"id": "99999", "kind": "meal"})
        assert isinstance(missing, ToolError)
        assert missing.details["reason"] == "not_found"

        empty = host.call_tool("recipe_search", {"query": "", "kind": "all"})
        assert isinstance(empty, ToolError)
        assert empty.details["reason"] == "invalid_query"


def test_cli_offline_surface(tmp_path, monkeypatch):
    store_mod = submodule("store")
    captured = []

    def fake_urlopen(request, timeout=None):
        url = request.full_url
        captured.append(url)
        if "zzzznope" in urllib.parse.unquote(url):
            return _FakeResponse(_fixture("meal_null"))
        if "themealdb.com" in url and "lookup.php?i=99999" in url:
            return _FakeResponse(_fixture("meal_null"))
        if "themealdb.com" in url and "search.php" in url:
            return _FakeResponse(_fixture("meal_search"))
        if "thecocktaildb.com" in url and "search.php" in url:
            return _FakeResponse(_fixture("cocktail_search"))
        if "themealdb.com" in url and "lookup.php" in url:
            return _FakeResponse(_fixture("meal_lookup"))
        if "thecocktaildb.com" in url and "lookup.php" in url:
            return _FakeResponse(_fixture("cocktail_lookup"))
        if "themealdb.com" in url and "random.php" in url:
            return _FakeResponse(_fixture("meal_random"))
        if "thecocktaildb.com" in url and "random.php" in url:
            return _FakeResponse(_fixture("cocktail_random"))
        if "filter.php" in url:
            return _FakeResponse(_fixture("meal_filter"))
        return _FakeResponse(_fixture("meal_null"))

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    host = _host(tmp_path)
    with host:
        root = host.run_command("recipe")
        assert root.status == 0
        assert "Usage: eva recipe status" in root.text

        status_text = host.run_command("recipe status")
        assert status_text.status == 0
        assert "TheMealDB" in status_text.text and "TheCocktailDB" in status_text.text
        assert "test key '1'" in status_text.text
        assert "MIT" in status_text.text

        status_json = host.run_command("recipe status", ["--json"])
        assert status_json.status == 0
        payload = json.loads(status_json.text)
        assert payload["plugin"] == "recipe-scout"
        assert payload["sources"]["themealdb"]["base_url"].startswith("https://")
        assert payload["timeout_seconds"] == 15.0

        search_text = host.run_command("recipe search", ["arrabiata"])
        assert search_text.status == 0
        assert "Spicy Arrabiata Penne" in search_text.text
        assert "52771" in search_text.text

        search_json = host.run_command(
            "recipe search", ["arrabiata", "--kind", "all", "--json"]
        )
        assert search_json.status == 0
        search = json.loads(search_json.text)
        assert search["kind"] == "all" and search["count"] == 3
        assert search["results"][0]["id"] == "52771"

        ingredient_text = host.run_command(
            "recipe search", ["--ingredient", "chicken breast", "--kind", "meal"]
        )
        assert ingredient_text.status == 0
        assert "Belgian Waterzooi Chicken" in ingredient_text.text

        detail_text = host.run_command("recipe detail", ["52772", "--kind", "meal"])
        assert detail_text.status == 0
        assert "Teriyaki Chicken Casserole" in detail_text.text
        assert "soy sauce" in detail_text.text
        assert "source: https://www.themealdb.com/meal/52772" in detail_text.text

        detail_json = host.run_command("recipe detail", ["11007", "--kind", "cocktail", "--json"])
        assert detail_json.status == 0
        detail = json.loads(detail_json.text)
        assert detail["name"] == "Margarita"
        assert {"name": "Salt"} in detail["ingredients"]

        random_text = host.run_command("recipe random")
        assert random_text.status == 0
        assert "Baghlaw-e-Khanagi" in random_text.text

        random_json = host.run_command("recipe random", ["--kind", "cocktail", "--json"])
        assert random_json.status == 0
        assert json.loads(random_json.text)["name"] == "Amaretto Stinger"

        # Missing --kind on detail fails with a ✗ message.
        no_kind = host.run_command("recipe detail", ["52772"])
        assert no_kind.status == 1
        assert no_kind.text.startswith("✗")
        assert "--kind" in no_kind.text

        # Unknown id returns exit 1 and ✗.
        missing = host.run_command("recipe detail", ["99999", "--kind", "meal"])
        assert missing.status == 1
        assert missing.text.startswith("✗")
        assert "was not found" in missing.text

        # Empty search returns exit 0 and a no-match note.
        no_match = host.run_command("recipe search", ["zzzznope"])
        assert no_match.status == 0
        assert "No recipes found" in no_match.text

        # CLI argument error: search with neither query nor ingredient.
        no_args = host.run_command("recipe search")
        assert no_args.status == 1
        assert no_args.text.startswith("✗")

    # Network failure through the CLI exits 1 with ✗.
    def offline(request, timeout=None):
        raise urllib.error.URLError("no route")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", offline)
    host = _host(tmp_path)
    with host:
        failed = host.run_command("recipe random")
        assert failed.status == 1
        assert failed.text.startswith("✗")
        assert "network" in failed.text.lower()
