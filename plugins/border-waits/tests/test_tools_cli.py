"""Tool and CLI surface tests through the SDK's TestHost (offline)."""

from __future__ import annotations

import json

import pytest
from hermes_sdk import ToolError
from hermes_sdk.tools import ArgumentError

from conftest import ROOT, cbsa_body, make_host


# ── declarations and manifest ─────────────────────────────────────────────────


def test_plugin_declares_three_tools_on_the_border_toolset(plugin_module):
    tools = {tool.name: tool for tool in plugin_module.plugin.tools}
    assert set(tools) == {"border_crossings", "border_waits", "border_summary"}
    assert plugin_module.TOOLSET == "border"
    for tool in tools.values():
        assert tool.toolset == "border"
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
    assert {"border-waits", "border-waits crossings", "border-waits waits",
            "border-waits summary"} <= cli_names


# ── tools ─────────────────────────────────────────────────────────────────────


def test_border_crossings_tool_default(host):
    test_host, _fake = host
    result = test_host.call_tool("border_crossings", {})
    assert result["count"] == 23
    assert result["total"] == 23
    assert set(result["sources"]) == {"into-us", "into-canada"}
    assert result["sources"]["into-us"]["stale"] is False
    names = {row["name"] for row in result["crossings"]}
    assert "Buffalo/Niagara Falls — Peace Bridge" in names
    assert "Peace Bridge" in names  # CBSA office
    row = next(r for r in result["crossings"] if r["name"] == "Buffalo/Niagara Falls — Peace Bridge")
    assert row["direction"] == "into-us"
    assert row["vehicles"] == ["passenger", "commercial", "pedestrian"]
    assert row["updated_utc"] == "2027-01-01T22:26:56Z"


def test_border_crossings_tool_filters(host):
    test_host, _fake = host
    canada = test_host.call_tool("border_crossings", {"direction": "into-canada"})
    assert canada["total"] == 10
    assert {row["source"] for row in canada["crossings"]} == {"cbsa"}
    assert canada["crossings"][0]["location"] == "Fort Erie, ON/Buffalo, NY"

    mexico = test_host.call_tool(
        "border_crossings", {"direction": "into-us", "border": "mexico", "query": "andrade"}
    )
    assert mexico["total"] == 1
    assert mexico["crossings"][0]["name"] == "Andrade"

    limited = test_host.call_tool("border_crossings", {"limit": 3})
    assert limited["count"] == 3
    assert limited["total"] == 23


def test_border_waits_tool_into_us(host):
    test_host, _fake = host
    result = test_host.call_tool("border_waits", {"direction": "into-us", "crossing": "Peace Bridge"})
    assert result["name"] == "Buffalo/Niagara Falls — Peace Bridge"
    assert result["direction"] == "into-us"
    assert result["source"] == "cbp"
    assert result["status"] == "no_delay"
    assert result["delay_minutes"] == 4
    assert result["delay_text"] == "4 minutes"
    assert result["lanes_open"] == 6
    assert result["maximum_lanes"] == 8
    assert len(result["lanes"]) == 3
    assert result["stale"] is False


def test_border_waits_tool_vehicle_and_lane(host):
    test_host, _fake = host
    result = test_host.call_tool(
        "border_waits",
        {"direction": "into-us", "crossing": "Peace Bridge", "vehicle": "commercial", "lane": "fast"},
    )
    assert result["vehicle"] == "commercial"
    assert result["lane"] == "fast"
    assert result["status"] == "no_delay"
    assert result["delay_minutes"] == 0
    assert result["maximum_lanes"] == 4


def test_border_waits_tool_into_canada(host):
    test_host, _fake = host
    result = test_host.call_tool(
        "border_waits", {"direction": "into-canada", "crossing": "Ambassador Bridge"}
    )
    assert result["source"] == "cbsa"
    assert result["name"] == "Ambassador Bridge"
    assert result["status"] == "delay"
    assert result["delay_minutes"] == 120
    assert result["delay_text"] == "2 hours"
    assert result["updated_utc"] == "2027-01-01T22:15:00Z"


def test_border_waits_tool_returns_tool_errors(host):
    test_host, _fake = host
    ambiguous = test_host.call_tool("border_waits", {"direction": "into-us", "crossing": "Blaine"})
    assert isinstance(ambiguous, ToolError)
    assert ambiguous.details["reason"] == "ambiguous"
    assert "Blaine — Pacific Highway" in ambiguous.message
    assert all(isinstance(v, (str, int, float, bool)) for v in ambiguous.details.values())

    unknown = test_host.call_tool(
        "border_waits", {"direction": "into-us", "crossing": "Timbuktu"}
    )
    assert isinstance(unknown, ToolError)
    assert unknown.details["reason"] == "not_found"
    assert unknown.details["source"] == "cbp"

    pedestrian = test_host.call_tool(
        "border_waits", {"direction": "into-canada", "crossing": "Peace Bridge", "vehicle": "pedestrian"}
    )
    assert isinstance(pedestrian, ToolError)
    assert pedestrian.details["reason"] == "unsupported_vehicle"


