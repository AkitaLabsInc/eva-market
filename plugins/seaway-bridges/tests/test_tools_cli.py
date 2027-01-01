"""Tool and CLI surface tests through the SDK's TestHost (offline)."""

from __future__ import annotations

import json

import pytest
from hermes_sdk import ToolError
from hermes_sdk.tools import ArgumentError

from conftest import ROOT, default_routes, make_host

ALL_KEYS = [route[0] for route in default_routes()]


def _routes_with(group_key: str, replacement):
    return [
        route if group_key not in route[0] else (route[0], replacement)
        for route in default_routes()
    ]


# ── declarations and manifest ─────────────────────────────────────────────────


def test_plugin_declares_three_tools_on_the_bridges_toolset(plugin_module):
    tools = {tool.name: tool for tool in plugin_module.plugin.tools}
    assert set(tools) == {"bridges_status", "bridges_closures", "bridge_lookup"}
    assert plugin_module.TOOLSET == "bridges"
    for name, tool in tools.items():
        assert tool.toolset == "bridges", name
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


def test_plugin_yaml_manifest_header_and_disclosure():
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: seaway-bridges" in text
    assert "version: 0.1.0" in text
    assert "author: Akita Labs" in text
    assert "license: MIT" in text
    assert "manifest_version: 2" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    lowered = " ".join(text.lower().split())
    for phrase in (
        "html only",
        "seaway-greatlakes.com",
        "key=bridgesct",
        "key=bridgepc",
        "key=bridgesbs",
        "key=bridgem",
        "key=bridgek",
        "cache_ttl_seconds",
        "stale=true",
        "no subprocesses",
        "scraping caveats",
        "markup can change",
        "informational only",
    ):
        assert phrase in lowered, phrase


def test_cli_commands_are_registered(plugin_module):
    cli_names = {
        extension.name
        for extension in plugin_module.plugin.extensions
        if type(extension).__name__ == "CliCommand"
    }
    assert {
        "seaway-bridges",
        "seaway-bridges status",
        "seaway-bridges closures",
        "seaway-bridges lookup",
    } <= cli_names


# ── tools ─────────────────────────────────────────────────────────────────────


def test_bridges_status_tool_default(host):
    test_host, fake = host
    result = test_host.call_tool("bridges_status", {})
    assert result["group"] == "all"
    assert result["complete"] is True
    assert result["bridge_count"] == 15
    assert result["closure_count"] == 1
    assert result["counts"] == {
        "available": 10, "raising_soon": 2, "unavailable": 3, "unknown": 0,
    }
    assert set(result["groups"]) == {
        "st-catharines-thorold", "port-colborne", "salaberry-beauharnois-suroit",
        "montreal-south-shore", "kahnawake",
    }
    assert result["bridges"][0]["name"] == "Lakeshore Rd (Bridge 1)"
    assert len(fake.requests) == 5


def test_bridges_status_tool_single_group(host):
    test_host, fake = host
    result = test_host.call_tool("bridges_status", {"group": "kahnawake"})
    assert result["group"] == "kahnawake"
    assert result["bridge_count"] == 2
    assert result["closure_count"] == 0
    assert [bridge["name"] for bridge in result["bridges"]] == [
        "CP Railway Bridge 7A", "CP Railway Bridge 7B",
    ]
    assert result["bridges"][0]["raised_since"] == "16:31"
    assert len(fake.requests) == 1


def test_bridges_status_tool_schema_validation(host):
    test_host, _fake = host
    with pytest.raises(ArgumentError):
        test_host.call_tool("bridges_status", {"group": "k"})  # alias is CLI-only
    with pytest.raises(ArgumentError):
        test_host.call_tool("bridges_status", {"group": "atlantis"})
    with pytest.raises(ArgumentError):
        test_host.call_tool("bridges_status", {"group": 3})
    with pytest.raises(ArgumentError):
        test_host.call_tool("bridges_status", {"refresh": "yes"})
    with pytest.raises(ArgumentError):
        test_host.call_tool("bridges_status", {"unexpected": True})


