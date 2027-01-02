"""Climate Desk: NASA POWER daily, monthly, climatology and CLI (offline)."""
from __future__ import annotations

import copy
import gzip
import io
import json
import urllib.error
import urllib.parse
from datetime import date

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from climate_desk_test_support import ROOT, load_package, submodule

FIXTURES = ROOT / "tests" / "fixtures"
USER_AGENT = "Eva Climate Desk/0.1 (contact@example.invalid)"

DAY_KEYS_FULL = {
    "date",
    "tmean_c",
    "tmax_c",
    "tmin_c",
    "precip_mm",
    "humidity_pct",
    "wind_ms",
}

MONTH_KEYS_FULL = {
    "month",
    "tmean_c",
    "tmax_extreme_c",
    "tmin_extreme_c",
    "precip_mm",
    "precip_mm_per_day",
    "humidity_pct",
    "wind_ms",
}


def _fixture(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _host(tmp_path, **settings):
    return TestHost(
        load_package().plugin,
        services=FakeServices(profile_home=tmp_path, settings=settings),
        plugin_id="climate-desk",
    )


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
    def __init__(self, payload=None, *, raw: bytes | None = None):
        self._body = raw if raw is not None else json.dumps(payload).encode("utf-8")

    def read(self, size=-1):
        return self._body if size is None or size < 0 else self._body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _freeze_today(monkeypatch, store_mod, value=date(2027, 1, 2)):
    monkeypatch.setattr(store_mod, "_utc_today", lambda: value)


def test_manifest_tools_cli_and_config():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == [
        "climate_daily",
        "climate_monthly",
        "climate_normals",
        "climate_status",
    ]
    assert all(tool.toolset == "climate-desk" for tool in module.plugin.tools)

    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: climate-desk" in text
    assert "label: Climate Desk" in text
    assert "kind: standalone" in text
    assert "manifest_version: 2" in text
    assert "author: Akita Labs" in text
    assert "license: MIT" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert "provides_hooks: []" in text and "provides_middleware: []" in text
    assert "  request_timeout_seconds:" in text
    assert "power.larc.nasa.gov" in text
    assert "0.5°" in text and "0.625°" in text
    assert "no api key" in text.lower()
    assert "telemetry" in text.lower()
    assert "geocoding" in text.lower()
    assert "tmax_extreme_c" in text

    cli_names = sorted(
        item.name
        for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == [
        "climate",
        "climate daily",
        "climate monthly",
        "climate normals",
        "climate status",
    ]
    assert not any(name.startswith("climate-desk") for name in cli_names)


def test_status_reports_sources_resolution_and_caveats_without_network(tmp_path):
    store_mod = submodule("store")
    called = []
    services = _services(tmp_path, request_timeout_seconds=45)
    store = store_mod.ClimateStore(
        services, fetcher=lambda url, headers: called.append(url)
    )
    result = store.status()
    assert called == []

    assert result["ok"] is True
    assert result["plugin"] == "climate-desk"
    assert result["version"] == "0.1.0"
    assert result["keyless"] is True
    assert result["verified_on"] == "2027-01-02"
    assert result["timeout_seconds"] == 45.0
    assert result["settings"] == {"request_timeout_seconds": 45.0}
    assert (
        result["sources"]["daily"]["endpoint"]
        == "https://power.larc.nasa.gov/api/temporal/daily/point"
    )
    assert (
        result["sources"]["monthly"]["endpoint"]
        == "https://power.larc.nasa.gov/api/temporal/monthly/point"
    )
    assert (
        result["sources"]["climatology"]["endpoint"]
        == "https://power.larc.nasa.gov/api/temporal/climatology/point"
    )
    assert "0.5°" in result["resolution"]["meteorology"]
    assert "0.625°" in result["resolution"]["meteorology"]
    assert "MERRA-2" in result["resolution"]["meteorology"]
    assert "2 day" in result["latency"] or "2-day" in result["latency"]
    assert "2–3 months" in result["latency"] or "2-3 months" in result["latency"]
    assert result["limits"]["daily_days_max"] == 366
    assert result["limits"]["daily_default_days"] == 30
    assert result["limits"]["monthly_years_max"] == 10
    assert result["limits"]["normals_years_max"] == 30
    assert result["limits"]["response_bytes_max"] == 4 * 1024 * 1024
    assert set(result["parameters"]) == {
        "T2M",
        "T2M_MAX",
        "T2M_MIN",
        "PRECTOTCORR",
        "RH2M",
        "WS2M",
    }
    assert result["parameters"]["T2M"]["field_daily"] == "tmean_c"
    assert result["parameters"]["T2M_MAX"]["field_monthly"] == "tmax_extreme_c"
    assert result["parameters"]["T2M_MIN"]["field_normals"] == "tmin_extreme_c"
    assert result["parameters"]["PRECTOTCORR"]["field_daily"] == "precip_mm"
    assert result["parameters"]["PRECTOTCORR"]["field_monthly"] == "precip_mm_per_day"
    assert result["parameters"]["RH2M"]["units"] == "%"
    assert result["parameters"]["WS2M"]["units"] == "m/s"
    assert "MIT" in result["licence"]["code"]
    caveats = " ".join(result["caveats"]).lower()
    assert "reanalysis" in caveats and "not station" in caveats
    assert "not a forecast" in caveats
    assert "tmax_extreme_c" in caveats
    assert "fill" in caveats
    notes = " ".join(result["notes"]).lower()
    assert "verified live 2027-01-02" in notes
    assert "1991-2020" in notes
    assert "geocoding is not included" in notes
    assert "no api key" in notes
    assert "power.larc.nasa.gov" in notes


def test_settings_clamp_to_documented_range(tmp_path):
    store_mod = submodule("store")
    status = store_mod.ClimateStore(
        _services(tmp_path, request_timeout_seconds=999)
    ).status()
    assert status["timeout_seconds"] == 120.0
    status = store_mod.ClimateStore(
        _services(tmp_path, request_timeout_seconds=0)
    ).status()
    assert status["timeout_seconds"] == 1.0


def test_daily_normalizes_live_shape(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"/daily/point": _fixture("daily_response.json")})
    services = _services(tmp_path)
    result = store_mod.ClimateStore(services, fetcher=fetch).daily(
        43.6532, -79.3832, start_date="2026-01-01", end_date="2026-01-05"
    )

    assert result["ok"] is True
    assert result["plugin"] == "climate-desk"
    assert result["lat"] == 43.6532 and result["lon"] == -79.3832
    assert result["start_date"] == "2026-01-01"
    assert result["end_date"] == "2026-01-05"
    assert result["parameters"] == [
        "T2M",
        "T2M_MAX",
        "T2M_MIN",
        "PRECTOTCORR",
        "RH2M",
        "WS2M",
    ]
    assert result["source"] == "NASA POWER"
    assert result["upstream_sources"] == ["MERRA2", "POWER"]
    assert result["time_standard"] == "UTC"
    assert result["verified_on"] == "2027-01-02"
    assert result["grid_cell"] == {
        "lat": 43.653,
        "lon": -79.383,
        "elevation_m": 98.64,
    }
    days = result["days"]
    assert len(days) == 5
    assert set(days[0]) == DAY_KEYS_FULL
    assert days[0] == {
        "date": "2026-01-01",
        "tmean_c": -6.25,
        "tmax_c": -2.77,
        "tmin_c": -8.22,
        "precip_mm": 0.47,
        "humidity_pct": 82.18,
        "wind_ms": 7.22,
    }
    assert days[4]["date"] == "2026-01-05"
    assert days[4]["tmax_c"] == 2.78

    summary = result["summary"]
    assert summary["days"] == 5
    assert summary["requested_days"] == 5
    assert summary["days_with_data"] == 5
    assert summary["missing_days"] == 0
    assert summary["tmax_avg"] == -0.72
    assert summary["tmin_avg"] == -4.97
    assert summary["tmean_avg"] == -3.27
    assert summary["precip_total_mm"] == 5.45
    assert summary["precip_days"] == 5
    assert summary["humidity_avg"] == 80.74
    assert summary["wind_avg"] == 5.94
    assert result["summary_units"] == {
        "tmax_avg": "C",
        "tmin_avg": "C",
        "tmean_avg": "C",
        "precip_total_mm": "mm",
        "humidity_avg": "%",
        "wind_avg": "m/s",
    }
    assert result["missing_dates"] == []
    assert set(result["field_notes"]) == DAY_KEYS_FULL - {"date"}

    url, headers = calls[0]
    parsed = urllib.parse.urlparse(url)
    assert parsed.scheme == "https"
    assert parsed.netloc == "power.larc.nasa.gov"
    assert parsed.path == "/api/temporal/daily/point"
    query = urllib.parse.parse_qs(parsed.query)
    assert query == {
        "parameters": ["T2M,T2M_MAX,T2M_MIN,PRECTOTCORR,RH2M,WS2M"],
        "community": ["RE"],
        "longitude": ["-79.3832"],
        "latitude": ["43.6532"],
        "start": ["20260101"],
        "end": ["20260105"],
        "format": ["JSON"],
        "time-standard": ["UTC"],
    }
    assert headers["User-Agent"] == USER_AGENT
    assert headers["Accept"] == "application/json"


def test_daily_parameters_subset_and_fill_values(tmp_path):
    store_mod = submodule("store")
    payload = _fixture("daily_response.json")
    # One partial day (only T2M present), one all-fill day.
    for code in payload["properties"]["parameter"]:
        payload["properties"]["parameter"][code]["20260104"] = -999.0
    payload["properties"]["parameter"]["T2M"]["20260104"] = -1.83
    for code in payload["properties"]["parameter"]:
        payload["properties"]["parameter"][code]["20260105"] = -999.0

    fetch, calls = _fetcher({"/daily/point": payload})
    store = store_mod.ClimateStore(_services(tmp_path), fetcher=fetch)
    result = store.daily(
        43.6532,
        -79.3832,
        start_date="2026-01-01",
        end_date="2026-01-05",
        parameters="T2M, PRECTOTCORR",
    )

    assert result["parameters"] == ["T2M", "PRECTOTCORR"]
    assert all(set(day) == {"date", "tmean_c", "precip_mm"} for day in result["days"])
    # 20260104 has T2M but fill precip; 20260105 is all fill.
    day4 = result["days"][3]
    assert day4["tmean_c"] == -1.83
    assert day4["precip_mm"] is None
    day5 = result["days"][4]
    assert day5["tmean_c"] is None and day5["precip_mm"] is None
    summary = result["summary"]
    assert summary["days"] == 5
    assert summary["days_with_data"] == 4
    assert summary["missing_days"] == 1
    assert summary["tmean_avg"] == round((-6.25 - 4.38 - 3.17 - 1.83) / 4, 2)
    assert "tmax_avg" not in summary
    assert "wind_avg" not in summary
    assert summary["precip_days"] == 3
    assert summary["precip_total_mm"] == round(0.47 + 1.34 + 0.53, 2)
    assert result["missing_dates"] == ["2026-01-05"]
    query = urllib.parse.parse_qs(urllib.parse.urlparse(calls[0][0]).query)
    assert query["parameters"] == ["T2M,PRECTOTCORR"]

    # Lowercase, list and duplicate parameters normalize.
    result = store.daily(
        43.6532,
        -79.3832,
        start_date="2026-01-01",
        end_date="2026-01-01",
        parameters=["t2m", "T2M", "ws2m"],
    )
    assert result["parameters"] == ["T2M", "WS2M"]
    query = urllib.parse.parse_qs(urllib.parse.urlparse(calls[-1][0]).query)
    assert query["parameters"] == ["T2M,WS2M"]


def test_daily_default_last_30_days_and_date_validation(tmp_path, monkeypatch):
    store_mod = submodule("store")
    _freeze_today(monkeypatch, store_mod, date(2027, 1, 2))
    fetch, calls = _fetcher({"/daily/point": _fixture("daily_response.json")})
    store = store_mod.ClimateStore(_services(tmp_path), fetcher=fetch)

    result = store.daily(43.6532, -79.3832, parameters="T2M")
    assert result["start_date"] == "2026-12-04"
    assert result["end_date"] == "2027-01-02"
    assert result["summary"]["requested_days"] == 30
    assert result["summary"]["days"] == 30
    query = urllib.parse.parse_qs(urllib.parse.urlparse(calls[0][0]).query)
    assert query["start"] == ["20261204"] and query["end"] == ["20270102"]

    cases = [
        ({"start_date": "2026-1-1", "end_date": "2026-01-02"}, "invalid_date"),
        ({"start_date": "2026-02-30", "end_date": "2026-03-01"}, "invalid_date"),
        ({"start_date": "2026-01-01"}, "invalid_date"),
        ({"end_date": "2026-01-02"}, "invalid_date"),
        ({"start_date": "2026-01-05", "end_date": "2026-01-01"}, "invalid_range"),
        ({"start_date": "1980-12-31", "end_date": "1981-01-01"}, "invalid_date"),
        ({"start_date": "2027-01-03", "end_date": "2027-01-04"}, "invalid_date"),
        ({"start_date": "2025-01-01", "end_date": "2026-01-02"}, "invalid_range"),
        ({"start_date": "2025-01-01", "end_date": "2026-01-01"}, None),
    ]
    for kwargs, reason in cases:
        if reason is None:
            # Exactly 366 days is allowed.
            result = store.daily(43.6532, -79.3832, parameters="T2M", **kwargs)
            assert result["summary"]["requested_days"] == 366
            continue
        with pytest.raises(store_mod.ClimateError) as excinfo:
            store.daily(43.6532, -79.3832, parameters="T2M", **kwargs)
        assert excinfo.value.reason == reason

    # Coordinates and parameters validate before any fetch.
    for kwargs, reason in [
        ({"lat": 91, "lon": 0}, "invalid_coordinate"),
        ({"lat": 0, "lon": 181}, "invalid_coordinate"),
        ({"lat": "north", "lon": 0}, "invalid_coordinate"),
        ({"lat": 43, "lon": -79, "parameters": "T2M,NOPE"}, "invalid_parameters"),
        ({"lat": 43, "lon": -79, "parameters": ""}, "invalid_parameters"),
        ({"lat": 43, "lon": -79, "parameters": []}, "invalid_parameters"),
        ({"lat": 43, "lon": -79, "parameters": ["T2M", 3]}, "invalid_parameters"),
    ]:
        with pytest.raises(store_mod.ClimateError) as excinfo:
            store.daily(**kwargs)
        assert excinfo.value.reason == reason


def test_monthly_normalizes_live_shape(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"/monthly/point": _fixture("monthly_response.json")})
    services = _services(tmp_path)
    result = store_mod.ClimateStore(services, fetcher=fetch).monthly(
        43.6532, -79.3832, year=2025
    )

    assert result["ok"] is True
    assert result["start_year"] == 2025 and result["end_year"] == 2025
    assert result["source"] == "NASA POWER"
    assert result["time_standard"] == "UTC"
    assert result["upstream_sources"] == ["MERRA2", "POWER"]
    months = result["months"]
    assert len(months) == 12
    assert [m["month"] for m in months] == [f"2025-{m:02d}" for m in range(1, 13)]
    assert set(months[0]) == MONTH_KEYS_FULL
    assert months[0] == {
        "month": "2025-01",
        "tmean_c": -2.83,
        "tmax_extreme_c": 3.98,
        "tmin_extreme_c": -12.29,
        "precip_mm": 21.39,
        "precip_mm_per_day": 0.69,
        "humidity_pct": 81.47,
        "wind_ms": 6.78,
    }
    assert months[6]["month"] == "2025-07"
    assert months[6]["tmean_c"] == 24.05
    assert months[6]["tmax_extreme_c"] == 31.37
    assert months[6]["tmin_extreme_c"] == 16.25
    assert "tmax_c" not in months[0] and "tmin_c" not in months[0]

    annual = result["annual"]
    assert len(annual) == 1
    assert annual[0] == {
        "year": "2025",
        "tmean_c": 9.76,
        "tmax_extreme_c": 31.37,
        "tmin_extreme_c": -12.29,
        "precip_mm": 543.85,
        "precip_mm_per_day": 1.49,
        "humidity_pct": 75.27,
        "wind_ms": 4.47,
    }
    assert result["summary"] == {
        "months": 12,
        "months_with_data": 12,
        "missing_months": 0,
    }
    assert "tmax_extreme_c" in result["field_notes"]
    assert "extreme" in result["field_notes"]["tmax_extreme_c"].lower()
    assert "202513" not in [m["month"] for m in months]

    url, _headers = calls[0]
    parsed = urllib.parse.urlparse(url)
    assert parsed.scheme == "https" and parsed.netloc == "power.larc.nasa.gov"
    assert parsed.path == "/api/temporal/monthly/point"
    query = urllib.parse.parse_qs(parsed.query)
    assert query["start"] == ["2025"] and query["end"] == ["2025"]
    assert query["community"] == ["RE"]
    assert query["longitude"] == ["-79.3832"]
    assert query["latitude"] == ["43.6532"]
    assert query["time-standard"] == ["UTC"]
    assert query["format"] == ["JSON"]
    assert "T2M,T2M_MAX" in query["parameters"][0]


