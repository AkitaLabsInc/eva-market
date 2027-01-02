"""Food Facts: Open Food Facts barcode lookup, search, errors and CLI (offline)."""
from __future__ import annotations

import gzip
import json
import urllib.error
import urllib.parse

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from food_facts_test_support import ROOT, load_package, submodule

FIXTURES = ROOT / "tests" / "fixtures"

PRODUCT_KEYS = {
    "barcode",
    "name",
    "brand",
    "quantity",
    "categories",
    "ingredients_text",
    "allergens",
    "traces",
    "nutriscore_grade",
    "nutriscore_score",
    "nova_group",
    "nutri_score_data_quality",
    "nutriments_per_100g",
    "labels",
    "countries",
    "serving_size",
    "image_url",
    "source_url",
}

NUTRIENT_KEYS = {
    "energy_kj",
    "energy_kcal",
    "fat_g",
    "saturated_fat_g",
    "carbohydrates_g",
    "sugars_g",
    "fiber_g",
    "proteins_g",
    "salt_g",
    "sodium_g",
}

SEARCH_KEYS = {
    "barcode",
    "name",
    "brand",
    "quantity",
    "categories",
    "nutriscore_grade",
    "image_url",
}

USER_AGENT = "Eva Food Facts/0.1 (contact@example.invalid)"


