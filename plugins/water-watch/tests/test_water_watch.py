"""Water Watch plugin: manifest, status, USGS/ECCC/NDBC parsing, nearby, tools and CLI (offline)."""
from __future__ import annotations

import copy
import json
import socket
import urllib.error
import urllib.request

import pytest
from hermes_sdk import CliContext, ToolError
from hermes_sdk.testing import FakeServices, TestHost

from water_watch_test_support import ROOT, load_package, submodule

_UNSET = object()

USGS_IV_SITE = "01646500"

USGS_SITE_JSON = {
    "name": "ns1:timeSeriesResponseType",
    "declaredType": "org.cuahsi.waterml.TimeSeriesResponseType",
    "value": {
        "queryInfo": {"note": []},
        "timeSeries": [
            {
                "sourceInfo": {
                    "siteName": "POTOMAC RIVER NEAR WASH, DC LITTLE FALLS PUMP STA",
                    "siteCode": [{"value": "01646500", "network": "NWIS", "agencyCode": "USGS"}],
                    "geoLocation": {
                        "geogLocation": {"srs": "EPSG:4326", "latitude": 38.94977778, "longitude": -77.12763889}
                    },
                },
                "variable": {
                    "variableCode": [{"value": "00060", "network": "NWIS", "vocabulary": "NWIS:UnitCodes"}],
                    "variableName": "Streamflow, ft&#179;/s",
                    "unit": {"unitCode": "ft3/s"},
                },
                "values": [
                    {
                        "value": [
                            {
                                "value": "25500",
                                "qualifiers": ["P"],
                                "dateTime": "2027-01-02T09:50:00.000-05:00",
                            }
                        ],
                        "method": [{"methodDescription": ""}],
                    }
                ],
                "name": "USGS:01646500:00060:00000",
            },
            {
                "sourceInfo": {
                    "siteName": "POTOMAC RIVER NEAR WASH, DC LITTLE FALLS PUMP STA",
                    "siteCode": [{"value": "01646500", "network": "NWIS", "agencyCode": "USGS"}],
                    "geoLocation": {
                        "geogLocation": {"srs": "EPSG:4326", "latitude": 38.94977778, "longitude": -77.12763889}
                    },
                },
                "variable": {
                    "variableCode": [{"value": "00065", "network": "NWIS", "vocabulary": "NWIS:UnitCodes"}],
                    "variableName": "Gage height, ft",
                    "unit": {"unitCode": "ft"},
                },
                "values": [
                    {
                        "value": [
                            {
                                "value": "5.35",
                                "qualifiers": ["P"],
                                "dateTime": "2027-01-02T09:50:00.000-05:00",
                            }
                        ]
                    }
                ],
                "name": "USGS:01646500:00065:00000",
            },
        ],
    },
}


def _usgs_series(site="01646500", name="POTOMAC RIVER", lat=38.9498, lon=-77.1276, code="00060", unit="ft3/s", value="25500", dt="2027-01-02T09:50:00.000-05:00", qualifiers=("P",), variable_name="Streamflow"):
    item = {"value": value, "dateTime": dt}
    if qualifiers is not None:
        item["qualifiers"] = list(qualifiers)
    return {
        "sourceInfo": {
            "siteName": name,
            "siteCode": [{"value": site, "network": "NWIS", "agencyCode": "USGS"}],
            "geoLocation": {"geogLocation": {"srs": "EPSG:4326", "latitude": lat, "longitude": lon}},
        },
        "variable": {
            "variableCode": [{"value": code}],
            "variableName": variable_name,
            "unit": {"unitCode": unit},
        },
        "values": [{"value": [item]}],
    }


def _usgs_payload(series):
    return {"value": {"queryInfo": {}, "timeSeries": series}}


USGS_SITE_RDB = "\n".join(
    [
        "#",
        "# US Geological Survey",
        "agency_cd\tsite_no\tstation_nm\tsite_tp_cd\tdec_lat_va\tdec_long_va\tcoord_acy_cd\tdec_coord_datum_cd",
        "5s\t15s\t50s\t7s\t16s\t16s\t1s\t10s",
        "USGS\t01646305\tDEAD RUN AT WHANN AVENUE NEAR MCLEAN, VA\tST\t38.95977716\t-77.1756743\t1\tNAD83",
        "USGS\t01646500\tPOTOMAC RIVER NEAR WASH, DC LITTLE FALLS PUMP STA\tST\t38.94977778\t-77.12763889\tS\tNAD83",
        "USGS\t01699999\tFAR AWAY RIVER\tST\t39.50000000\t-77.50000000\tS\tNAD83",
        "",
    ]
)

USGS_SITE_RDB_EMPTY = "\n".join(
    [
        "#",
        "agency_cd\tsite_no\tstation_nm\tsite_tp_cd\tdec_lat_va\tdec_long_va",
        "5s\t15s\t50s\t7s\t16s\t16s",
        "",
    ]
)

USGS_SITE_RDB_ONE = "\n".join(
    [
        "agency_cd\tsite_no\tstation_nm\tsite_tp_cd\tdec_lat_va\tdec_long_va",
        "5s\t15s\t50s\t7s\t16s\t16s",
        "USGS\t01646500\tPOTOMAC RIVER NEAR WASH, DC LITTLE FALLS PUMP STA\tST\t38.94977778\t-77.12763889",
        "",
    ]
)


def _eccc_station(station, name, lon, lat, *, realtime=1, status="Active"):
    return {
        "type": "Feature",
        "id": station,
        "geometry": {"type": "Point", "coordinates": [lon, lat]},
        "properties": {
            "STATION_NAME": name,
            "IDENTIFIER": station,
            "STATION_NUMBER": station,
            "PROV_TERR_STATE_LOC": "ON",
            "STATUS_EN": status,
            "REAL_TIME": realtime,
        },
    }


ECCC_STATIONS = {
    "type": "FeatureCollection",
    "features": [
        _eccc_station("02GA016", "GRAND RIVER BELOW SHAND DAM", -80.34094, 43.73094),
        _eccc_station("02GA003", "GRAND RIVER AT GALT", -80.35, 43.80),
        _eccc_station("02GA002", "GRAND RIVER AT CONESTOGO", -80.35, 43.90, realtime=0, status="Discontinued"),
    ],
}

ECCC_REALTIME_STATION = {
    "type": "FeatureCollection",
    "features": [
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [-80.34094, 43.73094]},
            "properties": {
                "IDENTIFIER": "02GA016.2027-01-02T15:10:00Z",
                "STATION_NUMBER": "02GA016",
                "STATION_NAME": "GRAND RIVER BELOW SHAND DAM",
                "PROV_TERR_STATE_LOC": "ON",
                "DATETIME": "2027-01-02T15:10:00Z",
                "DATETIME_LST": "2027-01-02T10:10:00-05:00",
                "LEVEL": 1.794,
                "DISCHARGE": 10.8,
                "LEVEL_SYMBOL_EN": None,
                "LEVEL_SYMBOL_FR": None,
                "DISCHARGE_SYMBOL_EN": None,
                "DISCHARGE_SYMBOL_FR": None,
            },
        }
    ],
}

ECCC_REALTIME_GALT = {
    "type": "FeatureCollection",
    "features": [
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [-80.35, 43.80]},
            "properties": {
                "IDENTIFIER": "02GA003.2027-01-02T15:00:00Z",
                "STATION_NUMBER": "02GA003",
                "STATION_NAME": "GRAND RIVER AT GALT",
                "DATETIME": "2027-01-02T15:00:00Z",
                "LEVEL": 2.5,
                "DISCHARGE": 18.2,
                "LEVEL_SYMBOL_EN": "Ice",
                "DISCHARGE_SYMBOL_EN": None,
            },
        }
    ],
}