def test_bridges_closures_tool(host):
    test_host, _fake = host
    result = test_host.call_tool("bridges_closures", {})
    assert result["complete"] is True
    assert result["count"] == 1
    closure = result["closures"][0]
    assert closure["closure_id"] == "16903"
    assert closure["bridge"] == "Queenston St. (Bridge 4)"
    assert closure["group"] == "st-catharines-thorold"
    assert closure["url"] == "https://seaway-greatlakes.com/bridgestatus/detailsclosure/16903"

    empty = test_host.call_tool("bridges_closures", {"group": "port-colborne"})
    assert empty["count"] == 0
    assert empty["closures"] == []
    assert empty["complete"] is True


def test_bridges_closures_tool_schema_validation(host):
    test_host, _fake = host
    with pytest.raises(ArgumentError):
        test_host.call_tool("bridges_closures", {"group": "bogus"})
    with pytest.raises(ArgumentError):
        test_host.call_tool("bridges_closures", {"extra": 1})


def test_bridge_lookup_tool(host):
    test_host, fake = host
    result = test_host.call_tool("bridge_lookup", {"query": "bridge 4"})
    assert result["query"] == "bridge 4"
    assert result["group"] == "all"
    assert result["count"] == 1
    match = result["matches"][0]
    assert match["id"] == "st-catharines-thorold:queenston-st-bridge-4"
    assert match["status"] == "Available"
    assert match["state"] == "available"
    assert len(fake.requests) == 5

    filtered = test_host.call_tool(
        "bridge_lookup", {"query": "cp railway", "group": "kahnawake"}
    )
    assert filtered["count"] == 2
    assert {m["id"] for m in filtered["matches"]} == {
        "kahnawake:cp-railway-bridge-7a", "kahnawake:cp-railway-bridge-7b",
    }

    missing = test_host.call_tool("bridge_lookup", {"query": "not a bridge"})
    assert missing["count"] == 0
    assert missing["matches"] == []


def test_bridge_lookup_tool_blank_query_is_a_tool_error(host):
    test_host, _fake = host
    result = test_host.call_tool("bridge_lookup", {"query": "   "})
    assert isinstance(result, ToolError)
    assert result.details == {"reason": "invalid_arguments"}
    assert "substring" in result.message

    punctuation = test_host.call_tool("bridge_lookup", {"query": "!!!"})
    assert isinstance(punctuation, ToolError)
    assert punctuation.details["reason"] == "invalid_arguments"


def test_bridge_lookup_tool_schema_validation(host):
    test_host, _fake = host
    with pytest.raises(ArgumentError):
        test_host.call_tool("bridge_lookup", {})
    with pytest.raises(ArgumentError):
        test_host.call_tool("bridge_lookup", {"query": "bridge", "group": "sct"})
    with pytest.raises(ArgumentError):
        test_host.call_tool("bridge_lookup", {"query": "bridge", "limit": 2})
    with pytest.raises(ArgumentError):
        test_host.call_tool("bridge_lookup", {"query": 4})
    with pytest.raises(ArgumentError):
        test_host.call_tool("bridge_lookup", {"query": "bridge", "refresh": "no"})


def test_tool_partial_group_failure_marks_incomplete(plugin_module, tmp_path):
    test_host, _fake = make_host(
        plugin_module,
        routes=_routes_with("BridgeK", (503, b"down")),
        tmp_path=tmp_path,
    )
    with test_host:
        status = test_host.call_tool("bridges_status", {})
        closures = test_host.call_tool("bridges_closures", {})
        lookup = test_host.call_tool("bridge_lookup", {"query": "cp railway"})
    for payload in (status, closures, lookup):
        assert isinstance(payload, dict)
        assert payload["complete"] is False
        assert payload["errors"][0]["group"] == "kahnawake"
        assert "seaway-greatlakes.com" not in payload["errors"][0]["message"]
    assert status["bridge_count"] == 13
    assert status["groups"]["kahnawake"]["ok"] is False
    assert closures["count"] == 1
    assert lookup["count"] == 0
    assert lookup["matches"] == []


