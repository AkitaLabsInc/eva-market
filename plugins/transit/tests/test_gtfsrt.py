"""GTFS-RT decoding tests: protobuf, GO/Metrolinx JSON and keyed agency realtime flows."""

from __future__ import annotations

import pytest

from .conftest import (
    CLOCK,
    fixture_bytes,
    fixture_json,
    submodule,
)

GO = "api.openmetrolinx.com/OpenDataAPI/api/V1/Gtfs/Feed/"
STM = "api.stm.info/pub/od/gtfs-rt/ic/v2/"
TLK = "gtfsapi.translink.ca/v3/"


# ── protobuf decoder ───────────────────────────────────────────────────────────


def test_protobuf_vehicle_positions():
    gtfsrt = submodule("gtfsrt")
    normalized = gtfsrt.normalize_feed(
        gtfsrt.decode_feed_message(fixture_bytes("stm_vehicles.pb")), now=CLOCK
    )
    assert normalized["header"]["timestamp"] == "2027-01-01T23:16:40Z"
    assert len(normalized["vehicles"]) == 2
    first, second = normalized["vehicles"]
    assert first["entity_id"] == "stm-v-1"
    assert first["vehicle_id"] == "31-101"
    assert first["route_id"] == "141"
    assert first["trip_id"] == "stm-trip-1"
    assert first["direction_id"] == 1
    assert first["schedule_relationship"] == "SCHEDULED"
    assert first["latitude"] == pytest.approx(45.5089)
    assert first["longitude"] == pytest.approx(-73.5617)
    assert first["bearing"] == pytest.approx(90.0)
    assert first["speed"] == pytest.approx(0.0)
    assert first["stop_id"] == "52411"
    assert first["current_stop_sequence"] == 7
    assert first["current_status"] == "STOPPED_AT"
    assert first["occupancy_status"] == "FEW_SEATS_AVAILABLE"
    assert first["timestamp"] == "2027-01-01T23:16:30Z"
    assert first["age_seconds"] == 210
    assert second["trip_id"] is None and second["route_id"] is None
    assert second["occupancy_status"] == "EMPTY"


def test_protobuf_trip_updates():
    gtfsrt = submodule("gtfsrt")
    normalized = gtfsrt.normalize_feed(
        gtfsrt.decode_feed_message(fixture_bytes("stm_trips.pb")), now=CLOCK
    )
    assert len(normalized["trip_updates"]) == 1
    trip = normalized["trip_updates"][0]
    assert trip["entity_id"] == "stm-tu-1"
    assert trip["trip_id"] == "stm-trip-1"
    assert trip["route_id"] == "141"
    assert trip["vehicle_id"] == "31-101"
    assert trip["timestamp"] == "2027-01-01T23:16:35Z"
    first, second = trip["stop_time_updates"]
    assert first == {
        "stop_sequence": 8,
        "stop_id": "52412",
        "arrival_time": "2027-01-01T23:21:40Z",
        "arrival_delay": None,
        "arrival_uncertainty": None,
        "departure_time": "2027-01-01T23:21:50Z",
        "departure_delay": None,
        "departure_uncertainty": None,
        "schedule_relationship": "SCHEDULED",
    }
    assert second["stop_sequence"] == 9
    assert second["stop_id"] == "52413"
    assert second["arrival_time"] == "2027-01-01T23:23:20Z"
    assert second["schedule_relationship"] == "SKIPPED"


def test_protobuf_alerts_enum_names_and_periods():
    gtfsrt = submodule("gtfsrt")
    normalized = gtfsrt.normalize_feed(
        gtfsrt.decode_feed_message(fixture_bytes("translink_alerts.pb")), now=CLOCK
    )
    assert len(normalized["alerts"]) == 2
    first, second = normalized["alerts"]
    assert first["entity_id"] == "tl-al-1"
    assert first["header_text"] == "099 Broadway delays due to snow"
    assert first["description_text"] == "Expect 20 minute delays."
    assert first["cause"] == "WEATHER"
    assert first["effect"] == "SIGNIFICANT_DELAYS"
    assert first["severity_level"] == "WARNING"
    assert first["active"] is True
    assert first["active_periods"][0]["start"] == "2027-01-01T10:40:00Z"
    assert first["active_periods"][0]["end"] == "2027-01-02T14:26:40Z"
    assert [e["route_id"] for e in first["informed_entities"]] == ["099", "099"]
    assert first["informed_entities"][0]["stop_id"] == "50001"
    assert second["entity_id"] == "tl-al-2"
    assert second["cause"] == "UNKNOWN_CAUSE"
    assert second["effect"] == "NO_SERVICE"
    assert second["severity_level"] is None
    assert second["active"] is False


def test_real_mbta_capture_decodes():
    gtfsrt = submodule("gtfsrt")
    normalized = gtfsrt.normalize_feed(
        gtfsrt.decode_feed_message(fixture_bytes("mbta_vehicle_positions.pb")), now=CLOCK
    )
    assert normalized["header"]["gtfs_realtime_version"] == "2.0"
    assert len(normalized["vehicles"]) > 300
    vehicle = normalized["vehicles"][0]
    assert vehicle["vehicle_id"] and vehicle["vehicle_id"] == vehicle["entity_id"]
    assert -90 <= vehicle["latitude"] <= 90
    assert -180 <= vehicle["longitude"] <= 180
    assert any(v["route_id"] for v in normalized["vehicles"])