ECCC_DAILY_STATION = {
    "type": "FeatureCollection",
    "features": [
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [-80.34094, 43.73094]},
            "properties": {
                "IDENTIFIER": "02GA016.2025-12-31",
                "STATION_NAME": "GRAND RIVER BELOW SHAND DAM",
                "STATION_NUMBER": "02GA016",
                "DATE": "2025-12-31",
                "LEVEL": 2.005000114440918,
                "DISCHARGE": 24.899999618530277,
                "LEVEL_SYMBOL_EN": None,
                "DISCHARGE_SYMBOL_EN": "E",
            },
        }
    ],
}

ECCC_EMPTY = {"type": "FeatureCollection", "features": [], "numberMatched": 0, "numberReturned": 0}

NDBC_44025 = "\n".join(
    [
        "#YY  MM DD hh mm WDIR WSPD GST  WVHT   DPD   APD MWD   PRES  ATMP  WTMP  DEWP  VIS PTDY  TIDE",
        "#yr  mo dy hr mn degT m/s  m/s     m   sec   sec degT   hPa  degC  degC  degC  nmi  hPa    ft",
        "2027 01 02 15 10  MM   MM   MM   1.4    11   4.8 133     MM    MM  10.8    MM   MM   MM    MM",
        "2027 01 02 14 40  MM   MM   MM   1.2    12   4.3 135     MM    MM  10.9    MM   MM   MM    MM",
        "",
    ]
)

NDBC_41009 = "\n".join(
    [
        "#YY  MM DD hh mm WDIR WSPD GST  WVHT   DPD   APD MWD   PRES  ATMP  WTMP  DEWP  VIS PTDY  TIDE",
        "#yr  mo dy hr mn degT m/s  m/s     m   sec   sec degT   hPa  degC  degC  degC  nmi  hPa    ft",
        "2027 01 02 15 30 330  7.0  8.0    MM    MM    MM  MM 1022.3  18.4    MM  10.5   MM   MM    MM",
        "2027 01 02 15 20 330  7.0  8.0   1.6    12   6.4  77 1022.4  18.5    MM  10.4   MM   MM    MM",
        "",
    ]
)

NDBC_ALL_MISSING = "\n".join(
    [
        "#YY  MM DD hh mm WDIR WSPD GST  WVHT   DPD   APD MWD   PRES  ATMP  WTMP  DEWP  VIS PTDY  TIDE",
        "#yr  mo dy hr mn degT m/s  m/s     m   sec   sec degT   hPa  degC  degC  degC  nmi  hPa    ft",
        "2027 01 02 15 30  MM  MM  MM  MM  MM  MM  MM  MM  MM  MM  MM  MM  MM  MM  MM  MM  MM",
        "",
    ]
)


class FakeResponse:
    def __init__(self, payload=_UNSET, *, status: int = 200, raw=None) -> None:
        if raw is not None:
            self._body = raw if isinstance(raw, bytes) else str(raw).encode("utf-8")
        elif payload is _UNSET:
            self._body = b""
        elif isinstance(payload, str):
            self._body = payload.encode("utf-8")
        else:
            self._body = json.dumps(payload).encode("utf-8")
        self.status = status
        self.closed = False

    def read(self, size: int = -1) -> bytes:
        if size is None or size < 0:
            return self._body
        return self._body[:size]

    def close(self) -> None:
        self.closed = True


class FakeFetcher:
    """Offline stand-in for urllib: routes by (method, URL substring or callable)."""

    def __init__(self) -> None:
        self.routes: list[tuple[str, object, object]] = []
        self.calls: list[dict] = []

    def on(self, method: str, match: object, value: object) -> "FakeFetcher":
        self.routes.append((method.upper(), match, value))
        return self

    def __call__(self, request, timeout: float):
        method = request.get_method()
        url = request.full_url
        body = request.data.decode("utf-8") if request.data else None
        self.calls.append(
            {
                "method": method,
                "url": url,
                "body": body,
                "timeout": timeout,
                "headers": {k.lower(): v for k, v in request.header_items()},
            }
        )
        for route_method, match, value in self.routes:
            if route_method != method:
                continue
            matched = match(url) if callable(match) else (match in url)
            if not matched:
                continue
            if isinstance(value, BaseException):
                raise value
            if isinstance(value, FakeResponse):
                return value
            if callable(value):
                result = value(request)
                if isinstance(result, BaseException):
                    raise result
                if isinstance(result, FakeResponse) or hasattr(result, "read"):
                    return result
                if isinstance(result, str):
                    return FakeResponse(raw=result)
                return FakeResponse(result)
            if isinstance(value, str):
                return FakeResponse(raw=value)
            return FakeResponse(value)
        raise AssertionError(f"unexpected request: {method} {url}")


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _fake_services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings)


def _store(tmp_path, fetcher, **settings):
    store_mod = submodule("store")
    return store_mod.WaterStore(_services(tmp_path, **settings), fetcher=fetcher)


def _patch_transport(monkeypatch, fetcher):
    store_mod = submodule("store")
    monkeypatch.setattr(store_mod, "_default_fetch", lambda request, timeout: fetcher(request, timeout))
    return fetcher


def _cli_callback(name):
    module = load_package()
    for item in module.plugin.extensions:
        if getattr(item, "name", None) == name and hasattr(item, "callback"):
            return item.callback
    raise AssertionError(f"CLI command not found: {name}")


# ── manifest and declarations ────────────────────────────────────────────────


def test_manifest_tools_and_cli_registration():
    module = load_package()
    tools = {tool.name: tool for tool in module.plugin.tools}
    assert sorted(tools) == sorted(["water_status", "water_gauge", "water_nearby", "water_marine"])
    assert module.TOOLSET == "water-watch"
    for tool in tools.values():
        assert tool.toolset == "water-watch"
        assert tool.description.strip()
        assert tool.summary
        assert tool.emoji

    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: water-watch" in text
    assert "label: Water Watch" in text
    assert "kind: standalone" in text
    assert "version: 0.1.0" in text
    assert "author: Akita Labs" in text
    assert "license: MIT" in text
    assert "manifest_version: 2" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert "provides_hooks: []" in text
    assert "provides_middleware: []" in text
    for name in tools:
        assert f"  - {name}" in text
    provided = text.split("provides_tools:", 1)[1].split("provides_hooks:", 1)[0]
    assert [line.strip()[2:] for line in provided.splitlines() if line.strip().startswith("- ")] == sorted(tools)
    assert "request_timeout_seconds:" in text
    assert "tags:" in text

    cli_names = {
        extension.name
        for extension in module.plugin.extensions
        if type(extension).__name__ == "CliCommand"
    }
    assert {
        "water",
        "water status",
        "water gauge",
        "water nearby",
        "water marine",
    } <= cli_names


def test_tool_params_schema():
    tools_mod = submodule("tools")
    assert set(tools_mod.GaugeParams.model_fields) == {"source", "site_id", "params"}
    assert set(tools_mod.NearbyParams.model_fields) == {
        "lat",
        "lon",
        "radius_km",
        "source",
        "limit",
        "params",
    }
    assert set(tools_mod.MarineParams.model_fields) == {"station_id"}
    with pytest.raises(Exception):
        tools_mod.GaugeParams(source="other", site_id="01646500")
    with pytest.raises(Exception):
        tools_mod.NearbyParams(lat=38.9, lon=-77.1, limit=16)
    with pytest.raises(Exception):
        tools_mod.NearbyParams(lat=95, lon=-77.1)
    with pytest.raises(Exception):
        tools_mod.GaugeParams(source="usgs", site_id="1", extra=1)
    # Blank ids reach the handler so it can return ToolError.
    assert tools_mod.GaugeParams(source="usgs", site_id="").site_id == ""


