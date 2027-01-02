"""Reef Watch: NOAA CRW ERDDAP snapping, parsing, tools and CLI (offline)."""
from __future__ import annotations

import json
import math
import urllib.error
import urllib.parse

import pytest
from hermes_sdk import CliContext, ToolError
from hermes_sdk.testing import FakeServices, TestHost

from reef_watch_test_support import ROOT, load_package, submodule

NOW = 1_800_000_000
UA_PREFIX = "EvaReefWatch/0.1"
LATEST_TIME = "2026-12-31T12:00:00Z"


def _baa_table(
    value,
    *,
    mask=0,
    include_mask=True,
    lat=18.475,
    lon=-66.125,
    time=LATEST_TIME,
):
    columns = ["time", "latitude", "longitude", "bleaching_alert_area"]
    row = [time, lat, lon, value]
    if include_mask:
        columns.append("mask")
        row.append(mask)
    return {
        "table": {
            "columnNames": columns,
            "columnTypes": ["String", "float", "float", "ubyte"]
            + (["ubyte"] if include_mask else []),
            "columnUnits": ["UTC", "degrees_north", "degrees_east", "stress_level"]
            + (["pixel_classification"] if include_mask else []),
            "rows": [row],
        }
    }


def _sst_table(value, *, mask=0, include_mask=True, lat=18.475, lon=-66.125,
               time=LATEST_TIME):
    columns = ["time", "latitude", "longitude", "sea_surface_temperature_anomaly"]
    row = [time, lat, lon, value]
    if include_mask:
        columns.append("mask")
        row.append(mask)
    return {
        "table": {
            "columnNames": columns,
            "columnTypes": ["String", "float", "float", "double"]
            + (["ubyte"] if include_mask else []),
            "columnUnits": ["UTC", "degrees_north", "degrees_east", "degree_C"]
            + (["pixel_classification"] if include_mask else []),
            "rows": [row],
        }
    }


BAA_SAN_JUAN = _baa_table(0)
BAA_FLORIDA = _baa_table(0, lat=24.575, lon=-81.775)
BAA_LAND = _baa_table(None, mask=1, lat=39.975, lon=-99.975)
SST_SAN_JUAN = _sst_table(1.6400000000000001)
SST_LAND = _sst_table(None, mask=1, lat=39.975, lon=-99.975)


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


def _cli_handler(module, name):
    for item in module.plugin.extensions:
        if getattr(item, "name", None) == name and hasattr(item, "callback"):
            return item.callback
    raise AssertionError(f"CLI command not found: {name}")


