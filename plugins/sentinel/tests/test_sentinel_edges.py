"""Sentinel hardening: dedupe/cooldown boundaries, rule globs, zone boundaries,
incident linkage, notification lifecycle, prune/status and bad-input shapes (offline)."""
from __future__ import annotations

import json
import math

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from pydantic import ValidationError

from sentinel_test_support import ROOT, load_package, submodule

T0 = 1_800_000_000


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _store(tmp_path, clock=None, **settings):
    store_mod = submodule("store")
    services = _services(tmp_path, **settings)
    if clock is not None:
        return store_mod.SentinelStore(services, clock=lambda: clock[0]), services
    return store_mod.SentinelStore(services), services


def _assert_tool_error(result, needle):
    assert isinstance(result, ToolError), f"expected ToolError return, got {type(result).__name__}: {result!r}"
    assert needle in result.message
    assert isinstance(result.details, dict) and "reason" in result.details
    for value in result.details.values():
        assert value is None or isinstance(value, (str, int, float, bool))


def test_dedupe_window_exact_boundary_inclusive_then_expires(tmp_path):
    clock = [T0]
    svc, _ = _store(tmp_path, clock, dedupe_window_seconds=60)
    first = svc.emit(source="cam", kind="motion", summary="m", dedupe_key="k1")
    clock[0] += 60
    at_edge = svc.emit(source="cam", kind="motion", summary="m", dedupe_key="k1")
    assert at_edge["deduplicated"] is True and at_edge["id"] == first["id"]
    clock[0] += 1
    past_edge = svc.emit(source="cam", kind="motion", summary="m", dedupe_key="k1")
    assert past_edge["deduplicated"] is False and past_edge["id"] != first["id"]


def test_dedupe_window_zero_disables_dedupe(tmp_path):
    clock = [T0]
    svc, _ = _store(tmp_path, clock, dedupe_window_seconds=0)
    first = svc.emit(source="cam", kind="motion", summary="m", dedupe_key="k1")
    second = svc.emit(source="cam", kind="motion", summary="m", dedupe_key="k1")
    assert second["deduplicated"] is False and second["id"] != first["id"]
    assert len(svc.events(source="cam")) == 2


def test_dedupe_backdated_repeats_collapse_on_received_time(tmp_path):
    clock = [T0]
    svc, _ = _store(tmp_path, clock, dedupe_window_seconds=60)
    first = svc.emit(source="cam", kind="motion", summary="m", dedupe_key="k1", at=T0 - 100_000)
    clock[0] += 30
    repeat = svc.emit(source="cam", kind="motion", summary="m", dedupe_key="k1", at=T0 - 100_000)
    assert repeat["deduplicated"] is True and repeat["id"] == first["id"]
    clock[0] += 31  # 61s after first receipt
    later = svc.emit(source="cam", kind="motion", summary="m", dedupe_key="k1", at=T0 - 100_000)
    assert later["deduplicated"] is False and later["id"] != first["id"]


def test_dedupe_needs_same_source_kind_and_nonempty_key(tmp_path):
    clock = [T0]
    svc, _ = _store(tmp_path, clock, dedupe_window_seconds=60)
    base = svc.emit(source="cam", kind="motion", summary="m", dedupe_key="k1")
    assert svc.emit(source="other", kind="motion", summary="m", dedupe_key="k1")["deduplicated"] is False
    assert svc.emit(source="cam", kind="other", summary="m", dedupe_key="k1")["deduplicated"] is False
    a = svc.emit(source="cam", kind="motion", summary="m")
    b = svc.emit(source="cam", kind="motion", summary="m")
    assert a["id"] != b["id"] and b["deduplicated"] is False
    assert base["id"] not in (a["id"], b["id"])


def test_severity_ordering_min_severity_and_exact_filters(tmp_path):
    svc, _ = _store(tmp_path)
    for rank, name in enumerate(("debug", "info", "notice", "warning", "critical")):
        svc.emit(source="s", kind="e", summary=name, severity=name, at=T0 + rank)
    assert {e["severity"] for e in svc.events(min_severity="notice")} == {"notice", "warning", "critical"}
    assert {e["severity"] for e in svc.events(min_severity="debug")} == {
        "debug", "info", "notice", "warning", "critical"}
    assert [e["severity"] for e in svc.events(min_severity="critical")] == ["critical"]
    assert [e["severity"] for e in svc.events(severity="warning")] == ["warning"]
    assert [e["summary"] for e in svc.events(order="oldest", limit=2)] == ["debug", "info"]
    assert [e["summary"] for e in svc.events(order="newest", limit=2)] == ["critical", "warning"]


