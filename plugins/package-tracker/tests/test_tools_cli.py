"""Tool declarations, TestHost calls, CLI output and manifest consistency."""

from __future__ import annotations

import json

import pytest
from hermes_sdk.tools import ArgumentError

from conftest import (
    DIRECT_SECRETS,
    ROOT,
    fixture_json,
    json_response,
    make_host,
)

UPS_NUMBER = "1Z999AA10123456784"
DRAGONFLY_NUMBER = "INTLCMJ012345678"

EXPECTED_OPTIONAL_ENV = [
    "CANADAPOST_CLIENT_ID",
    "CANADAPOST_CLIENT_SECRET",
    "USPS_CLIENT_ID",
    "USPS_CLIENT_SECRET",
    "UPS_CLIENT_ID",
    "UPS_CLIENT_SECRET",
    "FEDEX_CLIENT_ID",
    "FEDEX_CLIENT_SECRET",
    "DHL_API_KEY",
    "TRACKING_API_KEY",
]


def _ups_routes():
    return [
        (
            "POST",
            "onlinetools.ups.com/security/v1/oauth/token",
            json_response(
                {"access_token": "ups-tool-token", "token_type": "Bearer", "expires_in": 3600}
            ),
        ),
        (
            "GET",
            f"/api/track/v1/details/{UPS_NUMBER}",
            json_response(fixture_json("ups_details.json")),
        ),
    ]


# ── declarations & manifest ───────────────────────────────────────────────────


def test_tool_declarations(plugin_module):
    tools = {tool.name: tool for tool in plugin_module.plugin.tools}
    assert set(tools) == {"track_parcel", "track_list", "carrier_list"}
    for tool in tools.values():
        assert tool.toolset == "parcels"
    assert "Track one parcel" in tools["track_parcel"].description
    assert "1-10 tracking numbers" in tools["track_list"].description
    assert "TRACKING_API_KEY" in tools["carrier_list"].description

    cli_names = {
        ext.name
        for ext in plugin_module.plugin.extensions
        if ext.__class__.__name__ == "CliCommand"
    }
    assert {
        "package-tracker",
        "package-tracker track",
        "package-tracker list",
        "package-tracker carriers",
    } <= cli_names


def test_manifest_optional_env_and_manifest_contract():
    from ruamel.yaml import YAML

    manifest = YAML(typ="safe").load((ROOT / "plugin.yaml").read_text(encoding="utf-8"))
    assert manifest["name"] == "package-tracker"
    assert manifest["version"] == "0.1.0"
    assert manifest["author"] == "Akita Labs"
    assert manifest["license"] == "MIT"
    assert manifest["requires_hermes"] == ">=1.1.0"
    assert manifest["provides_tools"] == ["carrier_list", "track_list", "track_parcel"]
    assert manifest["provides_hooks"] == []
    assert manifest["provides_middleware"] == []
    assert manifest.get("requires_env") in (None, [])
    assert [entry["name"] for entry in manifest["optional_env"]] == EXPECTED_OPTIONAL_ENV
    for entry in manifest["optional_env"]:
        assert entry["description"]
        assert entry["prompt"]
        if entry["name"].endswith(("SECRET", "API_KEY")):
            assert entry["password"] is True
    schema = manifest["config_schema"]
    assert schema["cache_ttl_seconds"]["default"] == 300
    assert schema["request_timeout_seconds"]["default"] == 20
    assert schema["aggregator_timeout_seconds"]["default"] == 65
    description = manifest["description"]
    for needle in (
        "CANADAPOST_CLIENT_ID",
        "USPS_CLIENT_ID",
        "UPS_CLIENT_ID",
        "FEDEX_CLIENT_ID",
        "DHL_API_KEY",
        "TRACKING_API_KEY",
        "shipmenttrackingapi.com",
        "dragonflyshipping.ca",
        "no subprocesses",
    ):
        assert needle in description


# ── tools through TestHost ────────────────────────────────────────────────────


def test_track_parcel_tool_success(plugin_module, tmp_path):
    host, fake = make_host(
        plugin_module,
        tmp_path,
        routes=_ups_routes(),
        secrets=DIRECT_SECRETS,
    )
    with host:
        result = host.call_tool("track_parcel", {"number": UPS_NUMBER})

    assert result["ok"] is True
    assert result["carrier"] == "ups"
    assert result["status"] == "delivered"
    assert result["event_count"] == 2
    assert result["source"] == "direct"
    assert str(result["fetched_at"]).endswith("Z")
    assert len(fake.requests) == 2


def test_track_parcel_tool_not_configured_is_tool_error(plugin_module, tmp_path):
    host, fake = make_host(plugin_module, tmp_path, routes=[], secrets={})
    with host:
        result = host.call_tool("track_parcel", {"number": UPS_NUMBER})

    assert result.__class__.__name__ == "ToolError"
    assert result.details["reason"] == "not_configured"
    assert result.details["carrier"] == "ups"
    assert "UPS_CLIENT_ID" in result.message
    assert "UPS_CLIENT_SECRET" in result.message
    assert fake.requests == []


