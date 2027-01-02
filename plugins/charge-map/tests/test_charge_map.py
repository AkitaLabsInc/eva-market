"""Charge Map: OpenChargeMap v3 auth, normalization, errors, CLI (offline)."""
from __future__ import annotations

import copy
import io
import json
import urllib.error
import urllib.parse

import pytest
from hermes_sdk import CliContext, ToolError
from hermes_sdk.testing import FakeServices

from charge_map_test_support import ROOT, load_package, submodule

NOW = 1_800_000_000
SECRET = "ocm-secret-key-value"
ENV_SECRET = "ocm-env-secret-value"

COMPACT_PAYLOAD = [
    {
        "ID": 1001,
        "DataProviderID": 1,
        "OperatorID": 77,
        "UsageTypeID": 1,
        "UsageCost": "See operator app",
        "AddressInfo": {
            "ID": 5001,
            "Title": "Example Charging Hub",
            "AddressLine1": "1 Test Road",
            "Town": "Exampletown",
            "StateOrProvince": "ON",
            "Postcode": "K0A 0A0",
            "CountryID": 39,
            "Latitude": 45.01,
            "Longitude": -75.01,
            "Distance": 1.25,
            "DistanceUnit": 2,
        },
        "Connections": [
            {
                "ConnectionTypeID": 25,
                "StatusTypeID": 50,
                "PowerKW": 7.4,
                "Voltage": 230,
                "Amps": 32,
                "Quantity": 2,
            },
            {
                "ConnectionTypeID": 33,
                "StatusTypeID": 50,
                "PowerKW": 150,
                "Voltage": 400,
                "Amps": 375,
                "Quantity": 1,
            },
        ],
        "NumberOfPoints": 3,
        "StatusTypeID": 50,
        "DateLastStatusUpdate": "2026-12-30T10:00:00Z",
        "DateLastVerified": "2026-12-28T09:00:00Z",
        "DateLastConfirmed": "2026-12-20T08:00:00Z",
    },
    {
        "ID": 1002,
        "DataProviderID": 2,
        "OperatorID": 78,
        "UsageCost": "Free",
        "AddressInfo": {
            "ID": 5002,
            "Title": "Sample Depot Charger",
            "AddressLine1": "2 Sample Lane",
            "Town": "Exampletown",
            "StateOrProvince": "ON",
            "Latitude": 45.02,
            "Longitude": -75.02,
            "Distance": 2.0,
            "DistanceUnit": 1,
        },
        "Connections": [
            {
                "ConnectionTypeID": 2,
                "PowerKW": "50",
                "Voltage": "400",
                "Amps": "125",
            }
        ],
        "StatusTypeID": 0,
        "DateLastConfirmed": "2026-11-15T12:00:00Z",
    },
]

