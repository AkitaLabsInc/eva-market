"""Fuel Desk: EIA v2 queries, key handling/redaction, tools and CLI (offline)."""
from __future__ import annotations

import gzip
import io
import json
import urllib.error
import urllib.parse

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from fuel_desk_test_support import ROOT, load_package, submodule

USER_AGENT = "Eva Fuel Desk/0.1 (contact@example.invalid)"
KEY = "test-eia-key-0123456789"
ENV_KEY = "env-eia-key-9876543210"
DATA_URL = "https://api.eia.gov/v2/petroleum/pri/gnd/data/"

EXPECTED_SERIES = {
    ("regular", "us"): "EMM_EPMR_PTE_NUS_DPG",
    ("regular", "east_coast"): "EMM_EPMR_PTE_R10_DPG",
    ("regular", "midwest"): "EMM_EPMR_PTE_R20_DPG",
    ("regular", "gulf_coast"): "EMM_EPMR_PTE_R30_DPG",
    ("regular", "rocky_mountain"): "EMM_EPMR_PTE_R40_DPG",
    ("regular", "west_coast"): "EMM_EPMR_PTE_R50_DPG",
    ("midgrade", "us"): "EMM_EPMM_PTE_NUS_DPG",
    ("midgrade", "east_coast"): "EMM_EPMM_PTE_R10_DPG",
    ("midgrade", "midwest"): "EMM_EPMM_PTE_R20_DPG",
    ("midgrade", "gulf_coast"): "EMM_EPMM_PTE_R30_DPG",
    ("midgrade", "rocky_mountain"): "EMM_EPMM_PTE_R40_DPG",
    ("midgrade", "west_coast"): "EMM_EPMM_PTE_R50_DPG",
    ("premium", "us"): "EMM_EPMP_PTE_NUS_DPG",
    ("premium", "east_coast"): "EMM_EPMP_PTE_R10_DPG",
    ("premium", "midwest"): "EMM_EPMP_PTE_R20_DPG",
    ("premium", "gulf_coast"): "EMM_EPMP_PTE_R30_DPG",
    ("premium", "rocky_mountain"): "EMM_EPMP_PTE_R40_DPG",
    ("premium", "west_coast"): "EMM_EPMP_PTE_R50_DPG",
    ("diesel", "us"): "EMD_EPD2D_PTE_NUS_DPG",
    ("diesel", "east_coast"): "EMD_EPD2D_PTE_R10_DPG",
    ("diesel", "midwest"): "EMD_EPD2D_PTE_R20_DPG",
    ("diesel", "gulf_coast"): "EMD_EPD2D_PTE_R30_DPG",
    ("diesel", "rocky_mountain"): "EMD_EPD2D_PTE_R40_DPG",
    ("diesel", "west_coast"): "EMD_EPD2D_PTE_R50_DPG",
}

LATEST_VALUES = {
    "us": 3.318,
    "east_coast": 3.261,
    "midwest": 3.046,
    "gulf_coast": 2.902,
    "rocky_mountain": 3.042,
    "west_coast": 4.424,
}


@pytest.fixture(autouse=True)
def _no_eia_env(monkeypatch):
    monkeypatch.delenv("EIA_API_KEY", raising=False)


# -- helpers --------------------------------------------------------------------


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _host(tmp_path, **settings):
    return TestHost(
        load_package().plugin,
        services=FakeServices(profile_home=tmp_path, settings=settings),
        plugin_id="fuel-desk",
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

    def fetch(method, url, headers, data):
        calls.append({
            "method": method,
            "url": url,
            "headers": {str(k).lower(): str(v) for k, v in (headers or {}).items()},
            "data": data,
        })
        for marker, value in routes.items():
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
        for marker, value in routes.items():
            if marker in url:
                if isinstance(value, Exception):
                    raise value
                if callable(value):
                    return _FakeResponse(value(request))
                if isinstance(value, tuple) and len(value) == 3:
                    status, headers, payload = value
                    if status >= 400:
                        raise urllib.error.HTTPError(
                            url, status, "error", headers, io.BytesIO(_bytes(payload))
                        )
                    return _FakeResponse(payload, headers=headers, status=status)
                return _FakeResponse(value)
        raise AssertionError(f"unexpected URL: {url}")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    return captured


def _row(
    series="EMM_EPMR_PTE_NUS_DPG",
    period="2026-12-28",
    value="3.318",
    description="U.S. Regular All Formulations Retail Gasoline Prices (Dollars per Gallon)",
):
    return {
        "period": period,
        "duoarea": "NUS",
        "area-name": "U.S.",
        "product": "EPMR",
        "product-name": "Regular Gasoline",
        "process": "PTE",
        "process-name": "Retail Sales",
        "series": series,
        "series-description": description,
        "value": value,
        "units": "$/GAL",
    }


def _payload(rows, **extra):
    body = {
        "warnings": [],
        "response": {
            "total": str(len(rows)),
            "dateFormat": "YYYY-MM-DD",
            "frequency": "weekly",
            "data": rows,
        },
        "apiVersion": "2.1.14",
    }
    body.update(extra)
    return body


def _regions_rows(fuel="regular", period="2026-12-28", values=None):
    store_mod = submodule("store")
    values = values if values is not None else LATEST_VALUES
    rows = []
    for region, value in values.items():
        sid = store_mod.series_id(fuel, region)
        rows.append(
            _row(
                series=sid,
                period=period,
                value=f"{value:.3f}",
                description=f"{store_mod.REGIONS[region]['label']} series",
            )
        )
    return rows


def _query(url):
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)


