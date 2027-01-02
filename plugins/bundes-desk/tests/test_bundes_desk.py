"""bundes-desk: feiertage-api.de, Autobahn App API and DWD warnings (offline)."""
from __future__ import annotations

import json
from urllib.parse import parse_qs, urlsplit

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from bundes_desk_test_support import ROOT, load_package, submodule

PLUGIN_ID = "bundes-desk"
CLOCK = 1_800_000_000.0  # 2027-01-15T08:00:00Z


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


FEIERTAGE_BE = {
    "Neujahrstag": {"datum": "2027-01-01", "hinweis": ""},
    "Frauentag": {"datum": "2027-03-08", "hinweis": ""},
    "Karfreitag": {"datum": "2027-03-26", "hinweis": ""},
    "Ostermontag": {"datum": "2027-03-29", "hinweis": ""},
    "Tag der Arbeit": {"datum": "2027-05-01", "hinweis": ""},
    "Christi Himmelfahrt": {"datum": "2027-05-06", "hinweis": ""},
    "Pfingstmontag": {"datum": "2027-05-17", "hinweis": ""},
    "Tag der Deutschen Einheit": {"datum": "2027-10-03", "hinweis": ""},
    "1. Weihnachtstag": {"datum": "2027-12-25", "hinweis": ""},
    "2. Weihnachtstag": {"datum": "2027-12-26", "hinweis": ""},
}

FEIERTAGE_ALL = {
    "BW": {"Neujahrstag": {"datum": "2027-01-01", "hinweis": ""},
           "Heilige Drei Könige": {"datum": "2027-01-06", "hinweis": ""}},
    "BE": FEIERTAGE_BE,
    "BY": {"Neujahrstag": {"datum": "2027-01-01", "hinweis": ""},
           "Heilige Drei Könige": {"datum": "2027-01-06", "hinweis": ""},
           "Mariä Himmelfahrt": {"datum": "2027-08-15", "hinweis": "nur in Gemeinden mit überwiegend katholischer Bevölkerung"}},
    "NATIONAL": {
        "Neujahrstag": {"datum": "2027-01-01", "hinweis": ""},
        "Karfreitag": {"datum": "2027-03-26", "hinweis": ""},
        "Ostermontag": {"datum": "2027-03-29", "hinweis": ""},
        "Tag der Arbeit": {"datum": "2027-05-01", "hinweis": ""},
        "Christi Himmelfahrt": {"datum": "2027-05-06", "hinweis": ""},
        "Pfingstmontag": {"datum": "2027-05-17", "hinweis": ""},
        "Tag der Deutschen Einheit": {"datum": "2027-10-03", "hinweis": ""},
        "1. Weihnachtstag": {"datum": "2027-12-25", "hinweis": ""},
        "2. Weihnachtstag": {"datum": "2027-12-26", "hinweis": ""},
    },
}

ROADS = {"roads": ["A1", "A3", "A99"]}

ROADWORKS = {
    "roadworks": [
        {"identifier": "rw-1", "icon": "warnkegel", "isBlocked": "false", "future": True,
         "title": "A1 | Holz - Quierschied", "subtitle": " Saarbrücken -> Trier",
         "display_type": "SHORT_TERM_ROADWORKS",
         "coordinate": {"lat": 49.319106, "long": 6.982983},
         "description": ["Die Baustelle ist zu folgenden Zeiträumen gültig:",
                         "06.01.27 von 08:00 bis 11:00 Uhr", ""]},
        {"identifier": "rw-2", "icon": "warnkegel", "isBlocked": "true", "future": False,
         "title": "A1 | Second", "subtitle": " Bremen -> Hamburg",
         "point": "53.023113,8.827308", "description": "Kurze Sperrung"},
    ]
}

WARNINGS = {
    "warning": [
        {"identifier": "INRIX--vi-avl.1", "isBlocked": "false", "future": False,
         "title": "A1 | Krummhörens Kuhlen - Bremen-Hemelingen", "subtitle": " Osnabrück -> Bremen",
         "startTimestamp": "2027-01-02T10:37:00Z", "delayTimeValue": "9",
         "abnormalTrafficType": "QUEUING_TRAFFIC", "averageSpeed": "15",
         "coordinate": {"lat": 53.023680, "long": 8.824769}, "source": "inrix",
         "description": ["Angespannte Verkehrslage, seit 02.01.2027, 10:37"],
         "display_type": "WARNING"},
    ]
}

