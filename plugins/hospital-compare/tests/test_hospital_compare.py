"""Hospital Compare: CMS + NHS normalization, failures, transport and CLI (offline)."""
from __future__ import annotations

import gzip
import json
import urllib.error
import urllib.parse

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from hospital_compare_test_support import ROOT, load_package, submodule

FIXTURES = ROOT / "tests" / "fixtures"
USER_AGENT = "Eva Hospital Compare/0.1 (contact@example.invalid)"

SEARCH_KEYS = {
    "provider_id",
    "name",
    "address",
    "city",
    "state",
    "zip",
    "phone",
    "type",
    "ownership",
    "emergency_services",
    "rating",
    "url",
}
WAIT_KEYS = {
    "trust",
    "specialty",
    "wait_weeks",
    "patients_waiting",
    "period",
    "source",
}
HILLINGDON = "the-hillingdon-hospitals-nhs-foundation-trust"
BIRMINGHAM = "university-hospitals-birmingham-nhs-foundation-trust"
EAST_HERTS = "east-and-north-hertfordshire-nhs-trust"
EPSOMEDICAL = "epsomedical-group"
WAIT_METRICS = {
    (HILLINGDON, "trauma-orthopaedics"): (15, 6109, 58.1),
    (BIRMINGHAM, "trauma-orthopaedics"): (22.5, 14900, 41.2),
    (EAST_HERTS, "trauma-orthopaedics"): (6.4, 1247, 89.1),
    (EPSOMEDICAL, "trauma-orthopaedics"): (3, 63, 96.8),
}
NHS_NO_DATA = {(BIRMINGHAM, "general-surgery")}


