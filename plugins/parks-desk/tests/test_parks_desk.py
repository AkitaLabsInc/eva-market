"""parks-desk: NPS, RIDB and Parks Canada link registry normalization (offline)."""
from __future__ import annotations

import io
import json
import urllib.error
from urllib.parse import parse_qs, urlsplit

import pytest
from hermes_sdk import CliResult, ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from parks_desk_test_support import ROOT, load_package, submodule

PLUGIN_ID = "parks-desk"
CLOCK = 1_800_000_000.0


class FakeFetcher:
    def __init__(self, routes):
        self.routes = sorted(routes, key=lambda item: -len(item[0]))
        self.requests = []

    def __call__(self, url, *, method="GET", headers=None, body=None, timeout=20.0):
        self.requests.append(
            {
                "url": url,
                "method": method,
                "headers": dict(headers or {}),
                "body": body,
                "timeout": timeout,
            }
        )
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
    return parse_qs(urlsplit(url).query)


class FakeResponse:
    def __init__(self, status, body, headers):
        self.status = status
        self._body = body
        self.headers = headers

    def read(self, n=-1):
        return self._body if n is None or n < 0 else self._body[:n]

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


NPS_PARKS = {
    "total": "2",
    "limit": "2",
    "start": "0",
    "data": [
        {
            "id": "C08AD828-98FF-478E-A63C-614E7534274B",
            "url": "https://www.nps.gov/yose/index.htm",
            "fullName": "Yosemite National Park",
            "parkCode": "yose",
            "description": "<p>Yosemite is known for granite cliffs.</p>",
            "latitude": "37.83",
            "longitude": "-119.53",
            "states": "CA",
            "activities": [{"name": "Camping"}, {"name": "Hiking"}],
        },
        {
            "id": "second-uuid",
            "url": "https://www.nps.gov/alca/index.htm",
            "fullName": "Alcatraz Island",
            "parkCode": "alca",
            "description": "Alcatraz Island.",
            "latitude": "37.826",
            "longitude": "-122.423",
            "states": "CA",
        },
    ],
}

NPS_DETAIL = {
    "total": "1",
    "limit": "1",
    "start": "0",
    "data": [
        {
            "id": "C08AD828-98FF-478E-A63C-614E7534274B",
            "url": "https://www.nps.gov/yose/index.htm",
            "fullName": "Yosemite National Park",
            "name": "Yosemite",
            "parkCode": "yose",
            "description": "<h2>Overview</h2><p>Granite cliffs and waterfalls.</p>",
            "latitude": "37.83",
            "longitude": "-119.53",
            "states": "CA",
            "operatingHours": [
                {"name": "Yosemite National Park", "description": "Open 24 hours."}
            ],
            "entranceFees": [
                {"cost": "35.00", "title": "Entrance - Private Vehicle", "description": "Valid 7 days."}
            ],
            "contacts": {
                "phoneNumbers": [{"phoneNumber": "209-372-0200"}],
                "emailAddresses": [{"emailAddress": "yose@nps.gov"}],
            },
            "activities": [{"name": "Camping"}, {"name": "Hiking"}],
            "topics": [{"name": "Geology"}],
        }
    ],
}

RIDB_AREAS = {
    "RECDATA": [
        {
            "RecAreaID": "2837",
            "RecAreaName": "Yosemite National Park",
            "RecAreaDescription": "<h2>Yosemite</h2><p>Big granite valley.</p>",
            "RecAreaReservationURL": "https://www.recreation.gov/camping/gateways/2837",
            "RecAreaLatitude": 37.83,
            "RecAreaLongitude": -119.53,
            "Reservable": True,
        },
        {
            "RecAreaID": "1113",
            "RecAreaName": "Wallowa Whitman National Forest",
            "RecAreaDescription": "Forest land.",
            "RecAreaLatitude": 45.0,
            "RecAreaLongitude": -117.0,
            "Reservable": False,
        },
    ],
    "METADATA": {
        "RESULTS": {"CURRENT_COUNT": 2, "TOTAL_COUNT": 12},
        "PARAMETERS": {"QUERY": "yosemite", "LIMIT": 2, "OFFSET": 0},
    },
}

