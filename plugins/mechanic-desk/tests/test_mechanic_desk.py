"""Mechanic Desk: VIN, recalls, complaints, safety, fuel, diagnosis, transport and CLI (offline)."""
from __future__ import annotations

import io
import json
import urllib.error
import urllib.parse

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from mechanic_desk_test_support import ROOT, load_package, submodule

USER_AGENT = "Eva Mechanic Desk/0.1 (contact@example.invalid)"
FIXTURES = ROOT / "tests" / "fixtures"


def _fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _host(tmp_path, **settings):
    return TestHost(
        load_package().plugin,
        services=FakeServices(profile_home=tmp_path, settings=settings),
        plugin_id="mechanic-desk",
    )


def _bytes(value):
    if isinstance(value, (bytes, bytearray)):
        return bytes(value)
    if isinstance(value, str):
        return value.encode("utf-8")
    return json.dumps(value).encode("utf-8")


def _as_result(value, store_mod):
    if isinstance(value, store_mod.HttpResult):
        return value
    if isinstance(value, tuple) and len(value) == 3:
        status, headers, payload = value
        return store_mod.HttpResult(status, headers, _bytes(payload))
    return store_mod.HttpResult(200, {}, _bytes(value))


def _fetcher(routes):
    calls = []
    store_mod = submodule("store")
    ordered = sorted(routes.items(), key=lambda item: len(item[0]), reverse=True)

    def fetch(method, url, headers, data):
        calls.append(
            {"method": method, "url": url, "headers": dict(headers), "data": data}
        )
        for marker, value in ordered:
            if marker in url:
                if callable(value):
                    value = value(url)
                if isinstance(value, BaseException):
                    raise value
                return _as_result(value, store_mod)
        raise AssertionError(f"unexpected URL: {url}")

    return fetch, calls


def _store(tmp_path, routes=None, **settings):
    store_mod = submodule("store")
    fetcher, calls = _fetcher(routes or {})
    services = FakeServices(profile_home=tmp_path, settings=settings).to_services()
    return store_mod.MechanicStore(services, fetcher=fetcher), calls


def _no_network():
    calls = []

    def fetch(method, url, headers, data):
        calls.append(url)
        raise AssertionError(f"unexpected network call: {url}")

    return fetch, calls


def _patch_urlopen(monkeypatch, routes):
    store_mod = submodule("store")
    calls = []
    ordered = sorted(routes.items(), key=lambda item: len(item[0]), reverse=True)

    class _Response:
        def __init__(self, status, headers, body):
            self.status = status
            self.headers = headers or {}
            self._body = body

        def read(self, size=-1):
            if size is None or size < 0:
                return self._body
            return self._body[:size]

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def fake_urlopen(request, timeout=None):
        url = request.full_url if hasattr(request, "full_url") else str(request)
        headers = {}
        if hasattr(request, "header_items"):
            headers = {k.lower(): v for k, v in request.header_items()}
        method = request.get_method() if hasattr(request, "get_method") else "GET"
        calls.append({"method": method, "url": url, "headers": headers, "timeout": timeout})
        for marker, value in ordered:
            if marker in url:
                if callable(value):
                    value = value(url)
                if isinstance(value, BaseException):
                    raise value
                if isinstance(value, tuple) and len(value) == 3:
                    status, resp_headers, payload = value
                else:
                    status, resp_headers, payload = 200, {}, value
                return _Response(int(status), dict(resp_headers), _bytes(payload))
        raise AssertionError(f"unexpected URL: {url}")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    return calls


def _vin_payload(**overrides):
    item = {
        "Make": "HONDA",
        "Model": "Accord",
        "ModelYear": "2003",
        "Trim": "EX-V6",
        "BodyClass": "Coupe",
        "VehicleType": "PASSENGER CAR",
        "EngineCylinders": "6",
        "DisplacementL": "3.0",
        "EngineHP": "240",
        "EngineModel": "J30A4",
        "EngineConfiguration": "V-Shaped",
        "FuelTypePrimary": "Gasoline",
        "TransmissionStyle": "Automatic",
        "TransmissionSpeeds": "5",
        "DriveType": "",
        "PlantCountry": "UNITED STATES (USA)",
        "PlantCity": "MARYVILLE",
        "PlantState": "OHIO",
        "Manufacturer": "AMERICAN HONDA MOTOR CO., INC.",
        "GVWR": "Class 1C: 4,001 - 5,000 lb (1,814 - 2,268 kg)",
        "Series": "",
        "Doors": "2",
        "ErrorCode": "0",
        "ErrorText": "0 - VIN decoded clean. Check Digit (9th position) is correct",
    }
    item.update(overrides)
    return {"Count": 1, "Message": "Results returned successfully", "Results": [item]}


def _fuel_detail(vid, **overrides):
    item = {
        "id": str(vid),
        "year": "2020",
        "make": "Honda",
        "model": "Civic 4Dr",
        "baseModel": "Civic",
        "city08": "30",
        "highway08": "38",
        "comb08": "33",
        "fuelType1": "Regular Gasoline",
        "fuelType2": "",
        "fuelCost08": "1550",
        "trany": "Automatic (AV-S7)",
        "cylinders": "4",
        "displ": "1.5",
        "drive": "Front-Wheel Drive",
        "VClass": "Midsize Cars",
    }
    item.update(overrides)
    return item


# -- status / plugin registration ----------------------------------------------


def test_status_offline_documents_sources_limits_and_caveats(tmp_path):
    store_mod = submodule("store")
    fetcher, calls = _no_network()
    store = store_mod.MechanicStore(_services(tmp_path), fetcher=fetcher)
    result = store.status()
    assert calls == []
    assert result["ok"] is True
    assert result["plugin"] == "mechanic-desk"
    assert result["version"] == "0.1.0"
    assert result["keyless"] is True
    assert result["verified_date"] == "2027-01-02"
    sources = result["sources"]
    assert sources["vin"]["status"] == "live_verified"
    assert sources["recalls"]["us"]["status"] == "live_verified"
    assert sources["recalls"]["canada"]["status"] == "link_only"
    assert sources["recalls"]["canada"]["ckan_search_packages"] == 39
    assert "recallsByVin" in sources["recalls"]["us"]["verified_note"]
    assert "Missing Authentication Token" in sources["recalls"]["us"]["verified_note"]
    assert sources["complaints"]["status"] == "live_verified"
    assert sources["safety"]["status"] == "live_verified"
    assert sources["fuel"]["status"] == "live_verified"
    assert sources["obd"]["anetesa"]["attribution"] == store_mod.OBD_ANETESA_ATTRIBUTION
    assert sources["obd"]["anetesa"]["license"] == "CC BY 4.0"
    assert sources["obd"]["wal33d"]["license"] == "MIT"
    assert sources["obd"]["curated_subset"]["codes"] == len(store_mod.CURATED_CODES)
    assert len(sources["symptoms"]["keys"]) == 11
    assert result["config"]["request_timeout_seconds"] == 20
    assert result["config"]["fuel_max_variants"] == 24
    assert result["limits"]["complaint_limit_max"] == 20
    caveats = " ".join(result["caveats"]).lower()
    assert "self-reported" in caveats
    assert "not rated" in caveats
    assert "11.75" in caveats or "link-only" in caveats
    assert any("recallsByVin" in note for note in result["notes"])


def test_settings_are_clamped(tmp_path):
    store, _ = _store(
        tmp_path, request_timeout_seconds=999, fuel_max_variants=0
    )
    result = store.status()
    assert result["config"]["request_timeout_seconds"] == 60
    assert result["config"]["fuel_max_variants"] == 1
    store2, _ = _store(tmp_path, request_timeout_seconds="bad", fuel_max_variants=999)
    result2 = store2.status()
    assert result2["config"]["request_timeout_seconds"] == 20
    assert result2["config"]["fuel_max_variants"] == 60


