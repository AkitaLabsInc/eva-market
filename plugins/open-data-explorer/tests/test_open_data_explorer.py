"""Open Data Explorer tests: portals, CKAN/Socrata/ArcGIS/Data.gov, SSRF guards, CLI (offline)."""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.parse
import urllib.request

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from open_data_explorer_test_support import ROOT, load_package, submodule

DEFAULT_URLS = [
    "https://open.canada.ca/data",
    "https://data.gov.uk",
    "https://catalog.data.gov",
    "https://data.europa.eu",
    "https://data.ontario.ca",
    "https://open.toronto.ca",
]


def _services(tmp_path, *, settings=None, secrets=None):
    return FakeServices(
        profile_home=tmp_path, settings=settings or {}, secrets=secrets or {}
    ).to_services()


def _ckan_row(dataset_id="ds-1", name="water-quality", title="Water Quality", **extra):
    row = {
        "id": dataset_id,
        "name": name,
        "title": title,
        "notes": "Water quality readings across the region.",
        "license_title": "Open Government Licence - Canada",
        "license_id": "ca-ogl-lgo",
        "license_url": "https://open.canada.ca/en/open-government-licence-canada",
        "organization": {"title": "Environment Agency", "name": "environment-agency"},
        "metadata_modified": "2026-12-01T10:00:00",
        "resources": [
            {"name": "Readings CSV", "format": "CSV", "url": "https://data.example.invalid/readings.csv"},
            {"name": "Sites", "url": "https://data.example.invalid/sites.geojson"},
        ],
        "tags": [{"name": "water"}, {"name": "environment"}],
    }
    row.update(extra)
    return row


def _ckan_reply(rows, count=None):
    return {"success": True, "result": {"count": len(rows) if count is None else count, "results": rows}}


class FakeFetcher:
    def __init__(self, routes):
        self.routes = sorted(routes, key=lambda item: -len(item[0]))
        self.calls = []

    def __call__(self, method, url, *, headers=None, body=None, timeout=15,
                 allowed_hosts=None, redact=()):
        self.calls.append(
            {
                "method": method,
                "url": url,
                "headers": dict(headers or {}),
                "body": body,
                "timeout": timeout,
                "allowed_hosts": sorted(allowed_hosts or []),
                "redact": tuple(redact),
            }
        )
        for fragment, payload in self.routes:
            if fragment in url:
                if isinstance(payload, BaseException):
                    raise payload
                if callable(payload):
                    payload = payload(url, headers or {})
                return payload
        raise AssertionError(f"unexpected request: {method} {url}")


def _query(url: str) -> dict[str, list[str]]:
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)


def _host(url: str) -> str:
    return (urllib.parse.urlsplit(url).hostname or "").lower()


# ── manifest and declarations ─────────────────────────────────────────────────


def test_manifest_declares_tools_and_manifest_version():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == ["odx_dataset", "odx_search", "odx_status"]
    for tool in module.plugin.tools:
        assert tool.toolset == "open-data-explorer"
        assert tool.summary and tool.description.strip()
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: open-data-explorer" in text
    assert "manifest_version: 2" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    block = text.split("provides_tools:", 1)[1].split("provides_hooks:", 1)[0]
    declared = [line.strip()[2:].strip() for line in block.splitlines() if line.strip().startswith("- ")]
    assert sorted(declared) == names
    assert "portals:" in text and "datagov_api_key:" in text


def test_cli_commands_are_registered():
    module = load_package()
    cli_names = {
        ext.name for ext in module.plugin.extensions
        if type(ext).__name__ == "CliCommand"
    }
    assert {
        "open-data",
        "open-data status",
        "open-data search",
        "open-data dataset",
    } <= cli_names


# ── status and portal configuration ───────────────────────────────────────────


def test_status_lists_default_portals(tmp_path, monkeypatch):
    store = submodule("store")
    monkeypatch.delenv("DATA_GOV_API_KEY", raising=False)
    result = store.status(_services(tmp_path))
    assert result["ok"] is True
    assert result["count"] == 6
    assert [portal["url"] for portal in result["portals"]] == DEFAULT_URLS
    by_id = {portal["id"]: portal for portal in result["portals"]}
    assert by_id["open-canada"]["platform"] == "ckan"
    assert by_id["data-gov"]["platform"] == "datagov"
    assert by_id["data-gov-uk"]["api_base"] == "https://ckan.publishing.service.gov.uk/api/3/action"
    assert by_id["data-europa"]["api_base"] == "https://data.europa.eu/api/hub/search/ckan"
    assert by_id["toronto"]["api_base"] == "https://ckan0.cf.opendata.inter.prod-toronto.ca/api/3/action"
    assert result["settings"]["portals_overridden"] is False
    assert result["settings"]["datagov_key_source"] == "default:DEMO_KEY"
    assert "DEMO_KEY" not in json.dumps(result["portals"])
    assert "ckan0.cf.opendata.inter.prod-toronto.ca" in result["allowlist_hosts"]