# ── status ───────────────────────────────────────────────────────────────────


def test_status_sources_units_and_caveats(tmp_path):
    store_mod = submodule("store")
    fetcher = FakeFetcher()
    result = store_mod.WaterStore(_services(tmp_path), fetcher=fetcher).status()
    assert result["ok"] is True
    assert result["checked_on"] == "2027-01-02"
    assert set(result["sources"]) == {"usgs", "canada", "ndbc"}
    assert "HTTP 200" in result["sources"]["usgs"]["verified"]
    assert "timed out" in result["sources"]["canada"]["verified"]
    assert "HTTP 200" in result["sources"]["ndbc"]["verified"]
    params = result["usgs_parameter_codes"]
    assert params["00060"]["name"] == "discharge"
    assert params["00060"]["unit"] == "ft3/s"
    assert params["00065"]["name"] == "gage_height"
    assert params["00065"]["unit"] == "ft"
    assert result["units"]["canada"] == {"water_level": "m", "discharge": "m3/s"}
    assert "realtime2" in result["ndbc_format_note"]
    assert "latest_obs" in result["ndbc_format_note"]
    assert any("provisional" in caveat for caveat in result["caveats"])
    assert any("official" in caveat.lower() for caveat in result["caveats"])
    assert result["limits"]["request_timeout_seconds"] == 15
    assert result["limits"]["max_radius_km"] == 100
    assert result["limits"]["max_limit"] == 15
    assert fetcher.calls == []


def test_timeout_setting_clamped(tmp_path):
    store_mod = submodule("store")
    assert store_mod.WaterStore(_services(tmp_path, request_timeout_seconds=1)).status()["limits"]["request_timeout_seconds"] == 5
    assert store_mod.WaterStore(_services(tmp_path, request_timeout_seconds=999)).status()["limits"]["request_timeout_seconds"] == 60
    assert store_mod.WaterStore(_services(tmp_path, request_timeout_seconds="bad")).status()["limits"]["request_timeout_seconds"] == 15


# ── geometry and param helpers ───────────────────────────────────────────────


def test_bbox_and_haversine():
    store_mod = submodule("store")
    bbox = store_mod.bbox_for(43.73, -80.34, 25.0)
    min_lon, min_lat, max_lon, max_lat = bbox
    assert abs((max_lat - min_lat) - 2 * 25.0 / 111.32) < 1e-6
    expected_lon_delta = 25.0 / (111.32 * __import__("math").cos(__import__("math").radians(43.73)))
    assert abs((max_lon - min_lon) / 2 - expected_lon_delta) < 1e-6
    assert min_lon < -80.34 < max_lon and min_lat < 43.73 < max_lat
    # Pole clamp and lon wrap clamp.
    _, _, _, top = store_mod.bbox_for(89.9, 0.0, 100.0)
    assert top == 90.0
    min_lon, _, max_lon, _ = store_mod.bbox_for(0.0, 179.9, 100.0)
    assert min_lon >= -180.0 and max_lon <= 180.0
    # Distances.
    assert store_mod.haversine_km(43.73, -80.34, 43.73, -80.34) == 0.0
    d = store_mod.haversine_km(43.73, -80.34, 43.80, -80.35)
    assert 7.5 < d < 8.2
    one_degree = store_mod.haversine_km(0.0, 0.0, 0.0, 1.0)
    assert abs(one_degree - 111.19) < 0.2


def test_parse_rdb_variants():
    store_mod = submodule("store")
    rows = store_mod.parse_rdb(USGS_SITE_RDB)
    assert [row["site_no"] for row in rows] == ["01646305", "01646500", "01699999"]
    assert rows[1]["station_nm"].startswith("POTOMAC RIVER")
    assert rows[1]["dec_lat_va"] == "38.94977778"
    assert store_mod.parse_rdb(USGS_SITE_RDB_EMPTY) == []
    assert store_mod.parse_rdb("") == []
    assert store_mod.parse_rdb("# only comments\n") == []
    # Table without a width-descriptor row still parses.
    plain = "agency_cd\tsite_no\n5s\t8s\nUSGS\t12345678\n"
    assert store_mod.parse_rdb(plain) == [{"agency_cd": "USGS", "site_no": "12345678"}]


def test_parameter_normalization():
    store_mod = submodule("store")
    assert store_mod.normalize_usgs_params(None) == ["00060", "00065"]
    assert store_mod.normalize_usgs_params([]) == ["00060", "00065"]
    assert store_mod.normalize_usgs_params("00060, 00065") == ["00060", "00065"]
    assert store_mod.normalize_usgs_params(["discharge", "gage_height"]) == ["00060", "00065"]
    assert store_mod.normalize_usgs_params(["00060", "00060"]) == ["00060"]
    assert store_mod.normalize_usgs_params(["water_temperature"]) == ["00010"]
    with pytest.raises(store_mod.WaterError) as excinfo:
        store_mod.normalize_usgs_params(["bogus"])
    assert excinfo.value.reason == "invalid_args"
    with pytest.raises(store_mod.WaterError):
        store_mod.normalize_usgs_params([123])

    assert store_mod.normalize_canada_params(None) == ["level", "discharge"]
    assert store_mod.normalize_canada_params("level") == ["level"]
    assert store_mod.normalize_canada_params(["discharge", "00060"]) == ["discharge"]
    assert store_mod.normalize_canada_params(["00065", "height"]) == ["level"]
    with pytest.raises(store_mod.WaterError) as excinfo:
        store_mod.normalize_canada_params(["bogus"])
    assert excinfo.value.reason == "invalid_args"


# ── USGS gauge ───────────────────────────────────────────────────────────────


def test_usgs_gauge_normalized(tmp_path):
    fetcher = FakeFetcher().on("GET", "nwis/iv/", USGS_SITE_JSON)
    result = _store(tmp_path, fetcher).gauge("usgs", "01646500")
    assert result["source"] == "usgs"
    assert result["site_id"] == "01646500"
    assert result["name"] == "POTOMAC RIVER NEAR WASH, DC LITTLE FALLS PUMP STA"
    assert result["lat"] == 38.94977778
    assert result["lon"] == -77.12763889
    assert result["observed_at"] == "2027-01-02T14:50:00Z"
    assert result["values"] == [
        {"parameter": "discharge", "value": 25500, "unit": "ft3/s", "qualifiers": ["P"]},
        {"parameter": "gage_height", "value": 5.35, "unit": "ft", "qualifiers": ["P"]},
    ]
    assert "waterservices.usgs.gov/nwis/iv/" in result["url"]
    assert "sites=01646500" in result["url"]
    assert "parameterCd=00060,00065" in result["url"]
    call = fetcher.calls[0]
    assert call["method"] == "GET"
    assert "format=json" in call["url"]
    assert "sites=01646500" in call["url"]
    assert "parameterCd=00060,00065" in call["url"]
    assert "siteStatus=all" in call["url"]
    assert call["timeout"] == 15.0
    assert "evawaterwatch" in call["headers"]["user-agent"].lower()
    assert len(fetcher.calls) == 1


