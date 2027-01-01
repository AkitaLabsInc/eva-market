"""Sensor supervision, rules engine (cooldown/dedupe/actions), notifiers and devices."""

from __future__ import annotations

import json

import pytest
from hermes_sdk.tools import ArgumentError

from conftest import assert_tool_error, import_fixture, json_response, submodule

BASE = 1798804800  # 2027-01-01T12:00:00Z


def _arm_done(host, start="2027-01-01T12:01:00Z", done="2027-01-01T12:01:06Z"):
    host.call_tool("home_arm", {"mode": "away", "now": start})
    result = host.call_tool("home_evaluate", {"now": done})
    assert result["state"]["state"] == "armed"


def test_sensors_list_shows_state_flags_and_counts(make_host):
    host = make_host()
    import_fixture(host)
    result = host.call_tool("home_sensors", {"now": "2027-01-01T12:00:05Z"})
    assert result["count"] == 6
    by_id = {s["sensor_id"]: s for s in result["sensors"]}
    assert by_id["front_door"]["state"] == "closed" and by_id["front_door"]["active"] is False
    assert by_id["front_door"]["entry_delay"] == 3
    assert by_id["hall_motion"]["pets"] is True
    assert by_id["hall_motion"]["modes"] == ["away", "vacation"]
    assert by_id["smoke_kitchen"]["life_safety"] is True
    assert by_id["water_utility"]["battery"] == 80
    assert result["counts"]["life_safety"] == 3
    kitchen = host.call_tool("home_sensors", {"zone": "kitchen", "life_safety": True, "now": "2027-01-01T12:00:05Z"})
    assert kitchen["count"] == 3


def test_sensor_ingest_changes_state_and_same_status_is_idempotent(make_host):
    host = make_host()
    import_fixture(host)
    opened = host.call_tool("home_sensors", {"action": "ingest", "sensor_id": "front_door", "status": "open", "now": BASE + 10})
    assert opened["sensor"]["state"] == "open" and opened["sensor"]["active"] is True
    assert opened["changed"][0]["kind"] == "sensor_open"
    assert opened["state"]["state"] == "idle"  # disarmed: logged only
    again = host.call_tool("home_sensors", {"action": "ingest", "sensor_id": "front_door", "status": "open", "now": BASE + 11})
    assert again["changed"] == []
    events = host.call_tool("home_events", {"kinds": ["sensor_open"], "now": BASE + 12})
    assert events["count"] == 1


def test_sensor_online_tamper_battery_and_low_battery(make_host, fake_http):
    host = make_host()
    import_fixture(host)
    offline = host.call_tool("home_sensors", {"action": "ingest", "sensor_id": "front_door", "online": False, "now": BASE + 10})
    assert any(ev["kind"] == "sensor_offline" for ev in offline["changed"])
    assert offline["sensor"]["online"] is False
    tamper = host.call_tool("home_sensors", {"action": "ingest", "sensor_id": "front_door", "tamper": True, "now": BASE + 11})
    assert any(ev["kind"] == "sensor_tamper" for ev in tamper["changed"])
    low = host.call_tool("home_sensors", {"action": "ingest", "sensor_id": "front_door", "battery": 15, "now": BASE + 12})
    assert any(ev["kind"] == "battery_low" for ev in low["changed"])
    assert low["sensor"]["battery"] == 15
    listed = host.call_tool("home_sensors", {"online": False, "now": BASE + 13})
    assert listed["count"] == 1 and listed["sensors"][0]["tamper"] is True
    kinds = {ev["kind"] for ev in host.call_tool("home_events", {"now": BASE + 14})["events"]}
    assert {"sensor_offline", "sensor_tamper", "battery_low"}.issubset(kinds)
    assert any(ev["kind"] == "notify_sent" for ev in host.call_tool("home_events", {"now": BASE + 14})["events"])


def test_sensor_offline_while_armed_does_not_alarm(make_host):
    host = make_host()
    import_fixture(host)
    _arm_done(host)
    result = host.call_tool("home_sensors", {"action": "ingest", "sensor_id": "back_window", "online": False, "now": "2027-01-01T12:02:00Z"})
    assert result["state"]["state"] == "armed"
    assert result["triggered"] is False