def _eia_route(request):
    """Answer both single-series price queries and the six-series regions query."""
    facets = _query(request.full_url).get("facets[series][]", [])
    if len(facets) > 1:
        return _payload(_regions_rows("regular"))
    sid = facets[0] if facets else "EMM_EPMR_PTE_NUS_DPG"
    return _payload([_row(series=sid)])


# -- manifest / registration ----------------------------------------------------


def test_manifest_tools_cli_and_config():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == ["fuel_prices", "fuel_regions", "fuel_status"]
    assert all(tool.toolset == "fuel-desk" for tool in module.plugin.tools)

    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: fuel-desk" in text
    assert "label: Fuel Desk" in text
    assert "kind: standalone" in text
    assert "manifest_version: 2" in text
    assert "author: Akita Labs" in text
    assert "license: MIT" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert "provides_hooks: []" in text and "provides_middleware: []" in text
    assert "  eia_api_key:" in text
    assert "  - name: EIA_API_KEY" in text
    assert "  request_timeout_seconds:" in text
    assert "api.eia.gov/v2/petroleum/pri/gnd/data/" in text
    assert "https://www.eia.gov/opendata/register.php" in text
    assert "2027-01-02" in text
    assert "no telemetry" in text.lower()
    assert "canadian" in text.lower()

    cli_names = sorted(
        item.name
        for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == ["fuel", "fuel prices", "fuel regions", "fuel status"]


# -- status / key config --------------------------------------------------------


def test_status_offline_without_key(tmp_path):
    store_mod = submodule("store")
    called = []

    def fetch(*args, **kwargs):
        called.append(args)
        raise AssertionError("status must not use the network")

    services = _services(tmp_path, request_timeout_seconds=9)
    result = store_mod.FuelStore(services, fetcher=fetch).status()
    assert called == []
    assert result["ok"] is True
    assert result["plugin"] == "fuel-desk"
    assert result["version"] == "0.1.0"
    assert result["key_configured"] is False
    assert result["key_source"] is None
    assert result["key_setting"] == "eia_api_key"
    assert result["key_env"] == "EIA_API_KEY"
    assert result["signup_url"] == "https://www.eia.gov/opendata/register.php"
    assert result["docs_url"] == "https://www.eia.gov/opendata/"
    assert result["unit"] == "$/gal"
    assert result["frequency"] == "weekly"
    assert result["timeout_seconds"] == 9.0
    assert [fuel["fuel"] for fuel in result["fuels"]] == ["regular", "midgrade", "premium", "diesel"]
    assert [region["region"] for region in result["regions"]] == [
        "us", "east_coast", "midwest", "gulf_coast", "rocky_mountain", "west_coast",
    ]
    assert result["regions"][0]["series_id_regular"] == "EMM_EPMR_PTE_NUS_DPG"
    assert result["regions"][5]["series_id_regular"] == "EMM_EPMR_PTE_R50_DPG"
    assert result["source"]["data_url"] == DATA_URL
    assert "API_KEY_MISSING" in result["source"]["verified"]
    assert "DEMO_KEY" in result["demo_key_note"]
    assert "Canada" in result["canada_note"] or "Canadian" in result["canada_note"]
    caveats = " ".join(result["caveats"]).lower()
    assert "survey averages" in caveats
    assert "not station prices" in caveats
    assert "canadian" in caveats
    assert "demo_key" in caveats
    assert "2027-01-02" in " ".join(result["notes"])
    assert "api.eia.gov" in " ".join(result["notes"])


def test_status_reports_key_source_without_leaking_key(tmp_path, monkeypatch):
    store_mod = submodule("store")

    from_settings = store_mod.FuelStore(_services(tmp_path, eia_api_key=KEY)).status()
    assert from_settings["key_configured"] is True
    assert from_settings["key_source"] == "settings"
    assert KEY not in json.dumps(from_settings)

    monkeypatch.setenv("EIA_API_KEY", ENV_KEY)
    from_env = store_mod.FuelStore(_services(tmp_path)).status()
    assert from_env["key_configured"] is True
    assert from_env["key_source"] == "env"
    assert ENV_KEY not in json.dumps(from_env)

    # A whitespace-only setting falls through to the environment.
    blank = store_mod.FuelStore(_services(tmp_path, eia_api_key="   ")).status()
    assert blank["key_source"] == "env"

    # The setting wins when both are present.
    both = store_mod.FuelStore(_services(tmp_path, eia_api_key=KEY)).status()
    assert both["key_source"] == "settings"
    assert KEY not in json.dumps(both)


# -- series mapping -------------------------------------------------------------


def test_series_ids_cover_all_verified_fuel_region_pairs():
    store_mod = submodule("store")
    assert len(EXPECTED_SERIES) == 24
    for (fuel, region), expected in EXPECTED_SERIES.items():
        assert store_mod.series_id(fuel, region) == expected


# -- prices ---------------------------------------------------------------------


def test_prices_default_regular_us_and_request_params(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"petroleum/pri/gnd/data": _payload([_row()])})
    store = store_mod.FuelStore(_services(tmp_path, eia_api_key=KEY), fetcher=fetch)

    result = store.prices()
    assert len(calls) == 1
    call = calls[0]
    assert call["method"] == "GET"
    assert call["url"].startswith(DATA_URL + "?")
    assert call["url"].startswith("https://")
    params = _query(call["url"])
    assert params["api_key"] == [KEY]
    assert params["frequency"] == ["weekly"]
    assert params["data[0]"] == ["value"]
    assert params["facets[series][]"] == ["EMM_EPMR_PTE_NUS_DPG"]
    assert params["sort[0][column]"] == ["period"]
    assert params["sort[0][direction]"] == ["desc"]
    assert params["length"] == ["1"]
    assert call["headers"]["user-agent"] == USER_AGENT
    assert call["headers"]["accept"] == "application/json"

    assert result["ok"] is True
    assert result["fuel"] == "regular"
    assert result["fuel_label"] == "Regular gasoline"
    assert result["region"] == "us"
    assert result["region_name"] == "United States"
    assert result["padd"] == "U.S."
    assert result["unit"] == "$/gal"
    assert result["frequency"] == "weekly"
    assert result["series_id"] == "EMM_EPMR_PTE_NUS_DPG"
    assert result["series_description"].startswith("U.S. Regular All Formulations")
    assert result["weeks"] == 1
    assert result["count"] == 1
    assert result["points"] == [
        {"period": "2026-12-28", "value": 3.318, "series_id": "EMM_EPMR_PTE_NUS_DPG"}
    ]
    assert result["latest"] == result["points"][0]
    assert result["period"] == "2026-12-28" and result["value"] == 3.318
    assert result["source"] == "EIA API v2"
    assert result["note"]
    assert KEY not in json.dumps(result)


