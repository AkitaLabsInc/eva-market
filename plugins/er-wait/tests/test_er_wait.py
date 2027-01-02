"""ER Wait: sources, normalization, partial failures, transport and CLI (offline)."""
from __future__ import annotations

import gzip
import json
import urllib.error
import urllib.parse

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from er_wait_test_support import ROOT, load_package, submodule

FIXTURES = ROOT / "tests" / "fixtures"
KEY = "esk_test_secret_key_123"
USER_AGENT = "Eva ER Wait/0.1 (contact@example.invalid)"

HOSPITAL_KEYS = {
    "province",
    "facility_name",
    "city",
    "lat",
    "lon",
    "distance_km",
    "wait_minutes",
    "status",
    "category",
    "basis",
    "notes",
    "updated",
    "source",
    "source_url",
}
CLOSURE_KEYS = {
    "facility_name",
    "province",
    "city",
    "status",
    "details",
    "updated",
    "expected_reopen",
    "source",
    "source_url",
}


def _fixture(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _host(tmp_path, **settings):
    return TestHost(
        load_package().plugin,
        services=FakeServices(profile_home=tmp_path, settings=settings),
        plugin_id="er-wait",
    )


def _http_error(url: str, code: int):
    return urllib.error.HTTPError(url, code, f"HTTP {code}", {}, None)


def _fake_fetcher(
    *,
    ahs_status: int | None = None,
    waits_status: int | None = None,
    closures_status: int | None = None,
    waits_payload=None,
    closures_payload=None,
):
    calls: list[tuple[str, dict[str, str]]] = []

    def fetch(url: str, headers: dict[str, str]):
        calls.append((url, dict(headers)))
        if "albertahealthservices.ca" in url:
            if ahs_status is not None:
                raise _http_error(url, ahs_status)
            return _fixture("ahs_waittimes.json")
        if "/api/v1/waits" in url:
            if waits_status is not None:
                raise _http_error(url, waits_status)
            payload = (
                json.loads(json.dumps(waits_payload))
                if waits_payload is not None
                else _fixture("erstat_waits.json")
            )
            query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
            province = (query.get("province") or [None])[0]
            if province:
                payload["hospitals"] = [
                    row
                    for row in payload["hospitals"]
                    if row.get("province") == province
                ]
            payload["count"] = len(payload["hospitals"])
            return payload
        if "/api/v1/closures" in url:
            if closures_status is not None:
                raise _http_error(url, closures_status)
            payload = (
                json.loads(json.dumps(closures_payload))
                if closures_payload is not None
                else _fixture("erstat_closures.json")
            )
            query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
            province = (query.get("province") or [None])[0]
            if province:
                payload["closures"] = [
                    row
                    for row in payload["closures"]
                    if row.get("province") == province
                ]
            payload["count"] = len(payload["closures"])
            return payload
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
def _isolated(monkeypatch):
    monkeypatch.delenv("ERSTAT_API_KEY", raising=False)
    store_mod = submodule("store")
    store_mod.clear_cache()
    yield
    store_mod.clear_cache()


def test_manifest_tools_cli_and_config():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == ["er_closures", "er_hospitals", "er_now", "er_status"]
    assert all(tool.toolset == "er-wait" for tool in module.plugin.tools)

    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: er-wait" in text
    assert "label: ER Wait" in text
    assert "kind: standalone" in text
    assert "manifest_version: 2" in text
    assert "author: Akita Labs" in text
    assert "license: MIT" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert "provides_hooks: []" in text and "provides_middleware: []" in text
    assert "  request_timeout_seconds:" in text
    assert "  cache_ttl_seconds:" in text
    assert "  erstat_api_key:" in text
    assert "albertahealthservices.ca" in text
    assert "erstat.ca" in text
    assert "ontariohealth.ca" in text
    assert "third-party" in text.lower()
    assert "911" in text and "811" in text
    assert "telemetry" in text.lower()

    cli_names = sorted(
        item.name
        for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == [
        "er",
        "er closures",
        "er hospitals",
        "er now",
        "er status",
    ]
    assert not any(name.startswith("er-wait") for name in cli_names)


def test_status_reports_sources_coverage_and_disclaimers_without_network(tmp_path):
    store_mod = submodule("store")
    called = []
    services = _services(
        tmp_path, request_timeout_seconds=7, cache_ttl_seconds=30
    )
    store = store_mod.ERWaitStore(
        services, fetcher=lambda url, headers: called.append(url)
    )
    result = store.status()
    assert called == []

    assert result["ok"] is True
    assert result["plugin"] == "er-wait"
    assert result["version"] == "0.1.0"
    assert result["keyless"] is False
    assert result["verified_on"] == "2027-01-02"
    assert result["timeout_seconds"] == 7.0
    assert result["cache_ttl_seconds"] == 30
    assert result["sources"]["ahs"]["endpoint"] == store_mod.AHS_URL
    assert result["sources"]["ahs"]["auth"] == "none"
    assert result["sources"]["erstat"]["openapi"] == store_mod.ERSTAT_OPENAPI
    assert result["sources"]["erstat"]["third_party"] is True
    assert result["sources"]["erstat"]["key_configured"] is False
    assert result["sources"]["ontario_health"]["url"] == store_mod.ONTARIO_URL
    assert result["sources"]["ontario_health"]["scraped"] is False
    assert set(result["sources"]["erstat"]["endpoints"]) == {
        "closures",
        "coverage",
        "waits",
        "history",
    }
    assert "AB" in result["coverage"]["province_codes"]
    assert "ON" in result["coverage"]["province_codes"]
    assert len(result["coverage"]["province_codes"]) == 13
    assert result["coverage"]["live_wait_source_without_key"] == ["AB"]
    assert result["limits"]["hospitals_limit_max"] == 25
    assert result["limits"]["closures_limit_max"] == 50
    assert result["limits"]["radius_km_max"] == 100
    joined = " ".join(result["disclaimers"]).lower()
    assert "not medical advice" in joined
    assert "911" in joined and "811" in joined
    assert "third-party" in joined
    notes = " ".join(result["notes"])
    erstat_notes = " ".join(result["sources"]["erstat"]["notes"])
    assert "HTTP 401" in erstat_notes and "HTTP 403" in erstat_notes
    assert "does not scrape" in result["sources"]["ontario_health"]["note"].lower()


def test_status_never_exposes_the_erstat_key(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path, erstat_api_key=KEY)
    result = store_mod.ERWaitStore(services).status()
    assert result["sources"]["erstat"]["key_configured"] is True
    assert result["sources"]["erstat"]["key_source"] == "settings"
    assert KEY not in json.dumps(result)

    result["sources"]["erstat"]["key_configured"] is True


def test_key_from_environment_is_used_and_reported(tmp_path, monkeypatch):
    store_mod = submodule("store")
    monkeypatch.setenv("ERSTAT_API_KEY", KEY)
    services = _services(tmp_path)
    we = store_mod.ERWaitStore(services)
    key, source = we._api_key_info()
    assert key == KEY and source == "env"
    status = we.status()
    assert status["sources"]["erstat"]["key_configured"] is True
    assert status["sources"]["erstat"]["key_source"] == "env"
    assert KEY not in json.dumps(status)


def test_ahs_payload_normalization_and_wait_parsing():
    store_mod = submodule("store")
    rows = store_mod.parse_ahs_payload(_fixture("ahs_waittimes.json"))
    assert len(rows) == 7
    for row in rows:
        assert set(row) == HOSPITAL_KEYS
        assert row["province"] == "AB"
        assert row["source"] == "ahs"
        assert row["distance_km"] is None
        assert row["updated"] is None

    by_name = {row["facility_name"]: row for row in rows}
    foothills = by_name["Foothills Medical Centre"]
    assert foothills["wait_minutes"] == 195
    assert foothills["status"] == "open"
    assert foothills["basis"] == "published"
    assert foothills["category"] == "Emergency"
    assert foothills["city"] == "Calgary"
    assert foothills["lat"] == pytest.approx(51.064479)
    assert foothills["lon"] == pytest.approx(-114.132786)
    assert foothills["notes"] == "Open 24 hours; For patients 15 and older"
    assert "facility.aspx?id=1001105" in foothills["source_url"]

    children = by_name["Alberta Children's Hospital"]
    assert children["wait_minutes"] is None
    assert children["status"] == "unknown"
    assert children["basis"] is None
    assert "17 & under" in children["notes"]
    assert "Wait times unavailable" in children["notes"]

    chumir = by_name["Sheldon M. Chumir Health Centre"]
    assert chumir["category"] == "Urgent Care"
    assert chumir["wait_minutes"] == 45
    assert chumir["notes"] == "8 am – 10 pm"

    red_deer = by_name["Red Deer Regional Hospital Centre"]
    assert red_deer["city"] == "Red Deer"

    assert store_mod._parse_ahs_wait("1 hr 29 min") == 89
    assert store_mod._parse_ahs_wait("0 hr 30 min") == 30
    assert store_mod._parse_ahs_wait("45 min") == 45
    assert store_mod._parse_ahs_wait("2 hr") == 120
    assert store_mod._parse_ahs_wait("1,5 hr") == 90
    assert store_mod._parse_ahs_wait("Wait times unavailable") is None
    assert store_mod._parse_ahs_wait("N/A") is None
    assert store_mod._parse_ahs_wait("garbage") is None
    assert store_mod._parse_ahs_wait(30) == 30
    assert store_mod._parse_ahs_wait(-5) is None


def test_ahs_row_tolerates_missing_and_bad_fields():
    store_mod = submodule("store")
    row = store_mod.normalize_ahs_row(
        "Calgary",
        {
            "Name": "  Odd   Facility ",
            "Category": "Emergency",
            "WaitTime": "not a time",
            "TimesUnavailable": "TRUE",
            "GoogleMapsLinkDirection": "https://example.invalid/?query=999,abc",
            "URL": "http://insecure.example/facility",
        },
    )
    assert row["facility_name"] == "Odd Facility"
    assert row["wait_minutes"] is None
    assert row["lat"] is None and row["lon"] is None
    assert row["source_url"] == store_mod.AHS_PAGE
    assert "Wait times unavailable" in row["notes"]

    assert store_mod.normalize_ahs_row("Calgary", {"Category": "Emergency"}) is None


def test_ahs_bad_payloads_are_rejected():
    store_mod = submodule("store")
    with pytest.raises(store_mod.ERWaitError) as excinfo:
        store_mod.parse_ahs_payload([])
    assert excinfo.value.reason == "bad_upstream_response"
    with pytest.raises(store_mod.ERWaitError) as excinfo:
        store_mod.parse_ahs_payload({"Calgary": "not-a-dict"})
    assert excinfo.value.reason == "bad_upstream_response"
    assert store_mod.parse_ahs_payload({}) == []


def test_erstat_normalization_and_numeric_coercion():
    store_mod = submodule("store")
    rows = [
        store_mod.normalize_erstat_wait(item)
        for item in _fixture("erstat_waits.json")["hospitals"]
    ]
    by_name = {row["facility_name"]: row for row in rows}
    foothills = by_name["Foothills Medical Centre"]
    assert foothills["wait_minutes"] == 180
    assert foothills["basis"] == "live"
    assert foothills["status"] == "open"
    assert foothills["lat"] == pytest.approx(51.064479)
    assert foothills["source"] == "erstat"
    assert foothills["source_url"] == "https://erstat.ca/"

    vgh = by_name["Vancouver General Hospital"]
    assert vgh["wait_minutes"] is None
    assert vgh["basis"] == "typical"
    assert "No current wait published" in vgh["notes"]

    weird = store_mod.normalize_erstat_wait(
        {
            "name": "Coercion General",
            "province": "on",
            "status": "OPEN",
            "basis": "LIVE",
            "wait_minutes": "95",
            "lat": "43,65",
            "lng": "-79.38",
        }
    )
    assert weird["province"] == "ON"
    assert weird["status"] == "open"
    assert weird["basis"] == "live"
    assert weird["wait_minutes"] == 95
    assert weird["lat"] == pytest.approx(43.65)
    assert weird["lon"] == pytest.approx(-79.38)

    bad = store_mod.normalize_erstat_wait(
        {
            "name": "Bad Fields",
            "status": "exploded",
            "basis": "made-up",
            "wait_minutes": "n/a",
            "lat": 123,
            "lng": "x",
        }
    )
    assert bad["status"] == "unknown"
    assert bad["basis"] is None
    assert bad["wait_minutes"] is None
    assert bad["lat"] is None and bad["lon"] is None
    assert "No current wait published" in bad["notes"]
    assert store_mod.normalize_erstat_wait({"city": "Nowhere"}) is None

    closed = store_mod.normalize_erstat_wait(
        {
            "name": "Closed General",
            "province": "NS",
            "status": "closed",
            "basis": "closed",
            "wait_minutes": 50,
            "status_message": "ER closed.",
        }
    )
    assert closed["status"] == "closed"
    assert closed["wait_minutes"] is None
    assert closed["notes"] == "ER closed."


def test_closure_normalization():
    store_mod = submodule("store")
    rows = [
        store_mod.normalize_erstat_closure(item)
        for item in _fixture("erstat_closures.json")["closures"]
    ]
    assert len(rows) == 3
    for row in rows:
        assert set(row) == CLOSURE_KEYS
    roseway = next(r for r in rows if r["facility_name"] == "Roseway Hospital")
    assert roseway["province"] == "NS"
    assert roseway["status"] == "closed"
    assert roseway["details"] == (
        "ER closed until 8:00 a.m. due to physician unavailability."
    )
    assert roseway["expected_reopen"] == "2027-01-02T12:00:00Z"
    assert store_mod.normalize_erstat_closure({"name": ""}) is None


def test_haversine_distance():
    store_mod = submodule("store")
    assert store_mod.haversine_km(51.064479, -114.132786, 51.064479, -114.132786) == 0
    distance = store_mod.haversine_km(51.064479, -114.132786, 53.5205, -113.5208)
    assert 260 < distance < 300


def test_hospitals_without_key_is_alberta_only_and_partial(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fake_fetcher()
    services = _services(tmp_path, cache_ttl_seconds=0)
    store = store_mod.ERWaitStore(services, fetcher=fetch)

    result = store.hospitals(province="AB")
    assert result["ok"] is True
    assert result["province"] == "AB"
    assert result["count"] == 7 and result["total"] == 7
    assert result["partial"] is True
    assert result["sources"] == ["ahs"]
    assert "ERstat API key not configured" in " ".join(result["errors"])
    assert "Alberta Health Services" in result["attribution"]
    assert len(calls) == 1
    assert all(row["source"] == "ahs" for row in result["results"])
    assert calls[0][0] == store_mod.AHS_URL
    assert "X-API-Key" not in calls[0][1]

    lowered = store.hospitals(province="ab", limit=2)
    assert lowered["province"] == "AB"
    assert lowered["limit"] == 2
    assert lowered["count"] == 2 and lowered["total"] == 7

    clamped = store.hospitals(province="AB", limit=100)
    assert clamped["limit"] == 25
    assert store.hospitals(province="AB", limit=0)["limit"] == 1

    with pytest.raises(store_mod.ERWaitError) as excinfo:
        store.hospitals(province="ON")
    assert excinfo.value.reason == "erstat_key_missing"
    assert "ERstat" in str(excinfo.value)

    with pytest.raises(store_mod.ERWaitError) as excinfo:
        store.hospitals(province="XX")
    assert excinfo.value.reason == "invalid_province"

    # Full province name is accepted.
    assert store.hospitals(province="Alberta")["province"] == "AB"


def test_hospitals_distance_filter_sort_and_validation(tmp_path):
    store_mod = submodule("store")
    fetch, _ = _fake_fetcher()
    services = _services(tmp_path, cache_ttl_seconds=0)
    store = store_mod.ERWaitStore(services, fetcher=fetch)

    result = store.hospitals(
        province="AB", lat=51.05, lon=-114.10, radius_km=20
    )
    assert result["location"] == {"lat": 51.05, "lon": -114.10}
    assert result["radius_km"] == 20.0
    assert result["total"] == 4
    assert [row["facility_name"] for row in result["results"]] == [
        "Sheldon M. Chumir Health Centre",
        "Foothills Medical Centre",
        "Alberta Children's Hospital",
        "Rockyview General Hospital",
    ]
    distances = [row["distance_km"] for row in result["results"]]
    assert distances == sorted(distances)
    assert all(d is not None for d in distances)

    # Without a radius, distance sorting covers the whole province.
    all_ab = store.hospitals(province="AB", lat=51.05, lon=-114.10)
    assert all_ab["radius_km"] is None
    assert all_ab["total"] == 7
    assert all_ab["results"][0]["facility_name"] == "Sheldon M. Chumir Health Centre"
    assert all_ab["results"][-1]["facility_name"] == "Royal Alexandra Hospital"

    with pytest.raises(store_mod.ERWaitError) as excinfo:
        store.hospitals(radius_km=20)
    assert excinfo.value.reason == "invalid_location"

    with pytest.raises(store_mod.ERWaitError) as excinfo:
        store.hospitals(lat=51.05)
    assert excinfo.value.reason == "invalid_location"

    with pytest.raises(store_mod.ERWaitError) as excinfo:
        store.hospitals(lat=999, lon=-114.10)
    assert excinfo.value.reason == "invalid_location"

    # Radius is clamped to 100 km and a tiny radius to 1 km.
    clamped = store.hospitals(
        province="AB", lat=51.05, lon=-114.10, radius_km=500
    )
    assert clamped["radius_km"] == 100.0
    tiny = store.hospitals(
        province="AB", lat=51.05, lon=-114.10, radius_km=0.01
    )
    assert tiny["radius_km"] == 1.0


def test_hospitals_with_erstat_key_merges_and_dedupes(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fake_fetcher()
    services = _services(tmp_path, erstat_api_key=KEY, cache_ttl_seconds=0)
    store = store_mod.ERWaitStore(services, fetcher=fetch)

    result = store.hospitals(province="AB")
    assert result["partial"] is False
    assert result["errors"] == []
    assert result["count"] == 7
    assert set(result["sources"]) == {"ahs", "erstat_closures", "erstat_waits"}
    by_name = {row["facility_name"]: row for row in result["results"]}
    # AHS stays authoritative for Alberta waits.
    assert by_name["Foothills Medical Centre"]["source"] == "ahs"
    assert by_name["Foothills Medical Centre"]["wait_minutes"] == 195
    assert by_name["Royal Alexandra Hospital"]["wait_minutes"] == 240
    assert by_name["Royal Alexandra Hospital"]["basis"] == "published"
    # ERstat closure status fills in the AHS row whose wait is unavailable.
    children = by_name["Alberta Children's Hospital"]
    assert children["status"] == "disruption"
    assert children["wait_minutes"] is None
    assert children["notes"] == "ER under service disruption until 8 p.m."
    assert "ERstat" in result["attribution"]

    # Every ERstat call carried the key header and never put the key in the URL.
    erstat_calls = [(url, headers) for url, headers in calls if "erstat.ca" in url]
    assert len(erstat_calls) == 2
    for url, headers in erstat_calls:
        assert headers["X-API-Key"] == KEY
        assert KEY not in url
        assert headers["User-Agent"] == USER_AGENT
    ahs_calls = [(url, headers) for url, headers in calls if "albertahealthservices" in url]
    assert ahs_calls and "X-API-Key" not in ahs_calls[0][1]
    assert KEY not in json.dumps(result)


def test_hospitals_with_key_covers_other_provinces_and_closure_only_rows(tmp_path):
    store_mod = submodule("store")
    fetch, _ = _fake_fetcher()
    services = _services(tmp_path, erstat_api_key=KEY, cache_ttl_seconds=0)
    store = store_mod.ERWaitStore(services, fetcher=fetch)

    ontario = store.hospitals(province="ON")
    assert ontario["partial"] is False
    assert ontario["count"] == 2
    by_name = {row["facility_name"]: row for row in ontario["results"]}
    tgh = by_name["Toronto General Hospital"]
    assert tgh["wait_minutes"] == 95
    assert tgh["basis"] == "predicted"
    assert tgh["source"] == "erstat"
    assert tgh["province"] == "ON"
    wingham = by_name["Wingham and District Hospital"]
    assert wingham["status"] == "closed"
    assert wingham["wait_minutes"] is None
    assert wingham["lat"] is None and wingham["lon"] is None
    assert wingham["notes"] == "Emergency department closed overnight."

    national = store.hospitals()
    assert national["partial"] is False
    names = {row["facility_name"] for row in national["results"]}
    assert {
        "Foothills Medical Centre",
        "Toronto General Hospital",
        "Vancouver General Hospital",
        "Roseway Hospital",
        "Wingham and District Hospital",
    } <= names
    assert len(national["results"]) == 11
    assert {
        "ahs",
        "erstat_closures",
        "erstat_waits",
    } <= set(national["sources"])
    roseway = next(
        row for row in national["results"] if row["facility_name"] == "Roseway Hospital"
    )
    assert roseway["province"] == "NS"
    assert roseway["status"] == "closed"
    assert roseway["source"] == "erstat"
    assert roseway["lat"] is None


def test_erstat_waits_403_keeps_closure_rows_and_marks_partial(tmp_path):
    store_mod = submodule("store")
    fetch, _ = _fake_fetcher(waits_status=403)
    services = _services(tmp_path, erstat_api_key=KEY, cache_ttl_seconds=0)
    store = store_mod.ERWaitStore(services, fetcher=fetch)

    result = store.hospitals(province="ON")
    assert result["partial"] is True
    assert result["count"] == 1
    assert result["results"][0]["facility_name"] == "Wingham and District Hospital"
    errors = " ".join(result["errors"])
    assert "research or commercial key" in errors
    assert "HTTP 403" in errors


def test_erstat_waits_403_with_no_rows_is_a_toolerror(tmp_path):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    empty = {
        "version": "v1",
        "generated_at": "2027-01-02T15:00:00Z",
        "attribution": "Data from ERstat (https://erstat.ca).",
        "count": 0,
        "closures": [],
    }
    fetch, _ = _fake_fetcher(waits_status=403, closures_payload=empty)
    services = _services(tmp_path, erstat_api_key=KEY, cache_ttl_seconds=0)
    store = store_mod.ERWaitStore(services, fetcher=fetch)
    with pytest.raises(store_mod.ERWaitError) as excinfo:
        store.hospitals(province="ON")
    assert excinfo.value.reason == "erstat_key_insufficient"


def test_ahs_failure_falls_back_to_erstat_with_key(tmp_path):
    store_mod = submodule("store")
    fetch, _ = _fake_fetcher(ahs_status=500)
    services = _services(tmp_path, erstat_api_key=KEY, cache_ttl_seconds=0)
    store = store_mod.ERWaitStore(services, fetcher=fetch)

    result = store.hospitals(province="AB")
    assert result["partial"] is True
    assert result["count"] == 3
    assert "ahs" not in result["sources"]
    assert "AHS wait times" in " ".join(result["errors"])
    assert all(row["source"] == "erstat" for row in result["results"])
    children = next(
        row
        for row in result["results"]
        if row["facility_name"] == "Alberta Children's Hospital"
    )
    assert children["status"] == "disruption"


def test_no_source_available_is_toolerror(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    fetch, _ = _fake_fetcher(ahs_status=503)
    services = _services(tmp_path, cache_ttl_seconds=0)
    store = store_mod.ERWaitStore(services, fetcher=fetch)
    with pytest.raises(store_mod.ERWaitError) as excinfo:
        store.hospitals(province="AB")
    assert excinfo.value.reason == "source_unavailable"

    # Handler converts the failure into a ToolError instead of raising.
    def offline(request, timeout=None):
        raise urllib.error.URLError("no route")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", offline)
    result = tools_mod.hospitals(
        _services(tmp_path, cache_ttl_seconds=0),
        tools_mod.HospitalsParams(province="AB"),
    )
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "source_unavailable"


def test_now_requires_location_and_splits_closures(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path, cache_ttl_seconds=0)
    fetch, _ = _fake_fetcher()
    store = store_mod.ERWaitStore(services, fetcher=fetch)

    with pytest.raises(store_mod.ERWaitError) as excinfo:
        store.now(None, None)
    assert excinfo.value.reason == "invalid_location"
    with pytest.raises(store_mod.ERWaitError) as excinfo:
        store.now(51.05, None)
    assert excinfo.value.reason == "invalid_location"
    with pytest.raises(store_mod.ERWaitError) as excinfo:
        store.now("north", -114.1)
    assert excinfo.value.reason == "invalid_location"

    # No ERstat key: AHS only, closures cannot be known.
    result = store.now(51.05, -114.10, radius_km=50)
    assert result["radius_km"] == 50.0
    assert result["partial"] is True
    assert result["closure_count"] == 0
    assert result["total"] == 3  # AHS Calgary Emergency rows (Urgent excluded)
    assert result["count"] == 3
    assert [row["facility_name"] for row in result["results"]] == [
        "Foothills Medical Centre",
        "Alberta Children's Hospital",
        "Rockyview General Hospital",
    ]
    assert "urgent-care centre" in " ".join(result["notes"])
    distances = [row["distance_km"] for row in result["results"]]
    assert distances == sorted(distances)
    assert all(dist <= 50 for dist in distances)
    # Edmonton/Red Deer rows are outside 50 km of Calgary.
    names = {row["facility_name"] for row in result["results"]}
    assert "University of Alberta Hospital" not in names

    with_key_services = _services(
        tmp_path, erstat_api_key=KEY, cache_ttl_seconds=0
    )
    with_key = store_mod.ERWaitStore(with_key_services, fetcher=fetch)
    result = with_key.now(51.05, -114.10, radius_km=20)
    assert result["partial"] is False
    assert result["closure_count"] == 1
    assert result["results"] and all(
        row["status"] not in ("closed", "disruption") for row in result["results"]
    )
    closure = result["closures"][0]
    assert closure["facility_name"] == "Alberta Children's Hospital"
    assert closure["status"] == "disruption"
    assert closure["distance_km"] is not None
    assert len(result["results"]) == 2

    # Clamp radius and limit.
    wide = with_key.now(51.05, -114.10, radius_km=999, limit=999)
    assert wide["radius_km"] == 100.0
    assert wide["limit"] == 25


def test_now_with_key_outside_alberta_and_unlocated_closures(tmp_path):
    store_mod = submodule("store")
    fetch, _ = _fake_fetcher()
    services = _services(tmp_path, erstat_api_key=KEY, cache_ttl_seconds=0)
    store = store_mod.ERWaitStore(services, fetcher=fetch)

    result = store.now(43.66, -79.39, radius_km=10, province="ON")
    assert result["count"] == 1
    assert result["results"][0]["facility_name"] == "Toronto General Hospital"
    assert result["results"][0]["basis"] == "predicted"
    assert result["closure_count"] == 0
    assert "lacked coordinates" in " ".join(result["notes"])

    empty = store.now(43.66, -79.39, radius_km=10, province="QC")
    assert empty["ok"] is True
    assert empty["count"] == 0 and empty["closure_count"] == 0
    assert empty["partial"] is False
    assert "No tracked ERs were found" in " ".join(empty["notes"])


def test_now_without_any_source_is_toolerror(tmp_path):
    store_mod = submodule("store")
    fetch, _ = _fake_fetcher(ahs_status=503)
    services = _services(tmp_path, cache_ttl_seconds=0)
    store = store_mod.ERWaitStore(services, fetcher=fetch)
    with pytest.raises(store_mod.ERWaitError) as excinfo:
        store.now(51.05, -114.10)
    assert excinfo.value.reason == "source_unavailable"


def test_closures_require_key_and_normalize(tmp_path):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    fetch, calls = _fake_fetcher()
    services = _services(tmp_path, cache_ttl_seconds=0)
    store = store_mod.ERWaitStore(services, fetcher=fetch)

    with pytest.raises(store_mod.ERWaitError) as excinfo:
        store.closures()
    assert excinfo.value.reason == "erstat_key_missing"
    assert calls == []

    tool_result = tools_mod.closures(services, tools_mod.ClosuresParams())
    assert isinstance(tool_result, ToolError)
    assert tool_result.details["reason"] == "erstat_key_missing"

    with_key = store_mod.ERWaitStore(
        _services(tmp_path, erstat_api_key=KEY, cache_ttl_seconds=0), fetcher=fetch
    )
    result = with_key.closures()
    assert result["total"] == 3 and result["count"] == 3
    assert [row["province"] for row in result["results"]] == ["AB", "NS", "ON"]
    assert all(set(row) == CLOSURE_KEYS for row in result["results"])
    assert result["attribution"].startswith("Data from ERstat")
    assert "third-party" in " ".join(result["disclaimers"]).lower()
    assert KEY not in json.dumps(result)

    ns = with_key.closures(province="Nova Scotia", limit=1)
    assert ns["province"] == "NS"
    assert ns["count"] == 1 and ns["total"] == 1
    assert ns["results"][0]["facility_name"] == "Roseway Hospital"
    last_url, last_headers = calls[-1]
    assert "province=NS" in last_url
    assert last_headers["X-API-Key"] == KEY
    assert KEY not in last_url

    limited = with_key.closures(limit=2)
    assert limited["limit"] == 2 and limited["count"] == 2 and limited["total"] == 3
    assert with_key.closures(limit=500)["limit"] == 50

    with pytest.raises(store_mod.ERWaitError) as excinfo:
        with_key.closures(province="ZZ")
    assert excinfo.value.reason == "invalid_province"


@pytest.mark.parametrize(
    ("code", "reason"),
    [(401, "erstat_key_invalid"), (403, "erstat_key_insufficient"), (429, "rate_limited")],
)
def test_erstat_http_errors_are_mapped(tmp_path, code, reason):
    store_mod = submodule("store")
    fetch, _ = _fake_fetcher(closures_status=code)
    services = _services(tmp_path, erstat_api_key=KEY, cache_ttl_seconds=0)
    store = store_mod.ERWaitStore(services, fetcher=fetch)
    with pytest.raises(store_mod.ERWaitError) as excinfo:
        store.closures()
    assert excinfo.value.reason == reason
    assert KEY not in str(excinfo.value)


def test_erstat_bad_payloads_are_rejected(tmp_path):
    store_mod = submodule("store")
    fetch, _ = _fake_fetcher(closures_payload={"closures": "nope"})
    services = _services(tmp_path, erstat_api_key=KEY, cache_ttl_seconds=0)
    store = store_mod.ERWaitStore(services, fetcher=fetch)
    with pytest.raises(store_mod.ERWaitError) as excinfo:
        store.closures()
    assert excinfo.value.reason == "bad_upstream_response"


def test_urlopen_transport_sends_headers_timeout_and_handles_gzip(tmp_path, monkeypatch):
    store_mod = submodule("store")
    captured = []

    def fake_urlopen(request, timeout=None):
        captured.append((request, timeout))
        assert request.get_method() == "GET"
        return _FakeResponse(raw=gzip.compress(json.dumps(_fixture("ahs_waittimes.json")).encode()))

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    services = _services(tmp_path, request_timeout_seconds=11, cache_ttl_seconds=0)
    result = store_mod.ERWaitStore(services).hospitals(province="AB")
    assert result["count"] == 7
    request, timeout = captured[0]
    assert request.full_url == store_mod.AHS_URL
    assert request.get_header("User-agent") == USER_AGENT
    assert request.get_header("X-api-key") is None
    assert timeout == 11.0


def test_urlopen_erstat_key_header_and_error_mapping(tmp_path, monkeypatch):
    store_mod = submodule("store")
    captured = []

    def fake_urlopen(request, timeout=None):
        captured.append((request, timeout))
        if "closures" in request.full_url:
            return _FakeResponse(_fixture("erstat_closures.json"))
        raise _http_error(request.full_url, 403)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    services = _services(
        tmp_path, erstat_api_key=KEY, request_timeout_seconds=9, cache_ttl_seconds=0
    )
    store = store_mod.ERWaitStore(services)
    result = store.closures()
    assert result["count"] == 3
    request, timeout = captured[0]
    assert request.get_header("X-api-key") == KEY
    assert KEY not in request.full_url
    assert timeout == 9.0

    with pytest.raises(store_mod.ERWaitError) as excinfo:
        store.erstat_waits()
    assert excinfo.value.reason == "erstat_key_insufficient"


def test_urlopen_network_bad_json_and_large_body(tmp_path, monkeypatch):
    store_mod = submodule("store")
    services = _services(tmp_path, cache_ttl_seconds=0)
    store = store_mod.ERWaitStore(services)

    def offline(request, timeout=None):
        raise urllib.error.URLError("no route")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", offline)
    with pytest.raises(store_mod.ERWaitError) as excinfo:
        store.ahs_hospitals()
    assert excinfo.value.reason == "network"

    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(raw=b"not json"),
    )
    with pytest.raises(store_mod.ERWaitError) as excinfo:
        store.ahs_hospitals()
    assert excinfo.value.reason == "bad_upstream_response"

    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(
            raw=b"x" * (store_mod.MAX_BODY_BYTES + 1)
        ),
    )
    with pytest.raises(store_mod.ERWaitError) as excinfo:
        store.ahs_hospitals()
    assert excinfo.value.reason == "too_large"

    with pytest.raises(store_mod.ERWaitError) as excinfo:
        store_mod._decode_json(gzip.compress(b"ok")[:1])
    assert excinfo.value.reason == "bad_upstream_response"


def test_cache_reduces_repeated_fetches_and_zero_disables(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fake_fetcher()
    now = [1000.0]
    services = _services(tmp_path, cache_ttl_seconds=60)
    store = store_mod.ERWaitStore(services, fetcher=fetch, clock=lambda: now[0])

    store.hospitals(province="AB")
    store.hospitals(province="AB")
    assert len(calls) == 1

    now[0] = 1061.0
    store.hospitals(province="AB")
    assert len(calls) == 2

    store_mod.clear_cache()
    no_cache = store_mod.ERWaitStore(
        _services(tmp_path, cache_ttl_seconds=0), fetcher=fetch, clock=lambda: now[0]
    )
    no_cache.hospitals(province="AB")
    no_cache.hospitals(province="AB")
    assert len(calls) == 4


def test_cache_is_key_scoped_for_erstat(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fake_fetcher()
    now = [1000.0]
    services = _services(tmp_path, erstat_api_key=KEY, cache_ttl_seconds=60)
    store = store_mod.ERWaitStore(services, fetcher=fetch, clock=lambda: now[0])
    store.closures()
    store.closures()
    erstat_calls = [url for url, _ in calls if "closures" in url]
    assert len(erstat_calls) == 1
    # A different key must not reuse the cached response.
    other = store_mod.ERWaitStore(
        _services(tmp_path, erstat_api_key="esk_other", cache_ttl_seconds=60),
        fetcher=fetch,
        clock=lambda: now[0],
    )
    other.closures()
    erstat_calls = [url for url, _ in calls if "closures" in url]
    assert len(erstat_calls) == 2


def test_tool_handlers_return_toolerror_never_raise(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    services = _services(tmp_path, cache_ttl_seconds=0)

    monkeypatch.setattr(
        store_mod.ERWaitStore,
        "hospitals",
        lambda self, *args, **kwargs: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    result = tools_mod.hospitals(services, tools_mod.HospitalsParams(province="AB"))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "error"

    result = tools_mod.now(services, tools_mod.NowParams(lat=999, lon=0))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "invalid_location"

    result = tools_mod.status(services)
    assert result is not None


def test_cli_offline_surface(tmp_path, monkeypatch):
    store_mod = submodule("store")
    captured = []

    def fake_fetcher(url, headers):
        captured.append((url, headers))
        return None

    def fake_urlopen(request, timeout=None):
        url = request.full_url
        if "albertahealthservices.ca" in url:
            return _FakeResponse(_fixture("ahs_waittimes.json"))
        if "/api/v1/waits" in url:
            query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
            payload = json.loads(json.dumps(_fixture("erstat_waits.json")))
            province = (query.get("province") or [None])[0]
            if province:
                payload["hospitals"] = [
                    row for row in payload["hospitals"] if row["province"] == province
                ]
            return _FakeResponse(payload)
        if "/api/v1/closures" in url:
            query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
            payload = json.loads(json.dumps(_fixture("erstat_closures.json")))
            province = (query.get("province") or [None])[0]
            if province:
                payload["closures"] = [
                    row for row in payload["closures"] if row["province"] == province
                ]
            return _FakeResponse(payload)
        raise AssertionError(url)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)

    host = _host(tmp_path, erstat_api_key=KEY, cache_ttl_seconds=0)
    with host:
        root = host.run_command("er")
        assert root.status == 0 and "eva er hospitals" in root.text

        status_text = host.run_command("er status")
        assert status_text.status == 0
        assert "AHS" in status_text.text and "ERstat" in status_text.text
        assert "911" in status_text.text

        status_json = host.run_command("er status", ["--json"])
        assert status_json.status == 0
        payload = json.loads(status_json.text)
        assert payload["sources"]["erstat"]["key_configured"] is True
        assert payload["timeout_seconds"] == 15.0
        assert KEY not in status_json.text

        hospitals_json = host.run_command(
            "er hospitals", ["--province", "AB", "--json"]
        )
        assert hospitals_json.status == 0
        payload = json.loads(hospitals_json.text)
        assert payload["count"] == 7
        assert payload["partial"] is False
        assert KEY not in hospitals_json.text

        hospitals_text = host.run_command(
            "er hospitals", ["--province", "AB", "--limit", "2"]
        )
        assert hospitals_text.status == 0
        assert "ER hospitals: 2 of 7" in hospitals_text.text
        assert "911" in hospitals_text.text

        now_json = host.run_command(
            "er now",
            ["--lat", "51.05", "--lon", "-114.10", "--radius", "20", "--json"],
        )
        assert now_json.status == 0
        payload = json.loads(now_json.text)
        assert payload["count"] == 2
        assert payload["closure_count"] == 1

        now_text = host.run_command(
            "er now", ["--lat", "51.05", "--lon", "-114.10", "--radius", "20"]
        )
        assert now_text.status == 0
        assert "Open ERs near" in now_text.text
        assert "Closures / disruptions:" in now_text.text

        missing_location = host.run_command("er now")
        assert missing_location.status == 1
        assert missing_location.text.startswith("✗")
        assert "lat and lon" in missing_location.text

        closures_json = host.run_command(
            "er closures", ["--province", "NS", "--json"]
        )
        assert closures_json.status == 0
        payload = json.loads(closures_json.text)
        assert payload["count"] == 1
        assert payload["results"][0]["facility_name"] == "Roseway Hospital"
        assert KEY not in closures_json.text

        closures_text = host.run_command("er closures", ["--limit", "1"])
        assert closures_text.status == 0
        assert "ER closures/disruptions: 1 of 3" in closures_text.text

    # Without a key, non-Alberta requests fail cleanly with ✗ and exit 1.
    no_key_host = _host(tmp_path, cache_ttl_seconds=0)
    with no_key_host:
        failed = no_key_host.run_command(
            "er hospitals", ["--province", "ON"]
        )
        assert failed.status == 1
        assert failed.text.startswith("✗")
        assert "ERstat" in failed.text

        failed_closures = no_key_host.run_command("er closures")
        assert failed_closures.status == 1
        assert failed_closures.text.startswith("✗")

        partial = no_key_host.run_command(
            "er hospitals", ["--province", "AB", "--json"]
        )
        assert partial.status == 0
        assert json.loads(partial.text)["partial"] is True


def test_parameter_models_validate_types(tmp_path):
    tools_mod = submodule("tools")
    host = _host(tmp_path)
    with host:
        with pytest.raises(ArgumentError):
            host.call_tool("er_hospitals", {"limit": "not-an-int"})
        with pytest.raises(ArgumentError):
            host.call_tool("er_now", {"lat": "not-a-float", "lon": 0})
    params = tools_mod.HospitalsParams(
        province="AB", lat=51.05, lon=-114.10, radius_km=20, limit=5
    )
    assert params.lat == pytest.approx(51.05)
    assert params.lon == pytest.approx(-114.10)
    assert params.radius_km == pytest.approx(20.0)
    assert params.limit == 5