DETAIL_PAYLOAD = [
    {
        "ID": 1001,
        "DataProvider": {
            "ID": 1,
            "Title": "Open Charge Map Contributors",
            "License": "CC BY 4.0",
        },
        "OperatorInfo": {"ID": 77, "Title": "Sample Network"},
        "UsageType": {"ID": 1, "Title": "Public"},
        "UsageCost": "See operator app",
        "AddressInfo": {
            "ID": 5001,
            "Title": "Example Charging Hub",
            "AddressLine1": "1 Test Road",
            "AddressLine2": "Unit 5",
            "Town": "Exampletown",
            "StateOrProvince": "ON",
            "Postcode": "K0A 0A0",
            "Country": {"ISOCode": "CA", "description": "Canada"},
            "Latitude": 45.01,
            "Longitude": -75.01,
            "ContactEmail": "not-used@example.invalid",
            "ContactTelephone1": "555-0100",
        },
        "Connections": [
            {
                "ID": 9001,
                "ConnectionTypeID": 25,
                "ConnectionType": {
                    "ID": 25,
                    "FormalName": "IEC 62196-2 Type 2",
                    "description": "Type 2 (Socket Only)",
                    "Title": "Type 2 (Socket Only)",
                },
                "PowerKW": 7.4,
                "Voltage": 230,
                "Amps": 32,
                "Quantity": 2,
                "StatusType": {"ID": 50, "Title": "Operational"},
            },
            {
                "ID": 9002,
                "ConnectionTypeID": 33,
                "ConnectionType": {
                    "ID": 33,
                    "FormalName": "IEC 62196-3 Configuration BB",
                    "description": "CCS (Type 2)",
                },
                "PowerKW": 150,
                "Voltage": 400,
                "Amps": 375,
                "Quantity": 1,
            },
        ],
        "NumberOfPoints": 3,
        "StatusType": {"ID": 50, "IsOperational": True, "Title": "Operational"},
        "DateLastStatusUpdate": "2026-12-30T10:00:00Z",
        "DateLastVerified": "2026-12-28T09:00:00Z",
    }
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
                return copy.deepcopy(value)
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
    assert names == ["charge_detail", "charge_nearby", "charge_status"]
    assert module.TOOLSET == "charge-map"

    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: charge-map" in text
    assert "manifest_version: 2" in text
    assert "version: 0.1.0" in text
    assert "author: Akita Labs" in text
    assert "license: MIT" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert "provides_hooks: []" in text and "provides_middleware: []" in text
    for key in ("openchargemap_api_key", "request_timeout_seconds", "max_results"):
        assert f"  {key}:" in text

    cli_names = sorted(
        item.name
        for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == ["charge", "charge detail", "charge nearby", "charge status"]
    for filename in ("README.md", "LICENSE", "store.py", "tools.py", "cli.py"):
        assert (ROOT / filename).is_file()


def test_status_key_sources_and_no_secret_leak(tmp_path, monkeypatch):
    store_mod = submodule("store")
    monkeypatch.delenv("OPENCHARGEMAP_API_KEY", raising=False)

    plain = store_mod.ChargeStore(_services(tmp_path)).status()
    assert plain["ok"] is True
    assert plain["endpoint"] == "https://api.openchargemap.io/v3/poi/"
    assert plain["key_configured"] is False
    assert plain["key_source"] == "none"
    assert plain["requires_key"] is True
    assert plain["key_setting"] == "openchargemap_api_key"
    assert plain["key_env_var"] == "OPENCHARGEMAP_API_KEY"
    assert plain["settings"] == {"request_timeout_seconds": 15, "max_results": 25}
    assert plain["limits"]["radius_km_max"] == 100.0
    assert plain["limits"]["nearby_limit_max"] == 25
    assert plain["limits"]["max_results_max"] == 50
    notes = " ".join(plain["notes"])
    assert "HTTP 403" in notes and "CC BY 4.0" in notes and "chargepointid" in notes

    from_settings = store_mod.ChargeStore(
        _services(tmp_path, openchargemap_api_key=SECRET)
    ).status()
    assert from_settings["key_configured"] is True
    assert from_settings["key_source"] == "settings"
    assert SECRET not in json.dumps(from_settings)

    monkeypatch.setenv("OPENCHARGEMAP_API_KEY", ENV_SECRET)
    from_env = store_mod.ChargeStore(_services(tmp_path)).status()
    assert from_env["key_configured"] is True
    assert from_env["key_source"] == "env"
    assert ENV_SECRET not in json.dumps(from_env)

    both = store_mod.ChargeStore(
        _services(tmp_path, openchargemap_api_key=SECRET)
    ).status()
    assert both["key_source"] == "settings"
    assert SECRET not in json.dumps(both) and ENV_SECRET not in json.dumps(both)


def test_missing_key_and_missing_coords_return_toolerror(tmp_path, monkeypatch):
    tools_mod = submodule("tools")
    monkeypatch.delenv("OPENCHARGEMAP_API_KEY", raising=False)
    services = _services(tmp_path)

    nearby = tools_mod.nearby(
        services, tools_mod.NearbyParams(latitude=45.0, longitude=-75.0)
    )
    assert isinstance(nearby, ToolError)
    assert nearby.details["reason"] == "missing_key"
    assert "openchargemap_api_key" in nearby.message
    assert "OPENCHARGEMAP_API_KEY" in nearby.message

    detail = tools_mod.detail(services, tools_mod.DetailParams(id=1001))
    assert isinstance(detail, ToolError)
    assert detail.details["reason"] == "missing_key"

    missing_coords = tools_mod.nearby(services, tools_mod.NearbyParams())
    assert isinstance(missing_coords, ToolError)
    assert missing_coords.details["reason"] == "invalid_arguments"
    assert "latitude is required" in missing_coords.message

    only_lat = tools_mod.nearby(
        services, tools_mod.NearbyParams(latitude=45.0)
    )
    assert isinstance(only_lat, ToolError)
    assert only_lat.details["reason"] == "invalid_arguments"
    assert "longitude is required" in only_lat.message

    status = tools_mod.status(services)
    assert isinstance(status, dict) and status["ok"] is True


def test_nearby_params_and_normalization(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"api.openchargemap.io/v3/poi/": COMPACT_PAYLOAD})
    services = _services(tmp_path, openchargemap_api_key=SECRET)
    store = store_mod.ChargeStore(services, fetcher=fetch, clock=lambda: NOW)
    result = store.nearby(latitude=45.0, longitude=-75.0)

    assert result["ok"] is True
    assert result["source"] == "openchargemap" and result["api_version"] == "v3"
    assert result["count"] == 2 and result["returned_by_api"] == 2
    assert result["filtered_out"] == 0
    assert result["query"] == {
        "latitude": 45.0,
        "longitude": -75.0,
        "radius_km": 25.0,
        "connector": None,
        "limit": 25,
    }
    assert result["fetched_at"] == store_mod.iso_utc(NOW)
    assert "CC BY 4.0" in result["attribution"]

    first, second = result["stations"]
    assert first["id"] == 1001
    assert first["name"] == "Example Charging Hub"
    assert first["operator"] is None and first["operator_id"] == 77
    assert first["address"] == "1 Test Road, Exampletown, ON, K0A 0A0"
    assert first["lat"] == 45.01 and first["lon"] == -75.01
    assert first["distance_km"] == 1.25
    assert first["usage_cost"] == "See operator app"
    assert first["status"] == "Operational" and first["status_id"] == 50
    assert first["last_verified"] == "2026-12-28T09:00:00Z"
    assert first["last_status_update"] == "2026-12-30T10:00:00Z"
    assert first["number_of_points"] == 3
    assert first["data_provider_id"] == 1 and first["data_provider"] is None
    assert first["source_url"] == "https://openchargemap.org/site/poi/details/1001"
    assert first["connections"] == [
        {
            "type": "OCM connection type 25",
            "type_id": 25,
            "power_kw": 7.4,
            "voltage": 230,
            "amps": 32,
            "quantity": 2,
        },
        {
            "type": "OCM connection type 33",
            "type_id": 33,
            "power_kw": 150,
            "voltage": 400,
            "amps": 375,
            "quantity": 1,
        },
    ]

    assert second["id"] == 1002
    assert second["distance_km"] == 3.22
    assert second["status"] == "Unknown" and second["status_id"] == 0
    assert second["last_verified"] == "2026-11-15T12:00:00Z"
    assert second["connections"][0]["power_kw"] == 50
    assert second["connections"][0]["voltage"] == 400
    assert second["connections"][0]["amps"] == 125

    assert SECRET not in json.dumps(result)
    url, headers = calls[0]
    parsed = urllib.parse.urlsplit(url)
    assert parsed.scheme == "https" and parsed.netloc == "api.openchargemap.io"
    assert parsed.path == "/v3/poi/"
    query = urllib.parse.parse_qs(parsed.query)
    assert query["output"] == ["json"]
    assert query["latitude"] == ["45.0"] and query["longitude"] == ["-75.0"]
    assert query["distance"] == ["25.0"] and query["distanceunit"] == ["km"]
    assert query["maxresults"] == ["25"]
    assert query["compact"] == ["true"] and query["verbose"] == ["false"]
    assert query["client"] == ["eva-charge-map"]
    assert query["key"] == [SECRET]
    assert "connectiontypeid" not in query
    assert headers["User-Agent"].startswith("EvaChargeMap/0.1")
    assert headers["Accept"] == "application/json"


def test_nearby_validation_and_limits(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"api.openchargemap.io/v3/poi/": []})
    services = _services(tmp_path, openchargemap_api_key=SECRET)
    store = store_mod.ChargeStore(services, fetcher=fetch)

    for kwargs in (
        {"latitude": None, "longitude": -75.0},
        {"latitude": 45.0, "longitude": None},
        {"latitude": "", "longitude": -75.0},
        {"latitude": "  ", "longitude": -75.0},
        {"latitude": 90.001, "longitude": -75.0},
        {"latitude": -90.001, "longitude": -75.0},
        {"latitude": 45.0, "longitude": 180.001},
        {"latitude": 45.0, "longitude": -180.001},
        {"latitude": "abc", "longitude": -75.0},
        {"latitude": True, "longitude": -75.0},
    ):
        with pytest.raises(store_mod.ChargeError) as info:
            store.nearby(**kwargs)
        assert info.value.reason == "invalid_arguments"
    assert calls == []

    for radius in (0, -1, 100.1, "abc", float("nan")):
        with pytest.raises(store_mod.ChargeError) as info:
            store.nearby(latitude=45.0, longitude=-75.0, radius_km=radius)
        assert info.value.reason == "invalid_arguments"

    for limit in (0, 26, -1, 1.5, "abc", True):
        with pytest.raises(store_mod.ChargeError) as info:
            store.nearby(latitude=45.0, longitude=-75.0, limit=limit)
        assert info.value.reason == "invalid_arguments"
    assert calls == []

    assert store.nearby(latitude=90, longitude=180, radius_km=100)["ok"] is True
    assert urllib.parse.parse_qs(urllib.parse.urlsplit(calls[-1][0]).query)["maxresults"] == ["25"]
    assert store.nearby(
        latitude=45.0, longitude=-75.0, radius_km=0.1, limit=10
    )["query"]["limit"] == 10
    assert urllib.parse.parse_qs(urllib.parse.urlsplit(calls[-1][0]).query)["maxresults"] == ["10"]
    assert urllib.parse.parse_qs(urllib.parse.urlsplit(calls[-1][0]).query)["distance"] == ["0.1"]

    capped = store_mod.ChargeStore(
        _services(tmp_path, openchargemap_api_key=SECRET, max_results=10),
        fetcher=fetch,
    )
    assert capped.nearby(latitude=45.0, longitude=-75.0)["query"]["limit"] == 10
    assert urllib.parse.parse_qs(urllib.parse.urlsplit(calls[-1][0]).query)["maxresults"] == ["10"]
    assert capped.nearby(latitude=45.0, longitude=-75.0, limit=25)["query"]["limit"] == 10

    wide = store_mod.ChargeStore(
        _services(tmp_path, openchargemap_api_key=SECRET, max_results=50),
        fetcher=fetch,
    )
    assert wide.status()["settings"]["max_results"] == 50
    assert wide.nearby(latitude=45.0, longitude=-75.0, limit=25)["query"]["limit"] == 25

    clamped = store_mod.ChargeStore(
        _services(
            tmp_path,
            openchargemap_api_key=SECRET,
            max_results=999,
            request_timeout_seconds=0,
        ),
        fetcher=fetch,
    )
    status = clamped.status()
    assert status["settings"] == {"request_timeout_seconds": 1, "max_results": 50}
    assert clamped.nearby(latitude=45.0, longitude=-75.0)["query"]["limit"] == 25


