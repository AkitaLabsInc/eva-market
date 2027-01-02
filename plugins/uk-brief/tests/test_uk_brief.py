"""uk-brief: GOV.UK, Companies House auth, EA floods, police crime, tools and CLI (offline)."""
from __future__ import annotations

import base64
import json

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from uk_brief_test_support import ROOT, load_package, submodule

PLUGIN_ID = "uk-brief"
TEST_KEY = "test-ch-key-123"


class FakeFetcher:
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
                if isinstance(payload, BaseException):
                    raise payload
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


GOV_SEARCH = {
    "total": 10768,
    "results": [
        {
            "title": "Prepare for flooding",
            "link": "/prepare-for-flooding",
            "description": "How to prepare for a flood: who to contact, protect your property.",
            "format": "guide",
            "public_timestamp": "2016-11-10T15:26:35Z",
            "organisations": [{"title": "Environment Agency", "slug": "environment-agency"}],
            "content_store_document_type": "guide",
        },
        {
            "title": "Flood warning",
            "link": "https://www.gov.uk/flood-warning",
            "description": "Check flood warnings.",
            "format": "answer",
            "public_timestamp": "2020-01-01T00:00:00Z",
            "organisations": [{"title": "Environment Agency"}, {"acronym": "DEFRA"}],
            "document_type": "answer",
        },
    ],
}

CH_SEARCH = {
    "total_results": 2,
    "items": [
        {
            "title": "TESCO PLC",
            "company_number": "00445790",
            "company_status": "active",
            "company_type": "plc",
            "date_of_creation": "1947-11-27",
            "date_of_cessation": None,
            "address_snippet": "Tesco House, Shire Park, Kestrel Way, Welwyn Garden City",
            "description": "00445790 - Incorporated on 27 November 1947",
            "links": {"self": "/company/00445790"},
        },
        {
            "title": "TESCO STORES LIMITED",
            "company_number": "00519553",
            "company_status": "active",
            "company_type": "private-limited-shares-section-company",
            "date_of_creation": "1951-06-01",
            "address_snippet": "Welwyn Garden City",
            "description": "00519553 - Incorporated on 1 June 1951",
        },
    ],
}

EA_FLOODS = {
    "@context": "http://environment.data.gov.uk/flood-monitoring/meta/context.jsonld",
    "meta": {
        "publisher": "Environment Agency",
        "licence": "http://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/",
        "documentation": "http://environment.data.gov.uk/flood-monitoring/doc/reference",
        "version": "0.9",
        "comment": "Status: Beta service",
    },
    "items": [
        {
            "@id": "http://environment.data.gov.uk/flood-monitoring/id/floods/112WAFTUBA",
            "description": "Upper Bristol Avon area",
            "eaAreaName": "Wessex",
            "eaRegionName": "No longer used",
            "floodArea": {"@id": "http://environment.data.gov.uk/flood-monitoring/id/floodAreas/112WAFTUBA",
                          "county": "Gloucestershire, Wiltshire", "notation": "112WAFTUBA",
                          "riverOrSea": "Bristol River Avon"},
            "floodAreaID": "112WAFTUBA",
            "isTidal": False,
            "message": "Rising river levels today may lead to flooding. Take care.",
            "severity": "Flood alert",
            "severityLevel": 3,
            "timeMessageChanged": "2027-01-01T16:59:00",
            "timeRaised": "2027-01-01T16:59:54",
            "timeSeverityChanged": "2027-01-01T16:59:54",
        },
        {
            "@id": "http://environment.data.gov.uk/flood-monitoring/id/floods/031WAF123",
            "description": "River Thames at Oxford",
            "eaAreaName": "Thames",
            "floodArea": {"county": "Oxfordshire", "notation": "031WAF123", "riverOrSea": "River Thames"},
            "floodAreaID": "031WAF123",
            "isTidal": False,
            "message": "Flooding expected. Avoid low-lying roads.",
            "severity": "Flood warning",
            "severityLevel": 2,
            "timeRaised": "2027-01-02T01:00:00",
        },
    ],
}

