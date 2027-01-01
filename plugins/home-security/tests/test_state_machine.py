"""Alarm state machine, delays, life-safety priority and resolver transitions."""

from __future__ import annotations

import pytest
from hermes_sdk.tools import ArgumentError

from conftest import NOW, assert_tool_error, import_fixture


def _arm(host, mode="away", t="2027-01-01T12:01:00Z", exit_at="2027-01-01T12:01:06Z"):
    started = host.call_tool("home_arm", {"mode": mode, "now": t})
    assert started["state"] == "exit_pending"
    done = host.call_tool("home_evaluate", {"now": exit_at})
    assert done["state"]["state"] == "armed"
    return done


def _trigger_entry_alarm(host, *, entry_at="2027-01-01T12:02:00Z", alarm_at="2027-01-01T12:02:03Z"):
    _arm(host)
    opened = host.call_tool("home_sensors", {"action": "ingest", "sensor_id": "front_door", "status": "open", "now": entry_at})
    assert opened["state"]["state"] == "entry_pending"
    alarm = host.call_tool("home_evaluate", {"now": alarm_at})
    assert alarm["state"]["state"] == "alarm"
    return alarm["state"]["incident_id"]


def test_arm_away_exit_delay_then_armed(make_host):
    host = make_host()
    import_fixture(host)
    started = host.call_tool("home_arm", {"mode": "away", "now": "2027-01-01T12:01:00Z"})
    assert started["state"] == "exit_pending"
    assert started["mode"] == "away"
    assert started["exit_delay"] == 5
    assert started["exit_deadline"] == "2027-01-01T12:01:05Z"
    early = host.call_tool("home_evaluate", {"now": "2027-01-01T12:01:04Z"})
    assert early["state"]["state"] == "exit_pending"
    assert early["changes"] == []
    due = host.call_tool("home_evaluate", {"now": "2027-01-01T12:01:05Z"})
    assert due["changes"][0]["transition"] == "exit_pending->armed"
    assert due["state"]["state"] == "armed"
    assert due["state"]["mode"] == "away"
    assert due["state"]["last_armed_mode"] == "away"


def test_arm_zero_exit_delay_is_immediate(make_host):
    host = make_host()
    import_fixture(host, "site.yaml")
    started = host.call_tool("home_arm", {"mode": "home", "now": NOW})
    assert started["armed"] is True
    assert started["state"] == "armed"
    assert started["exit_delay"] == 0


def test_arm_blocked_by_open_sensor(make_host):
    host = make_host()
    import_fixture(host)
    host.call_tool("home_sensors", {"action": "ingest", "sensor_id": "front_door", "status": "open", "now": "2027-01-01T12:00:10Z"})
    result = host.call_tool("home_arm", {"mode": "away", "now": "2027-01-01T12:00:20Z"})
    err = assert_tool_error(result, "zone_open")
    assert err.details["sensor_id"] == "front_door"
    assert err.details["zone_id"] == "front"
    assert err.details["open_count"] == 1
    status = host.call_tool("home_status", {"now": "2027-01-01T12:00:21Z"})
    assert status["alarm"]["state"] == "idle"
    events = host.call_tool("home_events", {"kinds": ["arm_blocked"], "now": "2027-01-01T12:00:21Z"})
    assert events["count"] == 1


def test_exit_delay_fails_if_sensor_still_open(make_host):
    host = make_host()
    import_fixture(host)
    host.call_tool("home_arm", {"mode": "away", "now": "2027-01-01T12:01:00Z"})
    host.call_tool("home_sensors", {"action": "ingest", "sensor_id": "front_door", "status": "open", "now": "2027-01-01T12:01:02Z"})
    # Opening a door during the exit delay does not alarm yet.
    mid = host.call_tool("home_status", {"now": "2027-01-01T12:01:03Z"})
    assert mid["alarm"]["state"] == "exit_pending"
    failed = host.call_tool("home_evaluate", {"now": "2027-01-01T12:01:05Z"})
    assert failed["state"]["state"] == "idle"
    assert failed["state"]["mode"] == "disarmed"
    assert failed["changes"][0]["reason"] == "zone_open"
    events = host.call_tool("home_events", {"kinds": ["arm_failed"], "now": "2027-01-01T12:01:06Z"})
    assert events["count"] == 1
    assert events["events"][0]["data"]["open_sensors"] == ["front_door"]


