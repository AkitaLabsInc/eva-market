"""Water Quality Desk: WQP stations/results/search, CLI and offline transport."""
from __future__ import annotations

import csv
import io
import json
import urllib.parse

import pytest
from hermes_sdk import CliContext, ToolError
from hermes_sdk.testing import FakeServices

from water_quality_desk_test_support import ROOT, load_package, submodule

STATION_GEOJSON = {
    "type": "FeatureCollection",
    "features": [
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [-77.0694221, 38.9023338]},
            "properties": {
                "ProviderName": "NWIS",
                "OrganizationIdentifier": "USGS-MD",
                "OrganizationFormalName": "USGS Maryland Water Science Center",
                "MonitoringLocationIdentifier": "USGS-01647595",
                "MonitoringLocationName": "POTOMAC RIVER AT KEY BRIDGE AT WASHINGTON, DC",
                "MonitoringLocationTypeName": "Stream",
                "ResolvedMonitoringLocationTypeName": "Stream",
                "HUCEightDigitCode": "02070010",
                "siteUrl": "https://waterqualitydata.us/provider/NWIS/USGS-MD/USGS-01647595/",
                "activityCount": "36",
                "resultCount": "1053",
                "StateName": "District of Columbia",
                "CountyName": "District of Columbia",
            },
        },
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [-77.06, 38.901]},
            "properties": {
                "ProviderName": "NWIS",
                "OrganizationIdentifier": "USGS-MD",
                "OrganizationFormalName": "USGS Maryland Water Science Center",
                "MonitoringLocationIdentifier": "USGS-01647596",
                "MonitoringLocationName": "Potomac near Key Bridge 2",
                "MonitoringLocationTypeName": "Stream",
                "siteUrl": "javascript:alert(1)",
                "activityCount": "1",
                "resultCount": "12",
                "StateName": "District of Columbia",
                "CountyName": "District of Columbia",
            },
        },
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [-77.10, 38.94]},
            "properties": {
                "ProviderName": "NWIS",
                "OrganizationIdentifier": "USGS-MD",
                "MonitoringLocationIdentifier": "USGS-01646500",
                "MonitoringLocationName": "POTOMAC RIVER NEAR WASH, DC LITTLE FALLS PUMP STA",
                "siteUrl": "https://waterqualitydata.us/provider/NWIS/USGS-MD/USGS-01646500/",
                "resultCount": "99999",
            },
        },
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [-77.0694221, 38.9023338]},
            "properties": {
                "MonitoringLocationIdentifier": "USGS-01647595",
                "MonitoringLocationName": "duplicate feature",
            },
        },
        {
            "type": "Feature",
            "geometry": None,
            "properties": {
                "MonitoringLocationIdentifier": "BAD-NO-GEOM",
                "MonitoringLocationName": "No geometry",
            },
        },
        "junk",
    ],
}

RESULT_FIELDS = [
    "OrganizationIdentifier",
    "OrganizationFormalName",
    "ActivityIdentifier",
    "ActivityTypeCode",
    "ActivityMediaName",
    "ActivityMediaSubdivisionName",
    "ActivityStartDate",
    "ActivityStartTime/Time",
    "ActivityStartTime/TimeZoneCode",
    "ActivityEndDate",
    "ActivityEndTime/Time",
    "ActivityEndTime/TimeZoneCode",
    "ActivityDepthHeightMeasure/MeasureValue",
    "ActivityDepthHeightMeasure/MeasureUnitCode",
    "ActivityDepthAltitudeReferencePointText",
    "ActivityTopDepthHeightMeasure/MeasureValue",
    "ActivityTopDepthHeightMeasure/MeasureUnitCode",
    "ActivityBottomDepthHeightMeasure/MeasureValue",
    "ActivityBottomDepthHeightMeasure/MeasureUnitCode",
    "ProjectIdentifier",
    "ActivityConductingOrganizationText",
    "MonitoringLocationIdentifier",
    "ActivityCommentText",
    "SampleAquifer",
    "HydrologicCondition",
    "HydrologicEvent",
    "SampleCollectionMethod/MethodIdentifier",
    "SampleCollectionMethod/MethodIdentifierContext",
    "SampleCollectionMethod/MethodName",
    "SampleCollectionEquipmentName",
    "ResultDetectionConditionText",
    "CharacteristicName",
    "ResultSampleFractionText",
    "ResultMeasureValue",
    "ResultMeasure/MeasureUnitCode",
    "MeasureQualifierCode",
    "ResultStatusIdentifier",
    "StatisticalBaseCode",
    "ResultValueTypeName",
    "ResultWeightBasisText",
    "ResultTimeBasisText",
    "ResultTemperatureBasisText",
    "ResultParticleSizeBasisText",
    "PrecisionValue",
    "ResultCommentText",
    "USGSPCode",
    "ResultDepthHeightMeasure/MeasureValue",
    "ResultDepthHeightMeasure/MeasureUnitCode",
    "ResultDepthAltitudeReferencePointText",
    "SubjectTaxonomicName",
    "SampleTissueAnatomyName",
    "ResultAnalyticalMethod/MethodIdentifier",
    "ResultAnalyticalMethod/MethodIdentifierContext",
    "ResultAnalyticalMethod/MethodName",
    "MethodDescriptionText",
    "LaboratoryName",
    "AnalysisStartDate",
    "ResultLaboratoryCommentText",
    "DetectionQuantitationLimitTypeName",
    "DetectionQuantitationLimitMeasure/MeasureValue",
    "DetectionQuantitationLimitMeasure/MeasureUnitCode",
    "PreparationStartDate",
    "ProviderName",
]