POLICE_CRIMES = [
    {"category": "anti-social-behaviour", "month": "2024-01",
     "location": {"latitude": "51.499", "longitude": "-0.117", "street": {"id": 1, "name": "On or near Pratt Walk"}},
     "outcome_status": None, "id": 1},
    {"category": "violence-and-sexual-offences", "month": "2024-01",
     "location": {"latitude": "51.495", "longitude": "-0.118", "street": {"id": 1, "name": "On or near Pratt Walk"}},
     "outcome_status": {"category": "Investigation complete; no suspect identified"}, "id": 2},
    {"category": "anti-social-behaviour", "month": "2024-01",
     "location": {"latitude": "51.494", "longitude": "-0.120", "street": {"id": 2, "name": "On or near Greenham Close"}},
     "outcome_status": None, "id": 3},
    {"category": "burglary", "month": "2024-01",
     "location": {"latitude": "51.490", "longitude": "-0.121", "street": {"id": 1, "name": "On or near Pratt Walk"}},
     "outcome_status": None, "id": 4},
    {"category": "other-theft", "month": "2024-01",
     "location": {"latitude": "51.491", "longitude": "-0.122", "street": {"id": 3, "name": "On or near Lambeth Road"}},
     "outcome_status": None, "id": 5},
]

POLICE_FORCES = [{"id": "metropolitan", "name": "Metropolitan Police Service"}]

DEFAULT_ROUTES = [
    ("www.gov.uk/api/search.json", (200, GOV_SEARCH)),
    ("api.company-information.service.gov.uk/search/companies", (200, CH_SEARCH)),
    ("environment.data.gov.uk/flood-monitoring/id/floods", (200, EA_FLOODS)),
    ("data.police.uk/api/crimes-street/all-crime", (200, POLICE_CRIMES)),
    ("data.police.uk/api/forces", (200, POLICE_FORCES)),
]


def _settings(**extra):
    base = {"timeout_seconds": 20, "default_flood_radius_km": 20.0,
            "companies_house_api_key": TEST_KEY}
    base.update(extra)
    return base


def _store(tmp_path, fetcher, **settings):
    store_mod = submodule("store")
    services = FakeServices(profile_home=tmp_path, settings=_settings(**settings)).to_services()
    return store_mod.UkBriefStore(services, fetcher=fetcher, clock=lambda: 1_800_000_000.0)


def _host(tmp_path, **settings):
    module = load_package()
    services = FakeServices(profile_home=tmp_path, settings=_settings(**settings))
    return TestHost(module.plugin, services=services, plugin_id=PLUGIN_ID)


# ── manifest / declarations ────────────────────────────────────────────────────


def test_manifest_and_tool_declarations():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == ["uk_company", "uk_crime", "uk_flood", "uk_gov_search", "uk_status"]
    assert {tool.toolset for tool in module.plugin.tools} == {"uk-brief"}
    assert module.plugin.declarations()["provides_tools"] == names
    assert module.plugin.declarations()["provides_hooks"] == []
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: uk-brief" in text and "manifest_version: 2" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    for name in names:
        assert f"  - {name}" in text
    for key in ("companies_house_api_key:", "timeout_seconds:", "default_flood_radius_km:"):
        assert key in text


# ── status ─────────────────────────────────────────────────────────────────────


def test_status_and_probe_with_and_without_key(tmp_path):
    fake = FakeFetcher(DEFAULT_ROUTES)
    store = _store(tmp_path, fake)
    status = store.status()
    assert status["ok"] is True and "probe" not in status
    assert status["settings"]["companies_house_api_key_configured"] is True
    assert TEST_KEY not in json.dumps(status)
    assert all(source["verified"] is True for source in status["sources"].values())
    assert "Open Government Licence v3.0" in status["attribution"]
    assert fake.requests == []

    probed = store.status(probe=True)
    assert probed["probe"]["govuk_search"] == {"reachable": True}
    assert probed["probe"]["ea_flood_monitoring"] == {"reachable": True}
    assert probed["probe"]["uk_police"] == {"reachable": True}
    assert probed["probe"]["companies_house"] == {"reachable": True}
    ch_req = next(r for r in fake.requests if "company-information" in r["url"])
    expected = base64.b64encode((TEST_KEY + ":").encode()).decode()
    assert ch_req["headers"]["Authorization"] == "Basic " + expected
    ea_req = next(r for r in fake.requests if "flood-monitoring" in r["url"])
    assert "min-severity=4" in ea_req["url"]

    no_key = _store(tmp_path, FakeFetcher(DEFAULT_ROUTES), companies_house_api_key="")
    status_no_key = no_key.status(probe=True)
    assert no_key.status()["settings"]["companies_house_api_key_configured"] is False
    assert status_no_key["probe"]["companies_house"] == {"reachable": None, "configured": False, "skipped": True}


