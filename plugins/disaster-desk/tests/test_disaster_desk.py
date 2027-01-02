"""Disaster Desk: OpenFEMA, GDACS, ReliefWeb, FEMA NSS, CLI and offline transport."""
from __future__ import annotations

import json
import urllib.parse
from datetime import UTC, datetime

import pytest
from hermes_sdk import CliContext, ToolError
from hermes_sdk.testing import FakeServices

from disaster_desk_test_support import ROOT, load_package, submodule

NOW = datetime(2027, 1, 2, 12, 0, tzinfo=UTC).timestamp()

OPENFEMA_NJ = {
    "metadata": {"skip": 0, "top": 3},
    "DisasterDeclarationsSummaries": [
        {
            "femaDeclarationString": "DR-4967-NJ",
            "disasterNumber": 4967,
            "state": "NJ",
            "declarationType": "DR",
            "incidentType": "Coastal Storm",
            "declarationTitle": "SEVERE STORMS",
            "declarationDate": "2026-12-02T00:00:00.000Z",
            "incidentBeginDate": "2026-09-25T00:00:00.000Z",
            "incidentEndDate": "2026-09-27T00:00:00.000Z",
            "designatedArea": "Atlantic County",
        },
        {
            "femaDeclarationString": "DR-4967-NJ",
            "disasterNumber": 4967,
            "state": "NJ",
            "declarationType": "DR",
            "incidentType": "Coastal Storm",
            "declarationTitle": "SEVERE STORMS",
            "declarationDate": "2026-12-02T00:00:00.000Z",
            "incidentBeginDate": "2026-09-25T00:00:00.000Z",
            "incidentEndDate": "2026-09-27T00:00:00.000Z",
            "designatedArea": "Cape May County",
        },
        {
            "femaDeclarationString": "DR-4967-NJ",
            "disasterNumber": 4967,
            "state": "NJ",
            "declarationType": "DR",
            "incidentType": "Coastal Storm",
            "declarationTitle": "SEVERE STORMS",
            "declarationDate": "2026-12-02T00:00:00.000Z",
            "incidentBeginDate": "2026-09-25T00:00:00.000Z",
            "incidentEndDate": "2026-09-27T00:00:00.000Z",
            "designatedArea": "Monmouth County",
        },
        {"declarationTitle": "missing id"},
    ],
}

OPENFEMA_HI = {
    "DisasterDeclarationsSummaries": [
        {
            "femaDeclarationString": "FM-5680-HI",
            "disasterNumber": 5680,
            "state": "HI",
            "declarationType": "FM",
            "incidentType": "Fire",
            "declarationTitle": "KONA FIRE",
            "declarationDate": "2026-12-29T00:00:00.000Z",
            "incidentBeginDate": "2026-12-28T00:00:00.000Z",
            "incidentEndDate": None,
            "designatedArea": "Hawaii County",
        }
    ]
}

GDACS_PAYLOAD = {
    "type": "FeatureCollection",
    "features": [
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
                "severitydata": {
                    "severity": 5.1,
                    "severitytext": "Magnitude 5.1M, Depth:10km",
                },
                "url": {
                    "report": "https://www.gdacs.org/report.aspx?eventid=1584449&episodeid=1754545&eventtype=EQ",
                    "details": "https://www.gdacs.org/gdacsapi/api/events/geteventdata?eventtype=EQ&eventid=1584449",
                },
            },
        },
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [31.169, 8.351]},
            "properties": {
                "eventtype": "DR",
                "eventid": 1027450,
                "episodeid": 18,
                "name": "Drought in East Africa",
                "alertlevel": "Orange",
                "country": "Ethiopia, Kenya",
                "fromdate": "2026-05-21T00:00:00",
                "todate": "2026-12-31T00:00:00",
                "severitydata": {
                    "severity": 3207231.0,
                    "severitytext": "Medium impact for agricultural drought",
                },
                "url": {"report": "https://www.gdacs.org/report.aspx?eventid=1027450&episodeid=18&eventtype=DR"},
            },
        },
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [120.0, 15.0]},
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
            "properties": {
                "eventtype": "FL",
                "eventid": 555,
                "episodeid": 1,
                "name": "Flood with no geometry",
                "alertlevel": "Orange",
                "country": None,
                "fromdate": "2026-12-20T00:00:00",
                "todate": "2026-12-22T00:00:00",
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
        {"type": "Feature", "properties": {"name": "missing eventid"}},
        "junk",
    ],
}