NPS_ALERTS = {
    "total": "2",
    "limit": "2",
    "start": "0",
    "data": [
        {
            "id": "A1",
            "url": "https://www.nps.gov/yose/planyourvisit/wroads.htm",
            "title": "Tioga Road closed",
            "parkCode": "yose",
            "description": "<p>Closed for snow.</p>",
            "category": "Park Closure",
        },
        {
            "id": "A2",
            "url": "",
            "title": "Carry tire chains",
            "parkCode": "yose",
            "description": "Chains may be required.",
            "category": "Park Closure",
        },
    ],
}

NPS_CAMPGROUNDS = {
    "total": "1",
    "limit": "1",
    "start": "0",
    "data": [
        {
            "id": "CG-UUID-1",
            "url": "https://www.nps.gov/yose/planyourvisit/upperpines.htm",
            "name": "Upper Pines Campground",
            "parkCode": "yose",
            "description": "A large campground.",
            "latitude": "37.7",
            "longitude": "-119.5",
            "reservationUrl": "https://www.recreation.gov/camping/campgrounds/232447",
            "addresses": [{"stateCode": "CA"}],
            "campsites": {"totalSites": "238"},
            "amenities": {
                "toilets": ["Flush Toilets - year round"],
                "potableWater": ["Yes - year round"],
                "showers": ["None"],
                "cellPhoneReception": "No",
            },
        }
    ],
}

RIDB_FACILITIES = {
    "RECDATA": [
        {
            "FacilityID": "233115",
            "FacilityName": "Upper Pines Campground",
            "FacilityTypeDescription": "Campground",
            "FacilityDescription": "<p>Big campground.</p>",
            "FacilityReservationURL": "https://www.recreation.gov/camping/campgrounds/233115",
            "FacilityLatitude": 37.7,
            "FacilityLongitude": -119.5,
            "RECAREA": [{"RecAreaID": "2837", "RecAreaName": "Yosemite National Park"}],
            "FACILITYADDRESS": [{"AddressStateCode": "CA"}],
            "CAMPSITE": [{"CampsiteID": "1"}, {"CampsiteID": "2"}],
        },
        {
            "FacilityID": "999",
            "FacilityName": "Yosemite Valley Visitor Center",
            "FacilityTypeDescription": "Visitor Center",
            "FacilityDescription": "Information.",
            "FacilityLatitude": 37.7,
            "FacilityLongitude": -119.5,
        },
    ],
    "METADATA": {"RESULTS": {"CURRENT_COUNT": 2, "TOTAL_COUNT": 2}},
}

RIDB_RECAREA_DETAIL = {
    "RecAreaID": "2837",
    "RecAreaName": "Yosemite National Park",
    "RecAreaDescription": "<h2>Overview</h2><p>Granite valley.</p>",
    "RecAreaFeeDescription": "<p>$35 per vehicle.</p>",
    "RecAreaPhone": "209-372-0200",
    "RecAreaEmail": "yose@nps.gov",
    "RecAreaReservationURL": "https://www.recreation.gov/camping/gateways/2837",
    "RecAreaLatitude": 37.83,
    "RecAreaLongitude": -119.53,
    "LINK": [
        {"LinkType": "Official Website", "URL": "https://www.nps.gov/yose/index.htm"}
    ],
    "ACTIVITY": [{"ActivityName": "Camping"}, {"ActivityName": "Hiking"}],
    "RECAREAADDRESS": [{"AddressStateCode": "CA"}],
}

RIDB_FACILITY_DETAIL = {
    "FacilityID": "233115",
    "FacilityName": "Upper Pines Campground",
    "FacilityTypeDescription": "Campground",
    "FacilityDescription": "<p>Big campground.</p>",
    "FacilityUseFeeDescription": "$36 per night.",
    "FacilityPhone": "209-372-0200",
    "FacilityEmail": "yose@nps.gov",
    "FacilityReservationURL": "https://www.recreation.gov/camping/campgrounds/233115",
    "FacilityLatitude": 37.7,
    "FacilityLongitude": -119.5,
    "LINK": [
        {
            "LinkType": "Official Website",
            "URL": "https://www.nps.gov/yose/planyourvisit/upperpines.htm",
        }
    ],
    "ACTIVITY": [{"ActivityName": "Camping"}],
    "RECAREA": [{"RecAreaName": "Yosemite National Park"}],
    "FACILITYADDRESS": [{"AddressStateCode": "CA"}],
}


def _settings(**extra):
    base = {"timeout_seconds": 20, "nps_api_key": "", "ridb_api_key": ""}
    base.update(extra)
    return base


