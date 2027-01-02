"""Grid Pulse: Electricity Maps v5, EIA v2, missing keys, normalization, CLI (offline)."""
from __future__ import annotations

import io
import json
import urllib.error
import urllib.parse

import pytest
from hermes_sdk import CliContext, ToolError
from hermes_sdk.testing import FakeServices

from grid_pulse_test_support import ROOT, load_package, submodule

NOW = 1_800_000_000

INTENSITY = {
    "zone": "DE",
    "unit": "gCO₂eq/kWh",
    "flowTraced": True,
    "emissionFactorType": "lifecycle",
    "temporalGranularity": "15_minutes",
    "data": {
        "value": 129.47,
        "datetime": "2026-11-30T08:15:00.000Z",
        "updatedAt": "2026-11-30T08:05:56.886Z",
        "source": "Electricity Maps",
        "isEstimated": True,
        "estimationMethod": "ESTIMATED_FORECASTS_HIERARCHY",
        "isResampled": False,
    },
}

MIX = {
    "zone": "DK-DK2",
    "unit": "MW",
    "breakdownType": "normal",
    "temporalGranularity": "5_minutes",
    "data": {
        "datetime": "2026-11-30T08:15:00.000Z",
        "mix": {
            "nuclear": {"value": None, "isEstimated": True},
            "wind": {"value": 191.355, "isEstimated": False},
            "gas": {"value": 25.267},
            "hydro storage": {"charge": None, "discharge": 12.5},
            "battery storage": {"charge": 3.0, "discharge": 4.0},
            "flows": {"imports": 1785.367, "exports": 696.596},
        },
    },
}

PRICE = {
    "zone": "DE",
    "unit": "EUR/MWh",
    "data": {
        "value": 95.4,
        "datetime": "2026-11-30T08:00:00.000Z",
        "updatedAt": "2026-11-30T07:55:00.000Z",
        "isEstimated": False,
    },
}

EIA_REGION = {
    "response": {
        "total": 2,
        "data": [
            {
                "period": "2027-01-02T08",
                "respondent": "US48",
                "respondent-name": "United States Lower 48",
                "type": "D",
                "type-name": "Demand",
                "value": 425000,
                "value-units": "megawatthours",
            },
            {
                "period": "2027-01-02T07",
                "respondent": "US48",
                "respondent-name": "United States Lower 48",
                "type": "D",
                "type-name": "Demand",
                "value": "424500",
                "value-units": "megawatthours",
            },
        ],
    }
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
            "grid_status",
            "grid_intensity",
            "grid_mix",
            "grid_price",
            "grid_us_region",
        ]
    )
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: grid-pulse" in text
    assert "manifest_version: 2" in text
    assert "provides_hooks: []" in text and "provides_middleware: []" in text
    for key in (
        "electricitymaps_auth_token",
        "eia_api_key",
        "request_timeout_seconds",
        "max_results",
    ):
        assert f"  {key}:" in text
    cli_names = sorted(
        item.name
        for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == [
        "grid",
        "grid intensity",
        "grid mix",
        "grid price",
        "grid status",
        "grid us-region",
    ]


def test_missing_keys_return_toolerror(tmp_path):
    tools_mod = submodule("tools")
    services = _services(tmp_path)
    for fn, params in (
        (tools_mod.intensity, tools_mod.GridIntensityParams(zone="DE")),
        (tools_mod.mix, tools_mod.GridMixParams(zone="DE")),
        (tools_mod.price, tools_mod.GridPriceParams(zone="DE")),
    ):
        result = fn(services, params)
        assert isinstance(result, ToolError)
        assert result.details["reason"] == "missing_key"
        assert "electricitymaps_auth_token" in result.message
    eia = tools_mod.us_region(services, tools_mod.GridUsRegionParams())
    assert isinstance(eia, ToolError)
    assert eia.details["reason"] == "missing_key"
    assert "eia_api_key" in eia.message


def test_intensity_v5_endpoint_and_normalization(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"electricitymaps.com/v5/carbon-intensity": INTENSITY})
    services = _services(tmp_path, electricitymaps_auth_token="em-secret-token")
    store = store_mod.GridStore(services, fetcher=fetch, clock=lambda: NOW)
    result = store.intensity("DE")
    assert result["ok"] is True
    assert result["api_version"] == "v5" and result["source"] == "electricitymaps"
    assert result["zone"] == "DE"
    assert result["carbon_intensity"] == 129.47
    assert result["unit"] == "gCO2eq/kWh"
    assert result["is_estimated"] is True
    assert result["emission_factor_type"] == "lifecycle"
    assert result["flow_traced"] is True
    assert result["datetime"] == "2026-11-30T08:15:00.000Z"
    assert result["updated_at"] == "2026-11-30T08:05:56.886Z"
    assert "em-secret-token" not in json.dumps(result)
    url, headers = calls[0]
    assert url == "https://api.electricitymaps.com/v5/carbon-intensity/actuals/latest?zone=DE"
    assert headers["auth-token"] == "em-secret-token"
    assert headers["User-Agent"].startswith("EvaGridPulse/0.1")


