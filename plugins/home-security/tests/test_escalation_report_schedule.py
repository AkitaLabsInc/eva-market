"""Escalation plans, confirmed authority calls, incidents, reports and schedules."""

from __future__ import annotations

import json
import re

from conftest import NOW, assert_tool_error, fixture_path, import_fixture, json_response, submodule


def _arm_done(host, start="2027-01-01T12:01:00Z", done="2027-01-01T12:01:06Z"):
    host.call_tool("home_arm", {"mode": "away", "now": start})
    result = host.call_tool("home_evaluate", {"now": done})
    assert result["state"]["state"] == "armed"


def _trigger_alarm(host):
    _arm_done(host)
    opened = host.call_tool("home_sensors", {"action": "ingest", "sensor_id": "front_door", "status": "open", "now": "2027-01-01T12:02:00Z"})
    assert opened["state"]["state"] == "entry_pending"
    alarm = host.call_tool("home_evaluate", {"now": "2027-01-01T12:02:03Z"})
    assert alarm["state"]["state"] == "alarm"
    return alarm["state"]["incident_id"]


def _without_gateway(tmp_path):
    data = json.loads(fixture_path("site.json").read_text(encoding="utf-8"))
    data.pop("authority_gateway", None)
    path = tmp_path / "no-gateway.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_dial_plan_mapping_and_unknown_country():
    dialplan = submodule("dialplan")
    assert dialplan.resolve_country("CA")[0] == "CA"
    assert dialplan.resolve_country("Canada")[1]["primary"] == "911"
    assert dialplan.resolve_country("uk")[1]["primary"] == "999"
    assert dialplan.resolve_country("AU")[1]["primary"] == "000"
    assert dialplan.resolve_country("NZ")[1]["primary"] == "111"
    assert dialplan.resolve_country("DE")[1]["primary"] == "112"
    assert dialplan.resolve_country("JP")[1]["police"] == "110"
    assert dialplan.resolve_country("JP")[1]["fire"] == "119"
    assert dialplan.number_for("GB", "fire") == "999"
    try:
        dialplan.resolve_country("Atlantis")
        raise AssertionError("unknown country should fail")
    except Exception as exc:
        assert getattr(exc, "reason", None) == "unsupported_country"


def test_escalation_plan_call_tree_script_and_token(make_host):
    host = make_host()
    import_fixture(host)
    incident_id = _trigger_alarm(host)
    plan = host.call_tool("home_escalate_plan", {"now": "2027-01-01T12:02:06Z"})
    assert plan["incident_id"] == incident_id
    assert plan["dial_number"] == "911"
    assert plan["country"] == "CA"
    assert plan["recommended_service"] == "police"
    assert plan["service_number"] == "911"
    assert re.fullmatch(r"CONFIRM-[0-9A-F]{8}", plan["confirm_token"])
    assert plan["confirm_required"] is True
    assert plan["never_dials_emergency_services"] is True
    assert plan["authority_status"] == "not_confirmed"
    assert plan["authority_webhook_configured"] is True
    tree = plan["call_tree"]
    assert [entry["contact_id"] for entry in tree] == ["alice", "bob", "carol"]
    assert [entry["delay_seconds"] for entry in tree] == [0, 60, 120]
    assert [entry["call_after_seconds"] for entry in tree] == [0, 60, 180]
    assert tree[0]["phone"] == "+15555550100" and tree[0]["keyholder"] is True
    script = plan["read_aloud_script"]
    for needle in ("Maple House", "123 Example Lane, Testville", "intrusion alarm", "Front Door", "911", incident_id, "Alice"):
        assert needle in script
    assert "confirm" not in script.lower() or "security alert" in script.lower()
    events = host.call_tool("home_events", {"kinds": ["authority_plan_generated"], "now": "2027-01-01T12:02:07Z"})
    assert events["count"] == 1
    assert plan["confirm_token"] not in json.dumps(events["events"])


def test_incident_get_hides_confirm_token(make_host):
    host = make_host()
    import_fixture(host)
    incident_id = _trigger_alarm(host)
    plan = host.call_tool("home_escalate_plan", {"now": "2027-01-01T12:02:06Z"})
    incident = host.call_tool("home_incident", {"action": "get", "incident_id": incident_id, "now": "2027-01-01T12:02:07Z"})
    assert incident["incident"]["has_confirm_token"] is True
    assert plan["confirm_token"] not in repr(incident)
    assert "authority_token" not in repr(incident)


