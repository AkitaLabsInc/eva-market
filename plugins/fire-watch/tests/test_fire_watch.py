"""Fire Watch plugin: NIFC/BC/FIRMS feeds, normalization, tools and CLI (offline)."""
from __future__ import annotations

import json
import urllib.error
from datetime import UTC, datetime

import pytest
from hermes_sdk import CliContext, ToolError
from hermes_sdk.testing import FakeServices

from fire_watch_test_support import ROOT, load_package, submodule

NOW = datetime(2027, 1, 2, 15, 20, tzinfo=UTC).timestamp()
CHECKED_ON = "2027-01-02"
TEST_KEY = "FIRMSKEY1234567890abcdef"

NIFC_MARKER = "WFIGS_Incident_Locations_Current"
BC_MARKER = "PROT_CURRENT_FIRE_PNTS_SP"
FIRMS_MARKER = "firms.modaps.eosdis.nasa.gov"

NIFC_PAYLOAD = {
    "features": [
        {
            "attributes": {
                "OBJECTID": 610985,
                "IncidentName": "KYS - Rices Fork",
                "IncidentTypeCategory": "WF",
                "IncidentSize": 25,
                "PercentContained": None,
                "FireDiscoveryDateTime": 1798851325000,
                "ModifiedOnDateTime_dt": 1798900894200,
                "POOState": "US-KY",
                "POOCounty": "Knox",
                "IrwinID": "{A8A04C61-EF56-4275-A5A7-1EC8342C7069}",
                "UniqueFireIdentifier": "2027-KYKYS-270020",
                "FireOutDateTime": None,
                "ContainmentDateTime": None,
                "InitialLatitude": 37.142473,
                "InitialLongitude": -83.61179,
            }
        },
        {
            "attributes": {
                "OBJECTID": 62914,
                "IncidentName": "Bras",
                "IncidentTypeCategory": "WF",
                "IncidentSize": 1688,
                "PercentContained": 100,
                "FireDiscoveryDateTime": 1792270800000,
                "ModifiedOnDateTime_dt": 1792621539194,
                "POOState": "US-MT",
                "POOCounty": "Park",
                "IrwinID": "{209FB86B-237A-4FF3-9BFA-3A1FC8D99647}",
                "UniqueFireIdentifier": "2026-MTFHA-000179",
                "FireOutDateTime": None,
                "ContainmentDateTime": 1792621539000,
                "InitialLatitude": 45.0,
                "InitialLongitude": -110.0,
            }
        },
        {
            "attributes": {
                "OBJECTID": 3,
                "IncidentName": "Old Out",
                "IncidentTypeCategory": "WF",
                "IncidentSize": 10,
                "PercentContained": 100,
                "FireDiscoveryDateTime": 1790000000000,
                "ModifiedOnDateTime_dt": 1790000000000,
                "POOState": "US-ID",
                "IrwinID": "{OLD}",
                "UniqueFireIdentifier": "2026-ID-1",
                "FireOutDateTime": 1791000000000,
                "ContainmentDateTime": None,
                "InitialLatitude": 40.0,
                "InitialLongitude": -100.0,
            }
        },
        {
            "attributes": {
                "OBJECTID": 65867,
                "IncidentName": "Capture",
                "IncidentTypeCategory": "WF",
                "IncidentSize": 115,
                "PercentContained": None,
                "FireDiscoveryDateTime": 1798437600000,
                "ModifiedOnDateTime_dt": 1798650692471,
                "POOState": "US-OK",
                "POOCounty": "Osage",
                "IrwinID": "{0AB5F884-C3B0-46F2-8005-639FF1C44458}",
                "UniqueFireIdentifier": "2026-OKOSA-003356",
                "FireOutDateTime": None,
                "ContainmentDateTime": None,
                "InitialLatitude": None,
                "InitialLongitude": None,
            },
            "geometry": {"x": -96.707382, "y": 36.781568},
        },
        {
            "attributes": {
                "OBJECTID": 4,
                "IncidentName": "RX Burn",
                "IncidentTypeCategory": "RX",
                "IncidentSize": 50,
                "InitialLatitude": 34.0,
                "InitialLongitude": -116.0,
            }
        },
        {
            "attributes": {
                "OBJECTID": 5,
                "IncidentName": "No coords",
                "IncidentTypeCategory": "WF",
                "IncidentSize": 5,
                "InitialLatitude": None,
                "InitialLongitude": None,
            }
        },
        {
            "attributes": {
                "OBJECTID": 610986,
                "IncidentName": "Niagara",
                "IncidentTypeCategory": "WF",
                "IncidentSize": None,
                "PercentContained": 30,
                "FireDiscoveryDateTime": 1798851325000,
                "ModifiedOnDateTime_dt": 1798900894200,
                "POOState": "US-NY",
                "POOCounty": "Niagara",
                "IrwinID": "{NIAGARA}",
                "UniqueFireIdentifier": "2027-ON-1",
                "FireOutDateTime": None,
                "ContainmentDateTime": None,
                "InitialLatitude": 43.25,
                "InitialLongitude": -79.08,
            }
        },
    ],
    "exceededTransferLimit": False,
}