def test_nearby_connector_codes_are_sent_server_side(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"api.openchargemap.io/v3/poi/": []})
    services = _services(tmp_path, openchargemap_api_key=SECRET)
    store = store_mod.ChargeStore(services, fetcher=fetch)

    result = store.nearby(latitude=45.0, longitude=-75.0, connector="25, 33,25")
    assert result["query"]["connector"] == "25,33"
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(calls[-1][0]).query)
    assert query["connectiontypeid"] == ["25,33"]
    assert query["compact"] == ["true"] and query["verbose"] == ["false"]

    store.nearby(latitude=45.0, longitude=-75.0, connector=25)
    assert urllib.parse.parse_qs(urllib.parse.urlsplit(calls[-1][0]).query)[
        "connectiontypeid"
    ] == ["25"]

    store.nearby(latitude=45.0, longitude=-75.0, connector="   ")
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(calls[-1][0]).query)
    assert "connectiontypeid" not in query

    for bad in ("0", "25,0", "1,2,3,4,5,6,7,8,9,10,11", "x" * 65, "25\x00"):
        with pytest.raises(store_mod.ChargeError) as info:
            store.nearby(latitude=45.0, longitude=-75.0, connector=bad)
        assert info.value.reason == "invalid_arguments"
    assert len(calls) == 3