def test_life_safety_plan_uses_fire_number_and_smoke_language(make_host):
    host = make_host()
    import_fixture(host, "site.yaml")
    tripped = host.call_tool("home_sensors", {"action": "ingest", "sensor_id": "smoke_hall", "status": "tripped", "now": "2027-01-01T12:00:30Z"})
    assert tripped["state"]["state"] == "alarm"
    plan = host.call_tool("home_escalate_plan", {"now": "2027-01-01T12:00:31Z"})
    assert plan["dial_number"] == "999"
    assert plan["recommended_service"] == "fire"
    assert plan["service_number"] == "999"
    assert "smoke alarm" in plan["read_aloud_script"]
    assert "Hall Smoke" in plan["read_aloud_script"]


def test_confirm_requires_explicit_token_and_rejects_wrong(make_host, fake_http):
    host = make_host()
    import_fixture(host)
    _trigger_alarm(host)
    empty = host.call_tool("home_confirm_authority_call", {"confirm_token": "", "now": "2027-01-01T12:02:05Z"})
    assert_tool_error(empty, "confirm_token_required")
    plan = host.call_tool("home_escalate_plan", {"now": "2027-01-01T12:02:06Z"})
    before = len(fake_http.requests)
    wrong = host.call_tool("home_confirm_authority_call", {"confirm_token": "CONFIRM-DEADBEEF", "now": "2027-01-01T12:02:07Z"})
    err = assert_tool_error(wrong, "invalid_token")
    assert plan["confirm_token"] not in err.message
    assert len(fake_http.requests) == before
    events = host.call_tool("home_events", {"kinds": ["authority_call_token_rejected"], "now": "2027-01-01T12:02:08Z"})
    assert events["count"] == 1
    assert plan["confirm_token"] not in json.dumps(events["events"])


def test_confirm_with_gateway_posts_call_request_once(make_host, fake_http):
    host = make_host()
    import_fixture(host)
    incident_id = _trigger_alarm(host)
    plan = host.call_tool("home_escalate_plan", {"now": "2027-01-01T12:02:06Z"})
    after_plan = len(fake_http.requests)
    result = host.call_tool("home_confirm_authority_call", {
        "confirm_token": plan["confirm_token"], "confirmed_by": "Alice Owner",
        "now": "2027-01-01T12:02:07Z",
    })
    assert result["status"] == "call_requested"
    assert result["confirmed"] is True
    assert result["request_sent"] is True
    assert result["dialled"] is False
    assert result["http_status"] == 200
    assert result["dial_number"] == "911"
    voice = fake_http.requests[-1]
    assert voice["url"] == "https://voice.example.test/call"
    assert voice["headers"]["Authorization"] == "Bearer voice-secret"
    payload = voice["json"]
    assert payload["incident_id"] == incident_id
    assert payload["dial_number"] == "911"
    assert payload["service"] == "police"
    assert payload["service_number"] == "911"
    assert payload["confirmed_by"] == "Alice Owner"
    assert payload["read_aloud_script"] == plan["read_aloud_script"]
    assert len(payload["call_tree"]) == 3
    assert "gateway" in payload["instruction"].lower()
    assert payload["confirmed_at_iso"] == "2027-01-01T12:02:07Z"
    count_after = len(fake_http.requests)
    again = host.call_tool("home_confirm_authority_call", {"confirm_token": plan["confirm_token"], "now": "2027-01-01T12:02:08Z"})
    err = assert_tool_error(again, "already_confirmed")
    assert err.details["authority_status"] == "call_requested"
    assert len(fake_http.requests) == count_after
    incident = host.call_tool("home_incident", {"action": "get", "incident_id": incident_id, "now": "2027-01-01T12:02:09Z"})
    assert incident["incident"]["authority_status"] == "call_requested"
    assert incident["authority"]["dialled_by_plugin"] is False
    events = host.call_tool("home_events", {"now": "2027-01-01T12:02:09Z"})
    confirmed = [ev for ev in events["events"] if ev["kind"] == "authority_call_confirmed"]
    requested = [ev for ev in events["events"] if ev["kind"] == "authority_call_requested"]
    assert len(confirmed) == 1 and len(requested) == 1
    assert plan["confirm_token"] not in json.dumps(events["events"])


