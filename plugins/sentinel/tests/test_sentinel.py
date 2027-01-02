"""Sentinel core: zones, rules, incidents, notifications, dedupe and pruning (offline)."""
from __future__ import annotations

import pytest
from hermes_sdk.testing import FakeServices

from sentinel_test_support import ROOT, load_package, submodule


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def test_manifest_and_tool_declarations():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == sorted([
        "sentinel_emit", "sentinel_events", "sentinel_zones", "sentinel_rules",
        "sentinel_incidents", "sentinel_notifications", "sentinel_status"])
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: eva-sentinel" in text and "manifest_version: 2" in text


def test_zones_circle_polygon_and_point_match(tmp_path):
    store = submodule("store")
    svc = store.SentinelStore(_services(tmp_path))
    circle = svc.zone_add(name="North Gate", kind="circle", lat=43.1, lon=-79.1, radius_m=100)
    assert circle["id"] == "north-gate"
    svc.zone_add(name="Yard", kind="polygon", points=[[0, 0], [0, 1], [1, 1], [1, 0]])
    assert [z["id"] for z in svc.zones_at(43.1005, -79.1)] == ["north-gate"]
    assert "yard" in {z["id"] for z in svc.zones_at(0.5, 0.5)}
    assert svc.zones_at(50.0, 50.0) == []
    with pytest.raises(store.SentinelError):
        svc.zone_add(name="Bad", kind="polygon", points=[[0, 0], [1, 1]])


def test_emit_rule_incident_and_notification(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)
    rule = tools.rules(services, tools.RulesParams(
        action="add", name="Gate plate",
        match={"sources": ["plate-reader"], "kinds": ["plate.*"], "text_any": ["ABC"]},
        actions={"incident": {"title": "Plate {plate} at {zone}", "severity": "warning"},
                 "notify": [{"channel": "meshtastic", "to": "^all", "subject": "Gate",
                             "body": "{plate} seen in {zone}"}]},
        cooldown_seconds=60))
    assert rule["id"] == "gate-plate"
    result = tools.emit(services, tools.EmitParams(
        source="plate-reader", kind="plate.read", summary="Plate ABC123", severity="notice",
        zone="north-gate", details={"plate": "ABC123"}))
    assert result["rules_fired"] == ["gate-plate"]
    assert len(result["incident_ids"]) == 1 and len(result["notification_ids"]) == 1
    incident = tools.incidents(services, tools.IncidentsParams(action="get", id=result["incident_ids"][0]))
    assert incident["title"] == "Plate ABC123 at north-gate"
    assert incident["events"][0]["id"] == result["id"]
    notes = tools.notifications(services, tools.NotificationsParams(action="list", status="queued"))
    assert notes["count"] == 1
    assert notes["notifications"][0]["channel"] == "meshtastic"
    assert notes["notifications"][0]["body"] == "ABC123 seen in north-gate"
    acked = tools.notifications(services, tools.NotificationsParams(action="ack"))
    assert acked["updated"] == 1
    # Cooldown: a second matching event inside 60 s does not fire the rule again.
    again = tools.emit(services, tools.EmitParams(
        source="plate-reader", kind="plate.read", summary="Plate ABC999", details={"plate": "ABC999"}))
    assert again["rules_fired"] == [] and again["incident_ids"] == []
    # Non-matching source never fires.
    other = tools.emit(services, tools.EmitParams(source="camera-a", kind="motion", summary="Motion"))
    assert other["rules_fired"] == []


def test_dedupe_window_and_events_query(tmp_path):
    store = submodule("store")
    svc = store.SentinelStore(_services(tmp_path, dedupe_window_seconds=120))
    first = svc.emit(source="camera-a", kind="motion", summary="Motion at gate", dedupe_key="g1")
    second = svc.emit(source="camera-a", kind="motion", summary="Motion at gate", dedupe_key="g1")
    assert second["deduplicated"] is True and second["id"] == first["id"]
    svc.emit(source="camera-b", kind="person.seen", summary="Person at yard", zone="yard", severity="warning")
    assert {e["source"] for e in svc.events(source="camera-a")} == {"camera-a"}
    assert [e["kind"] for e in svc.events(kind="person.*")] == ["person.seen"]
    assert [e["zone"] for e in svc.events(min_severity="warning")] == ["yard"]
    assert len(svc.events(text="yard")) == 1


def test_incident_lifecycle_and_zone_validation(tmp_path):
    store = submodule("store")
    svc = store.SentinelStore(_services(tmp_path))
    inc = svc.incident_open(title="Check fence", severity="warning", notes="opened manually")
    assert inc["status"] == "open"
    updated = svc.incident_update(inc["id"], status="acknowledged", note="operator looking")
    assert updated["status"] == "acknowledged" and "operator looking" in updated["notes"]
    resolved = svc.incident_update(inc["id"], status="resolved", note="all clear")
    assert resolved["status"] == "resolved" and resolved["closed_at"]
    assert svc.incident_list(status="resolved")[0]["id"] == inc["id"]
    with pytest.raises(store.SentinelError):
        svc.zone_add(name="X", kind="circle", lat=99, lon=0, radius_m=10)


def test_prune_keeps_incident_linked_events(tmp_path):
    store = submodule("store")
    clock = [1_800_000_000]
    svc = store.SentinelStore(_services(tmp_path, retention_days=1), clock=lambda: clock[0])
    svc.rule_add(name="Link me", match={"kinds": ["alert"]},
                 actions={"incident": {"title": "Alert incident"}})
    linked = svc.emit(source="sensor", kind="alert", summary="Door open")
    plain = svc.emit(source="sensor", kind="noise", summary="Routine tick")
    clock[0] += 3 * 86400
    result = svc.prune()
    assert result["events_removed"] == 1
    with pytest.raises(store.SentinelError):
        svc.event_get(plain["id"])
    timeline = svc.incident_get(linked["incident_ids"][0])
    assert timeline["events"][0]["id"] == linked["id"]