def test_portals_override_with_strings_and_objects(tmp_path):
    store = submodule("store")
    portals = [
        "https://demo.example.invalid",
        "https://demo.example.invalid",
        {"id": "socrata-demo", "name": "Socrata Demo", "url": "https://data.demo.example",
         "platform": "socrata"},
        {"id": "arcgis-demo", "url": "https://hub.arcgis.com", "platform": "arcgis",
         "dataset_path": "/datasets/{id}/{name}"},
        {"id": "custom-ckan", "url": "https://portal.example.invalid", "platform": "ckan",
         "api_base": "https://api.portal.example.invalid/api/3/action"},
    ]
    services = _services(tmp_path, settings={"portals": json.dumps(portals)})
    result = store.status(services)
    assert result["settings"]["portals_overridden"] is True
    ids = [portal["id"] for portal in result["portals"]]
    assert ids == [
        "demo-example-invalid", "demo-example-invalid-2", "socrata-demo",
        "arcgis-demo", "custom-ckan",
    ]
    by_id = {portal["id"]: portal for portal in result["portals"]}
    assert by_id["demo-example-invalid"]["api_base"] == "https://demo.example.invalid/api/3/action"
    assert by_id["demo-example-invalid"]["name"] == "demo.example.invalid"
    assert by_id["socrata-demo"]["api_base"] == "https://data.demo.example/api/catalog/v1"
    assert by_id["arcgis-demo"]["api_base"] == "https://hub.arcgis.com/api/v3/datasets"
    assert by_id["custom-ckan"]["hosts"] == [
        "api.portal.example.invalid", "portal.example.invalid"
    ]
    assert result["settings"]["datagov_key_source"] is None


def test_invalid_portals_configuration_returns_tool_error(tmp_path):
    store = submodule("store")
    tools = submodule("tools")
    bad_values = [
        "not json",
        "{}",
        "[]",
        "[42]",
        '["http://insecure.example.invalid"]',
        '["https://localhost/data"]',
        '["https://127.0.0.1/data"]',
        '["https://10.0.0.5/data"]',
        '["https://user:pass@example.invalid/data"]',
        '["https://example.invalid:8443/data"]',
        '[{"url": "https://example.invalid", "platform": "unknown"}]',
        '[{"id": "a", "url": "https://a.example.invalid", "platform": "ckan"}, '
        '{"id": "a", "url": "https://b.example.invalid", "platform": "ckan"}]',
        '[{"id": "bad id", "url": "https://a.example.invalid"}]',
        '[{"id": "a", "url": "https://a.example.invalid", "dataset_path": "dataset/{name}"}]',
        '[{"id": "a", "url": "https://a.example.invalid", "dataset_path": "/x?y={name}"}]',
        '[{"id": "a", "url": "https://a.example.invalid", "dataset_path": "/{foo}"}]',
    ]
    for value in bad_values:
        services = _services(tmp_path, settings={"portals": value})
        result = tools.handle_status(services)
        assert isinstance(result, ToolError), value
        assert result.details["reason"] == "invalid_portals_config", value


def test_resolve_portal_allowlist(tmp_path):
    store = submodule("store")
    portals = store.load_portals(_services(tmp_path))
    assert store.resolve_portal(portals, "open-canada").id == "open-canada"
    assert store.resolve_portal(portals, "OPEN-CANADA").id == "open-canada"
    assert store.resolve_portal(portals, "Open Government Canada").id == "open-canada"
    assert store.resolve_portal(portals, "https://open.canada.ca/data").id == "open-canada"
    assert store.resolve_portal(portals, "https://open.canada.ca/other?x=1").id == "open-canada"
    assert store.resolve_portal(portals, "open.canada.ca").id == "open-canada"
    assert store.resolve_portal(portals, "https://data.europa.eu").id == "data-europa"
    for bad in [
        "",
        "http://open.canada.ca/data",
        "https://evil.example",
        "https://open.canada.ca.evil.example/data",
        "https://user:pass@open.canada.ca/data",
        "ftp://open.canada.ca/data",
        "not-a-portal",
    ]:
        with pytest.raises(store.OpenDataError) as info:
            store.resolve_portal(portals, bad)
        assert info.value.reason in {"invalid_portal", "portal_not_allowed"}, bad


