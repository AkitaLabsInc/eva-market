"""Sentinel Bridge: Path A hook builder/policy, delivery, Path B scans and privacy (offline)."""
from __future__ import annotations

import json
import sqlite3
import types

from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices

from sentinel_bridge_test_support import ROOT, load_package, submodule


def _services(tmp_path, **settings):
    base = {"cli_fallback": False, "sources_dir": str(tmp_path / "data")}
    base.update(settings)
    return FakeServices(profile_home=tmp_path, settings=base).to_services()


def test_manifest_hooks_and_tools():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == sorted(["sentinel_bridge_status", "sentinel_bridge_events", "sentinel_bridge_scan",
                            "sentinel_bridge_drain", "sentinel_bridge_poll"])
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "provides_hooks:" in text and "- post_tool_call" in text
    assert "name: sentinel-bridge" in text and "manifest_version: 2" in text


def test_tool_result_events_policy_and_privacy(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path, camera_zones='{"north-gate":"gate"}', dedupe_seconds=30,
                         min_confidence=0.6, max_events_per_minute=60)
    store = store_mod.BridgeStore(services)
    result = {"ok": True, "detections": [
        {"id": 1, "label": "person", "confidence": 0.9, "bbox": [0, 0, 0.2, 0.4], "camera": "north-gate", "frame_id": 5},
        {"id": 2, "label": "car", "confidence": 0.4, "bbox": [0, 0, 0.2, 0.4], "camera": "north-gate", "frame_id": 5},
    ]}
    events = store.events_from_tool_result("object_detect", {"camera": "north-gate", "frame_id": 5}, result)
    assert len(events) == 2
    assert events[0]["kind"] == "vision.person.seen" and events[0]["zone"] == "gate"
    queued = store.enqueue(events)
    assert queued["queued"] == 1 and queued["suppressed"] == 1
    again = store.enqueue(store.events_from_tool_result("object_detect", {"camera": "north-gate", "frame_id": 5}, result))
    assert again["queued"] == 0 and again["suppressed"] == 2

    masked = store.events_from_tool_result("plate_record", {}, {"ok": True, "read": {
        "id": 3, "camera": "north-gate", "plate_hash": "abc123", "plate_display": "XY***7", "plate": None,
        "watchlist_hit": False, "confidence": 1.0, "list_type": ""}})[0]
    assert masked["kind"] == "plate.read" and masked["details"]["plate_display"] == "XY***7"
    assert "plate" not in masked["details"] and "plate_hash" in masked["details"]
    hit = store.events_from_tool_result("plate_record", {}, {"ok": True, "read": {
        "id": 4, "camera": "gate", "plate_hash": "def456", "plate_display": "ABC123", "plate": "ABC123",
        "watchlist_hit": True, "confidence": 0.95, "list_type": "watch", "matched": {"label": "Visitor"}}})[0]
    assert hit["kind"] == "plate.watchlist.hit" and hit["severity"] == "warning"
    assert hit["details"]["label"] == "Visitor"

    unknown = store.events_from_tool_result("face_match", {"camera": "yard"}, {
        "ok": True, "matched": False, "person": None, "similarity": 0.12,
        "sighting": {"id": 9, "camera": "yard", "confidence": 0.12}})[0]
    assert unknown["kind"] == "vision.face.unknown"
    assert "person_id" not in unknown["details"] and "name" not in json.dumps(unknown)
    known = store.events_from_tool_result("face_match", {"camera": "yard"}, {
        "ok": True, "matched": True, "person": {"id": 7, "name": "Alice"}, "similarity": 0.99,
        "sighting": {"id": 10, "camera": "yard"}})[0]
    assert known["kind"] == "vision.face.known" and known["details"]["person_id"] == 7
    assert "Alice" not in json.dumps(known)
    tracks = store.events_from_tool_result("track_update", {"camera": "north-gate"}, {
        "ok": True, "camera": "north-gate", "created": [11], "lost": [12]})
    assert {e["kind"] for e in tracks} == {"vision.track.created", "vision.track.lost"}