def test_monthly_fill_year_and_defaults(tmp_path, monkeypatch):
    store_mod = submodule("store")
    _freeze_today(monkeypatch, store_mod, date(2027, 1, 2))
    payload = _fixture("monthly_response.json")
    # Turn the 2025 fixture into a partial 2026 year.
    parameter = payload["properties"]["parameter"]
    for code in list(parameter):
        rebuilt = {}
        for key, value in parameter[code].items():
            if key == "202513":
                rebuilt["202613"] = -999.0
            elif key == "202512":
                rebuilt["202612"] = -999.0
            else:
                rebuilt[key.replace("2025", "2026")] = value
        parameter[code] = rebuilt
    payload["header"]["start"] = "20260101"
    payload["header"]["end"] = "20261231"

    fetch, calls = _fetcher({"/monthly/point": payload})
    store = store_mod.ClimateStore(_services(tmp_path), fetcher=fetch)
    result = store.monthly(43.6532, -79.3832, parameters=["T2M", "PRECTOTCORR"])
    # Default year is the previous complete UTC year (2026).
    assert result["start_year"] == 2026 and result["end_year"] == 2026
    query = urllib.parse.parse_qs(urllib.parse.urlparse(calls[0][0]).query)
    assert query["start"] == ["2026"] and query["end"] == ["2026"]
    assert all(set(month) == {"month", "tmean_c", "precip_mm", "precip_mm_per_day"} for month in result["months"])
    assert result["summary"] == {
        "months": 12,
        "months_with_data": 11,
        "missing_months": 1,
    }
    assert result["months"][11] == {
        "month": "2026-12",
        "tmean_c": None,
        "precip_mm_per_day": None,
        "precip_mm": None,
    }
    assert result["annual"][0]["tmean_c"] is None
    assert result["annual"][0]["precip_mm"] is None
    assert any("fill values" in note for note in result["notes"])

    # Range validation.
    store.monthly(43.6532, -79.3832, start_year=2020, end_year=2021, parameters="T2M")
    query = urllib.parse.parse_qs(urllib.parse.urlparse(calls[-1][0]).query)
    assert query["start"] == ["2020"] and query["end"] == ["2021"]
    assert len(store.monthly(43.6532, -79.3832, start_year=2020, end_year=2021, parameters="T2M")["months"]) == 24

    for kwargs, reason in [
        ({"year": 2025, "start_year": 2025, "end_year": 2025}, "invalid_range"),
        ({"start_year": 2025}, "invalid_range"),
        ({"end_year": 2025}, "invalid_range"),
        ({"start_year": 2026, "end_year": 2025}, "invalid_range"),
        ({"start_year": 2015, "end_year": 2025}, "invalid_range"),
        ({"year": 2030}, "invalid_year"),
        ({"year": 1980}, "invalid_year"),
        ({"year": "twenty"}, "invalid_year"),
    ]:
        with pytest.raises(store_mod.ClimateError) as excinfo:
            store.monthly(43.6532, -79.3832, **kwargs)
        assert excinfo.value.reason == reason


