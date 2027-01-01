"""User codes: PBKDF2 hashing, roles, lockout, duress and user management."""

from __future__ import annotations

import pytest
from hermes_sdk.tools import ArgumentError

from conftest import NOW, assert_tool_error, import_fixture, submodule


def _arm_done(host, t="2027-01-01T12:01:00Z", done="2027-01-01T12:01:06Z"):
    host.call_tool("home_arm", {"mode": "away", "now": t})
    result = host.call_tool("home_evaluate", {"now": done})
    assert result["state"]["state"] == "armed"


def test_hash_code_uses_random_salt_and_verifies():
    security = submodule("security")
    first = security.hash_code("1234")
    second = security.hash_code("1234")
    assert first["hash"] != second["hash"]
    assert first["salt"] != second["salt"]
    assert len(first["salt"]) == 32 and len(first["hash"]) == 64
    assert security.verify_code("1234", first) is True
    assert security.verify_code("4321", first) is False
    assert security.verify_code("", first) is False


def test_validate_code_rejects_bad_shapes():
    security = submodule("security")
    for bad in ("", "123", "1234567890123", "12 34", "12-34", "abcd!", 1234, None):
        with pytest.raises(Exception) as excinfo:
            security.validate_code(bad)
        assert getattr(excinfo.value, "reason", None) == "invalid_code"


def test_owner_and_member_codes_disarm_guest_is_refused(make_host):
    host = make_host()
    import_fixture(host)
    _arm_done(host)
    owner = host.call_tool("home_disarm", {"code": "1234", "now": "2027-01-01T12:02:00Z"})
    assert owner["state"] == "idle" and owner["role"] == "owner" and owner["user_id"] == "alice"
    _arm_done(host, "2027-01-01T12:03:00Z", "2027-01-01T12:03:06Z")
    member = host.call_tool("home_disarm", {"code": "2468", "now": "2027-01-01T12:04:00Z"})
    assert member["state"] == "idle" and member["role"] == "member" and member["user_id"] == "dana"
    _arm_done(host, "2027-01-01T12:05:00Z", "2027-01-01T12:05:06Z")
    guest = host.call_tool("home_disarm", {"code": "1357", "now": "2027-01-01T12:06:00Z"})
    err = assert_tool_error(guest, "forbidden_role")
    assert err.details["role"] == "guest"
    assert host.call_tool("home_status", {"now": "2027-01-01T12:06:01Z"})["alarm"]["state"] == "armed"


def test_bad_codes_lock_keypad_after_five_attempts(make_host):
    host = make_host()
    import_fixture(host)
    base = 1798804800  # 2027-01-01T12:00:00Z
    for offset in range(4):
        result = host.call_tool("home_disarm", {"code": "7777", "now": base + offset})
        err = assert_tool_error(result, "bad_code")
        assert err.details["attempts_remaining"] == 4 - offset
    fifth = host.call_tool("home_disarm", {"code": "7777", "now": base + 4})
    err = assert_tool_error(fifth, "locked_out")
    assert err.details["retry_after"] == 300
    # Even the valid code is refused while the keypad is locked.
    locked = host.call_tool("home_disarm", {"code": "1234", "now": base + 4 + 299})
    err = assert_tool_error(locked, "locked_out")
    assert err.details["retry_after"] == 1
    # After five minutes the valid code works again (idle -> already_disarmed success).
    unlocked = host.call_tool("home_disarm", {"code": "1234", "now": base + 4 + 300})
    assert unlocked["disarmed"] is True
    assert host.call_tool("home_users", {"action": "list", "now": base + 304})["lockout"]["locked"] is False


def test_failures_outside_five_minute_window_reset(make_host):
    host = make_host()
    import_fixture(host)
    base = 1798804800
    for offset in range(4):
        assert_tool_error(host.call_tool("home_disarm", {"code": "7777", "now": base + offset}), "bad_code")
    # First failure was at base; basel+304 is beyond the 300s window, so the counter resets.
    after_window = host.call_tool("home_disarm", {"code": "7777", "now": base + 304})
    err = assert_tool_error(after_window, "bad_code")
    assert err.details["attempts_remaining"] == 4
    assert host.call_tool("home_disarm", {"code": "1234", "now": base + 305})["disarmed"] is True