def test_usgs_gauge_param_subset_and_unknown_code(tmp_path):
    payload = _usgs_payload(
        [
            _usgs_series(code="00060", value="12.5", qualifiers=None),
            _usgs_series(code="12345", unit="ft", value="7", variable_name="Custom metric", qualifiers=None),
        ]
    )
    fetcher = FakeFetcher().on("GET", "nwis/iv/", payload)
    result = _store(tmp_path, fetcher).gauge("usgs", "01646500", params=["00060", "12345"])
    assert "parameterCd=00060,12345" in fetcher.calls[0]["url"]
    values = result["values"]
    assert values[0] == {"parameter": "discharge", "value": 12.5, "unit": "ft3/s"}
    assert values[1] == {"parameter": "param_12345", "value": 7, "unit": "ft"}


def test_usgs_gauge_picks_latest_value_and_utc(tmp_path):
    series = _usgs_series(code="00065", unit="ft")
    series["values"] = [
        {
            "value": [
                {"value": "3.10", "qualifiers": ["P"], "dateTime": "2027-01-02T08:00:00.000-05:00"},
                {"value": "4.20", "qualifiers": ["P"], "dateTime": "2027-01-02T11:15:00.000-05:00"},
                {"value": "4.40", "qualifiers": ["P"], "dateTime": "2027-01-02T10:00:00.000-05:00"},
            ]
        }
    ]
    fetcher = FakeFetcher().on("GET", "nwis/iv/", _usgs_payload([series]))
    result = _store(tmp_path, fetcher).gauge("usgs", "01646500", params=["00065"])
    assert result["values"] == [
        {"parameter": "gage_height", "value": 4.2, "unit": "ft", "qualifiers": ["P"]}
    ]
    assert result["observed_at"] == "2027-01-02T16:15:00Z"


def test_usgs_gauge_empty_iv_falls_back_to_site_lookup(tmp_path):
    fetcher = FakeFetcher()
    fetcher.on("GET", "nwis/iv/", {"value": {"queryInfo": {}, "timeSeries": []}})
    fetcher.on("GET", "nwis/site/", USGS_SITE_RDB_ONE)
    result = _store(tmp_path, fetcher).gauge("usgs", "01646500")
    assert result["values"] == []
    assert result["name"] == "POTOMAC RIVER NEAR WASH, DC LITTLE FALLS PUMP STA"
    assert result["lat"] == 38.94977778
    assert "No instantaneous values" in result["note"]
    assert "observed_at" not in result
    site_call = fetcher.calls[1]
    assert "format=rdb" in site_call["url"] and "sites=01646500" in site_call["url"]


def test_usgs_gauge_unknown_site_not_found(tmp_path, monkeypatch):
    fetcher = FakeFetcher()
    fetcher.on("GET", "nwis/iv/", {"value": {"queryInfo": {}, "timeSeries": []}})
    fetcher.on("GET", "nwis/site/", USGS_SITE_RDB_EMPTY)
    _patch_transport(monkeypatch, fetcher)
    tools_mod = submodule("tools")
    result = tools_mod.gauge(_services(tmp_path), tools_mod.GaugeParams(source="usgs", site_id="99999999"))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "not_found"
    assert "99999999" in result.message


@pytest.mark.parametrize("bad_id", ["", "   ", "abc/def", "123456789012345678901", "site id"])
def test_usgs_gauge_rejects_bad_site_ids(tmp_path, bad_id):
    store_mod = submodule("store")
    store = _store(tmp_path, FakeFetcher())
    with pytest.raises(store_mod.WaterError) as excinfo:
        store.gauge("usgs", bad_id)
    assert excinfo.value.reason == "invalid_args"


def test_gauge_invalid_source(tmp_path):
    store_mod = submodule("store")
    with pytest.raises(store_mod.WaterError) as excinfo:
        _store(tmp_path, FakeFetcher()).gauge("eccc", "01646500")
    assert excinfo.value.reason == "invalid_args"


# ── ECCC gauge ───────────────────────────────────────────────────────────────


def test_canada_gauge_realtime_normalized(tmp_path):
    fetcher = FakeFetcher().on("GET", "hydrometric-realtime", ECCC_REALTIME_STATION)
    result = _store(tmp_path, fetcher).gauge("canada", "02ga016")
    assert result["source"] == "canada"
    assert result["site_id"] == "02GA016"
    assert result["name"] == "GRAND RIVER BELOW SHAND DAM"
    assert result["lat"] == 43.73094
    assert result["lon"] == -80.34094
    assert result["observed_at"] == "2027-01-02T15:10:00Z"
    assert result["values"] == [
        {"parameter": "water_level", "value": 1.794, "unit": "m"},
        {"parameter": "discharge", "value": 10.8, "unit": "m3/s"},
    ]
    assert result["data_kind"] == "realtime"
    assert "STATION_NUMBER=02GA016" in result["url"]
    assert "sortby=-DATETIME" in result["url"]
    call = fetcher.calls[0]
    assert "api.weather.gc.ca" in call["url"]
    assert "hydrometric-realtime/items" in call["url"]
    assert "STATION_NUMBER=02GA016" in call["url"]
    assert "sortby=-DATETIME" in call["url"]
    assert "limit=1" in call["url"]
    assert "f=json" in call["url"]
    assert call["timeout"] == 15.0
    assert len(fetcher.calls) == 1


def test_canada_gauge_params_subset_and_qualifiers(tmp_path):
    fetcher = FakeFetcher().on("GET", "hydrometric-realtime", ECCC_REALTIME_GALT)
    result = _store(tmp_path, fetcher).gauge("canada", "02GA003", params="level")
    assert result["values"] == [
        {"parameter": "water_level", "value": 2.5, "unit": "m", "qualifiers": ["Ice"]}
    ]
    fetcher2 = FakeFetcher().on("GET", "hydrometric-realtime", ECCC_REALTIME_GALT)
    result2 = _store(tmp_path, fetcher2).gauge("canada", "02GA003", params=["00060"])
    assert result2["values"] == [{"parameter": "discharge", "value": 18.2, "unit": "m3/s"}]


def test_canada_gauge_daily_mean_fallback_discloses_lag(tmp_path):
    def handle(request):
        if "hydrometric-realtime" in request.full_url:
            return ECCC_EMPTY
        if "hydrometric-daily-mean" in request.full_url:
            return ECCC_DAILY_STATION
        raise AssertionError(request.full_url)

    fetcher = FakeFetcher().on("GET", "api.weather.gc.ca", handle)
    result = _store(tmp_path, fetcher).gauge("canada", "02GA016")
    assert result["data_kind"] == "daily_mean"
    assert result["observed_at"] == "2025-12-31"
    assert "daily" in result["note"].lower() and "lag" in result["note"].lower()
    assert result["values"] == [
        {"parameter": "water_level", "value": 2.005000114440918, "unit": "m"},
        {"parameter": "discharge", "value": 24.899999618530277, "unit": "m3/s", "qualifiers": ["E"]},
    ]
    assert "hydrometric-daily-mean" in result["url"]
    assert "sortby=-DATE" in result["url"]
    assert [("realtime" in c["url"], "daily-mean" in c["url"]) for c in fetcher.calls] == [
        (True, False),
        (False, True),
    ]
    assert "sortby=-DATE" in fetcher.calls[1]["url"]