def test_manifest_tools_cli_and_config():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == sorted(
        ["reef_status", "reef_point", "reef_sst", "reef_legend"]
    )
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: reef-watch" in text
    assert "manifest_version: 2" in text
    assert "kind: standalone" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert "provides_hooks: []" in text and "provides_middleware: []" in text
    assert "request_timeout_seconds:" in text
    assert "erddap" in text and "research" in text
    cli_names = sorted(
        item.name
        for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == sorted(
        ["reef", "reef status", "reef point", "reef sst", "reef legend"]
    )


def test_grid_snapping():
    store_mod = submodule("store")
    assert store_mod.nearest_grid_cell(18.4655, -66.1057) == (18.475, -66.125)
    assert store_mod.nearest_grid_cell(24.555, -81.78) == (24.575, -81.775)
    assert store_mod.nearest_grid_cell(90.0, 180.0) == (89.975, -179.975)
    assert store_mod.nearest_grid_cell(-90.0, -180.0) == (-89.975, -179.975)
    assert store_mod.nearest_grid_cell(89.99, 179.99) == (89.975, 179.975)
    assert store_mod.nearest_grid_cell(-89.99, -179.99) == (-89.975, -179.975)

    for lat, lon in (
        (91.0, 0.0),
        (-91.0, 0.0),
        (0.0, 181.0),
        (0.0, -181.0),
        ("x", 0.0),
        (True, 0.0),
        (float("nan"), 0.0),
        (0.0, float("inf")),
    ):
        with pytest.raises(store_mod.ReefError) as info:
            store_mod.nearest_grid_cell(lat, lon)
        assert info.value.reason == "invalid_arguments"


def test_point_san_juan_and_florida_keys(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"noaacrwbaa7dDaily": BAA_SAN_JUAN})
    store = store_mod.ReefStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.point(18.4655, -66.1057)
    assert result["ok"] is True
    assert result["fetched_at"].endswith("Z")
    assert result["source"] == "NOAA Coral Reef Watch via NOAA CoastWatch ERDDAP"
    assert result["dataset"] == "noaacrwbaa7dDaily"
    assert result["variable"] == "bleaching_alert_area"
    assert result["lat"] == 18.4655 and result["lon"] == -66.1057
    assert result["grid_lat"] == 18.475 and result["grid_lon"] == -66.125
    assert result["grid_resolution_degrees"] == 0.05
    assert "Nearest 0.05-degree" in result["grid_note"]
    assert result["time"] == LATEST_TIME
    assert result["bleaching_alert_area"] == 0
    assert result["label"] == "No Stress" and result["known"] is True
    assert result["mask"] == 0 and result["pixel"] == "valid_water"
    assert result["data_available"] is True
    assert result["units"] == "stress_level"
    assert result["dataset_url"].endswith("/noaacrwbaa7dDaily.html")
    assert result["info_url"].endswith("/info/noaacrwbaa7dDaily/index.json")
    assert "NOAA Coral Reef Watch" in result["attribution"]
    assert "not a field survey" in result["caveat"]
    assert "7-day maximum composite" in result["note"]
    assert len(calls) == 1
    url, headers = calls[0]
    assert url.startswith(
        "https://coastwatch.noaa.gov/erddap/griddap/noaacrwbaa7dDaily.json?"
    )
    decoded = urllib.parse.unquote(url)
    assert "bleaching_alert_area[last][(18.475)][(-66.125)]" in decoded
    assert "mask[last][(18.475)][(-66.125)]" in decoded
    assert "%5Blast%5D" in url
    assert headers["User-Agent"].startswith(UA_PREFIX)
    assert headers["Accept"] == "application/json"
    assert result["source_url"] == url

    fetch, _ = _fetcher({"noaacrwbaa7dDaily": BAA_FLORIDA})
    store = store_mod.ReefStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    keys = store.point(24.555, -81.78)
    assert keys["grid_lat"] == 24.575 and keys["grid_lon"] == -81.775
    assert keys["bleaching_alert_area"] == 0
    decoded = urllib.parse.unquote(keys["source_url"])
    assert "[(24.575)][(-81.775)]" in decoded


def test_point_category_mapping_and_unknown_values(tmp_path):
    store_mod = submodule("store")
    expected = {
        0: "No Stress",
        1: "Bleaching Watch",
        2: "Bleaching Warning",
        3: "Bleaching Alert Level 1",
        4: "Bleaching Alert Level 2",
    }
    for value, label in expected.items():
        fetch, _ = _fetcher({"noaacrwbaa7dDaily": _baa_table(value)})
        store = store_mod.ReefStore(
            _services(tmp_path), fetcher=fetch, clock=lambda: NOW
        )
        result = store.point(18.4655, -66.1057)
        assert result["bleaching_alert_area"] == value
        assert result["label"] == label and result["known"] is True
        assert result["data_available"] is True

    # Value 5 is not defined by this dataset: raw value, unknown label, no guess.
    fetch, _ = _fetcher({"noaacrwbaa7dDaily": _baa_table(5)})
    store = store_mod.ReefStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    unknown = store.point(18.4655, -66.1057)
    assert unknown["bleaching_alert_area"] == 5
    assert unknown["label"] == "Unknown BAA value (5)"
    assert unknown["known"] is False
    assert unknown["data_available"] is True
    assert "outside the published 0-4 categories" in unknown["note"]

    fetch, _ = _fetcher({"noaacrwbaa7dDaily": _baa_table(3.5)})
    store = store_mod.ReefStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    fractional = store.point(18.4655, -66.1057)
    assert fractional["bleaching_alert_area"] == 3.5
    assert fractional["label"] == "Unknown BAA value (3.5)"
    assert fractional["known"] is False

    # Unsigned fill value 251 (signed -5) is treated as null.
    fetch, _ = _fetcher({"noaacrwbaa7dDaily": _baa_table(251)})
    store = store_mod.ReefStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    fill = store.point(18.4655, -66.1057)
    assert fill["bleaching_alert_area"] is None
    assert fill["label"] is None and fill["known"] is False
    assert fill["data_available"] is False
    assert fill["pixel"] == "valid_water"
    assert "No bleaching-alert value" in fill["note"]