def _fixture(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _host(tmp_path, **settings):
    return TestHost(
        load_package().plugin,
        services=FakeServices(profile_home=tmp_path, settings=settings),
        plugin_id="hospital-compare",
    )


def _http_error(url: str, code: int):
    return urllib.error.HTTPError(url, code, f"HTTP {code}", {}, None)


def _nhs_envelope() -> dict:
    payload = _fixture("nhs_specialties.json")
    return {
        key: payload[key]
        for key in (
            "source",
            "sourceUrl",
            "lastUpdated",
            "license",
            "licenseUrl",
            "sourceLicense",
            "sourceLicenseUrl",
            "publisher",
            "publisherUrl",
            "apiVersion",
            "terms",
            "docs",
        )
    }


def _nhs_error(code: str, message: str) -> dict:
    return {
        **_nhs_envelope(),
        "data": None,
        "error": {"code": code, "message": message},
    }


def _fake_fetcher(
    *,
    cms_status: int | None = None,
    cms_fail_city: bool = False,
    nhs_status: int | None = None,
    nhs_bad_envelope: bool = False,
):
    calls: list[tuple[str, dict[str, str]]] = []

    def maybe_strip(payload):
        if not nhs_bad_envelope:
            return payload
        return {key: payload[key] for key in ("data", "meta", "error") if key in payload}

    def fetch(url: str, headers: dict[str, str]):
        calls.append((url, dict(headers)))
        parsed = urllib.parse.urlparse(url)
        q = urllib.parse.parse_qs(parsed.query)

        if "data.cms.gov" in url:
            if cms_status is not None:
                raise _http_error(url, cms_status)
            conditions: list[tuple[str, str, str]] = []
            index = 0
            while f"conditions[{index}][property]" in q:
                conditions.append(
                    (
                        q[f"conditions[{index}][property]"][0],
                        q[f"conditions[{index}][operator]"][0],
                        q[f"conditions[{index}][value]"][0],
                    )
                )
                index += 1
            if cms_fail_city and any(prop == "citytown" for prop, _op, _val in conditions):
                raise _http_error(url, 500)
            rows = _fixture("cms_hospitals.json")["results"]
            filtered = []
            for row in rows:
                matched = True
                for prop, operator, value in conditions:
                    raw = str(row.get(prop) or "")
                    if operator == "=":
                        matched = raw.casefold() == value.casefold()
                    elif operator == "contains":
                        matched = value.casefold() in raw.casefold()
                    else:
                        matched = False
                    if not matched:
                        break
                if matched:
                    filtered.append(row)
            limit = int((q.get("limit") or ["25"])[0])
            return {"results": filtered[:limit], "count": len(filtered)}

        if "hospitalwaits.co.uk" in url:
            if nhs_status is not None:
                raise _http_error(url, nhs_status)
            if "/api/v1/specialties" in url:
                return maybe_strip(_fixture("nhs_specialties.json"))
            if "/api/v1/trusts" in url:
                trusts = _fixture("nhs_trusts.json")
                offset = int((q.get("offset") or ["0"])[0])
                page = trusts[offset : offset + 2]  # force pagination
                total = len(trusts)
                next_offset = offset + len(page)
                meta = {
                    "resultCount": len(page),
                    "limit": 100,
                    "offset": offset,
                    "total": total,
                    "nextUrl": (
                        "https://hospitalwaits.co.uk/api/v1/trusts"
                        f"?limit=100&offset={next_offset}"
                        if next_offset < total
                        else None
                    ),
                }
                return maybe_strip({**_nhs_envelope(), "data": page, "meta": meta})
            if "/api/v1/national/" in url:
                spec_slug = parsed.path.rsplit("/", 1)[-1]
                specs = {
                    item["slug"]: item
                    for item in _fixture("nhs_specialties.json")["data"]
                }
                trusts = _fixture("nhs_trusts.json")
                if spec_slug not in specs:
                    return maybe_strip(
                        _nhs_error(
                            "unknown_specialty",
                            f'Unknown specialty slug: "{spec_slug}".',
                        )
                    )
                limit = int((q.get("limit") or ["25"])[0])
                if spec_slug == "trauma-orthopaedics":
                    payload = json.loads(json.dumps(_fixture("nhs_national.json")))
                    payload["data"]["ranking"] = payload["data"]["ranking"][:limit]
                    payload["meta"]["resultCount"] = len(payload["data"]["ranking"])
                    return maybe_strip(payload)
                ranking = []
                for i, trust in enumerate(trusts, 1):
                    ranking.append(
                        {
                            "rank": i,
                            "odsCode": trust["odsCode"],
                            "slug": trust["slug"],
                            "name": trust["name"],
                            "city": trust["city"],
                            "postcode": trust["postcode"],
                            "cqcRating": trust["cqcRating"],
                            "isIndependent": trust["isIndependent"],
                            "trustType": "independent" if trust["isIndependent"] else "acute",
                            "medianWeeks": 10.0 + i,
                            "totalWaiting": 500 * i,
                            "pctWithin18Weeks": 70.0,
                            "url": "",
                            "apiUrl": "",
                        }
                    )
                ranking = ranking[:limit]
                return maybe_strip(
                    {
                        **_nhs_envelope(),
                        "data": {
                            "specialty": {
                                "code": specs[spec_slug]["code"],
                                "slug": spec_slug,
                                "name": specs[spec_slug]["name"],
                            },
                            "stats": {
                                "trustCount": len(trusts),
                                "totalWaiting": 5000,
                                "medianWaitWeeks": 11.5,
                                "pctWithin18Weeks": 70.0,
                            },
                            "ranking": ranking,
                        },
                        "meta": {
                            "resultCount": len(ranking),
                            "limit": limit,
                            "offset": 0,
                            "total": len(ranking),
                            "sort": "wait",
                            "methodologyNote": "test methodology note",
                        },
                    }
                )
            if "/api/v1/wait" in url:
                trust_slug = (q.get("trust") or [""])[0]
                spec_slug = (q.get("specialty") or [""])[0]
                trusts = {item["slug"]: item for item in _fixture("nhs_trusts.json")}
                specs = {
                    item["slug"]: item
                    for item in _fixture("nhs_specialties.json")["data"]
                }
                if trust_slug not in trusts:
                    return maybe_strip(
                        _nhs_error(
                            "unknown_trust", f'Unknown trust slug: "{trust_slug}".'
                        )
                    )
                if spec_slug not in specs:
                    return maybe_strip(
                        _nhs_error(
                            "unknown_specialty",
                            f'Unknown specialty slug: "{spec_slug}".',
                        )
                    )
                if (trust_slug, spec_slug) in NHS_NO_DATA:
                    return maybe_strip(
                        _nhs_error(
                            "no_data",
                            "No RTT data published for this trust and specialty.",
                        )
                    )
                trust = trusts[trust_slug]
                spec = specs[spec_slug]
                median, total, pct = WAIT_METRICS.get(
                    (trust_slug, spec_slug), (11.0, 500, 70.0)
                )
                data = {
                    "trust": {
                        "odsCode": trust["odsCode"],
                        "slug": trust["slug"],
                        "name": trust["name"],
                        "city": trust["city"],
                        "postcode": trust["postcode"],
                        "cqcRating": trust["cqcRating"],
                        "isIndependent": trust["isIndependent"],
                    },
                    "specialty": {
                        "code": spec["code"],
                        "slug": spec["slug"],
                        "name": spec["name"],
                    },
                    "wait": {
                        "medianWeeks": median,
                        "totalWaiting": total,
                        "pctWithin18Weeks": pct,
                        "pathwayType": "incomplete",
                        "period": "RTT-October-2026",
                        "periodDate": "2026-10-31",
                    },
                    "links": {
                        "html": f"https://hospitalwaits.co.uk/trust/{trust_slug}/{spec_slug}"
                    },
                }
                return maybe_strip({**_nhs_envelope(), "data": data})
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


@pytest.fixture(autouse=True)
def _isolated():
    store_mod = submodule("store")
    store_mod.clear_cache()
    yield
    store_mod.clear_cache()


def test_manifest_tools_cli_and_config():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == [
        "hospital_detail",
        "hospital_search",
        "hospital_status",
        "hospital_waits",
    ]
    assert all(tool.toolset == "hospital-compare" for tool in module.plugin.tools)

    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: hospital-compare" in text
    assert "label: Hospital Compare" in text
    assert "kind: standalone" in text
    assert "manifest_version: 2" in text
    assert "author: Akita Labs" in text
    assert "license: MIT" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert "provides_hooks: []" in text and "provides_middleware: []" in text
    assert "  request_timeout_seconds:" in text
    assert "  cache_ttl_seconds:" in text
    assert "  nhs_enabled:" in text
    assert "data.cms.gov" in text
    assert "xubh-q36u" in text
    assert "hospitalwaits.co.uk" in text
    assert "third-party" in text.lower()
    assert "999" in text and "111" in text
    assert "telemetry" in text.lower()

    cli_names = sorted(
        item.name
        for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == [
        "hospital",
        "hospital detail",
        "hospital search",
        "hospital status",
        "hospital waits",
    ]
    assert not any(name.startswith("hospital-compare") for name in cli_names)


def test_status_reports_sources_vintages_and_disclaimers_without_network(tmp_path):
    store_mod = submodule("store")
    called = []
    services = _services(
        tmp_path, request_timeout_seconds=8, cache_ttl_seconds=120
    )
    store = store_mod.HospitalCompareStore(
        services, fetcher=lambda url, headers: called.append(url)
    )
    result = store.status()
    assert called == []

    assert result["ok"] is True
    assert result["plugin"] == "hospital-compare"
    assert result["version"] == "0.1.0"
    assert result["keyless"] is True
    assert result["verified_on"] == "2027-01-02"
    assert result["timeout_seconds"] == 8.0
    assert result["cache_ttl_seconds"] == 120
    cms = result["sources"]["cms"]
    assert cms["dataset_id"] == "xubh-q36u"
    assert cms["endpoint"] == store_mod.CMS_QUERY_BASE
    assert cms["dataset_modified"] == "2026-10-26"
    assert cms["hospitals_observed"] == 5435
    assert cms["auth"] == "none"
    nhs = result["sources"]["nhs_waits"]
    assert nhs["third_party"] is True
    assert nhs["docs"] == store_mod.NHS_DOCS
    assert nhs["openapi"] == store_mod.NHS_OPENAPI
    assert nhs["last_updated_observed"] == "2026-10-31"
    assert nhs["specialties_observed"] == 18
    assert nhs["enabled"] is True
    assert "Open Government Licence" in nhs["license"]["source_data"]
    assert result["sources"]["ontario_health"]["url"] == store_mod.ONTARIO_URL
    assert result["sources"]["ontario_health"]["scraped"] is False
    assert (
        result["sources"]["price_transparency"]["url"]
        == store_mod.PRICE_TRANSPARENCY_URL
    )
    assert result["sources"]["price_transparency"]["fetched"] is False
    assert result["limits"]["search_limit_max"] == 25
    assert result["limits"]["waits_limit_max"] == 25
    joined = " ".join(result["disclaimers"]).lower()
    assert "not medical advice" in joined
    assert "911" in joined and "999" in joined and "111" in joined
    assert "third-party" in joined
    assert "historic" in joined
    notes = " ".join(result["notes"])
    assert "hospitalwaits" in notes.lower()
    assert "2027-01-02" in " ".join(cms["notes"]) + " ".join(nhs["notes"])


def test_status_reflects_nhs_disabled_setting(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path, nhs_enabled=False)
    result = store_mod.HospitalCompareStore(services).status()
    assert result["sources"]["nhs_waits"]["enabled"] is False
    assert result["settings"]["nhs_enabled"] is False
    assert "nhs_enabled=false" in str(result["settings"]) or result["settings"]["nhs_enabled"] is False


def test_cms_search_normalization():
    store_mod = submodule("store")
    rows = _fixture("cms_hospitals.json")["results"]
    first = store_mod.normalize_cms_search(rows[0])
    assert set(first) == SEARCH_KEYS
    assert first["provider_id"] == "010001"
    assert first["name"] == "SOUTHEAST HEALTH MEDICAL CENTER"
    assert first["city"] == "DOTHAN"
    assert first["state"] == "AL"
    assert first["rating"] == 4
    assert first["emergency_services"] is True
    assert first["phone"] == "(334) 793-8701"
    assert first["type"] == "Acute Care Hospitals"
    assert first["ownership"] == "Government - Hospital District or Authority"
    assert first["url"] == (
        "https://www.medicare.gov/care-compare/details/hospital/010001/"
    )

    quiet = store_mod.normalize_cms_search(rows[3])
    assert quiet["rating"] is None  # "Not Available"
    assert quiet["emergency_services"] is False
    assert quiet["phone"] is None

    assert store_mod.normalize_cms_search(None) is None
    assert store_mod.normalize_cms_search({"facility_name": "No ID"}) is None
    bad_rating = store_mod.normalize_cms_search(
        {"facility_id": "123456", "facility_name": "Odd", "hospital_overall_rating": "9"}
    )
    assert bad_rating["rating"] is None
    assert bad_rating["emergency_services"] is None
    assert bad_rating["url"].endswith("/123456/")


def test_cms_detail_normalization_and_defensive_numbers():
    store_mod = submodule("store")
    rows = _fixture("cms_hospitals.json")["results"]
    detail = store_mod.normalize_cms_detail(rows[0])
    assert detail["provider_id"] == "010001"
    assert detail["county"] == "HOUSTON"
    assert detail["birthing_friendly"] is True
    assert detail["rating_footnote"] is None
    assert detail["mortality"] == {
        "group_measure_count": 8,
        "facility_measure_count": 8,
        "better": 0,
        "no_different": 8,
        "worse": 0,
        "footnote": None,
    }
    assert detail["safety"]["better"] == 3
    assert detail["safety"]["facility_measure_count"] == 7
    assert detail["readmission"] == {
        "group_measure_count": 11,
        "facility_measure_count": 11,
        "better": 1,
        "no_different": 9,
        "worse": 1,
        "footnote": None,
    }
    assert detail["patient_experience"] == {
        "group_measure_count": 15,
        "facility_measure_count": 15,
        "footnote": None,
    }
    assert detail["timely_and_effective_care"] == {
        "group_measure_count": 10,
        "facility_measure_count": 10,
        "footnote": None,
    }
    assert detail["source"] == "cms"
    assert detail["source_url"] == store_mod.CMS_DATASET_URL
    assert detail["dataset"]["id"] == "xubh-q36u"
    assert detail["dataset"]["modified"] == "2026-10-26"
    assert detail["dataset"]["verified_on"] == "2027-01-02"
    assert "not medical advice" in detail["disclaimer"].lower()

    quiet = store_mod.normalize_cms_detail(rows[3])
    assert quiet["rating"] is None
    assert quiet["birthing_friendly"] is False
    assert quiet["mortality"]["better"] is None
    assert quiet["patient_experience"]["facility_measure_count"] is None
    assert quiet["rating_footnote"].startswith("The number of cases")

    assert store_mod.normalize_cms_detail({"facility_name": "No ID"}) is None
    assert store_mod.normalize_cms_detail(None) is None
    assert store_mod._num("22,5") == 22.5
    assert store_mod._num("22.5") == 22.5
    assert store_mod._num(True) is None
    assert store_mod._int_or_none("15") == 15
    assert store_mod._int_or_none("15.5") is None
    assert store_mod._bool_yes_no("Y") is True
    assert store_mod._bool_yes_no("N") is False
    assert store_mod._bool_yes_no("maybe") is None


def test_cms_search_by_state_query_city_and_limits(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fake_fetcher()
    services = _services(tmp_path, cache_ttl_seconds=0)
    store = store_mod.HospitalCompareStore(services, fetcher=fetch)

    by_state = store.search(state="vt")
    assert by_state["state"] == "VT"
    assert by_state["count"] == 2
    assert by_state["total_matches"] == 2
    assert [row["name"] for row in by_state["results"]] == [
        "CENTRAL VERMONT MEDICAL CENTER",
        "QUIET VALLEY SPECIALTY HOSPITAL",
    ]
    assert by_state["partial"] is False and by_state["errors"] == []
    assert by_state["source"] == "cms"
    assert by_state["dataset"]["modified"] == "2026-10-26"
    assert "Centers for Medicare & Medicaid Services" in by_state["attribution"]

    by_name = store.search("mayo")
    assert [row["provider_id"] for row in by_name["results"]] == ["030103"]
    assert by_name["total_matches"] is None

    by_city = store.search("berlin")
    assert [row["provider_id"] for row in by_city["results"]] == [
        "470001",
        "394100",
    ]

    combined = store.search("mayo", state="AZ")
    assert combined["count"] == 1
    assert combined["results"][0]["provider_id"] == "030103"

    no_match = store.search("mayo", state="VT")
    assert no_match["count"] == 0 and no_match["partial"] is False

    limited = store.search(state="VT", limit=1)
    assert limited["count"] == 1
    assert limited["limit"] == 1
    assert store.search(state="VT", limit=999)["limit"] == 25
    assert store.search(state="VT", limit=0)["limit"] == 1

    for bad_state in ("Vermont", "V", "123", "V T"):
        with pytest.raises(store_mod.HospitalError) as excinfo:
            store.search(state=bad_state)
        assert excinfo.value.reason == "invalid_state"

    with pytest.raises(store_mod.HospitalError) as excinfo:
        store.search()
    assert excinfo.value.reason == "invalid_query"
    with pytest.raises(store_mod.HospitalError) as excinfo:
        store.search("x" * 101)
    assert excinfo.value.reason == "invalid_query"
    assert store.search(state="ZZ")["count"] == 0

    # Query+state are sent as CMS conditions with urlencode.
    detail_query = urllib.parse.parse_qs(urllib.parse.urlparse(calls[-1][0]).query)
    assert detail_query["limit"] == ["10"]


def test_cms_search_partial_failure_and_errors(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    fetch, _ = _fake_fetcher(cms_fail_city=True)
    services = _services(tmp_path, cache_ttl_seconds=0)
    store = store_mod.HospitalCompareStore(services, fetcher=fetch)

    partial = store.search("central")
    assert partial["count"] == 1
    assert partial["partial"] is True
    assert len(partial["errors"]) == 1
    assert "HTTP 500" in partial["errors"][0]

    failing, _ = _fake_fetcher(cms_status=503)
    failing_store = store_mod.HospitalCompareStore(services, fetcher=failing)
    with pytest.raises(store_mod.HospitalError) as excinfo:
        failing_store.search("central")
    assert excinfo.value.reason == "http"

    def offline(request, timeout=None):
        raise urllib.error.URLError("no route")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", offline)
    tool_result = tools_mod.search(
        services, tools_mod.HospitalSearchParams(query="central")
    )
    assert isinstance(tool_result, ToolError)
    assert tool_result.details["reason"] == "network"


def test_cms_detail_by_provider_id_and_errors(tmp_path):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    fetch, calls = _fake_fetcher()
    services = _services(tmp_path, cache_ttl_seconds=0)
    store = store_mod.HospitalCompareStore(services, fetcher=fetch)

    detail = store.detail("010001")
    assert detail["provider_id"] == "010001"
    assert detail["name"] == "SOUTHEAST HEALTH MEDICAL CENTER"
    assert detail["mortality"]["no_different"] == 8
    query = urllib.parse.parse_qs(urllib.parse.urlparse(calls[-1][0]).query)
    assert query["conditions[0][property]"] == ["facility_id"]
    assert query["conditions[0][operator]"] == ["="]
    assert query["conditions[0][value]"] == ["010001"]

    vermont = store.detail("470001")
    assert vermont["state"] == "VT"
    assert vermont["rating"] == 3

    for bad in ("10001", "0100010", "abc123", "", None):
        with pytest.raises(store_mod.HospitalError) as excinfo:
            store.detail(bad)
        assert excinfo.value.reason == "invalid_provider_id"
    assert store.detail(" 010001 ")["provider_id"] == "010001"

    with pytest.raises(store_mod.HospitalError) as excinfo:
        store.detail("999999")
    assert excinfo.value.reason == "not_found"

    tool_bad = tools_mod.detail(services, tools_mod.HospitalDetailParams(provider_id="12"))
    assert isinstance(tool_bad, ToolError)
    assert tool_bad.details["reason"] == "invalid_provider_id"


def test_cms_detail_rejects_mismatched_response(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path, cache_ttl_seconds=0)
    row = _fixture("cms_hospitals.json")["results"][0]

    fetch = lambda url, headers: {"results": [row], "count": 1}
    store = store_mod.HospitalCompareStore(services, fetcher=fetch)
    with pytest.raises(store_mod.HospitalError) as excinfo:
        store.detail("999999")
    assert excinfo.value.reason == "bad_upstream_response"

    bad = store_mod.HospitalCompareStore(
        services, fetcher=lambda url, headers: {"count": 0}
    )
    with pytest.raises(store_mod.HospitalError) as excinfo:
        bad.detail("010001")
    assert excinfo.value.reason == "bad_upstream_response"


def test_nhs_directories_paginate_and_cache(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fake_fetcher()
    now = [1000.0]
    services = _services(tmp_path, cache_ttl_seconds=60)
    store = store_mod.HospitalCompareStore(
        services, fetcher=fetch, clock=lambda: now[0]
    )

    trusts, meta = store.nhs_trusts()
    assert len(trusts) == 4
    assert meta["total"] == 4
    assert meta["last_updated"] == "2026-10-31"
    trust_calls = [url for url, _ in calls if "/trusts" in url]
    assert len(trust_calls) == 2
    assert "offset=0" in trust_calls[0]
    assert "offset=2" in trust_calls[1]

    # Second call within TTL is served from the aggregate cache.
    trusts_again, _ = store.nhs_trusts()
    assert len(trusts_again) == 4
    assert len([url for url, _ in calls if "/trusts" in url]) == 2

    specs, spec_meta = store.nhs_specialties()
    assert len(specs) == 4
    assert spec_meta["last_updated"] == "2026-10-31"
    assert store.nhs_specialties()[0][0]["slug"] == "general-surgery"
    assert len([url for url, _ in calls if "/specialties" in url]) == 1

    now[0] = 1000.0 + 3601
    store.nhs_trusts()
    assert len([url for url, _ in calls if "/trusts" in url]) == 4


def test_nhs_specialty_and_trust_resolution(tmp_path):
    store_mod = submodule("store")
    fetch, _ = _fake_fetcher()
    services = _services(tmp_path, cache_ttl_seconds=0)
    store = store_mod.HospitalCompareStore(services, fetcher=fetch)

    for value in (
        "trauma-orthopaedics",
        "C_110",
        "Trauma & Orthopaedics",
        "trauma orthopaedics",
    ):
        assert store._resolve_specialty(value)["slug"] == "trauma-orthopaedics"
    assert store._resolve_specialty("Gynaecology")["slug"] == "gynaecology"
    assert store._resolve_specialty("ent")["slug"] == "ent"

    with pytest.raises(store_mod.HospitalError) as excinfo:
        store._resolve_specialty("cardiology")
    assert excinfo.value.reason == "invalid_specialty"
    assert "trauma-orthopaedics" in str(excinfo.value)
    assert excinfo.value.details["available"]

    for value in (
        "the-hillingdon-hospitals-nhs-foundation-trust",
        "The Hillingdon Hospitals NHS Foundation Trust",
        "RAS",
        "hillingdon",
        "UB8 3NN",
    ):
        assert store._resolve_trust(value)["slug"] == HILLINGDON

    with pytest.raises(store_mod.HospitalError) as excinfo:
        store._resolve_trust("hospitals")
    assert excinfo.value.reason == "ambiguous_trust"
    assert len(excinfo.value.details["candidates"]) == 2

    with pytest.raises(store_mod.HospitalError) as excinfo:
        store._resolve_trust("does-not-exist")
    assert excinfo.value.reason == "not_found"


def test_nhs_national_waits(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fake_fetcher()
    services = _services(tmp_path, cache_ttl_seconds=0)
    store = store_mod.HospitalCompareStore(services, fetcher=fetch)

    result = store.waits(specialty="trauma-orthopaedics")
    assert result["ok"] is True
    assert result["mode"] == "national"
    assert result["specialty"]["slug"] == "trauma-orthopaedics"
    assert result["count"] == 4
    assert result["partial"] is False and result["errors"] == []
    assert [row["trust"] for row in result["results"]] == [
        "EPSOMEDICAL GROUP",
        "EAST AND NORTH HERTFORDSHIRE NHS TRUST",
        "THE HILLINGDON HOSPITALS NHS FOUNDATION TRUST",
        "UNIVERSITY HOSPITALS BIRMINGHAM NHS FOUNDATION TRUST",
    ]
    for row in result["results"]:
        assert set(row) == WAIT_KEYS
        assert row["specialty"] == "Trauma and Orthopaedic Service"
        assert row["period"] == "2026-10-31"
        assert "HospitalWaits" in row["source"]
    assert result["results"][0]["wait_weeks"] == 3
    assert result["results"][0]["patients_waiting"] == 63
    assert result["results"][1]["wait_weeks"] == 6.4
    assert result["results"][3]["wait_weeks"] == 22.5
    assert result["last_updated"] == "2026-10-31"
    assert result["stats"] == {
        "trust_count": 4,
        "total_waiting": 22319,
        "median_wait_weeks": 9.5,
        "pct_within_18_weeks": 78.4,
    }
    assert "Ranking excludes trusts" in result["methodology_note"]
    assert "Open Government Licence" in result["license"]["source_data"]
    assert "© Doctor Data Ltd" in result["license"]["compilation"]
    assert "HospitalWaits" in result["attribution"]
    assert "not live queue times" in " ".join(result["disclaimers"])
    assert "third-party" in " ".join(result["disclaimers"]).lower()
    assert "historic" in result["data_note"].lower()
    last_url = calls[-1][0]
    query = urllib.parse.parse_qs(urllib.parse.urlparse(last_url).query)
    assert query["limit"] == ["25"] and query["sort"] == ["wait"]

    limited = store.waits(specialty="Trauma & Orthopaedics", limit=2)
    assert limited["count"] == 2
    assert limited["limit"] == 2
    assert store.waits(specialty="trauma-orthopaedics", limit=999)["limit"] == 25

    general = store.waits(specialty="general-surgery")
    assert general["count"] == 4
    assert general["results"][0]["wait_weeks"] == 11.0
    assert general["results"][0]["specialty"] == "General Surgery Service"


def test_nhs_trust_and_query_waits(tmp_path):
    store_mod = submodule("store")
    fetch, _ = _fake_fetcher()
    services = _services(tmp_path, cache_ttl_seconds=0)
    store = store_mod.HospitalCompareStore(services, fetcher=fetch)

    one = store.waits(trust="hillingdon", specialty="trauma-orthopaedics")
    assert one["mode"] == "trust"
    assert one["count"] == 1
    assert one["trust"]["slug"] == HILLINGDON
    assert one["limit"] == 25
    row = one["results"][0]
    assert set(row) == WAIT_KEYS
    assert row["trust"] == "THE HILLINGDON HOSPITALS NHS FOUNDATION TRUST"
    assert row["specialty"] == "Trauma and Orthopaedic Service"
    assert row["wait_weeks"] == 15
    assert row["patients_waiting"] == 6109
    assert row["period"] == "RTT-October-2026"
    assert one["last_updated"] == "2026-10-31"

    by_query = store.waits(
        query="foundation", specialty="gynaecology", limit=5
    )
    assert by_query["mode"] == "query"
    assert by_query["count"] == 2
    assert [r["trust"] for r in by_query["results"]] == [
        "THE HILLINGDON HOSPITALS NHS FOUNDATION TRUST",
        "UNIVERSITY HOSPITALS BIRMINGHAM NHS FOUNDATION TRUST",
    ]
    assert all(r["specialty"] == "Gynaecology Service" for r in by_query["results"])
    assert by_query["partial"] is False

    partial = store.waits(query="foundation", specialty="general-surgery")
    assert partial["mode"] == "query"
    assert partial["count"] == 1
    assert partial["results"][0]["trust"] == (
        "THE HILLINGDON HOSPITALS NHS FOUNDATION TRUST"
    )
    assert partial["partial"] is True
    assert "No RTT data published" in " ".join(partial["errors"])
    assert "university-hospitals-birmingham" in " ".join(partial["errors"])

    with pytest.raises(store_mod.HospitalError) as excinfo:
        store.waits(query="zzz-no-trust", specialty="trauma-orthopaedics")
    assert excinfo.value.reason == "not_found"


def test_nhs_directory_mode_and_argument_errors(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fake_fetcher()
    services = _services(tmp_path, cache_ttl_seconds=0)
    store = store_mod.HospitalCompareStore(services, fetcher=fetch)

    directory = store.waits(trust="RAS")
    assert directory["mode"] == "directory"
    assert directory["count"] == 1
    assert directory["specialty"] is None
    assert directory["last_updated"] == "2026-10-31"
    row = directory["results"][0]
    assert set(row) == WAIT_KEYS
    assert row["trust"] == "THE HILLINGDON HOSPITALS NHS FOUNDATION TRUST"
    assert row["specialty"] is None
    assert row["wait_weeks"] is None and row["patients_waiting"] is None
    assert row["period"] is None
    assert "directory" in row["source"].lower()
    assert "specialty omitted" in directory["note"]

    found = store.waits(query="foundation")
    assert found["mode"] == "directory"
    assert found["count"] == 2
    assert all(r["wait_weeks"] is None for r in found["results"])
    assert calls and "/wait" not in calls[-1][0]

    with pytest.raises(store_mod.HospitalError) as excinfo:
        store.waits()
    assert excinfo.value.reason == "invalid_query"

    with pytest.raises(store_mod.HospitalError) as excinfo:
        store.waits(trust="RAS", query="foundation", specialty="trauma-orthopaedics")
    assert excinfo.value.reason == "invalid_arguments"


def test_nhs_no_data_and_unknown_errors(tmp_path):
    store_mod = submodule("store")
    fetch, _ = _fake_fetcher()
    services = _services(tmp_path, cache_ttl_seconds=0)
    store = store_mod.HospitalCompareStore(services, fetcher=fetch)

    with pytest.raises(store_mod.HospitalError) as excinfo:
        store.waits(trust=BIRMINGHAM, specialty="general-surgery")
    assert excinfo.value.reason == "not_found"
    assert "No RTT data published" in str(excinfo.value)

    with pytest.raises(store_mod.HospitalError) as excinfo:
        store.nhs_wait("not-a-trust", "trauma-orthopaedics")
    assert excinfo.value.reason == "not_found"
    assert excinfo.value.details["nhs_code"] == "unknown_trust"

    with pytest.raises(store_mod.HospitalError) as excinfo:
        store.nhs_wait(HILLINGDON, "not-a-specialty")
    assert excinfo.value.reason == "not_found"
    assert excinfo.value.details["nhs_code"] == "unknown_specialty"

    with pytest.raises(store_mod.HospitalError) as excinfo:
        store.waits(specialty="not-a-specialty")
    assert excinfo.value.reason == "invalid_specialty"


def test_nhs_disabled_and_unavailable_source(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    fetch, calls = _fake_fetcher()
    services = _services(tmp_path, cache_ttl_seconds=0, nhs_enabled=False)
    store = store_mod.HospitalCompareStore(services, fetcher=fetch)
    with pytest.raises(store_mod.HospitalError) as excinfo:
        store.waits(specialty="trauma-orthopaedics")
    assert excinfo.value.reason == "nhs_disabled"
    assert calls == []

    tool_disabled = tools_mod.waits(
        services, tools_mod.HospitalWaitsParams(specialty="trauma-orthopaedics")
    )
    assert isinstance(tool_disabled, ToolError)
    assert tool_disabled.details["reason"] == "nhs_disabled"

    failing, _ = _fake_fetcher(nhs_status=503)
    failing_store = store_mod.HospitalCompareStore(
        _services(tmp_path, cache_ttl_seconds=0), fetcher=failing
    )
    with pytest.raises(store_mod.HospitalError) as excinfo:
        failing_store.waits(specialty="trauma-orthopaedics")
    assert excinfo.value.reason == "source_unavailable"
    assert "HTTP 503" in str(excinfo.value)

    def offline(request, timeout=None):
        raise urllib.error.URLError("no route")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", offline)
    tool_failed = tools_mod.waits(
        _services(tmp_path, cache_ttl_seconds=0),
        tools_mod.HospitalWaitsParams(specialty="trauma-orthopaedics"),
    )
    assert isinstance(tool_failed, ToolError)
    assert tool_failed.details["reason"] == "source_unavailable"


def test_nhs_unrecognized_envelope_and_malformed_shapes(tmp_path):
    store_mod = submodule("store")
    bad_env, _ = _fake_fetcher(nhs_bad_envelope=True)
    services = _services(tmp_path, cache_ttl_seconds=0)
    store = store_mod.HospitalCompareStore(services, fetcher=bad_env)
    with pytest.raises(store_mod.HospitalError) as excinfo:
        store.waits(specialty="trauma-orthopaedics")
    assert excinfo.value.reason == "source_unavailable"
    assert "envelope" in str(excinfo.value).lower()

    with pytest.raises(store_mod.HospitalError) as excinfo:
        store.nhs_specialties()
    assert excinfo.value.reason == "source_unavailable"

    envelope = _nhs_envelope()
    specialties = _fixture("nhs_specialties.json")

    def malformed_national(url, headers):
        if "/specialties" in url:
            return specialties
        if "/trusts" in url:
            return {**_nhs_envelope(), "data": [], "meta": {"total": 0}}
        return {
            **envelope,
            "data": {
                "specialty": {"slug": "trauma-orthopaedics"},
                "ranking": "not-a-list",
            },
        }

    malformed = store_mod.HospitalCompareStore(services, fetcher=malformed_national)
    with pytest.raises(store_mod.HospitalError) as excinfo:
        malformed.waits(specialty="trauma-orthopaedics")
    assert excinfo.value.reason == "source_unavailable"

    malformed_wait = store_mod.HospitalCompareStore(
        services,
        fetcher=lambda url, headers: {
            **envelope,
            "data": {"trust": {"name": "X"}, "specialty": {"name": "Y"}},
        },
    )
    with pytest.raises(store_mod.HospitalError) as excinfo:
        malformed_wait.nhs_wait(HILLINGDON, "trauma-orthopaedics")
    assert excinfo.value.reason == "source_unavailable"

    non_dict = store_mod.HospitalCompareStore(
        services, fetcher=lambda url, headers: ["not", "an", "object"]
    )
    with pytest.raises(store_mod.HospitalError) as excinfo:
        non_dict.waits(specialty="trauma-orthopaedics")
    assert excinfo.value.reason == "source_unavailable"


def test_urlopen_transport_headers_timeout_gzip_and_error_mapping(tmp_path, monkeypatch):
    store_mod = submodule("store")
    fetch, _ = _fake_fetcher()
    captured = []

    def fake_urlopen(request, timeout=None):
        captured.append((request, timeout))
        assert request.get_method() == "GET"
        payload = fetch(request.full_url, dict(request.header_items()))
        return _FakeResponse(raw=gzip.compress(json.dumps(payload).encode("utf-8")))

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    services = _services(
        tmp_path, request_timeout_seconds=10, cache_ttl_seconds=0
    )
    store = store_mod.HospitalCompareStore(services)
    result = store.search(state="VT")
    assert result["count"] == 2
    request, timeout = captured[0]
    assert request.get_header("User-agent") == USER_AGENT
    assert request.full_url.startswith(store_mod.CMS_QUERY_BASE + "?")
    assert timeout == 10.0

    waits = store.waits(specialty="trauma-orthopaedics")
    assert waits["count"] == 4
    request, timeout = captured[-1]
    assert request.full_url.startswith(store_mod.NHS_BASE)
    assert "sort=wait" in request.full_url

    def cms_http_error(request, timeout=None):
        if "data.cms.gov" in request.full_url:
            raise urllib.error.HTTPError(request.full_url, 500, "err", {}, None)
        raise urllib.error.HTTPError(request.full_url, 503, "err", {}, None)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", cms_http_error)
    with pytest.raises(store_mod.HospitalError) as excinfo:
        store.search(state="VT")
    assert excinfo.value.reason == "http"
    with pytest.raises(store_mod.HospitalError) as excinfo:
        store.waits(specialty="trauma-orthopaedics")
    assert excinfo.value.reason == "source_unavailable"


def test_urlopen_network_bad_json_and_large_body(tmp_path, monkeypatch):
    store_mod = submodule("store")
    services = _services(tmp_path, cache_ttl_seconds=0)
    store = store_mod.HospitalCompareStore(services)

    def offline(request, timeout=None):
        raise urllib.error.URLError("no route")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", offline)
    with pytest.raises(store_mod.HospitalError) as excinfo:
        store.search(state="VT")
    assert excinfo.value.reason == "network"
    with pytest.raises(store_mod.HospitalError) as excinfo:
        store.waits(specialty="trauma-orthopaedics")
    assert excinfo.value.reason == "source_unavailable"

    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(raw=b"not json"),
    )
    with pytest.raises(store_mod.HospitalError) as excinfo:
        store.search(state="VT")
    assert excinfo.value.reason == "bad_upstream_response"

    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(
            raw=b"x" * (store_mod.MAX_BODY_BYTES + 1)
        ),
    )
    with pytest.raises(store_mod.HospitalError) as excinfo:
        store.search(state="VT")
    assert excinfo.value.reason == "too_large"


def test_cms_cache_and_zero_ttl(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fake_fetcher()
    now = [1000.0]
    services = _services(tmp_path, cache_ttl_seconds=300)
    store = store_mod.HospitalCompareStore(
        services, fetcher=fetch, clock=lambda: now[0]
    )
    store.search(state="VT")
    store.search(state="VT")
    assert len(calls) == 1

    now[0] = 1301.0
    store.search(state="VT")
    assert len(calls) ==2

    store_mod.clear_cache()
    no_cache = store_mod.HospitalCompareStore(
        _services(tmp_path, cache_ttl_seconds=0),
        fetcher=fetch,
        clock=lambda: now[0],
    )
    no_cache.search(state="VT")
    no_cache.search(state="VT")
    assert len(calls) == 4


def test_tool_handlers_return_toolerror_never_raise(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    services = _services(tmp_path, cache_ttl_seconds=0)

    monkeypatch.setattr(
        store_mod.HospitalCompareStore,
        "search",
        lambda self, *args, **kwargs: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    result = tools_mod.search(services, tools_mod.HospitalSearchParams(state="VT"))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "error"

    result = tools_mod.detail(
        services, tools_mod.HospitalDetailParams(provider_id="12")
    )
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "invalid_provider_id"

    result = tools_mod.waits(
        services, tools_mod.HospitalWaitsParams()
    )
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "invalid_query"

    result = tools_mod.status(services)
    assert result is not None


def test_cli_offline_surface(tmp_path, monkeypatch):
    store_mod = submodule("store")
    fetch, _ = _fake_fetcher()

    def fake_urlopen(request, timeout=None):
        payload = fetch(request.full_url, dict(request.header_items()))
        return _FakeResponse(payload)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)

    host = _host(tmp_path, cache_ttl_seconds=0)
    with host:
        root = host.run_command("hospital")
        assert root.status == 0 and "eva hospital search" in root.text

        status_text = host.run_command("hospital status")
        assert status_text.status == 0
        assert "CMS" in status_text.text and "NHS" in status_text.text
        assert "999" in status_text.text

        status_json = host.run_command("hospital status", ["--json"])
        assert status_json.status == 0
        payload = json.loads(status_json.text)
        assert payload["keyless"] is True
        assert payload["sources"]["cms"]["dataset_id"] == "xubh-q36u"

        search_json = host.run_command(
            "hospital search", ["--state", "VT", "--json"]
        )
        assert search_json.status == 0
        payload = json.loads(search_json.text)
        assert payload["count"] == 2
        assert payload["results"][0]["provider_id"] == "470001"

        search_text = host.run_command("hospital search", ["mayo", "--state", "AZ"])
        assert search_text.status == 0
        assert "MAYO CLINIC HOSPITAL" in search_text.text
        assert "rating 5/5" in search_text.text
        assert "not medical advice" in search_text.text.lower()

        empty_search = host.run_command("hospital search")
        assert empty_search.status == 1
        assert empty_search.text.startswith("✗")

        bad_state = host.run_command("hospital search", ["--state", "Vermont"])
        assert bad_state.status == 1
        assert bad_state.text.startswith("✗")

        detail_json = host.run_command(
            "hospital detail", ["010001", "--json"]
        )
        assert detail_json.status == 0
        payload = json.loads(detail_json.text)
        assert payload["provider_id"] == "010001"
        assert payload["mortality"]["worse"] == 0

        detail_text = host.run_command("hospital detail", ["010001"])
        assert detail_text.status == 0
        assert "SOUTHEAST HEALTH MEDICAL CENTER" in detail_text.text
        assert "mortality measures" in detail_text.text
        assert "modified 2026-10-26" in detail_text.text

        bad_detail = host.run_command("hospital detail", ["123"])
        assert bad_detail.status == 1
        assert bad_detail.text.startswith("✗")
        assert "6-digit" in bad_detail.text

        waits_json = host.run_command(
            "hospital waits",
            ["--specialty", "trauma-orthopaedics", "--limit", "2", "--json"],
        )
        assert waits_json.status == 0
        payload = json.loads(waits_json.text)
        assert payload["mode"] == "national"
        assert payload["count"] == 2
        assert payload["results"][0]["trust"] == "EPSOMEDICAL GROUP"

        waits_text = host.run_command(
            "hospital waits",
            ["--trust", "hillingdon", "--specialty", "trauma-orthopaedics"],
        )
        assert waits_text.status == 0
        assert "THE HILLINGDON HOSPITALS NHS FOUNDATION TRUST" in waits_text.text
        assert "median 15 weeks" in waits_text.text
        assert "HospitalWaits" in waits_text.text

        directory_text = host.run_command(
            "hospital waits", ["--trust", "hillingdon"]
        )
        assert directory_text.status == 0
        assert "directory" in directory_text.text
        assert "no wait data" in directory_text.text

        no_args = host.run_command("hospital waits")
        assert no_args.status == 1
        assert no_args.text.startswith("✗")

    def offline(request, timeout=None):
        raise urllib.error.URLError("no route")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", offline)
    host = _host(tmp_path, cache_ttl_seconds=0)
    with host:
        failed = host.run_command(
            "hospital waits", ["--specialty", "trauma-orthopaedics"]
        )
        assert failed.status == 1
        assert failed.text.startswith("✗")
        assert "unavailable" in failed.text.lower()


def test_parameter_models_validate_types(tmp_path):
    tools_mod = submodule("tools")
    host = _host(tmp_path)
    with host:
        with pytest.raises(ArgumentError):
            host.call_tool("hospital_search", {"state": "VT", "limit": "not-an-int"})
        with pytest.raises(ArgumentError):
            host.call_tool("hospital_waits", {"specialty": 42})
    params = tools_mod.HospitalSearchParams(query="mayo", state="AZ", limit=5)
    assert params.query == "mayo" and params.state == "AZ" and params.limit == 5