def test_events_query_time_range_text_and_limit(tmp_path):
    svc, _ = _store(tmp_path)
    svc.emit(source="camera-a", kind="motion", summary="Motion at gate", zone="gate",
             details={"label": "person"}, at=T0)
    svc.emit(source="camera-b", kind="person.seen", summary="Person in yard", zone="yard",
             severity="warning", details={"plate": "ABC123"}, at=T0 + 10)
    svc.emit(source="sensor", kind="alert", summary="Door open", zone="yard",
             severity="critical", at=T0 + 20)
    # since/until are inclusive at both ends
    assert [e["kind"] for e in svc.events(since=T0 + 10, until=T0 + 20, order="oldest")] == ["person.seen", "alert"]
    assert [e["kind"] for e in svc.events(since=T0 + 11, order="oldest")] == ["alert"]
    assert [e["kind"] for e in svc.events(until=T0 + 9)] == ["motion"]
    # text searches summary and serialised details
    assert [e["kind"] for e in svc.events(text="gate")] == ["motion"]
    assert [e["kind"] for e in svc.events(text="ABC")] == ["person.seen"]
    assert svc.events(text="no-such-text") == []
    assert [e["kind"] for e in svc.events(zone="yard", limit=1)] == ["alert"]


def test_events_source_wildcard(tmp_path):
    svc, _ = _store(tmp_path)
    svc.emit(source="camera-a", kind="k", summary="a", at=T0)
    svc.emit(source="camera-b", kind="k", summary="b", at=T0 + 1)
    svc.emit(source="sensor", kind="k", summary="c", at=T0 + 2)
    assert {e["source"] for e in svc.events(source="camera-*")} == {"camera-a", "camera-b"}
    assert {e["source"] for e in svc.events(source="camera-a")} == {"camera-a"}
    assert {e["source"] for e in svc.events(source="sensor*")} == {"sensor"}


def test_rule_match_source_and_kind_globs(tmp_path):
    svc, _ = _store(tmp_path)
    svc.rule_add(name="PlateWatch", match={"sources": ["cam-*"], "kinds": ["plate.*"]},
                 actions={"incident": {"title": "P"}})
    svc.rule_add(name="MeshNode", match={"source": "mesh", "kind": "node.*"},
                 actions={"incident": {"title": "N"}})
    hit = svc.emit(source="cam-a", kind="plate.read", summary="x")
    assert hit["rules_fired"] == ["platewatch"]
    assert svc.emit(source="cam-a", kind="motion", summary="x")["rules_fired"] == []
    assert svc.emit(source="cam", kind="plate.read", summary="x")["rules_fired"] == []
    # globs are case-sensitive (fnmatchcase)
    assert svc.emit(source="CAM-A", kind="plate.read", summary="x")["rules_fired"] == []
    assert svc.emit(source="mesh", kind="node.position", summary="x")["rules_fired"] == ["meshnode"]
    assert svc.emit(source="mesh", kind="node", summary="x")["rules_fired"] == []


def test_rule_match_zone_glob_and_exact(tmp_path):
    svc, _ = _store(tmp_path)
    svc.rule_add(name="GateSide", match={"zones": ["gate-*"]}, actions={"incident": {"title": "G"}})
    svc.rule_add(name="YardExact", match={"zone": "yard"}, actions={"incident": {"title": "Y"}})
    assert svc.emit(source="s", kind="k", summary="x", zone="gate-1")["rules_fired"] == ["gateside"]
    assert svc.emit(source="s", kind="k", summary="x", zone="gate-")["rules_fired"] == ["gateside"]
    assert svc.emit(source="s", kind="k", summary="x", zone="yard")["rules_fired"] == ["yardexact"]
    assert svc.emit(source="s", kind="k", summary="x", zone="gatehouse")["rules_fired"] == []
    assert svc.emit(source="s", kind="k", summary="x")["rules_fired"] == []


