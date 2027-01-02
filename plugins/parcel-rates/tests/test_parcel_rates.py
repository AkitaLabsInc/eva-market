"""Parcel Rates: EasyPost rate quotes, address verification, errors and CLI (offline)."""
from __future__ import annotations

import base64
import copy
import io
import json
import urllib.error
from email.message import Message

import pytest

from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from parcel_rates_test_support import ROOT, load_package, submodule

KEY = "EZTK_test_key_123"
FROM_ADDR = {
    "name": "EasyPost",
    "street1": "417 Montgomery St",
    "city": "San Francisco",
    "state": "CA",
    "zip": "94104",
    "country": "US",
}
TO_ADDR = {
    "name": "Dr. Steve Brule",
    "street1": "179 N Harbor Dr",
    "city": "Redondo Beach",
    "state": "CA",
    "zip": "90277",
    "country": "US",
}
VERIFY_ADDR = {
    "name": "Dr. Steve Brule",
    "street1": "417 Montgomery St",
    "street2": "Floor 5",
    "city": "San Francisco",
    "state": "CA",
    "zip": "94104",
    "country": "US",
}

SHIPMENT_RESPONSE = {
    "id": "shp_abc123",
    "object": "Shipment",
    "mode": "test",
    "rates": [
        {
            "id": "rate_1",
            "object": "Rate",
            "carrier": "UPS",
            "service": "Ground",
            "rate": "12.50",
            "currency": "USD",
            "est_delivery_days": 5,
            "shipment_id": "shp_abc123",
        },
        {
            "id": "rate_2",
            "object": "Rate",
            "carrier": "USPS",
            "service": "Priority",
            "rate": "6.51",
            "currency": "USD",
            "est_delivery_days": 2,
            "shipment_id": "shp_abc123",
        },
        {
            "id": "rate_3",
            "object": "Rate",
            "carrier": "USPS",
            "service": "First",
            "rate": "4.75",
            "delivery_days": 3,
        },
        {"id": "rate_bad", "carrier": "USPS", "service": "Broken", "rate": "not-a-number"},
    ],
    "messages": [
        {"carrier": "USPS", "type": "warning", "message": "sample carrier warning"}
    ],
}

VERIFY_RESPONSE = {
    "id": "adr_123",
    "object": "Address",
    "mode": "test",
    "name": "Dr. Steve Brule",
    "company": None,
    "street1": "417 MONTGOMERY ST",
    "street2": "FLOOR 5",
    "city": "SAN FRANCISCO",
    "state": "CA",
    "zip": "94104-1234",
    "country": "US",
    "residential": False,
    "verifications": {
        "zip4": {"success": True, "errors": [], "details": None},
        "delivery": {
            "success": True,
            "errors": [],
            "details": {
                "latitude": 37.79342,
                "longitude": -122.40288,
                "time_zone": "America/Los_Angeles",
            },
        },
    },
}

UNDELIVERABLE_RESPONSE = {
    "id": "adr_bad",
    "object": "Address",
    "mode": "test",
    "street1": "000 unknown street",
    "city": "Not A City",
    "state": "ZZ",
    "zip": "00001",
    "country": "US",
    "residential": None,
    "verifications": {
        "zip4": {
            "success": False,
            "errors": [
                {
                    "code": "E.ADDRESS.NOT_FOUND",
                    "field": "address",
                    "message": "Address not found",
                    "suggestion": None,
                }
            ],
            "details": None,
        },
        "delivery": {
            "success": False,
            "errors": [
                {
                    "code": "E.ADDRESS.NOT_FOUND",
                    "field": "address",
                    "message": "Address not found",
                    "suggestion": None,
                }
            ],
            "details": {},
        },
    },
}


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.delenv("EASYPOST_API_KEY", raising=False)


def _services(tmp_path, *, settings=None, secrets=None):
    if settings is None:
        settings = {"easypost_api_key": KEY}
    fake = FakeServices(profile_home=tmp_path, settings=settings, secrets=secrets)
    return fake.to_services()


class FakeFetcher:
    """Records (method, url, headers, decoded body, timeout) and returns a canned answer."""

    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def __call__(self, method, url, headers, body, timeout):
        call = {
            "method": method,
            "url": url,
            "headers": dict(headers),
            "body": json.loads(body.decode("utf-8")),
            "timeout": timeout,
        }
        self.calls.append(call)
        return self.handler(call)


def _json_fetcher(status, payload):
    return FakeFetcher(lambda call: (status, json.dumps(payload).encode("utf-8")))


def _quote_params(**overrides):
    tools = submodule("tools")
    payload = {
        "from": copy.deepcopy(FROM_ADDR),
        "to": copy.deepcopy(TO_ADDR),
        "parcel": {
            "weight_oz": 16,
            "length_in": 9,
            "width_in": 6,
            "height_in": 2,
        },
    }
    payload.update(overrides)
    return tools.RateQuoteParams.model_validate(payload)


def _verify_params(address=None):
    tools = submodule("tools")
    payload = {"address": copy.deepcopy(address or VERIFY_ADDR)}
    return tools.VerifyAddressParams.model_validate(payload)


def _patch_store(monkeypatch, fetcher):
    """Point the tool handlers at a ParcelStore with an injected offline fetcher."""
    tools = submodule("tools")
    store_mod = submodule("store")
    monkeypatch.setattr(
        tools,
        "ParcelStore",
        lambda services: store_mod.ParcelStore(services, fetcher=fetcher),
    )