def test_users_unlock_clears_lockout(make_host):
    host = make_host()
    import_fixture(host)
    base = 1798804800
    for offset in range(5):
        host.call_tool("home_disarm", {"code": "7777", "now": base + offset})
    assert host.call_tool("home_disarm", {"code": "1234", "now": base + 10}).details["reason"] == "locked_out"
    unlocked = host.call_tool("home_users", {"action": "unlock", "now": base + 11})
    assert unlocked["unlocked"] is True and unlocked["lockout"]["locked"] is False
    assert host.call_tool("home_disarm", {"code": "1234", "now": base + 12})["disarmed"] is True


def test_auth_events_never_contain_the_code_attempted(make_host):
    host = make_host()
    import_fixture(host)
    base = 1798804800
    host.call_tool("home_disarm", {"code": "7777", "now": base})
    host.call_tool("home_disarm", {"code": "7777", "now": base + 1})
    events = host.call_tool("home_events", {"kinds": ["auth_failed"], "now": base + 2})
    assert events["count"] == 2
    for event in events["events"]:
        text = event["summary"] + repr(event["data"])
        assert "7777" not in text
        assert event["actor"] == "keypad"
        assert event["data"]["auth"] is True


def test_duress_code_disarms_silently_and_opens_duress_incident(make_host, fake_http):
    host = make_host()
    import_fixture(host)
    _arm_done(host)
    result = host.call_tool("home_disarm", {"code": "9999", "now": "2027-01-01T12:02:00Z"})
    assert result["disarmed"] is True
    assert result["duress"] is True
    assert result["silent"] is True
    assert result["state"] == "idle"
    incident_id = result["incident_id"]
    incident = host.call_tool("home_incident", {"action": "get", "incident_id": incident_id, "now": "2027-01-01T12:02:01Z"})
    assert incident["incident"]["type"] == "duress"
    assert incident["incident"]["severity"] == "critical"
    assert incident["incident"]["status"] == "open"
    assert "silently" in incident["incident"]["summary"]
    kinds = [ev["kind"] for ev in incident["timeline"]]
    assert "duress_disarm" in kinds
    assert "notify_sent" in kinds
    # Silent: no siren device command and no HTTP call to the device webhook.
    assert not any(ev["kind"] == "device_command" for ev in incident["timeline"])
    assert all("device.example.test" not in req["url"] for req in fake_http.requests)
    # Notifiers still receive the silent duress alert.
    assert any("ntfy.sh" in req["url"] for req in fake_http.requests)
    json_req = next(req for req in fake_http.requests if req["json"])
    assert json_req["json"]["title"] == "Silent duress alarm"
    assert json_req["json"]["event_kind"] == "duress_disarm"


def test_duress_during_active_alarm_replaces_incident_silently(make_host):
    host = make_host()
    import_fixture(host)
    _arm_done(host)
    host.call_tool("home_sensors", {"action": "ingest", "sensor_id": "back_window", "status": "open", "now": "2027-01-01T12:02:00Z"})
    alarm_id = host.call_tool("home_status", {"now": "2027-01-01T12:02:01Z"})["alarm"]["incident_id"]
    result = host.call_tool("home_disarm", {"code": "9999", "now": "2027-01-01T12:02:02Z"})
    assert result["duress"] is True
    assert result["incident_id"] != alarm_id
    old = host.call_tool("home_incident", {"action": "get", "incident_id": alarm_id, "now": "2027-01-01T12:02:03Z"})
    assert old["incident"]["status"] == "resolved"
    new = host.call_tool("home_incident", {"action": "get", "incident_id": result["incident_id"], "now": "2027-01-01T12:02:03Z"})
    assert new["incident"]["type"] == "duress"


def test_users_list_never_exposes_hash_salt_or_code(make_host):
    host = make_host()
    import_fixture(host)
    users = host.call_tool("home_users", {"action": "list", "now": NOW})
    text = repr(users)
    for secret in ("1234", "9999", "2468", "1357"):
        assert secret not in text
    assert "hash" not in text.lower() and "salt" not in text.lower()
    assert users["count"] == 3
    alice = next(u for u in users["users"] if u["user_id"] == "alice")
    assert alice["role"] == "owner" and alice["credential_count"] == 2
    labels = {c["label"]: c["duress"] for c in alice["credentials_meta"]}
    assert labels == {"primary": False, "duress": True}


