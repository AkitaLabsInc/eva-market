"""carib-open-data: registry, adapters, normalization, tools and CLI (offline)."""
from __future__ import annotations

import json

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from carib_open_data_test_support import ROOT, load_package, submodule

PLUGIN_ID = "carib-open-data"


class FakeFetcher:
    """Route URL fragments to canned payloads; record every request."""

    def __init__(self, routes):
        self.routes = sorted(routes, key=lambda item: -len(item[0]))
        self.requests = []

    def __call__(self, url, *, method="GET", headers=None, body=None, timeout=20.0):
        self.requests.append({"url": url, "method": method, "headers": dict(headers or {}),
                              "body": body, "timeout": timeout})
        for fragment, payload in self.routes:
            if fragment in url:
                if callable(payload):
                    payload = payload(url, method, body)
                if isinstance(payload, tuple):
                    status, raw = payload[0], payload[1]
                    extra = payload[2] if len(payload) > 2 else {}
                else:
                    status, raw, extra = 200, payload, {}
                if isinstance(raw, (dict, list)):
                    raw = json.dumps(raw).encode()
                elif isinstance(raw, str):
                    raw = raw.encode()
                return status, dict(extra), raw
        raise AssertionError(f"unexpected fetch: {method} {url}")


DKAN_SEARCH = {
    "total": "2",
    "results": {
        "dkan_dataset/abc-123": {
            "@type": "dcat:Dataset",
            "identifier": "abc-123",
            "title": "Water Quality &amp; Use",
            "description": "Water data for Jamaica.",
            "modified": "2026-10-15T05:00:00+00:00",
            "issued": "2026-10-01T05:00:00+00:00",
            "license": "https://creativecommons.org/licenses/by/4.0/",
            "publisher": {"@type": "org:Organization", "name": "STATIN"},
            "keyword": ["water", "census"],
            "theme": ["Housing"],
            "distribution": [
                {"title": "CSV", "format": "csv", "downloadURL": "https://data.gov.jm/files/water.csv"},
                {"title": "Source", "data": {"title": "XLSX", "format": "xlsx",
                                            "downloadURL": "https://data.gov.jm/files/water.xlsx"}},
            ],
        },
        "dkan_dataset/def-456": {
            "@type": "dcat:Dataset",
            "identifier": "def-456",
            "title": "Rainfall",
            "description": "Rainfall by parish.",
            "modified": "2026-09-01T00:00:00+00:00",
            "license": "https://creativecommons.org/licenses/by/4.0/",
            "distribution": [{"title": "CSV", "format": "csv", "downloadURL": "https://data.gov.jm/files/rain.csv"}],
        },
    },
}

DKAN_ITEM = {
    "@type": "dcat:Dataset",
    "identifier": "abc-123",
    "title": "Water Quality &amp; Use",
    "description": "Full description of water quality and use.",
    "modified": "2026-10-15T05:00:00+00:00",
    "license": "https://creativecommons.org/licenses/by/4.0/",
    "publisher": {"@type": "org:Organization", "name": "STATIN"},
    "keyword": ["water", "census"],
    "theme": ["Housing"],
    "distribution": [
        {"title": "CSV", "format": "csv", "downloadURL": "https://data.gov.jm/files/water.csv"},
        {"title": "Source", "data": {"title": "XLSX", "format": "xlsx",
                                    "downloadURL": "https://data.gov.jm/files/water.xlsx"}},
    ],
}

BDS_SEARCH = {
    "type": "FeatureCollection",
    "numberMatched": 1,
    "numberReturned": 1,
    "features": [
        {
            "type": "Feature",
            "id": "a808ce306de14b9992604382f49a6796",
            "properties": {
                "id": "a808ce306de14b9992604382f49a6796",
                "title": "ParishBoundaries",
                "type": "Feature Service",
                "description": "<div><p>Eleven parishes and their boundaries.</p></div>",
                "snippet": "",
                "modified": 1683311943000,
                "created": 1679071229000,
                "tags": ["parish boundaries", "parishes"],
                "owner": "CarissChoong",
                "license": "custom",
                "licenseInfo": "<p>Copyright Government of Barbados.</p>",
            },
        }
    ],
}

