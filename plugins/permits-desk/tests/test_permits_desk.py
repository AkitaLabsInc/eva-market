"""Permits Desk: NYC and Chicago permit search, detail, recent and CLI (offline)."""
from __future__ import annotations

import gzip
import json
import urllib.error
import urllib.parse
from datetime import date

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from permits_desk_test_support import ROOT, load_package, submodule

FIXTURES = ROOT / "tests" / "fixtures"
USER_AGENT = "Eva Permits Desk/0.1 (contact@example.invalid)"
TODAY = date(2027, 1, 2)

SEARCH_KEYS = {
    "city",
    "id",
    "type",
    "status",
    "address",
    "borough",
    "description_short",
    "filed_date",
    "issue_date",
    "cost",
    "applicant",
    "contractor",
    "lat",
    "lon",
    "url",
}


def _fixture(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _host(tmp_path, **settings):
    return TestHost(
        load_package().plugin,
        services=FakeServices(profile_home=tmp_path, settings=settings),
        plugin_id="permits-desk",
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
    assert names == ["permits_detail", "permits_recent", "permits_search", "permits_status"]
    assert all(tool.toolset == "permits-desk" for tool in module.plugin.tools)

    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: permits-desk" in text
    assert "label: Permits Desk" in text
    assert "kind: standalone" in text
    assert "manifest_version: 2" in text
    assert "author: Akita Labs" in text
    assert "license: MIT" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert "provides_hooks: []" in text and "provides_middleware: []" in text
    assert "  request_timeout_seconds:" in text
    assert "  default_search_limit:" in text
    assert "  default_since_days:" in text
    assert "data.cityofnewyork.us" in text and "data.cityofchicago.org" in text
    assert "telemetry" in text.lower()
    assert "not zoning" in text.lower()

    cli_names = sorted(
        item.name
        for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == [
        "permits",
        "permits detail",
        "permits recent",
        "permits search",
        "permits status",
    ]
    assert not any(name.startswith("permits-desk") for name in cli_names)


def test_status_reports_datasets_columns_and_caveats_without_network(tmp_path):
    store_mod = submodule("store")
    calls = []
    services = _services(tmp_path, request_timeout_seconds=7, default_search_limit=5, default_since_days=14)
    store = store_mod.PermitsStore(services, fetcher=lambda url, headers: calls.append(url))
    result = store.status()
    assert calls == []

    assert result["ok"] is True
    assert result["plugin"] == "permits-desk"
    assert result["version"] == "0.1.0"
    assert result["keyless"] is True
    assert result["verified_on"] == "2027-01-02"
    assert result["timeout_seconds"] == 7.0
    assert result["settings"] == {
        "request_timeout_seconds": 7.0,
        "default_search_limit": 5,
        "default_since_days": 14,
    }
    nyc = result["sources"]["nyc"]
    chi = result["sources"]["chicago"]
    assert nyc["dataset_id"] == "ic3t-wcy2"
    assert nyc["endpoint"] == "https://data.cityofnewyork.us/resource/ic3t-wcy2.json"
    assert "pre__filing_date" in nyc["fields"]
    assert "job__" in nyc["fields"]
    assert "applicant_business_name" not in nyc["fields"]
    assert "excludes jobs submitted through dob now" in nyc["coverage"].lower()
    assert nyc["latest_filing_date_observed"] == "2026-12-31"
    assert chi["dataset_id"] == "ydr8-5enu"
    assert chi["endpoint"] == "https://data.cityofchicago.org/resource/ydr8-5enu.json"
    assert "permit_" in chi["fields"]
    assert "contact_1_name" in chi["fields"]
    assert "contact_15_name" in chi["fields"]
    assert "estimated_cost" not in chi["fields"]
    assert chi["latest_issue_date_observed"] == "2027-01-01"
    limits = result["limits"]
    assert limits["search_limit_max"] == 25
    assert limits["default_search_limit"] == 5
    assert limits["since_days_max"] == 365
    assert limits["default_since_days"] == 14
    assert limits["nyc_fetch_cap_rows"] == 500
    caveats = " ".join(result["caveats"]).lower()
    assert "public record" in caveats
    assert "zoning" in caveats and "legal advice" in caveats
    assert "lag" in caveats
    assert "dob now" in caveats
    notes = " ".join(result["notes"]).lower()
    assert "2027-01-02" in notes
    assert "no api key" in notes
    assert "pre_filing_date" in notes  # records the rejected legacy column name


def test_settings_clamp_to_documented_ranges(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path, request_timeout_seconds=999, default_search_limit=99, default_since_days=999)
    status = store_mod.PermitsStore(services).status()
    assert status["timeout_seconds"] == 120.0
    assert status["settings"]["default_search_limit"] == 25
    assert status["settings"]["default_since_days"] == 365

    services = _services(tmp_path, request_timeout_seconds=0, default_search_limit=0, default_since_days=0)
    status = store_mod.PermitsStore(services).status()
    assert status["timeout_seconds"] == 1.0
    assert status["settings"]["default_search_limit"] == 1
    assert status["settings"]["default_since_days"] == 1


def test_normalizers_handle_live_shapes_and_missing_fields():
    store_mod = submodule("store")
    nyc_row = _fixture("nyc_recent_rows.json")[0]
    full = store_mod.normalize_nyc_row(nyc_row)
    assert full["city"] == "nyc"
    assert full["id"] == "421846541"
    assert full["job_number"] == "421846541"
    assert full["job_s1_no"] == "3470706"
    assert full["doc"] == "01"
    assert full["type"] == "SI"
    assert full["status"] == "APPLICATION PROCESSED - ENTIRE"
    assert full["borough"] == "QUEENS"
    assert full["address"] == "160-66 ROCKAWAY BLVD, QUEENS"
    assert full["filed_date"] == "2026-12-31"
    assert full["issue_date"] is None
    assert full["latest_action_date"] == "2026-12-31"
    assert full["cost"] == 0.0
    assert full["applicant"] == "MARC PILOTTA"
    assert full["applicant_name"] == "MARC PILOTTA"
    assert full["applicant_title"] == "PE"
    assert full["owner"] == "WILDFLOWER JFK NORTH LLC"
    assert full["contractor"] is None
    assert full["lat"] == 40.664259
    assert full["lon"] == -73.777749
    assert full["zip"] is None
    assert full["url"] == store_mod.NYC_PAGE

    chi_row = _fixture("chi_recent_rows.json")[0]
    chi = store_mod.normalize_chi_row(chi_row)
    assert chi["city"] == "chicago"
    assert chi["id"] == "N3013000"
    assert chi["permit_number"] == "B200520841"
    assert chi["type"] == "PERMIT – EXPRESS PERMIT PROGRAM"
    assert chi["status"] == "ACTIVE"
    assert chi["address"] == "2103 N HOYNE AVE"
    assert chi["filed_date"] == "2026-12-28"
    assert chi["issue_date"] == "2027-01-01"
    assert chi["cost"] == 100000.0
    assert chi["owner"] == "KAZEE NICOLE"
    assert chi["applicant"] == "SMITH KEVIN E"
    assert chi["contractor"] == "ALLPRO CONTRACTING"
    assert len(chi["contacts"]) == 5
    assert chi["lat"] == pytest.approx(41.92009728103693)
    assert chi["lon"] == pytest.approx(-87.68003036133553)
    assert chi["community_area"] == 22
    assert chi["ward"] == 32
    assert chi["url"] == store_mod.CHI_PAGE

    sparse = store_mod.normalize_nyc_row(
        {"pre__filing_date": "bad-date", "initial_cost": "$1,234.50"}
    )
    assert sparse["filed_date"] is None
    assert sparse["cost"] == 1234.5
    assert sparse["address"] is None
    assert sparse["lat"] is None and sparse["lon"] is None
    sparse_chi = store_mod.normalize_chi_row({"latitude": "999", "reported_cost": "oops"})
    assert sparse_chi["lat"] is None
    assert sparse_chi["cost"] is None
    assert sparse_chi["id"] == ""


def test_nyc_search_normalizes_and_uses_safe_soql(tmp_path, monkeypatch):
    store_mod = submodule("store")
    monkeypatch.setattr(store_mod, "_today", lambda: TODAY)
    fetch, calls = _fetcher({"ic3t-wcy2.json": _fixture("nyc_recent_rows.json")})
    services = _services(tmp_path)
    result = store_mod.PermitsStore(services, fetcher=fetch).search(
        "nyc", "ROCKAWAY", since_days=30, limit=25
    )

    assert result["city"] == "nyc"
    assert result["query"] == "ROCKAWAY"
    assert result["since_days"] == 30
    assert result["since_date"] == "2026-12-03"
    assert result["limit"] == 25
    assert result["count"] == 3 and result["matched"] == 3 and result["returned"] == 3
    assert result["truncated"] is False
    assert result["source_url"] == store_mod.NYC_PAGE
    for row in result["results"]:
        assert set(row) == SEARCH_KEYS
    first = result["results"][0]
    assert first["city"] == "nyc"
    assert first["id"] == "421846541"
    assert first["type"] == "SI"
    assert first["status"] == "APPLICATION PROCESSED - ENTIRE"
    assert first["address"] == "160-66 ROCKAWAY BLVD, QUEENS"
    assert first["borough"] == "QUEENS"
    assert first["filed_date"] == "2026-12-31"
    assert first["cost"] == 0.0
    assert first["applicant"] == "MARC PILOTTA"
    assert first["contractor"] is None
    assert first["lat"] == 40.664259
    assert first["url"] == store_mod.NYC_PAGE

    url, headers = calls[0]
    parsed = urllib.parse.urlparse(url)
    assert parsed.scheme == "https" and parsed.netloc == "data.cityofnewyork.us"
    query = urllib.parse.parse_qs(parsed.query)
    assert query["$order"] == ["pre__filing_date DESC"]
    assert query["$q"] == ["ROCKAWAY"]
    assert query["$limit"] == ["125"]  # max(limit*5, 100)
    where = query["$where"][0]
    assert "pre__filing_date LIKE '12/%/2026'" in where
    assert "pre__filing_date LIKE '01/%/2027'" in where
    assert "pre__filing_date LIKE '1/%/2027'" in where
    assert "job_description" in query["$select"][0]
    assert headers["User-Agent"] == USER_AGENT
    assert "application/json" in headers["Accept"]


def test_nyc_search_filters_old_rows_dedupes_and_escapes_literals(tmp_path, monkeypatch):
    store_mod = submodule("store")
    monkeypatch.setattr(store_mod, "_today", lambda: TODAY)
    good = _fixture("nyc_recent_rows.json")[0]
    old = dict(good, job__="999999999", job_s1_no="111", pre__filing_date="09/09/2020")
    dup_same_doc = dict(good, doc__="1")
    payload = [good, dup_same_doc, old]
    fetch, calls = _fetcher({"ic3t-wcy2.json": payload})
    services = _services(tmp_path)
    store = store_mod.PermitsStore(services, fetcher=fetch)

    result = store.search("nyc", "160 O'BRIEN ST", since_days=30, limit=10)
    assert result["matched"] == 1 and result["returned"] == 1
    assert result["results"][0]["id"] == "421846541"
    query = urllib.parse.parse_qs(urllib.parse.urlparse(calls[0][0]).query)
    assert "$q" not in query
    where = query["$where"][0]
    assert "upper(house__ || ' ' || street_name) LIKE '%160 O''BRIEN ST%'" in where
    assert "upper(street_name) LIKE '%160 O''BRIEN ST%'" in where

    # Borough filter and single-quote escaping in equality.
    result = store.search("nyc", borough="new york", limit=10)
    query = urllib.parse.parse_qs(urllib.parse.urlparse(calls[1][0]).query)
    assert "borough='MANHATTAN'" in query["$where"][0]


def test_nyc_search_truncation_disclosed(tmp_path, monkeypatch):
    store_mod = submodule("store")
    monkeypatch.setattr(store_mod, "_today", lambda: TODAY)
    rows = []
    for index in range(6):
        base = dict(_fixture("nyc_recent_rows.json")[0])
        base["job__"] = f"42184654{index}"
        base["job_s1_no"] = f"347070{index}"
        base["doc__"] = "01"
        base["pre__filing_date"] = f"12/{20 + index:02d}/2026"
        base["house__"] = str(100 + index)
        rows.append(base)
    fetch, calls = _fetcher({"ic3t-wcy2.json": rows})
    result = store_mod.PermitsStore(_services(tmp_path), fetcher=fetch).search(
        "nyc", limit=2
    )
    assert result["matched"] == 6
    assert result["returned"] == 2 and result["count"] == 2
    assert result["truncated"] is True
    assert [row["id"] for row in result["results"]] == ["421846545", "421846544"]
    assert result["notes"] and "newest 2 of 6" in result["notes"][0]


def test_chicago_search_normalizes_and_uses_escaped_address_like(tmp_path, monkeypatch):
    store_mod = submodule("store")
    monkeypatch.setattr(store_mod, "_today", lambda: TODAY)
    fetch, calls = _fetcher({"ydr8-5enu.json": _fixture("chi_recent_rows.json")})
    services = _services(tmp_path)
    store = store_mod.PermitsStore(services, fetcher=fetch)

    result = store.search("chicago", "ALLPRO", since_days=30, limit=2)
    assert result["city"] == "chicago"
    assert result["count"] == 2 and result["returned"] == 2
    first = result["results"][0]
    assert set(first) == SEARCH_KEYS
    assert first["city"] == "chicago"
    assert first["id"] == "N3013000"
    assert first["type"] == "PERMIT – EXPRESS PERMIT PROGRAM"
    assert first["status"] == "ACTIVE"
    assert first["address"] == "2103 N HOYNE AVE"
    assert first["filed_date"] == "2026-12-28"
    assert first["issue_date"] == "2027-01-01"
    assert first["cost"] == 100000.0
    assert first["applicant"] == "SMITH KEVIN E"
    assert first["contractor"] == "ALLPRO CONTRACTING"
    assert first["lat"] == pytest.approx(41.92009728103693)
    assert first["url"] == store_mod.CHI_PAGE

    query = urllib.parse.parse_qs(urllib.parse.urlparse(calls[0][0]).query)
    assert query["$q"] == ["ALLPRO"]
    assert query["$order"] == ["issue_date DESC"]
    assert query["$limit"] == ["2"]
    assert query["$where"] == ["issue_date >= '2026-12-03T00:00:00.000'"]

    # Address-like queries use SoQL LIKE with escaped quotes; no $q.
    result = store.search("chicago", "2103 O'BRIEN AVE", since_days=30, limit=2)
    query = urllib.parse.parse_qs(urllib.parse.urlparse(calls[1][0]).query)
    assert "$q" not in query
    assert "2103 O''BRIEN AVE" in query["$where"][0]
    assert "upper(street_number || ' ' || street_direction || ' ' || street_name) LIKE" in (
        query["$where"][0]
    )
    assert result["notes"] and "SoQL LIKE" in result["notes"][0]


def test_chicago_search_drops_pre_cutoff_rows_and_dedupes(tmp_path, monkeypatch):
    store_mod = submodule("store")
    monkeypatch.setattr(store_mod, "_today", lambda: TODAY)
    new_row = _fixture("chi_recent_rows.json")[0]
    old_row = dict(new_row, id="OLD1", permit_="OLD-PERMIT", issue_date="2025-01-01T00:00:00.000")
    payload = [new_row, dict(new_row), old_row]
    fetch, calls = _fetcher({"ydr8-5enu.json": payload})
    result = store_mod.PermitsStore(_services(tmp_path), fetcher=fetch).search(
        "chicago", since_days=30, limit=10
    )
    # Server-side filter is tested by the URL; client also drops pre-cutoff rows defensively.
    assert result["matched"] == 1 and result["returned"] == 1
    assert result["results"][0]["id"] == "N3013000"


def test_detail_nyc_and_chicago_normalizes_full_records(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"ic3t-wcy2.json": _fixture("nyc_detail_rows.json")})
    services = _services(tmp_path)
    store = store_mod.PermitsStore(services, fetcher=fetch)

    result = store.detail("nyc", "421846541")
    assert result["ok"] is True and result["city"] == "nyc"
    assert result["id"] == "421846541"
    assert result["job_number"] == "421846541"
    assert result["job_s1_no"] == "3470706"
    assert result["address"] == "160-66 ROCKAWAY BLVD, QUEENS"
    assert result["filed_date"] == "2026-12-31"
    assert result["cost"] == 0.0
    assert result["applicant"] == "MARC PILOTTA"
    assert result["owner"] == "WILDFLOWER JFK NORTH LLC"
    assert result["records_matched"] == 1 and result["duplicate_rows"] == 0
    assert result["source_url"] == store_mod.NYC_PAGE
    query = urllib.parse.parse_qs(urllib.parse.urlparse(calls[0][0]).query)
    assert query["$where"] == ["job__='421846541' OR job_s1_no='421846541'"]

    # Lookup by job_s1_no also resolves through the same OR clause.
    store.detail("nyc", "3470706")
    query = urllib.parse.parse_qs(urllib.parse.urlparse(calls[1][0]).query)
    assert query["$where"] == ["job__='3470706' OR job_s1_no='3470706'"]

    # Duplicate NYC rows collapse and are counted.
    base = _fixture("nyc_detail_rows.json")[0]
    dup_a = dict(base, doc__="1", pre__filing_date="12/31/2026")
    dup_b = dict(base, doc__="01", pre__filing_date="12/31/2026")
    fetch, _ = _fetcher({"ic3t-wcy2.json": [dup_a, dup_b]})
    deduped = store_mod.PermitsStore(services, fetcher=fetch).detail("nyc", "421846541")
    assert deduped["records_matched"] == 2 and deduped["duplicate_rows"] == 1
    assert deduped["notes"]

    fetch, calls = _fetcher({"ydr8-5enu.json": _fixture("chi_detail_rows.json")})
    chi = store_mod.PermitsStore(services, fetcher=fetch).detail("chicago", "N3013000")
    assert chi["city"] == "chicago"
    assert chi["id"] == "N3013000"
    assert chi["permit_number"] == "B200520841"
    assert chi["type"] == "PERMIT – EXPRESS PERMIT PROGRAM"
    assert chi["status"] == "ACTIVE"
    assert chi["permit_milestone"] == "INSPECTIONS"
    assert chi["address"] == "2103 N HOYNE AVE"
    assert chi["filed_date"] == "2026-12-28"
    assert chi["issue_date"] == "2027-01-01"
    assert chi["cost"] == 100000.0
    assert chi["owner"] == "KAZEE NICOLE"
    assert chi["applicant"] == "SMITH KEVIN E"
    assert chi["contractor"] == "ALLPRO CONTRACTING"
    assert len(chi["contacts"]) == 5
    assert chi["community_area"] == 22 and chi["ward"] == 32
    assert chi["records_matched"] == 1 and chi["duplicate_rows"] == 0
    query = urllib.parse.parse_qs(urllib.parse.urlparse(calls[0][0]).query)
    assert query["$where"] == ["id='N3013000' OR permit_='N3013000'"]


def test_detail_not_found_and_invalid_ids(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path)
    empty, calls = _fetcher({"ic3t-wcy2.json": [], "ydr8-5enu.json": []})
    store = store_mod.PermitsStore(services, fetcher=empty)
    with pytest.raises(store_mod.PermitsError) as excinfo:
        store.detail("nyc", "421846541")
    assert excinfo.value.reason == "not_found"
    with pytest.raises(store_mod.PermitsError) as excinfo:
        store.detail("chicago", "N3013000")
    assert excinfo.value.reason == "not_found"

    for bad in ("", "bad id!", "x" * 70, "a'b"):
        with pytest.raises(store_mod.PermitsError) as excinfo:
            store.detail("nyc", bad)
        assert excinfo.value.reason == "invalid_id"
    with pytest.raises(store_mod.PermitsError) as excinfo:
        store.detail("boston", "abc")
    assert excinfo.value.reason == "invalid_city"


def test_recent_nyc_chicago_and_fallback(tmp_path, monkeypatch):
    store_mod = submodule("store")
    monkeypatch.setattr(store_mod, "_today", lambda: TODAY)
    services = _services(tmp_path)
    fetch, calls = _fetcher({"ic3t-wcy2.json": _fixture("nyc_recent_rows.json")})
    result = store_mod.PermitsStore(services, fetcher=fetch).recent("nyc", limit=2)
    assert result["city"] == "nyc"
    assert result["count"] == 2 and result["matched"] == 3
    assert result["truncated"] is True
    assert [row["id"] for row in result["results"]] == ["421846541", "421846499"]
    query = urllib.parse.parse_qs(urllib.parse.urlparse(calls[0][0]).query)
    assert "pre__filing_date LIKE '10/%/2026'" in query["$where"][0]
    assert "pre__filing_date LIKE '12/%/2026'" in query["$where"][0]

    # Empty 90-day response widens to 365 days and notes it.
    def fallback_fetch(url, headers):
        calls.append((url, headers))
        query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        if "pre__filing_date LIKE '01/%/2026'" in query["$where"][0]:
            return _fixture("nyc_recent_rows.json")
        return []

    calls.clear()
    result = store_mod.PermitsStore(services, fetcher=fallback_fetch).recent("nyc", limit=2)
    assert len(calls) == 2
    assert result["count"] == 2
    assert any("365" in note for note in result["notes"])

    fetch, calls = _fetcher({"ydr8-5enu.json": _fixture("chi_recent_rows.json")})
    chi = store_mod.PermitsStore(services, fetcher=fetch).recent("chicago", limit=2)
    assert chi["city"] == "chicago"
    assert chi["count"] == 2 and chi["matched"] == 2
    assert chi["truncated"] is False
    assert [row["id"] for row in chi["results"]] == ["N3013000", "N3012512"]
    query = urllib.parse.parse_qs(urllib.parse.urlparse(calls[0][0]).query)
    assert query["$order"] == ["issue_date DESC"] and query["$limit"] == ["2"]


def test_search_and_detail_validation(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path)
    store = store_mod.PermitsStore(services, fetcher=lambda url, headers: None)
    for args, kwargs, reason in [
        (("boston",), {}, "invalid_city"),
        (("nyc", "x" * 121), {}, "invalid_query"),
        (("nyc", "%"), {}, "invalid_query"),
        (("nyc",), {"borough": "CHICAGO"}, "invalid_borough"),
        (("chicago",), {"borough": "BRONX"}, "invalid_request"),
        (("nyc",), {"since_days": 0}, "invalid_since_days"),
        (("nyc",), {"since_days": 366}, "invalid_since_days"),
    ]:
        with pytest.raises(store_mod.PermitsError) as excinfo:
            store.search(*args, **kwargs)
        assert excinfo.value.reason == reason

    # Values are clamped at the store boundary even when called directly.
    fetch, calls = _fetcher({"ic3t-wcy2.json": []})
    store = store_mod.PermitsStore(services, fetcher=fetch)
    assert store.search("nyc", limit=99)["limit"] == 25
    assert store.search("nyc", limit=0)["limit"] == 1
    assert store.search("nyc", since_days=None)["since_days"] == 30


def test_default_urllib_path_offline_and_gzip(tmp_path, monkeypatch):
    store_mod = submodule("store")
    monkeypatch.setattr(store_mod, "_today", lambda: TODAY)
    captured = {}

    def fake_urlopen(request, timeout=None):
        captured["url"] = request.full_url
        captured["headers"] = {key.lower(): value for key, value in request.header_items()}
        captured["timeout"] = timeout
        captured["method"] = request.get_method()
        return _FakeResponse(_fixture("nyc_recent_rows.json"))

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    services = _services(tmp_path, request_timeout_seconds=7)
    result = store_mod.PermitsStore(services).search("nyc", limit=2)
    assert result["count"] == 2
    assert captured["url"].startswith("https://data.cityofnewyork.us/resource/ic3t-wcy2.json?")
    assert captured["headers"]["user-agent"] == USER_AGENT
    assert "application/json" in captured["headers"]["accept"]
    assert captured["timeout"] == 7.0
    assert captured["method"] == "GET"

    body = gzip.compress(json.dumps(_fixture("chi_recent_rows.json")).encode("utf-8"))

    def gzip_urlopen(request, timeout=None):
        return _FakeResponse(raw=body)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", gzip_urlopen)
    assert store_mod.PermitsStore(services).recent("chicago", limit=1)["count"] == 1


def test_urllib_error_mapping(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    monkeypatch.setattr(store_mod, "_today", lambda: TODAY)
    services = _services(tmp_path)

    def raise_exc(exc):
        def fake_urlopen(request, timeout=None):
            raise exc

        monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)

    raise_exc(urllib.error.HTTPError("https://x", 429, "Too Many Requests", {}, None))
    result = tools_mod.search(services, tools_mod.PermitsSearchParams(city="nyc"))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "rate_limit"
    assert "429" in result.message

    raise_exc(urllib.error.HTTPError("https://x", 400, "Bad Request", {}, None))
    result = tools_mod.search(services, tools_mod.PermitsSearchParams(city="nyc"))
    assert isinstance(result, ToolError) and result.details["reason"] == "bad_request"

    raise_exc(urllib.error.HTTPError("https://x", 404, "Not Found", {}, None))
    result = tools_mod.detail(services, tools_mod.PermitsDetailParams(city="nyc", id="123"))
    assert isinstance(result, ToolError) and result.details["reason"] == "not_found"

    raise_exc(urllib.error.HTTPError("https://x", 500, "Server Error", {}, None))
    result = tools_mod.recent(services, tools_mod.PermitsRecentParams(city="chicago"))
    assert isinstance(result, ToolError) and result.details["reason"] == "http"

    raise_exc(urllib.error.URLError("offline"))
    result = tools_mod.search(services, tools_mod.PermitsSearchParams(city="nyc"))
    assert isinstance(result, ToolError) and result.details["reason"] == "network"

    raise_exc(TimeoutError("slow"))
    result = tools_mod.detail(services, tools_mod.PermitsDetailParams(city="chicago", id="N1"))
    assert isinstance(result, ToolError) and result.details["reason"] == "network"

    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(raw=b"<html>not json</html>"),
    )
    result = tools_mod.search(services, tools_mod.PermitsSearchParams(city="nyc"))
    assert isinstance(result, ToolError) and result.details["reason"] == "bad_upstream_response"

    monkeypatch.setattr(store_mod, "MAX_BODY_BYTES", 32)
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(raw=b"x" * 64),
    )
    result = tools_mod.search(services, tools_mod.PermitsSearchParams(city="nyc"))
    assert isinstance(result, ToolError) and result.details["reason"] == "too_large"