def test_prices_weeks_newest_first_filters_and_dedupes(tmp_path):
    store_mod = submodule("store")
    rows = [
        _row(period="2026-12-21", value="3.250"),
        _row(period="2026-12-28", value="3.318"),
        _row(period="2026-12-28", value="9.999"),  # duplicate period — first kept
        _row(period="2026-12-14", value=None),  # missing value — skipped
        _row(series="EMM_EPMP_PTE_NUS_DPG", period="2026-12-28", value="4.356"),  # other series
        "not-a-row",
    ]
    fetch, calls = _fetcher({"petroleum/pri/gnd/data": _payload(rows)})
    store = store_mod.FuelStore(_services(tmp_path, eia_api_key=KEY), fetcher=fetch)

    result = store.prices(fuel="regular", region="us", weeks=5)
    assert _query(calls[0]["url"])["length"] == ["5"]
    assert result["weeks"] == 5
    assert result["count"] == 2
    assert [point["period"] for point in result["points"]] == ["2026-12-28", "2026-12-21"]
    assert result["points"][0]["value"] == 3.318
    assert result["latest"]["period"] == "2026-12-28"
    assert all(point["series_id"] == "EMM_EPMR_PTE_NUS_DPG" for point in result["points"])

    limited = store.prices(weeks=1)
    assert limited["count"] == 1 and limited["latest"]["period"] == "2026-12-28"


