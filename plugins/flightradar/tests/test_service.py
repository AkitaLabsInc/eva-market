"""Offline service tests for the flightradar plugin (fixtures follow documented API shapes)."""

from __future__ import annotations

import json
from urllib.parse import parse_qs

import pytest

from .conftest import (
    CLOCK,
    CLOCK_ISO,
    FakeHttp,
    adsb_point_route,
    fixture_json,
    json_response,
    opensky_route,
    route,
    token_route,
)


def _submodule(name):
    from .conftest import submodule

    return submodule(name)


# ── validation ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "kwargs",
    [
        {"lat": 91.0, "lon": 0.0},
        {"lat": -91.0, "lon": 0.0},
        {"lat": 0.0, "lon": 181.0},
        {"lat": 0.0, "lon": -181.0},
        {"lat": 0.0, "lon": 0.0, "radius_km": 0},
        {"lat": 0.0, "lon": 0.0, "radius_km": 463.1},
        {"lat": 0.0, "lon": 0.0, "limit": 0},
        {"lat": 0.0, "lon": 0.0, "limit": 201},
        {"lat": 0.0, "lon": 0.0, "source": "flightradar24"},
    ],
)
def test_near_rejects_invalid_arguments(build_service, kwargs):
    ctx = build_service()
    with pytest.raises(ValueError):
        ctx.service.near(**kwargs)
    assert ctx.http.requests == []


def test_box_rejects_inverted_and_out_of_range_bounds(build_service):
    ctx = build_service()
    with pytest.raises(ValueError, match="lamin must be less than lamax"):
        ctx.service.box(52.0, -1.0, 51.0, 1.0)
    with pytest.raises(ValueError, match="lomin must be less than lomax"):
        ctx.service.box(51.0, 1.0, 52.0, -1.0)
    with pytest.raises(ValueError):
        ctx.service.box(-91.0, -1.0, 0.0, 1.0)
    with pytest.raises(ValueError):
        ctx.service.box(0.0, -181.0, 1.0, 1.0)


@pytest.mark.parametrize(
    "kwargs",
    [
        {},
        {"icao_hex": "406947", "callsign": "BAW15"},
        {"icao_hex": "12345"},
        {"icao_hex": "zzzzzz"},
        {"callsign": "BAD CALL!"},
        {"callsign": "TOOLONGCALLSIGN"},
        {"registration": "G_STBG"},
        {"registration": ""},
    ],
)
def test_lookup_validates_identifier(build_service, kwargs):
    ctx = build_service()
    with pytest.raises(ValueError):
        ctx.service.lookup(**kwargs)
    assert ctx.http.requests == []


def test_military_validates_filters_and_limit(build_service):
    ctx = build_service()
    with pytest.raises(ValueError, match="Provide both lat and lon"):
        ctx.service.military(lat=51.3)
    with pytest.raises(ValueError, match="Provide both lat and lon"):
        ctx.service.military(lon=-0.5)
    with pytest.raises(ValueError, match="radius_km requires both lat and lon"):
        ctx.service.military(radius_km=50)
    with pytest.raises(ValueError):
        ctx.service.military(limit=0)
    with pytest.raises(ValueError):
        ctx.service.military(lat=51.3, lon=-0.5, radius_km=464)


@pytest.mark.parametrize("code", ["", "LHR!", "TOOLONG", "12"])
def test_airport_rejects_malformed_code(build_service, code):
    ctx = build_service()
    with pytest.raises(ValueError, match="airport must be"):
        ctx.service.airport(code)
    assert ctx.http.requests == []


# ── flights_near: adsb.lol primary ─────────────────────────────────────────────


