"""Offline tests for the declared tools, TestHost wiring and the CLI."""

from __future__ import annotations

import json

import pytest

from hermes_sdk import ToolError
from hermes_sdk.commands import CliCommand
from hermes_sdk.tools import ArgumentError

from .conftest import (
    adsb_point_route,
    fixture_json,
    opensky_route,
    route,
)

TOOL_NAMES = {
    "flights_near",
    "flights_box",
    "flight_lookup",
    "flights_military",
    "flight_airport",
}


def test_plugin_declares_five_flights_tools_and_cli(plugin_module):
    tools = {item.name: item for item in plugin_module.plugin.tools}
    assert set(tools) == TOOL_NAMES
    assert all(item.toolset == "flights" for item in tools.values())
    for item in tools.values():
        description = item.description or ""
        assert "FlightRadar24" in description
        assert "operational" in description.lower()

    cli_names = {
        ext.name
        for ext in plugin_module.plugin.extensions
        if isinstance(ext, CliCommand)
    }
    assert {
        "flightradar",
        "flightradar near",
        "flightradar box",
        "flightradar lookup",
        "flightradar military",
        "flightradar airport",
    } <= cli_names


def test_tool_flights_near_end_to_end(make_host):
    host, fake = make_host([adsb_point_route()])
    with host:
        result = host.call_tool(
            "flights_near",
            {"lat": 51.3, "lon": -0.5, "radius_km": 50, "limit": 2},
        )
    assert isinstance(result, dict)
    assert result["source"] == "adsb.lol"
    assert result["count"] == 2
    assert result["matched"] == 5
    assert result["truncated"] is True
    assert [row["hex"] for row in result["aircraft"]] == ["406a95", "40097d"]
    assert len(fake.requests) == 1


def test_tool_flights_box_end_to_end(make_host):
    host, fake = make_host([opensky_route()])
    with host:
        result = host.call_tool(
            "flights_box",
            {"lamin": 51.2, "lomin": -0.7, "lamax": 51.5, "lomax": 0.0},
        )
    assert isinstance(result, dict)
    assert result["source"] == "opensky"
    assert result["count"] == 3
    assert [row["hex"] for row in result["aircraft"]] == [
        "a1b2c3",
        "406947",
        "40097d",
    ]
    assert len(fake.requests) == 1


def test_tool_flight_lookup_end_to_end(make_host):
    host, fake = make_host(
        [route("api.adsb.lol/v2/hex", fixture_json("adsb_hex.json"))]
    )
    with host:
        result = host.call_tool("flight_lookup", {"hex": "406947"})
    assert isinstance(result, dict)
    assert result["found"] is True
    assert result["count"] == 1
    assert result["aircraft"][0]["callsign"] == "BAW15"
    assert fake.requests[0]["path"] == "/v2/hex/406947"


def test_tool_flight_lookup_empty_is_normal_result(make_host):
    host, _ = make_host(
        [route("api.adsb.lol/v2/hex", fixture_json("adsb_empty.json"))]
    )
    with host:
        result = host.call_tool("flight_lookup", {"hex": "abcdef"})
    assert isinstance(result, dict)
    assert result["found"] is False
    assert result["count"] == 0
    assert result["aircraft"] == []


def test_tool_flight_lookup_validation_returns_toolerror(make_host):
    host, fake = make_host()
    with host:
        result = host.call_tool("flight_lookup", {})
        bad = host.call_tool("flight_lookup", {"hex": "12345"})
        both = host.call_tool(
            "flight_lookup", {"hex": "406947", "callsign": "BAW15"}
        )
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "invalid_arguments"
    assert "exactly one" in result.message
    assert isinstance(bad, ToolError)
    assert "6 hexadecimal" in bad.message
    assert isinstance(both, ToolError)
    assert fake.requests == []


def test_tool_flights_military_end_to_end(make_host):
    host, _ = make_host(
        [route("api.adsb.lol/v2/mil", fixture_json("adsb_mil.json"))]
    )
    with host:
        result = host.call_tool("flights_military", {})
    assert isinstance(result, dict)
    assert result["count"] == 3
    assert all(row["military"] for row in result["aircraft"])


