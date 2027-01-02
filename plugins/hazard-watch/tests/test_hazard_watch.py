"""Hazard Watch: manifests, normalization, dedupe, partial failures, CLI (offline)."""
from __future__ import annotations

import json
import os
import urllib.parse
from datetime import UTC, datetime, timedelta

import pytest
from hermes_sdk import CliContext, ToolError
from hermes_sdk.testing import FakeServices

from hazard_watch_test_support import ROOT, load_package, submodule

NOW = 1_800_000_000

NWS_PAYLOAD = {
    "type": "FeatureCollection",
    "features": [
        {
            "id": "https://api.weather.gov/alerts/urn:1",
            "properties": {
                "id": "urn:1",
                "status": "actual",
                "messageType": "Alert",
                "event": "Heat Advisory",
                "headline": "Heat Advisory issued for Example County",
                "severity": "Moderate",
                "areaDesc": "Example County",
                "expires": "2027-01-02T18:00:00-05:00",
                "web": "https://www.weather.gov/example/advisory",
            },
        },
        {
            "id": "https://api.weather.gov/alerts/urn:2",
            "properties": {
                "id": "urn:2",
                "status": "actual",
                "messageType": "Alert",
                "event": "Flood Warning",
                "headline": "Flood Warning issued for Example Valley",
                "severity": "Severe",
                "areaDesc": "Example Valley",
                "expires": "2027-01-03T06:00:00Z",
            },
        },
        {
            "id": "https://api.weather.gov/alerts/urn:1",
            "properties": {
                "id": "urn:1",
                "status": "actual",
                "messageType": "Alert",
                "event": "Duplicate",
                "headline": "Duplicate entry",
                "severity": "Minor",
                "areaDesc": "Example County",
            },
        },
        {
            "id": "https://api.weather.gov/alerts/urn:test",
            "properties": {
                "id": "urn:test",
                "status": "test",
                "messageType": "Test",
                "event": "Test message",
                "severity": "Minor",
            },
        },
    ],
}

GEOMET_ALERTS = {
    "type": "FeatureCollection",
    "features": [
        {
            "id": "alert-1",
            "geometry": {"type": "Polygon", "coordinates": [[[-75.4, 44.8], [-74.6, 44.8], [-74.6, 45.2], [-75.4, 45.2], [-75.4, 44.8]]]},
            "properties": {
                "alert_type": "warning",
                "alert_name_en": "wind warning",
                "status_en": "continued",
                "feature_name_en": "Example County",
                "province": "ON",
                "expiration_datetime": "2027-01-02T12:00:00.000Z",
                "event_end_datetime": "2027-01-02T14:00:00.000Z",
            },
        },
        {
            "id": "alert-2",
            "geometry": {"type": "Polygon", "coordinates": [[[-75.4, 44.8], [-74.6, 44.8], [-74.6, 45.2], [-75.4, 45.2], [-75.4, 44.8]]]},
            "properties": {
                "alert_type": "statement",
                "alert_name_en": "special weather statement",
                "status_en": "continued",
                "feature_name_en": "Example Region",
                "province": "QC",
                "event_end_datetime": "2027-01-03T00:00:00.000Z",
            },
        },
        {
            "id": "alert-3",
            "properties": {
                "alert_type": "warning",
                "alert_name_en": "ended wind warning",
                "status_en": "ended",
                "feature_name_en": "Gone County",
                "province": "ON",
            },
        },
    ],
}

EA_FLOODS = {
    "items": [
        {
            "@id": "https://environment.data.gov.uk/flood-monitoring/id/floods/1",
            "description": "Example River at Sample",
            "eaAreaName": "Example Area",
            "severity": "Severe Flood Warning",
            "severityLevel": 1,
        },
        {
            "@id": "https://environment.data.gov.uk/flood-monitoring/id/floods/2",
            "description": "Other River at Sample",
            "eaAreaName": "Other Area",
            "severity": "Flood Warning",
            "severityLevel": 2,
            "floodArea": {"county": "Example County"},
        },
        {
            "@id": "https://environment.data.gov.uk/flood-monitoring/id/floods/3",
            "description": "Ended warning",
            "eaAreaName": "Example Area",
            "severity": "Warning no longer in force",
            "severityLevel": 4,
        },
    ],
}