def test_mix_and_price_v5_normalization(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(
        {
            "electricitymaps.com/v5/electricity-mix": MIX,
            "electricitymaps.com/v5/day-ahead-price": PRICE,
        }
    )
    services = _services(tmp_path, electricitymaps_auth_token="token")
    store = store_mod.GridStore(services, fetcher=fetch, clock=lambda: NOW)
    mix = store.mix("DK-DK2")
    assert mix["ok"] is True and mix["unit"] == "MW"
    assert mix["zone"] == "DK-DK2" and mix["breakdown_type"] == "normal"
    assert mix["mix"]["nuclear"] is None
    assert mix["mix"]["wind"] == 191.355 and mix["mix"]["gas"] == 25.267
    assert mix["mix"]["hydro storage"] == {"charge": None, "discharge": 12.5}
    assert mix["mix"]["battery storage"] == {"charge": 3, "discharge": 4}
    assert "flows" not in mix["mix"]
    assert mix["flows"] == {"imports": 1785.367, "exports": 696.596}
    assert mix["datetime"] == "2026-11-30T08:15:00.000Z"

    price = store.price("DE")
    assert price["ok"] is True
    assert price["price"] == 95.4 and price["unit"] == "EUR/MWh"
    assert price["currency"] == "EUR" and price["zone"] == "DE"
    assert price["datetime"] == "2026-11-30T08:00:00.000Z"
    urls = [call[0] for call in calls]
    assert urls[0] == "https://api.electricitymaps.com/v5/electricity-mix/actuals/latest?zone=DK-DK2"
    assert urls[1] == "https://api.electricitymaps.com/v5/day-ahead-price/actuals/latest?zone=DE"


def test_eia_region_endpoint_query_and_normalization(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"api.eia.gov/v2/electricity/rto/region-data/data": EIA_REGION})
    services = _services(tmp_path, eia_api_key="eia-secret-key")
    store = store_mod.GridStore(services, fetcher=fetch, clock=lambda: NOW)
    result = store.us_region(region_code="us48", metric="demand", limit=5)
    assert result["ok"] is True
    assert result["route"] == "electricity/rto/region-data"
    assert result["region"] == "US48" and result["metric"] == "demand"
    assert result["metric_code"] == "D" and result["unit"] == "MWh"
    assert result["total"] == 2 and result["count"] == 2
    first, second = result["observations"]
    assert first["period"] == "2027-01-02T08" and first["value"] == 425000
    assert first["unit"] == "MWh" and first["respondent_name"] == "United States Lower 48"
    assert first["type"] == "D" and first["type_name"] == "Demand"
    assert second["value"] == 424500
    assert "eia-secret-key" not in json.dumps(result)
    url, headers = calls[0]
    parsed = urllib.parse.urlsplit(url)
    assert parsed.scheme == "https" and parsed.netloc == "api.eia.gov"
    assert parsed.path == "/v2/electricity/rto/region-data/data/"
    query = urllib.parse.parse_qs(parsed.query)
    assert query["api_key"] == ["eia-secret-key"]
    assert query["frequency"] == ["hourly"]
    assert query["data[0]"] == ["value"]
    assert query["facets[respondent][]"] == ["US48"]
    assert query["facets[type][]"] == ["D"]
    assert query["sort[0][column]"] == ["period"]
    assert query["sort[0][direction]"] == ["desc"]
    assert query["length"] == ["5"]
    assert headers["User-Agent"].startswith("EvaGridPulse/0.1")

    forecast = store.us_region(region_code="CISO", metric="forecast", limit=3)
    assert forecast["metric_code"] == "DF"
    fq = urllib.parse.parse_qs(urllib.parse.urlsplit(calls[1][0]).query)
    assert fq["facets[respondent][]"] == ["CISO"]
    assert fq["facets[type][]"] == ["DF"]
    assert fq["length"] == ["3"]