def _result_row(**overrides):
    row = {field: "" for field in RESULT_FIELDS}
    row.update(
        {
            "OrganizationIdentifier": "USGS-MD",
            "OrganizationFormalName": "USGS Maryland Water Science Center",
            "ActivityTypeCode": "Sample-Routine",
            "ActivityMediaName": "Water",
            "ActivityMediaSubdivisionName": "Surface Water",
            "MonitoringLocationIdentifier": "USGS-01647595",
            "CharacteristicName": "Nitrate",
            "ResultSampleFractionText": "Dissolved",
            "ResultMeasureValue": "1.15",
            "ResultMeasure/MeasureUnitCode": "mg/l as N",
            "ResultStatusIdentifier": "Accepted",
            "ProviderName": "NWIS",
        }
    )
    row.update(overrides)
    return row


RESULT_ROWS = [
    _result_row(ActivityStartDate="2020-12-07"),
    _result_row(
        ActivityStartDate="2020-12-07",
        ResultMeasureValue="5.09",
        **{"ResultMeasure/MeasureUnitCode": "mg/l asNO3"},
    ),
    _result_row(ActivityStartDate="2019-05-01", ResultMeasureValue="0.8"),
    _result_row(
        ActivityStartDate="2018-01-01",
        ResultMeasureValue="",
        ResultDetectionConditionText="Not Detected",
    ),
    _result_row(
        ActivityStartDate="2020-12-07",
        CharacteristicName="pH",
        ResultMeasureValue="7.4",
        **{"ResultMeasure/MeasureUnitCode": "std units"},
    ),
    _result_row(
        MonitoringLocationIdentifier="USGS-01647596",
        ActivityStartDate="2021-06-15",
        ResultMeasureValue="2.4",
    ),
]


def _csv_text(rows):
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=RESULT_FIELDS, lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({field: row.get(field, "") for field in RESULT_FIELDS})
    return buffer.getvalue()


def _parse_result_query(url):
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
    site_ids = set((query.get("siteid") or [""])[0].split(";"))
    char = (query.get("characteristicName") or [None])[0]
    lo = (query.get("startDateLo") or [None])[0]
    hi = (query.get("startDateHi") or [None])[0]

    def iso(value):
        if not value:
            return None
        month, day, year = value.split("-")
        return f"{year}-{month}-{day}"

    lo_iso, hi_iso = iso(lo), iso(hi)
    selected = []
    for row in RESULT_ROWS:
        if row["MonitoringLocationIdentifier"] not in site_ids:
            continue
        if char and row["CharacteristicName"] != char:
            continue
        date = row["ActivityStartDate"]
        if lo_iso and date < lo_iso:
            continue
        if hi_iso and date > hi_iso:
            continue
        selected.append(row)
    return _csv_text(selected)


def _route_result(url, headers):
    return _parse_result_query(url)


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


def _cli_handler(module, name):
    for item in module.plugin.extensions:
        if getattr(item, "name", None) == name and hasattr(item, "callback"):
            return item.callback
    raise AssertionError(f"CLI command not found: {name}")


class _FakeResponse:
    def __init__(self, payload):
        if isinstance(payload, (bytes, bytearray)):
            self._body = bytes(payload)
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