BC_PAYLOAD = {
    "type": "FeatureCollection",
    "numberMatched": 4,
    "numberReturned": 4,
    "features": [
        {
            "type": "Feature",
            "id": "WHSE_LAND_AND_NATURAL_RESOURCE.PROT_CURRENT_FIRE_PNTS_SP.C40983",
            "geometry": {"type": "Point", "coordinates": [-121.8087, 50.9791]},
            "properties": {
                "FIRE_NUMBER": "C40983",
                "FIRE_YEAR": 2026,
                "RESPONSE_TYPE_DESC": "Full",
                "IGNITION_DATE": "2026-07-17Z",
                "FIRE_OUT_DATE": None,
                "FIRE_STATUS": "Under Control",
                "FIRE_CAUSE": "Lightning",
                "INCIDENT_NAME": "Pear Lake",
                "GEOGRAPHIC_DESCRIPTION": "E of Pear Lake",
                "LATITUDE": 50.9791,
                "LONGITUDE": -121.8087,
                "CURRENT_SIZE": 165909.4,
                "FIRE_URL": "https://wildfiresituation.nrs.gov.bc.ca/incidents?fireYear=2026&incidentNumber=C40983",
                "FIRE_OF_NOTE_IND": "Y",
                "FIRE_TYPE": "Fire",
                "OBJECTID": 100065702,
            },
        },
        {
            "type": "Feature",
            "id": "WHSE_LAND_AND_NATURAL_RESOURCE.PROT_CURRENT_FIRE_PNTS_SP.N1",
            "geometry": {"type": "Point", "coordinates": [-120.0, 49.0]},
            "properties": {
                "FIRE_NUMBER": "N1",
                "FIRE_STATUS": "Active",
                "IGNITION_DATE": "2026-08-01Z",
                "LATITUDE": None,
                "LONGITUDE": None,
                "INCIDENT_NAME": "Geometry Only",
                "CURRENT_SIZE": 10,
                "FIRE_URL": "http://insecure.example/fire",
                "FIRE_OF_NOTE_IND": "N",
                "FIRE_TYPE": "Fire",
                "OBJECTID": 2,
            },
        },
        {
            "type": "Feature",
            "id": "WHSE_LAND_AND_NATURAL_RESOURCE.PROT_CURRENT_FIRE_PNTS_SP.OUT1",
            "geometry": None,
            "properties": {
                "FIRE_NUMBER": "OUT1",
                "FIRE_STATUS": "Out",
                "IGNITION_DATE": "2026-07-01Z",
                "LATITUDE": 49.0,
                "LONGITUDE": -120.0,
                "CURRENT_SIZE": 5,
                "OBJECTID": 3,
            },
        },
        {
            "type": "Feature",
            "id": "WHSE_LAND_AND_NATURAL_RESOURCE.PROT_CURRENT_FIRE_PNTS_SP.BAD",
            "geometry": None,
            "properties": {
                "FIRE_NUMBER": "BAD",
                "FIRE_STATUS": "Active",
                "LATITUDE": None,
                "LONGITUDE": None,
                "OBJECTID": 4,
            },
        },
    ],
}

VIIRS_CSV = (
    "latitude,longitude,bright_ti4,scan,track,acq_date,acq_time,satellite,instrument,confidence,version,bright_ti5,frp,daynight\n"
    "43.65,-79.38,340.5,0.4,0.4,2027-01-02,1542,N,VIIRS,L,2.0NRT,300.1,1.2,D\n"
    "43.70,-79.40,350.0,0.4,0.4,2027-01-02,1545,N,VIIRS,H,2.0NRT,310.0,5.6,N\n"
    "bad,row,1,1,1,2027-01-02,1542,N,VIIRS,L,2.0NRT,1,1,D\n"
)

MODIS_CSV = (
    "latitude,longitude,brightness,scan,track,acq_date,acq_time,satellite,instrument,confidence,version,bright_t1,frp,daynight\n"
    "43.65,-79.38,312.5,1,1,2027-01-02,0315,Aqua,MODIS,80,6.1NRT,290.0,2.5,D\n"
)


