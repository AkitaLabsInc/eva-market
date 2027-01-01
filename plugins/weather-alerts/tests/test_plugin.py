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
    ECCC_ITEMS,
    NWS_ACTIVE,
    NWS_ALERTS,
    PLUGIN_ID,
    ROOT,
    fixture_json,
    json_response,
)

TOOL_NAMES = ["alerts_active", "alert_detail", "alerts_for_point"]
SOURCE_FILES = ["__init__.py", "tools.py", "alerts_service.py", "transport.py"]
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


def test_plugin_declares_three_weather_alert_tools(plugin_module):
    plugin = plugin_module.plugin
    assert isinstance(plugin, Plugin)
    assert [tool.name for tool in plugin.tools] == TOOL_NAMES
    assert {tool.toolset for tool in plugin.tools} == {"weather-alerts"}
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

    active = schemas["alerts_active"]["parameters"]
    assert set(active["properties"]) == {"area", "severity", "limit"}
    assert active["required"] == ["area"]
    assert active["additionalProperties"] is False

    detail = schemas["alert_detail"]["parameters"]
    assert set(detail["properties"]) == {"id"}
    assert detail["required"] == ["id"]

    point = schemas["alerts_for_point"]["parameters"]
    assert set(point["properties"]) == {"lat", "lon"}
    assert sorted(point["required"]) == ["lat", "lon"]


def test_tool_docstrings_document_shapes_and_disclosure(plugin_module):
    descriptions = {tool.name: tool.description for tool in plugin_module.plugin.tools}

    active = descriptions["alerts_active"]
    assert "severity_basis" in active
    assert "excluded_inactive" in active
    assert "400 characters" in active
    assert "not official advice" in active

    detail = descriptions["alert_detail"]
    assert "description_truncated" in detail
    assert "not_found" in detail
    assert "risk_colour" in detail
    assert "ended" in detail

    point = descriptions["alerts_for_point"]
    assert "sources_queried" in point
    assert "errors" in point
    assert "point=lat,lon" in point
    assert "400" in point


# ── manifest ───────────────────────────────────────────────────────────────────


