"""Auto Parts Desk tests: manifest, parser, search failure contracts, links and CLI (offline)."""
from __future__ import annotations

import gzip
import json
import urllib.error
import urllib.parse

import pytest
from hermes_sdk import CliContext, ToolError
from hermes_sdk.testing import FakeServices, TestHost

from auto_parts_desk_test_support import ROOT, load_package, submodule

CA_URL = "https://www.amazon.ca/s?k=brake+pads"
COM_URL = "https://www.amazon.com/s?k=brake+pads"
FIXTURE = ROOT / "tests" / "fixtures" / "amazon_sample.html"


@pytest.fixture(autouse=True)
def _clear_cache():
    store = submodule("store")
    store.clear_cache()
    yield
    store.clear_cache()


def _settings(**overrides):
    base = {"request_timeout_seconds": 20, "cache_ttl_seconds": 120}
    base.update(overrides)
    return base


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=_settings(**settings)).to_services()


def _fake_services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=_settings(**settings))


def _html():
    return FIXTURE.read_text(encoding="utf-8")


def _cli_handler(module, name):
    for item in module.plugin.extensions:
        if getattr(item, "name", None) == name and hasattr(item, "callback"):
            return item.callback
    raise AssertionError(f"CLI command not found: {name}")


class FakeFetcher:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __call__(self, url, headers):
        self.calls.append((url, dict(headers)))
        value = self.routes.get(url)
        if isinstance(value, BaseException):
            raise value
        if callable(value):
            return value(url, headers)
        return value


class FakeResponse:
    def __init__(self, body, status=200, headers=None):
        self._body = body if isinstance(body, bytes) else body.encode("utf-8")
        self.status = status
        self.headers = headers or {}

    def read(self, size=-1):
        if size is None or size < 0:
            return self._body
        return self._body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _http_error(url, code=503):
    return urllib.error.HTTPError(url, code, "error", hdrs={}, fp=None)


MINIMAL = (
    '<html><body>'
    '<div data-component-type="s-search-result" data-asin="B000000001">'
    '<h2><span>Test Ceramic Brake Pad Set</span></h2>'
    '<span class="a-price"><span class="a-offscreen">CAD 12.34</span></span>'
    '<span class="a-icon-alt">4.2 out of 5 stars</span>'
    '<a aria-label="1,234 ratings" href="#">x</a>'
    '</div>'
    '<div data-component-type="s-search-result" data-asin="B000000002">'
    '<h2><span>Whole Fraction Pads</span></h2>'
    '<span class="a-price"><span class="a-price-whole">88'
    '<span class="a-price-decimal">.</span></span>'
    '<span class="a-price-fraction">05</span></span>'
    '</div>'
    '<div data-component-type="s-search-result" data-asin="B000000003">'
    '<h2><span>No Price Pads</span></h2>'
    '</div>'
    '<div data-component-type="s-search-result" data-asin="B000000004">'
    '<span>No title here</span>'
    '</div>'
    '<div data-asin="B000000001"><p>duplicate outside component type</p></div>'
    '</body></html>'
)


# ── manifest and declarations ─────────────────────────────────────────────────


def test_manifest_tools_and_cli_declarations():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == sorted(["parts_status", "parts_search", "parts_links"])
    for tool in module.plugin.tools:
        assert tool.toolset == "parts"
        assert tool.summary and "\n" not in tool.summary
        assert tool.description.strip()
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: auto-parts-desk" in text
    assert "manifest_version: 2" in text
    assert "kind: standalone" in text
    assert "version: 0.1.0" in text
    assert "author: Akita Labs" in text
    assert "license: MIT" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert (
        "homepage: https://github.com/AkitaLabsInc/eva-market/tree/main/plugins/auto-parts-desk"
        in text
    )
    block = text.split("provides_tools:", 1)[1].split("provides_hooks:", 1)[0]
    declared = [
        line.strip()[2:].strip()
        for line in block.splitlines()
        if line.strip().startswith("- ")
    ]
    assert sorted(declared) == names
    assert "provides_hooks: []" in text
    assert "provides_middleware: []" in text
    assert "request_timeout_seconds:" in text
    assert "cache_ttl_seconds:" in text
    assert "tags:" in text
    cli_names = {
        ext.name
        for ext in module.plugin.extensions
        if type(ext).__name__ == "CliCommand"
    }
    assert {"parts", "parts status", "parts search", "parts links"} <= cli_names