def test_prices_fuel_region_case_insensitive_and_series_ids(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"petroleum/pri/gnd/data": _payload([_row(series="EMD_EPD2D_PTE_R50_DPG", value="4.900")])})
    store = store_mod.FuelStore(_services(tmp_path, eia_api_key=KEY), fetcher=fetch)

    result = store.prices(fuel=" DIESEL ", region="West_Coast")
    assert result["fuel"] == "diesel"
    assert result["fuel_label"] == "No 2 diesel"
    assert result["region"] == "west_coast"
    assert result["series_id"] == "EMD_EPD2D_PTE_R50_DPG"
    assert _query(calls[0]["url"])["facets[series][]"] == ["EMD_EPD2D_PTE_R50_DPG"]
    assert result["latest"]["value"] == 4.9

    fetch2, calls2 = _fetcher({"petroleum/pri/gnd/data": _payload([_row(series="EMM_EPMP_PTE_R20_DPG", value="4.1")])})
    store2 = store_mod.FuelStore(_services(tmp_path, eia_api_key=KEY), fetcher=fetch2)
    premium = store2.prices("premium", "midwest", 2)
    assert premium["series_id"] == "EMM_EPMP_PTE_R20_DPG"
    assert _query(calls2[0]["url"])["facets[series][]"] == ["EMM_EPMP_PTE_R20_DPG"]


def test_prices_validation_errors(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"petroleum/pri/gnd/data": _payload([_row()])})
    store = store_mod.FuelStore(_services(tmp_path, eia_api_key=KEY), fetcher=fetch)

    with pytest.raises(store_mod.FuelError) as excinfo:
        store.prices(fuel="jet")
    assert excinfo.value.reason == "invalid_fuel"
    assert "regular" in str(excinfo.value)

    with pytest.raises(store_mod.FuelError) as excinfo:
        store.prices(region="mars")
    assert excinfo.value.reason == "invalid_region"
    assert "east_coast" in str(excinfo.value)

    for bad in (0, -1, 13, 1.5, "many"):
        with pytest.raises(store_mod.FuelError) as excinfo:
            store.prices(weeks=bad)
        assert excinfo.value.reason == "invalid_weeks", bad
    assert calls == []  # validation runs before the network


def test_missing_key_returns_toolerror_with_signup_link(tmp_path):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    fetch, calls = _fetcher({"petroleum/pri/gnd/data": _payload([_row()])})
    services = _services(tmp_path)
    store = store_mod.FuelStore(services)

    with pytest.raises(store_mod.FuelError) as excinfo:
        store.prices()
    assert excinfo.value.reason == "missing_key"
    assert excinfo.value.signup_url == "https://www.eia.gov/opendata/register.php"
    assert "https://www.eia.gov/opendata/register.php" in str(excinfo.value)

    prices_error = tools_mod.prices(services, tools_mod.FuelPricesParams())
    assert isinstance(prices_error, ToolError)
    assert prices_error.details["reason"] == "missing_key"
    assert prices_error.details["signup_url"] == "https://www.eia.gov/opendata/register.php"
    assert "EIA API key required" in prices_error.message

    regions_error = tools_mod.regions(services, tools_mod.FuelRegionsParams())
    assert isinstance(regions_error, ToolError)
    assert regions_error.details["reason"] == "missing_key"

    with pytest.raises(store_mod.FuelError) as excinfo:
        store.regions("diesel")
    assert excinfo.value.reason == "missing_key"
    assert calls == []


