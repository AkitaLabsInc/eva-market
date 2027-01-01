"""Presence, badge roster management, visitors and muster roll-call."""

from __future__ import annotations

import pytest

from conftest import MON_0900, NOW, submodule, swipe
from hermes_sdk import ToolError


def _add_visitor(host, *, name="Vince Visitor", nda=True, escort="Alice Example", when=NOW, **extra):
    args = {
        "action": "add", "name": name, "host": "Alice Example", "escort": escort,
        "company": "Acme Ltd", "purpose": "Meeting", "nda": nda, "now": when,
    }
    args.update(extra)
    return host.call_tool("office_visitors", args)


def _checkin_visitor(host, visitor_id, when=NOW):
    return host.call_tool("office_visitors", {"action": "check_in", "visitor_id": visitor_id, "now": when})


def test_presence_tracks_badge_in_and_out_swipes(loaded):
    swipe(loaded, "B-1001", "main", when=MON_0900)
    swipe(loaded, "B-1003", "main", when=MON_0900)
    swipe(loaded, "B-1002", "dock", when=MON_0900)
    summary = loaded.call_tool("office_presence", {})
    assert summary["total"] == 3
    assert summary["counts"] == {"employee": 2, "contractor": 1, "visitor": 0, "other": 0}
    assert {p["name"] for p in summary["employees"]} == {"Alice Example", "Carol Cleaner"}
    assert summary["contractors"][0]["name"] == "Bob Example"
    swipe(loaded, "B-1001", "main", when="2027-01-04T14:00:10Z")
    after = loaded.call_tool("office_presence", {})
    assert after["total"] == 2 and after["counts"]["employee"] == 1
    assert [p["name"] for p in after["employees"]] == ["Carol Cleaner"]


def test_presence_entry_carries_key_door_and_since(loaded):
    swipe(loaded, "B-1001", "main", when=MON_0900)
    person = loaded.call_tool("office_presence", {})["employees"][0]
    assert person["key"] == "badge:B-1001"
    assert person["door_id"] == "main" and person["since"] == MON_0900
    assert person["source"] == "badge" and person["role"] == "employee"


def test_badge_list_filters(loaded):
    all_badges = loaded.call_tool("office_presence", {"action": "badges", "now": NOW})
    assert all_badges["count"] == 11
    lost = loaded.call_tool("office_presence", {"action": "badges", "status": "lost", "now": NOW})
    assert [b["id"] for b in lost["badges"]] == ["B-1006"]
    expired = loaded.call_tool("office_presence", {"action": "badges", "status": "expired", "now": NOW})
    assert [b["id"] for b in expired["badges"]] == ["B-1005"]
    admins = loaded.call_tool("office_presence", {"action": "badges", "group": "admins", "now": NOW})
    assert {b["id"] for b in admins["badges"]} == {"B-1004", "B-1011"}
    query = loaded.call_tool("office_presence", {"action": "badges", "q": "admin", "now": NOW})
    assert {b["id"] for b in query["badges"]} == {"B-1004", "B-1011"}
    by_name = loaded.call_tool("office_presence", {"action": "badges", "q": "alice", "now": NOW})
    assert [b["id"] for b in by_name["badges"]] == ["B-1001"]
    suspended = loaded.call_tool("office_presence", {"action": "badges", "status": "suspended", "now": NOW})
    assert [b["id"] for b in suspended["badges"]] == ["B-1007"]


def test_badge_get_shows_static_door_eligibility(loaded):
    badge = loaded.call_tool("office_presence", {"action": "badge_get", "badge": "B-1001", "now": NOW})
    assert badge["id"] == "B-1001" and badge["status"] == "active"
    doors = {item["door"]: item for item in badge["doors"]}
    assert doors["main"]["eligible"] is True
    assert doors["server"]["groups_ok"] is False and doors["server"]["eligible"] is False
    assert doors["server"]["escort_required"] is True
    assert doors["dock"]["eligible"] is True and doors["lobby"]["eligible"] is True
    assert doors["main"]["anti_passback"] is True
    assert doors["main"]["schedules"] == ["work_hours"]
    mona = loaded.call_tool("office_presence", {"action": "badge_get", "badge": "B-1011", "now": NOW})
    assert {d["door"]: d for d in mona["doors"]}["server"]["eligible"] is True