def test_status_probe_failures_do_not_raise_and_scrub_key(tmp_path):
    store_mod = submodule("store")
    failing = _store(tmp_path, FakeFetcher([
        ("www.gov.uk/api/search.json", (503, b"down")),
        ("environment.data.gov.uk/flood-monitoring", (200, EA_FLOODS)),
        ("data.police.uk/api/forces", (429, b"slow down")),
        ("api.company-information.service.gov.uk/search/companies",
         store_mod.StoreError(f"rejected key {TEST_KEY}", reason="unauthorized", status=401)),
    ]))
    status = failing.status(probe=True)
    assert status["ok"] is True
    assert status["probe"]["govuk_search"]["reachable"] is False
    assert status["probe"]["govuk_search"]["reason"] == "upstream"
    assert status["probe"]["uk_police"]["reason"] == "rate_limit"
    assert status["probe"]["ea_flood_monitoring"] == {"reachable": True}
    ch_probe = status["probe"]["companies_house"]
    assert ch_probe["reachable"] is False and ch_probe["reason"] == "unauthorized"
    assert TEST_KEY not in ch_probe["error"] and "[redacted]" in ch_probe["error"]


# ── GOV.UK ─────────────────────────────────────────────────────────────────────


def test_gov_search_normalization_and_url(tmp_path):
    fake = FakeFetcher(DEFAULT_ROUTES)
    result = _store(tmp_path, fake).gov_search("flood warning", 5)
    url = fake.requests[0]["url"]
    assert url.startswith("https://www.gov.uk/api/search.json?")
    assert "q=flood+warning" in url and "count=5" in url
    assert "fields=title%2Clink%2Cdescription" in url
    assert result["query"] == "flood warning" and result["total"] == 10768
    assert result["count"] == 2
    first = result["results"][0]
    assert first["title"] == "Prepare for flooding"
    assert first["url"] == "https://www.gov.uk/prepare-for-flooding"
    assert first["format"] == "guide" and first["updated"] == "2016-11-10T15:26:35Z"
    assert first["organisations"] == ["Environment Agency"]
    assert first["document_type"] == "guide"
    assert result["results"][1]["url"] == "https://www.gov.uk/flood-warning"
    assert result["results"][1]["organisations"] == ["Environment Agency", "DEFRA"]
    assert "Open Government Licence" in result["attribution"]
    assert result["licence_url"].startswith("https://www.nationalarchives.gov.uk/")

    store_mod = submodule("store")
    store = _store(tmp_path, FakeFetcher(DEFAULT_ROUTES))
    for bad in ("", "   ", "x" * 201):
        with pytest.raises(store_mod.StoreError) as exc:
            store.gov_search(bad)
        assert exc.value.reason == "invalid_arguments"


# ── Companies House ────────────────────────────────────────────────────────────