def _ms_iso(ms):
    return datetime.fromtimestamp(float(ms) / 1000.0, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _fetcher(routes):
    """Routes: ordered list of (marker, value). Value may be an Exception."""
    calls = []

    def fetch(url, headers):
        calls.append((url, headers))
        for marker, value in routes:
            if marker in url:
                if isinstance(value, Exception):
                    raise value
                return value
        raise AssertionError(f"unexpected URL: {url}")

    return fetch, calls


def _store(routes, tmp_path, clock=NOW, **settings):
    store_mod = submodule("store")
    fetch, calls = _fetcher(routes)
    services = _services(tmp_path, **settings)
    store = store_mod.FireStore(services, fetcher=fetch, clock=lambda: clock)
    return store, calls


def _cli_handler(module, name):
    for item in module.plugin.extensions:
        if getattr(item, "name", None) == name and hasattr(item, "callback"):
            return item.callback
    raise AssertionError(f"CLI command not found: {name}")


class _FakeResponse:
    def __init__(self, payload):
        if isinstance(payload, bytes):
            self._body = payload
        elif isinstance(payload, str):
            self._body = payload.encode("utf-8")
        else:
            self._body = json.dumps(payload).encode("utf-8")

    def read(self, size=-1):
        return self._body if size is None or size < 0 else self._body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _route_urlopen(routes, captured=None):
    """Routes: ordered list of (marker, value). Value may be an Exception."""

    def fake_urlopen(request, timeout=None):
        if captured is not None:
            captured.append((request, timeout))
        for marker, value in routes:
            if marker in request.full_url:
                if isinstance(value, Exception):
                    raise value
                return _FakeResponse(value)
        raise AssertionError(f"unexpected URL: {request.full_url}")

    return fake_urlopen


# -- manifest / registration -------------------------------------------------


def test_manifest_tools_cli_and_config():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == ["fire_active", "fire_firms", "fire_status"]
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    for snippet in (
        "name: fire-watch",
        "label: Fire Watch",
        "kind: standalone",
        "version: 0.1.0",
        "author: Akita Labs",
        "license: MIT",
        "manifest_version: 2",
        'requires_hermes: ">=1.1.0"',
        "provides_hooks: []",
        "provides_middleware: []",
        "optional_env:",
        "- name: FIRMS_MAP_KEY",
        "firms_map_key:",
        "type: secret",
        "env: FIRMS_MAP_KEY",
        "request_timeout_seconds:",
        "default: 20",
        "tags:",
    ):
        assert snippet in text
    cli_names = sorted(
        item.name
        for item in module.plugin.extensions
        if getattr(item, "name", "").startswith("fire") and hasattr(item, "callback")
    )
    assert cli_names == ["fire", "fire active", "fire firms", "fire status"]
    assert (ROOT / "README.md").is_file()
    assert (ROOT / "LICENSE").is_file()
    assert (ROOT / ".gitignore").is_file()


# -- status / key handling ---------------------------------------------------


def test_status_configured_false_without_key(tmp_path, monkeypatch):
    monkeypatch.delenv("FIRMS_MAP_KEY", raising=False)
    store_mod = submodule("store")
    services = _services(tmp_path)
    result = store_mod.FireStore(services, clock=lambda: NOW).status()
    assert result["ok"] is True
    assert result["plugin"] == "fire-watch"
    assert result["checked_on"] == CHECKED_ON
    sources = result["sources"]
    assert sources["nifc"]["configured"] is True
    assert sources["bc"]["configured"] is True
    assert sources["nasa"]["configured"] is False
    assert sources["nasa"]["requires_key"] is True
    assert sources["nasa"]["key_source"] == "none"
    assert result["settings"]["firms_map_key_configured"] is False
    assert result["settings"]["firms_map_key_source"] == "none"
    assert result["limits"]["fire_active_limit_max"] == 50
    assert result["limits"]["fire_firms_days_max"] == 5
    assert result["limits"]["fire_firms_limit_max"] == 200
    assert result["settings"]["request_timeout_seconds"] == 20
    assert "EFFIS" in " ".join(result["notes"])
    assert "Token Required" in sources["nifc"]["last_check"]
    assert "Invalid API call" in json.dumps(sources["nasa"])


def test_status_key_from_settings_and_env_never_exposed(tmp_path, monkeypatch):
    monkeypatch.delenv("FIRMS_MAP_KEY", raising=False)
    store_mod = submodule("store")
    services = _services(tmp_path, firms_map_key=TEST_KEY)
    result = store_mod.FireStore(services, clock=lambda: NOW).status()
    assert result["sources"]["nasa"]["configured"] is True
    assert result["sources"]["nasa"]["key_source"] == "settings"
    assert result["settings"]["firms_map_key_source"] == "settings"
    assert TEST_KEY not in json.dumps(result)

    monkeypatch.setenv("FIRMS_MAP_KEY", "ENVKEY_SECRET_987")
    env_services = _services(tmp_path)
    env_result = store_mod.FireStore(env_services, clock=lambda: NOW).status()
    assert env_result["sources"]["nasa"]["configured"] is True
    assert env_result["sources"]["nasa"]["key_source"] == "env"
    assert "ENVKEY_SECRET_987" not in json.dumps(env_result)

    both = store_mod.FireStore(services, clock=lambda: NOW).status()
    assert both["sources"]["nasa"]["key_source"] == "settings"
    assert TEST_KEY not in json.dumps(both)
    assert "ENVKEY_SECRET_987" not in json.dumps(both)


# -- NIFC --------------------------------------------------------------------


def test_nifc_query_normalization_and_skips(tmp_path, monkeypatch):
    monkeypatch.delenv("FIRMS_MAP_KEY", raising=False)
    store, calls = _store([(NIFC_MARKER, NIFC_PAYLOAD)], tmp_path)
    result = store.active(source="nifc")
    url = calls[0][0]
    assert "where=IncidentTypeCategory%3D%27WF%27" in url
    assert "returnGeometry=true" in url
    assert "outSR=4326" in url
    assert "resultRecordCount=500" in url
    assert "f=json" in url
    assert "orderByFields=ModifiedOnDateTime_dt+DESC" in url or "orderByFields=ModifiedOnDateTime_dt%20DESC" in url
    assert result["ok"] is True
    assert result["source"] == "nifc"
    assert result["sources_succeeded"] == ["nifc"]
    assert result["count"] == 5
    assert result["total_before_limit"] == 5
    assert result["by_source"] == {"nifc": 5}
    meta = result["source_meta"]["nifc"]
    assert meta["received"] == 7
    assert meta["skipped"] == 2
    assert meta["geometry_fallback"] == 1
    assert meta["where"] == "IncidentTypeCategory='WF'"
    assert meta["truncated"] is False
    fires = result["fires"]
    by_id = {fire["id"]: fire for fire in fires}
    assert set(by_id) == {
        "2027-KYKYS-270020",
        "2026-MTFHA-000179",
        "2026-ID-1",
        "2026-OKOSA-003356",
        "2027-ON-1",
    }
    rices = by_id["2027-KYKYS-270020"]
    assert rices["source"] == "nifc"
    assert rices["kind"] == "incident"
    assert rices["name"] == "KYS - Rices Fork"
    assert rices["lat"] == 37.142473
    assert rices["lon"] == -83.61179
    assert rices["area_acres"] == 25
    assert rices["area_ha"] == 10.12
    assert rices["containment_percent"] is None
    assert rices["status"] == "active"
    assert rices["status_derived"] is True
    assert rices["discovered_at"] == _ms_iso(1798851325000)
    assert rices["updated_at"] == _ms_iso(1798900894200)
    assert rices["url"] is None
    assert rices["state"] == "US-KY"
    assert rices["county"] == "Knox"
    assert by_id["2026-MTFHA-000179"]["status"] == "contained"
    assert by_id["2026-MTFHA-000179"]["containment_percent"] == 100
    assert by_id["2026-ID-1"]["status"] == "out"
    fallback = by_id["2026-OKOSA-003356"]
    assert fallback["name"] == "Capture"
    assert fallback["lat"] == 36.781568
    assert fallback["lon"] == -96.707382
    assert fallback["area_acres"] == 115
    assert fallback["status"] == "active"
    niagara = by_id["2027-ON-1"]
    assert niagara["area_acres"] is None
    assert niagara["area_ha"] is None
    assert niagara["status"] == "active"
    assert niagara["containment_percent"] == 30
    assert "RX Burn" not in json.dumps(result)
    assert "No coords" not in json.dumps(result)


# -- BC ----------------------------------------------------------------------


def test_bc_query_normalization_and_url_allowlist(tmp_path, monkeypatch):
    monkeypatch.delenv("FIRMS_MAP_KEY", raising=False)
    store, calls = _store([(BC_MARKER, BC_PAYLOAD)], tmp_path)
    result = store.active(source="bc")
    url = calls[0][0]
    assert "CQL_FILTER=FIRE_STATUS%3C%3E%27Out%27" in url
    assert "outputFormat=application%2Fjson" in url
    assert "srsName=EPSG%3A4326" in url
    assert "typeNames=WHSE_LAND_AND_NATURAL_RESOURCE.PROT_CURRENT_FIRE_PNTS_SP" in url
    assert result["sources_succeeded"] == ["bc"]
    assert result["count"] == 2
    assert result["by_source"] == {"bc": 2}
    meta = result["source_meta"]["bc"]
    assert meta["received"] == 4
    assert meta["skipped"] == 2
    assert meta["truncated"] is False
    assert meta["number_matched"] == 4
    by_id = {fire["id"]: fire for fire in result["fires"]}
    pear = by_id["C40983"]
    assert pear["source"] == "bc"
    assert pear["kind"] == "incident"
    assert pear["name"] == "Pear Lake"
    assert pear["lat"] == 50.9791
    assert pear["lon"] == -121.8087
    assert pear["area_ha"] == 165909.4
    assert pear["area_acres"] == round(165909.4 * 2.471053814671653, 2)
    assert pear["containment_percent"] is None
    assert pear["status"] == "Under Control"
    assert pear["status_derived"] is False
    assert pear["discovered_at"] == "2026-07-17T00:00:00Z"
    assert pear["updated_at"] is None
    assert pear["url"].startswith("https://wildfiresituation.nrs.gov.bc.ca/incidents?")
    assert pear["fire_of_note"] is True
    assert pear["cause"] == "Lightning"
    assert pear["response_type"] == "Full"
    assert pear["description"] == "E of Pear Lake"
    geo = by_id["N1"]
    assert geo["lat"] == 49.0
    assert geo["lon"] == -120.0
    assert geo["url"] is None  # non-https host rejected
    assert geo["area_ha"] == 10
    assert geo["area_acres"] == round(10 * 2.471053814671653, 2)
    assert "OUT1" not in by_id
    assert "BAD" not in by_id


# -- FIRMS -------------------------------------------------------------------


def test_firms_missing_key_errors(tmp_path, monkeypatch):
    monkeypatch.delenv("FIRMS_MAP_KEY", raising=False)
    store_mod = submodule("store")
    tools = submodule("tools")
    store, calls = _store([], tmp_path)
    with pytest.raises(store_mod.FireError) as excinfo:
        store.firms(bbox="-80,43,-79,44")
    assert excinfo.value.reason == "missing_key"
    assert "FIRMS_MAP_KEY" in str(excinfo.value)
    assert calls == []

    with pytest.raises(store_mod.FireError) as excinfo:
        store.active(source="nasa", lat=43.65, lon=-79.38)
    assert excinfo.value.reason == "missing_key"

    services = _services(tmp_path)
    error = tools.firms(services, tools.FireFirmsParams(bbox="-80,43,-79,44"))
    assert isinstance(error, ToolError)
    assert error.details["reason"] == "missing_key"
    error = tools.active(services, tools.FireActiveParams(source="nasa", lat=43.65, lon=-79.38))
    assert isinstance(error, ToolError)
    assert error.details["reason"] == "missing_key"


def test_firms_viirs_csv_normalization_and_limit(tmp_path, monkeypatch):
    monkeypatch.delenv("FIRMS_MAP_KEY", raising=False)
    store, calls = _store(
        [(FIRMS_MARKER, VIIRS_CSV)],
        tmp_path,
        firms_map_key=TEST_KEY,
    )
    result = store.firms(bbox="-80,43,-79,44", days=2, limit=1)
    url, headers = calls[0]
    assert url == (
        "https://firms.modaps.eosdis.nasa.gov/api/area/csv/"
        f"{TEST_KEY}/VIIRS_SNPP_NRT/-80,43,-79,44/2"
    )
    assert headers["User-Agent"].startswith("EvaFireWatch/0.1")
    assert headers["Accept"].startswith("text/csv")
    assert result["ok"] is True
    assert result["source"] == "nasa"
    assert result["dataset"] == "VIIRS_SNPP_NRT"
    assert result["count"] == 1
    assert result["total_detections"] == 2
    assert result["truncated"] is True
    assert result["limit"] == 1
    assert result["query"] == {
        "bbox": [-80.0, 43.0, -79.0, 44.0],
        "days": 2,
        "dataset": "VIIRS_SNPP_NRT",
    }
    assert result["source_meta"]["rows"] == 3
    assert result["source_meta"]["skipped"] == 1
    assert result["source_meta"]["key_source"] == "settings"
    detection = result["detections"][0]  # newest 15:45 first
    assert detection["source"] == "nasa"
    assert detection["kind"] == "satellite_detection"
    assert detection["lat"] == 43.7
    assert detection["lon"] == -79.4
    assert detection["brightness"] == 350.0
    assert detection["confidence"] == "H"
    assert detection["frp"] == 5.6
    assert detection["discovered_at"] == "2027-01-02T15:45:00Z"
    assert detection["dataset"] == "VIIRS_SNPP_NRT"
    assert detection["satellite"] == "N"
    assert detection["instrument"] == "VIIRS"
    assert detection["daynight"] == "N"
    assert detection["area_acres"] is None
    assert detection["status"] is None
    assert TEST_KEY not in json.dumps(result)

    all_result = store.firms(bbox="-80,43,-79,44", limit=100)
    assert [d["confidence"] for d in all_result["detections"]] == ["H", "L"]
    assert all_result["truncated"] is False
    assert all_result["detections"][1]["discovered_at"] == "2027-01-02T15:42:00Z"


def test_firms_modis_csv_and_radius_bbox(tmp_path, monkeypatch):
    monkeypatch.delenv("FIRMS_MAP_KEY", raising=False)
    store_mod = submodule("store")
    store, calls = _store([(FIRMS_MARKER, MODIS_CSV)], tmp_path, firms_map_key=TEST_KEY)
    result = store.firms(dataset="MODIS_NRT", lat=43.65, lon=-79.38, radius_km=50)
    url = calls[0][0]
    assert "/MODIS_NRT/" in url
    # radius 50 km -> approx 0.452 deg lat, 0.621 deg lon at 43.65N
    expected = store_mod._bbox_from_radius(43.65, -79.38, 50)
    assert result["query"]["bbox"] == [expected[0], expected[1], expected[2], expected[3]]
    assert expected[1] < 43.65 < expected[3]
    assert expected[0] < -79.38 < expected[2]
    assert abs((expected[3] - expected[1]) - 0.9044) < 0.01
    assert result["count"] == 1
    det = result["detections"][0]
    assert det["dataset"] == "MODIS_NRT"
    assert det["brightness"] == 312.5
    assert det["confidence"] == 80
    assert det["frp"] == 2.5
    assert det["satellite"] == "Aqua"
    assert det["instrument"] == "MODIS"
    assert det["discovered_at"] == "2027-01-02T03:15:00Z"
    assert f"{TEST_KEY}" not in json.dumps(result)


def test_firms_validation_errors(tmp_path, monkeypatch):
    monkeypatch.delenv("FIRMS_MAP_KEY", raising=False)
    store_mod = submodule("store")
    store, calls = _store([(FIRMS_MARKER, VIIRS_CSV)], tmp_path, firms_map_key=TEST_KEY)
    bad_kwargs = [
        {"bbox": "-80,43,-79,44", "days": 0},
        {"bbox": "-80,43,-79,44", "days": 6},
        {"bbox": "-80,43,-79,44", "limit": 0},
        {"bbox": "-80,43,-79,44", "limit": 201},
        {"bbox": "-80,43,-79,44", "dataset": "VIIRS_NOAA20_NRT"},
        {"bbox": "-80,43,-79,44", "lat": 43.0, "lon": -79.0},
        {"bbox": "east,west,0,1"},
        {"bbox": "-80,43,-79"},
        {"bbox": "-80,43,44,-79"},  # west >= east
        {"bbox": "-80,-95,-79,44"},  # south out of range
        {"bbox": "179,43,-179,44"},  # crosses antimeridian
        {"lat": 43.65},
        {"lon": -79.38},
        {"lat": 43.65, "lon": -79.38, "radius_km": 0},
        {"lat": 43.65, "lon": -79.38, "radius_km": 1001},
    ]
    for kwargs in bad_kwargs:
        with pytest.raises(store_mod.FireError) as excinfo:
            store.firms(**kwargs)
        assert excinfo.value.reason == "invalid_arguments", kwargs
    assert calls == []


def test_firms_invalid_key_and_bad_payload(tmp_path, monkeypatch):
    monkeypatch.delenv("FIRMS_MAP_KEY", raising=False)
    store_mod = submodule("store")
    store, _ = _store([(FIRMS_MARKER, "Invalid MAP_KEY.\n")], tmp_path, firms_map_key=TEST_KEY)
    with pytest.raises(store_mod.FireError) as excinfo:
        store.firms(bbox="-80,43,-79,44")
    assert excinfo.value.reason == "invalid_key"
    assert TEST_KEY not in str(excinfo.value)

    for payload in ("<html>oops</html>", "latitude,longitude\n1,2\n", "   "):
        bad_store, _ = _store([(FIRMS_MARKER, payload)], tmp_path, firms_map_key=TEST_KEY)
        if payload.strip() == "":
            result = bad_store.firms(bbox="-80,43,-79,44")
            assert result["count"] == 0
            assert result["detections"] == []
            continue
        with pytest.raises(store_mod.FireError) as excinfo:
            bad_store.firms(bbox="-80,43,-79,44")
        assert excinfo.value.reason == "bad_upstream_response"


def test_firms_key_precedence_and_env(tmp_path, monkeypatch):
    monkeypatch.setenv("FIRMS_MAP_KEY", "ENVKEY_987654321")
    store, calls = _store([(FIRMS_MARKER, VIIRS_CSV)], tmp_path)
    result = store.firms(bbox="-80,43,-79,44")
    assert "/ENVKEY_987654321/" in calls[0][0]
    assert result["source_meta"]["key_source"] == "env"
    assert "ENVKEY_987654321" not in json.dumps(result)

    store2, calls2 = _store(
        [(FIRMS_MARKER, VIIRS_CSV)], tmp_path, firms_map_key="SETTINGKEY_123"
    )
    result2 = store2.firms(bbox="-80,43,-79,44")
    assert "/SETTINGKEY_123/" in calls2[0][0]
    assert "ENVKEY_987654321" not in calls2[0][0]
    assert result2["source_meta"]["key_source"] == "settings"


# -- fire_active combination -------------------------------------------------


def test_fire_active_all_skips_nasa_without_key_and_location(tmp_path, monkeypatch):
    monkeypatch.delenv("FIRMS_MAP_KEY", raising=False)
    routes = [(NIFC_MARKER, NIFC_PAYLOAD), (BC_MARKER, BC_PAYLOAD)]
    store, calls = _store(routes, tmp_path)
    result = store.active(source="all")
    assert result["sources_requested"] == ["nifc", "bc", "nasa"]
    assert result["sources_succeeded"] == ["nifc", "bc"]
    assert result["count"] == 7
    assert result["total_before_limit"] == 7
    assert result["by_source"] == {"nifc": 5, "bc": 2}
    assert result["skipped"] == [
        {
            "source": "nasa",
            "reason": "missing_key",
            "error": "firms_map_key / FIRMS_MAP_KEY not configured",
        }
    ]
    assert result["errors"] == []
    assert len(calls) == 2


def test_fire_active_all_with_key_but_no_location_skips_nasa(tmp_path, monkeypatch):
    monkeypatch.delenv("FIRMS_MAP_KEY", raising=False)
    routes = [(NIFC_MARKER, NIFC_PAYLOAD), (BC_MARKER, BC_PAYLOAD)]
    store, calls = _store(routes, tmp_path, firms_map_key=TEST_KEY)
    result = store.active(source="all")
    assert result["sources_succeeded"] == ["nifc", "bc"]
    assert result["skipped"] == [
        {
            "source": "nasa",
            "reason": "location_required",
            "error": "provide lat/lon/radius_km or use fire_firms",
        }
    ]
    assert len(calls) == 2


def test_fire_active_all_with_location_and_nasa(tmp_path, monkeypatch):
    monkeypatch.delenv("FIRMS_MAP_KEY", raising=False)
    routes = [
        (NIFC_MARKER, NIFC_PAYLOAD),
        (BC_MARKER, BC_PAYLOAD),
        (FIRMS_MARKER, VIIRS_CSV),
    ]
    store, calls = _store(routes, tmp_path, firms_map_key=TEST_KEY)
    result = store.active(source="all", lat=43.65, lon=-79.38, radius_km=100)
    assert result["sources_succeeded"] == ["nifc", "bc", "nasa"]
    assert result["skipped"] == []
    assert result["errors"] == []
    assert result["count"] == 3
    assert result["total_before_limit"] == 3
    assert result["by_source"] == {"nifc": 1, "nasa": 2}
    ids = [fire["id"] for fire in result["fires"]]
    assert ids[0] is None and ids[1] is None  # FIRMS detections (newest)
    assert ids[2] == "2027-ON-1"  # Niagara is within 100 km
    assert [fire["source"] for fire in result["fires"]] == ["nasa", "nasa", "nifc"]
    query = result["query"]
    assert query["lat"] == 43.65
    assert query["lon"] == -79.38
    assert query["radius_km"] == 100.0
    assert query["bbox"] == list(submodule("store")._bbox_from_radius(43.65, -79.38, 100))
    nasa_url = calls[2][0]
    assert f"/{TEST_KEY}/VIIRS_SNPP_NRT/" in nasa_url
    assert nasa_url.endswith("/1")
    assert TEST_KEY not in json.dumps(result)

    limited = store.active(source="all", lat=43.65, lon=-79.38, radius_km=100, limit=2)
    assert limited["count"] == 2
    assert limited["total_before_limit"] == 3
    assert limited["by_source"] == {"nasa": 2}
    assert [fire["source"] for fire in limited["fires"]] == ["nasa", "nasa"]


def test_fire_active_nasa_single_source_requires_location(tmp_path, monkeypatch):
    monkeypatch.delenv("FIRMS_MAP_KEY", raising=False)
    store_mod = submodule("store")
    store, calls = _store([(FIRMS_MARKER, VIIRS_CSV)], tmp_path, firms_map_key=TEST_KEY)
    with pytest.raises(store_mod.FireError) as excinfo:
        store.active(source="nasa")
    assert excinfo.value.reason == "invalid_arguments"
    assert calls == []
    result = store.active(source="nasa", lat=43.65, lon=-79.38, radius_km=50)
    assert result["sources_succeeded"] == ["nasa"]
    assert result["by_source"] == {"nasa": 2}
    assert result["count"] == 2
    assert result["query"]["radius_km"] == 50.0


def test_fire_active_source_errors_and_partial_success(tmp_path, monkeypatch):
    monkeypatch.delenv("FIRMS_MAP_KEY", raising=False)
    store_mod = submodule("store")
    store, _ = _store([(NIFC_MARKER, RuntimeError("nifc down")), (BC_MARKER, BC_PAYLOAD)], tmp_path)
    with pytest.raises(store_mod.FireError) as excinfo:
        store.active(source="nifc")
    assert excinfo.value.reason == "network"
    assert "RuntimeError" in str(excinfo.value)

    result = store.active(source="all")
    assert result["sources_succeeded"] == ["bc"]
    assert result["count"] == 2
    assert result["errors"] and result["errors"][0]["source"] == "nifc"
    assert "nifc" in result["errors"][0]["error"]
    assert any(item["source"] == "nasa" for item in result["skipped"])

    both_bad, _ = _store(
        [(NIFC_MARKER, RuntimeError("nifc down")), (BC_MARKER, RuntimeError("bc down"))],
        tmp_path,
    )
    with pytest.raises(store_mod.FireError) as excinfo:
        both_bad.active(source="all")
    assert excinfo.value.reason == "upstream"
    assert "fire active failed" in str(excinfo.value)

    invalid, _ = _store([], tmp_path)
    for bad in ("", "bogus", None, 5):
        with pytest.raises(store_mod.FireError) as excinfo:
            invalid.active(source=bad)
        assert excinfo.value.reason == "invalid_arguments"
    with pytest.raises(store_mod.FireError) as excinfo:
        invalid.active(source="nifc", lat=43.65)
    assert excinfo.value.reason == "invalid_arguments"
    with pytest.raises(store_mod.FireError) as excinfo:
        invalid.active(source="nifc", radius_km=25)
    assert excinfo.value.reason == "invalid_arguments"
    with pytest.raises(store_mod.FireError) as excinfo:
        invalid.active(source="nifc", limit=51)
    assert excinfo.value.reason == "invalid_arguments"


# -- tools -------------------------------------------------------------------


def test_tools_success_and_errors(tmp_path, monkeypatch):
    monkeypatch.delenv("FIRMS_MAP_KEY", raising=False)
    store_mod = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path, firms_map_key=TEST_KEY)
    routes = [
        (NIFC_MARKER, NIFC_PAYLOAD),
        (BC_MARKER, BC_PAYLOAD),
        (FIRMS_MARKER, VIIRS_CSV),
    ]
    monkeypatch.setattr(store_mod.urllib.request, "urlopen", _route_urlopen(routes))

    status = tools.status(services)
    assert status["plugin"] == "fire-watch"
    assert status["sources"]["nasa"]["configured"] is True
    active = tools.active(services, tools.FireActiveParams(source="all", limit=10))
    assert active["count"] == 7
    active_loc = tools.active(
        services,
        tools.FireActiveParams(source="all", lat=43.65, lon=-79.38, radius_km=100, limit=10),
    )
    assert active_loc["count"] == 3
    firms_result = tools.firms(
        services, tools.FireFirmsParams(bbox="-80,43,-79,44", days=1, limit=10)
    )
    assert firms_result["count"] == 2

    no_key_services = _services(tmp_path)
    error = tools.firms(no_key_services, tools.FireFirmsParams(bbox="-80,43,-79,44"))
    assert isinstance(error, ToolError)
    assert error.details["reason"] == "missing_key"

    def raise_fire(*args, **kwargs):
        raise store_mod.FireError("nifc: HTTP 503", reason="http")

    monkeypatch.setattr(store_mod.FireStore, "active", raise_fire)
    error = tools.active(services, tools.FireActiveParams())
    assert isinstance(error, ToolError)
    assert error.details["reason"] == "http"
    assert "HTTP 503" in error.message

    def raise_runtime(*args, **kwargs):
        raise RuntimeError("weird failure")

    monkeypatch.setattr(store_mod.FireStore, "firms", raise_runtime)
    error = tools.firms(services, tools.FireFirmsParams(bbox="-80,43,-79,44"))
    assert isinstance(error, ToolError)
    assert error.details["reason"] == "error"
    assert "RuntimeError" in error.message

    def raise_status(*args, **kwargs):
        raise RuntimeError("status boom")

    monkeypatch.setattr(store_mod.FireStore, "status", raise_status)
    error = tools.status(services)
    assert isinstance(error, ToolError)
    assert error.details["reason"] == "error"


