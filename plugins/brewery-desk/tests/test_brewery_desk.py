"""Brewery Desk tests: manifest, normalization, tools, fetch_json, CLI and TestHost (offline)."""

from __future__ import annotations

import copy
import io
import json
import urllib.error
import urllib.parse
from datetime import datetime, timezone

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from brewery_desk_test_support import ROOT, load_package, submodule

NOW = datetime(2027, 1, 2, 12, 0, tzinfo=timezone.utc)
UA = "EvaBreweryDesk/0.1 (contact@example.invalid)"


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _query(url: str) -> dict[str, list[str]]:
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)


class FakeFetcher:
    """Route URLs by substring; records every requested URL."""

    def __init__(self, routes):
        self.routes = list(routes)
        self.calls: list[str] = []

    def __call__(self, url, timeout=None):
        self.calls.append(url)
        for key, value in self.routes:
            if key in url:
                if isinstance(value, Exception):
                    raise value
                return copy.deepcopy(value)
        raise AssertionError(f"unexpected URL: {url}")


class FakeResponse:
    def __init__(self, body: bytes, url: str | None = None):
        self._body = body
        self._url = url

    def read(self, n=-1):
        if n is None or n < 0:
            return self._body
        return self._body[:n]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def geturl(self):
        return self._url


ROW_ANTLA = {
    "id": "ae7b3174-8be8-4d53-a3a5-9b8240970eea",
    "name": "'s Antla Brauwirtshaus",
    "brewery_type": "brewpub",
    "address_1": "Amtsgerichtsstraße 21",
    "address_2": None,
    "address_3": None,
    "city": "Kronach",
    "state_province": "Bayern",
    "postal_code": "96317",
    "country": "Germany",
    "longitude": 11.324259,
    "latitude": 50.2418256,
    "phone": "+49 9261 5045950",
    "website_url": "http://www.antla.de",
    "state": "Bayern",
    "street": "Amtsgerichtsstraße 21",
}

ROW_TORONTO_1 = {
    "id": "11111111-1111-4111-8111-111111111111",
    "name": "3 Brewers",
    "brewery_type": "brewpub",
    "address_1": "275 Yonge St",
    "address_2": None,
    "address_3": None,
    "city": "Toronto",
    "state_province": "Ontario",
    "postal_code": "M5B 1N8",
    "country": "Canada",
    "longitude": -79.3802,
    "latitude": 43.6532,
    "phone": "4165550100",
    "website_url": "https://3brewers.example",
    "state": "Ontario",
    "street": "275 Yonge St",
}

ROW_TORONTO_2 = {
    "id": "22222222-2222-4222-8222-222222222222",
    "name": "Amsterdam Barrel House",
    "brewery_type": "brewpub",
    "address_1": "24 Tank House Lane",
    "address_2": None,
    "address_3": None,
    "city": "Toronto",
    "state_province": "Ontario",
    "postal_code": "M5A 3C4",
    "country": "Canada",
    "longitude": -79.3611,
    "latitude": 43.6505,
    "phone": None,
    "website_url": None,
    "state": "Ontario",
    "street": "24 Tank House Lane",
}

ROW_DOG_CLOSED = {
    "id": "78c50e54-34e3-415d-9574-ac0cc0505113",
    "name": "Dog & Pony Alehouse and Grill",
    "brewery_type": "closed",
    "address_1": "351 Park Ave N",
    "address_2": None,
    "address_3": None,
    "city": "Renton",
    "state_province": "Washington",
    "postal_code": "98057-5716",
    "country": "United States",
    "longitude": -122.2023129,
    "latitude": 47.48758261,
    "phone": "4252548080",
    "website_url": "http://www.thedogandpony.com",
    "state": "Washington",
    "street": "351 Park Ave N",
}

ROW_DOG_TAPROOM = {
    "id": "b29882fe-e037-4e4a-a164-eb76723893ac",
    "name": "Dog and Pony Brewing Company",
    "brewery_type": "taproom",
    "address_1": "5427 Binder Rd",
    "address_2": None,
    "address_3": None,
    "city": "Cashmere",
    "state_province": "Washington",
    "postal_code": "98815-9690",
    "country": "United States",
    "longitude": -120.47773889783,
    "latitude": 47.508453646467,
    "phone": "5092640800",
    "website_url": "https://www.facebook.com/DogAndPonybrewing",
    "state": "Washington",
    "street": "5427 Binder Rd",
}