# ── CKAN search and dataset ───────────────────────────────────────────────────


def test_ckan_search_normalizes_and_queries(tmp_path, monkeypatch):
    store = submodule("store")
    row = _ckan_row(notes="x" * 800)
    fake = FakeFetcher([("open.canada.ca/data/api/3/action/package_search",
                         _ckan_reply([row], count=42))])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.search(_services(tmp_path), "water quality", portal="open-canada", limit=3)
    assert result["ok"] is True
    assert result["count"] == 1
    assert result["truncated"] is True
    assert result["sources"] == [{
        "portal": "open-canada", "name": "Open Government Canada", "platform": "ckan",
        "url": "https://open.canada.ca/data", "contributed": 1, "fetched": 1,
        "total": 42, "error": None,
    }]
    item = result["results"][0]
    assert item["id"] == "ds-1"
    assert item["name"] == "water-quality"
    assert item["title"] == "Water Quality"
    assert len(item["description"]) == 400 and item["description"].endswith("…")
    assert item["portal"] == "open-canada"
    assert item["portal_name"] == "Open Government Canada"
    assert item["platform"] == "ckan"
    assert item["portal_url"] == "https://open.canada.ca/data"
    assert item["url"] == "https://open.canada.ca/data/dataset/water-quality"
    assert item["formats"] == ["CSV", "GEOJSON"]
    assert item["license"] == "Open Government Licence - Canada"
    assert item["license_url"] == "https://open.canada.ca/en/open-government-licence-canada"
    assert item["organization"] == "Environment Agency"
    assert item["metadata_modified"] == "2026-12-01T10:00:00"
    assert item["tags"] == ["water", "environment"]
    call = fake.calls[0]
    parsed = urllib.parse.urlsplit(call["url"])
    assert parsed.scheme == "https" and _host(call["url"]) == "open.canada.ca"
    assert parsed.path == "/data/api/3/action/package_search"
    assert _query(call["url"]) == {"q": ["water quality"], "rows": ["3"]}
    assert set(call["allowed_hosts"]) == {"open.canada.ca"}


def test_ckan_search_license_fallback_and_empty_fields(tmp_path, monkeypatch):
    store = submodule("store")
    row = {
        "id": "ds-2", "name": "minimal", "title": "",
        "license_id": "cc-by", "notes": None,
        "resources": [{"url": "https://data.example.invalid/file.csv"}],
    }
    monkeypatch.setattr(
        store, "fetch_json",
        FakeFetcher([("open.canada.ca/data/api/3/action/package_search", _ckan_reply([row]))]),
    )
    result = store.search(_services(tmp_path), "minimal", portal="open-canada")
    item = result["results"][0]
    assert item["title"] == "minimal"
    assert item["description"] == ""
    assert item["formats"] == ["CSV"]
    assert item["license"] == "cc-by"
    assert item["organization"] is None
    assert item["license_url"] is None
    assert item["tags"] == []


def test_ckan_search_failure_modes(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)
    monkeypatch.setattr(
        store, "fetch_json",
        FakeFetcher([("package_search", {"success": False, "error": {"message": "boom"}})]),
    )
    result = tools.handle_search(services, tools.SearchParams(query="water", portal="open-canada"))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "provider_error"
    assert "boom" in result.message

    monkeypatch.setattr(store, "fetch_json", FakeFetcher([("package_search", {"success": True})]))
    malformed = tools.handle_search(services, tools.SearchParams(query="water", portal="open-canada"))
    assert isinstance(malformed, ToolError) and malformed.details["reason"] == "invalid_response"


def test_search_validation_and_portal_refusal(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)
    blank = tools.handle_search(services, tools.SearchParams(query="   "))
    assert isinstance(blank, ToolError) and blank.details["reason"] == "invalid_query"
    too_long = tools.handle_search(services, tools.SearchParams(query="x" * 201))
    assert isinstance(too_long, ToolError) and too_long.details["reason"] == "invalid_query"
    for bad_limit in (0, 51):
        bad = tools.handle_search(services, tools.SearchParams(query="water", limit=bad_limit))
        assert isinstance(bad, ToolError) and bad.details["reason"] == "invalid_limit"
    refused = tools.handle_search(
        services, tools.SearchParams(query="water", portal="https://evil.example/data")
    )
    assert isinstance(refused, ToolError)
    assert refused.details["reason"] == "portal_not_allowed"
    assert "Allowed ids:" in refused.message