CLOSURES = {
    "closure": [
        {"identifier": "cl-1", "isBlocked": "true", "future": True,
         "title": "A1 von Quierschied (AS)", "subtitle": " AS Quierschied (aus Richtung Holz)",
         "display_type": "CLOSURE_ENTRY_EXIT", "coordinate": {"lat": 49.338793, "long": 7.014074},
         "description": ["07.01.27 von 08:00 bis 10:30 Uhr"]},
    ]
}

WEBCAMS = {
    "webcam": [
        {"identifier": "wc-1", "title": "A1 | Webcam", "subtitle": " Richtung Nord",
         "coordinate": {"lat": 53.5, "long": 8.9}, "isBlocked": "false",
         "imageurl": "https://example.invalid/cam.jpg", "linkurl": "https://example.invalid/cam",
         "operator": "Autobahn GmbH des Bundes"},
    ]
}

CHARGING = {
    "electric_charging_station": [
        {"identifier": "30248", "title": "A1 | Saarbrücken | Grüner Winkel (West)",
         "subtitle": "Schnellladeeinrichtung", "isBlocked": "false", "future": False,
         "startTimestamp": "30.03.2026", "coordinate": {"lat": 50.608454, "long": 6.710019},
         "description": ["A1 | Saarbrücken | Grüner Winkel (West)", "", "4 Ladepunkte"]},
    ]
}

DWD_PAYLOAD = {
    "time": 1798902986000,
    "warnings": {
        "106535000": [
            {"state": "Hessen", "type": 6, "level": 2, "start": 1798876800000,
             "regionName": "Vogelsbergkreis", "end": 1798905600000,
             "description": "Es besteht oberhalb 600 m Glättegefahr.", "event": "GLÄTTE",
             "headline": "Amtliche WARNUNG vor GLÄTTE",
             "instruction": "Hinweis auf: Rutschgefahr.", "stateShort": "HE",
             "altitudeStart": 600, "altitudeEnd": None},
            {"state": "Hessen", "type": 1, "level": 3, "start": 1798876800000,
             "regionName": "Kassel", "end": 1798905600000, "description": "Sturm",
             "event": "STURM", "headline": "Amtliche UNWETTERWARNUNG", "instruction": "",
             "stateShort": "HE"},
        ],
        "2000": [
            {"state": "Nordrhein-Westfalen", "type": 6, "level": 1, "start": 1798876800000,
             "regionName": "Münster", "end": 1798905600000, "description": "Glätte",
             "event": "GLÄTTE", "headline": "Amtliche WARNUNG", "instruction": "",
             "stateShort": "NRW"},
        ],
        "3000": [
            {"state": "Niedersachsen", "type": 6, "level": 2, "start": 1798876800000,
             "regionName": "Osnabrück", "end": 1798905600000, "description": "Glätte",
             "event": "GLÄTTE", "headline": "Amtliche WARNUNG", "instruction": "",
             "stateShort": "NS"},
        ],
    },
    "vorabInformation": {
        "11000000": [
            {"state": "Berlin", "type": 1, "level": 2, "start": 1798910000000,
             "regionName": "Berlin", "end": 1798940000000, "description": "Vorabinfo Sturm",
             "event": "STURM", "headline": "Amtliche VORABINFORMATION", "instruction": "",
             "stateShort": "BE"},
        ],
    },
    "copyright": "Copyright Deutscher Wetterdienst",
}
DWD_JSONP = "warnWetter.loadWarnings(" + json.dumps(DWD_PAYLOAD, ensure_ascii=False) + ");"