def test_eia_empty_and_validation_errors(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path, eia_api_key="key")
    empty_fetch, _ = _fetcher({"api.eia.gov": {"response": {"total": 0, "data": []}}})
    empty_store = store_mod.GridStore(services, fetcher=empty_fetch)
    with pytest.raises(store_mod.GridError) as info:
        empty_store.us_region(region_code="US48")
    assert info.value.reason == "no_data"

    store = store_mod.GridStore(services, fetcher=lambda url, headers: {})
    with pytest.raises(store_mod.GridError) as bad_region:
        store.us_region(region_code="US 48!")
    assert bad_region.value.reason == "invalid_arguments"
    with pytest.raises(store_mod.GridError) as bad_metric:
        store.us_region(metric="price")
    assert bad_metric.value.reason == "invalid_arguments"

    em_store = store_mod.GridStore(
        _services(tmp_path, electricitymaps_auth_token="t"), fetcher=lambda url, headers: {}
    )
    with pytest.raises(store_mod.GridError) as bad_zone:
        em_store.intensity("bad zone!")
    assert bad_zone.value.reason == "invalid_arguments"


def test_upstream_error_redacts_key_and_url(tmp_path, monkeypatch):
    store_mod = submodule("store")

    def fake_urlopen(request, timeout=None):
        raise urllib.error.HTTPError(
            request.full_url,
            401,
            "Unauthorized",
            {},
            io.BytesIO(b'{"error":"invalid api key"}'),
        )

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    services = _services(tmp_path, eia_api_key="super-secret-eia-key")
    store = store_mod.GridStore(services)
    with pytest.raises(store_mod.GridError) as info:
        store.us_region()
    message = str(info.value)
    assert "HTTP 401" in message
    assert "super-secret-eia-key" not in message
    assert "api.eia.gov" not in message and "api_key" not in message


def test_default_urllib_path_offline(tmp_path, monkeypatch):
    store_mod = submodule("store")
    captured = {}

    def fake_urlopen(request, timeout=None):
        captured["url"] = request.full_url
        captured["headers"] = {
            key.lower(): value for key, value in request.header_items()
        }
        captured["timeout"] = timeout
        return _FakeResponse(INTENSITY)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    services = _services(
        tmp_path, electricitymaps_auth_token="tok", request_timeout_seconds=11
    )
    store = store_mod.GridStore(services, clock=lambda: NOW)
    result = store.intensity("DE")
    assert result["carbon_intensity"] == 129.47
    assert captured["url"] == "https://api.electricitymaps.com/v5/carbon-intensity/actuals/latest?zone=DE"
    assert captured["headers"]["auth-token"] == "tok"
    assert captured["headers"]["user-agent"].startswith("EvaGridPulse/0.1")
    assert captured["timeout"] == 11.0


def test_status_no_secret_leak(tmp_path):
    store_mod = submodule("store")
    plain = store_mod.GridStore(_services(tmp_path)).status()
    assert plain["ok"] is True and plain["providers"]["electricitymaps"]["configured"] is False
    assert plain["providers"]["eia"]["configured"] is False
    assert plain["providers"]["ieso"]["implemented"] is False
    configured = store_mod.GridStore(
        _services(
            tmp_path,
            electricitymaps_auth_token="em-token-secret",
            eia_api_key="eia-key-secret",
        )
    ).status()
    assert configured["providers"]["electricitymaps"]["configured"] is True
    assert configured["providers"]["eia"]["configured"] is True
    text = json.dumps(configured)
    assert "em-token-secret" not in text and "eia-key-secret" not in text


def test_cli_status_and_error_exit(tmp_path):
    module = load_package()
    services = _services(tmp_path)
    ctx = CliContext(plugin_id="grid-pulse", services=services)
    status_cmd = _cli_handler(module, "grid status")
    status_result = status_cmd(ctx, {})
    assert status_result.status == 0 and "Grid Pulse" in status_result.text

    intensity_cmd = _cli_handler(module, "grid intensity")
    missing_zone = intensity_cmd(ctx, {"zone": ""})
    assert missing_zone.status == 1 and "required" in missing_zone.text
    no_token = intensity_cmd(ctx, {"zone": "DE"})
    assert no_token.status == 1 and no_token.text.startswith("Error:")
    assert "electricitymaps_auth_token" in no_token.text

    us_cmd = _cli_handler(module, "grid us-region")
    no_key = us_cmd(
        ctx, {"region": "US48", "metric": "demand", "limit": 24}
    )
    assert no_key.status == 1 and no_key.text.startswith("Error:")
    assert "eia_api_key" in no_key.text