def test_manifest_tools_cli_and_config():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == [
        "water_quality_status",
        "wq_results",
        "wq_search",
        "wq_stations",
    ]
    assert all(tool.toolset == "water-quality-desk" for tool in module.plugin.tools)
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: water-quality-desk" in text
    assert "kind: standalone" in text
    assert "version: 0.1.0" in text
    assert "manifest_version: 2" in text
    assert "provides_hooks: []" in text
    assert "provides_middleware: []" in text
    assert "  request_timeout_seconds:" in text
    cli_names = sorted(
        item.name
        for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == [
        "water-quality",
        "water-quality results",
        "water-quality search",
        "water-quality stations",
        "water-quality status",
    ]


def test_status_sources_and_caveats_no_network(tmp_path):
    store_mod = submodule("store")
    calls = []

    def fetch(url, headers):
        calls.append(url)
        raise AssertionError("status must not fetch")

    store = store_mod.WaterQualityStore(
        _services(tmp_path, request_timeout_seconds=33), fetcher=fetch, clock=lambda: 0
    )
    result = store.status()
    assert result["ok"] is True
    assert result["plugin"] == "water-quality-desk"
    assert result["version"] == "0.1.0"
    assert result["verified_at"] == "2027-01-02"
    assert result["settings"] == {"request_timeout_seconds": 33}
    assert result["limits"]["radius_m_max"] == 25000
    assert result["limits"]["limit_max"] == 25
    assert result["limits"]["request_timeout_seconds"] == 33
    sources = result["sources"]
    assert sources["wqp"]["status"] == "verified"
    assert "406" in sources["wqp"]["notes"]
    assert "geojson" in sources["wqp"]["formats"]["station"]
    assert "csv" in sources["wqp"]["formats"]["result"]
    assert sources["usgs_ogc"]["status"] == "not_used"
    assert sources["wqx3_beta"]["status"] == "link_only"
    caveats = " ".join(result["caveats"])
    assert "unscreened" in caveats
    assert "Sampling dates vary" in caveats
    assert "drinking-water compliance" in caveats
    assert "advisories" in caveats
    assert any("prevail" in line for line in result["disclaimers"])
    assert calls == []


def test_stations_bbox_radius_filter_sort_and_normalization(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"data/Station/search": STATION_GEOJSON})
    store = store_mod.WaterQualityStore(_services(tmp_path), fetcher=fetch, clock=lambda: 0)

    result = store.stations(lat=38.90, lon=-77.05, radius_m=5000, limit=10)
    assert result["ok"] is True
    assert result["source"] == "Water Quality Portal (WQP)"
    assert result["query"]["radius_m"] == 5000
    assert result["retrieved"] == 6
    assert result["total_in_radius"] == 2
    assert result["truncated"] is False
    assert result["count"] == 2
    station_ids = [item["site_id"] for item in result["stations"]]
    assert station_ids == ["USGS-01647596", "USGS-01647595"]
    near = result["stations"][0]
    assert near["name"] == "Potomac near Key Bridge 2"
    assert near["organization"] == "USGS-MD"
    assert near["lat"] == 38.901 and near["lon"] == -77.06
    assert near["county"] == "District of Columbia"
    assert near["state"] == "District of Columbia"
    assert near["url"] == "https://www.waterqualitydata.us/provider/NWIS/USGS-MD/USGS-01647596/"
    assert near["result_count"] == 12
    assert near["activity_count"] == 1
    assert 0.5 < near["distance_km"] < 1.5
    key = result["stations"][1]
    assert key["name"] == "POTOMAC RIVER AT KEY BRIDGE AT WASHINGTON, DC"
    assert key["url"] == "https://waterqualitydata.us/provider/NWIS/USGS-MD/USGS-01647595/"
    assert key["result_count"] == 1053
    assert key["activity_count"] == 36
    assert key["type"] == "Stream"
    assert key["provider"] == "NWIS"
    assert 1.0 < key["distance_km"] < 2.5

    url, headers = calls[0]
    parsed = urllib.parse.urlsplit(url)
    assert parsed.scheme == "https"
    assert parsed.netloc == "www.waterqualitydata.us"
    assert parsed.path == "/data/Station/search"
    query = urllib.parse.parse_qs(parsed.query)
    west, south, east, north = store_mod._bbox(38.90, -77.05, 5000.0)
    assert query["bBox"] == [f"{west:.6f},{south:.6f},{east:.6f},{north:.6f}"]
    assert query["mimeType"] == ["geojson"]
    assert query["zip"] == ["no"]
    assert "characteristicName" not in query
    assert headers["User-Agent"].startswith("EvaWaterQualityDesk/0.1")
    assert "application/geo+json" in headers["Accept"]

    # Characteristic filter + limit truncation.
    fetch2, calls2 = _fetcher({"data/Station/search": STATION_GEOJSON})
    store2 = store_mod.WaterQualityStore(_services(tmp_path), fetcher=fetch2, clock=lambda: 0)
    limited = store2.stations(
        lat=38.90, lon=-77.05, radius_m=5000, characteristic="  Nitrate  ", limit=1
    )
    assert limited["count"] == 1
    assert limited["total_in_radius"] == 2
    assert limited["truncated"] is True
    assert limited["query"]["characteristic"] == "Nitrate"
    assert limited["stations"][0]["site_id"] == "USGS-01647596"
    query2 = urllib.parse.parse_qs(urllib.parse.urlsplit(calls2[0][0]).query)
    assert query2["characteristicName"] == ["Nitrate"]

    # Empty feature list is honest.
    fetch3, _ = _fetcher({"data/Station/search": {"type": "FeatureCollection", "features": []}})
    store3 = store_mod.WaterQualityStore(_services(tmp_path), fetcher=fetch3, clock=lambda: 0)
    empty = store3.stations(lat=38.90, lon=-77.05)
    assert empty["count"] == 0
    assert empty["total_in_radius"] == 0
    assert empty["stations"] == []


