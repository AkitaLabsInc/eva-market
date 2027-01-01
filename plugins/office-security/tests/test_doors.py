"""Door state, door events, alarm rules with cooldowns, modes, schedule sweep, closing checks, drivers."""

from __future__ import annotations

import copy

import pytest

from conftest import MON_0900, MON_2100, NOW, SAT_1000, SAT_1300, import_site, swipe
from hermes_sdk import ToolError
from hermes_sdk.tools import ArgumentError


def test_door_listing_defaults_locked_and_sensors_online(loaded):
    listing = loaded.call_tool("office_doors", {"now": NOW})
    assert listing["mode"] == "normal" and listing["count"] == 4
    by_id = {door["id"]: door for door in listing["doors"]}
    for door in listing["doors"]:
        assert door["lock_state"] == "locked" and door["locked"] is True and door["unlocked"] is False
        assert door["sensor_online"] is True and door["override"] == "normal" and door["alarm_count"] == 0
    assert by_id["main"]["exterior"] is True and by_id["server"]["exterior"] is False
    assert by_id["main"]["controller"] == "ctrl-1" and by_id["main"]["held_open_seconds"] == 30
    single = loaded.call_tool("office_doors", {"door": "server", "now": NOW})
    assert single["count"] == 1 and single["doors"][0]["name"] == "Server Room"


def test_forced_event_on_locked_door_raises_critical_alarm(loaded):
    out = loaded.call_tool("office_door_event", {"door": "main", "event": "forced", "now": MON_0900})
    assert out["alarm_raised"] is True and out["normal_opening"] is False
    alarm = out["alarms"][0]
    assert alarm["rule_id"] == "forced-door" and alarm["severity"] == "critical" and alarm["kind"] == "door.forced"
    assert "forced" in alarm["message"].lower()
    assert out["door_state"]["lock_state"] == "alarmed" and out["door_state"]["alarm_count"] == 1
    events = loaded.call_tool("office_events", {"kind": "alarm_raised"})
    assert events["count"] == 1 and events["events"][0]["detail"]["rule_id"] == "forced-door"
    overview = loaded.call_tool("office_site", {})
    assert len(overview["active_alarms"]) == 1 and overview["doors"]["alarmed"] == ["Main Entrance"]


def test_forced_event_after_a_valid_swipe_is_a_normal_opening(loaded):
    swipe(loaded, "B-1001", "main", when=MON_0900)
    out = loaded.call_tool("office_door_event", {"door": "main", "event": "forced", "now": "2027-01-04T14:00:02Z"})
    assert out["alarm_raised"] is False and out["normal_opening"] is True
    assert out["alarms"] == [] and out["door_state"]["lock_state"] == "unlocked"
    assert loaded.call_tool("office_events", {"kind": "alarm_raised"})["count"] == 0


def test_forced_event_after_the_unlock_window_expires_alarms(loaded):
    swipe(loaded, "B-1001", "main", when=MON_0900)
    out = loaded.call_tool("office_door_event", {"door": "main", "event": "forced", "now": "2027-01-04T14:00:10Z"})
    assert out["alarm_raised"] is True and out["normal_opening"] is False
    assert out["door_state"]["lock_state"] == "alarmed"


def test_forced_alarm_cooldown_suppresses_repeats_until_it_expires(loaded):
    first = loaded.call_tool("office_door_event", {"door": "main", "event": "forced", "now": "2027-01-04T14:00:00Z"})
    second = loaded.call_tool("office_door_event", {"door": "main", "event": "forced", "now": "2027-01-04T14:00:30Z"})
    third = loaded.call_tool("office_door_event", {"door": "main", "event": "forced", "now": "2027-01-04T14:01:01Z"})
    assert first["alarm_raised"] is True
    assert second["alarm_raised"] is False and second["suppressed_rules"] == ["forced-door"]
    assert third["alarm_raised"] is True
    assert loaded.call_tool("office_events", {"kind": "alarm_raised"})["count"] == 2


