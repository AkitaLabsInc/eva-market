"""eu-macro-desk: Eurostat JSON-stat, ECB SDMX-JSON, filters, tools and CLI (offline)."""
from __future__ import annotations

import json

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from eu_macro_desk_test_support import ROOT, load_package, submodule

PLUGIN_ID = "eu-macro-desk"


class FakeFetcher:
    def __init__(self, routes):
        self.routes = sorted(routes, key=lambda item: -len(item[0]))
        self.requests = []

    def __call__(self, url, *, method="GET", headers=None, body=None, timeout=20.0):
        self.requests.append({"url": url, "method": method, "headers": dict(headers or {}),
                              "body": body, "timeout": timeout})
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


EUROSTAT_HICP = {
    "version": "2.0",
    "class": "dataset",
    "label": "HICP - monthly data (annual rate of change)",
    "source": "ESTAT",
    "updated": "2026-02-06T23:00:00+0100",
    "value": {"0": 3.1, "1": 2.7, "2": 2.3, "3": 2.4},
    "status": {"3": "e"},
    "id": ["freq", "unit", "coicop", "geo", "time"],
    "size": [1, 1, 1, 1, 4],
    "dimension": {
        "freq": {"label": "Time frequency", "category": {"index": {"M": 0}, "label": {"M": "Monthly"}}},
        "unit": {"label": "Unit of measure", "category": {"index": {"RCH_A": 0}, "label": {"RCH_A": "Annual rate of change"}}},
        "coicop": {"label": "Classification of individual consumption", "category": {"index": {"CP00": 0}, "label": {"CP00": "All-items HICP"}}},
        "geo": {"label": "Geopolitical entity", "category": {"index": {"DE": 0}, "label": {"DE": "Germany"}}},
        "time": {"label": "Time", "category": {
            "index": {"2024-01": 0, "2024-02": 1, "2024-03": 2, "2024-04": 3},
            "label": {"2024-01": "2024-01", "2024-02": "2024-02", "2024-03": "2024-03", "2024-04": "2024-04"},
        }},
    },
}

EUROSTAT_MULTI = {
    "version": "2.0",
    "class": "dataset",
    "label": "Two-geo series",
    "source": "ESTAT",
    "updated": "2026-01-01T00:00:00+0100",
    "value": {"0": 1.0, "1": 1.1, "2": 2.0, "3": 2.1},
    "id": ["geo", "time"],
    "size": [2, 2],
    "dimension": {
        "geo": {"label": "Geo", "category": {"index": {"DE": 0, "FR": 1}, "label": {"DE": "Germany", "FR": "France"}}},
        "time": {"label": "Time", "category": {
            "index": {"2024-01": 0, "2024-02": 1}, "label": {"2024-01": "2024-01", "2024-02": "2024-02"},
        }},
    },
}

ECB_EXR = {
    "header": {"id": "abc", "prepared": "2027-01-02T04:03:39.355+00:00", "sender": {"id": "ECB"}},
    "dataSets": [{
        "action": "Replace",
        "series": {
            "0:0:0:0:0": {
                "attributes": [0, None],
                "observations": {
                    "0": [1.0956, 0, 0],
                    "1": [1.0919, 0, 0],
                    "2": [1.0953, 0, 0],
                    "3": [None, 0, 0],
                },
            }
        },
    }],
    "structure": {
        "name": "Exchange Rates",
        "dimensions": {
            "series": [
                {"id": "FREQ", "values": [{"id": "D", "name": "Daily"}]},
                {"id": "CURRENCY", "values": [{"id": "USD", "name": "US dollar"}]},
                {"id": "CURRENCY_DENOM", "values": [{"id": "EUR", "name": "Euro"}]},
                {"id": "EXR_TYPE", "values": [{"id": "SP00", "name": "Spot"}]},
                {"id": "EXR_SUFFIX", "values": [{"id": "A", "name": "Average"}]},
            ],
            "observation": [{
                "id": "TIME_PERIOD",
                "values": [{"id": "2024-01-02"}, {"id": "2024-01-03"},
                           {"id": "2024-01-04"}, {"id": "2024-01-05"}],
            }],
        },
        "attributes": {},
    },
}

DEFAULT_ROUTES = [
    ("eurostat/api/dissemination/statistics/1.0/data/prc_hicp_manr", (200, EUROSTAT_HICP)),
    ("eurostat/api/dissemination/statistics/1.0/data/une_rt_m", (200, EUROSTAT_MULTI)),
    ("data-api.ecb.europa.eu/service/data/EXR/", (200, ECB_EXR)),
]


