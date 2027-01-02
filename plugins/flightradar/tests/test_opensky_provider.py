"""Offline tests for the OpenSky lookup provider, provider settings and Basic auth."""

from __future__ import annotations

import base64
import json
from urllib.parse import parse_qs, urlparse

import pytest

from .conftest import (
    CLOCK_ISO,
    fixture_json,
    opensky_route,
    route,
    token_route,
)


def _service_module():
    from .conftest import submodule

    return submodule("service")


def test_opensky_hex_lookup_uses_icao24_and_normalizes(build_service):
    ctx = build_service([opensky_route(headers={"X-Rate-Limit-Remaining": "399"})])
    result = ctx.service.lookup(icao_hex="406947", provider="opensky")

    request = ctx.http.requests[0]
    query = parse_qs(urlparse(request["url"]).query)
    assert request["path"] == "/api/states/all"
    assert query == {"icao24": ["406947"]}
    assert "lamin" not in query
    assert result["source"] == "opensky"
    assert result["found"] is True
    assert result["count"] == 1
    assert result["matched"] == 1
    assert result["total_reported"] == 4
    assert result["truncated"] is False
    assert result["query"] == {
        "kind": "hex",
        "value": "406947",
        "source_requested": "opensky",
    }
    assert result["source_time"] == "2027-01-01T22:31:13Z"
    assert result["rate_limit_remaining"] == 399
    aircraft = result["aircraft"][0]
    assert aircraft == {
        "hex": "406947",
        "callsign": "BAW15",
        "registration": None,
        "aircraft_type": None,
        "category": None,
        "lat": 51.3,
        "lon": -0.55,
        "alt_baro_ft": 19849.1,
        "alt_geom_ft": 20177.2,
        "on_ground": False,
        "ground_speed_kt": 432.3,
        "track_deg": 94.6,
        "vertical_rate_fpm": -984,
        "squawk": "2255",
        "emergency": None,
        "military": False,
        "spi": False,
        "origin_country": "United Kingdom",
        "seen_pos_seconds": 1.0,
        "seen_seconds": 3.0,
        "position_source": "adsb",
        "source": "opensky",
        "distance_km": None,
        "bearing_deg": None,
    }


def test_opensky_callsign_lookup_scans_all_states_and_filters(build_service):
    ctx = build_service([opensky_route()])
    result = ctx.service.lookup(callsign=" baw15 ", provider="opensky")

    request = ctx.http.requests[0]
    assert request["path"] == "/api/states/all"
    assert urlparse(request["url"]).query == ""
    assert result["source"] == "opensky"
    assert result["found"] is True
    assert result["count"] == 1
    assert [row["hex"] for row in result["aircraft"]] == ["406947"]
    assert result["total_reported"] == 4
    assert any("searched all current state vectors" in note for note in result["notes"])
    assert result["query"]["source_requested"] == "opensky"


def test_opensky_callsign_lookup_no_match_is_normal_result(build_service):
    ctx = build_service([opensky_route()])
    result = ctx.service.lookup(callsign="NOPE99", provider="opensky")
    assert result["found"] is False
    assert result["count"] == 0
    assert result["aircraft"] == []


def test_opensky_registration_lookup_is_rejected_without_http(build_service):
    ctx = build_service([opensky_route()])
    with pytest.raises(_service_module().FlightError) as excinfo:
        ctx.service.lookup(registration="G-STBG", provider="opensky")
    assert excinfo.value.reason == "unsupported_lookup"
    assert "registration" in str(excinfo.value)
    assert ctx.http.requests == []


def test_opensky_bbox_query_fields_and_mapping(build_service):
    ctx = build_service([opensky_route(headers={"X-Rate-Limit-Remaining": "391"})])
    result = ctx.service.box(51.2, -0.7, 51.5, 0.0, limit=5, source="opensky")
    request = ctx.http.requests[0]
    query = parse_qs(urlparse(request["url"]).query)
    assert request["path"] == "/api/states/all"
    assert query == {
        "lamin": ["51.200000"],
        "lomin": ["-0.700000"],
        "lamax": ["51.500000"],
        "lomax": ["0.000000"],
    }
    assert result["source"] == "opensky"
    assert result["count"] == 3
    assert result["rate_limit_remaining"] == 391
    assert [row["hex"] for row in result["aircraft"]] == [
        "a1b2c3",
        "406947",
        "40097d",
    ]
    assert all(row["source"] == "opensky" for row in result["aircraft"])
    assert "Community ADS-B" in result["disclosure"]


