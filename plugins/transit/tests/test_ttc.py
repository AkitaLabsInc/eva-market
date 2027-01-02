"""TTC tests: tolerant textproto parser, GTFS-RT normalisation and the TTC service flows."""

from __future__ import annotations

import pytest

from .conftest import (
    CLOCK,
    TTC_ALERTS,
    TTC_BUS_ALERTS,
    TTC_BUS_TRIPS,
    TTC_TRIPS,
    TTC_VEHICLES,
    fixture_text,
    submodule,
)


def ttc_routes(kind: str = "vehicles", extra: list | None = None) -> list[tuple[str, str, object]]:
    fixtures = {
        "vehicles": (TTC_VEHICLES, "ttc_vehicles.txt"),
        "subway_trips": (TTC_TRIPS, "ttc_trips_subway.txt"),
        "bus_trips": (TTC_BUS_TRIPS, "ttc_trips_subway.txt"),
        "alerts": (TTC_ALERTS, "ttc_alerts.txt"),
        "bus_alerts": (TTC_BUS_ALERTS, "ttc_bus_alerts.txt"),
    }
    fragment, name = fixtures[kind]
    return [("GET", fragment, fixture_text(name))] + (extra or [])


# ── textproto parser units ─────────────────────────────────────────────────────


def test_parse_textproto_handles_textproto_and_json_entities():
    textproto = submodule("textproto")
    parsed = textproto.parse_textproto(fixture_text("ttc_alerts.txt"))
    entities = parsed["entity"]
    assert len(entities) == 6
    assert parsed["header"]["gtfs_realtime_version"] == "2.0"
    first = entities[0]["alert"]
    assert first["cause"] == "POLICE_ACTIVITY"
    assert first["effect"] == "NO_SERVICE"
    assert first["header_text"]["translation"]["text"].startswith("Line 4 Sheppard")
    # repeated blocks become lists
    assert [e["route_id"] for e in first["informed_entity"]] == ["4", "4", "4", "4"]
    assert len(first["informed_entity"][0]) == 2
    # the last two entities are JSON-style blocks: camelCase keys are folded, arrays parsed
    survey = entities[4]["alert"]
    assert entities[4]["id"] == "00005"
    assert survey["cause"] == "OTHER_CAUSE"
    assert survey["effect"] == "NO_EFFECT"
    assert survey["header_text"]["translation"][0]["text"] == (
        "Tell us about your experience riding on Line 5."
    )
    assert survey["active_period"][0] == {"start": "1791194400", "end": "1793505599"}
    assert survey["informed_entity"] == [{"route_id": "5"}]


def test_parse_textproto_comments_escapes_and_arrays():
    textproto = submodule("textproto")
    parsed = textproto.parse_textproto(
        "# leading comment\n"
        'header { gtfs_realtime_version: "2.0" timestamp: 10 }\n'
        "entity { id: 1 alert { headerText { translation { text: \"a \\\"b\\\"\\n\" language: \"en\" } } "
        "informedEntity: [ { routeId: \"1\" }, { routeId: \"2\" } ] } }\n"
    )
    assert parsed["header"] == {"gtfs_realtime_version": "2.0", "timestamp": "10"}
    alert = parsed["entity"]["alert"]
    assert alert["header_text"]["translation"]["text"] == 'a "b"\n'
    assert alert["informed_entity"] == [{"route_id": "1"}, {"route_id": "2"}]


def test_parse_textproto_errors_and_empty():
    textproto = submodule("textproto")
    assert textproto.parse_textproto("") == {}
    assert textproto.parse_textproto("   \n# only a comment\n") == {}
    with pytest.raises(textproto.ParseError):
        textproto.parse_textproto('entity { id: "unterminated }')
    with pytest.raises(textproto.ParseError):
        textproto.parse_textproto("entity { id: \"1\" alert { effect: NO_SERVICE }")


def test_normalize_feed_maps_camelcase_alerts_and_enum_ints():
    gtfsrt = submodule("gtfsrt")
    payload = {
        "header": {"timestamp": "1798845400", "gtfsRealtimeVersion": "2.0"},
        "entity": [
            {
                "id": "x1",
                "alert": {
                    "activePeriod": [{"start": "1798800000", "end": "1798900000"}],
                    "informedEntity": [
                        {"routeId": "504", "stopId": "14768", "trip": {"tripId": "trip-9"}}
                    ],
                    "headerText": {"translation": [{"text": "Hello", "language": "en"}]},
                    "descriptionText": {"translation": [{"text": "World", "language": "en"}]},
                    "severityLevel": "WARNING",
                    "cause": "CONSTRUCTION",
                    "effect": "DETOUR",
                },
            },
            {
                "id": "x2",
                "alert": {
                    "activePeriod": [{"start": "1791000000", "end": "1792000000"}],
                    "informedEntity": [{"routeId": "38"}],
                    "effect": "NO_SERVICE",
                },
            },
        ],
    }
    normalized = gtfsrt.normalize_feed(payload, now=CLOCK)
    assert normalized["header"]["timestamp"] == "2027-01-01T23:16:40Z"
    assert normalized["header"]["timestamp_epoch"] == 1798845400
    first, second = normalized["alerts"]
    assert first["header_text"] == "Hello"
    assert first["description_text"] == "World"
    assert first["severity_level"] == "WARNING"
    assert first["informed_entities"][0]["trip_id"] == "trip-9"
    assert first["active"] is True
    assert second["active"] is False