def test_rule_match_min_severity_and_severity_list(tmp_path):
    svc, _ = _store(tmp_path)
    svc.rule_add(name="HighPain", match={"min_severity": "warning"}, actions={"incident": {"title": "H"}})
    svc.rule_add(name="OnlyCritical", match={"severities": ["critical"]}, actions={"incident": {"title": "C"}})
    svc.rule_add(name="OnlyDebug", match={"severity": "debug"}, actions={"incident": {"title": "D"}})
    assert svc.emit(source="s", kind="k", summary="x", severity="notice")["rules_fired"] == []
    assert svc.emit(source="s", kind="k", summary="x", severity="warning")["rules_fired"] == ["highpain"]
    assert svc.emit(source="s", kind="k", summary="x", severity="critical")["rules_fired"] == [
        "highpain", "onlycritical"]
    assert svc.emit(source="s", kind="k", summary="x", severity="debug")["rules_fired"] == ["onlydebug"]


def test_rule_match_text_any_and_details(tmp_path):
    svc, _ = _store(tmp_path)
    svc.rule_add(name="DoorWatch", match={"text_any": ["door"]}, actions={"incident": {"title": "D"}})
    svc.rule_add(name="MotorWatch", match={"text_any": ["MOTOR"]}, actions={"incident": {"title": "M"}})
    svc.rule_add(name="PlateGate", match={"details": {"plate": "ABC123", "camera": "gate"}},
                 actions={"incident": {"title": "P"}})
    assert svc.emit(source="s", kind="k", summary="Door opened")["rules_fired"] == ["doorwatch"]
    # text_any also searches the serialised details, case-insensitively
    assert svc.emit(source="s", kind="k", summary="running",
                    details={"note": "motor running"})["rules_fired"] == ["motorwatch"]
    assert svc.emit(source="s", kind="k", summary="x",
                    details={"plate": "ABC123", "camera": "gate", "extra": 1})["rules_fired"] == ["plategate"]
    assert svc.emit(source="s", kind="k", summary="x",
                    details={"plate": "ABC123", "camera": "yard"})["rules_fired"] == []
    assert svc.emit(source="s", kind="k", summary="x",
                    details={"plate": "ABC123"})["rules_fired"] == []
    assert svc.emit(source="s", kind="k", summary="nothing relevant")["rules_fired"] == []


def test_rule_cooldown_exact_boundary(tmp_path):
    clock = [T0]
    svc, _ = _store(tmp_path, clock)
    svc.rule_add(name="Slow", match={"kinds": ["alert"]}, actions={"incident": {"title": "I"}},
                 cooldown_seconds=60)
    emit = lambda: svc.emit(source="s", kind="alert", summary="a")["rules_fired"]
    assert emit() == ["slow"]
    clock[0] += 59
    assert emit() == []
    clock[0] += 1  # exactly at the cooldown edge: fires again
    assert emit() == ["slow"]
    clock[0] += 59
    assert emit() == []


def test_rule_enable_disable_remove_cycle(tmp_path):
    store_mod = submodule("store")
    svc, _ = _store(tmp_path)
    svc.rule_add(name="Toggle", match={"kinds": ["alert"]}, actions={"incident": {"title": "I"}},
                 enabled=False)
    emit = lambda: svc.emit(source="s", kind="alert", summary="a")["rules_fired"]
    assert emit() == []
    assert svc.rule_enable("toggle", True)["enabled"] is True
    assert emit() == ["toggle"]
    assert svc.rule_enable("toggle", False)["enabled"] is False
    assert emit() == []
    assert svc.rule_remove("toggle") == {"ok": True, "removed": "toggle"}
    with pytest.raises(store_mod.SentinelError) as caught:
        svc.rule_get("toggle")
    assert caught.value.reason == "not_found"
    with pytest.raises(store_mod.SentinelError):
        svc.rule_remove("toggle")