def test_stations_validation_and_errors(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"data/Station/search": STATION_GEOJSON})
    store = store_mod.WaterQualityStore(_services(tmp_path), fetcher=fetch, clock=lambda: 0)
    cases = [
        ({"lat": 91.0, "lon": -77.05, "radius_m": 5000}, "invalid_location"),
        ({"lat": 38.9, "lon": 181.0, "radius_m": 5000}, "invalid_location"),
        ({"lat": 38.9, "lon": -77.05, "radius_m": 0}, "invalid_location"),
        ({"lat": 38.9, "lon": -77.05, "radius_m": 25001}, "invalid_location"),
        ({"lat": "bad", "lon": -77.05, "radius_m": 5000}, "invalid_location"),
        ({"lat": 38.9, "lon": -77.05, "radius_m": 5000, "characteristic": "x" * 121}, "invalid_characteristic"),
    ]
    for kwargs, expected in cases:
        with pytest.raises(store_mod.WQError) as info:
            store.stations(**kwargs)
        assert info.value.reason == expected
    assert calls == []

    fetch_bad, _ = _fetcher({"data/Station/search": "not json"})
    store_bad = store_mod.WaterQualityStore(_services(tmp_path), fetcher=fetch_bad, clock=lambda: 0)
    with pytest.raises(store_mod.WQError) as info:
        store_bad.stations(lat=38.9, lon=-77.05)
    assert info.value.reason == "bad_upstream_response"

    fetch_shape, _ = _fetcher({"data/Station/search": {"type": "FeatureCollection"}})
    store_shape = store_mod.WaterQualityStore(_services(tmp_path), fetcher=fetch_shape, clock=lambda: 0)
    with pytest.raises(store_mod.WQError) as info:
        store_shape.stations(lat=38.9, lon=-77.05)
    assert info.value.reason == "bad_upstream_response"