ROW_DOG_REGIONAL = {
    "id": "33333333-3333-4333-8333-333333333333",
    "name": "Dogfish Head Craft Brewery",
    "brewery_type": "regional",
    "address_1": "6 Cannery Village Center",
    "address_2": None,
    "address_3": None,
    "city": "Milton",
    "state_province": "Delaware",
    "postal_code": "19968",
    "country": "United States",
    "longitude": -75.3111,
    "latitude": 38.7776,
    "phone": "3026841000",
    "website_url": "https://www.dogfish.com",
    "state": "Delaware",
    "street": "6 Cannery Village Center",
}

ROW_DETAIL = copy.deepcopy(ROW_ANTLA)
ROW_DETAIL["address_2"] = "Hinterhaus"
ROW_DETAIL["address_3"] = "Eingang B"
ROW_DETAIL["phone"] = "+49 9261 5045950"
ROW_DETAIL["latitude"] = 50.2418256
ROW_DETAIL["longitude"] = 11.324259


# ── manifest and declarations ─────────────────────────────────────────────────


def test_manifest_tools_and_cli_declarations():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == sorted(["brewery_status", "brewery_search", "brewery_detail", "brewery_types"])
    assert len(names) == 4
    for tool in module.plugin.tools:
        assert tool.toolset == "brewery"
        assert tool.summary and "\n" not in tool.summary
        assert tool.description.strip()
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: brewery-desk" in text
    assert "label: Brewery Desk" in text
    assert "kind: standalone" in text
    assert "manifest_version: 2" in text
    assert "version: 0.1.0" in text
    assert "author: Akita Labs" in text
    assert "license: MIT" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert (
        "homepage: https://github.com/AkitaLabsInc/eva-market/tree/main/plugins/brewery-desk"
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
    cli_names = {
        ext.name for ext in module.plugin.extensions if type(ext).__name__ == "CliCommand"
    }
    assert {
        "brewery",
        "brewery status",
        "brewery search",
        "brewery detail",
        "brewery types",
    } <= cli_names


# ── status and types ──────────────────────────────────────────────────────────


def test_status_reports_source_coverage_and_caveats_without_network(tmp_path, monkeypatch):
    store = submodule("store")
    monkeypatch.setattr(store, "_utc_now", lambda: NOW)

    def no_network(*args, **kwargs):
        raise AssertionError("status must not use the network")

    monkeypatch.setattr(store, "fetch_json", no_network)
    result = store.status(_services(tmp_path))
    assert result["ok"] is True
    assert result["plugin"] == "brewery-desk"
    assert result["source"] == "Open Brewery DB"
    assert result["keyless"] is True
    assert result["verified_on"] == "2027-01-02"
    assert result["timeout_seconds"] == 20
    assert result["coverage"]["dataset_total_verified"] == 12875
    assert "65.8%" in result["coverage"]["us_share"]
    assert "Uneven" in result["coverage"]["international"]
    assert "not a bar or cafe" in result["coverage"]["scope"]
    assert "no sign-ups" in result["rate_limits"].lower()
    assert "x-ratelimit-limit: 120" in result["rate_limits"]
    assert "MIT" in result["licensing"]
    joined = " ".join(result["caveats"])
    assert "Community-maintained" in joined
    assert "verify before travelling" in joined
    assert "Responsible enjoyment" in joined
    assert "bar or cafe" in joined
    assert "full state/province name" in joined
    assert "invalid_filter" in " ".join(result["rate_limit_notes"])
    assert "drinking and driving" in result["responsible_use"]
    assert "meta" in result["endpoints"]

    fallback = store.status(_services(tmp_path, request_timeout_seconds="oops"))
    assert fallback["timeout_seconds"] == 20


def test_types_lists_documented_and_live_observed_values(tmp_path, monkeypatch):
    store = submodule("store")
    monkeypatch.setattr(
        store,
        "fetch_json",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("types must not use the network")),
    )
    result = store.types(_services(tmp_path))
    values = [item["value"] for item in result["types"]]
    assert result["count"] == len(values) == 13
    for expected in (
        "micro",
        "nano",
        "regional",
        "brewpub",
        "large",
        "planning",
        "bar",
        "contract",
        "proprietor",
        "closed",
        "taproom",
        "cidery",
        "beergarden",
    ):
        assert expected in values
    assert values[:10] == result["documented_filter_values"]
    assert result["extra_observed_values"] == ["taproom", "cidery", "beergarden"]
    by_value = {item["value"]: item for item in result["types"]}
    assert by_value["large"]["deprecated"] is True
    assert by_value["bar"]["deprecated"] is True
    assert by_value["micro"]["deprecated"] is False
    assert by_value["micro"]["documented"] is True
    assert by_value["taproom"]["documented"] is False
    assert "dataset" in by_value["taproom"]["description"]
    assert any("invalid_type" in note for note in result["notes"])