def _settings(**extra):
    base = {"timeout_seconds": 20, "default_latest_periods": 8,
            "default_observations": 24, "default_max_series": 5}
    base.update(extra)
    return base


def _store(tmp_path, fetcher, **settings):
    store_mod = submodule("store")
    services = FakeServices(profile_home=tmp_path, settings=_settings(**settings)).to_services()
    return store_mod.EuMacroStore(services, fetcher=fetcher, clock=lambda: 1_800_000_000.0)


def _host(tmp_path, **settings):
    module = load_package()
    services = FakeServices(profile_home=tmp_path, settings=_settings(**settings))
    return TestHost(module.plugin, services=services, plugin_id=PLUGIN_ID)


# ── manifest / declarations ────────────────────────────────────────────────────


def test_manifest_and_tool_declarations():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == ["ecb_series", "eurostat_dataset", "macro_status"]
    assert {tool.toolset for tool in module.plugin.tools} == {"eu-macro-desk"}
    assert module.plugin.declarations()["provides_tools"] == names
    assert module.plugin.declarations()["provides_hooks"] == []
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: eu-macro-desk" in text and "manifest_version: 2" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    for name in names:
        assert f"  - {name}" in text
    for key in ("timeout_seconds:", "default_latest_periods:", "default_observations:", "default_max_series:"):
        assert key in text


# ── status ─────────────────────────────────────────────────────────────────────


def test_status_reports_sources_and_limits_without_network(tmp_path):
    fake = FakeFetcher([])
    status = _store(tmp_path, fake).status()
    assert status["ok"] is True and status["plugin"] == "eu-macro-desk"
    assert status["sources"]["eurostat"]["verified"] is True
    assert status["sources"]["ecb"]["verified"] is True
    assert "geo" in status["allowed_eurostat_params"] and "coicop" in status["allowed_eurostat_params"]
    assert status["limits"]["max_observations"] == 100
    assert status["settings"]["default_latest_periods"] == 8
    assert fake.requests == []


# ── Eurostat ───────────────────────────────────────────────────────────────────


def test_eurostat_decode_defaults_and_request_url(tmp_path):
    fake = FakeFetcher(DEFAULT_ROUTES)
    store = _store(tmp_path, fake)
    result = store.eurostat_dataset("prc_hicp_manr", {"geo": "DE", "coicop": "CP00"}, limit=2)
    url = fake.requests[0]["url"]
    assert url.startswith("https://ec.europa.eu/eurostat/api/dissemination/statistics/1.0/data/prc_hicp_manr?")
    assert "geo=DE" in url and "coicop=CP00" in url
    assert "lastTimePeriod=8" in url and "format=JSON" in url and "lang=EN" in url

    assert result["dataset"] == "prc_hicp_manr"
    assert result["label"].startswith("HICP")
    assert result["source"] == "ESTAT" and result["updated"].startswith("2026-02-06")
    assert result["filters"] == {"geo": "DE", "coicop": "CP00", "lastTimePeriod": "8"}
    assert result["total"] == 4 and result["count"] == 2 and result["truncated"] is True
    assert [obs["period"] for obs in result["observations"]] == ["2024-03", "2024-04"]
    assert [obs["value"] for obs in result["observations"]] == [2.3, 2.4]
    latest = result["observations"][-1]
    assert latest["status"] == "e"
    assert latest["codes"] == {"freq": "M", "unit": "RCH_A", "coicop": "CP00", "geo": "DE", "time": "2024-04"}
    assert latest["labels"]["geo"] == "Germany" and latest["labels"]["coicop"] == "All-items HICP"
    dims = {d["id"]: d for d in result["dimensions"]}
    assert dims["time"]["category_count"] == 4
    assert dims["geo"]["categories"] == [{"code": "DE", "label": "Germany"}]
    assert result["fetched_at"] == "2027-01-15T08:00:00Z"


def test_eurostat_multi_dimension_decode_and_time_filter(tmp_path):
    fake = FakeFetcher(DEFAULT_ROUTES)
    store = _store(tmp_path, fake)
    result = store.eurostat_dataset("une_rt_m", {"sinceTimePeriod": "2024-01"}, limit=3)
    url = fake.requests[0]["url"]
    assert "sinceTimePeriod=2024-01" in url and "lastTimePeriod" not in url
    assert result["total"] == 4 and result["count"] == 3 and result["truncated"] is True
    periods = [(o["period"], o["labels"]["geo"], o["value"]) for o in result["observations"]]
    assert periods == [("2024-01", "France", 2.0), ("2024-02", "Germany", 1.1), ("2024-02", "France", 2.1)]
    first = result["observations"][0]
    assert first["codes"] == {"geo": "FR", "time": "2024-01"}