def test_exit_delay_arms_after_sensor_closed_before_deadline(make_host):
    host = make_host()
    import_fixture(host)
    host.call_tool("home_arm", {"mode": "away", "now": "2027-01-01T12:01:00Z"})
    host.call_tool("home_sensors", {"action": "ingest", "sensor_id": "front_door", "status": "open", "now": "2027-01-01T12:01:01Z"})
    host.call_tool("home_sensors", {"action": "ingest", "sensor_id": "front_door", "status": "closed", "now": "2027-01-01T12:01:02Z"})
    due = host.call_tool("home_evaluate", {"now": "2027-01-01T12:01:05Z"})
    assert due["state"]["state"] == "armed"


def test_entry_delay_then_alarm_then_escalation(make_host):
    host = make_host()
    import_fixture(host)
    _arm(host)
    opened = host.call_tool("home_sensors", {"action": "ingest", "sensor_id": "front_door", "status": "open", "now": "2027-01-01T12:02:00Z"})
    assert opened["trigger"]["state"] == "entry_pending"
    assert opened["state"]["remaining_seconds"]["entry"] == 3
    early = host.call_tool("home_evaluate", {"now": "2027-01-01T12:02:02Z"})
    assert early["state"]["state"] == "entry_pending"
    alarm = host.call_tool("home_evaluate", {"now": "2027-01-01T12:02:03Z"})
    assert alarm["state"]["state"] == "alarm"
    incident_id = alarm["state"]["incident_id"]
    assert incident_id.startswith("inc-20270101-120203-")
    assert alarm["state"]["remaining_seconds"]["escalation"] == 10
    before_due = host.call_tool("home_evaluate", {"now": "2027-01-01T12:02:12Z"})
    assert before_due["state"]["state"] == "alarm"
    due = host.call_tool("home_evaluate", {"now": "2027-01-01T12:02:13Z"})
    assert due["state"]["state"] == "escalating"
    assert due["changes"][0]["transition"] == "alarm->escalating"
    incident = host.call_tool("home_incident", {"action": "get", "incident_id": incident_id, "now": "2027-01-01T12:02:14Z"})
    assert incident["incident"]["status"] == "escalating"
    kinds = [event["kind"] for event in incident["timeline"]]
    assert "entry_delay_started" in kinds and "alarm" in kinds and "escalating" in kinds


def test_disarm_during_entry_delay_cancels_alarm(make_host):
    host = make_host()
    import_fixture(host)
    _arm(host)
    host.call_tool("home_sensors", {"action": "ingest", "sensor_id": "front_door", "status": "open", "now": "2027-01-01T12:02:00Z"})
    disarmed = host.call_tool("home_disarm", {"code": "1234", "now": "2027-01-01T12:02:01Z"})
    assert disarmed["state"] == "idle"
    assert disarmed["duress"] is False
    later = host.call_tool("home_evaluate", {"now": "2027-01-01T12:02:30Z"})
    assert later["state"]["state"] == "idle"
    assert later["state"]["incident_id"] is None
    assert host.call_tool("home_events", {"kinds": ["alarm"], "now": "2027-01-01T12:02:31Z"})["count"] == 0


def test_disarm_at_exact_entry_deadline_resolves_alarm(make_host):
    host = make_host()
    import_fixture(host)
    _arm(host)
    host.call_tool("home_sensors", {"action": "ingest", "sensor_id": "front_door", "status": "open", "now": "2027-01-01T12:02:00Z"})
    # At the deadline the alarm fires first, then the valid code resolves it.
    disarmed = host.call_tool("home_disarm", {"code": "1234", "now": "2027-01-01T12:02:03Z"})
    assert disarmed["state"] == "resolved"
    assert disarmed["incident_id"]
    nxt = host.call_tool("home_evaluate", {"now": "2027-01-01T12:02:04Z"})
    assert nxt["state"]["state"] == "idle"


def test_immediate_sensor_with_zero_entry_delay_alarms(make_host):
    host = make_host()
    import_fixture(host)
    _arm(host)
    tripped = host.call_tool("home_sensors", {"action": "ingest", "sensor_id": "back_window", "status": "open", "now": "2027-01-01T12:02:00Z"})
    assert tripped["state"]["state"] == "alarm"
    assert tripped["trigger"]["state"] == "alarm"


