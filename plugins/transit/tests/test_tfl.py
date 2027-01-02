"""Offline tests for the Transport for London (TfL) provider."""

from __future__ import annotations

import json

import pytest
from hermes_sdk import HttpResponse, ToolError
from hermes_sdk.tools import ArgumentError

from .conftest import fixture_json

TFL = "api.tfl.gov.uk"
DEFAULT_MODES = "tube,dlr,overground,elizabeth-line,tram"
STATUS_URL = f"{TFL}/Line/Mode/{DEFAULT_MODES}/Status"
SEARCH_KGX = f"{TFL}/StopPoint/Search/Kings%20Cross"
ARRIVALS_KGX = f"{TFL}/StopPoint/940GZZLUKSX/Arrivals"


def _submodule(name):
    from .conftest import submodule

    return submodule(name)


def _line_status_route():
    return ("GET", STATUS_URL, fixture_json("tfl_line_status.json"))


def _search_route():
    return ("GET", SEARCH_KGX, fixture_json("tfl_search_kgx.json"))


def _arrivals_route():
    return ("GET", ARRIVALS_KGX, fixture_json("tfl_arrivals.json"))


# ── alerts / line statuses ─────────────────────────────────────────────────────


def test_tfl_alerts_normalize_line_statuses(build_service):
    service, fake, _services = build_service(routes=[_line_status_route()])
    result = service.alerts(source="tfl")

    request = fake.requests[0]
    assert request["method"] == "GET"
    assert request["path"] == f"/Line/Mode/{DEFAULT_MODES}/Status"
    assert request["params"] == {"detail": "true"}
    assert result["source"] == "tfl"
    assert "Transport for London" in result["attribution"]
    assert result["feed"]["endpoint"] == f"https://{STATUS_URL}?detail=true"
    assert result["feed"]["header"] == {
        "modes": DEFAULT_MODES,
        "line_count": 4,
    }
    assert result["mode"] == DEFAULT_MODES
    assert result["active_only"] is True
    # Good Service is omitted; the future DLR closure is inactive by default.
    assert result["total"] == 3
    assert result["count"] == 3
    assert result["offset"] == 0
    assert result["limit"] == 25
    assert [alert["entity_id"] for alert in result["alerts"]] == [
        "tfl:elizabeth:0",
        "tfl:victoria:0",
        "tfl:victoria:1",
    ]

    elizabeth = result["alerts"][0]
    assert elizabeth["header_text"] == "Elizabeth line (elizabeth-line): Part Closure"
    assert "West Drayton" in elizabeth["description_text"]
    assert elizabeth["effect"] == "NO_SERVICE"
    assert elizabeth["cause"] == "MAINTENANCE"
    assert elizabeth["severity_level"] == "SEVERE"
    assert elizabeth["active"] is True
    assert elizabeth["status_severity"] == 5
    assert elizabeth["status"] == "Part Closure"
    assert elizabeth["disruption_category"] == "PlannedWork"
    assert elizabeth["line_id"] == "elizabeth"
    assert elizabeth["line_name"] == "Elizabeth line"
    assert elizabeth["mode"] == "elizabeth-line"
    assert elizabeth["active_periods"] == [
        {
            "start": "2026-12-31T04:30:00Z",
            "end": "2027-01-03T01:29:00Z",
            "start_epoch": 1798691400,
            "end_epoch": 1798939740,
        }
    ]
    assert elizabeth["informed_entities"] == [
        {
            "agency_id": "TFL",
            "route_id": "elizabeth",
            "route_type": 2,
            "direction_id": None,
            "stop_id": None,
            "trip_id": None,
        }
    ]
    assert elizabeth["tts_header_text"] is None
    assert elizabeth["url"] is None

    severe = result["alerts"][1]
    assert severe["header_text"] == "Victoria (tube): Severe Delays"
    assert severe["effect"] == "SIGNIFICANT_DELAYS"
    assert severe["cause"] == "OTHER_CAUSE"
    assert severe["severity_level"] == "SEVERE"
    assert severe["status_severity"] == 6
    assert severe["informed_entities"][0]["route_type"] == 1

    minor = result["alerts"][2]
    assert minor["header_text"] == "Victoria (tube): Minor Delays"
    assert minor["severity_level"] == "WARNING"
    assert minor["status_severity"] == 9

    lines = {line["line_id"]: line for line in result["line_statuses"]}
    assert lines["bakerloo"]["status"] == "Good Service"
    assert lines["bakerloo"]["active"] is True
    assert lines["victoria"]["statuses"] == ["Severe Delays", "Minor Delays"]
    assert lines["victoria"]["status"] == "Severe Delays"
    assert lines["dlr"]["status"] == "Planned Closure"
    assert lines["dlr"]["statuses"] == ["Good Service", "Planned Closure"]
    assert lines["dlr"]["active"] is False