def test_unknown_sensor_and_invalid_battery(make_host):
    host = make_host()
    import_fixture(host)
    missing = host.call_tool("home_sensors", {"action": "ingest", "sensor_id": "garage_door", "status": "open", "now": BASE})
    err = assert_tool_error(missing, "unknown_sensor")
    assert "garage_door" in err.message
    with pytest.raises(ArgumentError):
        host.call_tool("home_sensors", {"action": "ingest", "sensor_id": "front_door", "battery": 200, "now": BASE})
    no_fields = host.call_tool("home_sensors", {"action": "ingest", "sensor_id": "front_door", "now": BASE})
    assert_tool_error(no_fields, "invalid_input")


def test_sensor_stale_after_supervision_window(make_host):
    host = make_host()
    import_fixture(host)
    fresh = host.call_tool("home_sensors", {"now": BASE + 100})
    assert all(s["stale"] is False for s in fresh["sensors"])
    stale = host.call_tool("home_sensors", {"now": BASE + 3700})
    assert all(s["stale"] is True for s in stale["sensors"])
    assert stale["counts"]["stale"] == 6


def test_add_custom_rule_and_cooldown_dedupe(make_host, fake_http):
    host = make_host()
    import_fixture(host)
    added = host.call_tool("home_rules", {
        "action": "add", "rule_id": "front_tamper_ping", "name": "Front tamper ping",
        "trigger_kind": "sensor_tamper", "zone": "front",
        "actions": [{"type": "notify", "target": "json_ops", "title": "Front tamper custom"}],
        "cooldown_seconds": 60, "priority": 40, "now": BASE,
    })
    assert added["added"] is True and added["rule"]["id"] == "front_tamper_ping"

    def json_calls():
        return [r for r in fake_http.requests if "hooks.example.test/security" in r["url"]]

    assert len(json_calls()) == 0
    host.call_tool("home_sensors", {"action": "ingest", "sensor_id": "front_door", "tamper": True, "now": BASE + 10})
    # builtin_tamper + custom rule both target json_ops -> two JSON posts; ntfy gets one.
    assert len(json_calls()) == 2
    assert any("ntfy.sh" in r["url"] for r in fake_http.requests)
    host.call_tool("home_sensors", {"action": "ingest", "sensor_id": "front_door", "tamper": False, "now": BASE + 11})
    host.call_tool("home_sensors", {"action": "ingest", "sensor_id": "front_door", "tamper": True, "now": BASE + 12})
    # Both rules deduped inside cooldown.
    assert len(json_calls()) == 2
    # After the custom 60s cooldown, only the custom rule fires (builtin is 300s).
    host.call_tool("home_sensors", {"action": "ingest", "sensor_id": "front_door", "tamper": False, "now": BASE + 70})
    host.call_tool("home_sensors", {"action": "ingest", "sensor_id": "front_door", "tamper": True, "now": BASE + 71})
    assert len(json_calls()) == 3
    custom_titles = [r["json"]["title"] for r in json_calls()]
    assert custom_titles.count("Front tamper custom") == 2
    rules = host.call_tool("home_rules", {"now": BASE + 72})
    custom = next(r for r in rules["rules"] if r["id"] == "front_tamper_ping")
    assert custom["fires"][0]["fire_count"] == 2


def test_rule_disable_enable_and_builtin_remove_protection(make_host, fake_http):
    host = make_host()
    import_fixture(host)
    host.call_tool("home_rules", {
        "action": "add", "rule_id": "tamper_ping", "trigger_kind": "sensor_tamper",
        "actions": [{"type": "notify", "target": "json_ops"}], "cooldown_seconds": 0, "now": BASE,
    })
    disabled = host.call_tool("home_rules", {"action": "disable", "rule_id": "tamper_ping", "now": BASE + 1})
    assert disabled["enabled"] is False
    host.call_tool("home_sensors", {"action": "ingest", "sensor_id": "front_door", "tamper": True, "now": BASE + 2})
    # Only builtin_tamper notified (one json request).
    assert len([r for r in fake_http.requests if "hooks.example.test" in r["url"]]) == 1
    host.call_tool("home_sensors", {"action": "ingest", "sensor_id": "front_door", "tamper": False, "now": BASE + 3})
    host.call_tool("home_rules", {"action": "enable", "rule_id": "tamper_ping", "now": BASE + 4})
    host.call_tool("home_sensors", {"action": "ingest", "sensor_id": "front_door", "tamper": True, "now": BASE + 5})
    # At +5 builtin_tamper is still inside its 300s cooldown; only the re-enabled custom rule posts.
    assert len([r for r in fake_http.requests if "hooks.example.test" in r["url"]]) == 2
    builtin = host.call_tool("home_rules", {"action": "remove", "rule_id": "builtin_tamper", "now": BASE + 6})
    assert_tool_error(builtin, "builtin_rule")
    removed = host.call_tool("home_rules", {"action": "remove", "rule_id": "tamper_ping", "now": BASE + 7})
    assert removed["removed"] is True