HYDROMETRIC = {
    "type": "FeatureCollection",
    "features": [
        {
            "id": "ST1",
            "geometry": {"type": "Point", "coordinates": [-75.0, 45.0]},
            "properties": {
                "STATION_NAME": "EXAMPLE RIVER AT SAMPLE",
                "STATION_NUMBER": "ST1",
                "PROV_TERR_STATE_LOC": "ON",
                "STATUS_EN": "Active",
            },
        },
        {
            "id": "ST2",
            "geometry": {"type": "Point", "coordinates": [-75.1, 45.1]},
            "properties": {
                "STATION_NAME": "OLD STATION",
                "STATION_NUMBER": "ST2",
                "PROV_TERR_STATE_LOC": "ON",
                "STATUS_EN": "Discontinued",
            },
        },
    ],
}

QUAKES = {
    "type": "FeatureCollection",
    "features": [
        {
            "id": "q1",
            "properties": {
                "title": "M 3.1 - 10 km NNE of Example",
                "place": "10 km NNE of Example",
                "mag": 3.1,
                "url": "https://earthquake.usgs.gov/earthquakes/eventpage/q1",
            },
            "geometry": {"type": "Point", "coordinates": [-75.1, 45.1, 8.0]},
        },
        {
            "id": "q2",
            "properties": {
                "title": "M 6.2 - Example",
                "place": "Example",
                "mag": 6.2,
                "url": "https://earthquake.usgs.gov/earthquakes/eventpage/q2",
            },
            "geometry": {"type": "Point", "coordinates": [-75.2, 45.2, 12.5]},
        },
        {
            "id": "q3",
            "properties": {"place": "No Magnitude Place"},
            "geometry": {"type": "Point", "coordinates": [-75.3, 45.3, 5.0]},
        },
    ],
}