def test_badge_get_and_status_errors(loaded):
    unknown = loaded.call_tool("office_presence", {"action": "badge_get", "badge": "B-0000", "now": NOW})
    assert isinstance(unknown, ToolError) and unknown.details["reason"] == "unknown_badge"
    missing = loaded.call_tool("office_presence", {"action": "badge_status", "status": "lost", "now": NOW})
    assert isinstance(missing, ToolError) and missing.details["reason"] == "invalid_input"
    unknown_status = loaded.call_tool("office_presence", {
        "action": "badge_status", "badge": "B-9999", "status": "lost", "now": NOW,
    })
    assert isinstance(unknown_status, ToolError) and unknown_status.details["reason"] == "unknown_badge"


def test_badge_status_change_blocks_then_reactivates(loaded):
    changed = loaded.call_tool("office_presence", {
        "action": "badge_status", "badge": "B-1001", "status": "suspended", "note": "review", "now": NOW,
    })
    assert changed["changed"] is True and changed["previous"] == "active" and changed["status"] == "suspended"
    assert changed["badge"]["status"] == "suspended" and changed["badge"]["status_note"] == "review"
    denied = swipe(loaded, "B-1001", "main", when=MON_0900)
    assert denied["allowed"] is False and denied["reason"] == "suspended"
    reactivated = loaded.call_tool("office_presence", {
        "action": "badge_status", "badge": "B-1001", "status": "active", "now": NOW,
    })
    assert reactivated["changed"] is True and reactivated["previous"] == "suspended"
    allowed = swipe(loaded, "B-1001", "main", when=MON_0900)
    assert allowed["allowed"] is True
    events = loaded.call_tool("office_events", {"kind": "badge_status_changed"})
    assert events["count"] == 2
    assert events["events"][0]["detail"] == {"from": "active", "to": "suspended", "note": "review"}
    assert events["events"][1]["detail"]["to"] == "active"


def test_badge_set_status_rejects_invalid_status_directly(host, tmp_path, plugin_module):
    from conftest import import_site

    import_site(host, tmp_path)
    people = submodule("people")
    db = submodule("db")
    util = submodule("util")
    with pytest.raises(util.OfficeError) as caught:
        with db.session(host.services.data_dir) as conn:
            people.badge_set_status(conn, badge_id="B-1001", status="weird", now=util.parse_now(NOW))
    assert caught.value.reason == "invalid_input"


def test_badge_add_runtime_badge_and_swipe(loaded):
    added = loaded.call_tool("office_presence", {
        "action": "badge_add", "holder": "Nora New", "role": "contractor", "clearance": 1,
        "expires": "2027-06-30", "now": NOW,
    })
    assert added["id"] == "R-0001" and added["source"] == "runtime"
    assert added["holder"] == "Nora New" and added["groups"] == ["contractor", "contractors"]
    assert added["status"] == "active" and added["expires"] == "2027-06-30" and added["expired"] is False
    second = loaded.call_tool("office_presence", {"action": "badge_add", "holder": "Omar Other", "now": NOW})
    assert second["id"] == "R-0002" and second["role"] == "employee" and second["groups"] == ["employee", "employees"]
    out = swipe(loaded, "R-0001", "dock", when=MON_0900)
    assert out["allowed"] is True and out["badge"]["id"] == "R-0001"
    missing = loaded.call_tool("office_presence", {"action": "badge_add", "now": NOW})
    assert isinstance(missing, ToolError) and missing.details["reason"] == "invalid_input"


def test_visitor_add_defaults(loaded):
    visitor = _add_visitor(loaded)
    assert visitor["id"] == "VIS-0001" and visitor["status"] == "expected"
    assert visitor["nda_signed"] is True and visitor["nda_at"] == NOW
    assert visitor["expires_at"] == "2027-01-04T17:00:00Z"  # NOW + 8h default
    assert visitor["host"] == "Alice Example" and visitor["escort"] == "Alice Example"
    assert visitor["badge"] is None and visitor["overdue"] is False
    fetched = loaded.call_tool("office_visitors", {"action": "get", "visitor_id": "VIS-0001", "now": NOW})
    assert fetched["name"] == "Vince Visitor" and fetched["company"] == "Acme Ltd"
    assert loaded.call_tool("office_events", {"kind": "visitor_added"})["count"] == 1