class FakeResponse:
    def __init__(self, body: bytes, status: int = 200):
        self.body = body
        self.status = status
        self.code = status

    def read(self, size: int = -1) -> bytes:
        if size is None or size < 0:
            return self.body
        return self.body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeUrlopen:
    """Minimal stand-in for urllib.request.urlopen routed by URL fragment."""

    def __init__(self, routes):
        self.routes = routes
        self.requests = []
        self.timeouts = []

    def __call__(self, request, timeout=None):
        self.requests.append(request)
        self.timeouts.append(timeout)
        url = request.full_url
        for fragment, (status, payload) in self.routes.items():
            if fragment in url:
                raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
                if status >= 400:
                    raise urllib.error.HTTPError(
                        url, status, "error", Message(), io.BytesIO(raw)
                    )
                return FakeResponse(raw, status)
        raise AssertionError(f"unexpected URL requested: {url}")


# ── manifest, status and key handling ─────────────────────────────────────────


def test_manifest_and_tool_registration():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == ["parcel_rate_quote", "parcel_status", "parcel_verify_address"]
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    for expected in (
        "name: parcel-rates",
        "manifest_version: 2",
        "version: 0.1.0",
        "author: Akita Labs",
        "license: MIT",
        "requires_hermes: \">=1.1.0\"",
        "provides_hooks: []",
        "provides_middleware: []",
        "name: EASYPOST_API_KEY",
        "easypost_api_key:",
        "request_timeout_seconds:",
        "default_rate_limit:",
        "test-mode note",
    ):
        assert expected in text


def test_status_without_key_is_not_configured(tmp_path):
    services = _services(tmp_path, settings={})
    store_mod = submodule("store")
    tools = submodule("tools")
    status = tools.status(services)
    assert status["ok"] is True
    assert status["plugin"] == "parcel-rates"
    assert status["version"] == "0.1.0"
    assert status["toolset"] == "parcel-rates"
    assert status["configured"] is False
    assert status["key_source"] is None
    assert status["api_base"] == "https://api.easypost.com/v2"
    assert status["endpoints"]["rate_quote"] == "POST https://api.easypost.com/v2/shipments"
    assert status["endpoints"]["verify_address"] == "POST https://api.easypost.com/v2/addresses"
    limits = status["limits"]
    assert limits["max_weight_oz"] == 8000.0
    assert limits["max_weight_lb"] == 500.0
    assert limits["max_dimension_in"] == 108.0
    assert limits["default_rate_limit"] == 25
    assert limits["max_rate_limit"] == 50
    assert limits["request_timeout_seconds"] == 20.0
    assert limits["countries"] == ["US", "CA"]
    assert "EZTK" in status["test_mode_note"] and "EZAK" in status["test_mode_note"]
    assert "no labels" in " ".join(status["notes"]).lower() or "no labels" in status["notes"][0].lower()
    # store-level status agrees and makes no network call
    assert store_mod.ParcelStore(services).status()["configured"] is False


def test_key_resolution_sources_precedence_and_never_echoed(tmp_path, monkeypatch):
    tools = submodule("tools")

    both = _services(
        tmp_path,
        settings={"easypost_api_key": "EZAK_from_setting"},
        secrets={"EASYPOST_API_KEY": "EZTK_from_env"},
    )
    status = tools.status(both)
    assert status["configured"] is True
    assert status["key_source"] == "settings"
    assert "EZAK_from_setting" not in json.dumps(status)
    assert "EZTK_from_env" not in json.dumps(status)

    env_only = _services(tmp_path, settings={}, secrets={"EASYPOST_API_KEY": "EZTK_from_env"})
    status = tools.status(env_only)
    assert status["configured"] is True
    assert status["key_source"] == "env"
    assert "EZTK_from_env" not in json.dumps(status)

    monkeypatch.setenv("EASYPOST_API_KEY", "EZTK_from_process")
    process_only = _services(tmp_path, settings={})
    status = tools.status(process_only)
    assert status["configured"] is True
    assert status["key_source"] == "env"
    assert "EZTK_from_process" not in json.dumps(status)

    monkeypatch.delenv("EASYPOST_API_KEY", raising=False)
    blank = _services(tmp_path, settings={"easypost_api_key": "   "})
    assert tools.status(blank)["configured"] is False


def test_missing_key_returns_tool_error_without_any_request(tmp_path, monkeypatch):
    tools = submodule("tools")
    store_mod = submodule("store")
    services = _services(tmp_path, settings={})

    def _boom(*args, **kwargs):
        raise AssertionError("network must not be called without a key")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", _boom)

    result = tools.rate_quote(services, _quote_params())
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "missing_api_key"
    assert "EASYPOST_API_KEY" in result.message

    result = tools.verify_address(services, _verify_params())
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "missing_api_key"
    assert "easypost_api_key" in result.message


# ── rate quotes ────────────────────────────────────────────────────────────────


