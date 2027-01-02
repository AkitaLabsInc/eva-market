"""Offline tests for the geodesic helpers, airport table, HTTP transport and cache."""

from __future__ import annotations

import math

import pytest

from hermes_sdk import HttpError
from hermes_sdk.testing import FakeServices

from .conftest import (
    FakeHttp,
    fixture_json,
    json_response,
    text_response,
)


# ── geo.py ─────────────────────────────────────────────────────────────────────


def test_haversine_and_bearing_known_values(plugin_module):
    geo = _geo()
    distance = geo.haversine_km(0.0, 0.0, 0.0, 1.0)
    assert 111.19 <= distance <= 111.20
    assert round(geo.initial_bearing_deg(0.0, 0.0, 0.0, 1.0), 1) == 90.0
    assert round(geo.initial_bearing_deg(0.0, 0.0, 1.0, 0.0), 1) == 0.0
    assert round(geo.initial_bearing_deg(0.0, 0.0, 0.0, -1.0), 1) == 270.0
    assert geo.initial_bearing_deg(10.0, 20.0, 10.0, 20.0) is None


def test_radius_to_nm_rounds_up_and_clamps(plugin_module):
    geo = _geo()
    assert geo.radius_to_nm(50.0) == 27
    assert geo.radius_to_nm(15.0) == 9
    assert geo.radius_to_nm(0.1) == 1
    assert geo.radius_to_nm(1.852) == 1
    assert geo.radius_to_nm(1.853) == 2
    assert geo.radius_to_nm(463.0) == 250
    assert geo.radius_to_nm(9999.0) == 250


def test_bbox_around_normal_circle(plugin_module):
    geo = _geo()
    boxes = geo.bbox_around(51.3, -0.5, 50.0)
    assert len(boxes) == 1
    lamin, lomin, lamax, lomax = boxes[0]
    assert lamin < 51.3 < lamax
    assert lomin < -0.5 < lomax
    assert lamin == pytest.approx(50.85034, abs=1e-4)
    assert lamax == pytest.approx(51.74966, abs=1e-4)
    assert lomin == pytest.approx(-1.21918, abs=1e-4)
    assert lomax == pytest.approx(0.21918, abs=1e-4)


def test_bbox_around_antimeridian_splits_into_two_boxes(plugin_module):
    geo = _geo()
    boxes = geo.bbox_around(0.0, 179.9, 50.0)
    assert len(boxes) == 2
    assert boxes[0][3] == 180.0
    assert boxes[1][1] == -180.0
    assert all(lamin <= 0.0 <= lamax for lamin, _, lamax, _ in boxes)


def test_bbox_around_pole_uses_full_longitude(plugin_module):
    geo = _geo()
    boxes = geo.bbox_around(89.9, 10.0, 500.0)
    assert len(boxes) == 1
    lamin, lomin, lamax, lomax = boxes[0]
    assert lomin == -180.0
    assert lomax == 180.0
    assert lamax == 90.0
    assert lamin == pytest.approx(85.4034, abs=1e-3)


def test_box_center_radius_nm(plugin_module):
    geo = _geo()
    center_lat, center_lon, radius_nm = geo.box_center_radius_nm(51.2, -0.7, 51.5, 0.0)
    assert (center_lat, center_lon, radius_nm) == (51.35, -0.35, 16)


# ── airports.py ────────────────────────────────────────────────────────────────


def test_airport_table_resolves_iata_and_icao(plugin_module):
    airports = _submodule("airports")
    assert airports.airport_count() == 3264
    by_icao = airports.lookup_airport("egll")
    assert by_icao["icao"] == "EGLL"
    assert by_icao["iata"] == "LHR"
    assert by_icao["name"] == "London Heathrow Airport"
    assert by_icao["city"] == "London"
    assert by_icao["country"] == "GB"
    assert by_icao["lat"] == pytest.approx(51.47075)
    assert by_icao["lon"] == pytest.approx(-0.45991)
    assert by_icao["elevation_ft"] == 83
    assert by_icao["matched_code"] == "EGLL"
    assert by_icao["code_kind"] == "icao"

    by_iata = airports.lookup_airport(" lhr ")
    assert by_iata["icao"] == "EGLL"
    assert by_iata["matched_code"] == "LHR"
    assert by_iata["code_kind"] == "iata"

    assert airports.lookup_airport("YYZ")["icao"] == "CYYZ"
    assert airports.lookup_airport("ZZZ") is None
    assert airports.lookup_airport("") is None