def test_near_uses_adsb_point_normalizes_and_sorts_by_distance(build_service):
    ctx = build_service([adsb_point_route()])
    result = ctx.service.near(51.3, -0.5, 50.0, 25, "auto")

    assert len(ctx.http.requests) == 1
    request = ctx.http.requests[0]
    assert request["method"] == "GET"
    assert request["path"] == "/v2/point/51.30000/-0.50000/27"
    assert "x-api-key" not in request["headers"]

    assert result["source"] == "adsb.lol"
    assert result["count"] == 5
    assert result["matched"] == 5
    assert result["total_reported"] == 8
    assert result["truncated"] is False
    assert result["limit"] == 25
    assert result["cached"] is False
    assert result["source_time"] == "2027-01-01T22:31:19Z"
    assert result["fetched_at"] == CLOCK_ISO
    assert result["rate_limit_remaining"] is None
    assert result["notes"] == []
    assert "not FlightRadar24" in result["disclosure"]
    assert "Not for operational" in result["disclosure"]
    assert result["query"] == {
        "lat": 51.3,
        "lon": -0.5,
        "radius_km": 50.0,
        "radius_nm": 27,
        "limit": 25,
        "source_requested": "auto",
    }

    assert [row["hex"] for row in result["aircraft"]] == [
        "406a95",
        "40097d",
        "425930",
        "407001",
        "ae1234",
    ]
    by_hex = {row["hex"]: row for row in result["aircraft"]}

    easy = by_hex["406a95"]
    assert easy["callsign"] == "EZY87TH"
    assert easy["registration"] == "G-EZWU"
    assert easy["aircraft_type"] == "A320"
    assert easy["category"] == "A3"
    assert easy["lat"] == pytest.approx(51.15033)
    assert easy["lon"] == pytest.approx(-0.535955, abs=1e-5)
    assert easy["alt_baro_ft"] == 19000
    assert easy["alt_geom_ft"] == 18050
    assert easy["on_ground"] is False
    assert easy["ground_speed_kt"] == 341.7
    assert easy["track_deg"] == 22.4
    assert easy["vertical_rate_fpm"] == -640
    assert easy["squawk"] == "1234"
    assert easy["emergency"] is None
    assert easy["military"] is False
    assert easy["spi"] is False
    assert easy["origin_country"] is None
    assert easy["seen_pos_seconds"] == 0.03
    assert easy["seen_seconds"] == 0.1
    assert easy["position_source"] == "adsb_icao"
    assert easy["source"] == "adsb.lol"
    assert easy["distance_km"] == pytest.approx(16.83)
    assert easy["bearing_deg"] == pytest.approx(188.6)

    ground = by_hex["40097d"]
    assert ground["alt_baro_ft"] is None
    assert ground["alt_geom_ft"] == 150
    assert ground["on_ground"] is True
    assert ground["ground_speed_kt"] == 1.6
    assert ground["track_deg"] == 140.6
    assert ground["vertical_rate_fpm"] is None
    assert ground["emergency"] is None

    no_callsign = by_hex["425930"]
    assert no_callsign["callsign"] is None
    assert no_callsign["registration"] == "GND"
    assert no_callsign["aircraft_type"] == "GND"
    assert no_callsign["on_ground"] is True

    assert by_hex["ae1234"]["military"] is True
    assert by_hex["ae1234"]["alt_baro_ft"] == 32000
    assert "abcdef" not in by_hex  # no position: excluded from a radius query
    assert "406947" not in by_hex  # outside 50 km


def test_near_limit_truncates_after_distance_sort(build_service):
    ctx = build_service([adsb_point_route()])
    result = ctx.service.near(51.3, -0.5, 50.0, 2, "auto")
    assert result["count"] == 2
    assert result["matched"] == 5
    assert result["truncated"] is True
    assert result["limit"] == 2
    assert [row["hex"] for row in result["aircraft"]] == ["406a95", "40097d"]


def test_near_small_radius_filters_with_haversine(build_service):
    ctx = build_service([adsb_point_route()])
    result = ctx.service.near(51.47075, -0.45991, 15.0, 25, "adsb.lol")
    assert ctx.http.requests[0]["path"] == "/v2/point/51.47075/-0.45991/9"
    assert result["count"] == 2
    assert result["matched"] == 2
    assert [row["hex"] for row in result["aircraft"]] == ["407001", "40097d"]
    assert result["aircraft"][0]["distance_km"] == pytest.approx(1.72)
    assert result["aircraft"][1]["distance_km"] == pytest.approx(1.96)