def test_confirm_without_gateway_marks_ready_to_dial(make_host, fake_http, tmp_path):
    host = make_host()
    host.call_tool("home_import", {"path": str(_without_gateway(tmp_path)), "now": NOW})
    _trigger_alarm(host)
    plan = host.call_tool("home_escalate_plan", {"now": "2027-01-01T12:02:06Z"})
    assert plan["authority_webhook_configured"] is False
    result = host.call_tool("home_confirm_authority_call", {"confirm_token": plan["confirm_token"], "now": "2027-01-01T12:02:07Z"})
    assert result["status"] == "ready_to_dial"
    assert result["request_sent"] is False
    assert result["dialled"] is False
    assert "dial 911" in result["message"] or "must dial 911" in result["message"]
    assert all("voice.example.test" not in req["url"] for req in fake_http.requests)
    events = host.call_tool("home_events", {"kinds": ["authority_call_ready_to_dial"], "now": "2027-01-01T12:02:08Z"})
    assert events["count"] == 1
    again = host.call_tool("home_confirm_authority_call", {"confirm_token": plan["confirm_token"], "now": "2027-01-01T12:02:09Z"})
    assert_tool_error(again, "already_confirmed")


def test_gateway_failure_keeps_confirmation_and_can_retry(make_host, fake_http):
    host = make_host()
    fake_http.on("POST", "voice.example.test/call", json_response({"error": "gateway offline"}, 503))
    import_fixture(host)
    incident_id = _trigger_alarm(host)
    plan = host.call_tool("home_escalate_plan", {"now": "2027-01-01T12:02:06Z"})
    failed = host.call_tool("home_confirm_authority_call", {"confirm_token": plan["confirm_token"], "now": "2027-01-01T12:02:07Z"})
    err = assert_tool_error(failed, "call_request_failed")
    assert err.details["http_status"] == 503
    incident = host.call_tool("home_incident", {"action": "get", "incident_id": incident_id, "now": "2027-01-01T12:02:08Z"})
    assert incident["incident"]["authority_status"] == "dispatch_failed"
    assert incident["incident"]["authority_confirmed_iso"] == "2027-01-01T12:02:07Z"
    # Replace the failing route with a healthy gateway, then retry with the same token.
    fake_http.routes = [("POST", "voice.example.test/call", json_response({"accepted": True}, 202))]
    retry = host.call_tool("home_confirm_authority_call", {"confirm_token": plan["confirm_token"], "now": "2027-01-01T12:02:20Z"})
    assert retry["status"] == "call_requested"
    assert retry["request_sent"] is True and retry["dialled"] is False
    events = host.call_tool("home_events", {"now": "2027-01-01T12:02:21Z"})
    assert len([ev for ev in events["events"] if ev["kind"] == "authority_call_confirmed"]) == 1
    assert len([ev for ev in events["events"] if ev["kind"] == "authority_call_failed"]) == 1
    assert len([ev for ev in events["events"] if ev["kind"] == "authority_call_requested"]) == 1


def test_confirm_on_closed_incident_is_invalid_state(make_host, fake_http):
    host = make_host()
    import_fixture(host)
    incident_id = _trigger_alarm(host)
    plan = host.call_tool("home_escalate_plan", {"now": "2027-01-01T12:02:06Z"})
    host.call_tool("home_incident", {"action": "close", "incident_id": incident_id, "now": "2027-01-01T12:02:07Z"})
    result = host.call_tool("home_confirm_authority_call", {"confirm_token": plan["confirm_token"], "incident_id": incident_id, "now": "2027-01-01T12:02:08Z"})
    err = assert_tool_error(result, "invalid_state")
    assert err.details["state"] == "closed"
    assert all("voice.example.test" not in req["url"] for req in fake_http.requests)


