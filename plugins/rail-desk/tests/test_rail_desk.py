"""rail-desk: TfL, MTA alerts JSON and Amtraker v3 normalization (offline)."""
from __future__ import annotations

import io
import json
import urllib.error
from urllib.parse import parse_qs, urlsplit

import pytest
from hermes_sdk import CliResult, ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from rail_desk_test_support import ROOT, load_package, submodule

PLUGIN_ID = "rail-desk"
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


TFL_STATUS_ALL = [
    {
        "id": "victoria",
        "name": "Victoria",
        "modeName": "tube",
        "lineStatuses": [
            {
                "statusSeverity": 6,
                "statusSeverityDescription": "Severe Delays",
                "reason": "Victoria Line: Severe delays while a points failure is fixed.",
                "validityPeriods": [
                    {
                        "fromDate": "2027-01-02T15:39:36Z",
                        "toDate": "2027-01-03T01:29:00Z",
                        "isNow": True,
                    }
                ],
            }
        ],
    },
    {
        "id": "bakerloo",
        "name": "Bakerloo",
        "modeName": "tube",
        "lineStatuses": [
            {"statusSeverity": 10, "statusSeverityDescription": "Good Service"}
        ],
    },
    {
        "id": "dlr",
        "name": "DLR",
        "modeName": "dlr",
        "lineStatuses": [
            {
                "statusSeverity": 9,
                "statusSeverityDescription": "Minor Delays",
                "reason": "Minor delays due to staff shortages.",
            }
        ],
    },
]

TFL_VICTORIA = [TFL_STATUS_ALL[0]]

TFL_ARRIVALS = [
    {
        "id": "-403",
        "lineId": "circle",
        "lineName": "Circle",
        "stationName": "Victoria Underground Station",
        "platformName": "Westbound - Platform 1",
        "destinationName": "Edgware Road (Circle Line) Underground Station",
        "towards": "Edgware Road (Circle)",
        "expectedArrival": "2027-01-02T15:47:45Z",
        "timeToStation": 300,
        "modeName": "tube",
    },
    {
        "id": "-404",
        "lineId": "victoria",
        "lineName": "Victoria",
        "stationName": "Victoria Underground Station",
        "platformName": "Northbound - Platform 2",
        "destinationName": "Walthamstow Central Underground Station",
        "towards": "Walthamstow Central",
        "expectedArrival": "2027-01-02T15:44:00Z",
        "timeToStation": 60,
        "modeName": "tube",
    },
    {
        "id": "-405",
        "lineId": "district",
        "lineName": "District",
        "destinationName": "Upminster Underground Station",
        "towards": "Upminster",
        "expectedArrival": "2027-01-02T15:50:00Z",
        "timeToStation": 420,
        "modeName": "tube",
    },
]

MTA_ALL_ALERTS = {
    "header": {"gtfs_realtime_version": "2.0"},
    "entity": [
        {
            "id": "lmm:alert:1",
            "alert": {
                "active_period": [{"start": 1798902110, "end": 1798905710}],
                "informed_entity": [{"agency_id": "MTASBWY", "route_id": "F"}],
                "header_text": {
                    "translation": [
                        {"text": "[F] trains are running with delays.", "language": "en"},
                        {"text": "<p>[F] trains are running with delays.</p>", "language": "en-html"},
                    ]
                },
                "description_text": {
                    "translation": [
                        {"text": "Expect delays in both directions.", "language": "en"}
                    ]
                },
                "transit_realtime.mercury_alert": {"alert_type": "Delays"},
            },
        },
        {
            "id": "lmm:alert:2",
            "alert": {
                "active_period": [{"start": 1798902110}],
                "informed_entity": [{"agency_id": "MNR", "route_id": "12"}],
                "header_text": {
                    "translation": [{"text": "Metro-North notice.", "language": "en"}]
                },
                "transit_realtime.mercury_alert": {"alert_type": "Planned - Stops Skipped"},
            },
        },
        {
            "id": "lmm:alert:3",
            "alert": {
                "informed_entity": [{"agency_id": "LI"}],
                "header_text": {"translation": [{"text": "LIRR notice.", "language": "en"}]},
            },
        },
    ],
}