def test_dedupe_window_rate_limit_and_delivery_retry(tmp_path):
    store_mod = submodule("store")
    clock = [1_800_000_000]
    services = _services(tmp_path, dedupe_seconds=30, max_events_per_minute=2, min_confidence=0.6)
    sent = []

    def emitter(payload):
        sent.append(payload)
        return {"ok": True, "id": 100 + len(sent)}

    store = store_mod.BridgeStore(services, clock=lambda: clock[0], emitter=emitter)
    event = lambda frame: store.events_from_tool_result("object_detect", {"camera": "cup", "frame_id": frame}, {
        "ok": True, "detections": [{"id": frame, "label": "cup", "confidence": 0.9,
                                    "bbox": [0, 0, 0.1, 0.1], "camera": "cup", "frame_id": frame}]})[0]
    first = store.enqueue([event(1)]); assert first["queued"] == 1
    assert store.enqueue([event(1)])["queued"] == 0  # dedupe
    clock[0] += 31
    second = store.enqueue([event(2)]); assert second["queued"] == 1
    clock[0] += 1
    third = store.enqueue([event(3)]); assert third["queued"] == 0 and third["suppressed"] == 1  # rate cap 2/min
    drained = store.drain(limit=10)
    assert drained["delivered"] == 2 and drained["failed"] == 0
    delivered = store.events(status="delivered")
    assert len(delivered) == 2 and delivered[0]["sentinel_event_id"]

    rejecting = store_mod.BridgeStore(services, clock=lambda: clock[0], emitter=lambda payload: ToolError("zone unknown"))
    clock[0] += 120
    ids = rejecting.enqueue(rejecting.events_from_tool_result("face_match", {"camera": "other"}, {
        "ok": True, "matched": False, "similarity": 0.1, "sighting": {"id": 2, "camera": "other"}}))["ids"]
    result = rejecting.drain(ids=ids)
    assert result["failed"] == 1 and result["delivered"] == 0
    pending = rejecting.events(status="pending")
    assert pending[0]["attempts"] == 1 and "zone unknown" in pending[0]["last_error"]


def test_hook_enqueues_and_never_breaks_tool_call(tmp_path):
    module = load_package()
    store_mod = submodule("store")
    services = _services(tmp_path, dedupe_seconds=0)
    ctx = types.SimpleNamespace(services=services, plugin_id="sentinel-bridge")
    event = types.SimpleNamespace(tool_name="object_detect", args={"camera": "cup"}, status="ok", result={
        "ok": True, "detections": [{"id": 5, "label": "cup", "confidence": 0.95,
                                    "bbox": [0, 0, 0.1, 0.1], "camera": "cup", "frame_id": 2}]})
    module.bridge_on_tool_finished(ctx, event)
    rows = store_mod.BridgeStore(services).events()
    assert len(rows) == 1 and rows[0]["kind"] == "vision.cup.seen"
    assert rows[0]["status"] == "pending" and rows[0]["attempts"] >= 1
    # the real runtime delivers the result as a JSON string
    event_json = types.SimpleNamespace(
        tool_name="object_detect", args={"camera": "mug"}, status="ok",
        result=json.dumps({"ok": True, "detections": [{"id": 6, "label": "mug", "confidence": 0.9,
                                                       "bbox": [0, 0, 0.1, 0.1], "camera": "mug", "frame_id": 3}]}))
    module.bridge_on_tool_finished(ctx, event_json)
    rows = store_mod.BridgeStore(services).events()
    assert len(rows) == 2 and rows[0]["kind"] == "vision.mug.seen"
    module.bridge_on_tool_finished(ctx, types.SimpleNamespace(tool_name="terminal", args={}, result={"ok": True}, status="ok"))
    assert len(store_mod.BridgeStore(services).events()) == 2


