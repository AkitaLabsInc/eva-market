"""Tool and CLI surface tests through the SDK's TestHost (offline)."""

from __future__ import annotations

import json
import re

import pytest
from hermes_sdk import ToolError
from hermes_sdk.tools import ArgumentError

from .conftest import (
    MDB_CSV,
    MDB_RAW,
    MDB_TREE,
    NOMINATIM,
    ROOT,
    TL,
    TTC_ALERTS,
    TTC_BUS_ALERTS,
    TTC_TRIPS,
    TTC_VEHICLES,
    fixture_bytes,
    fixture_json,
    fixture_text,
)

TL_KEY = "tl-test-key"


def catalog_routes() -> list[tuple[str, str, object]]:
    return [
        ("GET", MDB_TREE, fixture_json("mobdb_tree.json")),
        (
            "GET",
            MDB_RAW + "catalogs/sources/gtfs/realtime/ca-ontario-toronto-transit-commission-gtfs-rt-vp-2140.json",
            fixture_json("mobdb_rt_ttc_2140.json"),
        ),
        (
            "GET",
            MDB_RAW + "catalogs/sources/gtfs/schedule/ca-ontario-toronto-transit-commission-gtfs-2253.json",
            fixture_json("mobdb_sched_ttc_2253.json"),
        ),
        (
            "GET",
            MDB_RAW + "catalogs/sources/gtfs/schedule/ca-ontario-toronto-transit-commission-gtfs-732.json",
            fixture_json("mobdb_sched_ttc_732.json"),
        ),
        (
            "GET",
            MDB_RAW + "catalogs/sources/gtfs/realtime/ca-quebec-stm-gtfs-rt-sa-3345.json",
            fixture_json("mobdb_rt_stm_3345.json"),
        ),
        (
            "GET",
            MDB_RAW + "catalogs/sources/gtfs/realtime/ca-british-columbia-translink-vancouver-gtfs-rt-sa-3348.json",
            fixture_json("mobdb_rt_translink_sa_3348.json"),
        ),
        ("GET", MDB_CSV, fixture_text("mobdb_feeds_v2.csv")),
    ]


# ── declarations and manifest ─────────────────────────────────────────────────


def test_plugin_declares_six_tools_on_the_transit_toolset(plugin_module):
    tools = {tool.name: tool for tool in plugin_module.plugin.tools}
    assert set(tools) == {
        "transit_alerts",
        "transit_departures",
        "transit_feeds",
        "transit_nearby",
        "transit_realtime",
        "transit_ttc",
    }
    assert plugin_module.TOOLSET == "transit"
    for tool in tools.values():
        assert tool.toolset == "transit"
        assert tool.description.strip()
        assert tool.summary


def test_plugin_yaml_provides_tools_matches_declarations(plugin_module):
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    names: list[str] = []
    in_block = False
    for line in text.splitlines():
        if line.startswith("provides_tools:"):
            in_block = True
            continue
        if in_block:
            if line.startswith("  - "):
                names.append(line.strip()[2:].strip())
            else:
                break
    declared = sorted(tool.name for tool in plugin_module.plugin.tools)
    assert sorted(names) == declared


def test_plugin_yaml_optional_env_and_middleware(plugin_module):
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for env_name in (
        "TRANSITLAND_API_KEY",
        "GO_API_KEY",
        "STM_API_KEY",
        "TRANSLINK_API_KEY",
    ):
        assert f"- name: {env_name}" in text
    assert "provides_hooks: []" in text
    assert "provides_middleware: []" in text


def test_cli_commands_are_registered(plugin_module):
    cli_names = {
        extension.name
        for extension in plugin_module.plugin.extensions
        if type(extension).__name__ == "CliCommand"
    }
    assert {
        "transit",
        "transit feeds",
        "transit nearby",
        "transit departures",
        "transit ttc",
        "transit alerts",
        "transit realtime",
    } <= cli_names


# ── transit_feeds ──────────────────────────────────────────────────────────────


def test_transit_feeds_tool_reads_catalog_json(make_host):
    host, fake = make_host(routes=catalog_routes())
    with host:
        result = host.call_tool("transit_feeds", {"query": "TTC", "country": "CA"})
    assert result["catalog"]["source"] == "github_catalog_json"
    assert result["total"] == 3
    assert [feed["mdb_source_id"] for feed in result["feeds"]] == [2140, 732, 2253]
    assert "Mobility Database" in result["attribution"]