def test_rule_add_validation_and_duplicate(make_host):
    host = make_host()
    import_fixture(host)
    bad = host.call_tool("home_rules", {
        "action": "add", "rule_id": "bad", "trigger_kind": "meteor_strike",
        "actions": [{"type": "notify"}], "now": BASE,
    })
    assert_tool_error(bad, "invalid_input")
    missing = host.call_tool("home_rules", {"action": "add", "trigger_kind": "sensor_tamper", "now": BASE})
    assert_tool_error(missing, "invalid_input")
    first = host.call_tool("home_rules", {
        "action": "add", "rule_id": "dup_rule", "trigger_kind": "sensor_tamper",
        "actions": [{"type": "notify", "target": "json_ops"}], "now": BASE,
    })
    assert first["added"] is True
    second = host.call_tool("home_rules", {
        "action": "add", "rule_id": "dup_rule", "trigger_kind": "sensor_tamper",
        "actions": [{"type": "notify", "target": "json_ops"}], "now": BASE,
    })
    assert_tool_error(second, "duplicate_rule")


def test_custom_rule_actions_siren_lights_and_escalate(make_host, fake_http):
    host = make_host()
    import_fixture(host)
    host.call_tool("home_rules", {
        "action": "add", "rule_id": "window_trip_escalate", "name": "Window trip -> escalate",
        "trigger_kind": "alarm", "sensor": "back_window",
        "actions": [
            {"type": "siren", "device": "siren_main", "pattern": "pulse", "duration_seconds": 3},
            {"type": "lights", "devices": ["light_hall"], "state": "on", "brightness": 55},
            {"type": "escalate"},
        ],
        "cooldown_seconds": 0, "priority": 25, "now": BASE,
    })
    _arm_done(host)
    triggered = host.call_tool("home_sensors", {"action": "ingest", "sensor_id": "back_window", "status": "open", "now": "2027-01-01T12:02:00Z"})
    assert triggered["state"]["state"] == "escalating"
    store = submodule("store")
    with store.open_db(host.services.data_dir) as conn:
        siren = store.get_device(conn, "siren_main")
        light = store.get_device(conn, "light_hall")
    assert siren["state"] == "pulsing" and siren["pulse_until"] == 1798804923
    assert light["state"] == "on" and light["details"]["brightness"] == 55
    events = host.call_tool("home_events", {"kinds": ["rule_fired"], "now": "2027-01-01T12:02:01Z"})
    assert any(ev["data"]["rule_id"] == "window_trip_escalate" for ev in events["events"])


def test_ntfy_and_json_payload_details_and_bearer_tokens(make_host, fake_http):
    host = make_host()
    import_fixture(host)
    _arm_done(host)
    host.call_tool("home_sensors", {"action": "ingest", "sensor_id": "back_window", "status": "open", "now": "2027-01-01T12:02:00Z"})
    ntfy = next(r for r in fake_http.requests if "ntfy.sh" in r["url"])
    assert ntfy["method"] == "POST"
    assert ntfy["headers"]["Authorization"] == "Bearer notify-secret"
    assert ntfy["headers"]["Title"] == "Home security: alarm" or ntfy["headers"]["Title"] == "Intrusion alarm"
    assert "Content-Type" in ntfy["headers"] and ntfy["headers"]["Content-Type"].startswith("text/plain")
    body = ntfy["content"].decode("utf-8")
    assert "Maple House" in body and "Intrusion alarm" in body
    assert ntfy["json"] is None
    json_req = next(r for r in fake_http.requests if "hooks.example.test/security" in r["url"])
    payload = json_req["json"]
    assert payload["source"] == "eva-home-security"
    assert payload["site"] == "Maple House"
    assert payload["event_kind"] == "alarm"
    assert payload["alarm_type"] == "intrusion"
    assert payload["severity"] == "error"
    assert payload["priority"] == "high"
    assert payload["incident_id"].startswith("inc-")
    assert "Intrusion alarm" in payload["message"]
    assert json_req["headers"]["Authorization"] == "Bearer notify-secret"
    device_req = next(r for r in fake_http.requests if "device.example.test/siren" in r["url"])
    assert device_req["headers"]["Authorization"] == "Bearer device-secret"
    assert device_req["json"]["command"] == "siren_pulse"
    assert device_req["json"]["device_id"] == "siren_web"
    assert device_req["json"]["params"]["duration_seconds"] == 2