def test_nearby_connector_name_filter_expands_records(tmp_path):
    store_mod = submodule("store")
    verbose_payload = [
        {
            "ID": 2001,
            "AddressInfo": {
                "Title": "Type Two Site",
                "Latitude": 45.01,
                "Longitude": -75.01,
            },
            "Connections": [
                {
                    "ConnectionTypeID": 25,
                    "ConnectionType": {
                        "ID": 25,
                        "FormalName": "IEC 62196-2 Type 2",
                        "Title": "Type 2 (Socket Only)",
                    },
                    "PowerKW": 22,
                }
            ],
        },
        {
            "ID": 2002,
            "AddressInfo": {
                "Title": "Fast Site",
                "Latitude": 45.02,
                "Longitude": -75.02,
            },
            "Connections": [
                {
                    "ConnectionTypeID": 2,
                    "ConnectionType": {
                        "ID": 2,
                        "FormalName": "CHAdeMO",
                        "description": "CHAdeMO",
                    },
                    "PowerKW": 50,
                }
            ],
        },
        {
            "ID": 2003,
            "AddressInfo": {
                "Title": "Combo Site",
                "Latitude": 45.03,
                "Longitude": -75.03,
            },
            "Connections": [
                {
                    "ConnectionTypeID": 33,
                    "ConnectionType": {
                        "ID": 33,
                        "FormalName": "IEC 62196-3 Configuration BB",
                        "Title": "Combo 2 inlet",
                        "description": "CCS (Combo 2)",
                    },
                    "PowerKW": 150,
                }
            ],
        },
        {
            "ID": 2004,
            "AddressInfo": {
                "Title": "Second Type Two Site",
                "Latitude": 45.04,
                "Longitude": -75.04,
            },
            "Connections": [
                {
                    "ConnectionTypeID": 25,
                    "ConnectionType": {
                        "ID": 25,
                        "FormalName": "IEC 62196-2 Type 2",
                        "Title": "Type 2 (Socket Only)",
                    },
                    "PowerKW": 11,
                }
            ],
        },
    ]
    fetch, calls = _fetcher({"api.openchargemap.io/v3/poi/": verbose_payload})
    services = _services(tmp_path, openchargemap_api_key=SECRET)
    store = store_mod.ChargeStore(services, fetcher=fetch)

    by_name = store.nearby(latitude=45.0, longitude=-75.0, connector="TYPE 2")
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(calls[-1][0]).query)
    assert query["compact"] == ["false"] and query["verbose"] == ["true"]
    assert "connectiontypeid" not in query
    assert [s["id"] for s in by_name["stations"]] == [2001, 2004]
    assert by_name["query"]["connector"] == "type 2"
    assert by_name["stations"][0]["connections"][0]["type"] == "Type 2 (Socket Only)"
    assert by_name["filtered_out"] == 2

    by_description = store.nearby(latitude=45.0, longitude=-75.0, connector="ccs")
    assert [s["id"] for s in by_description["stations"]] == [2003]
    assert by_description["stations"][0]["connections"][0]["type"] == "Combo 2 inlet"

    by_chademo = store.nearby(latitude=45.0, longitude=-75.0, connector="chademo")
    assert [s["id"] for s in by_chademo["stations"]] == [2002]

    limited = store.nearby(latitude=45.0, longitude=-75.0, connector="type 2", limit=1)
    assert [s["id"] for s in limited["stations"]] == [2001]
    assert limited["query"]["limit"] == 1
    assert urllib.parse.parse_qs(urllib.parse.urlsplit(calls[-1][0]).query)["maxresults"] == ["1"]