def test_opensky_lookup_429_maps_to_rate_limit_without_retry(build_service):
    ctx = build_service(
        [
            route(
                "opensky-network.org/api/states/all",
                {"error": "quota exceeded"},
                status=429,
                headers={"X-Rate-Limit-Retry-After-Seconds": "12"},
            )
        ]
    )
    with pytest.raises(_service_module().FlightError) as excinfo:
        ctx.service.lookup(icao_hex="406947", provider="opensky")
    assert excinfo.value.reason == "rate_limited"
    assert excinfo.value.retry_after == 12.0
    assert "retry after 12s" in str(excinfo.value)
    assert len(ctx.http.requests) == 1


def test_flight_provider_setting_selects_default_lookup_provider(build_service):
    ctx = build_service([opensky_route()], settings={"flight_provider": "opensky"})
    result = ctx.service.lookup(icao_hex="406947")
    assert result["source"] == "opensky"
    assert result["query"]["source_requested"] == "opensky"
    assert "icao24=406947" in ctx.http.requests[0]["url"]

    # An explicit provider argument overrides the configured default.
    ctx2 = build_service(
        [route("api.adsb.lol/v2/hex", fixture_json("adsb_hex.json"))],
        settings={"flight_provider": "opensky"},
    )
    adsb = ctx2.service.lookup(icao_hex="406947", provider="adsb")
    assert adsb["source"] == "adsb.lol"


def test_invalid_flight_provider_setting_falls_back_to_adsb(build_service):
    ctx = build_service(
        [route("api.adsb.lol/v2/hex", fixture_json("adsb_hex.json"))],
        settings={"flight_provider": "flightradar24"},
    )
    result = ctx.service.lookup(icao_hex="406947")
    assert result["source"] == "adsb.lol"
    assert result["query"]["source_requested"] == "adsb.lol"


def test_lookup_provider_validation(build_service):
    ctx = build_service()
    with pytest.raises(ValueError, match="provider must be one of"):
        ctx.service.lookup(icao_hex="406947", provider="flightradar24")
    assert ctx.http.requests == []


def test_auto_lookup_falls_back_to_opensky_on_adsb_failure(build_service):
    ctx = build_service(
        [
            route(
                "api.adsb.lol/v2/hex",
                {"error": "quota"},
                status=429,
                headers={"Retry-After": "5"},
            ),
            opensky_route(),
        ]
    )
    result = ctx.service.lookup(icao_hex="406947", provider="auto")
    assert result["source"] == "opensky"
    assert result["found"] is True
    assert result["query"]["source_requested"] == "auto"
    assert result["notes"][0] == (
        "adsb.lol unavailable (rate limited (HTTP 429; retry after 5s)); fell back to OpenSky."
    )
    assert [req["url"] for req in ctx.http.requests][0].startswith(
        "https://api.adsb.lol/v2/hex/406947"
    )
    assert len(ctx.http.requests) == 2


def test_auto_lookup_reports_both_failures(build_service):
    ctx = build_service(
        [
            route("api.adsb.lol/v2/hex", {"error": "bad"}, status=503),
            route(
                "opensky-network.org/api/states/all",
                {"error": "quota"},
                status=429,
                headers={"Retry-After": "9"},
            ),
        ]
    )
    with pytest.raises(_service_module().FlightError) as excinfo:
        ctx.service.lookup(icao_hex="406947", provider="auto")
    assert excinfo.value.reason == "rate_limited"
    assert excinfo.value.retry_after == 9.0
    assert "adsb.lol" in str(excinfo.value)
    assert "OpenSky" in str(excinfo.value)
    # adsb.lol 503 is retried once by the transport before the OpenSky fallback.
    assert len(ctx.http.calls("api.adsb.lol")) == 2