def test_rule_actions_templates_defaults_and_multiple_notifications(tmp_path):
    svc, _ = _store(tmp_path)
    svc.rule_add(
        name="Gate Alert",
        match={"kinds": ["alert"]},
        actions={
            "incident": {"title": "{kind}@{missing}end", "severity": "bogus",
                         "tags": ["gate", "north"], "notes": "plate {plate}"},
            "notify": [
                {"channel": "inbox"},
                {"channel": "mesh", "to": "{zone}-oncall", "subject": "S {severity}",
                 "body": "see {summary}"},
            ],
        })
    result = svc.emit(source="sensor", kind="alert", summary="Door open", severity="critical",
                      zone="gate", details={"plate": "P1"}, at=T0)
    assert result["rules_fired"] == ["gate-alert"]
    incident = svc.incident_get(result["incident_ids"][0])
    assert incident["title"] == "alert@end"  # unknown template keys render empty
    assert incident["severity"] == "warning"  # invalid spec severity falls back
    assert incident["tags"] == "gate north"
    assert incident["notes"] == "plate P1"
    notes = {n["channel"]: n for n in svc.notification_list()}
    assert notes["inbox"]["subject"] == "Sentinel Gate Alert"
    assert notes["inbox"]["body"] == "critical alert from sensor in gate: Door open"
    assert notes["inbox"]["recipient"] == ""
    assert notes["mesh"]["recipient"] == "gate-oncall"
    assert notes["mesh"]["subject"] == "S critical"
    assert notes["mesh"]["body"] == "see Door open"
    assert {n["incident_id"] for n in notes.values()} == {incident["id"]}
    assert {n["event_id"] for n in notes.values()} == {result["id"]}


def test_incident_linkage_survives_prune_for_each_linked_event(tmp_path):
    clock = [T0]
    svc, _ = _store(tmp_path, clock, retention_days=1)
    svc.rule_add(name="LinkAll", match={"kinds": ["alert"]}, actions={"incident": {"title": "I"}})
    first = svc.emit(source="s", kind="alert", summary="one")
    second = svc.emit(source="s", kind="alert", summary="two")
    plain = svc.emit(source="s", kind="noise", summary="plain")
    assert first["incident_ids"] != second["incident_ids"]
    # resolving an incident does not unlink its event from prune protection
    svc.incident_update(first["incident_ids"][0], status="resolved")
    clock[0] += 3 * 86400
    result = svc.prune()
    assert result["events_removed"] == 1
    with pytest.raises(submodule("store").SentinelError):
        svc.event_get(plain["id"])
    assert svc.incident_get(first["incident_ids"][0])["events"][0]["id"] == first["id"]
    assert svc.incident_get(second["incident_ids"][0])["events"][0]["id"] == second["id"]


def test_incident_reopen_clears_closed_at_and_appends_notes(tmp_path):
    clock = [T0]
    svc, _ = _store(tmp_path, clock)
    inc = svc.incident_open(title="Check fence", severity="notice", tags="perimeter")
    assert inc["severity"] == "notice" and inc["closed_at"] is None
    clock[0] += 100
    resolved = svc.incident_update(inc["id"], status="resolved", note="all clear")
    assert resolved["closed_at"] == T0 + 100
    clock[0] += 50
    reopened = svc.incident_update(inc["id"], status="open", note="reopened by sensor", tags="perimeter north")
    assert reopened["status"] == "open" and reopened["closed_at"] is None
    assert reopened["tags"] == "perimeter north"
    assert "all clear" in reopened["notes"] and "reopened by sensor" in reopened["notes"]
    assert reopened["updated_at"] == T0 + 150
    with pytest.raises(submodule("store").SentinelError) as caught:
        svc.incident_update(inc["id"], status="bogus")
    assert caught.value.reason == "bad_incident"
    with pytest.raises(submodule("store").SentinelError):
        svc.incident_get(9999)


def test_zones_circle_boundary_points(tmp_path):
    store_mod = submodule("store")
    svc, _ = _store(tmp_path)
    svc.zone_add(name="Gate", kind="circle", lat=43.1, lon=-79.1, radius_m=100)
    def lat_north(metres):
        return 43.1 + math.degrees(metres / 6371000.0)
    assert [z["id"] for z in svc.zones_at(lat_north(99), -79.1)] == ["gate"]
    assert [z["id"] for z in svc.zones_at(lat_north(101), -79.1)] == []
    # exactly on the radius (computed with the store's own haversine) counts as inside
    edge_lat = lat_north(100)
    edge = store_mod.haversine_m(edge_lat, -79.1, 43.1, -79.1)
    svc.zone_add(name="EdgeGate", kind="circle", lat=43.1, lon=-79.1, radius_m=edge)
    assert "edgegate" in {z["id"] for z in svc.zones_at(edge_lat, -79.1)}
    # a hair beyond the radius is outside even though it rounds to the radius at 1dp
    beyond_lat = lat_north(100.04)
    assert "gate" not in {z["id"] for z in svc.zones_at(beyond_lat, -79.1)}
    centre = svc.zones_at(43.1, -79.1)
    assert centre and centre[0]["distance_m"] == 0.0