def test_transit_feeds_tool_missing_key_and_upstream_error(make_host):
    from hermes_sdk import HttpResponse

    host, _fake = make_host(
        routes=[
            ("GET", MDB_TREE, HttpResponse(503, {"Content-Type": "text/plain"}, b"down")),
            ("GET", MDB_CSV, HttpResponse(503, {"Content-Type": "text/plain"}, b"down")),
        ]
    )
    with host:
        failed = host.call_tool("transit_feeds", {"query": "TTC"})
        assert isinstance(failed, ToolError)
        assert failed.details["reason"] == "upstream"
        assert failed.details["status"] == 503
        assert "github" not in failed.message

        missing = host.call_tool(
            "transit_feeds", {"source": "transitland", "query": "TTC"}
        )
        assert isinstance(missing, ToolError)
        assert missing.details["reason"] == "missing_api_key"
        assert "TRANSITLAND_API_KEY" in missing.message


def test_transit_feeds_tool_schema_and_validation(make_host):
    host, _fake = make_host(routes=catalog_routes())
    with host:
        with pytest.raises(ArgumentError):
            host.call_tool("transit_feeds", {"bogus": 1})
        with pytest.raises(ArgumentError):
            host.call_tool("transit_feeds", {"limit": 0})
        with pytest.raises(ArgumentError):
            host.call_tool("transit_feeds", {"data_type": "gbfs"})
        bad_country = host.call_tool("transit_feeds", {"country": "CAN"})
        assert isinstance(bad_country, ToolError)
        assert bad_country.details["reason"] == "invalid_arguments"


# ── transit_nearby / transit_departures ────────────────────────────────────────


def test_transit_nearby_tool(make_host):
    host, fake = make_host(
        routes=[
            ("GET", NOMINATIM, fixture_json("nominatim_search.json")),
            ("GET", TL + "/stops", fixture_json("transitland_stops.json")),
        ],
        secrets={"TRANSITLAND_API_KEY": TL_KEY},
    )
    with host:
        result = host.call_tool("transit_nearby", {"place": "Toronto, Ontario"})
        assert result["resolved_place"]["display_name"] == "Toronto, Ontario, Canada"
        assert result["total"] == 3
        assert result["stops"][0]["stop_id"] == "14768"
        assert result["stops"][0]["routes"][0]["short_name"] == "504"
        request = next(r for r in fake.requests if TL in r["url"])
        assert request["headers"].get("apikey") == TL_KEY
        both = host.call_tool("transit_nearby", {"place": "Toronto", "lat": 43.6})
        assert isinstance(both, ToolError)
        assert both.details["reason"] == "invalid_arguments"
    # with no key configured, the same call reports missing_api_key
    host2, _ = make_host(
        routes=[("GET", TL + "/stops", fixture_json("transitland_stops.json"))]
    )
    with host2:
        no_key = host2.call_tool("transit_nearby", {"lat": 43.65, "lon": -79.38})
    assert isinstance(no_key, ToolError)
    assert no_key.details["reason"] == "missing_api_key"


def test_transit_departures_tool(make_host):
    host, _fake = make_host(
        routes=[
            (
                "GET",
                TL + "/stops/s-dp3-14768/departures",
                fixture_json("transitland_departures.json"),
            )
        ],
        secrets={"TRANSITLAND_API_KEY": TL_KEY},
    )
    with host:
        result = host.call_tool(
            "transit_departures", {"stop": "s-dp3-14768", "route": "504"}
        )
        assert result["stop"]["onestop_id"] == "s-dp3-14768"
        assert result["total"] == 2
        assert [d["trip_id"] for d in result["departures"]] == ["t-9001", "t-9003"]
        blank = host.call_tool("transit_departures", {"stop": "   "})
        assert isinstance(blank, ToolError)
        assert blank.details["reason"] == "invalid_arguments"
        with pytest.raises(ArgumentError):
            host.call_tool("transit_departures", {"stop": "x", "next_seconds": 5})


# ── transit_ttc ────────────────────────────────────────────────────────────────


def test_transit_ttc_tool_vehicles_and_alerts(make_host):
    host, _fake = make_host(
        routes=[
            ("GET", TTC_VEHICLES, fixture_text("ttc_vehicles.txt")),
            ("GET", TTC_TRIPS, fixture_text("ttc_trips_subway.txt")),
            ("GET", TTC_ALERTS, fixture_text("ttc_alerts.txt")),
            ("GET", TTC_BUS_ALERTS, fixture_text("ttc_bus_alerts.txt")),
        ]
    )
    with host:
        vehicles = host.call_tool("transit_ttc", {"kind": "vehicles", "route": "96"})
        assert vehicles["total"] == 3
        assert [v["entity_id"] for v in vehicles["vehicles"]] == ["1", "2", "7"]

        trips = host.call_tool("transit_ttc", {"kind": "subway_trips", "route": "2"})
        assert trips["total"] == 5

        alerts = host.call_tool("transit_ttc", {"kind": "alerts", "route": "4"})
        assert alerts["total"] == 1
        assert alerts["alerts"][0]["entity_id"] == "83464"
        assert alerts["active_only"] is True

        all_alerts = host.call_tool(
            "transit_ttc", {"kind": "alerts", "active_only": False}
        )
        assert all_alerts["total"] == 6

        bus = host.call_tool("transit_ttc", {"kind": "bus_alerts"})
        assert bus["total"] == 3
        assert all(a["active"] for a in bus["alerts"])