GDACS_PAYLOAD = {
    "type": "FeatureCollection",
    "features": [
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [120.5, 15.25]},
            "properties": {
                "eventtype": "TC",
                "eventid": 999001,
                "episodeid": 4,
                "name": "Tropical Cyclone Red",
                "alertlevel": "Red",
                "country": "Philippines",
                "fromdate": "2026-12-30T00:00:00",
                "todate": "2027-01-01T00:00:00",
                "severitydata": {"severity": 120.0, "severitytext": "Wind 120 km/h"},
                "url": {"report": "javascript:alert(1)"},
            },
        },
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [105.6369, 29.0843]},
            "properties": {
                "eventtype": "EQ",
                "eventid": 1584449,
                "episodeid": 1754545,
                "name": "Earthquake in China",
                "alertlevel": "Orange",
                "country": "China",
                "fromdate": "2026-12-26T08:58:07",
                "todate": "2026-12-26T08:58:07",
                "severitydata": {"severity": 5.1, "severitytext": "Magnitude 5.1M, Depth:10km"},
                "url": {
                    "report": "https://www.gdacs.org/report.aspx?eventid=1584449&episodeid=1754545&eventtype=EQ",
                    "details": "https://www.gdacs.org/gdacsapi/api/events/geteventdata?eventtype=EQ&eventid=1584449",
                },
            },
        },
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [1.0, 2.0]},
            "properties": {
                "eventtype": "EQ",
                "eventid": 1584449,
                "episodeid": 1754545,
                "name": "Duplicate episode",
                "alertlevel": "Orange",
            },
        },
        {
            "type": "Feature",
            "properties": {
                "eventtype": "FL",
                "eventid": 5552,
                "episodeid": 2,
                "name": "Flood with no geometry",
                "episodealertlevel": "Orange",
                "country": None,
                "fromdate": "2026-12-20T00:00:00",
                "todate": "2026-12-22T00:00:00",
            },
        },
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [-70.5, -30.25]},
            "properties": {
                "eventtype": "VO",
                "eventid": 3001,
                "name": "Volcano in Example",
                "alertlevel": "Orange",
                "country": "Exampleland",
                "todate": "2027-01-05T00:00:00",
                "url": {"details": "https://www.gdacs.org/gdacsapi/api/events/geteventdata?eventtype=VO&eventid=3001"},
            },
        },
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [10.0, 20.0]},
            "properties": {
                "eventtype": "FL",
                "eventid": 555,
                "episodeid": 1,
                "name": "Green Flood",
                "alertlevel": "Green",
                "country": "Exampleland",
                "todate": "2026-12-22T00:00:00",
                "url": {"report": "https://www.gdacs.org/report.aspx?eventid=555&eventtype=FL"},
            },
        },
        {
            "type": "Feature",
            "properties": {
                "eventtype": "WF",
                "eventid": 777,
                "name": "Unknown alert level",
                "alertlevel": "Unknown",
            },
        },
        {"type": "Feature", "properties": {"name": "missing eventid"}},
        "junk",
    ],
}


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
    assert names == sorted(
        [
            "hazard_status",
            "hazard_alerts",
            "hazard_flood",
            "hazard_quakes",
            "hazard_global",
        ]
    )
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: hazard-watch" in text
    assert "manifest_version: 2" in text
    assert "provides_hooks: []" in text
    assert "provides_middleware: []" in text
    assert "GDACS" in text
    for key in (
        "request_timeout_seconds",
        "max_results",
        "enabled_countries",
        "enabled_flood_sources",
        "ca_alert_collection",
        "ca_hydrometric_collection",
        "ca_bbox_delta_degrees",
        "ea_flood_radius_km",
    ):
        assert f"  {key}:" in text
    cli_names = sorted(
        item.name
        for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == [
        "hazard",
        "hazard alerts",
        "hazard flood",
        "hazard global",
        "hazard quakes",
        "hazard status",
    ]


def test_nws_alerts_normalized_filtered_deduped(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"api.weather.gov/alerts/active": NWS_PAYLOAD})
    services = _services(tmp_path)
    store = store_mod.HazardStore(services, fetcher=fetch, clock=lambda: NOW)
    result = store.alerts(lat=45.0, lon=-75.0, country="us")
    assert result["ok"] is True and result["count"] == 2
    assert result["excluded_inactive"] == 1
    assert result["sources"] == ["nws"]
    assert result["errors"] == []
    first, second = result["alerts"]
    assert first["source"] == "nws" and first["severity"] == "severe"
    assert first["title"] == "Flood Warning issued for Example Valley"
    assert first["area"] == "Example Valley"
    assert first["expires"] == "2027-01-03T06:00:00Z"
    assert first["url"].startswith("https://api.weather.gov/alerts/")
    assert second["severity"] == "moderate"
    assert second["url"] == "https://www.weather.gov/example/advisory"
    assert set(second) == {"source", "id", "title", "severity", "area", "expires", "url"}
    url, headers = calls[0]
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
    assert query["point"] == ["45.0000,-75.0000"]
    assert headers["User-Agent"].startswith("EvaHazardWatch/0.1")
    assert "geo+json" in headers["Accept"]
    assert result["fetched_at"] == "2027-01-15T08:00:00Z"


def test_geomet_alerts_bbox_and_derived_severity(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"collections/weather-alerts/items": GEOMET_ALERTS})
    services = _services(tmp_path, ca_bbox_delta_degrees=0.5)
    store = store_mod.HazardStore(services, fetcher=fetch, clock=lambda: NOW)
    result = store.alerts(lat=45.0, lon=-75.0, country="ca")
    assert result["count"] == 2 and result["excluded_inactive"] == 1
    assert result["sources"] == ["eccc-alerts"]
    warning = [item for item in result["alerts"] if item["severity"] == "severe"][0]
    assert warning["title"] == "wind warning"
    assert warning["area"] == "Example County, ON"
    assert warning["expires"] == "2027-01-02T12:00:00.000Z"
    assert warning["url"] == "https://api.weather.gc.ca/collections/weather-alerts/items/alert-1?lang=en"
    statement = [item for item in result["alerts"] if item["severity"] == "minor"][0]
    assert statement["title"] == "special weather statement"
    assert statement["expires"] == "2027-01-03T00:00:00.000Z"
    url, _headers = calls[0]
    parsed = urllib.parse.urlsplit(url)
    assert parsed.netloc == "api.weather.gc.ca"
    query = urllib.parse.parse_qs(parsed.query)
    assert query["bbox"] == ["-75.5000,44.5000,-74.5000,45.5000"]
    assert query["limit"] == ["50"] and query["lang"] == ["en"]