# ── service.ttc: vehicles ──────────────────────────────────────────────────────


def test_ttc_vehicles_default_and_paging(build_service):
    service, fake, _ = build_service(routes=ttc_routes("vehicles"))
    result = service.ttc(kind="vehicles")
    assert result["source"] == "ttc"
    assert result["total"] == 17 and result["count"] == 17
    assert result["feed"]["endpoint"] == "https://gtfsrt.ttc.ca/vehicles/position?format=text"
    assert result["feed"]["header"]["timestamp_epoch"] == 1798845229
    assert "TTC" in result["attribution"]
    first = result["vehicles"][0]
    assert first["entity_id"] == "1"
    assert first["vehicle_id"] == "3638"
    assert first["route_id"] == "96"
    assert first["latitude"] == pytest.approx(43.750877)
    assert first["current_status"] == "IN_TRANSIT_TO"
    assert first["occupancy_status"] == "EMPTY"
    assert first["timestamp"] == "2027-01-01T23:13:28Z"
    assert first["age_seconds"] == 392
    assert fake.count("GET", TTC_VEHICLES) == 1

    paged = service.ttc(kind="vehicles", limit=5, offset=15)
    assert paged["total"] == 17 and paged["count"] == 2
    assert [v["entity_id"] for v in paged["vehicles"]] == ["29", "287"]


def test_ttc_vehicles_filters(build_service):
    service, _fake, _ = build_service(routes=ttc_routes("vehicles"))
    by_route = service.ttc(kind="vehicles", route="96")
    assert sorted(v["entity_id"] for v in by_route["vehicles"]) == ["1", "2", "7"]
    multi = service.ttc(kind="vehicles", route="504, 927")
    assert sorted(v["entity_id"] for v in multi["vehicles"]) == ["29", "5"]
    by_vehicle = service.ttc(kind="vehicles", vehicle="4502")
    assert [v["entity_id"] for v in by_vehicle["vehicles"]] == ["29"]
    by_entity = service.ttc(kind="vehicles", vehicle="1")
    assert [v["entity_id"] for v in by_entity["vehicles"]] == ["1"]
    by_stop = service.ttc(kind="vehicles", stop="8864")
    assert [v["entity_id"] for v in by_stop["vehicles"]] == ["1"]
    assert service.ttc(kind="vehicles", stop="nope")["total"] == 0


def test_ttc_vehicles_proximity_filter(build_service):
    service, _fake, _ = build_service(routes=ttc_routes("vehicles"))
    all_vehicles = service.ttc(kind="vehicles", limit=500)["vehicles"]
    service_mod = submodule("service")
    expected = sorted(
        v["entity_id"]
        for v in all_vehicles
        if service_mod.haversine_m(
            43.75, -79.61, v["latitude"], v["longitude"]
        )
        <= 2000.0
    )
    near = service.ttc(kind="vehicles", lat=43.75, lon=-79.61, radius_km=2.0)
    assert sorted(v["entity_id"] for v in near["vehicles"]) == expected
    assert sorted(v["entity_id"] for v in near["vehicles"])[:1] == ["1"]
    assert near["vehicles"][0]["distance_km"] <= near["vehicles"][-1]["distance_km"]
    assert all(v["distance_km"] <= 2.0 for v in near["vehicles"])
    # a tiny radius isolates the closest vehicle only
    tight = service.ttc(kind="vehicles", lat=43.750877, lon=-79.61424, radius_km=0.1)
    assert [v["entity_id"] for v in tight["vehicles"]] == ["1"]


# ── service.ttc: trips ─────────────────────────────────────────────────────────