def test_prices_no_data_and_non_matching_rows(tmp_path):
    store_mod = submodule("store")
    fetch, _ = _fetcher({"petroleum/pri/gnd/data": _payload([])})
    store = store_mod.FuelStore(_services(tmp_path, eia_api_key=KEY), fetcher=fetch)
    with pytest.raises(store_mod.FuelError) as excinfo:
        store.prices()
    assert excinfo.value.reason == "no_data"
    assert "EMM_EPMR_PTE_NUS_DPG" in str(excinfo.value)

    fetch2, _ = _fetcher({"petroleum/pri/gnd/data": _payload([_row(series="OTHER_SERIES", value="1.0")])})
    store2 = store_mod.FuelStore(_services(tmp_path, eia_api_key=KEY), fetcher=fetch2)
    with pytest.raises(store_mod.FuelError) as excinfo:
        store2.prices()
    assert excinfo.value.reason == "no_data"

    fetch3, _ = _fetcher({"petroleum/pri/gnd/data": _payload([_row(value=None)])})
    store3 = store_mod.FuelStore(_services(tmp_path, eia_api_key=KEY), fetcher=fetch3)
    with pytest.raises(store_mod.FuelError) as excinfo:
        store3.prices(weeks=3)
    assert excinfo.value.reason == "no_data"


# -- HTTP / payload errors + redaction ------------------------------------------


def test_http_and_payload_errors_map_to_reasons(tmp_path):
    store_mod = submodule("store")

    def run(value):
        fetch, _ = _fetcher({"petroleum/pri/gnd/data": value})
        return store_mod.FuelStore(_services(tmp_path, eia_api_key=KEY), fetcher=fetch)

    with pytest.raises(store_mod.FuelError) as excinfo:
        run((403, {}, {"error": {"code": "API_KEY_MISSING", "message": "No api_key was supplied."}})).prices()
    assert excinfo.value.reason == "missing_key"
    assert excinfo.value.signup_url == "https://www.eia.gov/opendata/register.php"

    with pytest.raises(store_mod.FuelError) as excinfo:
        run((403, {}, {"error": {"code": "API_KEY_INVALID", "message": "Invalid API key."}})).prices()
    assert excinfo.value.reason == "invalid_key"
    assert "API_KEY_INVALID" in str(excinfo.value)

    with pytest.raises(store_mod.FuelError) as excinfo:
        run((401, {}, {"error": {"code": "API_KEY_INVALID", "message": "nope"}})).prices()
    assert excinfo.value.reason == "invalid_key"

    with pytest.raises(store_mod.FuelError) as excinfo:
        run((429, {}, {"error": {"code": "OVER_RATE_LIMIT", "message": "You have exceeded your rate limit."}})).prices()
    assert excinfo.value.reason == "rate_limited"
    assert "DEMO_KEY" in str(excinfo.value)

    for status, reason in ((500, "http"), (502, "http"), (400, "bad_request"), (404, "not_found")):
        with pytest.raises(store_mod.FuelError) as excinfo:
            run((status, {}, {"error": {"code": "X", "message": "boom"}})).prices()
        assert excinfo.value.reason == reason, status
        assert excinfo.value.status == status

    with pytest.raises(store_mod.FuelError) as excinfo:
        run("not json").prices()
    assert excinfo.value.reason == "bad_upstream_response"

    with pytest.raises(store_mod.FuelError) as excinfo:
        run({"response": {}}).prices()
    assert excinfo.value.reason == "bad_upstream_response"

    with pytest.raises(store_mod.FuelError) as excinfo:
        run({"response": {"data": "nope"}}).prices()
    assert excinfo.value.reason == "bad_upstream_response"

    with pytest.raises(store_mod.FuelError) as excinfo:
        run({"error": {"code": "OVER_RATE_LIMIT", "message": "slow down"}}).prices()
    assert excinfo.value.reason == "rate_limited"

    with pytest.raises(store_mod.FuelError) as excinfo:
        run(OSError("offline")).prices()
    assert excinfo.value.reason == "network"


def test_gzip_encoded_response_is_accepted(tmp_path):
    store_mod = submodule("store")
    raw = gzip.compress(_bytes(_payload([_row()])))
    fetch, _ = _fetcher({"petroleum/pri/gnd/data": raw})
    store = store_mod.FuelStore(_services(tmp_path, eia_api_key=KEY), fetcher=fetch)
    result = store.prices()
    assert result["latest"]["value"] == 3.318


