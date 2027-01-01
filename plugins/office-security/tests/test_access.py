"""Badge-swipe decision engine: access rules, schedules, modes and anti-passback."""

from __future__ import annotations

import copy

import pytest

from conftest import MON_0800, MON_0900, MON_1800, MON_2100, NOW, SITE, import_site, swipe
from hermes_sdk import ToolError
from hermes_sdk.tools import ArgumentError


def test_allow_inside_schedule_records_presence_and_unlocks(loaded):
    out = swipe(loaded, "B-1001", "main", when=MON_0900)
    assert out["allowed"] is True and out["reason"] == "allowed"
    assert out["direction"] == "in" and out["mode"] == "normal" and out["override"] == "normal"
    assert out["badge"]["id"] == "B-1001" and out["badge"]["holder"] == "Alice Example"
    assert out["door"]["id"] == "main"
    assert out["unlock"] == {"issued": True, "driver": "simulated", "status": None, "detail": "simulated"}
    assert out["door_state"]["lock_state"] == "unlocked"
    assert out["door_state"]["unlock_until"] == "2027-01-04T14:00:05Z"
    presence = loaded.call_tool("office_presence", {})
    assert presence["total"] == 1
    assert presence["employees"][0]["name"] == "Alice Example"
    allowed_events = loaded.call_tool("office_events", {"kind": "access_allowed"})
    assert allowed_events["count"] == 1
    assert allowed_events["events"][0]["badge_id"] == "B-1001"
    assert loaded.call_tool("office_events", {"kind": "unlock_issued"})["count"] == 1


def test_auto_direction_flips_on_the_next_swipe(loaded):
    first = swipe(loaded, "B-1001", "main", when=MON_0900)
    second = swipe(loaded, "B-1001", "main", when="2027-01-04T14:00:10Z")
    assert first["direction"] == "in" and second["direction"] == "out"
    assert second["allowed"] is True
    assert loaded.call_tool("office_presence", {})["total"] == 0
    events = loaded.call_tool("office_events", {"kind": "access_allowed"})
    assert [e["detail"]["direction"] for e in events["events"]] == ["in", "out"]


def test_explicit_directions_enforce_anti_passback(loaded):
    first = swipe(loaded, "B-1001", "main", when=MON_0900, direction="in")
    assert first["allowed"] is True
    again = swipe(loaded, "B-1001", "main", when="2027-01-04T14:00:10Z", direction="in")
    assert again["allowed"] is False and again["reason"] == "anti_passback_violation"
    out = swipe(loaded, "B-1001", "main", when="2027-01-04T14:00:20Z", direction="out")
    assert out["allowed"] is True and out["direction"] == "out"
    extra_out = swipe(loaded, "B-1001", "main", when="2027-01-04T14:00:30Z", direction="out")
    assert extra_out["allowed"] is False and extra_out["reason"] == "anti_passback_violation"


def test_anti_passback_out_without_entry_is_a_violation(loaded):
    out = swipe(loaded, "B-1001", "main", when=MON_0900, direction="out")
    assert out["allowed"] is False and out["reason"] == "anti_passback_violation"
    assert "no matching entry" in out["detail"]
    denied = loaded.call_tool("office_events", {"kind": "access_denied"})
    assert denied["events"][0]["detail"]["reason"] == "anti_passback_violation"


def test_unknown_badge_is_denied_and_logged(loaded):
    out = swipe(loaded, "B-9999", "main", when=MON_0900)
    assert out["allowed"] is False and out["reason"] == "unknown_badge"
    assert out["badge"] is None and out["unlock"] is None
    assert out["direction"] == "in"
    assert loaded.call_tool("office_presence", {})["total"] == 0
    denied = loaded.call_tool("office_events", {"kind": "access_denied"})
    assert denied["count"] == 1 and denied["events"][0]["detail"]["reason"] == "unknown_badge"


def test_unknown_door_is_a_tool_error(loaded):
    out = swipe(loaded, "B-1001", "roof", when=MON_0900)
    assert isinstance(out, ToolError)
    assert out.details["reason"] == "unknown_door"


def test_expired_badge_is_denied(loaded):
    out = swipe(loaded, "B-1005", "main", when=MON_0900)
    assert out["allowed"] is False and out["reason"] == "expired"
    assert "2026-12-31" in out["detail"]


@pytest.mark.parametrize("badge,reason", [("B-1006", "lost"), ("B-1007", "suspended"), ("B-1010", "revoked")])
def test_lost_suspended_and_revoked_badges_are_denied(loaded, badge, reason):
    out = swipe(loaded, badge, "main", when=MON_0900)
    assert out["allowed"] is False and out["reason"] == reason


def test_outside_schedule_is_denied_without_unlocking(loaded):
    out = swipe(loaded, "B-1001", "main", when=MON_2100)
    assert out["allowed"] is False and out["reason"] == "not_in_schedule"
    assert out["unlock"] is None
    doors = loaded.call_tool("office_doors", {"door": "main", "now": MON_2100})
    assert doors["doors"][0]["lock_state"] == "locked"
    assert loaded.call_tool("office_presence", {})["total"] == 0
    assert loaded.call_tool("office_events", {"kind": "unlock_issued"})["count"] == 0