def _fixture(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _host(tmp_path, **settings):
    return TestHost(
        load_package().plugin,
        services=FakeServices(profile_home=tmp_path, settings=settings),
        plugin_id="food-facts",
    )


def _fetcher(routes):
    calls = []

    def fetch(url, headers):
        calls.append((url, headers))
        for marker, value in routes.items():
            if marker in url:
                if isinstance(value, Exception):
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


def test_manifest_tools_cli_and_config():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == ["food_product", "food_search", "food_status"]
    assert all(tool.toolset == "food-facts" for tool in module.plugin.tools)

    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: food-facts" in text
    assert "label: Food Facts" in text
    assert "kind: standalone" in text
    assert "manifest_version: 2" in text
    assert "author: Akita Labs" in text
    assert "license: MIT" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert "provides_hooks: []" in text and "provides_middleware: []" in text
    assert "  request_timeout_seconds:" in text
    assert "  default_search_limit:" in text
    # Disclosure in the manifest names the hosts and the licence.
    assert "world.openfoodfacts.org" in text
    assert "search.openfoodfacts.org" in text
    assert "ODbL" in text
    assert "no api key" in text.lower()
    assert "telemetry" in text.lower()

    cli_names = sorted(
        item.name
        for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == ["food", "food product", "food search", "food status"]
    # The CLI must not have fallen back to a different root name.
    assert not any(name.startswith("food-facts") for name in cli_names)


def test_status_reports_sources_limits_and_licence_without_network(tmp_path):
    store_mod = submodule("store")
    called = []
    services = _services(tmp_path, request_timeout_seconds=7, default_search_limit=5)
    store = store_mod.FoodStore(
        services, fetcher=lambda url, headers: called.append(url)
    )
    result = store.status()
    assert called == []

    assert result["ok"] is True
    assert result["plugin"] == "food-facts"
    assert result["version"] == "0.1.0"
    assert result["keyless"] is True
    assert result["timeout_seconds"] == 7.0
    assert result["settings"] == {
        "request_timeout_seconds": 7.0,
        "default_search_limit": 5,
    }
    assert result["sources"]["product"]["endpoint"] == (
        "https://world.openfoodfacts.org/api/v2/product/{barcode}.json"
    )
    assert result["sources"]["search"]["endpoint"] == (
        "https://search.openfoodfacts.org/search"
    )
    assert result["limits"]["barcode_digits"].startswith("8-14")
    assert result["limits"]["search_page_size_max"] == 20
    assert result["limits"]["response_bytes_max"] == 4 * 1024 * 1024
    assert "ODbL" in result["licence"]["data"]
    assert "CC BY-SA" in result["licence"]["images"]
    assert "MIT" in result["licence"]["code"]
    assert "Open Food Facts" in result["licence"]["attribution"]
    caveats = " ".join(result["caveats"]).lower()
    assert "package label" in caveats
    assert "crowd-sourced" in caveats
    notes = " ".join(result["notes"]).lower()
    assert "search-a-licious" in notes
    assert "no api key" in notes


def test_settings_clamp_to_documented_ranges(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path, request_timeout_seconds=999, default_search_limit=99)
    status = store_mod.FoodStore(services).status()
    assert status["timeout_seconds"] == 120.0
    assert status["settings"]["default_search_limit"] == 20

    services = _services(tmp_path, request_timeout_seconds=0, default_search_limit=0)
    status = store_mod.FoodStore(services).status()
    assert status["timeout_seconds"] == 1.0
    assert status["settings"]["default_search_limit"] == 1


def test_product_normalizes_live_shape(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"world.openfoodfacts.org": _fixture("product_nutella.json")})
    services = _services(tmp_path)
    result = store_mod.FoodStore(services, fetcher=fetch).product("3017620422003")

    assert set(result) == PRODUCT_KEYS
    assert set(result["nutriments_per_100g"]) == NUTRIENT_KEYS
    assert result["barcode"] == "3017620422003"
    assert result["name"] == "Nutella"
    assert result["brand"] == "Ferrero, Nutella"
    assert result["quantity"] == "400 g e"
    assert result["categories"] == [
        "Desserts",
        "Cocoa and hazelnuts spreads",
        "Confectionary based spreads",
    ]
    assert result["ingredients_text"].startswith("sugar, palm oil, HAZELNUTS (13%)")
    assert result["allergens"] == ["milk", "nuts", "soybeans"]
    assert result["traces"] == []
    assert result["nutriscore_grade"] == "e"
    assert result["nutriscore_score"] == 31
    assert result["nova_group"] == 4
    assert result["nutri_score_data_quality"] == "complete"
    assert result["nutriments_per_100g"] == {
        "energy_kj": 2252,
        "energy_kcal": 539,
        "fat_g": 30.9,
        "saturated_fat_g": 10.6,
        "carbohydrates_g": 57.5,
        "sugars_g": 56.3,
        "fiber_g": 0,
        "proteins_g": 6.3,
        "salt_g": 0.107,
        "sodium_g": 0.0428,
    }
    assert result["labels"] == ["Vegetarian", "No gluten", "Triman"]
    assert result["countries"] == ["Belgium", "France", "Germany", "Luxembourg"]
    assert result["serving_size"] is None
    assert result["image_url"].startswith("https://images.openfoodfacts.org/")
    assert result["source_url"] == (
        "https://world.openfoodfacts.org/product/3017620422003"
    )

    assert len(calls) == 1
    url, headers = calls[0]
    parsed = urllib.parse.urlparse(url)
    assert parsed.scheme == "https"
    assert parsed.netloc == "world.openfoodfacts.org"
    assert parsed.path == "/api/v2/product/3017620422003.json"
    query = urllib.parse.parse_qs(parsed.query)
    assert query["fields"] == [",".join(store_mod.PRODUCT_FIELDS)]
    assert "nutriments" in query["fields"][0]
    assert headers["User-Agent"] == USER_AGENT
    assert headers["Accept"] == "application/json"


def test_product_barcode_whitespace_and_hyphens_are_accepted(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"world.openfoodfacts.org": _fixture("product_nutella.json")})
    services = _services(tmp_path)
    store = store_mod.FoodStore(services, fetcher=fetch)
    result = store.product("  3017-6204-22003 ")
    assert result["barcode"] == "3017620422003"
    assert "/api/v2/product/3017620422003.json" in calls[0][0]

    padded = store.product(" 3017620422003 ")
    assert padded["barcode"] == "3017620422003"