# ── search ────────────────────────────────────────────────────────────────────


def test_search_query_only_uses_search_endpoint(tmp_path, monkeypatch):
    store = submodule("store")
    monkeypatch.setattr(store, "_utc_now", lambda: NOW)
    fake = FakeFetcher(
        [
            (
                "/v1/breweries/search",
                [ROW_DOG_CLOSED, ROW_DOG_TAPROOM, ROW_DOG_REGIONAL],
            )
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.search(_services(tmp_path), query="Dog", limit=2)
    assert len(fake.calls) == 1
    url = fake.calls[0]
    assert url.startswith("https://api.openbrewerydb.org/v1/breweries/search?")
    params = _query(url)
    assert params == {"query": ["Dog"], "per_page": ["3"], "page": ["1"]}
    assert result["endpoint"] == "search"
    assert result["filters"] == {"query": "Dog"}
    assert result["count"] == 2
    assert result["limit"] == 2
    assert result["has_more"] is True
    assert [row["name"] for row in result["results"]] == [
        "Dog & Pony Alehouse and Grill",
        "Dog and Pony Brewing Company",
    ]
    first = result["results"][0]
    assert first == {
        "id": "78c50e54-34e3-415d-9574-ac0cc0505113",
        "name": "Dog & Pony Alehouse and Grill",
        "type": "closed",
        "address": "351 Park Ave N",
        "city": "Renton",
        "state": "Washington",
        "postal": "98057-5716",
        "country": "United States",
        "lat": 47.48758261,
        "lon": -122.2023129,
        "phone": "4252548080",
        "website": "http://www.thedogandpony.com",
    }
    assert any("Showing the first 2" in note for note in result["notes"])
    assert any("Community-maintained" in note for note in result["notes"])


def test_search_list_filters_normalizes_and_reports_no_more(tmp_path, monkeypatch):
    store = submodule("store")
    monkeypatch.setattr(store, "_utc_now", lambda: NOW)
    fake = FakeFetcher(
        [
            (
                "/v1/breweries?",
                [ROW_TORONTO_1, ROW_TORONTO_2],
            )
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.search(
        _services(tmp_path),
        city="Toronto",
        country="Canada",
        brewery_type="brewpub",
        limit=2,
    )
    url = fake.calls[0]
    assert url.startswith("https://api.openbrewerydb.org/v1/breweries?")
    params = _query(url)
    assert params == {
        "by_city": ["Toronto"],
        "by_country": ["Canada"],
        "by_type": ["brewpub"],
        "per_page": ["3"],
        "page": ["1"],
    }
    assert result["endpoint"] == "list"
    assert result["filters"] == {"city": "Toronto", "country": "Canada", "type": "brewpub"}
    assert result["count"] == 2
    assert result["has_more"] is False
    assert result["results"][0] == {
        "id": "11111111-1111-4111-8111-111111111111",
        "name": "3 Brewers",
        "type": "brewpub",
        "address": "275 Yonge St",
        "city": "Toronto",
        "state": "Ontario",
        "postal": "M5B 1N8",
        "country": "Canada",
        "lat": 43.6532,
        "lon": -79.3802,
        "phone": "4165550100",
        "website": "https://3brewers.example",
    }
    assert result["results"][1]["name"] == "Amsterdam Barrel House"
    assert "phone" not in result["results"][1]
    assert "website" not in result["results"][1]
    assert result["fetched_at"] == "2027-01-02T12:00:00Z"
    assert any("Community-maintained" in note for note in result["notes"])
    assert not any("Showing the first" in note for note in result["notes"])


def test_search_combined_query_and_filters_uses_by_name(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("/v1/breweries?", [ROW_DOG_CLOSED])])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.search(
        _services(tmp_path),
        query="Dog",
        city="Renton",
        state="Washington",
        brewery_type="closed",
        postal="98057",
        limit=5,
    )
    params = _query(fake.calls[0])
    assert params["by_name"] == ["Dog"]
    assert params["by_city"] == ["Renton"]
    assert params["by_state"] == ["Washington"]
    assert params["by_type"] == ["closed"]
    assert params["by_postal"] == ["98057"]
    assert params["per_page"] == ["6"]
    assert result["endpoint"] == "list"
    assert result["filters"] == {
        "query": "Dog",
        "city": "Renton",
        "state": "Washington",
        "type": "closed",
        "postal": "98057",
    }
    assert result["count"] == 1


def test_search_empty_results_have_guidance_note(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("/v1/breweries/search", [])])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.search(_services(tmp_path), query="NoSuchBreweryXYZ")
    assert result["count"] == 0
    assert result["results"] == []
    assert result["has_more"] is False
    assert any("No breweries matched" in note for note in result["notes"])
    assert any("full state/province name" in note for note in result["notes"])


def test_search_normalization_drops_bad_values_and_falls_back_to_state(tmp_path, monkeypatch):
    store = submodule("store")
    raw = {
        "id": "44444444-4444-4444-8444-444444444444",
        "name": "Fallback Brewing",
        "brewery_type": "Micro",
        "address_1": "1 Main St",
        "address_2": "Unit 2",
        "city": "Springfield",
        "state_province": "",
        "state": "Illinois",
        "postal_code": "62701",
        "country": "United States",
        "latitude": "999",
        "longitude": "not-a-number",
        "phone": " 555  0100 ",
        "website_url": "ftp://bad.example",
    }
    fake = FakeFetcher([("/v1/breweries/search", [raw])])
    monkeypatch.setattr(store, "fetch_json", fake)
    row = store.search(_services(tmp_path), query="Fallback")["results"][0]
    assert row == {
        "id": "44444444-4444-4444-8444-444444444444",
        "name": "Fallback Brewing",
        "type": "micro",
        "address": "1 Main St",
        "city": "Springfield",
        "state": "Illinois",
        "postal": "62701",
        "country": "United States",
        "phone": "555 0100",
    }
    assert "lat" not in row and "lon" not in row and "website" not in row


@pytest.mark.parametrize(
    "kwargs",
    [
        {},
        {"query": "   "},
        {"city": "", "state": "  ", "country": None},
    ],
)
def test_search_missing_filter_and_blank_values(tmp_path, kwargs):
    store = submodule("store")
    with pytest.raises(store.BreweryError) as info:
        store.search(_services(tmp_path), **kwargs)
    assert info.value.reason == "missing_filter"


def test_search_rejects_abbreviated_state_alone(tmp_path):
    store = submodule("store")
    with pytest.raises(store.BreweryError) as info:
        store.search(_services(tmp_path), state="NY")
    assert info.value.reason == "invalid_state"


def test_search_validation_errors(tmp_path):
    store = submodule("store")
    services = _services(tmp_path)

    with pytest.raises(store.BreweryError) as info:
        store.search(services, state="NY")
    assert info.value.reason == "invalid_state"
    assert "New York" in str(info.value)

    with pytest.raises(store.BreweryError) as info:
        store.search(services, city="Toronto", state="ny")
    assert info.value.reason == "invalid_state"

    for bad_type in ("bogus", "field", "lager"):
        with pytest.raises(store.BreweryError) as info:
            store.search(services, brewery_type=bad_type)
        assert info.value.reason == "invalid_type"
        assert "micro" in str(info.value)

    for limit in (0, 26, -1, True):
        with pytest.raises(store.BreweryError) as info:
            store.search(services, city="Toronto", limit=limit)
        assert info.value.reason == "invalid_limit"

    with pytest.raises(store.BreweryError) as info:
        store.search(services, query="x" * 81)
    assert info.value.reason == "invalid_query"

    with pytest.raises(store.BreweryError) as info:
        store.search(services, query="bad\x01name")
    assert info.value.reason == "invalid_query"

    with pytest.raises(store.BreweryError) as info:
        store.search(services, city="c" * 81)
    assert info.value.reason == "invalid_city"

    with pytest.raises(store.BreweryError) as info:
        store.search(services, country="c" * 81)
    assert info.value.reason == "invalid_country"

    for bad_postal in ("!", "x", "1" * 17, "12 34 !"):
        with pytest.raises(store.BreweryError) as info:
            store.search(services, postal=bad_postal)
        assert info.value.reason == "invalid_postal"


def test_search_rejects_malformed_response(tmp_path, monkeypatch):
    store = submodule("store")
    monkeypatch.setattr(store, "fetch_json", lambda *a, **k: {"not": "a list"})
    with pytest.raises(store.BreweryError) as info:
        store.search(_services(tmp_path), city="Toronto")
    assert info.value.reason == "invalid_response"


# ── detail ────────────────────────────────────────────────────────────────────


def test_detail_normalizes_full_entry(tmp_path, monkeypatch):
    store = submodule("store")
    monkeypatch.setattr(store, "_utc_now", lambda: NOW)
    fake = FakeFetcher(
        [("/v1/breweries/ae7b3174-8be8-4d53-a3a5-9b8240970eea", ROW_DETAIL)]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.detail(_services(tmp_path), "ae7b3174-8be8-4d53-a3a5-9b8240970eea")
    assert fake.calls == [
        "https://api.openbrewerydb.org/v1/breweries/ae7b3174-8be8-4d53-a3a5-9b8240970eea"
    ]
    assert result["id"] == "ae7b3174-8be8-4d53-a3a5-9b8240970eea"
    assert result["name"] == "'s Antla Brauwirtshaus"
    assert result["type"] == "brewpub"
    assert result["address"] == "Amtsgerichtsstraße 21"
    assert result["address_2"] == "Hinterhaus"
    assert result["address_3"] == "Eingang B"
    assert result["city"] == "Kronach"
    assert result["state"] == "Bayern"
    assert result["state_province"] == "Bayern"
    assert result["postal"] == "96317"
    assert result["country"] == "Germany"
    assert result["lat"] == 50.2418256
    assert result["lon"] == 11.324259
    assert result["phone"] == "+49 9261 5045950"
    assert result["website"] == "http://www.antla.de"
    assert result["api_url"] == (
        "https://api.openbrewerydb.org/v1/breweries/ae7b3174-8be8-4d53-a3a5-9b8240970eea"
    )
    assert result["source"] == "openbrewerydb"
    assert result["fetched_at"] == "2027-01-02T12:00:00Z"
    assert len(result["notes"]) == 2
    assert any("verify" in note.lower() for note in result["notes"])


@pytest.mark.parametrize(
    "brewery_id",
    ["", "ab", "a" * 65, "bad/id", "id with space", "-leading", "trailing-", "bad?id"],
)
def test_detail_rejects_invalid_ids(tmp_path, brewery_id):
    store = submodule("store")
    with pytest.raises(store.BreweryError) as info:
        store.detail(_services(tmp_path), brewery_id)
    assert info.value.reason == "invalid_id"


def test_detail_malformed_and_not_found(tmp_path, monkeypatch):
    store = submodule("store")
    monkeypatch.setattr(store, "fetch_json", lambda *a, **k: {"name": "No id"})
    with pytest.raises(store.BreweryError) as info:
        store.detail(_services(tmp_path), "abc-123")
    assert info.value.reason == "invalid_response"

    monkeypatch.setattr(store, "fetch_json", lambda *a, **k: ["not", "an", "object"])
    with pytest.raises(store.BreweryError) as info:
        store.detail(_services(tmp_path), "abc-123")
    assert info.value.reason == "invalid_response"

    missing = store.BreweryError(
        "Open Brewery DB request failed (HTTP 404): Open Brewery DB returned an HTML page instead of JSON",
        reason="not_found",
        status=404,
    )
    monkeypatch.setattr(store, "fetch_json", lambda *a, **k: (_ for _ in ()).throw(missing))
    tools = submodule("tools")
    result = tools.handle_detail(
        _services(tmp_path),
        tools.DetailParams(id="00000000-0000-0000-0000-000000000000"),
    )
    assert isinstance(result, ToolError)
    assert result.details == {"reason": "not_found", "status": 404}


# ── fetch_json ────────────────────────────────────────────────────────────────


def test_fetch_json_sends_user_agent_and_accept(monkeypatch):
    store = submodule("store")
    seen = {}

    def fake_urlopen(request, timeout=None):
        seen["url"] = request.full_url
        seen["headers"] = dict(request.header_items())
        seen["method"] = request.get_method()
        seen["timeout"] = timeout
        return FakeResponse(b'[{"ok": true}]', url=request.full_url)

    monkeypatch.setattr(store.urllib.request, "urlopen", fake_urlopen)
    data = store.fetch_json(
        "https://api.openbrewerydb.org/v1/breweries?by_city=Toronto", timeout=12.0
    )
    assert data == [{"ok": True}]
    assert seen["url"] == "https://api.openbrewerydb.org/v1/breweries?by_city=Toronto"
    assert seen["headers"]["User-agent"] == UA
    assert seen["headers"]["Accept"] == "application/json"
    assert seen["method"] == "GET"
    assert seen["timeout"] == 12.0


@pytest.mark.parametrize(
    "url",
    [
        "http://api.openbrewerydb.org/v1/breweries",
        "https://evil.example/v1/breweries",
        "https://user:pass@api.openbrewerydb.org/v1/breweries",
        "https://api.openbrewerydb.org/",
        "https://api.openbrewerydb.org/v1/other",
        "https://openbrewerydb.org/v1/breweries",
        "",
    ],
)
def test_fetch_json_rejects_bad_urls(url):
    store = submodule("store")
    with pytest.raises(store.BreweryError) as info:
        store.fetch_json(url)
    assert info.value.reason == "invalid_url"


def test_fetch_json_detects_redirect_to_homepage(monkeypatch):
    store = submodule("store")
    requested = "https://api.openbrewerydb.org/v1/breweries?by_state=NY"

    def redirecting(request, timeout=None):
        return FakeResponse(
            b"<html><body>Open Brewery DB</body></html>",
            url="https://api.openbrewerydb.org/",
        )

    monkeypatch.setattr(store.urllib.request, "urlopen", redirecting)
    with pytest.raises(store.BreweryError) as info:
        store.fetch_json(requested)
    assert info.value.reason == "invalid_filter"
    assert "by_state" in str(info.value)
    assert "full state name" in str(info.value)

    # Same path with reordered query params is not a redirect.
    def same_path(request, timeout=None):
        return FakeResponse(
            b'[{"id": "x"}]',
            url="https://api.openbrewerydb.org/v1/breweries/search?page=1&per_page=2&query=dog",
        )

    monkeypatch.setattr(store.urllib.request, "urlopen", same_path)
    data = store.fetch_json(
        "https://api.openbrewerydb.org/v1/breweries/search?query=dog&per_page=2&page=1"
    )
    assert data == [{"id": "x"}]


def test_fetch_json_maps_http_network_size_and_json_errors(monkeypatch):
    store = submodule("store")
    url = "https://api.openbrewerydb.org/v1/breweries?by_city=Toronto"

    def raising(exc):
        def fake_urlopen(request, timeout=None):
            raise exc
        return fake_urlopen

    cases = [
        (
            urllib.error.HTTPError(url, 404, "Not Found", {}, io.BytesIO(b"<html>Not Found</html>")),
            "not_found",
            404,
            "HTML page",
        ),
        (
            urllib.error.HTTPError(url, 429, "Too Many Requests", {}, io.BytesIO(b'{"message":"slow down"}')),
            "rate_limited",
            429,
            "slow down",
        ),
        (
            urllib.error.HTTPError(url, 500, "Server Error", {}, io.BytesIO(b"")),
            "http_error",
            500,
            "HTTP 500",
        ),
        (
            urllib.error.HTTPError(url, 400, "Bad Request", {}, io.BytesIO(b'{"message":"bad filter"}')),
            "bad_request",
            400,
            "bad filter",
        ),
    ]
    for exc, reason, status, fragment in cases:
        monkeypatch.setattr(store.urllib.request, "urlopen", raising(exc))
        with pytest.raises(store.BreweryError) as info:
            store.fetch_json(url)
        assert info.value.reason == reason
        assert info.value.status == status
        assert fragment in str(info.value)

    monkeypatch.setattr(
        store.urllib.request, "urlopen", raising(urllib.error.URLError("dns failure"))
    )
    with pytest.raises(store.BreweryError) as info:
        store.fetch_json(url)
    assert info.value.reason == "network_error"

    monkeypatch.setattr(
        store.urllib.request, "urlopen", raising(TimeoutError("timed out"))
    )
    with pytest.raises(store.BreweryError) as info:
        store.fetch_json(url)
    assert info.value.reason == "network_error"

    monkeypatch.setattr(
        store.urllib.request,
        "urlopen",
        lambda request, timeout=None: FakeResponse(b"x" * (store.MAX_BODY_BYTES + 1)),
    )
    with pytest.raises(store.BreweryError) as info:
        store.fetch_json(url)
    assert info.value.reason == "response_too_large"

    monkeypatch.setattr(
        store.urllib.request,
        "urlopen",
        lambda request, timeout=None: FakeResponse(b"not json"),
    )
    with pytest.raises(store.BreweryError) as info:
        store.fetch_json(url)
    assert info.value.reason == "invalid_response"


# ── handlers and TestHost ─────────────────────────────────────────────────────


def test_handlers_return_toolerror_never_raise(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)

    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(store, "fetch_json", boom)
    results = [
        tools.handle_search(services, tools.SearchParams(city="Toronto")),
        tools.handle_search(services, tools.SearchParams(query="Dog")),
        tools.handle_detail(services, tools.DetailParams(id="abc-123")),
    ]
    for result in results:
        assert isinstance(result, ToolError), result
        assert result.details["reason"] == "internal_error"
        assert "RuntimeError" in result.message

    missing = tools.handle_search(services, tools.SearchParams())
    assert isinstance(missing, ToolError)
    assert missing.details["reason"] == "missing_filter"

    bad_state = tools.handle_search(services, tools.SearchParams(state="NY"))
    assert isinstance(bad_state, ToolError)
    assert bad_state.details["reason"] == "invalid_state"

    bad_type = tools.handle_search(services, tools.SearchParams(city="Toronto", type="bogus"))
    assert isinstance(bad_type, ToolError)
    assert bad_type.details["reason"] == "invalid_type"

    bad_limit = tools.handle_search(services, tools.SearchParams(city="Toronto", limit=99))
    assert isinstance(bad_limit, ToolError)
    assert bad_limit.details["reason"] == "invalid_limit"

    bad_id = tools.handle_detail(services, tools.DetailParams(id="bad id"))
    assert isinstance(bad_id, ToolError)
    assert bad_id.details["reason"] == "invalid_id"

    status_result = tools.handle_status(_services(tmp_path, request_timeout_seconds="oops"))
    assert status_result["ok"] is True
    types_result = tools.handle_types(services)
    assert types_result["count"] == 13


def _fake_for(store):
    return FakeFetcher(
        [
            ("/v1/breweries/search", [ROW_DOG_CLOSED, ROW_DOG_TAPROOM]),
            ("/v1/breweries/ae7b3174-8be8-4d53-a3a5-9b8240970eea", ROW_DETAIL),
            ("/v1/breweries?", [ROW_TORONTO_1, ROW_TORONTO_2]),
        ]
    )


def test_tools_through_testhost(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    monkeypatch.setattr(store, "_utc_now", lambda: NOW)
    fake = _fake_for(store)
    monkeypatch.setattr(store, "fetch_json", fake)
    services = FakeServices(profile_home=tmp_path)

    with TestHost(module.plugin, services=services, plugin_id="brewery-desk") as host:
        status = host.call_tool("brewery_status", {})
        assert status["plugin"] == "brewery-desk"
        assert status["verified_on"] == "2027-01-02"

        types = host.call_tool("brewery_types", {})
        assert types["count"] == 13
        assert "taproom" in types["extra_observed_values"]

        search = host.call_tool(
            "brewery_search", {"city": "Toronto", "type": "brewpub", "limit": 2}
        )
        assert search["count"] == 2
        assert search["results"][0]["name"] == "3 Brewers"

        by_query = host.call_tool("brewery_search", {"query": "Dog", "limit": 2})
        assert by_query["endpoint"] == "search"
        assert by_query["results"][0]["type"] == "closed"

        detail = host.call_tool(
            "brewery_detail", {"id": "ae7b3174-8be8-4d53-a3a5-9b8240970eea"}
        )
        assert detail["name"] == "'s Antla Brauwirtshaus"
        assert detail["address_2"] == "Hinterhaus"

        missing = host.call_tool("brewery_search", {})
        assert isinstance(missing, ToolError)
        assert missing.details["reason"] == "missing_filter"

        bad_state = host.call_tool("brewery_search", {"state": "NY"})
        assert isinstance(bad_state, ToolError)
        assert bad_state.details["reason"] == "invalid_state"

        with pytest.raises(ArgumentError):
            host.call_tool("brewery_detail", {})
        with pytest.raises(ArgumentError):
            host.call_tool("brewery_search", {"bogus": True})
        with pytest.raises(ArgumentError):
            host.call_tool("brewery_search", {"city": "Toronto", "limit": "ten"})
        with pytest.raises(ArgumentError):
            host.call_tool("brewery_search", {"query": "Dog", "extra": 1})


def test_cli_commands_through_testhost(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    cli = submodule("cli")
    monkeypatch.setattr(store, "_utc_now", lambda: NOW)
    fake = _fake_for(store)
    monkeypatch.setattr(store, "fetch_json", fake)
    services = FakeServices(profile_home=tmp_path)

    with TestHost(module.plugin, services=services, plugin_id="brewery-desk") as host:
        root = host.run_command("brewery")
        assert root.status == 0
        assert "Usage: eva brewery" in root.text

        status_json = host.run_command("brewery status", ["--json"])
        assert status_json.status == 0
        assert json.loads(status_json.text)["plugin"] == "brewery-desk"
        status_human = host.run_command("brewery status")
        assert "Brewery desk: Open Brewery DB" in status_human.text

        types_json = host.run_command("brewery types", ["--json"])
        assert types_json.status == 0
        assert json.loads(types_json.text)["count"] == 13
        types_human = host.run_command("brewery types")
        assert "Open Brewery DB types (13)" in types_human.text
        assert "taproom [dataset-only]" in types_human.text
        assert "bar [deprecated]" in types_human.text

        search_json = host.run_command(
            "brewery search", ["--city", "Toronto", "--type", "brewpub", "--limit", "2", "--json"]
        )
        assert search_json.status == 0
        payload = json.loads(search_json.text)
        assert payload["count"] == 2
        assert payload["filters"] == {"city": "Toronto", "type": "brewpub"}
        assert payload["results"][0]["name"] == "3 Brewers"

        search_human = host.run_command(
            "brewery search", ["--city", "Toronto", "--country", "Canada", "--limit", "2"]
        )
        assert search_human.status == 0
        assert "2 result(s)" in search_human.text
        assert "3 Brewers (brewpub)" in search_human.text
        assert "Amsterdam Barrel House (brewpub)" in search_human.text

        name_human = host.run_command("brewery search", ["Dog", "--limit", "2"])
        assert name_human.status == 0
        assert "Dog & Pony Alehouse and Grill (closed)" in name_human.text

        detail_json = host.run_command(
            "brewery detail",
            ["ae7b3174-8be8-4d53-a3a5-9b8240970eea", "--json"],
        )
        assert detail_json.status == 0
        assert json.loads(detail_json.text)["name"] == "'s Antla Brauwirtshaus"
        detail_human = host.run_command(
            "brewery detail", ["ae7b3174-8be8-4d53-a3a5-9b8240970eea"]
        )
        assert "Brewery: 's Antla Brauwirtshaus (brewpub)" in detail_human.text
        assert "Hinterhaus" in detail_human.text
        assert "Coordinates: 50.2418256, 11.324259" in detail_human.text

        no_filter = host.run_command("brewery search")
        assert no_filter.status == 1
        assert no_filter.text.startswith("✗ ")
        assert "at least one filter" in no_filter.text

        abbrev = host.run_command("brewery search", ["--state", "NY"])
        assert abbrev.status == 1
        assert abbrev.text.startswith("✗ ")
        assert "full state or province name" in abbrev.text

        bad_id = host.run_command("brewery detail", ["bad id"])
        assert bad_id.status == 1
        assert bad_id.text.startswith("✗ ")

        # Unexpected errors in the CLI boundary are caught and reported.
        monkeypatch.setattr(cli, "search", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
        boom = host.run_command("brewery search", ["Toronto"])
        assert boom.status == 1
        assert boom.text.startswith("✗ unexpected search error")
        assert "RuntimeError" in boom.text