def test_single_group_fetch_failure_is_a_tool_error(plugin_module, tmp_path):
    test_host, fake = make_host(
        plugin_module,
        routes=[("key=BridgeSCT", (503, b"down"))],
        tmp_path=tmp_path,
    )
    with test_host:
        result = test_host.call_tool("bridges_status", {"group": "st-catharines-thorold"})
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "fetch_failed"
    assert result.details["group"] == "st-catharines-thorold"
    assert "503" in result.message
    assert "seaway-greatlakes.com" not in result.message
    assert all(isinstance(value, (str, int, float, bool)) for value in result.details.values())
    assert len(fake.requests) == 2


def test_all_groups_fetch_failure_is_a_tool_error(plugin_module, tmp_path):
    test_host, fake = make_host(
        plugin_module,
        routes=[(key, (503, b"down")) for key in ALL_KEYS],
        tmp_path=tmp_path,
    )
    with test_host:
        result = test_host.call_tool("bridges_closures", {})
    assert isinstance(result, ToolError)
    assert result.details == {"reason": "fetch_failed"}
    assert "Could not fetch any bridge-status page" in result.message
    assert "seaway-greatlakes.com" not in result.message
    assert len(fake.requests) == 10


# ── CLI ───────────────────────────────────────────────────────────────────────


def test_cli_root_help(host):
    test_host, _fake = host
    result = test_host.run_command("seaway-bridges", [])
    assert result.status == 0
    assert "Usage: eva seaway-bridges status" in result.text
    assert "eva seaway-bridges closures" in result.text
    assert "eva seaway-bridges lookup QUERY" in result.text
    assert "sct, pc, sbs, m, k" in result.text


def test_cli_status_text(host):
    test_host, _fake = host
    result = test_host.run_command("seaway-bridges status", [])
    assert result.status == 0
    text = result.text
    assert "Seaway bridges — 15 bridge(s) in 5 group(s)" in text
    assert "available 10 · raising soon 2 · unavailable 3 · unknown 0" in text
    assert "planned closure notices: 1" in text
    assert "St. Catharines / Thorold [st-catharines-thorold]" in text
    assert "  Lakeshore Rd (Bridge 1) — Available" in text
    assert "  Clarence St. (Bridge 21) — Unavailable (raised since 17:40)" in text
    assert "  Victoria Bridge Downstream — Available (raising soon) · next arrival 17:48" in text
    assert "  St-Louis-de-Gonzague Bridge — Available · No anticipated bridge lifts" in text
    assert "  closure: Queenston St. (Bridge 4) Closure. JAN 6, 2027 - JAN 6, 2027, 09:00 - 16:00." in text
    assert "source: https://seaway-greatlakes.com/bridgestatus/detailsnai?key=BridgeSCT" in text
    assert "cache age 0s" in text


def test_cli_status_group_alias_and_json(host):
    test_host, fake = host
    text_result = test_host.run_command(
        "seaway-bridges status", ["--group", "pc", "--json"]
    )
    assert text_result.status == 0
    parsed = json.loads(text_result.text)
    assert parsed["group"] == "port-colborne"
    assert parsed["bridge_count"] == 3
    assert parsed["groups"]["port-colborne"]["bridge_count"] == 3
    assert len(fake.requests) == 1

    sct = test_host.run_command("seaway-bridges status", ["--group", "sct"])
    assert sct.status == 0
    assert "St. Catharines / Thorold [st-catharines-thorold] — 5 bridge(s) · 1 closure(s)" in sct.text