def test_product_alternate_language_and_defensive_parsing(tmp_path):
    store_mod = submodule("store")
    fetch, _ = _fetcher({"world.openfoodfacts.org": _fixture("product_sparse.json")})
    services = _services(tmp_path)
    result = store_mod.FoodStore(services, fetcher=fetch).product("01234567")

    assert result["barcode"] == "01234567"
    assert result["name"] == "Oat Drink"  # product_name empty -> product_name_en
    assert result["brand"] == "oatly"  # tag prefix stripped and deduped
    assert result["quantity"] is None  # "" -> null
    assert result["categories"] == ["plant-based-drinks", "oat-milks"]
    assert result["ingredients_text"] == "Water, oats, salt"  # _en fallback
    assert result["allergens"] == []
    assert result["traces"] == ["gluten"]
    assert result["nutriscore_grade"] is None  # "unknown" is not a grade
    assert result["nutriscore_score"] == -4  # numeric string
    assert result["nova_group"] == 2  # string "2"
    assert result["nutri_score_data_quality"] == "partial"
    assert result["nutriments_per_100g"] == {
        "energy_kj": 180,  # energy-kj_100g wins over energy_100g fallback
        "energy_kcal": 43,  # "43,0" comma decimal
        "fat_g": 1.5,  # "1,5"
        "saturated_fat_g": None,  # "n/a"
        "carbohydrates_g": 6.7,
        "sugars_g": 4.1,
        "fiber_g": None,
        "proteins_g": 1.2,
        "salt_g": 0.1,
        "sodium_g": None,
    }
    assert result["labels"] == ["organic", "vegan"]
    assert result["countries"] == ["canada"]
    assert result["serving_size"] == "250 ml"
    assert result["image_url"] == (
        "https://images.openfoodfacts.org/images/products/012/345/67/front_en.1.400.jpg"
    )
    assert result["source_url"] == "https://world.openfoodfacts.org/product/01234567"


def test_product_missing_fields_and_non_numeric_values(tmp_path):
    store_mod = submodule("store")
    payload = {
        "status": 1,
        "status_verbose": "product found",
        "product": {
            "code": "12345678",
            "product_name": "",
            "brands": "",
            "categories": "",
            "allergens": None,
            "traces": None,
            "nutriscore_grade": "not-applicable",
            "nutriscore_score": "unknown",
            "nova_group": 9,
            "nutriments": {
                "energy_kj_100g": "1,2,3",
                "fat_100g": True,
                "proteins_100g": "",
            },
            "image_url": "http://insecure.example/img.jpg",
            "labels": "",
            "countries": "",
            "serving_size": 0,
        },
    }
    fetch, _ = _fetcher({"world.openfoodfacts.org": payload})
    services = _services(tmp_path)
    result = store_mod.FoodStore(services, fetcher=fetch).product("12345678")

    assert result["name"] is None
    assert result["brand"] is None
    assert result["quantity"] is None
    assert result["categories"] == []
    assert result["ingredients_text"] is None
    assert result["allergens"] == [] and result["traces"] == []
    assert result["nutriscore_grade"] is None
    assert result["nutriscore_score"] is None
    assert result["nova_group"] is None
    assert result["nutri_score_data_quality"] == "missing"
    assert all(value is None for value in result["nutriments_per_100g"].values())
    assert result["labels"] == [] and result["countries"] == []
    assert result["serving_size"] == "0"
    assert result["image_url"] is None  # http is not accepted
    assert set(result) == PRODUCT_KEYS


def test_product_explicit_upstream_quality_marker_is_preserved(tmp_path):
    store_mod = submodule("store")
    payload = {
        "status": 1,
        "product": {
            "code": "12345678",
            "nutri_score_data_quality": "estimated",
            "nutriments": {},
        },
    }
    fetch, _ = _fetcher({"world.openfoodfacts.org": payload})
    services = _services(tmp_path)
    result = store_mod.FoodStore(services, fetcher=fetch).product("12345678")
    assert result["nutri_score_data_quality"] == "estimated"


