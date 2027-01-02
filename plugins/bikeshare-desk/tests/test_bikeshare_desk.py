"""Bike Share Desk: GBFS/TfL normalization, transport, tools and CLI (offline)."""
from __future__ import annotations

import gzip
import io
import json
import math
import urllib.error
import urllib.parse

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from bikeshare_desk_test_support import ROOT, load_package, submodule

USER_AGENT = "Eva BikeShare Desk/0.1 (contact@example.invalid)"

NYC_DISCOVERY_URL = "https://gbfs.citibikenyc.com/gbfs/gbfs.json"
NYC_INFO_URL = "https://gbfs.lyft.com/gbfs/1.1/bkn/en/station_information.json"
NYC_STATUS_URL = "https://gbfs.lyft.com/gbfs/1.1/bkn/en/station_status.json"
TOR_DISCOVERY_URL = "https://tor.publicbikesystem.net/customer/gbfs/v2/gbfs.json"
TOR_INFO_URL = "https://toronto.publicbikesystem.net/customer/gbfs/v2/en/station_information"
TOR_STATUS_URL = "https://toronto.publicbikesystem.net/customer/gbfs/v2/en/station_status"
TOR_VTYPES_URL = "https://toronto.publicbikesystem.net/customer/gbfs/v2/en/vehicle_types"
BIXI_DISCOVERY_URL = "https://gbfs.velobixi.com/gbfs/gbfs.json"
BIXI_INFO_URL = "https://gbfs.velobixi.com/gbfs/en/station_information.json"
BIXI_STATUS_URL = "https://gbfs.velobixi.com/gbfs/en/station_status.json"
VAN_DISCOVERY_URL = "https://gbfs.kappa.fifteen.eu/gbfs/2.2/mobi/en/gbfs.json"
VAN_INFO_URL = "https://gbfs.kappa.fifteen.eu/gbfs/2.2/mobi/en/station_information.json"
VAN_STATUS_URL = "https://gbfs.kappa.fifteen.eu/gbfs/2.2/mobi/en/station_status.json"
VAN_VTYPES_URL = "https://gbfs.kappa.fifteen.eu/gbfs/2.2/mobi/en/vehicle_types.json"
TFL_LIST_URL = "https://api.tfl.gov.uk/BikePoint/"
TFL_ONE_URL = "https://api.tfl.gov.uk/BikePoint/BikePoints_1"