def test_quote_request_shape_and_normalized_sorted_rates(tmp_path, monkeypatch):
    tools = submodule("tools")
    store_mod = submodule("store")
    fetcher = _json_fetcher(200, SHIPMENT_RESPONSE)
    _patch_store(monkeypatch, fetcher)
    services = _services(tmp_path)

    result = tools.rate_quote(services, _quote_params())
    assert not isinstance(result, ToolError), result
    assert len(fetcher.calls) == 1
    call = fetcher.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == "https://api.easypost.com/v2/shipments"
    assert call["timeout"] == 20.0
    expected_auth = "Basic " + base64.b64encode(f"{KEY}:".encode()).decode()
    assert call["headers"]["Authorization"] == expected_auth
    assert call["headers"]["Content-Type"] == "application/json"
    assert call["headers"]["Accept"] == "application/json"
    assert call["body"] == {
        "shipment": {
            "to_address": {
                "name": "Dr. Steve Brule",
                "street1": "179 N Harbor Dr",
                "city": "Redondo Beach",
                "state": "CA",
                "zip": "90277",
                "country": "US",
            },
            "from_address": {
                "name": "EasyPost",
                "street1": "417 Montgomery St",
                "city": "San Francisco",
                "state": "CA",
                "zip": "94104",
                "country": "US",
            },
            "parcel": {"weight": 16.0, "length": 9.0, "width": 6.0, "height": 2.0},
        }
    }
    # no label purchase / no other endpoint was called
    assert all("/buy" not in c["url"] for c in fetcher.calls)

    assert result["ok"] is True
    assert result["shipment_id"] == "shp_abc123"
    assert result["mode"] == "test"
    assert result["rate_count"] == 3
    assert result["matched_rate_count"] == 3
    assert result["total_rate_count"] == 4
    assert result["skipped_rate_count"] == 1
    assert result["limit"] == 25
    assert result["carrier_filter"] == []
    rates = result["rates"]
    assert [r["rate"] for r in rates] == [4.75, 6.51, 12.5]
    assert [r["carrier"] for r in rates] == ["USPS", "USPS", "UPS"]
    assert [r["service"] for r in rates] == ["First", "Priority", "Ground"]
    assert rates[0] == {
        "carrier": "USPS",
        "service": "First",
        "rate": 4.75,
        "currency": "USD",
        "est_delivery_days": 3,
        "shipment_id": "shp_abc123",
    }
    assert rates[1]["est_delivery_days"] == 2
    assert rates[2]["est_delivery_days"] == 5
    assert result["parcel"]["weight_oz"] == 16.0
    assert result["parcel"]["weight_lb"] == 1.0
    assert result["messages"] == [
        {"carrier": "USPS", "type": "warning", "message": "sample carrier warning"}
    ]
    assert "no label" in result["note"].lower()


def test_quote_optional_fields_predefined_package_and_country_case(tmp_path, monkeypatch):
    tools = submodule("tools")
    fetcher = _json_fetcher(200, SHIPMENT_RESPONSE)
    _patch_store(monkeypatch, fetcher)
    services = _services(tmp_path)

    params = _quote_params(
        **{
            "from": {
                "company": "EasyPost",
                "street1": "417 Montgomery Street",
                "street2": "5th Floor",
                "city": "San Francisco",
                "state": "CA",
                "zip": "94104",
                "country": "us",
                "phone": "415-333-4445",
            },
            "to": {
                "street1": "179 N Harbor Dr",
                "city": "Redondo Beach",
                "state": "CA",
                "zip": "90277",
                "country": "ca",
            },
            "parcel": {"weight_oz": 65.9, "predefined_package": "  FlatRateEnvelope "},
        }
    )
    result = tools.rate_quote(services, params)
    assert not isinstance(result, ToolError), result
    body = fetcher.calls[0]["body"]["shipment"]
    assert body["from_address"] == {
        "company": "EasyPost",
        "street1": "417 Montgomery Street",
        "street2": "5th Floor",
        "city": "San Francisco",
        "state": "CA",
        "zip": "94104",
        "country": "US",
        "phone": "415-333-4445",
    }
    assert body["to_address"] == {
        "street1": "179 N Harbor Dr",
        "city": "Redondo Beach",
        "state": "CA",
        "zip": "90277",
        "country": "CA",
    }
    assert body["parcel"] == {"weight": 65.9, "predefined_package": "FlatRateEnvelope"}
    assert result["parcel"]["weight_lb"] == 4.1188
    assert result["parcel"]["predefined_package"] == "FlatRateEnvelope"


def test_quote_carrier_filter_and_limit_clamping(tmp_path, monkeypatch):
    tools = submodule("tools")
    fetcher = _json_fetcher(200, SHIPMENT_RESPONSE)
    _patch_store(monkeypatch, fetcher)
    services = _services(tmp_path)

    result = tools.rate_quote(services, _quote_params(carriers="usps", limit=1))
    assert result["rate_count"] == 1
    assert result["matched_rate_count"] == 2
    assert result["carrier_filter"] == ["usps"]
    assert result["rates"][0]["service"] == "First"

    result = tools.rate_quote(services, _quote_params(carriers=["USPS", "ups"], limit=999))
    assert result["limit"] == 50
    assert result["matched_rate_count"] == 3
    assert result["rate_count"] == 3
    assert result["carrier_filter"] == ["ups", "usps"]

    result = tools.rate_quote(services, _quote_params(limit=0))
    assert result["limit"] == 1 and result["rate_count"] == 1

    result = tools.rate_quote(services, _quote_params(carriers="DHL"))
    assert result["rate_count"] == 0 and result["matched_rate_count"] == 0
    assert "carrier filter" in result["hint"]

    too_many = ",".join(f"C{i}" for i in range(11))
    result = tools.rate_quote(services, _quote_params(carriers=too_many))
    assert isinstance(result, ToolError) and result.details["reason"] == "invalid_carrier"


def test_quote_settings_control_timeout_default_limit_and_clamping(tmp_path, monkeypatch):
    tools = submodule("tools")
    fetcher = _json_fetcher(200, SHIPMENT_RESPONSE)
    _patch_store(monkeypatch, fetcher)
    services = _services(
        tmp_path,
        settings={
            "easypost_api_key": KEY,
            "request_timeout_seconds": 999,
            "default_rate_limit": 2,
        },
    )
    status = tools.status(services)
    assert status["limits"]["request_timeout_seconds"] == 120.0
    assert status["limits"]["default_rate_limit"] == 2

    result = tools.rate_quote(services, _quote_params())
    assert fetcher.calls[0]["timeout"] == 120.0
    assert result["limit"] == 2
    assert result["rate_count"] == 2
    assert [r["rate"] for r in result["rates"]] == [4.75, 6.51]

    low = _services(
        tmp_path,
        settings={
            "easypost_api_key": KEY,
            "request_timeout_seconds": 1,
            "default_rate_limit": 0,
        },
    )
    status = tools.status(low)
    assert status["limits"]["request_timeout_seconds"] == 5.0
    assert status["limits"]["default_rate_limit"] == 1

    bad = _services(
        tmp_path,
        settings={
            "easypost_api_key": KEY,
            "request_timeout_seconds": "soon",
            "default_rate_limit": 999,
        },
    )
    status = tools.status(bad)
    assert status["limits"]["request_timeout_seconds"] == 20.0
    assert status["limits"]["default_rate_limit"] == 50