def test_nearby_empty_bad_and_skipped_payloads(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path, openchargemap_api_key=SECRET)

    empty_store = store_mod.ChargeStore(
        services, fetcher=lambda url, headers: [], clock=lambda: NOW
    )
    empty = empty_store.nearby(latitude=45.0, longitude=-75.0)
    assert empty["ok"] is True and empty["count"] == 0 and empty["stations"] == []
    assert "crowd-sourced" in empty["note"]

    for bad in ({}, {"stations": []}, "nope", None, 3):
        store = store_mod.ChargeStore(services, fetcher=lambda url, headers, b=bad: b)
        with pytest.raises(store_mod.ChargeError) as info:
            store.nearby(latitude=45.0, longitude=-75.0)
        assert info.value.reason == "bad_upstream_response"

    mixed = [
        None,
        "junk",
        {"ID": 5, "AddressInfo": {"Title": "No coords"}},
        {"ID": 6, "AddressInfo": {"Title": "Bad coords", "Latitude": 99, "Longitude": -75}},
        {
            "ID": 7,
            "AddressInfo": {"Title": "Minimal Site", "Latitude": 45.0, "Longitude": -75.0},
            "Connections": [None, {"ConnectionTypeID": None}],
        },
        {
            "ID": 8,
            "AddressInfo": {"Latitude": 45.0, "Longitude": -75.0},
        },
        {
            "ID": 9,
            "AddressInfo": {
                "description": "Description Name",
                "Latitude": 45.0,
                "Longitude": -75.0,
            },
        },
    ]
    store = store_mod.ChargeStore(
        services, fetcher=lambda url, headers: copy.deepcopy(mixed)
    )
    result = store.nearby(latitude=45.0, longitude=-75.0)
    assert result["count"] == 3 and result["returned_by_api"] == 7
    assert result["filtered_out"] == 4
    by_id = {s["id"]: s for s in result["stations"]}
    assert set(by_id) == {7, 8, 9}
    assert by_id[7]["connections"] == [
        {
            "type": "unknown connector",
            "type_id": None,
            "power_kw": None,
            "voltage": None,
            "amps": None,
            "quantity": None,
        }
    ]
    assert by_id[8]["name"] == "OCM station 8"
    assert by_id[9]["name"] == "Description Name"


def test_detail_endpoint_and_normalization(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"api.openchargemap.io/v3/poi/": DETAIL_PAYLOAD})
    services = _services(tmp_path, openchargemap_api_key=SECRET)
    store = store_mod.ChargeStore(services, fetcher=fetch, clock=lambda: NOW)

    result = store.detail(1001)
    assert result["ok"] is True
    assert result["source"] == "openchargemap" and result["api_version"] == "v3"
    assert result["fetched_at"] == store_mod.iso_utc(NOW)
    assert "CC BY 4.0" in result["attribution"]
    station = result["station"]
    assert station["id"] == 1001
    assert station["name"] == "Example Charging Hub"
    assert station["operator"] == "Sample Network" and station["operator_id"] == 77
    assert station["address"] == "1 Test Road, Unit 5, Exampletown, ON, K0A 0A0, Canada"
    assert station["lat"] == 45.01 and station["lon"] == -75.01
    assert station["distance_km"] is None
    assert station["usage_cost"] == "See operator app"
    assert station["status"] == "Operational" and station["status_id"] == 50
    assert station["last_verified"] == "2026-12-28T09:00:00Z"
    assert station["last_status_update"] == "2026-12-30T10:00:00Z"
    assert station["number_of_points"] == 3
    assert station["data_provider"] == "Open Charge Map Contributors"
    assert station["data_provider_id"] == 1
    assert station["data_provider_license"] == "CC BY 4.0"
    assert station["source_url"] == "https://openchargemap.org/site/poi/details/1001"
    assert station["connections"] == [
        {
            "type": "Type 2 (Socket Only)",
            "type_id": 25,
            "power_kw": 7.4,
            "voltage": 230,
            "amps": 32,
            "quantity": 2,
        },
        {
            "type": "CCS (Type 2)",
            "type_id": 33,
            "power_kw": 150,
            "voltage": 400,
            "amps": 375,
            "quantity": 1,
        },
    ]
    serialized = json.dumps(result)
    assert SECRET not in serialized
    assert "not-used@example.invalid" not in serialized
    assert "555-0100" not in serialized

    url, headers = calls[0]
    parsed = urllib.parse.urlsplit(url)
    assert parsed.scheme == "https" and parsed.netloc == "api.openchargemap.io"
    assert parsed.path == "/v3/poi/"
    query = urllib.parse.parse_qs(parsed.query)
    assert query["output"] == ["json"]
    assert query["chargepointid"] == ["1001"]
    assert query["compact"] == ["false"] and query["verbose"] == ["true"]
    assert query["client"] == ["eva-charge-map"]
    assert query["key"] == [SECRET]
    assert "latitude" not in query
    assert headers["User-Agent"].startswith("EvaChargeMap/0.1")

    assert store.detail("1001")["station"]["id"] == 1001