RELIEFWEB_PAYLOAD = {
    "totalCount": 12,
    "count": 3,
    "data": [
        {
            "id": 5001,
            "name": "South Sudan: Floods",
            "status": "ongoing",
            "primary_country": {"name": "South Sudan", "iso3": "SSD"},
            "date": {"created": "2026-12-01T00:00:00+00:00", "updated": "2026-12-30T10:00:00+00:00"},
            "url": "https://reliefweb.int/disaster/fl-2026-0001-ssd",
        },
        {
            "id": "5002",
            "name": "Sahel: Drought",
            "primary_country": {"name": "Niger", "iso3": "NER"},
            "date": {"created": "2026-11-01T00:00:00+00:00"},
            "url": "javascript:alert(1)",
        },
        {
            "id": 5001,
            "name": "South Sudan: Floods duplicate",
            "status": "ongoing",
            "primary_country": {"name": "South Sudan"},
        },
        "junk",
    ],
}

NSS_OPEN_EMPTY = {
    "objectIdFieldName": "objectid",
    "features": [],
}
NSS_CLOSED_ROWS = {
    "objectIdFieldName": "objectid",
    "exceededTransferLimit": True,
    "features": [
        {
            "attributes": {
                "shelter_name": "First Baptist Church Of Blountville",
                "address_1": "3358 TN 126",
                "city": "BLOUNTVILLE",
                "state": "TN",
                "zip": "37617",
                "latitude": 36.529069,
                "longitude": -82.331859,
                "shelter_status_code": "CLOSED",
                "status": "M",
                "org_main_phone": " ",
                "evacuation_capacity": 400,
                "post_impact_capacity": 213,
            }
        },
        {
            "attributes": {
                "shelter_name": "First Baptist Church Of Blountville",
                "address_1": "3358 TN 126",
                "city": "BLOUNTVILLE",
                "state": "TN",
                "zip": "37617",
                "latitude": 36.529069,
                "longitude": -82.331859,
                "shelter_status_code": "CLOSED",
                "status": "M",
                "org_main_phone": " ",
                "evacuation_capacity": 400,
                "post_impact_capacity": 213,
            }
        },
        {
            "attributes": {
                "shelter_name": "Legacy Open Church",
                "address_1": "1 Main St",
                "city": "NASHVILLE",
                "state": "TN",
                "zip": "37201",
                "latitude": 36.1627,
                "longitude": -86.7816,
                "shelter_status_code": "",
                "status": "OPEN",
                "org_main_phone": "615-555-0100",
                "evacuation_capacity": 90,
                "post_impact_capacity": None,
            }
        },
        {"attributes": {"address_1": "no name"}},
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
        "disaster_alerts",
        "disaster_declarations",
        "disaster_reports",
        "disaster_shelters",
        "disaster_status",
    ]
    assert all(tool.toolset == "disaster-desk" for tool in module.plugin.tools)
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: disaster-desk" in text
    assert "kind: standalone" in text
    assert "version: 0.1.0" in text
    assert "manifest_version: 2" in text
    assert "provides_hooks: []" in text
    assert "provides_middleware: []" in text
    assert "  request_timeout_seconds:" in text
    assert "  reliefweb_appname:" in text
    cli_names = sorted(
        item.name
        for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == [
        "disaster",
        "disaster alerts",
        "disaster declarations",
        "disaster reports",
        "disaster shelters",
        "disaster status",
    ]


def test_status_sources_no_network(tmp_path):
    store_mod = submodule("store")
    calls = []

    def fetch(url, headers):
        calls.append(url)
        raise AssertionError("status must not fetch")

    store = store_mod.DisasterStore(
        _services(tmp_path, request_timeout_seconds=11), fetcher=fetch, clock=lambda: NOW
    )
    result = store.status()
    assert result["ok"] is True
    assert result["plugin"] == "disaster-desk"
    assert result["version"] == "0.1.0"
    assert result["verified_at"] == "2027-01-02"
    assert result["settings"] == {
        "request_timeout_seconds": 11,
        "reliefweb_appname_configured": False,
    }
    sources = result["sources"]
    assert sources["openfema"]["status"] == "verified"
    assert sources["gdacs"]["status"] == "verified"
    assert sources["reliefweb"]["status"] == "requires_appname"
    assert sources["fema_nss"]["status"] == "verified"
    assert sources["fema_nss"]["layers"]["0"] == "Open Shelters"
    assert sources["fema_nss"]["layers"]["5"] == "Shelter Locations"
    assert any("evacuation orders always prevail" in line for line in result["disclaimers"])
    assert calls == []

    configured = store_mod.DisasterStore(
        _services(tmp_path, reliefweb_appname="my-approved-app"), fetcher=fetch, clock=lambda: NOW
    ).status()
    assert configured["settings"]["reliefweb_appname_configured"] is True


def test_declarations_dedupe_filters_and_normalization(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"DisasterDeclarationsSummaries": OPENFEMA_NJ})
    store = store_mod.DisasterStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.declarations(state="nj", since_days=60, limit=10)
    assert result["ok"] is True
    assert result["source"] == "OpenFEMA v2 (DisasterDeclarationsSummaries)"
    assert result["filters"] == {
        "state": "NJ",
        "incident_type": None,
        "since_days": 60,
        "since": "2026-11-03T12:00:00.000Z",
    }
    assert result["count"] == 1
    assert result["retrieved"] == 4
    assert result["rows_scanned"] == 4
    assert result["pages"] == 1
    declaration = result["declarations"][0]
    assert declaration == {
        "id": "DR-4967-NJ",
        "disaster_number": 4967,
        "title": "SEVERE STORMS",
        "state": "NJ",
        "type": "DR",
        "incident_type": "Coastal Storm",
        "declaration_date": "2026-12-02",
        "start": "2026-09-25",
        "end": "2026-09-27",
        "url": "https://www.fema.gov/disaster/4967",
        "designated_area_count": 3,
        "designated_areas": ["Atlantic County", "Cape May County", "Monmouth County"],
    }
    url, headers = calls[0]
    parsed = urllib.parse.urlsplit(url)
    assert parsed.scheme == "https"
    assert parsed.netloc == "www.fema.gov"
    assert parsed.path == "/api/open/v2/DisasterDeclarationsSummaries"
    query = urllib.parse.parse_qs(parsed.query)
    assert query["$top"] == ["50"]
    assert query["$skip"] == ["0"]
    assert query["$orderby"] == ["declarationDate desc"]
    assert query["$filter"] == [
        "declarationDate ge '2026-11-03T12:00:00.000Z' and state eq 'NJ'"
    ]
    assert "disasterNumber" in query["$select"][0]
    assert headers["User-Agent"].startswith("EvaDisasterDesk/0.1")
    assert headers["Accept"] == "application/json"
    assert "deduplicated" not in result["note"] or "returned once" in result["note"]

    # Incident type substring filter, lowercase state, clamps.
    fetch2, calls2 = _fetcher({"DisasterDeclarationsSummaries": OPENFEMA_HI})
    store2 = store_mod.DisasterStore(_services(tmp_path), fetcher=fetch2, clock=lambda: NOW)
    hi = store2.declarations(state="hi", incident_type="Fire", since_days=999, limit=999)
    assert hi["filters"]["since_days"] == 90
    assert hi["count"] == 1
    assert hi["declarations"][0]["id"] == "FM-5680-HI"
    assert hi["declarations"][0]["end"] is None
    hi_query = urllib.parse.parse_qs(urllib.parse.urlsplit(calls2[0][0]).query)
    assert hi_query["$top"] == ["100"]
    assert hi_query["$filter"] == [
        "declarationDate ge '2026-10-04T12:00:00.000Z' and state eq 'HI' "
        "and substringof('Fire',incidentType)"
    ]

    # Empty page returns count 0.
    fetch3, _ = _fetcher({"DisasterDeclarationsSummaries": {"DisasterDeclarationsSummaries": []}})
    store3 = store_mod.DisasterStore(_services(tmp_path), fetcher=fetch3, clock=lambda: NOW)
    empty = store3.declarations(since_days=7, limit=5)
    assert empty["count"] == 0 and empty["declarations"] == []


def test_declarations_paging_and_errors(tmp_path):
    store_mod = submodule("store")
    dup = OPENFEMA_NJ["DisasterDeclarationsSummaries"][0]
    page_one = {"DisasterDeclarationsSummaries": [dict(dup) for _ in range(50)]}
    page_two = {"DisasterDeclarationsSummaries": [OPENFEMA_HI["DisasterDeclarationsSummaries"][0]]}
    calls = []

    def fetch(url, headers):
        calls.append(url)
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        return page_one if query["$skip"] == ["0"] else page_two

    store = store_mod.DisasterStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.declarations(since_days=60, limit=2)
    assert result["pages"] == 2
    assert result["count"] == 2
    assert [item["id"] for item in result["declarations"]] == ["DR-4967-NJ", "FM-5680-HI"]
    second = urllib.parse.parse_qs(urllib.parse.urlsplit(calls[1]).query)
    assert second["$skip"] == ["50"]

    with pytest.raises(store_mod.DisasterError) as info:
        store.declarations(state="California")
    assert info.value.reason == "invalid_state"
    with pytest.raises(store_mod.DisasterError) as info:
        store.declarations(state="ZZ")
    assert info.value.reason == "invalid_state"
    with pytest.raises(store_mod.DisasterError) as info:
        store.declarations(state="CZ")
    assert info.value.reason == "invalid_state"

    fetch_err, _ = _fetcher({"DisasterDeclarationsSummaries": {"error": {"message": "bad filter"}}})
    store_err = store_mod.DisasterStore(_services(tmp_path), fetcher=fetch_err, clock=lambda: NOW)
    with pytest.raises(store_mod.DisasterError) as info:
        store_err.declarations()
    assert info.value.reason == "upstream_error"
    assert "bad filter" in str(info.value)

    fetch_bad, _ = _fetcher({"DisasterDeclarationsSummaries": {"metadata": {}}})
    store_bad = store_mod.DisasterStore(_services(tmp_path), fetcher=fetch_bad, clock=lambda: NOW)
    with pytest.raises(store_mod.DisasterError) as info:
        store_bad.declarations()
    assert info.value.reason == "bad_upstream_response"


def test_alerts_filters_sorting_and_normalization(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"gdacsapi/api/events/geteventlist/SEARCH": GDACS_PAYLOAD})
    store = store_mod.DisasterStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.alerts(min_alert="Orange", days=30, limit=10)
    assert result["ok"] is True
    assert result["source"] == "GDACS"
    assert result["filters"] == {
        "type": "all",
        "min_alert": "Orange",
        "alert_levels": ["Orange", "Red"],
        "days": 30,
        "from_date": "2026-12-03",
        "to_date": "2027-01-02",
    }
    assert result["retrieved"] == 7
    assert result["count"] == 4
    assert [item["id"] for item in result["alerts"]] == [
        "TC-999001",
        "EQ-1584449",
        "FL-555",
        "DR-1027450",
    ]
    red = result["alerts"][0]
    assert red == {
        "id": "TC-999001",
        "type": "TC",
        "episode_id": 4,
        "title": "Tropical Cyclone Red",
        "alert_level": "Red",
        "severity": "Wind 120 km/h",
        "country": "Philippines",
        "lat": 15.0,
        "lon": 120.0,
        "from_date": "2026-12-30T00:00:00",
        "to_date": "2027-01-01T00:00:00",
        "url": None,
        "source": "GDACS",
    }
    eq = result["alerts"][1]
    assert eq["lat"] == 29.0843 and eq["lon"] == 105.6369
    assert eq["severity"] == "Magnitude 5.1M, Depth:10km"
    assert eq["url"].startswith("https://www.gdacs.org/report.aspx?")
    flood = result["alerts"][2]
    assert flood["lat"] is None and flood["lon"] is None
    assert flood["severity"] is None
    assert "ignores the limit parameter" in result["note"]
    assert "evacuation orders prevail" in result["note"]

    url, headers = calls[0]
    parsed = urllib.parse.urlsplit(url)
    assert parsed.scheme == "https" and parsed.netloc == "www.gdacs.org"
    assert parsed.path == "/gdacsapi/api/events/geteventlist/SEARCH"
    query = urllib.parse.parse_qs(parsed.query)
    assert query == {
        "fromDate": ["2026-12-03"],
        "toDate": ["2027-01-02"],
        "alertlevel": ["Orange;Red"],
        "eventlist": ["EQ,TC,FL,VO,DR,WF"],
        "limit": ["10"],
    }
    assert headers["User-Agent"].startswith("EvaDisasterDesk/0.1")

    # Single type at Green includes every alert level and caps locally at 2.
    fetch2, calls2 = _fetcher({"geteventlist/SEARCH": GDACS_PAYLOAD})
    store2 = store_mod.DisasterStore(_services(tmp_path), fetcher=fetch2, clock=lambda: NOW)
    green = store2.alerts(event_type="eq", min_alert="green", days=7, limit=2)
    assert green["filters"]["type"] == ["EQ"]
    assert green["filters"]["alert_levels"] == ["Green", "Orange", "Red"]
    assert green["count"] == 2
    query2 = urllib.parse.parse_qs(urllib.parse.urlsplit(calls2[0][0]).query)
    assert query2["alertlevel"] == ["Green;Orange;Red"]
    assert query2["eventlist"] == ["EQ"]
    assert query2["fromDate"] == ["2026-12-26"]

    with pytest.raises(store_mod.DisasterError) as info:
        store2.alerts(event_type="XX")
    assert info.value.reason == "invalid_type"
    with pytest.raises(store_mod.DisasterError) as info:
        store2.alerts(min_alert="Purple")
    assert info.value.reason == "invalid_alert_level"

    fetch_bad, _ = _fetcher({"geteventlist/SEARCH": {"type": "FeatureCollection"}})
    store_bad = store_mod.DisasterStore(_services(tmp_path), fetcher=fetch_bad, clock=lambda: NOW)
    with pytest.raises(store_mod.DisasterError) as info:
        store_bad.alerts()
    assert info.value.reason == "bad_upstream_response"

    fetch_err, _ = _fetcher({"geteventlist/SEARCH": {"error": "upstream down"}})
    store_err = store_mod.DisasterStore(_services(tmp_path), fetcher=fetch_err, clock=lambda: NOW)
    with pytest.raises(store_mod.DisasterError) as info:
        store_err.alerts()
    assert info.value.reason == "upstream_error"