AMTRAKER_TRAINS = {
    "1": [
        {
            "dataSource": "amtraker-v3",
            "routeName": "Sunset Limited",
            "trainNum": "1",
            "trainNumRaw": "1",
            "trainID": "1-2",
            "lat": 29.91,
            "lon": -90.17,
            "velocity": 13.2,
            "trainState": "Active",
            "statusMsg": "",
            "updatedAt": "2027-01-02T10:41:41-05:00",
            "lastValTS": "2027-01-02T09:40:40-06:00",
            "provider": "Amtrak",
            "origName": "New Orleans",
            "destName": "Los Angeles Union",
        }
    ],
    "8": [
        {
            "routeName": "Empire Builder",
            "trainNum": "8",
            "trainID": "8-31",
            "lat": 48.12,
            "lon": -106.3,
            "velocity": 55,
            "trainState": "Active",
            "statusMsg": "On Time",
            "updatedAt": "2027-01-02T10:42:00-05:00",
            "provider": "Amtrak",
        }
    ],
    "b5312": [
        {
            "routeName": "Bus 5312",
            "trainNum": "b5312",
            "trainID": "b5312",
            "lat": 40.0,
            "lon": -75.0,
            "velocity": 0,
            "trainState": "Active",
            "updatedAt": "2027-01-02T10:43:00-05:00",
        }
    ],
}


def _settings(**extra):
    base = {"timeout_seconds": 20, "tfl_app_key": ""}
    base.update(extra)
    return base


def _store(tmp_path, fetcher, **settings):
    store_mod = submodule("store")
    services = FakeServices(
        profile_home=tmp_path, settings=_settings(**settings)
    ).to_services()
    return store_mod.RailStore(services, fetcher=fetcher, clock=lambda: CLOCK)


def _host(tmp_path, **settings):
    module = load_package()
    services = FakeServices(profile_home=tmp_path, settings=_settings(**settings))
    return TestHost(module.plugin, services=services, plugin_id=PLUGIN_ID)


@pytest.fixture(autouse=True)
def _clear_env(monkeypatch):
    monkeypatch.delenv("TFL_APP_KEY", raising=False)


# ── manifest / declarations ────────────────────────────────────────────────────


def test_manifest_and_tool_declarations():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == ["rail_alerts", "rail_arrivals", "rail_status", "rail_trains"]
    assert {tool.toolset for tool in module.plugin.tools} == {"rail-desk"}
    declarations = module.plugin.declarations()
    assert declarations["provides_tools"] == names
    assert declarations["provides_hooks"] == []
    assert declarations["provides_middleware"] == []
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: rail-desk" in text and "manifest_version: 2" in text
    assert "kind: standalone" in text and "version: 0.1.0" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    for name in names:
        assert f"  - {name}" in text
    for key in ("timeout_seconds:", "tfl_app_key:"):
        assert key in text


# ── status ─────────────────────────────────────────────────────────────────────


def test_status_reports_sources_without_network_and_redacts_key(tmp_path):
    fake = FakeFetcher([])
    status = _store(tmp_path, fake, tfl_app_key="tfl-secret-123").status()
    assert status["ok"] is True and status["plugin"] == "rail-desk"
    assert status["sources"]["tfl"]["verified"] is True
    assert status["sources"]["tfl"]["configured"] is True
    assert status["sources"]["tfl"]["key_source"] == "settings"
    assert status["sources"]["mta"]["verified"] is True
    assert status["sources"]["amtraker"]["verified"] is True
    assert status["sources"]["via_rail"]["link_only"] is True
    assert status["sources"]["via_rail"]["api_available"] is False
    assert status["sources"]["sf511"]["skipped"] is True
    assert status["timeout_seconds"] == 20.0
    assert status["limits"]["max_arrivals_limit"] == 20
    assert status["attribution"]["amtraker"] and "https://amtraker.com" in status["attribution"]["amtraker"]
    assert status["verified"] == "2027-01-02"
    dumped = json.dumps(status)
    assert "tfl-secret-123" not in dumped
    assert fake.requests == []