def test_near_sends_adsb_api_key_only_when_configured(plugin_module, build_service):
    with_key = build_service(
        [adsb_point_route()], secrets={"EVA_ADSB_LOL_API_KEY": "adslol-key-1"}
    )
    result = with_key.service.near(51.3, -0.5, 50.0, 25, "adsb.lol")
    assert with_key.http.requests[0]["headers"]["x-api-key"] == "adslol-key-1"
    assert "adslol-key-1" not in json.dumps(result)

    without_key = build_service([adsb_point_route()])
    without_key.service.near(51.3, -0.5, 50.0, 25, "adsb.lol")
    assert "x-api-key" not in without_key.http.requests[0]["headers"]


# ── flights_near: fallback & failure ───────────────────────────────────────────


def test_near_auto_falls_back_to_opensky_and_normalizes(build_service):
    ctx = build_service(
        [
            route("api.adsb.lol/v2/point", {"error": "bad"}, status=400),
            opensky_route(headers={"X-Rate-Limit-Remaining": "397"}),
        ]
    )
    result = ctx.service.near(51.3, -0.5, 50.0, 25, "auto")

    assert len(ctx.http.requests) == 2
    assert ctx.http.requests[0]["path"].startswith("/v2/point/")
    assert ctx.http.requests[1]["path"] == "/api/states/all"
    params = parse_qs(ctx.http.requests[1]["query"])
    assert float(params["lamin"][0]) == pytest.approx(50.85034, abs=1e-4)
    assert float(params["lomin"][0]) == pytest.approx(-1.21918, abs=1e-4)
    assert float(params["lamax"][0]) == pytest.approx(51.74966, abs=1e-4)
    assert float(params["lomax"][0]) == pytest.approx(0.21918, abs=1e-4)
    assert "Authorization" not in ctx.http.requests[1]["headers"]

    assert result["source"] == "opensky"
    assert result["count"] == 3
    assert result["matched"] == 3
    assert result["total_reported"] == 4
    assert result["rate_limit_remaining"] == 397
    assert result["source_time"] == "2027-01-01T22:31:13Z"
    assert "fell back to OpenSky" in result["notes"][0]
    assert "HTTP 400" in result["notes"][0]

    assert [row["hex"] for row in result["aircraft"]] == [
        "406947",
        "40097d",
        "a1b2c3",
    ]
    by_hex = {row["hex"]: row for row in result["aircraft"]}

    bmi = by_hex["406947"]
    assert bmi["callsign"] == "BAW15"
    assert bmi["registration"] is None
    assert bmi["aircraft_type"] is None
    assert bmi["category"] is None
    assert bmi["origin_country"] == "United Kingdom"
    assert bmi["lat"] == 51.3
    assert bmi["lon"] == -0.55
    assert bmi["alt_baro_ft"] == 19849.1
    assert bmi["alt_geom_ft"] == 20177.2
    assert bmi["on_ground"] is False
    assert bmi["ground_speed_kt"] == 432.3
    assert bmi["track_deg"] == 94.6
    assert bmi["vertical_rate_fpm"] == -984
    assert bmi["squawk"] == "2255"
    assert bmi["emergency"] is None
    assert bmi["military"] is False
    assert bmi["spi"] is False
    assert bmi["seen_pos_seconds"] == 1.0
    assert bmi["seen_seconds"] == 3.0
    assert bmi["position_source"] == "adsb"
    assert bmi["source"] == "opensky"
    assert bmi["distance_km"] == pytest.approx(3.48)

    grounded = by_hex["40097d"]
    assert grounded["alt_baro_ft"] is None
    assert grounded["alt_geom_ft"] is None
    assert grounded["on_ground"] is True
    assert grounded["ground_speed_kt"] == 1.6
    assert grounded["track_deg"] == 0
    assert grounded["vertical_rate_fpm"] == 0
    assert grounded["seen_pos_seconds"] == 13.0
    assert grounded["seen_seconds"] == 3.0
    assert grounded["squawk"] == "4321"

    other = by_hex["a1b2c3"]
    assert other["callsign"] == "TEST1"
    assert other["origin_country"] == "Canada"
    assert other["alt_baro_ft"] == 3280.8
    assert other["alt_geom_ft"] == 3444.9
    assert other["ground_speed_kt"] == 194.4
    assert other["track_deg"] == 180
    assert other["vertical_rate_fpm"] == 394
    assert other["position_source"] == "adsb"