def test_tool_flight_airport_end_to_end_and_unknown(make_host):
    host, fake = make_host([adsb_point_route()])
    with host:
        result = host.call_tool("flight_airport", {"airport": "LHR"})
        missing = host.call_tool("flight_airport", {"airport": "ZZZ"})
    assert isinstance(result, dict)
    assert result["airport"]["icao"] == "EGLL"
    assert result["airport"]["code_kind"] == "iata"
    assert result["count"] == 2
    assert isinstance(missing, ToolError)
    assert missing.details["reason"] == "not_found"
    assert "No airport matches 'ZZZ'" in missing.message
    assert len(fake.requests) == 1


def test_tool_schema_rejects_extra_keys_and_bad_types(make_host):
    host, _ = make_host()
    with host:
        with pytest.raises(ArgumentError):
            host.call_tool(
                "flights_near", {"lat": 51.3, "lon": -0.5, "bogus": True}
            )
        with pytest.raises(ArgumentError):
            host.call_tool("flights_near", {"lat": "north", "lon": 0})
        with pytest.raises(ArgumentError):
            host.call_tool(
                "flights_near", {"lat": 51.3, "lon": -0.5, "source": "flightradar24"}
            )
        with pytest.raises(ArgumentError):
            host.call_tool("flight_airport", {"airport": ""})


def test_tool_upstream_error_maps_to_toolerror_details(make_host):
    host, _ = make_host(
        [
            route(
                "api.adsb.lol/v2/point",
                {"error": "quota"},
                status=429,
                headers={"Retry-After": "7"},
            ),
            route(
                "opensky-network.org/api/states/all",
                {"error": "quota"},
                status=429,
                headers={"X-Rate-Limit-Retry-After-Seconds": "9"},
            ),
        ]
    )
    with host:
        result = host.call_tool("flights_near", {"lat": 51.3, "lon": -0.5})
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "rate_limited"
    assert result.details["retry_after_seconds"] == 9
    assert "rate limited" in result.message


# ── CLI ────────────────────────────────────────────────────────────────────────


def test_cli_root_help(make_host):
    host, _ = make_host()
    with host:
        result = host.run_command("flightradar", [])
    assert result.status == 0
    assert "Usage: eva flightradar" in result.text
    assert "Community ADS-B feeds" in result.text


def test_cli_near_table_heading_and_disclosure(make_host):
    host, fake = make_host([adsb_point_route()])
    with host:
        result = host.run_command(
            "flightradar near",
            ["51.3", "-0.5", "--radius-km", "50", "--limit", "2"],
        )
    assert result.status == 0, result.text
    assert "Aircraft within 50 km of 51.3000, -0.5000" in result.text
    assert "2 aircraft shown" in result.text
    assert "5 matched" in result.text
    assert "8 reported by source" in result.text
    assert "EZY87TH" in result.text
    assert "406A95" in result.text
    assert "40097D" in result.text
    assert "406947" not in result.text
    assert "Community ADS-B feeds" in result.text
    assert fake.requests[0]["path"] == "/v2/point/51.30000/-0.50000/27"


def test_cli_box_table(make_host):
    host, _ = make_host([opensky_route()])
    with host:
        result = host.run_command(
            "flightradar box",
            ["51.2", "-0.7", "51.5", "0.0", "--limit", "2"],
        )
    assert result.status == 0, result.text
    assert "Aircraft in box lat 51.2000..51.5000, lon -0.7000..0.0000" in result.text
    assert "2 aircraft shown" in result.text
    assert "3 matched" in result.text
    assert "A1B2C3" in result.text
    assert "406947" in result.text
    assert "40097D" not in result.text


def test_cli_lookup_auto_detects_kind_and_honours_explicit_kind(make_host):
    host, fake = make_host(
        [
            route("api.adsb.lol/v2/hex", fixture_json("adsb_hex.json")),
            route("api.adsb.lol/v2/callsign", fixture_json("adsb_callsign.json")),
            route("api.adsb.lol/v2/reg", fixture_json("adsb_reg.json")),
        ]
    )
    with host:
        hex_result = host.run_command("flightradar lookup", ["406947"])
        callsign_result = host.run_command("flightradar lookup", ["BAW15"])
        reg_result = host.run_command("flightradar lookup", ["g-stbg"])
        explicit = host.run_command(
            "flightradar lookup", ["n12345", "--kind", "registration"]
        )
    assert hex_result.status == 0
    assert "Lookup hex 406947" in hex_result.text
    assert fake.requests[0]["path"] == "/v2/hex/406947"
    assert callsign_result.status == 0
    assert "Lookup callsign BAW15" in callsign_result.text
    assert fake.requests[1]["path"] == "/v2/callsign/BAW15"
    assert reg_result.status == 0
    assert "Lookup registration G-STBG" in reg_result.text
    assert fake.requests[2]["path"] == "/v2/reg/G-STBG"
    assert explicit.status == 0
    assert "Lookup registration N12345" in explicit.text
    assert fake.requests[3]["path"] == "/v2/reg/N12345"