def _store(tmp_path, fetcher, **settings):
    store_mod = submodule("store")
    services = FakeServices(
        profile_home=tmp_path, settings=_settings(**settings)
    ).to_services()
    return store_mod.ParksStore(services, fetcher=fetcher, clock=lambda: CLOCK)


def _host(tmp_path, **settings):
    module = load_package()
    services = FakeServices(profile_home=tmp_path, settings=_settings(**settings))
    return TestHost(module.plugin, services=services, plugin_id=PLUGIN_ID)


@pytest.fixture(autouse=True)
def _clear_env(monkeypatch):
    monkeypatch.delenv("NPS_API_KEY", raising=False)
    monkeypatch.delenv("RIDB_API_KEY", raising=False)


# ── manifest / declarations ────────────────────────────────────────────────────


def test_manifest_and_tool_declarations():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == [
        "parks_alerts",
        "parks_campgrounds",
        "parks_detail",
        "parks_search",
        "parks_status",
    ]
    assert {tool.toolset for tool in module.plugin.tools} == {"parks-desk"}
    declarations = module.plugin.declarations()
    assert declarations["provides_tools"] == names
    assert declarations["provides_hooks"] == []
    assert declarations["provides_middleware"] == []
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: parks-desk" in text and "manifest_version: 2" in text
    assert "kind: standalone" in text and "version: 0.1.0" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    for name in names:
        assert f"  - {name}" in text
    for key in ("timeout_seconds:", "nps_api_key:", "ridb_api_key:"):
        assert key in text


# ── status ─────────────────────────────────────────────────────────────────────


def test_status_reports_providers_without_network_and_redacts_keys(tmp_path):
    fake = FakeFetcher([])
    status = _store(
        tmp_path, fake, nps_api_key="nps-secret-123", ridb_api_key="ridb-secret-456"
    ).status()
    assert status["ok"] is True and status["plugin"] == "parks-desk"
    assert status["providers"]["nps"]["configured"] is True
    assert status["providers"]["nps"]["key_source"] == "settings"
    assert status["providers"]["nps"]["key_required"] is True
    assert status["providers"]["ridb"]["configured"] is True
    assert status["providers"]["ridb"]["key_source"] == "settings"
    assert status["providers"]["parks_canada"]["link_only"] is True
    assert status["providers"]["parks_canada"]["available"] is False
    assert any("pc.gc.ca/en/pn-np" in link["url"] for link in status["providers"]["parks_canada"]["links"])
    assert status["timeout_seconds"] == 20.0
    assert ", ".join(status["attribution"]) and status["attribution"]["note"]
    assert status["verified"] == "2027-01-02"
    dumped = json.dumps(status)
    assert "nps-secret-123" not in dumped and "ridb-secret-456" not in dumped
    assert fake.requests == []


def test_keys_from_env_and_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("NPS_API_KEY", "env-nps-key")
    monkeypatch.setenv("RIDB_API_KEY", "env-ridb-key")
    status = _store(tmp_path, FakeFetcher([])).status()
    assert status["providers"]["nps"]["configured"] is True
    assert status["providers"]["nps"]["key_source"] == "env"
    assert status["providers"]["ridb"]["configured"] is True
    assert status["providers"]["ridb"]["key_source"] == "env"
    dumped = json.dumps(status)
    assert "env-nps-key" not in dumped and "env-ridb-key" not in dumped
    monkeypatch.delenv("NPS_API_KEY")
    monkeypatch.delenv("RIDB_API_KEY")
    services = FakeServices(
        profile_home=tmp_path,
        settings=_settings(),
        secrets={"NPS_API_KEY": "secret-nps", "RIDB_API_KEY": "secret-ridb"},
    ).to_services()
    status = submodule("store").ParksStore(services).status()
    assert status["providers"]["nps"]["key_source"] == "secrets"
    assert "secret-nps" not in json.dumps(status)


# ── search ─────────────────────────────────────────────────────────────────────