def test_plugin_declarations_and_manifest():
    package = load_package()
    decl = package.plugin.declarations()
    expected_tools = [
        "mechanic_complaints",
        "mechanic_diagnose",
        "mechanic_fuel",
        "mechanic_recalls",
        "mechanic_safety",
        "mechanic_status",
        "mechanic_vin",
    ]
    assert decl["provides_tools"] == expected_tools
    assert decl["provides_hooks"] == []
    assert decl["provides_middleware"] == []
    tools = {tool.name: tool for tool in package.plugin.tools}
    assert sorted(tools) == expected_tools
    for tool in tools.values():
        assert tool.toolset == "mechanic-desk"
        assert tool.summary
        assert tool.emoji
    ext_names = [getattr(ext, "name", "") for ext in package.plugin.extensions]
    for name in (
        "mechanic",
        "mechanic status",
        "mechanic vin",
        "mechanic recalls",
        "mechanic complaints",
        "mechanic safety",
        "mechanic fuel",
        "mechanic diagnose",
    ):
        assert name in ext_names
    manifest = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: mechanic-desk" in manifest
    assert "label: Mechanic Desk" in manifest
    assert "kind: standalone" in manifest
    assert "version: 0.1.0" in manifest
    assert "author: Akita Labs" in manifest
    assert "license: MIT" in manifest
    assert "manifest_version: 2" in manifest
    assert 'requires_hermes: ">=1.1.0"' in manifest
    assert "provides_hooks: []" in manifest
    assert "provides_middleware: []" in manifest
    for tool_name in expected_tools:
        assert f"  - {tool_name}" in manifest
    assert (ROOT / "README.md").is_file()


# -- VIN -----------------------------------------------------------------------


def test_vin_decode_sample_normalizes_fields(tmp_path):
    sample = _fixture("vin_sample.json")
    store, calls = _store(tmp_path, {"DecodeVinValuesExtended/1HGCM82633A004352": sample})
    result = store.vin("  1hgcm82633a004352  ")
    assert len(calls) == 1
    assert "DecodeVinValuesExtended/1HGCM82633A004352?format=json" in calls[0]["url"]
    assert calls[0]["headers"]["User-Agent"] == USER_AGENT
    assert result["ok"] is True
    assert result["vin"] == "1HGCM82633A004352"
    assert result["make"] == "HONDA"
    assert result["model"] == "Accord"
    assert result["model_year"] == 2003
    assert result["trim"] == "EX-V6"
    assert result["body_class"] == "Coupe"
    assert result["engine_cylinders"] == 6
    assert result["displacement_l"] == pytest.approx(2.999)
    assert result["engine_hp"] == 240
    assert result["fuel_type_primary"] == "Gasoline"
    assert result["transmission_style"] == "Automatic"
    assert result["drive_type"] is None
    assert result["plant_country"] == "UNITED STATES (USA)"
    assert result["manufacturer"] == "AMERICAN HONDA MOTOR CO., INC."
    assert result["gvwr"].startswith("Class 1C")
    assert result["missing_fields"] == ["drive_type"]
    assert result["warnings"] == []
    assert "no data" in result["note"]
    assert result["source"]["verified_date"] == "2027-01-02"
    assert result["retrieved_at"].endswith("Z")


def test_vin_warns_on_check_digit_and_reports_missing_fields(tmp_path):
    payload = _vin_payload(
        ErrorCode="1",
        ErrorText="1 - Check Digit (9th position) does not calculate properly",
        AdditionalErrorText="Some additional note",
    )
    store, _ = _store(tmp_path, {"DecodeVinValuesExtended/": payload})
    result = store.vin("1HGCM82633A004353")
    assert result["ok"] is True
    assert result["make"] == "HONDA"
    assert result["warnings"]
    assert any("Check Digit" in warning for warning in result["warnings"])
    assert any("additional note" in warning for warning in result["warnings"])
    assert "drive_type" in result["missing_fields"]

    empty = _vin_payload(
        Make="", Model="", ModelYear="", Trim="", BodyClass="", EngineCylinders="",
        DisplacementL="", EngineHP="", FuelTypePrimary="", TransmissionStyle="",
        DriveType="", PlantCountry="", Manufacturer="", GVWR="", ErrorCode="0",
        ErrorText="0 - VIN decoded clean",
    )
    store2, _ = _store(tmp_path, {"DecodeVinValuesExtended/": empty})
    result2 = store2.vin("1HGCM82633A004352")
    assert result2["ok"] is True
    assert result2["make"] is None
    assert result2["model_year"] is None
    assert any("did not decode make" in warning for warning in result2["warnings"])
    assert len(result2["missing_fields"]) >= 10


def test_vin_validation_errors_do_not_hit_network(tmp_path):
    store_mod = submodule("store")
    fetcher, calls = _no_network()
    store = store_mod.MechanicStore(_services(tmp_path), fetcher=fetcher)
    bad_values = ["", "   ", None, "12345", "1HGCM82633A00435", "1HGCM82633A0043521",
                  "1HGCM82633A0O4352", "1HGCM82633A0I4352", "1HGCM82633A0Q4352",
                  "1HGCM82633A0-4352"]
    for value in bad_values:
        with pytest.raises(store_mod.MechanicError) as excinfo:
            store.vin(value)
        assert excinfo.value.reason == "invalid_vin"
    assert calls == []
    with pytest.raises(store_mod.MechanicError) as excinfo:
        store.vin("1HGCM82633A0O4352")
    assert "I, O and Q" in str(excinfo.value)


def test_vin_tool_handler_returns_toolerror(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)
    result = tools.vin(services, tools.VinParams(vin="too-short"))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "invalid_vin"


def test_vin_upstream_empty_and_malformed(tmp_path):
    store_mod = submodule("store")
    store, _ = _store(tmp_path, {"DecodeVinValuesExtended/": {"Count": 0, "Results": []}})
    with pytest.raises(store_mod.MechanicError) as excinfo:
        store.vin("1HGCM82633A004352")
    assert excinfo.value.reason == "not_found"
    store2, _ = _store(tmp_path, {"DecodeVinValuesExtended/": []})
    with pytest.raises(store_mod.MechanicError) as excinfo:
        store2.vin("1HGCM82633A004352")
    assert excinfo.value.reason == "bad_upstream_response"
    store3, _ = _store(tmp_path, {"DecodeVinValuesExtended/": {"Results": ["nope"]}})
    with pytest.raises(store_mod.MechanicError) as excinfo:
        store3.vin("1HGCM82633A004352")
    assert excinfo.value.reason == "bad_upstream_response"


def test_vin_transport_errors_and_monkeypatched_urlopen(tmp_path, monkeypatch):
    store_mod = submodule("store")
    sample = _fixture("vin_sample.json")
    calls = _patch_urlopen(monkeypatch, {"DecodeVinValuesExtended/": sample})
    store = store_mod.MechanicStore(_services(tmp_path))
    result = store.vin("1HGCM82633A004352")
    assert result["make"] == "HONDA"
    assert calls[0]["headers"]["user-agent"] == USER_AGENT
    assert calls[0]["timeout"] == 20.0
    assert calls[0]["method"] == "GET"

    def raise_503(url):
        raise urllib.error.HTTPError(url, 503, "Service Unavailable", {}, io.BytesIO(b'{"message": "down"}'))

    _patch_urlopen(monkeypatch, {"DecodeVinValuesExtended/": raise_503})
    with pytest.raises(store_mod.MechanicError) as excinfo:
        store_mod.MechanicStore(_services(tmp_path)).vin("1HGCM82633A004352")
    assert excinfo.value.reason == "http"
    assert "503" in str(excinfo.value)

    def raise_429(url):
        raise urllib.error.HTTPError(url, 429, "Too Many Requests", {}, io.BytesIO(b'{"message": "slow down"}'))

    _patch_urlopen(monkeypatch, {"DecodeVinValuesExtended/": raise_429})
    with pytest.raises(store_mod.MechanicError) as excinfo:
        store_mod.MechanicStore(_services(tmp_path)).vin("1HGCM82633A004352")
    assert excinfo.value.reason == "rate_limited"

    _patch_urlopen(monkeypatch, {"DecodeVinValuesExtended/": urllib.error.URLError("offline")})
    with pytest.raises(store_mod.MechanicError) as excinfo:
        store_mod.MechanicStore(_services(tmp_path)).vin("1HGCM82633A004352")
    assert excinfo.value.reason == "network"