def test_zones_polygon_boundary_points_are_inside(tmp_path):
    svc, _ = _store(tmp_path)
    svc.zone_add(name="Yard", kind="polygon", points=[[0, 0], [0, 1], [1, 1], [1, 0]])
    inside = [(0.5, 0.5), (0, 0.5), (1, 0.5), (0.5, 0), (0.5, 1), (0, 0), (0, 1), (1, 0), (1, 1)]
    for point in inside:
        assert [z["id"] for z in svc.zones_at(*point)] == ["yard"], point
    outside = [(0.5, -0.01), (0.5, 1.01), (-0.01, 0.5), (1.01, 0.5), (2, 0.5)]
    for point in outside:
        assert svc.zones_at(*point) == [], point


def test_zones_tag_match_validation_and_slug_rules(tmp_path):
    store_mod = submodule("store")
    svc, _ = _store(tmp_path)
    svc.zone_add(name="North Gate!", kind="tag", tags="perimeter cameras")
    svc.zone_add(name="Gate Circle", kind="circle", lat=10, lon=20, radius_m=50)
    # tag zones never match a point lookup, the circle at its centre does
    assert [z["id"] for z in svc.zones_at(10, 20)] == ["gate-circle"]
    assert svc.zone_get("north-gate")["tags"] == "perimeter cameras"
    def bad(**kw):
        with pytest.raises(store_mod.SentinelError):
            svc.zone_add(**kw)
    bad(name="R0", kind="circle", lat=0, lon=0, radius_m=0)
    bad(name="RBig", kind="circle", lat=0, lon=0, radius_m=1_000_001)
    bad(name="BadLon", kind="circle", lat=0, lon=181, radius_m=10)
    bad(name="NoRadius", kind="circle", lat=0, lon=0)
    bad(name="Tri", kind="polygon", points=[[0, 0], [0, 1], [1, 1, 1]])
    bad(name="Gate Circle", kind="tag")  # duplicate slug
    bad(name="Valid", kind="tag", zone_id="Bad ID!")
    bad(name="!!!", kind="tag")
    with pytest.raises(store_mod.SentinelError) as caught:
        svc.zone_add(name="Gate Circle", kind="tag")
    assert caught.value.reason == "zone_exists"
    assert svc.zone_remove("north-gate") == {"ok": True, "removed": "north-gate"}
    with pytest.raises(store_mod.SentinelError):
        svc.zone_get("north-gate")
    with pytest.raises(store_mod.SentinelError):
        svc.zone_remove("north-gate")


def test_notifications_queue_ack_cancel_and_filters(tmp_path):
    store_mod = submodule("store")
    svc, _ = _store(tmp_path)
    svc.rule_add(name="NotifyAll", match={"kinds": ["alert"]},
                 actions={"notify": [{"channel": "inbox"}, {"channel": "mesh", "to": "n1"}]})
    result = svc.emit(source="s", kind="alert", summary="a")
    assert len(result["notification_ids"]) == 2
    svc.emit(source="s", kind="alert", summary="b")
    assert svc.status()["queued_notifications"] == 4
    assert len(svc.notification_list(status="queued")) == 4
    assert len(svc.notification_list(channel="mesh")) == 2
    first_id = result["notification_ids"][0]
    assert svc.notification_ack(first_id) == {"ok": True, "updated": 1, "status": "acked"}
    assert len(svc.notification_list(status="acked")) == 1
    # cancelling a queued notification is a store-level ack with status=cancelled
    rest = svc.notification_list(status="queued")
    assert svc.notification_ack(rest[0]["id"], status="cancelled")["updated"] == 1
    assert [n["id"] for n in svc.notification_list(status="cancelled")] == [rest[0]["id"]]
    # ack-all drains the remaining queued rows, then reports zero
    assert svc.notification_ack()["updated"] == 2
    assert svc.notification_ack()["updated"] == 0
    assert svc.notification_ack(99999)["updated"] == 0
    with pytest.raises(store_mod.SentinelError):
        svc.notification_ack(first_id, status="delivered")