def test_product_not_found_returns_toolerror_not_raise(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    fetch, _ = _fetcher({"world.openfoodfacts.org": _fixture("product_not_found.json")})
    services = _services(tmp_path)

    store = store_mod.FoodStore(services, fetcher=fetch)
    with pytest.raises(store_mod.FoodError) as excinfo:
        store.product("3017620422999")
    assert excinfo.value.reason == "not_found"
    assert "3017620422999" in str(excinfo.value)

    # The tool handler uses the default urllib path; keep it offline too.
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(
            _fixture("product_not_found.json")
        ),
    )
    result = tools_mod.product(
        services, tools_mod.FoodProductParams(barcode="3017620422999")
    )
    assert isinstance(result, ToolError)
    assert result.details.get("reason") == "not_found"
    assert "3017620422999" in result.message
    assert "not found" in result.message.lower()


@pytest.mark.parametrize(
    "barcode",
    [
        "",
        "   ",
        "1234567",  # 7 digits
        "123456789012345",  # 15 digits
        "30176204220O3",  # letter O
        "30176204-22003x",
        "3017620422003.0",
        "abc12345",
        "١٢٣٤٥٦٧٨",  # non-ASCII digits must be rejected
    ],
)
def test_invalid_barcodes_are_rejected_before_any_fetch(tmp_path, barcode):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    called = []
    services = _services(tmp_path)
    store = store_mod.FoodStore(services, fetcher=lambda url, headers: called.append(url))

    with pytest.raises(store_mod.FoodError) as excinfo:
        store.product(barcode)
    assert excinfo.value.reason == "invalid_barcode"

    result = tools_mod.product(
        services, tools_mod.FoodProductParams(barcode=barcode)
    )
    assert isinstance(result, ToolError)
    assert result.details.get("reason") == "invalid_barcode"
    assert called == []


def test_missing_barcode_is_invalid(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path)
    with pytest.raises(store_mod.FoodError) as excinfo:
        store_mod.FoodStore(services).product(None)
    assert excinfo.value.reason == "invalid_barcode"


def test_product_bad_upstream_payloads(tmp_path):
    store_mod = submodule("store")
    fetch, _ = _fetcher({"world.openfoodfacts.org": ["not", "a", "dict"]})
    services = _services(tmp_path)
    with pytest.raises(store_mod.FoodError) as excinfo:
        store_mod.FoodStore(services, fetcher=fetch).product("3017620422003")
    assert excinfo.value.reason == "bad_upstream_response"

    fetch, _ = _fetcher({"world.openfoodfacts.org": {"status": 1, "product": {}}})
    with pytest.raises(store_mod.FoodError) as excinfo:
        store_mod.FoodStore(services, fetcher=fetch).product("3017620422003")
    assert excinfo.value.reason == "bad_upstream_response"

    # A product object without an explicit status is still normalized.
    fetch, _ = _fetcher(
        {"world.openfoodfacts.org": {"product": {"product_name": "Mystery"}}}
    )
    result = store_mod.FoodStore(services, fetcher=fetch).product("3017620422003")
    assert result["name"] == "Mystery"


def test_fetcher_exception_maps_to_network_error(tmp_path):
    store_mod = submodule("store")
    fetch, _ = _fetcher({"world.openfoodfacts.org": RuntimeError("boom")})
    services = _services(tmp_path)
    with pytest.raises(store_mod.FoodError) as excinfo:
        store_mod.FoodStore(services, fetcher=fetch).product("3017620422003")
    assert excinfo.value.reason == "network"
    assert "boom" not in str(excinfo.value)  # exception text is not echoed as upstream data


