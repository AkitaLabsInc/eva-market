"""Importing and validating the site configuration."""

from __future__ import annotations

import copy
import json

import pytest

from conftest import NOW, SITE, import_site, write_config
from hermes_sdk import ToolError
from hermes_sdk.testing import FakePolicy


def test_import_json_summary_and_site_dashboard(host, tmp_path):
    result = import_site(host, tmp_path)
    assert result["imported"] is True
    assert result["site"] == "Harbour House"
    assert result["timezone"] == "America/Toronto"
    assert result["doors"] == 4 and result["schedules"] == 2 and result["badges"] == 11
    assert result["keyholders"] == 2 and result["muster_points"] == 2 and result["rules"] == 3
    assert result["revision"] == 1
    assert result["dial_plan"]["emergency"] == "911"

    overview = host.call_tool("office_site", {})
    assert overview["configured"] is True
    assert overview["site"]["name"] == "Harbour House"
    assert overview["site"]["country"] == "CA"
    assert overview["mode"]["name"] == "normal"
    assert overview["doors"]["total"] == 4 and overview["doors"]["unlocked"] == []
    assert overview["badges"] == {"total": 11, "active": 8, "suspended": 1, "lost": 1, "revoked": 1, "expired": 1}
    assert overview["presence"]["total"] == 0
    assert overview["open_incidents"] == 0 and overview["active_alarms"] == []
    assert overview["device_driver"] == "simulated"
    assert overview["config"]["revision"] == 1
    assert [kh["name"] for kh in overview["keyholders"]] == ["Kathy Keyholder", "Karl Keyholder"]
    assert overview["escalation_timers"]["keyholder_ack_seconds"] == 30


def test_import_event_is_logged(host, tmp_path):
    import_site(host, tmp_path)
    events = host.call_tool("office_events", {"kind": "config_imported", "limit": 10})
    assert events["count"] == 1
    detail = events["events"][0]["detail"]
    assert detail["site"] == "Harbour House" and detail["doors"] == 4 and detail["revision"] == 1


def test_reimport_preserves_runtime_badge_status_override(host, tmp_path):
    import_site(host, tmp_path)
    changed = host.call_tool("office_presence", {
        "action": "badge_status", "badge": "B-1001", "status": "lost", "now": NOW,
    })
    assert changed["changed"] is True and changed["previous"] == "active"
    again = import_site(host, tmp_path, now="2027-01-04T10:00:00Z")
    assert again["revision"] == 2
    badges = host.call_tool("office_presence", {"action": "badges", "now": NOW})
    alice = next(item for item in badges["badges"] if item["id"] == "B-1001")
    assert alice["status"] == "lost" and alice["base_status"] == "active"


def test_import_yaml_config(host, tmp_path):
    pytest.importorskip("yaml")
    result = import_site(host, tmp_path, name="site.yaml")
    assert result["imported"] is True and result["doors"] == 4 and result["badges"] == 11


def test_import_respects_eva_read_policy(make_host, tmp_path):
    path = write_config(tmp_path)
    host = make_host(policy=FakePolicy(denied_reads={str(path)}))
    result = host.call_tool("office_import", {"path": str(path), "now": NOW})
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "read_denied"


def test_import_missing_file(host, tmp_path):
    result = host.call_tool("office_import", {"path": str(tmp_path / "nope.json"), "now": NOW})
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "config_missing"


def test_import_invalid_schedule_reference(host, tmp_path):
    bad = copy.deepcopy(SITE)
    bad["doors"][0]["access"]["schedules"] = ["night_shift"]
    path = write_config(tmp_path, bad, "bad.json")
    result = host.call_tool("office_import", {"path": str(path), "now": NOW})
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "invalid_config"
    assert "night_shift" in result.message


def test_import_invalid_json(host, tmp_path):
    path = tmp_path / "broken.json"
    path.write_text("{not json", encoding="utf-8")
    result = host.call_tool("office_import", {"path": str(path), "now": NOW})
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "invalid_config"


