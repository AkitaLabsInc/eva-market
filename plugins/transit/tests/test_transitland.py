"""Transitland tests: normalisers, nearby stops, departures and feed alerts."""

from __future__ import annotations

import pytest

from .conftest import (
    CLOCK,
    NOMINATIM,
    TL,
    FakeClock,
    fixture_json,
    submodule,
)

TL_KEY = "tl-test-key"


def tl_routes(extra: list | None = None) -> list[tuple[str, str, object]]:
    return list(extra or [])


# ── module units ───────────────────────────────────────────────────────────────


def test_normalize_feed_and_license():
    transitland = submodule("transitland")
    raw = fixture_json("transitland_feeds.json")["feeds"][0]
    feed = transitland.normalize_feed(raw)
    assert feed["onestop_id"] == "f-dp3-ttc~rt"
    assert feed["spec"] == "GTFS_RT"
    assert feed["urls"]["realtime_vehicle_positions"] == "https://bustime.ttc.ca/gtfsrt/vehicles"
    assert feed["license"]["redistribution_allowed"] == "yes"
    assert feed["active_feed_version"]["sha1"].startswith("a1b2c3")
    assert feed["authorization"] is None


def test_normalize_stop_route_stops_and_alerts():
    transitland = submodule("transitland")
    raw = fixture_json("transitland_stops.json")["stops"]
    first = transitland.normalize_stop(raw[0], now=CLOCK)
    assert first["stop_id"] == "14768"
    assert first["onestop_id"] == "s-dp3-14768"
    assert (first["latitude"], first["longitude"]) == (43.6485, -79.382)
    assert first["place"]["country_code"] == "CA"
    assert first["feed_onestop_id"] == "f-dp3-ttc"
    assert [r["short_name"] for r in first["routes"]] == ["504", "504A"]
    assert first["routes"][0]["agency_name"] == "Toronto Transit Commission"
    second = transitland.normalize_stop(raw[1], now=CLOCK)
    assert second["alerts"][0]["entity_id"] == "TTC-AL-9"
    assert second["alerts"][0]["active"] is True
    assert second["alerts"][0]["severity_level"] == "WARNING"


def test_normalize_departure_fields_and_alert_dedupe():
    transitland = submodule("transitland")
    stop = fixture_json("transitland_departures.json")["stops"][0]
    first = transitland.normalize_departure(stop["departures"][0], now=CLOCK)
    assert first["trip_id"] == "t-9001"
    assert first["route_id"] == "504"
    assert first["route_short_name"] == "504"
    assert first["trip_headsign"].startswith("East - 504 King")
    assert first["scheduled_utc"] == "2027-01-01T23:20:00Z"
    assert first["estimated_utc"] == "2027-01-01T23:22:00Z"
    assert first["estimated_delay_seconds"] == 120
    assert first["alert_count"] == 0
    third = transitland.normalize_departure(stop["departures"][2], now=CLOCK)
    assert third["schedule_relationship"] == "CANCELED"
    assert third["alert_count"] == 1
    assert third["alerts"][0]["header_text"] == "504 King detour via Richmond"


# ── service.nearby ─────────────────────────────────────────────────────────────


def test_nearby_with_place_geocodes_and_sorts(build_service):
    routes = [
        ("GET", NOMINATIM, fixture_json("nominatim_search.json")),
        ("GET", TL + "/stops", fixture_json("transitland_stops.json")),
    ]
    service, fake, _ = build_service(routes=routes, secrets={"TRANSITLAND_API_KEY": TL_KEY})
    result = service.nearby(place="Toronto, Ontario", radius_m=800, limit=5)
    assert result["resolved_place"]["display_name"] == "Toronto, Ontario, Canada"
    assert result["resolved_place"]["cached"] is False
    assert result["latitude"] == pytest.approx(43.653226)
    assert result["longitude"] == pytest.approx(-79.3831843)
    assert "OpenStreetMap" in result["geocode_attribution"]
    assert result["total"] == 3
    assert [s["stop_id"] for s in result["stops"]] == ["14768", "14769", "14770"]
    # nearest first; the stop without geometry sorts last with no distance
    assert result["stops"][0]["distance_m"] < result["stops"][1]["distance_m"]
    assert result["stops"][2]["distance_m"] is None
    assert result["stops"][0]["routes"][0]["route_id"] == "504"
    assert result["stops"][1]["alerts"][0]["header_text"] == "504 King detour via Richmond"
    request = next(r for r in fake.requests if TL in r["url"])
    assert request["headers"].get("apikey") == TL_KEY
    assert request["params"]["lat"] == "43.653226"
    assert request["params"]["radius"] == "800"
    assert request["params"]["include_routes"] == "true"
    assert "include_alerts" not in request["params"]
    # the key is sent as a header, never in the URL
    assert TL_KEY not in request["url"]

    # a second identical call reuses the cached geocode
    service.nearby(place="Toronto, Ontario")
    assert fake.count("GET", NOMINATIM) == 1
    assert fake.count("GET", TL + "/stops") == 2


