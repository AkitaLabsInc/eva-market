"""Toxic Desk: EPA Envirofacts facilities/releases/Superfund, CLI and offline transport."""
from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from hermes_sdk import CliContext, ToolError
from hermes_sdk.testing import FakeServices

from toxic_desk_test_support import ROOT, load_package, submodule

NOW = datetime(2027, 1, 2, 12, 0, tzinfo=UTC).timestamp()

FACILITY_CA = [
    {
        "tri_facility_id": "95134KSHCM305WT",
        "facility_name": "AKASHIC MEMORIES CORP",
        "street_address": "305 W TASMAN DR",
        "city_name": "SAN JOSE",
        "county_name": "SANTA CLARA",
        "state_county_fips_code": "06085",
        "state_abbr": "CA",
        "zip_code": "95134",
        "region": "9",
        "fac_closed_ind": "0",
        "fac_latitude": 372440,
        "fac_longitude": 1215728,
        "pref_latitude": 37.411111,
        "pref_longitude": 121.957778,
    },
    {
        "tri_facility_id": "94587TYCPR30000",
        "facility_name": "TTM TECHNOLOGIES INC HAYWARD UNION CITY",
        "street_address": "30000 EIGENBRODT WAY",
        "city_name": "UNION CITY",
        "county_name": "ALAMEDA",
        "state_abbr": "CA",
        "zip_code": "94587",
        "fac_closed_ind": "0",
        "fac_latitude": 373644,
        "fac_longitude": 1220432,
        "pref_latitude": None,
        "pref_longitude": None,
    },
    {
        "tri_facility_id": "90001BCNCX935E5",
        "facility_name": "NEWARK CUSTOM PAPERBOARD",
        "street_address": "935 E 59TH ST",
        "city_name": "LOS ANGELES",
        "county_name": "LOS ANGELES",
        "state_abbr": "CA",
        "zip_code": "900011007",
        "fac_closed_ind": "1",
        "fac_latitude": None,
        "fac_longitude": None,
        "pref_latitude": None,
        "pref_longitude": None,
    },
    "junk",
]

FACILITY_GU = [
    {
        "tri_facility_id": "96910GUAMPLANT01",
        "facility_name": "GUAM PLANT",
        "city_name": "HAGATNA",
        "state_abbr": "GU",
        "zip_code": "96910",
        "fac_closed_ind": "0",
        "pref_latitude": 13.4443,
        "pref_longitude": 144.7937,
    }
]

FACILITY_PR = [
    {
        "tri_facility_id": "00612THERMK0001",
        "facility_name": "THERMO KING PUERTO RICO",
        "city_name": "ARECIBO",
        "state_abbr": "PR",
        "zip_code": "00612",
        "fac_closed_ind": "0",
        "pref_latitude": 18.469444,
        "pref_longitude": 66.723889,
        "fac_latitude": 0,
        "fac_longitude": 0,
    }
]

RELEASE_CA_2024 = [
    {
        "facility_name": "CHEMICAL WASTE MANAGEMENT INC",
        "tri_facility_id": "93239CHMCL35251",
        "state_abbr": "CA",
        "city_name": "KETTLEMAN CITY",
        "county_name": "KINGS",
        "reporting_year": "2024",
        "cas_chem_name": "Asbestos (friable)",
        "doc_ctrl_num": "1324223123237",
        "environmental_medium": "RCRA C",
        "total_release": 4860749.12,
        "release_na": "0",
        "release_range_code": None,
        "release_basis_est_code": "O",
    },
    {
        "facility_name": "TESLA INC",
        "tri_facility_id": "94538NWNTD45500",
        "state_abbr": "CA",
        "city_name": "FREMONT",
        "county_name": "ALAMEDA",
        "reporting_year": "2024",
        "cas_chem_name": "Toluene",
        "doc_ctrl_num": "1324223197563",
        "environmental_medium": "AIR FUG",
        "total_release": 13175.9,
        "release_na": "0",
        "release_basis_est_code": "O",
    },
    {
        "facility_name": "FABRI COTE",
        "tri_facility_id": "90001FBRCT724E6",
        "state_abbr": "CA",
        "city_name": "LOS ANGELES",
        "county_name": "LOS ANGELES",
        "reporting_year": "2024",
        "cas_chem_name": "Toluene",
        "doc_ctrl_num": "1324222620116",
        "environmental_medium": "AIR STACK",
        "total_release": 9590,
        "release_na": "0",
        "release_basis_est_code": "M2",
    },
    {
        "facility_name": "RANGE ONLY PLANT",
        "tri_facility_id": "90001RANGE0000",
        "state_abbr": "CA",
        "reporting_year": "2024",
        "cas_chem_name": "Toluene",
        "doc_ctrl_num": "1324222000000",
        "environmental_medium": "AIR FUG",
        "total_release": None,
        "release_na": "0",
        "release_range_code": "1",
    },
    "junk",
]