def test_alerts_all_partial_failure_and_total_failure(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path)
    fetch, calls = _fetcher(
        {
            "api.weather.gov/alerts/active": OSError("offline"),
            "collections/weather-alerts/items": GEOMET_ALERTS,
        }
    )
    store = store_mod.HazardStore(services, fetcher=fetch, clock=lambda: NOW)
    result = store.alerts(lat=45.0, lon=-75.0)
    assert result["count"] == 2
    assert result["sources"] == ["eccc-alerts"]
    assert result["errors"] == [{"source": "nws", "error": "nws: request failed (OSError)"}]
    assert len(calls) == 2
    failing_fetch, _ = _fetcher(
        {
            "api.weather.gov/alerts/active": OSError("offline"),
            "collections/weather-alerts/items": RuntimeError("down"),
        }
    )
    failing = store_mod.HazardStore(services, fetcher=failing_fetch)
    with pytest.raises(store_mod.HazardError) as info:
        failing.alerts(lat=45.0, lon=-75.0)
    assert info.value.reason == "upstream"
    assert "nws" in str(info.value) and "eccc-alerts" in str(info.value)


def test_ea_flood_and_geomet_hydrometric(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(
        {
            "flood-monitoring/id/floods": EA_FLOODS,
            "collections/hydrometric-stations/items": HYDROMETRIC,
        }
    )
    services = _services(tmp_path, ea_flood_radius_km=40)
    store = store_mod.HazardStore(services, fetcher=fetch, clock=lambda: NOW)
    uk = store.flood(lat=51.5, lon=-0.1, country="uk")
    assert uk["count"] == 2 and uk["excluded_inactive"] == 1
    assert uk["sources"] == ["ea-flood"]
    assert uk["floods"][0]["severity"] == "severe"
    assert uk["floods"][0]["title"] == "Severe Flood Warning: Example River at Sample"
    assert uk["floods"][0]["area"] == "Example Area"
    assert uk["floods"][0]["expires"] is None
    assert uk["floods"][1]["severity"] == "moderate"
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(calls[0][0]).query)
    assert query["lat"] == ["51.5000"] and query["long"] == ["-0.1000"]
    assert query["dist"] == ["40"]

    ca = store.flood(lat=45.0, lon=-75.0, country="ca")
    assert ca["count"] == 1 and ca["excluded_inactive"] == 1
    station = ca["floods"][0]
    assert station["source"] == "eccc-hydrometric"
    assert station["title"] == "Hydrometric station: EXAMPLE RIVER AT SAMPLE"
    assert station["severity"] == "unknown"
    assert station["coords"] == {"lat": 45, "lon": -75}
    assert station["url"] == "https://api.weather.gc.ca/collections/hydrometric-stations/items/ST1?lang=en"

    both = store.flood(lat=45.0, lon=-75.0)
    assert both["count"] == 3
    assert sorted(both["sources"]) == ["ea-flood", "eccc-hydrometric"]


def test_quakes_query_mapping_and_sorting(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"earthquake.usgs.gov/fdsnws/event/1/query": QUAKES})
    services = _services(tmp_path)
    store = store_mod.HazardStore(services, fetcher=fetch, clock=lambda: NOW)
    result = store.quakes(
        lat=45.0, lon=-75.0, radius_km=250, min_magnitude=2.0, days=3
    )
    assert result["count"] == 3
    assert [item["severity"] for item in result["quakes"]] == [
        "severe",
        "minor",
        "unknown",
    ]
    severe = result["quakes"][0]
    assert severe["id"] == "q2" and severe["magnitude"] == 6.2
    assert severe["coords"] == {"lat": 45.2, "lon": -75.2, "depth_km": 12.5}
    assert severe["url"].endswith("/q2")
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(calls[0][0]).query)
    expected_start = (
        datetime.fromtimestamp(NOW, tz=UTC) - timedelta(days=3)
    ).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert query["format"] == ["geojson"]
    assert query["latitude"] == ["45.0000"] and query["longitude"] == ["-75.0000"]
    assert query["maxradiuskm"] == ["250"] and query["minmagnitude"] == ["2"]
    assert query["starttime"] == [expected_start]
    assert query["orderby"] == ["time"]