# ── transport.py ───────────────────────────────────────────────────────────────


def _transport(fake, **kwargs):
    services = FakeServices(http=fake).to_services()
    transport_mod = _submodule("transport")
    return transport_mod.HttpTransport(services, **kwargs)


def test_http_transport_gets_json_with_headers(plugin_module):
    fake = FakeHttp(
        [
            (
                "GET",
                "example.test/data",
                json_response({"ok": 1}, headers={"X-Test": "yes"}),
            )
        ]
    )
    transport = _transport(fake, timeout=12.0)
    payload, headers = transport.get_json("test", "https://example.test/data")
    assert payload == {"ok": 1}
    assert headers["X-Test"] == "yes"
    record = fake.requests[0]
    assert record["method"] == "GET"
    assert record["timeout"] == 12.0
    assert record["headers"]["User-Agent"].startswith("EvaFlightradar/")
    assert record["headers"]["Accept"] == "application/json"


def test_http_429_is_rate_limit_and_honours_retry_after(plugin_module):
    transport_mod = _submodule("transport")
    fake = FakeHttp(
        [
            (
                "GET",
                "example.test/data",
                json_response(
                    {"error": "quota exceeded"}, status=429, headers={"Retry-After": "12"}
                ),
            )
        ]
    )
    sleeps = []
    transport = _transport(fake, sleep=sleeps.append, wall_clock=lambda: 1000.0)
    with pytest.raises(transport_mod.FetchError) as excinfo:
        transport.get_json("adsb.lol", "https://example.test/data")
    exc = excinfo.value
    assert exc.kind == "rate_limit"
    assert exc.status == 429
    assert exc.retry_after == 12.0
    assert "retry after 12s" in str(exc)
    assert "https://" not in str(exc)
    assert len(fake.requests) == 1
    assert sleeps == []


def test_http_429_reads_x_rate_limit_retry_after_seconds(plugin_module):
    transport_mod = _submodule("transport")
    fake = FakeHttp(
        [
            (
                "GET",
                "example.test/data",
                json_response(
                    {"error": "slow down"},
                    status=429,
                    headers={"X-Rate-Limit-Retry-After-Seconds": "33"},
                ),
            )
        ]
    )
    transport = _transport(fake, wall_clock=lambda: 1000.0)
    with pytest.raises(transport_mod.FetchError) as excinfo:
        transport.get_json("opensky", "https://example.test/data")
    assert excinfo.value.kind == "rate_limit"
    assert excinfo.value.retry_after == 33.0
    assert "retry after 33s" in str(excinfo.value)


def test_http_503_retries_once_then_succeeds(plugin_module):
    calls = {"n": 0}

    def flaky(record):
        calls["n"] += 1
        if calls["n"] == 1:
            return json_response({"error": "upstream down"}, status=503)
        return json_response({"ok": True})

    fake = FakeHttp([("GET", "example.test/data", flaky)])
    sleeps = []
    transport = _transport(fake, sleep=sleeps.append, wall_clock=lambda: 1000.0)
    payload, _ = transport.get_json("test", "https://example.test/data")
    assert payload == {"ok": True}
    assert calls["n"] == 2
    assert sleeps == [0.5]


def test_http_503_gives_up_after_max_attempts(plugin_module):
    transport_mod = _submodule("transport")
    fake = FakeHttp(
        [("GET", "example.test/data", json_response({"error": "down"}, status=503))]
    )
    sleeps = []
    transport = _transport(fake, sleep=sleeps.append)
    with pytest.raises(transport_mod.FetchError) as excinfo:
        transport.get_json("test", "https://example.test/data")
    assert excinfo.value.kind == "http"
    assert excinfo.value.status == 503
    assert len(fake.requests) == 2
    assert sleeps == [0.5]


def test_http_401_is_auth_error_and_detail_can_be_suppressed(plugin_module):
    transport_mod = _submodule("transport")
    fake = FakeHttp(
        [
            (
                "POST",
                "auth.test/token",
                json_response({"error": "invalid_client"}, status=401),
            )
        ]
    )
    transport = _transport(fake)
    with pytest.raises(transport_mod.FetchError) as excinfo:
        transport.request(
            "opensky-auth",
            "POST",
            "https://auth.test/token",
            content=b"grant_type=client_credentials",
            include_detail=False,
        )
    exc = excinfo.value
    assert exc.kind == "auth"
    assert exc.status == 401
    assert "invalid_client" not in str(exc)
    assert len(fake.requests) == 1