def test_company_search_requires_key_and_uses_basic_auth(tmp_path):
    store_mod = submodule("store")
    missing = _store(tmp_path, FakeFetcher(DEFAULT_ROUTES), companies_house_api_key="")
    with pytest.raises(store_mod.StoreError) as exc:
        missing.company_search("tesco")
    assert exc.value.reason == "missing_setting" and "companies_house_api_key" in str(exc.value)

    fake = FakeFetcher(DEFAULT_ROUTES)
    store = _store(tmp_path, fake)
    result = store.company_search("tesco", 2)
    req = fake.requests[0]
    assert req["url"].startswith("https://api.company-information.service.gov.uk/search/companies?")
    assert "q=tesco" in req["url"] and "items_per_page=2" in req["url"]
    token = base64.b64encode((TEST_KEY + ":").encode()).decode()
    assert req["headers"]["Authorization"] == "Basic " + token
    assert req["headers"]["Accept"] == "application/json"
    assert result["total"] == 2 and result["count"] == 2
    first = result["results"][0]
    assert first["name"] == "TESCO PLC" and first["company_number"] == "00445790"
    assert first["status"] == "active" and first["type"] == "plc"
    assert first["created"] == "1947-11-27" and first["ceased"] is None
    assert first["url"] == ("https://find-and-update.company-information.service.gov.uk/company/00445790")
    assert first["address"].startswith("Tesco House")
    assert "Companies House" in result["attribution"] and result["source"] == "Companies House"
    assert TEST_KEY not in json.dumps(result) and token not in json.dumps(result)


def test_company_search_errors_are_scrubbed(tmp_path):
    store_mod = submodule("store")
    rejected = _store(tmp_path, FakeFetcher([
        ("api.company-information.service.gov.uk", (401, b'{"error":"Invalid Authorization header"}')),
    ]))
    with pytest.raises(store_mod.StoreError) as exc:
        rejected.company_search("tesco")
    assert exc.value.reason == "unauthorized" and exc.value.status == 401
    assert TEST_KEY not in str(exc.value)

    echoing = _store(tmp_path, FakeFetcher([
        ("api.company-information.service.gov.uk",
         store_mod.StoreError(f"upstream rejected {TEST_KEY}", reason="unauthorized")),
    ]))
    with pytest.raises(store_mod.StoreError) as exc:
        echoing.company_search("tesco")
    assert TEST_KEY not in str(exc.value) and "[redacted]" in str(exc.value)


# ── EA floods ──────────────────────────────────────────────────────────────────


def test_flood_normalization_params_and_ordering(tmp_path):
    fake = FakeFetcher(DEFAULT_ROUTES)
    result = _store(tmp_path, fake).flood(51.5, -0.12, 15, 3, 10)
    url = fake.requests[0]["url"]
    assert url.startswith("https://environment.data.gov.uk/flood-monitoring/id/floods?")
    assert "lat=51.50000" in url and "long=-0.12000" in url and "dist=15" in url
    assert "min-severity=3" in url
    assert result["location"] == {"lat": 51.5, "lon": -0.12, "radius_km": 15.0}
    assert result["min_severity"] == 3
    assert result["total"] == 2 and result["count"] == 2
    assert [row["severity_level"] for row in result["flooded_areas"]] == [2, 3]
    first, second = result["flooded_areas"]
    assert first["id"] == "031WAF123" and first["severity"] == "Flood warning"
    assert first["river_or_sea"] == "River Thames" and first["county"] == "Oxfordshire"
    assert first["url"].endswith("/floods/031WAF123")
    assert second["id"] == "112WAFTUBA" and second["tidal"] is False
    assert second["message"] == "Rising river levels today may lead to flooding. Take care."
    assert result["meta"]["publisher"] == "Environment Agency"
    assert result["licence_url"].endswith("/version/3/")
    assert any("England" in note for note in result["notes"])

    limited = _store(tmp_path, FakeFetcher(DEFAULT_ROUTES)).flood(limit=1)
    assert limited["total"] == 2 and limited["count"] == 1 and limited["location"] is None
    assert limited["flooded_areas"][0]["severity_level"] == 2


def test_flood_validation(tmp_path):
    store_mod = submodule("store")
    store = _store(tmp_path, FakeFetcher(DEFAULT_ROUTES))
    with pytest.raises(store_mod.StoreError) as exc:
        store.flood(51.5, None)
    assert exc.value.reason == "invalid_arguments"
    with pytest.raises(store_mod.StoreError) as exc:
        store.flood(91, 0)
    assert exc.value.reason == "invalid_arguments"
    with pytest.raises(store_mod.StoreError) as exc:
        store.flood(51.5, 0, min_severity=5)
    assert exc.value.reason == "invalid_arguments"
    with pytest.raises(store_mod.StoreError) as exc:
        store.flood(51.5, 0, radius_km="wide")
    assert exc.value.reason == "invalid_arguments"