def test_eurostat_empty_values_and_filter_validation(tmp_path):
    store_mod = submodule("store")
    empty = {
        "version": "2.0", "class": "dataset", "label": "Empty", "source": "ESTAT", "updated": "2026-01-01",
        "value": {}, "id": ["geo", "time"], "size": [0, 1],
        "dimension": {
            "geo": {"label": "Geo", "category": {"index": {}, "label": {}}},
            "time": {"label": "Time", "category": {"index": {"2024-01": 0}, "label": {"2024-01": "2024-01"}}},
        },
    }
    store = _store(tmp_path, FakeFetcher([("eurostat/api/", (200, empty))]))
    result = store.eurostat_dataset("une_rt_m", {"geo": "ZZ"})
    assert result["total"] == 0 and result["observations"] == []
    assert any("no values" in note for note in result["notes"])

    good = _store(tmp_path, FakeFetcher(DEFAULT_ROUTES))
    for bad_filters in (
        {"bogus": "x"},
        {"geo": "DE;DROP TABLE"},
        {"geo": "DE,FR,IT,ES,PL,NL,BE,AT,PT,IE,GR,FI,SE,DK,CZ,SK,HU,RO,BG,HR,SI,LT,LV,EE,CY,MT,LU,IS,NO,CH,GB,US,CA,JP,CN,KR,IN,BR,MX,ZA,AU,NZ"},
        {"lastTimePeriod": "999"},
        {"lastTimePeriod": "abc"},
    ):
        with pytest.raises(store_mod.StoreError) as exc:
            good.eurostat_dataset("une_rt_m", bad_filters)
        assert exc.value.reason == "invalid_arguments"
    for bad_dataset in ("Bad Code", "u", "x" * 70, "bad-code"):
        with pytest.raises(store_mod.StoreError) as exc:
            good.eurostat_dataset(bad_dataset)
        assert exc.value.reason == "invalid_arguments"

    fake_explicit = FakeFetcher(DEFAULT_ROUTES)
    _store(tmp_path, fake_explicit).eurostat_dataset("prc_hicp_manr", {"lastTimePeriod": "3"})
    assert "lastTimePeriod=3" in fake_explicit.requests[0]["url"]


def test_eurostat_http_and_parse_errors(tmp_path):
    store_mod = submodule("store")
    missing = _store(tmp_path, FakeFetcher([("eurostat/api/", (404, {"error": "not found"}))]))
    with pytest.raises(store_mod.StoreError) as exc:
        missing.eurostat_dataset("nope_xx")
    assert exc.value.reason == "not_found"

    bad = _store(tmp_path, FakeFetcher([("eurostat/api/", (200, b"not json"))]))
    with pytest.raises(store_mod.StoreError) as exc:
        bad.eurostat_dataset("une_rt_m")
    assert exc.value.reason == "bad_response"

    too_big = _store(tmp_path, FakeFetcher([("eurostat/api/", (200, b"{" + b" " * (4 * 1024 * 1024) + b"}"))]))
    with pytest.raises(store_mod.StoreError) as exc:
        too_big.eurostat_dataset("une_rt_m")
    assert exc.value.reason == "too_large"


# ── ECB ────────────────────────────────────────────────────────────────────────


def test_ecb_decode_and_request_url(tmp_path):
    fake = FakeFetcher(DEFAULT_ROUTES)
    store = _store(tmp_path, fake)
    result = store.ecb_series("exr", "d.usd.eur.sp00.a", start="2024-01-01", end="2024-01-05", limit=2)
    url = fake.requests[0]["url"]
    assert url.startswith("https://data-api.ecb.europa.eu/service/data/EXR/D.USD.EUR.SP00.A?")
    assert "format=jsondata" in url and "startPeriod=2024-01-01" in url and "endPeriod=2024-01-05" in url
    assert result["flow_ref"] == "EXR" and result["key"] == "D.USD.EUR.SP00.A"
    assert result["title"] == "Exchange Rates"
    assert result["prepared"] == "2027-01-02T04:03:39.355+00:00"
    assert result["series_total"] == 1 and result["series_returned"] == 1
    assert result["truncated"] is True and result["limit"] == 2
    entry = result["observations"][0]
    assert entry["series"] == {"FREQ": "D", "CURRENCY": "USD", "CURRENCY_DENOM": "EUR",
                               "EXR_TYPE": "SP00", "EXR_SUFFIX": "A"}
    assert entry["points"] == [{"period": "2024-01-03", "value": 1.0919},
                               {"period": "2024-01-04", "value": 1.0953}]
    assert entry["count"] == 2 and entry["truncated"] is True
    assert result["fetched_at"] == "2027-01-15T08:00:00Z"