def test_results_csv_parsing_sort_limit_and_url(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"data/Result/search": _route_result})
    store = store_mod.WaterQualityStore(_services(tmp_path), fetcher=fetch, clock=lambda: 0)

    result = store.results(
        site_id=" USGS-01647595 ",
        characteristic="Nitrate",
        start_date="2020-01-01",
        end_date="2020-12-31",
        limit=2,
    )
    assert result["ok"] is True
    assert result["site_id"] == "USGS-01647595"
    assert result["retrieved"] == 2
    assert result["truncated"] is False
    assert result["count"] == 2
    assert {item["value"] for item in result["results"]} == {"1.15", "5.09"}
    first = result["results"][0]
    assert first["site_id"] == "USGS-01647595"
    assert first["date"] == "2020-12-07"
    assert first["characteristic"] == "Nitrate"
    assert first["unit"] in ("mg/l as N", "mg/l asNO3")
    assert first["result_status"] == "Accepted"
    assert first["organization"] == "USGS-MD"
    assert first["provider"] == "NWIS"
    assert first["fraction"] == "Dissolved"
    assert first["media"] == "Water"
    assert first["activity_type"] == "Sample-Routine"
    assert first["url"] == "https://www.waterqualitydata.us/provider/NWIS/USGS-MD/USGS-01647595/"
    assert result["query"]["start_date"] == "2020-01-01"
    assert result["query"]["end_date"] == "2020-12-31"

    url, headers = calls[0]
    parsed = urllib.parse.urlsplit(url)
    assert parsed.netloc == "www.waterqualitydata.us"
    assert parsed.path == "/data/Result/search"
    query = urllib.parse.parse_qs(parsed.query)
    assert query == {
        "siteid": ["USGS-01647595"],
        "mimeType": ["csv"],
        "zip": ["no"],
        "sorted": ["no"],
        "characteristicName": ["Nitrate"],
        "startDateLo": ["01-01-2020"],
        "startDateHi": ["12-31-2020"],
    }
    assert headers["Accept"] == "text/csv"
    assert headers["User-Agent"].startswith("EvaWaterQualityDesk/0.1")

    # Full site history: newest first, truncated flag, Not Detected row keeps null value.
    full = store.results(site_id="USGS-01647595", characteristic="Nitrate", limit=10)
    assert full["retrieved"] == 4
    assert full["truncated"] is False
    assert full["count"] == 4
    assert [item["date"] for item in full["results"]] == [
        "2020-12-07",
        "2020-12-07",
        "2019-05-01",
        "2018-01-01",
    ]
    not_detected = full["results"][-1]
    assert not_detected["value"] is None
    assert not_detected["detection_condition"] == "Not Detected"

    capped = store.results(site_id="USGS-01647595", characteristic="Nitrate", limit=2)
    assert capped["retrieved"] == 4
    assert capped["truncated"] is True
    assert capped["count"] == 2
    assert len(capped["results"]) == 2


def test_results_validation_and_csv_errors(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"data/Result/search": _route_result})
    store = store_mod.WaterQualityStore(_services(tmp_path), fetcher=fetch, clock=lambda: 0)

    cases = [
        ({"site_id": ""}, "invalid_site_id"),
        ({"site_id": "   "}, "invalid_site_id"),
        ({"site_id": "bad site!!"}, "invalid_site_id"),
        ({"site_id": "USGS-01647595", "start_date": "01-01-2020"}, "invalid_date"),
        ({"site_id": "USGS-01647595", "end_date": "2020-13-01"}, "invalid_date"),
        ({"site_id": "USGS-01647595", "start_date": "2021-01-01", "end_date": "2020-01-01"}, "invalid_date"),
        ({"site_id": "USGS-01647595", "characteristic": "x" * 121}, "invalid_characteristic"),
    ]
    for kwargs, expected in cases:
        with pytest.raises(store_mod.WQError) as info:
            store.results(**kwargs)
        assert info.value.reason == expected
    assert calls == []

    # Header-only CSV is a valid empty result.
    fetch_empty, _ = _fetcher({"data/Result/search": _csv_text([])})
    store_empty = store_mod.WaterQualityStore(
        _services(tmp_path), fetcher=fetch_empty, clock=lambda: 0
    )
    empty = store_empty.results(site_id="USGS-01647595")
    assert empty["count"] == 0
    assert empty["retrieved"] == 0
    assert empty["results"] == []

    # Missing columns -> bad_upstream_response.
    fetch_bad, _ = _fetcher({"data/Result/search": "a,b,c\n1,2,3\n"})
    store_bad = store_mod.WaterQualityStore(_services(tmp_path), fetcher=fetch_bad, clock=lambda: 0)
    with pytest.raises(store_mod.WQError) as info:
        store_bad.results(site_id="USGS-01647595")
    assert info.value.reason == "bad_upstream_response"

    fetch_blank, _ = _fetcher({"data/Result/search": ""})
    store_blank = store_mod.WaterQualityStore(_services(tmp_path), fetcher=fetch_blank, clock=lambda: 0)
    with pytest.raises(store_mod.WQError) as info:
        store_blank.results(site_id="USGS-01647595")
    assert info.value.reason == "bad_upstream_response"