def test_tool_handlers_return_toolerror_and_status_offline(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    services = _services(tmp_path)

    def boom(self, *args, **kwargs):
        raise store_mod.HazardError("nws: HTTP 503", reason="http")

    monkeypatch.setattr(store_mod.HazardStore, "_fetch_json", boom)
    result = tools_mod.alerts(
        services, tools_mod.HazardAlertsParams(lat=45.0, lon=-75.0, country="us")
    )
    assert isinstance(result, ToolError)
    assert "HTTP 503" in result.message
    assert result.details["reason"] == "http"

    quake_result = tools_mod.quakes(
        services, tools_mod.HazardQuakesParams(lat=45.0, lon=-75.0)
    )
    assert isinstance(quake_result, ToolError)

    status = tools_mod.status(services)
    assert status["ok"] is True
    assert "nws" in status["sources"] and "eccc-alerts" in status["sources"]
    assert status["sources"]["nws"]["requires_key"] is False


def test_default_urllib_path_offline(tmp_path, monkeypatch):
    store_mod = submodule("store")
    captured = {}

    def fake_urlopen(request, timeout=None):
        captured["url"] = request.full_url
        captured["headers"] = {
            key.lower(): value for key, value in request.header_items()
        }
        captured["timeout"] = timeout
        return _FakeResponse(NWS_PAYLOAD)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    services = _services(tmp_path, request_timeout_seconds=9)
    store = store_mod.HazardStore(services, clock=lambda: NOW)
    result = store.alerts(lat=45.0, lon=-75.0, country="us")
    assert result["count"] == 2
    assert captured["url"] == "https://api.weather.gov/alerts/active?point=45.0000,-75.0000"
    assert captured["headers"]["user-agent"].startswith("EvaHazardWatch/0.1")
    assert "application/geo+json" in captured["headers"]["accept"]
    assert captured["timeout"] == 9.0


def test_cli_status_and_error_exit(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    services = _services(tmp_path)
    ctx = CliContext(plugin_id="hazard-watch", services=services)

    status_cmd = _cli_handler(module, "hazard status")
    status_result = status_cmd(ctx, {})
    assert status_result.status == 0
    assert "Hazard Watch" in status_result.text

    alerts_cmd = _cli_handler(module, "hazard alerts")
    missing = alerts_cmd(ctx, {"lat": None, "lon": None})
    assert missing.status == 1 and "required" in missing.text

    def boom(self, *args, **kwargs):
        raise store_mod.HazardError("nws: HTTP 503", reason="http")

    monkeypatch.setattr(store_mod.HazardStore, "_fetch_json", boom)
    failed = alerts_cmd(ctx, {"lat": 45.0, "lon": -75.0, "country": "us"})
    assert failed.status == 1 and failed.text.startswith("Error:")


def test_gdacs_global_query_normalization_dedupe_and_sort(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"geteventlist/SEARCH": GDACS_PAYLOAD})
    services = _services(tmp_path)
    store = store_mod.HazardStore(services, fetcher=fetch, clock=lambda: NOW)
    result = store.global_alerts()
    assert result["ok"] is True
    assert result["sources"] == ["gdacs"] and result["errors"] == []
    assert result["count"] == 4 and len(result["alerts"]) == 4
    assert result["fetched_at"] == "2027-01-15T08:00:00Z"
    assert result["query"] == {
        "type": "all",
        "min_alert": "Orange",
        "alert_levels": ["Orange", "Red"],
        "limit": 25,
        "days": 7,
        "from_date": "2027-01-08",
        "to_date": "2027-01-15",
    }
    assert [item["severity"] for item in result["alerts"]] == [
        "extreme",
        "severe",
        "severe",
        "severe",
    ]
    red = result["alerts"][0]
    assert red["source"] == "GDACS"
    assert red["id"] == "TC-999001-4"
    assert red["title"] == "Tropical Cyclone Red"
    assert red["severity"] == "extreme"
    assert red["area"] == "Philippines"
    assert red["expires"] == "2027-01-01T00:00:00"
    assert red["url"].startswith("https://www.gdacs.org/report.aspx?")
    assert "eventid=999001" in red["url"] and "javascript" not in red["url"]
    assert red["coords"] == {"lat": 15.25, "lon": 120.5}

    quake = result["alerts"][1]
    assert quake["id"] == "EQ-1584449-1754545"
    assert quake["severity"] == "severe"
    assert quake["area"] == "China"
    assert quake["expires"] == "2026-12-26T08:58:07"
    assert quake["url"].startswith("https://www.gdacs.org/report.aspx?eventid=1584449")
    assert quake["coords"] == {"lat": 29.0843, "lon": 105.6369}
    assert set(quake) == {
        "source",
        "id",
        "title",
        "severity",
        "area",
        "expires",
        "url",
        "coords",
    }

    flood = result["alerts"][2]
    assert flood["id"] == "FL-5552-2" and flood["severity"] == "severe"
    assert flood["title"] == "Flood with no geometry"
    assert flood["area"] is None and flood["expires"] == "2026-12-22T00:00:00"
    assert "coords" not in flood

    volcano = result["alerts"][3]
    assert volcano["id"] == "VO-3001" and volcano["severity"] == "severe"
    assert volcano["url"].startswith("https://www.gdacs.org/gdacsapi/api/events/geteventdata")
    assert volcano["coords"] == {"lat": -30.25, "lon": -70.5}

    url, headers = calls[0]
    parsed = urllib.parse.urlsplit(url)
    assert parsed.netloc == "www.gdacs.org"
    assert parsed.path.endswith("/geteventlist/SEARCH")
    query = urllib.parse.parse_qs(parsed.query)
    assert query["fromDate"] == ["2027-01-08"]
    assert query["toDate"] == ["2027-01-15"]
    assert query["alertlevel"] == ["Orange;Red"]
    assert query["eventlist"] == ["EQ,TC,FL,VO,WF,DR"]
    assert query["limit"] == ["25"]
    assert headers["User-Agent"].startswith("EvaHazardWatch/0.1")


def test_gdacs_filters_min_alert_type_days_and_limit(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"geteventlist/SEARCH": GDACS_PAYLOAD})
    store = store_mod.HazardStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)

    red_tc = store.global_alerts(type="TC", min_alert="Red", days=3, limit=1)
    assert red_tc["count"] == 1
    assert red_tc["alerts"][0]["id"] == "TC-999001-4"
    assert red_tc["query"]["type"] == "TC"
    assert red_tc["query"]["alert_levels"] == ["Red"]
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(calls[0][0]).query)
    assert query["alertlevel"] == ["Red"]
    assert query["eventlist"] == ["TC"]
    assert query["fromDate"] == ["2027-01-12"]
    assert query["toDate"] == ["2027-01-15"]
    assert query["limit"] == ["1"]

    green_fl = store.global_alerts(min_alert="Green", type="FL")
    assert [item["id"] for item in green_fl["alerts"]] == ["FL-5552-2", "FL-555-1"]
    assert [item["severity"] for item in green_fl["alerts"]] == ["severe", "moderate"]
    green = green_fl["alerts"][1]
    assert green["title"] == "Green Flood" and green["area"] == "Exampleland"
    assert green["expires"] == "2026-12-22T00:00:00"
    assert green["url"] == "https://www.gdacs.org/report.aspx?eventid=555&eventtype=FL"
    assert green_fl["query"]["alert_levels"] == ["Green", "Orange", "Red"]
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(calls[1][0]).query)
    assert query["alertlevel"] == ["Green;Orange;Red"]
    assert query["eventlist"] == ["FL"]

    capped = store.global_alerts(limit=2)
    assert capped["count"] == 2 and len(capped["alerts"]) == 2
    assert capped["alerts"][0]["severity"] == "extreme"
    assert capped["query"]["limit"] == 2
    clamped = store.global_alerts(limit=99, days=999)
    assert clamped["query"]["limit"] == 25
    assert clamped["query"]["days"] == 30