def test_near_forced_adsb_does_not_fall_back(build_service):
    ctx = build_service([route("api.adsb.lol/v2/point", {"error": "bad"}, status=500)])
    service_mod = _submodule("service")
    with pytest.raises(service_mod.FlightError) as excinfo:
        ctx.service.near(51.3, -0.5, 50.0, 25, "adsb.lol")
    exc = excinfo.value
    assert exc.reason == "upstream_unavailable"
    assert "adsb.lol" in str(exc)
    assert "HTTP 500" in str(exc)
    assert len(ctx.http.requests) == 1


def test_near_forced_opensky_skips_adsb(build_service):
    ctx = build_service([opensky_route()])
    result = ctx.service.near(51.3, -0.5, 50.0, 25, "opensky")
    assert [req["path"] for req in ctx.http.requests] == ["/api/states/all"]
    assert result["source"] == "opensky"
    assert result["count"] == 3


def test_near_both_sources_fail_reports_combined_error(build_service):
    ctx = build_service(
        [
            route(
                "api.adsb.lol/v2/point",
                {"error": "quota"},
                status=429,
                headers={"Retry-After": "30"},
            ),
            route("opensky-network.org/api/states/all", {"error": "denied"}, status=403),
        ]
    )
    service_mod = _submodule("service")
    with pytest.raises(service_mod.FlightError) as excinfo:
        ctx.service.near(51.3, -0.5, 50.0, 25, "auto")
    exc = excinfo.value
    assert exc.reason == "rate_limited"
    assert exc.retry_after == 30.0
    message = str(exc)
    assert "adsb.lol: rate limited" in message
    assert "OpenSky: authentication failed (HTTP 403)" in message
    assert "https://" not in message
    assert len(ctx.http.requests) == 2
    assert ctx.sleeps == []


def test_near_opensky_empty_states_is_zero_result(build_service):
    ctx = build_service(
        [
            route("api.adsb.lol/v2/point", {"error": "bad"}, status=400),
            opensky_route(fixture_json("opensky_empty.json")),
        ]
    )
    result = ctx.service.near(51.3, -0.5, 50.0, 25, "auto")
    assert result["source"] == "opensky"
    assert result["count"] == 0
    assert result["matched"] == 0
    assert result["aircraft"] == []
    assert result["total_reported"] == 0
    assert result["truncated"] is False


# ── flights_box ────────────────────────────────────────────────────────────────


def test_box_uses_opensky_primary_and_filters_to_bbox(build_service):
    ctx = build_service([opensky_route(headers={"X-Rate-Limit-Remaining": "399"})])
    result = ctx.service.box(51.2, -0.7, 51.5, 0.0, 50, "auto")

    assert len(ctx.http.requests) == 1
    request = ctx.http.requests[0]
    assert request["path"] == "/api/states/all"
    params = parse_qs(request["query"])
    assert float(params["lamin"][0]) == pytest.approx(51.2)
    assert float(params["lomin"][0]) == pytest.approx(-0.7)
    assert float(params["lamax"][0]) == pytest.approx(51.5)
    assert float(params["lomax"][0]) == pytest.approx(0.0)

    assert result["source"] == "opensky"
    assert result["count"] == 3
    assert result["matched"] == 3
    assert result["total_reported"] == 4
    assert result["rate_limit_remaining"] == 399
    assert result["source_time"] == "2027-01-01T22:31:13Z"
    assert result["query"]["center"] == {"lat": 51.35, "lon": -0.35}
    assert result["query"]["source_requested"] == "auto"
    assert [row["hex"] for row in result["aircraft"]] == [
        "a1b2c3",
        "406947",
        "40097d",
    ]
    distances = [row["distance_km"] for row in result["aircraft"]]
    assert distances == sorted(distances)
    assert result["aircraft"][0]["distance_km"] == pytest.approx(11.81)
    assert "abcdef" not in {row["hex"] for row in result["aircraft"]}