def test_normals_normalizes_climatology_and_baseline(tmp_path, monkeypatch):
    store_mod = submodule("store")
    _freeze_today(monkeypatch, store_mod, date(2027, 1, 2))
    fetch, calls = _fetcher({"/climatology/point": _fixture("climatology_response.json")})
    store = store_mod.ClimateStore(_services(tmp_path), fetcher=fetch)
    result = store.normals(43.6532, -79.3832)

    assert result["ok"] is True
    assert result["baseline"] == "1991-2020"
    assert result["baseline_start"] == 1991 and result["baseline_end"] == 2020
    assert result["time_standard"] == "LST"
    assert "January 1991 - December 2020" in result["header_range"]
    assert result["source"] == "NASA POWER"
    months = result["months"]
    assert len(months) == 12
    assert [m["month"] for m in months] == [
        "JAN",
        "FEB",
        "MAR",
        "APR",
        "MAY",
        "JUN",
        "JUL",
        "AUG",
        "SEP",
        "OCT",
        "NOV",
        "DEC",
    ]
    assert {
        "month",
        "tmean_c",
        "tmax_extreme_c",
        "tmin_extreme_c",
        "precip_mm_per_day",
        "humidity_pct",
        "wind_ms",
    } == set(months[0])
    assert months[0]["tmean_c"] == -3.09
    assert months[0]["tmax_extreme_c"] == 11.37
    assert months[0]["tmin_extreme_c"] == -20.15
    assert months[0]["precip_mm_per_day"] == 1.55
    assert months[0]["humidity_pct"] == 85.61
    assert months[0]["wind_ms"] == 5.59
    assert "precip_mm" not in months[0]
    assert result["annual"] == {
        "tmean_c": 8.59,
        "tmax_extreme_c": 32.22,
        "tmin_extreme_c": -22.56,
        "precip_mm_per_day": 1.95,
        "humidity_pct": 78.54,
        "wind_ms": 4.07,
    }
    assert "extreme" in result["field_notes"]["tmax_extreme_c"].lower()
    assert any("period extremes" in note for note in result["notes"])

    url, _headers = calls[0]
    parsed = urllib.parse.urlparse(url)
    assert parsed.scheme == "https" and parsed.netloc == "power.larc.nasa.gov"
    assert parsed.path == "/api/temporal/climatology/point"
    query = urllib.parse.parse_qs(parsed.query)
    assert query["start"] == ["1991"] and query["end"] == ["2020"]
    assert query["community"] == ["RE"]
    assert query["longitude"] == ["-79.3832"]
    assert query["latitude"] == ["43.6532"]
    assert query["format"] == ["JSON"]

    # Subset and custom baseline.
    result = store.normals(
        43.6532,
        -79.3832,
        baseline_start=2001,
        baseline_end=2025,
        parameters=["T2M", "PRECTOTCORR"],
    )
    assert result["baseline"] == "2001-2025"
    assert set(result["months"][0]) == {"month", "tmean_c", "precip_mm_per_day"}
    assert set(result["annual"]) == {"tmean_c", "precip_mm_per_day"}
    query = urllib.parse.parse_qs(urllib.parse.urlparse(calls[-1][0]).query)
    assert query["start"] == ["2001"] and query["end"] == ["2025"]

    # Validation.
    for kwargs, reason in [
        ({"baseline_start": 2020, "baseline_end": 1991}, "invalid_range"),
        ({"baseline_start": 1990, "baseline_end": 2024}, "invalid_range"),
        ({"baseline_end": 2030}, "invalid_year"),
        ({"baseline_start": 1980}, "invalid_year"),
        ({"baseline_start": "abc"}, "invalid_year"),
    ]:
        with pytest.raises(store_mod.ClimateError) as excinfo:
            store.normals(43.6532, -79.3832, **kwargs)
        assert excinfo.value.reason == reason