def test_prune_retention_boundary_and_notification_sweep(tmp_path):
    clock = [T0]
    svc, _ = _store(tmp_path, clock, retention_days=1)
    svc.rule_add(name="OldNotes", match={"kinds": ["alert"]},
                 actions={"notify": [{"channel": "inbox"}]})
    cutoff = T0 + 86400  # prune happens at T0 + 2 days, retention 1 day
    svc.emit(source="s", kind="noise", summary="before cutoff", at=cutoff - 1)
    at_edge = svc.emit(source="s", kind="noise", summary="at cutoff", at=cutoff)
    svc.emit(source="s", kind="noise", summary="after cutoff", at=cutoff + 1)
    old_acked = svc.emit(source="s", kind="alert", summary="old alert")
    svc.notification_ack(old_acked["notification_ids"][0])
    old_queued = svc.emit(source="s", kind="alert", summary="old queued")
    clock[0] = T0 + 2 * 86400 - 10
    recent = svc.emit(source="s", kind="alert", summary="recent")
    svc.notification_ack(recent["notification_ids"][0])
    clock[0] = T0 + 2 * 86400
    result = svc.prune()
    # before-cutoff noise + the two old alerts (unlinked) go; at/after cutoff stay
    assert result["events_removed"] == 3
    assert svc.event_get(at_edge["id"])["summary"] == "at cutoff"
    # only the old acked notification is swept; queued (even old) and recent acked stay
    assert result["notifications_removed"] == 1
    remaining = {n["event_id"]: n["status"] for n in svc.notification_list(limit=10)}
    assert remaining == {old_queued["id"]: "queued", recent["id"]: "acked"}


def test_status_counts_with_fake_clock(tmp_path):
    clock = [T0]
    svc, _ = _store(tmp_path, clock)
    svc.emit(source="s", kind="noise", summary="one")
    svc.zone_add(name="Gate", kind="tag")
    svc.rule_add(name="OnRule", match={"kinds": ["alert"]},
                 actions={"incident": {"title": "I"}, "notify": [{"channel": "inbox"}]})
    svc.rule_add(name="OffRule", match={"kinds": ["alert"]},
                 actions={"incident": {"title": "I"}}, enabled=False)
    svc.emit(source="s", kind="alert", summary="two")
    manual = svc.incident_open(title="Manual", severity="info")
    svc.incident_update(manual["id"], status="resolved")
    state = svc.status()
    assert state["events"] == 2 and state["events_24h"] == 2
    assert state["open_incidents"] == 1  # the rule-raised one; resolved manual excluded
    assert state["queued_notifications"] == 1
    assert (state["zones"], state["rules"], state["enabled_rules"]) == (1, 2, 1)
    assert state["last_event_at"] == T0 and state["db"].endswith("sentinel.db")
    clock[0] += 25 * 3600
    svc.emit(source="s", kind="noise", summary="recent")
    state = svc.status()
    assert state["events"] == 3 and state["events_24h"] == 1
    assert state["last_event_at"] == T0 + 25 * 3600


def test_emit_and_query_store_validation(tmp_path):
    store_mod = submodule("store")
    svc, _ = _store(tmp_path)
    def bad(fn, reason=None):
        with pytest.raises(store_mod.SentinelError) as caught:
            fn()
        if reason:
            assert caught.value.reason == reason
    bad(lambda: svc.emit(source="s", kind="k", summary="x" * 1001), "bad_event")
    bad(lambda: svc.emit(source="s" * 101, kind="k", summary="x"), "bad_event")
    bad(lambda: svc.emit(source="s", kind="k", summary="x", details=[1, 2]), "bad_event")
    bad(lambda: svc.emit(source="s", kind="k", summary="x", details={"o": object()}), "bad_event")
    bad(lambda: svc.emit(source="s", kind="k", summary="x", severity="bogus"), "bad_event")
    bad(lambda: svc.emit(source="s", kind="k", summary="x", at="not-a-time"), "bad_time")
    bad(lambda: svc.event_get(999), "not_found")
    ok = svc.emit(source="s", kind="k", summary="x", at=str(T0))
    assert ok["event"]["at"] == T0
    ok2 = svc.emit(source="s", kind="k", summary="y", at="2027-01-02T00:00:00Z")
    assert ok2["event"]["at"] == 1798848000