def test_canada_gauge_metadata_only_and_not_found(tmp_path):
    def metadata_handler(request):
        if "hydrometric-realtime" in request.full_url:
            return ECCC_EMPTY
        if "hydrometric-daily-mean" in request.full_url:
            return ECCC_EMPTY
        if "hydrometric-stations" in request.full_url:
            return {"type": "FeatureCollection", "features": [ECCC_STATIONS["features"][0]]}
        raise AssertionError(request.full_url)

    fetcher = FakeFetcher().on("GET", "api.weather.gc.ca", metadata_handler)
    result = _store(tmp_path, fetcher).gauge("canada", "02GA016")
    assert result["data_kind"] == "metadata_only"
    assert result["values"] == []
    assert result["name"] == "GRAND RIVER BELOW SHAND DAM"
    assert "observed_at" not in result
    assert "metadata only" in result["note"]
    assert len(fetcher.calls) == 3

    def empty_handler(request):
        return ECCC_EMPTY

    fetcher2 = FakeFetcher().on("GET", "api.weather.gc.ca", empty_handler)
    store_mod = submodule("store")
    with pytest.raises(store_mod.WaterError) as excinfo:
        _store(tmp_path, fetcher2).gauge("canada", "ZZZZ999")
    assert excinfo.value.reason == "not_found"
    assert len(fetcher2.calls) == 3


def test_canada_gauge_unreachable_and_protocol_errors(tmp_path):
    store_mod = submodule("store")
    fetcher = FakeFetcher().on(
        "GET", "hydrometric-realtime", urllib.error.URLError(ConnectionRefusedError())
    )
    with pytest.raises(store_mod.WaterError) as excinfo:
        _store(tmp_path, fetcher).gauge("canada", "02GA016")
    assert excinfo.value.reason == "unreachable"
    assert "ECCC" in str(excinfo.value) and "could not reach" in str(excinfo.value)

    fetcher = FakeFetcher().on(
        "GET", "hydrometric-realtime", {"type": "FeatureCollection"}
    )
    with pytest.raises(store_mod.WaterError) as excinfo:
        _store(tmp_path, fetcher).gauge("canada", "02GA016")
    assert excinfo.value.reason == "protocol"


@pytest.mark.parametrize("bad_id", ["", "A", "02GA016/../x", "02 GA 016", "station!"])
def test_canada_gauge_rejects_bad_ids(tmp_path, bad_id):
    store_mod = submodule("store")
    with pytest.raises(store_mod.WaterError) as excinfo:
        _store(tmp_path, FakeFetcher()).gauge("canada", bad_id)
    assert excinfo.value.reason == "invalid_args"


# ── USGS nearby ──────────────────────────────────────────────────────────────


def test_usgs_nearby_filters_sorts_and_batches(tmp_path):
    def iv_handler(request):
        assert "sites=01646305,01646500" in request.full_url or "sites=01646500,01646305" in request.full_url
        return _usgs_payload(
            [
                _usgs_series(site="01646500", name="POTOMAC RIVER", lat=38.9498, lon=-77.1276, code="00060", value="25500"),
                _usgs_series(site="01646500", name="POTOMAC RIVER", lat=38.9498, lon=-77.1276, code="00065", unit="ft", value="5.35"),
                _usgs_series(site="01646305", name="DEAD RUN AT WHANN AVENUE NEAR MCLEAN, VA", lat=38.9598, lon=-77.1757, code="00060", value="0.49"),
            ]
        )

    fetcher = FakeFetcher()
    fetcher.on("GET", "nwis/site/", USGS_SITE_RDB)
    fetcher.on("GET", "nwis/iv/", iv_handler)
    result = _store(tmp_path, fetcher).nearby(38.94, -77.12, radius_km=10.0, source="usgs", limit=15)
    assert result["ok"] is True
    assert result["source"] == "usgs"
    assert result["lat"] == 38.94 and result["lon"] == -77.12
    assert result["radius_km"] == 10.0
    assert result["sources_succeeded"] == ["usgs"]
    assert result["errors"] == []
    assert result["count"] == 2
    assert result["total_before_limit"] == 2
    site_ids = [g["site_id"] for g in result["gauges"]]
    assert site_ids == ["01646500", "01646305"]  # nearest first; far site filtered out
    assert all(g["source"] == "usgs" for g in result["gauges"])
    first, second = result["gauges"]
    assert first["name"].startswith("POTOMAC")
    assert first["distance_km"] < second["distance_km"]
    assert first["observed_at"] == "2027-01-02T14:50:00Z"
    assert [v["parameter"] for v in first["values"]] == ["discharge", "gage_height"]
    assert first["values"][0]["value"] == 25500
    assert second["values"] == [
        {"parameter": "discharge", "value": 0.49, "unit": "ft3/s", "qualifiers": ["P"]}
    ]
    # Site-list request carries the bbox and filters.
    site_call = fetcher.calls[0]
    assert "nwis/site/" in site_call["url"]
    assert "bBox=" in site_call["url"]
    assert "siteStatus=active" in site_call["url"]
    assert "hasDataTypeCd=iv" in site_call["url"]
    assert "parameterCd=00060,00065" in site_call["url"]
    assert len(fetcher.calls) == 2
    # bbox has 4 comma-separated numbers.
    bbox_text = site_call["url"].split("bBox=", 1)[1].split("&", 1)[0]
    assert len(bbox_text.split(",")) == 4
    assert len(result["bbox"]) == 4


def test_usgs_nearby_limit_and_request_cap(tmp_path):
    fetcher = FakeFetcher()
    fetcher.on("GET", "nwis/site/", USGS_SITE_RDB)
    fetcher.on(
        "GET",
        "nwis/iv/",
        _usgs_payload(
            [
                _usgs_series(site="01646500", code="00060", value="25500"),
                _usgs_series(site="01646305", code="00060", value="0.49"),
            ]
        ),
    )
    result = _store(tmp_path, fetcher).nearby(38.94, -77.12, radius_km=10.0, source="usgs", limit=1)
    assert result["count"] == 1
    assert result["total_before_limit"] == 1
    assert result["gauges"][0]["site_id"] == "01646500"
    assert len(fetcher.calls) == 2
    # Only the selected (nearest) site is requested in the IV call.
    assert "sites=01646500" in fetcher.calls[1]["url"]
    assert "01646305" not in fetcher.calls[1]["url"]


def test_usgs_nearby_empty_and_iv_error_isolated(tmp_path):
    fetcher = FakeFetcher()
    fetcher.on("GET", "nwis/site/", USGS_SITE_RDB_EMPTY)
    result = _store(tmp_path, fetcher).nearby(38.94, -77.12, radius_km=5.0, source="usgs", limit=5)
    assert result["count"] == 0
    assert result["gauges"] == []
    assert len(fetcher.calls) == 1

    fetcher2 = FakeFetcher()
    fetcher2.on("GET", "nwis/site/", USGS_SITE_RDB)
    fetcher2.on("GET", "nwis/iv/", urllib.error.URLError(ConnectionRefusedError()))
    result2 = _store(tmp_path, fetcher2).nearby(38.94, -77.12, radius_km=10.0, source="usgs", limit=5)
    assert result2["count"] == 2
    assert all(g["values"] == [] for g in result2["gauges"])
    assert all("latest values unavailable" in g["note"] for g in result2["gauges"])


# ── ECCC nearby ──────────────────────────────────────────────────────────────