def test_error_mapping_via_tools(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    services = _services(tmp_path)

    def http_error(code, body=None):
        raw = json.dumps(body).encode("utf-8") if body is not None else b""
        return urllib.error.HTTPError("https://x", code, "Error", {}, io.BytesIO(raw))

    def raise_exc(exc):
        def fake_urlopen(request, timeout=None):
            raise exc

        monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)

    raise_exc(
        http_error(
            422,
            {
                "header": "The POWER Daily API failed to complete your request",
                "messages": ["One of your parameters is incorrect: NOPE."],
            },
        )
    )
    result = tools_mod.daily(
        services,
        tools_mod.ClimateDailyParams(
            lat=43.65, lon=-79.38, start_date="2026-01-01", end_date="2026-01-02"
        ),
    )
    assert isinstance(result, ToolError) and result.details["reason"] == "upstream_error"
    assert "NOPE" in result.message

    raise_exc(http_error(422, {"detail": [{"loc": ["query", "latitude"], "msg": "bad"}]}))
    result = tools_mod.daily(
        services,
        tools_mod.ClimateDailyParams(
            lat=43.65, lon=-79.38, start_date="2026-01-01", end_date="2026-01-02"
        ),
    )
    assert isinstance(result, ToolError) and result.details["reason"] == "upstream_error"
    assert "latitude" in result.message

    raise_exc(http_error(429))
    result = tools_mod.monthly(
        services, tools_mod.ClimateMonthlyParams(lat=43.65, lon=-79.38, year=2025)
    )
    assert isinstance(result, ToolError) and result.details["reason"] == "rate_limit"
    assert "429" in result.message

    raise_exc(http_error(500, {"messages": ["server exploded"]}))
    result = tools_mod.normals(
        services, tools_mod.ClimateNormalsParams(lat=43.65, lon=-79.38)
    )
    assert isinstance(result, ToolError) and result.details["reason"] == "http"
    assert "500" in result.message and "server exploded" in result.message

    raise_exc(urllib.error.URLError("offline"))
    result = tools_mod.daily(
        services,
        tools_mod.ClimateDailyParams(
            lat=43.65, lon=-79.38, start_date="2026-01-01", end_date="2026-01-02"
        ),
    )
    assert isinstance(result, ToolError) and result.details["reason"] == "network"

    raise_exc(TimeoutError("slow"))
    result = tools_mod.monthly(
        services, tools_mod.ClimateMonthlyParams(lat=43.65, lon=-79.38, year=2025)
    )
    assert isinstance(result, ToolError) and result.details["reason"] == "network"

    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(raw=b"<html>not json</html>"),
    )
    result = tools_mod.normals(
        services, tools_mod.ClimateNormalsParams(lat=43.65, lon=-79.38)
    )
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "bad_upstream_response"

    monkeypatch.setattr(store_mod, "MAX_BODY_BYTES", 32)
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(raw=b"x" * 64),
    )
    result = tools_mod.normals(
        services, tools_mod.ClimateNormalsParams(lat=43.65, lon=-79.38)
    )
    assert isinstance(result, ToolError) and result.details["reason"] == "too_large"

    # Fetcher exceptions and error payloads.
    fetch, _ = _fetcher({"/daily/point": RuntimeError("boom")})
    store = store_mod.ClimateStore(services, fetcher=fetch)
    with pytest.raises(store_mod.ClimateError) as excinfo:
        store.daily(43.65, -79.38, start_date="2026-01-01", end_date="2026-01-02")
    assert excinfo.value.reason == "network"

    fetch, _ = _fetcher(
        {"/monthly/point": {"header": "failed", "messages": ["bad things"]}}
    )
    store = store_mod.ClimateStore(services, fetcher=fetch)
    with pytest.raises(store_mod.ClimateError) as excinfo:
        store.monthly(43.65, -79.38, year=2025)
    assert excinfo.value.reason == "upstream_error"
    assert "bad things" in str(excinfo.value)

    payload = _fixture("daily_response.json")
    del payload["properties"]["parameter"]["T2M"]
    fetch, _ = _fetcher({"/daily/point": payload})
    store = store_mod.ClimateStore(services, fetcher=fetch)
    with pytest.raises(store_mod.ClimateError) as excinfo:
        store.daily(43.65, -79.38, start_date="2026-01-01", end_date="2026-01-05")
    assert excinfo.value.reason == "bad_upstream_response"