def test_schedule_window_boundaries_are_start_inclusive_end_exclusive(loaded):
    at_start = swipe(loaded, "B-1001", "main", when=MON_0800)
    assert at_start["allowed"] is True
    at_end = swipe(loaded, "B-1001", "main", when=MON_1800, direction="out")
    assert at_end["allowed"] is False and at_end["reason"] == "not_in_schedule"


def test_group_mismatch_is_no_clearance(loaded):
    out = swipe(loaded, "B-1002", "main", when=MON_0900)
    assert out["allowed"] is False and out["reason"] == "no_clearance"
    assert "groups" in out["detail"]


def test_clearance_level_mismatch_is_no_clearance(loaded):
    out = swipe(loaded, "B-1009", "main", when=MON_0900)
    assert out["allowed"] is False and out["reason"] == "no_clearance"
    assert "clearance 0" in out["detail"] and "required 1" in out["detail"]


def test_escort_required_door(loaded):
    denied = swipe(loaded, "B-1004", "server", when=MON_0900)
    assert denied["allowed"] is False and denied["reason"] == "escort_required"
    allowed = swipe(loaded, "B-1011", "server", when=MON_0900)
    assert allowed["allowed"] is True and allowed["badge"]["id"] == "B-1011"
    assert allowed["door_state"]["unlock_until"] == "2027-01-04T14:00:03Z"


def test_server_room_denies_outside_admin_group(loaded):
    out = swipe(loaded, "B-1001", "server", when=MON_0900)
    assert out["allowed"] is False and out["reason"] == "no_clearance"
    assert "admins" in out["detail"]


def test_lockdown_restricts_badges_but_allows_mode_allow_groups(make_host, tmp_path):
    config = copy.deepcopy(SITE)
    config["doors"][0]["access"]["groups"] = ["employees", "staff", "security"]
    config["badges"].append({
        "id": "B-1012", "holder": "Sam Security", "role": "security",
        "groups": ["security", "employees"], "clearance": 2,
    })
    host = make_host()
    import_site(host, tmp_path, config)
    mode = host.call_tool("office_mode", {"action": "set", "mode": "lockdown", "now": NOW})
    assert mode["mode"] == "lockdown"
    denied = swipe(host, "B-1001", "main", when=MON_0900)
    assert denied["allowed"] is False and denied["reason"] == "mode_restricted"
    allowed = swipe(host, "B-1012", "main", when=MON_0900)
    assert allowed["allowed"] is True and allowed["override"] == "lock"


def test_after_hours_mode_ignores_schedules_and_uses_after_hours_groups(loaded):
    mode = loaded.call_tool("office_mode", {"action": "set", "mode": "after_hours", "now": NOW})
    assert mode["mode"] == "after_hours"
    # Outside work_hours: schedule would deny, but after_hours mode ignores schedules.
    alice = swipe(loaded, "B-1001", "main", when=MON_2100)
    assert alice["allowed"] is True and alice["override"] == "after_hours"
    # A contractor is not in main's after_hours_groups (defaults to the door's groups).
    bob_main = swipe(loaded, "B-1002", "main", when=MON_2100)
    assert bob_main["allowed"] is False and bob_main["reason"] == "no_clearance"
    # ...but the dock's groups include contractors.
    bob_dock = swipe(loaded, "B-1002", "dock", when=MON_2100)
    assert bob_dock["allowed"] is True


def test_mode_unlock_override_allows_valid_badge_outside_schedule(make_host, tmp_path):
    config = copy.deepcopy(SITE)
    config["modes"]["after_hours"] = {"doors": {"*": "after_hours", "main": "unlock"}, "allow_groups": []}
    host = make_host()
    import_site(host, tmp_path, config)
    host.call_tool("office_mode", {"action": "set", "mode": "after_hours", "now": NOW})
    out = swipe(host, "B-1001", "main", when=MON_2100)
    assert out["allowed"] is True and out["override"] == "unlock"
    assert "held unlocked" in out["detail"]
    # Expired badges are still refused even on an unlocked door.
    expired = swipe(host, "B-1005", "main", when=MON_2100)
    assert expired["allowed"] is False and expired["reason"] == "expired"


def test_anti_passback_is_not_checked_when_mode_holds_door_unlocked(make_host, tmp_path):
    config = copy.deepcopy(SITE)
    config["modes"]["after_hours"] = {"doors": {"*": "after_hours", "main": "unlock"}, "allow_groups": []}
    host = make_host()
    import_site(host, tmp_path, config)
    host.call_tool("office_mode", {"action": "set", "mode": "after_hours", "now": NOW})
    first = swipe(host, "B-1001", "main", when=MON_2100, direction="in")
    second = swipe(host, "B-1001", "main", when=MON_2100, direction="in")
    assert first["allowed"] is True and second["allowed"] is True


def test_swipe_direction_schema_is_strict(loaded):
    with pytest.raises(ArgumentError):
        loaded.call_tool("office_badge_swipe", {"badge": "B-1001", "door": "main", "direction": "sideways"})
    with pytest.raises(ArgumentError):
        loaded.call_tool("office_badge_swipe", {"badge": "B-1001", "door": "main", "extra": 1})