def test_helpers_soql_escaping_and_month_patterns():
    store_mod = submodule("store")
    assert store_mod._soql_literal("O'Brien") == "'O''Brien'"
    assert store_mod._soql_literal("x") == "'x'"
    patterns = store_mod._month_patterns(date(2026, 12, 3), date(2027, 1, 2))
    assert patterns == ["12/%/2026", "01/%/2027", "1/%/2027"]
    assert store_mod._looks_like_address("2103 N HOYNE")
    assert not store_mod._looks_like_address("BROADWAY")
    assert not store_mod._looks_like_address("ALLPRO")
    assert store_mod._looks_like_address("CLARK ST")
    assert not store_mod._looks_like_address("SMITH KEVIN")


def test_tools_through_testhost_and_toolerror_boundaries(tmp_path, monkeypatch):
    store_mod = submodule("store")
    monkeypatch.setattr(store_mod, "_today", lambda: TODAY)

    def fake_urlopen(request, timeout=None):
        url = urllib.parse.unquote(request.full_url)
        if "N3013000" in url:
            return _FakeResponse(_fixture("chi_detail_rows.json"))
        if "ic3t-wcy2.json" in url:
            if "999999999" in url:
                return _FakeResponse([])
            if "job__=" in url:
                return _FakeResponse(_fixture("nyc_detail_rows.json"))
            return _FakeResponse(_fixture("nyc_recent_rows.json"))
        return _FakeResponse(_fixture("chi_recent_rows.json"))

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    home = _host(tmp_path)
    with home:
        status = home.call_tool("permits_status", {})
        assert status["ok"] is True and status["keyless"] is True
        assert status["sources"]["nyc"]["dataset_id"] == "ic3t-wcy2"

        search = home.call_tool("permits_search", {"city": "nyc", "query": "ROCKAWAY", "limit": 2})
        assert search["city"] == "nyc" and search["results"][0]["id"] == "421846541"

        chi_search = home.call_tool("permits_search", {"city": "chicago", "limit": 2})
        assert chi_search["results"][0]["id"] == "N3013000"

        detail = home.call_tool("permits_detail", {"city": "nyc", "id": "421846541"})
        assert detail["job_s1_no"] == "3470706"

        chi_detail = home.call_tool("permits_detail", {"city": "chicago", "id": "N3013000"})
        assert chi_detail["permit_number"] == "B200520841"

        recent = home.call_tool("permits_recent", {"city": "nyc", "limit": 2})
        assert recent["count"] == 2

        bad_borough = home.call_tool("permits_search", {"city": "nyc", "borough": "CHICAGO"})
        assert isinstance(bad_borough, ToolError)
        assert bad_borough.details["reason"] == "invalid_borough"

        missing = home.call_tool("permits_detail", {"city": "nyc", "id": "999999999"})
        assert isinstance(missing, ToolError) and missing.details["reason"] == "not_found"

        with pytest.raises(ArgumentError):
            home.call_tool("permits_search", {"city": "boston"})
        with pytest.raises(ArgumentError):
            home.call_tool("permits_search", {"city": "nyc", "since_days": 0})
        with pytest.raises(ArgumentError):
            home.call_tool("permits_search", {"city": "nyc", "limit": 26})
        with pytest.raises(ArgumentError):
            home.call_tool("permits_search", {"city": "nyc", "bogus": 1})
        with pytest.raises(ArgumentError):
            home.call_tool("permits_detail", {"city": "nyc"})