def test_search_normalizes_results(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"search.openfoodfacts.org": _fixture("search_peanut_butter.json")})
    services = _services(tmp_path, default_search_limit=5)
    result = store_mod.FoodStore(services, fetcher=fetch).search("  peanut   butter ")

    assert result["ok"] is True
    assert result["query"] == "peanut butter"
    assert result["page"] == 1
    assert result["limit"] == 5  # default_search_limit setting
    assert result["count"] == 4
    assert result["page_count"] == 2
    assert "ODbL" in result["attribution"]
    assert len(result["results"]) == 3
    for row in result["results"]:
        assert set(row) == SEARCH_KEYS

    first, second, third = result["results"]
    assert first == {
        "barcode": "0042563007799",
        "name": "Woodstock, smooth organic classic peanut butter",
        "brand": "Woodstock",
        "quantity": "1",
        "categories": ["plant based foods and beverages", "peanut butters"],
        "nutriscore_grade": "c",
        "image_url": (
            "https://images.openfoodfacts.org/images/products/"
            "004/256/300/7799/front_en.3.400.jpg"
        ),
    }
    assert second == {
        "barcode": "3017620422003",
        "name": "Nutella",
        "brand": "Ferrero, Nutella",
        "quantity": None,
        "categories": [],
        "nutriscore_grade": None,
        "image_url": None,
    }
    assert third["barcode"] is None
    assert third["name"] == "Mystery jar"
    assert third["brand"] == "Acme"  # prefixed list, deduped case-insensitively
    assert third["categories"] == ["spreads"]
    assert third["nutriscore_grade"] == "a"  # "A " normalized

    url, headers = calls[0]
    parsed = urllib.parse.urlparse(url)
    assert parsed.scheme == "https"
    assert parsed.netloc == "search.openfoodfacts.org"
    assert parsed.path == "/search"
    query = urllib.parse.parse_qs(parsed.query)
    assert query == {"q": ["peanut butter"], "page_size": ["5"], "page": ["1"]}
    assert headers["User-Agent"] == USER_AGENT


def test_search_page_limit_clamping_and_validation(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"search.openfoodfacts.org": _fixture("search_empty.json")})
    services = _services(tmp_path)
    store = store_mod.FoodStore(services, fetcher=fetch)

    store.search("nutella", page=2, limit=20)
    query = urllib.parse.parse_qs(urllib.parse.urlparse(calls[-1][0]).query)
    assert query["page"] == ["2"] and query["page_size"] == ["20"]

    # Store boundary clamps out-of-range values defensively.
    store.search("nutella", page=0, limit=99)
    query = urllib.parse.parse_qs(urllib.parse.urlparse(calls[-1][0]).query)
    assert query["page"] == ["1"] and query["page_size"] == ["20"]

    empty = store.search("zzzz")
    assert empty["results"] == [] and empty["count"] == 0

    with pytest.raises(store_mod.FoodError) as excinfo:
        store.search("   ")
    assert excinfo.value.reason == "invalid_query"

    with pytest.raises(store_mod.FoodError) as excinfo:
        store.search("x" * 257)
    assert excinfo.value.reason == "invalid_query"


def test_search_bad_upstream_payload(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path)
    for payload in (["no"], {"no_hits": True}):
        fetch, _ = _fetcher({"search.openfoodfacts.org": payload})
        with pytest.raises(store_mod.FoodError) as excinfo:
            store_mod.FoodStore(services, fetcher=fetch).search("nutella")
        assert excinfo.value.reason == "bad_upstream_response"


def test_default_urllib_path_offline(tmp_path, monkeypatch):
    store_mod = submodule("store")
    captured = {}

    def fake_urlopen(request, timeout=None):
        captured["url"] = request.full_url
        captured["headers"] = {
            key.lower(): value for key, value in request.header_items()
        }
        captured["timeout"] = timeout
        captured["method"] = request.get_method()
        return _FakeResponse(_fixture("product_nutella.json"))

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    services = _services(tmp_path, request_timeout_seconds=7)
    result = store_mod.FoodStore(services).product("3017620422003")

    assert result["name"] == "Nutella"
    assert captured["url"].startswith(
        "https://world.openfoodfacts.org/api/v2/product/3017620422003.json?"
    )
    assert captured["headers"]["user-agent"] == USER_AGENT
    assert captured["headers"]["accept"] == "application/json"
    assert captured["timeout"] == 7.0
    assert captured["method"] == "GET"


def test_default_urllib_decodes_gzip_responses(tmp_path, monkeypatch):
    store_mod = submodule("store")
    body = gzip.compress(json.dumps(_fixture("product_nutella.json")).encode("utf-8"))
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(raw=body),
    )
    services = _services(tmp_path)
    result = store_mod.FoodStore(services).product("3017620422003")
    assert result["barcode"] == "3017620422003"