# ── UK Police crime ────────────────────────────────────────────────────────────


def test_crime_summary_url_and_month(tmp_path):
    fake = FakeFetcher(DEFAULT_ROUTES)
    result = _store(tmp_path, fake).crime(51.5, -0.12, "2024-01", 2)
    url = fake.requests[0]["url"]
    assert url.startswith("https://data.police.uk/api/crimes-street/all-crime?")
    assert "lat=51.500000" in url and "lng=-0.120000" in url and "date=2024-01" in url
    assert result["month"] == "2024-01" and result["months"] == ["2024-01"]
    assert result["total"] == 5
    assert result["by_category"][0] == {"category": "anti-social-behaviour", "count": 2}
    assert {row["category"]: row["count"] for row in result["by_category"]} == {
        "anti-social-behaviour": 2, "violence-and-sexual-offences": 1,
        "burglary": 1, "other-theft": 1,
    }
    assert result["top_streets"][0] == {"street": "On or near Pratt Walk", "count": 3}
    assert len(result["sample"]) == 2
    assert result["sample"][1]["outcome"] == "Investigation complete; no suspect identified"
    assert "data.police.uk" in result["attribution"]
    assert any("Scotland" in note for note in result["notes"])

    fake_latest = FakeFetcher(DEFAULT_ROUTES)
    latest = _store(tmp_path, fake_latest).crime(51.5, -0.12)
    assert "date=" not in fake_latest.requests[0]["url"]
    assert latest["month"] == "2024-01"
    assert len(latest["sample"]) == 3

    empty = _store(tmp_path, FakeFetcher([("data.police.uk/api/crimes-street", (200, []))])).crime(51.5, -0.12)
    assert empty["total"] == 0 and empty["sample"] == []
    assert any("No crimes" in note for note in empty["notes"])


def test_crime_validation(tmp_path):
    store_mod = submodule("store")
    store = _store(tmp_path, FakeFetcher(DEFAULT_ROUTES))
    for month in ("2024-1", "2024-13", "2027-02", "202701"):
        with pytest.raises(store_mod.StoreError) as exc:
            store.crime(51.5, -0.12, month)
        assert exc.value.reason == "invalid_arguments"
    with pytest.raises(store_mod.StoreError) as exc:
        store.crime(95, 0)
    assert exc.value.reason == "invalid_arguments"


def test_http_and_parse_errors_and_url_guard(tmp_path):
    store_mod = submodule("store")
    missing = _store(tmp_path, FakeFetcher([("www.gov.uk/api/search.json", (404, b"not found"))]))
    with pytest.raises(store_mod.StoreError) as exc:
        missing.gov_search("flood")
    assert exc.value.reason == "not_found"

    bad_json = _store(tmp_path, FakeFetcher([("environment.data.gov.uk", (200, b"<html>oops</html>"))]))
    with pytest.raises(store_mod.StoreError) as exc:
        bad_json.flood()
    assert exc.value.reason == "bad_response"

    with pytest.raises(store_mod.StoreError) as exc:
        store_mod.urllib_fetch("http://data.police.uk/api/forces")
    assert exc.value.reason == "invalid_url"


# ── tools through TestHost ─────────────────────────────────────────────────────


