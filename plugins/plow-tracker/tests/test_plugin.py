"""Offline SDK registration, manifest, import-policy and TestHost tests."""

from __future__ import annotations

import ast
import json
import re

import pytest
from hermes_sdk import Plugin, ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from conftest import (
    CONFIG_FRAGMENT,
    DISCOVERY_FRAGMENT,
    EQUIPMENT_FRAGMENT,
    GEOJSON_FRAGMENT,
    PLUGIN_ID,
    ROOT,
    fixture_json,
    json_response,
    standard_routes,
)

TOOL_NAMES = ["plows_status", "plows_roads", "plows_summary"]
SOURCE_FILES = ["__init__.py", "tools.py", "service.py", "transport.py"]
ALLOWED_IMPORT_ROOTS = {
    "__future__",
    "hermes_sdk",
    "pydantic",
    "logging",
    "math",
    "re",
    "time",
    "datetime",
    "typing",
    "urllib",
    "ipaddress",
    "json",
    "socket",
    "unicodedata",
}


def _manifest_text() -> str:
    return (ROOT / "plugin.yaml").read_text(encoding="utf-8")


def _field(name: str) -> str:
    match = re.search(rf"(?m)^{re.escape(name)}:[ \t]*(.+)$", _manifest_text())
    assert match, f"plugin.yaml is missing {name}"
    return match.group(1).strip().strip('"').strip("'")


def _normalized_manifest() -> str:
    return " ".join(_manifest_text().lower().split())


# ── SDK declarations ───────────────────────────────────────────────────────────


def test_plugin_declares_three_plow_tools(plugin_module):
    plugin = plugin_module.plugin
    assert isinstance(plugin, Plugin)
    assert [tool.name for tool in plugin.tools] == TOOL_NAMES
    assert {tool.toolset for tool in plugin.tools} == {"plows"}
    assert all(tool.summary for tool in plugin.tools)
    assert plugin.declarations() == {
        "provides_tools": sorted(TOOL_NAMES),
        "provides_middleware": [],
        "provides_hooks": [],
    }
    assert plugin.subscriptions == ()
    assert plugin.wrappers == ()
    assert plugin.endpoints == ()
    assert plugin.providers == ()
    assert plugin.provider_factories == ()
    assert plugin.model_factories == ()
    assert plugin.speech_factories == ()
    assert plugin.platforms == ()
    assert plugin.initializer is None


def test_tool_parameter_schemas_match_the_documented_inputs(plugin_module):
    schemas = {tool.name: tool.schema for tool in plugin_module.plugin.tools}

    status = schemas["plows_status"]["parameters"]
    assert set(status["properties"]) == {"refresh"}
    assert status.get("required", []) == []
    assert status["additionalProperties"] is False

    roads = schemas["plows_roads"]["parameters"]
    assert set(roads["properties"]) == {"street", "status", "layer", "limit", "refresh"}
    assert roads.get("required", []) == []
    assert roads["additionalProperties"] is False
    assert roads["properties"]["limit"]["default"] == 50
    assert roads["properties"]["limit"]["maximum"] == 500
    assert roads["properties"]["limit"]["minimum"] == 1

    summary = schemas["plows_summary"]["parameters"]
    assert set(summary["properties"]) == {"refresh"}
    assert summary.get("required", []) == []


def test_tool_docstrings_document_shapes_and_honesty(plugin_module):
    descriptions = {tool.name: tool.description for tool in plugin_module.plugin.tools}

    status = descriptions["plows_status"]
    assert "generation_time" in status
    assert "generation_age_seconds" in status
    assert "plow_count" in status
    assert "no plow positions are being reported" in status.lower()
    assert "pilot service" in status
    assert "15 minutes" in status
    assert "48 hours" in status

    roads = descriptions["plows_roads"]
    assert "segment_count" in roads
    assert "state_category" in roads
    assert "matched_streets" in roads
    assert "truncated" in roads
    assert "ignored_features" in roads
    assert "not an error" in roads

    summary = descriptions["plows_summary"]
    assert "by_state_category" in summary
    assert "service entries" in summary
    assert "plows_generation_time" in summary
    assert "informational only" in summary.lower()


# ── manifest ───────────────────────────────────────────────────────────────────


def test_manifest_fields_match_the_requested_metadata():
    assert _field("name") == "plow-tracker"
    assert _field("label") == "Plow Tracker"
    assert _field("version") == "0.1.0"
    assert _field("author") == "Akita Labs"
    assert _field("license") == "MIT"
    assert _field("manifest_version") == "2"
    assert _field("kind") == "standalone"
    assert _field("requires_hermes") == ">=1.1.0"
    assert _field("homepage") == (
        "https://github.com/AkitaLabsInc/eva-market/tree/main/plugins/plow-tracker"
    )