def test_tfl_key_from_env_and_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("TFL_APP_KEY", "env-tfl-key")
    status = _store(tmp_path, FakeFetcher([])).status()
    assert status["sources"]["tfl"]["configured"] is True
    assert status["sources"]["tfl"]["key_source"] == "env"
    assert "env-tfl-key" not in json.dumps(status)
    monkeypatch.delenv("TFL_APP_KEY")
    services = FakeServices(
        profile_home=tmp_path,
        settings=_settings(),
        secrets={"TFL_APP_KEY": "secret-tfl"},
    ).to_services()
    status = submodule("store").RailStore(services).status()
    assert status["sources"]["tfl"]["key_source"] == "secrets"
    assert "secret-tfl" not in json.dumps(status)


# ── alerts: TfL ────────────────────────────────────────────────────────────────


def test_tfl_alerts_normalization_good_service_and_line_filter(tmp_path):
    fake = FakeFetcher(
        [
            ("/Line/Mode/", (200, TFL_STATUS_ALL)),
            ("/Line/victoria/Status", (200, TFL_VICTORIA)),
        ]
    )
    store = _store(tmp_path, fake)
    result = store.alerts(network="tfl", limit=25)
    assert result["count"] == 2 and result["lines_scanned"] == 3
    assert result["alerts"][0]["line_id"] == "victoria"
    assert result["alerts"][0]["line_name"] == "Victoria"
    assert result["alerts"][0]["mode"] == "tube"
    assert result["alerts"][0]["status_code"] == "6"
    assert result["alerts"][0]["status_severity"] == "Severe Delays"
    assert result["alerts"][0]["description"] == "Severe Delays"
    assert "points failure" in result["alerts"][0]["reason"]
    assert result["alerts"][0]["valid_from"] == "2027-01-02T15:39:36Z"
    assert result["alerts"][0]["valid_to"] == "2027-01-03T01:29:00Z"
    assert result["alerts"][1]["line_id"] == "dlr" and result["alerts"][1]["mode"] == "dlr"
    q = _query(fake.requests[0]["url"])
    assert q["detail"] == ["true"] and "app_key" not in q

    with_good = store.alerts(network="london", include_good_service=True)
    assert with_good["count"] == 3
    assert with_good["alerts"][1]["status_severity"] == "Good Service"

    line = store.alerts(network="tfl", line="victoria")
    assert line["count"] == 1 and line["line"] == "victoria"
    assert "/Line/victoria/Status" in fake.requests[-1]["url"]

    all_limited = store.alerts(network="tfl", include_good_service=False, limit=1)
    assert all_limited["count"] == 1


def test_tfl_alerts_no_disruptions_note_and_validation(tmp_path):
    fake = FakeFetcher(
        [
            (
                "/Line/Mode/",
                (
                    200,
                    [
                        {
                            "id": "bakerloo",
                            "name": "Bakerloo",
                            "modeName": "tube",
                            "lineStatuses": [
                                {"statusSeverity": 10, "statusSeverityDescription": "Good Service"}
                            ],
                        }
                    ],
                ),
            )
        ]
    )
    store = _store(tmp_path, fake)
    result = store.alerts()
    assert result["count"] == 0 and any("Good Service" in n for n in result["notes"])
    with pytest.raises(submodule("store").StoreError) as exc:
        store.alerts(network="paris")
    assert exc.value.reason == "invalid_arguments"
    with pytest.raises(submodule("store").StoreError) as exc:
        store.alerts(line="victoria line!")
    assert exc.value.reason == "invalid_arguments"