DEFAULT_ROUTES = [
    ("feiertage-api.de/api/?jahr=2027&nur_land=BE", (200, FEIERTAGE_BE)),
    ("feiertage-api.de/api/?jahr=2027&nur_land=HB", (200, b"null")),
    ("feiertage-api.de/api/?jahr=2027&nur_land=BY", (200, FEIERTAGE_ALL["BY"])),
    ("feiertage-api.de/api/?jahr=2027", (200, FEIERTAGE_ALL)),
    ("/o/autobahn/A1/services/electric_charging_station", (200, CHARGING)),
    ("/o/autobahn/A1/services/roadworks", (200, ROADWORKS)),
    ("/o/autobahn/A1/services/warning", (200, WARNINGS)),
    ("/o/autobahn/A1/services/closure", (200, CLOSURES)),
    ("/o/autobahn/A1/services/webcam", (200, WEBCAMS)),
    ("/o/autobahn/A3/services/roadworks", (200, {"roadworks": []})),
    ("/o/autobahn/", (200, ROADS)),
    ("warnungen/warnapp/json/warnings.json", (200, DWD_JSONP)),
]


def _settings(**extra):
    base = {"timeout_seconds": 20}
    base.update(extra)
    return base


def _store(tmp_path, fetcher, **settings):
    store_mod = submodule("store")
    services = FakeServices(profile_home=tmp_path, settings=_settings(**settings)).to_services()
    return store_mod.BundesStore(services, fetcher=fetcher, clock=lambda: CLOCK)


def _host(tmp_path, **settings):
    module = load_package()
    services = FakeServices(profile_home=tmp_path, settings=_settings(**settings))
    return TestHost(module.plugin, services=services, plugin_id=PLUGIN_ID)


def _query(url):
    return parse_qs(urlsplit(url).query)


# ── manifest / declarations ────────────────────────────────────────────────────


def test_manifest_and_tool_declarations():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == ["bundes_autobahn", "bundes_holidays", "bundes_status", "bundes_warnings"]
    assert {tool.toolset for tool in module.plugin.tools} == {"bundes-desk"}
    declarations = module.plugin.declarations()
    assert declarations["provides_tools"] == names
    assert declarations["provides_hooks"] == []
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: bundes-desk" in text and "manifest_version: 2" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    for name in names:
        assert f"  - {name}" in text
    assert "timeout_seconds:" in text


# ── status ─────────────────────────────────────────────────────────────────────


def test_status_reports_verified_sources_without_network(tmp_path):
    fake = FakeFetcher([])
    status = _store(tmp_path, fake).status()
    assert status["ok"] is True and status["plugin"] == "bundes-desk"
    assert status["sources"]["feiertage"]["verified"] is True
    assert status["sources"]["autobahn"]["verified"] is True
    assert status["sources"]["dwd"]["verified"] is True
    assert status["sources"]["dwd"]["format"] == "jsonp"
    assert len(status["state_codes"]) == 16
    assert status["limits"]["max_limit"] == 25
    assert status["limits"]["holiday_year_min"] == 2020 and status["limits"]["holiday_year_max"] == 2035
    assert "warnings" in status["coverage"]["autobahn"]
    assert fake.requests == []


# ── holidays ───────────────────────────────────────────────────────────────────


def test_holidays_national_and_state(tmp_path):
    fake = FakeFetcher(DEFAULT_ROUTES)
    store = _store(tmp_path, fake)
    national = store.holidays(2027)
    url = fake.requests[0]["url"]
    assert url == "https://feiertage-api.de/api/?jahr=2027"
    assert national["scope"] == "national" and national["state"] is None
    assert national["count"] == 9
    assert [h["date"] for h in national["holidays"]] == sorted(h["date"] for h in national["holidays"])
    assert national["holidays"][0] == {"date": "2027-01-01", "name": "Neujahrstag", "state": None}
    assert all(h["state"] is None for h in national["holidays"])
    assert any("NATIONAL" in note for note in national["notes"])

    berlin = store.holidays(2027, "be")
    url = fake.requests[-1]["url"]
    params = _query(url)
    assert params["jahr"] == ["2027"] and params["nur_land"] == ["BE"]
    assert berlin["scope"] == "state" and berlin["state"] == "BE"
    assert berlin["state_name"] == "Berlin" and berlin["count"] == 10
    names = [h["name"] for h in berlin["holidays"]]
    assert "Frauentag" in names and "Neujahrstag" in names
    assert all(h["state"] == "BE" for h in berlin["holidays"])

    bavaria = store.holidays(2027, "BY")
    maria = next(h for h in bavaria["holidays"] if h["name"] == "Mariä Himmelfahrt")
    assert maria["note"].startswith("nur in Gemeinden")