def test_manifest_declares_exactly_the_registered_tools():
    text = _manifest_text()
    block = re.search(r"(?m)^provides_tools:\n((?:[ \t]+-[ \t]+[^\n]*\n)+)", text)
    assert block, "provides_tools block is missing"
    declared = re.findall(r"-\s+(\S+)", block.group(1))
    assert sorted(declared) == sorted(TOOL_NAMES)
    assert "provides_hooks: []" in text
    assert "provides_middleware: []" in text


def test_manifest_discloses_sources_limits_and_no_side_effects():
    normalized = _normalized_manifest()
    for phrase in (
        "notl.focus511.com/ajax/pfp_handler",
        "/2235/portal-config-135.json",
        "/2235/portal-geojson-135.json",
        "/2235/portal-equipment-135.json",
        "cie_no=2235",
        "portal_id=135",
        "toolset plows",
        "plows_status",
        "plows_roads",
        "plows_summary",
        "default 120 s, 0 disables",
        "stale=true",
        "pilot service",
        "15 minutes",
        "48 hours",
        "no api key",
        "no subprocesses",
        "not official advice",
        "nothing is written outside plugin state",
    ):
        assert phrase in normalized, f"description is missing disclosure: {phrase!r}"
    assert "requires_env:" not in _manifest_text()
    assert "optional_env:" not in _manifest_text()