BDS_ITEM = {
    "type": "Feature",
    "id": "a808ce306de14b9992604382f49a6796",
    "properties": {
        "id": "a808ce306de14b9992604382f49a6796",
        "title": "ParishBoundaries",
        "type": "Feature Service",
        "description": "<div><p>Eleven parishes and their boundaries.</p></div>",
        "modified": 1683311943000,
        "tags": ["parish boundaries", "parishes"],
        "owner": "CarissChoong",
        "license": "custom",
        "licenseInfo": "<p>Copyright Government of Barbados. All rights reserved.</p>",
        "url": "https://services7.arcgis.com/example/arcgis/rest/services/ParishBoundaries/FeatureServer",
    },
}

CKAN_SEARCH = {
    "success": True,
    "result": {
        "count": 1,
        "results": [
            {
                "name": "water-use-2026",
                "title": "Water Use 2026",
                "notes": "Water use by sector.",
                "metadata_modified": "2026-11-02T10:00:00",
                "license_title": "Open Government Licence",
                "organization": {"title": "Ministry of Water"},
                "tags": [{"name": "water"}, {"name": "utilities"}],
                "resources": [{"format": "CSV", "name": "Data", "url": "https://data.gov.tt/files/water.csv"}],
            }
        ],
    },
}

CKAN_SHOW = {
    "success": True,
    "result": {
        "name": "water-use-2026",
        "title": "Water Use 2026",
        "notes": "Water use by sector, detailed.",
        "metadata_modified": "2026-11-02T10:00:00",
        "license_title": "Open Government Licence",
        "organization": {"title": "Ministry of Water"},
        "tags": [{"name": "water"}, {"name": "utilities"}],
        "resources": [
            {"name": "Data", "format": "CSV", "url": "https://data.gov.tt/files/water.csv", "size": 1200,
             "last_modified": "2026-11-01T00:00:00"},
        ],
    },
}


def _settings(**extra):
    base = {"allowed_hosts": "", "portals_json": ""}
    base.update(extra)
    return base


def _store(tmp_path, fetcher, **settings):
    store_mod = submodule("store")
    services = FakeServices(profile_home=tmp_path, settings=_settings(**settings)).to_services()
    return store_mod.CaribStore(services, fetcher=fetcher, clock=lambda: 1_800_000_000.0)


def _host(tmp_path, **settings):
    module = load_package()
    services = FakeServices(profile_home=tmp_path, settings=_settings(**settings))
    return TestHost(module.plugin, services=services, plugin_id=PLUGIN_ID)


DEFAULT_ROUTES = [
    ("data.gov.jm/api/1/metastore/schemas/dataset/items/", (200, DKAN_ITEM)),
    ("data.gov.jm/api/1/search", (200, DKAN_SEARCH)),
    ("geoportal-bds-lsdept.hub.arcgis.com/api/search/v1/collections/dataset/items/", (200, BDS_ITEM)),
    ("geoportal-bds-lsdept.hub.arcgis.com/api/search/v1/collections/dataset/items", (200, BDS_SEARCH)),
    ("data.gov.tt/api/3/action/package_show", (200, CKAN_SHOW)),
    ("data.gov.tt/api/3/action/package_search", (200, CKAN_SEARCH)),
]


# ── manifest / declarations ────────────────────────────────────────────────────