def test_box_auto_falls_back_to_adsb_when_opensky_fails(build_service):
    ctx = build_service(
        [
            route(
                "opensky-network.org/api/states/all",
                {"error": "quota"},
                status=429,
                headers={"Retry-After": "60"},
            ),
            adsb_point_route(),
        ]
    )
    result = ctx.service.box(51.2, -0.7, 51.5, 0.0, 50, "auto")

    assert ctx.http.requests[0]["path"] == "/api/states/all"
    assert ctx.http.requests[1]["path"] == "/v2/point/51.35000/-0.35000/16"
    assert result["source"] == "adsb.lol"
    assert result["count"] == 3
    assert result["matched"] == 3
    assert result["total_reported"] == 8
    assert result["source_time"] == "2027-01-01T22:31:19Z"
    assert "fell back to adsb.lol" in result["notes"][0]
    assert "rate limited" in result["notes"][0]
    assert [row["hex"] for row in result["aircraft"]] == [
        "ae1234",
        "407001",
        "40097d",
    ]
    distances = [row["distance_km"] for row in result["aircraft"]]
    assert distances == sorted(distances)
    for row in result["aircraft"]:
        assert 51.2 <= row["lat"] <= 51.5
        assert -0.7 <= row["lon"] <= 0.0


def test_box_forced_adsb_too_large_is_invalid_argument(build_service):
    ctx = build_service()
    with pytest.raises(ValueError, match="too large for adsb.lol"):
        ctx.service.box(30.0, -100.0, 55.0, 10.0, 50, "adsb.lol")
    assert ctx.http.requests == []


def test_box_auto_too_large_reports_opensky_failure(build_service):
    ctx = build_service(
        [
            route(
                "opensky-network.org/api/states/all",
                {"error": "quota"},
                status=429,
                headers={"Retry-After": "60"},
            )
        ]
    )
    service_mod = _submodule("service")
    with pytest.raises(service_mod.FlightError) as excinfo:
        ctx.service.box(30.0, -100.0, 55.0, 10.0, 50, "auto")
    exc = excinfo.value
    assert exc.reason == "rate_limited"
    assert exc.retry_after == 60.0
    assert "too large for the adsb.lol fallback" in str(exc)
    assert len(ctx.http.requests) == 1


def test_box_both_sources_fail_reports_combined_error(build_service):
    ctx = build_service(
        [
            route("opensky-network.org/api/states/all", {"error": "bad"}, status=400),
            route("api.adsb.lol/v2/point", {"error": "bad"}, status=400),
        ]
    )
    service_mod = _submodule("service")
    with pytest.raises(service_mod.FlightError) as excinfo:
        ctx.service.box(51.2, -0.7, 51.5, 0.0, 50, "auto")
    message = str(excinfo.value)
    assert excinfo.value.reason == "upstream_unavailable"
    assert "OpenSky: HTTP 400" in message
    assert "adsb.lol: HTTP 400" in message
    assert len(ctx.http.requests) == 2


# ── flight_lookup ──────────────────────────────────────────────────────────────


def test_lookup_hex_normalizes_and_requests_v2_hex(build_service):
    ctx = build_service([route("api.adsb.lol/v2/hex", fixture_json("adsb_hex.json"))])
    result = ctx.service.lookup(icao_hex="0X406947")
    assert ctx.http.requests[0]["path"] == "/v2/hex/406947"
    assert result["found"] is True
    assert result["source"] == "adsb.lol"
    assert result["count"] == 1
    assert result["matched"] == 1
    assert result["total_reported"] == 1
    assert result["truncated"] is False
    assert "limit" not in result
    assert result["source_time"] == "2027-01-01T22:31:43Z"
    assert result["query"] == {
        "kind": "hex",
        "value": "406947",
        "source_requested": "adsb.lol",
    }
    aircraft = result["aircraft"][0]
    assert aircraft["hex"] == "406947"
    assert aircraft["callsign"] == "BAW15"
    assert aircraft["registration"] == "G-STBG"
    assert aircraft["distance_km"] is None
    assert aircraft["bearing_deg"] is None