# ── status ────────────────────────────────────────────────────────────────────


def test_status_markets_retailers_caveats_no_network(tmp_path, monkeypatch):
    store = submodule("store")

    def no_network(*args, **kwargs):
        raise AssertionError("status must not call the network")

    monkeypatch.setattr(store.PartsDesk, "_fetch_html", no_network)
    result = store.PartsDesk(_services(tmp_path)).status()
    assert result["ok"] is True
    assert result["plugin"] == "auto-parts-desk"
    assert result["toolset"] == "parts"
    assert result["verified_on"] == "2027-01-02"
    markets = {item["market"]: item for item in result["markets"]}
    assert set(markets) == {"ca", "com"}
    assert markets["ca"]["retailer"] == "Amazon.ca"
    assert markets["ca"]["currency_default"] == "CAD"
    assert markets["com"]["retailer"] == "Amazon.com"
    assert markets["com"]["currency_default"] == "USD"
    retailers = {item["retailer"]: item for item in result["retailers"]}
    for name in (
        "Amazon.ca",
        "Amazon.com",
        "eBay.ca",
        "eBay.com",
        "RockAuto",
        "AutoZone",
        "NAPA Canada",
        "O'Reilly Auto Parts",
        "Canadian Tire",
        "PartSource",
    ):
        assert name in retailers
        assert retailers[name]["url_pattern"].startswith("https://")
    assert "PartsAvatar" not in " ".join(retailers)
    assert "No free, keyless OEM part-catalog API" in result["no_free_oem_api"]
    assert any("403/429/503" in caveat for caveat in result["caveats"])
    assert "not affiliated with Amazon" in result["amazon_tos"]
    assert result["limits"]["max_results_per_market"] == 10
    assert result["limits"]["timeout_seconds"] == 20
    assert result["limits"]["cache_ttl_seconds"] == 120
    assert result["capabilities"]["default_market"] == "both"

    tuned = store.PartsDesk(
        _services(tmp_path, request_timeout_seconds=7, cache_ttl_seconds=0)
    ).status()
    assert tuned["limits"]["timeout_seconds"] == 7
    assert tuned["limits"]["cache_ttl_seconds"] == 0


# ── parser ────────────────────────────────────────────────────────────────────


def test_parse_real_amazon_blocks():
    store = submodule("store")
    html = _html()
    ca = {item["asin"]: item for item in store.parse_amazon_results(html, "ca")}
    assert {"B0FJ31QYFT", "B0GXQW7CLR", "B0F4XR9CJ4", "B00JGRQAJI"} <= set(ca)
    first = ca["B0FJ31QYFT"]
    assert first["market"] == "ca"
    assert first["title"].startswith("MOTEX Front Brake Pads BFC1539")
    assert first["price"] == 37.99
    assert first["currency"] == "CAD"  # "$37.99" defaults to market currency
    assert first["rating"] == 4.6
    assert first["review_count"] == 424
    assert first["url"] == "https://www.amazon.ca/dp/B0FJ31QYFT"

    no_rating = ca["B0GXQW7CLR"]
    assert no_rating["price"] == 54.54
    assert no_rating["rating"] is None
    assert no_rating["review_count"] is None

    organic = ca["B0F4XR9CJ4"]
    assert organic["title"].startswith("TOVASTY Rear Carbon Ceramic Brake Pads")
    assert organic["price"] == 30.99
    assert organic["rating"] == 4.4
    assert organic["review_count"] == 442

    com = {item["asin"]: item for item in store.parse_amazon_results(html, "com")}
    explicit_cad = com["B00JGRQAJI"]
    assert explicit_cad["market"] == "com"
    assert explicit_cad["price"] == 48.9
    assert explicit_cad["currency"] == "CAD"  # "CAD 48.90" parsed explicitly
    assert explicit_cad["rating"] == 4.7
    assert explicit_cad["review_count"] == 136
    assert explicit_cad["url"] == "https://www.amazon.com/dp/B00JGRQAJI"


