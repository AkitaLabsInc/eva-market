"""Manifest contract, tool surface, CLI commands and error-reason coverage."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from hermes_sdk.tools import ArgumentError

from conftest import FIXTURES, NOW, ROOT, assert_tool_error, fixture_path, import_fixture, json_response, submodule

BASE = 1798804800


def test_manifest_contract_and_disclosure():
    manifest = yaml.safe_load((ROOT / "plugin.yaml").read_text(encoding="utf-8"))
    assert manifest["name"] == "home-security"
    assert manifest["version"] == "0.1.0"
    assert manifest["author"] == "Akita Labs"
    assert manifest["license"] == "MIT"
    assert manifest["homepage"].endswith("/plugins/home-security")
    assert manifest["manifest_version"] == 2
    assert manifest["requires_hermes"] == ">=1.1.0"
    desc = manifest["description"]
    for phrase in ("SQLite", "plugin data directory", "HTTP", "webhook", "never dials", "no telemetry", "PBKDF2"):
        assert phrase in desc, phrase
    env_names = {item["name"] for item in manifest["optional_env"]}
    assert env_names == {"EVA_HOMESEC_DEVICE_TOKEN", "EVA_HOMESEC_NOTIFY_TOKEN", "EVA_HOMESEC_VOICE_TOKEN"}
    assert all(item.get("password") is True for item in manifest["optional_env"])


def test_manifest_tools_match_plugin_and_toolset(plugin_module):
    manifest = yaml.safe_load((ROOT / "plugin.yaml").read_text(encoding="utf-8"))
    tools = list(plugin_module.plugin.tools)
    assert len(tools) == 16
    assert set(manifest["provides_tools"]) == {tool.name for tool in tools}
    assert len({tool.name for tool in tools}) == 16
    assert all(tool.name.startswith("home_") for tool in tools)
    assert all(tool.toolset == "homesec" for tool in tools)
    assert manifest.get("provides_hooks") == []


def test_readme_exists_and_documents_safety():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for needle in ("Home Security", "Disclosure", "never dials", "PBKDF2", "homesec", "home_import"):
        assert needle in readme
    assert len(readme) > 4000


def test_cli_help_lists_commands(make_host):
    host = make_host()
    result = host.run_command("homesec", [])
    assert result.status == 0
    for command in ("import", "status", "sensors", "arm", "disarm", "panic", "evaluate",
                    "events", "rules", "device", "escalate-plan", "confirm-call", "incident",
                    "report", "users", "schedule-check"):
        assert command in result.text
    assert "never dials" in result.text


def test_cli_import_status_sensors(make_host):
    host = make_host()
    imported = host.run_command("homesec import", [str(fixture_path("site.json")), "--now", NOW])
    assert imported.status == 0
    assert "Imported Maple House" in imported.text
    status = host.run_command("homesec status", ["--now", NOW, "--json"])
    assert status.status == 0
    payload = json.loads(status.text)
    assert payload["configured"] is True
    assert payload["alarm"]["state"] == "idle"
    assert payload["site"]["name"] == "Maple House"
    sensors = host.run_command("homesec sensors", ["--zone", "kitchen", "--json", "--now", NOW])
    assert sensors.status == 0
    data = json.loads(sensors.text)
    assert data["count"] == 3
    assert all(s["zone_id"] == "kitchen" for s in data["sensors"])


def test_cli_arm_evaluate_disarm_flow(make_host):
    host = make_host()
    host.run_command("homesec import", [str(fixture_path("site.json")), "--now", NOW])
    armed = host.run_command("homesec arm", ["away", "--now", "2027-01-01T12:01:00Z"])
    assert armed.status == 0 and "exit delay 5s" in armed.text
    evaluated = host.run_command("homesec evaluate", ["--now", "2027-01-01T12:01:06Z"])
    assert evaluated.status == 0 and "armed" in evaluated.text
    disarmed = host.run_command("homesec disarm", ["--code", "1234", "--now", "2027-01-01T12:02:00Z"])
    assert disarmed.status == 0 and "Disarmed" in disarmed.text
    assert "1234" not in disarmed.text


def test_cli_disarm_requires_code_noninteractive(make_host):
    host = make_host()
    host.run_command("homesec import", [str(fixture_path("site.json")), "--now", NOW])
    result = host.run_command("homesec disarm", ["--now", NOW])
    assert result.status == 1
    assert "code is required" in result.text


def test_cli_ingest_and_events_filters(make_host):
    host = make_host()
    host.run_command("homesec import", [str(fixture_path("site.json")), "--now", NOW])
    ingested = host.run_command("homesec ingest", ["front_door", "--status", "open", "--battery", "77", "--note", "test report", "--now", "2027-01-01T12:00:10Z"])
    assert ingested.status == 0
    assert "sensor_open" in ingested.text
    events = host.run_command("homesec events", ["--kind", "sensor_open", "--json", "--now", "2027-01-01T12:00:11Z"])
    assert events.status == 0
    data = json.loads(events.text)
    assert data["count"] == 1
    assert data["events"][0]["sensor_id"] == "front_door"
    assert data["events"][0]["data"]["note"] == "test report"
    window = host.run_command("homesec events", ["--since", "2027-01-01", "--until", "2027-01-01", "--order", "asc", "--limit", "1", "--json", "--now", "2027-01-01T12:00:12Z"])
    assert window.status == 0
    parsed = json.loads(window.text)
    assert parsed["count"] <= 1 and parsed["filters"]["limit"] == 1


def test_cli_device_command_and_error(make_host):
    host = make_host()
    host.run_command("homesec import", [str(fixture_path("site.json")), "--now", NOW])
    ok = host.run_command("homesec device", ["light_hall", "light_on", "--brightness", "30", "--now", "2027-01-01T12:00:10Z"])
    assert ok.status == 0
    assert "light_hall: light_on -> on (simulated)" in ok.text
    bad = host.run_command("homesec device", ["lock_front", "light_on", "--now", "2027-01-01T12:00:11Z"])
    assert bad.status == 1 and "not valid" in bad.text
    missing = host.run_command("homesec device", ["garage", "on", "--now", "2027-01-01T12:00:12Z"])
    assert missing.status == 1 and "Unknown device" in missing.text


def test_cli_escalate_plan_and_confirm_call(make_host):
    host = make_host()
    host.run_command("homesec import", [str(fixture_path("site.json")), "--now", NOW])
    host.run_command("homesec panic", ["--note", "cli test", "--now", "2027-01-01T12:00:30Z"])
    plan = host.run_command("homesec escalate-plan", ["--json", "--now", "2027-01-01T12:00:31Z"])
    assert plan.status == 0
    data = json.loads(plan.text)
    assert data["dial_number"] == "911"
    token = data["confirm_token"]
    assert token.startswith("CONFIRM-")
    confirmed = host.run_command("homesec confirm-call", [token, "--by", "CLI Operator", "--json", "--now", "2027-01-01T12:00:32Z"])
    assert confirmed.status == 0
    body = json.loads(confirmed.text)
    assert body["status"] == "call_requested" and body["dialled"] is False
    text_plan = host.run_command("homesec escalate-plan", ["--now", "2027-01-01T12:00:33Z"])
    assert text_plan.status == 0
    assert "Confirm token:" in text_plan.text
    assert "never dials emergency services" in text_plan.text.lower()


def test_cli_incident_and_report(make_host):
    host = make_host()
    host.run_command("homesec import", [str(fixture_path("site.json")), "--now", NOW])
    opened = host.run_command("homesec incident", ["open", "--summary", "CLI manual incident", "--severity", "medium", "--now", "2027-01-01T12:00:10Z", "--json"])
    assert opened.status == 0
    inc_id = json.loads(opened.text)["incident"]["incident_id"]
    listed = host.run_command("homesec incident", ["list", "--json", "--now", "2027-01-01T12:00:11Z"])
    assert listed.status == 0 and json.loads(listed.text)["count"] == 1
    closed = host.run_command("homesec incident", ["close", inc_id, "--resolution", "CLI resolved", "--now", "2027-01-01T12:00:12Z"])
    assert closed.status == 0 and "closed" in closed.text
    report = host.run_command("homesec report", ["--json", "--now", "2027-01-01T12:00:13Z"])
    assert report.status == 0
    data = json.loads(report.text)
    assert "Home Security Incident Report" in data["markdown"]
    assert inc_id in data["markdown"]


def test_cli_users_and_schedule_check(make_host):
    host = make_host()
    host.run_command("homesec import", [str(fixture_path("site.json")), "--now", NOW])
    listed = host.run_command("homesec users", ["list", "--json", "--now", NOW])
    assert listed.status == 0
    data = json.loads(listed.text)
    assert data["count"] == 3
    assert "1234" not in listed.text and "hash" not in listed.text.lower()
    added = host.run_command("homesec users", ["add", "frank", "--name", "Frank", "--role", "member", "--code", "8642", "--now", "2027-01-01T12:00:05Z"])
    assert added.status == 0 and "frank" in added.text
    schedules = host.run_command("homesec schedule-check", ["--now", "2027-01-04T04:00:00Z", "--json"])
    assert schedules.status == 0
    sched = json.loads(schedules.text)
    assert sched["due"] == 1 and sched["entries"][0]["schedule_id"] == "night_arm"


def test_cli_rule_add_json_and_error(make_host):
    host = make_host()
    host.run_command("homesec import", [str(fixture_path("site.json")), "--now", NOW])
    bad_json = host.run_command("homesec rule-add", ["{not json}", "--now", NOW])
    assert bad_json.status == 1 and "invalid JSON" in bad_json.text
    payload = json.dumps({"id": "cli_rule", "trigger": {"kind": "sensor_tamper"}, "actions": [{"type": "notify", "target": "json_ops"}]})
    added = host.run_command("homesec rule-add", [payload, "--now", NOW])
    assert added.status == 0 and "cli_rule" in added.text
    listed = host.run_command("homesec rules", ["--json", "--now", NOW])
    assert listed.status == 0
    assert any(r["id"] == "cli_rule" for r in json.loads(listed.text)["rules"])
    disabled = host.run_command("homesec rule", ["disable", "cli_rule", "--now", NOW])
    assert disabled.status == 0 and "disable ok" in disabled.text


def test_cli_unconfigured_errors(make_host):
    host = make_host()
    armed = host.run_command("homesec arm", ["away", "--now", NOW])
    assert armed.status == 1 and "No site configuration" in armed.text
    status = host.run_command("homesec status", ["--now", NOW, "--json"])
    assert status.status == 0
    assert json.loads(status.text)["configured"] is False
    panic = host.run_command("homesec panic", ["--now", NOW])
    assert panic.status == 1 and "No site configuration" in panic.text


def test_tool_status_site_detail_and_full(make_host):
    host = make_host()
    import_fixture(host)
    site = host.call_tool("home_status", {"detail": "site", "now": NOW})
    detail = site["site_detail"]
    assert detail["site"]["name"] == "Maple House"
    assert len(detail["zones"]) == 4
    assert [z["zone_id"] for z in detail["zones"]] == ["front", "perimeter", "interior", "kitchen"]
    alice = next(c for c in detail["contacts"] if c["contact_id"] == "alice")
    assert alice["phone_masked"] == "+1********00"
    assert "+15555550100" not in repr(site)
    assert any(u["user_id"] == "alice" and u["has_duress_code"] for u in detail["users"])
    assert detail["users"][0]["credential_count"] >= 1
    assert detail["rules"]["count"] == 8
    assert detail["authority_gateway_configured"] is True
    assert all("token_env" not in n for n in detail["notifiers"])
    full = host.call_tool("home_status", {"detail": "full", "now": NOW})
    assert len(full["sensors"]) == 6


def test_unconfigured_stateful_tools_return_not_configured(make_host):
    host = make_host()
    for tool, args in (
        ("home_arm", {"mode": "away", "now": NOW}),
        ("home_panic", {"now": NOW}),
        ("home_evaluate", {"now": NOW}),
        ("home_sensors", {"now": NOW}),
        ("home_events", {"now": NOW}),
        ("home_rules", {"now": NOW}),
        ("home_users", {"now": NOW}),
        ("home_schedule_check", {"now": NOW}),
        ("home_report", {"now": NOW}),
    ):
        result = host.call_tool(tool, args)
        assert_tool_error(result, "not_configured")


def test_extra_tool_arguments_are_rejected(make_host):
    host = make_host()
    import_fixture(host)
    with pytest.raises(ArgumentError):
        host.call_tool("home_status", {"bogus": True, "now": NOW})
    with pytest.raises(ArgumentError):
        host.call_tool("home_confirm_authority_call", {"now": NOW})  # confirm_token is required


def test_event_query_date_window_and_pagination(make_host):
    host = make_host()
    import_fixture(host)
    for i in range(3):
        host.call_tool("home_device_command", {"device_id": "light_hall", "command": "light_on" if i % 2 == 0 else "light_off", "now": BASE + 10 + i})
    page = host.call_tool("home_events", {"limit": 2, "order": "asc", "now": BASE + 20})
    assert page["count"] == 2 and page["total"] >= 3 and page["has_more"] is True
    all_events = host.call_tool("home_events", {"limit": 100, "order": "asc", "now": BASE + 21})
    ids = [event["id"] for event in all_events["events"]]
    assert ids == sorted(ids)
    today = host.call_tool("home_events", {"since": "2027-01-01", "until": "2027-01-01", "now": BASE + 22})
    assert today["count"] == all_events["count"]
    bad_window = host.call_tool("home_events", {"since": "2027-01-02", "until": "2027-01-01", "now": BASE + 23})
    assert_tool_error(bad_window, "invalid_input")