def test_multi_portal_round_robin_and_headers(tmp_path, monkeypatch):
    store = submodule("store")
    monkeypatch.delenv("DATA_GOV_API_KEY", raising=False)

    def ckan(prefix):
        return lambda url, headers: _ckan_reply(
            [_ckan_row(f"{prefix}-1", f"{prefix}-one"), _ckan_row(f"{prefix}-2", f"{prefix}-two")],
            count=10,
        )

    datagov = {
        "results": [{
            "identifier": "dv-1", "slug": "datagov-one", "title": "Data.gov One",
            "description": "federal data", "publisher": "GSA",
            "dcat": {"landingPage": "https://catalog.data.gov/dataset/datagov-one",
                     "distribution": [{"format": "CSV"}], "theme": ["government"]},
        }],
        "total": 5,
    }
    fake = FakeFetcher([
        ("open.canada.ca/data/api/3/action/package_search", ckan("ca")),
        ("ckan.publishing.service.gov.uk", ckan("uk")),
        ("api.gsa.gov/technology/datagov/v4/search", datagov),
        ("data.europa.eu/api/hub/search/ckan/package_search", ckan("eu")),
        ("data.ontario.ca/api/3/action/package_search", ckan("on")),
        ("ckan0.cf.opendata.inter.prod-toronto.ca", ckan("to")),
    ])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.search(_services(tmp_path), "water", limit=5)
    assert len(fake.calls) == 6
    assert result["count"] == 5
    assert result["truncated"] is True
    assert [item["portal"] for item in result["results"]] == [
        "open-canada", "data-gov-uk", "data-gov", "data-europa", "ontario"
    ]
    sources = {source["portal"]: source for source in result["sources"]}
    assert sources["open-canada"]["contributed"] == 1
    assert sources["open-canada"]["fetched"] == 2
    assert sources["open-canada"]["total"] == 10
    assert sources["toronto"]["contributed"] == 0
    assert sources["toronto"]["fetched"] == 2
    datagov_calls = [call for call in fake.calls if "api.gsa.gov" in call["url"]]
    assert datagov_calls[0]["headers"]["X-Api-Key"] == "DEMO_KEY"
    assert "DEMO_KEY" not in datagov_calls[0]["redact"]
    assert _query(datagov_calls[0]["url"]) == {"q": ["water"], "per_page": ["5"]}
    assert all("DEMO_KEY" not in json.dumps(item) for item in result["results"])