# -- recalls -------------------------------------------------------------------


def test_recalls_us_live_fixture_normalization(tmp_path):
    fixture = _fixture("recalls_civic_2020.json")
    store, calls = _store(tmp_path, {"recallsByVehicle": fixture})
    result = store.recalls("honda", "civic", 2020, "us")
    assert len(calls) == 1
    parsed = urllib.parse.urlparse(calls[0]["url"])
    query = urllib.parse.parse_qs(parsed.query)
    assert query["make"] == ["honda"]
    assert query["model"] == ["civic"]
    assert query["modelYear"] == ["2020"]
    assert "year" not in query
    assert result["ok"] is True
    assert result["status"] == "ok"
    assert result["complete"] is True
    assert result["count"] == 5
    assert result["us"]["status"] == "ok"
    assert result["us"]["count"] == 5
    assert result["canada"]["status"] == "not_requested"
    assert result["warnings"] == []
    first = result["recalls"][0]
    assert first["country"] == "US"
    assert first["campaign_number"] == "21V215000"
    assert first["manufacturer"].startswith("Honda")
    assert first["component"].startswith("FUEL SYSTEM")
    assert "low-pressure fuel pump" in first["summary"]
    assert first["report_received_date"] == "2021-03-25"
    assert first["park_it"] is False
    assert first["park_outside"] is False
    assert first["over_the_air_update"] is False
    assert first["make"] == "HONDA" and first["model"] == "CIVIC"
    assert first["model_year"] == 2020
    assert any("recallsByVin" in note for note in result["notes"])


def test_recalls_both_returns_us_plus_canada_link_only(tmp_path):
    fixture = _fixture("recalls_civic_2020.json")
    store, calls = _store(tmp_path, {"recallsByVehicle": fixture})
    result = store.recalls("honda", "civic", 2020)
    assert len(calls) == 1
    assert result["country"] == "both"
    assert result["status"] == "partial"
    assert result["complete"] is False
    assert result["count"] == 5
    assert result["us"]["count"] == 5
    canada = result["canada"]
    assert canada["status"] == "link_only"
    assert canada["complete"] is False
    assert canada["count"] is None
    assert canada["recalls"] == []
    assert any("recalls-rappels.canada.ca" in link for link in canada["links"])
    assert any("open.canada.ca" in link for link in canada["links"])
    assert "39 packages" in canada["note"] or "package_search" in canada["note"]
    assert result["warnings"] and "link-only" in result["warnings"][0]


def test_recalls_canada_only_is_link_only_without_network(tmp_path):
    store_mod = submodule("store")
    fetcher, calls = _no_network()
    store = store_mod.MechanicStore(_services(tmp_path), fetcher=fetcher)
    result = store.recalls("honda", "civic", 2020, "canada")
    assert calls == []
    assert result["ok"] is True
    assert result["status"] == "link_only"
    assert result["complete"] is False
    assert result["count"] == 0
    assert result["recalls"] == []
    assert result["us"]["status"] == "not_requested"
    assert result["canada"]["status"] == "link_only"
    assert any("recalls-rappels.canada.ca" in link for link in result["links"])
    assert any("Canadian recall records were not fetched" in w for w in result["warnings"])


def test_recalls_empty_and_errors(tmp_path):
    store_mod = submodule("store")
    store, _ = _store(tmp_path, {"recallsByVehicle": {"Count": 0, "Message": "ok", "results": []}})
    result = store.recalls("honda", "civic", 2020, "us")
    assert result["status"] == "ok" and result["count"] == 0 and result["recalls"] == []

    bad_calls = [
        ("", "civic", 2020, "us", "invalid_make"),
        ("honda", " ", 2020, "us", "invalid_model"),
        ("honda", "civic", 1800, "us", "invalid_year"),
        ("honda", "civic", "nineteen", "us", "invalid_year"),
        ("honda", "civic", 2020, "mexico", "invalid_country"),
    ]
    for make, model, year, country, reason in bad_calls:
        with pytest.raises(store_mod.MechanicError) as excinfo:
            store.recalls(make, model, year, country)
        assert excinfo.value.reason == reason

    store400, _ = _store(
        tmp_path,
        {"recallsByVehicle": (400, {}, {"message": "Bad Request"})},
    )
    with pytest.raises(store_mod.MechanicError) as excinfo:
        store400.recalls("honda", "nope", 2020, "us")
    assert excinfo.value.reason == "bad_request"
    assert "check make/model/year" in str(excinfo.value)


def test_recalls_tool_handler_returns_toolerror_for_bad_country(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)
    result = tools.recalls(
        services, tools.RecallsParams(make="honda", model="civic", year=2020, country="mexico")
    )
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "invalid_country"


def test_no_recalls_by_vin_url_is_used():
    source = (ROOT / "store.py").read_text(encoding="utf-8")
    assert "recallsByVin?" not in source
    assert "api.nhtsa.gov/recalls/recallsByVin" not in source
    assert "recallsByVin" in source  # documented in notes/status


# -- complaints ----------------------------------------------------------------


def test_complaints_normalization_component_counts_and_recent_limit(tmp_path):
    fixture = _fixture("complaints_civic_2020.json")
    store, calls = _store(tmp_path, {"complaintsByVehicle": fixture})
    result = store.complaints("honda", "civic", 2020, limit=3)
    assert len(calls) == 1
    query = urllib.parse.parse_qs(urllib.parse.urlparse(calls[0]["url"]).query)
    assert query["modelYear"] == ["2020"]
    assert result["ok"] is True
    assert result["total_reported"] == 5
    assert result["matched"] == 5
    assert result["count"] == 3
    assert result["limit"] == 3
    assert result["limit_capped"] is False
    assert [c["odi_number"] for c in result["complaints"]] == [11787627, 11780002, 11780003]
    first = result["complaints"][0]
    assert first["date_of_incident"] == "2026-12-22"
    assert first["date_complaint_filed"] == "2026-12-23"
    assert first["components"] == ["UNKNOWN OR OTHER"]
    assert first["crash"] is False and first["fire"] is True
    assert first["injuries"] == 0 and first["deaths"] == 0
    assert len(first["summary_short"]) <= 300
    assert first["summary_short"].endswith("…")
    second = result["complaints"][1]
    assert second["crash"] is True and second["fire"] is False
    assert second["injuries"] == 1
    assert second["components"] == ["POWER TRAIN", "ENGINE", "FUEL/PROPULSION SYSTEM"]
    counts = result["component_counts"]
    assert counts["ENGINE"] == 3
    assert counts["UNKNOWN OR OTHER"] == 1
    assert counts["POWER TRAIN"] == 1
    assert counts["FUEL/PROPULSION SYSTEM"] == 1
    assert counts["FUEL SYSTEM, GASOLINE"] == 1
    assert counts["SERVICE BRAKES, HYDRAULIC"] == 1
    assert "GASOLINE" not in counts
    assert "HYDRAULIC" not in counts
    assert result["summary"] == {
        "crash_complaints": 1,
        "fire_complaints": 1,
        "injuries": 1,
        "deaths": 1,
    }
    assert "owner-reported" in result["note"]
    assert result["warnings"] == []