def test_tfl_alerts_active_only_false_and_filters(build_service):
    service, _fake, _services = build_service(routes=[_line_status_route()])
    all_alerts = service.alerts(source="tfl", active_only=False)
    assert all_alerts["total"] == 4
    assert "tfl:dlr:1" in [alert["entity_id"] for alert in all_alerts["alerts"]]

    victoria = service.alerts(source="tfl", route="victoria")
    assert victoria["total"] == 2
    assert all(alert["line_id"] == "victoria" for alert in victoria["alerts"])

    by_query = service.alerts(source="tfl", query="points failure")
    assert by_query["total"] == 1
    assert by_query["alerts"][0]["line_id"] == "victoria"

    paged = service.alerts(source="tfl", limit=1, offset=1)
    assert paged["total"] == 3
    assert paged["count"] == 1
    assert paged["offset"] == 1
    assert paged["limit"] == 1
    assert paged["alerts"][0]["entity_id"] == "tfl:victoria:0"

    # TfL line statuses are line-level, so a stop filter matches nothing.
    by_stop = service.alerts(source="tfl", stop="940GZZLUKSX")
    assert by_stop["total"] == 0
    assert by_stop["alerts"] == []


def test_tfl_alerts_all_good_service_returns_empty_alerts(build_service):
    payload = [
        {
            "id": "circle",
            "name": "Circle",
            "modeName": "tube",
            "lineStatuses": [
                {
                    "statusSeverity": 10,
                    "statusSeverityDescription": "Good Service",
                    "validityPeriods": [],
                }
            ],
        }
    ]
    service, _fake, _services = build_service(
        routes=[("GET", STATUS_URL, payload)]
    )
    result = service.alerts(source="tfl")
    assert result["total"] == 0
    assert result["alerts"] == []
    assert result["line_statuses"][0]["status"] == "Good Service"
    assert result["line_statuses"][0]["active"] is True


def test_tfl_alerts_custom_mode_request_and_validation(build_service):
    service, fake, _services = build_service(
        routes=[
            (
                "GET",
                f"{TFL}/Line/Mode/bus,tube/Status",
                fixture_json("tfl_line_status.json"),
            )
        ]
    )
    result = service.alerts(source="tfl", mode="bus,tube")
    assert result["mode"] == "bus,tube"
    assert fake.requests[0]["path"] == "/Line/Mode/bus,tube/Status"
    # Sorted/deduplicated mode list, preserving input order.

    with pytest.raises(ValueError, match="mode must be comma-separated"):
        service.alerts(source="tfl", mode="teleport")
    with pytest.raises(ValueError, match="mode applies to source='tfl' only"):
        service.alerts(source="ttc", mode="tube")
    with pytest.raises(ValueError, match="feed applies to source='transitland' only"):
        service.alerts(source="tfl", feed="f-trimet~rt")
    assert len(fake.requests) == 1


def test_tfl_alerts_app_key_sent_and_never_returned(build_service):
    key = "tfl-secret-app-key"
    service, fake, _services = build_service(
        routes=[_line_status_route()], settings={"tfl_app_key": key}
    )
    result = service.alerts(source="tfl")
    assert fake.requests[0]["params"]["app_key"] == key
    assert "app_key" not in result["feed"]["endpoint"]
    assert key not in json.dumps(result)


def test_tfl_alerts_without_app_key_has_no_key_param(build_service):
    service, fake, _services = build_service(routes=[_line_status_route()])
    service.alerts(source="tfl")
    assert "app_key" not in fake.requests[0]["params"]


def test_tfl_alerts_404_and_parse_errors(build_service):
    service_mod = _submodule("service")
    transport_mod = _submodule("transport")
    service, _fake, _services = build_service(
        routes=[
            (
                "GET",
                STATUS_URL,
                HttpResponse(
                    404,
                    {"Content-Type": "application/json"},
                    json.dumps(fixture_json("tfl_404.json")).encode("utf-8"),
                ),
            )
        ]
    )
    with pytest.raises(transport_mod.FetchError) as excinfo:
        service.alerts(source="tfl")
    assert excinfo.value.kind == "not_found"
    assert excinfo.value.status == 404

    service2, _fake2, _services2 = build_service(
        routes=[("GET", STATUS_URL, {"error": "not a list"})]
    )
    with pytest.raises(transport_mod.FetchError) as excinfo2:
        service2.alerts(source="tfl")
    assert excinfo2.value.kind == "parse"
    assert "TfL" in str(excinfo2.value)
    assert isinstance(service_mod.TransitService, type)