def test_nps_search_normalization_and_key_handling(tmp_path):
    fake = FakeFetcher([("/parks?", (200, NPS_PARKS))])
    store = _store(tmp_path, fake, nps_api_key="test-nps-key")
    result = store.search(query="yosemite", state="ca", source="nps", limit=2)
    assert result["ok"] is True and result["country"] == "us"
    assert result["count"] == 2 and result["state"] == "CA"
    row = result["results"][0]
    assert row["source"] == "nps" and row["id"] == "yose"
    assert row["name"] == "Yosemite National Park" and row["type"] == "park"
    assert row["state"] == "CA" and row["country"] == "US"
    assert row["description_short"] == "Yosemite is known for granite cliffs."
    assert row["lat"] == 37.83 and row["lon"] == -119.53
    assert row["url"] == "https://www.nps.gov/yose/index.htm"
    assert result["providers"]["nps"]["total"] == 2
    request = fake.requests[0]
    assert request["url"].startswith("https://developer.nps.gov/api/v1/parks?")
    q = _query(request["url"])
    assert q["api_key"] == ["test-nps-key"]
    assert q["q"] == ["yosemite"] and q["stateCode"] == ["CA"]
    assert q["limit"] == ["2"]
    dumped = json.dumps(result)
    assert "test-nps-key" not in dumped


def test_ridb_search_uses_apikey_header_and_normalizes(tmp_path):
    fake = FakeFetcher([("/recareas?", (200, RIDB_AREAS))])
    store = _store(tmp_path, fake, ridb_api_key="test-ridb-key")
    result = store.search(query="yosemite", state="CA", source="ridb", limit=2)
    assert result["count"] == 2
    row = result["results"][0]
    assert row["source"] == "ridb" and row["id"] == "2837"
    assert row["name"] == "Yosemite National Park"
    assert row["type"] == "recreation_area"
    assert row["state"] == "CA"
    assert row["description_short"] == "Yosemite Big granite valley."
    assert row["url"] == "https://www.recreation.gov/camping/gateways/2837"
    assert row["reservable"] is True
    assert result["providers"]["ridb"]["total"] == 12
    request = fake.requests[0]
    assert request["url"].startswith("https://ridb.recreation.gov/api/v1/recareas?")
    assert request["headers"].get("apikey") == "test-ridb-key"
    q = _query(request["url"])
    assert "apikey" not in q
    assert q["query"] == ["yosemite"] and q["state"] == ["CA"]
    assert q["full"] == ["false"] and q["limit"] == ["2"]
    assert "test-ridb-key" not in json.dumps(result)


def test_search_missing_keys_sources_and_skipping(tmp_path):
    store = _store(tmp_path, FakeFetcher([]))
    for source in ("all", "nps", "ridb"):
        with pytest.raises(submodule("store").StoreError) as exc:
            store.search(source=source)
        assert exc.value.reason == "missing_key"

    fake = FakeFetcher([("/parks?", (200, NPS_PARKS))])
    only_nps = _store(tmp_path, fake, nps_api_key="test-nps-key")
    result = only_nps.search(source="all", limit=2)
    assert result["count"] == 2
    assert any("RIDB skipped" in note for note in result["notes"])
    with pytest.raises(submodule("store").StoreError) as exc:
        only_nps.search(source="ridb")
    assert exc.value.reason == "missing_key"


def test_search_country_ca_is_link_only_registry(tmp_path):
    fake = FakeFetcher([])
    store = _store(tmp_path, fake)
    result = store.search(country="ca", query="reservation")
    assert result["link_only"] is True and result["country"] == "ca"
    assert result["count"] == 1
    assert result["results"][0]["source"] == "parks_canada"
    assert result["results"][0]["url"] == "https://reservation.pc.gc.ca/"
    assert "link-only" in " ".join(result["notes"]).lower()
    assert fake.requests == []

    empty = store.search(country="ca", query="campground number 42")
    assert empty["count"] == 0 and any("No Parks Canada link entry" in n for n in empty["notes"])
    with pytest.raises(submodule("store").StoreError) as exc:
        store.search(country="ca", state="ON")
    assert exc.value.reason == "invalid_arguments"


def test_search_validation(tmp_path):
    store = _store(
        tmp_path,
        FakeFetcher([("/parks?", (200, NPS_PARKS))]),
        nps_api_key="k",
    )
    with pytest.raises(submodule("store").StoreError) as exc:
        store.search(state="California")
    assert exc.value.reason == "invalid_arguments"
    with pytest.raises(submodule("store").StoreError) as exc:
        store.search(query="x" * 121)
    assert exc.value.reason == "invalid_arguments"
    with pytest.raises(submodule("store").StoreError) as exc:
        store.search(country="fr")
    assert exc.value.reason == "invalid_arguments"
    # store clamps limit defensively even when called outside pydantic
    result = store.search(source="nps", limit=999)
    assert result["limit"] == 25