def test_manual_incident_lifecycle_timeline_and_evidence(make_host):
    host = make_host()
    import_fixture(host)
    opened = host.call_tool("home_incident", {
        "action": "open", "incident_type": "suspicious_activity",
        "summary": "Person seen trying the side gate", "severity": "medium",
        "note": "Neighbor called; no entry observed", "now": "2027-01-01T12:10:00Z",
    })
    inc_id = opened["incident"]["incident_id"]
    assert opened["incident"]["type"] == "suspicious_activity"
    assert opened["incident"]["status"] == "open"
    assert opened["incident"]["severity"] == "medium"
    assert opened["evidence"][0]["kind"] == "note"
    updated = host.call_tool("home_incident", {
        "action": "update", "incident_id": inc_id, "evidence": "Side gate camera frame reviewed; no damage",
        "severity": "high", "now": "2027-01-01T12:11:00Z",
    })
    assert updated["incident"]["severity"] == "high"
    assert any("camera frame" in item["summary"] for item in updated["evidence"])
    ack = host.call_tool("home_incident", {"action": "acknowledge", "incident_id": inc_id, "now": "2027-01-01T12:12:00Z"})
    assert ack["incident"]["status"] == "acknowledged"
    listed = host.call_tool("home_incident", {"action": "list", "status_filter": "acknowledged", "now": "2027-01-01T12:12:01Z"})
    assert listed["count"] == 1 and listed["incidents"][0]["incident_id"] == inc_id
    closed = host.call_tool("home_incident", {"action": "close", "incident_id": inc_id, "resolution": "Neighbor confirmed; false concern", "now": "2027-01-01T12:13:00Z"})
    assert closed["incident"]["status"] == "closed"
    assert closed["incident"]["resolution"] == "Neighbor confirmed; false concern"
    kinds = [ev["kind"] for ev in closed["timeline"]]
    for expected in ("incident_opened", "incident_updated", "incident_acknowledged", "incident_closed"):
        assert expected in kinds
    bad_update = host.call_tool("home_incident", {"action": "update", "incident_id": inc_id, "note": "late", "now": "2027-01-01T12:14:00Z"})
    assert_tool_error(bad_update, "invalid_state")


def test_report_contains_required_sections_and_no_secrets(make_host, fake_http):
    host = make_host()
    import_fixture(host)
    incident_id = _trigger_alarm(host)
    host.call_tool("home_device_command", {"device_id": "light_hall", "command": "light_off", "now": "2027-01-01T12:02:04Z"})
    plan = host.call_tool("home_escalate_plan", {"now": "2027-01-01T12:02:05Z"})
    host.call_tool("home_confirm_authority_call", {"confirm_token": plan["confirm_token"], "confirmed_by": "Alice", "now": "2027-01-01T12:02:06Z"})
    report = host.call_tool("home_report", {"incident_id": incident_id, "now": "2027-01-01T12:02:10Z"})
    assert report["format"] == "markdown"
    assert report["incident_id"] == incident_id
    md = report["markdown"]
    for heading in (
        "# Home Security Incident Report — Maple House",
        "## Incident", "## Chronology (UTC)", "## Actions Taken", "## Sensor Evidence",
        "## Escalation & Authority", "## Audit Trail",
    ):
        assert heading in md
    assert incident_id in md
    assert "Intrusion alarm" in md
    assert "Front Door" in md
    assert "911" in md
    assert "call requested" in md.lower()
    assert "never places an emergency call" in md.lower() or "never dials" in md.lower()
    assert "append-only" in md.lower()
    for secret in (plan["confirm_token"], "1234", "9999", "device-secret", "voice-secret"):
        assert secret not in md
    assert report["event_count"] >= 5


def test_report_defaults_to_latest_incident_even_after_close(make_host):
    host = make_host()
    import_fixture(host)
    incident_id = _trigger_alarm(host)
    host.call_tool("home_incident", {"action": "close", "incident_id": incident_id, "resolution": "test", "now": "2027-01-01T12:02:05Z"})
    report = host.call_tool("home_report", {"now": "2027-01-01T12:02:10Z"})
    assert report["incident_id"] == incident_id


def test_site_report_when_no_incident_exists(make_host):
    host = make_host()
    import_fixture(host)
    report = host.call_tool("home_report", {"now": "2027-01-01T12:05:00Z"})
    assert report["incident_id"] is None
    md = report["markdown"]
    assert "# Home Security Site Report — Maple House" in md
    assert "## Sensor Snapshot" in md
    assert "## Chronology (UTC)" in md
    assert "Events in window:** 1" in md  # site_imported
    assert "site imported" in md
    assert "never dials emergency services" in md
    assert "911" in md