def test_border_waits_tool_schema_validation(host):
    test_host, _fake = host
    with pytest.raises(ArgumentError):
        test_host.call_tool("border_waits", {"direction": "into-mexico", "crossing": "Peace Bridge"})
    with pytest.raises(ArgumentError):
        test_host.call_tool("border_waits", {"direction": "into-us"})
    with pytest.raises(ArgumentError):
        test_host.call_tool(
            "border_waits", {"direction": "into-us", "crossing": "Peace Bridge", "speed": 3}
        )
    with pytest.raises(ArgumentError):
        test_host.call_tool("border_waits", {"direction": "into-us", "crossing": "Peace Bridge", "limit": "x"})


def test_border_summary_tool(host):
    test_host, _fake = host
    result = test_host.call_tool("border_summary", {"direction": "into-us", "border": "canada"})
    assert result["vehicle"] == "passenger"
    assert result["lane"] == "standard"
    section = result["directions"]["into-us"]
    assert section["crossings"] == 11
    assert section["reporting"] == 9
    assert section["average_delay_minutes"] == 21.6
    assert section["max_delay_minutes"] == 80
    assert section["bands"]["severe"] == 2
    assert len(section["worst"]) == 5

    both = test_host.call_tool("border_summary", {})
    assert set(both["directions"]) == {"into-us", "into-canada"}
    assert both["directions"]["into-us"]["by_border"]["mexico"]["average_delay_minutes"] == 15.0


def test_border_summary_tool_rejects_pedestrian_both(host):
    test_host, _fake = host
    result = test_host.call_tool("border_summary", {"direction": "both", "vehicle": "pedestrian"})
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "unsupported_vehicle"


def test_tool_fetch_failure_is_a_tool_error(plugin_module, tmp_path):
    test_host, fake = make_host(
        plugin_module,
        routes=[("bwt.cbp.gov", (503, b"down")), ("cbsa-asfc.gc.ca", (200, cbsa_body()))],
        tmp_path=tmp_path,
    )
    with test_host:
        result = test_host.call_tool("border_waits", {"direction": "into-us", "crossing": "Peace Bridge"})
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "fetch_failed"
    assert result.details["source"] == "cbp"
    assert "503" in result.message
    assert "bwt.cbp.gov" not in result.message
    assert len(fake.requests) == 2


# ── CLI ───────────────────────────────────────────────────────────────────────


def test_cli_root_help(host):
    test_host, _fake = host
    result = test_host.run_command("border-waits", [])
    assert result.status == 0
    assert "Usage: eva border-waits crossings" in result.text
    assert "eva border-waits waits" in result.text


def test_cli_crossings(host):
    test_host, _fake = host
    result = test_host.run_command(
        "border-waits crossings", ["--direction", "into-canada", "--limit", "3"]
    )
    assert result.status == 0
    assert "3 shown of 10 crossing(s)" in result.text
    assert "Peace Bridge" in result.text

    payload = test_host.run_command(
        "border-waits crossings", ["--direction", "into-us", "--query", "andrade", "--json"]
    )
    assert payload.status == 0
    parsed = json.loads(payload.text)
    assert parsed["total"] == 1
    assert parsed["crossings"][0]["name"] == "Andrade"


def test_cli_waits_text(host):
    test_host, _fake = host
    result = test_host.run_command("border-waits waits", ["into-us", "Peace Bridge"])
    assert result.status == 0
    assert "Buffalo/Niagara Falls — Peace Bridge" in result.text
    assert "status: no_delay (raw: no delay)" in result.text
    assert "delay: 4 minutes (4 min)" in result.text
    assert "lanes open: 6 of 8" in result.text
    assert "updated: 2027-01-01 17:26:56 EST (2027-01-01T22:26:56Z)" in result.text


def test_cli_waits_lane_all(host):
    test_host, _fake = host
    result = test_host.run_command(
        "border-waits waits", ["into-us", "Blaine Pacific Highway", "--lane", "all"]
    )
    assert result.status == 0
    assert "lanes: standard=1 hour 10 minutes · nexus=No delay · ready=Not applicable" in result.text


def test_cli_waits_json(host):
    test_host, _fake = host
    result = test_host.run_command(
        "border-waits waits", ["into-canada", "Pacific Highway", "--json"]
    )
    assert result.status == 0
    parsed = json.loads(result.text)
    assert parsed["name"] == "Pacific Highway"
    assert parsed["delay_minutes"] == 70
    assert parsed["delay_text"] == "1 hour 10 minutes"


def test_cli_waits_error_status(host):
    test_host, _fake = host
    result = test_host.run_command("border-waits waits", ["into-canada", "Timbuktu"])
    assert result.status == 1
    assert result.text.startswith("Error:")
    assert "Timbuktu" in result.text


def test_cli_summary_text_and_json(host):
    test_host, _fake = host
    text_result = test_host.run_command(
        "border-waits summary", ["--direction", "into-us", "--border", "canada"]
    )
    assert text_result.status == 0
    assert "average 21.6 min · max 80 min" in text_result.text
    assert "Blaine — Peace Arch" in text_result.text

    json_result = test_host.run_command(
        "border-waits summary", ["--direction", "into-canada", "--json"]
    )
    assert json_result.status == 0
    parsed = json.loads(json_result.text)
    assert parsed["directions"]["into-canada"]["average_delay_minutes"] == 28.7