def test_reports_appname_required_then_normalized(tmp_path):
    store_mod = submodule("store")
    calls = []

    def no_fetch(url, headers):
        calls.append(url)
        raise AssertionError("must not fetch without appname")

    store = store_mod.DisasterStore(_services(tmp_path), fetcher=no_fetch, clock=lambda: NOW)
    with pytest.raises(store_mod.DisasterError) as info:
        store.reports(query="flood")
    assert info.value.reason == "appname_required"
    assert "apidoc.reliefweb.int" in str(info.value)
    assert "HTTP 410" in str(info.value)
    assert calls == []

    fetch, calls2 = _fetcher({"api.reliefweb.int/v2/disasters": RELIEFWEB_PAYLOAD})
    store2 = store_mod.DisasterStore(
        _services(tmp_path, reliefweb_appname="eva-test-app"), fetcher=fetch, clock=lambda: NOW
    )
    result = store2.reports(query="flood", country="SSD", limit=5)
    assert result["ok"] is True
    assert result["source"] == "ReliefWeb v2 (disasters)"
    assert result["country"] == "SSD"
    assert result["count"] == 2
    assert result["retrieved"] == 4
    first = result["reports"][0]
    assert first == {
        "id": "5001",
        "title": "South Sudan: Floods",
        "country": "South Sudan",
        "status": "ongoing",
        "date": "2026-12-30T10:00:00+00:00",
        "url": "https://reliefweb.int/disaster/fl-2026-0001-ssd",
        "source": "ReliefWeb",
    }
    second = result["reports"][1]
    assert second["id"] == "5002"
    assert second["status"] is None
    assert second["url"] is None
    assert second["date"] == "2026-11-01T00:00:00+00:00"
    url, headers = calls2[0]
    parsed = urllib.parse.urlsplit(url)
    assert parsed.scheme == "https"
    assert parsed.netloc == "api.reliefweb.int"
    assert parsed.path == "/v2/disasters"
    query = urllib.parse.parse_qs(parsed.query)
    assert query["appname"] == ["eva-test-app"]
    assert query["limit"] == ["5"]
    assert query["profile"] == ["list"]
    assert query["preset"] == ["latest"]
    assert query["query[value]"] == ["flood"]
    assert query["filter[field]"] == ["primary_country.iso3"]
    assert query["filter[value]"] == ["SSD"]
    assert headers["User-Agent"].startswith("EvaDisasterDesk/0.1")

    # Country name filter, limit clamp to 20.
    fetch3, calls3 = _fetcher({"api.reliefweb.int/v2/disasters": {"data": []}})
    store3 = store_mod.DisasterStore(
        _services(tmp_path, reliefweb_appname="eva-test-app"), fetcher=fetch3, clock=lambda: NOW
    )
    named = store3.reports(country="South Sudan", limit=99)
    assert named["count"] == 0
    query3 = urllib.parse.parse_qs(urllib.parse.urlsplit(calls3[0][0]).query)
    assert query3["filter[field]"] == ["country.name"]
    assert query3["filter[value]"] == ["South Sudan"]
    assert query3["limit"] == ["20"]
    assert "query[value]" not in query3

    # 403 payload maps to appname_rejected; other errors to upstream_error.
    fetch_403, _ = _fetcher(
        {
            "api.reliefweb.int/v2/disasters": {
                "status": 403,
                "error": {"type": "AccessDeniedHttpException", "message": "not approved"},
            }
        }
    )
    store_403 = store_mod.DisasterStore(
        _services(tmp_path, reliefweb_appname="bad-app"), fetcher=fetch_403, clock=lambda: NOW
    )
    with pytest.raises(store_mod.DisasterError) as info:
        store_403.reports()
    assert info.value.reason == "appname_rejected"
    assert "403" in str(info.value)

    fetch_err, _ = _fetcher(
        {"api.reliefweb.int/v2/disasters": {"error": "boom"}}
    )
    store_err = store_mod.DisasterStore(
        _services(tmp_path, reliefweb_appname="eva-test-app"), fetcher=fetch_err, clock=lambda: NOW
    )
    with pytest.raises(store_mod.DisasterError) as info:
        store_err.reports()
    assert info.value.reason == "upstream_error"

    fetch_bad, _ = _fetcher({"api.reliefweb.int/v2/disasters": {"totalCount": 0}})
    store_bad = store_mod.DisasterStore(
        _services(tmp_path, reliefweb_appname="eva-test-app"), fetcher=fetch_bad, clock=lambda: NOW
    )
    with pytest.raises(store_mod.DisasterError) as info:
        store_bad.reports()
    assert info.value.reason == "bad_upstream_response"