def test_home_mode_bypasses_interior_motion(make_host):
    host = make_host()
    import_fixture(host)
    _arm(host, mode="home")
    tripped = host.call_tool("home_sensors", {"action": "ingest", "sensor_id": "hall_motion", "status": "tripped", "now": "2027-01-01T12:02:00Z"})
    assert tripped["state"]["state"] == "armed"
    assert tripped["triggered"] is False
    sensors = host.call_tool("home_sensors", {"now": "2027-01-01T12:02:01Z"})
    motion = next(s for s in sensors["sensors"] if s["sensor_id"] == "hall_motion")
    assert motion["bypassed_for_current_mode"] is True
    # Perimeter/entry sensors stay active in home mode.
    door = host.call_tool("home_sensors", {"action": "ingest", "sensor_id": "front_door", "status": "open", "now": "2027-01-01T12:02:02Z"})
    assert door["state"]["state"] == "entry_pending"


def test_away_mode_arms_interior_motion(make_host):
    host = make_host()
    import_fixture(host)
    _arm(host, mode="away")
    tripped = host.call_tool("home_sensors", {"action": "ingest", "sensor_id": "hall_motion", "status": "tripped", "now": "2027-01-01T12:02:00Z"})
    assert tripped["state"]["state"] == "alarm"
    assert tripped["state"]["alarm_type"] == "intrusion"


def test_night_mode_default_bypasses_interior_but_can_be_configured(make_host, tmp_path):
    import json
    from conftest import fixture_path
    data = json.loads(fixture_path("site.json").read_text(encoding="utf-8"))
    for sensor in data["sensors"]:
        if sensor["id"] == "hall_motion":
            sensor["modes"] = ["away", "night", "vacation"]
    path = tmp_path / "night-motion.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    host = make_host()
    host.call_tool("home_import", {"path": str(path), "now": NOW})
    _arm(host, mode="night")
    tripped = host.call_tool("home_sensors", {"action": "ingest", "sensor_id": "hall_motion", "status": "tripped", "now": "2027-01-01T12:02:00Z"})
    assert tripped["state"]["state"] == "alarm"


def test_life_safety_sensor_alarms_while_disarmed_and_bypasses_arming(make_host):
    host = make_host()
    import_fixture(host)
    tripped = host.call_tool("home_sensors", {"action": "ingest", "sensor_id": "smoke_kitchen", "status": "tripped", "now": "2027-01-01T12:00:30Z"})
    assert tripped["state"]["state"] == "alarm"
    assert tripped["state"]["alarm_type"] == "life_safety"
    assert tripped["state"]["mode"] == "disarmed"
    assert tripped["state"]["severity"] == "critical"
    incident = host.call_tool("home_incident", {"action": "get", "now": "2027-01-01T12:00:31Z"})
    assert incident["incident"]["type"] == "life_safety"
    assert incident["incident"]["severity"] == "critical"
    # Life-safety escalation delay is 0 in the fixture, so the next tick escalates.
    escalated = host.call_tool("home_evaluate", {"now": "2027-01-01T12:00:31Z"})
    assert escalated["state"]["state"] == "escalating"


def test_life_safety_during_entry_pending_jumps_straight_to_alarm(make_host):
    host = make_host()
    import_fixture(host)
    _arm(host)
    host.call_tool("home_sensors", {"action": "ingest", "sensor_id": "front_door", "status": "open", "now": "2027-01-01T12:02:00Z"})
    co = host.call_tool("home_sensors", {"action": "ingest", "sensor_id": "co_basement", "status": "tripped", "now": "2027-01-01T12:02:01Z"})
    assert co["state"]["state"] == "alarm"
    assert co["state"]["alarm_type"] == "life_safety"
    assert co["state"]["trigger_sensor"] == "co_basement"
    alarm_events = host.call_tool("home_events", {"kinds": ["alarm"], "now": "2027-01-01T12:02:02Z"})
    assert alarm_events["count"] == 1
    assert alarm_events["events"][0]["data"]["life_safety"] is True