def test_manifest_and_tool_declarations():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == ["carib_dataset", "carib_portals", "carib_search", "carib_status"]
    assert {tool.toolset for tool in module.plugin.tools} == {"carib-open-data"}
    assert module.plugin.declarations()["provides_tools"] == names
    assert module.plugin.declarations()["provides_hooks"] == []
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: carib-open-data" in text and "manifest_version: 2" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    for name in names:
        assert f"  - {name}" in text
    for key in ("portals_json:", "allowed_hosts:", "timeout_seconds:"):
        assert key in text
    assert "kind: standalone" in text and "version: 0.1.0" in text


# ── registry / status ──────────────────────────────────────────────────────────


def test_registry_status_and_verified_flags(tmp_path):
    store = _store(tmp_path, FakeFetcher([]))
    status = store.status()
    assert status["ok"] is True
    by_id = {p["id"]: p for p in status["portals"]}
    assert set(by_id) == {"tt", "jm", "bb", "bs", "caricom"}
    assert by_id["jm"]["adapter"] == "dkan" and by_id["jm"]["verified"] is True
    assert by_id["bb"]["adapter"] == "arcgis" and by_id["bb"]["verified"] is True
    assert by_id["tt"]["adapter"] == "link_only" and by_id["tt"]["verified"] is False
    assert by_id["bs"]["adapter"] == "link_only" and by_id["caricom"]["adapter"] == "link_only"
    assert status["searchable_portals"] == ["jm", "bb"]
    portals = store.portals()
    assert portals["count"] == 5
    notes = {p["id"]: p["notes"] for p in portals["portals"]}
    assert "404" in notes["tt"] and "DKAN" in notes["jm"] and "ArcGIS Hub" in notes["bb"]


def test_portal_overrides_and_allowlist(tmp_path):
    store_mod = submodule("store")
    override = json.dumps({"tt": {"adapter": "ckan", "api_base": "https://data.gov.tt"}})
    store = _store(tmp_path, FakeFetcher([]), portals_json=override)
    assert "tt" in store.status()["searchable_portals"]

    disabled = json.dumps({"bs": {"enabled": False}})
    store = _store(tmp_path, FakeFetcher([]), portals_json=disabled)
    assert all(p["id"] != "bs" for p in store.portals()["portals"])
    assert any(p["id"] == "bs" for p in store.portals(include_disabled=True)["portals"])

    with pytest.raises(store_mod.StoreError) as bad_id:
        _store(tmp_path, FakeFetcher([]), portals_json='{"zz": {"enabled": false}}')
    assert bad_id.value.reason == "invalid_setting"

    with pytest.raises(store_mod.StoreError) as bad_adapter:
        _store(tmp_path, FakeFetcher([]), portals_json='{"tt": {"adapter": "socrata"}}')
    assert bad_adapter.value.reason == "invalid_setting"

    # an overridden host must be allowlisted
    remote = json.dumps({"jm": {"api_base": "https://ckan.example.tt"}})
    store = _store(tmp_path, FakeFetcher([]), portals_json=remote)
    with pytest.raises(store_mod.StoreError) as blocked:
        store.search("water", portal_id="jm")
    assert blocked.value.reason == "invalid_setting"
    store = _store(tmp_path, FakeFetcher([]), portals_json=remote, allowed_hosts="ckan.example.tt")
    assert store.portals()["portals"][1]["api_base"] == "https://ckan.example.tt"


# ── search adapters / normalization ────────────────────────────────────────────