def test_add_user_with_duress_code_then_use_it(make_host):
    host = make_host()
    import_fixture(host)
    added = host.call_tool("home_users", {
        "action": "add", "user_id": "erin", "name": "Erin", "role": "member",
        "code": "8642", "duress_code": "8643", "now": "2027-01-01T12:00:10Z",
    })
    assert added["added"] is True and added["user"]["credential_count"] == 2
    _arm_done(host, "2027-01-01T12:01:00Z", "2027-01-01T12:01:06Z")
    normal = host.call_tool("home_disarm", {"code": "8642", "now": "2027-01-01T12:02:00Z"})
    assert normal["user_id"] == "erin" and normal["duress"] is False and normal["state"] == "idle"
    _arm_done(host, "2027-01-01T12:03:00Z", "2027-01-01T12:03:06Z")
    duress = host.call_tool("home_disarm", {"code": "8643", "now": "2027-01-01T12:04:00Z"})
    assert duress["duress"] is True and duress["silent"] is True
    assert duress["incident_id"].startswith("inc-")


def test_add_user_rejects_duplicate_user_and_duplicate_code(make_host):
    host = make_host()
    import_fixture(host)
    dup_user = host.call_tool("home_users", {"action": "add", "user_id": "dana", "name": "Dana 2", "code": "5555", "now": NOW})
    assert_tool_error(dup_user, "duplicate_user")
    dup_code = host.call_tool("home_users", {"action": "add", "user_id": "frank", "name": "Frank", "code": "1234", "now": NOW})
    err = assert_tool_error(dup_code, "duplicate_code")
    assert "1234" not in err.message
    short = host.call_tool("home_users", {"action": "add", "user_id": "frank", "name": "Frank", "code": "12", "now": NOW})
    assert_tool_error(short, "invalid_code")


def test_set_code_replaces_old_code_and_keeps_active(make_host):
    host = make_host()
    import_fixture(host)
    changed = host.call_tool("home_users", {"action": "set_code", "user_id": "dana", "code": "8642", "now": "2027-01-01T12:00:10Z"})
    assert changed["updated"] is True
    assert changed["user"]["credential_count"] == 1
    bad = host.call_tool("home_disarm", {"code": "2468", "now": "2027-01-01T12:00:11Z"})
    assert_tool_error(bad, "bad_code")
    _arm_done(host, "2027-01-01T12:01:00Z", "2027-01-01T12:01:06Z")
    good = host.call_tool("home_disarm", {"code": "8642", "now": "2027-01-01T12:02:00Z"})
    assert good["user_id"] == "dana" and good["state"] == "idle"


def test_remove_user_disables_codes_and_flags_missing_owner(make_host):
    host = make_host()
    import_fixture(host)
    removed = host.call_tool("home_users", {"action": "remove", "user_id": "alice", "now": NOW})
    assert removed["removed"] is True
    assert removed["owner_warning"] is True  # Alice was the only owner
    bad = host.call_tool("home_disarm", {"code": "1234", "now": NOW})
    assert_tool_error(bad, "bad_code")
    # Another active user still works for auth (member).
    _arm_done(host, "2027-01-01T12:01:00Z", "2027-01-01T12:01:06Z")
    assert host.call_tool("home_disarm", {"code": "2468", "now": "2027-01-01T12:02:00Z"})["state"] == "idle"


def test_arm_code_roles_and_duress_refusal(make_host):
    host = make_host()
    import_fixture(host, "site.yaml")  # exit delay 0, owner 4242, duress 0000
    member = host.call_tool("home_arm", {"mode": "away", "code": "4242", "now": NOW})
    assert member["state"] == "armed"
    host.call_tool("home_disarm", {"code": "4242", "now": "2027-01-01T12:00:10Z"})
    duress_arm = host.call_tool("home_arm", {"mode": "away", "code": "0000", "now": "2027-01-01T12:00:20Z"})
    assert_tool_error(duress_arm, "forbidden_role")
    assert host.call_tool("home_status", {"now": "2027-01-01T12:00:21Z"})["alarm"]["state"] == "idle"


def test_disarm_requires_code_argument(make_host):
    host = make_host()
    import_fixture(host)
    with pytest.raises(ArgumentError):
        host.call_tool("home_disarm", {})


def test_disarm_blank_code_is_bad_code(make_host):
    host = make_host()
    import_fixture(host)
    with pytest.raises(ArgumentError):
        host.call_tool("home_disarm", {"code": "", "now": NOW})