def test_tools_schema_rejections():
    module = load_package()
    tools = submodule("tools")
    with pytest.raises(Exception):
        tools.FireActiveParams(source="bogus")
    with pytest.raises(Exception):
        tools.FireActiveParams(limit=5, extra_key=True)
    with pytest.raises(Exception):
        tools.FireFirmsParams(dataset="VIIRS_NOAA20_NRT")
    with pytest.raises(Exception):
        tools.FireFirmsParams(days="one")
    assert module.TOOLSET == "fire-watch"


# -- production transport ----------------------------------------------------


def test_production_urlopen_headers_timeout_and_payloads(tmp_path, monkeypatch):
    monkeypatch.delenv("FIRMS_MAP_KEY", raising=False)
    store_mod = submodule("store")
    services = _services(tmp_path, request_timeout_seconds=9, firms_map_key=TEST_KEY)
    store = store_mod.FireStore(services, clock=lambda: NOW)
    captured = []
    routes = [
        (NIFC_MARKER, NIFC_PAYLOAD),
        (BC_MARKER, BC_PAYLOAD),
        (FIRMS_MARKER, VIIRS_CSV),
    ]
    monkeypatch.setattr(
        store_mod.urllib.request, "urlopen", _route_urlopen(routes, captured)
    )
    nifc = store.active(source="nifc")
    assert nifc["count"] == 5
    request, timeout = captured[0]
    assert request.full_url.startswith(
        "https://services3.arcgis.com/T4QMspbfLg3qTGWY/arcgis/rest/services/"
        "WFIGS_Incident_Locations_Current/FeatureServer/0/query?"
    )
    assert request.get_header("User-agent").startswith("EvaFireWatch/0.1")
    assert request.get_header("Accept") == "application/json"
    assert request.get_method() == "GET"
    assert timeout == 9.0

    bc = store.active(source="bc")
    assert bc["count"] == 2
    bc_request, _ = captured[1]
    assert bc_request.full_url.startswith(
        "https://openmaps.gov.bc.ca/geo/pub/"
        "WHSE_LAND_AND_NATURAL_RESOURCE.PROT_CURRENT_FIRE_PNTS_SP/ows?"
    )
    assert bc_request.get_header("Accept") == "application/json"

    firms = store.firms(bbox="-80,43,-79,44")
    assert firms["count"] == 2
    firms_request, firms_timeout = captured[2]
    assert firms_request.full_url == (
        "https://firms.modaps.eosdis.nasa.gov/api/area/csv/"
        f"{TEST_KEY}/VIIRS_SNPP_NRT/-80,43,-79,44/1"
    )
    assert firms_request.get_header("User-agent").startswith("EvaFireWatch/0.1")
    assert firms_request.get_header("Accept").startswith("text/csv")
    assert firms_request.get_method() == "GET"
    assert firms_timeout == 9.0
    assert TEST_KEY not in json.dumps(firms)