def test_search_federates_dkan_and_arcgis_with_provenance(tmp_path):
    fake = FakeFetcher(DEFAULT_ROUTES)
    store = _store(tmp_path, fake)
    result = store.search("water", limit=5)
    assert result["query"] == "water"
    assert result["portals_searched"] == ["jm", "bb"]
    assert result["count"] == 3
    assert {r["portal"] for r in result["results"]} == {"jm", "bb"}
    assert {link["portal"] for link in result["portal_links"]} == {"tt", "bs", "caricom"}
    assert result["errors"] == []
    assert result["fetched_at"] == "2027-01-15T08:00:00Z"

    dkan = next(r for r in result["results"] if r["id"] == "abc-123")
    assert dkan["portal"] == "jm"
    assert dkan["title"] == "Water Quality & Use"
    assert dkan["url"] == "https://data.gov.jm/dataset/abc-123"
    assert dkan["formats"] == ["csv", "xlsx"]
    assert dkan["updated"] == "2026-10-15T05:00:00+00:00"
    assert dkan["licence"] == "https://creativecommons.org/licenses/by/4.0/"
    assert dkan["description"] == "Water data for Jamaica."
    assert dkan["publisher"] == "STATIN"
    assert set(dkan) >= {"portal", "id", "title", "url", "formats", "updated", "licence", "description"}

    bds = next(r for r in result["results"] if r["portal"] == "bb")
    assert bds["id"] == "a808ce306de14b9992604382f49a6796"
    assert bds["title"] == "ParishBoundaries"
    assert bds["url"].endswith("/datasets/a808ce306de14b9992604382f49a6796")
    assert bds["formats"] == ["Feature Service"]
    assert bds["updated"] == "2023-05-05T18:39:03Z"
    assert bds["description"] == "Eleven parishes and their boundaries."
    assert bds["licence"] == "Copyright Government of Barbados."
    assert bds["tags"] == ["parish boundaries", "parishes"]

    urls = [r["url"] for r in fake.requests]
    assert any("data.gov.jm/api/1/search?fulltext=water&page-size=5" in u for u in urls)
    assert any("arcgis.com/api/search/v1/collections/dataset/items?q=water&limit=5" in u for u in urls)
    assert all(req["url"].startswith("https://") for req in fake.requests)


def test_search_single_portal_link_only_and_unknown(tmp_path):
    store_mod = submodule("store")
    fake = FakeFetcher(DEFAULT_ROUTES)
    store = _store(tmp_path, fake)
    only = store.search("water", portal_id="jm")
    assert only["count"] == 2 and only["portals_searched"] == ["jm"] and only["portal_links"] == []
    assert len(fake.requests) == 1

    bs = store.search("water", portal_id="bs")
    assert bs["count"] == 0 and bs["results"] == []
    assert bs["portal_links"][0]["portal"] == "bs"
    assert "link-only" in bs["portal_links"][0]["note"].lower()

    with pytest.raises(store_mod.StoreError) as unknown:
        store.search("water", portal_id="nope")
    assert unknown.value.reason == "invalid_portal"
    with pytest.raises(store_mod.StoreError) as empty:
        store.search("   ", portal_id="jm")
    assert empty.value.reason == "invalid_arguments"


def test_search_ckan_override_and_partial_failure(tmp_path):
    store_mod = submodule("store")
    override = json.dumps({"tt": {"adapter": "ckan"}})
    store = _store(tmp_path, FakeFetcher(DEFAULT_ROUTES), portals_json=override)
    result = store.search("water", portal_id="tt")
    assert result["count"] == 1
    row = result["results"][0]
    assert row["portal"] == "tt" and row["id"] == "water-use-2026"
    assert row["url"] == "https://data.gov.tt/dataset/water-use-2026"
    assert row["formats"] == ["CSV"]
    assert row["licence"] == "Open Government Licence"
    assert row["publisher"] == "Ministry of Water"

    routes = [
        ("data.gov.jm/api/1/search", (503, b"down")),
        ("arcgis.com/api/search/v1/collections/dataset/items", (200, BDS_SEARCH)),
    ]
    fake = FakeFetcher(routes)
    store = _store(tmp_path, fake)
    partial = store.search("water")
    assert partial["count"] == 1
    assert partial["errors"] == [{"portal": "jm", "error": "portal API returned HTTP 503", "reason": "upstream"}]

    failing = _store(tmp_path, FakeFetcher([
        ("data.gov.jm/api/1/search", (503, b"down")),
        ("arcgis.com/api/search/v1/collections/dataset/items", (500, b"down")),
    ]))
    with pytest.raises(store_mod.StoreError) as all_failed:
        failing.search("water")
    assert all_failed.value.reason == "upstream"