def test_search_combines_nearest_stations_and_results(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(
        {"data/Station/search": STATION_GEOJSON, "data/Result/search": _route_result}
    )
    store = store_mod.WaterQualityStore(_services(tmp_path), fetcher=fetch, clock=lambda: 0)

    result = store.search(
        lat=38.90, lon=-77.05, radius_m=5000, characteristic="Nitrate", limit=10
    )
    assert result["ok"] is True
    assert result["station_count"] == 2
    assert result["total_in_radius"] == 2
    assert result["truncated"] is False
    assert result["result_count"] == 5
    assert result["result_retrieved"] == 5
    assert result["result_truncated"] is False
    assert "result_error" not in result
    result_query = result["result_query"]
    assert result_query["site_ids"] == ["USGS-01647596", "USGS-01647595"]
    assert result_query["characteristic"] == "Nitrate"
    assert result["results"][0]["site_id"] == "USGS-01647596"
    assert result["results"][0]["date"] == "2021-06-15"
    assert result["results"][1]["date"] == "2020-12-07"

    assert len(calls) == 2
    result_url = calls[1][0]
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(result_url).query)
    assert query["siteid"] == ["USGS-01647596;USGS-01647595"]
    assert query["characteristicName"] == ["Nitrate"]
    assert query["mimeType"] == ["csv"]
    assert query["zip"] == ["no"]
    assert query["sorted"] == ["no"]
    assert "startDateLo" not in query

    # Without characteristic: stations only, no result request.
    fetch2, calls2 = _fetcher(
        {"data/Station/search": STATION_GEOJSON, "data/Result/search": _route_result}
    )
    store2 = store_mod.WaterQualityStore(_services(tmp_path), fetcher=fetch2, clock=lambda: 0)
    stations_only = store2.search(lat=38.90, lon=-77.05, radius_m=5000)
    assert stations_only["station_count"] == 2
    assert stations_only["result_count"] == 0
    assert stations_only["results"] == []
    assert "result_query" not in stations_only
    assert "pass a characteristic" in stations_only["note"]
    assert len(calls2) == 1

    # Result failure degrades: stations still returned with result_error.
    fetch3, calls3 = _fetcher(
        {"data/Station/search": STATION_GEOJSON, "data/Result/search": "not a csv"}
    )
    store3 = store_mod.WaterQualityStore(_services(tmp_path), fetcher=fetch3, clock=lambda: 0)
    degraded = store3.search(
        lat=38.90, lon=-77.05, radius_m=5000, characteristic="Nitrate", limit=10
    )
    assert degraded["station_count"] == 2
    assert degraded["result_count"] == 0
    assert "result_error" in degraded
    assert "missing expected columns" in degraded["result_error"]
    assert "official advisories prevail" in degraded["note"]
    assert len(calls3) == 2

    # No stations -> no result call, honest note.
    fetch4, calls4 = _fetcher(
        {
            "data/Station/search": {"type": "FeatureCollection", "features": []},
            "data/Result/search": _route_result,
        }
    )
    store4 = store_mod.WaterQualityStore(_services(tmp_path), fetcher=fetch4, clock=lambda: 0)
    none = store4.search(
        lat=38.90, lon=-77.05, radius_m=5000, characteristic="Nitrate", limit=10
    )
    assert none["station_count"] == 0
    assert none["result_count"] == 0
    assert "No WQP stations" in none["note"]
    assert len(calls4) == 1

    # Stations found but result CSV is header-only: honest note, not "nearest results".
    fetch5, calls5 = _fetcher(
        {
            "data/Station/search": STATION_GEOJSON,
            "data/Result/search": _csv_text([]),
        }
    )
    store5 = store_mod.WaterQualityStore(_services(tmp_path), fetcher=fetch5, clock=lambda: 0)
    no_rows = store5.search(
        lat=38.90, lon=-77.05, radius_m=5000, characteristic="Nitrate", limit=10
    )
    assert no_rows["station_count"] == 2
    assert no_rows["result_count"] == 0
    assert no_rows["result_retrieved"] == 0
    assert "returned no 'Nitrate' sample results" in no_rows["note"]
    assert len(calls5) == 2