def test_schedule_night_arm_then_morning_disarm(make_host):
    host = make_host()
    import_fixture(host)
    # Sunday 2027-01-03 23:00 America/Toronto == Monday 2027-01-04T04:00:00Z
    armed = host.call_tool("home_schedule_check", {"now": "2027-01-04T04:00:00Z"})
    assert armed["due"] == 1 and armed["applied"] == 1
    entry = armed["entries"][0]
    assert entry["schedule_id"] == "night_arm"
    assert entry["state_after"]["state"] == "exit_pending"
    assert armed["state"]["mode"] == "night"
    again = host.call_tool("home_schedule_check", {"now": "2027-01-04T04:00:02Z"})
    assert again["due"] == 0
    ready = host.call_tool("home_evaluate", {"now": "2027-01-04T04:00:06Z"})
    assert ready["state"]["state"] == "armed"
    # Monday 2027-01-04 07:00 America/Toronto == 12:00:00Z
    disarmed = host.call_tool("home_schedule_check", {"now": "2027-01-04T12:00:00Z"})
    assert disarmed["due"] == 1 and disarmed["applied"] == 1
    assert disarmed["entries"][0]["schedule_id"] == "morning_disarm"
    assert disarmed["state"]["state"] == "idle"
    events = host.call_tool("home_events", {"kinds": ["schedule_applied"], "now": "2027-01-04T12:00:01Z"})
    assert events["count"] == 2


def test_schedule_window_boundaries(make_host):
    host = make_host()
    import_fixture(host)
    before = host.call_tool("home_schedule_check", {"now": "2027-01-04T03:59:00Z"})
    assert before["due"] == 0
    # Window 300s from 04:00:00Z -> 04:04:00Z is inside, 04:05:00Z is exactly outside.
    inside = host.call_tool("home_schedule_check", {"now": "2027-01-04T04:04:00Z"})
    assert inside["due"] == 1
    assert inside["entries"][0]["scheduled_for"] == "2027-01-04T04:00:00Z"
    # A fresh host shows 04:05:00Z is no longer inside the exclusive window.
    host2 = make_host()
    import_fixture(host2)
    outside = host2.call_tool("home_schedule_check", {"now": "2027-01-04T04:05:00Z"})
    assert outside["due"] == 0


def test_schedule_arm_skips_when_zone_open_and_marks_handled(make_host):
    host = make_host()
    import_fixture(host)
    host.call_tool("home_sensors", {"action": "ingest", "sensor_id": "front_door", "status": "open", "now": "2027-01-04T03:59:00Z"})
    result = host.call_tool("home_schedule_check", {"now": "2027-01-04T04:00:00Z"})
    assert result["due"] == 1 and result["applied"] == 0 and result["skipped"] == 1
    entry = result["entries"][0]
    assert entry["reason"] == "zone_open"
    assert result["state"]["state"] == "idle"
    repeat = host.call_tool("home_schedule_check", {"now": "2027-01-04T04:01:00Z"})
    assert repeat["due"] == 0
    events = host.call_tool("home_events", {"kinds": ["schedule_skipped", "arm_blocked"], "now": "2027-01-04T04:01:01Z"})
    kinds = [ev["kind"] for ev in events["events"]]
    assert "schedule_skipped" in kinds and "arm_blocked" in kinds


def test_schedule_disarm_never_clears_active_alarm(make_host):
    host = make_host()
    import_fixture(host)
    # Arm at 11:59 and trip a zero-delay sensor before the 12:00 disarm schedule.
    _arm_done(host, "2027-01-04T11:59:00Z", "2027-01-04T11:59:06Z")
    host.call_tool("home_sensors", {"action": "ingest", "sensor_id": "back_window", "status": "open", "now": "2027-01-04T11:59:10Z"})
    assert host.call_tool("home_status", {"now": "2027-01-04T11:59:11Z"})["alarm"]["state"] == "alarm"
    result = host.call_tool("home_schedule_check", {"now": "2027-01-04T12:00:00Z"})
    assert result["due"] == 1 and result["applied"] == 0
    entry = result["entries"][0]
    assert entry["reason"] == "alarm_active"
    assert result["state"]["state"] in ("alarm", "escalating")