def test_gdacs_invalid_arguments_and_upstream_errors(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path)
    fetch, _ = _fetcher({"geteventlist/SEARCH": GDACS_PAYLOAD})
    store = store_mod.HazardStore(services, fetcher=fetch, clock=lambda: NOW)

    with pytest.raises(store_mod.HazardError) as bad_type:
        store.global_alerts(type="XX")
    assert bad_type.value.reason == "invalid_arguments"
    with pytest.raises(store_mod.HazardError) as bad_alert:
        store.global_alerts(min_alert="Blue")
    assert bad_alert.value.reason == "invalid_arguments"

    failing, _ = _fetcher({"geteventlist/SEARCH": OSError("offline")})
    with pytest.raises(store_mod.HazardError) as offline:
        store_mod.HazardStore(services, fetcher=failing).global_alerts()
    assert offline.value.reason == "network"

    error_fetch, _ = _fetcher({"geteventlist/SEARCH": {"error": {"message": "maintenance"}}})
    with pytest.raises(store_mod.HazardError) as upstream:
        store_mod.HazardStore(services, fetcher=error_fetch).global_alerts()
    assert upstream.value.reason == "upstream" and "maintenance" in str(upstream.value)

    for payload in ([], {"features": "nope"}, {"type": "FeatureCollection"}):
        bad_fetch, _ = _fetcher({"geteventlist/SEARCH": payload})
        with pytest.raises(store_mod.HazardError) as malformed:
            store_mod.HazardStore(services, fetcher=bad_fetch).global_alerts()
        assert malformed.value.reason == "bad_upstream_response"