def test_track_parcel_tool_unknown_carrier_and_schema_validation(plugin_module, tmp_path):
    host, _ = make_host(plugin_module, tmp_path, routes=[], secrets={})
    with host:
        result = host.call_tool("track_parcel", {"number": "12345678901234567890"})
        assert result.__class__.__name__ == "ToolError"
        assert result.details["reason"] == "carrier_unknown"

        with pytest.raises(ArgumentError):
            host.call_tool("track_parcel", {"number": ""})
        with pytest.raises(ArgumentError):
            host.call_tool("track_parcel", {"number": UPS_NUMBER, "extra": "nope"})


def test_track_list_tool_mixed_results(plugin_module, tmp_path):
    routes = [
        (
            "GET",
            f"dragonflyshipping.ca/cfworker/v3/tracking/{DRAGONFLY_NUMBER}/",
            json_response(fixture_json("dragonfly_found.json")),
        )
    ]
    host, _ = make_host(plugin_module, tmp_path, routes=routes, secrets={})
    with host:
        result = host.call_tool(
            "track_list", {"numbers": [DRAGONFLY_NUMBER, "ABC123"]}
        )

    assert result["ok"] is False
    assert result["count"] == 2
    assert result["succeeded"] == 1
    assert result["failed"] == 1
    assert result["results"][0]["status"] == "delivered"
    assert result["results"][1]["error"]["reason"] == "carrier_unknown"


def test_track_list_tool_rejects_too_many_numbers(plugin_module, tmp_path):
    host, _ = make_host(plugin_module, tmp_path, routes=[], secrets={})
    with host:
        with pytest.raises(ArgumentError):
            host.call_tool("track_list", {"numbers": [UPS_NUMBER] * 11})


def test_carrier_list_tool_reports_status_without_network(plugin_module, tmp_path):
    host, fake = make_host(plugin_module, tmp_path, routes=[], secrets={})
    with host:
        result = host.call_tool("carrier_list", {})

    assert result["count"] == 6
    assert result["aggregator"]["configured"] is False
    rows = {row["id"]: row for row in result["carriers"]}
    assert rows["usps"]["available"] is False
    assert rows["dragonfly"]["available"] is True
    assert fake.requests == []


# ── CLI ───────────────────────────────────────────────────────────────────────


def test_cli_root_help(plugin_module, tmp_path):
    host, _ = make_host(plugin_module, tmp_path, routes=[], secrets={})
    with host:
        result = host.run_command("package-tracker", [])
    assert result.status == 0
    assert "package-tracker track" in result.text
    assert "TRACKING_API_KEY" in result.text


def test_cli_track_json_and_human_output(plugin_module, tmp_path):
    host, fake = make_host(
        plugin_module, tmp_path, routes=_ups_routes(), secrets=DIRECT_SECRETS
    )
    with host:
        as_json = host.run_command("package-tracker track", [UPS_NUMBER, "--json"])
        assert as_json.status == 0
        payload = json.loads(as_json.text)
        assert payload["carrier"] == "ups"
        assert payload["status"] == "delivered"
        assert payload["events"][0]["status"] == "delivered"

        human = host.run_command("package-tracker track", [UPS_NUMBER, "--refresh"])
        assert human.status == 0
        assert "UPS · 1Z999AA10123456784" in human.text
        assert "status: delivered — Delivered" in human.text
        assert "events, newest first" in human.text
        assert "source: ups (direct)" in human.text
    assert len(fake.calls("details")) == 2  # --json cached; --refresh fetched again


def test_cli_track_missing_credentials_exits_one(plugin_module, tmp_path):
    host, _ = make_host(plugin_module, tmp_path, routes=[], secrets={})
    with host:
        result = host.run_command("package-tracker track", [UPS_NUMBER])
    assert result.status == 1
    assert "UPS_CLIENT_ID" in result.text
    assert "not configured" in result.text


def test_cli_list_parses_multiple_numbers(plugin_module, tmp_path):
    routes = [
        (
            "POST",
            "api.shipmenttrackingapi.com/v1/track",
            json_response(fixture_json("aggregator_track.json")),
        )
    ]
    host, _ = make_host(
        plugin_module,
        tmp_path,
        routes=routes,
        secrets={"TRACKING_API_KEY": "sta_test_key"},
    )
    with host:
        result = host.run_command("package-tracker list", [f"{UPS_NUMBER},ABC123"])
        assert result.status == 0
        assert "2 number(s)" in result.text
        assert "1 succeeded, 1 failed" in result.text
        assert "carrier_unknown" in result.text

        as_json = host.run_command(
            "package-tracker list", [f"{UPS_NUMBER},ABC123", "--json"]
        )
        payload = json.loads(as_json.text)
        assert payload["succeeded"] == 1
        assert payload["failed"] == 1


def test_cli_carriers_json(plugin_module, tmp_path):
    host, fake = make_host(plugin_module, tmp_path, routes=[], secrets={})
    with host:
        result = host.run_command("package-tracker carriers", ["--json"])
    assert result.status == 0
    payload = json.loads(result.text)
    assert payload["count"] == 6
    assert payload["aggregator"]["configured"] is False
    assert fake.requests == []


def test_cli_carriers_table(plugin_module, tmp_path):
    host, _ = make_host(plugin_module, tmp_path, routes=[], secrets={})
    with host:
        result = host.run_command("package-tracker carriers", [])
    assert result.status == 0
    assert "CARRIER" in result.text
    assert "dragonfly" in result.text
    assert "shipmenttrackingapi.com" in result.text