def test_closed_event_clears_alarms_and_locks_the_door(loaded):
    loaded.call_tool("office_door_event", {"door": "main", "event": "forced", "now": MON_0900})
    closed = loaded.call_tool("office_door_event", {"door": "main", "event": "closed", "now": "2027-01-04T14:00:05Z"})
    assert closed["alarms_cleared"] == 1 and closed["alarm_raised"] is False
    assert closed["door_state"]["lock_state"] == "locked" and closed["door_state"]["alarm_count"] == 0
    assert loaded.call_tool("office_events", {"kind": "alarm_cleared"})["count"] == 1
    listing = loaded.call_tool("office_doors", {"door": "main", "now": "2027-01-04T14:00:05Z"})
    assert listing["doors"][0]["lock_state"] == "locked" and listing["doors"][0]["alarm_count"] == 0


def test_held_open_below_threshold_is_not_an_alarm(loaded):
    out = loaded.call_tool("office_door_event", {
        "door": "main", "event": "held_open", "seconds_open": 10, "now": MON_0900,
    })
    assert out["alarm_raised"] is False and out["below_threshold"] is True
    assert out["door_state"]["lock_state"] == "locked"
    assert loaded.call_tool("office_events", {"kind": "alarm_raised"})["count"] == 0


def test_held_open_at_threshold_raises_warning_and_respects_cooldown(loaded):
    at_threshold = loaded.call_tool("office_door_event", {
        "door": "main", "event": "held_open", "seconds_open": 30, "now": "2027-01-04T14:00:00Z",
    })
    assert at_threshold["alarm_raised"] is True
    assert at_threshold["alarms"][0]["severity"] == "warning"
    assert at_threshold["alarms"][0]["rule_id"] == "held-open"
    assert at_threshold["door_state"]["lock_state"] == "held_open" and at_threshold["door_state"]["held_open"] is True
    repeat = loaded.call_tool("office_door_event", {
        "door": "main", "event": "held_open", "seconds_open": 40, "now": "2027-01-04T14:00:20Z",
    })
    assert repeat["alarm_raised"] is False and repeat["suppressed_rules"] == ["held-open"]
    later = loaded.call_tool("office_door_event", {
        "door": "main", "event": "held_open", "seconds_open": 40, "now": "2027-01-04T14:05:01Z",
    })
    assert later["alarm_raised"] is True


def test_held_open_without_duration_alarms(loaded):
    out = loaded.call_tool("office_door_event", {"door": "main", "event": "held_open", "now": MON_0900})
    assert out["alarm_raised"] is True and out["below_threshold"] is False


def test_tamper_alarm_and_cooldown(loaded):
    first = loaded.call_tool("office_door_event", {"door": "dock", "event": "tamper", "now": "2027-01-04T14:00:00Z"})
    second = loaded.call_tool("office_door_event", {"door": "dock", "event": "tamper", "now": "2027-01-04T14:05:00Z"})
    third = loaded.call_tool("office_door_event", {"door": "dock", "event": "tamper", "now": "2027-01-04T14:10:01Z"})
    assert first["alarm_raised"] is True and first["alarms"][0]["rule_id"] == "tamper"
    assert second["alarm_raised"] is False and second["suppressed_rules"] == ["tamper"]
    assert third["alarm_raised"] is True


def test_sensor_offline_and_online_events_change_listing(loaded):
    offline = loaded.call_tool("office_door_event", {"door": "lobby", "event": "sensor_offline", "now": MON_0900})
    assert offline["door_state"]["sensor_online"] is False
    assert loaded.call_tool("office_doors", {"door": "lobby", "now": MON_0900})["doors"][0]["sensor_online"] is False
    online = loaded.call_tool("office_door_event", {"door": "lobby", "event": "sensor_online", "now": MON_0900})
    assert online["door_state"]["sensor_online"] is True


def test_door_event_errors(loaded):
    result = loaded.call_tool("office_door_event", {"door": "nope", "event": "forced", "now": MON_0900})
    assert isinstance(result, ToolError) and result.details["reason"] == "unknown_door"
    with pytest.raises(ArgumentError):
        loaded.call_tool("office_door_event", {"door": "main", "event": "slammed", "now": MON_0900})
    with pytest.raises(ArgumentError):
        loaded.call_tool("office_door_event", {"door": "main", "event": "held_open", "seconds_open": -5})