def test_api_key_is_redacted_from_errors_and_toolerror(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    body = {
        "error": {
            "code": "API_KEY_INVALID",
            "message": f"Invalid api_key {KEY} supplied for this request",
        }
    }
    # Intercept urlopen so the test stays offline for both the store and the tool handler.
    _patch_urlopen(monkeypatch, {"petroleum/pri/gnd/data": (403, {}, body)})
    services = _services(tmp_path, eia_api_key=KEY)
    store = store_mod.FuelStore(services)

    with pytest.raises(store_mod.FuelError) as excinfo:
        store.prices()
    assert excinfo.value.reason == "invalid_key"
    assert KEY not in str(excinfo.value)
    assert "[redacted]" in str(excinfo.value)

    result = tools_mod.prices(services, tools_mod.FuelPricesParams())
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "invalid_key"
    assert KEY not in result.message
    assert KEY not in json.dumps(result.details)
    assert "[redacted]" in result.message


def test_generic_exception_in_transport_is_redacted(tmp_path):
    store_mod = submodule("store")
    fetch, _ = _fetcher({"petroleum/pri/gnd/data": RuntimeError(f"boom {KEY}")})
    store = store_mod.FuelStore(_services(tmp_path, eia_api_key=KEY), fetcher=fetch)
    with pytest.raises(store_mod.FuelError) as excinfo:
        store.prices()
    assert excinfo.value.reason == "network"
    assert KEY not in str(excinfo.value)


# -- regions --------------------------------------------------------------------


def test_regions_latest_per_region_and_request_facets(tmp_path):
    store_mod = submodule("store")
    rows = _regions_rows("regular")
    rows.append(_row(series="EMM_EPMR_PTE_NUS_DPG", period="2026-12-21", value="3.100"))
    rows.append(_row(series="NOT_OURS", period="2026-12-28", value="9.999"))
    fetch, calls = _fetcher({"petroleum/pri/gnd/data": _payload(rows)})
    store = store_mod.FuelStore(_services(tmp_path, eia_api_key=KEY), fetcher=fetch)

    result = store.regions()
    assert len(calls) == 1
    params = _query(calls[0]["url"])
    expected_sids = [EXPECTED_SERIES[("regular", region)] for region in LATEST_VALUES]
    assert params["facets[series][]"] == expected_sids
    assert params["length"] == ["36"]
    assert params["frequency"] == ["weekly"]
    assert params["data[0]"] == ["value"]
    assert params["api_key"] == [KEY]

    assert result["ok"] is True
    assert result["fuel"] == "regular"
    assert result["unit"] == "$/gal"
    assert result["count"] == 6
    assert result["missing"] == []
    assert result["latest_period"] == "2026-12-28"
    assert [entry["region"] for entry in result["regions"]] == list(LATEST_VALUES)
    for entry in result["regions"]:
        assert entry["value"] == LATEST_VALUES[entry["region"]]
        assert entry["period"] == "2026-12-28"
        assert entry["series_id"] == EXPECTED_SERIES[("regular", entry["region"])]
        assert entry["padd"]
    assert result["regions"][0]["name"] == "United States"
    assert result["regions"][5]["name"] == "West Coast (PADD 5)"
    assert KEY not in json.dumps(result)


def test_regions_diesel_uses_diesel_series_and_picks_newest_per_series(tmp_path):
    store_mod = submodule("store")
    rows = _regions_rows(
        "diesel", period="2026-12-21", values={"us": 4.700, "east_coast": 4.500}
    )
    rows.append(
        _row(series="EMD_EPD2D_PTE_R10_DPG", period="2026-12-21", value="4.550")
    )
    rows.append(
        _row(series="EMD_EPD2D_PTE_R10_DPG", period="2026-12-28", value="4.611")
    )
    fetch, calls = _fetcher({"petroleum/pri/gnd/data": _payload(rows)})
    store = store_mod.FuelStore(_services(tmp_path, eia_api_key=KEY), fetcher=fetch)

    result = store.regions("diesel")
    facets = _query(calls[0]["url"])["facets[series][]"]
    assert all(sid.startswith("EMD_EPD2D_PTE_") for sid in facets)
    assert len(facets) == 6
    assert result["fuel"] == "diesel"
    assert result["fuel_label"] == "No 2 diesel"
    assert result["count"] == 2
    assert result["missing"] == ["midwest", "gulf_coast", "rocky_mountain", "west_coast"]
    east = [entry for entry in result["regions"] if entry["region"] == "east_coast"][0]
    assert east["period"] == "2026-12-28"
    assert east["value"] == 4.611


def test_regions_no_data_and_invalid_fuel(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"petroleum/pri/gnd/data": _payload([])})
    store = store_mod.FuelStore(_services(tmp_path, eia_api_key=KEY), fetcher=fetch)

    with pytest.raises(store_mod.FuelError) as excinfo:
        store.regions("regular")
    assert excinfo.value.reason == "no_data"

    with pytest.raises(store_mod.FuelError) as excinfo:
        store.regions("kerosene")
    assert excinfo.value.reason == "invalid_fuel"
    assert len(calls) == 1  # only the valid call reached the network