def test_default_urllib_path_offline(tmp_path, monkeypatch):
    store_mod = submodule("store")
    captured = {}
    payload = {"body": json.dumps(STATION_GEOJSON).encode("utf-8")}

    def fake_urlopen(request, timeout=None):
        captured["url"] = request.full_url
        captured["headers"] = {key.lower(): value for key, value in request.header_items()}
        captured["timeout"] = timeout
        captured["method"] = request.get_method()
        return _FakeResponse(payload["body"])

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    store = store_mod.WaterQualityStore(
        _services(tmp_path, request_timeout_seconds=41), clock=lambda: 0
    )
    result = store.stations(lat=38.90, lon=-77.05, radius_m=5000, limit=1)
    assert result["count"] == 1
    assert captured["url"].startswith("https://www.waterqualitydata.us/data/Station/search?")
    assert captured["headers"]["user-agent"].startswith("EvaWaterQualityDesk/0.1")
    assert "application/geo+json" in captured["headers"]["accept"]
    assert captured["timeout"] == 41.0
    assert captured["method"] == "GET"

    # Same transport boundary serves CSV results.
    payload["body"] = _csv_text(RESULT_ROWS[:1]).encode("utf-8")
    csv_result = store.results(site_id="USGS-01647595", characteristic="Nitrate", limit=5)
    assert csv_result["count"] == 1
    assert captured["url"].startswith("https://www.waterqualitydata.us/data/Result/search?")
    assert captured["headers"]["accept"] == "text/csv"

    def http_error(request, timeout=None):
        raise store_mod.urllib.error.HTTPError(request.full_url, 400, "bad request", {}, None)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", http_error)
    with pytest.raises(store_mod.WQError) as info:
        store.stations(lat=38.90, lon=-77.05)
    assert info.value.reason == "http" and "HTTP 400" in str(info.value)

    def url_error(request, timeout=None):
        raise store_mod.urllib.error.URLError("no route")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", url_error)
    with pytest.raises(store_mod.WQError) as info:
        store.stations(lat=38.90, lon=-77.05)
    assert info.value.reason == "network"

    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(b"not json"),
    )
    with pytest.raises(store_mod.WQError) as info:
        store.stations(lat=38.90, lon=-77.05)
    assert info.value.reason == "bad_upstream_response"

    monkeypatch.setattr(store_mod, "MAX_BODY_BYTES", 10)
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(STATION_GEOJSON),
    )
    with pytest.raises(store_mod.WQError) as info:
        store.stations(lat=38.90, lon=-77.05)
    assert info.value.reason == "too_large"