def test_parse_minimal_blocks_filters_bad_and_dedupes():
    store = submodule("store")
    results = store.parse_amazon_results(MINIMAL, "ca")
    assert [item["asin"] for item in results] == [
        "B000000001",
        "B000000002",
        "B000000003",
    ]
    first, second, third = results
    assert first["title"] == "Test Ceramic Brake Pad Set"
    assert first["price"] == 12.34 and first["currency"] == "CAD"
    assert first["rating"] == 4.2 and first["review_count"] == 1234
    assert second["price"] == 88.05 and second["currency"] == "CAD"
    assert second["rating"] is None
    assert third["price"] is None and third["currency"] is None and third["url"].endswith("/dp/B000000003")

    # Duplicate ASIN blocks collapse to the first occurrence.
    doubled = store.parse_amazon_results(MINIMAL + MINIMAL, "ca")
    assert [item["asin"] for item in doubled] == [item["asin"] for item in results]

    with pytest.raises(store.PartsError) as excinfo:
        store.parse_amazon_results(MINIMAL, "uk")
    assert excinfo.value.reason == "invalid_market"


def test_parse_localized_price_numbers():
    store = submodule("store")
    html = (
        '<div data-component-type="s-search-result" data-asin="B000000009">'
        '<h2><span>Comma Decimal Pads</span></h2>'
        '<span class="a-price"><span class="a-offscreen">48,90 $</span></span>'
        '</div>'
        '<div data-component-type="s-search-result" data-asin="B000000010">'
        '<h2><span>Thousands Pads</span></h2>'
        '<span class="a-price"><span class="a-offscreen">CAD 1.234,56</span></span>'
        '</div>'
    )
    results = store.parse_amazon_results(html, "ca")
    assert results[0]["price"] == 48.9 and results[0]["currency"] == "CAD"
    assert results[1]["price"] == 1234.56 and results[1]["currency"] == "CAD"


# ── search ────────────────────────────────────────────────────────────────────


def test_search_fake_fetcher_normalizes_limits_and_caches(tmp_path):
    store = submodule("store")
    fetcher = FakeFetcher({CA_URL: _html(), COM_URL: _html()})
    clock = [1_800_000_000.0]
    desk = store.PartsDesk(_services(tmp_path), fetcher=fetcher, clock=lambda: clock[0])

    result = desk.search("brake pads", market="both", limit=2)
    assert result["ok"] is True
    assert result["query"] == "brake pads"
    assert result["market"] == "both"
    assert result["markets"] == ["ca", "com"]
    assert result["limit"] == 2
    assert result["count"] == 4
    assert result["counts"] == {"ca": 2, "com": 2}
    assert [item["market"] for item in result["results"]] == ["ca", "ca", "com", "com"]
    assert result["partial"] is False and result["errors"] == []
    assert result["search_urls"] == {"ca": CA_URL, "com": COM_URL}
    assert result["retrieved_at"] == store.iso_utc(1_800_000_000.0)
    assert all(item["url"].startswith("https://www.amazon.") for item in result["results"])

    assert len(fetcher.calls) == 2
    first_url, first_headers = fetcher.calls[0]
    assert first_url == CA_URL
    assert first_headers["User-Agent"].startswith("Mozilla/5.0")
    assert first_headers["Accept-Language"].startswith("en-CA")
    assert fetcher.calls[1][1]["Accept-Language"].startswith("en-US")

    # Second call is served from the in-process cache (no extra fetch).
    again = desk.search("brake pads", market="both", limit=2)
    assert again["count"] == 4
    assert len(fetcher.calls) == 2

    # Expiry uses the injected clock.
    clock[0] += 121
    desk.search("brake pads", market="both", limit=2)
    assert len(fetcher.calls) == 4