def test_detail_ids_errors_and_fallbacks(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path, openchargemap_api_key=SECRET)
    calls = []

    def fetch(url, headers):
        calls.append(url)
        return copy.deepcopy(DETAIL_PAYLOAD)

    store = store_mod.ChargeStore(services, fetcher=fetch)
    for bad in (0, -1, "abc", "", None, True, 1.5, "12a", "1" * 13):
        with pytest.raises(store_mod.ChargeError) as info:
            store.detail(bad)
        assert info.value.reason == "invalid_arguments"
    assert calls == []

    empty_store = store_mod.ChargeStore(services, fetcher=lambda url, headers: [])
    with pytest.raises(store_mod.ChargeError) as info:
        empty_store.detail(1001)
    assert info.value.reason == "not_found"
    assert "1001" in str(info.value)

    for bad in ({}, "nope", None, [None], [{"AddressInfo": {}}], [{"ID": 55, "AddressInfo": {"Latitude": 45.0, "Longitude": -75.0}}]):
        bad_store = store_mod.ChargeStore(
            services, fetcher=lambda url, headers, b=bad: copy.deepcopy(b)
        )
        with pytest.raises(store_mod.ChargeError) as info:
            bad_store.detail(1001)
        assert info.value.reason == "bad_upstream_response"

    fallback_payload = [
        {
            "ID": 2000,
            "AddressInfo": {
                "description": "Fallback Description Site",
                "Latitude": 45.0,
                "Longitude": -75.0,
            },
            "Connections": [{"ConnectionTypeID": 25, "PowerKW": 11}],
            "StatusTypeID": 50,
            "DateLastConfirmed": "2026-10-01T00:00:00Z",
        },
        {
            "ID": 2001,
            "AddressInfo": {"Title": "Unknown Status Site", "Latitude": 45.0, "Longitude": -75.0},
            "StatusTypeID": 0,
        },
        {
            "ID": 2002,
            "AddressInfo": {"Title": "Other Status Site", "Latitude": 45.0, "Longitude": -75.0},
            "StatusTypeID": 30,
        },
    ]
    for item in fallback_payload:
        fallback_store = store_mod.ChargeStore(
            services, fetcher=lambda url, headers, i=item: [copy.deepcopy(i)]
        )
        station = fallback_store.detail(item["ID"])["station"]
        if item["ID"] == 2000:
            assert station["name"] == "Fallback Description Site"
            assert station["operator"] is None and station["operator_id"] is None
            assert station["status"] == "Operational" and station["status_id"] == 50
            assert station["last_verified"] == "2026-10-01T00:00:00Z"
            assert station["connections"][0]["type"] == "OCM connection type 25"
            assert station["connections"][0]["power_kw"] == 11
        elif item["ID"] == 2001:
            assert station["status"] == "Unknown" and station["status_id"] == 0
        else:
            assert station["status"] is None and station["status_id"] == 30


def test_default_urllib_path_offline(tmp_path, monkeypatch):
    store_mod = submodule("store")
    captured = []

    def fake_urlopen(request, timeout=None):
        captured.append(
            {
                "url": request.full_url,
                "headers": {k.lower(): v for k, v in request.header_items()},
                "timeout": timeout,
            }
        )
        if "chargepointid=" in request.full_url:
            return _FakeResponse(DETAIL_PAYLOAD)
        if "bad-json" in request.full_url:
            return _FakeResponse(b"not json")
        if "too-big" in request.full_url:
            return _FakeResponse(b"x" * 500)
        return _FakeResponse(COMPACT_PAYLOAD)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    services = _services(
        tmp_path, openchargemap_api_key=SECRET, request_timeout_seconds=11
    )
    store = store_mod.ChargeStore(services, clock=lambda: NOW)
    nearby = store.nearby(latitude=45.0, longitude=-75.0, radius_km=10.0, limit=2)
    assert nearby["count"] == 2
    first = captured[0]
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(first["url"]).query)
    assert query["key"] == [SECRET]
    assert query["distance"] == ["10.0"] and query["maxresults"] == ["2"]
    assert first["headers"]["user-agent"].startswith("EvaChargeMap/0.1")
    assert first["headers"]["accept"] == "application/json"
    assert first["timeout"] == 11.0

    detail = store.detail(1001)
    assert detail["station"]["operator"] == "Sample Network"
    assert urllib.parse.parse_qs(urllib.parse.urlsplit(captured[1]["url"]).query)[
        "chargepointid"
    ] == ["1001"]

    monkeypatch.setattr(store_mod, "MAX_BODY_BYTES", 10)
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(b"x" * 500),
    )
    with pytest.raises(store_mod.ChargeError) as info:
        store.nearby(latitude=45.0, longitude=-75.0)
    assert info.value.reason == "too_large"
    assert SECRET not in str(info.value)

    def bad_json(request, timeout=None):
        return _FakeResponse(b"not json")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", bad_json)
    with pytest.raises(store_mod.ChargeError) as info:
        store.nearby(latitude=45.0, longitude=-75.0)
    assert info.value.reason == "bad_upstream_response"
    assert SECRET not in str(info.value)