@pytest.mark.parametrize(
    "payload",
    [b"", b"not protobuf at all", b"\x0a\x05ab", b"\x12\x7f\x08"],
)
def test_protobuf_rejects_malformed_bytes(payload):
    gtfsrt = submodule("gtfsrt")
    with pytest.raises(gtfsrt.ProtobufError):
        gtfsrt.decode_feed_message(payload)


# ── GO/Metrolinx JSON normalisation ────────────────────────────────────────────


def test_go_vehicle_json_normalization():
    gtfsrt = submodule("gtfsrt")
    normalized = gtfsrt.normalize_feed(fixture_json("go_vehicles.json"), now=CLOCK)
    assert normalized["header"]["gtfs_realtime_version"] == "2.0"
    assert normalized["header"]["feed_version"] == "go-20270101"
    assert len(normalized["vehicles"]) == 2
    first = normalized["vehicles"][0]
    assert first["vehicle_id"] == "801"
    assert first["route_id"] == "LW"
    assert first["trip_id"] == "go-trip-1"
    assert first["latitude"] == pytest.approx(43.6453)
    assert first["longitude"] == pytest.approx(-79.3806)
    assert first["speed"] == pytest.approx(12.5)
    assert first["current_status"] == "STOPPED_AT"
    assert first["occupancy_status"] == "MANY_SEATS_AVAILABLE"
    assert first["age_seconds"] == 210


def test_go_alert_and_trip_json_normalization():
    gtfsrt = submodule("gtfsrt")
    alerts = gtfsrt.normalize_feed(fixture_json("go_alerts.json"), now=CLOCK)["alerts"]
    assert len(alerts) == 2
    first, second = alerts
    assert first["header_text"] == "Lakeshore West delays"
    assert first["description_text"] == "Expect 15 minute delays."
    assert first["cause"] == "WEATHER"
    assert first["effect"] == "SIGNIFICANT_DELAYS"
    assert first["severity_level"] == "WARNING"
    assert first["active"] is True
    assert second["active"] is False
    trips = gtfsrt.normalize_feed(fixture_json("go_trips.json"), now=CLOCK)["trip_updates"]
    assert len(trips) == 1
    trip = trips[0]
    assert trip["route_id"] == "LW"
    assert trip["delay"] == 120
    assert [u["stop_id"] for u in trip["stop_time_updates"]] == ["EX", "WE"]
    assert trip["stop_time_updates"][0]["arrival_time"] == "2027-01-01T23:21:40Z"


# ── service.realtime: GO ───────────────────────────────────────────────────────


def test_realtime_go_vehicles_and_trips(build_service):
    routes = [
        ("GET", GO + "VehiclePosition", fixture_json("go_vehicles.json")),
        ("GET", GO + "TripUpdates", fixture_json("go_trips.json")),
    ]
    service, fake, _ = build_service(routes=routes, secrets={"GO_API_KEY": "go-test-secret"})
    result = service.realtime(agency="go", kind="vehicles")
    assert result["agency"] == "go" and result["kind"] == "vehicles"
    assert result["feed"]["endpoint"] == "https://api.openmetrolinx.com/OpenDataAPI/api/V1/Gtfs/Feed/VehiclePosition"
    assert result["total"] == 2 and result["count"] == 2
    assert result["vehicles"][0]["vehicle_id"] == "801"
    assert "GO Transit" in result["attribution"]
    request = fake.requests[0]
    assert request["params"]["key"] == "go-test-secret"
    assert "go-test-secret" not in result["feed"]["endpoint"]
    assert "go-test-secret" not in str(result)

    by_route = service.realtime(agency="go", kind="vehicles", route="up")
    assert [v["vehicle_id"] for v in by_route["vehicles"]] == ["901"]
    trips = service.realtime(agency="go", kind="trip_updates", route="LW")
    assert trips["total"] == 1
    assert trips["trip_updates"][0]["stop_time_updates"][1]["stop_id"] == "WE"
    assert fake.count("GET", GO + "TripUpdates") == 1


# ── service.realtime: STM ──────────────────────────────────────────────────────


def test_realtime_stm_vehicles_and_trips(build_service):
    routes = [
        ("GET", STM + "vehiclePositions", fixture_bytes("stm_vehicles.pb")),
        ("GET", STM + "tripUpdates", fixture_bytes("stm_trips.pb")),
    ]
    service, fake, _ = build_service(routes=routes, secrets={"STM_API_KEY": "stm-test-secret"})
    result = service.realtime(agency="stm", kind="vehicles")
    assert result["feed"]["endpoint"] == "https://api.stm.info/pub/od/gtfs-rt/ic/v2/vehiclePositions"
    assert result["total"] == 2
    assert result["vehicles"][0]["vehicle_id"] == "31-101"
    request = fake.requests[0]
    headers = {k.lower(): v for k, v in request["headers"].items()}
    assert headers["apikey"] == "stm-test-secret"
    assert "stm-test-secret" not in request["url"]

    filtered = service.realtime(agency="stm", kind="vehicles", route="141")
    assert [v["vehicle_id"] for v in filtered["vehicles"]] == ["31-101"]
    trips = service.realtime(agency="stm", kind="trip_updates", vehicle="31-101")
    assert trips["total"] == 1
    assert trips["trip_updates"][0]["stop_time_updates"][1]["schedule_relationship"] == "SKIPPED"