def test_search_filters_limit_clamp_single_market_and_cache_disabled(tmp_path):
    store = submodule("store")
    fetcher = FakeFetcher({CA_URL: _html(), COM_URL: _html()})
    desk = store.PartsDesk(_services(tmp_path), fetcher=fetcher)

    filtered = desk.search("brake pads", market="ca", limit=10, min_price=50, max_price=60)
    assert filtered["count"] == 1
    assert filtered["results"][0]["asin"] == "B0GXQW7CLR"
    assert filtered["results"][0]["price"] == 54.54
    assert filtered["counts"] == {"ca": 1}
    assert any("no currency conversion" in note for note in filtered["notes"])

    clamped_high = desk.search("brake pads", market="com", limit=99)
    assert clamped_high["limit"] == 10
    assert clamped_high["markets"] == ["com"]
    assert clamped_high["search_urls"] == {"com": COM_URL}
    assert all(item["market"] == "com" for item in clamped_high["results"])
    assert any("CAD-localized" in note for note in clamped_high["notes"])

    clamped_low = desk.search("brake pads", market="ca", limit=0)
    assert clamped_low["limit"] == 1

    # Synthetic HTML: items with no parsed price are dropped when a filter is set.
    store.clear_cache()
    synthetic_fetcher = FakeFetcher({CA_URL: MINIMAL})
    synthetic = store.PartsDesk(_services(tmp_path), fetcher=synthetic_fetcher)
    priced = synthetic.search("brake pads", market="ca", limit=10, max_price=50)
    assert [item["asin"] for item in priced["results"]] == ["B000000001"]
    unfiltered = synthetic.search("brake pads", market="ca", limit=10)
    assert [item["asin"] for item in unfiltered["results"]] == [
        "B000000001",
        "B000000002",
        "B000000003",
    ]

    # cache_ttl_seconds = 0 disables the cache.
    store.clear_cache()
    no_cache_fetcher = FakeFetcher({CA_URL: _html()})
    no_cache = store.PartsDesk(
        _services(tmp_path, cache_ttl_seconds=0), fetcher=no_cache_fetcher
    )
    no_cache.search("brake pads", market="ca", limit=1)
    no_cache.search("brake pads", market="ca", limit=1)
    assert len(no_cache_fetcher.calls) == 2


def test_search_no_results_is_not_an_error(tmp_path):
    store = submodule("store")
    fetcher = FakeFetcher({CA_URL: "<html><body>No results here</body></html>"})
    result = store.PartsDesk(_services(tmp_path), fetcher=fetcher).search(
        "zzzzqq", market="ca"
    )
    assert result["ok"] is True
    assert result["count"] == 0 and result["results"] == []
    assert result["partial"] is False and result["errors"] == []
    assert any("No listings were parsed" in note for note in result["notes"])


def test_search_validation_errors(tmp_path):
    store = submodule("store")
    desk = store.PartsDesk(_services(tmp_path), fetcher=FakeFetcher({}))
    for kwargs, reason in (
        ({"query": "   "}, "invalid_query"),
        ({"query": "x" * 201}, "invalid_query"),
        ({"query": "pads", "market": "uk"}, "invalid_market"),
        ({"query": "pads", "min_price": -1}, "invalid_price"),
        ({"query": "pads", "max_price": "abc"}, "invalid_price"),
        ({"query": "pads", "min_price": 50, "max_price": 10}, "invalid_price_range"),
    ):
        with pytest.raises(store.PartsError) as excinfo:
            desk.search(**kwargs)
        assert excinfo.value.reason == reason


# ── failure contracts (tools return ToolError, never raise) ──────────────────