# ── detail ─────────────────────────────────────────────────────────────────────


def test_nps_detail_normalization(tmp_path):
    fake = FakeFetcher([("/parks?", (200, NPS_DETAIL))])
    store = _store(tmp_path, fake, nps_api_key="test-nps-key")
    result = store.detail("nps", "yose")
    assert result["ok"] is True and result["source"] == "nps"
    assert result["id"] == "yose" and result["name"] == "Yosemite National Park"
    assert result["description"] == "Overview Granite cliffs and waterfalls."
    assert result["hours"][0]["description"] == "Open 24 hours."
    assert result["fees"][0]["cost"] == "35.00"
    assert result["contact"] == {"phone": "209-372-0200", "email": "yose@nps.gov"}
    assert result["activities"] == ["Camping", "Hiking"]
    assert result["url"] == "https://www.nps.gov/yose/index.htm"
    q = _query(fake.requests[0]["url"])
    assert q["parkCode"] == ["yose"] and q["api_key"] == ["test-nps-key"]
    assert "test-nps-key" not in json.dumps(result)

    with pytest.raises(submodule("store").StoreError) as exc:
        store.detail("nps", "yosemite national park!")
    assert exc.value.reason == "invalid_arguments"


def test_ridb_detail_recarea_and_facility_fallback(tmp_path):
    fake = FakeFetcher(
        [
            ("/recareas/2837", (200, RIDB_RECAREA_DETAIL)),
            ("/recareas/233115", (404, {"error": "not found"})),
            ("/facilities/233115", (200, RIDB_FACILITY_DETAIL)),
            ("/recareas/999999", (404, {"error": "not found"})),
            ("/facilities/999999", (404, {"error": "not found"})),
        ]
    )
    store = _store(tmp_path, fake, ridb_api_key="test-ridb-key")
    recarea = store.detail("ridb", "2837")
    assert recarea["type"] == "recreation_area"
    assert recarea["name"] == "Yosemite National Park"
    assert recarea["description"] == "Overview Granite valley."
    assert recarea["fees"] == [{"title": None, "cost": None, "description": "$35 per vehicle."}]
    assert recarea["contact"] == {"phone": "209-372-0200", "email": "yose@nps.gov"}
    assert recarea["activities"] == ["Camping", "Hiking"]
    assert recarea["hours"] is None
    assert recarea["url"] == "https://www.nps.gov/yose/index.htm"
    assert fake.requests[0]["headers"].get("apikey") == "test-ridb-key"
    assert "full=true" in fake.requests[0]["url"]

    facility = store.detail("ridb", "233115")
    assert facility["type"] == "facility"
    assert facility["facility_type"] == "Campground"
    assert facility["park"] == "Yosemite National Park"
    assert facility["reservation_url"] == "https://www.recreation.gov/camping/campgrounds/233115"
    assert facility["fees"][0]["description"] == "$36 per night."
    assert facility["url"] == "https://www.nps.gov/yose/planyourvisit/upperpines.htm"

    with pytest.raises(submodule("store").StoreError) as exc:
        store.detail("ridb", "999999")
    assert exc.value.reason == "not_found"


def test_detail_missing_key_and_bad_source(tmp_path):
    store = _store(tmp_path, FakeFetcher([]))
    for source, ident in (("nps", "yose"), ("ridb", "2837")):
        with pytest.raises(submodule("store").StoreError) as exc:
            store.detail(source, ident)
        assert exc.value.reason == "missing_key"
    with pytest.raises(submodule("store").StoreError) as exc:
        store.detail("all", "yose")
    assert exc.value.reason == "invalid_arguments"


# ── alerts ─────────────────────────────────────────────────────────────────────


def test_nps_alerts_normalization_and_validation(tmp_path):
    fake = FakeFetcher([("/alerts?", (200, NPS_ALERTS))])
    store = _store(tmp_path, fake, nps_api_key="test-nps-key")
    result = store.alerts(state="ca", limit=2)
    assert result["count"] == 2 and result["total"] == 2
    row = result["alerts"][0]
    assert row["park_code"] == "yose" and row["title"] == "Tioga Road closed"
    assert row["category"] == "Park Closure"
    assert row["description_short"] == "Closed for snow."
    assert row["url"] == "https://www.nps.gov/yose/planyourvisit/wroads.htm"
    assert result["alerts"][1]["url"] is None
    q = _query(fake.requests[0]["url"])
    assert q["stateCode"] == ["CA"] and q["api_key"] == ["test-nps-key"]

    result = store.alerts(park_code="YOSE", limit=1)
    assert result["park_code"] == "yose"
    assert _query(fake.requests[1]["url"])["parkCode"] == ["yose"]

    with pytest.raises(submodule("store").StoreError) as exc:
        store.alerts()
    assert exc.value.reason == "invalid_arguments"
    with pytest.raises(submodule("store").StoreError) as exc:
        store.alerts(state="CA", park_code="bad code!")
    assert exc.value.reason == "invalid_arguments"