def test_complaints_limit_cap_empty_and_validation(tmp_path):
    store_mod = submodule("store")
    fixture = _fixture("complaints_civic_2020.json")
    store, _ = _store(tmp_path, {"complaintsByVehicle": fixture})
    capped = store.complaints("honda", "civic", 2020, limit=99)
    assert capped["limit"] == 20
    assert capped["limit_capped"] is True
    assert capped["count"] == 5
    assert any("capped at 20" in w for w in capped["warnings"])

    empty_store, _ = _store(tmp_path, {"complaintsByVehicle": {"count": 0, "message": "ok", "results": []}})
    empty = empty_store.complaints("honda", "civic", 2020)
    assert empty["count"] == 0 and empty["matched"] == 0 and empty["total_reported"] == 0
    assert empty["complaints"] == [] and empty["component_counts"] == {}
    assert empty["summary"] == {
        "crash_complaints": 0,
        "fire_complaints": 0,
        "injuries": 0,
        "deaths": 0,
    }
    assert "no complaints" in empty["note"].lower()

    for value in (0, -2, "abc", True):
        with pytest.raises(store_mod.MechanicError) as excinfo:
            store.complaints("honda", "civic", 2020, limit=value)
        assert excinfo.value.reason == "invalid_limit"

    tools = submodule("tools")
    services = _services(tmp_path)
    res = tools.complaints(
        services, tools.ComplaintsParams(make="honda", model="civic", year=2020, limit=0)
    )
    assert isinstance(res, ToolError) and res.details["reason"] == "invalid_limit"


def test_complaints_errors_and_missing_dates(tmp_path):
    store_mod = submodule("store")
    payload = {
        "count": 1,
        "results": [
            {
                "odiNumber": 1,
                "crash": "false",
                "fire": 0,
                "numberOfInjuries": 0,
                "numberOfDeaths": 0,
                "dateOfIncident": "",
                "dateComplaintFiled": "12/01/2020",
                "components": "",
                "summary": "",
                "manufacturer": "Honda",
            }
        ],
    }
    store, _ = _store(tmp_path, {"complaintsByVehicle": payload})
    result = store.complaints("honda", "civic", 2020)
    assert result["complaints"][0]["date_of_incident"] is None
    assert result["complaints"][0]["components"] == []
    assert result["complaints"][0]["summary_short"] is None
    assert result["complaints"][0]["crash"] is False

    store400, _ = _store(tmp_path, {"complaintsByVehicle": (400, {}, {"message": "Bad Request"})})
    with pytest.raises(store_mod.MechanicError) as excinfo:
        store400.complaints("honda", "nope", 2020)
    assert excinfo.value.reason == "bad_request"

    store_bad, _ = _store(tmp_path, {"complaintsByVehicle": {"results": "no"}})
    with pytest.raises(store_mod.MechanicError) as excinfo:
        store_bad.complaints("honda", "civic", 2020)
    assert excinfo.value.reason == "bad_upstream_response"


# -- safety ratings ------------------------------------------------------------


def test_safety_two_variants_from_live_fixtures(tmp_path):
    routes = {
        "SafetyRatings/modelyear/2020/make/honda/model/civic": _fixture("safety_list_civic_2020.json"),
        "SafetyRatings/VehicleId/14819": _fixture("safety_detail_14819.json"),
        "SafetyRatings/VehicleId/14483": _fixture("safety_detail_14483.json"),
    }
    store, calls = _store(tmp_path, routes)
    result = store.safety("honda", "civic", 2020)
    assert len(calls) == 3
    assert result["ok"] is True
    assert result["count"] == 2
    assert result["total_found"] == 2
    assert result["truncated"] is False
    variants = result["variants"]
    assert [v["vehicle_id"] for v in variants] == [14819, 14483]
    assert variants[0]["description"] == "2020 Honda CIVIC 2 DR FWD"
    assert variants[0]["overall"] == 5
    assert variants[0]["front_crash_overall"] == 4
    assert variants[0]["front_crash_driver"] == 5
    assert variants[0]["front_crash_passenger"] == 4
    assert variants[0]["side_crash_overall"] == 5
    assert variants[0]["side_crash_driver"] == 5
    assert variants[0]["side_crash_passenger"] == 4
    assert variants[0]["side_pole"] == 5
    assert variants[0]["rollover"] == 5
    assert variants[0]["rollover_possibility"] == pytest.approx(0.093)
    assert variants[0]["dynamic_tip_result"] == "No Tip"
    assert variants[0]["esc"] == "Standard"
    assert variants[0]["forward_collision_warning"] == "Standard"
    assert variants[0]["lane_departure_warning"] == "Standard"
    assert variants[0]["complaints_count"] == 245
    assert variants[0]["recalls_count"] == 5
    assert variants[0]["investigation_count"] == 0
    assert variants[0]["detail_available"] is True
    assert variants[0]["not_rated_fields"] == []
    assert variants[1]["overall"] == 5
    assert variants[1]["front_crash_overall"] == 5
    assert variants[1]["side_crash_overall"] == 5
    assert variants[1]["rollover"] == 5
    assert "not a zero-star" in result["note"].lower()


def test_safety_not_rated_and_partial_detail_failure(tmp_path):
    list_payload = {
        "Count": 2,
        "Message": "ok",
        "Results": [
            {"VehicleId": 1, "VehicleDescription": "Test AWD"},
            {"VehicleId": 2, "VehicleDescription": "Test FWD"},
        ],
    }
    detail_one = {
        "Count": 1,
        "Results": [
            {
                "VehicleId": 1,
                "VehicleDescription": "Test AWD",
                "OverallRating": "Not Rated",
                "OverallFrontCrashRating": "4",
                "FrontCrashDriversideRating": "4",
                "FrontCrashPassengersideRating": "4",
                "OverallSideCrashRating": "4",
                "SideCrashDriversideRating": "4",
                "SideCrashPassengersideRating": "4",
                "SidePoleCrashRating": "",
                "RolloverRating": "Not Rated",
                "RolloverPossibility": 0.11,
                "NHTSAElectronicStabilityControl": "Standard",
                "ComplaintsCount": 1,
                "RecallsCount": 0,
                "InvestigationCount": 0,
                "ModelYear": 2020,
                "Make": "TEST",
                "Model": "CAR",
            }
        ],
    }
    routes = {
        "SafetyRatings/modelyear/2020/make/test/model/car": list_payload,
        "SafetyRatings/VehicleId/1": detail_one,
        "SafetyRatings/VehicleId/2": (404, {}, {"message": "not found"}),
    }
    store, _ = _store(tmp_path, routes)
    result = store.safety("test", "car", 2020)
    assert result["count"] == 2
    first, second = result["variants"]
    assert first["overall"] is None
    assert first["rollover"] is None
    assert first["side_pole"] is None
    assert first["front_crash_overall"] == 4
    assert set(first["not_rated_fields"]) == {"overall", "side_pole", "rollover"}
    assert any("did not publish" in note for note in first["notes"])
    assert second["detail_available"] is False
    assert second["overall"] is None
    assert any("could not be loaded" in note for note in second["notes"])
    assert any("not a zero-star" in note for note in second["notes"])


def test_safety_empty_quoting_and_errors(tmp_path):
    store_mod = submodule("store")
    store, calls = _store(
        tmp_path, {"SafetyRatings/modelyear/2020/make/test/model/": {"Count": 0, "Results": []}}
    )
    result = store.safety("test", "C Class", 2020)
    assert result["ok"] is True and result["count"] == 0 and result["variants"] == []
    assert "no variants" in result["note"]
    assert "model/C%20Class" in calls[0]["url"]

    for make, model, year, reason in [
        ("", "civic", 2020, "invalid_make"),
        ("honda", "", 2020, "invalid_model"),
        ("honda", "civic", 1700, "invalid_year"),
    ]:
        with pytest.raises(store_mod.MechanicError) as excinfo:
            store.safety(make, model, year)
        assert excinfo.value.reason == reason

    bad_store, _ = _store(tmp_path, {"SafetyRatings/modelyear/": []})
    with pytest.raises(store_mod.MechanicError) as excinfo:
        bad_store.safety("honda", "civic", 2020)
    assert excinfo.value.reason == "bad_upstream_response"


# -- fuel economy --------------------------------------------------------------