def test_upstream_errors_redact_key_and_url(tmp_path, monkeypatch):
    store_mod = submodule("store")
    services = _services(tmp_path, openchargemap_api_key=SECRET)
    store = store_mod.ChargeStore(services)

    for code, expected in (
        (401, "HTTP 401"),
        (403, "HTTP 403"),
        (404, "HTTP 404"),
        (429, "HTTP 429"),
        (500, "HTTP 500"),
    ):
        def fake_urlopen(request, timeout=None, c=code):
            raise urllib.error.HTTPError(
                request.full_url,
                c,
                "Error",
                {},
                io.BytesIO(b'{"error":"upstream detail"}'),
            )

        monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
        with pytest.raises(store_mod.ChargeError) as info:
            store.nearby(latitude=45.0, longitude=-75.0)
        message = str(info.value)
        assert info.value.reason == "http"
        assert expected in message
        assert SECRET not in message
        assert "api.openchargemap.io" not in message
        assert "key=" not in message
        assert "upstream detail" not in message
        if code == 403:
            assert "API key" in message
        if code == 429:
            assert "rate limited" in message

    def fake_timeout(request, timeout=None):
        raise urllib.error.URLError("timed out")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_timeout)
    with pytest.raises(store_mod.ChargeError) as info:
        store.detail(1001)
    assert info.value.reason == "network"
    assert SECRET not in str(info.value)
    assert "api.openchargemap.io" not in str(info.value)

    def fake_oserror(request, timeout=None):
        raise TimeoutError("slow")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_oserror)
    with pytest.raises(store_mod.ChargeError) as info:
        store.detail(1001)
    assert info.value.reason == "network"
    assert "TimeoutError" in str(info.value)

    def leaky_fetcher(url, headers):
        raise RuntimeError(f"boom {url}")

    leaky = store_mod.ChargeStore(services, fetcher=leaky_fetcher)
    with pytest.raises(store_mod.ChargeError) as info:
        leaky.nearby(latitude=45.0, longitude=-75.0)
    assert info.value.reason == "network"
    assert "RuntimeError" in str(info.value)
    assert SECRET not in str(info.value)
    assert "api.openchargemap.io" not in str(info.value)

    def charge_error_fetcher(url, headers):
        raise store_mod.ChargeError(
            f"leak {SECRET} at {url}", reason="http"
        )

    leaky2 = store_mod.ChargeStore(services, fetcher=charge_error_fetcher)
    with pytest.raises(store_mod.ChargeError) as info:
        leaky2.detail(1001)
    assert info.value.reason == "http"
    assert SECRET not in str(info.value)
    assert "[redacted]" in str(info.value)


def test_tool_boundaries_return_toolerror(tmp_path, monkeypatch):
    tools_mod = submodule("tools")
    store_mod = submodule("store")
    monkeypatch.delenv("OPENCHARGEMAP_API_KEY", raising=False)
    services = _services(tmp_path, openchargemap_api_key=SECRET)

    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    nearby = tools_mod.nearby(
        services, tools_mod.NearbyParams(latitude=45.0, longitude=-75.0)
    )
    assert isinstance(nearby, ToolError)
    assert nearby.details["reason"] == "error"
    assert "RuntimeError" in nearby.message

    detail = tools_mod.detail(services, tools_mod.DetailParams(id=1001))
    assert isinstance(detail, ToolError)
    assert detail.details["reason"] == "error"
    assert "RuntimeError" in detail.message

    with pytest.raises(Exception):
        tools_mod.NearbyParams(latitude=91.0, longitude=-75.0)
    with pytest.raises(Exception):
        tools_mod.DetailParams(id=0)
    with pytest.raises(Exception):
        tools_mod.NearbyParams(latitude=45.0, longitude=-75.0, limit=26)
    with pytest.raises(Exception):
        tools_mod.NearbyParams(latitude=45.0, longitude=-75.0, radius_km=101.0)