def test_point_masks_land_ice_missing_and_no_mask_column(tmp_path):
    store_mod = submodule("store")
    for mask, pixel in ((1, "land"), (4, "ice"), (2, "missing")):
        fetch, _ = _fetcher({"noaacrwbaa7dDaily": _baa_table(None, mask=mask)})
        store = store_mod.ReefStore(
            _services(tmp_path), fetcher=fetch, clock=lambda: NOW
        )
        result = store.point(39.975, -99.975)
        assert result["bleaching_alert_area"] is None
        assert result["label"] is None and result["known"] is False
        assert result["mask"] == mask and result["pixel"] == pixel
        assert result["data_available"] is False
        assert pixel in result["note"]

    # No mask column: the numeric value is still returned honestly.
    fetch, _ = _fetcher(
        {"noaacrwbaa7dDaily": _baa_table(2, include_mask=False)}
    )
    store = store_mod.ReefStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    no_mask = store.point(18.4655, -66.1057)
    assert no_mask["mask"] is None and no_mask["pixel"] is None
    assert no_mask["bleaching_alert_area"] == 2
    assert no_mask["label"] == "Bleaching Warning"
    assert no_mask["data_available"] is True

    # Unknown mask code with a numeric value suppresses the value.
    fetch, _ = _fetcher({"noaacrwbaa7dDaily": _baa_table(4, mask=9)})
    store = store_mod.ReefStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    unknown_mask = store.point(18.4655, -66.1057)
    assert unknown_mask["mask"] == 9 and unknown_mask["pixel"] == "unknown"
    assert unknown_mask["bleaching_alert_area"] is None
    assert unknown_mask["data_available"] is False


def test_point_bad_payloads_and_coordinates(tmp_path):
    store_mod = submodule("store")

    def store_for(payload):
        fetch, _ = _fetcher({"noaacrwbaa7dDaily": payload})
        return store_mod.ReefStore(
            _services(tmp_path), fetcher=fetch, clock=lambda: NOW
        )

    bad_payloads = [
        [],
        {"no_table": True},
        {"table": []},
        {"table": {"columnNames": ["time"], "rows": []}},
        {"table": {"columnNames": ["time", "latitude", "longitude", "bleaching_alert_area"], "rows": []}},
        _baa_table(None, time=None),
        _baa_table("not-a-number"),
        _baa_table(True),
        _baa_table(0, mask="bad"),
        _baa_table(0, mask=1.5),
    ]
    for payload in bad_payloads:
        with pytest.raises(store_mod.ReefError) as info:
            store_for(payload).point(18.4655, -66.1057)
        assert info.value.reason == "bad_upstream_response"

    def never_fetch(url, headers):
        raise AssertionError("invalid coordinates must be rejected before fetch")

    store = store_mod.ReefStore(
        _services(tmp_path), fetcher=never_fetch, clock=lambda: NOW
    )
    for lat, lon in (
        (91.0, 0.0),
        (0.0, 181.0),
        ("x", 0.0),
        (float("nan"), 0.0),
        (True, 0.0),
    ):
        with pytest.raises(store_mod.ReefError) as info:
            store.point(lat, lon)
        assert info.value.reason == "invalid_arguments"

    fetch, _ = _fetcher({"noaacrwbaa7dDaily": RuntimeError("down")})
    store = store_mod.ReefStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    with pytest.raises(store_mod.ReefError) as info:
        store.point(18.4655, -66.1057)
    assert info.value.reason == "network"