RELEASE_CA_2025 = [
    {
        "facility_name": "FABRI COTE",
        "tri_facility_id": "90001FBRCT724E6",
        "state_abbr": "CA",
        "city_name": "LOS ANGELES",
        "county_name": "LOS ANGELES",
        "reporting_year": "2025",
        "cas_chem_name": "Toluene",
        "doc_ctrl_num": "1325223772587",
        "environmental_medium": "AIR STACK",
        "total_release": 1200,
        "release_na": "0",
        "release_basis_est_code": "O",
    }
]

SEMS_NJ = [
    {
        "site_id": "0200427",
        "epa_id": "NJD980524079",
        "name": "PRICE LANDFILL",
        "street_addr_txt": "1 PRICE LANE",
        "city_name": "PLEASANTVILLE",
        "county_name": "ATLANTIC",
        "fk_ref_state_code": "NJ",
        "zip_code": "08232",
        "primary_latitude_decimal_val": "39.389",
        "primary_longitude_decimal_val": "-74.52",
        "npl_status_code": "F",
        "npl_status_name": "Currently on the Final NPL",
        "non_npl_status_name": None,
        "archived_ind": "N",
    },
    {
        "site_id": "0200961",
        "epa_id": "NJD080524080",
        "name": "OCEAN LANDFILL CORP",
        "city_name": "MANCHESTER TWP",
        "county_name": "OCEAN",
        "fk_ref_state_code": "NJ",
        "zip_code": "08759",
        "primary_latitude_decimal_val": 39.96,
        "primary_longitude_decimal_val": -74.34,
        "npl_status_code": "N",
        "npl_status_name": "Not on the NPL",
        "non_npl_status_name": "Site Reassessment Start Needed",
        "archived_ind": "Y",
    },
    {"name": "missing id"},
]


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _fetcher(routes):
    calls = []

    def fetch(url, headers):
        calls.append((url, headers))
        for marker, value in routes.items():
            if marker in url:
                if isinstance(value, Exception):
                    raise value
                if callable(value):
                    return value(url, headers)
                return value
        raise AssertionError(f"unexpected URL: {url}")

    return fetch, calls


def _routes():
    def reporting(url, headers):
        return RELEASE_CA_2025 if "equals/2025" in url else RELEASE_CA_2024

    return {
        "tri.tri_reporting_form/reporting_year/equals/": reporting,
        "tri.tri_facility/state_abbr/equals/GU": FACILITY_GU,
        "tri.tri_facility/state_abbr/equals/PR": FACILITY_PR,
        "tri.tri_facility/state_abbr/equals/CA": FACILITY_CA,
        "sems.envirofacts_site/fk_ref_state_code/equals/NJ": SEMS_NJ,
    }


def _cli_handler(module, name):
    for item in module.plugin.extensions:
        if getattr(item, "name", None) == name and hasattr(item, "callback"):
            return item.callback
    raise AssertionError(f"CLI command not found: {name}")