def test_quote_weight_validation(tmp_path, monkeypatch):
    tools = submodule("tools")
    fetcher = _json_fetcher(200, SHIPMENT_RESPONSE)
    _patch_store(monkeypatch, fetcher)
    services = _services(tmp_path)

    for bad_weight in (0, -1, -0.01, 8000.01, 99999):
        result = tools.rate_quote(
            services, _quote_params(parcel={"weight_oz": bad_weight})
        )
        assert isinstance(result, ToolError), bad_weight
        assert result.details["reason"] == "invalid_weight"
        assert result.details["field"] == "parcel.weight_oz"
    assert fetcher.calls == []

    at_cap = tools.rate_quote(services, _quote_params(parcel={"weight_oz": 8000}))
    assert not isinstance(at_cap, ToolError)
    assert fetcher.calls[0]["body"]["shipment"]["parcel"]["weight"] == 8000.0

    tiny = tools.rate_quote(services, _quote_params(parcel={"weight_oz": 0.5}))
    assert not isinstance(tiny, ToolError)


def test_quote_parcel_dimension_and_package_validation(tmp_path, monkeypatch):
    tools = submodule("tools")
    fetcher = _json_fetcher(200, SHIPMENT_RESPONSE)
    _patch_store(monkeypatch, fetcher)
    services = _services(tmp_path)

    partial = tools.rate_quote(
        services, _quote_params(parcel={"weight_oz": 16, "length_in": 9})
    )
    assert isinstance(partial, ToolError)
    assert partial.details["reason"] == "invalid_parcel"
    assert "width" in partial.message and "height" in partial.message

    zero = tools.rate_quote(
        services,
        _quote_params(parcel={"weight_oz": 16, "length_in": 0, "width_in": 6, "height_in": 2}),
    )
    assert isinstance(zero, ToolError) and zero.details["reason"] == "invalid_parcel"
    assert zero.details["field"] == "parcel.length_in"

    too_big = tools.rate_quote(
        services,
        _quote_params(parcel={"weight_oz": 16, "length_in": 109, "width_in": 6, "height_in": 2}),
    )
    assert isinstance(too_big, ToolError) and too_big.details["reason"] == "invalid_parcel"
    assert too_big.details["field"] == "parcel.length_in"

    long_name = tools.rate_quote(
        services, _quote_params(parcel={"weight_oz": 16, "predefined_package": "X" * 41})
    )
    assert isinstance(long_name, ToolError)
    assert long_name.details["field"] == "parcel.predefined_package"
    assert fetcher.calls == []

    weight_only = tools.rate_quote(services, _quote_params(parcel={"weight_oz": 16}))
    assert not isinstance(weight_only, ToolError)
    assert fetcher.calls[0]["body"]["shipment"]["parcel"] == {"weight": 16.0}
    # only weight was sent: this is a quote request, never a label purchase
    assert len(fetcher.calls) == 1


def test_address_validation_required_country_and_length_caps(tmp_path, monkeypatch):
    tools = submodule("tools")
    fetcher = _json_fetcher(200, SHIPMENT_RESPONSE)
    _patch_store(monkeypatch, fetcher)
    services = _services(tmp_path)

    for field in ("street1", "city", "state", "zip"):
        address = copy.deepcopy(FROM_ADDR)
        address[field] = "   "
        result = tools.rate_quote(services, _quote_params(**{"from": address}))
        assert isinstance(result, ToolError)
        assert result.details["reason"] == "invalid_address"
        assert result.details["field"] == f"from.{field}"

        address = copy.deepcopy(TO_ADDR)
        address[field] = ""
        result = tools.rate_quote(services, _quote_params(to=address))
        assert isinstance(result, ToolError)
        assert result.details["reason"] == "invalid_address"
        assert result.details["field"] == f"to.{field}"

    # a missing nested field is refused by the strict schema before the handler runs
    missing = copy.deepcopy(FROM_ADDR)
    missing.pop("street1")
    with pytest.raises(Exception):
        _quote_params(**{"from": missing})
    store = submodule("store").ParcelStore(services)
    with pytest.raises(submodule("store").ParcelError) as info:
        store.prepare_address("from", missing)
    assert info.value.reason == "invalid_address"
    assert info.value.field == "from.street1"

    bad_country = copy.deepcopy(TO_ADDR)
    bad_country["country"] = "ZZ"
    result = tools.rate_quote(services, _quote_params(to=bad_country))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "invalid_address"
    assert result.details["field"] == "to.country"

    long_street = copy.deepcopy(FROM_ADDR)
    long_street["street1"] = "A" * 121
    result = tools.rate_quote(services, _quote_params(**{"from": long_street}))
    assert isinstance(result, ToolError)
    assert result.details["field"] == "from.street1"
    assert "120" in result.message

    at_limit = copy.deepcopy(FROM_ADDR)
    at_limit["street1"] = "A" * 120
    assert not isinstance(
        tools.rate_quote(services, _quote_params(**{"from": at_limit})), ToolError
    )
    assert len(fetcher.calls) == 1