def test_lookup_callsign_and_registration_normalize_case(build_service):
    ctx = build_service(
        [
            route("api.adsb.lol/v2/callsign", fixture_json("adsb_callsign.json")),
            route("api.adsb.lol/v2/reg", fixture_json("adsb_reg.json")),
        ]
    )
    callsign = ctx.service.lookup(callsign=" baw15 ")
    assert ctx.http.requests[0]["path"] == "/v2/callsign/BAW15"
    assert callsign["query"]["kind"] == "callsign"
    assert callsign["aircraft"][0]["callsign"] == "BAW15"

    registration = ctx.service.lookup(registration="g-stbg")
    assert ctx.http.requests[1]["path"] == "/v2/reg/G-STBG"
    assert registration["query"]["kind"] == "registration"
    assert registration["aircraft"][0]["registration"] == "G-STBG"


def test_lookup_empty_result_is_not_an_error(build_service):
    ctx = build_service([route("api.adsb.lol/v2/hex", fixture_json("adsb_empty.json"))])
    result = ctx.service.lookup(icao_hex="abcdef")
    assert result["found"] is False
    assert result["count"] == 0
    assert result["matched"] == 0
    assert result["total_reported"] == 0
    assert result["aircraft"] == []
    assert result["source_time"] == "2027-01-01T22:31:46Z"


def test_lookup_rate_limit_maps_to_reason(build_service):
    ctx = build_service(
        [
            route(
                "api.adsb.lol/v2/hex",
                {"error": "quota"},
                status=429,
                headers={"Retry-After": "5"},
            )
        ]
    )
    service_mod = _submodule("service")
    with pytest.raises(service_mod.FlightError) as excinfo:
        ctx.service.lookup(icao_hex="406947")
    assert excinfo.value.reason == "rate_limited"
    assert excinfo.value.retry_after == 5.0
    assert "retry after 5s" in str(excinfo.value)


# ── flights_military ───────────────────────────────────────────────────────────


def test_military_worldwide_sorted_and_flagged(build_service):
    ctx = build_service([route("api.adsb.lol/v2/mil", fixture_json("adsb_mil.json"))])
    result = ctx.service.military()
    assert ctx.http.requests[0]["path"] == "/v2/mil"
    assert result["source"] == "adsb.lol"
    assert result["count"] == 3
    assert result["matched"] == 3
    assert result["total_reported"] == 3
    assert [row["hex"] for row in result["aircraft"]] == [
        "ae1234",
        "ae5678",
        "ae9abc",
    ]
    assert all(row["military"] is True for row in result["aircraft"])
    assert "dbFlags" in result["notes"][0]
    assert result["query"] == {
        "lat": None,
        "lon": None,
        "radius_km": None,
        "limit": 50,
        "source_requested": "adsb.lol",
    }


def test_military_filters_by_center_with_default_and_explicit_radius(build_service):
    ctx = build_service(
        [
            route("api.adsb.lol/v2/mil", fixture_json("adsb_mil.json")),
            route("api.adsb.lol/v2/mil", fixture_json("adsb_mil.json")),
        ]
    )
    default_radius = ctx.service.military(lat=51.3, lon=-0.2)
    assert default_radius["query"]["radius_km"] == 100.0
    assert default_radius["count"] == 1
    assert default_radius["aircraft"][0]["hex"] == "ae1234"
    assert default_radius["aircraft"][0]["distance_km"] == pytest.approx(0.0)

    explicit = ctx.service.military(lat=51.3, lon=-0.2, radius_km=50, limit=5)
    assert explicit["query"]["radius_km"] == 50
    assert explicit["query"]["limit"] == 5
    assert [row["hex"] for row in explicit["aircraft"]] == ["ae1234"]


def test_military_upstream_failure_has_no_fallback(build_service):
    ctx = build_service(
        [
            route(
                "api.adsb.lol/v2/mil",
                {"error": "quota"},
                status=429,
                headers={"Retry-After": "4"},
            )
        ]
    )
    service_mod = _submodule("service")
    with pytest.raises(service_mod.FlightError) as excinfo:
        ctx.service.military()
    assert excinfo.value.reason == "rate_limited"
    assert excinfo.value.retry_after == 4.0


# ── flight_airport ─────────────────────────────────────────────────────────────