def test_holidays_validation_and_null_response(tmp_path):
    store_mod = submodule("store")
    store = _store(tmp_path, FakeFetcher(DEFAULT_ROUTES))
    for bad_year in (2019, 2036, "abc", None, True):
        with pytest.raises(store_mod.StoreError) as exc:
            store.holidays(bad_year)
        assert exc.value.reason == "invalid_arguments"
    with pytest.raises(store_mod.StoreError) as exc:
        store.holidays(2027, "XX")
    assert exc.value.reason == "invalid_arguments"
    with pytest.raises(store_mod.StoreError) as exc:
        store.holidays(2027, "HB")
    assert exc.value.reason == "not_found"

    bad = _store(tmp_path, FakeFetcher([("feiertage-api.de", (200, ["not", "a", "dict"]))]))
    with pytest.raises(store_mod.StoreError) as exc:
        bad.holidays(2027)
    assert exc.value.reason == "bad_response"


# ── Autobahn ──────────────────────────────────────────────────────────────────


def test_autobahn_roadworks_validation_and_paging(tmp_path):
    store_mod = submodule("store")
    fake = FakeFetcher(DEFAULT_ROUTES)
    store = _store(tmp_path, fake)
    result = store.autobahn("a1", "roadworks", limit=5)
    urls = [r["url"] for r in fake.requests]
    assert urls == ["https://verkehr.autobahn.de/o/autobahn/",
                    "https://verkehr.autobahn.de/o/autobahn/A1/services/roadworks"]
    assert result["road"] == "A1" and result["service"] == "roadworks"
    assert result["count"] == 2 and result["total"] == 2 and result["truncated"] is False
    first = result["items"][0]
    assert first["id"] == "rw-1" and first["road"] == "A1"
    assert first["title"] == "A1 | Holz - Quierschied"
    assert first["subtitle"] == "Saarbrücken -> Trier"
    assert first["description"].startswith("Die Baustelle ist zu folgenden Zeiträumen gültig:")
    assert first["lat"] == 49.319106 and first["lon"] == 6.982983
    assert first["is_blocked"] is False and first["future"] is True
    assert first["display_type"] == "SHORT_TERM_ROADWORKS"
    assert first["source"] == "autobahn"
    second = result["items"][1]
    assert second["is_blocked"] is True and second["future"] is False
    assert second["lat"] == 53.023113 and second["lon"] == 8.827308
    assert second["description"] == "Kurze Sperrung"

    paged = store.autobahn("A1", "roadworks", limit=1)
    assert paged["count"] == 1 and paged["total"] == 2 and paged["truncated"] is True

    empty = store.autobahn("A3", "roadworks", limit=5)
    assert empty["count"] == 0 and empty["total"] == 0
    assert any("no roadworks" in note for note in empty["notes"])

    for road in ("B1", "A0", "A1000", "A1;DROP"):
        with pytest.raises(store_mod.StoreError) as exc:
            store.autobahn(road, "roadworks")
        assert exc.value.reason == "invalid_arguments"
    with pytest.raises(store_mod.StoreError) as exc:
        store.autobahn("A999", "roadworks")
    assert exc.value.reason == "not_found"
    with pytest.raises(store_mod.StoreError) as exc:
        store.autobahn("A1", "parking")
    assert exc.value.reason == "invalid_arguments"