def test_alerts_canada_link_only_and_missing_key(tmp_path):
    fake = FakeFetcher([])
    canada = _store(tmp_path, fake).alerts(country="ca")
    assert canada["link_only"] is True and canada["count"] == 0
    assert any("reservation.pc.gc.ca" in link["url"] for link in canada["links"])
    assert any("no machine-readable" in note.lower() for note in canada["notes"])
    assert fake.requests == []

    with pytest.raises(submodule("store").StoreError) as exc:
        _store(tmp_path, fake).alerts(state="CA")
    assert exc.value.reason == "missing_key"


# ── campgrounds ────────────────────────────────────────────────────────────────


def test_campgrounds_nps_and_ridb_filtering(tmp_path):
    fake = FakeFetcher(
        [
            ("/campgrounds?", (200, NPS_CAMPGROUNDS)),
            ("/facilities?", (200, RIDB_FACILITIES)),
        ]
    )
    store = _store(tmp_path, fake, nps_api_key="test-nps-key", ridb_api_key="test-ridb-key")
    nps = store.campgrounds(query="yosemite", state="CA", source="nps", limit=2)
    assert nps["count"] == 1
    row = nps["campgrounds"][0]
    assert row["source"] == "nps" and row["id"] == "CG-UUID-1"
    assert row["park"] == "yose" and row["state"] == "CA"
    assert row["sites"] == 238
    assert "toilets: Flush Toilets - year round" in row["amenities_short"]
    assert "showers" not in row["amenities_short"]
    assert row["reservation_url"] == "https://www.recreation.gov/camping/campgrounds/232447"

    ridb = store.campgrounds(query="yosemite", state="CA", source="ridb", limit=2)
    assert ridb["count"] == 1
    rrow = ridb["campgrounds"][0]
    assert rrow["source"] == "ridb" and rrow["id"] == "233115"
    assert rrow["park"] == "Yosemite National Park" and rrow["state"] == "CA"
    assert rrow["sites"] == 2
    assert rrow["facility_type"] == "Campground"
    assert ridb["providers"]["ridb"]["scanned"] == 2
    assert any("filtered locally" in note for note in ridb["notes"])

    with pytest.raises(submodule("store").StoreError) as exc:
        _store(tmp_path, FakeFetcher([])).campgrounds()
    assert exc.value.reason == "missing_key"
    # country='ca' is link-only before any key check
    canada = _store(tmp_path, FakeFetcher([])).campgrounds(country="ca")
    assert canada["link_only"] is True and canada["count"] == 0
    assert any("pc.gc.ca/en/pn-np" in link["url"] for link in canada["links"])


# ── handlers / tools / CLI ─────────────────────────────────────────────────────


def test_handlers_return_toolerror_never_raise(tmp_path):
    tools_mod = submodule("tools")
    services = FakeServices(
        profile_home=tmp_path, settings=_settings()
    ).to_services()
    status = tools_mod.handle_status(services)
    assert status["ok"] is True
    search = tools_mod.handle_search(services, tools_mod.SearchParams())
    assert isinstance(search, ToolError) and search.details["reason"] == "missing_key"
    detail = tools_mod.handle_detail(services, tools_mod.DetailParams(source="nps", id="yose"))
    assert isinstance(detail, ToolError) and detail.details["reason"] == "missing_key"
    alerts = tools_mod.handle_alerts(services, tools_mod.AlertsParams(state="CA"))
    assert isinstance(alerts, ToolError) and alerts.details["reason"] == "missing_key"
    invalid = tools_mod.handle_alerts(services, tools_mod.AlertsParams())
    assert isinstance(invalid, ToolError) and invalid.details["reason"] == "invalid_arguments"
    camps = tools_mod.handle_campgrounds(services, tools_mod.CampgroundsParams())
    assert isinstance(camps, ToolError) and camps.details["reason"] == "missing_key"
    ca = tools_mod.handle_campgrounds(
        services, tools_mod.CampgroundsParams(country="ca")
    )
    assert ca["link_only"] is True