class _FakeResponse:
    def __init__(self, payload):
        if isinstance(payload, (bytes, bytearray)):
            self._body = bytes(payload)
        else:
            self._body = json.dumps(payload).encode("utf-8")

    def read(self, size=-1):
        return self._body if size is None or size < 0 else self._body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_manifest_tools_cli_and_config():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == [
        "toxic_facilities",
        "toxic_releases",
        "toxic_status",
        "toxic_superfund",
    ]
    assert all(tool.toolset == "toxic-desk" for tool in module.plugin.tools)
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: toxic-desk" in text
    assert "label: Toxic Desk" in text
    assert "kind: standalone" in text
    assert "version: 0.1.0" in text
    assert "author: Akita Labs" in text
    assert "license: MIT" in text
    assert "manifest_version: 2" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert "provides_hooks: []" in text
    assert "provides_middleware: []" in text
    assert "  request_timeout_seconds:" in text
    cli_names = sorted(
        item.name
        for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == [
        "toxic",
        "toxic facilities",
        "toxic releases",
        "toxic status",
        "toxic superfund",
    ]


def test_status_verified_tables_no_network(tmp_path):
    store_mod = submodule("store")
    calls = []

    def fetch(url, headers):
        calls.append(url)
        raise AssertionError("status must not fetch")

    store = store_mod.ToxicStore(
        _services(tmp_path, request_timeout_seconds=11), fetcher=fetch, clock=lambda: NOW
    )
    result = store.status()
    assert result["ok"] is True
    assert result["plugin"] == "toxic-desk"
    assert result["version"] == "0.1.0"
    assert result["verified_at"] == "2027-01-02"
    assert result["checked_at"] == "2027-01-02T12:00:00Z"
    assert "50 states" in result["coverage"]
    assert "PR" in result["coverage"] and "MP" in result["coverage"]
    assert result["limits"]["rows_max"] == 25
    assert result["limits"]["rows_default"] == 15
    assert result["limits"]["default_tri_year"] == 2025
    assert result["settings"] == {"request_timeout_seconds": 11}

    verified = {row["name"]: row for row in result["verified_tables"]}
    assert {"tri.tri_facility", "tri.tri_reporting_form", "tri.tri_release_qty",
            "sems.envirofacts_site"} <= set(verified)
    assert verified["tri.tri_facility"]["status"] == "verified"
    assert "TRI_FACILITY" in verified and "TRI_REPORTING_FORM" in verified
    assert "TRI_RELEASE_QTY" in verified
    unavailable = {row["name"]: row for row in result["unavailable_tables"]}
    assert unavailable["SEMS_ACTIVE_SITES"]["http"] == 404
    assert unavailable["SEMS_ACTIVE_SITES"]["replacement"] == "sems.envirofacts_site"
    assert unavailable["TRI_REPORTING"]["replacement"] == "tri.tri_reporting_form"
    assert unavailable["TRI_RELEASE"]["replacement"] == "tri.tri_release_qty"

    sources = result["sources"]
    assert sources["envirofacts"]["status"] == "verified_with_caveats"
    assert sources["envirofacts"]["endpoint"] == "https://enviro.epa.gov/enviro/efservice/"
    assert sources["envirofacts"]["redirects_to"] == "https://data.epa.gov/efservice/"
    assert "301" in sources["envirofacts"]["notes"]
    assert "SEMS_ACTIVE_SITES" in sources["envirofacts"]["notes"]
    assert "silently ignored" in sources["envirofacts"]["notes"]
    assert sources["dmap"]["status"] == "verified"
    assert sources["dmap"]["endpoint"] == "https://data.epa.gov/dmapservice/"
    assert "fk_ref_state_code" in sources["dmap"]["notes"]
    assert "reporting_year" in sources["dmap"]["notes"]
    assert any("self-reported" in line for line in result["caveats"])
    assert any("medical advice" in line or "exposure" in line for line in result["caveats"])
    assert any("2025" in line for line in result["caveats"])
    assert any("not exposure" in line for line in result["disclaimers"])
    assert calls == []


def test_facilities_normalization_coords_and_params(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(_routes())
    store = store_mod.ToxicStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)

    result = store.facilities(state="ca", limit=5)
    assert result["ok"] is True
    assert result["state"] == "CA"
    assert result["query"] is None
    assert result["count"] == 3
    assert result["limit"] == 5
    first = result["facilities"][0]
    assert first == {
        "source": "TRI",
        "id": "95134KSHCM305WT",
        "tri_facility_id": "95134KSHCM305WT",
        "name": "AKASHIC MEMORIES CORP",
        "state": "CA",
        "address": "305 W TASMAN DR",
        "city": "SAN JOSE",
        "county": "SANTA CLARA",
        "zip": "95134",
        "lat": 37.411111,
        "lon": -121.957778,
        "closed": False,
    }
    second = result["facilities"][1]
    assert second["lat"] == 37.612222
    assert second["lon"] == -122.075556
    third = result["facilities"][2]
    assert third["closed"] is True
    assert "lat" not in third and "lon" not in third

    url, headers = calls[0]
    assert url == (
        "https://data.epa.gov/dmapservice/tri.tri_facility/state_abbr/equals/CA"
        "/sort/facility_name:asc/1:5"
    )
    assert headers["User-Agent"].startswith("EvaToxicDesk/0.1")
    assert headers["Accept"] == "application/json"

    queried = store.facilities(state="CA", query="metal finishing", limit=2)
    assert queried["query"] == "metal finishing"
    assert queried["count"] == 2
    query_url = calls[1][0]
    assert "/and/facility_name/contains/metal%20finishing/sort/facility_name:asc/1:2" in query_url
    assert queried["facilities"][0]["id"] == "95134KSHCM305WT"

    gu = store.facilities(state="GU")
    assert gu["facilities"][0]["lon"] == 144.7937
    assert gu["facilities"][0]["lat"] == 13.4443
    pr = store.facilities(state="PR")
    assert pr["facilities"][0]["lon"] == -66.723889
    assert pr["facilities"][0]["lat"] == 18.469444


def test_facilities_empty_and_validation(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(
        {"tri.tri_facility/state_abbr/equals/CA": []}
    )
    store = store_mod.ToxicStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    empty = store.facilities(state="CA")
    assert empty["ok"] is True and empty["count"] == 0 and empty["facilities"] == []

    for bad in ("ZZ", "California", "", None, "C"):
        with pytest.raises(store_mod.ToxicError) as info:
            store.facilities(state=bad)
        assert info.value.reason == "invalid_state"
    assert len(calls) == 1

    clamped = store.facilities(state="CA", limit=99)
    assert clamped["limit"] == 25
    assert calls[-1][0].endswith("/1:25")


def test_releases_join_url_normalization_and_year(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(_routes())
    store = store_mod.ToxicStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)

    result = store.releases(state="CA", chemical="toluene", year=2024, limit=5)
    assert result["ok"] is True
    assert result["state"] == "CA"
    assert result["year"] == 2024
    assert result["year_defaulted"] is False
    assert result["chemical"] == "toluene"
    assert result["count"] == 3
    first = result["releases"][0]
    assert first == {
        "source": "TRI",
        "facility_id": "93239CHMCL35251",
        "state": "CA",
        "chemical": "Asbestos (friable)",
        "medium": "RCRA C",
        "total_release": 4860749.12,
        "facility": "CHEMICAL WASTE MANAGEMENT INC",
        "city": "KETTLEMAN CITY",
        "county": "KINGS",
        "basis": "O",
        "doc_ctrl_num": "1324223123237",
        "year": 2024,
    }
    assert result["releases"][1]["total_release"] == 13175.9
    assert result["releases"][2]["total_release"] == 9590
    assert all(item.get("facility") != "RANGE ONLY PLANT" for item in result["releases"])

    url, headers = calls[0]
    assert url == (
        "https://data.epa.gov/dmapservice/tri.tri_reporting_form/reporting_year/equals/2024"
        "/and/cas_chem_name/contains/toluene"
        "/join/tri.tri_facility/state_abbr/equals/CA"
        "/join/tri.tri_release_qty/release_na/equals/0"
        "/and/total_release/greaterThanEqual/0"
        "/sort/tri.tri_release_qty.total_release:desc/1:5"
    )
    assert headers["User-Agent"].startswith("EvaToxicDesk/0.1")

    defaulted = store.releases(state="CA", limit=3)
    assert defaulted["year"] == 2025
    assert defaulted["year_defaulted"] is True
    assert defaulted["chemical"] is None
    assert defaulted["count"] == 1
    assert defaulted["releases"][0]["year"] == 2025
    default_url = calls[1][0]
    assert "reporting_year/equals/2025/join/tri.tri_facility/state_abbr/equals/CA" in default_url
    assert "cas_chem_name" not in default_url
    assert default_url.endswith("/1:3")

    clamped = store.releases(state="CA", limit=0)
    assert clamped["limit"] == 1
    assert calls[-1][0].endswith("/1:1")


def test_releases_empty_and_validation(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(
        {"tri.tri_reporting_form/reporting_year/equals/2024": []}
    )
    store = store_mod.ToxicStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    empty = store.releases(state="CA", year=2024)
    assert empty["ok"] is True and empty["count"] == 0 and empty["releases"] == []

    for bad_year in (1986, 2028, "abc"):
        with pytest.raises(store_mod.ToxicError) as info:
            store.releases(state="CA", year=bad_year)
        assert info.value.reason == "invalid_year"
    with pytest.raises(store_mod.ToxicError) as info:
        store.releases(state="ZZ")
    assert info.value.reason == "invalid_state"
    assert len(calls) == 1

    store_mod_limit = store_mod.ToxicStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    clamped = store_mod_limit.releases(state="CA", year=2024, limit=99)
    assert clamped["limit"] == 25
    assert calls[-1][0].endswith("/1:25")


def test_superfund_normalization_and_filter(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(_routes())
    store = store_mod.ToxicStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)

    result = store.superfund(state="NJ", query="landfill", limit=5)
    assert result["ok"] is True
    assert result["state"] == "NJ"
    assert result["query"] == "landfill"
    assert result["count"] == 2
    first = result["sites"][0]
    assert first == {
        "source": "SEMS",
        "site_id": "0200427",
        "epa_id": "NJD980524079",
        "name": "PRICE LANDFILL",
        "state": "NJ",
        "address": "1 PRICE LANE",
        "city": "PLEASANTVILLE",
        "county": "ATLANTIC",
        "zip": "08232",
        "status": "Currently on the Final NPL",
        "npl_status_code": "F",
        "lat": 39.389,
        "lon": -74.52,
        "archived": False,
    }
    second = result["sites"][1]
    assert second["archived"] is True
    assert second["status"] == "Not on the NPL"
    assert second["non_npl_status"] == "Site Reassessment Start Needed"

    url, headers = calls[0]
    assert url == (
        "https://data.epa.gov/dmapservice/sems.envirofacts_site/fk_ref_state_code/equals/NJ"
        "/and/name/contains/landfill/sort/site_id:asc/1:5"
    )
    assert headers["User-Agent"].startswith("EvaToxicDesk/0.1")

    plain = store.superfund(state="NJ", limit=3)
    assert plain["query"] is None
    assert calls[1][0].endswith(
        "/sems.envirofacts_site/fk_ref_state_code/equals/NJ/sort/site_id:asc/1:3"
    )

    for bad in ("ZZ", "New Jersey", ""):
        with pytest.raises(store_mod.ToxicError) as info:
            store.superfund(state=bad)
        assert info.value.reason == "invalid_state"
    assert len(calls) == 2


def test_default_urllib_path_offline(tmp_path, monkeypatch):
    store_mod = submodule("store")
    captured = {"urls": []}

    def fake_urlopen(request, timeout=None):
        captured["urls"].append(request.full_url)
        captured["headers"] = {key.lower(): value for key, value in request.header_items()}
        captured["timeout"] = timeout
        captured["method"] = request.get_method()
        return _FakeResponse(FACILITY_CA)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    store = store_mod.ToxicStore(
        _services(tmp_path, request_timeout_seconds=9), clock=lambda: NOW
    )
    result = store.facilities(state="CA", limit=3)
    assert result["count"] == 3
    assert captured["urls"][0].startswith(
        "https://data.epa.gov/dmapservice/tri.tri_facility/state_abbr/equals/CA"
    )
    assert captured["headers"]["user-agent"].startswith("EvaToxicDesk/0.1")
    assert captured["headers"]["accept"] == "application/json"
    assert captured["timeout"] == 9.0
    assert captured["method"] == "GET"

    def http_404(request, timeout=None):
        raise store_mod.urllib.error.HTTPError(request.full_url, 404, "not found", {}, None)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", http_404)
    with pytest.raises(store_mod.ToxicError) as info:
        store.facilities(state="CA")
    assert info.value.reason == "not_found" and "HTTP 404" in str(info.value)

    def http_500(request, timeout=None):
        raise store_mod.urllib.error.HTTPError(request.full_url, 500, "server error", {}, None)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", http_500)
    with pytest.raises(store_mod.ToxicError) as info:
        store.facilities(state="CA")
    assert info.value.reason == "http" and "HTTP 500" in str(info.value)

    def url_error(request, timeout=None):
        raise store_mod.urllib.error.URLError("no route")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", url_error)
    with pytest.raises(store_mod.ToxicError) as info:
        store.facilities(state="CA")
    assert info.value.reason == "network"

    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(b"not json"),
    )
    with pytest.raises(store_mod.ToxicError) as info:
        store.facilities(state="CA")
    assert info.value.reason == "bad_upstream_response"

    monkeypatch.setattr(store_mod, "MAX_BODY_BYTES", 10)
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(FACILITY_CA),
    )
    with pytest.raises(store_mod.ToxicError) as info:
        store.facilities(state="CA")
    assert info.value.reason == "too_large"


def test_malformed_rows_and_bad_payloads(tmp_path):
    store_mod = submodule("store")
    fetch_nonlist, _ = _fetcher({"tri.tri_facility": {"error": "unexpected"}})
    store = store_mod.ToxicStore(_services(tmp_path), fetcher=fetch_nonlist, clock=lambda: NOW)
    with pytest.raises(store_mod.ToxicError) as info:
        store.facilities(state="CA")
    assert info.value.reason == "bad_upstream_response"

    fetch_junk, _ = _fetcher({"tri.tri_facility": ["junk", {"tri_facility_id": "x"}]})
    store2 = store_mod.ToxicStore(_services(tmp_path), fetcher=fetch_junk, clock=lambda: NOW)
    with pytest.raises(store_mod.ToxicError) as info:
        store2.facilities(state="CA")
    assert info.value.reason == "bad_upstream_response"

    def boom(url, headers):
        raise RuntimeError("boom")

    fetch_boom, _ = _fetcher({"tri.tri_facility": boom})
    store3 = store_mod.ToxicStore(_services(tmp_path), fetcher=fetch_boom, clock=lambda: NOW)
    with pytest.raises(store_mod.ToxicError) as info:
        store3.facilities(state="CA")
    assert info.value.reason == "network" and "RuntimeError" in str(info.value)


def test_tool_handlers_toolerror_and_params_validation(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    services = _services(tmp_path)

    bad_state = tools_mod.facilities(services, tools_mod.FacilitiesParams(state="ZZ"))
    assert isinstance(bad_state, ToolError)
    assert bad_state.details["reason"] == "invalid_state"

    bad_year = tools_mod.releases(
        services, tools_mod.ReleasesParams(state="CA", year=2100)
    )
    assert isinstance(bad_year, ToolError)
    assert bad_year.details["reason"] == "invalid_year"

    bad_site = tools_mod.superfund(services, tools_mod.SuperfundParams(state="ZZ"))
    assert isinstance(bad_site, ToolError)
    assert bad_site.details["reason"] == "invalid_state"

    def boom_facilities(self, *args, **kwargs):
        raise store_mod.ToxicError("EPA: HTTP 503.", reason="http")

    monkeypatch.setattr(store_mod.ToxicStore, "facilities", boom_facilities)
    failed = tools_mod.facilities(services, tools_mod.FacilitiesParams(state="CA"))
    assert isinstance(failed, ToolError)
    assert failed.details["reason"] == "http"
    assert "503" in str(failed.message)

    def kaboom(self, *args, **kwargs):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(store_mod.ToxicStore, "releases", kaboom)
    generic = tools_mod.releases(services, tools_mod.ReleasesParams(state="CA"))
    assert isinstance(generic, ToolError)
    assert generic.details["reason"] == "error"
    assert "RuntimeError" in str(generic.message)

    status_ok = tools_mod.status(services)
    assert isinstance(status_ok, dict) and status_ok["ok"] is True

    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        tools_mod.FacilitiesParams()
    with pytest.raises(ValidationError):
        tools_mod.FacilitiesParams(state="")
    with pytest.raises(ValidationError):
        tools_mod.FacilitiesParams(state="California")
    with pytest.raises(ValidationError):
        tools_mod.FacilitiesParams(state="CA", limit=0)
    with pytest.raises(ValidationError):
        tools_mod.FacilitiesParams(state="CA", limit=26)
    with pytest.raises(ValidationError):
        tools_mod.FacilitiesParams(state="CA", extra_key="nope")
    with pytest.raises(ValidationError):
        tools_mod.ReleasesParams(state="CA", year=1986)
    with pytest.raises(ValidationError):
        tools_mod.ReleasesParams(state="CA", year=2101)
    with pytest.raises(ValidationError):
        tools_mod.ReleasesParams(state="CA", limit=26)
    with pytest.raises(ValidationError):
        tools_mod.SuperfundParams(state="NJ", limit=26)
    defaults = tools_mod.FacilitiesParams(state="CA")
    assert defaults.limit == 15 and defaults.query is None
    release_defaults = tools_mod.ReleasesParams(state="CA")
    assert release_defaults.limit == 15 and release_defaults.year is None
    assert release_defaults.chemical is None
    assert tools_mod.SuperfundParams(state="NJ").limit == 15


def test_cli_commands_and_error_exit(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    services = _services(tmp_path)
    ctx = CliContext(plugin_id="toxic-desk", services=services)

    root_cmd = _cli_handler(module, "toxic")
    root_result = root_cmd(ctx, {})
    assert root_result.status == 0
    assert "Usage: eva toxic status" in root_result.text

    status_cmd = _cli_handler(module, "toxic status")
    plain = status_cmd(ctx, {})
    assert plain.status == 0
    assert "envirofacts: verified_with_caveats" in plain.text
    assert "dmap: verified" in plain.text
    as_json = status_cmd(ctx, {"json": True})
    assert as_json.status == 0
    assert json.loads(as_json.text)["verified_at"] == "2027-01-02"

    def fake_get(self, source, url):
        if "tri.tri_reporting_form/" in url:
            return RELEASE_CA_2025 if "equals/2025" in url else RELEASE_CA_2024
        if "tri.tri_facility/" in url:
            return FACILITY_CA
        if "sems.envirofacts_site/" in url:
            return SEMS_NJ
        raise AssertionError(url)

    monkeypatch.setattr(store_mod.ToxicStore, "_get_json", fake_get)

    facilities_cmd = _cli_handler(module, "toxic facilities")
    bad = facilities_cmd(ctx, {"state": "ZZ", "query": None, "limit": 5, "json": False})
    assert bad.status == 1 and bad.text.startswith("✗") and "Invalid state" in bad.text
    plain_fac = facilities_cmd(ctx, {"state": "CA", "query": None, "limit": 5, "json": False})
    assert plain_fac.status == 0
    assert "AKASHIC MEMORIES CORP" in plain_fac.text
    assert "SAN JOSE" in plain_fac.text
    assert "(37.4111, -121.958)" in plain_fac.text
    json_fac = facilities_cmd(ctx, {"state": "CA", "query": "metal", "limit": 2, "json": True})
    assert json_fac.status == 0
    parsed = json.loads(json_fac.text)
    assert parsed["state"] == "CA" and parsed["count"] == 2

    releases_cmd = _cli_handler(module, "toxic releases")
    plain_rel = releases_cmd(
        ctx,
        {"state": "CA", "chemical": "toluene", "year": 2024, "limit": 5, "json": False},
    )
    assert plain_rel.status == 0
    assert "CHEMICAL WASTE MANAGEMENT INC" in plain_rel.text
    assert "4,860,749.12" in plain_rel.text
    assert "TESLA INC" in plain_rel.text
    json_rel = releases_cmd(
        ctx,
        {"state": "CA", "chemical": "toluene", "year": 2024, "limit": 5, "json": True},
    )
    assert json.loads(json_rel.text)["count"] == 3
    bad_rel = releases_cmd(
        ctx,
        {"state": "CA", "chemical": None, "year": 1986, "limit": 5, "json": False},
    )
    assert bad_rel.status == 1 and bad_rel.text.startswith("✗")
    assert "year must be between" in bad_rel.text

    superfund_cmd = _cli_handler(module, "toxic superfund")
    plain_sf = superfund_cmd(
        ctx, {"state": "NJ", "query": "landfill", "limit": 5, "json": False}
    )
    assert plain_sf.status == 0
    assert "PRICE LANDFILL" in plain_sf.text
    assert "Currently on the Final NPL" in plain_sf.text
    json_sf = superfund_cmd(
        ctx, {"state": "NJ", "query": "landfill", "limit": 5, "json": True}
    )
    assert json.loads(json_sf.text)["count"] == 2
    clamped_sf = superfund_cmd(ctx, {"state": "NJ", "query": None, "limit": 99, "json": True})
    assert clamped_sf.status == 0
    assert json.loads(clamped_sf.text)["limit"] == 25
    bad_state_sf = superfund_cmd(
        ctx, {"state": "ZZ", "query": None, "limit": 5, "json": False}
    )
    assert bad_state_sf.status == 1 and bad_state_sf.text.startswith("✗")