def test_shelters_open_layer_closed_registry_and_radius(tmp_path):
    store_mod = submodule("store")

    # Default open_only=True queries layer 0; empty is reported honestly.
    fetch, calls = _fetcher({"FEMA_NSS/FeatureServer/0/query": NSS_OPEN_EMPTY})
    store = store_mod.DisasterStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.shelters(state="tn")
    assert result["ok"] is True
    assert result["source"] == "FEMA NSS"
    assert result["open_only"] is True
    assert result["layer"] == 0
    assert result["layer_name"] == "Open Shelters"
    assert result["count"] == 0
    assert result["filters"] == {"state": "TN", "lat": None, "lon": None, "radius_km": None}
    assert "returned 0 open shelters" in result["note"]
    assert "open_only=false" in result["note"]
    assert "evacuation orders prevail" in result["note"]
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(calls[0][0]).query)
    assert query["where"] == ["state='TN'"]
    assert query["resultRecordCount"] == ["15"]
    assert query["returnGeometry"] == ["false"]
    assert query["f"] == ["json"]
    assert "shelter_name" in query["outFields"][0]

    # open_only=False queries layer 5: normalization, legacy status, dedupe, capacity fallback.
    fetch2, calls2 = _fetcher({"FEMA_NSS/FeatureServer/5/query": NSS_CLOSED_ROWS})
    store2 = store_mod.DisasterStore(_services(tmp_path), fetcher=fetch2, clock=lambda: NOW)
    closed = store2.shelters(state="TN", open_only=False, limit=5)
    assert closed["open_only"] is False
    assert closed["layer"] == 5
    assert closed["layer_name"] == "Shelter Locations"
    assert closed["retrieved"] == 5
    assert closed["count"] == 2
    assert closed["truncated"] is True
    assert [item["name"] for item in closed["shelters"]] == [
        "First Baptist Church Of Blountville",
        "Legacy Open Church",
    ]
    first = closed["shelters"][0]
    assert first == {
        "name": "First Baptist Church Of Blountville",
        "address": "3358 TN 126",
        "city": "BLOUNTVILLE",
        "state": "TN",
        "zip": "37617",
        "lat": 36.529069,
        "lon": -82.331859,
        "status": "CLOSED",
        "phone": None,
        "capacity": 213,
        "source": "FEMA NSS",
    }
    legacy = closed["shelters"][1]
    assert legacy["status"] == "OPEN"
    assert legacy["phone"] == "615-555-0100"
    assert legacy["capacity"] == 90
    assert "CLOSED" in closed["note"]

    # Radius query parameters.
    fetch3, calls3 = _fetcher({"FEMA_NSS/FeatureServer/5/query": NSS_CLOSED_ROWS})
    store3 = store_mod.DisasterStore(_services(tmp_path), fetcher=fetch3, clock=lambda: NOW)
    nearby = store3.shelters(lat=36.16, lon=-86.78, radius_km=50.0, open_only=False, limit=3)
    assert nearby["filters"] == {"state": None, "lat": 36.16, "lon": -86.78, "radius_km": 50.0}
    assert nearby["count"] == 2
    query3 = urllib.parse.parse_qs(urllib.parse.urlsplit(calls3[0][0]).query)
    assert query3["where"] == ["1=1"]
    assert query3["resultRecordCount"] == ["3"]
    assert json.loads(query3["geometry"][0]) == {
        "x": -86.78,
        "y": 36.16,
        "spatialReference": {"wkid": 4326},
    }
    assert query3["geometryType"] == ["esriGeometryPoint"]
    assert query3["spatialRel"] == ["esriSpatialRelIntersects"]
    assert query3["distance"] == ["50"]
    assert query3["units"] == ["esriSRUnit_Kilometer"]