def test_notifier_failure_does_not_stop_alarm(make_host, fake_http):
    host = make_host()
    fake_http.on("POST", "hooks.example.test/security", json_response({"error": "down"}, 500))
    import_fixture(host)
    _arm_done(host)
    triggered = host.call_tool("home_sensors", {"action": "ingest", "sensor_id": "back_window", "status": "open", "now": "2027-01-01T12:02:00Z"})
    assert triggered["state"]["state"] in ("alarm", "escalating")
    events = host.call_tool("home_events", {"kinds": ["notify_failed"], "now": "2027-01-01T12:02:01Z"})
    assert events["count"] >= 1
    assert events["events"][0]["data"]["status"] == 500


def test_simulated_device_commands_and_snapshot_metadata(make_host):
    host = make_host()
    import_fixture(host)
    unlocked = host.call_tool("home_device_command", {"device_id": "lock_front", "command": "lock_unlock", "now": BASE + 10})
    assert unlocked["ok"] is True and unlocked["state"] == "unlocked" and unlocked["simulated"] is True
    locked = host.call_tool("home_device_command", {"device_id": "lock_front", "command": "lock_lock", "now": BASE + 11})
    assert locked["state"] == "locked"
    light = host.call_tool("home_device_command", {"device_id": "light_hall", "command": "light_on", "brightness": 40, "now": BASE + 12})
    assert light["state"] == "on" and light["details"]["brightness"] == 40
    snapped = host.call_tool("home_device_command", {"device_id": "cam_entry", "command": "snapshot", "now": BASE + 13})
    assert snapped["snapshot"]["simulated"] is True
    assert snapped["snapshot"]["image_available"] is False
    assert snapped["snapshot"]["snapshot_id"].startswith("sim-")
    siren = host.call_tool("home_device_command", {"device_id": "siren_main", "command": "siren_pulse", "duration_seconds": 3, "now": BASE + 14})
    assert siren["state"] == "pulsing" and siren["pulse_until"] == BASE + 17
    off = host.call_tool("home_device_command", {"device_id": "siren_main", "command": "siren_off", "now": BASE + 15})
    assert off["state"] == "off"
    events = host.call_tool("home_events", {"kinds": ["device_command"], "now": BASE + 16})
    assert events["count"] == 6


def test_device_command_unknown_and_unsupported(make_host):
    host = make_host()
    import_fixture(host)
    unknown = host.call_tool("home_device_command", {"device_id": "doorbell", "command": "on", "now": BASE})
    assert_tool_error(unknown, "unknown_device")
    mismatch = host.call_tool("home_device_command", {"device_id": "lock_front", "command": "light_on", "now": BASE})
    err = assert_tool_error(mismatch, "unsupported_command")
    assert err.details["device_kind"] == "lock"
    # The failed command is still logged.
    events = host.call_tool("home_events", {"kinds": ["device_command"], "now": BASE + 1})
    assert events["count"] == 1


def test_webhook_device_command_success_and_failure(make_host, fake_http):
    host = make_host()
    import_fixture(host)
    ok = host.call_tool("home_device_command", {"device_id": "siren_web", "command": "siren_off", "now": BASE + 10})
    assert ok["ok"] is True and ok["simulated"] is False and ok["remote_status"] == 200
    assert ok["state"] == "off" and ok["token_used"] is True
    request = fake_http.requests[-1]
    assert request["url"] == "https://device.example.test/siren"
    assert request["headers"]["Authorization"] == "Bearer device-secret"
    assert request["json"]["command"] == "siren_off"
    # Failure path: HTTP 500 is a ToolError and local state does not change.
    fake_http.on("POST", "device.example.test/siren", json_response({"error": "panel offline"}, 503))
    failed = host.call_tool("home_device_command", {"device_id": "siren_web", "command": "siren_on", "now": BASE + 11})
    err = assert_tool_error(failed, "device_webhook_failed")
    assert err.details["http_status"] == 503
    store = submodule("store")
    with store.open_db(host.services.data_dir) as conn:
        device = store.get_device(conn, "siren_web")
    assert device["state"] == "off"
    failure_events = host.call_tool("home_events", {"kinds": ["device_command"], "now": BASE + 12})
    assert any(ev["data"].get("ok") is False for ev in failure_events["events"])