def test_tfl_app_key_is_appended_and_redacted(tmp_path):
    fake = FakeFetcher([("/Line/Mode/", (200, TFL_STATUS_ALL))])
    store = _store(tmp_path, fake, tfl_app_key="tfl-secret-123")
    result = store.alerts(limit=1)
    q = _query(fake.requests[0]["url"])
    assert q["app_key"] == ["tfl-secret-123"] and q["detail"] == ["true"]
    assert "tfl-secret-123" not in json.dumps(result)

    # upsteam errors must not echo the key either
    failing = _store(
        tmp_path,
        FakeFetcher([("/Line/Mode/", (429, {"message": "Too many requests"}))]),
        tfl_app_key="tfl-secret-123",
    )
    with pytest.raises(submodule("store").StoreError) as exc:
        failing.alerts()
    assert exc.value.reason == "rate_limit"
    assert "tfl-secret-123" not in str(exc.value)


# ── alerts: MTA ────────────────────────────────────────────────────────────────


def test_mta_alerts_normalization_and_line_filter(tmp_path):
    fake = FakeFetcher([("camsys%2Fall-alerts.json", (200, MTA_ALL_ALERTS))])
    store = _store(tmp_path, fake)
    result = store.alerts(network="mta")
    assert result["network"] == "mta" and result["entities_scanned"] == 3
    assert result["count"] == 3
    first = result["alerts"][0]
    assert first["line_id"] == "F" and first["line_name"] == "F"
    assert first["mode"] == "subway"
    assert first["status_code"] == "Delays"
    assert first["description"] == "[F] trains are running with delays."
    assert first["reason"] == "Expect delays in both directions."
    assert first["valid_from"] == submodule("store")._iso_epoch(1798902110)
    assert first["valid_to"] == submodule("store")._iso_epoch(1798905710)
    assert first["alert_id"] == "lmm:alert:1" and first["routes"] == ["F"]
    second = result["alerts"][1]
    assert second["line_id"] == "12" and second["mode"] == "metro-north"
    assert second["status_code"] == "Planned - Stops Skipped"
    third = result["alerts"][2]
    assert third["line_id"] == "LI" and third["mode"] == "lirr"
    assert third["line_name"] == "LIRR"

    filtered = store.alerts(network="mta", line="f")
    assert filtered["count"] == 1 and filtered["alerts"][0]["line_id"] == "F"
    none = store.alerts(network="mta", line="ZZ")
    assert none["count"] == 0 and any("No MTA alerts" in n for n in none["notes"])


# ── arrivals ───────────────────────────────────────────────────────────────────


def test_arrivals_normalization_filter_sort_and_limit(tmp_path):
    fake = FakeFetcher([("/StopPoint/", (200, TFL_ARRIVALS))])
    store = _store(tmp_path, fake)
    result = store.arrivals("940GZZLUVIC", limit=2)
    assert result["stop_id"] == "940GZZLUVIC"
    assert result["count"] == 2
    assert result["arrivals"][0]["line"] == "Victoria"
    assert result["arrivals"][0]["time_to_station_min"] == 1.0
    assert result["arrivals"][0]["towards"] == "Walthamstow Central"
    assert result["arrivals"][0]["platform"] == "Northbound - Platform 2"
    assert result["arrivals"][0]["expected_arrival"] == "2027-01-02T15:44:00Z"
    assert result["arrivals"][1]["line"] == "Circle"
    assert result["arrivals"][1]["time_to_station_min"] == 5.0
    assert "/StopPoint/940GZZLUVIC/Arrivals" in fake.requests[0]["url"]

    filtered = store.arrivals("940GZZLUVIC", line="circle")
    assert filtered["count"] == 1 and filtered["arrivals"][0]["line"] == "Circle"
    district = store.arrivals("940GZZLUVIC", line="district")
    assert district["count"] == 1 and district["arrivals"][0]["towards"] == "Upminster"

    with pytest.raises(submodule("store").StoreError) as exc:
        store.arrivals("not a stop!")
    assert exc.value.reason == "invalid_arguments"


def test_arrivals_empty_note(tmp_path):
    store = _store(tmp_path, FakeFetcher([("/StopPoint/", (200, []))]))
    result = store.arrivals("940GZZLUVIC")
    assert result["count"] == 0 and any("No upcoming arrivals" in n for n in result["notes"])