def test_search_drupal_jsonapi_adapter_best_effort(tmp_path):
    payload = {"data": [{
        "type": "node--dataset",
        "id": "11111111-2222-3333-4444-555555555555",
        "attributes": {
            "drupal_internal__nid": 42,
            "title": "Coastal Data",
            "body": {"processed": "<p>Coastal <b>data</b> summary.</p>"},
            "changed": "2026-01-02T03:04:05+00:00",
            "field_license": "OGL",
        },
    }]}
    override = json.dumps({"caricom": {"adapter": "drupal_jsonapi", "api_base": "https://statistics.caricom.org",
                                       "homepage": "https://statistics.caricom.org"}})
    fake = FakeFetcher([("statistics.caricom.org/jsonapi/node/dataset", (200, payload))])
    store = _store(tmp_path, fake, portals_json=override)
    result = store.search("coastal", portal_id="caricom", limit=3)
    row = result["results"][0]
    assert row["id"] == "11111111-2222-3333-4444-555555555555"
    assert row["title"] == "Coastal Data"
    assert row["url"] == "https://statistics.caricom.org/node/42"
    assert row["description"] == "Coastal data summary."
    assert row["licence"] == "OGL"
    url = fake.requests[0]["url"]
    assert "filter%5Btitle%5D%5Boperator%5D=CONTAINS" in url
    assert "filter%5Btitle%5D%5Bvalue%5D=coastal" in url and "page%5Blimit%5D=3" in url


# ── dataset detail ─────────────────────────────────────────────────────────────


def test_dataset_detail_dkan_arcgis_and_ckan(tmp_path):
    store = _store(tmp_path, FakeFetcher(DEFAULT_ROUTES))
    dkan = store.dataset("jm", "abc-123")
    assert dkan["title"] == "Water Quality & Use"
    assert dkan["description"] == "Full description of water quality and use."
    assert [r["format"] for r in dkan["resources"]] == ["csv", "xlsx"]
    assert dkan["resources"][1]["url"] == "https://data.gov.jm/files/water.xlsx"
    assert dkan["publisher"] == "STATIN" and dkan["tags"] == ["water", "census", "Housing"]
    assert dkan["source"] == "Jamaica Open Data Portal" and dkan["fetched_at"]

    bds = store.dataset("bb", "a808ce306de14b9992604382f49a6796")
    assert bds["licence"] == "Copyright Government of Barbados. All rights reserved."
    assert bds["resources"][0]["url"].startswith("https://services7.arcgis.com/")
    assert bds["description"] == "Eleven parishes and their boundaries."

    ckan = _store(tmp_path, FakeFetcher(DEFAULT_ROUTES),
                  portals_json=json.dumps({"tt": {"adapter": "ckan"}})).dataset("tt", "water-use-2026")
    assert ckan["title"] == "Water Use 2026"
    assert ckan["resources"][0]["size"] == 1200
    assert ckan["description"] == "Water use by sector, detailed."


def test_dataset_link_only_unknown_and_upstream_errors(tmp_path):
    store_mod = submodule("store")
    store = _store(tmp_path, FakeFetcher(DEFAULT_ROUTES))
    with pytest.raises(store_mod.StoreError) as link:
        store.dataset("bs", "x")
    assert link.value.reason == "link_only"
    with pytest.raises(store_mod.StoreError) as unknown:
        store.dataset("nope", "x")
    assert unknown.value.reason == "invalid_portal"

    not_found = _store(tmp_path, FakeFetcher([("data.gov.jm/api/1/metastore", (404, b"missing"))]))
    with pytest.raises(store_mod.StoreError) as missing:
        not_found.dataset("jm", "nope")
    assert missing.value.reason == "not_found"

    bad_json = _store(tmp_path, FakeFetcher([("data.gov.jm/api/1/search", (200, b"<html>not json</html>"))]))
    with pytest.raises(store_mod.StoreError) as bad:
        bad_json.search("water", portal_id="jm")
    assert bad.value.reason == "bad_response"