def test_quote_no_rates_returns_ok_with_hint_and_messages(tmp_path, monkeypatch):
    tools = submodule("tools")
    payload = {
        "id": "shp_empty",
        "mode": "test",
        "rates": [],
        "messages": [
            {"carrier": "USPS", "type": "rate_error", "message": "no rates for route"}
        ],
    }
    fetcher = _json_fetcher(200, payload)
    _patch_store(monkeypatch, fetcher)
    services = _services(tmp_path)

    result = tools.rate_quote(services, _quote_params())
    assert not isinstance(result, ToolError)
    assert result["ok"] is True
    assert result["shipment_id"] == "shp_empty"
    assert result["rates"] == []
    assert result["rate_count"] == 0 and result["total_rate_count"] == 0
    assert "carrier accounts" in result["hint"]
    assert result["messages"][0]["message"] == "no rates for route"


# ── address verification ───────────────────────────────────────────────────────


def test_verify_address_request_deliverable_and_corrections(tmp_path, monkeypatch):
    tools = submodule("tools")
    fetcher = _json_fetcher(200, VERIFY_RESPONSE)
    _patch_store(monkeypatch, fetcher)
    services = _services(tmp_path)

    result = tools.verify_address(services, _verify_params())
    assert not isinstance(result, ToolError), result
    call = fetcher.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == "https://api.easypost.com/v2/addresses"
    assert call["body"] == {
        "address": {
            "name": "Dr. Steve Brule",
            "street1": "417 Montgomery St",
            "street2": "Floor 5",
            "city": "San Francisco",
            "state": "CA",
            "zip": "94104",
            "country": "US",
        },
        "verify": True,
    }
    assert "verify" not in call["body"]["address"]

    assert result["ok"] is True
    assert result["deliverability"] == "deliverable"
    assert result["deliverable"] is True
    assert result["mode"] == "test"
    assert result["address"]["id"] == "adr_123"
    assert result["address"]["street1"] == "417 MONTGOMERY ST"
    assert result["address"]["residential"] is False
    assert result["address"]["city"] == "SAN FRANCISCO"
    # case/whitespace differences are not corrections; the ZIP+4 change is
    assert result["corrected"] is True
    assert result["corrected_fields"] == ["zip"]
    delivery = result["checks"]["delivery"]
    assert delivery["success"] is True
    assert delivery["details"]["latitude"] == 37.79342
    assert result["checks"]["zip4"]["success"] is True
    assert result["errors"] == []


def test_verify_address_undeliverable_is_a_result_not_a_tool_error(tmp_path, monkeypatch):
    tools = submodule("tools")
    fetcher = _json_fetcher(200, UNDELIVERABLE_RESPONSE)
    _patch_store(monkeypatch, fetcher)
    services = _services(tmp_path)
    address = {
        "street1": "000 unknown street",
        "city": "Not A City",
        "state": "ZZ",
        "zip": "00001",
    }

    result = tools.verify_address(services, _verify_params(address))
    assert not isinstance(result, ToolError), result
    assert result["ok"] is True
    assert result["deliverability"] == "undeliverable"
    assert result["deliverable"] is False
    assert result["corrected"] is False
    assert result["corrected_fields"] == []
    checks = result["checks"]
    assert checks["delivery"]["success"] is False
    assert checks["zip4"]["success"] is False
    assert len(result["errors"]) == 2
    assert {err["check"] for err in result["errors"]} == {"delivery", "zip4"}
    assert all(err["code"] == "E.ADDRESS.NOT_FOUND" for err in result["errors"])
    assert all(err["message"] == "Address not found" for err in result["errors"])
    assert result["address"]["street1"] == "000 unknown street"


def test_verify_address_unknown_when_no_verification_payload(tmp_path, monkeypatch):
    tools = submodule("tools")
    fetcher = _json_fetcher(
        200,
        {"id": "adr_1", "mode": "test", "street1": "1 Main St", "city": "Town", "state": "CA", "zip": "90001", "country": "US"},
    )
    _patch_store(monkeypatch, fetcher)
    services = _services(tmp_path)
    result = tools.verify_address(services, _verify_params({"street1": "1 Main St", "city": "Town", "state": "CA", "zip": "90001"}))
    assert not isinstance(result, ToolError)
    assert result["deliverable"] is None
    assert result["deliverability"] == "unknown"
    assert result["checks"] == {"delivery": None, "zip4": None}
    assert result["errors"] == []
    assert result["corrected"] is False
    assert result["corrected_fields"] == []


# ── upstream errors and transport ──────────────────────────────────────────────


def test_env_key_is_used_as_basic_username(tmp_path, monkeypatch):
    tools = submodule("tools")
    fetcher = _json_fetcher(200, SHIPMENT_RESPONSE)
    _patch_store(monkeypatch, fetcher)
    services = _services(
        tmp_path, settings={}, secrets={"EASYPOST_API_KEY": "EZTK_env_secret"}
    )
    result = tools.rate_quote(services, _quote_params())
    assert not isinstance(result, ToolError), result
    expected = "Basic " + base64.b64encode(b"EZTK_env_secret:").decode()
    assert fetcher.calls[0]["headers"]["Authorization"] == expected