def test_nearby_with_coordinates_skips_geocoder(build_service):
    routes = [("GET", TL + "/stops", fixture_json("transitland_stops.json"))]
    service, fake, _ = build_service(routes=routes, secrets={"TRANSITLAND_API_KEY": TL_KEY})
    result = service.nearby(lat=43.65, lon=-79.38, routes=False, alerts=True)
    assert result["resolved_place"] is None
    assert result["geocode_attribution"] is None
    assert result["stops"][0]["distance_m"] == pytest.approx(155.8, abs=3)
    request = next(r for r in fake.requests if TL in r["url"])
    assert "include_routes" not in request["params"]
    assert request["params"]["include_alerts"] == "true"
    assert fake.count("GET", NOMINATIM) == 0


def test_nearby_validation_and_errors(build_service):
    routes = [
        ("GET", NOMINATIM, []),
        ("GET", TL + "/stops", fixture_json("transitland_stops.json")),
    ]
    service, _fake, _ = build_service(routes=routes, secrets={"TRANSITLAND_API_KEY": TL_KEY})
    with pytest.raises(ValueError):
        service.nearby(place="Toronto", lat=43.6, lon=-79.3)
    with pytest.raises(ValueError):
        service.nearby()
    with pytest.raises(ValueError):
        service.nearby(lat=43.6, lon=-79.3, radius_m=50)
    with pytest.raises(ValueError):
        service.nearby(lat=43.6, lon=-79.3, radius_m=20000)
    with pytest.raises(ValueError):
        service.nearby(lat=43.6, lon=-79.3, limit=51)
    with pytest.raises(ValueError):
        service.nearby(lat=95, lon=-79.3)
    service_error = submodule("service").TransitServiceError
    with pytest.raises(service_error) as info:
        service.nearby(place="Atlantis")
    assert info.value.reason == "place_not_found"


def test_nearby_requires_transitland_key(build_service):
    service, _fake, _ = build_service(routes=[])
    service_error = submodule("service").TransitServiceError
    with pytest.raises(service_error) as info:
        service.nearby(lat=43.65, lon=-79.38)
    assert info.value.reason == "missing_api_key"
    assert "TRANSITLAND_API_KEY" in str(info.value)


# ── service.departures ─────────────────────────────────────────────────────────


def test_departures_sorted_and_filtered(build_service):
    routes = [
        (
            "GET",
            TL + "/stops/s-dp3-14768/departures",
            fixture_json("transitland_departures.json"),
        )
    ]
    service, fake, _ = build_service(routes=routes, secrets={"TRANSITLAND_API_KEY": TL_KEY})
    result = service.departures(stop="s-dp3-14768", limit=10, next_seconds=1800)
    assert result["stop"]["onestop_id"] == "s-dp3-14768"
    assert result["stop"]["name"] == "King St West at Bay St"
    assert result["total"] == 3 and result["count"] == 3
    assert [d["trip_id"] for d in result["departures"]] == ["t-9001", "t-9002", "t-9003"]
    assert result["departures"][0]["estimated_utc"] == "2027-01-01T23:22:00Z"
    assert result["departures"][1]["estimated_utc"] is None
    assert result["departures"][1]["stop_headsign"].startswith("West - 38 Bathurst")
    request = next(r for r in fake.requests if "departures" in r["url"])
    assert request["params"]["next"] == "1800"
    assert request["params"]["limit"] == "10"
    assert request["params"]["include_alerts"] == "true"
    assert request["headers"].get("apikey") == TL_KEY

    by_route = service.departures(stop="s-dp3-14768", route="38")
    assert [d["trip_id"] for d in by_route["departures"]] == ["t-9002"]
    by_short = service.departures(stop="s-dp3-14768", route="504")
    assert [d["trip_id"] for d in by_short["departures"]] == ["t-9001", "t-9003"]
    no_alerts = service.departures(stop="s-dp3-14768", alerts=False)
    request = [r for r in fake.requests if "departures" in r["url"]][-1]
    assert "include_alerts" not in request["params"]
    assert no_alerts["departures"][2]["alert_count"] == 1