def test_tool_handlers_toolerror_and_params_validation(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    services = _services(tmp_path)

    bad_site = tools_mod.results(
        services, tools_mod.ResultsParams(site_id="bad site!!")
    )
    assert isinstance(bad_site, ToolError)
    assert bad_site.details["reason"] == "invalid_site_id"

    bad_date = tools_mod.results(
        services, tools_mod.ResultsParams(site_id="USGS-01647595", start_date="01-01-2020")
    )
    assert isinstance(bad_date, ToolError)
    assert bad_date.details["reason"] == "invalid_date"

    def boom(self, *args, **kwargs):
        raise store_mod.WQError("WQP: HTTP 503.", reason="http")

    monkeypatch.setattr(store_mod.WaterQualityStore, "stations", boom)
    failed = tools_mod.stations(
        services, tools_mod.StationsParams(lat=38.9, lon=-77.05)
    )
    assert isinstance(failed, ToolError)
    assert failed.details["reason"] == "http"
    assert "503" in str(failed.message)

    def boom_search(self, *args, **kwargs):
        raise store_mod.WQError("lat must be within -90..90.", reason="invalid_location")

    monkeypatch.setattr(store_mod.WaterQualityStore, "search", boom_search)
    failed_search = tools_mod.search(
        services, tools_mod.SearchParams(lat=38.9, lon=-77.05)
    )
    assert isinstance(failed_search, ToolError)
    assert failed_search.details["reason"] == "invalid_location"

    def kaboom(self, *args, **kwargs):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(store_mod.WaterQualityStore, "results", kaboom)
    generic = tools_mod.results(
        services, tools_mod.ResultsParams(site_id="USGS-01647595")
    )
    assert isinstance(generic, ToolError)
    assert generic.details["reason"] == "error"
    assert "RuntimeError" in str(generic.message)

    status_ok = tools_mod.status(services)
    assert isinstance(status_ok, dict) and status_ok["ok"] is True

    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        tools_mod.StationsParams()
    with pytest.raises(ValidationError):
        tools_mod.StationsParams(lat=91.0, lon=0.0)
    with pytest.raises(ValidationError):
        tools_mod.StationsParams(lat=0.0, lon=0.0, radius_m=25001)
    with pytest.raises(ValidationError):
        tools_mod.StationsParams(lat=0.0, lon=0.0, limit=26)
    with pytest.raises(ValidationError):
        tools_mod.ResultsParams(site_id="")
    with pytest.raises(ValidationError):
        tools_mod.ResultsParams(site_id="USGS-01647595", extra_key="nope")
    assert tools_mod.StationsParams(lat=38.9, lon=-77.05).radius_m == 5000
    assert tools_mod.StationsParams(lat=38.9, lon=-77.05).limit == 10
    assert tools_mod.ResultsParams(site_id="USGS-01647595").limit == 10


def test_cli_commands_and_error_exit(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    services = _services(tmp_path)
    ctx = CliContext(plugin_id="water-quality-desk", services=services)

    root_cmd = _cli_handler(module, "water-quality")
    root_result = root_cmd(ctx, {})
    assert root_result.status == 0
    assert "Usage: eva water-quality status" in root_result.text

    status_cmd = _cli_handler(module, "water-quality status")
    plain = status_cmd(ctx, {})
    assert plain.status == 0
    assert "wqp: verified" in plain.text
    assert "usgs_ogc: not_used" in plain.text
    as_json = status_cmd(ctx, {"json": True})
    assert json.loads(as_json.text)["verified_at"] == "2027-01-02"

    def fake_request_text(self, source, url, params=None, *, accept="application/json"):
        query = dict(params or [])
        if url.endswith("/data/Station/search"):
            return json.dumps(STATION_GEOJSON)
        if url.endswith("/data/Result/search"):
            rebuilt = url + "?" + urllib.parse.urlencode(params or [])
            return _parse_result_query(rebuilt)
        raise AssertionError(url)

    monkeypatch.setattr(store_mod.WaterQualityStore, "_request_text", fake_request_text)

    stations_cmd = _cli_handler(module, "water-quality stations")
    stations_plain = stations_cmd(
        ctx,
        {
            "lat": 38.90,
            "lon": -77.05,
            "radius_m": 5000,
            "characteristic": "Nitrate",
            "limit": 2,
            "json": False,
        },
    )
    assert stations_plain.status == 0
    assert "USGS-01647596" in stations_plain.text
    assert "Potomac near Key Bridge 2" in stations_plain.text
    stations_json = stations_cmd(
        ctx,
        {
            "lat": 38.90,
            "lon": -77.05,
            "radius_m": 5000,
            "characteristic": None,
            "limit": 2,
            "json": True,
        },
    )
    assert json.loads(stations_json.text)["count"] == 2
    bad_stations = stations_cmd(
        ctx,
        {
            "lat": None,
            "lon": -77.05,
            "radius_m": 5000,
            "characteristic": None,
            "limit": 2,
            "json": False,
        },
    )
    assert bad_stations.status == 1 and bad_stations.text.startswith("✗")
    assert "invalid_location" not in bad_stations.text or "lat" in bad_stations.text

    results_cmd = _cli_handler(module, "water-quality results")
    results_plain = results_cmd(
        ctx,
        {
            "site_id": "USGS-01647595",
            "characteristic": "Nitrate",
            "start_date": "2020-01-01",
            "end_date": "2020-12-31",
            "limit": 5,
            "json": False,
        },
    )
    assert results_plain.status == 0
    assert "USGS-01647595" in results_plain.text
    assert "Nitrate" in results_plain.text
    assert "1.15" in results_plain.text
    results_json = results_cmd(
        ctx,
        {
            "site_id": "USGS-01647595",
            "characteristic": "Nitrate",
            "start_date": None,
            "end_date": None,
            "limit": 2,
            "json": True,
        },
    )
    payload = json.loads(results_json.text)
    assert payload["retrieved"] == 4
    assert payload["truncated"] is True
    bad_results = results_cmd(
        ctx,
        {
            "site_id": "bad site!!",
            "characteristic": None,
            "start_date": None,
            "end_date": None,
            "limit": 5,
            "json": False,
        },
    )
    assert bad_results.status == 1 and bad_results.text.startswith("✗")

    search_cmd = _cli_handler(module, "water-quality search")
    search_plain = search_cmd(
        ctx,
        {
            "lat": 38.90,
            "lon": -77.05,
            "radius_m": 5000,
            "characteristic": "Nitrate",
            "limit": 5,
            "json": False,
        },
    )
    assert search_plain.status == 0
    assert "2 station(s)" in search_plain.text
    assert "5 result(s)" in search_plain.text
    search_json = search_cmd(
        ctx,
        {
            "lat": 38.90,
            "lon": -77.05,
            "radius_m": 5000,
            "characteristic": "Nitrate",
            "limit": 5,
            "json": True,
        },
    )
    assert json.loads(search_json.text)["result_count"] == 5