def test_tools_through_testhost(tmp_path, monkeypatch):
    store_mod = submodule("store")
    monkeypatch.setattr(store_mod, "urllib_fetch", FakeFetcher(DEFAULT_ROUTES))
    with _host(tmp_path) as host:
        status = host.call_tool("uk_status", {})
        assert status["plugin"] == "uk-brief"
        assert status["settings"]["companies_house_api_key_configured"] is True
        assert TEST_KEY not in json.dumps(status)

        gov = host.call_tool("uk_gov_search", {"query": "flood", "limit": 2})
        assert gov["count"] == 2 and gov["results"][0]["title"] == "Prepare for flooding"

        company = host.call_tool("uk_company", {"query": "tesco", "limit": 2})
        assert company["results"][0]["company_number"] == "00445790"

        flood = host.call_tool("uk_flood", {"lat": 51.5, "lon": -0.12, "min_severity": 3, "limit": 5})
        assert flood["count"] == 2 and flood["flooded_areas"][0]["severity_level"] == 2

        crime = host.call_tool("uk_crime", {"lat": 51.5, "lng": -0.12, "month": "2024-01"})
        assert crime["total"] == 5 and crime["by_category"][0]["count"] == 2

        flood_err = host.call_tool("uk_flood", {"lat": 51.5})
        assert isinstance(flood_err, ToolError) and flood_err.details["reason"] == "invalid_arguments"

        crime_err = host.call_tool("uk_crime", {"lat": 51.5, "lng": -0.12, "month": "2024-13"})
        assert isinstance(crime_err, ToolError) and crime_err.details["reason"] == "invalid_arguments"


def test_missing_key_is_a_tool_error(tmp_path, monkeypatch):
    store_mod = submodule("store")
    monkeypatch.setattr(store_mod, "urllib_fetch", FakeFetcher(DEFAULT_ROUTES))
    with _host(tmp_path, companies_house_api_key="") as host:
        result = host.call_tool("uk_company", {"query": "tesco"})
        assert isinstance(result, ToolError) and result.details["reason"] == "missing_setting"
        assert "companies_house_api_key" in result.message
        # the other tools still work without the key
        assert host.call_tool("uk_gov_search", {"query": "flood"})["count"] == 2


def test_tool_argument_validation(tmp_path):
    with _host(tmp_path) as host:
        with pytest.raises(ArgumentError):
            host.call_tool("uk_gov_search", {"query": "flood", "limit": 26})
        with pytest.raises(ArgumentError):
            host.call_tool("uk_company", {"query": "tesco", "limit": 0})
        with pytest.raises(ArgumentError):
            host.call_tool("uk_flood", {"lat": 91, "lon": 0})
        with pytest.raises(ArgumentError):
            host.call_tool("uk_flood", {"lat": 51.5, "lon": 0, "min_severity": 5})
        with pytest.raises(ArgumentError):
            host.call_tool("uk_crime", {"lat": 51.5, "lng": -0.12, "sample_limit": 11})


# ── CLI ────────────────────────────────────────────────────────────────────────


def test_cli_commands_and_errors(tmp_path, monkeypatch):
    store_mod = submodule("store")
    monkeypatch.setattr(store_mod, "urllib_fetch", FakeFetcher(DEFAULT_ROUTES))
    with _host(tmp_path) as host:
        root = host.run_command("uk", [])
        assert root.status == 0 and "Usage: eva uk status" in root.text

        status = host.run_command("uk status", ["--json"])
        assert status.status == 0 and json.loads(status.text)["plugin"] == "uk-brief"

        gov = host.run_command("uk gov", ["flood", "--limit", "2", "--json"])
        assert gov.status == 0 and json.loads(gov.text)["count"] == 2

        company = host.run_command("uk company", ["tesco", "--json"])
        assert company.status == 0 and json.loads(company.text)["results"][0]["company_number"] == "00445790"

        flood = host.run_command("uk flood", ["--lat", "51.5", "--lon", "-0.12", "--json"])
        assert flood.status == 0 and json.loads(flood.text)["total"] == 2

        crime = host.run_command("uk crime", ["--lat", "51.5", "--lng", "-0.12", "--json"])
        assert crime.status == 0 and json.loads(crime.text)["total"] == 5

        missing_coords = host.run_command("uk crime", ["--lat", "51.5"])
        assert missing_coords.status == 1 and missing_coords.text.startswith("✗")

        bad_month = host.run_command("uk crime", ["--lat", "51.5", "--lng", "-0.12", "--month", "2024-13"])
        assert bad_month.status == 1 and bad_month.text.startswith("✗")

    with _host(tmp_path, companies_house_api_key="") as host_no_key:
        denied = host_no_key.run_command("uk company", ["tesco"])
        assert denied.status == 1 and denied.text.startswith("✗")
        assert "companies_house_api_key" in denied.text