def test_fuel_civic_4dr_fixture_options_and_detail(tmp_path):
    fixture_detail = _fixture("fuel_vehicle_42149.json")
    routes = {
        "/vehicle/menu/model": _fixture("fuel_model_2020_honda.json"),
        "/vehicle/menu/options": _fixture("fuel_options_civic4dr.json"),
        "/vehicle/42149": fixture_detail,
        "/vehicle/": lambda url: _fuel_detail(url.rsplit("/", 1)[1].split("?")[0]),
    }
    store, calls = _store(tmp_path, routes)
    result = store.fuel(2020, "Honda", "civic 4dr")
    assert result["ok"] is True
    assert result["query"] == {"year": 2020, "make": "Honda", "model": "civic 4dr"}
    assert result["matched_models"] == ["Civic 4Dr"]
    assert result["option_count"] == 6
    assert result["count"] == 6
    assert result["limit"] == 24
    assert result["truncated"] is False
    assert result["failed_details"] == 0
    first = result["variants"][0]
    assert first["vehicle_id"] == 42149
    assert first["menu_model"] == "Civic 4Dr"
    assert first["year"] == 2020
    assert first["make"] == "Honda"
    assert first["model"] == "Civic 4Dr"
    assert first["base_model"] == "Civic"
    assert first["city_mpg"] == 30
    assert first["highway_mpg"] == 38
    assert first["combined_mpg"] == 33
    assert first["mpg_unit"] == "MPG"
    assert first["fuel_type"] == "Regular Gasoline"
    assert first["annual_fuel_cost_usd"] == 1550
    assert first["transmission"] == "Automatic (AV-S7)"
    assert first["cylinders"] == 4
    assert first["displacement_l"] == pytest.approx(1.5)
    assert first["drive"] == "Front-Wheel Drive"
    assert first["vehicle_class"] == "Midsize Cars"
    assert any("model=Civic+4Dr" in call["url"] for call in calls)
    assert all(call["headers"]["User-Agent"] == USER_AGENT for call in calls)


def test_fuel_multiple_models_single_option_object_and_cap(tmp_path):
    routes = {
        "/vehicle/menu/model": _fixture("fuel_model_2020_honda.json"),
        "model=Civic+4Dr": _fixture("fuel_options_civic4dr.json"),
        "model=Civic+2Dr": _fixture("fuel_options_civic2dr.json"),
        "model=Civic+5Dr": {"menuItem": {"text": "Auto (CVT)", "value": "55555"}},
        "/vehicle/": lambda url: _fuel_detail(
            url.rsplit("/", 1)[1].split("?")[0],
            model="Civic 5Dr" if "55555" in url else "Civic 4Dr",
        ),
    }
    store, calls = _store(tmp_path, routes)
    result = store.fuel(2020, "Honda", "civic")
    assert result["matched_models"] == ["Civic 2Dr", "Civic 4Dr", "Civic 5Dr"]
    assert result["option_count"] == 13
    assert result["count"] == 13
    ids = [v["vehicle_id"] for v in result["variants"]]
    assert 55555 in ids and 42149 in ids
    assert len(ids) == len(set(ids))
    assert result["truncated"] is False

    capped_store, _ = _store(tmp_path, routes, fuel_max_variants=2)
    capped = capped_store.fuel(2020, "Honda", "civic")
    assert capped["count"] == 2
    assert capped["limit"] == 2
    assert capped["truncated"] is True
    assert capped["option_count"] == 13
    assert any("Only the first 2" in warning for warning in capped["warnings"])


def test_fuel_make_resolution_and_error_paths(tmp_path):
    store_mod = submodule("store")
    def model_menu(url):
        return None if "make=honda" in url else _fixture("fuel_model_2020_honda.json")

    routes = {
        "/vehicle/menu/model": model_menu,
        "/vehicle/menu/make": _fixture("fuel_make_2020.json"),
        "/vehicle/menu/options": {"menuItem": [{"text": "Auto", "value": "42149"}]},
        "/vehicle/42149": _fixture("fuel_vehicle_42149.json"),
    }
    store, calls = _store(tmp_path, routes)
    result = store.fuel(2020, "honda", "Civic 4Dr")
    assert result["query"]["make"] == "Honda"
    assert result["count"] == 1
    assert any("Resolved make" in warning for warning in result["warnings"])
    assert any("make=Honda" in call["url"] for call in calls)

    unknown_make_store, _ = _store(
        tmp_path, {"/vehicle/menu/model": None, "/vehicle/menu/make": _fixture("fuel_make_2020.json")}
    )
    with pytest.raises(store_mod.MechanicError) as excinfo:
        unknown_make_store.fuel(2020, "Nope", "Civic")
    assert excinfo.value.reason == "make_not_found"

    no_year_store, _ = _store(tmp_path, {"/vehicle/menu/model": None, "/vehicle/menu/make": None})
    with pytest.raises(store_mod.MechanicError) as excinfo:
        no_year_store.fuel(2028, "Honda", "Civic")
    assert excinfo.value.reason == "year_not_found"
    assert "1984-2027" in str(excinfo.value)

    model_store, _ = _store(tmp_path, {"/vehicle/menu/model": _fixture("fuel_model_2020_honda.json")})
    with pytest.raises(store_mod.MechanicError) as excinfo:
        model_store.fuel(2020, "Honda", "Nonexistent")
    assert excinfo.value.reason == "model_not_found"
    assert "Civic" in str(excinfo.value)

    for year, reason in [(1983, "invalid_year"), (2036, "invalid_year"), ("bad", "invalid_year")]:
        with pytest.raises(store_mod.MechanicError) as excinfo:
            model_store.fuel(year, "Honda", "Civic")
        assert excinfo.value.reason == reason


def test_fuel_no_options_all_detail_failures_and_network(tmp_path):
    store_mod = submodule("store")
    base = {"/vehicle/menu/model": _fixture("fuel_model_2020_honda.json")}
    no_opts, _ = _store(tmp_path, {**base, "/vehicle/menu/options": None})
    with pytest.raises(store_mod.MechanicError) as excinfo:
        no_opts.fuel(2020, "Honda", "Civic 4Dr")
    assert excinfo.value.reason == "no_data"

    failing, _ = _store(
        tmp_path,
        {
            **base,
            "/vehicle/menu/options": {"menuItem": [{"text": "Auto", "value": "1"}]},
            "/vehicle/1": (404, {}, {"message": "not found"}),
        },
    )
    with pytest.raises(store_mod.MechanicError) as excinfo:
        failing.fuel(2020, "Honda", "Civic 4Dr")
    assert excinfo.value.reason == "no_data"

    network_store, _ = _store(
        tmp_path,
        {
            **base,
            "/vehicle/menu/options": {"menuItem": [{"text": "Auto", "value": "1"}]},
            "/vehicle/1": OSError("offline"),
        },
    )
    with pytest.raises(store_mod.MechanicError) as excinfo:
        network_store.fuel(2020, "Honda", "Civic 4Dr")
    assert excinfo.value.reason == "network"


def test_fuel_ev_mpge_and_missing_optional_values(tmp_path):
    routes = {
        "/vehicle/menu/model": _fixture("fuel_model_2020_honda.json"),
        "/vehicle/menu/options": {"menuItem": [{"text": "Auto (A1)", "value": "42274"}]},
        "/vehicle/42274": _fuel_detail(
            "42274",
            model="Model 3 Long Range",
            make="Tesla",
            city08="136",
            highway08="123",
            comb08="130",
            fuelType1="Electricity",
            fuelCost08="600",
            cylinders="",
            displ="",
            trany="Automatic (A1)",
        ),
    }
    store, _ = _store(tmp_path, routes)
    result = store.fuel(2020, "Honda", "Civic 4Dr")
    variant = result["variants"][0]
    assert variant["mpg_unit"] == "MPGe"
    assert variant["city_mpg"] == 136
    assert variant["combined_mpg"] == 130
    assert variant["cylinders"] is None
    assert variant["displacement_l"] is None
    assert variant["annual_fuel_cost_usd"] == 600

    zero_routes = {
        "/vehicle/menu/model": _fixture("fuel_model_2020_honda.json"),
        "/vehicle/menu/options": {"menuItem": [{"text": "Auto", "value": "1"}]},
        "/vehicle/1": _fuel_detail("1", comb08="0", fuelCost08="0", city08="", highway08=""),
    }
    zero_store, _ = _store(tmp_path, zero_routes)
    zero = zero_store.fuel(2020, "Honda", "Civic 4Dr")["variants"][0]
    assert zero["city_mpg"] is None
    assert zero["highway_mpg"] is None
    assert zero["combined_mpg"] is None
    assert zero["annual_fuel_cost_usd"] is None