# ── trains ─────────────────────────────────────────────────────────────────────


def test_amtraker_trains_normalization_filter_and_limit(tmp_path):
    fake = FakeFetcher([("/v3/trains", (200, AMTRAKER_TRAINS))])
    store = _store(tmp_path, fake)
    result = store.trains(limit=2)
    assert result["provider"] == "amtraker" and result["scanned"] == 3
    assert result["count"] == 2
    first = result["trains"][0]
    assert first["train_num"] == "1" and first["route_name"] == "Sunset Limited"
    assert first["lat"] == 29.91 and first["lon"] == -90.17
    assert first["speed"] == 13.2
    assert first["status"] == "Active"
    assert first["last_updated"] == "2027-01-02T10:41:41-05:00"
    assert first["train_id"] == "1-2"
    assert first["origin"] == "New Orleans"
    assert result["trains"][1]["train_num"] == "8"
    assert result["trains"][1]["status"] == "On Time"
    assert "https://amtraker.com" in result["attribution"]["amtraker"]

    one = store.trains(train_num="8")
    assert one["count"] == 1 and one["trains"][0]["route_name"] == "Empire Builder"
    by_id = store.trains(train_num="1-2")
    assert by_id["count"] == 1 and by_id["trains"][0]["train_num"] == "1"
    none = store.trains(train_num="999")
    assert none["count"] == 0 and any("No Amtraker trains" in n for n in none["notes"])

    with pytest.raises(submodule("store").StoreError) as exc:
        store.trains(provider="railway")
    assert exc.value.reason == "invalid_arguments"
    with pytest.raises(submodule("store").StoreError) as exc:
        store.trains(train_num="bad train!")
    assert exc.value.reason == "invalid_arguments"


# ── handlers / tools / CLI ─────────────────────────────────────────────────────


def test_handlers_return_toolerror_never_raise(tmp_path, monkeypatch):
    tools_mod = submodule("tools")
    store_mod = submodule("store")
    services = FakeServices(profile_home=tmp_path, settings=_settings()).to_services()
    assert tools_mod.handle_status(services)["ok"] is True
    # handler creates its own store; patch urllib_fetch to produce a bad shape
    monkeypatch.setattr(
        store_mod,
        "urllib_fetch",
        FakeFetcher([("/Line/Mode/", (200, {"bad": "shape"}))]),
    )
    result = tools_mod.handle_alerts(services, tools_mod.AlertsParams())
    assert isinstance(result, ToolError) and result.details["reason"] == "bad_response"
    result = tools_mod.handle_arrivals(services, tools_mod.ArrivalsParams(stop_id="bad stop!"))
    assert isinstance(result, ToolError) and result.details["reason"] == "invalid_arguments"
    result = tools_mod.handle_trains(
        services, tools_mod.TrainsParams(provider="amtraker", train_num="bad train!")
    )
    assert isinstance(result, ToolError) and result.details["reason"] == "invalid_arguments"


