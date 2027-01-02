"""Flight Desk: FlightAware AeroAPI, Aviationstack fallback, tools, CLI (offline)."""
from __future__ import annotations

import io
import json
import urllib.error
import urllib.parse
from datetime import UTC, datetime
from pathlib import Path

import pytest
from hermes_sdk import CliContext, ToolError
from hermes_sdk.testing import FakeServices

from flight_desk_test_support import ROOT, load_package, submodule

NOW = 1_800_000_000
FA_KEY = "fa-secret-key-123456"
AV_KEY = "av-secret-key-654321"


def _iso(offset: float) -> str:
    return datetime.fromtimestamp(NOW + offset, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _fa_airport(code: str, iata: str, name: str) -> dict:
    return {
        "code": code,
        "code_icao": code,
        "code_iata": iata,
        "name": name,
        "city": name.split()[0],
    }


def _fa_flight(
    ident: str,
    fa_id: str,
    *,
    dep_offset: float,
    arr_offset: float,
    status: str,
    actual_dep: float | None = None,
    actual_arr: float | None = None,
    delay_s: int = 720,
) -> dict:
    return {
        "ident": ident,
        "ident_icao": "ACA" + ident[2:] if ident.startswith("AC") else ident,
        "ident_iata": ident,
        "fa_flight_id": fa_id,
        "operator": "ACA",
        "operator_icao": "ACA",
        "operator_iata": "AC",
        "flight_number": ident[2:] if ident.startswith("AC") else ident,
        "registration": "C-FABC",
        "origin": _fa_airport("CYYZ", "YYZ", "Toronto Pearson"),
        "destination": _fa_airport("KJFK", "JFK", "New York Kennedy"),
        "status": status,
        "scheduled_out": _iso(dep_offset),
        "estimated_out": _iso(dep_offset + 300),
        "actual_out": _iso(actual_dep) if actual_dep is not None else None,
        "scheduled_in": _iso(arr_offset),
        "estimated_in": _iso(arr_offset + 300),
        "actual_in": _iso(actual_arr) if actual_arr is not None else None,
        "gate_origin": "D22",
        "gate_destination": "B5",
        "terminal_origin": "1",
        "terminal_destination": "4",
        "departure_delay": delay_s,
        "arrival_delay": delay_s - 120,
        "cancelled": False,
        "diverted": False,
        "aircraft_type": "A320",
    }


FA_ACTIVE = _fa_flight("AC101", "fa-active", dep_offset=-3600, arr_offset=3600, status="En Route", actual_dep=-3540)
FA_LATER = _fa_flight("AC101", "fa-later", dep_offset=48 * 3600, arr_offset=50 * 3600, status="Scheduled")

FA_ARRIVED = _fa_flight("AC102", "fa-arrived", dep_offset=-7200, arr_offset=-1800, status="Landed", actual_dep=-7140, actual_arr=-1700)
FA_SCHED_ARRIVAL = _fa_flight("AC103", "fa-sched-arr", dep_offset=1800, arr_offset=5400, status="Scheduled")
FA_DEPARTED = _fa_flight("AC104", "fa-departed", dep_offset=-2400, arr_offset=2400, status="En Route", actual_dep=-2350)
FA_SCHED_DEPARTURE = _fa_flight("AC105", "fa-sched-dep", dep_offset=7200, arr_offset=10800, status="Scheduled")

FA_LOOKUP_RESPONSE = {"links": None, "num_pages": 1, "flights": [FA_LATER, FA_ACTIVE]}

FA_BOARD_RESPONSE = {
    "links": {"next": "https://aeroapi.flightaware.com/aeroapi/airports/CYYZ/flights?cursor=x"},
    "num_pages": 1,
    "arrivals": [FA_ARRIVED],
    "scheduled_arrivals": [FA_SCHED_ARRIVAL, FA_ARRIVED],  # duplicate fa id must be dropped
    "departures": [FA_DEPARTED],
    "scheduled_departures": [FA_SCHED_DEPARTURE],
}

FA_DELAYS = {
    "airport": "CYYZ",
    "category": "weather",
    "color": "yellow",
    "delay_secs": 1800,
    "reasons": [
        {"category": "weather", "color": "yellow", "delay_secs": 1800, "reason": "Low visibility"},
        {"category": "volume", "color": "green", "delay_secs": 300, "reason": "Taxiway congestion"},
    ],
}

AV_FLIGHT = {
    "flight_date": "2027-01-02",
    "flight_status": "active",
    "departure": {
        "airport": "Toronto Pearson",
        "timezone": "America/Toronto",
        "iata": "YYZ",
        "icao": "CYYZ",
        "terminal": "1",
        "gate": "D22",
        "scheduled": _iso(-3600),
        "estimated": _iso(-3300),
        "actual": _iso(-3540),
        "delay": 12,
    },
    "arrival": {
        "airport": "John F. Kennedy",
        "timezone": "America/New_York",
        "iata": "JFK",
        "icao": "KJFK",
        "terminal": "4",
        "gate": "B5",
        "scheduled": _iso(3600),
        "estimated": _iso(3900),
        "actual": None,
        "delay": 7,
    },
    "airline": {"name": "Air Canada", "iata": "AC", "icao": "ACA"},
    "flight": {"number": "101", "iata": "AC101", "icao": "ACA101", "codeshared": None},
    "aircraft": None,
    "live": None,
}

AV_LOOKUP_RESPONSE = {
    "pagination": {"limit": 5, "offset": 0, "count": 1, "total": 1},
    "data": [AV_FLIGHT],
}

AV_BOARD_RESPONSE = {"pagination": {"limit": 20, "offset": 0, "count": 1, "total": 1}, "data": [AV_FLIGHT]}


def _services(tmp_path, *, settings=None, secrets=None):
    return FakeServices(
        profile_home=tmp_path,
        settings=settings or {},
        secrets=secrets or {},
    ).to_services()


def _store(services, routes=None, *, clock=lambda: NOW):
    store_mod = submodule("store")
    calls = []

    def fetch(url, headers):
        calls.append({"url": url, "headers": headers})
        for marker, value in (routes or {}).items():
            if marker in url:
                if callable(value):
                    value = value(url, headers)
                if isinstance(value, Exception):
                    raise value
                return value
        raise AssertionError(f"unexpected URL: {url}")

    return store_mod.FlightStore(services, fetcher=fetch, clock=clock), calls


def _cli_handler(module, name):
    for item in module.plugin.extensions:
        if getattr(item, "name", None) == name and hasattr(item, "callback"):
            return item.callback
    raise AssertionError(f"CLI command not found: {name}")


class _FakeResponse:
    def __init__(self, payload):
        self._body = payload if isinstance(payload, (bytes, bytearray)) else json.dumps(payload).encode()
        self.status = 200

    def read(self, size=-1):
        if size is None or size < 0:
            return self._body
        return self._body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_manifest_tools_cli_and_config():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == sorted(
        ["flight_desk_status", "flightdesk_lookup", "flight_board", "flight_airport_delays"]
    )
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: flight-desk" in text and "manifest_version: 2" in text
    assert "provides_hooks: []" in text and "provides_middleware: []" in text
    for key in (
        "flightaware_api_key",
        "aviationstack_api_key",
        "request_timeout_seconds",
    ):
        assert f"  {key}:" in text
    cli_names = sorted(
        item.name
        for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == [
        "flight",
        "flight board",
        "flight delays",
        "flight lookup",
        "flight status",
    ]


def test_status_keys_present_default_provider_no_secrets(tmp_path):
    store_mod = submodule("store")
    both = _services(
        tmp_path,
        settings={"flightaware_api_key": FA_KEY},
        secrets={"AVIATIONSTACK_API_KEY": AV_KEY},
    )
    status = store_mod.FlightStore(both).status()
    assert status["ok"] is True and status["plugin"] == "flight-desk"
    assert status["providers"]["flightaware"]["configured"] is True
    assert status["providers"]["flightaware"]["key_source"] == "settings"
    assert status["providers"]["aviationstack"]["configured"] is True
    assert status["providers"]["aviationstack"]["key_source"] == "environment"
    assert status["default_provider"] == "flightaware"
    assert status["fallback_enabled"] is True
    payload = json.dumps(status)
    assert FA_KEY not in payload and AV_KEY not in payload
    assert "api.aviationstack.com" in payload  # base URL is safe; the key is query-only

    only_av = store_mod.FlightStore(
        _services(tmp_path, secrets={"AVIATIONSTACK_API_KEY": AV_KEY})
    ).status()
    assert only_av["default_provider"] == "aviationstack"
    assert only_av["fallback_enabled"] is False
    empty = store_mod.FlightStore(_services(tmp_path)).status()
    assert empty["default_provider"] is None
    assert empty["providers"]["flightaware"]["configured"] is False
    assert empty["providers"]["aviationstack"]["configured"] is False


def test_lookup_flightaware_normalizes_and_selects_active(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path, settings={"flightaware_api_key": FA_KEY})
    store, calls = _store(services, {"aeroapi.flightaware.com": FA_LOOKUP_RESPONSE})
    result = store.lookup("AC101")
    assert result["ok"] is True and result["provider"] == "flightaware"
    assert result["query"] == {"ident": "AC101"} and result["count"] == 2
    assert result["ident"] == "AC101" and result["ident_icao"] == "ACA101"
    assert result["airline"] == "ACA" and result["flight_number"] == "101"
    assert result["origin"] == "YYZ" and result["origin_icao"] == "CYYZ"
    assert result["origin_name"] == "Toronto Pearson"
    assert result["destination"] == "JFK" and result["destination_iata"] == "JFK"
    assert result["status"] == "En Route"
    assert result["scheduled_departure"] == _iso(-3600)
    assert result["scheduled_arrival"] == _iso(3600)
    assert result["estimated_departure"] == _iso(-3300)
    assert result["estimated_arrival"] == _iso(3900)
    assert result["actual_departure"] == _iso(-3540)
    assert result["actual_arrival"] is None
    assert result["gate"] == "D22" and result["gate_destination"] == "B5"
    assert result["terminal"] == "1" and result["terminal_destination"] == "4"
    assert result["delay_minutes"] == 12  # 720 seconds
    assert result["departure_delay_minutes"] == 12 and result["arrival_delay_minutes"] == 10
    assert result["cancelled"] is False and result["diverted"] is False
    assert result["fa_flight_id"] == "fa-active"
    assert FA_KEY not in json.dumps(result)
    call = calls[0]
    parsed = urllib.parse.urlsplit(call["url"])
    assert parsed.scheme == "https" and parsed.netloc == "aeroapi.flightaware.com"
    assert parsed.path == "/aeroapi/flights/AC101"
    assert call["headers"]["x-apikey"] == FA_KEY
    assert call["headers"]["User-Agent"].startswith("EvaFlightDesk/0.1")

    # When nothing is active, the flight scheduled nearest to now wins.
    near_past = _fa_flight("AC201", "fa-near-past", dep_offset=-3 * 3600, arr_offset=-2 * 3600, status="Landed", actual_dep=-3 * 3600, actual_arr=-2 * 3600)
    near_future = _fa_flight("AC201", "fa-near-future", dep_offset=2 * 3600, arr_offset=4 * 3600, status="Scheduled")
    store2, _ = _store(services, {"aeroapi.flightaware.com": {"flights": [near_past, near_future]}})
    picked = store2.lookup("AC201")
    assert picked["fa_flight_id"] == "fa-near-future" and picked["status"] == "Scheduled"

    empty_store, _ = _store(services, {"aeroapi.flightaware.com": {"flights": []}})
    with pytest.raises(store_mod.FlightError) as info:
        empty_store.lookup("AC101")
    assert info.value.reason == "not_found"


def test_lookup_aviationstack_normalizes_and_uses_flight_params(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path, settings={"aviationstack_api_key": AV_KEY})
    store, calls = _store(services, {"api.aviationstack.com": AV_LOOKUP_RESPONSE})
    result = store.lookup("AC101", provider="aviationstack")
    assert result["ok"] is True and result["provider"] == "aviationstack"
    assert result["ident"] == "AC101" and result["ident_icao"] == "ACA101"
    assert result["airline"] == "Air Canada"
    assert result["origin"] == "YYZ" and result["origin_icao"] == "CYYZ"
    assert result["origin_name"] == "Toronto Pearson"
    assert result["destination"] == "JFK" and result["destination_name"] == "John F. Kennedy"
    assert result["status"] == "active"
    assert result["scheduled_departure"] == _iso(-3600)
    assert result["scheduled_arrival"] == _iso(3600)
    assert result["estimated_departure"] == _iso(-3300)
    assert result["estimated_arrival"] == _iso(3900)
    assert result["actual_departure"] == _iso(-3540)
    assert result["actual_arrival"] is None
    assert result["gate"] == "D22" and result["gate_destination"] == "B5"
    assert result["terminal"] == "1" and result["terminal_destination"] == "4"
    assert result["delay_minutes"] == 12 and result["arrival_delay_minutes"] == 7
    assert result["query"]["param"] == "flight_iata"
    assert AV_KEY not in json.dumps(result)
    parsed = urllib.parse.urlsplit(calls[0]["url"])
    query = urllib.parse.parse_qs(parsed.query)
    assert parsed.scheme == "https" and parsed.netloc == "api.aviationstack.com"
    assert parsed.path == "/v1/flights"
    assert query["access_key"] == [AV_KEY]
    assert query["flight_iata"] == ["AC101"] and query["limit"] == ["5"]
    assert calls[0]["headers"]["User-Agent"].startswith("EvaFlightDesk/0.1")

    # Three leading letters + digits are treated as an ICAO flight designator.
    store.lookup("ACA101", provider="aviationstack")
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(calls[1]["url"]).query)
    assert query["flight_icao"] == ["ACA101"]
    assert "flight_iata" not in query


def test_board_flightaware_window_sections_limit_and_validation(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path, settings={"flightaware_api_key": FA_KEY})
    store, calls = _store(services, {"aeroapi.flightaware.com": FA_BOARD_RESPONSE})
    result = store.board("yyz", "arrivals", limit=1)
    assert result["ok"] is True and result["provider"] == "flightaware"
    assert result["airport"] == "YYZ" and result["direction"] == "arrivals"
    assert result["limit"] == 1 and result["count"] == 1 and result["matched"] == 2
    assert result["window"] == {
        "start": _iso(-6 * 3600),
        "end": _iso(18 * 3600),
        "past_hours": 6,
        "future_hours": 18,
    }
    # Arrived is earlier than the scheduled arrival, so it comes first.
    assert [row["fa_flight_id"] for row in result["flights"]] == ["fa-arrived"]
    assert result["flights"][0]["board_section"] == "arrived"
    parsed = urllib.parse.urlsplit(calls[0]["url"])
    query = urllib.parse.parse_qs(parsed.query)
    assert parsed.path == "/aeroapi/airports/YYZ/flights"
    assert query["start"] == [_iso(-6 * 3600)] and query["end"] == [_iso(18 * 3600)]
    assert query["max_pages"] == ["1"]
    assert "type" not in query  # AeroAPI type is General_Aviation|Airline, not direction
    assert calls[0]["headers"]["x-apikey"] == FA_KEY

    full = store.board("CYYZ", "arrivals", limit=50)
    assert full["matched"] == 2 and full["count"] == 2
    assert {row["board_section"] for row in full["flights"]} == {"arrived", "scheduled"}
    assert [row["fa_flight_id"] for row in full["flights"]] == ["fa-arrived", "fa-sched-arr"]

    dep = store.board("CYYZ", "departures", limit=10)
    assert dep["matched"] == 2 and dep["count"] == 2
    assert {row["board_section"] for row in dep["flights"]} == {"departed", "scheduled"}
    assert [row["ident"] for row in dep["flights"]] == ["AC104", "AC105"]

    for bad_airport in ("", "YY", "KJFKX", "YYZ/../"):
        with pytest.raises(store_mod.FlightError) as info:
            store.board(bad_airport, "arrivals")
        assert info.value.reason == "invalid_arguments"
    for bad_direction in ("", "arrivalx", "both"):
        with pytest.raises(store_mod.FlightError) as info:
            store.board("YYZ", bad_direction)
        assert info.value.reason == "invalid_arguments"
    # Aliases and clamped limits are accepted at the store boundary.
    aliased = store.board("YYZ", "departure", limit=999)
    assert aliased["direction"] == "departures" and aliased["limit"] == 50
    clamped = store.board("YYZ", "arrivals", limit=0)
    assert clamped["limit"] == 1

    empty_store, _ = _store(services, {"aeroapi.flightaware.com": {"arrivals": [], "scheduled_arrivals": []}})
    empty = empty_store.board("YYZ", "arrivals")
    assert empty["ok"] is True and empty["count"] == 0 and empty["matched"] == 0

    bad_shape, _ = _store(services, {"aeroapi.flightaware.com": {"unexpected": True}})
    with pytest.raises(store_mod.FlightError) as info:
        bad_shape.board("CYYZ", "arrivals")
    assert info.value.reason == "bad_upstream_response"


def test_board_aviationstack_params_and_normalization(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path, settings={"aviationstack_api_key": AV_KEY})
    store, calls = _store(services, {"api.aviationstack.com": AV_BOARD_RESPONSE})
    result = store.board("YYZ", "arrivals", limit=10, provider="aviationstack")
    assert result["ok"] is True and result["provider"] == "aviationstack"
    assert result["count"] == 1 and result["matched"] == 1 and result["window"] is None
    row = result["flights"][0]
    assert row["ident"] == "AC101" and row["board_section"] == "live"
    assert row["origin"] == "YYZ" and row["destination"] == "JFK"
    assert "Aviationstack fallback" in result["note"]
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(calls[0]["url"]).query)
    assert query["access_key"] == [AV_KEY] and query["arr_iata"] == ["YYZ"]
    assert query["limit"] == ["10"] and "dep_iata" not in query

    store.board("CYYZ", "departures", limit=5, provider="aviationstack")
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(calls[1]["url"]).query)
    assert query["dep_icao"] == ["CYYZ"] and query["limit"] == ["5"]

    empty_store, _ = _store(services, {"api.aviationstack.com": {"data": []}})
    empty = empty_store.board("YYZ", "arrivals", provider="aviationstack")
    assert empty["count"] == 0 and empty["matched"] == 0