def test_ecb_empty_and_validation(tmp_path):
    store_mod = submodule("store")
    empty = {
        "header": {"prepared": "2027-01-02T00:00:00Z"},
        "dataSets": [{"series": {}}],
        "structure": {"name": "Empty flow", "dimensions": {
            "series": [{"id": "FREQ", "values": [{"id": "D"}]}],
            "observation": [{"id": "TIME_PERIOD", "values": []}],
        }},
    }
    store = _store(tmp_path, FakeFetcher([("data-api.ecb.europa.eu/service/data/", (200, empty))]))
    result = store.ecb_series("EXR", "D.USD.EUR.SP00.A")
    assert result["series_total"] == 0 and result["observations"] == [] and result["truncated"] is False
    assert any("no series" in note for note in result["notes"])

    good = _store(tmp_path, FakeFetcher(DEFAULT_ROUTES))
    for flow, key in (("E", "D.USD"), ("EX R", "D.USD"), ("EXR", ""), ("EXR", ".."), ("EXR", "D/USD")):
        with pytest.raises(store_mod.StoreError) as exc:
            good.ecb_series(flow, key)
        assert exc.value.reason == "invalid_arguments"
    for kwargs in ({"start": "2024-13"}, {"start": "2024-02-30"}, {"end": "24"},
                   {"start": "2024-06", "end": "2024-01"}, {"start": "2024-01-02", "end": "2024-01-01"}):
        with pytest.raises(store_mod.StoreError) as exc:
            good.ecb_series("EXR", "D.USD.EUR.SP00.A", **kwargs)
        assert exc.value.reason == "invalid_arguments"

    not_found = _store(tmp_path, FakeFetcher([("data-api.ecb.europa.eu/service/data/", (404, b"<xml>not found</xml>"))]))
    with pytest.raises(store_mod.StoreError) as exc:
        not_found.ecb_series("NOPE", "A.B")
    assert exc.value.reason == "not_found"


def test_ecb_multiple_series_cap(tmp_path):
    many = json.loads(json.dumps(ECB_EXR))
    series = many["dataSets"][0]["series"]
    for i in range(1, 4):
        series[f"0:0:0:0:0"] = series["0:0:0:0:0"]  # same content, distinct key below
    series.clear()
    for i in range(4):
        series[f"{i}:0:0:0:0"] = {
            "observations": {"0": [1.0 + i, 0], "1": [2.0 + i, 0]},
        }
    many["structure"]["dimensions"]["series"][0]["values"] = [{"id": str(i)} for i in range(4)]
    store = _store(tmp_path, FakeFetcher([("data-api.ecb.europa.eu/service/data/", (200, many))]))
    result = store.ecb_series("EXR", "D.USD.EUR.SP00.A", max_series=2, limit=5)
    assert result["series_total"] == 4 and result["series_returned"] == 2
    assert result["truncated"] is True
    assert [entry["series"]["FREQ"] for entry in result["observations"]] == ["0", "1"]
    assert result["observations"][0]["points"][-1] == {"period": "2024-01-03", "value": 2.0}


def test_urllib_fetch_refuses_non_https_without_network():
    store_mod = submodule("store")
    with pytest.raises(store_mod.StoreError) as exc:
        store_mod.urllib_fetch("http://ec.europa.eu/eurostat/api/")
    assert exc.value.reason == "invalid_url"


# ── tools through TestHost ─────────────────────────────────────────────────────