def test_manifest_fields_match_the_requested_metadata():
    assert _field("name") == "weather-alerts"
    assert _field("label") == "Weather Alerts"
    assert _field("version") == "0.1.0"
    assert _field("author") == "Akita Labs"
    assert _field("license") == "MIT"
    assert _field("manifest_version") == "2"
    assert _field("kind") == "standalone"
    assert _field("requires_hermes") == ">=1.1.0"
    assert _field("homepage") == (
        "https://github.com/AkitaLabsInc/eva-market/tree/main/plugins/weather-alerts"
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
        "api.weather.gov",
        "api.weather.gc.ca",
        "user-agent",
        "toolset weather-alerts: alerts_active, alert_detail, alerts_for_point",
        "severity_basis='derived'",
        "warning=severe, watch=moderate",
        "no api key",
        "no files are written, no cache, database, telemetry, subprocesses",
        "public and may lag",
        "not official advice",
        "life-safety decisions follow local emergency officials",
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


def test_host_alerts_active_returns_json_serializable_summaries(make_host):
    ak = fixture_json("nws_active_ak.json")
    host, http = make_host(routes=[("GET", NWS_ACTIVE + "?area=AK", json_response(ak))])

    result = host.call_tool("alerts_active", {"area": "AK"})

    assert isinstance(result, dict)
    assert result["source"] == "nws" and result["total"] == 4 and result["count"] == 4
    assert [alert["severity"] for alert in result["alerts"]] == [
        "extreme",
        "severe",
        "severe",
        "moderate",
    ]
    assert json.loads(json.dumps(result)) == result
    headers = {k.lower(): v for k, v in http.requests[0]["headers"].items()}
    assert headers["user-agent"].startswith("EvaWeatherAlerts/0.1")


def test_host_alerts_active_eccc_and_severity_filter(make_host):
    on = fixture_json("eccc_province_on.json")
    host, _ = make_host(routes=[("GET", ECCC_ITEMS, json_response(on))])

    result = host.call_tool("alerts_active", {"area": "on", "severity": "minor", "limit": 5})

    assert result["source"] == "eccc" and result["count"] == 1
    alert = result["alerts"][0]
    assert alert["source"] == "eccc"
    assert alert["severity"] == "minor" and alert["severity_basis"] == "derived"
    assert alert["status"] == "continued"


def test_host_alerts_active_maps_invalid_values_to_tool_errors(make_host):
    host, http = make_host()

    area = host.call_tool("alerts_active", {"area": "ZZ"})
    assert isinstance(area, ToolError)
    assert area.details == {"reason": "invalid_arguments"}
    assert "Unknown area code" in area.message

    severity = host.call_tool("alerts_active", {"area": "NY", "severity": "catastrophic"})
    assert isinstance(severity, ToolError)
    assert severity.details == {"reason": "invalid_arguments"}
    assert "Unknown severity" in severity.message

    assert http.requests == []


@pytest.mark.parametrize(
    "arguments",
    [
        {},
        {"area": "AK", "limit": 0},
        {"area": "AK", "limit": 101},
        {"area": "AK", "extra": "nope"},
        {"area": "AK", "severity": ["severe"]},
    ],
)
def test_host_alerts_active_argument_validation_raises(arguments, make_host):
    host, _ = make_host()
    with pytest.raises(ArgumentError):
        host.call_tool("alerts_active", arguments)


def test_host_alerts_active_maps_rate_limit_and_upstream_errors(make_host):
    host, http = make_host(
        routes=[("GET", NWS_ACTIVE, json_response({"detail": "slow down"}, status=429))]
    )
    result = host.call_tool("alerts_active", {"area": "NY"})
    assert isinstance(result, ToolError)
    assert result.details == {"reason": "rate_limit"}
    assert "HTTP 429" in result.message
    assert len(http.requests) == 2  # one retry before giving up


def test_host_alert_detail_returns_full_record_and_not_found(make_host):
    detail = fixture_json("nws_alert_detail.json")
    props = detail["properties"]
    host, http = make_host(routes=[("GET", NWS_ALERTS, json_response(detail))])

    result = host.call_tool("alert_detail", {"id": props["id"]})

    assert result["fetched_at"].endswith("Z")
    assert result["alert"]["id"] == props["id"]
    assert result["alert"]["description"] == props["description"]
    assert result["alert"]["instruction"] == props["instruction"]
    assert result["alert"]["description_truncated"] is False
    assert http.requests[0]["path"] == f"/alerts/{props['id']}"

    missing_host, _ = make_host(
        routes=[("GET", NWS_ALERTS, json_response({"detail": "missing"}, status=404))]
    )
    missing = missing_host.call_tool("alert_detail", {"id": props["id"]})
    assert isinstance(missing, ToolError)
    assert missing.details == {"reason": "not_found"}
    assert "expired" in missing.message


def test_host_alert_detail_rejects_foreign_urls_locally(make_host):
    host, http = make_host()
    result = host.call_tool("alert_detail", {"id": "https://evil.example/alerts/urn:oid:abc"})
    assert isinstance(result, ToolError)
    assert result.details == {"reason": "invalid_arguments"}
    assert http.requests == []


def test_host_alerts_for_point_merges_feeds_and_reports_errors(make_host):
    point = fixture_json("nws_point_socal.json")
    empty = fixture_json("eccc_province_empty.json")
    host, http = make_host(
        routes=[
            ("GET", "point=40.71,-74.01", json_response(point)),
            ("GET", "bbox=", json_response(empty)),
        ]
    )

    result = host.call_tool("alerts_for_point", {"lat": 40.71, "lon": -74.01})

    assert result["count"] == 3
    assert [alert["event"] for alert in result["alerts"]] == [
        "Flash Flood Warning",
        "Flood Watch",
        "Wind Advisory",
    ]
    assert result["sources_queried"] == ["nws", "eccc"]
    assert result["errors"] == {}
    assert len(http.requests) == 2


def test_host_alerts_for_point_validation_and_upstream_error(make_host):
    host, http = make_host()
    with pytest.raises(ArgumentError):
        host.call_tool("alerts_for_point", {"lat": 91, "lon": 0})
    with pytest.raises(ArgumentError):
        host.call_tool("alerts_for_point", {"lat": 0})

    failing_host, _ = make_host(
        routes=[
            ("GET", "point=40.71,-74.01", json_response({"error": "down"}, status=500)),
            ("GET", "bbox=", json_response({"error": "down"}, status=500)),
        ]
    )
    result = failing_host.call_tool("alerts_for_point", {"lat": 40.71, "lon": -74.01})
    assert isinstance(result, ToolError)
    assert result.details == {"reason": "upstream"}
    assert "Could not fetch weather alerts" in result.message
    assert http.requests == []