def test_autobahn_warnings_closures_webcams_charging(tmp_path):
    fake = FakeFetcher(DEFAULT_ROUTES)
    store = _store(tmp_path, fake)

    warnings = store.autobahn("A1", "warnings", limit=5)
    assert fake.requests[-1]["url"] == "https://verkehr.autobahn.de/o/autobahn/A1/services/warning"
    assert warnings["service_path"] == "warning"
    row = warnings["items"][0]
    assert row["title"].startswith("A1 | Krummhörens Kuhlen")
    assert row["start"] == "2027-01-02T10:37:00Z"
    assert row["traffic_type"] == "QUEUING_TRAFFIC"
    assert row["average_speed"] == 15 and row["delay_minutes"] == 9
    assert row["data_source"] == "inrix" and row["is_blocked"] is False
    assert any("singular" in note for note in warnings["notes"])

    closures = store.autobahn("A1", "closures", limit=5)
    assert fake.requests[-1]["url"].endswith("/A1/services/closure")
    assert closures["items"][0]["is_blocked"] is True
    assert closures["items"][0]["display_type"] == "CLOSURE_ENTRY_EXIT"

    webcams = store.autobahn("A1", "webcams", limit=5)
    assert fake.requests[-1]["url"].endswith("/A1/services/webcam")
    cam = webcams["items"][0]
    assert cam["image_url"] == "https://example.invalid/cam.jpg"
    assert cam["link_url"] == "https://example.invalid/cam"
    assert cam["operator"] == "Autobahn GmbH des Bundes"
    assert any("links only" in note for note in webcams["notes"])

    charging = store.autobahn("A1", "charging", limit=5)
    assert fake.requests[-1]["url"].endswith("/A1/services/electric_charging_station")
    charge = charging["items"][0]
    assert charge["id"] == "30248" and charge["start"] == "30.03.2026"
    assert charge["lat"] == 50.608454 and charge["lon"] == 6.710019


def test_autobahn_bad_shape_and_http_errors(tmp_path):
    store_mod = submodule("store")
    bad = _store(tmp_path, FakeFetcher([
        ("/o/autobahn/A1/services/roadworks", (200, {"unexpected": []})),
        ("/o/autobahn/", (200, ROADS)),
    ]))
    with pytest.raises(store_mod.StoreError) as exc:
        bad.autobahn("A1", "roadworks")
    assert exc.value.reason == "bad_response"

    down = _store(tmp_path, FakeFetcher([("/o/autobahn/", (503, b"down"))]))
    with pytest.raises(store_mod.StoreError) as exc:
        down.autobahn("A1", "roadworks")
    assert exc.value.reason == "upstream"

    missing = _store(tmp_path, FakeFetcher([
        ("/o/autobahn/A1/services/roadworks", (404, b"nope")),
        ("/o/autobahn/", (200, ROADS)),
    ]))
    with pytest.raises(store_mod.StoreError) as exc:
        missing.autobahn("A1", "roadworks")
    assert exc.value.reason == "not_found"


# ── DWD warnings ──────────────────────────────────────────────────────────────


def test_warnings_parse_jsonp_sort_and_filters(tmp_path):
    fake = FakeFetcher(DEFAULT_ROUTES)
    store = _store(tmp_path, fake)
    result = store.warnings(limit=10)
    assert fake.requests[0]["url"] == (
        "https://www.dwd.de/DWD/warnungen/warnapp/json/warnings.json"
    )
    assert result["total"] == 5 and result["matched"] == 5 and result["count"] == 5
    assert result["issued"].startswith("2027-01-02T") and result["issued"].endswith("Z")
    assert result["copyright"] == "Copyright Deutscher Wetterdienst"
    assert [w["level"] for w in result["warnings"][:2]] == [3, 2]
    top = result["warnings"][0]
    assert top["event"] == "STURM" and top["region"] == "Kassel" and top["state_code"] == "HE"
    assert top["start"].endswith("Z") and top["end"].endswith("Z")
    assert any("JSONP" in note for note in result["notes"])
    assert any(w["advance"] is True for w in result["warnings"])

    nrw = store.warnings(state="NW", limit=10)
    assert nrw["matched"] == 1 and nrw["warnings"][0]["state_short"] == "NRW"
    assert nrw["warnings"][0]["state_code"] == "NW"
    assert nrw["state"] == "NW" and nrw["state_name"] == "Nordrhein-Westfalen"

    ni = store.warnings(state="NI", limit=10)
    assert ni["matched"] == 1 and ni["warnings"][0]["state_short"] == "NS"
    assert ni["warnings"][0]["state_code"] == "NI"

    berlin = store.warnings(state="BE", limit=10)
    assert berlin["matched"] == 1 and berlin["warnings"][0]["advance"] is True

    none = store.warnings(state="SL", limit=10)
    assert none["matched"] == 0 and none["count"] == 0
    assert any("No current DWD warnings" in note for note in none["notes"])

    paged = store.warnings(limit=1)
    assert paged["count"] == 1 and paged["matched"] == 5 and paged["truncated"] is True
    assert paged["warnings"][0]["level"] == 3