def test_tools_through_testhost(tmp_path, monkeypatch):
    store_mod = submodule("store")
    monkeypatch.setattr(store_mod, "urllib_fetch", FakeFetcher(DEFAULT_ROUTES))
    with _host(tmp_path) as host:
        status = host.call_tool("macro_status", {})
        assert status["plugin"] == "eu-macro-desk"

        euro = host.call_tool("eurostat_dataset", {
            "dataset": "prc_hicp_manr", "filters": {"geo": "DE", "coicop": "CP00"}, "limit": 2,
        })
        assert euro["count"] == 2 and euro["observations"][-1]["value"] == 2.4

        ecb = host.call_tool("ecb_series", {
            "flow_ref": "EXR", "key": "D.USD.EUR.SP00.A", "start": "2024-01-01", "limit": 2,
        })
        assert ecb["series_returned"] == 1 and ecb["observations"][0]["count"] == 2

        bad_filter = host.call_tool("eurostat_dataset", {"dataset": "prc_hicp_manr", "filters": {"evil": "x"}})
        assert isinstance(bad_filter, ToolError) and bad_filter.details["reason"] == "invalid_arguments"

        bad_flow = host.call_tool("ecb_series", {"flow_ref": "EXR", "key": ".."})
        assert isinstance(bad_flow, ToolError) and bad_flow.details["reason"] == "invalid_arguments"


def test_tool_http_failure_is_a_tool_error(tmp_path, monkeypatch):
    store_mod = submodule("store")
    monkeypatch.setattr(store_mod, "urllib_fetch", FakeFetcher([
        ("eurostat/api/", (503, b"down")),
        ("data-api.ecb.europa.eu/service/data/", (404, b"unknown flow")),
    ]))
    with _host(tmp_path) as host:
        euro = host.call_tool("eurostat_dataset", {"dataset": "une_rt_m"})
        assert isinstance(euro, ToolError) and euro.details["reason"] == "upstream"
        ecb = host.call_tool("ecb_series", {"flow_ref": "NOPE", "key": "A.B"})
        assert isinstance(ecb, ToolError) and ecb.details["reason"] == "not_found"


def test_tool_argument_validation(tmp_path):
    with _host(tmp_path) as host:
        with pytest.raises(ArgumentError):
            host.call_tool("eurostat_dataset", {"dataset": "une_rt_m", "limit": 101})
        with pytest.raises(ArgumentError):
            host.call_tool("eurostat_dataset", {"dataset": "une_rt_m", "filters": {"geo": 1}})
        with pytest.raises(ArgumentError):
            host.call_tool("ecb_series", {"flow_ref": "E", "key": "D.USD"})
        with pytest.raises(ArgumentError):
            host.call_tool("ecb_series", {"flow_ref": "EXR", "key": "D.USD", "max_series": 21})


# ── CLI ────────────────────────────────────────────────────────────────────────


def test_cli_commands_and_errors(tmp_path, monkeypatch):
    store_mod = submodule("store")
    monkeypatch.setattr(store_mod, "urllib_fetch", FakeFetcher(DEFAULT_ROUTES))
    with _host(tmp_path) as host:
        root = host.run_command("eu-macro", [])
        assert root.status == 0 and "Usage: eva eu-macro status" in root.text

        status = host.run_command("eu-macro status", ["--json"])
        assert status.status == 0 and json.loads(status.text)["plugin"] == "eu-macro-desk"

        euro = host.run_command("eu-macro eurostat", [
            "prc_hicp_manr", "--geo", "DE", "--limit", "2", "--json",
        ])
        assert euro.status == 0
        payload = json.loads(euro.text)
        assert payload["count"] == 2 and payload["filters"]["lastTimePeriod"] == "8"

        filtered = host.run_command("eu-macro eurostat", [
            "une_rt_m", "--filters", '{"sinceTimePeriod": "2024-01"}', "--json",
        ])
        assert filtered.status == 0 and json.loads(filtered.text)["total"] == 4

        ecb = host.run_command("eu-macro ecb", [
            "EXR", "D.USD.EUR.SP00.A", "--start", "2024-01-01", "--json",
        ])
        assert ecb.status == 0 and json.loads(ecb.text)["series_total"] == 1

        bad_json = host.run_command("eu-macro eurostat", ["une_rt_m", "--filters", "{not json"])
        assert bad_json.status == 1 and bad_json.text.startswith("✗")

        bad_filter = host.run_command("eu-macro eurostat", ["une_rt_m", "--filters", '{"nope": "x"}'])
        assert bad_filter.status == 1 and bad_filter.text.startswith("✗")

        bad_ecb = host.run_command("eu-macro ecb", ["EXR", ".."])
        assert bad_ecb.status == 1 and bad_ecb.text.startswith("✗")