def test_visitor_add_requires_name(loaded):
    result = loaded.call_tool("office_visitors", {"action": "add", "now": NOW})
    assert isinstance(result, ToolError) and result.details["reason"] == "invalid_input"


def test_visitor_checkin_requires_nda_then_succeeds_after_recorded(loaded):
    visitor = _add_visitor(loaded, nda=False)
    assert visitor["nda_signed"] is False
    denied = _checkin_visitor(loaded, visitor["id"])
    assert isinstance(denied, ToolError) and denied.details["reason"] == "nda_missing"
    assert loaded.call_tool("office_visitors", {
        "action": "get", "visitor_id": visitor["id"], "now": NOW,
    })["status"] == "expected"
    signed = loaded.call_tool("office_visitors", {
        "action": "nda", "visitor_id": visitor["id"], "by": "Reception", "now": "2027-01-04T09:05:00Z",
    })
    assert signed["nda_signed"] is True and signed["nda_at"] == "2027-01-04T09:05:00Z"
    checked_in = _checkin_visitor(loaded, visitor["id"], when="2027-01-04T09:10:00Z")
    assert checked_in["visitor"]["status"] == "on_site"
    assert checked_in["visitor"]["badge"] == "VIS-0001"
    assert loaded.call_tool("office_events", {"kind": "visitor_nda_signed"})["count"] == 1


def test_visitor_checkin_issues_temp_badge_and_presence_then_checkout_revokes(loaded):
    visitor = _add_visitor(loaded)
    result = _checkin_visitor(loaded, visitor["id"])
    assert result["warnings"] == []
    assert result["visitor"]["status"] == "on_site" and result["visitor"]["badge"] == "VIS-0001"
    badge = result["badge"]
    assert badge["id"] == "VIS-0001" and badge["role"] == "visitor" and badge["groups"] == ["visitors"]
    assert badge["status"] == "active" and badge["escort"] == "Alice Example"
    assert badge["expires"] == "2027-01-04T17:00:00Z"
    presence = loaded.call_tool("office_presence", {})
    assert presence["counts"]["visitor"] == 1
    assert presence["visitors"][0]["key"] == "badge:VIS-0001"
    assert presence["visitors"][0]["source"] == "visitor_checkin"
    # The lobby door has no group restriction, so the visitor badge can use it inside the work day.
    allowed = swipe(loaded, "VIS-0001", "lobby", when=MON_0900)
    assert allowed["allowed"] is True and allowed["badge"]["role"] == "visitor"
    # ...but the main entrance only admits employees/staff.
    denied = swipe(loaded, "VIS-0001", "main", when=MON_0900, direction="in")
    assert denied["allowed"] is False and denied["reason"] == "no_clearance"
    out = loaded.call_tool("office_visitors", {
        "action": "check_out", "visitor_id": visitor["id"], "now": "2027-01-04T16:00:00Z",
    })
    assert out["visitor"]["status"] == "checked_out"
    assert out["visitor"]["checked_out_at"] == "2027-01-04T16:00:00Z"
    assert out["badge_status"] == "revoked"
    assert loaded.call_tool("office_presence", {})["counts"]["visitor"] == 0
    revoked = swipe(loaded, "VIS-0001", "lobby", when="2027-01-04T16:05:00Z", direction="in")
    assert revoked["allowed"] is False and revoked["reason"] == "revoked"


def test_visitor_checkin_without_escort_warns(loaded):
    visitor = _add_visitor(loaded, name="Willa Walkin", escort=None)
    result = _checkin_visitor(loaded, visitor["id"])
    assert result["visitor"]["status"] == "on_site"
    assert result["warnings"] == ["no_escort_assigned"]
    assert result["badge"]["escort"] is None


def test_visitor_expired_pass_cannot_check_in(loaded):
    visitor = _add_visitor(loaded, name="Eddie Expired", expires_at="2027-01-04T08:00:00Z")
    assert visitor["expires_at"] == "2027-01-04T08:00:00Z"
    result = _checkin_visitor(loaded, visitor["id"])
    assert isinstance(result, ToolError) and result.details["reason"] == "visitor_expired"
    assert loaded.call_tool("office_visitors", {
        "action": "get", "visitor_id": visitor["id"], "now": NOW,
    })["status"] == "expired"


