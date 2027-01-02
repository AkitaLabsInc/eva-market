"""dining-inspections: NYC/Chicago Socrata normalization, errors, tools and CLI (offline)."""
from __future__ import annotations

import json
import urllib.parse
from datetime import UTC, datetime

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from dining_inspections_test_support import ROOT, load_package, submodule

PLUGIN_ID = "dining-inspections"
FIXED_CLOCK = 1_800_000_000.0
FIXED_ISO = datetime.fromtimestamp(FIXED_CLOCK, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class FakeFetcher:
    def __init__(self, routes):
        self.routes = sorted(routes, key=lambda item: -len(item[0]))
        self.requests = []

    def __call__(self, url, *, method="GET", headers=None, body=None, timeout=20.0):
        self.requests.append({
            "url": url, "method": method, "headers": dict(headers or {}),
            "body": body, "timeout": timeout,
        })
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


def _query(url):
    return {
        key: values[0]
        for key, values in urllib.parse.parse_qs(
            urllib.parse.urlsplit(url).query, keep_blank_values=True
        ).items()
    }


NYC_ACTION = "Violations were cited in the following area(s)."


def nyc_row(**overrides):
    row = {
        "camis": "41514254", "dba": "ELIM DELI CAFE", "boro": "Manhattan",
        "building": "851", "street": "LEXINGTON AVENUE", "zipcode": "10065",
        "phone": "2124398320", "cuisine_description": "Sandwiches",
        "inspection_date": "2026-12-30T00:00:00.000", "action": NYC_ACTION,
        "violation_code": "04L",
        "violation_description": "Evidence of mice or live mice in establishment's food or non-food areas.",
        "critical_flag": "Critical", "score": "31", "grade": "Z",
        "grade_date": "2026-12-30T00:00:00.000", "record_date": "2027-01-01T06:00:28.000",
        "inspection_type": "Cycle Inspection / Re-inspection",
        "latitude": "40.765622651071", "longitude": "-73.96569031079",
        "location": {"type": "Point", "coordinates": [-73.96569031079, 40.765622651071]},
    }
    row.update(overrides)
    return row


NYC_ELIM_CRITICAL = nyc_row()
NYC_ELIM_NONCRITICAL = nyc_row(
    violation_code="08A",
    violation_description="Establishment is not free of harborage or conditions conducive to rodents, insects or other pests.",
    critical_flag="Not Critical",
)
NYC_ELIM_OLD = nyc_row(
    inspection_date="2026-08-04T00:00:00.000",
    inspection_type="Cycle Inspection / Initial Inspection",
    grade="A", grade_date="2026-08-20T00:00:00.000", score="12",
    violation_code="02B", violation_description="Hot foods not held at or above 140°F.",
    critical_flag="Critical",
)
NYC_BRADO_LATEST = nyc_row(
    camis="50037525", dba="BRADO THIN CRUST PIZZA", boro="Brooklyn",
    building="123", street="BEDFORD AVENUE", zipcode="11211", cuisine_description="Pizza",
    inspection_type="Cycle Inspection / Initial Inspection",
    violation_code="10F", violation_description="Non-food contact surfaces not kept clean.",
    critical_flag="Not Critical", score="8", grade=None, grade_date=None,
    latitude=None, longitude=None, location=None,
)
NYC_BRADO_OLD = nyc_row(
    camis="50037525", dba="BRADO THIN CRUST PIZZA", boro="Brooklyn",
    building="123", street="BEDFORD AVENUE", zipcode="11211", cuisine_description="Pizza",
    inspection_date="2026-06-01T00:00:00.000", score="10", grade="A",
    grade_date="2026-06-10T00:00:00.000", violation_code="10F",
    violation_description="Old violation.", critical_flag="Not Critical",
    latitude=None, longitude=None, location=None,
)
NYC_LUIGI = nyc_row(
    camis="50138556", dba="LUIGI'S PIZZA AND TACOS", boro="Brooklyn",
    building="50", street="PULASKI STREET", zipcode="11211", cuisine_description="Pizza",
    inspection_type="Cycle Inspection / Initial Inspection",
    violation_code="08A", violation_description="Pests present.", critical_flag="Not Critical",
    score="20", grade=None, grade_date=None,
)
NYC_ALL_ROWS = [NYC_ELIM_CRITICAL, NYC_ELIM_NONCRITICAL, NYC_ELIM_OLD,
                NYC_BRADO_LATEST, NYC_BRADO_OLD, NYC_LUIGI]


def chi_row(**overrides):
    row = {
        "inspection_id": "2627418", "dba_name": "EL POLLO REAL INC", "aka_name": "EL POLLO REAL",
        "license_": "2560316", "facility_type": "Restaurant", "risk": "Risk 1 (High)",
        "address": "6330 S PULASKI RD", "city": "CHICAGO", "state": "IL", "zip": "60629",
        "inspection_date": "2026-12-31T00:00:00.000", "inspection_type": "Complaint",
        "results": "No Entry", "latitude": "41.77768461403218",
        "longitude": "-87.72288294447827",
        "location": {"latitude": "41.77768461403218", "longitude": "-87.72288294447827"},
    }
    row.update(overrides)
    return row


CHI_POLLO_LATEST = chi_row()
CHI_POLLO_PASS = chi_row(
    inspection_id="2600001", inspection_date="2026-05-01T00:00:00.000",
    inspection_type="Canvass", results="Pass",
    violations=(
        "10. ADEQUATE HANDWASHING SINKS PROPERLY SUPPLIED AND ACCESSIBLE - Comments: "
        "PAPER TOWELS MISSING. PRIORITY FOUNDATION VIOLATION. 7-38-030(C) NO CITATION ISSUED. | "
        "55. PHYSICAL FACILITIES INSTALLED, MAINTAINED & CLEAN - Comments: FLOOR DIRTY."
    ),
)
CHI_POLLO_FAIL = chi_row(
    inspection_id="2590000", inspection_date="2025-11-20T00:00:00.000",
    inspection_type="Complaint", results="Fail",
    violations=(
        "38. INSECTS, RODENTS, & ANIMALS NOT PRESENT - Comments: RODENT ACTIVITY. "
        "PRIORITY VIOLATION. 7-38-020(A) CITATION ISSUED. | "
        "47. FOOD & NON-FOOD CONTACT SURFACES CLEANABLE - Comments: BAGS."
    ),
)
CHI_PICKLE = chi_row(
    inspection_id="2648737", dba_name="CHICAGO PICKLE EATERY", aka_name="CHICAGO PICKLE EATERY",
    license_="3119006", address="4706-4712 N BROADWAY", zip="60640",
    inspection_date="2026-12-31T00:00:00.000", inspection_type="License",
    results="Not Ready", latitude=None, longitude=None, location=None,
)
CHI_NO_LICENSE = chi_row(
    inspection_id="9999999", dba_name="MYSTERY CART", aka_name=None, license_=None,
    address="1 W STATE ST", inspection_date="2026-12-30T00:00:00.000",
    results="Business Not Located", violations="", latitude=None, longitude=None, location=None,
)


def _settings(**extra):
    base = {"timeout_seconds": 20}
    base.update(extra)
    return base


def _store(tmp_path, fetcher, **settings):
    store_mod = submodule("store")
    services = FakeServices(profile_home=tmp_path, settings=_settings(**settings)).to_services()
    return store_mod.DiningStore(services, fetcher=fetcher, clock=lambda: FIXED_CLOCK)


def _host(tmp_path, **settings):
    module = load_package()
    services = FakeServices(profile_home=tmp_path, settings=_settings(**settings))
    return TestHost(module.plugin, services=services, plugin_id=PLUGIN_ID)


# ── manifest / declarations ────────────────────────────────────────────────────


def test_manifest_and_tool_declarations():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == ["dining_detail", "dining_recent", "dining_search", "dining_status"]
    assert {tool.toolset for tool in module.plugin.tools} == {"dining-inspections"}
    declarations = module.plugin.declarations()
    assert declarations["provides_tools"] == names
    assert declarations["provides_hooks"] == []
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: dining-inspections" in text
    assert "manifest_version: 2" in text
    assert "version: 0.1.0" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    for name in names:
        assert f"  - {name}" in text
    assert "timeout_seconds:" in text
    assert "43nn-pn8j" in text and "4ijn-s7e5" in text


# ── status ─────────────────────────────────────────────────────────────────────


def test_status_without_and_with_probe(tmp_path):
    fake = FakeFetcher([
        ("43nn-pn8j.json", [NYC_ELIM_CRITICAL]),
        ("4ijn-s7e5.json", [CHI_POLLO_LATEST]),
    ])
    store = _store(tmp_path, fake)
    status = store.status()
    assert status["ok"] is True and "probe" not in status
    assert status["keyless"] is True
    assert set(status["sources"]) == {"nyc", "chicago"}
    assert status["sources"]["nyc"]["verified"] is True
    assert status["sources"]["nyc"]["dataset_id"] == "43nn-pn8j"
    assert status["sources"]["chicago"]["dataset_id"] == "4ijn-s7e5"
    assert any("historical snapshots" in caveat for caveat in status["caveats"])
    assert fake.requests == []

    probed = store.status(probe=True)
    assert probed["probe"]["nyc"] == {"reachable": True, "latest_inspection_date": "2026-12-30"}
    assert probed["probe"]["chicago"] == {"reachable": True, "latest_inspection_date": "2026-12-31"}
    assert len(fake.requests) == 2
    params = _query(fake.requests[0]["url"])
    assert params["$where"] == "inspection_date IS NOT NULL"
    assert params["$order"] == "inspection_date DESC"
    assert params["$limit"] == "1"

    failing = _store(tmp_path, FakeFetcher([
        ("43nn-pn8j.json", (503, b"down")),
        ("4ijn-s7e5.json", [CHI_POLLO_LATEST]),
    ]))
    degraded = failing.status(probe=True)
    assert degraded["ok"] is True
    assert degraded["probe"]["nyc"]["reachable"] is False
    assert degraded["probe"]["nyc"]["reason"] == "upstream"
    assert degraded["probe"]["chicago"]["reachable"] is True


# ── search ─────────────────────────────────────────────────────────────────────


def test_nyc_search_request_shape_and_normalization(tmp_path):
    fake = FakeFetcher([("43nn-pn8j.json", NYC_ALL_ROWS)])
    store = _store(tmp_path, fake)
    result = store.search("nyc", "luigi's", limit=5)
    assert len(fake.requests) == 1
    url = fake.requests[0]["url"]
    assert url.startswith("https://data.cityofnewyork.us/resource/43nn-pn8j.json?")
    params = _query(url)
    where = params["$where"]
    assert "upper(dba) LIKE upper('%luigi''s%')" in where
    assert "upper(street) LIKE upper('%luigi''s%')" in where
    assert "upper(building || ' ' || street) LIKE upper('%luigi''s%')" in where
    assert "inspection_date IS NOT NULL" in where
    assert params["$order"] == "inspection_date DESC"
    assert int(params["$limit"]) <= 1000

    assert result["ok"] is True and result["city"] == "nyc" and result["query"] == "luigi's"
    assert result["count"] == 1 and result["matched"] == 1 and result["truncated"] is False
    item = result["results"][0]
    assert item["city"] == "nyc" and item["id"] == "50138556"
    assert item["name"] == "LUIGI'S PIZZA AND TACOS"
    assert item["address"] == "50 PULASKI STREET, Brooklyn, NY 11211"
    assert item["cuisine"] == "Pizza" and item["facility_type"] is None
    assert item["inspection_date"] == "2026-12-30"
    assert item["grade"] is None and item["score"] == 20
    assert item["critical"] is False and item["violation_count"] == 1
    assert item["latitude"] == pytest.approx(40.765622651071)
    assert item["url"] == "https://data.cityofnewyork.us/resource/43nn-pn8j.json?camis=50138556"
    assert result["fetched_at"] == FIXED_ISO


def test_nyc_search_dedupes_latest_and_truncates(tmp_path):
    fake = FakeFetcher([("43nn-pn8j.json", NYC_ALL_ROWS)])
    store = _store(tmp_path, fake)
    result = store.search("nyc", "pizza", limit=1)
    # BRADO (two inspections -> latest only) and LUIGI match; ELIM does not.
    assert result["matched"] == 2 and result["count"] == 1 and result["truncated"] is True
    item = result["results"][0]
    assert item["id"] == "50037525"
    assert item["inspection_date"] == "2026-12-30"
    assert item["grade"] is None and item["score"] == 8
    assert item["latitude"] is None and item["longitude"] is None
    assert item["critical"] is False and item["violation_count"] == 1

    address_match = store.search("nyc", "lexington", limit=5)
    assert address_match["count"] == 1
    item = address_match["results"][0]
    assert item["id"] == "41514254"
    assert item["address"] == "851 LEXINGTON AVENUE, Manhattan, NY 10065"
    assert item["grade"] == "Z" and item["score"] == 31
    assert item["critical"] is True and item["violation_count"] == 2
    assert item["latitude"] == pytest.approx(40.765622651071)


def test_nyc_search_validation(tmp_path):
    store_mod = submodule("store")
    store = _store(tmp_path, FakeFetcher([("43nn-pn8j.json", [])]))
    for city in ("boston", "", None):
        with pytest.raises(store_mod.StoreError) as exc:
            store.search(city, "pizza")
        assert exc.value.reason == "invalid_arguments"
    for query in ("", "   ", "x" * 81, "piz%za", "a_b", "back\\slash"):
        with pytest.raises(store_mod.StoreError) as exc:
            store.search("nyc", query)
        assert exc.value.reason == "invalid_arguments"
    for limit in (0, 26, -1, True, "abc"):
        with pytest.raises(store_mod.StoreError) as exc:
            store.search("nyc", "pizza", limit)
        assert exc.value.reason == "invalid_arguments"
    assert store_mod._validated_order("inspection_date DESC") == "inspection_date DESC"
    with pytest.raises(store_mod.StoreError) as exc:
        store_mod._validated_order("dba ASC")
    assert exc.value.reason == "invalid_arguments"


def test_chicago_search_normalization(tmp_path):
    fake = FakeFetcher([("4ijn-s7e5.json", [CHI_POLLO_LATEST, CHI_POLLO_PASS,
                                            CHI_POLLO_FAIL, CHI_PICKLE, CHI_NO_LICENSE])])
    store = _store(tmp_path, fake)
    result = store.search("chicago", "pulaski", limit=10)
    assert len(fake.requests) == 1
    url = fake.requests[0]["url"]
    assert url.startswith("https://data.cityofchicago.org/resource/4ijn-s7e5.json?")
    where = _query(url)["$where"]
    assert "upper(dba_name) LIKE upper('%pulaski%')" in where
    assert "upper(aka_name) LIKE upper('%pulaski%')" in where
    assert "upper(address) LIKE upper('%pulaski%')" in where
    assert "inspection_date IS NOT NULL" in where

    # EL POLLO REAL rows are deduped by license; latest is No Entry with no violations.
    assert result["matched"] == 1 and result["count"] == 1
    item = result["results"][0]
    assert item["city"] == "chicago" and item["id"] == "2560316"
    assert item["name"] == "EL POLLO REAL INC" and item["aka_name"] == "EL POLLO REAL"
    assert item["address"] == "6330 S PULASKI RD, CHICAGO, IL 60629"
    assert item["cuisine"] is None and item["facility_type"] == "Restaurant"
    assert item["risk"] == "Risk 1 (High)"
    assert item["inspection_date"] == "2026-12-31"
    assert item["inspection_type"] == "Complaint" and item["result"] == "No Entry"
    assert item["grade"] is None and item["score"] is None
    assert item["critical"] is None and item["violation_count"] == 0
    assert item["latitude"] == pytest.approx(41.77768461403218)
    assert item["url"] == "https://data.cityofchicago.org/resource/4ijn-s7e5.json?license_=2560316"

    # A failing inspection yields critical=true and a parsed violation count.
    failing = _store(tmp_path, FakeFetcher([("4ijn-s7e5.json", [CHI_POLLO_FAIL])]))
    fail_result = failing.search("chicago", "pulaski", limit=5)
    fail_item = fail_result["results"][0]
    assert fail_item["result"] == "Fail" and fail_item["critical"] is True
    assert fail_item["violation_count"] == 2

    # Rows without a license are still returned with a null id and dataset page url.
    no_license = store.search("chicago", "mystery", limit=5)
    assert no_license["count"] == 1
    item = no_license["results"][0]
    assert item["id"] is None and item["name"] == "MYSTERY CART"
    assert item["latitude"] is None
    assert item["url"] == "https://data.cityofchicago.org/Health-Human-Services/Food-Inspections/4ijn-s7e5"

    # Missing coordinates fall back to nulls.
    pickle = store.search("chicago", "pickle", limit=5)
    assert pickle["results"][0]["latitude"] is None and pickle["results"][0]["longitude"] is None


def test_chicago_search_escapes_quotes(tmp_path):
    fake = FakeFetcher([("4ijn-s7e5.json", [])])
    store = _store(tmp_path, fake)
    store.search("chicago", "o's", limit=5)
    where = _query(fake.requests[0]["url"])["$where"]
    assert "upper('%o''s%')" in where


# ── detail ─────────────────────────────────────────────────────────────────────


def test_nyc_detail_groups_inspections_and_dedupes(tmp_path):
    duplicate = dict(NYC_ELIM_NONCRITICAL)
    fake = FakeFetcher([("43nn-pn8j.json", [NYC_ELIM_CRITICAL, NYC_ELIM_NONCRITICAL,
                                            duplicate, NYC_ELIM_OLD])])
    store = _store(tmp_path, fake)
    result = store.detail("nyc", "41514254", limit=5)
    url = fake.requests[0]["url"]
    params = _query(url)
    assert params["$where"] == "camis='41514254' AND inspection_date IS NOT NULL"
    assert params["$order"] == "inspection_date DESC"
    assert 120 <= int(params["$limit"]) <= 1000

    assert result["ok"] is True and result["city"] == "nyc" and result["id"] == "41514254"
    assert result["name"] == "ELIM DELI CAFE"
    assert result["address"] == "851 LEXINGTON AVENUE, Manhattan, NY 10065"
    assert result["borough"] == "Manhattan" and result["zipcode"] == "10065"
    assert result["cuisine"] == "Sandwiches"
    assert result["matched"] == 2 and result["count"] == 2 and result["truncated"] is False
    assert result["fetched_at"] == FIXED_ISO

    first, second = result["inspections"]
    assert first["date"] == "2026-12-30"
    assert first["type"] == "Cycle Inspection / Re-inspection"
    assert first["result"] == NYC_ACTION and first["grade"] == "Z" and first["score"] == 31
    assert first["grade_date"] == "2026-12-30"
    assert first["violation_count"] == 2 and first["critical_violations"] == 1
    assert first["violations_truncated"] is False
    assert first["violations"] == [
        {"code": "04L", "description": "Evidence of mice or live mice in establishment's food or non-food areas.", "critical": True},
        {"code": "08A", "description": "Establishment is not free of harborage or conditions conducive to rodents, insects or other pests.", "critical": False},
    ]
    assert second["date"] == "2026-08-04" and second["grade"] == "A" and second["score"] == 12
    assert second["violation_count"] == 1 and second["critical_violations"] == 1


def test_nyc_detail_limit_cap_and_errors(tmp_path):
    store_mod = submodule("store")
    fake = FakeFetcher([("43nn-pn8j.json", [NYC_ELIM_CRITICAL, NYC_ELIM_OLD])])
    store = _store(tmp_path, fake)
    limited = store.detail("nyc", "41514254", limit=1)
    assert limited["count"] == 1 and limited["matched"] == 2 and limited["truncated"] is True
    assert limited["inspections"][0]["date"] == "2026-12-30"

    # Missing grades/scores and null action produce nulls, not errors.
    blank = nyc_row(action="No violations were recorded at the time of this inspection.",
                    violation_code=None, violation_description=None, critical_flag=None,
                    score=None, grade=None, grade_date=None)
    blank_store = _store(tmp_path, FakeFetcher([("43nn-pn8j.json", [blank])]))
    blank_result = blank_store.detail("nyc", "41514254", limit=5)
    inspection = blank_result["inspections"][0]
    assert inspection["grade"] is None and inspection["score"] is None
    assert inspection["violations"] == [] and inspection["violation_count"] == 0
    assert inspection["critical_violations"] == 0

    empty = _store(tmp_path, FakeFetcher([("43nn-pn8j.json", [])]))
    with pytest.raises(store_mod.StoreError) as exc:
        empty.detail("nyc", "41514254")
    assert exc.value.reason == "not_found"
    for bad in ("abc", "41' OR 1=1", "", None, "1234567890123"):
        with pytest.raises(store_mod.StoreError) as exc:
            store.detail("nyc", bad)
        assert exc.value.reason == "invalid_arguments"


def test_nyc_detail_violation_cap_and_boundary(tmp_path):
    rows = [
        nyc_row(violation_code=f"{index:02d}A",
                violation_description=f"Violation number {index}.")
        for index in range(55)
    ]
    store = _store(tmp_path, FakeFetcher([("43nn-pn8j.json", rows)]))
    result = store.detail("nyc", "41514254", limit=1)
    inspection = result["inspections"][0]
    assert inspection["violation_count"] == 55
    assert inspection["critical_violations"] == 55
    assert len(inspection["violations"]) == 50
    assert inspection["violations_truncated"] is True

    # Reaching the raw fetch cap marks the oldest (possibly cut) inspection partial.
    huge = [nyc_row(violation_code=f"{index:02d}B") for index in range(900)]
    big_store = _store(tmp_path, FakeFetcher([("43nn-pn8j.json", huge)]))
    partial = big_store.detail("nyc", "41514254", limit=20)
    assert partial["inspections"][-1].get("partial") is True
    assert any("partial=true" in note for note in partial["notes"])


def test_chicago_detail_parses_violations(tmp_path):
    fake = FakeFetcher([("4ijn-s7e5.json", [CHI_POLLO_LATEST, CHI_POLLO_PASS, CHI_POLLO_FAIL])])
    store = _store(tmp_path, fake)
    result = store.detail("chicago", "2560316", limit=3)
    params = _query(fake.requests[0]["url"])
    assert params["$where"] == "license_='2560316' AND inspection_date IS NOT NULL"
    assert params["$limit"] == "4"

    assert result["ok"] is True and result["city"] == "chicago" and result["id"] == "2560316"
    assert result["name"] == "EL POLLO REAL INC" and result["aka_name"] == "EL POLLO REAL"
    assert result["address"] == "6330 S PULASKI RD, CHICAGO, IL 60629"
    assert result["facility_type"] == "Restaurant" and result["risk"] == "Risk 1 (High)"
    assert result["count"] == 3 and result["truncated"] is False
    latest, passing, failing = result["inspections"]

    assert latest["inspection_id"] == "2627418" and latest["date"] == "2026-12-31"
    assert latest["result"] == "No Entry" and latest["grade"] is None and latest["score"] is None
    assert latest["violations"] == [] and latest["violation_count"] == 0
    assert latest["critical"] is None and latest["critical_violations"] == 0

    assert passing["date"] == "2026-05-01" and passing["type"] == "Canvass"
    assert passing["result"] == "Pass" and passing["violation_count"] == 2
    assert passing["critical"] is False and passing["critical_violations"] == 0
    first_violation, second_violation = passing["violations"]
    assert first_violation["code"] == "10"
    assert first_violation["description"].startswith("ADEQUATE HANDWASHING SINKS")
    assert first_violation["description"].endswith("NO CITATION ISSUED.")
    assert first_violation["critical"] is False
    assert first_violation["classification"] == "priority_foundation"
    assert second_violation["code"] == "55"
    assert second_violation["critical"] is None and "classification" not in second_violation

    assert failing["date"] == "2025-11-20" and failing["result"] == "Fail"
    assert failing["critical"] is True and failing["critical_violations"] == 1
    assert failing["violations"][0]["classification"] == "priority"
    assert failing["violations"][0]["critical"] is True


def test_chicago_detail_limit_and_errors(tmp_path):
    store_mod = submodule("store")
    fake = FakeFetcher([("4ijn-s7e5.json", [CHI_POLLO_LATEST, CHI_POLLO_PASS])])
    store = _store(tmp_path, fake)
    limited = store.detail("chicago", "2560316", limit=1)
    assert limited["count"] == 1 and limited["truncated"] is True
    assert len(fake.requests) == 1 and _query(fake.requests[0]["url"])["$limit"] == "2"

    blank_store = _store(tmp_path, FakeFetcher([("4ijn-s7e5.json", [CHI_PICKLE])]))
    blank = blank_store.detail("chicago", "3119006", limit=5)
    assert blank["inspections"][0]["violations"] == []
    assert blank["latitude"] is None and blank["longitude"] is None

    empty = _store(tmp_path, FakeFetcher([("4ijn-s7e5.json", [])]))
    with pytest.raises(store_mod.StoreError) as exc:
        empty.detail("chicago", "2560316")
    assert exc.value.reason == "not_found"
    for bad in ("abc", "2560316 OR 1=1", ""):
        with pytest.raises(store_mod.StoreError) as exc:
            store.detail("chicago", bad)
        assert exc.value.reason == "invalid_arguments"


# ── recent ─────────────────────────────────────────────────────────────────────


def test_nyc_recent_dedupes_and_flags_boundary_partial(tmp_path):
    rows = [
        nyc_row(camis="10000001", dba="ALPHA DINER", violation_code=f"{index:02d}A")
        for index in range(59)
    ]
    rows.append(nyc_row(camis="10000002", dba="BETA CAFE",
                        inspection_date="2026-12-29T00:00:00.000"))
    fake = FakeFetcher([("43nn-pn8j.json", rows)])
    store = _store(tmp_path, fake)
    result = store.recent("nyc", limit=2)
    params = _query(fake.requests[0]["url"])
    assert params["$where"] == "inspection_date IS NOT NULL"
    assert params["$limit"] == "60"
    assert result["matched"] == 2 and result["count"] == 2 and result["truncated"] is True
    alpha, beta = result["results"]
    assert alpha["id"] == "10000001" and alpha["violation_count"] == 59
    assert "partial" not in alpha
    assert beta["id"] == "10000002" and beta.get("partial") is True
    assert any("partial=true" in note for note in result["notes"])


def test_chicago_recent_dedupes_and_truncates(tmp_path):
    fake = FakeFetcher([("4ijn-s7e5.json", [CHI_POLLO_LATEST, CHI_POLLO_PASS,
                                            CHI_PICKLE, CHI_NO_LICENSE])])
    store = _store(tmp_path, fake)
    result = store.recent("chicago", limit=1)
    assert result["matched"] == 3 and result["count"] == 1 and result["truncated"] is True
    assert result["results"][0]["id"] == "2560316"
    full = store.recent("chicago", limit=5)
    assert full["count"] == 3 and full["truncated"] is False
    ids = [item["id"] for item in full["results"]]
    assert ids == ["2560316", "3119006", None]


# ── transport / errors ─────────────────────────────────────────────────────────


def test_upstream_error_mapping(tmp_path):
    store_mod = submodule("store")
    for status, expected in ((400, "bad_request"), (403, "forbidden"), (404, "not_found"),
                             (429, "rate_limit"), (500, "upstream")):
        store = _store(tmp_path, FakeFetcher([("43nn-pn8j.json", (status, b"nope"))]))
        with pytest.raises(store_mod.StoreError) as exc:
            store.recent("nyc")
        assert exc.value.reason == expected and exc.value.status == status

    bad_json = _store(tmp_path, FakeFetcher([("43nn-pn8j.json", b"not json")]))
    with pytest.raises(store_mod.StoreError) as exc:
        bad_json.recent("nyc")
    assert exc.value.reason == "bad_response"

    error_obj = _store(tmp_path, FakeFetcher([("43nn-pn8j.json", {"message": "query error"})]))
    with pytest.raises(store_mod.StoreError) as exc:
        error_obj.recent("nyc")
    assert exc.value.reason == "bad_request" and "query error" in str(exc.value)

    not_list = _store(tmp_path, FakeFetcher([("43nn-pn8j.json", {"unexpected": True})]))
    with pytest.raises(store_mod.StoreError) as exc:
        not_list.recent("nyc")
    assert exc.value.reason == "bad_request"

    string_payload = _store(tmp_path, FakeFetcher([("43nn-pn8j.json", "oops")]))
    with pytest.raises(store_mod.StoreError) as exc:
        string_payload.recent("nyc")
    assert exc.value.reason == "bad_response"


def test_urllib_fetch_refuses_insecure_urls():
    store_mod = submodule("store")
    for url in ("http://data.cityofnewyork.us/resource/43nn-pn8j.json",
                "https://user:pass@data.cityofnewyork.us/resource/43nn-pn8j.json",
                "ftp://data.cityofnewyork.us/resource/43nn-pn8j.json"):
        with pytest.raises(store_mod.StoreError) as exc:
            store_mod.urllib_fetch(url)
        assert exc.value.reason == "invalid_url"


# ── tools through TestHost ─────────────────────────────────────────────────────


def test_tools_through_testhost(tmp_path, monkeypatch):
    store_mod = submodule("store")
    def route(url, method, body):
        params = _query(url)
        if "43nn-pn8j.json" in url:
            if params.get("$where", "").startswith("camis="):
                if "99999999" in params["$where"]:
                    return []
                return [NYC_ELIM_CRITICAL, NYC_ELIM_OLD]
            if params.get("$where", "") == "inspection_date IS NOT NULL":
                return [NYC_ELIM_CRITICAL, NYC_BRADO_LATEST]
            return NYC_ALL_ROWS
        if params.get("$where", "").startswith("license_="):
            if "99999999" in params["$where"]:
                return []
            return [CHI_POLLO_LATEST, CHI_POLLO_PASS]
        return [CHI_POLLO_LATEST, CHI_PICKLE]

    fake = FakeFetcher([("43nn-pn8j.json", route), ("4ijn-s7e5.json", route)])
    monkeypatch.setattr(store_mod, "urllib_fetch", fake)
    with _host(tmp_path) as host:
        status = host.call_tool("dining_status", {})
        assert status["plugin"] == "dining-inspections" and status["keyless"] is True

        probed = host.call_tool("dining_status", {"probe": True})
        assert probed["probe"]["nyc"]["reachable"] is True

        search = host.call_tool("dining_search", {"city": "nyc", "query": "pizza", "limit": 2})
        assert search["city"] == "nyc" and search["count"] == 2

        detail = host.call_tool("dining_detail", {"city": "nyc", "id": "41514254", "limit": 1})
        assert detail["count"] == 1 and detail["inspections"][0]["date"] == "2026-12-30"

        recent = host.call_tool("dining_recent", {"city": "chicago", "limit": 2})
        assert recent["count"] == 2

        bad_city = host.call_tool("dining_search", {"city": "boston", "query": "pizza"})
        assert isinstance(bad_city, ToolError) and bad_city.details["reason"] == "invalid_arguments"

        missing = host.call_tool("dining_detail", {"city": "nyc", "id": "99999999"})
        assert isinstance(missing, ToolError) and missing.details["reason"] == "not_found"

        too_many = host.call_tool("dining_search", {"city": "nyc", "query": "pizza", "limit": 26})
        assert isinstance(too_many, ToolError) and too_many.details["reason"] == "invalid_arguments"

        with pytest.raises(ArgumentError):
            host.call_tool("dining_search", {"city": "nyc", "query": "x", "bogus": 1})
        with pytest.raises(ArgumentError):
            host.call_tool("dining_recent", {"city": "nyc", "limit": "many"})


def test_tool_internal_error_is_returned_not_raised(tmp_path, monkeypatch):
    store_mod = submodule("store")

    def boom(*args, **kwargs):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(store_mod.DiningStore, "recent", boom)
    with _host(tmp_path) as host:
        result = host.call_tool("dining_recent", {"city": "nyc"})
        assert isinstance(result, ToolError)
        assert result.details["reason"] == "internal"
        assert "dining_recent failed (RuntimeError)" in result.message


# ── CLI ────────────────────────────────────────────────────────────────────────


def test_cli_commands(tmp_path, monkeypatch):
    store_mod = submodule("store")
    fake = FakeFetcher([
        ("43nn-pn8j.json", lambda url, method, body: (
            [] if "99999999" in _query(url)["$where"]
            else ([NYC_ELIM_CRITICAL, NYC_ELIM_OLD] if _query(url)["$where"].startswith("camis=")
                  else [NYC_ELIM_CRITICAL, NYC_BRADO_LATEST])
        )),
        ("4ijn-s7e5.json", lambda url, method, body: (
            [] if "99999999" in _query(url)["$where"]
            else ([CHI_POLLO_LATEST, CHI_POLLO_PASS] if _query(url)["$where"].startswith("license_=")
                  else [CHI_POLLO_LATEST, CHI_PICKLE])
        )),
    ])
    monkeypatch.setattr(store_mod, "urllib_fetch", fake)
    with _host(tmp_path) as host:
        root = host.run_command("dining", [])
        assert root.status == 0 and "Usage: eva dining status" in root.text

        status = host.run_command("dining status", [])
        assert status.status == 0 and "43nn-pn8j" in status.text and "4ijn-s7e5" in status.text

        probed = host.run_command("dining status", ["--probe"])
        assert probed.status == 0 and "reachable" in probed.text

        status_json = host.run_command("dining status", ["--json"])
        assert status_json.status == 0
        assert json.loads(status_json.text)["plugin"] == "dining-inspections"

        search_json = host.run_command("dining search", ["nyc", "lexington", "--limit", "1", "--json"])
        assert search_json.status == 0
        payload = json.loads(search_json.text)
        assert payload["count"] == 1 and payload["results"][0]["id"] == "41514254"

        search_text = host.run_command("dining search", ["nyc", "lexington"])
        assert search_text.status == 0
        assert "Dining inspections" in search_text.text and "ELIM DELI CAFE" in search_text.text

        detail_text = host.run_command("dining detail", ["nyc", "41514254", "--limit", "1"])
        assert detail_text.status == 0
        assert "ELIM DELI CAFE" in detail_text.text and "04L" in detail_text.text

        detail_json = host.run_command("dining detail", ["chicago", "2560316", "--json"])
        assert detail_json.status == 0
        assert json.loads(detail_json.text)["city"] == "chicago"

        recent = host.run_command("dining recent", ["nyc", "--limit", "1", "--json"])
        assert recent.status == 0 and json.loads(recent.text)["count"] == 1

        bad_city = host.run_command("dining search", ["boston", "pizza"])
        assert bad_city.status == 1 and bad_city.text.startswith("✗")

        bad_id = host.run_command("dining detail", ["nyc", "abc"])
        assert bad_id.status == 1 and bad_id.text.startswith("✗")

        missing = host.run_command("dining detail", ["chicago", "99999999"])
        assert missing.status == 1 and missing.text.startswith("✗")