def test_airport_delays_normalization_and_provider_rules(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path, settings={"flightaware_api_key": FA_KEY})
    store, calls = _store(services, {"aeroapi.flightaware.com": FA_DELAYS})
    result = store.delays("cyyz")
    assert result["ok"] is True and result["provider"] == "flightaware"
    assert result["airport"] == "CYYZ"
    assert result["category"] == "weather" and result["color"] == "yellow"
    assert result["delay_seconds"] == 1800 and result["delay_minutes"] == 30
    assert len(result["reasons"]) == 2
    assert result["reasons"][0] == {
        "category": "weather",
        "color": "yellow",
        "delay_seconds": 1800,
        "delay_minutes": 30,
        "reason": "Low visibility",
    }
    assert result["reasons"][1]["delay_minutes"] == 5
    parsed = urllib.parse.urlsplit(calls[0]["url"])
    assert parsed.path == "/aeroapi/airports/CYYZ/delays"
    assert calls[0]["headers"]["x-apikey"] == FA_KEY

    with pytest.raises(store_mod.FlightError) as info:
        store.delays("CYYZ", provider="aviationstack")
    assert info.value.reason == "unsupported_provider"
    assert "FlightAware AeroAPI" in str(info.value)

    only_av = _services(tmp_path, settings={"aviationstack_api_key": AV_KEY})
    av_store, av_calls = _store(only_av, {"api.aviationstack.com": AV_LOOKUP_RESPONSE})
    with pytest.raises(store_mod.FlightError) as info:
        av_store.delays("CYYZ")
    assert info.value.reason == "missing_key"
    assert "FlightAware AeroAPI" in str(info.value)
    assert av_calls == []

    # A 200-with-error body is surfaced as a provider error, not parsed as data.
    bad_store, _ = _store(
        services, {"aeroapi.flightaware.com": {"title": "Error", "reason": "BAD", "detail": "bad airport", "status": 400}}
    )
    with pytest.raises(store_mod.FlightError) as info:
        bad_store.delays("ZZZ")
    assert "BAD" in str(info.value) and "bad airport" in str(info.value)