def test_auto_registration_lookup_does_not_call_opensky(build_service):
    ctx = build_service(
        [
            route(
                "api.adsb.lol/v2/reg",
                {"error": "quota"},
                status=429,
                headers={"Retry-After": "4"},
            )
        ]
    )
    with pytest.raises(_service_module().FlightError) as excinfo:
        ctx.service.lookup(registration="G-STBG", provider="auto")
    assert excinfo.value.reason == "rate_limited"
    assert "do not include aircraft registration" in str(excinfo.value)
    assert ctx.http.calls("opensky-network.org") == []


def test_opensky_basic_auth_settings_send_authorization_header(build_service):
    ctx = build_service(
        [opensky_route()],
        settings={"opensky_username": "alice", "opensky_password": "s3cret-pass"},
    )
    result = ctx.service.lookup(icao_hex="406947", provider="opensky")
    expected = "Basic " + base64.b64encode(b"alice:s3cret-pass").decode("ascii")
    assert ctx.http.requests[0]["headers"]["Authorization"] == expected
    assert "s3cret-pass" not in json.dumps(result)
    assert result["notes"] == []


def test_opensky_half_configured_basic_auth_uses_anonymous(build_service):
    ctx = build_service(
        [opensky_route()],
        settings={"opensky_username": "alice"},
    )
    result = ctx.service.lookup(icao_hex="406947", provider="opensky")
    assert "Authorization" not in ctx.http.requests[0]["headers"]
    assert any("half configured" in note for note in result["notes"])
    assert "opensky_username" in result["notes"][0]


def test_opensky_oauth_token_takes_precedence_over_basic_auth(build_service):
    ctx = build_service(
        [token_route(), opensky_route()],
        secrets={
            "EVA_OPENSKY_CLIENT_ID": "client-id",
            "EVA_OPENSKY_CLIENT_SECRET": "client-secret",
        },
        settings={"opensky_username": "alice", "opensky_password": "s3cret-pass"},
    )
    result = ctx.service.lookup(icao_hex="406947", provider="opensky")
    states_request = ctx.http.calls("opensky-network.org/api/states/all")[0]
    assert states_request["headers"]["Authorization"] == "Bearer test-token-123"
    assert result["source"] == "opensky"
    assert "s3cret-pass" not in json.dumps(result)


def test_opensky_basic_auth_password_not_in_upstream_error(build_service):
    ctx = build_service(
        [
            route(
                "opensky-network.org/api/states/all",
                {"error": "denied for s3cret-pass"},
                status=403,
            )
        ],
        settings={"opensky_username": "alice", "opensky_password": "s3cret-pass"},
    )
    with pytest.raises(_service_module().FlightError) as excinfo:
        ctx.service.lookup(icao_hex="406947", provider="opensky")
    assert "s3cret-pass" not in str(excinfo.value)
    assert "authentication failed" in str(excinfo.value)


def test_tool_flight_lookup_provider_opensky(make_host):
    host, fake = make_host([opensky_route()])
    with host:
        result = host.call_tool(
            "flight_lookup", {"hex": "406947", "provider": "opensky"}
        )
    assert isinstance(result, dict)
    assert result["source"] == "opensky"
    assert result["found"] is True
    assert result["aircraft"][0]["callsign"] == "BAW15"
    assert "icao24=406947" in fake.requests[0]["url"]


def test_tool_flight_lookup_provider_setting(make_host):
    host, fake = make_host([opensky_route()], settings={"flight_provider": "opensky"})
    with host:
        result = host.call_tool("flight_lookup", {"hex": "406947"})
    assert result["source"] == "opensky"
    assert "icao24=406947" in fake.requests[0]["url"]


def test_cli_lookup_provider_flag(make_host):
    host, fake = make_host([opensky_route()])
    with host:
        result = host.run_command(
            "flightradar lookup", ["406947", "--provider", "opensky"]
        )
    assert result.status == 0, result.text
    assert "Lookup hex 406947" in result.text
    assert "source opensky" in result.text
    assert "BAW15" in result.text
    assert "icao24=406947" in fake.requests[0]["url"]


def test_plugin_yaml_declares_new_settings(plugin_module):
    from .conftest import ROOT

    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for key in ("flight_provider", "opensky_username", "opensky_password"):
        assert f"  {key}:" in text
    assert "choices: [adsb, opensky, auto]" in text