def test_tfl_alerts_429_retries_once_and_redacts_app_key(build_service):
    key = "tfl-secret-app-key"
    service, fake, _services = build_service(
        routes=[
            (
                "GET",
                STATUS_URL,
                HttpResponse(
                    429,
                    {"Content-Type": "text/plain"},
                    f"Invalid app_key is provided: {key}".encode("utf-8"),
                ),
            )
        ],
        settings={"tfl_app_key": key},
    )
    transport_mod = _submodule("transport")
    with pytest.raises(transport_mod.FetchError) as excinfo:
        service.alerts(source="tfl")
    assert excinfo.value.kind == "rate_limit"
    assert excinfo.value.status == 429
    assert len(fake.requests) == 2
    assert key not in str(excinfo.value)
    assert "***" in str(excinfo.value)


# ── departures / arrivals ─────────────────────────────────────────────────────


def test_tfl_departures_by_naptan_stop_id(build_service):
    service, fake, _services = build_service(routes=[_arrivals_route()])
    result = service.departures(stop="940GZZLUKSX", source="tfl")

    assert fake.count("GET") == 1
    assert fake.requests[0]["path"] == "/StopPoint/940GZZLUKSX/Arrivals"
    assert result["source"] == "tfl"
    assert "Transport for London" in result["attribution"]
    assert result["feed"]["endpoint"] == f"https://{ARRIVALS_KGX}"
    assert result["stop"]["stop_id"] == "940GZZLUKSX"
    assert result["stop"]["name"] == "King's Cross St. Pancras Underground Station"
    assert result["stop"]["onestop_id"] is None
    assert result["stop"]["timezone"] == "Europe/London"
    assert result["stop"]["latitude"] is None
    assert result["stop"]["resolved_from"] == "stop_id"
    assert result["stop_alerts"] == []
    assert result["window_seconds"] == 3600
    assert result["relative_date"] is None
    assert result["total"] == 6
    assert result["count"] == 6
    assert result["limit"] == 10
    assert result["truncated"] is False
    assert any("live predictions only" in note for note in result["notes"])
    assert [d["time_to_station_seconds"] for d in result["departures"]] == [
        6,
        53,
        113,
        293,
        1431,
        1732,
    ]

    first = result["departures"][0]
    assert first["trip_id"] == "-1739872196"
    assert first["trip_headsign"] == "Aldgate"
    assert first["route_id"] == "metropolitan"
    assert first["route_short_name"] == "Metropolitan"
    assert first["route_long_name"] == "Metropolitan"
    assert first["route_type"] == 1
    assert first["agency_id"] == "TFL"
    assert first["agency_name"] == "Transport for London"
    assert first["estimated"] == "2027-01-02T15:49:01Z"
    assert first["estimated_utc"] == "2027-01-02T15:49:01Z"
    assert first["arrival_estimated_utc"] == "2027-01-02T15:49:01Z"
    assert first["scheduled"] is None
    assert first["scheduled_utc"] is None
    assert first["estimated_delay_seconds"] is None
    assert first["schedule_relationship"] is None
    assert first["date"] == "2027-01-02"
    assert first["alert_count"] == 0
    assert first["alerts"] == []
    assert first["vehicle_id"] == "401"
    assert first["mode_name"] == "tube"
    assert first["platform_name"] == "Eastbound - Platform 2"
    assert first["stop_headsign"] == "Eastbound - Platform 2"
    assert first["direction"] == "outbound"
    assert first["current_location"] == "At Platform"
    assert first["destination_name"] == "Aldgate Underground Station"
    assert first["station_name"] == "King's Cross St. Pancras Underground Station"
    assert first["naptan_id"] == "940GZZLUKSX"