def test_panic_from_idle_and_repeat_keeps_incident(make_host):
    host = make_host()
    import_fixture(host)
    first = host.call_tool("home_panic", {"note": "resident pressed button", "now": "2027-01-01T12:00:30Z"})
    assert first["state"] == "alarm"
    incident_id = first["incident_id"]
    incident = host.call_tool("home_incident", {"action": "get", "incident_id": incident_id, "now": "2027-01-01T12:00:30Z"})
    assert incident["incident"]["type"] == "panic"
    assert incident["incident"]["alarm_type"] == "panic"
    assert "resident pressed button" in incident["incident"]["summary"]
    again = host.call_tool("home_panic", {"note": "second press", "now": "2027-01-01T12:00:30Z"})
    assert again["already_in_alarm"] is True
    assert again["incident_id"] == incident_id
    assert again["state"] in ("alarm", "escalating")
    incident2 = host.call_tool("home_incident", {"action": "get", "incident_id": incident_id, "now": "2027-01-01T12:00:31Z"})
    assert incident2["incident"]["incident_id"] == incident_id
    assert any("Panic pressed again" in item["summary"] for item in incident2["evidence"])


def test_panic_takes_priority_while_armed_for_away(make_host):
    host = make_host()
    import_fixture(host)
    _arm(host)
    result = host.call_tool("home_panic", {"zone": "front", "sensor": "front_door", "now": "2027-01-01T12:02:00Z"})
    assert result["state"] == "alarm"
    assert result["already_in_alarm"] is False
    status = host.call_tool("home_status", {"now": "2027-01-01T12:02:00Z"})
    # At the same timestamp the zero life-safety escalation delay escalates on the next tick.
    assert status["alarm"]["state"] == "escalating"
    assert status["alarm"]["mode"] == "away"


def test_acknowledge_stops_escalation_then_close_and_reset(make_host):
    host = make_host()
    import_fixture(host)
    incident_id = _trigger_entry_alarm(host)
    ack = host.call_tool("home_incident", {"action": "acknowledge", "incident_id": incident_id, "now": "2027-01-01T12:02:05Z"})
    assert ack["incident"]["status"] == "acknowledged"
    assert ack["timeline"][-1]["kind"] == "alarm_acknowledged"
    status = host.call_tool("home_status", {"now": "2027-01-01T12:02:20Z"})
    assert status["alarm"]["state"] == "acknowledged"
    assert status["evaluated_changes"] == []
    closed = host.call_tool("home_incident", {"action": "close", "incident_id": incident_id, "resolution": "false alarm; door blown open", "now": "2027-01-01T12:02:25Z"})
    assert closed["incident"]["status"] == "closed"
    assert closed["timeline"][-1]["kind"] == "incident_closed"
    status2 = host.call_tool("home_status", {"now": "2027-01-01T12:02:26Z"})
    assert status2["alarm"]["state"] == "idle"
    assert status2["alarm"]["mode"] == "disarmed"


def test_escalating_can_be_acknowledged(make_host):
    host = make_host()
    import_fixture(host)
    incident_id = _trigger_entry_alarm(host)
    esc = host.call_tool("home_evaluate", {"now": "2027-01-01T12:02:13Z"})
    assert esc["state"]["state"] == "escalating"
    ack = host.call_tool("home_incident", {"action": "acknowledge", "incident_id": incident_id, "now": "2027-01-01T12:02:14Z"})
    assert ack["incident"]["status"] == "acknowledged"
    assert ack["incident"]["severity"] == "error"  # intrusion alarm keeps its own severity
    status = host.call_tool("home_status", {"now": "2027-01-01T12:02:15Z"})
    assert status["alarm"]["state"] == "acknowledged"
    assert status["alarm"]["acknowledged_at"] == "2027-01-01T12:02:14Z"


def test_disarm_from_alarm_resolves_and_next_tick_returns_idle(make_host):
    host = make_host()
    import_fixture(host)
    incident_id = _trigger_entry_alarm(host)
    result = host.call_tool("home_disarm", {"code": "2468", "now": "2027-01-01T12:02:05Z"})
    assert result["state"] == "resolved"
    assert result["duress"] is False
    incident = host.call_tool("home_incident", {"action": "get", "incident_id": incident_id, "now": "2027-01-01T12:02:06Z"})
    assert incident["incident"]["status"] == "resolved"
    nxt = host.call_tool("home_evaluate", {"now": "2027-01-01T12:02:07Z"})
    assert nxt["state"]["state"] == "idle"