def test_visitor_overdue_tracking_and_filters(loaded):
    _add_visitor(loaded, name="Otto Overdue", expires_at="2027-01-04T10:00:00Z")
    _add_visitor(loaded, name="Tina Timely", expires_at="2027-01-04T23:00:00Z")
    later = "2027-01-04T11:00:00Z"
    overdue = loaded.call_tool("office_visitors", {"action": "overdue", "now": later})
    assert overdue["count"] == 1 and overdue["visitors"][0]["name"] == "Otto Overdue"
    assert overdue["visitors"][0]["overdue"] is True
    listing = loaded.call_tool("office_visitors", {"action": "list", "status": "overdue", "now": later})
    assert listing["count"] == 1 and listing["overdue"] == 1
    expected = loaded.call_tool("office_visitors", {"action": "list", "status": "expected", "now": later})
    assert expected["count"] == 2
    assert {v["name"]: v["overdue"] for v in expected["visitors"]} == {
        "Otto Overdue": True, "Tina Timely": False,
    }


def test_visitor_flow_errors(loaded):
    unknown = loaded.call_tool("office_visitors", {
        "action": "check_in", "visitor_id": "VIS-9999", "now": NOW,
    })
    assert isinstance(unknown, ToolError) and unknown.details["reason"] == "unknown_visitor"
    visitor = _add_visitor(loaded)
    not_yet = loaded.call_tool("office_visitors", {
        "action": "check_out", "visitor_id": visitor["id"], "now": NOW,
    })
    assert isinstance(not_yet, ToolError) and not_yet.details["reason"] == "not_checked_in"
    _checkin_visitor(loaded, visitor["id"])
    twice = _checkin_visitor(loaded, visitor["id"], when="2027-01-04T09:10:00Z")
    assert isinstance(twice, ToolError) and twice.details["reason"] == "already_checked_in"
    loaded.call_tool("office_visitors", {"action": "check_out", "visitor_id": visitor["id"], "now": "2027-01-04T10:00:00Z"})
    again = _checkin_visitor(loaded, visitor["id"], when="2027-01-04T10:05:00Z")
    assert isinstance(again, ToolError) and again.details["reason"] == "visitor_checked_out"


def _populate_presence(host):
    """Alice (employee) via main, Bob (contractor) via dock, Vince (visitor) via reception."""
    swipe(host, "B-1001", "main", when=MON_0900)
    swipe(host, "B-1002", "dock", when=MON_0900)
    visitor = _add_visitor(host)
    _checkin_visitor(host, visitor["id"])
    return visitor


def test_muster_start_snapshots_everyone_on_site(loaded):
    _populate_presence(loaded)
    started = loaded.call_tool("office_muster", {
        "action": "start", "point": "MP-1", "by": "Warden", "now": MON_0900,
    })
    assert started["id"] == "MUS-0001" and started["status"] == "active"
    assert started["point"] == "Front car park"  # canonical name for MP-1
    assert started["expected_total"] == 3 and started["missing_total"] == 3
    assert started["complete"] is False
    assert started["by_category"]["employee"] == {"expected": 1, "accounted": 0, "missing": ["Alice Example"]}
    assert started["by_category"]["contractor"]["missing"] == ["Bob Example"]
    assert started["by_category"]["visitor"]["missing"] == ["Vince Visitor"]
    assert loaded.call_tool("office_events", {"kind": "muster_started"})["count"] == 1


def test_muster_mark_by_badge_name_and_visitor_completes_roll(loaded):
    visitor = _populate_presence(loaded)
    loaded.call_tool("office_muster", {"action": "start", "point": "MP-2", "by": "Warden", "now": MON_0900})
    by_badge = loaded.call_tool("office_muster", {
        "action": "mark", "person": "B-1001", "point": "Side lawn", "by": "Warden", "now": MON_0900,
    })
    assert by_badge["marked"] is True and by_badge["extra"] is False and by_badge["already_marked"] is False
    assert by_badge["person"] == {"key": "badge:B-1001", "name": "Alice Example", "category": "employee"}
    assert by_badge["missing_total"] == 2
    by_name = loaded.call_tool("office_muster", {"action": "mark", "person": "Bob Example", "now": MON_0900})
    assert by_name["marked"] is True and by_name["person"]["category"] == "contractor"
    by_visitor_id = loaded.call_tool("office_muster", {"action": "mark", "person": visitor["id"], "now": MON_0900})
    assert by_visitor_id["marked"] is True and by_visitor_id["person"]["category"] == "visitor"
    assert by_visitor_id["complete"] is True and by_visitor_id["missing_total"] == 0
    again = loaded.call_tool("office_muster", {"action": "mark", "person": "B-1001", "now": MON_0900})
    assert again["marked"] is True and again["already_marked"] is True
    status = loaded.call_tool("office_muster", {"action": "status", "now": MON_0900})
    assert status["complete"] is True and status["accounted_expected"] == 3
    assert all(bucket["missing"] == [] for bucket in status["by_category"].values())