def test_urllib_error_mapping(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    services = _services(tmp_path)

    def raise_exc(exc):
        def fake_urlopen(request, timeout=None):
            raise exc

        monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)

    def run_search():
        return tools_mod.search(
            services, tools_mod.FoodSearchParams(query="nutella")
        )

    def run_product():
        return tools_mod.product(
            services, tools_mod.FoodProductParams(barcode="3017620422003")
        )

    raise_exc(urllib.error.HTTPError("https://x", 500, "Server Error", {}, None))
    result = run_product()
    assert isinstance(result, ToolError) and result.details["reason"] == "http"
    assert "500" in result.message

    raise_exc(urllib.error.HTTPError("https://x", 404, "Not Found", {}, None))
    result = run_product()
    assert isinstance(result, ToolError) and result.details["reason"] == "not_found"

    raise_exc(urllib.error.URLError("offline"))
    result = run_product()
    assert isinstance(result, ToolError) and result.details["reason"] == "network"
    result = run_search()
    assert isinstance(result, ToolError) and result.details["reason"] == "network"

    raise_exc(TimeoutError("slow"))
    result = run_product()
    assert isinstance(result, ToolError) and result.details["reason"] == "network"

    # Malformed JSON.
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(raw=b"<html>not json</html>"),
    )
    result = run_product()
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "bad_upstream_response"

    # Response size cap.
    monkeypatch.setattr(store_mod, "MAX_BODY_BYTES", 32)
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(raw=b"x" * 64),
    )
    result = run_product()
    assert isinstance(result, ToolError) and result.details["reason"] == "too_large"
    assert "too large" in result.message.lower()


def test_tool_schema_strictness_and_toolerror_paths(tmp_path, monkeypatch):
    store_mod = submodule("store")

    def fake_urlopen(request, timeout=None):
        if "/search" in request.full_url:
            return _FakeResponse(_fixture("search_peanut_butter.json"))
        return _FakeResponse(_fixture("product_nutella.json"))

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    host = _host(tmp_path)
    with host:
        status = host.call_tool("food_status", {})
        assert status["ok"] is True and status["keyless"] is True

        product = host.call_tool("food_product", {"barcode": "3017620422003"})
        assert product["name"] == "Nutella"
        assert set(product) == PRODUCT_KEYS

        bad = host.call_tool("food_product", {"barcode": "12345"})
        assert isinstance(bad, ToolError)
        assert bad.details["reason"] == "invalid_barcode"

        with pytest.raises(ArgumentError):
            host.call_tool("food_product", {})
        with pytest.raises(ArgumentError):
            host.call_tool("food_product", {"barcode": "3017620422003", "extra": 1})
        with pytest.raises(ArgumentError):
            host.call_tool("food_search", {"query": "nutella", "limit": 25})
        with pytest.raises(ArgumentError):
            host.call_tool("food_search", {"query": "nutella", "limit": 0})
        with pytest.raises(ArgumentError):
            host.call_tool("food_search", {"query": "nutella", "page": 0})
        with pytest.raises(ArgumentError):
            host.call_tool("food_search", {"query": "nutella", "page": 1001})
        with pytest.raises(ArgumentError):
            host.call_tool("food_search", {"query": 42})  # type: ignore[arg-type]

        empty_query = host.call_tool("food_search", {"query": "   "})
        assert isinstance(empty_query, ToolError)
        assert empty_query.details["reason"] == "invalid_query"

        default_search = host.call_tool("food_search", {"query": "nutella"})
        assert default_search["limit"] == 10  # default_search_limit setting
        assert len(default_search["results"]) == 3

        max_search = host.call_tool(
            "food_search", {"query": "nutella", "page": 2, "limit": 20}
        )
        assert max_search["page"] == 2 and max_search["limit"] == 20