def test_ttc_subway_trips_and_filters(build_service):
    service, _fake, _ = build_service(routes=ttc_routes("subway_trips"))
    result = service.ttc(kind="subway_trips")
    assert result["total"] == 9 and result["count"] == 9
    assert result["feed"]["endpoint"] == "https://gtfsrt.ttc.ca/trips/subway?format=text"
    first = result["trip_updates"][0]
    assert first["trip_id"] == "194419344"
    assert first["route_id"] == "6"
    assert first["vehicle_id"] == "16"
    assert first["stop_time_updates"][0]["stop_id"] == "16294"
    assert first["stop_time_updates"][0]["arrival_time"] == "2026-12-01T18:50:49Z"
    by_route = service.ttc(kind="subway_trips", route="2")
    assert by_route["total"] == 5
    assert all(t["route_id"] == "2" for t in by_route["trip_updates"])
    by_stop = service.ttc(kind="subway_trips", stop="13852")
    assert [t["trip_id"] for t in by_stop["trip_updates"]] == ["194407135"]
    assert len(by_stop["trip_updates"][0]["stop_time_updates"]) == 14
    by_vehicle = service.ttc(kind="subway_trips", vehicle="216")
    assert [t["trip_id"] for t in by_vehicle["trip_updates"]] == ["194418376"]


def test_ttc_bus_trips_kind(build_service):
    service, fake, _ = build_service(routes=ttc_routes("bus_trips"))
    result = service.ttc(kind="bus_trips", limit=3)
    assert result["kind"] == "bus_trips"
    assert result["total"] == 9 and result["count"] == 3
    assert fake.count("GET", TTC_BUS_TRIPS) == 1


# ── service.ttc: alerts ────────────────────────────────────────────────────────


def test_ttc_alerts_active_filter_and_filters(build_service):
    service, _fake, _ = build_service(routes=ttc_routes("alerts"))
    active = service.ttc(kind="alerts")
    assert active["active_only"] is True
    assert active["total"] == 4
    assert sorted(a["entity_id"] for a in active["alerts"]) == ["100", "108", "83463", "83464"]
    first = next(a for a in active["alerts"] if a["entity_id"] == "83464")
    assert first["cause"] == "POLICE_ACTIVITY"
    assert first["effect"] == "NO_SERVICE"
    assert first["active"] is True
    assert first["header_text"].startswith("Line 4 Sheppard: No service")
    assert first["informed_entities"][0] == {
        "agency_id": None,
        "route_id": "4",
        "route_type": None,
        "direction_id": None,
        "stop_id": "13862",
        "trip_id": None,
    }
    assert first["active_periods"][0]["start_epoch"] == 1798844572
    assert first["active_periods"][0]["end"] is None

    everything = service.ttc(kind="alerts", active_only=False)
    assert everything["total"] == 6
    expired = next(a for a in everything["alerts"] if a["entity_id"] == "00005")
    assert expired["active"] is False
    assert expired["effect"] == "NO_EFFECT"
    assert expired["header_text"] == "Tell us about your experience riding on Line 5."

    by_route = service.ttc(kind="alerts", route="4")
    assert [a["entity_id"] for a in by_route["alerts"]] == ["83464"]
    by_stop = service.ttc(kind="alerts", stop="13862")
    assert [a["entity_id"] for a in by_stop["alerts"]] == ["83464"]
    by_query = service.ttc(kind="alerts", query="sheppard")
    assert sorted(a["entity_id"] for a in by_query["alerts"]) == ["83463", "83464"]
    survey = service.ttc(kind="alerts", query="survey", active_only=False)
    assert sorted(a["entity_id"] for a in survey["alerts"]) == ["00005", "00006"]
    paged = service.ttc(kind="alerts", limit=2, offset=3)
    assert paged["total"] == 4 and paged["count"] == 1


def test_ttc_bus_alerts_have_no_period_as_active(build_service):
    service, fake, _ = build_service(routes=ttc_routes("bus_alerts"))
    result = service.ttc(kind="bus_alerts")
    assert result["total"] == 3
    assert result["feed"]["endpoint"] == "https://bustime.ttc.ca/gtfsrt/alerts?debug=true"
    assert all(a["active"] is True and a["active_periods"] == [] for a in result["alerts"])
    assert fake.count("GET", TTC_BUS_ALERTS) == 1


def test_ttc_validation(build_service):
    service, _fake, _ = build_service(routes=ttc_routes("vehicles"))
    with pytest.raises(ValueError):
        service.ttc(kind="boats")
    with pytest.raises(ValueError):
        service.ttc(kind="vehicles", limit=501)
    with pytest.raises(ValueError):
        service.ttc(kind="vehicles", offset=-1)
    with pytest.raises(ValueError):
        service.ttc(kind="vehicles", lat=43.7)
    with pytest.raises(ValueError):
        service.ttc(kind="alerts", lat=43.7, lon=-79.3)
    with pytest.raises(ValueError):
        service.ttc(kind="vehicles", query="snapshot")
    with pytest.raises(ValueError):
        service.ttc(kind="vehicles", radius_km=99)