def test_airport_icao_resolves_and_returns_nearby_traffic(build_service):
    ctx = build_service([adsb_point_route()])
    result = ctx.service.airport("EGLL")
    assert ctx.http.requests[0]["path"] == "/v2/point/51.47075/-0.45991/9"
    assert result["source"] == "adsb.lol"
    assert result["count"] == 2
    assert result["matched"] == 2
    assert [row["hex"] for row in result["aircraft"]] == ["407001", "40097d"]
    info = result["airport"]
    assert info["icao"] == "EGLL"
    assert info["iata"] == "LHR"
    assert info["name"] == "London Heathrow Airport"
    assert info["city"] == "London"
    assert info["country"] == "GB"
    assert info["elevation_ft"] == 83
    assert info["matched_code"] == "EGLL"
    assert info["code_kind"] == "icao"
    assert result["query"]["airport"] == "EGLL"
    assert result["query"]["radius_km"] == 15.0
    assert result["query"]["radius_nm"] == 9


def test_airport_accepts_lowercase_iata(build_service):
    ctx = build_service([adsb_point_route()])
    result = ctx.service.airport("lhr")
    assert ctx.http.requests[0]["path"] == "/v2/point/51.47075/-0.45991/9"
    assert result["airport"]["icao"] == "EGLL"
    assert result["airport"]["matched_code"] == "LHR"
    assert result["airport"]["code_kind"] == "iata"
    assert [row["hex"] for row in result["aircraft"]] == ["407001", "40097d"]


def test_airport_unknown_code_raises_not_found(build_service):
    ctx = build_service()
    service_mod = _submodule("service")
    with pytest.raises(service_mod.FlightError) as excinfo:
        ctx.service.airport("ZZZ")
    exc = excinfo.value
    assert exc.reason == "not_found"
    assert "No airport matches 'ZZZ'" in str(exc)
    assert "flights_near" in str(exc)
    assert ctx.http.requests == []


def test_airport_uses_opensky_fallback_when_adsb_fails(build_service):
    ctx = build_service(
        [
            route("api.adsb.lol/v2/point", {"error": "bad"}, status=429),
            opensky_route(),
        ]
    )
    result = ctx.service.airport("EGLL", 15.0, 25, "auto")
    assert result["source"] == "opensky"
    assert result["count"] == 1
    assert result["matched"] == 1
    assert [row["hex"] for row in result["aircraft"]] == ["40097d"]
    assert result["airport"]["icao"] == "EGLL"
    assert "fell back to OpenSky" in result["notes"][0]


# ── caching ────────────────────────────────────────────────────────────────────


def test_cache_serves_fresh_repeat_query_and_expires(build_service):
    now = [CLOCK]
    ctx = build_service(
        [adsb_point_route()],
        settings={"cache_ttl_seconds": 15},
        clock=lambda: now[0],
    )
    first = ctx.service.near(51.3, -0.5, 50.0, 25, "auto")
    second = ctx.service.near(51.3, -0.5, 50.0, 25, "auto")
    assert first["cached"] is False
    assert second["cached"] is True
    assert second["fetched_at"] == first["fetched_at"] == CLOCK_ISO
    assert second["aircraft"] == first["aircraft"]
    assert len(ctx.http.requests) == 1

    now[0] = CLOCK + 20.0
    third = ctx.service.near(51.3, -0.5, 50.0, 25, "auto")
    assert third["cached"] is False
    assert third["fetched_at"] == "2027-01-01T22:30:20Z"
    assert len(ctx.http.requests) == 2


def test_cache_disabled_when_ttl_zero(build_service):
    ctx = build_service([adsb_point_route()])
    first = ctx.service.near(51.3, -0.5, 50.0, 25, "auto")
    second = ctx.service.near(51.3, -0.5, 50.0, 25, "auto")
    assert first["cached"] is False
    assert second["cached"] is False
    assert len(ctx.http.requests) == 2


# ── OpenSky OAuth client credentials ───────────────────────────────────────────

SECRETS = {
    "EVA_OPENSKY_CLIENT_ID": "client-id-1",
    "EVA_OPENSKY_CLIENT_SECRET": "client-secret-1",
}