def test_default_urllib_path_offline(tmp_path, monkeypatch):
    store_mod = submodule("store")
    captured = {}

    def fake_urlopen(request, timeout=None):
        captured["url"] = request.full_url
        captured["headers"] = {
            key.lower(): value for key, value in request.header_items()
        }
        captured["timeout"] = timeout
        captured["method"] = request.get_method()
        return _FakeResponse(_fixture("daily_response.json"))

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    services = _services(tmp_path, request_timeout_seconds=45)
    result = store_mod.ClimateStore(services).daily(
        43.6532, -79.3832, start_date="2026-01-01", end_date="2026-01-05"
    )

    assert len(result["days"]) == 5
    assert captured["url"].startswith(
        "https://power.larc.nasa.gov/api/temporal/daily/point?"
    )
    assert captured["headers"]["user-agent"] == USER_AGENT
    assert captured["headers"]["accept"] == "application/json"
    assert captured["timeout"] == 45.0
    assert captured["method"] == "GET"


def test_default_urllib_decodes_gzip_responses(tmp_path, monkeypatch):
    store_mod = submodule("store")
    body = gzip.compress(json.dumps(_fixture("monthly_response.json")).encode("utf-8"))
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(raw=body),
    )
    result = store_mod.ClimateStore(_services(tmp_path)).monthly(
        43.6532, -79.3832, year=2025
    )
    assert len(result["months"]) == 12