def test_rule_validation_store_level(tmp_path):
    store_mod = submodule("store")
    svc, _ = _store(tmp_path)
    def bad(**kw):
        with pytest.raises(store_mod.SentinelError):
            svc.rule_add(**kw)
    base = {"name": "R", "match": {"kinds": ["k"]}, "actions": {"incident": True}}
    bad(**{**base, "name": "  "})
    bad(**{**base, "match": {}})
    bad(**{**base, "match": {"bogus_key": 1}})
    bad(**{**base, "match": {"sources": 123}})
    bad(**{**base, "match": {"min_severity": "bogus"}})
    bad(**{**base, "actions": {}})
    bad(**{**base, "actions": {"bogus": {}}})
    bad(**{**base, "actions": {"incident": 5}})
    bad(**{**base, "actions": {"notify": {"channel": "inbox"}}})
    clamped = svc.rule_add(**{**base, "cooldown_seconds": 999_999})
    assert clamped["cooldown_seconds"] == 86400
    with pytest.raises(store_mod.SentinelError) as caught:
        svc.rule_add(**base)
    assert caught.value.reason == "rule_exists"


def test_parse_when_and_iso_helpers():
    store_mod = submodule("store")
    assert store_mod.parse_when(None) is None
    assert store_mod.parse_when("") is None
    assert store_mod.parse_when(T0) == T0
    assert store_mod.parse_when(float(T0) + 0.9) == T0
    assert store_mod.parse_when(str(T0)) == T0
    assert store_mod.parse_when("2027-01-02T00:00:00Z") == 1798848000
    assert store_mod.parse_when("2027-01-02T02:00:00+02:00") == 1798848000
    assert store_mod.parse_when("2027-01-02T00:00:00") == 1798848000
    with pytest.raises(store_mod.SentinelError):
        store_mod.parse_when(True)
    with pytest.raises(store_mod.SentinelError):
        store_mod.parse_when("garbage")
    assert store_mod.iso(0) == "1970-01-01T00:00:00Z"
    assert store_mod.iso(1798848000) == "2027-01-02T00:00:00Z"


def test_haversine_known_distances():
    store_mod = submodule("store")
    assert store_mod.haversine_m(43.1, -79.1, 43.1, -79.1) == 0.0
    assert store_mod.haversine_m(0, 0, 1, 0) == pytest.approx(111194.9266, rel=1e-6)
    assert store_mod.haversine_m(0, 0, 0, 1) == pytest.approx(111194.9266, rel=1e-6)
    assert store_mod.haversine_m(45, 0, -45, 180) == pytest.approx(math.pi * 6371000.0, rel=1e-9)
    square = [[0.0, 0.0], [0.0, 1.0], [1.0, 1.0], [1.0, 0.0]]
    assert store_mod.point_in_polygon(0.5, 0.5, square) is True
    assert store_mod.point_in_polygon(0.5, 1.0, square) is True
    assert store_mod.point_in_polygon(2.0, 0.5, square) is False


