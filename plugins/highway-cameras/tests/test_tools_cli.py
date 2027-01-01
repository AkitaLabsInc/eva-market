"""Tool and CLI surface tests through the SDK's TestHost (offline)."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from hermes_sdk import ToolError
from hermes_sdk.tools import ArgumentError

from conftest import (
    NOMINATIM,
    ROOT,
    bytes_response,
    default_routes,
    fixture_bytes,
    fixture_json,
)


# ── declarations and manifest ─────────────────────────────────────────────────


def test_plugin_declares_four_tools_on_the_cameras_toolset(plugin_module):
    tools = {tool.name: tool for tool in plugin_module.plugin.tools}
    assert set(tools) == {"camera_info", "camera_snapshot", "cameras_near", "cameras_search"}
    assert plugin_module.TOOLSET == "cameras"
    for tool in tools.values():
        assert tool.toolset == "cameras"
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


def test_cli_commands_are_registered(plugin_module):
    cli_names = {
        extension.name
        for extension in plugin_module.plugin.extensions
        if type(extension).__name__ == "CliCommand"
    }
    assert {
        "highway-cameras",
        "highway-cameras search",
        "highway-cameras near",
        "highway-cameras info",
        "highway-cameras snapshot",
    } <= cli_names


# ── tools ─────────────────────────────────────────────────────────────────────


def test_cameras_search_tool_default(make_host):
    host, fake = make_host()
    with host:
        result = host.call_tool("cameras_search", {})
    assert result["total_catalog"] == 8
    assert result["total"] == 8
    assert result["count"] == 8
    assert result["offset"] == 0 and result["limit"] == 25
    assert result["catalog"]["source"] == "public_list"
    assert result["catalog"]["cached"] is False
    assert "Ontario 511" in result["attribution"]
    assert fake.count("POST") == 2


def test_cameras_search_tool_filters_and_paging(make_host):
    host, _fake = make_host()
    with host:
        by_road = host.call_tool("cameras_search", {"roadway": "Highway 401"})
        assert by_road["total"] == 4
        assert sorted(camera["id"] for camera in by_road["cameras"]) == [151, 157, 728, 729]

        by_region = host.call_tool("cameras_search", {"region": "Eastern"})
        assert sorted(camera["id"] for camera in by_region["cameras"]) == [157, 728, 729]

        by_query = host.call_tool("cameras_search", {"query": "Bethesda"})
        assert by_query["total"] == 1
        assert by_query["cameras"][0]["id"] == 455

        paged = host.call_tool("cameras_search", {"limit": 2, "offset": 6})
        assert paged["total"] == 8
        assert paged["count"] == 2
        assert [camera["id"] for camera in paged["cameras"]] == [1291, 1]


def test_cameras_near_tool_with_coordinates(make_host):
    host, _fake = make_host()
    with host:
        result = host.call_tool(
            "cameras_near",
            {"lat": 44.3893208, "lon": -79.6901302, "radius_km": 25},
        )
    assert result["resolved_place"] is None
    assert result["geocode_attribution"] is None
    assert result["total"] == 1
    assert result["cameras"][0]["id"] == 138
    assert result["cameras"][0]["distance_km"] == pytest.approx(9.81, abs=0.03)
    assert result["radius_km"] == 25.0


def test_cameras_near_tool_with_place(make_host):
    host, fake = make_host(
        routes=default_routes() + [("GET", NOMINATIM, fixture_json("nominatim_barrie.json"))]
    )
    with host:
        result = host.call_tool(
            "cameras_near", {"place": "Barrie, Ontario", "radius_km": 25}
        )
    assert result["resolved_place"]["display_name"] == "Barrie, Central Ontario, Ontario, Canada"
    assert result["resolved_place"]["cached"] is False
    assert "OpenStreetMap" in result["geocode_attribution"]
    assert result["total"] == 1
    assert result["cameras"][0]["id"] == 138
    assert fake.count("GET", NOMINATIM) == 1


def test_camera_info_tool(make_host):
    host, _fake = make_host()
    with host:
        by_id = host.call_tool("camera_info", {"camera": "157"})
        assert by_id["id"] == 157
        assert by_id["matched_by"] == "site_id"
        assert by_id["view_count"] == 3

        by_source = host.call_tool("camera_info", {"camera": "CR-1"})
        assert by_source["id"] == 1
        assert by_source["matched_by"] == "source_id"

        by_name = host.call_tool("camera_info", {"camera": "QEW West of Thompson Road"})
        assert by_name["id"] == 1
        assert by_name["matched_by"] == "name"


def test_camera_info_tool_errors(make_host):
    host, _fake = make_host()
    with host:
        ambiguous = host.call_tool(
            "camera_info", {"camera": "Highway 401 and Gardiners Road"}
        )
        assert isinstance(ambiguous, ToolError)
        assert ambiguous.details["reason"] == "ambiguous"
        assert "#728" in ambiguous.message and "#729" in ambiguous.message

        missing = host.call_tool("camera_info", {"camera": "Timbuktu"})
        assert isinstance(missing, ToolError)
        assert missing.details["reason"] == "not_found"


def test_camera_snapshot_tool(make_host):
    jpeg = fixture_bytes("snapshot_455.jpg")
    host, _fake = make_host(
        routes=default_routes() + [("GET", "/map/Cctv/455", jpeg)]
    )
    with host:
        result = host.call_tool(
            "camera_snapshot", {"camera": "157", "view": "Looking West"}
        )
        path = Path(result["path"])
        assert path.is_absolute()
        assert re.fullmatch(r"camera-157-view-455-\d{8}T\d{6}Z\.jpg", path.name)
        assert path.read_bytes() == jpeg
    assert result["camera_id"] == 157
    assert result["image_id"] == 455
    assert result["view_description"] == "Looking West"
    assert result["bytes"] == len(jpeg)
    assert result["image_url"] == "https://511on.ca/map/Cctv/455"
    assert "Ontario 511" in result["attribution"]


def test_camera_snapshot_tool_error_paths(make_host):
    host, _fake = make_host(
        routes=default_routes()
        + [
            (
                "GET",
                "/map/Cctv/454",
                bytes_response(b"<html>not a jpeg</html>", content_type="text/html"),
            ),
        ]
    )
    with host:
        missing_view = host.call_tool(
            "camera_snapshot", {"camera": "157", "view": "Northbound"}
        )
        assert isinstance(missing_view, ToolError)
        assert missing_view.details["reason"] == "view_not_found"

        bad_image = host.call_tool("camera_snapshot", {"camera": "157"})
        assert isinstance(bad_image, ToolError)
        assert bad_image.details["reason"] == "bad_image"

        missing_camera = host.call_tool("camera_snapshot", {"camera": "Timbuktu"})
        assert isinstance(missing_camera, ToolError)
        assert missing_camera.details["reason"] == "not_found"


def test_fetch_failure_is_a_tool_error(make_host):
    from hermes_sdk import HttpResponse

    host, fake = make_host(
        routes=[
            (
                "POST",
                "List/GetData/Cameras",
                HttpResponse(status=503, headers={"Content-Type": "text/plain"}, body=b"down"),
            )
        ]
    )
    with host:
        result = host.call_tool("cameras_search", {})
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "upstream"
    assert result.details["status"] == 503
    assert "511on.ca" not in result.message
    assert fake.count("POST") == 2


def test_tool_schema_rejects_bad_arguments(make_host):
    host, _fake = make_host()
    with host:
        with pytest.raises(ArgumentError):
            host.call_tool("cameras_search", {"bogus": 1})
        with pytest.raises(ArgumentError):
            host.call_tool("camera_info", {})
        both = host.call_tool("cameras_near", {"place": "Barrie", "lat": 44.0})
        assert isinstance(both, ToolError)
        assert both.details["reason"] == "invalid_arguments"
        with pytest.raises(ArgumentError):
            host.call_tool("camera_snapshot", {"camera": "157", "image_id": 0})
        with pytest.raises(ArgumentError):
            host.call_tool("cameras_search", {"limit": "ten"})
        blank = host.call_tool("camera_info", {"camera": "   "})
        assert isinstance(blank, ToolError)
        assert blank.details["reason"] == "invalid_arguments"


def test_tool_accepts_integer_floats_in_near(make_host):
    host, _fake = make_host()
    with host:
        result = host.call_tool(
            "cameras_near", {"lat": 44, "lon": -79, "radius_km": 500}
        )
    assert result["latitude"] == 44.0
    assert result["longitude"] == -79.0


# ── CLI ───────────────────────────────────────────────────────────────────────


def test_cli_root_help(make_host):
    host, _fake = make_host()
    with host:
        result = host.run_command("highway-cameras", [])
    assert result.status == 0
    assert "Usage: eva highway-cameras search" in result.text
    assert "snapshot" in result.text
    assert "Open Government Licence - Ontario" in result.text


def test_cli_search_text_and_json(make_host):
    host, _fake = make_host()
    with host:
        text = host.run_command("highway-cameras search", ["QEW"])
        assert text.status == 0
        assert "QEW West of Thompson Road" in text.text
        assert "1 shown of 1" in text.text

        as_json = host.run_command("highway-cameras search", ["--json", "--roadway", "Highway 401"])
        assert as_json.status == 0
        payload = json.loads(as_json.text)
        assert payload["total"] == 4
        assert sorted(item["id"] for item in payload["cameras"]) == [151, 157, 728, 729]


def test_cli_near_and_info(make_host):
    host, fake = make_host(
        routes=default_routes() + [("GET", NOMINATIM, fixture_json("nominatim_barrie.json"))]
    )
    with host:
        near_text = host.run_command(
            "highway-cameras near", ["Barrie, Ontario", "--json"]
        )
        assert near_text.status == 0
        payload = json.loads(near_text.text)
        assert payload["resolved_place"]["display_name"].startswith("Barrie")
        assert payload["cameras"][0]["id"] == 138

        coords_text = host.run_command(
            "highway-cameras near",
            ["--lat", "44.3893", "--lon", "-79.6901", "--radius-km", "25"],
        )
        assert coords_text.status == 0
        assert "Highway 400 near Innisfil Beach Road" in coords_text.text

        info_text = host.run_command("highway-cameras info", ["157"])
        assert info_text.status == 0
        assert "#157" in info_text.text
        assert "Looking West" in info_text.text

        info_json = host.run_command("highway-cameras info", ["CR-11", "--json"])
        assert info_json.status == 0
        assert json.loads(info_json.text)["id"] == 151


def test_cli_snapshot_and_error_exit(make_host):
    jpeg = fixture_bytes("snapshot_455.jpg")
    host, _fake = make_host(
        routes=default_routes() + [("GET", "/map/Cctv/455", jpeg)]
    )
    with host:
        ok = host.run_command(
            "highway-cameras snapshot", ["157", "--view", "Looking West", "--json"]
        )
        assert ok.status == 0
        payload = json.loads(ok.text)
        assert Path(payload["path"]).read_bytes() == jpeg
        assert payload["image_id"] == 455

        failing = host.run_command("highway-cameras info", ["Timbuktu"])
        assert failing.status == 1
        assert failing.text.startswith("Error:")

        fail_snapshot = host.run_command(
            "highway-cameras snapshot", ["157", "--view", "Northbound"]
        )
        assert fail_snapshot.status == 1
        assert "Error:" in fail_snapshot.text