def test_canada_nearby_filters_realtime_and_enriches(tmp_path):
    def handler(request):
        url = request.full_url
        if "hydrometric-stations" in url:
            return ECCC_STATIONS
        if "hydrometric-realtime" in url:
            if "STATION_NUMBER=02GA016" in url:
                return ECCC_REALTIME_STATION
            if "STATION_NUMBER=02GA003" in url:
                return ECCC_REALTIME_GALT
            raise AssertionError(url)
        raise AssertionError(url)

    fetcher = FakeFetcher().on("GET", "api.weather.gc.ca", handler)
    result = _store(tmp_path, fetcher).nearby(43.73, -80.34, radius_km=25.0, source="canada", limit=5)
    assert result["sources_succeeded"] == ["canada"]
    assert result["errors"] == []
    assert result["count"] == 2
    assert [g["site_id"] for g in result["gauges"]] == ["02GA016", "02GA003"]
    first, second = result["gauges"]
    assert first["source"] == "canada"
    assert first["name"] == "GRAND RIVER BELOW SHAND DAM"
    assert first["observed_at"] == "2027-01-02T15:10:00Z"
    assert first["values"] == [
        {"parameter": "water_level", "value": 1.794, "unit": "m"},
        {"parameter": "discharge", "value": 10.8, "unit": "m3/s"},
    ]
    assert first["data_kind"] == "realtime"
    assert second["values"][0] == {
        "parameter": "water_level",
        "value": 2.5,
        "unit": "m",
        "qualifiers": ["Ice"],
    }
    # The non-real-time discontinued station (02GA002) is excluded.
    assert all(g["site_id"] != "02GA002" for g in result["gauges"])
    station_call = fetcher.calls[0]
    assert "hydrometric-stations/items" in station_call["url"]
    assert "bbox=" in station_call["url"]
    assert "limit=100" in station_call["url"]
    assert len(fetcher.calls) == 3  # stations + one realtime detail per selected station
    assert "sortby=-DATETIME" in fetcher.calls[1]["url"]


def test_canada_nearby_isolates_detail_errors_and_limit(tmp_path):
    def handler(request):
        url = request.full_url
        if "hydrometric-stations" in url:
            return ECCC_STATIONS
        if "STATION_NUMBER=02GA016" in url:
            return ECCC_REALTIME_STATION
        if "STATION_NUMBER=02GA003" in url:
            return urllib.error.URLError(ConnectionRefusedError())
        raise AssertionError(url)

    fetcher = FakeFetcher().on("GET", "api.weather.gc.ca", handler)
    result = _store(tmp_path, fetcher).nearby(43.73, -80.34, radius_km=25.0, source="canada", limit=2)
    assert result["count"] == 2
    first, second = result["gauges"]
    assert first["site_id"] == "02GA016" and first["values"]
    assert second["site_id"] == "02GA003"
    assert second["values"] == []
    assert "latest values unavailable" in second["note"]
    assert len(fetcher.calls) == 3


def test_canada_nearby_non_realtime_fallback(tmp_path):
    stations = {
        "type": "FeatureCollection",
        "features": [_eccc_station("02GA002", "GRAND RIVER AT CONESTOGO", -80.35, 43.90, realtime=0, status="Active")],
    }

    def handler(request):
        if "hydrometric-stations" in request.full_url:
            return stations
        if "STATION_NUMBER=02GA002" in request.full_url:
            return ECCC_EMPTY
        raise AssertionError(request.full_url)

    fetcher = FakeFetcher().on("GET", "api.weather.gc.ca", handler)
    result = _store(tmp_path, fetcher).nearby(43.73, -80.34, radius_km=25.0, source="canada", limit=5)
    assert result["count"] == 1
    gauge = result["gauges"][0]
    assert gauge["site_id"] == "02GA002"
    assert gauge["values"] == []
    assert "No real-time rows" in gauge["note"]


def test_nearby_both_sources_merges_and_isolates_errors(tmp_path):
    def handler(request):
        url = request.full_url
        if "waterservices.usgs.gov/nwis/site/" in url:
            return USGS_SITE_RDB
        if "waterservices.usgs.gov/nwis/iv/" in url:
            return _usgs_payload(
                [
                    _usgs_series(site="01646500", code="00060", value="25500"),
                    _usgs_series(site="01646305", code="00060", value="0.49"),
                ]
            )
        if "api.weather.gc.ca" in url:
            return urllib.error.URLError(TimeoutError("slow"))
        raise AssertionError(url)

    fetcher = FakeFetcher().on("GET", "", handler)
    result = _store(tmp_path, fetcher).nearby(38.94, -77.12, radius_km=10.0, source="both", limit=15)
    assert result["source"] == "both"
    assert result["sources_succeeded"] == ["usgs"]
    assert result["count"] == 2
    assert len(result["errors"]) == 1
    assert result["errors"][0]["source"] == "canada"
    assert result["errors"][0]["reason"] == "timeout"


def test_nearby_all_sources_fail_returns_tool_error(tmp_path, monkeypatch):
    fetcher = FakeFetcher().on(
        "GET", "", urllib.error.URLError(ConnectionRefusedError())
    )
    _patch_transport(monkeypatch, fetcher)
    tools_mod = submodule("tools")
    result = tools_mod.nearby(
        _services(tmp_path),
        tools_mod.NearbyParams(lat=38.94, lon=-77.12, radius_km=10.0, source="both", limit=5),
    )
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "unreachable"
    assert "Nearby water gauges unavailable" in result.message


@pytest.mark.parametrize(
    "kwargs",
    [
        {"radius_km": 0},
        {"radius_km": -1},
        {"radius_km": 101},
        {"radius_km": float("nan")},
        {"limit": 0},
        {"limit": 16},
        {"lat": 91},
        {"lat": float("nan")},
        {"lon": 181},
        {"source": "other"},
    ],
)
def test_nearby_validation(tmp_path, kwargs):
    store_mod = submodule("store")
    base = {"lat": 38.94, "lon": -77.12, "radius_km": 10.0, "source": "usgs", "limit": 5}
    base.update(kwargs)
    with pytest.raises(store_mod.WaterError) as excinfo:
        _store(tmp_path, FakeFetcher()).nearby(**base)
    assert excinfo.value.reason == "invalid_args"


# ── NDBC marine ──────────────────────────────────────────────────────────────


def test_marine_44025_partial_observation(tmp_path):
    fetcher = FakeFetcher().on("GET", "realtime2/44025.txt", NDBC_44025)
    result = _store(tmp_path, fetcher).marine("44025")
    assert result == {
        "station": "44025",
        "time_utc": "2027-01-02T15:10:00Z",
        "wave_height_m": 1.4,
        "dominant_period_s": 11,
        "water_temp_c": 10.8,
        "source_url": "https://www.ndbc.noaa.gov/data/realtime2/44025.txt",
    }
    get_call = fetcher.calls[0]
    assert "www.ndbc.noaa.gov/data/realtime2/44025.txt" in get_call["url"]
    assert get_call["timeout"] == 15.0
    assert "evawaterwatch" in get_call["headers"]["user-agent"].lower()


def test_marine_41009_full_observation_and_unit_conversion(tmp_path):
    fetcher = FakeFetcher().on("GET", "realtime2/41009.txt", NDBC_41009)
    result = _store(tmp_path, fetcher).marine("41009")
    assert result["station"] == "41009"
    assert result["time_utc"] == "2027-01-02T15:30:00Z"
    assert result["wind_dir_deg"] == 330
    assert result["wind_speed_kt"] == 13.6  # 7.0 m/s
    assert result["gust_kt"] == 15.6  # 8.0 m/s
    assert result["pressure_hpa"] == 1022.3
    assert result["air_temp_c"] == 18.4
    assert "wave_height_m" not in result
    assert "water_temp_c" not in result
    assert "dominant_period_s" not in result