def test_all_markets_fail_returns_toolerror_with_search_urls(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")

    def fake_urlopen(request, timeout=None):
        raise _http_error(request.full_url, 503)

    monkeypatch.setattr(store.urllib.request, "urlopen", fake_urlopen)
    result = tools.search(_services(tmp_path, cache_ttl_seconds=0), tools.SearchParams(query="brake pads"))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "amazon_unavailable"
    assert result.details["search_urls"] == {"ca": CA_URL, "com": COM_URL}
    errors = result.details["errors"]
    assert {error["market"] for error in errors} == {"ca", "com"}
    assert all(error["reason"] == "unavailable" for error in errors)
    assert "https://www.amazon.ca/s?k=brake+pads" in result.message


def test_captcha_page_is_reported_as_blocked(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    challenge = "<html><body><script>var x='bm-verify';</script>Please verify</body></html>"

    def fake_urlopen(request, timeout=None):
        return FakeResponse(challenge)

    monkeypatch.setattr(store.urllib.request, "urlopen", fake_urlopen)
    result = tools.search(
        _services(tmp_path, cache_ttl_seconds=0),
        tools.SearchParams(query="brake pads", market="ca"),
    )
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "amazon_unavailable"
    assert result.details["errors"][0]["reason"] == "blocked"
    assert result.details["search_urls"] == {"ca": CA_URL}


def test_partial_market_failure_returns_results_and_errors(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    html = _html()

    def fake_urlopen(request, timeout=None):
        if "amazon.ca" in request.full_url:
            raise _http_error(request.full_url, 403)
        return FakeResponse(html)

    monkeypatch.setattr(store.urllib.request, "urlopen", fake_urlopen)
    result = tools.search(
        _services(tmp_path, cache_ttl_seconds=0),
        tools.SearchParams(query="brake pads", limit=2),
    )
    assert isinstance(result, dict)
    assert result["partial"] is True
    assert len(result["errors"]) == 1
    assert result["errors"][0]["market"] == "ca"
    assert result["errors"][0]["reason"] == "blocked"
    assert result["errors"][0]["search_url"] == CA_URL
    assert result["count"] == 2
    assert all(item["market"] == "com" for item in result["results"])
    assert result["search_urls"] == {"ca": CA_URL, "com": COM_URL}
    assert any("Some markets failed" in note for note in result["notes"])


def test_network_error_and_gzip_and_default_headers(tmp_path, monkeypatch):
    store = submodule("store")
    captured = {}

    def fake_urlopen(request, timeout=None):
        captured["url"] = request.full_url
        captured["headers"] = {key.lower(): value for key, value in request.header_items()}
        captured["timeout"] = timeout
        body = gzip.compress(_html().encode("utf-8"))
        return FakeResponse(body, headers={"Content-Encoding": "gzip"})

    monkeypatch.setattr(store.urllib.request, "urlopen", fake_urlopen)
    result = store.PartsDesk(_services(tmp_path, cache_ttl_seconds=0)).search(
        "brake pads", market="ca", limit=1
    )
    assert captured["url"] == CA_URL
    assert captured["timeout"] == 20.0
    assert captured["headers"]["user-agent"].startswith("Mozilla/5.0")
    assert captured["headers"]["accept-language"].startswith("en-CA")
    assert result["results"][0]["asin"] == "B0FJ31QYFT"
    assert result["results"][0]["price"] == 37.99

    def failing_urlopen(request, timeout=None):
        raise urllib.error.URLError("offline")

    monkeypatch.setattr(store.urllib.request, "urlopen", failing_urlopen)
    tools = submodule("tools")
    failed = tools.search(
        _services(tmp_path, cache_ttl_seconds=0),
        tools.SearchParams(query="brake pads", market="com"),
    )
    assert isinstance(failed, ToolError)
    assert failed.details["reason"] == "amazon_unavailable"
    assert failed.details["errors"][0]["reason"] == "network"


def test_handler_boundary_never_raises(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")

    services = _services(tmp_path)

    missing = tools.links(services, tools.LinksParams())
    assert isinstance(missing, ToolError) and missing.details["reason"] == "missing_query"
    bad_year = tools.links(services, tools.LinksParams(query="brake pads", year=1800))
    assert isinstance(bad_year, ToolError) and bad_year.details["reason"] == "invalid_year"

    def boom(self, *args, **kwargs):
        raise RuntimeError("unexpected boom")

    monkeypatch.setattr(store.PartsDesk, "status", boom)
    failed = tools.status(services)
    assert isinstance(failed, ToolError)
    assert failed.details["reason"] == "error"
    assert "RuntimeError" in failed.message


# ── links ─────────────────────────────────────────────────────────────────────


def test_links_part_number_with_vehicle_and_query_only(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")

    def no_network(*args, **kwargs):
        raise AssertionError("parts_links must not fetch anything")

    monkeypatch.setattr(store.urllib.request, "urlopen", no_network)
    services = _services(tmp_path)

    result = tools.links(
        services,
        tools.LinksParams(part_number="MKD658", year=2018, make="Toyota", model="Camry"),
    )
    assert isinstance(result, dict)
    assert result["ok"] is True
    assert result["keyword"] == "MKD658 2018 Toyota Camry"
    assert result["vehicle"] == {"year": 2018, "make": "Toyota", "model": "Camry"}
    assert result["count"] == 10
    encoded = urllib.parse.quote_plus("MKD658 2018 Toyota Camry")
    urls = {item["retailer"]: item["url"] for item in result["links"]}
    assert list(urls) == [
        "Amazon.ca",
        "Amazon.com",
        "eBay.ca",
        "eBay.com",
        "RockAuto",
        "AutoZone",
        "NAPA Canada",
        "O'Reilly Auto Parts",
        "Canadian Tire",
        "PartSource",
    ]
    assert urls["Amazon.ca"] == f"https://www.amazon.ca/s?k={encoded}"
    assert urls["Amazon.com"] == f"https://www.amazon.com/s?k={encoded}"
    assert urls["eBay.ca"] == f"https://www.ebay.ca/sch/i.html?_nkw={encoded}"
    assert urls["eBay.com"] == f"https://www.ebay.com/sch/i.html?_nkw={encoded}"
    assert urls["RockAuto"] == "https://www.rockauto.com/en/partsearch/?partnum=MKD658"
    assert urls["AutoZone"] == f"https://www.autozone.com/searchresult?searchText={encoded}"
    assert urls["NAPA Canada"] == f"https://www.napacanada.com/en/search?text={encoded}"
    assert urls["O'Reilly Auto Parts"] == f"https://www.oreillyauto.com/search?q={encoded}"
    assert urls["Canadian Tire"] == f"https://www.canadiantire.ca/en/search-results.html?q={encoded}"
    assert urls["PartSource"] == f"https://www.partsource.ca/search?q={encoded}"
    assert any("PartsAvatar" in note for note in result["notes"])

    query_only = tools.links(services, tools.LinksParams(query="brake pads"))
    assert query_only["keyword"] == "brake pads"
    q_urls = {item["retailer"]: item["url"] for item in query_only["links"]}
    assert q_urls["RockAuto"] == "https://www.rockauto.com/en/catalog/"

    with_vehicle = tools.links(
        services,
        tools.LinksParams(query="brake pads", year=2018, make="Toyota", model="Camry"),
    )
    v_urls = {item["retailer"]: item["url"] for item in with_vehicle["links"]}
    assert v_urls["RockAuto"] == "https://www.rockauto.com/en/catalog/toyota,2018,camry"
    assert with_vehicle["keyword"] == "brake pads 2018 Toyota Camry"

    make_only = tools.links(
        services, tools.LinksParams(part_number="1A0124", make="Land Rover")
    )
    m_urls = {item["retailer"]: item["url"] for item in make_only["links"]}
    assert m_urls["RockAuto"] == "https://www.rockauto.com/en/partsearch/?partnum=1A0124"
    make_only_query = tools.links(services, tools.LinksParams(query="air filter", make="Land Rover"))
    assert {i["retailer"]: i["url"] for i in make_only_query["links"]}["RockAuto"] == (
        "https://www.rockauto.com/en/catalog/land%20rover"
    )

    year_make = tools.links(services, tools.LinksParams(query="pads", year=2020, make="Ford"))
    assert {i["retailer"]: i["url"] for i in year_make["links"]}["RockAuto"] == (
        "https://www.rockauto.com/en/catalog/ford,2020"
    )


# ── CLI ───────────────────────────────────────────────────────────────────────


def test_cli_status_links_and_errors(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    services = _services(tmp_path)
    ctx = CliContext(plugin_id="auto-parts-desk", services=services)

    root = _cli_handler(module, "parts")(ctx, {})
    assert root.status == 0 and "Usage: eva parts" in root.text

    status = _cli_handler(module, "parts status")(ctx, {"json": False})
    assert status.status == 0
    assert "Auto Parts Desk 0.1.0" in status.text
    assert "Amazon.ca" in status.text and "Amazon.com" in status.text

    status_json = _cli_handler(module, "parts status")(ctx, {"json": True})
    assert status_json.status == 0
    assert json.loads(status_json.text)["plugin"] == "auto-parts-desk"

    links = _cli_handler(module, "parts links")(
        ctx,
        {
            "value": None,
            "part_number": "MKD658",
            "query": None,
            "year": 2018,
            "make": "Toyota",
            "model": "Camry",
            "json": False,
        },
    )
    assert links.status == 0
    assert "RockAuto" in links.text
    assert "https://www.rockauto.com/en/partsearch/?partnum=MKD658" in links.text

    links_json = _cli_handler(module, "parts links")(
        ctx,
        {
            "value": "brake pads",
            "part_number": None,
            "query": None,
            "year": None,
            "make": None,
            "model": None,
            "json": True,
        },
    )
    assert links_json.status == 0
    payload = json.loads(links_json.text)
    assert payload["keyword"] == "brake pads" and payload["count"] == 10

    missing = _cli_handler(module, "parts links")(
        ctx,
        {
            "value": None,
            "part_number": None,
            "query": None,
            "year": None,
            "make": None,
            "model": None,
            "json": False,
        },
    )
    assert missing.status == 1 and missing.text.startswith("✗")

    bad_year = _cli_handler(module, "parts links")(
        ctx,
        {
            "value": "brake pads",
            "part_number": None,
            "query": None,
            "year": 1800,
            "make": None,
            "model": None,
            "json": False,
        },
    )
    assert bad_year.status == 1 and bad_year.text.startswith("✗")
    assert "year" in bad_year.text

    no_query = _cli_handler(module, "parts search")(
        ctx,
        {
            "value": None,
            "query": None,
            "market": None,
            "limit": None,
            "min_price": None,
            "max_price": None,
            "json": False,
        },
    )
    assert no_query.status == 1 and no_query.text.startswith("✗")


def test_cli_search_success_and_failure(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    html = _html()

    def fake_urlopen(request, timeout=None):
        return FakeResponse(html)

    monkeypatch.setattr(store.urllib.request, "urlopen", fake_urlopen)
    services = _services(tmp_path, cache_ttl_seconds=0)
    ctx = CliContext(plugin_id="auto-parts-desk", services=services)

    ok = _cli_handler(module, "parts search")(
        ctx,
        {
            "value": "brake pads",
            "query": None,
            "market": "ca",
            "limit": 2,
            "min_price": None,
            "max_price": None,
            "json": False,
        },
    )
    assert ok.status == 0
    assert "Amazon search for 'brake pads'" in ok.text
    assert "https://www.amazon.ca/dp/" in ok.text

    ok_json = _cli_handler(module, "parts search")(
        ctx,
        {
            "value": None,
            "query": "brake pads",
            "market": "ca",
            "limit": 1,
            "min_price": None,
            "max_price": None,
            "json": True,
        },
    )
    assert ok_json.status == 0
    payload = json.loads(ok_json.text)
    assert payload["count"] == 1 and payload["results"][0]["market"] == "ca"

    bad_range = _cli_handler(module, "parts search")(
        ctx,
        {
            "value": "brake pads",
            "query": None,
            "market": "ca",
            "limit": 1,
            "min_price": 50,
            "max_price": 10,
            "json": False,
        },
    )
    assert bad_range.status == 1 and bad_range.text.startswith("✗")

    def failing_urlopen(request, timeout=None):
        raise _http_error(request.full_url, 403)

    monkeypatch.setattr(store.urllib.request, "urlopen", failing_urlopen)
    failed = _cli_handler(module, "parts search")(
        ctx,
        {
            "value": "brake pads",
            "query": None,
            "market": "both",
            "limit": 1,
            "min_price": None,
            "max_price": None,
            "json": False,
        },
    )
    assert failed.status == 1 and failed.text.startswith("✗")
    assert "amazon.ca" in failed.text


# ── TestHost integration ─────────────────────────────────────────────────────


def test_testhost_tool_calls(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    html = _html()

    def fake_urlopen(request, timeout=None):
        return FakeResponse(html)

    monkeypatch.setattr(store.urllib.request, "urlopen", fake_urlopen)
    with TestHost(
        module.plugin,
        services=_fake_services(tmp_path, cache_ttl_seconds=0),
        plugin_id="auto-parts-desk",
    ) as host:
        status = host.call_tool("parts_status", {})
        assert status["plugin"] == "auto-parts-desk"

        search = host.call_tool("parts_search", {"query": "brake pads", "market": "ca", "limit": 3})
        assert search["count"] == 3
        assert search["results"][0]["url"].startswith("https://www.amazon.ca/dp/")

        links = host.call_tool("parts_links", {"query": "brake pads", "make": "Honda", "model": "Civic"})
        assert links["count"] == 10
        assert links["keyword"] == "brake pads Honda Civic"

        error = host.call_tool("parts_links", {})
        assert isinstance(error, ToolError)
        assert error.details["reason"] == "missing_query"