def test_internal_errors_are_returned_not_raised(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    services = _services(tmp_path)

    def boom(*args, **kwargs):
        raise RuntimeError("kaboom")

    for name in ("status", "search", "detail", "recent"):
        monkeypatch.setattr(store_mod.PermitsStore, name, boom)
    assert isinstance(tools_mod.status(services), ToolError)
    assert tools_mod.status(services).details["reason"] == "internal"
    assert tools_mod.search(services, tools_mod.PermitsSearchParams(city="nyc")).details[
        "reason"
    ] == "internal"
    assert tools_mod.detail(services, tools_mod.PermitsDetailParams(city="nyc", id="1")).details[
        "reason"
    ] == "internal"
    assert tools_mod.recent(services, tools_mod.PermitsRecentParams(city="nyc")).details[
        "reason"
    ] == "internal"


def test_cli_offline_surface(tmp_path, monkeypatch):
    store_mod = submodule("store")
    monkeypatch.setattr(store_mod, "_today", lambda: TODAY)

    def fake_urlopen(request, timeout=None):
        url = urllib.parse.unquote(request.full_url)
        if "data.cityofchicago.org" in url:
            if "id=" in url or "permit_" in url:
                return _FakeResponse(_fixture("chi_detail_rows.json"))
            return _FakeResponse(_fixture("chi_recent_rows.json"))
        if "job__=" in url:
            return _FakeResponse(_fixture("nyc_detail_rows.json"))
        return _FakeResponse(_fixture("nyc_recent_rows.json"))

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    home = _host(tmp_path)
    with home:
        root = home.run_command("permits", [])
        assert root.status == 0 and "eva permits search" in root.text

        status_text = home.run_command("permits status", [])
        assert status_text.status == 0
        assert "ic3t-wcy2" in status_text.text and "ydr8-5enu" in status_text.text

        status_json = home.run_command("permits status", ["--json"])
        assert status_json.status == 0
        payload = json.loads(status_json.text)
        assert payload["keyless"] is True and payload["timeout_seconds"] == 15.0

        search_json = home.run_command(
            "permits search", ["nyc", "ROCKAWAY", "--limit", "2", "--json"]
        )
        assert search_json.status == 0
        search = json.loads(search_json.text)
        assert search["city"] == "nyc"
        assert search["results"][0]["id"] == "421846541"

        search_text = home.run_command("permits search", ["chicago"])
        assert search_text.status == 0
        assert "HOYNE AVE" in search_text.text

        clamped = home.run_command(
            "permits search", ["nyc", "--limit", "99", "--json"]
        )
        assert clamped.status == 0 and json.loads(clamped.text)["limit"] == 25

        detail_json = home.run_command(
            "permits detail", ["chicago", "N3013000", "--json"]
        )
        assert detail_json.status == 0
        detail = json.loads(detail_json.text)
        assert detail["permit_number"] == "B200520841"
        assert detail["contractor"] == "ALLPRO CONTRACTING"

        detail_text = home.run_command("permits detail", ["nyc", "421846541"])
        assert detail_text.status == 0
        assert "160-66 ROCKAWAY BLVD" in detail_text.text

        recent_json = home.run_command("permits recent", ["nyc", "--limit", "2", "--json"])
        assert recent_json.status == 0
        assert json.loads(recent_json.text)["count"] == 2

        bad_detail = home.run_command("permits detail", ["nyc", "bad id!"])
        assert bad_detail.status == 1 and bad_detail.text.startswith("✗")

        def offline(request, timeout=None):
            raise urllib.error.URLError("no route")

        monkeypatch.setattr(store_mod.urllib.request, "urlopen", offline)
        failed = home.run_command("permits search", ["nyc"])
        assert failed.status == 1 and failed.text.startswith("✗")
        assert "network" in failed.text.lower()


def test_readme_and_licence_files_present():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for marker in (
        "ic3t-wcy2",
        "ydr8-5enu",
        "data.cityofnewyork.us",
        "data.cityofchicago.org",
        "pre__filing_date",
        "permit_",
        "permits_search",
        "permits_detail",
        "permits_recent",
        "zoning",
    ):
        assert marker in readme
    assert "LICENSE" in {p.name for p in ROOT.iterdir()}
    licence = (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert "MIT License" in licence and "Akita Labs" in licence