def test_plugin_source_imports_only_the_public_sdk_and_relative_modules():
    for name in SOURCE_FILES:
        source = (ROOT / name).read_text(encoding="utf-8")
        tree = ast.parse(source, filename=name)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                roots = [alias.name.split(".")[0] for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    continue  # relative import of our own modules
                roots = [(node.module or "").split(".")[0]]
            else:
                continue
            unexpected = [root for root in roots if root not in ALLOWED_IMPORT_ROOTS]
            assert not unexpected, f"{name} imports non-SDK modules: {unexpected}"


# ── TestHost (real SDK tool path) ──────────────────────────────────────────────


def test_testhost_loads_plugin_offline(plugin_module, tmp_path):
    host = TestHost(
        plugin_module.plugin,
        services=FakeServices(profile_home=tmp_path, profile="default"),
        plugin_id=PLUGIN_ID,
    )
    with host:
        assert not host.disposed
        assert host.echoed == []
        assert isinstance(plugin_module.plugin, Plugin)
    assert host.disposed


def test_host_plows_status_returns_empty_positions_and_sequence(make_host):
    host, http = make_host()

    result = host.call_tool("plows_status", {})

    assert isinstance(result, dict)
    assert result["source"] == (
        "Town of Niagara-on-the-Lake Snow Plow Tracker (Telus FOCUS)"
    )
    assert result["city"] == "Town of Niagara-on-the-Lake"
    assert result["portal"] == {"cie_no": 2235, "portal_id": 135}
    assert result["portal_url"] == "https://notl.focus511.com/"
    assert result["fetched_at"].endswith("Z")
    assert result["cached"] is False and result["stale"] is False
    assert result["cache_age_seconds"] == 0
    assert result["cache_ttl_seconds"] == 120
    assert result["disclaimer_url"] == (
        "https://www.notl.com/town-services/roads-infrastructure/snow-procedures"
    )
    assert result["generation_time"] == "2027-01-01T22:55:40Z"
    assert isinstance(result["generation_age_seconds"], int)
    assert result["generation_interval_minutes"] == 5
    assert result["positions_enabled"] is True
    assert result["active"] is False
    assert result["plow_count"] == 0
    assert result["plows"] == []
    assert result["ignored_features"] == 0
    assert json.loads(json.dumps(result)) == result

    assert [request["method"] for request in http.requests] == [
        "POST",
        "GET",
        "GET",
        "GET",
    ]
    assert http.requests[0]["url"] == "https://notl.focus511.com/ajax/pfp_handler"
    assert http.requests[0]["content"] == b""
    assert http.requests[1]["path"] == "/2235/portal-config-135.json"
    assert http.requests[2]["path"] == "/2235/portal-geojson-135.json"
    assert http.requests[3]["path"] == "/2235/portal-equipment-135.json"
    headers = {k.lower(): v for k, v in http.requests[0]["headers"].items()}
    assert headers["user-agent"].startswith("EvaPlowTracker/0.1")
    assert "github.com/AkitaLabsInc/eva-market" in headers["user-agent"]
    assert "application/json" in headers["accept"]


def test_host_plows_roads_filters_by_street_name(make_host):
    host, _ = make_host()

    result = host.call_tool("plows_roads", {"street": "king"})

    assert result["street_query"] == "king"
    assert result["total_streets"] == 353
    assert result["matched_streets"] == 1
    assert result["count"] == 1
    assert result["truncated"] is False
    street = result["streets"][0]
    assert street["street"] == "King Street"
    assert street["street_key"] == "king street"
    assert street["segment_count"] == 40
    assert street["name_variants"] == ["KING STREET", "King Street"]
    assert len(street["services"]) == 5
    first = street["services"][0]
    assert first == {
        "layer": "Sidewalks",
        "operation": "Plowing",
        "level_of_service": "Sidewalk",
        "state": "No Recent Servicing",
        "state_category": "no_recent_service",
        "segments": 20,
        "layer_id": "layer_82",
        "operation_id": "operation_258",
        "level_of_service_id": "level_of_service_970",
        "state_id": "state_868",
    }


def test_host_plows_summary_returns_real_aggregates(make_host):
    host, _ = make_host()

    result = host.call_tool("plows_summary", {})

    assert result["plows"] == {
        "active": False,
        "count": 0,
        "positions_enabled": True,
    }
    assert result["streets"]["total"] == 353
    assert result["streets"]["segments"] == 2073
    assert [row["layer"] for row in result["streets"]["by_layer"]] == [
        "Sidewalks",
        "Streets",
    ]
    assert result["services"]["total"] == 3493
    assert result["services"]["by_state_category"] == {
        "serviced": 0,
        "no_recent_service": 2441,
        "not_maintained": 1052,
        "unknown": 0,
    }
    assert result["ignored_features"] == {"roads": 0, "plows": 0}
    assert result["generation_time"] == "2027-01-01T22:55:40Z"
    assert result["plows_generation_time"] == "2027-01-01T22:55:40Z"
    assert isinstance(result["generation_age_seconds"], int)
    assert isinstance(result["plows_generation_age_seconds"], int)


def test_host_maps_upstream_http_errors_to_fetch_failed(make_host):
    host, http = make_host(
        routes=[
            (
                "POST",
                DISCOVERY_FRAGMENT,
                json_response({"message": "portal down"}, status=503),
            )
        ]
    )
    result = host.call_tool("plows_status", {})
    assert isinstance(result, ToolError)
    assert result.details == {"reason": "fetch_failed"}
    assert "HTTP 503" in result.message
    assert "portal down" in result.message
    assert len(http.requests) == 2  # one retry before giving up


def test_host_maps_disabled_portal_to_tool_error(make_host):
    handler = fixture_json("pfp_handler.json")
    handler["config"]["is_enabled"] = False
    host, http = make_host(routes=[("POST", DISCOVERY_FRAGMENT, json_response(handler))])

    result = host.call_tool("plows_summary", {})

    assert isinstance(result, ToolError)
    assert result.details == {"reason": "portal_unavailable"}
    assert "disabled" in result.message
    assert len(http.requests) == 1


def test_host_maps_bad_discovery_payload_to_tool_error(make_host):
    host, _ = make_host(
        routes=[("POST", DISCOVERY_FRAGMENT, json_response({"mStatus": "ok"}))]
    )
    result = host.call_tool("plows_status", {})
    assert isinstance(result, ToolError)
    assert result.details == {"reason": "bad_upstream_response"}
    assert "config object" in result.message


@pytest.mark.parametrize(
    "arguments",
    [
        {"limit": 0},
        {"limit": 501},
        {"limit": "10"},
        {"extra": "nope"},
        {"street": 42},
        {"status": ["Not Town"]},
    ],
)
def test_host_plows_roads_argument_validation_raises(arguments, make_host):
    host, http = make_host()
    with pytest.raises(ArgumentError):
        host.call_tool("plows_roads", arguments)
    assert http.requests == []


@pytest.mark.parametrize(
    "tool,arguments",
    [
        ("plows_status", {"extra": True}),
        ("plows_summary", {"refresh": "yes"}),
        ("plows_status", {"refresh": None}),
    ],
)
def test_host_status_and_summary_reject_bad_arguments(tool, arguments, make_host):
    host, http = make_host()
    with pytest.raises(ArgumentError):
        host.call_tool(tool, arguments)
    assert http.requests == []


def test_host_invalid_request_does_not_fetch(make_host):
    host, http = make_host()
    with pytest.raises(ArgumentError):
        host.call_tool("plows_roads", {"limit": 0})
    assert http.requests == []


@pytest.mark.parametrize("fragment", [CONFIG_FRAGMENT, GEOJSON_FRAGMENT, EQUIPMENT_FRAGMENT])
def test_host_maps_empty_or_non_json_files_to_bad_upstream(fragment, make_host):
    routes = standard_routes()
    routes = [
        (method, target, "not json at all" if target == fragment else payload)
        for method, target, payload in routes
    ]
    host, _ = make_host(routes=routes)
    result = host.call_tool("plows_status", {})
    assert isinstance(result, ToolError)
    assert result.details == {"reason": "bad_upstream_response"}
    assert "not valid JSON" in result.message