def test_transit_ttc_tool_validation(make_host):
    host, _fake = make_host(routes=[("GET", TTC_VEHICLES, fixture_text("ttc_vehicles.txt"))])
    with host:
        with pytest.raises(ArgumentError):
            host.call_tool("transit_ttc", {"kind": "boats"})
        with pytest.raises(ArgumentError):
            host.call_tool("transit_ttc", {"limit": 501})
        partial = host.call_tool("transit_ttc", {"lat": 43.7})
        assert isinstance(partial, ToolError)
        assert partial.details["reason"] == "invalid_arguments"


# ── transit_alerts ─────────────────────────────────────────────────────────────


def test_transit_alerts_tool_ttc_and_transitland(make_host):
    host, _fake = make_host(
        routes=[
            ("GET", TTC_ALERTS, fixture_text("ttc_alerts.txt")),
            (
                "GET",
                TL + "/feeds/f-dp3-ttc~rt/download_latest_rt/alerts.json",
                fixture_json("transitland_rt_alerts.json"),
            ),
        ],
        secrets={"TRANSITLAND_API_KEY": TL_KEY},
    )
    with host:
        ttc = host.call_tool("transit_alerts", {"source": "ttc", "query": "sheppard"})
        assert ttc["total"] == 2
        assert sorted(a["entity_id"] for a in ttc["alerts"]) == ["83463", "83464"]

        tl = host.call_tool("transit_alerts", {"source": "transitland", "feed": "f-dp3-ttc~rt"})
        assert tl["total"] == 1
        assert tl["alerts"][0]["entity_id"] == "AL-1"

        no_feed = host.call_tool("transit_alerts", {"source": "transitland"})
        assert isinstance(no_feed, ToolError)
        assert no_feed.details["reason"] == "invalid_arguments"
        with pytest.raises(ArgumentError):
            host.call_tool("transit_alerts", {"source": "stm"})


def test_transit_tool_error_mapping(make_host):
    from hermes_sdk import HttpResponse

    host, _fake = make_host(
        routes=[
            ("GET", TTC_VEHICLES, HttpResponse(503, {"Content-Type": "text/plain"}, b"down")),
            (
                "GET",
                TL + "/stops",
                HttpResponse(401, {"Content-Type": "application/json"}, b'{"error":"Unauthorized"}'),
            ),
        ],
        secrets={"TRANSITLAND_API_KEY": TL_KEY},
    )
    with host:
        ttc = host.call_tool("transit_ttc", {"kind": "vehicles"})
        assert isinstance(ttc, ToolError)
        assert ttc.details["reason"] == "upstream"
        assert ttc.details["status"] == 503
        assert "gtfsrt.ttc.ca" not in ttc.message

        nearby = host.call_tool("transit_nearby", {"lat": 43.65, "lon": -79.38})
        assert isinstance(nearby, ToolError)
        assert nearby.details["reason"] == "refused"
        assert nearby.details["status"] == 401
        assert TL_KEY not in nearby.message


# ── transit_realtime ───────────────────────────────────────────────────────────


def test_transit_realtime_tool(make_host):
    go_base = "api.openmetrolinx.com/OpenDataAPI/api/V1/Gtfs/Feed/"
    stm_base = "api.stm.info/pub/od/gtfs-rt/ic/v2/"
    host, _fake = make_host(
        routes=[
            ("GET", go_base + "VehiclePosition", fixture_json("go_vehicles.json")),
            ("GET", stm_base + "vehiclePositions", fixture_bytes("stm_vehicles.pb")),
        ],
        secrets={"GO_API_KEY": "go-secret", "STM_API_KEY": "stm-secret"},
    )
    with host:
        go = host.call_tool("transit_realtime", {"agency": "go"})
        assert go["total"] == 2
        assert go["vehicles"][0]["vehicle_id"] == "801"
        assert "go-secret" not in str(go)
        stm = host.call_tool("transit_realtime", {"agency": "stm", "kind": "vehicles"})
        assert stm["total"] == 2
        unsupported = host.call_tool("transit_realtime", {"agency": "stm", "kind": "alerts"})
        assert isinstance(unsupported, ToolError)
        assert unsupported.details["reason"] == "unsupported_source"
        with pytest.raises(ArgumentError):
            host.call_tool("transit_realtime", {"agency": "via"})
        with pytest.raises(ArgumentError):
            host.call_tool("transit_realtime", {})

    host2, _ = make_host(routes=[])
    with host2:
        missing = host2.call_tool("transit_realtime", {"agency": "translink"})
    assert isinstance(missing, ToolError)
    assert missing.details["reason"] == "missing_api_key"