def test_multi_portal_partial_and_total_failures(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    portals = json.dumps([
        "https://a.example.invalid", "https://b.example.invalid", "https://c.example.invalid",
    ])
    services = _services(tmp_path, settings={"portals": portals})

    def a_reply(url, headers):
        return _ckan_reply([_ckan_row("a1", "a-one"), _ckan_row("a2", "a-two")], count=2)

    def c_reply(url, headers):
        return _ckan_reply([_ckan_row("c1", "c-one"), _ckan_row("c2", "c-two")], count=2)

    fake = FakeFetcher([
        ("a.example.invalid", a_reply),
        ("b.example.invalid", store.OpenDataError(
            "Portal request failed (HTTP 500): server error", reason="http_error", status=500)),
        ("c.example.invalid", c_reply),
    ])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.search(services, "water", limit=4)
    assert [item["id"] for item in result["results"]] == ["a1", "c1", "a2", "c2"]
    assert result["count"] == 4
    assert result["truncated"] is False
    sources = {source["portal"]: source for source in result["sources"]}
    assert sources["b-example-invalid"]["error"].startswith("Portal request failed")
    assert sources["b-example-invalid"]["contributed"] == 0
    assert sources["a-example-invalid"]["contributed"] == 2

    single = tools.handle_search(
        services, tools.SearchParams(query="water", portal="b-example-invalid")
    )
    assert isinstance(single, ToolError)
    assert single.details == {"reason": "http_error", "status": 500}

    for fragment in ("a.example.invalid", "b.example.invalid", "c.example.invalid"):
        pass
    all_fail = FakeFetcher([("example.invalid", store.OpenDataError(
        "Portal request failed (HTTP 503): busy", reason="http_error", status=503))])
    monkeypatch.setattr(store, "fetch_json", all_fail)
    failed = tools.handle_search(services, tools.SearchParams(query="water"))
    assert isinstance(failed, ToolError)
    assert failed.details["reason"] == "all_sources_failed"


# ── Socrata ───────────────────────────────────────────────────────────────────


def test_socrata_search_normalizes(tmp_path, monkeypatch):
    store = submodule("store")
    portals = json.dumps([{
        "id": "socrata", "name": "Socrata Demo",
        "url": "https://data.demo.example", "platform": "socrata",
    }])
    services = _services(tmp_path, settings={"portals": portals})
    fake = FakeFetcher([("data.demo.example/api/catalog/v1", {
        "resultSetSize": 9,
        "results": [
            {
                "resource": {
                    "id": "sxk7-7k6z", "name": "Water Consumption",
                    "description": "Monthly water use.", "updatedAt": "2026-11-01T00:00:00",
                },
                "metadata": {
                    "domain": "data.demo.example", "attribution": "City Water Utility",
                    "license": {"name": "CC BY 4.0", "url": "https://creativecommons.org/licenses/by/4.0/"},
                    "license_url": "https://creativecommons.org/licenses/by/4.0/",
                },
                "permalink": "https://data.demo.example/d/sxk7-7k6z",
            },
            {
                "resource": {"id": "abcd-1234", "name": "No Permalink", "description": "x"},
                "metadata": {"domain": "data.demo.example"},
            },
        ],
    })])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.search(services, "water", limit=2)
    assert result["results"][0]["id"] == "sxk7-7k6z"
    assert result["results"][0]["title"] == "Water Consumption"
    assert result["results"][0]["url"] == "https://data.demo.example/d/sxk7-7k6z"
    assert result["results"][0]["license"] == "CC BY 4.0"
    assert result["results"][0]["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert result["results"][0]["organization"] == "City Water Utility"
    assert result["results"][0]["platform"] == "socrata"
    assert result["results"][1]["url"] == "https://data.demo.example/d/abcd-1234"
    assert result["results"][1]["license"] is None
    assert result["sources"][0]["total"] == 9
    assert result["truncated"] is True
    params = _query(fake.calls[0]["url"])
    assert params == {"q": ["water"], "limit": ["2"]}


def test_socrata_default_api_base_for_catalog_host(tmp_path):
    store = submodule("store")
    portals = json.dumps([{
        "id": "socrata-global", "url": "https://api.us.socrata.com", "platform": "socrata",
    }])
    result = store.status(_services(tmp_path, settings={"portals": portals}))
    assert result["portals"][0]["api_base"] == "https://api.us.socrata.com/api/catalog/v1"


# ── ArcGIS Hub ────────────────────────────────────────────────────────────────


def test_arcgis_v3_success(tmp_path, monkeypatch):
    store = submodule("store")
    portals = json.dumps([{"id": "arcgis", "url": "https://hub.arcgis.com", "platform": "arcgis"}])
    services = _services(tmp_path, settings={"portals": portals})
    fake = FakeFetcher([("hub.arcgis.com/api/v3/datasets", {
        "data": [{
            "id": "abc123",
            "attributes": {
                "title": "Water Quality", "name": "water-quality",
                "snippet": "Monitoring sites", "url": "https://hub.arcgis.com/items/abc123",
                "type": "Feature Service", "licenseInfo": "CC0",
                "tags": ["water", "quality"], "modified": 1798842600000,
            },
        }],
        "meta": {"total": 7},
    })])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.search(services, "water", limit=2)
    item = result["results"][0]
    assert item["id"] == "abc123"
    assert item["title"] == "Water Quality"
    assert item["url"] == "https://hub.arcgis.com/items/abc123"
    assert item["formats"] == ["FEATURE SERVICE"]
    assert item["license"] == "CC0"
    assert item["tags"] == ["water", "quality"]
    assert item["organization"] is None
    assert result["sources"][0]["total"] == 7
    assert result["truncated"] is True
    parsed = urllib.parse.urlsplit(fake.calls[0]["url"])
    assert parsed.path == "/api/v3/datasets"
    assert urllib.parse.parse_qs(parsed.query) == {"q": ["water"], "page[size]": ["2"]}


def test_arcgis_v3_410_falls_back_to_ogc_search(tmp_path, monkeypatch):
    store = submodule("store")
    portals = json.dumps([{"id": "arcgis", "url": "https://hub.arcgis.com", "platform": "arcgis"}])
    services = _services(tmp_path, settings={"portals": portals})

    def handler(url, headers):
        if "/api/v3/datasets" in url:
            raise store.OpenDataError("Portal request failed (HTTP 410): gone",
                                      reason="http_error", status=410)
        return {
            "type": "FeatureCollection",
            "numberMatched": 2,
            "features": [{
                "id": "f1", "type": "Feature",
                "properties": {
                    "id": "f1", "title": "Flood Map", "name": "flood-map",
                    "description": "Flood zones", "url": "https://hub.arcgis.com/datasets/f1",
                    "type": "GeoJSON", "tags": ["flood"],
                },
            }],
        }

    fake = FakeFetcher([("hub.arcgis.com", handler)])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.search(services, "flood", limit=3)
    item = result["results"][0]
    assert item["id"] == "f1"
    assert item["title"] == "Flood Map"
    assert item["description"] == "Flood zones"
    assert item["url"] == "https://hub.arcgis.com/datasets/f1"
    assert item["formats"] == ["GEOJSON"]
    assert item["tags"] == ["flood"]
    assert result["sources"][0]["total"] == 2
    assert len(fake.calls) == 2
    fallback_url = fake.calls[1]["url"]
    assert urllib.parse.urlsplit(fallback_url).path == "/api/search/v1/collections/all/items"
    assert _query(fallback_url) == {"q": ["flood"], "limit": ["3"]}


# ── Data.gov Catalog API v4 ───────────────────────────────────────────────────


def test_datagov_search_and_key_handling(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("api.gsa.gov/technology/datagov/v4/search", {
        "results": [{
            "identifier": "uuid-1", "slug": "climate-data", "title": "Climate Data",
            "description": "Climate records", "publisher": "NOAA",
            "last_harvested_date": "2026-12-01",
            "dcat": {
                "landingPage": "https://catalog.data.gov/dataset/climate-data",
                "license": "https://creativecommons.org/publicdomain/zero/1.0/",
                "distribution": [{"format": "CSV"}, {"mediaType": "application/json"}],
                "theme": ["climate"],
            },
        }],
        "total": 3,
    })])
    monkeypatch.setattr(store, "fetch_json", fake)
    monkeypatch.delenv("DATA_GOV_API_KEY", raising=False)
    result = store.search(_services(tmp_path), "climate", portal="data-gov", limit=1)
    item = result["results"][0]
    assert item["id"] == "uuid-1"
    assert item["name"] == "climate-data"
    assert item["url"] == "https://catalog.data.gov/dataset/climate-data"
    assert item["formats"] == ["CSV", "APPLICATION/JSON"]
    assert item["license"] == "https://creativecommons.org/publicdomain/zero/1.0/"
    assert item["license_url"] == "https://creativecommons.org/publicdomain/zero/1.0/"
    assert item["organization"] == "NOAA"
    assert item["tags"] == ["climate"]
    call = fake.calls[0]
    assert call["headers"]["X-Api-Key"] == "DEMO_KEY"
    assert _query(call["url"]) == {"q": ["climate"], "per_page": ["1"]}
    assert result["sources"][0]["total"] == 3

    monkeypatch.setenv("DATA_GOV_API_KEY", "env-datagov-secret")
    store.search(_services(tmp_path), "climate", portal="data-gov", limit=1)
    call = fake.calls[-1]
    assert call["headers"]["X-Api-Key"] == "env-datagov-secret"
    assert call["redact"] == ("env-datagov-secret",)
    status = store.status(_services(tmp_path))
    assert status["settings"]["datagov_key_source"] == "env:DATA_GOV_API_KEY"
    assert "env-datagov-secret" not in json.dumps(status)

    store.search(_services(tmp_path, settings={"datagov_api_key": "setting-datagov"}), "climate",
                 portal="data-gov", limit=1)
    assert fake.calls[-1]["headers"]["X-Api-Key"] == "setting-datagov"


# ── dataset metadata ──────────────────────────────────────────────────────────


def test_dataset_returns_full_ckan_metadata_and_caps(tmp_path, monkeypatch):
    store = submodule("store")
    resources = [
        {"name": f"Resource {i}", "format": "CSV" if i % 2 == 0 else "",
         "url": f"https://data.example.invalid/file-{i}.{ 'csv' if i % 2 == 0 else 'geojson'}",
         "size": str(100 + i), "description": "desc " * 100}
        for i in range(120)
    ]
    pkg = _ckan_row(
        dataset_id="ds-detail", name="water-detail", title="Water Detail",
        notes="long description " * 500, resources=resources,
        metadata_created="2026-01-01T00:00:00",
    )
    fake = FakeFetcher([("open.canada.ca/data/api/3/action/package_show", {
        "success": True, "result": pkg,
    })])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.dataset(_services(tmp_path), "open-canada", "water-detail")
    assert result["ok"] is True
    assert result["id"] == "ds-detail"
    assert result["portal"] == "open-canada"
    assert result["platform"] == "ckan"
    assert result["url"] == "https://open.canada.ca/data/dataset/water-detail"
    assert result["description_truncated"] is True
    assert len(result["description"]) == 4000
    assert result["license"] == "Open Government Licence - Canada"
    assert result["license_id"] == "ca-ogl-lgo"
    assert result["license_url"] == "https://open.canada.ca/en/open-government-licence-canada"
    assert result["organization"] == "Environment Agency"
    assert result["metadata_created"] == "2026-01-01T00:00:00"
    assert result["resource_count"] == 120
    assert len(result["resources"]) == 100
    assert result["resources_truncated"] is True
    first = result["resources"][0]
    assert first["name"] == "Resource 0"
    assert first["format"] == "CSV"
    assert first["size"] == 100
    assert len(first["description"]) == 300 and first["description"].endswith("…")
    assert result["resources"][1]["format"] == "GEOJSON"
    query = _query(fake.calls[0]["url"])
    assert query == {"id": ["water-detail"]}
    assert fake.calls[0]["url"].startswith("https://open.canada.ca/data/api/3/action/package_show?")


def test_dataset_errors(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)
    unsupported = tools.handle_dataset(
        services, tools.DatasetParams(portal="data-gov", id="x")
    )
    assert isinstance(unsupported, ToolError)
    assert unsupported.details["reason"] == "unsupported_platform"
    refused = tools.handle_dataset(
        services, tools.DatasetParams(portal="https://evil.example", id="x")
    )
    assert isinstance(refused, ToolError) and refused.details["reason"] == "portal_not_allowed"
    blank = tools.handle_dataset(
        services, tools.DatasetParams(portal="open-canada", id="  ")
    )
    assert isinstance(blank, ToolError) and blank.details["reason"] == "invalid_dataset_id"

    monkeypatch.setattr(store, "fetch_json", FakeFetcher([("package_show", store.OpenDataError(
        "Portal request failed (HTTP 404): Not found", reason="not_found", status=404))]))
    missing = tools.handle_dataset(services, tools.DatasetParams(portal="open-canada", id="nope"))
    assert isinstance(missing, ToolError)
    assert missing.details["reason"] == "not_found"
    assert "not found" in missing.message.lower()

    monkeypatch.setattr(store, "fetch_json", FakeFetcher([("package_show", {
        "success": False, "error": {"message": "Dataset not found"}
    })]))
    missing2 = tools.handle_dataset(services, tools.DatasetParams(portal="open-canada", id="nope"))
    assert isinstance(missing2, ToolError) and missing2.details["reason"] == "not_found"

    monkeypatch.setattr(store, "fetch_json", FakeFetcher([("package_show", {
        "success": False, "error": {"message": "permission denied"}
    })]))
    other = tools.handle_dataset(services, tools.DatasetParams(portal="open-canada", id="x"))
    assert isinstance(other, ToolError) and other.details["reason"] == "provider_error"

    monkeypatch.setattr(store, "fetch_json", FakeFetcher([("package_show", {"success": True})]))
    bad = tools.handle_dataset(services, tools.DatasetParams(portal="open-canada", id="x"))
    assert isinstance(bad, ToolError) and bad.details["reason"] == "invalid_response"


# ── fetch_json and redirect guard ─────────────────────────────────────────────


class _FakeUrlResponse:
    def __init__(self, body: bytes):
        self._buffer = io.BytesIO(body)

    def read(self, size=-1):
        return self._buffer.read(size)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _FakeOpener:
    def __init__(self, action):
        self.action = action
        self.calls = []

    def open(self, request, timeout=0):
        self.calls.append((request, timeout))
        if isinstance(self.action, BaseException):
            raise self.action
        return _FakeUrlResponse(self.action)


def test_fetch_json_enforces_allowlist_and_maps_errors(monkeypatch):
    store = submodule("store")
    with pytest.raises(store.OpenDataError) as info:
        store.fetch_json("GET", "http://open.canada.ca/data/api/3/action/package_search")
    assert info.value.reason == "refused"
    with pytest.raises(store.OpenDataError) as info:
        store.fetch_json(
            "GET", "https://evil.example/search",
            allowed_hosts={"open.canada.ca"},
        )
    assert info.value.reason == "refused"

    opener = _FakeOpener(json.dumps({"ok": True}).encode())
    monkeypatch.setattr(urllib.request, "build_opener", lambda *handlers: opener)
    result = store.fetch_json(
        "GET", "https://open.canada.ca/data/api/3/action/package_search?q=x",
        headers={"X-Api-Key": "secret-key"}, timeout=9,
        allowed_hosts={"open.canada.ca"}, redact=("secret-key",),
    )
    assert result == {"ok": True}
    request, timeout = opener.calls[0]
    assert timeout == 9.0
    assert request.get_header("X-api-key") == "secret-key"

    error_body = json.dumps({"success": False, "error": {"message": "bad key secret-key"}}).encode()
    opener_error = _FakeOpener(urllib.error.HTTPError(
        "https://open.canada.ca/data/api/3/action/package_search", 401,
        "Unauthorized", {}, io.BytesIO(error_body)))
    monkeypatch.setattr(urllib.request, "build_opener", lambda *handlers: opener_error)
    with pytest.raises(store.OpenDataError) as info:
        store.fetch_json(
            "GET", "https://open.canada.ca/data/api/3/action/package_search",
            allowed_hosts={"open.canada.ca"}, redact=("secret-key",),
        )
    assert info.value.reason == "auth"
    assert info.value.status == 401
    assert "secret-key" not in str(info.value)
    assert "[REDACTED]" in str(info.value)


def test_redirect_handler_only_allows_configured_https_hosts():
    store = submodule("store")
    handler = store._GuardedRedirectHandler(frozenset({"open.canada.ca"}))
    request = urllib.request.Request("https://open.canada.ca/data/api/3/action/package_search")
    for target in (
        "https://evil.example/search",
        "http://open.canada.ca/data/other",
        "https://user:pass@open.canada.ca/data/other",
    ):
        with pytest.raises(store.OpenDataError) as info:
            handler.redirect_request(request, None, 302, "Found", {}, target)
        assert info.value.reason == "refused"


# ── tools and CLI ─────────────────────────────────────────────────────────────


def test_tools_and_cli_through_testhost(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    fake = FakeFetcher([
        ("open.canada.ca/data/api/3/action/package_search", _ckan_reply([_ckan_row()], count=1)),
        ("open.canada.ca/data/api/3/action/package_show", {
            "success": True, "result": _ckan_row(),
        }),
    ])
    monkeypatch.setattr(store, "fetch_json", fake)
    services = FakeServices(profile_home=tmp_path, settings={})
    with TestHost(module.plugin, services=services, plugin_id="open-data-explorer") as host:
        status = host.call_tool("odx_status", {})
        assert status["count"] == 6
        found = host.call_tool(
            "odx_search", {"query": "water", "portal": "open-canada", "limit": 2}
        )
        assert found["results"][0]["id"] == "ds-1"
        detail = host.call_tool("odx_dataset", {"portal": "open-canada", "id": "ds-1"})
        assert detail["title"] == "Water Quality"
        error = host.call_tool("odx_search", {"query": "water", "portal": "https://evil.example"})
        assert isinstance(error, ToolError) and error.details["reason"] == "portal_not_allowed"
        with pytest.raises(ArgumentError):
            host.call_tool("odx_search", {})
        with pytest.raises(ArgumentError):
            host.call_tool("odx_dataset", {"portal": "open-canada"})

        root = host.run_command("open-data", {})
        assert root.status == 0 and "Usage:" in root.text
        status_cmd = host.run_command("open-data status", {"json": True})
        assert status_cmd.status == 0
        assert json.loads(status_cmd.text)["count"] == 6
        status_text = host.run_command("open-data status", {})
        assert "open-canada (ckan)" in status_text.text
        search_cmd = host.run_command(
            "open-data search",
            {"query": "water", "portal": "open-canada", "limit": 2, "json": True},
        )
        assert search_cmd.status == 0
        assert json.loads(search_cmd.text)["results"][0]["portal"] == "open-canada"
        search_text = host.run_command(
            "open-data search", {"query": "water", "portal": "open-canada", "limit": 2}
        )
        assert "Water Quality" in search_text.text
        assert "open.canada.ca/data/dataset/water-quality" in search_text.text
        dataset_cmd = host.run_command(
            "open-data dataset",
            {"portal": "open-canada", "id": "ds-1", "json": True},
        )
        assert dataset_cmd.status == 0
        assert json.loads(dataset_cmd.text)["id"] == "ds-1"
        dataset_text = host.run_command(
            "open-data dataset", {"portal": "open-canada", "id": "ds-1"}
        )
        assert "Water Quality (open-canada)" in dataset_text.text
        failed = host.run_command("open-data search", {"query": "   "})
        assert failed.status == 1 and failed.text.startswith("✗")
        refused = host.run_command(
            "open-data search", {"query": "water", "portal": "https://evil.example"}
        )
        assert refused.status == 1