def test_arm_while_armed_invalid_state_and_after_resolve_allowed(make_host):
    host = make_host()
    import_fixture(host)
    _arm(host)
    bad = host.call_tool("home_arm", {"mode": "home", "now": "2027-01-01T12:02:00Z"})
    err = assert_tool_error(bad, "invalid_state")
    assert err.details["state"] == "armed"
    # Trigger an alarm from the already-armed state, close it, then re-arm from resolved.
    host.call_tool("home_sensors", {"action": "ingest", "sensor_id": "back_window", "status": "open", "now": "2027-01-01T12:02:01Z"})
    incident_id = host.call_tool("home_status", {"now": "2027-01-01T12:02:02Z"})["alarm"]["incident_id"]
    host.call_tool("home_incident", {"action": "close", "incident_id": incident_id, "now": "2027-01-01T12:02:05Z"})
    host.call_tool("home_sensors", {"action": "ingest", "sensor_id": "back_window", "status": "closed", "now": "2027-01-01T12:02:05Z"})
    rearm = host.call_tool("home_arm", {"mode": "home", "now": "2027-01-01T12:02:06Z"})
    assert rearm["state"] == "exit_pending"


def test_invalid_mode_is_rejected_by_schema(make_host):
    host = make_host()
    import_fixture(host)
    with pytest.raises(ArgumentError):
        host.call_tool("home_arm", {"mode": "stay", "now": NOW})


def test_default_response_activates_siren_lights_and_notifiers(make_host, fake_http):
    host = make_host()
    import_fixture(host)
    incident_id = _trigger_entry_alarm(host)
    from conftest import submodule
    store = submodule("store")
    with store.open_db(host.services.data_dir) as conn:
        siren = store.get_device(conn, "siren_main")
        light = store.get_device(conn, "light_hall")
    assert siren["state"] == "pulsing"
    assert siren["pulse_until"] == 1798804925  # 12:02:05 + 2s
    assert light["state"] == "on"
    urls = [req["url"] for req in fake_http.requests]
    assert any("device.example.test/siren" in url for url in urls)
    assert any("ntfy.sh/maple-house-test" in url for url in urls)
    assert any("hooks.example.test/security" in url for url in urls)
    incident = host.call_tool("home_incident", {"action": "get", "incident_id": incident_id, "now": "2027-01-01T12:02:04Z"})
    kinds = [event["kind"] for event in incident["timeline"]]
    assert "rule_fired" in kinds
    assert "notify_sent" in kinds


def test_siren_pulse_expires_on_tick(make_host):
    host = make_host()
    import_fixture(host)
    _trigger_entry_alarm(host)
    from conftest import submodule
    store = submodule("store")
    with store.open_db(host.services.data_dir) as conn:
        assert store.get_device(conn, "siren_main")["state"] == "pulsing"
    # Siren pulse duration is 2s: expires at 12:02:05.
    evaluated = host.call_tool("home_evaluate", {"now": "2027-01-01T12:02:06Z"})
    assert any(change["transition"] == "siren:siren_main->off" for change in evaluated["changes"])
    with store.open_db(host.services.data_dir) as conn:
        siren = store.get_device(conn, "siren_main")
    assert siren["state"] == "off"
    assert siren["pulse_until"] is None
    events = host.call_tool("home_events", {"kinds": ["device_command"], "now": "2027-01-01T12:02:07Z"})
    automatic = [ev for ev in events["events"] if ev["data"].get("automatic")]
    assert any(ev["data"]["device_id"] == "siren_main" for ev in automatic)
    assert any(ev["data"]["device_id"] == "siren_web" for ev in automatic)
    assert all(ev["data"].get("automatic") for ev in automatic)


def test_interior_motion_during_entry_delay_alarms_immediately(make_host):
    host = make_host()
    import_fixture(host)
    _arm(host)
    host.call_tool("home_sensors", {"action": "ingest", "sensor_id": "front_door", "status": "open", "now": "2027-01-01T12:02:00Z"})
    motion = host.call_tool("home_sensors", {"action": "ingest", "sensor_id": "hall_motion", "status": "tripped", "now": "2027-01-01T12:02:01Z"})
    assert motion["state"]["state"] == "alarm"
    assert motion["state"]["trigger_sensor"] == "hall_motion"