def test_marine_unit_conversion_math(tmp_path):
    store_mod = submodule("store")
    text = "\n".join(
        [
            "#YY  MM DD hh mm WDIR WSPD GST  WVHT   DPD   APD MWD   PRES  ATMP  WTMP  DEWP  VIS PTDY  TIDE",
            "#yr  mo dy hr mn degT m/s  m/s     m   sec   sec degT   hPa  degC  degC  degC  nmi  hPa    ft",
            "2027 01 02 00 00 180 10.0 12.5 2.0 8 5 90 1013.2 5.0 4.0 1.0 MM MM MM",
        ]
    )
    result = store_mod.parse_ndbc_realtime(text, "TEST1", "https://example.invalid/TEST1.txt")
    assert result["wind_speed_kt"] == 19.4
    assert result["gust_kt"] == 24.3
    assert result["wave_height_m"] == 2.0
    assert result["dominant_period_s"] == 8
    assert result["pressure_hpa"] == 1013.2
    assert result["air_temp_c"] == 5
    assert result["water_temp_c"] == 4


def test_marine_two_digit_year_header_supported():
    store_mod = submodule("store")
    text = "\n".join(
        [
            "#YY  MM DD hh mm WDIR WSPD GST  WVHT   DPD   APD MWD   PRES  ATMP  WTMP",
            "#yr  mo dy hr mn degT m/s  m/s     m   sec   sec degT   hPa  degC  degC",
            "27 01 02 15 10 180 7.0 8.0 1.4 11 4.8 133 1022.3 18.4 10.8",
        ]
    )
    result = store_mod.parse_ndbc_realtime(text, "TEST2", "https://example.invalid/TEST2.txt")
    assert result["time_utc"] == "2027-01-02T15:10:00Z"
    assert result["wind_speed_kt"] == 13.6


def test_marine_all_missing_reports_note(tmp_path):
    fetcher = FakeFetcher().on("GET", "realtime2/44025.txt", NDBC_ALL_MISSING)
    result = _store(tmp_path, fetcher).marine("44025")
    assert result["station"] == "44025"
    assert result["time_utc"] == "2027-01-02T15:30:00Z"
    assert "no measurements" in result["note"]
    for key in ("wind_dir_deg", "wind_speed_kt", "wave_height_m", "water_temp_c"):
        assert key not in result


def test_marine_station_id_validation(tmp_path):
    store_mod = submodule("store")
    store = _store(tmp_path, FakeFetcher())
    for bad in ("", "4402", "440255", "440-2", "4402!", "ZZZZZ/../x"):
        with pytest.raises(store_mod.WaterError) as excinfo:
            store.marine(bad)
        assert excinfo.value.reason == "invalid_args"


def test_marine_uppercases_station(tmp_path):
    fetcher = FakeFetcher().on("GET", "realtime2/ABCDE.txt", NDBC_44025)
    result = _store(tmp_path, fetcher).marine("abcde")
    assert result["station"] == "ABCDE"
    assert "realtime2/ABCDE.txt" in result["source_url"]


@pytest.mark.parametrize(
    "response,reason",
    [
        (FakeResponse(raw="<html>Not Found</html>", status=404), "not_found"),
        (urllib.error.URLError(ConnectionRefusedError()), "unreachable"),
        (TimeoutError("slow"), "timeout"),
        (FakeResponse(raw="not a report"), "protocol"),
        (FakeResponse(raw="#YY MM DD hh mm WDIR WSPD GST\n#yr mo dy hr mn degT m/s m/s\n"), "no_data"),
        (
            FakeResponse(
                raw="#YY MM DD hh mm WDIR WSPD GST\n#yr mo dy hr mn degT m/s m/s\n2027 01 02 15\n"
            ),
            "protocol",
        ),
        (
            FakeResponse(
                raw="#YY MM DD hh mm WDIR WSPD GST\n#yr mo dy hr mn degT m/s m/s\n2027 13 02 15 30 1 2 3\n"
            ),
            "protocol",
        ),
    ],
)
def test_marine_errors(tmp_path, response, reason):
    store_mod = submodule("store")
    fetcher = FakeFetcher().on("GET", "realtime2/44025.txt", response)
    with pytest.raises(store_mod.WaterError) as excinfo:
        _store(tmp_path, fetcher).marine("44025")
    assert excinfo.value.reason == reason, str(excinfo.value)


# ── transport and tools ──────────────────────────────────────────────────────


def test_default_fetch_monkeypatched_urlopen(tmp_path, monkeypatch):
    store_mod = submodule("store")
    captured = {}

    def fake_urlopen(request, timeout=None):
        captured["url"] = request.full_url
        captured["timeout"] = timeout
        captured["ua"] = request.get_header("User-agent")
        return FakeResponse(raw=NDBC_44025)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    result = store_mod.WaterStore(_services(tmp_path)).marine("44025")
    assert result["station"] == "44025"
    assert captured["url"] == "https://www.ndbc.noaa.gov/data/realtime2/44025.txt"
    assert captured["timeout"] == 15.0
    assert "evawaterwatch" in captured["ua"].lower()


def test_tools_return_tool_error_never_raise(tmp_path, monkeypatch):
    tools_mod = submodule("tools")
    fetcher = FakeFetcher()
    fetcher.on("GET", "realtime2/ZZZZZ.txt", FakeResponse(raw="missing", status=404))
    fetcher.on("GET", "nwis/", urllib.error.URLError(ConnectionRefusedError()))
    _patch_transport(monkeypatch, fetcher)
    services = _services(tmp_path)
    marine = tools_mod.marine(services, tools_mod.MarineParams(station_id="ZZZZZ"))
    assert isinstance(marine, ToolError)
    assert marine.details["reason"] == "not_found"
    gauge = tools_mod.gauge(services, tools_mod.GaugeParams(source="usgs", site_id="bad/id"))
    assert isinstance(gauge, ToolError)
    assert gauge.details["reason"] == "invalid_args"
    nearby = tools_mod.nearby(
        services, tools_mod.NearbyParams(lat=38.9, lon=-77.1, source="usgs", radius_km=10.0, limit=1)
    )
    assert isinstance(nearby, ToolError)
    assert nearby.details["reason"] == "unreachable"
    status = tools_mod.status(services)
    assert status["ok"] is True


def test_tool_gauge_via_default_transport(tmp_path, monkeypatch):
    fetcher = FakeFetcher().on("GET", "nwis/iv/", USGS_SITE_JSON)
    _patch_transport(monkeypatch, fetcher)
    tools_mod = submodule("tools")
    result = tools_mod.gauge(
        _services(tmp_path), tools_mod.GaugeParams(source="usgs", site_id="01646500")
    )
    assert not isinstance(result, ToolError)
    assert result["values"][0]["value"] == 25500


@pytest.mark.parametrize(
    "response,reason",
    [
        (FakeResponse(raw='{"bad":', status=200), "protocol"),
        (FakeResponse(raw="", status=200), "protocol"),
        (FakeResponse(raw="[]", status=200), "protocol"),
        (FakeResponse(raw="{}", status=500), "http"),
        (FakeResponse(raw="{}", status=404), "not_found"),
        (FakeResponse(raw="{}", status=429), "rate_limited"),
        (FakeResponse(raw="{}", status=400), "bad_request"),
        (FakeResponse(raw="{}", status=403), "auth"),
    ],
)
def test_usgs_envelope_and_http_errors(tmp_path, response, reason):
    store_mod = submodule("store")
    fetcher = FakeFetcher().on("GET", "nwis/iv/", response)
    with pytest.raises(store_mod.WaterError) as excinfo:
        _store(tmp_path, fetcher).gauge("usgs", "01646500")
    assert excinfo.value.reason == reason, str(excinfo.value)