def test_bad_input_tool_error_return_shapes(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)
    _assert_tool_error(tools.emit(services, tools.EmitParams(source="", kind="k", summary="x")), "source and a kind")
    _assert_tool_error(tools.emit(services, tools.EmitParams(source="s", kind="", summary="x")), "source and a kind")
    _assert_tool_error(tools.emit(services, tools.EmitParams(source="s", kind="k", summary="  ")), "needs a summary")
    _assert_tool_error(tools.events(services, tools.EventsParams(min_severity="bogus")), "min_severity")
    _assert_tool_error(tools.incidents(services, tools.IncidentsParams(action="get")), "id is required")
    _assert_tool_error(tools.incidents(services, tools.IncidentsParams(action="list", status="bogus")), "status must be")
    _assert_tool_error(tools.zones(services, tools.ZonesParams(action="get")), "id is required")
    _assert_tool_error(tools.zones(services, tools.ZonesParams(action="match", lat=1.0)), "lat and lon are required")
    _assert_tool_error(tools.zones(services, tools.ZonesParams(action="add", name="C", kind="circle", lat=0, lon=0)),
                       "circle zone needs")
    _assert_tool_error(tools.rules(services, tools.RulesParams(action="get")), "id is required")
    _assert_tool_error(tools.rules(services, tools.RulesParams(
        action="add", name="X", match={"nope": 1}, actions={"incident": True})), "unknown match keys")
    _assert_tool_error(tools.rules(services, tools.RulesParams(
        action="add", name="X", match={}, actions={"incident": True})), "non-empty")
    _assert_tool_error(tools.rules(services, tools.RulesParams(
        action="add", name="X", match={"kinds": ["k"]}, actions={"bogus": {}})), "incident and/or notify")
    _assert_tool_error(tools.rules(services, tools.RulesParams(
        action="add", name="X", match={"min_severity": "bogus"}, actions={"incident": True})), "min_severity")
    _assert_tool_error(tools.rules(services, tools.RulesParams(
        action="add", name="X", match={"sources": 123}, actions={"incident": True})), "string or list")
    # duplicate zone via tools is a returned ToolError with a machine reason, not a raise
    tools.zones(services, tools.ZonesParams(action="add", name="Gate", kind="tag"))
    dup = tools.zones(services, tools.ZonesParams(action="add", name="Gate", kind="tag"))
    _assert_tool_error(dup, "already exists")
    assert dup.details["reason"] == "zone_exists"
    inc = tools.incidents(services, tools.IncidentsParams(action="open", title="T"))
    _assert_tool_error(
        tools.incidents(services, tools.IncidentsParams(action="update", id=inc["id"], status="bogus")),
        "status must be")


def test_schema_rejections_raise_before_handler(tmp_path):
    tools = submodule("tools")
    with pytest.raises(ValidationError):
        tools.EmitParams(source="s", kind="k", summary="x", severity="bogus")
    with pytest.raises(ValidationError):
        tools.EventsParams(order="sideways")
    with pytest.raises(ValidationError):
        tools.ZonesParams(action="bogus")
    with pytest.raises(ValidationError):
        tools.EmitParams(source="s", kind="k", summary="x", surprise=1)


def test_testhost_tools_and_cli_roundtrip(tmp_path):
    from hermes_sdk.tools import ArgumentError
    module = load_package()
    fake = FakeServices(profile_home=tmp_path, settings={"dedupe_window_seconds": 60})
    host = TestHost(module.plugin, services=fake, plugin_id="eva-sentinel")
    with host:
        made = host.call_tool("sentinel_emit", {"source": "cam", "kind": "motion", "summary": "hi"})
        assert made["ok"] is True and made["id"] == 1
        listed = host.call_tool("sentinel_events", {"source": "cam"})
        assert listed["count"] == 1
        bad = host.call_tool("sentinel_emit", {"source": "", "kind": "k", "summary": "x"})
        _assert_tool_error(bad, "source and a kind")
        with pytest.raises(ArgumentError):
            host.call_tool("sentinel_emit", {"source": "s", "kind": "k", "summary": "x", "severity": "bogus"})
        status_cli = host.run_command("sentinel status", ["--json"])
        assert status_cli.status == 0
        assert json.loads(status_cli.text)["events"] == 1
        emit_cli = host.run_command("sentinel emit", ["--source", "cam", "--kind", "motion",
                                                     "--summary", "again", "--dedupe-key", "dk", "--json"])
        assert emit_cli.status == 0 and json.loads(emit_cli.text)["id"] == 2
        dedup_cli = host.run_command("sentinel emit", ["--source", "cam", "--kind", "motion",
                                                      "--summary", "again", "--dedupe-key", "dk", "--json"])
        assert json.loads(dedup_cli.text)["deduplicated"] is True
        bad_details = host.run_command("sentinel emit", ["--source", "cam", "--kind", "k",
                                                        "--summary", "x", "--details", "{bad"])
        assert bad_details.status == 1 and "valid JSON" in bad_details.text
        bad_min = host.run_command("sentinel events", ["--min-severity", "bogus", "--json"])
        assert bad_min.status == 1 and "min_severity" in bad_min.text
        pruned = host.run_command("sentinel prune", ["--json"])
        assert json.loads(pruned.text)["events_removed"] == 0
        root = host.run_command("sentinel")
        assert root.status == 0 and "eva sentinel" in root.text


def test_manifest_version_bumped():
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert "version: 0.1.2" in text