def test_departures_validation_and_not_found(build_service):
    from hermes_sdk import HttpResponse

    routes = [
        ("GET", TL + "/stops/s-missing/departures", {"stops": []}),
        (
            "GET",
            TL + "/stops/s-err/departures",
            HttpResponse(401, {"Content-Type": "application/json"}, b'{"error":"Unauthorized"}'),
        ),
    ]
    service, _fake, _ = build_service(routes=routes, secrets={"TRANSITLAND_API_KEY": TL_KEY})
    with pytest.raises(ValueError):
        service.departures(stop="   ")
    with pytest.raises(ValueError):
        service.departures(stop="s-dp3-14768", limit=51)
    with pytest.raises(ValueError):
        service.departures(stop="s-dp3-14768", next_seconds=30)
    with pytest.raises(ValueError):
        service.departures(stop="s-dp3-14768", relative_date="SOON")
    transport = submodule("transport")
    with pytest.raises(transport.FetchError) as info:
        service.departures(stop="s-missing")
    assert info.value.kind == "not_found"
    with pytest.raises(transport.FetchError) as info:
        service.departures(stop="s-err")
    assert info.value.kind == "refused" and info.value.status == 401


# ── service.alerts: Transitland source ─────────────────────────────────────────


def test_alerts_from_transitland_feed_snapshot(build_service):
    routes = [
        (
            "GET",
            TL + "/feeds/f-dp3-ttc~rt/download_latest_rt/alerts.json",
            fixture_json("transitland_rt_alerts.json"),
        )
    ]
    service, fake, _ = build_service(routes=routes, secrets={"TRANSITLAND_API_KEY": TL_KEY})
    result = service.alerts(source="transitland", feed="f-dp3-ttc~rt")
    assert result["source"] == "transitland"
    assert result["feed"]["onestop_id"] == "f-dp3-ttc~rt"
    assert result["feed"]["endpoint"].endswith("/feeds/f-dp3-ttc~rt/download_latest_rt/alerts.json")
    assert TL_KEY not in result["feed"]["endpoint"]
    assert result["total"] == 1 and result["count"] == 1
    alert = result["alerts"][0]
    assert alert["entity_id"] == "AL-1"
    assert alert["header_text"] == "504 King detour via Queen"
    assert alert["description_text"] == "Buses detour via Queen Street until 06:00."
    assert alert["cause"] == "CONSTRUCTION"
    assert alert["effect"] == "DETOUR"
    assert alert["severity_level"] == "WARNING"
    assert alert["url"] == "https://example.org/detour/504"
    assert alert["active"] is True
    assert alert["informed_entities"][0]["route_id"] == "504"
    assert alert["informed_entities"][1]["stop_id"] == "14768"

    everything = service.alerts(
        source="transitland", feed="f-dp3-ttc~rt", active_only=False
    )
    assert everything["total"] == 2
    expired = [a for a in everything["alerts"] if a["entity_id"] == "AL-2"][0]
    assert expired["active"] is False

    by_route = service.alerts(
        source="transitland", feed="f-dp3-ttc~rt", route="38", active_only=False
    )
    assert [a["entity_id"] for a in by_route["alerts"]] == ["AL-2"]
    by_stop = service.alerts(source="transitland", feed="f-dp3-ttc~rt", stop="14768")
    assert [a["entity_id"] for a in by_stop["alerts"]] == ["AL-1"]
    by_query = service.alerts(source="transitland", feed="f-dp3-ttc~rt", query="detour")
    assert [a["entity_id"] for a in by_query["alerts"]] == ["AL-1"]
    request = next(r for r in fake.requests if "download_latest_rt" in r["url"])
    assert request["headers"].get("apikey") == TL_KEY
    assert TL_KEY not in request["url"]


def test_alerts_transitland_requires_feed_and_key(build_service):
    service, _fake, _ = build_service(routes=[])
    service_error = submodule("service").TransitServiceError
    with pytest.raises(ValueError):
        service.alerts(source="transitland")
    with pytest.raises(service_error) as info:
        service.alerts(source="transitland", feed="f-dp3-ttc~rt")
    assert info.value.reason == "missing_api_key"