def test_schedule_check_reports_without_applying(loaded):
    out = loaded.call_tool("office_doors", {"schedule_check": True, "now": MON_0900})
    schedule = out["schedule"]
    assert schedule["applied"] is False and schedule["changed"] == 0
    results = {item["door"]: item for item in schedule["results"]}
    assert results["main"]["should_be"] == "unlocked" and results["main"]["action"] == "would_unlock"
    assert results["dock"]["should_be"] == "unlocked" and results["dock"]["action"] == "would_unlock"
    assert results["server"]["action"] == "skipped" and results["server"]["reason"] == "no_schedules"
    assert results["lobby"]["action"] == "skipped"
    assert all(door["lock_state"] == "locked" for door in out["doors"])


def test_schedule_check_apply_unlocks_then_locks_again(loaded):
    opened = loaded.call_tool("office_doors", {"schedule_check": True, "apply": True, "now": MON_0900})
    assert opened["schedule"]["changed"] == 2
    assert opened["schedule"]["counts"]["unlocked"] == 2
    states = {door["id"]: door["lock_state"] for door in opened["doors"]}
    assert states == {"main": "unlocked", "dock": "unlocked", "server": "locked", "lobby": "locked"}
    assert loaded.call_tool("office_events", {"kind": "schedule_action"})["count"] == 2

    closed = loaded.call_tool("office_doors", {"schedule_check": True, "apply": True, "now": MON_2100})
    results = {item["door"]: item for item in closed["schedule"]["results"]}
    assert results["main"]["action"] == "locked" and results["dock"]["action"] == "locked"
    assert closed["schedule"]["counts"]["locked"] == 2
    states = {door["id"]: door["lock_state"] for door in closed["doors"]}
    assert states == {"main": "locked", "dock": "locked", "server": "locked", "lobby": "locked"}


def test_schedule_check_honours_saturday_windows_and_end_boundary(loaded):
    sat = loaded.call_tool("office_doors", {"schedule_check": True, "apply": True, "now": SAT_1000})
    results = {item["door"]: item for item in sat["schedule"]["results"]}
    assert results["dock"]["should_be"] == "unlocked" and results["dock"]["action"] == "unlocked"
    assert results["main"]["should_be"] == "locked" and results["main"]["action"] == "none"

    after = loaded.call_tool("office_doors", {"schedule_check": True, "apply": True, "now": SAT_1300})
    results = {item["door"]: item for item in after["schedule"]["results"]}
    assert results["dock"]["should_be"] == "locked" and results["dock"]["action"] == "locked"


def test_schedule_check_keeps_doors_locked_in_after_hours_mode(loaded):
    loaded.call_tool("office_mode", {"action": "set", "mode": "after_hours", "now": NOW})
    loaded.call_tool("office_device_command", {
        "door": "main", "command": "unlock", "hold_seconds": 600, "now": MON_0900,
    })
    out = loaded.call_tool("office_doors", {"schedule_check": True, "apply": True, "now": MON_0900})
    results = {item["door"]: item for item in out["schedule"]["results"]}
    assert results["main"]["override"] == "after_hours"
    assert results["main"]["should_be"] == "locked" and results["main"]["action"] == "locked"
    assert {door["id"]: door["lock_state"] for door in out["doors"]}["main"] == "locked"


def test_set_mode_lockdown_commands_every_door_and_logs(loaded):
    swipe(loaded, "B-1001", "main", when=MON_0900)
    out = loaded.call_tool("office_mode", {
        "action": "set", "mode": "lockdown", "by": "Tester", "note": "drill", "now": "2027-01-04T14:00:10Z",
    })
    assert out["mode"] == "lockdown" and out["previous"] == "normal" and out["changed"] is True
    assert out["overrides"] == {"main": "lock", "server": "lock", "dock": "lock", "lobby": "lock"}
    assert len(out["commands"]) == 4
    assert all(cmd["command"] == "lock" and cmd["ok"] is True for cmd in out["commands"])
    listing = loaded.call_tool("office_doors", {"now": "2027-01-04T14:00:10Z"})
    assert all(door["lock_state"] == "locked" for door in listing["doors"])
    events = loaded.call_tool("office_events", {"kind": "mode_changed"})
    assert events["count"] == 1
    assert events["events"][0]["detail"]["from"] == "normal" and events["events"][0]["detail"]["to"] == "lockdown"
    assert events["events"][0]["detail"]["note"] == "drill"
    info = loaded.call_tool("office_mode", {"action": "get", "now": "2027-01-04T14:00:10Z"})
    assert info["mode"] == "lockdown" and info["by"] == "Tester"
    assert info["overrides"]["main"] == "lock"