def test_provider_selection_missing_keys_and_fallback(tmp_path):
    store_mod = submodule("store")
    tools_mod = submodule("tools")

    # No keys: ToolError from the tool handler.
    missing = tools_mod.lookup(
        _services(tmp_path), tools_mod.LookupParams(ident="AC101")
    )
    assert isinstance(missing, ToolError) and missing.details["reason"] == "missing_key"
    assert "flightaware_api_key" in missing.message and "aviationstack_api_key" in missing.message

    # Explicit provider without its key fails without falling back.
    only_fa = _services(tmp_path, settings={"flightaware_api_key": FA_KEY})
    explicit_av = tools_mod.lookup(
        only_fa, tools_mod.LookupParams(ident="AC101", provider="aviationstack")
    )
    assert isinstance(explicit_av, ToolError) and explicit_av.details["reason"] == "missing_key"
    assert "Aviationstack" in explicit_av.message

    unknown = tools_mod.lookup(
        only_fa, tools_mod.LookupParams(ident="AC101", provider="bogus")
    )
    assert isinstance(unknown, ToolError) and unknown.details["reason"] == "invalid_arguments"

    bad_board = tools_mod.board(
        only_fa, tools_mod.BoardParams(airport="YY", direction="arrivals")
    )
    assert isinstance(bad_board, ToolError) and bad_board.details["reason"] == "invalid_arguments"
    unsupported_delays = tools_mod.delays(
        _services(
            tmp_path,
            settings={"flightaware_api_key": FA_KEY, "aviationstack_api_key": AV_KEY},
        ),
        tools_mod.DelaysParams(airport="CYYZ", provider="aviationstack"),
    )
    assert isinstance(unsupported_delays, ToolError)
    assert unsupported_delays.details["reason"] == "unsupported_provider"

    # Both keys, primary fails with a network error -> Aviationstack fallback.
    both = _services(
        tmp_path,
        settings={"flightaware_api_key": FA_KEY, "aviationstack_api_key": AV_KEY},
    )
    store, calls = _store(
        both,
        {
            "aeroapi.flightaware.com": RuntimeError(f"boom {FA_KEY}"),
            "api.aviationstack.com": AV_LOOKUP_RESPONSE,
        },
    )
    result = store.lookup("AC101")
    assert result["provider"] == "aviationstack"
    assert result["fallback_from"] == "flightaware"
    assert FA_KEY not in result["fallback_error"] and "[REDACTED]" in result["fallback_error"]
    assert len(calls) == 2

    # Explicit FlightAware never falls back.
    store_fa, calls_fa = _store(
        both,
        {
            "aeroapi.flightaware.com": RuntimeError("boom"),
            "api.aviationstack.com": AV_LOOKUP_RESPONSE,
        },
    )
    with pytest.raises(store_mod.FlightError) as info:
        store_fa.lookup("AC101", provider="flightaware")
    assert info.value.reason == "network" and len(calls_fa) == 1

    # Both fail -> combined error with the fallback failure's reason.
    both_fail, calls_fail = _store(
        both,
        {
            "aeroapi.flightaware.com": RuntimeError("primary down"),
            "api.aviationstack.com": {"error": {"code": "rate_limit_reached", "message": "slow down"}},
        },
    )
    with pytest.raises(store_mod.FlightError) as info:
        both_fail.lookup("AC101")
    assert "flightaware failed" in str(info.value) and "aviationstack fallback failed" in str(info.value)
    assert info.value.reason == "http" and len(calls_fail) == 2

    # Only Aviationstack key configured: used automatically, no AeroAPI call.
    av_only, av_calls = _store(
        _services(tmp_path, settings={"aviationstack_api_key": AV_KEY}),
        {"api.aviationstack.com": AV_LOOKUP_RESPONSE},
    )
    auto = av_only.lookup("AC101")
    assert auto["provider"] == "aviationstack" and len(av_calls) == 1
    assert "fallback_from" not in auto