def test_tfl_departures_route_next_seconds_and_limit_filters(build_service):
    service, _fake, _services = build_service(routes=[_arrivals_route()])

    circle = service.departures(stop="940GZZLUKSX", source="tfl", route="circle")
    assert circle["total"] == 2
    assert [d["time_to_station_seconds"] for d in circle["departures"]] == [53, 1732]
    assert all(d["route_id"] == "circle" for d in circle["departures"])

    by_name = service.departures(
        stop="940GZZLUKSX", source="tfl", route="Hammersmith & City"
    )
    assert by_name["total"] == 2
    assert [d["time_to_station_seconds"] for d in by_name["departures"]] == [113, 293]

    short = service.departures(
        stop="940GZZLUKSX", source="tfl", next_seconds=100
    )
    assert short["total"] == 2
    assert [d["time_to_station_seconds"] for d in short["departures"]] == [6, 53]

    limited = service.departures(stop="940GZZLUKSX", source="tfl", limit=2)
    assert limited["total"] == 6
    assert limited["count"] == 2
    assert limited["limit"] == 2
    assert limited["truncated"] is True
    assert [d["time_to_station_seconds"] for d in limited["departures"]] == [6, 53]


def test_tfl_departures_resolves_station_name_via_search(build_service):
    service, fake, _services = build_service(
        routes=[_search_route(), _arrivals_route()]
    )
    result = service.departures(stop="Kings Cross", source="tfl", limit=2)

    assert fake.requests[0]["path"] == "/StopPoint/Search/Kings%20Cross"
    assert fake.requests[0]["params"] == {
        "modes": "tube,dlr,overground,elizabeth-line,tram,bus",
        "includeHubs": "false",
        "maxResults": "5",
    }
    assert fake.requests[1]["path"] == "/StopPoint/940GZZLUKSX/Arrivals"
    stop = result["stop"]
    assert stop["stop_id"] == "940GZZLUKSX"
    assert stop["name"] == "King's Cross St. Pancras Underground Station"
    assert stop["resolved_from"] == "search"
    assert stop["modes"] == ["tube"]
    assert stop["latitude"] == 51.530663
    assert stop["longitude"] == -0.123194
    assert result["count"] == 2
    assert result["total"] == 6


def test_tfl_departures_empty_stop_and_validation(build_service):
    service, _fake, _services = build_service(
        routes=[("GET", ARRIVALS_KGX, [])]
    )
    empty = service.departures(stop="940GZZLUKSX", source="tfl")
    assert empty["total"] == 0
    assert empty["count"] == 0
    assert empty["departures"] == []
    assert empty["stop"]["name"] is None

    with pytest.raises(ValueError, match="relative_date applies to source='transitland' only"):
        service.departures(
            stop="940GZZLUKSX", source="tfl", relative_date="TODAY"
        )
    with pytest.raises(ValueError, match="source must be 'transitland' or 'tfl'"):
        service.departures(stop="x", source="ttc")
    with pytest.raises(ValueError, match="stop must not be blank"):
        service.departures(stop="   ", source="tfl")


def test_tfl_departures_unknown_stop_and_404(build_service):
    transport_mod = _submodule("transport")
    service, _fake, _services = build_service(
        routes=[
            (
                "GET",
                f"{TFL}/StopPoint/Search/Nowhere",
                {"query": "Nowhere", "total": 0, "matches": []},
            )
        ]
    )
    with pytest.raises(transport_mod.FetchError) as excinfo:
        service.departures(stop="Nowhere", source="tfl")
    assert excinfo.value.kind == "not_found"
    assert "no stop matched" in str(excinfo.value)

    service2, _fake2, _services2 = build_service(
        routes=[
            (
                "GET",
                f"{TFL}/StopPoint/940GZZLUNOPE/Arrivals",
                HttpResponse(
                    404,
                    {"Content-Type": "application/json"},
                    json.dumps(fixture_json("tfl_404.json")).encode("utf-8"),
                ),
            )
        ]
    )
    with pytest.raises(transport_mod.FetchError) as excinfo2:
        service2.departures(stop="940GZZLUNOPE", source="tfl")
    assert excinfo2.value.kind == "not_found"
    assert excinfo2.value.status == 404


def test_tfl_helpers_stop_id_detection_and_modes():
    tfl = _submodule("tfl")
    assert tfl.looks_like_stop_id("940GZZLUKSX")
    assert tfl.looks_like_stop_id("490000129D")
    assert tfl.looks_like_stop_id("HUBKGX")
    assert not tfl.looks_like_stop_id("Kings Cross")
    assert not tfl.looks_like_stop_id("Waterloo")
    assert tfl.validate_modes(None) == (
        "tube",
        "dlr",
        "overground",
        "elizabeth-line",
        "tram",
    )
    assert tfl.validate_modes("bus, tube,bus") == ("bus", "tube")
    with pytest.raises(ValueError):
        tfl.validate_modes("teleport")