# ── CLI ────────────────────────────────────────────────────────────────────────


def test_cli_root_help(make_host):
    host, _fake = make_host(routes=[])
    with host:
        result = host.run_command("transit", [])
    assert result.status == 0
    assert "Usage: eva transit feeds" in result.text
    assert "eva transit realtime AGENCY" in result.text
    assert "TRANSITLAND_API_KEY" in result.text


def test_cli_feeds_text_and_json(make_host):
    host, _fake = make_host(routes=catalog_routes())
    with host:
        text = host.run_command("transit feeds", ["TTC", "--country", "CA"])
        assert text.status == 0
        assert "Toronto Transit Commission (TTC)" in text.text
        assert "3 shown of 3" in text.text
        assert "github_catalog_json" in text.text

        as_json = host.run_command(
            "transit feeds", ["--country", "CA", "--type", "gtfs_rt", "--entity", "sa", "--json"]
        )
        assert as_json.status == 0
        payload = json.loads(as_json.text)
        assert payload["total"] == 2
        assert sorted(f["mdb_source_id"] for f in payload["feeds"]) == [3345, 3348]


def test_cli_nearby_and_departures(make_host):
    host, _fake = make_host(
        routes=[
            ("GET", NOMINATIM, fixture_json("nominatim_search.json")),
            ("GET", TL + "/stops", fixture_json("transitland_stops.json")),
            (
                "GET",
                TL + "/stops/s-dp3-14768/departures",
                fixture_json("transitland_departures.json"),
            ),
        ],
        secrets={"TRANSITLAND_API_KEY": TL_KEY},
    )
    with host:
        nearby = host.run_command("transit nearby", ["Toronto, Ontario"])
        assert nearby.status == 0
        assert "King St West at Bay St" in nearby.text
        assert "504" in nearby.text

        coords = host.run_command(
            "transit nearby", ["--lat", "43.65", "--lon", "-79.38", "--json"]
        )
        assert coords.status == 0
        assert json.loads(coords.text)["resolved_place"] is None

        dep = host.run_command("transit departures", ["s-dp3-14768", "--route", "504"])
        assert dep.status == 0
        assert "East - 504 King" in dep.text
        assert "2 departure(s)" in dep.text


def test_cli_ttc_alerts_and_realtime(make_host):
    go_base = "api.openmetrolinx.com/OpenDataAPI/api/V1/Gtfs/Feed/"
    host, _fake = make_host(
        routes=[
            ("GET", TTC_VEHICLES, fixture_text("ttc_vehicles.txt")),
            ("GET", TTC_ALERTS, fixture_text("ttc_alerts.txt")),
            ("GET", go_base + "VehiclePosition", fixture_json("go_vehicles.json")),
        ],
        secrets={"GO_API_KEY": "go-secret"},
    )
    with host:
        ttc = host.run_command("transit ttc", ["vehicles", "--route", "96"])
        assert ttc.status == 0
        assert "TTC vehicles" in ttc.text
        assert "3 shown of 3" in ttc.text
        ttc_json = host.run_command("transit ttc", ["alerts", "--limit", "2", "--json"])
        assert ttc_json.status == 0
        assert json.loads(ttc_json.text)["count"] == 2

        alerts = host.run_command("transit alerts", ["--query", "sheppard"])
        assert alerts.status == 0
        assert "2 shown of 2" in alerts.text

        realtime = host.run_command("transit realtime", ["go", "vehicles", "--route", "LW"])
        assert realtime.status == 0
        assert "801" in realtime.text
        assert "go-secret" not in realtime.text


def test_cli_error_exit_status(make_host):
    host, _fake = make_host(routes=[])
    with host:
        missing = host.run_command("transit alerts", ["--source", "transitland"])
        assert missing.status == 1
        assert missing.text.startswith("Error:")

        no_key = host.run_command("transit realtime", ["stm"])
        assert no_key.status == 1
        assert "STM_API_KEY" in no_key.text

        bad = host.run_command("transit feeds", ["--country", "CAN"])
        assert bad.status == 1
        assert bad.text.startswith("Error:")