def test_realtime_stm_has_no_alerts_feed(build_service):
    service, _fake, _ = build_service(routes=[], secrets={"STM_API_KEY": "stm-test-secret"})
    service_error = submodule("service").TransitServiceError
    with pytest.raises(service_error) as info:
        service.realtime(agency="stm", kind="alerts")
    assert info.value.reason == "unsupported_source"
    assert "STM" in str(info.value)


# ── service.realtime: TransLink ────────────────────────────────────────────────


def test_realtime_translink_vehicles_and_alerts(build_service):
    routes = [
        ("GET", TLK + "gtfsposition", fixture_bytes("translink_vehicles.pb")),
        ("GET", TLK + "gtfsalerts", fixture_bytes("translink_alerts.pb")),
    ]
    service, fake, _ = build_service(
        routes=routes, secrets={"TRANSLINK_API_KEY": "tl-test-secret"}
    )
    vehicles = service.realtime(agency="translink", kind="vehicles")
    assert vehicles["total"] == 1
    assert vehicles["vehicles"][0]["vehicle_id"] == "V-2201"
    assert vehicles["feed"]["endpoint"] == "https://gtfsapi.translink.ca/v3/gtfsposition"
    request = fake.requests[0]
    assert request["params"]["apikey"] == "tl-test-secret"

    alerts = service.realtime(agency="translink", kind="alerts")
    assert alerts["total"] == 1
    assert alerts["alerts"][0]["entity_id"] == "tl-al-1"
    all_alerts = service.realtime(agency="translink", kind="alerts", active_only=False)
    assert all_alerts["total"] == 2
    by_route = service.realtime(
        agency="translink", kind="alerts", route="010", active_only=False
    )
    assert [a["entity_id"] for a in by_route["alerts"]] == ["tl-al-2"]


# ── unified alerts: GO and TransLink sources ───────────────────────────────────


def test_alerts_go_and_translink_sources(build_service):
    routes = [
        ("GET", GO + "Alerts", fixture_json("go_alerts.json")),
        ("GET", TLK + "gtfsalerts", fixture_bytes("translink_alerts.pb")),
    ]
    service, fake, _ = build_service(
        routes=routes,
        secrets={"GO_API_KEY": "go-key", "TRANSLINK_API_KEY": "tl-key"},
    )
    go = service.alerts(source="go")
    assert go["source"] == "go"
    assert go["total"] == 1
    assert go["alerts"][0]["header_text"] == "Lakeshore West delays"
    assert go["feed"]["endpoint"] == "https://api.openmetrolinx.com/OpenDataAPI/api/V1/Gtfs/Feed/Alerts"
    all_go = service.alerts(source="go", active_only=False)
    assert all_go["total"] == 2
    by_route = service.alerts(source="go", route="KI", active_only=False)
    assert [a["entity_id"] for a in by_route["alerts"]] == ["GO-AL-2"]
    by_query = service.alerts(source="go", query="lakeshore")
    assert [a["entity_id"] for a in by_query["alerts"]] == ["GO-AL-1"]
    tl = service.alerts(source="translink", stop="50001")
    assert tl["total"] == 1
    assert tl["alerts"][0]["entity_id"] == "tl-al-1"
    assert fake.count("GET", GO + "Alerts") == 4
    asserts = "go-key" not in str(go) and "tl-key" not in str(tl)
    assert asserts


# ── key requirements and validation ────────────────────────────────────────────


def test_realtime_requires_agency_keys(build_service):
    service, _fake, _ = build_service(routes=[])
    service_error = submodule("service").TransitServiceError
    for agency, env_name in (
        ("go", "GO_API_KEY"),
        ("stm", "STM_API_KEY"),
        ("translink", "TRANSLINK_API_KEY"),
    ):
        with pytest.raises(service_error) as info:
            service.realtime(agency=agency, kind="vehicles")
        assert info.value.reason == "missing_api_key"
        assert env_name in str(info.value)
    with pytest.raises(service_error) as info:
        service.alerts(source="go")
    assert info.value.reason == "missing_api_key"


def test_realtime_validation(build_service):
    service, _fake, _ = build_service(routes=[])
    with pytest.raises(ValueError):
        service.realtime(agency="ttc")
    with pytest.raises(ValueError):
        service.realtime(agency="go", kind="boats")
    with pytest.raises(ValueError):
        service.realtime(agency="go", limit=0)
    with pytest.raises(ValueError):
        service.alerts(source="stm")
    with pytest.raises(ValueError):
        service.realtime(agency="go", kind="vehicles", query="x")