def test_sst_point_land_fill_and_errors(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"noaacrwsstanomalyDaily": SST_SAN_JUAN})
    store = store_mod.ReefStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.sst(18.4655, -66.1057)
    assert result["ok"] is True
    assert result["dataset"] == "noaacrwsstanomalyDaily"
    assert result["variable"] == "sea_surface_temperature_anomaly"
    assert result["lat"] == 18.4655 and result["lon"] == -66.1057
    assert result["grid_lat"] == 18.475 and result["grid_lon"] == -66.125
    assert result["time"] == LATEST_TIME
    assert result["sst_anomaly_c"] == pytest.approx(1.64)
    assert result["units"] == "degree_C"
    assert result["mask"] == 0 and result["pixel"] == "valid_water"
    assert result["data_available"] is True
    assert result["dataset_url"].endswith("/noaacrwsstanomalyDaily.html")
    assert "not a bleaching alert category" in result["note"]
    assert len(calls) == 1
    url, headers = calls[0]
    assert url.startswith(
        "https://coastwatch.noaa.gov/erddap/griddap/noaacrwsstanomalyDaily.json?"
    )
    decoded = urllib.parse.unquote(url)
    assert "sea_surface_temperature_anomaly[last][(18.475)][(-66.125)]" in decoded
    assert "mask[last][(18.475)][(-66.125)]" in decoded
    assert headers["User-Agent"].startswith(UA_PREFIX)

    fetch, _ = _fetcher({"noaacrwsstanomalyDaily": SST_LAND})
    store = store_mod.ReefStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    land = store.sst(39.975, -99.975)
    assert land["sst_anomaly_c"] is None
    assert land["mask"] == 1 and land["pixel"] == "land"
    assert land["data_available"] is False
    assert "land" in land["note"]

    fetch, _ = _fetcher({"noaacrwsstanomalyDaily": _sst_table(-327.68)})
    store = store_mod.ReefStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    fill = store.sst(18.4655, -66.1057)
    assert fill["sst_anomaly_c"] is None
    assert fill["data_available"] is False
    assert fill["pixel"] == "valid_water"

    fetch, _ = _fetcher({"noaacrwsstanomalyDaily": _sst_table("bad")})
    store = store_mod.ReefStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    with pytest.raises(store_mod.ReefError) as info:
        store.sst(18.4655, -66.1057)
    assert info.value.reason == "bad_upstream_response"

    bad_sst = _sst_table(1.0)
    bad_sst["table"]["columnNames"] = ["time", "latitude", "longitude", "mask"]
    bad_sst["table"]["rows"] = [[LATEST_TIME, 18.475, -66.125, 0]]
    fetch, _ = _fetcher({"noaacrwsstanomalyDaily": bad_sst})
    store = store_mod.ReefStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    with pytest.raises(store_mod.ReefError) as info:
        store.sst(18.4655, -66.1057)
    assert info.value.reason == "bad_upstream_response"


def test_status_and_legend_offline(tmp_path):
    store_mod = submodule("store")

    def boom(*args, **kwargs):
        raise AssertionError("static tools must not make a network request")

    store = store_mod.ReefStore(_services(tmp_path), fetcher=boom, clock=lambda: NOW)
    status = store.status()
    assert status["ok"] is True and status["plugin"] == "reef-watch"
    source = status["source"]
    assert source["keyless"] is True and source["requires_key"] is False
    assert source["verified_live"] == "2027-01-02"
    baa = source["datasets"]["bleaching_alert_area"]
    sst = source["datasets"]["sst_anomaly"]
    assert baa["dataset_id"] == "noaacrwbaa7dDaily"
    assert baa["variable"] == "bleaching_alert_area"
    assert baa["value_range"] == [0, 4]
    assert baa["time_coverage_end"] == LATEST_TIME
    assert sst["dataset_id"] == "noaacrwsstanomalyDaily"
    assert sst["variable"] == "sea_surface_temperature_anomaly"
    assert sst["units"] == "degree_C"
    assert status["grid"]["resolution_degrees"] == 0.05
    assert status["grid"]["lat_range"] == [-89.975, 89.975]
    assert status["grid"]["lon_range"] == [-179.975, 179.975]
    assert status["grid"]["lat_points"] == 3600
    assert status["grid"]["lon_points"] == 7200
    assert status["limits"]["request_timeout_seconds"] == 25
    probe = source["live_probe_2027_01_02"]
    assert probe["san_juan"]["bleaching_alert_area"] == 0
    assert probe["san_juan"]["sst_anomaly_c"] == 1.64
    assert probe["global_latest_subsample"]["max"] == 4
    caveats = " ".join(status["caveats"])
    assert "not a field survey" in caveats
    assert "Unofficial for navigation" in caveats
    assert "CoralWatch" in caveats

    legend = store.legend()
    assert legend["ok"] is True
    assert legend["dataset"] == "noaacrwbaa7dDaily"
    values = [item["value"] for item in legend["dataset_categories"]]
    labels = [item["label"] for item in legend["dataset_categories"]]
    assert values == [0, 1, 2, 3, 4]
    assert labels == [
        "No Stress",
        "Bleaching Watch",
        "Bleaching Warning",
        "Bleaching Alert Level 1",
        "Bleaching Alert Level 2",
    ]
    assert [item["value"] for item in legend["mask_categories"]] == [0, 1, 2, 4]
    assert "Unknown BAA value" in legend["unknown_handling"]
    scale = legend["noaa_2023_scale"]
    assert len(scale["scale"]) == 8
    by_label = {item["label"]: item for item in scale["scale"]}
    assert by_label["Bleaching Alert Level 3"]["condition"] == (
        "HotSpot >= 1 and 12 <= DHW < 16"
    )
    assert by_label["Bleaching Alert Level 5"]["condition"] == (
        "HotSpot >= 1 and 20 <= DHW"
    )
    assert "does not map 5 to Alert Level 3" in scale["mismatch_note"]
    assert legend["links"]["coralwatch"] == "https://coralwatch.org/"