def test_fuel_tool_and_monkeypatched_urlopen(tmp_path, monkeypatch):
    store_mod = submodule("store")
    routes = {
        "/vehicle/menu/model": _fixture("fuel_model_2020_honda.json"),
        "/vehicle/menu/options": {"menuItem": [{"text": "Auto", "value": "42149"}]},
        "/vehicle/42149": _fixture("fuel_vehicle_42149.json"),
    }
    calls = _patch_urlopen(monkeypatch, routes)
    result = store_mod.MechanicStore(_services(tmp_path, fuel_max_variants=24)).fuel(
        2020, "Honda", "Civic 4Dr"
    )
    assert result["count"] == 1
    assert len(calls) == 3
    assert all(call["timeout"] == 20.0 for call in calls)
    assert all(call["headers"]["user-agent"] == USER_AGENT for call in calls)

    tools = submodule("tools")
    services = _services(tmp_path)
    bad = tools.fuel(services, tools.FuelParams(year=1900, make="Honda", model="Civic"))
    assert isinstance(bad, ToolError)
    assert bad.details["reason"] == "invalid_year"


# -- diagnose: codes -----------------------------------------------------------


def test_diagnose_curated_p0301_is_offline_and_complete(tmp_path):
    store_mod = submodule("store")
    fetcher, calls = _no_network()
    store = store_mod.MechanicStore(_services(tmp_path), fetcher=fetcher)
    result = store.diagnose(code="p0301")
    assert calls == []
    assert result["ok"] is True
    assert result["mode"] == "code"
    assert result["code"] == "P0301"
    assert result["found"] is True
    assert "Cylinder 1 misfire" in result["meaning"]
    assert result["system"] == "ignition and misfire"
    assert result["severity"] == "high"
    assert result["urgency"] == "soon"
    assert result["likely_causes"] and result["checks"]
    assert result["code_scope"] == "generic/standardized"
    assert any("anetesa/obd2-fault-codes" in link for link in result["links"])
    assert any("Wal33D/dtc-database" in link for link in result["links"])
    assert result["coverage"]["limited"] is True
    assert result["caveats"] and "not a diagnosis" in result["disclaimer"]
    assert result["warnings"] == []


def test_diagnose_curated_subset_shapes(tmp_path):
    store_mod = submodule("store")
    assert len(store_mod.CURATED_CODES) >= 30
    store, _ = _store(tmp_path)
    cases = {
        "P0420": "ok to drive",
        "P0171": "soon",
        "P0430": "ok to drive",
        "P0174": "soon",
        "P0306": "soon",
        "P0562": "soon",
        "U0100": "soon",
        "C0035": "soon",
        "P0455": "ok to drive",
        "P0299": "soon",
    }
    for code, urgency in cases.items():
        result = store.diagnose(code=code)
        assert result["code"] == code
        assert result["found"] is True
        assert isinstance(result["meaning"], str) and result["meaning"]
        assert isinstance(result["likely_causes"], list) and result["likely_causes"]
        assert isinstance(result["checks"], list) and result["checks"]
        assert result["urgency"] == urgency
        assert result["links"]


def test_diagnose_code_validation_and_missing_query(tmp_path):
    store_mod = submodule("store")
    fetcher, calls = _no_network()
    store = store_mod.MechanicStore(_services(tmp_path), fetcher=fetcher)
    for bad in ("P030", "X0301", "P4301", "P030G", "P03011", "P0301Z", "12345", "B9"):
        with pytest.raises(store_mod.MechanicError) as excinfo:
            store.diagnose(code=bad)
        assert excinfo.value.reason == "invalid_code"
    with pytest.raises(store_mod.MechanicError) as excinfo:
        store.diagnose()
    assert excinfo.value.reason == "missing_query"
    with pytest.raises(store_mod.MechanicError) as excinfo:
        store.diagnose(code="  ", symptom="  ")
    assert excinfo.value.reason == "missing_query"
    assert calls == []

    tools = submodule("tools")
    services = _services(tmp_path)
    res = tools.diagnose(services, tools.DiagnoseParams(code="P030"))
    assert isinstance(res, ToolError) and res.details["reason"] == "invalid_code"
    res2 = tools.diagnose(services, tools.DiagnoseParams())
    assert isinstance(res2, ToolError) and res2.details["reason"] == "missing_query"


def test_diagnose_anetesa_live_dataset_and_severity_mapping(tmp_path):
    store_mod = submodule("store")
    payload = [
        {
            "code": "P0010",
            "system": "fuel and air metering",
            "severity": "medium",
            "names": {"en": "Intake camshaft actuator, bank 1: circuit malfunction"},
            "url": "https://aielm.online/en/codes/P0010",
        },
        {
            "code": "P0217",
            "system": "emission controls",
            "severity": "high",
            "names": {"en": "Engine overheat condition"},
            "url": "https://aielm.online/en/codes/P0217",
        },
        {
            "code": "P0011",
            "system": "fuel and air metering",
            "severity": "low",
            "names": {"en": "Camshaft timing over-advanced"},
            "url": "https://aielm.online/en/codes/P0011",
        },
    ]
    store, calls = _store(tmp_path, {"obd2-fault-codes/main/data/codes.json": payload})
    result = store.diagnose(code="P0010")
    assert len(calls) == 1
    assert result["found"] is True
    assert result["meaning"] == "Intake camshaft actuator, bank 1: circuit malfunction"
    assert result["system"] == "fuel and air metering"
    assert result["severity"] == "medium"
    assert result["urgency"] == "soon"
    assert result["likely_causes"] and result["checks"]
    assert result["source"]["license"] == "CC BY 4.0"
    assert result["source"]["attribution"] == store_mod.OBD_ANETESA_ATTRIBUTION
    assert any("aielm.online" in link for link in result["links"])
    assert result["warnings"] == []

    # Uncurated high/low severities exercise the live dataset each call.
    high, _ = _store(tmp_path, {"obd2-fault-codes/main/data/codes.json": payload})
    high_result = high.diagnose(code="P0217")
    assert high_result["urgency"] == "stop driving now"
    low, _ = _store(tmp_path, {"obd2-fault-codes/main/data/codes.json": payload})
    low_result = low.diagnose(code="P0011")
    assert low_result["urgency"] == "ok to drive"
    assert low_result["found"] is True


def test_diagnose_wal33d_fallback_and_system_category_mapping(tmp_path):
    store_mod = submodule("store")
    anetesa = [
        {"code": "P0200", "system": "fuel and air metering", "severity": "low", "names": {"en": "Injector circuit"}}
    ]
    routes = {
        "obd2-fault-codes/main/data/codes.json": anetesa,
        "source-data/p_codes.txt": "P0010 - Intake camshaft actuator\nP2A00 - O2 Sensor Circuit Range/Performance Bank 1 Sensor 1\n",
        "source-data/b_codes.txt": "B0001 - Driver Frontal Stage 1 Deployment Control\n",
    }
    store, calls = _store(tmp_path, routes)
    result = store.diagnose(code="P2A00")
    assert result["found"] is True
    assert result["meaning"] == "O2 Sensor Circuit Range/Performance Bank 1 Sensor 1"
    assert result["system"] == "Powertrain"
    assert result["severity"] is None
    assert result["source"]["license"] == "MIT"
    assert "Wal33D" in result["source"]["attribution"]
    assert result["urgency"] in store_mod.URGENCY_RANK
    assert any("not found in the anetesa" in warning for warning in result["warnings"])
    assert any("p_codes.txt" in call["url"] for call in calls)

    body_store, body_calls = _store(tmp_path, routes)
    body = body_store.diagnose(code="B0001")
    assert body["found"] is True
    assert body["meaning"] == "Driver Frontal Stage 1 Deployment Control"
    assert body["system"] == "Body"
    assert body["code_scope"] == "generic"
    assert any("b_codes.txt" in call["url"] for call in body_calls)
    assert not any("obd2-fault-codes" in call["url"] for call in body_calls)