def test_usgs_oversize_body_protocol(tmp_path):
    store_mod = submodule("store")
    oversize = FakeResponse(raw=b"x" * (store_mod.MAX_BODY_BYTES + 5))
    fetcher = FakeFetcher().on("GET", "nwis/iv/", oversize)
    with pytest.raises(store_mod.WaterError) as excinfo:
        _store(tmp_path, fetcher).gauge("usgs", "01646500")
    assert excinfo.value.reason == "protocol"


def test_usgs_missing_envelope_fields_protocol(tmp_path):
    store_mod = submodule("store")
    for payload in ({}, {"value": {}}, {"value": {"timeSeries": "no"}}, []):
        fetcher = FakeFetcher().on("GET", "nwis/iv/", payload)
        with pytest.raises(store_mod.WaterError) as excinfo:
            _store(tmp_path, fetcher).gauge("usgs", "01646500")
        assert excinfo.value.reason == "protocol"


# ── CLI ──────────────────────────────────────────────────────────────────────


def test_cli_root_help(tmp_path):
    module = load_package()
    host = TestHost(module.plugin, services=_fake_services(tmp_path), plugin_id="water-watch")
    with host:
        result = host.run_command("water", [])
    assert result.status == 0
    assert "eva water status" in result.text
    assert "eva water nearby" in result.text


def test_cli_status_and_marine(tmp_path, monkeypatch):
    module = load_package()
    fetcher = FakeFetcher().on("GET", "realtime2/44025.txt", NDBC_44025)
    _patch_transport(monkeypatch, fetcher)
    host = TestHost(module.plugin, services=_fake_services(tmp_path), plugin_id="water-watch")
    with host:
        status = host.run_command("water status", [])
        assert status.status == 0
        assert "USGS" in status.text and "NDBC" in status.text
        assert "checked 2027-01-02" in status.text

        status_json = host.run_command("water status", ["--json"])
        assert status_json.status == 0
        payload = json.loads(status_json.text)
        assert payload["sources"]["usgs"]["endpoint"].endswith("/nwis/iv/")

        marine = host.run_command("water marine", ["44025"])
        assert marine.status == 0
        assert "NDBC 44025 at 2027-01-02T15:10:00Z" in marine.text
        assert "wave 1.4 m" in marine.text
        assert "period 11 s" in marine.text

        marine_json = host.run_command("water marine", ["44025", "--json"])
        assert marine_json.status == 0
        assert json.loads(marine_json.text)["wave_height_m"] == 1.4


def test_cli_gauge_and_nearby(tmp_path, monkeypatch):
    load_package()

    def handler(request):
        url = request.full_url
        if "nwis/iv/" in url:
            if "sites=01646305,01646500" in url or "sites=01646500,01646305" in url:
                return _usgs_payload(
                    [
                        _usgs_series(site="01646500", code="00060", value="25500"),
                        _usgs_series(site="01646305", code="00060", value="0.49"),
                    ]
                )
            return USGS_SITE_JSON
        if "nwis/site/" in url:
            return USGS_SITE_RDB
        if "hydrometric-realtime" in url:
            return ECCC_REALTIME_STATION
        raise AssertionError(url)

    fetcher = FakeFetcher().on("GET", "", handler)
    _patch_transport(monkeypatch, fetcher)
    module = load_package()
    host = TestHost(module.plugin, services=_fake_services(tmp_path), plugin_id="water-watch")
    with host:
        gauge = host.run_command("water gauge", ["01646500", "--source", "usgs"])
        assert gauge.status == 0
        assert "01646500 [usgs]" in gauge.text
        assert "discharge 25500 ft3/s [P]" in gauge.text
        assert "gage_height 5.35 ft [P]" in gauge.text

        gauge_json = host.run_command(
            "water gauge", ["01646500", "--source", "usgs", "--params", "00060", "--json"]
        )
        assert gauge_json.status == 0
        data = json.loads(gauge_json.text)
        assert data["site_id"] == "01646500"

        canada = host.run_command("water gauge", ["02GA016", "--source", "canada", "--json"])
        assert canada.status == 0
        cdata = json.loads(canada.text)
        assert cdata["source"] == "canada"
        assert cdata["values"][0]["parameter"] == "water_level"

        nearby = host.run_command(
            "water nearby",
            ["--lat", "38.94", "--lon", "-77.12", "--radius-km", "10", "--source", "usgs", "--limit", "5", "--json"],
        )
        assert nearby.status == 0
        ndata = json.loads(nearby.text)
        assert ndata["count"] == 2
        assert ndata["source"] == "usgs"

        nearby_text = host.run_command(
            "water nearby",
            ["--lat", "38.94", "--lon", "-77.12", "--radius-km", "10", "--source", "usgs", "--limit", "1"],
        )
        assert nearby_text.status == 0
        assert "Nearby water gauges: 1 shown" in nearby_text.text
        assert "01646500" in nearby_text.text


def test_cli_errors_exit_one(tmp_path, monkeypatch):
    module = load_package()
    fetcher = FakeFetcher().on(
        "GET", "realtime2/ZZZZZ.txt", FakeResponse(raw="not found", status=404)
    )
    _patch_transport(monkeypatch, fetcher)
    host = TestHost(module.plugin, services=_fake_services(tmp_path), plugin_id="water-watch")
    with host:
        missing = host.run_command("water marine", ["ZZZZZ"])
        assert missing.status == 1
        assert missing.text.startswith("✗")
        assert "404" in missing.text

        bad_id = host.run_command("water marine", ["ABC"])
        assert bad_id.status == 1
        assert bad_id.text.startswith("✗")
        assert "5 letters" in bad_id.text

        no_lat = host.run_command("water nearby", ["--lon", "-77.12"])
        assert no_lat.status == 1
        assert no_lat.text.startswith("✗")

        bad_radius = host.run_command(
            "water nearby", ["--lat", "38.9", "--lon", "-77.1", "--radius-km", "200"]
        )
        assert bad_radius.status == 1
        assert bad_radius.text.startswith("✗")
        assert "100" in bad_radius.text

        gauge_no_source = host.run_command("water gauge", ["01646500"])
        assert gauge_no_source.status == 1
        assert gauge_no_source.text.startswith("✗")


def test_cli_direct_context_handlers(tmp_path, monkeypatch):
    fetcher = FakeFetcher()
    fetcher.on("GET", "nwis/iv/", USGS_SITE_JSON)
    fetcher.on("GET", "realtime2/44025.txt", NDBC_44025)
    _patch_transport(monkeypatch, fetcher)
    services = _services(tmp_path)
    ctx = CliContext(plugin_id="water-watch", services=services)
    load_package()
    assert _cli_callback("water")(ctx, {}).status == 0
    status = _cli_callback("water status")(ctx, {"json": True})
    assert json.loads(status.text)["ok"] is True
    gauge = _cli_callback("water gauge")(ctx, {"site_id": "01646500", "source": "usgs", "json": True})
    assert json.loads(gauge.text)["site_id"] == "01646500"
    marine = _cli_callback("water marine")(ctx, {"station_id": "44025", "json": True})
    assert json.loads(marine.text)["station"] == "44025"
    bad = _cli_callback("water marine")(ctx, {"station_id": "BAD"})
    assert bad.status == 1 and bad.text.startswith("✗")