def test_tool_handlers_return_toolerror(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    services = _services(tmp_path)

    # Schema validation happens before the handler runs.
    with pytest.raises(Exception):
        tools_mod.ReefPointParams(lat=91.0, lon=0.0)
    with pytest.raises(Exception):
        tools_mod.ReefPointParams(lat=0.0, lon=181.0)
    with pytest.raises(Exception):
        tools_mod.ReefPointParams(lat=0.0)
    with pytest.raises(Exception):
        tools_mod.ReefPointParams(lat="18.4", lon=-66.1)
    with pytest.raises(Exception):
        tools_mod.ReefPointParams(lat=18.4, lon=-66.1, extra="x")

    def boom_point(self, lat, lon):
        raise store_mod.ReefError(
            "NOAA ERDDAP (bleaching_alert_area): HTTP 500", reason="http"
        )

    monkeypatch.setattr(store_mod.ReefStore, "point", boom_point)
    failed_point = tools_mod.point(
        services, tools_mod.ReefPointParams(lat=18.4655, lon=-66.1057)
    )
    assert isinstance(failed_point, ToolError)
    assert failed_point.details["reason"] == "http"
    assert "HTTP 500" in failed_point.message

    def boom_sst(self, lat, lon):
        raise store_mod.ReefError(
            "NOAA ERDDAP (sea_surface_temperature_anomaly): HTTP 503",
            reason="http",
        )

    monkeypatch.setattr(store_mod.ReefStore, "sst", boom_sst)
    failed_sst = tools_mod.sst(
        services, tools_mod.ReefPointParams(lat=18.4655, lon=-66.1057)
    )
    assert isinstance(failed_sst, ToolError)
    assert failed_sst.details["reason"] == "http"

    def boom_generic(self, *a, **k):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(store_mod.ReefStore, "status", boom_generic)
    monkeypatch.setattr(store_mod.ReefStore, "legend", boom_generic)
    failed_status = tools_mod.status(services)
    failed_legend = tools_mod.legend(services)
    assert isinstance(failed_status, ToolError)
    assert failed_status.details["reason"] == "error"
    assert isinstance(failed_legend, ToolError)
    assert failed_legend.details["reason"] == "error"

    monkeypatch.setattr(
        store_mod.ReefStore, "status", lambda self: {"ok": True, "plugin": "reef-watch"}
    )
    monkeypatch.setattr(
        store_mod.ReefStore, "legend", lambda self: {"ok": True, "plugin": "reef-watch"}
    )
    monkeypatch.setattr(
        store_mod.ReefStore,
        "point",
        lambda self, lat, lon: {"ok": True, "lat": lat, "lon": lon},
    )
    monkeypatch.setattr(
        store_mod.ReefStore,
        "sst",
        lambda self, lat, lon: {"ok": True, "lat": lat, "lon": lon},
    )
    assert tools_mod.status(services)["ok"] is True
    assert tools_mod.legend(services)["ok"] is True
    assert tools_mod.point(
        services, tools_mod.ReefPointParams(lat=18.0, lon=-66.0)
    )["lat"] == 18.0
    assert tools_mod.sst(
        services, tools_mod.ReefPointParams(lat=18.0, lon=-66.0)
    )["lon"] == -66.0


def test_default_urllib_path_and_error_mapping(tmp_path, monkeypatch):
    store_mod = submodule("store")
    captured = []

    def fake_urlopen(request, timeout=None):
        url = request.full_url
        captured.append(
            {
                "url": url,
                "headers": {k.lower(): v for k, v in request.header_items()},
                "timeout": timeout,
            }
        )
        if "noaacrwbaa7dDaily" in url:
            return _FakeResponse(BAA_SAN_JUAN)
        if "noaacrwsstanomalyDaily" in url:
            return _FakeResponse(SST_SAN_JUAN)
        raise AssertionError(f"unexpected URL: {url}")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    services = _services(tmp_path, request_timeout_seconds=9)
    store = store_mod.ReefStore(services, clock=lambda: NOW)
    baa = store.point(18.4655, -66.1057)
    sst = store.sst(18.4655, -66.1057)
    assert baa["label"] == "No Stress"
    assert sst["sst_anomaly_c"] == pytest.approx(1.64)
    assert len(captured) == 2
    assert captured[0]["url"].startswith(
        "https://coastwatch.noaa.gov/erddap/griddap/noaacrwbaa7dDaily.json?"
    )
    assert captured[1]["url"].startswith(
        "https://coastwatch.noaa.gov/erddap/griddap/noaacrwsstanomalyDaily.json?"
    )
    assert captured[0]["headers"]["user-agent"].startswith(UA_PREFIX)
    assert captured[0]["headers"]["accept"] == "application/json"
    assert captured[0]["timeout"] == 9.0
    assert captured[1]["timeout"] == 9.0

    def http_error(request, timeout=None):
        raise urllib.error.HTTPError(request.full_url, 500, "Server Error", {}, None)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", http_error)
    with pytest.raises(store_mod.ReefError) as info:
        store.point(18.4655, -66.1057)
    assert info.value.reason == "http" and "HTTP 500" in str(info.value)

    def url_error(request, timeout=None):
        raise urllib.error.URLError("dns failure")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", url_error)
    with pytest.raises(store_mod.ReefError) as info:
        store.point(18.4655, -66.1057)
    assert info.value.reason == "network"

    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(b"<html>not json</html>"),
    )
    with pytest.raises(store_mod.ReefError) as info:
        store.point(18.4655, -66.1057)
    assert info.value.reason == "bad_upstream_response"

    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(b""),
    )
    with pytest.raises(store_mod.ReefError) as info:
        store.point(18.4655, -66.1057)
    assert info.value.reason == "bad_upstream_response"

    monkeypatch.setattr(store_mod, "MAX_BODY_BYTES", 10)
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(b"x" * 20),
    )
    with pytest.raises(store_mod.ReefError) as info:
        store.point(18.4655, -66.1057)
    assert info.value.reason == "too_large"