def test_tool_schema_strictness_and_toolerror_paths(tmp_path, monkeypatch):
    store_mod = submodule("store")

    def fake_urlopen(request, timeout=None):
        url = request.full_url
        if "/daily/point" in url:
            return _FakeResponse(_fixture("daily_response.json"))
        if "/monthly/point" in url:
            return _FakeResponse(_fixture("monthly_response.json"))
        return _FakeResponse(_fixture("climatology_response.json"))

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    host = _host(tmp_path)
    with host:
        status = host.call_tool("climate_status", {})
        assert status["ok"] is True and status["keyless"] is True

        daily = host.call_tool(
            "climate_daily",
            {
                "lat": 43.6532,
                "lon": -79.3832,
                "start_date": "2026-01-01",
                "end_date": "2026-01-05",
            },
        )
        assert len(daily["days"]) == 5
        assert set(daily["days"][0]) == DAY_KEYS_FULL

        daily_params = host.call_tool(
            "climate_daily",
            {
                "lat": 43.6532,
                "lon": -79.3832,
                "start_date": "2026-01-01",
                "end_date": "2026-01-05",
                "parameters": ["T2M", "WS2M"],
            },
        )
        assert daily_params["parameters"] == ["T2M", "WS2M"]
        assert set(daily_params["days"][0]) == {"date", "tmean_c", "wind_ms"}

        bad_param = host.call_tool(
            "climate_daily",
            {
                "lat": 43.6532,
                "lon": -79.3832,
                "start_date": "2026-01-01",
                "end_date": "2026-01-05",
                "parameters": "T2M,NOPE",
            },
        )
        assert isinstance(bad_param, ToolError)
        assert bad_param.details["reason"] == "invalid_parameters"

        bad_date = host.call_tool(
            "climate_daily",
            {
                "lat": 43.6532,
                "lon": -79.3832,
                "start_date": "2026-1-1",
                "end_date": "2026-01-05",
            },
        )
        assert isinstance(bad_date, ToolError)
        assert bad_date.details["reason"] == "invalid_date"

        monthly = host.call_tool(
            "climate_monthly", {"lat": 43.6532, "lon": -79.3832, "year": 2025}
        )
        assert len(monthly["months"]) == 12
        assert set(monthly["months"][0]) == MONTH_KEYS_FULL

        conflicting = host.call_tool(
            "climate_monthly",
            {
                "lat": 43.6532,
                "lon": -79.3832,
                "year": 2025,
                "start_year": 2025,
                "end_year": 2025,
            },
        )
        assert isinstance(conflicting, ToolError)
        assert conflicting.details["reason"] == "invalid_range"

        future_year = host.call_tool(
            "climate_monthly", {"lat": 43.6532, "lon": -79.3832, "year": 2099}
        )
        assert isinstance(future_year, ToolError)
        assert future_year.details["reason"] == "invalid_year"

        normals = host.call_tool(
            "climate_normals", {"lat": 43.6532, "lon": -79.3832}
        )
        assert normals["baseline"] == "1991-2020"
        assert len(normals["months"]) == 12

        with pytest.raises(ArgumentError):
            host.call_tool("climate_daily", {"lat": 43.6532})
        with pytest.raises(ArgumentError):
            host.call_tool(
                "climate_daily",
                {"lat": 43.6532, "lon": -79.3832, "extra": 1},
            )
        with pytest.raises(ArgumentError):
            host.call_tool("climate_daily", {"lat": 91, "lon": -79.3832})
        with pytest.raises(ArgumentError):
            host.call_tool("climate_daily", {"lat": 43.6532, "lon": 181})
        with pytest.raises(ArgumentError):
            host.call_tool(
                "climate_daily",
                {"lat": 43.6532, "lon": -79.3832, "start_date": 20260101},
            )
        with pytest.raises(ArgumentError):
            host.call_tool(
                "climate_monthly",
                {"lat": 43.6532, "lon": -79.3832, "year": "2025"},
            )
        with pytest.raises(ArgumentError):
            host.call_tool(
                "climate_monthly", {"lat": 43.6532, "lon": -79.3832, "year": 1980}
            )
        with pytest.raises(ArgumentError):
            host.call_tool(
                "climate_normals", {"lat": 43.6532, "lon": -79.3832, "baseline_end": 1980}
            )
        with pytest.raises(ArgumentError):
            host.call_tool("climate_normals", {})
        with pytest.raises(ArgumentError):
            host.call_tool(
                "climate_normals",
                {"lat": 43.6532, "lon": -79.3832, "parameters": {"T2M": True}},
            )