def test_path_b_scan_cursors_privacy_and_full_delivery(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path, dedupe_seconds=0, min_confidence=0.5)
    src = tmp_path / "data"
    src.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(src / "objects.db"))
    con.executescript("CREATE TABLE detections (id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER, received_at INTEGER, camera TEXT, frame_id INTEGER, label TEXT, confidence REAL, bbox TEXT, attributes TEXT, source TEXT);")
    con.execute("INSERT INTO detections (at, received_at, camera, frame_id, label, confidence, bbox, attributes, source) VALUES (1798839000,1798839000,'north-gate',2,'person',0.9,'[0.1,0.1,0.2,0.4]','{}','manual')")
    con.commit(); con.close()
    con = sqlite3.connect(str(src / "tracker.db"))
    con.executescript("CREATE TABLE tracks (id INTEGER PRIMARY KEY AUTOINCREMENT, camera TEXT, label TEXT, state TEXT, first_seen INTEGER, last_seen INTEGER, hits INTEGER, missed INTEGER, bbox TEXT, path TEXT, confidence REAL, attributes TEXT, ended_at INTEGER);")
    con.execute("INSERT INTO tracks (id, camera, label, state, first_seen, last_seen, hits, missed, bbox, path, confidence, attributes) VALUES (1,'north-gate','person','active',1,2,2,0,'[0,0,0.1,0.1]','[]',0.9,'{}')")
    con.execute("INSERT INTO tracks (id, camera, label, state, first_seen, last_seen, hits, missed, bbox, path, confidence, attributes, ended_at) VALUES (2,'north-gate','car','lost',1,2,1,3,'[0,0,0.1,0.1]','[]',0.5,'{}',1798839100)")
    con.commit(); con.close()
    con = sqlite3.connect(str(src / "plates.db"))
    con.executescript("CREATE TABLE reads (id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER, received_at INTEGER, camera TEXT, frame_id INTEGER, plate_hash TEXT, plate TEXT, plate_masked TEXT, jurisdiction TEXT, confidence REAL, bbox TEXT, image_path TEXT, matched TEXT, list_type TEXT, source TEXT);")
    con.execute("INSERT INTO reads (at, received_at, camera, frame_id, plate_hash, plate, plate_masked, jurisdiction, confidence, bbox, image_path, matched, list_type, source) VALUES (1798839000,1798839000,'north-gate',2,'h1','','XY***7','',1.0,'[]','','{}','','manual')")
    con.execute("INSERT INTO reads (at, received_at, camera, frame_id, plate_hash, plate, plate_masked, jurisdiction, confidence, bbox, image_path, matched, list_type, source) VALUES (1798839001,1798839001,'north-gate',2,'h2','ABC123','AB***3','',1.0,'[]','','{\"label\":\"Visitor\"}','watch','manual')")
    con.commit(); con.close()
    con = sqlite3.connect(str(src / "faces.db"))
    con.executescript("CREATE TABLE people (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, consent INTEGER, consent_ref TEXT, notes TEXT, active INTEGER, created_at INTEGER); CREATE TABLE sightings (id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER, received_at INTEGER, camera TEXT, frame_id INTEGER, person_id INTEGER, confidence REAL, bbox TEXT, image_path TEXT, redacted INTEGER, meta TEXT);")
    con.execute("INSERT INTO people (id,name,consent,created_at) VALUES (1,'Alice',1,1)")
    con.execute("INSERT INTO sightings (at, received_at, camera, frame_id, person_id, confidence, bbox, image_path, redacted, meta) VALUES (1798839000,1798839000,'yard',3,1,0.99,'[]','',0,'{}')")
    con.execute("INSERT INTO sightings (at, received_at, camera, frame_id, person_id, confidence, bbox, image_path, redacted, meta) VALUES (1798839001,1798839001,'yard',4,NULL,0.2,'[]','',1,'{}')")
    con.commit(); con.close()

    store = store_mod.BridgeStore(services)
    scanned = store.scan()
    assert scanned["scanned"] == 8 and scanned["pending"] == 8
    events = store.events(limit=50)
    kinds = {e["kind"] for e in events}
    assert {"vision.person.seen", "vision.track.created", "vision.track.lost", "plate.read",
            "plate.watchlist.hit", "vision.face.known", "vision.face.unknown"} <= kinds
    masked = [e for e in events if e["kind"] == "plate.read"][0]
    assert "ABC123" not in json.dumps(masked) and masked["details"]["plate_display"] == "XY***7"
    known = [e for e in events if e["kind"] == "vision.face.known"][0]
    assert known["details"]["person_id"] == 1 and "Alice" not in json.dumps(known)
    assert store.scan()["scanned"] == 0
    store._emitter = lambda payload: {"ok": True, "id": 1}
    drained = store.drain(limit=50)
    assert drained["delivered"] == 8 and store.events(status="pending") == []


def test_only_a_confirmed_event_id_can_mark_delivery(tmp_path):
    store_mod = submodule("store")
    replies = iter(['{"error":"unknown zone"}', 'not JSON', {"ok": False, "id": 7}, None,
                    '{"ok":true,"deduplicated":true,"id":8}'])
    store = store_mod.BridgeStore(_services(tmp_path), emitter=lambda _: next(replies))
    store.enqueue(store.events_from_tool_result("object_detect", {"camera": "room"}, {
        "ok": True, "detections": [{"id": 1, "label": "cup", "confidence": 0.92, "frame_id": 3}]}))
    for attempt in range(1, 5):
        outcome = store.drain()
        assert outcome["delivered"] == 0 and outcome["failed"] == 1
        assert store.events(status="pending")[0]["attempts"] == attempt
    assert store.drain()["delivered"] == 1
    assert store.events(status="delivered")[0]["sentinel_event_id"] == 8