def test_shelters_validation_and_errors(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"FEMA_NSS": NSS_OPEN_EMPTY})
    store = store_mod.DisasterStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    with pytest.raises(store_mod.DisasterError) as info:
        store.shelters(state="California")
    assert info.value.reason == "invalid_state"
    with pytest.raises(store_mod.DisasterError) as info:
        store.shelters(lat=36.16, lon=-86.78)
    assert info.value.reason == "invalid_location"
    with pytest.raises(store_mod.DisasterError) as info:
        store.shelters(lat=91.0, lon=-86.78, radius_km=50)
    assert info.value.reason == "invalid_location"
    with pytest.raises(store_mod.DisasterError) as info:
        store.shelters(lat=36.16, lon=-86.78, radius_km=501)
    assert info.value.reason == "invalid_location"
    with pytest.raises(store_mod.DisasterError) as info:
        store.shelters(lat=36.16, lon=-86.78, radius_km="bad")
    assert info.value.reason == "invalid_location"
    assert calls == []

    fetch_err, _ = _fetcher({"FEMA_NSS": {"error": {"code": 400, "message": "bad query"}}})
    store_err = store_mod.DisasterStore(_services(tmp_path), fetcher=fetch_err, clock=lambda: NOW)
    with pytest.raises(store_mod.DisasterError) as info:
        store_err.shelters()
    assert info.value.reason == "upstream_error"
    assert "bad query" in str(info.value)

    fetch_bad, _ = _fetcher({"FEMA_NSS": {"objectIdFieldName": "objectid"}})
    store_bad = store_mod.DisasterStore(_services(tmp_path), fetcher=fetch_bad, clock=lambda: NOW)
    with pytest.raises(store_mod.DisasterError) as info:
        store_bad.shelters()
    assert info.value.reason == "bad_upstream_response"