def test_errors_redact_keys_and_never_include_urls(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    both = _services(
        tmp_path,
        settings={"flightaware_api_key": FA_KEY, "aviationstack_api_key": AV_KEY},
    )

    # Injected exception contains the key: redacted in the error message.
    fa_store, _ = _store(both, {"aeroapi.flightaware.com": RuntimeError(f"boom {FA_KEY}")})
    with pytest.raises(store_mod.FlightError) as info:
        fa_store.lookup("AC101", provider="flightaware")
    assert info.value.reason == "network"
    assert FA_KEY not in str(info.value) and "[REDACTED]" in str(info.value)

    # HTTP 401 detail from AeroAPI is parsed and redacted.
    def fake_urlopen(request, timeout=None):
        if "aeroapi.flightaware.com" in request.full_url:
            body = json.dumps({"title": "Invalid API key", "reason": "INVALID_API_KEY", "detail": f"Provided API key {FA_KEY} is not valid", "status": 401}).encode()
            raise urllib.error.HTTPError(request.full_url, 401, "Unauthorized", {"Content-Type": "application/json"}, io.BytesIO(body))
        body = json.dumps({"error": {"code": "invalid_access_key", "message": f"bad access_key {AV_KEY}"}}).encode()
        raise urllib.error.HTTPError(request.full_url, 401, "Unauthorized", {"Content-Type": "application/json"}, io.BytesIO(body))

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    store = store_mod.FlightStore(both)
    with pytest.raises(store_mod.FlightError) as info:
        store.lookup("AC101", provider="flightaware")
    message = str(info.value)
    assert info.value.reason == "auth" and "HTTP 401" in message
    assert FA_KEY not in message and "[REDACTED]" in message

    with pytest.raises(store_mod.FlightError) as info:
        store.lookup("AC101", provider="aviationstack")
    message = str(info.value)
    assert info.value.reason == "auth" and "HTTP 401" in message
    assert AV_KEY not in message and "api.aviationstack.com" not in message
    assert "invalid_access_key" in message

    # 429 and 404 map to distinct reasons; malformed JSON is a bad response.
    def status_404(request, timeout=None):
        raise urllib.error.HTTPError(request.full_url, 404, "Not Found", {}, io.BytesIO(b"{}"))

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", status_404)
    with pytest.raises(store_mod.FlightError) as info:
        store.lookup("AC101", provider="flightaware")
    assert info.value.reason == "not_found" and "HTTP 404" in str(info.value)

    def rate_limit(request, timeout=None):
        raise urllib.error.HTTPError(request.full_url, 429, "Too Many Requests", {}, io.BytesIO(b""))

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", rate_limit)
    with pytest.raises(store_mod.FlightError) as info:
        store.lookup("AC101", provider="aviationstack")
    assert info.value.reason == "rate_limited" and "HTTP 429" in str(info.value)

    bad_store, _ = _store(both, {"aeroapi.flightaware.com": b"not json"})
    with pytest.raises(store_mod.FlightError) as info:
        bad_store.lookup("AC101", provider="flightaware")
    assert info.value.reason == "bad_upstream_response"

    shaped_store, _ = _store(both, {"aeroapi.flightaware.com": {"unexpected": True}})
    with pytest.raises(store_mod.FlightError) as info:
        shaped_store.lookup("AC101", provider="flightaware")
    assert info.value.reason == "bad_upstream_response"

    # Generic tool boundary failures never echo exception text.
    def raise_boom(self, *a, **k):
        raise RuntimeError(f"secret {FA_KEY}")

    monkeypatch.setattr(store_mod.FlightStore, "lookup", raise_boom)
    generic = tools_mod.lookup(both, tools_mod.LookupParams(ident="AC101"))
    assert isinstance(generic, ToolError) and generic.details["reason"] == "error"
    assert FA_KEY not in generic.message and "RuntimeError" in generic.message


def test_default_urllib_path_offline(tmp_path, monkeypatch):
    store_mod = submodule("store")
    captured = []

    def fake_urlopen(request, timeout=None):
        captured.append(
            {
                "url": request.full_url,
                "headers": {k.lower(): v for k, v in request.header_items()},
                "method": request.get_method(),
                "timeout": timeout,
            }
        )
        if "aeroapi.flightaware.com" in request.full_url:
            if "/delays" in request.full_url:
                return _FakeResponse(FA_DELAYS)
            return _FakeResponse(FA_LOOKUP_RESPONSE)
        return _FakeResponse(AV_LOOKUP_RESPONSE)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    services = _services(
        tmp_path,
        settings={
            "flightaware_api_key": FA_KEY,
            "aviationstack_api_key": AV_KEY,
            "request_timeout_seconds": 11,
        },
    )
    store = store_mod.FlightStore(services)
    lookup = store.lookup("AC101")
    assert lookup["fa_flight_id"] == "fa-active"
    assert captured[0]["method"] == "GET" and captured[0]["timeout"] == 11.0
    assert captured[0]["url"] == "https://aeroapi.flightaware.com/aeroapi/flights/AC101"
    assert captured[0]["headers"]["x-apikey"] == FA_KEY
    assert captured[0]["headers"]["user-agent"].startswith("EvaFlightDesk/0.1")

    delays = store.delays("CYYZ")
    assert delays["delay_minutes"] == 30
    assert captured[1]["url"] == "https://aeroapi.flightaware.com/aeroapi/airports/CYYZ/delays"

    av = store.lookup("AC101", provider="aviationstack")
    assert av["provider"] == "aviationstack"
    assert captured[2]["url"].startswith("https://api.aviationstack.com/v1/flights?")
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(captured[2]["url"]).query)
    assert query["access_key"] == [AV_KEY] and query["flight_iata"] == ["AC101"]