def test_cli_offline_surface(tmp_path, monkeypatch):
    store_mod = submodule("store")
    captured = []

    def fake_urlopen(request, timeout=None):
        captured.append(request.full_url)
        url = request.full_url
        if "/api/v2/product/3017620422999" in url:
            payload = _fixture("product_not_found.json")
        elif "/api/v2/product/" in url:
            payload = _fixture("product_nutella.json")
        elif "zzz-no-match" in urllib.parse.unquote(url):
            payload = _fixture("search_empty.json")
        else:
            payload = _fixture("search_peanut_butter.json")
        return _FakeResponse(payload)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    host = _host(tmp_path)
    with host:
        root = host.run_command("food")
        assert root.status == 0 and "eva food product BARCODE" in root.text

        status_text = host.run_command("food status")
        assert status_text.status == 0
        assert "Open Food Facts" in status_text.text
        assert "ODbL" in status_text.text

        status_json = host.run_command("food status", ["--json"])
        assert status_json.status == 0
        payload = json.loads(status_json.text)
        assert payload["keyless"] is True
        assert payload["timeout_seconds"] == 15.0

        product_json = host.run_command(
            "food product", ["3017620422003", "--json"]
        )
        assert product_json.status == 0
        product = json.loads(product_json.text)
        assert product["name"] == "Nutella"
        assert product["nutriments_per_100g"]["energy_kcal"] == 539

        product_text = host.run_command("food product", ["3017620422003"])
        assert product_text.status == 0
        assert "Nutella" in product_text.text
        assert "per 100 g" in product_text.text
        assert "source: https://world.openfoodfacts.org/product/3017620422003" in product_text.text

        bad_barcode = host.run_command("food product", ["12345"])
        assert bad_barcode.status == 1
        assert bad_barcode.text.startswith("✗")
        assert "8-14 digits" in bad_barcode.text

        missing = host.run_command("food product", ["3017620422999"])
        assert missing.status == 1
        assert missing.text.startswith("✗")
        assert "not found" in missing.text.lower()

        search_json = host.run_command(
            "food search",
            ["peanut butter", "--page", "2", "--limit", "2", "--json"],
        )
        assert search_json.status == 0
        search = json.loads(search_json.text)
        assert search["page"] == 2 and search["limit"] == 2
        assert search["count"] == 4 and len(search["results"]) == 3
        assert search["results"][0]["barcode"] == "0042563007799"
        last_query = urllib.parse.parse_qs(urllib.parse.urlparse(captured[-1]).query)
        assert last_query == {
            "q": ["peanut butter"],
            "page_size": ["2"],
            "page": ["2"],
        }

        # CLI --limit above the cap is clamped to 20.
        clamped = host.run_command("food search", ["nutella", "--limit", "25", "--json"])
        assert clamped.status == 0
        assert json.loads(clamped.text)["limit"] == 20

        search_text = host.run_command("food search", ["nutella"])
        assert search_text.status == 0
        assert "Search 'nutella'" in search_text.text
        assert "Woodstock" in search_text.text
        assert "ODbL" in search_text.text

        no_match = host.run_command("food search", ["zzz-no-match"])
        assert no_match.status == 0
        assert "No products found" in no_match.text

        empty_query = host.run_command("food search", ["   "])
        assert empty_query.status == 1
        assert empty_query.text.startswith("✗")

        # CLI network error path.
        def offline(request, timeout=None):
            raise urllib.error.URLError("no route")

        monkeypatch.setattr(store_mod.urllib.request, "urlopen", offline)
        failed = host.run_command("food product", ["3017620422003"])
        assert failed.status == 1
        assert failed.text.startswith("✗")
        assert "network" in failed.text.lower()


def test_readme_and_licence_files_present():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "ODbL" in readme and "CC BY-SA" in readme
    assert "package label is authoritative" in readme
    assert "search.openfoodfacts.org" in readme
    assert "world.openfoodfacts.org" in readme
    assert "food_status" in readme and "food_product" in readme and "food_search" in readme
    assert "LICENSE" in {p.name for p in ROOT.iterdir()}
    licence = (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert "MIT License" in licence and "Akita Labs" in licence
    assert (ROOT / "assets" / "banner.png").is_file()