def test_default_urllib_path_offline(tmp_path, monkeypatch):
    store_mod = submodule("store")
    captured = {}

    def fake_urlopen(request, timeout=None):
        captured["url"] = request.full_url
        captured["headers"] = {key.lower(): value for key, value in request.header_items()}
        captured["timeout"] = timeout
        captured["method"] = request.get_method()
        return _FakeResponse(OPENFEMA_NJ)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    store = store_mod.DisasterStore(
        _services(tmp_path, request_timeout_seconds=9), clock=lambda: NOW
    )
    result = store.declarations(state="NJ", limit=5)
    assert result["count"] == 1
    assert captured["url"].startswith(
        "https://www.fema.gov/api/open/v2/DisasterDeclarationsSummaries?"
    )
    assert captured["headers"]["user-agent"].startswith("EvaDisasterDesk/0.1")
    assert captured["headers"]["accept"] == "application/json"
    assert captured["timeout"] == 9.0
    assert captured["method"] == "GET"

    def http_error(request, timeout=None):
        raise store_mod.urllib.error.HTTPError(request.full_url, 403, "forbidden", {}, None)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", http_error)
    with pytest.raises(store_mod.DisasterError) as info:
        store.declarations()
    assert info.value.reason == "http" and "HTTP 403" in str(info.value)

    def url_error(request, timeout=None):
        raise store_mod.urllib.error.URLError("no route")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", url_error)
    with pytest.raises(store_mod.DisasterError) as info:
        store.declarations()
    assert info.value.reason == "network"

    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(b"not json"),
    )
    with pytest.raises(store_mod.DisasterError) as info:
        store.declarations()
    assert info.value.reason == "bad_upstream_response"

    monkeypatch.setattr(store_mod, "MAX_BODY_BYTES", 10)
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(OPENFEMA_NJ),
    )
    with pytest.raises(store_mod.DisasterError) as info:
        store.declarations()
    assert info.value.reason == "too_large"