def test_production_urlopen_error_mapping(tmp_path, monkeypatch):
    monkeypatch.delenv("FIRMS_MAP_KEY", raising=False)
    store_mod = submodule("store")
    services = _services(tmp_path, firms_map_key=TEST_KEY)
    store = store_mod.FireStore(services, clock=lambda: NOW)

    def http_503(request, timeout=None):
        raise urllib.error.HTTPError(request.full_url, 503, "Service Unavailable", None, None)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", http_503)
    with pytest.raises(store_mod.FireError) as excinfo:
        store.active(source="nifc")
    assert excinfo.value.reason == "http"
    assert "HTTP 503" in str(excinfo.value)

    def http_400(request, timeout=None):
        raise urllib.error.HTTPError(request.full_url, 400, "Bad Request", None, None)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", http_400)
    with pytest.raises(store_mod.FireError) as excinfo:
        store.firms(bbox="-80,43,-79,44")
    assert excinfo.value.reason == "invalid_key"
    assert TEST_KEY not in str(excinfo.value)

    def url_error(request, timeout=None):
        raise urllib.error.URLError("name resolution failed")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", url_error)
    with pytest.raises(store_mod.FireError) as excinfo:
        store.active(source="bc")
    assert excinfo.value.reason == "network"
    assert "network error (URLError)" in str(excinfo.value)

    def timeout_error(request, timeout=None):
        raise TimeoutError("timed out")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", timeout_error)
    with pytest.raises(store_mod.FireError) as excinfo:
        store.active(source="nifc")
    assert excinfo.value.reason == "network"

    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(b"<html>not json</html>"),
    )
    with pytest.raises(store_mod.FireError) as excinfo:
        store.active(source="nifc")
    assert excinfo.value.reason == "bad_upstream_response"
    assert "not valid JSON" in str(excinfo.value)

    monkeypatch.setattr(store_mod, "MAX_BODY_BYTES", 20)
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(NIFC_PAYLOAD),
    )
    with pytest.raises(store_mod.FireError) as excinfo:
        store.active(source="nifc")
    assert excinfo.value.reason == "too_large"