def test_muster_marks_unknown_person_as_extra(loaded):
    _populate_presence(loaded)
    loaded.call_tool("office_muster", {"action": "start", "by": "Warden", "now": MON_0900})
    extra = loaded.call_tool("office_muster", {"action": "mark", "person": "Zoe Walker", "now": MON_0900})
    assert extra["marked"] is True and extra["extra"] is True and extra["already_marked"] is False
    assert extra["person"]["category"] == "extra" and extra["missing_total"] == 3
    status = loaded.call_tool("office_muster", {"action": "status", "now": MON_0900})
    assert status["accounted_total"] == 1 and status["accounted_expected"] == 0
    assert status["extras"][0]["name"] == "Zoe Walker"
    repeat = loaded.call_tool("office_muster", {"action": "mark", "person": "Zoe Walker", "now": MON_0900})
    assert repeat["extra"] is True and repeat["already_marked"] is True


def test_muster_ambiguous_name_requires_id(loaded):
    first = loaded.call_tool("office_presence", {"action": "badge_add", "holder": "Twin Person", "now": NOW})
    second = loaded.call_tool("office_presence", {"action": "badge_add", "holder": "Twin Person", "now": NOW})
    swipe(loaded, first["id"], "lobby", when=MON_0900)
    swipe(loaded, second["id"], "lobby", when=MON_0900)
    loaded.call_tool("office_muster", {"action": "start", "now": MON_0900})
    ambiguous = loaded.call_tool("office_muster", {"action": "mark", "person": "Twin Person", "now": MON_0900})
    assert isinstance(ambiguous, ToolError) and ambiguous.details["reason"] == "ambiguous_person"
    by_id = loaded.call_tool("office_muster", {"action": "mark", "person": first["id"], "now": MON_0900})
    assert by_id["marked"] is True and by_id["person"]["key"] == f"badge:{first['id']}"


def test_muster_lifecycle_errors(loaded):
    not_started = loaded.call_tool("office_muster", {"action": "mark", "person": "B-1001", "now": MON_0900})
    assert isinstance(not_started, ToolError) and not_started.details["reason"] == "no_active_muster"
    no_muster = loaded.call_tool("office_muster", {"action": "status", "now": MON_0900})
    assert isinstance(no_muster, ToolError) and no_muster.details["reason"] == "no_muster"
    bad_point = loaded.call_tool("office_muster", {"action": "start", "point": "Roof", "now": MON_0900})
    assert isinstance(bad_point, ToolError) and bad_point.details["reason"] == "unknown_muster_point"
    started = loaded.call_tool("office_muster", {"action": "start", "now": MON_0900})
    assert started["id"] == "MUS-0001"
    active = loaded.call_tool("office_muster", {"action": "start", "now": MON_0900})
    assert isinstance(active, ToolError) and active.details["reason"] == "muster_active"
    closed = loaded.call_tool("office_muster", {"action": "close", "by": "Warden", "now": "2027-01-04T14:30:00Z"})
    assert closed["status"] == "closed" and closed["closed_at"] == "2027-01-04T14:30:00Z"
    after_close = loaded.call_tool("office_muster", {"action": "mark", "person": "B-1001", "now": MON_0900})
    assert isinstance(after_close, ToolError) and after_close.details["reason"] == "muster_closed"
    again = loaded.call_tool("office_muster", {"action": "close", "now": MON_0900})
    assert isinstance(again, ToolError) and again.details["reason"] == "muster_closed"
    second = loaded.call_tool("office_muster", {"action": "start", "now": "2027-01-04T15:00:00Z"})
    assert second["id"] == "MUS-0002" and second["status"] == "active"
    unknown_id = loaded.call_tool("office_muster", {"action": "status", "muster_id": "MUS-9999", "now": MON_0900})
    assert isinstance(unknown_id, ToolError) and unknown_id.details["reason"] == "unknown_muster"