def test_tools_and_cli_through_testhost(tmp_path, monkeypatch):
    store_mod = submodule("store")
    fetcher = FakeFetcher(
        [
            ("/parks?api_key=test-nps-key&parkCode=yose", (200, NPS_DETAIL)),
            ("/parks?", (200, NPS_PARKS)),
            ("/recareas/2837", (200, RIDB_RECAREA_DETAIL)),
            ("/recareas?", (200, RIDB_AREAS)),
            ("/alerts?", (200, NPS_ALERTS)),
            ("/campgrounds?", (200, NPS_CAMPGROUNDS)),
            ("/facilities?", (200, RIDB_FACILITIES)),
        ]
    )
    monkeypatch.setattr(store_mod, "urllib_fetch", fetcher)
    settings = {"nps_api_key": "test-nps-key", "ridb_api_key": "test-ridb-key"}
    with _host(tmp_path, **settings) as host:
        status = host.call_tool("parks_status", {})
        assert status["providers"]["nps"]["configured"] is True

        search = host.call_tool("parks_search", {"query": "yosemite", "limit": 2})
        assert search["count"] >= 2

        detail = host.call_tool("parks_detail", {"source": "nps", "id": "yose"})
        assert detail["name"] == "Yosemite National Park"

        ridb_detail = host.call_tool("parks_detail", {"source": "ridb", "id": "2837"})
        assert ridb_detail["type"] == "recreation_area"

        alerts = host.call_tool("parks_alerts", {"state": "CA", "limit": 2})
        assert alerts["count"] == 2

        camps = host.call_tool("parks_campgrounds", {"state": "CA", "limit": 2})
        assert camps["count"] >= 1

        with pytest.raises(ArgumentError):
            host.call_tool("parks_search", {"limit": 26})
        with pytest.raises(ArgumentError):
            host.call_tool("parks_detail", {"source": "all", "id": "yose"})

        root = host.run_command("parks", [])
        assert isinstance(root, CliResult) and root.status == 0
        assert "Usage: eva parks status" in root.text

        cli_status = host.run_command("parks status", ["--json"])
        assert cli_status.status == 0
        assert json.loads(cli_status.text)["plugin"] == "parks-desk"
        assert "NPS configured" in host.run_command("parks status", []).text

        cli_search = host.run_command(
            "parks search", ["--query", "yosemite", "--limit", "2", "--json"]
        )
        assert cli_search.status == 0 and json.loads(cli_search.text)["count"] >= 2
        assert "Yosemite" in host.run_command(
            "parks search", ["--query", "yosemite", "--limit", "2"]
        ).text

        cli_detail = host.run_command("parks detail", ["nps", "yose", "--json"])
        assert cli_detail.status == 0
        assert json.loads(cli_detail.text)["name"] == "Yosemite National Park"
        assert "Yosemite National Park" in host.run_command(
            "parks detail", ["nps", "yose"]
        ).text

        cli_alerts = host.run_command(
            "parks alerts", ["--state", "CA", "--limit", "2", "--json"]
        )
        assert cli_alerts.status == 0 and json.loads(cli_alerts.text)["count"] == 2
        assert "Tioga Road closed" in host.run_command(
            "parks alerts", ["--state", "CA", "--limit", "2"]
        ).text

        cli_camps = host.run_command(
            "parks campgrounds", ["--state", "CA", "--limit", "2", "--json"]
        )
        assert cli_camps.status == 0 and json.loads(cli_camps.text)["count"] >= 1
        assert "Upper Pines" in host.run_command(
            "parks campgrounds", ["--state", "CA", "--limit", "2"]
        ).text

    with _host(tmp_path) as host:
        missing = host.run_command("parks search", ["--query", "yosemite"])
        assert missing.status == 1 and missing.text.startswith("✗")
        assert "nps_api_key" in missing.text
        ca = host.run_command("parks search", ["--country", "ca", "--json"])
        assert ca.status == 0 and json.loads(ca.text)["link_only"] is True


# ── HTTP / transport edges ─────────────────────────────────────────────────────