def test_set_mode_shelter_locks_exterior_doors_only(loaded):
    swipe(loaded, "B-1011", "server", when=MON_0900)  # server unlocked until 14:00:03
    out = loaded.call_tool("office_mode", {"action": "set", "mode": "shelter", "now": "2027-01-04T14:00:02Z"})
    assert out["overrides"] == {"main": "lock", "server": "normal", "dock": "lock", "lobby": "normal"}
    assert {cmd["door"] for cmd in out["commands"]} == {"main", "dock"}
    listing = loaded.call_tool("office_doors", {"now": "2027-01-04T14:00:02Z"})
    states = {door["id"]: door["lock_state"] for door in listing["doors"]}
    assert states == {"main": "locked", "server": "unlocked", "dock": "locked", "lobby": "locked"}


def test_mode_info_lists_all_modes(loaded):
    info = loaded.call_tool("office_mode", {"action": "get", "now": NOW})
    assert info["mode"] == "normal"
    assert set(info["available"]) == {"normal", "lockdown", "shelter", "secure", "after_hours"}
    assert info["overrides"] == {"main": "normal", "server": "normal", "dock": "normal", "lobby": "normal"}


def test_closing_check_fails_before_arming_and_lights_attestation(loaded):
    result = loaded.call_tool("office_mode", {"action": "closing_check", "now": NOW})
    assert result["passed"] is False
    assert set(result["failed"]) == {"after_hours_armed", "lights_off"}
    checks = {check["id"]: check for check in result["checks"]}
    assert checks["doors_locked"]["ok"] is True
    assert checks["visitors_out"]["ok"] is True
    assert checks["sensors_online"]["ok"] is True


def test_closing_check_passes_when_all_conditions_are_met(loaded):
    loaded.call_tool("office_mode", {"action": "set", "mode": "after_hours", "now": NOW})
    result = loaded.call_tool("office_mode", {"action": "closing_check", "lights_off": True, "now": NOW})
    assert result["passed"] is True and result["failed"] == []
    assert all(check["ok"] for check in result["checks"])
    overview = loaded.call_tool("office_site", {})
    assert overview["last_closing_check"]["passed"] is True


def test_closing_check_catches_unlocked_door_visitor_sensor_and_lights(loaded):
    loaded.call_tool("office_mode", {"action": "set", "mode": "after_hours", "now": NOW})
    loaded.call_tool("office_device_command", {"door": "main", "command": "unlock", "hold_seconds": 600, "now": NOW})
    visitor = loaded.call_tool("office_visitors", {
        "action": "add", "name": "Vera Visitor", "host": "Alice Example", "escort": "Alice Example",
        "nda": True, "now": NOW,
    })
    loaded.call_tool("office_visitors", {"action": "check_in", "visitor_id": visitor["id"], "now": NOW})
    loaded.call_tool("office_door_event", {"door": "lobby", "event": "sensor_offline", "now": NOW})
    result = loaded.call_tool("office_mode", {"action": "closing_check", "lights_off": False, "now": NOW})
    checks = {check["id"]: check for check in result["checks"]}
    assert checks["after_hours_armed"]["ok"] is True
    assert checks["doors_locked"]["ok"] is False and "Main Entrance" in checks["doors_locked"]["detail"]
    assert checks["visitors_out"]["ok"] is False and "Vera Visitor" in checks["visitors_out"]["detail"]
    assert checks["sensors_online"]["ok"] is False and "Lobby Inner Door" in checks["sensors_online"]["detail"]
    assert checks["lights_off"]["ok"] is False
    assert set(result["failed"]) == {"doors_locked", "visitors_out", "sensors_online", "lights_off"}