def test_urllib_fetch_refuses_non_https_without_network():
    store_mod = submodule("store")
    with pytest.raises(store_mod.StoreError) as exc:
        store_mod.urllib_fetch("http://data.gov.jm/api/1/search?fulltext=water")
    assert exc.value.reason == "invalid_url"
    with pytest.raises(store_mod.StoreError):
        store_mod.urllib_fetch("https://user:pass@data.gov.jm/")


# ── tools through TestHost ─────────────────────────────────────────────────────


def test_tools_status_portals_search_and_dataset(tmp_path, monkeypatch):
    store_mod = submodule("store")
    fake = FakeFetcher(DEFAULT_ROUTES)
    monkeypatch.setattr(store_mod, "urllib_fetch", fake)
    with _host(tmp_path) as host:
        status = host.call_tool("carib_status", {})
        assert status["plugin"] == "carib-open-data"
        assert [p["id"] for p in status["portals"]] == ["tt", "jm", "bb", "bs", "caricom"]

        portals = host.call_tool("carib_portals", {"include_disabled": False})
        assert portals["count"] == 5

        found = host.call_tool("carib_search", {"query": "water", "portal": "jm", "limit": 2})
        assert found["count"] == 2
        assert found["results"][0]["portal"] == "jm"

        detail = host.call_tool("carib_dataset", {"portal": "jm", "id": "abc-123"})
        assert detail["id"] == "abc-123" and detail["resources"]

        error = host.call_tool("carib_dataset", {"portal": "bs", "id": "x"})
        assert isinstance(error, ToolError) and error.details["reason"] == "link_only"
        unknown = host.call_tool("carib_search", {"query": "water", "portal": "zz"})
        assert isinstance(unknown, ToolError) and unknown.details["reason"] == "invalid_portal"


def test_tool_argument_validation(tmp_path):
    with _host(tmp_path) as host:
        with pytest.raises(ArgumentError):
            host.call_tool("carib_search", {"query": ""})
        with pytest.raises(ArgumentError):
            host.call_tool("carib_search", {"query": "water", "limit": 0})
        with pytest.raises(ArgumentError):
            host.call_tool("carib_search", {"query": "water", "limit": 51})
        with pytest.raises(ArgumentError):
            host.call_tool("carib_dataset", {"portal": "jm"})


# ── CLI ────────────────────────────────────────────────────────────────────────


def test_cli_commands_and_errors(tmp_path, monkeypatch):
    store_mod = submodule("store")
    monkeypatch.setattr(store_mod, "urllib_fetch", FakeFetcher(DEFAULT_ROUTES))
    with _host(tmp_path) as host:
        root = host.run_command("carib", [])
        assert root.status == 0 and "Usage: eva carib status" in root.text

        status = host.run_command("carib status", ["--json"])
        assert status.status == 0
        assert json.loads(status.text)["plugin"] == "carib-open-data"

        portals = host.run_command("carib portals", [])
        assert portals.status == 0 and "jm" in portals.text and "dkan" in portals.text

        search = host.run_command("carib search", ["water", "--portal", "jm", "--json"])
        assert search.status == 0
        payload = json.loads(search.text)
        assert payload["count"] == 2 and payload["query"] == "water"

        human = host.run_command("carib search", ["water", "--portal", "bs"])
        assert human.status == 0 and "link-only" in human.text

        detail = host.run_command("carib dataset", ["jm", "abc-123", "--json"])
        assert detail.status == 0 and json.loads(detail.text)["title"] == "Water Quality & Use"

        failed = host.run_command("carib dataset", ["bs", "x"])
        assert failed.status == 1 and failed.text.startswith("✗")