# -- helpers --------------------------------------------------------------------


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _host(tmp_path, **settings):
    return TestHost(
        load_package().plugin,
        services=FakeServices(profile_home=tmp_path, settings=settings),
        plugin_id="bikeshare-desk",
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
        calls.append({"method": method, "url": url, "headers": dict(headers), "data": data})
        for marker, value in ordered:
            if marker in url:
                if isinstance(value, Exception):
                    raise value
                if callable(value):
                    return _as_result(value(method, url, headers, data), store_mod)
                return _as_result(value, store_mod)
        raise AssertionError(f"unexpected request: {method} {url}")

    return fetch, calls


class _FakeResponse:
    def __init__(self, payload=None, *, raw: bytes | None = None, headers=None, status=200):
        self._body = raw if raw is not None else _bytes(payload)
        self.status = status
        self.headers = headers or {}

    def read(self, size=-1):
        return self._body if size is None or size < 0 else self._body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _patch_urlopen(monkeypatch, routes):
    store_mod = submodule("store")
    captured = []
    ordered = sorted(routes.items(), key=lambda item: len(item[0]), reverse=True)

    def fake_urlopen(request, timeout=None):
        url = request.full_url
        captured.append(
            {
                "url": url,
                "method": request.get_method(),
                "headers": {k.lower(): v for k, v in request.header_items()},
                "timeout": timeout,
            }
        )
        for marker, value in ordered:
            if marker in url:
                if isinstance(value, Exception):
                    raise value
                if callable(value):
                    return _FakeResponse(value(request))
                if isinstance(value, tuple) and len(value) == 3:
                    status, headers, payload = value
                    if status >= 400:
                        raise urllib.error.HTTPError(url, status, "error", headers, None)
                    return _FakeResponse(payload, headers=headers, status=status)
                return _FakeResponse(value)
        raise AssertionError(f"unexpected URL: {url}")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    return captured


# -- fixtures -------------------------------------------------------------------


def _feeds(*items):
    return [{"name": name, "url": url} for name, url in items]


def _nyc_discovery():
    return {
        "version": "1.1",
        "last_updated": 1798911046,
        "ttl": 60,
        "data": {
            "en": {
                "feeds": _feeds(
                    ("system_information", "https://gbfs.lyft.com/gbfs/1.1/bkn/en/system_information.json"),
                    ("station_information", NYC_INFO_URL),
                    ("station_status", NYC_STATUS_URL),
                )
            }
        },
    }


def _nyc_information():
    return {
        "version": "1.1",
        "last_updated": 1798911046,
        "ttl": 60,
        "data": {
            "stations": [
                {
                    "station_id": "66dcbac5-0aca-11e7-82f6-3863bb44ef7c",
                    "name": "Broadway & W 41 St",
                    "lat": 40.7550,
                    "lon": -73.9870,
                    "capacity": 40,
                },
                {
                    "station_id": "59b747c1-fbfb-4a3d-9394-8d06834d7c98",
                    "name": "Sherman Ave & Thayer St",
                    "lat": 40.863124,
                    "lon": -73.926994,
                    "capacity": 21,
                },
                {
                    "station_id": "s3",
                    "name": "Central Park South",
                    "lat": 40.7660,
                    "lon": -73.9770,
                    "capacity": 30,
                },
            ]
        },
    }


def _nyc_status():
    return {
        "version": "1.1",
        "last_updated": 1798911048,
        "ttl": 60,
        "data": {
            "stations": [
                {
                    "station_id": "59b747c1-fbfb-4a3d-9394-8d06834d7c98",
                    "num_bikes_available": 4,
                    "num_docks_available": 13,
                    "is_installed": 1,
                    "is_renting": 1,
                    "is_returning": 1,
                    "last_reported": 1798910913,
                    "num_ebikes_available": 1,
                },
                {
                    "station_id": "66dcbac5-0aca-11e7-82f6-3863bb44ef7c",
                    "num_bikes_available": 0,
                    "num_docks_available": 0,
                    "is_installed": 0,
                    "is_renting": 0,
                    "is_returning": 0,
                    "last_reported": 1798910000,
                },
            ]
        },
    }


def _nyc_routes(**overrides):
    routes = {
        "gbfs.citibikenyc.com/gbfs/gbfs.json": _nyc_discovery(),
        "gbfs.lyft.com/gbfs/1.1/bkn/en/station_information.json": _nyc_information(),
        "gbfs.lyft.com/gbfs/1.1/bkn/en/station_status.json": _nyc_status(),
    }
    routes.update(overrides)
    return routes


def _tor_discovery():
    return {
        "version": "2.3",
        "last_updated": 1798911102,
        "ttl": 4,
        "data": {
            "en": {
                "feeds": _feeds(
                    ("station_information", TOR_INFO_URL),
                    ("station_status", TOR_STATUS_URL),
                    ("vehicle_types", TOR_VTYPES_URL),
                )
            },
            "fr": {"feeds": _feeds(("station_information", "https://example.invalid/fr"))},
        },
    }


def _tor_information():
    return {
        "version": "2.3",
        "last_updated": 1798911123,
        "ttl": 3,
        "data": {
            "stations": [
                {
                    "station_id": "7000",
                    "name": "Fort York Blvd / Capreol Ct",
                    "lat": 43.63970679931218,
                    "lon": -79.39614309573555,
                    "capacity": 47,
                }
            ]
        },
    }


def _tor_status():
    return {
        "version": "2.3",
        "last_updated": 1798911129,
        "ttl": 9,
        "data": {
            "stations": [
                {
                    "station_id": "7000",
                    "num_bikes_available": 10,
                    "num_docks_available": 40,
                    "is_installed": True,
                    "is_renting": True,
                    "is_returning": True,
                    "last_reported": 1798911006,
                    "vehicle_types_available": [
                        {"vehicle_type_id": "BOOST", "count": 2},
                        {"vehicle_type_id": "ICONIC", "count": 5},
                        {"vehicle_type_id": "CHLOE", "count": 3},
                        {"vehicle_type_id": "ASTRO", "count": 1},
                    ],
                }
            ]
        },
    }


def _tor_vtypes():
    return {
        "version": "2.3",
        "data": {
            "vehicle_types": [
                {"vehicle_type_id": "ICONIC", "propulsion_type": "human", "form_factor": "bicycle"},
                {"vehicle_type_id": "BOOST", "propulsion_type": "electric_assist", "form_factor": "bicycle"},
                {"vehicle_type_id": "EFIT", "propulsion_type": "electric_assist", "form_factor": "bicycle"},
                {"vehicle_type_id": "CHLOE", "propulsion_type": "electric", "form_factor": "scooter_standing"},
                {"vehicle_type_id": "ASTRO", "propulsion_type": "electric_assist", "form_factor": "bicycle"},
            ]
        },
    }


def _tor_routes(**overrides):
    routes = {
        "tor.publicbikesystem.net/customer/gbfs/v2/gbfs.json": _tor_discovery(),
        "toronto.publicbikesystem.net/customer/gbfs/v2/en/station_information": _tor_information(),
        "toronto.publicbikesystem.net/customer/gbfs/v2/en/station_status": _tor_status(),
        "toronto.publicbikesystem.net/customer/gbfs/v2/en/vehicle_types": _tor_vtypes(),
    }
    routes.update(overrides)
    return routes


def _bixi_discovery():
    return {
        "last_updated": 1798911103,
        "ttl": 10,
        "data": {
            "en": {
                "feeds": _feeds(
                    ("station_information", BIXI_INFO_URL),
                    ("station_status", BIXI_STATUS_URL),
                )
            }
        },
    }


def _bixi_information():
    return {
        "last_updated": 1798911124,
        "ttl": 10,
        "data": {
            "stations": [
                {
                    "station_id": "3",
                    "name": "Clark / Ontario",
                    "lat": 45.510579991189736,
                    "lon": -73.56685101985931,
                    "capacity": 19,
                }
            ]
        },
    }


def _bixi_status():
    return {
        "last_updated": 1798911124,
        "ttl": 10,
        "data": {
            "stations": [
                {
                    "station_id": "3",
                    "num_bikes_available": 3,
                    "num_ebikes_available": 0,
                    "num_docks_available": 16,
                    "is_installed": 1,
                    "is_renting": 1,
                    "is_returning": 1,
                    "last_reported": 1798908739,
                }
            ]
        },
    }


def _bixi_routes(**overrides):
    routes = {
        "gbfs.velobixi.com/gbfs/gbfs.json": _bixi_discovery(),
        "gbfs.velobixi.com/gbfs/en/station_information.json": _bixi_information(),
        "gbfs.velobixi.com/gbfs/en/station_status.json": _bixi_status(),
    }
    routes.update(overrides)
    return routes


def _van_discovery():
    return {
        "version": "2.2",
        "last_updated": 1798911141,
        "ttl": 60,
        "data": {
            "en": {
                "feeds": _feeds(
                    ("station_information", VAN_INFO_URL),
                    ("station_status", VAN_STATUS_URL),
                    ("vehicle_types", VAN_VTYPES_URL),
                )
            }
        },
    }


def _van_information():
    return {
        "version": "2.2",
        "last_updated": 1798911149,
        "ttl": 60,
        "data": {
            "stations": [
                {
                    "station_id": "0008",
                    "name": "7th & Ash",
                    "lat": 49.26496,
                    "lon": -123.116934,
                    "capacity": 16,
                }
            ]
        },
    }


def _van_status():
    return {
        "version": "2.2",
        "last_updated": 1798911145,
        "ttl": 60,
        "data": {
            "stations": [
                {
                    "station_id": "0008",
                    "is_installed": True,
                    "is_renting": True,
                    "is_returning": True,
                    "last_reported": 1798911145,
                    "num_bikes_available": 11,
                    "num_docks_available": 5,
                    "vehicle_types_available": [
                        {"vehicle_type_id": "3", "count": 0},
                        {"vehicle_type_id": "1", "count": 9},
                        {"vehicle_type_id": "2", "count": 2},
                    ],
                }
            ]
        },
    }


def _van_vtypes():
    return {
        "version": "2.2",
        "data": {
            "vehicle_types": [
                {"vehicle_type_id": "3", "propulsion_type": "electric_assist", "form_factor": "bicycle"},
                {"vehicle_type_id": "1", "propulsion_type": "human", "form_factor": "bicycle"},
                {"vehicle_type_id": "2", "propulsion_type": "electric_assist", "form_factor": "bicycle"},
            ]
        },
    }


def _van_routes(**overrides):
    routes = {
        "gbfs.kappa.fifteen.eu/gbfs/2.2/mobi/en/gbfs.json": _van_discovery(),
        "gbfs.kappa.fifteen.eu/gbfs/2.2/mobi/en/station_information.json": _van_information(),
        "gbfs.kappa.fifteen.eu/gbfs/2.2/mobi/en/station_status.json": _van_status(),
        "gbfs.kappa.fifteen.eu/gbfs/2.2/mobi/en/vehicle_types.json": _van_vtypes(),
    }
    routes.update(overrides)
    return routes


def _tfl_place(
    place_id="BikePoints_1",
    name="River Street , Clerkenwell",
    lat=51.5261,
    lon=-0.1054,
    *,
    bikes="5",
    ebikes="1",
    empty_docks="27",
    docks="37",
    installed="true",
    locked="false",
    modified="2027-01-02T14:50:54.497Z",
    terminal="001023",
):
    props = [
        ("TerminalName", terminal),
        ("Installed", installed),
        ("Locked", locked),
        ("NbBikes", bikes),
        ("NbEmptyDocks", empty_docks),
        ("NbDocks", docks),
        ("NbEBikes", ebikes),
    ]
    return {
        "$type": "Tfl.Api.Presentation.Entities.Place, Tfl.Api.Presentation.Entities",
        "id": place_id,
        "url": f"/Place/{place_id}",
        "commonName": name,
        "placeType": "BikePoint",
        "additionalProperties": [
            {"key": key, "value": value, "modified": modified, "category": "Description"}
            for key, value in props
        ],
        "lat": lat,
        "lon": lon,
    }


def _tfl_places():
    return [
        _tfl_place(),
        _tfl_place(
            "BikePoints_2",
            "Bayswater Road, Hyde Park",
            51.511933,
            -0.174411,
            bikes="0",
            ebikes="0",
            empty_docks="9",
            docks="10",
            locked="true",
            modified="2027-01-02T14:55:00.000Z",
            terminal="001018",
        ),
        _tfl_place(
            "BikePoints_3",
            "Broken place",
            51.5,
            -0.1,
            bikes="0",
            ebikes="0",
            empty_docks="0",
            docks="12",
            installed="false",
            terminal="001099",
        ),
    ]


def _tfl_routes(**overrides):
    routes = {
        "api.tfl.gov.uk/BikePoint/": _tfl_places(),
        "api.tfl.gov.uk/BikePoint/BikePoints_1": _tfl_place(),
    }
    routes.update(overrides)
    return routes


# -- manifest / registration ----------------------------------------------------


def test_manifest_tools_cli_and_config():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == [
        "bikeshare_cities",
        "bikeshare_station",
        "bikeshare_stations",
        "bikeshare_status",
    ]
    assert all(tool.toolset == "bikeshare-desk" for tool in module.plugin.tools)

    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: bikeshare-desk" in text
    assert "label: Bike Share Desk" in text
    assert "kind: standalone" in text
    assert "manifest_version: 2" in text
    assert "author: Akita Labs" in text
    assert "license: MIT" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert "provides_hooks: []" in text and "provides_middleware: []" in text
    assert "  request_timeout_seconds:" in text
    assert "gbfs.citibikenyc.com" in text
    assert "api.tfl.gov.uk/BikePoint/" in text
    assert "gbfs.kappa.fifteen.eu" in text
    assert "2027-01-02" in text
    assert "no telemetry" in text.lower()
    assert "ttl" in text.lower()

    cli_names = sorted(
        item.name
        for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == [
        "bikeshare",
        "bikeshare cities",
        "bikeshare station",
        "bikeshare stations",
        "bikeshare status",
    ]
    assert not any(name.startswith("bikeshare-desk") for name in cli_names)


# -- status / cities ------------------------------------------------------------


def test_status_is_offline_with_verified_cities_and_caveats(tmp_path):
    store_mod = submodule("store")
    called = []

    def fetch(*args, **kwargs):
        called.append(args)
        raise AssertionError("status must not use the network")

    services = _services(tmp_path, request_timeout_seconds=8)
    result = store_mod.BikeShareStore(services, fetcher=fetch).status()
    assert called == []
    assert result["ok"] is True
    assert result["plugin"] == "bikeshare-desk"
    assert result["version"] == "0.1.0"
    assert result["keyless"] is True
    assert result["verified_date"] == "2027-01-02"
    assert result["timeout_seconds"] == 8.0

    cities = {city["key"]: city for city in result["cities"]}
    assert list(cities) == ["nyc", "toronto", "montreal", "chicago", "vancouver", "london"]
    assert cities["nyc"]["feed_version"] == "1.1"
    assert cities["nyc"]["stations_observed"] == 2520
    assert cities["nyc"]["discovery_url"] == NYC_DISCOVERY_URL
    assert cities["toronto"]["feed_version"] == "2.3"
    assert cities["montreal"]["feed_version"] is None
    assert cities["vancouver"]["discovery_url"] == VAN_DISCOVERY_URL
    assert cities["london"]["source"] == "tfl"
    assert cities["london"]["discovery_url"] == TFL_LIST_URL
    assert all(city["verified"] == "2027-01-02" for city in cities.values())

    assert result["cache"]["mode"].startswith("none")
    assert "ttl" in result["cache"]["ttl_note"].lower()
    assert result["cache"]["observed_feed_ttls_seconds"]["nyc"] == 60
    assert result["cache"]["observed_feed_ttls_seconds"]["toronto"] == 4
    assert "london" not in result["cache"]["observed_feed_ttls_seconds"]

    caveats = " ".join(result["caveats"]).lower()
    assert "minute by minute" in caveats
    assert "e-bike" in caveats and "optional" in caveats
    assert "third-party" in caveats
    assert "installed && !locked" in caveats
    assert "smoove" in caveats
    assert "no cache" in caveats
    assert any("2027-01-02" in note for note in result["notes"])


def test_cities_is_offline_and_lists_operators(tmp_path):
    store_mod = submodule("store")
    result = store_mod.BikeShareStore(
        _services(tmp_path), fetcher=lambda *a, **k: (_ for _ in ()).throw(AssertionError("network"))
    ).cities()
    assert result["ok"] is True
    assert result["count"] == 6
    keys = [city["key"] for city in result["cities"]]
    assert keys == ["nyc", "toronto", "montreal", "chicago", "vancouver", "london"]
    nyc = result["cities"][0]
    assert nyc["name"] == "New York City (Citi Bike)"
    assert "Lyft" in nyc["operator"]
    assert "Transport for London" in result["cities"][-1]["operator"]
    assert "nyc, toronto" in result["note"]


# -- NYC listing ----------------------------------------------------------------


def test_nyc_stations_normalized_sorted_and_optional_fields(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(_nyc_routes())
    result = store_mod.BikeShareStore(_services(tmp_path), fetcher=fetch).stations("nyc")

    assert [call["url"] for call in calls] == [
        NYC_DISCOVERY_URL,
        NYC_INFO_URL,
        NYC_STATUS_URL,
    ]
    assert result["ok"] is True
    assert result["city"] == "nyc"
    assert result["city_name"] == "New York City (Citi Bike)"
    assert result["source"] == "gbfs"
    assert result["feed_version"] == "1.1"
    assert result["limit"] == 10
    assert result["count"] == 3 and result["matched"] == 3
    assert result["feed_ttl_seconds"] == 60
    assert result["ebikes_source"] == "num_ebikes_available"
    assert result["feed_last_updated"] == "2027-01-02T17:30:48Z"
    assert "minute by minute" in result["note"]

    names = [station["name"] for station in result["stations"]]
    assert names == [
        "Broadway & W 41 St",
        "Central Park South",
        "Sherman Ave & Thayer St",
    ]

    broadway, central, sherman = result["stations"]
    assert broadway == {
        "city": "nyc",
        "station_id": "66dcbac5-0aca-11e7-82f6-3863bb44ef7c",
        "name": "Broadway & W 41 St",
        "lat": 40.755,
        "lon": -73.987,
        "capacity": 40,
        "bikes_available": 0,
        "docks_available": 0,
        "renting": False,
        "returning": False,
        "last_reported": "2027-01-02T17:13:20Z",
    }
    assert "ebikes_available" not in broadway

    assert central == {
        "city": "nyc",
        "station_id": "s3",
        "name": "Central Park South",
        "lat": 40.766,
        "lon": -73.977,
        "capacity": 30,
    }
    assert "bikes_available" not in central and "last_reported" not in central

    assert sherman["station_id"] == "59b747c1-fbfb-4a3d-9394-8d06834d7c98"
    assert sherman["bikes_available"] == 4
    assert sherman["docks_available"] == 13
    assert sherman["ebikes_available"] == 1
    assert sherman["capacity"] == 21
    assert sherman["renting"] is True and sherman["returning"] is True
    assert sherman["last_reported"] == "2027-01-02T17:28:33Z"
    assert "distance_m" not in sherman


def test_query_filter_is_case_insensitive_and_empty_result_is_normal(tmp_path):
    store_mod = submodule("store")
    fetch, _ = _fetcher(_nyc_routes())
    store = store_mod.BikeShareStore(_services(tmp_path), fetcher=fetch)

    hit = store.stations("nyc", query="  broadWAY ")
    assert hit["query"] == "broadWAY"
    assert hit["count"] == 1 and hit["matched"] == 1
    assert hit["stations"][0]["name"] == "Broadway & W 41 St"

    miss = store.stations("nyc", query="zzz-not-there")
    assert miss["ok"] is True
    assert miss["count"] == 0 and miss["matched"] == 0
    assert miss["stations"] == []
    assert "zzz-not-there" in miss["empty_note"]


def test_nearby_distance_sort_and_radius_filter(tmp_path):
    store_mod = submodule("store")
    fetch, _ = _fetcher(_nyc_routes())
    store = store_mod.BikeShareStore(_services(tmp_path), fetcher=fetch)

    nearby = store.stations("nyc", lat=40.8630, lon=-73.9270)
    assert nearby["lat"] == 40.863 and nearby["lon"] == -73.927
    distances = [station["distance_m"] for station in nearby["stations"]]
    assert distances == sorted(distances)
    assert nearby["stations"][0]["station_id"] == "59b747c1-fbfb-4a3d-9394-8d06834d7c98"
    assert nearby["stations"][0]["distance_m"] < 100
    assert all(isinstance(d, int) for d in distances)

    small = store.stations("nyc", lat=40.8630, lon=-73.9270, radius_m=500)
    assert small["radius_m"] == 500
    assert small["count"] == 1 and small["matched"] == 1
    assert small["stations"][0]["station_id"].startswith("59b747c1")

    wide = store.stations("nyc", lat=40.8630, lon=-73.9270, radius_m=20000)
    assert wide["count"] == 3 and wide["matched"] == 3

    none = store.stations("nyc", lat=40.8630, lon=-73.9270, radius_m=5)
    assert none["count"] == 0 and none["matched"] == 0
    assert "empty_note" in none

    combined = store.stations(
        "nyc", query="broadway", lat=40.8630, lon=-73.9270, radius_m=20000
    )
    assert combined["count"] == 1
    assert combined["stations"][0]["name"] == "Broadway & W 41 St"
    assert combined["stations"][0]["distance_m"] > 1000


def test_limit_caps_at_30_and_clamps_low_values(tmp_path):
    store_mod = submodule("store")
    info_rows = []
    status_rows = []
    for index in range(35):
        sid = f"bulk-{index:02d}"
        info_rows.append(
            {
                "station_id": sid,
                "name": f"Station {index:02d}",
                "lat": 40.70 + index * 0.001,
                "lon": -74.00,
                "capacity": 10,
            }
        )
        status_rows.append(
            {
                "station_id": sid,
                "num_bikes_available": index,
                "num_docks_available": 10 - (index % 10),
                "is_renting": 1,
                "is_returning": 1,
                "num_ebikes_available": 0,
            }
        )
    routes = _nyc_routes(**{
        "gbfs.lyft.com/gbfs/1.1/bkn/en/station_information.json": {
            "version": "1.1", "data": {"stations": info_rows}
        },
        "gbfs.lyft.com/gbfs/1.1/bkn/en/station_status.json": {
            "version": "1.1", "data": {"stations": status_rows}
        },
    })
    fetch, _ = _fetcher(routes)
    store = store_mod.BikeShareStore(_services(tmp_path), fetcher=fetch)

    capped = store.stations("nyc", limit=100)
    assert capped["limit"] == 30
    assert capped["count"] == 30 and capped["matched"] == 35

    default = store.stations("nyc")
    assert default["limit"] == 10 and default["count"] == 10

    low = store.stations("nyc", limit=0)
    assert low["limit"] == 1 and low["count"] == 1

    with pytest.raises(store_mod.BikeShareError) as excinfo:
        store.stations("nyc", limit=2.5)
    assert excinfo.value.reason == "invalid_limit"


def test_unknown_city_and_aliases(tmp_path):
    store_mod = submodule("store")
    fetch, _ = _fetcher(_van_routes())
    store = store_mod.BikeShareStore(_services(tmp_path), fetcher=fetch)

    with pytest.raises(store_mod.BikeShareError) as excinfo:
        store.stations("atlantis")
    assert excinfo.value.reason == "unknown_city"
    assert "nyc" in str(excinfo.value) and "london" in str(excinfo.value)

    for bad in ("", "   ", None):
        with pytest.raises(store_mod.BikeShareError) as excinfo:
            store.stations(bad)
        assert excinfo.value.reason == "unknown_city"

    van = store.stations("VAN")
    assert van["city"] == "vancouver"
    assert van["count"] == 1

    with pytest.raises(store_mod.BikeShareError) as excinfo:
        store.stations("mobi", lat=49.26, lon=-123.11, radius_m=-1)
    assert excinfo.value.reason == "invalid_radius"


def test_stations_validation_errors(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(_nyc_routes())
    store = store_mod.BikeShareStore(_services(tmp_path), fetcher=fetch)

    cases = [
        ({"lat": 40.7}, "invalid_coordinates"),
        ({"lon": -73.9}, "invalid_coordinates"),
        ({"lat": 91, "lon": -73.9}, "invalid_coordinates"),
        ({"lat": 40.7, "lon": 181}, "invalid_coordinates"),
        ({"lat": "north", "lon": -73.9}, "invalid_coordinates"),
        ({"radius_m": 500}, "invalid_radius"),
        ({"lat": 40.7, "lon": -73.9, "radius_m": 0}, "invalid_radius"),
        ({"lat": 40.7, "lon": -73.9, "radius_m": 100001}, "invalid_radius"),
        ({"lat": 40.7, "lon": -73.9, "radius_m": "wide"}, "invalid_radius"),
    ]
    for kwargs, reason in cases:
        with pytest.raises(store_mod.BikeShareError) as excinfo:
            store.stations("nyc", **kwargs)
        assert excinfo.value.reason == reason, kwargs
    assert calls == []  # validation happens before any feed fetch


# -- GBFS v2 / v3-ish shapes and e-bike derivations -----------------------------


def test_toronto_v2_derives_ebikes_from_vehicle_types(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(_tor_routes())
    result = store_mod.BikeShareStore(_services(tmp_path), fetcher=fetch).stations("toronto")

    urls = [call["url"] for call in calls]
    assert urls == [TOR_DISCOVERY_URL, TOR_INFO_URL, TOR_STATUS_URL, TOR_VTYPES_URL]
    assert result["feed_version"] == "2.3"
    assert result["feed_ttl_seconds"] == 3  # station_information ttl wins
    assert result["ebikes_source"] == "vehicle_types"
    station = result["stations"][0]
    assert station["station_id"] == "7000"
    assert station["bikes_available"] == 10
    assert station["docks_available"] == 40
    assert station["capacity"] == 47
    # BOOST 2 + ASTRO 1; ICONIC (human) and CHLOE (standing scooter) excluded.
    assert station["ebikes_available"] == 3
    assert station["renting"] is True and station["returning"] is True
    assert station["last_reported"] == "2027-01-02T17:30:06Z"


def test_toronto_vehicle_types_failure_omits_ebikes(tmp_path):
    store_mod = submodule("store")
    routes = _tor_routes()
    routes.pop("toronto.publicbikesystem.net/customer/gbfs/v2/en/vehicle_types")
    fetch, _ = _fetcher(routes)
    result = store_mod.BikeShareStore(_services(tmp_path), fetcher=fetch).stations("toronto")
    assert result["ebikes_source"] is None
    assert "ebikes_available" not in result["stations"][0]
    assert result["stations"][0]["bikes_available"] == 10


def test_vancouver_v2_2_derives_ebikes(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(_van_routes())
    result = store_mod.BikeShareStore(_services(tmp_path), fetcher=fetch).stations("vancouver")
    assert [call["url"] for call in calls][-1] == VAN_VTYPES_URL
    assert result["feed_version"] == "2.2"
    assert result["ebikes_source"] == "vehicle_types"
    station = result["stations"][0]
    assert station["station_id"] == "0008"
    assert station["name"] == "7th & Ash"
    assert station["bikes_available"] == 11
    assert station["docks_available"] == 5
    assert station["ebikes_available"] == 2


def test_montreal_discovery_without_version_and_direct_ebikes(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(_bixi_routes())
    result = store_mod.BikeShareStore(_services(tmp_path), fetcher=fetch).stations("montreal")
    assert len(calls) == 3  # no vehicle_types fetch needed
    assert result["feed_version"] is None
    assert result["ebikes_source"] == "num_ebikes_available"
    station = result["stations"][0]
    assert station["station_id"] == "3"
    assert station["bikes_available"] == 3
    assert station["ebikes_available"] == 0
    assert station["docks_available"] == 16
    assert station["last_reported"] == store_mod._iso_utc(1798908739)


def test_discovery_shapes_v1_list_and_plain_feeds_dict():
    store_mod = submodule("store")
    v1 = {
        "data": [
            {"name": "station_information", "url": "https://a.example/info.json"},
            {"name": "station_status", "url": "https://a.example/status.json"},
        ]
    }
    assert store_mod._extract_feeds(v1) == {
        "station_information": "https://a.example/info.json",
        "station_status": "https://a.example/status.json",
    }
    v1_1_no_en = {
        "data": {
            "fr": {
                "feeds": [
                    {"name": "station_information", "url": "https://b.example/info"},
                    {"name": "station_status", "url": "https://b.example/status"},
                ]
            }
        }
    }
    assert store_mod._extract_feeds(v1_1_no_en)["station_status"] == "https://b.example/status"
    top_level = {
        "feeds": [
            {"name": "station_information", "url": "https://c.example/info"},
            {"name": "station_status", "url": "https://c.example/status"},
        ]
    }
    assert store_mod._extract_feeds(top_level)["station_information"] == "https://c.example/info"
    with pytest.raises(store_mod.BikeShareError) as excinfo:
        store_mod._extract_feeds({"data": {"en": {"feeds": "nope"}}})
    assert excinfo.value.reason == "bad_upstream_response"


def test_uuid_and_integer_station_ids_are_strings(tmp_path):
    store_mod = submodule("store")
    routes = _nyc_routes(**{
        "gbfs.lyft.com/gbfs/1.1/bkn/en/station_information.json": {
            "version": "1.1",
            "data": {
                "stations": [
                    {"station_id": 12345, "name": "Numeric Id", "lat": 40.7, "lon": -73.9, "capacity": "12"}
                ]
            },
        },
        "gbfs.lyft.com/gbfs/1.1/bkn/en/station_status.json": {
            "version": "1.1",
            "data": {"stations": [{"station_id": "12345", "num_bikes_available": "2", "num_ebikes_available": 1}]},
        },
    })
    fetch, _ = _fetcher(routes)
    result = store_mod.BikeShareStore(_services(tmp_path), fetcher=fetch).stations("nyc")
    station = result["stations"][0]
    assert station["station_id"] == "12345"
    assert station["capacity"] == 12
    assert station["bikes_available"] == 2
    assert station["ebikes_available"] == 1


def test_malformed_rows_are_skipped_and_unmatched_status_is_ignored(tmp_path):
    store_mod = submodule("store")
    routes = _nyc_routes(**{
        "gbfs.lyft.com/gbfs/1.1/bkn/en/station_information.json": {
            "version": "1.1",
            "data": {
                "stations": [
                    {"station_id": "ok", "name": "Good Station", "lat": 40.7, "lon": -73.9},
                    {"station_id": "", "name": "No Id", "lat": 40.7, "lon": -73.9},
                    {"station_id": "badlat", "name": "Bad Lat", "lat": 999, "lon": -73.9},
                    "not-a-dict",
                ]
            },
        },
        "gbfs.lyft.com/gbfs/1.1/bkn/en/station_status.json": {
            "version": "1.1",
            "data": {
                "stations": [
                    {"station_id": "ok", "num_bikes_available": 6, "is_renting": "yes", "is_returning": "no"},
                    {"station_id": "ghost", "num_bikes_available": 99},
                ]
            },
        },
    })
    fetch, _ = _fetcher(routes)
    store = store_mod.BikeShareStore(_services(tmp_path), fetcher=fetch)
    result = store.stations("nyc")
    assert result["count"] == 1
    station = result["stations"][0]
    assert station["station_id"] == "ok"
    assert station["bikes_available"] == 6
    assert station["renting"] is True and station["returning"] is False
    assert "ebikes_available" not in station
    with pytest.raises(store_mod.BikeShareError) as excinfo:
        store.station("nyc", "ghost")
    assert excinfo.value.reason == "not_found"


def test_boolean_and_int_flag_parsing():
    store_mod = submodule("store")
    assert store_mod._bool_value(True) is True
    assert store_mod._bool_value(False) is False
    assert store_mod._bool_value(1) is True
    assert store_mod._bool_value(0) is False
    assert store_mod._bool_value("true") is True
    assert store_mod._bool_value("False") is False
    assert store_mod._bool_value("maybe") is None
    assert store_mod._bool_value(2) is None


# -- TfL ------------------------------------------------------------------------


def test_london_stations_normalize_tfl_properties(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(_tfl_routes())
    result = store_mod.BikeShareStore(_services(tmp_path), fetcher=fetch).stations("london")

    assert [call["url"] for call in calls] == [TFL_LIST_URL]
    assert result["city"] == "london"
    assert result["source"] == "tfl"
    assert result["feed_version"] == "TfL BikePoint API"
    assert result["ebikes_source"] is None
    assert result["count"] == 3 and result["matched"] == 3
    names = [station["name"] for station in result["stations"]]
    assert names == [
        "Bayswater Road, Hyde Park",
        "Broken place",
        "River Street , Clerkenwell",
    ]
    bayswater, broken, river = result["stations"]
    assert river == {
        "city": "london",
        "station_id": "BikePoints_1",
        "name": "River Street , Clerkenwell",
        "lat": 51.5261,
        "lon": -0.1054,
        "bikes_available": 5,
        "ebikes_available": 1,
        "docks_available": 27,
        "capacity": 37,
        "renting": True,
        "returning": True,
        "last_reported": "2027-01-02T14:50:54Z",
    }
    assert bayswater["renting"] is False and bayswater["returning"] is False
    assert bayswater["bikes_available"] == 0
    assert bayswater["last_reported"] == "2027-01-02T14:55:00Z"
    assert broken["renting"] is False and broken["returning"] is False
    assert broken["capacity"] == 12


def test_london_station_detail_accepts_id_forms_and_maps_404(tmp_path, monkeypatch):
    store_mod = submodule("store")
    fetch, calls = _fetcher(_tfl_routes())
    store = store_mod.BikeShareStore(_services(tmp_path), fetcher=fetch)

    first = store.station("london", "BikePoints_1")
    second = store.station("london", "1")
    assert first["source"] == "tfl"
    assert first["station"]["station_id"] == "BikePoints_1"
    assert first["station"]["bikes_available"] == 5
    assert second["station"] == first["station"]
    assert calls[0]["url"] == TFL_ONE_URL and calls[1]["url"] == TFL_ONE_URL

    for bad in ("foo", "BikePoints_abc", "BikePoints_1/../../x", ""):
        with pytest.raises(store_mod.BikeShareError) as excinfo:
            store.station("london", bad)
        assert excinfo.value.reason == "invalid_station_id", bad

    missing_routes = {
        "api.tfl.gov.uk/BikePoint/": (404, {}, {"error": "not found"}),
    }
    fetch2, _ = _fetcher(missing_routes)
    store2 = store_mod.BikeShareStore(_services(tmp_path), fetcher=fetch2)
    with pytest.raises(store_mod.BikeShareError) as excinfo:
        store2.station("london", "BikePoints_999999")
    assert excinfo.value.reason == "not_found"
    assert "BikePoints_999999" in str(excinfo.value)


def test_tfl_list_must_be_a_list(tmp_path):
    store_mod = submodule("store")
    fetch, _ = _fetcher({"api.tfl.gov.uk/BikePoint/": {"not": "a list"}})
    store = store_mod.BikeShareStore(_services(tmp_path), fetcher=fetch)
    with pytest.raises(store_mod.BikeShareError) as excinfo:
        store.stations("london")
    assert excinfo.value.reason == "bad_upstream_response"


# -- GBFS station detail --------------------------------------------------------


def test_station_detail_gbfs_found_and_not_found(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(_nyc_routes())
    store = store_mod.BikeShareStore(_services(tmp_path), fetcher=fetch)

    result = store.station("nyc", "59b747c1-fbfb-4a3d-9394-8d06834d7c98")
    assert result["ok"] is True
    assert result["city"] == "nyc"
    assert result["source"] == "gbfs"
    assert result["feed_version"] == "1.1"
    assert result["feed_ttl_seconds"] == 60
    station = result["station"]
    assert station["name"] == "Sherman Ave & Thayer St"
    assert station["bikes_available"] == 4 and station["ebikes_available"] == 1
    assert station["last_reported"] == "2027-01-02T17:28:33Z"
    assert len(calls) == 3

    with pytest.raises(store_mod.BikeShareError) as excinfo:
        store.station("nyc", "no-such-id")
    assert excinfo.value.reason == "not_found"
    assert "nyc" in str(excinfo.value).lower() or "New York" in str(excinfo.value)

    for bad in ("", "   ", None):
        with pytest.raises(store_mod.BikeShareError) as excinfo:
            store.station("nyc", bad)
        assert excinfo.value.reason == "invalid_station_id"


# -- transport / errors ---------------------------------------------------------


def test_network_http_errors_and_bad_payloads_map_to_reasons(tmp_path):
    store_mod = submodule("store")

    def run(routes):
        fetch, _ = _fetcher(routes)
        store = store_mod.BikeShareStore(_services(tmp_path), fetcher=fetch)
        return store

    with pytest.raises(store_mod.BikeShareError) as excinfo:
        run({"gbfs.citibikenyc.com": OSError("offline")}).stations("nyc")
    assert excinfo.value.reason == "network"

    for status, reason in ((500, "http"), (503, "http"), (429, "rate_limited"), (403, "auth_failed"), (400, "bad_request"), (404, "not_found")):
        with pytest.raises(store_mod.BikeShareError) as excinfo:
            run({"gbfs.citibikenyc.com": (status, {}, {"error": "x"})}).stations("nyc")
        assert excinfo.value.reason == reason, status
        assert excinfo.value.status == status

    with pytest.raises(store_mod.BikeShareError) as excinfo:
        run({"gbfs.citibikenyc.com": "not json at all"}).stations("nyc")
    assert excinfo.value.reason == "bad_upstream_response"

    with pytest.raises(store_mod.BikeShareError) as excinfo:
        run({"gbfs.citibikenyc.com": {"data": {"en": {"feeds": []}}}}).stations("nyc")
    assert excinfo.value.reason == "bad_upstream_response"
    assert "station_information" in str(excinfo.value)

    partial = _nyc_routes()
    partial.pop("gbfs.lyft.com/gbfs/1.1/bkn/en/station_status.json")
    with pytest.raises(store_mod.BikeShareError) as excinfo:
        run(partial).stations("nyc")
    assert excinfo.value.reason == "network"

    bad_info = _nyc_routes(**{"gbfs.lyft.com/gbfs/1.1/bkn/en/station_information.json": {"version": "1.1", "data": {}}})
    with pytest.raises(store_mod.BikeShareError) as excinfo:
        run(bad_info).stations("nyc")
    assert excinfo.value.reason == "bad_upstream_response"
    assert "data.stations" in str(excinfo.value)


def test_untrusted_feed_urls_are_refused(tmp_path):
    store_mod = submodule("store")
    for bad_url in (
        "http://gbfs.lyft.com/gbfs/1.1/bkn/en/station_information.json",
        "https://127.0.0.1/station_information.json",
        "https://localhost/station_information.json",
        "https://user:pass@gbfs.lyft.com/info.json",
        "https://gbfs.lyft.com:8443/info.json",
    ):
        discovery = _nyc_discovery()
        discovery["data"]["en"]["feeds"] = _feeds(
            ("station_information", bad_url),
            ("station_status", NYC_STATUS_URL),
        )
        routes = _nyc_routes(**{"gbfs.citibikenyc.com/gbfs/gbfs.json": discovery})
        fetch, calls = _fetcher(routes)
        store = store_mod.BikeShareStore(_services(tmp_path), fetcher=fetch)
        with pytest.raises(store_mod.BikeShareError) as excinfo:
            store.stations("nyc")
        assert excinfo.value.reason == "bad_upstream_response", bad_url
        assert "refused" in str(excinfo.value).lower()
        assert len(calls) == 1  # the bad URL was never fetched


def test_transport_uses_https_timeout_user_agent_and_gzip(tmp_path, monkeypatch):
    store_mod = submodule("store")
    raw = gzip.compress(_bytes(_tfl_places()))
    captured = _patch_urlopen(monkeypatch, {"api.tfl.gov.uk/BikePoint/": (200, {}, raw)})
    services = _services(tmp_path, request_timeout_seconds=11)
    result = store_mod.BikeShareStore(services).stations("london")
    assert result["count"] == 3

    call = captured[0]
    assert call["url"] == TFL_LIST_URL
    assert call["url"].startswith("https://")
    assert call["method"] == "GET"
    assert call["timeout"] == 11.0
    assert call["headers"]["user-agent"] == USER_AGENT
    assert call["headers"]["accept"] == "application/json"


def test_urlopen_http_error_and_network_error_paths(tmp_path, monkeypatch):
    store_mod = submodule("store")
    _patch_urlopen(monkeypatch, {"gbfs.citibikenyc.com": (503, {}, {"error": "down"})})
    store = store_mod.BikeShareStore(_services(tmp_path))
    with pytest.raises(store_mod.BikeShareError) as excinfo:
        store.stations("nyc")
    assert excinfo.value.reason == "http" and excinfo.value.status == 503

    monkeypatch.undo()
    _patch_urlopen(monkeypatch, {"gbfs.citibikenyc.com": urllib.error.URLError("offline")})
    store = store_mod.BikeShareStore(_services(tmp_path))
    with pytest.raises(store_mod.BikeShareError) as excinfo:
        store.stations("nyc")
    assert excinfo.value.reason == "network"


def test_status_setting_timeout_is_clamped(tmp_path):
    store_mod = submodule("store")
    store = store_mod.BikeShareStore(_services(tmp_path, request_timeout_seconds=9999))
    assert store.status()["timeout_seconds"] == 120.0
    store = store_mod.BikeShareStore(_services(tmp_path, request_timeout_seconds="bad"))
    assert store.status()["timeout_seconds"] == 15.0


def test_haversine_distance():
    store_mod = submodule("store")
    assert store_mod.haversine_m(40.7128, -74.006, 40.7128, -74.006) == 0.0
    # New York City to Toronto is roughly 550 km.
    distance = store_mod.haversine_m(40.7128, -74.006, 43.6532, -79.3832)
    assert 500_000 < distance < 600_000
    # One degree of latitude is roughly 111 km.
    lat_degree = store_mod.haversine_m(0.0, 0.0, 1.0, 0.0)
    assert math.isclose(lat_degree, 111_195, rel_tol=0.01)


# -- tool handlers --------------------------------------------------------------


def test_tool_handlers_return_toolerror_never_raise(tmp_path):
    tools_mod = submodule("tools")
    services = _services(tmp_path)

    status = tools_mod.status(services)
    assert status["ok"] is True

    cities = tools_mod.cities(services)
    assert cities["count"] == 6

    bad_city = tools_mod.stations(services, tools_mod.BikeshareStationsParams(city="nowhere"))
    assert isinstance(bad_city, ToolError)
    assert bad_city.details["reason"] == "unknown_city"
    assert "nyc" in bad_city.message

    bad_coords = tools_mod.stations(
        services, tools_mod.BikeshareStationsParams(city="nyc", lat=40.0)
    )
    assert isinstance(bad_coords, ToolError)
    assert bad_coords.details["reason"] == "invalid_coordinates"

    bad_station = tools_mod.station(
        services, tools_mod.BikeshareStationParams(city="nowhere", station_id="x")
    )
    assert isinstance(bad_station, ToolError)
    assert bad_station.details["reason"] == "unknown_city"


def test_tool_handlers_network_path_returns_toolerror(tmp_path, monkeypatch):
    tools_mod = submodule("tools")
    _patch_urlopen(monkeypatch, _nyc_routes())
    services = _services(tmp_path)

    result = tools_mod.stations(
        services, tools_mod.BikeshareStationsParams(city="nyc", query="sherman")
    )
    assert isinstance(result, dict) and result["count"] == 1

    detail = tools_mod.station(
        services,
        tools_mod.BikeshareStationParams(city="nyc", station_id="s3"),
    )
    assert isinstance(detail, dict)
    assert detail["station"]["name"] == "Central Park South"

    not_found = tools_mod.station(
        services,
        tools_mod.BikeshareStationParams(city="nyc", station_id="missing"),
    )
    assert isinstance(not_found, ToolError)
    assert not_found.details["reason"] == "not_found"


def test_tool_schemas_are_strict(tmp_path):
    host = _host(tmp_path)
    with host:
        with pytest.raises(ArgumentError):
            host.call_tool("bikeshare_stations", {"city": "nyc", "bogus": 1})
        with pytest.raises(ArgumentError):
            host.call_tool("bikeshare_stations", {})
        with pytest.raises(ArgumentError):
            host.call_tool("bikeshare_station", {"city": "nyc"})
        with pytest.raises(ArgumentError):
            host.call_tool("bikeshare_stations", {"city": "nyc", "limit": "ten"})

        status = host.call_tool("bikeshare_status", {})
        assert status["ok"] is True
        cities = host.call_tool("bikeshare_cities", {})
        assert cities["count"] == 6


# -- CLI ------------------------------------------------------------------------


def test_cli_status_cities_stations_station_and_failures(tmp_path, monkeypatch):
    _patch_urlopen(monkeypatch, {**_nyc_routes(), **_tfl_routes()})
    host = _host(tmp_path)
    with host:
        root = host.run_command("bikeshare")
        assert root.status == 0
        assert "eva bikeshare stations --city CITY" in root.text
        assert "BikePoints_1" in root.text

        status_text = host.run_command("bikeshare status")
        assert status_text.status == 0
        assert "Bike Share Desk 0.1.0" in status_text.text
        assert "minute by minute" in status_text.text.lower()
        assert "New York City (Citi Bike)" in status_text.text

        status_json = host.run_command("bikeshare status", ["--json"])
        assert status_json.status == 0
        payload = json.loads(status_json.text)
        assert payload["plugin"] == "bikeshare-desk"
        assert len(payload["cities"]) == 6

        cities_text = host.run_command("bikeshare cities")
        assert cities_text.status == 0
        assert "nyc" in cities_text.text and "Transport for London" in cities_text.text

        cities_json = host.run_command("bikeshare cities", ["--json"])
        assert cities_json.status == 0
        assert json.loads(cities_json.text)["count"] == 6

        stations_json = host.run_command(
            "bikeshare stations", ["--city", "nyc", "--limit", "2", "--json"]
        )
        assert stations_json.status == 0
        stations = json.loads(stations_json.text)
        assert stations["count"] == 2 and stations["matched"] == 3

        stations_text = host.run_command(
            "bikeshare stations",
            ["--city", "nyc", "--query", "sherman", "--lat", "40.86", "--lon", "-73.93"],
        )
        assert stations_text.status == 0
        assert "Sherman Ave & Thayer St" in stations_text.text
        assert "e-bikes 1" in stations_text.text
        assert " m" in stations_text.text

        london_text = host.run_command("bikeshare stations", ["--city", "london", "--limit", "2"])
        assert london_text.status == 0
        assert "Bayswater Road, Hyde Park" in london_text.text

        station_json = host.run_command(
            "bikeshare station", ["--city", "nyc", "--station-id", "s3", "--json"]
        )
        assert station_json.status == 0
        detail = json.loads(station_json.text)
        assert detail["station"]["name"] == "Central Park South"

        station_text = host.run_command(
            "bikeshare station", ["--city", "london", "--station-id", "BikePoints_1"]
        )
        assert station_text.status == 0
        assert "Transport for London" in station_text.text
        assert "bikes 5" in station_text.text

        bad_city = host.run_command("bikeshare stations", ["--city", "atlantis"])
        assert bad_city.status == 1
        assert bad_city.text.startswith("✗")
        assert "Unknown city" in bad_city.text

        bad_radius = host.run_command(
            "bikeshare stations",
            ["--city", "nyc", "--lat", "40.7", "--lon", "-73.9", "--radius-m", "0"],
        )
        assert bad_radius.status == 1 and bad_radius.text.startswith("✗")
        assert "radius_m" in bad_radius.text

        bad_station = host.run_command(
            "bikeshare station", ["--city", "nyc", "--station-id", "nope"]
        )
        assert bad_station.status == 1 and bad_station.text.startswith("✗")
        assert "was not found" in bad_station.text

        missing_city = host.run_command("bikeshare stations", [])
        assert missing_city.status == 1 and missing_city.text.startswith("✗")
        assert "city is required" in missing_city.text