def test_diagnose_valid_but_not_found_and_all_sources_down(tmp_path):
    store_mod = submodule("store")
    routes = {
        "obd2-fault-codes/main/data/codes.json": [],
        "source-data/b_codes.txt": "B0001 - Driver Frontal Stage 1 Deployment Control\n",
    }
    store, _ = _store(tmp_path, routes)
    result = store.diagnose(code="B1234")
    assert result["ok"] is True
    assert result["code"] == "B1234"
    assert result["found"] is False
    assert result["meaning"] is None
    assert result["code_scope"] == "manufacturer-specific/reserved"
    assert result["urgency"] == "soon"
    assert result["likely_causes"] and result["checks"]
    assert "outside the generic SAE range" in result["coverage"]["note"]
    assert any("not found" in warning for warning in result["warnings"])
    assert result["links"]

    # Datasets unreachable: still an honest result, never a raised exception.
    down, _ = _store(
        tmp_path,
        {
            "obd2-fault-codes/main/data/codes.json": OSError("offline"),
            "source-data/p_codes.txt": OSError("offline"),
        },
    )
    down_result = down.diagnose(code="P2A00")
    assert down_result["ok"] is True
    assert down_result["found"] is False
    assert len(down_result["warnings"]) >= 2
    assert "No matching entry" in down_result["source"]["note"]


def test_diagnose_anetesa_malformed_payload_falls_back(tmp_path):
    store_mod = submodule("store")
    store, _ = _store(
        tmp_path,
        {
            "obd2-fault-codes/main/data/codes.json": {"not": "a list"},
            "source-data/p_codes.txt": "P2A00 - Bank 1 Sensor 1 Circuit Slow\n",
        },
    )
    result = store.diagnose(code="P2A00")
    assert result["found"] is True
    assert result["meaning"] == "Bank 1 Sensor 1 Circuit Slow"
    assert any("anetesa OBD dataset unavailable" in w for w in result["warnings"])


def test_diagnose_anetesa_title_is_not_treated_as_found(tmp_path):
    store_mod = submodule("store")
    store, _ = _store(
        tmp_path,
        {
            "obd2-fault-codes/main/data/codes.json": [{"code": "P2A00", "names": {}}],
            "source-data/p_codes.txt": "P2A00 - O2 sensor circuit slow response\n",
        },
    )
    result = store.diagnose(code="P2A00")
    assert result["found"] is True
    assert result["meaning"] == "O2 sensor circuit slow response"
    assert result["source"]["name"].startswith("Wal33D")


# -- diagnose: symptoms --------------------------------------------------------


def test_diagnose_all_symptom_rules_are_embedded_and_offline(tmp_path):
    store_mod = submodule("store")
    fetcher, calls = _no_network()
    store = store_mod.MechanicStore(_services(tmp_path), fetcher=fetcher)
    assert len(store_mod.SYMPTOMS) == 11
    for key in store_mod.SYMPTOMS:
        result = store.diagnose(symptom=key)
        assert calls == []
        assert result["ok"] is True
        assert result["mode"] == "symptom"
        assert result["symptom"] == key
        assert result["title"]
        assert result["likely_causes"] and result["checks"]
        assert result["urgency"] in ("stop driving now", "soon", "ok to drive")
        assert result["see_a_professional"]
        assert result["stop_driving_now_if"]
        assert result["links"] == []
        assert result["caveats"] and "not a diagnosis" in result["disclaimer"]
    assert store.diagnose(symptom="overheating")["urgency"] == "stop driving now"
    assert store.diagnose(symptom="ac_not_cold")["urgency"] == "ok to drive"
    brake = store.diagnose(symptom="brake_squeal_grinding")
    assert brake["urgency"] == "soon"
    assert any("Grinding" in item or "grinding" in item for item in brake["stop_driving_now_if"])


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("my car won't start", "no_start_battery"),
        ("no-start/battery", "no_start_battery"),
        ("engine overheating", "overheating"),
        ("brake squeal/grinding", "brake_squeal_grinding"),
        ("brakes are grinding", "brake_squeal_grinding"),
        ("CEL is on", "check_engine_light"),
        ("misfire/rough idle", "misfire_rough_idle"),
        ("rough idle and misfire", "misfire_rough_idle"),
        ("strong burning smell", "oil_leak_burning_smell"),
        ("oil leak/burning smell", "oil_leak_burning_smell"),
        ("coolant leak", "coolant_leak"),
        ("A/C blowing warm", "ac_not_cold"),
        ("AC not cold", "ac_not_cold"),
        ("transmission slipping", "transmission_slipping"),
        ("steering wheel shakes", "vibration"),
        ("white smoke from exhaust", "exhaust_smoke"),
        ("exhaust smoke", "exhaust_smoke"),
    ],
)
def test_diagnose_symptom_aliases(tmp_path, query, expected):
    store, _ = _store(tmp_path)
    result = store.diagnose(symptom=query)
    assert result["symptom"] == expected
    assert result["matched_query"] == query.strip()


def test_diagnose_unknown_symptom_and_both_inputs(tmp_path):
    store_mod = submodule("store")
    store, _ = _store(tmp_path)
    with pytest.raises(store_mod.MechanicError) as excinfo:
        store.diagnose(symptom="purple paint")
    assert excinfo.value.reason == "unknown_symptom"
    assert "overheating" in str(excinfo.value)

    tools = submodule("tools")
    services = _services(tmp_path)
    res = tools.diagnose(services, tools.DiagnoseParams(symptom="purple paint"))
    assert isinstance(res, ToolError) and res.details["reason"] == "unknown_symptom"

    combined = store.diagnose(code="P0301", symptom="misfire")
    assert combined["ok"] is True
    assert combined["mode"] == "code+symptom"
    assert combined["code"] == "P0301"
    assert combined["symptom"] == "misfire_rough_idle"
    assert combined["meaning"] == store_mod.CURATED_CODES["P0301"]["meaning"]
    assert combined["likely_causes"] and combined["checks"]
    assert combined["urgency"] == "soon"
    assert combined["code_result"]["code"] == "P0301"
    assert combined["symptom_result"]["symptom"] == "misfire_rough_idle"
    assert combined["links"]
    assert "not a diagnosis" in combined["disclaimer"]

    urgent = store.diagnose(code="P0562", symptom="overheating")
    assert urgent["mode"] == "code+symptom"
    assert urgent["urgency"] == "stop driving now"
    less = store.diagnose(code="P0420", symptom="vibration")
    assert less["urgency"] == "soon"


def test_diagnose_monkeypatched_urlopen_for_anetesa(tmp_path, monkeypatch):
    store_mod = submodule("store")
    payload = [
        {"code": "P0010", "system": "fuel and air metering", "severity": "low",
         "names": {"en": "Intake camshaft actuator circuit"}, "url": "https://aielm.online/en/codes/P0010"}
    ]
    calls = _patch_urlopen(monkeypatch, {"obd2-fault-codes/main/data/codes.json": payload})
    result = store_mod.MechanicStore(_services(tmp_path)).diagnose(code="P0010")
    assert result["found"] is True
    assert result["urgency"] == "ok to drive"
    assert calls[0]["timeout"] == 20.0
    assert calls[0]["headers"]["user-agent"] == USER_AGENT