def test_unconfigured_plugin_degrades_gracefully(host):
    overview = host.call_tool("office_site", {})
    assert overview["configured"] is False
    assert "office_import" in overview["hint"]
    doors = host.call_tool("office_doors", {})
    assert isinstance(doors, ToolError)
    assert doors.details["reason"] == "not_configured"
    site = host.call_tool("office_site", {"now": NOW})
    assert site["configured"] is False


def test_holders_supply_badge_defaults(loaded):
    badges = loaded.call_tool("office_presence", {"action": "badges", "now": NOW})
    by_id = {item["id"]: item for item in badges["badges"]}
    alice = by_id["B-1001"]
    assert alice["holder"] == "Alice Example" and alice["role"] == "employee"
    assert alice["groups"] == ["employees"] and alice["clearance"] == 2
    assert alice["expires"] == "2027-12-31" and alice["expired"] is False
    bob = by_id["B-1002"]
    assert bob["holder"] == "Bob Example" and bob["role"] == "contractor"
    assert bob["groups"] == ["contractors"] and bob["clearance"] == 1
    # A badge with no holder record takes the holder string as the name and defaults groups from role.
    carol = by_id["B-1003"]
    assert carol["holder"] == "Carol Cleaner" and carol["groups"] == ["staff", "employees"]
    assert by_id["B-1005"]["expired"] is True
    assert by_id["B-1006"]["status"] == "lost" and by_id["B-1007"]["status"] == "suspended"


def test_dial_plan_country_default_gb(host, tmp_path):
    config = copy.deepcopy(SITE)
    config["site"]["country"] = "GB"
    import_site(host, tmp_path, config)
    site = host.call_tool("office_site", {})
    assert site["site"]["dial_plan"] == {
        "emergency": "999", "police": "999", "fire": "999", "medical": "999",
    }


def test_dial_plan_explicit_values_and_exceptions(host, tmp_path):
    config = copy.deepcopy(SITE)
    config["dial_plan"] = {"emergency": "000", "police": "131 444"}
    import_site(host, tmp_path, config)
    dial = host.call_tool("office_site", {})["site"]["dial_plan"]
    assert dial == {"emergency": "000", "police": "131 444", "fire": "000", "medical": "000"}


def test_invalid_timezone_is_rejected(host, tmp_path):
    config = copy.deepcopy(SITE)
    config["site"]["timezone"] = "Mars/Olympus_Mons"
    path = write_config(tmp_path, config, "bad.json")
    result = host.call_tool("office_import", {"path": str(path), "now": NOW})
    assert isinstance(result, ToolError) and result.details["reason"] == "invalid_config"
    assert "time zone" in result.message.lower()


def test_duplicate_door_and_invalid_badge_status_are_rejected(host, tmp_path):
    config = copy.deepcopy(SITE)
    config["doors"].append({"id": "main", "name": "Duplicate"})
    path = write_config(tmp_path, config, "dup.json")
    result = host.call_tool("office_import", {"path": str(path), "now": NOW})
    assert isinstance(result, ToolError) and "Duplicate door" in result.message

    config2 = copy.deepcopy(SITE)
    config2["badges"][0]["status"] = "banished"
    path2 = write_config(tmp_path, config2, "badge.json")
    result2 = host.call_tool("office_import", {"path": str(path2), "now": NOW})
    assert isinstance(result2, ToolError) and result2.details["reason"] == "invalid_config"
    assert "status" in result2.message


def test_import_replaces_config_badges_but_keeps_runtime_ones(host, tmp_path):
    import_site(host, tmp_path)
    added = host.call_tool("office_presence", {
        "action": "badge_add", "holder": "Nora New", "role": "contractor", "now": NOW,
    })
    assert added["id"] == "R-0001"
    config = copy.deepcopy(SITE)
    config["badges"] = [b for b in config["badges"] if b["id"] != "B-1011"]
    import_site(host, tmp_path, config, name="site2.json")
    badges = {item["id"] for item in host.call_tool("office_presence", {"action": "badges", "now": NOW})["badges"]}
    assert "B-1011" not in badges
    assert "R-0001" in badges
    # No config badge was deleted from the roster by mistake.
    assert "B-1001" in badges