# -- transport ------------------------------------------------------------------


def test_urlopen_transport_timeout_user_agent_and_http_errors(tmp_path, monkeypatch):
    store_mod = submodule("store")
    captured = _patch_urlopen(monkeypatch, {"petroleum/pri/gnd/data": _payload([_row()])})
    services = _services(tmp_path, eia_api_key=KEY, request_timeout_seconds=12)
    store = store_mod.FuelStore(services)
    result = store.prices()
    assert result["latest"]["value"] == 3.318

    call = captured[0]
    assert call["url"].startswith(DATA_URL + "?")
    assert call["method"] == "GET"
    assert call["timeout"] == 12.0
    assert call["headers"]["user-agent"] == USER_AGENT
    assert call["headers"]["accept"] == "application/json"
    assert _query(call["url"])["api_key"] == [KEY]

    monkeypatch.undo()
    _patch_urlopen(
        monkeypatch,
        {
            "petroleum/pri/gnd/data": (
                429,
                {},
                {"error": {"code": "OVER_RATE_LIMIT", "message": "slow down"}},
            )
        },
    )
    store = store_mod.FuelStore(_services(tmp_path, eia_api_key=KEY))
    with pytest.raises(store_mod.FuelError) as excinfo:
        store.prices()
    assert excinfo.value.reason == "rate_limited"

    monkeypatch.undo()
    _patch_urlopen(
        monkeypatch,
        {
            "petroleum/pri/gnd/data": (
                403,
                {},
                {"error": {"code": "API_KEY_MISSING", "message": "No api_key was supplied."}},
            )
        },
    )
    store = store_mod.FuelStore(_services(tmp_path, eia_api_key=KEY))
    with pytest.raises(store_mod.FuelError) as excinfo:
        store.prices()
    assert excinfo.value.reason == "missing_key"

    monkeypatch.undo()
    _patch_urlopen(
        monkeypatch,
        {
            "petroleum/pri/gnd/data": urllib.error.HTTPError(
                DATA_URL, 500, "Server Error", {}, io.BytesIO(b'{"error":{"code":"X"}}')
            )
        },
    )
    store = store_mod.FuelStore(_services(tmp_path, eia_api_key=KEY))
    with pytest.raises(store_mod.FuelError) as excinfo:
        store.prices()
    assert excinfo.value.reason == "http" and excinfo.value.status == 500

    monkeypatch.undo()
    _patch_urlopen(monkeypatch, {"petroleum/pri/gnd/data": urllib.error.URLError("offline")})
    store = store_mod.FuelStore(_services(tmp_path, eia_api_key=KEY))
    with pytest.raises(store_mod.FuelError) as excinfo:
        store.prices()
    assert excinfo.value.reason == "network"


def test_timeout_setting_is_clamped(tmp_path):
    store_mod = submodule("store")
    assert store_mod.FuelStore(_services(tmp_path, request_timeout_seconds=9999)).status()["timeout_seconds"] == 120.0
    assert store_mod.FuelStore(_services(tmp_path, request_timeout_seconds=0)).status()["timeout_seconds"] == 1.0
    assert store_mod.FuelStore(_services(tmp_path, request_timeout_seconds="x")).status()["timeout_seconds"] == 15.0


# -- tool handlers --------------------------------------------------------------


def test_tool_handlers_network_paths(tmp_path, monkeypatch):
    tools_mod = submodule("tools")
    _patch_urlopen(monkeypatch, {"petroleum/pri/gnd/data": _eia_route})
    services = _services(tmp_path, eia_api_key=KEY)

    status = tools_mod.status(services)
    assert status["ok"] is True and status["key_configured"] is True

    prices = tools_mod.prices(services, tools_mod.FuelPricesParams())
    assert isinstance(prices, dict) and prices["latest"]["value"] == 3.318

    regions = tools_mod.regions(services, tools_mod.FuelRegionsParams(fuel="regular"))
    assert isinstance(regions, dict) and regions["count"] == 6

    bad_fuel = tools_mod.prices(services, tools_mod.FuelPricesParams(fuel="rocket"))
    assert isinstance(bad_fuel, ToolError)
    assert bad_fuel.details["reason"] == "invalid_fuel"

    bad_weeks = tools_mod.prices(services, tools_mod.FuelPricesParams(weeks=99))
    assert isinstance(bad_weeks, ToolError)
    assert bad_weeks.details["reason"] == "invalid_weeks"

    bad_region = tools_mod.regions(services, tools_mod.FuelRegionsParams(fuel="nope"))
    assert isinstance(bad_region, ToolError)
    assert bad_region.details["reason"] == "invalid_fuel"