def test_injected_fetcher_errors_and_nifc_arcgis_error(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path)
    fetch, _ = _fetcher([(NIFC_MARKER, RuntimeError("boom"))])
    store = store_mod.FireStore(services, fetcher=fetch, clock=lambda: NOW)
    with pytest.raises(store_mod.FireError) as excinfo:
        store.active(source="nifc")
    assert excinfo.value.reason == "network"
    assert "RuntimeError" in str(excinfo.value)

    arcgis_error = {"error": {"code": 499, "message": "Token Required"}}
    store2, _ = _store([(NIFC_MARKER, arcgis_error)], tmp_path)
    with pytest.raises(store_mod.FireError) as excinfo:
        store2.active(source="nifc")
    assert excinfo.value.reason == "bad_upstream_response"
    assert "499" in str(excinfo.value)
    assert "Token Required" in str(excinfo.value)


# -- CLI ---------------------------------------------------------------------


def test_cli_commands_text_json_and_errors(tmp_path, monkeypatch):
    monkeypatch.delenv("FIRMS_MAP_KEY", raising=False)
    module = load_package()
    store_mod = submodule("store")
    services = _services(tmp_path)
    ctx = CliContext(plugin_id="fire-watch", services=services)

    root = _cli_handler(module, "fire")(ctx, {})
    assert root.status == 0
    assert "eva fire status" in root.text
    assert "eva fire active" in root.text
    assert "eva fire firms" in root.text

    status_payload = store_mod.FireStore(services, clock=lambda: NOW).status()
    monkeypatch.setattr(store_mod.FireStore, "status", lambda self: status_payload)
    text = _cli_handler(module, "fire status")(ctx, {})
    assert text.status == 0
    assert "Fire Watch:" in text.text
    assert "NASA FIRMS key not configured" in text.text
    as_json = _cli_handler(module, "fire status")(ctx, {"json": True})
    assert json.loads(as_json.text)["sources"]["nifc"]["configured"] is True

    nifc_active = store_mod.FireStore(
        services, fetcher=_fetcher([(NIFC_MARKER, NIFC_PAYLOAD)])[0], clock=lambda: NOW
    ).active(source="nifc")
    monkeypatch.setattr(
        store_mod.FireStore, "active", lambda self, **kwargs: nifc_active
    )
    text = _cli_handler(module, "fire active")(ctx, {"source": "nifc", "limit": 10})
    assert text.status == 0
    assert "Active fires (source=nifc)" in text.text
    assert "KYS - Rices Fork" in text.text
    assert "25 ac" in text.text
    assert "10.12 ha" in text.text
    as_json = _cli_handler(module, "fire active")(
        ctx, {"source": "nifc", "limit": 10, "json": True}
    )
    assert json.loads(as_json.text)["count"] == 5

    firms_payload = store_mod.FireStore(
        _services(tmp_path, firms_map_key=TEST_KEY),
        fetcher=_fetcher([(FIRMS_MARKER, VIIRS_CSV)])[0],
        clock=lambda: NOW,
    ).firms(bbox="-80,43,-79,44")
    seen_kwargs = {}

    def fake_firms(self, **kwargs):
        seen_kwargs.update(kwargs)
        return firms_payload

    monkeypatch.setattr(store_mod.FireStore, "firms", fake_firms)
    text = _cli_handler(module, "fire firms")(
        ctx,
        {
            "dataset": "VIIRS_SNPP_NRT",
            "bbox": "-80,43,-79,44",
            "days": 2,
            "limit": 25,
        },
    )
    assert text.status == 0
    assert seen_kwargs["bbox"] == "-80,43,-79,44"
    assert seen_kwargs["dataset"] == "VIIRS_SNPP_NRT"
    assert seen_kwargs["days"] == 2
    assert seen_kwargs["limit"] == 25
    assert "NASA FIRMS VIIRS_SNPP_NRT: 2 of 2" in text.text
    assert "FRP 5.6 MW" in text.text
    as_json = _cli_handler(module, "fire firms")(
        ctx,
        {"bbox": "-80,43,-79,44", "days": 1, "limit": 25, "json": True},
    )
    assert json.loads(as_json.text)["total_detections"] == 2

    def raise_missing(*args, **kwargs):
        raise store_mod.FireError("NASA FIRMS MAP_KEY not configured", reason="missing_key")

    monkeypatch.setattr(store_mod.FireStore, "firms", raise_missing)
    failed = _cli_handler(module, "fire firms")(
        ctx, {"bbox": "-80,43,-79,44", "days": 1, "limit": 10}
    )
    assert failed.status == 1
    assert failed.text.startswith("✗ ")
    assert "MAP_KEY" in failed.text

    def raise_runtime(*args, **kwargs):
        raise RuntimeError("weird failure")

    monkeypatch.setattr(store_mod.FireStore, "active", raise_runtime)
    failed = _cli_handler(module, "fire active")(ctx, {"source": "all", "limit": 10})
    assert failed.status == 1
    assert failed.text.startswith("✗ ")
    assert "RuntimeError" in failed.text

    def raise_status(*args, **kwargs):
        raise RuntimeError("status boom")

    monkeypatch.setattr(store_mod.FireStore, "status", raise_status)
    failed = _cli_handler(module, "fire status")(ctx, {})
    assert failed.status == 1
    assert failed.text.startswith("✗ ")