def test_cli_lookup_empty_result_message(make_host):
    host, _ = make_host(
        [route("api.adsb.lol/v2/hex", fixture_json("adsb_empty.json"))]
    )
    with host:
        result = host.run_command("flightradar lookup", ["abcdef"])
    assert result.status == 0
    assert "No aircraft currently match this query." in result.text
    assert "0 aircraft shown" in result.text


def test_cli_military_filtered(make_host):
    host, _ = make_host(
        [route("api.adsb.lol/v2/mil", fixture_json("adsb_mil.json"))]
    )
    with host:
        result = host.run_command(
            "flightradar military",
            ["--lat", "51.3", "--lon", "-0.2", "--radius-km", "50"],
        )
    assert result.status == 0, result.text
    assert "Military aircraft within 50 km of 51.3000, -0.2000" in result.text
    assert "RCH123" in result.text
    assert "AE1234" in result.text
    assert "AE5678" not in result.text
    assert "1 aircraft shown" in result.text
    assert "3 reported by source" in result.text


def test_cli_airport_heading(make_host):
    host, _ = make_host([adsb_point_route()])
    with host:
        result = host.run_command("flightradar airport", ["LHR"])
    assert result.status == 0, result.text
    assert "EGLL (LHR) — London Heathrow Airport, London, GB" in result.text
    assert "Airport position 51.47" in result.text
    assert "399" not in result.text  # no stray OpenSky header text
    assert "407001" in result.text
    assert "40097D" in result.text
    assert "2 aircraft shown" in result.text


def test_cli_error_status_and_message(make_host):
    host, _ = make_host(
        [
            route(
                "api.adsb.lol/v2/point",
                {"error": "quota"},
                status=429,
                headers={"Retry-After": "7"},
            ),
            route(
                "opensky-network.org/api/states/all",
                {"error": "quota"},
                status=429,
                headers={"X-Rate-Limit-Retry-After-Seconds": "9"},
            ),
        ]
    )
    with host:
        result = host.run_command("flightradar near", ["51.3", "-0.5"])
        invalid = host.run_command("flightradar near", ["91", "0"])
    assert result.status == 1
    assert "rate limited" in result.text
    assert "retry after 9s" in result.text
    assert invalid.status == 1
    assert "lat must be a latitude between -90 and 90 degrees" in invalid.text


def test_cli_military_requires_both_coordinates(make_host):
    host, _ = make_host()
    with host:
        result = host.run_command("flightradar military", ["--lat", "51.3"])
    assert result.status == 1
    assert "Provide both lat and lon" in result.text


def test_cli_near_json(make_host):
    host, _ = make_host([adsb_point_route()])
    with host:
        result = host.run_command(
            "flightradar near",
            ["51.3", "-0.5", "--radius-km", "50", "--limit", "2", "--json"],
        )
    assert result.status == 0, result.text
    payload = json.loads(result.text)
    assert payload["count"] == 2
    assert payload["source"] == "adsb.lol"
    callsigns = {a["callsign"] for a in payload["aircraft"]}
    assert "EZY87TH" in callsigns


def test_cli_near_json_error(make_host):
    host, _ = make_host([adsb_point_route()])
    with host:
        result = host.run_command("flightradar near", ["999", "0", "--json"])
    assert result.status == 1
    payload = json.loads(result.text)
    assert payload["ok"] is False and payload["error"]


def test_cli_airport_json(make_host):
    host, _ = make_host([adsb_point_route()])
    with host:
        result = host.run_command("flightradar airport", ["LHR", "--json"])
    payload = json.loads(result.text)
    assert payload["airport"]["icao"] == "EGLL"