def test_warnings_validation_and_bad_payloads(tmp_path):
    store_mod = submodule("store")
    store = _store(tmp_path, FakeFetcher(DEFAULT_ROUTES))
    with pytest.raises(store_mod.StoreError) as exc:
        store.warnings(state="XX")
    assert exc.value.reason == "invalid_arguments"

    html = _store(tmp_path, FakeFetcher([("warnings.json", (200, b"<html>oops</html>"))]))
    with pytest.raises(store_mod.StoreError) as exc:
        html.warnings()
    assert exc.value.reason == "bad_response"

    broken = _store(tmp_path, FakeFetcher([("warnings.json", (200, b"warnWetter.loadWarnings(not json);"))]))
    with pytest.raises(store_mod.StoreError) as exc:
        broken.warnings()
    assert exc.value.reason == "bad_response"

    plain = _store(tmp_path, FakeFetcher([("warnings.json", (200, json.dumps(DWD_PAYLOAD)))]))
    assert plain.warnings(limit=1)["count"] == 1

    down = _store(tmp_path, FakeFetcher([("warnings.json", (503, b"down"))]))
    with pytest.raises(store_mod.StoreError) as exc:
        down.warnings()
    assert exc.value.reason == "upstream"


# ── transport ─────────────────────────────────────────────────────────────────


def test_urllib_fetch_refuses_non_https_without_network():
    store_mod = submodule("store")
    with pytest.raises(store_mod.StoreError) as exc:
        store_mod.urllib_fetch("http://verkehr.autobahn.de/o/autobahn/")
    assert exc.value.reason == "invalid_url"
    with pytest.raises(store_mod.StoreError) as exc:
        store_mod.urllib_fetch("https://user:pass@verkehr.autobahn.de/o/autobahn/")
    assert exc.value.reason == "invalid_url"


# ── tools / CLI ────────────────────────────────────────────────────────────────


def test_handlers_return_toolerror_never_raise(tmp_path):
    tools_mod = submodule("tools")
    services = FakeServices(profile_home=tmp_path, settings=_settings()).to_services()
    result = tools_mod.handle_holidays(services, tools_mod.HolidaysParams(year=2027, state="XX"))
    assert isinstance(result, ToolError) and result.details["reason"] == "invalid_arguments"
    result = tools_mod.handle_autobahn(
        services, tools_mod.AutobahnParams(road="B1", service="roadworks")
    )
    assert isinstance(result, ToolError) and result.details["reason"] == "invalid_arguments"
    result = tools_mod.handle_warnings(services, tools_mod.WarningsParams(state="XX"))
    assert isinstance(result, ToolError) and result.details["reason"] == "invalid_arguments"


def test_tools_through_testhost(tmp_path, monkeypatch):
    store_mod = submodule("store")
    monkeypatch.setattr(store_mod, "urllib_fetch", FakeFetcher(DEFAULT_ROUTES))
    with _host(tmp_path) as host:
        status = host.call_tool("bundes_status", {})
        assert status["plugin"] == "bundes-desk" and status["sources"]["dwd"]["format"] == "jsonp"

        holidays = host.call_tool("bundes_holidays", {"year": 2027, "state": "BE"})
        assert holidays["count"] == 10 and holidays["state_name"] == "Berlin"

        national = host.call_tool("bundes_holidays", {"year": 2027})
        assert national["scope"] == "national" and national["count"] == 9

        warnings = host.call_tool("bundes_autobahn", {
            "road": "A1", "service": "warnings", "limit": 5,
        })
        assert warnings["items"][0]["delay_minutes"] == 9
        assert warnings["service_path"] == "warning"

        charging = host.call_tool("bundes_autobahn", {
            "road": "A1", "service": "charging", "limit": 1,
        })
        assert charging["items"][0]["id"] == "30248"

        dwd = host.call_tool("bundes_warnings", {"state": "NW", "limit": 5})
        assert dwd["matched"] == 1 and dwd["warnings"][0]["state_code"] == "NW"

        bad_state = host.call_tool("bundes_holidays", {"year": 2027, "state": "XX"})
        assert isinstance(bad_state, ToolError) and bad_state.details["reason"] == "invalid_arguments"

        bad_road = host.call_tool("bundes_autobahn", {"road": "B1", "service": "roadworks"})
        assert isinstance(bad_road, ToolError) and bad_road.details["reason"] == "invalid_arguments"