def test_tools_and_cli_through_testhost(tmp_path, monkeypatch):
    store_mod = submodule("store")
    fetcher = FakeFetcher(
        [
            ("/Line/victoria/Status", (200, TFL_VICTORIA)),
            ("/Line/Mode/", (200, TFL_STATUS_ALL)),
            ("/StopPoint/", (200, TFL_ARRIVALS)),
            ("camsys%2Fall-alerts.json", (200, MTA_ALL_ALERTS)),
            ("/v3/trains", (200, AMTRAKER_TRAINS)),
        ]
    )
    monkeypatch.setattr(store_mod, "urllib_fetch", fetcher)
    with _host(tmp_path, tfl_app_key="tfl-key-123") as host:
        status = host.call_tool("rail_status", {})
        assert status["sources"]["tfl"]["configured"] is True

        alerts = host.call_tool("rail_alerts", {"network": "tfl", "limit": 5})
        assert alerts["count"] == 2
        mta = host.call_tool("rail_alerts", {"network": "mta", "line": "F"})
        assert mta["count"] == 1

        arrivals = host.call_tool("rail_arrivals", {"stop_id": "940GZZLUVIC", "limit": 2})
        assert arrivals["count"] == 2
        trains = host.call_tool("rail_trains", {"limit": 2})
        assert trains["count"] == 2

        with pytest.raises(ArgumentError):
            host.call_tool("rail_alerts", {"limit": 51})
        with pytest.raises(ArgumentError):
            host.call_tool("rail_arrivals", {"stop_id": "940GZZLUVIC", "limit": 21})
        with pytest.raises(ArgumentError):
            host.call_tool("rail_trains", {"limit": 26})
        with pytest.raises(ArgumentError):
            host.call_tool("rail_alerts", {"network": "paris"})

        root = host.run_command("rail", [])
        assert isinstance(root, CliResult) and root.status == 0
        assert "Usage: eva rail status" in root.text

        cli_status = host.run_command("rail status", ["--json"])
        assert cli_status.status == 0
        assert json.loads(cli_status.text)["plugin"] == "rail-desk"
        assert "TfL keyless" in host.run_command("rail status", []).text

        cli_alerts = host.run_command("rail alerts", ["--limit", "5", "--json"])
        assert cli_alerts.status == 0 and json.loads(cli_alerts.text)["count"] == 2
        assert "Severe Delays" in host.run_command("rail alerts", ["--limit", "5"]).text

        cli_mta = host.run_command("rail alerts", ["--network", "mta", "--line", "F", "--json"])
        assert cli_mta.status == 0 and json.loads(cli_mta.text)["count"] == 1

        cli_arr = host.run_command(
            "rail arrivals", ["940GZZLUVIC", "--limit", "2", "--json"]
        )
        assert cli_arr.status == 0 and json.loads(cli_arr.text)["count"] == 2
        assert "Victoria" in host.run_command(
            "rail arrivals", ["940GZZLUVIC", "--limit", "2"]
        ).text

        cli_trains = host.run_command("rail trains", ["--limit", "2", "--json"])
        assert cli_trains.status == 0 and json.loads(cli_trains.text)["count"] == 2
        human_trains = host.run_command("rail trains", ["--limit", "2"])
        assert human_trains.status == 0 and "Sunset Limited" in human_trains.text
        assert "Amtraker.com" in human_trains.text

        cli_train = host.run_command("rail trains", ["--train-num", "8", "--json"])
        assert cli_train.status == 0 and json.loads(cli_train.text)["count"] == 1

    # CLI error path: upstream 429
    monkeypatch.setattr(
        store_mod,
        "urllib_fetch",
        FakeFetcher([("/Line/Mode/", (429, {"message": "rate limited"}))]),
    )
    with _host(tmp_path) as host:
        failed = host.run_command("rail alerts", [])
        assert failed.status == 1 and failed.text.startswith("✗")
        assert "HTTP 429" in failed.text


# ── HTTP / transport edges ─────────────────────────────────────────────────────