def test_tool_handlers_toolerror_and_params_validation(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    services = _services(tmp_path)

    bad_state = tools_mod.declarations(
        services, tools_mod.DeclarationsParams(state="California")
    )
    assert isinstance(bad_state, ToolError)
    assert bad_state.details["reason"] == "invalid_state"

    bad_type = tools_mod.alerts(services, tools_mod.AlertsParams(type="XX"))
    assert isinstance(bad_type, ToolError)
    assert bad_type.details["reason"] == "invalid_type"

    no_app = tools_mod.reports(services, tools_mod.ReportsParams(query="flood"))
    assert isinstance(no_app, ToolError)
    assert no_app.details["reason"] == "appname_required"

    bad_loc = tools_mod.shelters(services, tools_mod.SheltersParams(lat=36.16))
    assert isinstance(bad_loc, ToolError)
    assert bad_loc.details["reason"] == "invalid_location"

    def boom(self, *args, **kwargs):
        raise store_mod.DisasterError("GDACS: HTTP 503.", reason="http")

    monkeypatch.setattr(store_mod.DisasterStore, "_get_json", boom)
    failed = tools_mod.alerts(services, tools_mod.AlertsParams())
    assert isinstance(failed, ToolError)
    assert failed.details["reason"] == "http"
    assert "503" in str(failed.message)

    def kaboom(self, *args, **kwargs):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(store_mod.DisasterStore, "declarations", kaboom)
    generic = tools_mod.declarations(services, tools_mod.DeclarationsParams())
    assert isinstance(generic, ToolError)
    assert generic.details["reason"] == "error"
    assert "RuntimeError" in str(generic.message)
    status_ok = tools_mod.status(services)
    assert isinstance(status_ok, dict) and status_ok["ok"] is True

    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        tools_mod.DeclarationsParams(since_days=91)
    with pytest.raises(ValidationError):
        tools_mod.DeclarationsParams(limit=26)
    with pytest.raises(ValidationError):
        tools_mod.AlertsParams(days=0)
    with pytest.raises(ValidationError):
        tools_mod.ReportsParams(limit=21)
    with pytest.raises(ValidationError):
        tools_mod.SheltersParams(lat="north")
    with pytest.raises(ValidationError):
        tools_mod.SheltersParams(limit=1, extra_key="nope")
    assert tools_mod.DeclarationsParams().since_days == 30
    assert tools_mod.DeclarationsParams().limit == 15
    assert tools_mod.AlertsParams().min_alert == "Orange"
    assert tools_mod.AlertsParams().type is None
    assert tools_mod.ReportsParams().limit == 15
    assert tools_mod.SheltersParams().open_only is True


def test_cli_commands_and_error_exit(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    services = _services(tmp_path)
    ctx = CliContext(plugin_id="disaster-desk", services=services)

    root_cmd = _cli_handler(module, "disaster")
    root_result = root_cmd(ctx, {})
    assert root_result.status == 0
    assert "Usage: eva disaster status" in root_result.text

    status_cmd = _cli_handler(module, "disaster status")
    plain = status_cmd(ctx, {})
    assert plain.status == 0
    assert "openfema: verified" in plain.text
    assert "reliefweb: requires_appname" in plain.text
    as_json = status_cmd(ctx, {"json": True})
    assert as_json.status == 0
    assert json.loads(as_json.text)["verified_at"] == "2027-01-02"

    def fake_get(self, source, url, params=None):
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        if "DisasterDeclarationsSummaries" in url:
            if "state eq 'HI'" in query.get("$filter", [""])[0]:
                return OPENFEMA_HI
            return OPENFEMA_NJ
        if "geteventlist/SEARCH" in url:
            return GDACS_PAYLOAD
        if "api.reliefweb.int/v2/disasters" in url:
            return RELIEFWEB_PAYLOAD
        if "FEMA_NSS/FeatureServer/0/query" in url:
            return NSS_OPEN_EMPTY
        if "FEMA_NSS/FeatureServer/5/query" in url:
            return NSS_CLOSED_ROWS
        raise AssertionError(url)

    monkeypatch.setattr(store_mod.DisasterStore, "_get_json", fake_get)

    declarations_cmd = _cli_handler(module, "disaster declarations")
    bad = declarations_cmd(ctx, {"state": "California"})
    assert bad.status == 1 and bad.text.startswith("✗") and "Invalid state" in bad.text
    nj = declarations_cmd(
        ctx,
        {"state": "NJ", "incident_type": None, "since_days": 60, "limit": 5, "json": False},
    )
    assert nj.status == 0
    assert "DR-4967-NJ" in nj.text
    assert "SEVERE STORMS" in nj.text
    hi_json = declarations_cmd(
        ctx, {"state": "HI", "incident_type": "Fire", "since_days": None, "limit": None, "json": True}
    )
    assert json.loads(hi_json.text)["count"] == 1

    alerts_cmd = _cli_handler(module, "disaster alerts")
    alerts_plain = alerts_cmd(
        ctx, {"type": "all", "min_alert": "Orange", "days": 30, "limit": 3, "json": False}
    )
    assert alerts_plain.status == 0
    assert "TC-999001" in alerts_plain.text
    bad_alert = alerts_cmd(
        ctx, {"type": "XX", "min_alert": "Orange", "days": 30, "limit": 3, "json": False}
    )
    assert bad_alert.status == 1 and bad_alert.text.startswith("✗")
    alerts_json = alerts_cmd(
        ctx, {"type": "EQ", "min_alert": "Green", "days": 30, "limit": 2, "json": True}
    )
    assert json.loads(alerts_json.text)["count"] == 2

    reports_cmd = _cli_handler(module, "disaster reports")
    refused = reports_cmd(ctx, {"query": "flood", "country": None, "limit": 5})
    assert refused.status == 1 and refused.text.startswith("✗")
    assert "appname" in refused.text

    monkeypatch.setattr(
        store_mod.DisasterStore,
        "_read_settings",
        lambda self: {
            "request_timeout_seconds": 15,
            "reliefweb_appname": "eva-test-app",
        },
    )
    reports_plain = reports_cmd(
        ctx, {"query": "flood", "country": "SSD", "limit": 5, "json": False}
    )
    assert reports_plain.status == 0
    assert "South Sudan: Floods" in reports_plain.text

    shelters_cmd = _cli_handler(module, "disaster shelters")
    open_plain = shelters_cmd(
        ctx,
        {
            "state": "TN",
            "lat": None,
            "lon": None,
            "radius_km": None,
            "include_closed": False,
            "limit": 5,
            "json": False,
        },
    )
    assert open_plain.status == 0
    assert "Open Shelters: 0 shelter(s)" in open_plain.text
    all_json = shelters_cmd(
        ctx,
        {
            "state": "TN",
            "lat": None,
            "lon": None,
            "radius_km": None,
            "include_closed": True,
            "limit": 5,
            "json": True,
        },
    )
    payload = json.loads(all_json.text)
    assert payload["open_only"] is False
    assert payload["count"] == 2
    bad_shelter = shelters_cmd(
        ctx,
        {
            "state": None,
            "lat": 36.16,
            "lon": None,
            "radius_km": None,
            "include_closed": False,
            "limit": 5,
            "json": False,
        },
    )
    assert bad_shelter.status == 1 and bad_shelter.text.startswith("✗")