def test_tool_argument_validation(tmp_path):
    with _host(tmp_path) as host:
        with pytest.raises(ArgumentError):
            host.call_tool("bundes_holidays", {"year": 2019})
        with pytest.raises(ArgumentError):
            host.call_tool("bundes_holidays", {"year": 2036})
        with pytest.raises(ArgumentError):
            host.call_tool("bundes_autobahn", {"road": "A1", "service": "parking"})
        with pytest.raises(ArgumentError):
            host.call_tool("bundes_autobahn", {"road": "A1", "service": "roadworks", "limit": 26})
        with pytest.raises(ArgumentError):
            host.call_tool("bundes_warnings", {"limit": 26})


def test_tool_http_failure_is_a_tool_error(tmp_path, monkeypatch):
    store_mod = submodule("store")
    monkeypatch.setattr(store_mod, "urllib_fetch", FakeFetcher([
        ("feiertage-api.de", (503, b"down")),
        ("warnungen/warnapp", (404, b"missing")),
    ]))
    with _host(tmp_path) as host:
        holidays = host.call_tool("bundes_holidays", {"year": 2027})
        assert isinstance(holidays, ToolError) and holidays.details["reason"] == "upstream"
        warnings = host.call_tool("bundes_warnings", {})
        assert isinstance(warnings, ToolError) and warnings.details["reason"] == "not_found"


def test_cli_commands_and_errors(tmp_path, monkeypatch):
    store_mod = submodule("store")
    monkeypatch.setattr(store_mod, "urllib_fetch", FakeFetcher(DEFAULT_ROUTES))
    with _host(tmp_path) as host:
        root = host.run_command("bundes", [])
        assert root.status == 0 and "Usage: eva bundes status" in root.text

        status = host.run_command("bundes status", ["--json"])
        assert status.status == 0 and json.loads(status.text)["plugin"] == "bundes-desk"

        holidays = host.run_command("bundes holidays", ["2027", "--state", "BE", "--json"])
        assert holidays.status == 0 and json.loads(holidays.text)["count"] == 10

        national = host.run_command("bundes holidays", ["2027"])
        assert national.status == 0 and "Neujahrstag" in national.text and "NATIONAL" in national.text

        autobahn = host.run_command("bundes autobahn", ["A1", "warnings", "--limit", "5", "--json"])
        assert autobahn.status == 0
        payload = json.loads(autobahn.text)
        assert payload["items"][0]["traffic_type"] == "QUEUING_TRAFFIC"

        human = host.run_command("bundes autobahn", ["A1", "roadworks"])
        assert human.status == 0 and "A1 | Holz - Quierschied" in human.text

        warnings = host.run_command("bundes warnings", ["--state", "NW", "--json"])
        assert warnings.status == 0 and json.loads(warnings.text)["count"] == 1

        bad_year = host.run_command("bundes holidays", ["2019", "--state", "BE"])
        assert bad_year.status == 1 and bad_year.text.startswith("✗")

        bad_state = host.run_command("bundes holidays", ["2027", "--state", "XX"])
        assert bad_state.status == 1 and bad_state.text.startswith("✗")

        bad_road = host.run_command("bundes autobahn", ["A999", "roadworks"])
        assert bad_road.status == 1 and bad_road.text.startswith("✗")

        with pytest.raises(Exception):
            host.run_command("bundes autobahn", ["A1", "parking"])