def test_cli_offline_surface(tmp_path, monkeypatch):
    store_mod = submodule("store")
    captured = []

    def fake_urlopen(request, timeout=None):
        captured.append(request.full_url)
        url = request.full_url
        if "/daily/point" in url:
            return _FakeResponse(_fixture("daily_response.json"))
        if "/monthly/point" in url:
            return _FakeResponse(_fixture("monthly_response.json"))
        return _FakeResponse(_fixture("climatology_response.json"))

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    host = _host(tmp_path)
    with host:
        root = host.run_command("climate")
        assert root.status == 0 and "eva climate daily LAT LON" in root.text

        status_text = host.run_command("climate status")
        assert status_text.status == 0
        assert "NASA POWER" in status_text.text
        assert "0.5°" in status_text.text and "0.625°" in status_text.text
        assert "reanalysis" in status_text.text.lower()

        status_json = host.run_command("climate status", ["--json"])
        assert status_json.status == 0
        payload = json.loads(status_json.text)
        assert payload["keyless"] is True
        assert payload["timeout_seconds"] == 30.0

        daily_json = host.run_command(
            "climate daily",
            [
                "43.6532",
                "-79.3832",
                "--start-date",
                "2026-01-01",
                "--end-date",
                "2026-01-05",
                "--json",
            ],
        )
        assert daily_json.status == 0
        daily = json.loads(daily_json.text)
        assert len(daily["days"]) == 5
        assert daily["summary"]["precip_total_mm"] == 5.45
        query = urllib.parse.parse_qs(urllib.parse.urlparse(captured[-1]).query)
        assert query["start"] == ["20260101"] and query["end"] == ["20260105"]

        daily_text = host.run_command(
            "climate daily",
            [
                "43.6532",
                "-79.3832",
                "--start-date",
                "2026-01-01",
                "--end-date",
                "2026-01-05",
                "--parameters",
                "T2M,T2M_MAX",
            ],
        )
        assert daily_text.status == 0
        assert "Daily climate" in daily_text.text
        assert "2026-01-01" in daily_text.text
        assert "Tmax avg" in daily_text.text
        assert "summary:" in daily_text.text
        query = urllib.parse.parse_qs(urllib.parse.urlparse(captured[-1]).query)
        assert query["parameters"] == ["T2M,T2M_MAX"]

        monthly_json = host.run_command(
            "climate monthly", ["43.6532", "-79.3832", "--year", "2025", "--json"]
        )
        assert monthly_json.status == 0
        monthly = json.loads(monthly_json.text)
        assert len(monthly["months"]) == 12
        assert monthly["months"][0]["precip_mm"] == 21.39

        monthly_text = host.run_command(
            "climate monthly", ["43.6532", "-79.3832", "--year", "2025"]
        )
        assert monthly_text.status == 0
        assert "Monthly climate" in monthly_text.text
        assert "2025-07" in monthly_text.text
        assert "Tmax extreme" in monthly_text.text
        assert "annual 2025" in monthly_text.text

        normals_json = host.run_command(
            "climate normals", ["43.6532", "-79.3832", "--json"]
        )
        assert normals_json.status == 0
        normals = json.loads(normals_json.text)
        assert normals["baseline"] == "1991-2020"
        assert normals["months"][0]["tmean_c"] == -3.09

        normals_text = host.run_command(
            "climate normals",
            [
                "43.6532",
                "-79.3832",
                "--baseline-start",
                "1991",
                "--baseline-end",
                "2020",
            ],
        )
        assert normals_text.status == 0
        assert "Climate normals 1991-2020" in normals_text.text
        assert "JAN" in normals_text.text
        assert "extreme max" in normals_text.text

        bad_date = host.run_command(
            "climate daily",
            [
                "43.6532",
                "-79.3832",
                "--start-date",
                "2026-1-1",
                "--end-date",
                "2026-01-05",
            ],
        )
        assert bad_date.status == 1
        assert bad_date.text.startswith("✗")

        bad_span = host.run_command(
            "climate daily",
            [
                "43.6532",
                "-79.3832",
                "--start-date",
                "2025-01-01",
                "--end-date",
                "2026-01-02",
            ],
        )
        assert bad_span.status == 1
        assert bad_span.text.startswith("✗")

        bad_param = host.run_command(
            "climate daily",
            [
                "43.6532",
                "-79.3832",
                "--start-date",
                "2026-01-01",
                "--end-date",
                "2026-01-05",
                "--parameters",
                "T2M,NOPE",
            ],
        )
        assert bad_param.status == 1
        assert bad_param.text.startswith("✗")

        bad_years = host.run_command(
            "climate monthly",
            ["43.6532", "-79.3832", "--start-year", "2020", "--end-year", "2025"],
        )
        # 6 years is allowed; only >10 is rejected on CLI.
        assert bad_years.status == 0
        too_many = host.run_command(
            "climate monthly",
            ["43.6532", "-79.3832", "--start-year", "2010", "--end-year", "2025"],
        )
        assert too_many.status == 1
        assert too_many.text.startswith("✗")

        bad_normals = host.run_command(
            "climate normals",
            [
                "43.6532",
                "-79.3832",
                "--baseline-start",
                "1990",
                "--baseline-end",
                "2024",
            ],
        )
        assert bad_normals.status == 1
        assert bad_normals.text.startswith("✗")

        def offline(request, timeout=None):
            raise urllib.error.URLError("no route")

        monkeypatch.setattr(store_mod.urllib.request, "urlopen", offline)
        failed = host.run_command(
            "climate daily",
            [
                "43.6532",
                "-79.3832",
                "--start-date",
                "2026-01-01",
                "--end-date",
                "2026-01-05",
            ],
        )
        assert failed.status == 1
        assert failed.text.startswith("✗")
        assert "network" in failed.text.lower()


def test_readme_and_licence_files_present():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for tool in (
        "climate_status",
        "climate_daily",
        "climate_monthly",
        "climate_normals",
    ):
        assert tool in readme
    assert "power.larc.nasa.gov" in readme
    assert "0.5°" in readme and "0.625°" in readme
    assert "1991-2020" in readme
    assert "not station measurements" in readme or "not station" in readme
    assert "tmax_extreme_c" in readme and "tmin_extreme_c" in readme
    assert "No geocoding" in readme or "no geocoding" in readme.lower()
    assert "LICENSE" in {p.name for p in ROOT.iterdir()}
    licence = (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert "MIT License" in licence and "Akita Labs" in licence