def test_opensky_oauth_token_is_requested_used_and_cached(build_service):
    ctx = build_service([token_route(), opensky_route()], secrets=SECRETS)
    ctx.service.near(51.3, -0.5, 50.0, 25, "opensky")
    ctx.service.near(51.3, -0.5, 50.0, 25, "opensky")

    token_requests = ctx.http.calls("auth.opensky-network.org")
    states_requests = ctx.http.calls("/api/states/all")
    assert len(token_requests) == 1
    assert len(states_requests) == 2
    token_request = token_requests[0]
    assert token_request["method"] == "POST"
    assert token_request["headers"]["Content-Type"] == "application/x-www-form-urlencoded"
    form = parse_qs(token_request["content"].decode("utf-8"))
    assert form == {
        "grant_type": ["client_credentials"],
        "client_id": ["client-id-1"],
        "client_secret": ["client-secret-1"],
    }
    assert "Authorization" not in token_request["headers"]
    assert states_requests[0]["headers"]["Authorization"] == "Bearer test-token-123"
    assert states_requests[1]["headers"]["Authorization"] == "Bearer test-token-123"


def test_opensky_401_refreshes_token_and_retries_once(build_service):
    counts = {"token": 0, "states": 0}

    def tokens(record):
        counts["token"] += 1
        return json_response(
            {"access_token": f"test-token-{counts['token']}", "expires_in": 1800}
        )

    def states(record):
        counts["states"] += 1
        if counts["states"] == 1:
            return json_response({"error": "invalid_token"}, status=401)
        return json_response(fixture_json("opensky_box.json"))

    ctx = build_service(
        [
            ("POST", "auth.opensky-network.org", tokens),
            ("GET", "opensky-network.org/api/states/all", states),
        ],
        secrets=SECRETS,
    )
    result = ctx.service.near(51.3, -0.5, 50.0, 25, "opensky")

    assert counts == {"token": 2, "states": 2}
    states_requests = ctx.http.calls("/api/states/all")
    assert states_requests[0]["headers"]["Authorization"] == "Bearer test-token-1"
    assert states_requests[1]["headers"]["Authorization"] == "Bearer test-token-2"
    assert result["count"] == 3
    assert result["source"] == "opensky"


def test_opensky_token_failure_falls_back_to_anonymous_with_note(build_service):
    ctx = build_service(
        [
            route(
                "auth.opensky-network.org",
                {"error": "invalid_client", "hint": "client-secret-1"},
                method="POST",
                status=401,
            ),
            opensky_route(),
        ],
        secrets=SECRETS,
    )
    result = ctx.service.near(51.3, -0.5, 50.0, 25, "opensky")
    assert result["count"] == 3
    assert "OpenSky OAuth token request failed" in result["notes"][0]
    assert "anonymous" in result["notes"][0]
    states_request = ctx.http.calls("/api/states/all")[0]
    assert "Authorization" not in states_request["headers"]
    dumped = json.dumps(result)
    assert "client-secret-1" not in dumped
    assert "invalid_client" not in dumped


def test_opensky_half_configured_credentials_use_anonymous(build_service):
    ctx = build_service(
        [opensky_route()], secrets={"EVA_OPENSKY_CLIENT_ID": "client-id-1"}
    )
    result = ctx.service.near(51.3, -0.5, 50.0, 25, "opensky")
    assert result["count"] == 3
    assert "half configured" in result["notes"][0]
    assert len(ctx.http.requests) == 1
    assert "Authorization" not in ctx.http.requests[0]["headers"]


def test_opensky_without_credentials_makes_no_token_request(build_service):
    ctx = build_service([opensky_route()])
    result = ctx.service.near(51.3, -0.5, 50.0, 25, "opensky")
    assert result["notes"] == []
    assert [req["path"] for req in ctx.http.requests] == ["/api/states/all"]
    assert "Authorization" not in ctx.http.requests[0]["headers"]


def test_opensky_token_cache_expires_and_requests_a_new_token(build_service):
    now = [CLOCK]
    ctx = build_service(
        [token_route(), opensky_route()], secrets=SECRETS, clock=lambda: now[0]
    )
    ctx.service.near(51.3, -0.5, 50.0, 25, "opensky")
    ctx.service.near(51.3, -0.5, 50.0, 25, "opensky")
    assert len(ctx.http.calls("auth.opensky-network.org")) == 1
    now[0] = CLOCK + 1801.0
    ctx.service.near(51.3, -0.5, 50.0, 25, "opensky")
    assert len(ctx.http.calls("auth.opensky-network.org")) == 2