def test_global_tool_handler_success_and_toolerror(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    services = _services(tmp_path)

    def fake_fetch(self, source, url, headers=None):
        assert source == "gdacs"
        return GDACS_PAYLOAD

    monkeypatch.setattr(store_mod.HazardStore, "_fetch_json", fake_fetch)
    result = tools_mod.global_alerts(
        services,
        tools_mod.HazardGlobalParams(type="FL", min_alert="Green", limit=2, days=7),
    )
    assert result["ok"] is True and result["count"] == 2

    def boom(self, *args, **kwargs):
        raise store_mod.HazardError("gdacs: HTTP 503", reason="http")

    monkeypatch.setattr(store_mod.HazardStore, "_fetch_json", boom)
    failed = tools_mod.global_alerts(services, tools_mod.HazardGlobalParams())
    assert isinstance(failed, ToolError)
    assert "HTTP 503" in failed.message
    assert failed.details["reason"] == "http"


def test_cli_global_text_json_and_error_exit(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    services = _services(tmp_path)
    ctx = CliContext(plugin_id="hazard-watch", services=services)

    def fake_urlopen(request, timeout=None):
        return _FakeResponse(GDACS_PAYLOAD)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    global_cmd = _cli_handler(module, "hazard global")

    text = global_cmd(ctx, {})
    assert text.status == 0
    assert "Global disaster alerts: 4 item(s)" in text.text
    assert "GDACS" in text.text and "[extreme]" in text.text

    as_json = global_cmd(
        ctx,
        {"type": "TC", "min_alert": "Red", "limit": 5, "days": 3, "json": True},
    )
    assert as_json.status == 0
    payload = json.loads(as_json.text)
    assert payload["count"] == 1 and payload["alerts"][0]["source"] == "GDACS"
    assert payload["query"]["type"] == "TC"

    def boom(self, *args, **kwargs):
        raise store_mod.HazardError("gdacs: HTTP 503", reason="http")

    monkeypatch.setattr(store_mod.HazardStore, "_fetch_json", boom)
    failed = global_cmd(ctx, {})
    assert failed.status == 1 and failed.text.startswith("Error:")


@pytest.mark.skipif(
    os.environ.get("HAZARD_WATCH_LIVE") != "1",
    reason="live smoke test; set HAZARD_WATCH_LIVE=1 to run against GDACS",
)
def test_live_gdacs_production_fetch(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path)
    store = store_mod.HazardStore(services)
    result = store.global_alerts(min_alert="Orange", limit=10, days=7)
    assert result["ok"] is True
    assert result["sources"] == ["gdacs"]
    assert result["errors"] == []
    assert result["count"] == len(result["alerts"]) <= 10
    for item in result["alerts"]:
        assert item["source"] == "GDACS"
        assert set(item) <= {
            "source",
            "id",
            "title",
            "severity",
            "area",
            "expires",
            "url",
            "coords",
        }
        assert item["severity"] in {"extreme", "severe", "moderate"}