@pytest.mark.parametrize(
    "status,reason",
    [
        (401, "auth_failed"),
        (403, "auth_failed"),
        (402, "payment_required"),
        (404, "not_found"),
        (429, "rate_limited"),
        (500, "upstream_unavailable"),
        (503, "upstream_unavailable"),
        (418, "http_error"),
    ],
)
def test_http_error_status_mapping(tmp_path, monkeypatch, status, reason):
    tools = submodule("tools")
    payload = {"error": {"code": "ERR_CODE", "message": "upstream said no"}}
    fetcher = _json_fetcher(status, payload)
    _patch_store(monkeypatch, fetcher)
    services = _services(tmp_path)

    result = tools.rate_quote(services, _quote_params())
    assert isinstance(result, ToolError), result
    assert result.details["reason"] == reason
    assert result.details["status"] == status
    assert result.details["upstream_code"] == "ERR_CODE"
    assert KEY not in result.message
    if status in (402, 404, 429, 500, 503, 418):
        assert "upstream said no" in result.message
    if status in (401, 403):
        assert "EASYPOST_API_KEY" in result.message

    verify_result = tools.verify_address(services, _verify_params())
    assert isinstance(verify_result, ToolError)
    assert verify_result.details["reason"] == reason


def test_rejected_error_carries_upstream_field_and_scrubs_key(tmp_path, monkeypatch):
    tools = submodule("tools")
    payload = {
        "error": {
            "code": "ADDRESS.VERIFY.FAILURE",
            "message": f"Unable to verify address for key {KEY}.",
            "errors": [
                {
                    "code": "E.ADDRESS.NOT_FOUND",
                    "field": "address",
                    "message": "Address not found",
                    "suggestion": None,
                }
            ],
        }
    }
    fetcher = _json_fetcher(422, payload)
    _patch_store(monkeypatch, fetcher)
    services = _services(tmp_path)

    result = tools.verify_address(services, _verify_params())
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "rejected"
    assert result.details["status"] == 422
    assert result.details["upstream_code"] == "ADDRESS.VERIFY.FAILURE"
    assert result.details["field"] == "address"
    assert "Address not found" in result.message
    assert "[REDACTED]" in result.message
    assert KEY not in result.message
    assert KEY not in json.dumps(dict(result.details))


def test_unauthorized_error_scrubs_key_from_upstream_message(tmp_path, monkeypatch):
    tools = submodule("tools")
    payload = {"error": {"code": "UNAUTHORIZED", "message": f"bad key {KEY}"}}
    fetcher = _json_fetcher(401, payload)
    _patch_store(monkeypatch, fetcher)
    services = _services(tmp_path)
    result = tools.rate_quote(services, _quote_params())
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "auth_failed"
    assert KEY not in result.message and "[REDACTED]" in result.message


def test_network_invalid_json_and_oversized_response(tmp_path, monkeypatch):
    tools = submodule("tools")
    store_mod = submodule("store")
    services = _services(tmp_path)

    def _raise(call):
        raise OSError("connection reset")

    fetcher = FakeFetcher(_raise)
    _patch_store(monkeypatch, fetcher)
    result = tools.rate_quote(services, _quote_params())
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "network_error"

    for bad_body in (b"not json at all", b"[1, 2, 3]", b""):
        fetcher = FakeFetcher(lambda call, body=bad_body: (200, body))
        _patch_store(monkeypatch, fetcher)
        result = tools.rate_quote(services, _quote_params())
        assert isinstance(result, ToolError), bad_body
        assert result.details["reason"] == "invalid_response"

    monkeypatch.setattr(store_mod, "MAX_BODY_BYTES", 64)
    fetcher = FakeFetcher(lambda call: (200, b"x" * 200))
    _patch_store(monkeypatch, fetcher)
    result = tools.rate_quote(services, _quote_params())
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "invalid_response"
    assert "too large" in result.message

    # an error status with a non-JSON body still maps by HTTP status
    monkeypatch.setattr(store_mod, "MAX_BODY_BYTES", 4 * 1024 * 1024)
    fetcher = FakeFetcher(lambda call: (502, b"<html>bad gateway</html>"))
    _patch_store(monkeypatch, fetcher)
    result = tools.rate_quote(services, _quote_params())
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "upstream_unavailable"


def test_urlopen_transport_uses_basic_auth_timeout_and_content_type(tmp_path, monkeypatch):
    store_mod = submodule("store")
    urlopen = FakeUrlopen({"/v2/shipments": (200, SHIPMENT_RESPONSE)})
    monkeypatch.setattr(store_mod.urllib.request, "urlopen", urlopen)
    services = _services(tmp_path)

    result = store_mod.ParcelStore(services).rate_quote(
        {
            "from": copy.deepcopy(FROM_ADDR),
            "to": copy.deepcopy(TO_ADDR),
            "parcel": {"weight_oz": 16, "length_in": 9, "width_in": 6, "height_in": 2},
        }
    )
    assert result["rate_count"] == 3
    assert len(urlopen.requests) == 1
    request = urlopen.requests[0]
    assert request.full_url == "https://api.easypost.com/v2/shipments"
    assert request.get_method() == "POST"
    headers = {key.lower(): value for key, value in request.headers.items()}
    assert headers["authorization"] == "Basic " + base64.b64encode(f"{KEY}:".encode()).decode()
    assert headers["content-type"] == "application/json"
    assert headers["accept"] == "application/json"
    assert headers["user-agent"].startswith("EvaParcelRates/")
    sent = json.loads(request.data.decode("utf-8"))
    assert sent["shipment"]["parcel"]["weight"] == 16.0
    assert urlopen.timeouts == [20.0]


def test_urlopen_http_error_and_network_failure(tmp_path, monkeypatch):
    store_mod = submodule("store")
    services = _services(tmp_path)
    params = {
        "from": copy.deepcopy(FROM_ADDR),
        "to": copy.deepcopy(TO_ADDR),
        "parcel": {"weight_oz": 16},
    }

    urlopen = FakeUrlopen(
        {"/v2/shipments": (401, {"error": {"code": "UNAUTHORIZED", "message": "denied"}})}
    )
    monkeypatch.setattr(store_mod.urllib.request, "urlopen", urlopen)
    with pytest.raises(store_mod.ParcelError) as info:
        store_mod.ParcelStore(services).rate_quote(params)
    assert info.value.reason == "auth_failed"
    assert info.value.status == 401

    def _network_error(request, timeout=None):
        raise urllib.error.URLError("host unreachable")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", _network_error)
    with pytest.raises(store_mod.ParcelError) as info:
        store_mod.ParcelStore(services).rate_quote(params)
    assert info.value.reason == "network_error"