def test_tool_schemas_are_strict(tmp_path):
    host = _host(tmp_path)
    with host:
        with pytest.raises(ArgumentError):
            host.call_tool("fuel_prices", {"bogus": 1})
        with pytest.raises(ArgumentError):
            host.call_tool("fuel_prices", {"weeks": "two"})
        with pytest.raises(ArgumentError):
            host.call_tool("fuel_regions", {"unknown": True})

        status = host.call_tool("fuel_status", {})
        assert status["ok"] is True and status["key_configured"] is False

        missing = host.call_tool("fuel_prices", {})
        assert isinstance(missing, ToolError)
        assert missing.details["reason"] == "missing_key"
        assert missing.details["signup_url"] == "https://www.eia.gov/opendata/register.php"


# -- CLI ------------------------------------------------------------------------


def test_cli_status_prices_regions_and_failures(tmp_path, monkeypatch):
    _patch_urlopen(monkeypatch, {"petroleum/pri/gnd/data": _eia_route})
    host = _host(tmp_path, eia_api_key=KEY)
    with host:
        root = host.run_command("fuel")
        assert root.status == 0
        assert "eva fuel prices" in root.text
        assert "register.php" in root.text

        status_text = host.run_command("fuel status")
        assert status_text.status == 0
        assert "Fuel Desk 0.1.0" in status_text.text
        assert "key configured (settings)" in status_text.text
        assert KEY not in status_text.text
        assert "regional" in status_text.text.lower()

        status_json = host.run_command("fuel status", ["--json"])
        assert status_json.status == 0
        payload = json.loads(status_json.text)
        assert payload["plugin"] == "fuel-desk"
        assert payload["key_source"] == "settings"
        assert KEY not in status_json.text

        prices_text = host.run_command("fuel prices")
        assert prices_text.status == 0
        assert "Regular gasoline" in prices_text.text
        assert "$3.318/gal" in prices_text.text
        assert "2026-12-28" in prices_text.text

        prices_json = host.run_command("fuel prices", ["--fuel", "diesel", "--region", "west_coast", "--weeks", "3", "--json"])
        assert prices_json.status == 0
        prices = json.loads(prices_json.text)
        assert prices["series_id"] == "EMD_EPD2D_PTE_R50_DPG"
        assert prices["latest"]["value"] == 3.318
        assert KEY not in prices_json.text

        regions_text = host.run_command("fuel regions")
        assert regions_text.status == 0
        assert "United States" in regions_text.text
        assert "West Coast (PADD 5)" in regions_text.text
        assert "$4.424/gal" in regions_text.text

        regions_json = host.run_command("fuel regions", ["--fuel", "regular", "--json"])
        assert regions_json.status == 0
        regions = json.loads(regions_json.text)
        assert regions["count"] == 6 and regions["fuel"] == "regular"

        bad_weeks = host.run_command("fuel prices", ["--weeks", "13"])
        assert bad_weeks.status == 1
        assert bad_weeks.text.startswith("✗")
        assert "weeks" in bad_weeks.text

        # argparse rejects choices for the CLI with a non-zero exit.
        with pytest.raises((SystemExit, Exception)):
            host.run_command("fuel regions", ["--fuel", "rocket"])


def test_cli_missing_key_and_redaction(tmp_path):
    host = _host(tmp_path)
    with host:
        missing = host.run_command("fuel prices")
        assert missing.status == 1
        assert missing.text.startswith("✗")
        assert "EIA API key required" in missing.text
        assert "register.php" in missing.text

        missing_json = host.run_command("fuel regions", ["--json"])
        assert missing_json.status == 1
        assert missing_json.text.startswith("✗")


def test_cli_does_not_print_key_on_error(tmp_path, monkeypatch):
    body = {
        "error": {
            "code": "API_KEY_INVALID",
            "message": f"Invalid api_key {KEY} supplied",
        }
    }
    _patch_urlopen(monkeypatch, {"petroleum/pri/gnd/data": (403, {}, body)})
    host = _host(tmp_path, eia_api_key=KEY)
    with host:
        failed = host.run_command("fuel prices")
        assert failed.status == 1
        assert failed.text.startswith("✗")
        assert KEY not in failed.text
        assert "[redacted]" in failed.text