# -- tool registry / CLI -------------------------------------------------------


def test_toolhost_registration_and_strict_params(tmp_path):
    with _host(tmp_path) as host:
        status = host.call_tool("mechanic_status", {})
        assert status["plugin"] == "mechanic-desk"
        diag = host.call_tool("mechanic_diagnose", {"symptom": "overheating"})
        assert diag["urgency"] == "stop driving now"
        with pytest.raises(ArgumentError):
            host.call_tool("mechanic_vin", {"vin": "1HGCM82633A004352", "bogus": 1})
        with pytest.raises(ArgumentError):
            host.call_tool("mechanic_vin", {})
        with pytest.raises(ArgumentError):
            host.call_tool("mechanic_recalls", {"make": "honda", "model": "civic"})
        with pytest.raises(ArgumentError):
            host.call_tool("mechanic_complaints", {"make": "honda", "model": "civic", "year": "bad"})


def test_cli_root_status_and_errors(tmp_path, monkeypatch):
    _patch_urlopen(monkeypatch, {})
    host = _host(tmp_path)
    with host:
        root = host.run_command("mechanic")
        assert root.status == 0
        assert "eva mechanic status" in root.text
        assert "diagnose" in root.text

        status_text = host.run_command("mechanic status")
        assert status_text.status == 0
        assert "Mechanic Desk 0.1.0" in status_text.text
        assert "link-only" in status_text.text

        status_json = host.run_command("mechanic status", ["--json"])
        assert status_json.status == 0
        payload = json.loads(status_json.text)
        assert payload["plugin"] == "mechanic-desk"
        assert payload["sources"]["symptoms"]["count"] == 11

        missing_vin = host.run_command("mechanic vin")
        assert missing_vin.status == 1 and missing_vin.text.startswith("✗")
        missing_diag = host.run_command("mechanic diagnose")
        assert missing_diag.status == 1 and missing_diag.text.startswith("✗")
        bad_code = host.run_command("mechanic diagnose", ["--code", "P030"])
        assert bad_code.status == 1 and bad_code.text.startswith("✗")
        bad_symptom = host.run_command("mechanic diagnose", ["--symptom", "warp core"])
        assert bad_symptom.status == 1 and bad_symptom.text.startswith("✗")


def test_cli_vin_recalls_complaints_safety(tmp_path, monkeypatch):
    routes = {
        "DecodeVinValuesExtended/": _fixture("vin_sample.json"),
        "recallsByVehicle": _fixture("recalls_civic_2020.json"),
        "complaintsByVehicle": _fixture("complaints_civic_2020.json"),
        "SafetyRatings/modelyear/2020/make/honda/model/civic": _fixture("safety_list_civic_2020.json"),
        "SafetyRatings/VehicleId/14819": _fixture("safety_detail_14819.json"),
        "SafetyRatings/VehicleId/14483": _fixture("safety_detail_14483.json"),
    }
    calls = _patch_urlopen(monkeypatch, routes)
    host = _host(tmp_path)
    with host:
        vin_json = host.run_command("mechanic vin", ["1HGCM82633A004352", "--json"])
        assert vin_json.status == 0
        assert json.loads(vin_json.text)["make"] == "HONDA"

        vin_text = host.run_command("mechanic vin", ["--vin", "1HGCM82633A004352"])
        assert vin_text.status == 0
        assert "VIN 1HGCM82633A004352" in vin_text.text
        assert "Accord" in vin_text.text

        recalls_json = host.run_command(
            "mechanic recalls",
            ["--make", "honda", "--model", "civic", "--year", "2020", "--country", "us", "--json"],
        )
        assert recalls_json.status == 0
        recalls_payload = json.loads(recalls_json.text)
        assert recalls_payload["count"] == 5
        assert recalls_payload["status"] == "ok"

        recalls_text = host.run_command(
            "mechanic recalls", ["--make", "honda", "--model", "civic", "--year", "2020"]
        )
        assert recalls_text.status == 0
        assert "21V215000" in recalls_text.text
        assert "link-only" in recalls_text.text

        canada_text = host.run_command(
            "mechanic recalls",
            ["--make", "honda", "--model", "civic", "--year", "2020", "--country", "canada"],
        )
        assert canada_text.status == 0
        assert "recalls-rappels.canada.ca" in canada_text.text

        complaints_json = host.run_command(
            "mechanic complaints",
            ["--make", "honda", "--model", "civic", "--year", "2020", "--limit", "2", "--json"],
        )
        assert complaints_json.status == 0
        complaints_payload = json.loads(complaints_json.text)
        assert complaints_payload["count"] == 2
        assert complaints_payload["component_counts"]["ENGINE"] == 3

        complaints_text = host.run_command(
            "mechanic complaints", ["--make", "honda", "--model", "civic", "--year", "2020"]
        )
        assert complaints_text.status == 0
        assert "ODI 11787627" in complaints_text.text
        assert "components:" in complaints_text.text

        safety_json = host.run_command(
            "mechanic safety", ["--make", "honda", "--model", "civic", "--year", "2020", "--json"]
        )
        assert safety_json.status == 0
        safety_payload = json.loads(safety_json.text)
        assert safety_payload["count"] == 2
        assert safety_payload["variants"][0]["overall"] == 5

        safety_text = host.run_command(
            "mechanic safety", ["--make", "honda", "--model", "civic", "--year", "2020"]
        )
        assert safety_text.status == 0
        assert "overall 5★" in safety_text.text


def test_cli_fuel_and_diagnose(tmp_path, monkeypatch):
    routes = {
        "/vehicle/menu/model": _fixture("fuel_model_2020_honda.json"),
        "/vehicle/menu/options": {"menuItem": [{"text": "Auto (AV-S7), 4 cyl, 1.5 L, Turbo", "value": "42149"}]},
        "/vehicle/42149": _fixture("fuel_vehicle_42149.json"),
    }
    _patch_urlopen(monkeypatch, routes)
    host = _host(tmp_path)
    with host:
        fuel_json = host.run_command(
            "mechanic fuel", ["--year", "2020", "--make", "Honda", "--model", "Civic 4Dr", "--json"]
        )
        assert fuel_json.status == 0
        fuel_payload = json.loads(fuel_json.text)
        assert fuel_payload["count"] == 1
        assert fuel_payload["variants"][0]["combined_mpg"] == 33

        fuel_text = host.run_command(
            "mechanic fuel", ["--year", "2020", "--make", "Honda", "--model", "Civic 4Dr"]
        )
        assert fuel_text.status == 0
        assert "30/38/33 MPG" in fuel_text.text
        assert "$1550/yr" in fuel_text.text

        bad_fuel = host.run_command(
            "mechanic fuel", ["--year", "1900", "--make", "Honda", "--model", "Civic"]
        )
        assert bad_fuel.status == 1 and bad_fuel.text.startswith("✗")

        code_json = host.run_command("mechanic diagnose", ["P0301", "--json"])
        assert code_json.status == 0
        code_payload = json.loads(code_json.text)
        assert code_payload["code"] == "P0301"
        assert code_payload["urgency"] == "soon"

        code_text = host.run_command("mechanic diagnose", ["--code", "P0301"])
        assert code_text.status == 0
        assert "Cylinder 1 misfire" in code_text.text
        assert "quick checks:" in code_text.text

        symptom_text = host.run_command("mechanic diagnose", ["--symptom", "overheating"])
        assert symptom_text.status == 0
        assert "stop driving now" in symptom_text.text

        combined = host.run_command(
            "mechanic diagnose", ["--code", "P0562", "--symptom", "overheating", "--json"]
        )
        assert combined.status == 0
        assert json.loads(combined.text)["mode"] == "code+symptom"
        assert json.loads(combined.text)["urgency"] == "stop driving now"

        bad_symptom = host.run_command("mechanic diagnose", ["--symptom", "warp core"])
        assert bad_symptom.status == 1
        assert bad_symptom.text.startswith("✗")