def test_device_command_lock_unlock_ping(loaded):
    unlocked = loaded.call_tool("office_device_command", {
        "door": "main", "command": "unlock", "hold_seconds": 30, "now": MON_0900,
    })
    assert unlocked["ok"] is True and unlocked["driver"] == "simulated"
    assert unlocked["door_state"]["lock_state"] == "unlocked"
    assert unlocked["door_state"]["unlock_until"] == "2027-01-04T14:00:30Z"
    pinged = loaded.call_tool("office_device_command", {"door": "server", "command": "ping", "now": MON_0900})
    assert pinged["door_state"]["sensor_online"] is True
    locked = loaded.call_tool("office_device_command", {"door": "main", "command": "lock", "now": MON_0900})
    assert locked["door_state"]["lock_state"] == "locked"
    assert loaded.call_tool("office_events", {"kind": "device_command"})["count"] == 3


def test_webhook_device_driver_posts_with_bearer_token(make_host, fake_http, tmp_path):
    fake_http.respond("doors.example.test", 200, {"ok": True, "sensor_online": True})
    host = make_host(
        settings={"device_driver": "webhook", "device_webhook_url": "https://doors.example.test/command"},
        secrets={"EVA_OFFICE_DEVICE_TOKEN": "device-secret"},
    )
    import_site(host, tmp_path)
    out = swipe(host, "B-1001", "main", when=MON_0900)
    assert out["allowed"] is True and out["unlock"]["issued"] is True
    assert out["unlock"]["driver"] == "webhook" and out["unlock"]["status"] == 200
    assert len(fake_http.requests) == 1
    request = fake_http.requests[0]
    assert request["method"] == "POST" and request["url"] == "https://doors.example.test/command"
    assert request["json"]["door"] == "main" and request["json"]["command"] == "unlock"
    assert request["json"]["site"] == "Harbour House" and request["json"]["hold_seconds"] == 5
    assert request["headers"]["Authorization"] == "Bearer device-secret"


def test_webhook_driver_failure_keeps_swipe_allowed_but_reports_unlock_failure(make_host, fake_http, tmp_path):
    fake_http.respond("doors.example.test", 500, {"ok": False, "message": "controller offline"})
    host = make_host(settings={
        "device_driver": "webhook", "device_webhook_url": "https://doors.example.test/command",
    })
    import_site(host, tmp_path)
    out = swipe(host, "B-1001", "main", when=MON_0900)
    assert out["allowed"] is True
    assert out["unlock"]["issued"] is False and out["unlock"]["status"] == 500
    assert out["door_state"]["lock_state"] == "locked"
    assert host.call_tool("office_events", {"kind": "unlock_failed"})["count"] == 1
    assert host.call_tool("office_events", {"kind": "access_allowed"})["count"] == 1


def test_device_command_failure_is_tool_error(make_host, fake_http, tmp_path):
    fake_http.respond("doors.example.test", 503, {"ok": False, "message": "busy"})
    host = make_host(settings={
        "device_driver": "webhook", "device_webhook_url": "https://doors.example.test/command",
    })
    import_site(host, tmp_path)
    out = host.call_tool("office_device_command", {"door": "main", "command": "lock", "now": NOW})
    assert isinstance(out, ToolError) and out.details["reason"] == "device_error"
    assert out.details["status"] == 503
    assert host.call_tool("office_events", {"kind": "device_command_failed"})["count"] == 1


def test_webhook_driver_without_url_is_a_configuration_error(make_host, tmp_path):
    host = make_host(settings={"device_driver": "webhook"})
    import_site(host, tmp_path)
    out = host.call_tool("office_device_command", {"door": "main", "command": "ping", "now": NOW})
    assert isinstance(out, ToolError) and out.details["reason"] == "device_not_configured"


def test_unknown_device_driver_setting_is_reported(make_host, tmp_path):
    host = make_host(settings={"device_driver": "pigeon"})
    import_site(host, tmp_path)
    out = host.call_tool("office_device_command", {"door": "main", "command": "ping", "now": NOW})
    assert isinstance(out, ToolError) and out.details["reason"] == "invalid_driver"