def test_http_error_mapping_and_response_edges(tmp_path):
    store_mod = submodule("store")

    missing_key = _store(
        tmp_path,
        FakeFetcher(
            [
                (
                    "/parks?",
                    (
                        403,
                        {
                            "error": {
                                "code": "API_KEY_MISSING",
                                "message": "An API key was not provided.",
                            }
                        },
                    ),
                )
            ]
        ),
        nps_api_key="bad-key",
    )
    with pytest.raises(store_mod.StoreError) as exc:
        missing_key.search(source="nps")
    assert exc.value.reason == "forbidden" and "API_KEY_MISSING" in str(exc.value)

    limited = _store(
        tmp_path,
        FakeFetcher(
            [
                (
                    "/parks?",
                    (
                        429,
                        {
                            "error": {
                                "code": "OVER_RATE_LIMIT",
                                "message": "You have exceeded your rate limit.",
                            }
                        },
                    ),
                )
            ]
        ),
        nps_api_key="good-key",
    )
    with pytest.raises(store_mod.StoreError) as exc:
        limited.search(source="nps")
    assert exc.value.reason == "rate_limit"
    assert "good-key" not in str(exc.value)

    bad_json = _store(tmp_path, FakeFetcher([("/parks?", (200, "<html>no</html>"))]), nps_api_key="k")
    with pytest.raises(store_mod.StoreError) as exc:
        bad_json.search(source="nps")
    assert exc.value.reason == "bad_response"

    too_big = _store(
        tmp_path,
        FakeFetcher([("/parks?", (200, b"{" + b" " * (4 * 1024 * 1024) + b"}"))]),
        nps_api_key="k",
    )
    with pytest.raises(store_mod.StoreError) as exc:
        too_big.search(source="nps")
    assert exc.value.reason == "too_large"

    bad_shape = _store(tmp_path, FakeFetcher([("/parks?", (200, {"data": "nope"}))]), nps_api_key="k")
    with pytest.raises(store_mod.StoreError) as exc:
        bad_shape.search(source="nps")
    assert exc.value.reason == "bad_response"


def test_urllib_fetch_https_headers_timeout_and_errors(monkeypatch):
    store_mod = submodule("store")
    calls = []

    class Open:
        def __init__(self, response=None, error=None):
            self.response = response
            self.error = error

        def open(self, request, timeout=None):
            calls.append({"request": request, "timeout": timeout})
            if self.error is not None:
                raise self.error
            return self.response

    def opener(response=None, error=None):
        return lambda *a, **k: Open(response, error)

    monkeypatch.setattr(
        store_mod.urllib.request,
        "build_opener",
        opener(FakeResponse(200, b'{"total":"0","data":[]}', {"Content-Type": "application/json"})),
    )
    status, headers, raw = store_mod.urllib_fetch(
        "https://developer.nps.gov/api/v1/parks?api_key=%2A", headers={"X-Test": "1"}, timeout=7
    )
    assert status == 200 and raw.startswith(b"{")
    assert headers["content-type"] == "application/json"
    request = calls[-1]["request"]
    assert request.full_url.startswith("https://developer.nps.gov/")
    assert request.get_method() == "GET"
    assert "EvaParksDesk/0.1" in request.get_header("User-agent")
    assert request.get_header("X-test") == "1"
    assert calls[-1]["timeout"] == 7.0

    for bad in ("http://developer.nps.gov/api/v1/parks", "https://user:pass@developer.nps.gov/api/v1/parks"):
        with pytest.raises(store_mod.StoreError) as exc:
            store_mod.urllib_fetch(bad)
        assert exc.value.reason == "invalid_url"

    body = io.BytesIO(b'{"error":{"code":"API_KEY_MISSING"}}')
    err = urllib.error.HTTPError(
        "https://developer.nps.gov/api/v1/parks", 403, "Forbidden", {"Content-Type": "application/json"}, body
    )
    monkeypatch.setattr(store_mod.urllib.request, "build_opener", opener(error=err))
    status, _, raw = store_mod.urllib_fetch("https://developer.nps.gov/api/v1/parks")
    assert status == 403 and b"API_KEY_MISSING" in raw

    monkeypatch.setattr(
        store_mod.urllib.request,
        "build_opener",
        opener(FakeResponse(200, b"x" * (4 * 1024 * 1024 + 1), {})),
    )
    with pytest.raises(store_mod.StoreError) as exc:
        store_mod.urllib_fetch("https://developer.nps.gov/api/v1/parks")
    assert exc.value.reason == "too_large"