def test_handlers_return_tool_error_instead_of_raising(tmp_path, monkeypatch):
    tools = submodule("tools")
    services = _services(tmp_path)

    class ExplodingStore:
        def __init__(self, services):
            pass

        def status(self):
            raise RuntimeError("boom")

        def rate_quote(self, params):
            raise RuntimeError("boom")

        def verify_address(self, address):
            raise RuntimeError("boom")

    monkeypatch.setattr(tools, "ParcelStore", ExplodingStore)
    for result in (
        tools.status(services),
        tools.rate_quote(services, _quote_params()),
        tools.verify_address(services, _verify_params()),
    ):
        assert isinstance(result, ToolError)
        assert result.details["reason"] == "error"
        assert "RuntimeError" in result.message
        assert "boom" not in result.message


def test_production_sources_use_only_stdlib_http():
    for name in ("__init__.py", "store.py", "tools.py", "cli.py"):
        text = (ROOT / name).read_text(encoding="utf-8")
        for banned in ("subprocess", "import requests", "import httpx", "socket"):
            assert banned not in text, (name, banned)
    store_text = (ROOT / "store.py").read_text(encoding="utf-8")
    assert "urllib.request" in store_text
    assert "api.easypost.com/v2" in store_text


# ── CLI and TestHost ───────────────────────────────────────────────────────────


def _testhost(tmp_path, *, settings=None):
    module = load_package()
    fake = FakeServices(
        profile_home=tmp_path, settings={} if settings is None else settings
    )
    return TestHost(module.plugin, services=fake, plugin_id="parcel-rates")


def test_cli_status_quote_verify_and_help(tmp_path, monkeypatch):
    store_mod = submodule("store")
    urlopen = FakeUrlopen(
        {
            "/v2/shipments": (200, SHIPMENT_RESPONSE),
            "/v2/addresses": (200, VERIFY_RESPONSE),
        }
    )
    monkeypatch.setattr(store_mod.urllib.request, "urlopen", urlopen)
    host = _testhost(tmp_path, settings={"easypost_api_key": KEY})

    with host:
        root = host.run_command("parcel-rates")
        assert root.status == 0 and "eva parcel-rates" in root.text

        status = host.run_command("parcel-rates status", ["--json"])
        assert status.status == 0
        parsed = json.loads(status.text)
        assert parsed["configured"] is True and parsed["key_source"] == "settings"
        assert KEY not in status.text

        human_status = host.run_command("parcel-rates status")
        assert human_status.status == 0
        assert "configured (source: settings)" in human_status.text
        assert "test mode" in human_status.text

        quote = host.run_command(
            "parcel-rates quote",
            [
                "--from", "417 Montgomery St, San Francisco, CA, 94104",
                "--to", "179 N Harbor Dr, Redondo Beach, CA, 90277",
                "--weight-oz", "16",
                "--length-in", "9",
                "--width-in", "6",
                "--height-in", "2",
            ],
        )
        assert quote.status == 0, quote.text
        assert "USPS First" in quote.text
        assert "USPS Priority" in quote.text
        assert "UPS Ground" in quote.text
        assert (
            quote.text.index("USPS First")
            < quote.text.index("USPS Priority")
            < quote.text.index("UPS Ground")
        )
        assert "4.75 USD" in quote.text
        assert "3 day(s) est." in quote.text
        assert "no label" in quote.text.lower()
        assert "shp_abc123" in quote.text

        quote_json = host.run_command(
            "parcel-rates quote",
            [
                "--from", "417 Montgomery St, San Francisco, CA, 94104",
                "--to", "179 N Harbor Dr, Redondo Beach, CA, 90277",
                "--weight-oz", "16",
                "--carrier", "usps",
                "--limit", "1",
                "--json",
            ],
        )
        assert quote_json.status == 0
        payload = json.loads(quote_json.text)
        assert payload["rate_count"] == 1 and payload["matched_rate_count"] == 2
        assert payload["rates"][0]["service"] == "First"
        assert payload["carrier_filter"] == ["usps"]

        verify = host.run_command(
            "parcel-rates verify",
            [
                "417 Montgomery St, San Francisco, CA, 94104",
                "--name", "Dr. Steve Brule",
                "--json",
            ],
        )
        assert verify.status == 0
        verified = json.loads(verify.text)
        assert verified["deliverable"] is True
        assert "zip" in verified["corrected_fields"]
        assert verified["address"]["id"] == "adr_123"

        human_verify = host.run_command(
            "parcel-rates verify", ["417 Montgomery St, San Francisco, CA, 94104"]
        )
        assert human_verify.status == 0
        assert "✓ Deliverable" in human_verify.text
        assert "delivery check: passed" in human_verify.text

    shipment_requests = [r for r in urlopen.requests if "/v2/shipments" in r.full_url]
    assert len(shipment_requests) == 2
    sent = json.loads(shipment_requests[0].data.decode("utf-8"))
    assert sent["shipment"]["from_address"]["street1"] == "417 Montgomery St"
    assert sent["shipment"]["to_address"]["country"] == "US"
    assert sent["shipment"]["parcel"]["length"] == 9.0
    address_requests = [r for r in urlopen.requests if "/v2/addresses" in r.full_url]
    assert len(address_requests) == 2
    sent_verify = json.loads(address_requests[0].data.decode("utf-8"))
    assert sent_verify["verify"] is True
    assert sent_verify["address"]["name"] == "Dr. Steve Brule"