def test_http_invalid_json_raises_parse_error(plugin_module):
    transport_mod = _submodule("transport")
    fake = FakeHttp([("GET", "example.test/data", text_response("not json"))])
    transport = _transport(fake)
    with pytest.raises(transport_mod.FetchError) as excinfo:
        transport.get_json("test", "https://example.test/data")
    assert excinfo.value.kind == "parse"


def test_http_network_and_refused_errors_map_to_kinds(plugin_module):
    transport_mod = _submodule("transport")
    fake = FakeHttp(
        [("GET", "example.test/down", HttpError("The request failed (ConnectError)", "failed"))]
    )
    sleeps = []
    transport = _transport(fake, sleep=sleeps.append)
    with pytest.raises(transport_mod.FetchError) as excinfo:
        transport.get_json("test", "https://example.test/down")
    assert excinfo.value.kind == "network"
    assert len(fake.requests) == 2
    assert sleeps == [0.5]

    refused_fake = FakeHttp(
        [("GET", "example.test/blocked", HttpError("blocked by policy", "refused"))]
    )
    refused = _transport(refused_fake, sleep=sleeps.append)
    with pytest.raises(transport_mod.FetchError) as excinfo2:
        refused.get_json("test", "https://example.test/blocked")
    assert excinfo2.value.kind == "refused"
    assert len(refused_fake.requests) == 1


def test_http_error_detail_is_redacted(plugin_module):
    transport_mod = _submodule("transport")
    fake = FakeHttp(
        [
            (
                "GET",
                "example.test/data",
                json_response({"message": "bad secret-token here"}, status=400),
            )
        ]
    )
    transport = _transport(
        fake, redact=lambda text: text.replace("secret-token", "[REDACTED]")
    )
    with pytest.raises(transport_mod.FetchError) as excinfo:
        transport.get_json("test", "https://example.test/data")
    message = str(excinfo.value)
    assert "[REDACTED]" in message
    assert "secret-token" not in message


def test_http_min_interval_throttles_same_host(plugin_module):
    fake = FakeHttp(
        [("GET", "example.test/data", json_response({"ok": True})),]
    )
    now = [0.0]
    sleeps = []

    def sleep(seconds):
        sleeps.append(seconds)
        now[0] += seconds

    transport = _transport(
        fake, sleep=sleep, monotonic=lambda: now[0], wall_clock=lambda: 1000.0
    )
    transport.get_json("adsb.lol", "https://example.test/data", min_interval=1.0)
    transport.get_json("adsb.lol", "https://example.test/data", min_interval=1.0)
    assert sleeps == [pytest.approx(1.0)]
    assert len(fake.requests) == 2


def test_parse_retry_after_accepts_seconds_dates_and_garbage(plugin_module):
    transport_mod = _submodule("transport")
    assert transport_mod.parse_retry_after("15") == 15.0
    assert transport_mod.parse_retry_after("") is None
    assert transport_mod.parse_retry_after("not-a-date") is None
    when = "Thu, 01 Jan 2026 00:00:10 GMT"
    assert transport_mod.parse_retry_after(when, now=1767225600.0) == pytest.approx(10.0)


# ── cache.py ───────────────────────────────────────────────────────────────────


def test_sqlite_cache_ttl_and_freshness(plugin_module, tmp_path):
    cache_mod = _submodule("cache")
    now = [1000.0]
    cache = cache_mod.SqliteCache(tmp_path / "cache", clock=lambda: now[0])
    assert cache.get("k", 15) is None
    cache.set("k", {"v": 1}, 15)
    value, fresh = cache.get("k", 15)
    assert value == {"v": 1}
    assert fresh is True
    now[0] = 1014.0
    assert cache.get("k", 15)[1] is True
    now[0] = 1016.0
    assert cache.get("k", 15)[1] is False
    cache.clear()
    assert cache.get("k", 15) is None


def test_sqlite_cache_ignores_entries_from_the_future(plugin_module, tmp_path):
    cache_mod = _submodule("cache")
    now = [5000.0]
    cache = cache_mod.SqliteCache(tmp_path / "cache", clock=lambda: now[0])
    cache.set("k", "v", 60)
    now[0] = 100.0  # clock moved backwards
    assert cache.get("k", 60) is None


# ── helpers ────────────────────────────────────────────────────────────────────


def _geo():
    return _submodule("geo")


def _submodule(name):
    from .conftest import submodule

    return submodule(name)