def test_cli_registration_status_errors_and_formatting(tmp_path, monkeypatch):
    module = load_package()
    cli_mod = submodule("cli")
    monkeypatch.delenv("OPENCHARGEMAP_API_KEY", raising=False)
    services = _services(tmp_path)
    ctx = CliContext(plugin_id="charge-map", services=services)

    root_cmd = _cli_handler(module, "charge")
    root_result = root_cmd(ctx, {})
    assert root_result.status == 0
    assert "eva charge status" in root_result.text
    assert "eva charge nearby" in root_result.text
    assert "eva charge detail" in root_result.text

    status_cmd = _cli_handler(module, "charge status")
    status_result = status_cmd(ctx, {})
    assert status_result.status == 0
    assert "Charge Map" in status_result.text
    assert "not configured" in status_result.text
    assert "api.openchargemap.io/v3/poi/" in status_result.text
    status_json = json.loads(status_cmd(ctx, {"json": True}).text)
    assert status_json["key_configured"] is False

    nearby_cmd = _cli_handler(module, "charge nearby")
    missing = nearby_cmd(ctx, {})
    assert missing.status == 1 and missing.text.startswith("✗")
    assert "--lat and --lon are required" in missing.text
    no_key = nearby_cmd(ctx, {"lat": 45.0, "lon": -75.0})
    assert no_key.status == 1 and no_key.text.startswith("✗")
    assert "API key not configured" in no_key.text
    bad_lat = nearby_cmd(ctx, {"lat": 91.0, "lon": -75.0})
    assert bad_lat.status == 1 and bad_lat.text.startswith("✗")
    assert "latitude" in bad_lat.text
    bad_radius = nearby_cmd(ctx, {"lat": 45.0, "lon": -75.0, "radius_km": 101.0})
    assert bad_radius.status == 1 and bad_radius.text.startswith("✗")
    assert "radius_km" in bad_radius.text
    bad_limit = nearby_cmd(ctx, {"lat": 45.0, "lon": -75.0, "limit": 26})
    assert bad_limit.status == 1 and bad_limit.text.startswith("✗")
    assert "limit" in bad_limit.text

    detail_cmd = _cli_handler(module, "charge detail")
    no_id = detail_cmd(ctx, {})
    assert no_id.status == 1 and no_id.text.startswith("✗")
    assert "--id is required" in no_id.text
    no_key_detail = detail_cmd(ctx, {"id": 1001})
    assert no_key_detail.status == 1 and no_key_detail.text.startswith("✗")
    assert "API key not configured" in no_key_detail.text

    nearby_payload = {
        "ok": True,
        "count": 1,
        "query": {"latitude": 45.0, "longitude": -75.0, "radius_km": 25.0},
        "fetched_at": "2027-01-02T00:00:00Z",
        "stations": [
            {
                "id": 1001,
                "name": "Example Charging Hub",
                "distance_km": 1.25,
                "operator": "Sample Network",
                "status": "Operational",
                "usage_cost": "Free",
                "address": "1 Test Road, Exampletown",
                "connections": [
                    {
                        "type": "Type 2 (Socket Only)",
                        "power_kw": 7.4,
                        "amps": 32,
                        "voltage": 230,
                        "quantity": 2,
                    }
                ],
            }
        ],
        "attribution": "Data © Open Charge Map contributors",
    }
    detail_payload = {
        "ok": True,
        "station": {
            "id": 1001,
            "name": "Example Charging Hub",
            "operator": "Sample Network",
            "address": "1 Test Road, Exampletown",
            "lat": 45.01,
            "lon": -75.01,
            "connections": [
                {
                    "type": "Type 2 (Socket Only)",
                    "power_kw": 7.4,
                    "amps": 32,
                    "voltage": 230,
                }
            ],
            "usage_cost": "Free",
            "status": "Operational",
            "last_verified": "2026-12-28T09:00:00Z",
            "last_status_update": "2026-12-30T10:00:00Z",
            "source_url": "https://openchargemap.org/site/poi/details/1001",
        },
        "attribution": "Data © Open Charge Map contributors",
    }

    class _DummyStore:
        def __init__(self, services=None):
            self.services = services

        def status(self):
            return {
                "ok": True,
                "key_configured": True,
                "key_source": "settings",
                "endpoint": "https://api.openchargemap.io/v3/poi/",
                "settings": {"request_timeout_seconds": 15, "max_results": 25},
                "limits": {"radius_km_max": 100.0, "nearby_limit_max": 25},
            }

        def nearby(self, **kwargs):
            if kwargs.get("connector") == "raise":
                raise submodule("store").ChargeError("boom", reason="http")
            if kwargs.get("connector") == "empty":
                return {
                    "ok": True,
                    "count": 0,
                    "query": {"latitude": 45.0, "longitude": -75.0, "radius_km": 25.0},
                    "fetched_at": "2027-01-02T00:00:00Z",
                    "stations": [],
                    "attribution": "Data © Open Charge Map contributors",
                }
            return nearby_payload

        def detail(self, poi_id):
            return detail_payload

    monkeypatch.setattr(cli_mod, "ChargeStore", _DummyStore)

    status_text = status_cmd(ctx, {}).text
    assert "key configured (settings)" in status_text
    assert "max_results 25" in status_text

    nearby_text = nearby_cmd(ctx, {"lat": 45.0, "lon": -75.0}).text
    assert "1 station(s) within 25.0 km of 45.0, -75.0" in nearby_text
    assert "Example Charging Hub (OCM 1001)" in nearby_text
    assert "1.25 km" in nearby_text
    assert "Sample Network" in nearby_text
    assert "Type 2 (Socket Only) 7.4 kW (32 A, 230 V) ×2" in nearby_text
    assert "address: 1 Test Road, Exampletown" in nearby_text
    assert "Data © Open Charge Map contributors" in nearby_text
    nearby_json = json.loads(nearby_cmd(ctx, {"lat": 45.0, "lon": -75.0, "json": True}).text)
    assert nearby_json["count"] == 1

    empty_text = nearby_cmd(ctx, {"lat": 45.0, "lon": -75.0, "connector": "empty"}).text
    assert "No charging stations returned" in empty_text
    error = nearby_cmd(ctx, {"lat": 45.0, "lon": -75.0, "connector": "raise"})
    assert error.status == 1 and error.text == "✗ boom"

    detail_text = detail_cmd(ctx, {"id": 1001}).text
    assert "Example Charging Hub (OCM 1001)" in detail_text
    assert "Sample Network" in detail_text
    assert "location: 45.01, -75.01" in detail_text
    assert "last verified: 2026-12-28T09:00:00Z" in detail_text
    assert "source: https://openchargemap.org/site/poi/details/1001" in detail_text
    detail_json = json.loads(detail_cmd(ctx, {"id": 1001, "json": True}).text)
    assert detail_json["station"]["id"] == 1001