def test_http_error_mapping_and_response_edges(tmp_path):
    store_mod = submodule("store")
    limited = _store(tmp_path, FakeFetcher([("/Line/Mode/", (429, {"message": "slow down"}))]))
    with pytest.raises(store_mod.StoreError) as exc:
        limited.alerts()
    assert exc.value.reason == "rate_limit"

    bad_json = _store(tmp_path, FakeFetcher([("/Line/Mode/", (200, "<html>no</html>"))]))
    with pytest.raises(store_mod.StoreError) as exc:
        bad_json.alerts()
    assert exc.value.reason == "bad_response"

    too_big = _store(
        tmp_path,
        FakeFetcher([("/Line/Mode/", (200, b"{" + b" " * (4 * 1024 * 1024) + b"}"))]),
    )
    with pytest.raises(store_mod.StoreError) as exc:
        too_big.alerts()
    assert exc.value.reason == "too_large"

    bad_shape = _store(tmp_path, FakeFetcher([("/v3/trains", (200, ["not", "a", "dict"]))]))
    with pytest.raises(store_mod.StoreError) as exc:
        bad_shape.trains()
    assert exc.value.reason == "bad_response"

    network_error = _store(tmp_path, lambda *a, **k: (_ for _ in ()).throw(OSError("down")))
    with pytest.raises(store_mod.StoreError) as exc:
        network_error.alerts()
    assert exc.value.reason == "network"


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
        opener(FakeResponse(200, b'{"header":{},"entity":[]}', {"Content-Type": "application/json"})),
    )
    status, headers, raw = store_mod.urllib_fetch(
        "https://api.tfl.gov.uk/Line/Mode/tube/Status?detail=true", headers={"X-Test": "1"}, timeout=7
    )
    assert status == 200 and raw.startswith(b"{")
    assert headers["content-type"] == "application/json"
    request = calls[-1]["request"]
    assert request.full_url.startswith("https://api.tfl.gov.uk/")
    assert request.get_method() == "GET"
    assert "EvaRailDesk/0.1" in request.get_header("User-agent")
    assert request.get_header("X-test") == "1"
    assert calls[-1]["timeout"] == 7.0

    for bad in ("http://api.tfl.gov.uk/Line/Mode/tube/Status", "https://user:pass@api.tfl.gov.uk/Line/Mode/tube/Status"):
        with pytest.raises(store_mod.StoreError) as exc:
            store_mod.urllib_fetch(bad)
        assert exc.value.reason == "invalid_url"

    body = io.BytesIO(b'{"message":"Too many requests"}')
    err = urllib.error.HTTPError(
        "https://api.tfl.gov.uk/Line/Mode/tube/Status", 429, "Too Many Requests", {"Content-Type": "application/json"}, body
    )
    monkeypatch.setattr(store_mod.urllib.request, "build_opener", opener(error=err))
    status, _, raw = store_mod.urllib_fetch("https://api.tfl.gov.uk/Line/Mode/tube/Status")
    assert status == 429 and b"Too many requests" in raw

    monkeypatch.setattr(
        store_mod.urllib.request,
        "build_opener",
        opener(FakeResponse(200, b"x" * (4 * 1024 * 1024 + 1), {})),
    )
    with pytest.raises(store_mod.StoreError) as exc:
        store_mod.urllib_fetch("https://api.tfl.gov.uk/Line/Mode/tube/Status")
    assert exc.value.reason == "too_large"


def test_amtraker_trains_near_filter(tmp_path):
    fake = FakeFetcher([("/v3/trains", (200, AMTRAKER_TRAINS))])
    store = _store(tmp_path, fake)
    result = store.trains(lat=40.0, lon=-75.0, radius_km=50)
    assert result["count"] == 1 and result["matched"] == 1 and result["scanned"] == 3
    row = result["trains"][0]
    assert row["train_num"] == "b5312" and row["distance_km"] == 0.0
    assert result["near"] == {"lat": 40.0, "lon": -75.0, "radius_km": 50.0}

    nearby = store.trains(lat=30.0, lon=-90.0)  # default radius 80
    assert [r["train_num"] for r in nearby["trains"]] == ["1"]
    assert nearby["trains"][0]["distance_km"] < 20
    assert nearby["near"]["radius_km"] == 80.0

    order = store.trains(lat=38.0, lon=-80.0, radius_km=2500 if False else 500)
    distances = [r["distance_km"] for r in order["trains"]]
    assert distances == sorted(distances)

    with pytest.raises(submodule("store").StoreError) as exc:
        store.trains(lat=40.0)
    assert exc.value.reason == "invalid_arguments"
    with pytest.raises(submodule("store").StoreError) as exc:
        store.trains(lat=999, lon=0)
    assert exc.value.reason == "invalid_arguments"
    with pytest.raises(submodule("store").StoreError) as exc:
        store.trains(lat=40.0, lon=-75.0, radius_km=0)
    assert exc.value.reason == "invalid_arguments"