# ── tools and CLI ──────────────────────────────────────────────────────────────


def test_tfl_tools_end_to_end(make_host):
    host, fake = make_host(
        routes=[_line_status_route(), _arrivals_route()]
    )
    with host:
        alerts = host.call_tool(
            "transit_alerts", {"source": "tfl", "route": "victoria"}
        )
        assert isinstance(alerts, dict)
        assert alerts["source"] == "tfl"
        assert alerts["total"] == 2
        assert alerts["alerts"][0]["line_name"] == "Victoria"

        departures = host.call_tool(
            "transit_departures",
            {"source": "tfl", "stop": "940GZZLUKSX", "limit": 2},
        )
        assert isinstance(departures, dict)
        assert departures["source"] == "tfl"
        assert departures["count"] == 2
        assert departures["total"] == 6
        assert departures["truncated"] is True

        bad_mode = host.call_tool(
            "transit_alerts", {"source": "tfl", "mode": "teleport"}
        )
        assert isinstance(bad_mode, ToolError)
        assert bad_mode.details["reason"] == "invalid_arguments"

        with pytest.raises(ArgumentError):
            host.call_tool("transit_departures", {"source": "ttc", "stop": "x"})
    assert len(fake.requests) == 2


def test_tfl_tool_error_mapping_for_alerts_and_departures(make_host):
    host, _fake = make_host(
        routes=[
            (
                "GET",
                STATUS_URL,
                HttpResponse(
                    429,
                    {"Content-Type": "text/plain"},
                    b"Too Many Requests",
                ),
            ),
            (
                "GET",
                f"{TFL}/StopPoint/Search/Nowhere",
                {"query": "Nowhere", "total": 0, "matches": []},
            ),
        ],
        settings={"tfl_app_key": "tfl-secret-app-key"},
    )
    with host:
        alerts = host.call_tool("transit_alerts", {"source": "tfl"})
        assert isinstance(alerts, ToolError)
        assert alerts.details["reason"] == "rate_limit"
        assert alerts.details["status"] == 429
        assert "tfl-secret-app-key" not in alerts.message

        departures = host.call_tool(
            "transit_departures", {"source": "tfl", "stop": "Nowhere"}
        )
        assert isinstance(departures, ToolError)
        assert departures.details["reason"] == "not_found"
        assert "no stop matched" in departures.message


def test_tfl_cli_alerts_and_departures(make_host):
    host, fake = make_host(
        routes=[
            _line_status_route(),
            (
                "GET",
                f"{TFL}/Line/Mode/tube/Status",
                fixture_json("tfl_line_status.json"),
            ),
            _arrivals_route(),
        ]
    )
    with host:
        alerts_json = host.run_command(
            "transit alerts",
            ["--source", "tfl", "--route", "victoria", "--json"],
        )
        assert alerts_json.status == 0, alerts_json.text
        payload = json.loads(alerts_json.text)
        assert payload["source"] == "tfl"
        assert payload["count"] == 2

        alerts_text = host.run_command(
            "transit alerts", ["--source", "tfl", "--mode", "tube"]
        )
        assert alerts_text.status == 0, alerts_text.text
        assert "tfl alerts" in alerts_text.text
        assert "Severe Delays" in alerts_text.text
        assert "Elizabeth line" in alerts_text.text

        departures_json = host.run_command(
            "transit departures",
            ["940GZZLUKSX", "--source", "tfl", "--limit", "2", "--json"],
        )
        assert departures_json.status == 0, departures_json.text
        dep_payload = json.loads(departures_json.text)
        assert dep_payload["source"] == "tfl"
        assert dep_payload["count"] == 2
        assert dep_payload["total"] == 6

        departures_text = host.run_command(
            "transit departures",
            ["940GZZLUKSX", "--source", "tfl", "--limit", "2"],
        )
        assert departures_text.status == 0, departures_text.text
        assert "King's Cross St. Pancras Underground Station" in departures_text.text
        assert "Metropolitan" in departures_text.text
        assert "source: tfl" in departures_text.text

        bad = host.run_command(
            "transit departures",
            ["940GZZLUKSX", "--source", "tfl", "--relative-date", "TODAY"],
        )
        assert bad.status == 1
        assert "relative_date applies to source='transitland' only" in bad.text
    assert len(fake.requests) == 4


def test_plugin_yaml_declares_tfl_app_key(plugin_module):
    from .conftest import ROOT

    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert "tfl_app_key:" in text
    assert "api.tfl.gov.uk" in text