def test_cli_status_lookup_board_delays_and_errors(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    services = _services(
        tmp_path,
        settings={"flightaware_api_key": FA_KEY, "aviationstack_api_key": AV_KEY},
    )
    ctx = CliContext(plugin_id="flight-desk", services=services)
    root = _cli_handler(module, "flight")
    assert root(ctx, {}).status == 0

    status_cmd = _cli_handler(module, "flight status")
    status_result = status_cmd(ctx, {"json": False})
    assert status_result.status == 0 and "Flight Desk" in status_result.text
    assert FA_KEY not in status_result.text and AV_KEY not in status_result.text
    status_json = status_cmd(ctx, {"json": True})
    assert json.loads(status_json.text)["default_provider"] == "flightaware"

    lookup_cmd = _cli_handler(module, "flight lookup")
    missing = lookup_cmd(ctx, {"ident": None, "provider": None, "json": False})
    assert missing.status == 1 and missing.text.startswith("✗")

    monkeypatch.setattr(
        store_mod.FlightStore,
        "lookup",
        lambda self, ident, **kw: {
            "ok": True,
            "provider": "flightaware",
            "ident": ident,
            "origin": "YYZ",
            "destination": "JFK",
            "status": "En Route",
            "scheduled_departure": _iso(-3600),
            "scheduled_arrival": _iso(3600),
            "gate": "D22",
            "terminal": "1",
            "delay_minutes": 12,
        },
    )
    ok = lookup_cmd(ctx, {"ident": "AC101", "provider": None, "json": False})
    assert ok.status == 0 and "AC101" in ok.text and "YYZ → JFK" in ok.text
    as_json = lookup_cmd(ctx, {"ident": "AC101", "provider": None, "json": True})
    assert json.loads(as_json.text)["ident"] == "AC101"

    def fail_lookup(self, ident, **kw):
        raise store_mod.FlightError("flightaware: HTTP 401 — Invalid API key", reason="auth")

    monkeypatch.setattr(store_mod.FlightStore, "lookup", fail_lookup)
    failed = lookup_cmd(ctx, {"ident": "AC101", "provider": None, "json": False})
    assert failed.status == 1 and failed.text.startswith("✗") and "HTTP 401" in failed.text

    board_cmd = _cli_handler(module, "flight board")
    no_direction = board_cmd(ctx, {"airport": "YYZ", "direction": None, "limit": None, "provider": None, "json": False})
    assert no_direction.status == 1 and "direction" in no_direction.text

    monkeypatch.setattr(
        store_mod.FlightStore,
        "board",
        lambda self, airport, direction, **kw: {
            "ok": True,
            "provider": "flightaware",
            "airport": airport,
            "direction": direction,
            "count": 1,
            "matched": 1,
            "flights": [
                {
                    "ident": "AC101",
                    "origin": "YYZ",
                    "destination": "JFK",
                    "status": "En Route",
                    "scheduled_departure": _iso(-3600),
                    "scheduled_arrival": _iso(3600),
                    "gate": "D22",
                    "terminal": "1",
                    "delay_minutes": 12,
                }
            ],
            "note": "",
        },
    )
    board_ok = board_cmd(ctx, {"airport": "YYZ", "direction": "arrivals", "limit": 10, "provider": None, "json": False})
    assert board_ok.status == 0 and "AC101" in board_ok.text
    board_json = board_cmd(ctx, {"airport": "YYZ", "direction": "arrivals", "limit": 10, "provider": None, "json": True})
    assert json.loads(board_json.text)["count"] == 1

    monkeypatch.setattr(
        store_mod.FlightStore,
        "delays",
        lambda self, airport, **kw: {
            "ok": True,
            "provider": "flightaware",
            "airport": airport,
            "category": "weather",
            "color": "yellow",
            "delay_minutes": 30,
            "reasons": [
                {
                    "category": "weather",
                    "reason": "Low visibility",
                    "delay_minutes": 30,
                    "color": "yellow",
                }
            ],
            "note": "",
        },
    )
    delays_cmd = _cli_handler(module, "flight delays")
    delays_ok = delays_cmd(ctx, {"airport": "CYYZ", "json": False})
    assert delays_ok.status == 0 and "CYYZ" in delays_ok.text and "Low visibility" in delays_ok.text

    def fail_delays(self, airport, **kw):
        raise store_mod.FlightError("Airport delays require FlightAware AeroAPI", reason="missing_key")

    monkeypatch.setattr(store_mod.FlightStore, "delays", fail_delays)
    delays_failed = delays_cmd(ctx, {"airport": "CYYZ", "json": False})
    assert delays_failed.status == 1 and delays_failed.text.startswith("✗")


def test_testhost_tool_contract_returns_toolerror(tmp_path):
    from hermes_sdk.testing import TestHost

    module = load_package()
    services = FakeServices(profile_home=tmp_path)
    with TestHost(module.plugin, services=services) as host:
        status = host.call_tool("flight_desk_status", {})
        assert status["ok"] is True and status["default_provider"] is None
        lookup_error = host.call_tool("flightdesk_lookup", {"ident": "AC101"})
        assert isinstance(lookup_error, ToolError)
        assert lookup_error.details["reason"] == "missing_key"
        board_error = host.call_tool(
            "flight_board", {"airport": "YY", "direction": "arrivals"}
        )
        assert isinstance(board_error, ToolError)
        assert board_error.details["reason"] == "invalid_arguments"
        delays_error = host.call_tool("flight_airport_delays", {"airport": "CYYZ"})
        assert isinstance(delays_error, ToolError)
        assert delays_error.details["reason"] == "missing_key"