def test_fetcher_accepts_json_bytes_and_strings(tmp_path):
    store_mod = submodule("store")
    for payload in (json.dumps(BAA_SAN_JUAN).encode("utf-8"), json.dumps(BAA_SAN_JUAN)):
        fetch, _ = _fetcher({"noaacrwbaa7dDaily": payload})
        store = store_mod.ReefStore(
            _services(tmp_path), fetcher=fetch, clock=lambda: NOW
        )
        result = store.point(18.4655, -66.1057)
        assert result["bleaching_alert_area"] == 0
        assert result["label"] == "No Stress"


def test_cli_status_point_sst_legend_and_errors(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    services = _services(tmp_path)
    ctx = CliContext(plugin_id="reef-watch", services=services)

    status_cmd = _cli_handler(module, "reef status")
    status_text = status_cmd(ctx, {"json": False})
    assert status_text.status == 0 and "Reef Watch" in status_text.text
    status_json = status_cmd(ctx, {"json": True})
    assert status_json.status == 0
    assert json.loads(status_json.text)["plugin"] == "reef-watch"

    legend_cmd = _cli_handler(module, "reef legend")
    legend_text = legend_cmd(ctx, {"json": False})
    assert legend_text.status == 0
    assert "Bleaching Alert Level 2" in legend_text.text
    assert "unknown values" in legend_text.text
    legend_json = legend_cmd(ctx, {"json": True})
    parsed_legend = json.loads(legend_json.text)
    assert len(parsed_legend["dataset_categories"]) == 5

    point_cmd = _cli_handler(module, "reef point")
    missing = point_cmd(ctx, {"lat": None, "lon": -66.1057, "json": False})
    assert missing.status == 1 and missing.text.startswith("✗ ")
    assert "required" in missing.text
    out_of_range = point_cmd(ctx, {"lat": 91.0, "lon": -66.1057, "json": False})
    assert out_of_range.status == 1 and out_of_range.text.startswith("✗ ")

    fetch, _ = _fetcher({"noaacrwbaa7dDaily": BAA_SAN_JUAN})
    point_result = store_mod.ReefStore(
        services, fetcher=fetch, clock=lambda: NOW
    ).point(18.4655, -66.1057)
    monkeypatch.setattr(
        store_mod.ReefStore, "point", lambda self, lat, lon: point_result
    )
    point_text = point_cmd(
        ctx, {"lat": 18.4655, "lon": -66.1057, "json": False}
    )
    assert point_text.status == 0
    assert "Reef point: 18.4655, -66.1057 (grid 18.475, -66.125)" in point_text.text
    assert "Bleaching Alert Area: 0 (No Stress)" in point_text.text
    point_json = point_cmd(
        ctx, {"lat": 18.4655, "lon": -66.1057, "json": True}
    )
    assert json.loads(point_json.text)["bleaching_alert_area"] == 0

    def failed_point(self, lat, lon):
        raise store_mod.ReefError(
            "NOAA ERDDAP (bleaching_alert_area): HTTP 500", reason="http"
        )

    monkeypatch.setattr(store_mod.ReefStore, "point", failed_point)
    failed = point_cmd(
        ctx, {"lat": 18.4655, "lon": -66.1057, "json": False}
    )
    assert failed.status == 1 and failed.text.startswith("✗ ")
    assert "HTTP 500" in failed.text

    sst_cmd = _cli_handler(module, "reef sst")
    missing_sst = sst_cmd(ctx, {"lat": 18.4655, "lon": None, "json": False})
    assert missing_sst.status == 1 and missing_sst.text.startswith("✗ ")

    fetch, _ = _fetcher({"noaacrwsstanomalyDaily": SST_SAN_JUAN})
    sst_result = store_mod.ReefStore(
        services, fetcher=fetch, clock=lambda: NOW
    ).sst(18.4655, -66.1057)
    monkeypatch.setattr(
        store_mod.ReefStore, "sst", lambda self, lat, lon: sst_result
    )
    sst_text = sst_cmd(ctx, {"lat": 18.4655, "lon": -66.1057, "json": False})
    assert sst_text.status == 0
    assert "Reef SST anomaly: 18.4655, -66.1057" in sst_text.text
    assert "1.64 degree_C" in sst_text.text
    sst_json = sst_cmd(ctx, {"lat": 18.4655, "lon": -66.1057, "json": True})
    assert json.loads(sst_json.text)["sst_anomaly_c"] == pytest.approx(1.64)


def test_testhost_cli_argument_parsing(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    fakes = FakeServices(profile_home=tmp_path)
    with TestHost(module.plugin, services=fakes, plugin_id="reef-watch") as host:
        root = host.run_command("reef", [])
        assert root.status == 0 and "Usage: eva reef" in root.text
        status = host.run_command("reef status", ["--json"])
        assert status.status == 0
        assert json.loads(status.text)["plugin"] == "reef-watch"

        point_result = {
            "ok": True,
            "lat": 18.4655,
            "lon": -66.1057,
            "grid_lat": 18.475,
            "grid_lon": -66.125,
            "time": LATEST_TIME,
            "bleaching_alert_area": 0,
            "label": "No Stress",
            "known": True,
            "pixel": "valid_water",
            "note": "test",
        }
        monkeypatch.setattr(
            store_mod.ReefStore, "point", lambda self, lat, lon: point_result
        )
        parsed = host.run_command(
            "reef point", {"lat": 18.4655, "lon": -66.1057, "json": True}
        )
        assert parsed.status == 0
        assert json.loads(parsed.text)["grid_lat"] == 18.475

        missing = host.run_command("reef point", {"json": True})
        assert missing.status == 1 and missing.text.startswith("✗ ")