def test_cli_error_paths_exit_1(tmp_path, monkeypatch):
    store_mod = submodule("store")
    urlopen = FakeUrlopen(
        {
            "/v2/shipments": (200, SHIPMENT_RESPONSE),
            "/v2/addresses": (200, VERIFY_RESPONSE),
        }
    )
    monkeypatch.setattr(store_mod.urllib.request, "urlopen", urlopen)
    host = _testhost(tmp_path, settings={"easypost_api_key": KEY})
    good = [
        "--from", "417 Montgomery St, San Francisco, CA, 94104",
        "--to", "179 N Harbor Dr, Redondo Beach, CA, 90277",
    ]

    with host:
        bad_from = host.run_command(
            "parcel-rates quote",
            [
                "--from", "only, three, parts",
                "--to", "179 N Harbor Dr, Redondo Beach, CA, 90277",
                "--weight-oz", "16",
            ],
        )
        assert bad_from.status == 1 and bad_from.text.startswith("✗")

        missing_weight = host.run_command("parcel-rates quote", [*good])
        assert missing_weight.status == 1 and missing_weight.text.startswith("✗")
        assert "--weight-oz" in missing_weight.text

        negative = host.run_command("parcel-rates quote", [*good, "--weight-oz", "-2"])
        assert negative.status == 1 and negative.text.startswith("✗")
        assert "greater than 0" in negative.text

        partial_dims = host.run_command(
            "parcel-rates quote", [*good, "--weight-oz", "16", "--length-in", "9"]
        )
        assert partial_dims.status == 1 and partial_dims.text.startswith("✗")

        bad_country = host.run_command(
            "parcel-rates quote",
            [
                "--from", "417 Montgomery St, San Francisco, CA, 94104",
                "--to", "179 N Harbor Dr, Redondo Beach, CA, 90277, ZZ",
                "--weight-oz", "16",
            ],
        )
        assert bad_country.status == 1 and bad_country.text.startswith("✗")
        assert "US or CA" in bad_country.text

        bad_verify = host.run_command("parcel-rates verify", ["not enough"])
        assert bad_verify.status == 1 and bad_verify.text.startswith("✗")

    assert urlopen.requests == []

    no_key_host = _testhost(tmp_path, settings={})
    with no_key_host:
        missing_key_status = no_key_host.run_command("parcel-rates status")
        assert missing_key_status.status == 0
        assert "not configured" in missing_key_status.text

        missing_key_quote = no_key_host.run_command(
            "parcel-rates quote", [*good, "--weight-oz", "16"]
        )
        assert missing_key_quote.status == 1
        assert missing_key_quote.text.startswith("✗")
        assert "EASYPOST_API_KEY" in missing_key_quote.text

        missing_key_verify = no_key_host.run_command(
            "parcel-rates verify", ["417 Montgomery St, San Francisco, CA, 94104"]
        )
        assert missing_key_verify.status == 1
        assert missing_key_verify.text.startswith("✗")
        assert "EASYPOST_API_KEY" in missing_key_verify.text
    assert urlopen.requests == []


def test_testhost_tools_and_schema_validation(tmp_path, monkeypatch):
    store_mod = submodule("store")
    urlopen = FakeUrlopen(
        {
            "/v2/shipments": (200, SHIPMENT_RESPONSE),
            "/v2/addresses": (200, VERIFY_RESPONSE),
        }
    )
    monkeypatch.setattr(store_mod.urllib.request, "urlopen", urlopen)
    host = _testhost(tmp_path, settings={"easypost_api_key": KEY})

    with host:
        status = host.call_tool("parcel_status", {})
        assert status["ok"] is True and status["configured"] is True

        quote = host.call_tool(
            "parcel_rate_quote",
            {
                "from": copy.deepcopy(FROM_ADDR),
                "to": copy.deepcopy(TO_ADDR),
                "parcel": {"weight_oz": 16, "length_in": 9, "width_in": 6, "height_in": 2},
            },
        )
        assert not isinstance(quote, ToolError)
        assert quote["shipment_id"] == "shp_abc123"
        assert [rate["rate"] for rate in quote["rates"]] == [4.75, 6.51, 12.5]

        verified = host.call_tool(
            "parcel_verify_address", {"address": copy.deepcopy(VERIFY_ADDR)}
        )
        assert not isinstance(verified, ToolError)
        assert verified["deliverable"] is True

        with pytest.raises(ArgumentError):
            host.call_tool(
                "parcel_rate_quote",
                {
                    "from": copy.deepcopy(FROM_ADDR),
                    "to": copy.deepcopy(TO_ADDR),
                    "parcel": {"weight_oz": 16},
                    "extra": True,
                },
            )
        with pytest.raises(ArgumentError):
            host.call_tool(
                "parcel_rate_quote",
                {
                    "from": copy.deepcopy(FROM_ADDR),
                    "to": copy.deepcopy(TO_ADDR),
                    "parcel": {"weight_oz": "heavy"},
                },
            )
        with pytest.raises(ArgumentError):
            host.call_tool(
                "parcel_rate_quote",
                {
                    "from": {**FROM_ADDR, "bogus": "x"},
                    "to": copy.deepcopy(TO_ADDR),
                    "parcel": {"weight_oz": 16},
                },
            )
        with pytest.raises(ArgumentError):
            host.call_tool(
                "parcel_rate_quote",
                {
                    "from": copy.deepcopy(FROM_ADDR),
                    "to": copy.deepcopy(TO_ADDR),
                    "parcel": {"weight_oz": 16},
                    "limit": "all",
                },
            )