def test_cli_status_refresh_bypasses_cache(host):
    test_host, fake = host
    test_host.run_command("seaway-bridges status", ["--group", "port-colborne"])
    test_host.run_command("seaway-bridges status", ["--group", "port-colborne"])
    assert len(fake.requests) == 1
    test_host.run_command("seaway-bridges status", ["--group", "port-colborne", "--refresh"])
    assert len(fake.requests) == 2


def test_cli_closures_text_and_json(host):
    test_host, _fake = host
    text_result = test_host.run_command("seaway-bridges closures", [])
    assert text_result.status == 0
    assert "Planned bridge closures — 1 notice(s) in 5 group(s)" in text_result.text
    assert "• Queenston St. (Bridge 4) Closure. JAN 6, 2027 - JAN 6, 2027, 09:00 - 16:00." in text_result.text
    assert "https://seaway-greatlakes.com/bridgestatus/detailsclosure/16903" in text_result.text
    assert "no planned closures posted" in text_result.text

    json_result = test_host.run_command("seaway-bridges closures", ["--json"])
    assert json_result.status == 0
    parsed = json.loads(json_result.text)
    assert parsed["count"] == 1
    assert parsed["closures"][0]["closure_id"] == "16903"

    pc = test_host.run_command("seaway-bridges closures", ["--group", "port-colborne"])
    assert pc.status == 0
    assert "Planned bridge closures — 0 notice(s) in 1 group(s)" in pc.text
    assert "no planned closures posted" in pc.text


def test_cli_lookup_text_and_json(host):
    test_host, _fake = host
    text_result = test_host.run_command("seaway-bridges lookup", ["bridge 4"])
    assert text_result.status == 0
    assert "Bridge lookup 'bridge 4' — 1 match(es)" in text_result.text
    assert "  Queenston St. (Bridge 4) — St. Catharines / Thorold — Available" in text_result.text
    assert "    group: st-catharines-thorold · id: st-catharines-thorold:queenston-st-bridge-4" in text_result.text

    json_result = test_host.run_command(
        "seaway-bridges lookup", ["cp railway", "--group", "kahnawake", "--json"]
    )
    assert json_result.status == 0
    parsed = json.loads(json_result.text)
    assert parsed["count"] == 2
    assert parsed["group"] == "kahnawake"

    missing = test_host.run_command("seaway-bridges lookup", ["nonexistent"])
    assert missing.status == 0
    assert "Bridge lookup 'nonexistent' — 0 match(es)" in missing.text
    assert "No bridge name contains that substring." in missing.text


def test_cli_alias_group_accepted_for_lookup(host):
    test_host, fake = host
    result = test_host.run_command("seaway-bridges lookup", ["lakeshore", "--group", "sct"])
    assert result.status == 0
    assert "Lakeshore Rd (Bridge 1)" in result.text
    assert len(fake.requests) == 1


def test_cli_lookup_blank_query_errors(host):
    test_host, _fake = host
    result = test_host.run_command("seaway-bridges lookup", ["   "])
    assert result.status == 1
    assert result.text.startswith("Error:")
    assert "substring" in result.text


def test_cli_errors_when_pages_cannot_be_fetched(plugin_module, tmp_path):
    test_host, fake = make_host(
        plugin_module,
        routes=[(key, (503, b"down")) for key in ALL_KEYS],
        tmp_path=tmp_path,
    )
    with test_host:
        status = test_host.run_command("seaway-bridges status", [])
        closures = test_host.run_command("seaway-bridges closures", [])
        lookup = test_host.run_command("seaway-bridges lookup", ["bridge"])
    for result in (status, closures, lookup):
        assert result.status == 1
        assert result.text.startswith("Error:")
        assert "seaway-greatlakes.com" not in result.text
    assert "Could not fetch any bridge-status page" in status.text
    assert len(fake.requests) == 30  # 3 commands x 5 groups x 2 attempts
