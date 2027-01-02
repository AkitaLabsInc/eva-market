"""Sentinel Bridge hardening: Path A shaping/idempotence, Path B cursors and
malformed-row handling, receipt validation, status/outbox counts (offline, fakes only)."""
from __future__ import annotations

import json
import sqlite3
import types
from pathlib import Path

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost

from sentinel_bridge_test_support import ROOT, load_package, submodule

T0 = 1_800_000_000


def _services(tmp_path, **settings):
    base = {"cli_fallback": False, "sources_dir": str(Path(tmp_path) / "data")}
    base.update(settings)
    return FakeServices(profile_home=tmp_path, settings=base).to_services()


def _store(tmp_path, clock=None, emitter=None, **settings):
    store_mod = submodule("store")
    services = _services(tmp_path, **settings)
    kwargs = {}
    if clock is not None:
        kwargs["clock"] = lambda: clock[0]
    if emitter is not None:
        kwargs["emitter"] = emitter
    return store_mod.BridgeStore(services, **kwargs), services


def _detect(label="cup", confidence=0.9, camera="cam", frame_id=1, det_id=1, **extra):
    item = {"id": det_id, "label": label, "confidence": confidence, "camera": camera, "frame_id": frame_id}
    item.update(extra)
    return item


def _make_source_dbs(src: Path):
    src.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(src / "objects.db"))
    con.executescript("CREATE TABLE detections (id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER, received_at INTEGER, camera TEXT, frame_id INTEGER, label TEXT, confidence REAL, bbox TEXT, attributes TEXT, source TEXT);")
    con.commit(); con.close()
    con = sqlite3.connect(str(src / "tracker.db"))
    con.executescript("CREATE TABLE tracks (id INTEGER PRIMARY KEY AUTOINCREMENT, camera TEXT, label TEXT, state TEXT, first_seen INTEGER, last_seen INTEGER, hits INTEGER, missed INTEGER, bbox TEXT, path TEXT, confidence REAL, attributes TEXT, ended_at INTEGER);")
    con.commit(); con.close()
    con = sqlite3.connect(str(src / "plates.db"))
    con.executescript("CREATE TABLE reads (id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER, received_at INTEGER, camera TEXT, frame_id INTEGER, plate_hash TEXT, plate TEXT, plate_masked TEXT, jurisdiction TEXT, confidence REAL, bbox TEXT, image_path TEXT, matched TEXT, list_type TEXT, source TEXT);")
    con.commit(); con.close()
    con = sqlite3.connect(str(src / "faces.db"))
    con.executescript("CREATE TABLE people (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, consent INTEGER, consent_ref TEXT, notes TEXT, active INTEGER, created_at INTEGER); CREATE TABLE sightings (id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER, received_at INTEGER, camera TEXT, frame_id INTEGER, person_id INTEGER, confidence REAL, bbox TEXT, image_path TEXT, redacted INTEGER, meta TEXT);")
    con.commit(); con.close()


def test_patha_object_event_shaping_variants(tmp_path):
    store, _ = _store(tmp_path, dedupe_seconds=0)
    events = store.events_from_tool_result("object_detect", {"camera": "args-cam", "frame_id": 7}, {"ok": True, "detections": [
        _detect(label="Big Dog!", confidence=0.87654, camera="yard", frame_id=7, bbox=[0.1, 0.2],
                attributes={"color": "brown"}, at_iso="2027-01-02T00:00:00Z"),
        _detect(label="cup", confidence=0.9, camera="", frame_id=None, det_id=42),
    ]})
    first, second = events
    assert first["kind"] == "vision.big_dog.seen"
    assert first["summary"] == "Big Dog! seen at yard (0.88)"
    assert first["details"]["confidence"] == 0.8765
    assert first["details"]["bbox"] == [0.1, 0.2]
    assert first["details"]["attributes"] == {"color": "brown"}
    assert first["details"]["frame_id"] == 7  # item frame wins over fallback
    assert first["dedupe_key"] == "object:yard:Big Dog!:7"
    assert first["at"] == "2027-01-02T00:00:00Z"
    assert first["zone"] == "yard"
    # no frame_id on the item -> args frame_id is NOT substituted when item carries None?
    # (item.get("frame_id", fallback) returns the explicit None, dedupe falls to detection id)
    assert second["details"]["camera"] == "args-cam"
    assert second["dedupe_key"] == "object:args-cam:cup:42"
    assert second["details"]["bbox"] == []


def test_patha_malformed_detection_skipped_others_kept_and_recorded(tmp_path):
    store, _ = _store(tmp_path, dedupe_seconds=0)
    events = store.events_from_tool_result("object_detect", {"camera": "c"}, {"ok": True, "detections": [
        _detect(label="cup", det_id=1),
        _detect(label="bad", confidence="high", det_id=2),
        "not-a-dict",
        {"id": 3, "confidence": 0.9, "camera": "c"},  # no label
        _detect(label="mug", det_id=4),
    ]})
    assert [e["details"]["label"] for e in events] == ["cup", "mug"]
    assert "malformed" in store.status()["last_error"]


def test_patha_plate_privacy_variants(tmp_path):
    store, _ = _store(tmp_path, dedupe_seconds=0)
    def plate(read):
        return store.events_from_tool_result("plate_record", {}, {"ok": True, "read": read})
    plain = plate({"id": 1, "camera": "gate", "plate_hash": "h1", "plate": "SECRET9",
                   "plate_display": "", "watchlist_hit": False, "confidence": 0.9})[0]
    assert plain["details"]["plate_display"] == "***"
    assert "SECRET9" not in json.dumps(plain)
    masked = plate({"id": 2, "camera": "gate", "plate_hash": "h2", "plate_display": "AB***9",
                    "confidence": 0.9, "jurisdiction": "ON"})[0]
    assert masked["details"]["plate_display"] == "AB***9"
    assert masked["details"]["jurisdiction"] == "ON"
    assert masked["details"]["read_id"] == 2
    blocked = plate({"id": 3, "camera": "gate", "plate_hash": "h3", "plate": "XYZ777",
                     "list_type": "block"})[0]
    assert blocked["kind"] == "plate.watchlist.hit" and blocked["severity"] == "warning"
    assert blocked["details"]["plate_display"] == "XYZ777"  # readable only on a hit
    assert plate("not-a-dict-result") == []
    assert plate({}) == []  # an empty read shapes no event at all
    detects = store.events_from_tool_result("plate_detect", {"camera": "gate"},
                                            {"ok": True, "reads": [{}, {"id": 4, "camera": "gate",
                                                                      "plate_hash": "h4",
                                                                      "plate_display": "Q***4"}]})
    assert len(detects) == 1 and detects[0]["details"]["read_id"] == 4


def test_patha_face_known_unknown_variants(tmp_path):
    store, _ = _store(tmp_path, dedupe_seconds=0)
    def face(result, args=None):
        return store.events_from_tool_result("face_match", args or {"camera": "yard"}, result)[0]
    ghost = face({"ok": True, "matched": True, "person": None, "similarity": 0.9,
                  "sighting": {"id": 1, "camera": "yard"}})
    assert ghost["kind"] == "vision.face.unknown" and "person_id" not in ghost["details"]
    noid = face({"ok": True, "matched": True, "person": {"name": "Alice"}, "similarity": 0.9,
                 "sighting": {"id": 2, "camera": "yard"}})
    assert noid["kind"] == "vision.face.unknown"
    known = face({"ok": True, "matched": True, "person": {"id": 7, "name": "Alice"}, "similarity": 0.987654,
                  "sighting": {"id": 3, "camera": "yard", "frame_id": 11}})
    assert known["kind"] == "vision.face.known"
    assert known["details"]["person_id"] == 7 and known["details"]["similarity"] == 0.9877
    assert known["details"]["sighting_id"] == 3 and known["details"]["frame_id"] == 11
    assert "Alice" not in json.dumps(known)
    fuzzy = face({"ok": True, "matched": False, "similarity": "banana",
                  "sighting": {"id": 4, "camera": "yard"}})
    assert fuzzy["kind"] == "vision.face.unknown" and "similarity" not in fuzzy["details"]


def test_patha_track_events_skip_bad_ids(tmp_path):
    store, _ = _store(tmp_path, dedupe_seconds=0)
    events = store.events_from_tool_result("track_update", {"camera": "args-cam"}, {
        "ok": True, "created": ["bad", 7, None, "9"], "lost": [None, 8]})
    by_kind = {e["kind"]: e for e in events}
    assert int(by_kind["vision.track.created"]["details"]["track_id"]) in (7, 9)
    assert len([e for e in events if e["kind"] == "vision.track.created"]) == 2
    assert len([e for e in events if e["kind"] == "vision.track.lost"]) == 1
    assert by_kind["vision.track.lost"]["details"]["track_id"] == 8
    assert by_kind["vision.track.created"]["zone"] == "args-cam"
    assert by_kind["vision.track.created"]["details"]["label"] == "object"


def test_patha_result_envelope_guards(tmp_path):
    store, _ = _store(tmp_path, dedupe_seconds=0)
    detect = _detect()
    assert store.events_from_tool_result("terminal", {}, {"ok": True}) == []
    assert store.events_from_tool_result("object_detect", {}, {"ok": False, "detections": [detect]}) == []
    assert store.events_from_tool_result("object_detect", {}, "not json") == []
    assert store.events_from_tool_result("object_detect", {}, [detect]) == []
    assert store.events_from_tool_result("object_detect", {}, {"ok": True}) == []
    assert store.events_from_tool_result("plate_detect", {}, {"ok": True, "reads": None}) == []
    as_json = store.events_from_tool_result("object_detect", {"camera": "c"},
                                            json.dumps({"ok": True, "detections": [detect]}))
    assert len(as_json) == 1


def test_hook_idempotence_status_and_result_guards(tmp_path):
    module = load_package()
    store_mod = submodule("store")
    services = _services(tmp_path, dedupe_seconds=30)
    ctx = types.SimpleNamespace(services=services, plugin_id="sentinel-bridge")
    def fire(**overrides):
        event = {"tool_name": "object_detect", "args": {"camera": "cup"}, "status": "ok",
                 "result": {"ok": True, "detections": [_detect(camera="cup", frame_id=2)]}}
        event.update(overrides)
        module.bridge_on_tool_finished(ctx, types.SimpleNamespace(**event))
    fire()
    fire()  # identical second call: dedupe suppresses, no second outbox row
    rows = store_mod.BridgeStore(services).events()
    assert len(rows) == 1
    fire(status="error")
    fire(tool_name="terminal")
    fire(result=["not", "a", "dict"])
    fire(result="{broken json")
    fire(args=None, result={"ok": True, "detections": [_detect(label="mug", camera="cup", frame_id=3)]})
    rows = store_mod.BridgeStore(services).events(limit=10)
    assert len(rows) == 2  # only the mug (args=None falls back to the item camera)


def test_hook_delivers_with_fake_emitter(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    sent = []
    def emitter(payload):
        sent.append(payload)
        return {"ok": True, "id": 555}
    monkeypatch.setattr(module, "BridgeStore",
                        lambda services: store_mod.BridgeStore(services, emitter=emitter))
    services = _services(tmp_path, dedupe_seconds=0)
    ctx = types.SimpleNamespace(services=services, plugin_id="sentinel-bridge")
    event = types.SimpleNamespace(tool_name="object_detect", args={"camera": "cup"}, status="ok",
                                  result=json.dumps({"ok": True, "detections": [_detect(camera="cup")]}))
    module.bridge_on_tool_finished(ctx, event)
    rows = store_mod.BridgeStore(services).events()
    assert rows[0]["status"] == "delivered" and rows[0]["sentinel_event_id"] == 555
    assert sent and sent[0]["kind"] == "vision.cup.seen"


def test_enqueue_policy_filters(tmp_path):
    store, _ = _store(tmp_path, dedupe_seconds=0, enabled_sources="object,plate",
                      allowed_labels="Person, CUP", min_confidence=0.6)
    def obj(label, conf, frame):
        return store.events_from_tool_result("object_detect", {"camera": "c"},
                                             {"ok": True, "detections": [_detect(label=label, confidence=conf, frame_id=frame)]})[0]
    queued = store.enqueue([
        obj("person", 0.6, 1),          # exactly at min confidence, label allowed (case-insensitive)
        obj("dog", 0.9, 2),             # label not allowed
        obj("cup", 0.59, 3),            # below min confidence
    ])
    assert queued == {"queued": 1, "suppressed": 2, "ids": queued["ids"]} and len(queued["ids"]) == 1
    track = store.events_from_tool_result("track_update", {"camera": "c"},
                                          {"ok": True, "camera": "c", "created": [5]})[0]
    face = store.events_from_tool_result("face_match", {"camera": "c"},
                                         {"ok": True, "matched": False, "sighting": {"id": 1, "camera": "c"}})[0]
    disabled = store.enqueue([track, face])  # tracker/face not in enabled_sources
    assert disabled["queued"] == 0 and disabled["suppressed"] == 2
    assert store.status()["suppressed"] == 4
    # allowed_labels only applies to object events; a plate queues regardless
    plate = store.events_from_tool_result("plate_record", {}, {"ok": True, "read": {
        "id": 1, "camera": "c", "plate_hash": "h", "plate_display": "A***1", "confidence": 0.9}})[0]
    assert store.enqueue([plate])["queued"] == 1


def test_enqueue_dedupe_boundary_and_zero_disables(tmp_path):
    clock = [T0]
    store, _ = _store(tmp_path, clock, dedupe_seconds=30, min_confidence=0.0)
    def cup(frame):
        return store.events_from_tool_result("object_detect", {"camera": "c"},
                                             {"ok": True, "detections": [_detect(frame_id=frame, det_id=frame)]})[0]
    assert store.enqueue([cup(1)])["queued"] == 1
    clock[0] += 30  # exact edge: still inside the window
    assert store.enqueue([cup(1)])["queued"] == 0
    clock[0] += 1
    assert store.enqueue([cup(1)])["queued"] == 1
    clock2 = [T0]
    store2, _ = _store(tmp_path / "zero", clock2, dedupe_seconds=0, min_confidence=0.0)
    assert store2.enqueue([cup(1)])["queued"] == 1
    assert store2.enqueue([cup(1)])["queued"] == 1  # window 0 disables dedupe entirely


def test_enqueue_rate_cap_exact_boundary_and_recovery(tmp_path):
    clock = [T0]
    store, _ = _store(tmp_path, clock, dedupe_seconds=0, max_events_per_minute=2, min_confidence=0.0)
    def cup(frame):
        return store.events_from_tool_result("object_detect", {"camera": "c"},
                                             {"ok": True, "detections": [_detect(frame_id=frame, det_id=frame)]})[0]
    assert store.enqueue([cup(1)])["queued"] == 1
    assert store.enqueue([cup(2)])["queued"] == 1
    assert store.enqueue([cup(3)])["queued"] == 0
    clock[0] += 60  # both rows still inside the trailing minute at the exact edge
    assert store.enqueue([cup(3)])["queued"] == 0
    clock[0] += 1
    assert store.enqueue([cup(3)])["queued"] == 1


def test_receipt_id_validation_matrix():
    store_mod = submodule("store")
    assert store_mod._receipt_id({"ok": True, "id": 5}) == 5
    assert store_mod._receipt_id('{"ok":true,"id":9}') == 9
    assert store_mod._receipt_id({"ok": True, "deduplicated": True, "id": 3}) == 3
    for answer, reason in [
        (ToolError("zone unknown"), "rejected"),
        ({"error": "boom"}, "rejected"),
        ({"ok": False, "id": 7}, "rejected"),
        ({"id": 7}, "rejected"),
        (None, "rejected"),
        ("not json", "invalid_receipt"),
        ({"ok": True}, "invalid_receipt"),
        ({"ok": True, "id": True}, "invalid_receipt"),
        ({"ok": True, "id": "5"}, "invalid_receipt"),
        ({"ok": True, "id": 0}, "invalid_receipt"),
        ({"ok": True, "id": 5.0}, "invalid_receipt"),
    ]:
        with pytest.raises(store_mod.BridgeError) as caught:
            store_mod._receipt_id(answer)
        assert caught.value.reason == reason, answer


def test_drain_failed_is_terminal_after_five_attempts(tmp_path):
    store, _ = _store(tmp_path, dedupe_seconds=0, emitter=lambda payload: ToolError("still no"))
    store.enqueue(store.events_from_tool_result("face_match", {"camera": "y"}, {
        "ok": True, "matched": False, "sighting": {"id": 1, "camera": "y"}}))
    for attempt in range(1, 5):
        outcome = store.drain()
        assert outcome["failed"] == 1
        row = store.events()[0]
        assert row["status"] == "pending" and row["attempts"] == attempt
        assert "still no" in row["last_error"]
    assert store.drain()["failed"] == 1
    row = store.events()[0]
    assert row["status"] == "failed" and row["attempts"] == 5
    # dead-lettered: further drains leave it untouched
    assert store.drain() == {"ok": True, "delivered": 0, "failed": 0, "results": []}
    assert store.events()[0]["attempts"] == 5
    assert store.status()["outbox"] == {"failed": 1}


def test_drain_limit_subset_and_cli_fallback_wiring(tmp_path, monkeypatch):
    store_mod = submodule("store")
    services = _services(tmp_path, dedupe_seconds=0, min_confidence=0.0)
    sent = []
    store = store_mod.BridgeStore(services, emitter=lambda p: sent.append(p) or {"ok": True, "id": 700 + len(sent)})
    for frame in (1, 2, 3):
        store.enqueue(store.events_from_tool_result(
            "object_detect", {"camera": "c"},
            {"ok": True, "detections": [_detect(frame_id=frame, det_id=frame)]}))
    one = store.drain(limit=1)
    assert one["delivered"] == 1 and sent[0]["dedupe_key"].endswith(":1")
    pending_ids = sorted(row["id"] for row in store.events(status="pending", limit=10))
    subset = store.drain(ids=[pending_ids[-1]])  # deliver only the newest pending row (frame 3)
    assert subset["delivered"] == 1
    remaining = store.events(status="pending")
    assert len(remaining) == 1 and remaining[0]["details"]["frame_id"] == 2


def test_drain_without_nested_tool_and_fallback_disabled_records_error(tmp_path):
    store, _ = _store(tmp_path, dedupe_seconds=0)  # cli_fallback False via _services
    store.enqueue(store.events_from_tool_result("face_match", {"camera": "y"}, {
        "ok": True, "matched": False, "sighting": {"id": 1, "camera": "y"}}))
    outcome = store.drain()
    assert outcome["delivered"] == 0 and outcome["failed"] == 1
    row = store.events()[0]
    assert row["status"] == "pending" and row["attempts"] == 1
    assert "cli_fallback disabled" in row["last_error"]


def test_drain_cli_fallback_invoked_when_nested_tool_raises(tmp_path, monkeypatch):
    store_mod = submodule("store")
    services = _services(tmp_path, dedupe_seconds=0, cli_fallback=True)
    store = store_mod.BridgeStore(services)  # no emitter: uses services.tools.call then CLI fallback
    fallback_calls = []
    def fake_cli(payload):
        fallback_calls.append(payload)
        return {"ok": True, "id": 777}
    monkeypatch.setattr(store, "_cli_emit", fake_cli)
    store.enqueue(store.events_from_tool_result("face_match", {"camera": "y"}, {
        "ok": True, "matched": False, "sighting": {"id": 1, "camera": "y"}}))
    outcome = store.drain()
    assert outcome["delivered"] == 1
    assert fallback_calls and fallback_calls[0]["kind"] == "vision.face.unknown"
    assert store.events()[0]["sentinel_event_id"] == 777


def test_scan_objects_malformed_rows_skipped_loudly_cursor_advances(tmp_path):
    src = Path(tmp_path) / "data"
    _make_source_dbs(src)
    con = sqlite3.connect(str(src / "objects.db"))
    con.execute("INSERT INTO detections VALUES (1,100,100,'cam',1,'cup','bad','[]','{}','m')")
    con.execute("INSERT INTO detections VALUES (2,100,100,'cam',1,NULL,0.9,'[]','{}','m')")
    con.execute("INSERT INTO detections VALUES (3,100,100,'cam',1,'mug',0.9,'notjson','badjson','m')")
    con.execute("INSERT INTO detections VALUES (4,100,100,'cam',1,'cup',0.9,'[0,0,1,1]','{}','m')")
    con.commit(); con.close()
    store, _ = _store(tmp_path, dedupe_seconds=0, min_confidence=0.5)
    result = store.scan()
    assert result["scanned"] == 4 and result["pending"] == 2
    queued = store.events(limit=10)
    assert {e["details"]["label"] for e in queued} == {"mug", "cup"}
    mug = [e for e in queued if e["details"]["label"] == "mug"][0]
    assert mug["details"]["bbox"] == []  # malformed JSON degrades to empty, row still queued
    assert "malformed" in store.status()["last_error"]
    assert store.status()["cursors"]["objects"] == 4
    assert store.scan()["scanned"] == 0  # poison rows are behind the cursor, not retried forever


def test_scan_missing_or_corrupt_source_db_is_loud(tmp_path):
    src = Path(tmp_path) / "data"
    src.mkdir(parents=True)
    store, _ = _store(tmp_path, dedupe_seconds=0)
    # no source DBs at all: a normal empty scan, no error recorded
    assert store.scan()["scanned"] == 0
    assert store.status()["last_error"] == ""
    con = sqlite3.connect(str(src / "objects.db"))
    con.execute("CREATE TABLE other (x)")
    con.commit(); con.close()
    (src / "plates.db").write_bytes(b"definitely not sqlite")
    result = store.scan()
    assert result["ok"] is True and result["scanned"] == 0
    assert "plates.db" in store.status()["last_error"]


def test_scan_plates_nonwatchlist_raw_plate_is_masked(tmp_path):
    src = Path(tmp_path) / "data"
    _make_source_dbs(src)
    con = sqlite3.connect(str(src / "plates.db"))
    con.execute("INSERT INTO reads VALUES (1,100,100,'gate',1,'h1','SECRET1','SE***1','ON',1.0,'[]','','{}','','manual')")
    con.execute("INSERT INTO reads VALUES (2,101,101,'gate',1,'h2','ABC123','AB***3','ON',1.0,'[]','','{\"label\":\"Visitor\"}','watch','manual')")
    con.execute("INSERT INTO reads VALUES (3,102,102,'gate',1,'h3','','Q***3','ON',0.9,'[]','','not-json-match','','manual')")
    con.commit(); con.close()
    store, _ = _store(tmp_path, dedupe_seconds=0, min_confidence=0.5)
    assert store.scan()["scanned"] == 3
    events = {e["details"]["read_id"]: e for e in store.events(limit=10)}
    assert events[1]["details"]["plate_display"] == "SE***1"
    assert events[1]["kind"] == "plate.read"
    assert "SECRET1" not in json.dumps(store.events(limit=10))
    assert events[2]["kind"] == "plate.watchlist.hit"
    assert events[2]["details"]["plate_display"] == "ABC123"
    assert events[2]["details"]["label"] == "Visitor"
    assert events[3]["details"]["plate_display"] == "Q***3"
    assert "label" not in events[3]["details"]  # malformed matched JSON degrades to {}


def test_scan_tracker_lost_same_ended_at_rows_not_lost(tmp_path):
    src = Path(tmp_path) / "data"
    _make_source_dbs(src)
    con = sqlite3.connect(str(src / "tracker.db"))
    for i in (1, 2, 3):
        con.execute("INSERT INTO tracks VALUES (?,?, 'person','lost',1,2,1,3,'[]','[]',0.9,'{}',5000)",
                    (i, f"cam-{i}"))
    con.execute("INSERT INTO tracks VALUES (4,'cam-4','car','active',1,2,1,0,'[]','[]',0.9,'{}',NULL)")
    con.commit(); con.close()
    store, _ = _store(tmp_path, dedupe_seconds=0, min_confidence=0.0, poll_batch=1)
    result = store.scan(max_pages=25)
    assert result["scanned"] == 7  # 4 created + 3 lost, despite batch=1 and one shared ended_at
    events = store.events(limit=20)
    lost = [e for e in events if e["kind"] == "vision.track.lost"]
    assert sorted(e["details"]["track_id"] for e in lost) == [1, 2, 3]
    by_track = {e["details"]["track_id"]: e for e in lost}
    assert by_track[2]["details"]["camera"] == "cam-2"
    assert by_track[2]["dedupe_key"] == "track-lost:cam-2:2"
    created = [e for e in events if e["kind"] == "vision.track.created"]
    assert sorted(e["details"]["camera"] for e in created) == ["cam-1", "cam-2", "cam-3", "cam-4"]
    assert store.scan()["scanned"] == 0


def test_scan_faces_orphan_person_and_bad_confidence(tmp_path):
    src = Path(tmp_path) / "data"
    _make_source_dbs(src)
    con = sqlite3.connect(str(src / "faces.db"))
    con.execute("INSERT INTO people (id,name,consent,created_at) VALUES (1,'Alice',1,1)")
    con.execute("INSERT INTO sightings VALUES (1,100,100,'yard',1,1,0.99,'[]','',0,'{}')")
    con.execute("INSERT INTO sightings VALUES (2,101,101,'yard',2,99,0.5,'[]','',0,'{}')")
    con.execute("INSERT INTO sightings VALUES (3,102,102,'yard',3,NULL,'bad','[]','',1,'{}')")
    con.commit(); con.close()
    store, _ = _store(tmp_path, dedupe_seconds=0)
    assert store.scan()["scanned"] == 3
    events = store.events(limit=10)
    known = [e for e in events if e["kind"] == "vision.face.known"]
    assert {e["details"]["person_id"] for e in known} == {1, 99}  # orphan id still known-shaped
    assert "Alice" not in json.dumps(events)
    unknown = [e for e in events if e["kind"] == "vision.face.unknown"]
    assert len(unknown) == 1 and "similarity" not in unknown[0]["details"]


def test_scan_paging_batch_and_max_pages(tmp_path):
    src = Path(tmp_path) / "data"
    _make_source_dbs(src)
    con = sqlite3.connect(str(src / "objects.db"))
    for i in range(1, 6):
        con.execute("INSERT INTO detections VALUES (?,100,100,'cam',1,'cup',0.9,'[]','{}','m')", (i,))
    con.commit(); con.close()
    store, _ = _store(tmp_path, dedupe_seconds=0, min_confidence=0.0, poll_batch=2)
    first = store.scan(max_pages=1)
    assert first["scanned"] == 2 and first["pending"] == 2
    assert store.status()["cursors"] == {"objects": 2}
    rest = store.scan()
    assert rest["scanned"] == 3
    assert store.scan()["scanned"] == 0
    assert len(store.events(status="pending", limit=20)) == 5


def test_scan_disabled_sources_leave_cursors_untouched(tmp_path):
    src = Path(tmp_path) / "data"
    _make_source_dbs(src)
    con = sqlite3.connect(str(src / "objects.db"))
    con.execute("INSERT INTO detections VALUES (1,100,100,'cam',1,'cup',0.9,'[]','{}','m')")
    con.commit(); con.close()
    con = sqlite3.connect(str(src / "plates.db"))
    con.execute("INSERT INTO reads VALUES (1,100,100,'gate',1,'h1','','A***1','',1.0,'[]','','{}','','manual')")
    con.commit(); con.close()
    store, _ = _store(tmp_path, dedupe_seconds=0, enabled_sources="plate")
    result = store.scan()
    assert result["scanned"] == 1
    status = store.status()
    assert status["enabled_sources"] == ["plate"]
    assert status["cursors"] == {"plates": 1}
    assert [e["kind"] for e in store.events()] == ["plate.read"]


def test_scan_only_new_rows_after_cursor(tmp_path):
    src = Path(tmp_path) / "data"
    _make_source_dbs(src)
    store, _ = _store(tmp_path, dedupe_seconds=0, min_confidence=0.0)
    assert store.scan()["scanned"] == 0
    con = sqlite3.connect(str(src / "objects.db"))
    con.execute("INSERT INTO detections VALUES (1,100,100,'cam',1,'cup',0.9,'[]','{}','m')")
    con.commit(); con.close()
    assert store.scan()["scanned"] == 1
    con = sqlite3.connect(str(src / "objects.db"))
    con.execute("INSERT INTO detections VALUES (2,101,101,'cam',2,'mug',0.9,'[]','{}','m')")
    con.commit(); con.close()
    assert store.scan()["scanned"] == 1
    assert store.scan()["scanned"] == 0
    assert len(store.events(limit=10)) == 2


def test_status_outbox_counts_cursors_and_policy(tmp_path):
    src = Path(tmp_path) / "data"
    _make_source_dbs(src)
    con = sqlite3.connect(str(src / "objects.db"))
    con.execute("INSERT INTO detections VALUES (1,100,100,'cam',1,'cup',0.9,'[]','{}','m')")
    con.commit(); con.close()
    clock = [T0]
    sent = []
    store, _ = _store(tmp_path, clock,
                      emitter=lambda p: sent.append(p) or {"ok": True, "id": 42},
                      dedupe_seconds=0, min_confidence=0.5)
    store.scan()
    store.enqueue(store.events_from_tool_result(
        "object_detect", {"camera": "c"},
        {"ok": True, "detections": [_detect(frame_id=9, det_id=9)]}))
    # below-min-confidence cup is suppressed and counted in the stats
    store.enqueue(store.events_from_tool_result(
        "object_detect", {"camera": "c"},
        {"ok": True, "detections": [_detect(label="cup", confidence=0.1, frame_id=10)]}))
    status = store.status()
    assert status["outbox"] == {"pending": 2}
    assert status["pending"] == 2 and status["suppressed"] == 1
    assert status["cursors"] == {"objects": 1}
    assert status["last_scan"] is not None
    assert status["min_confidence"] == 0.5 and status["dedupe_seconds"] == 0
    assert status["db"].endswith("bridge.db") and status["ok"] is True
    store.drain(limit=1)
    status = store.status()
    assert status["outbox"] == {"pending": 1, "delivered": 1}
    assert status["pending"] == 1


def test_zone_mapping_variants(tmp_path):
    store, _ = _store(tmp_path, dedupe_seconds=0, camera_zones='{"gate-cam": "gate", "empty": ""}')
    def zone_of(camera):
        return store.events_from_tool_result("object_detect", {"camera": camera},
                                             {"ok": True, "detections": [_detect(camera=camera)]})[0]["zone"]
    assert zone_of("gate-cam") == "gate"
    assert zone_of("other-cam") == "other-cam"
    assert zone_of("empty") == "empty"  # empty mapped value falls back to the camera id
    assert zone_of("") is None
    bad, _ = _store(tmp_path / "badjson", dedupe_seconds=0, camera_zones="{not json")
    assert bad.events_from_tool_result("object_detect", {"camera": "cam1"},
                                       {"ok": True, "detections": [_detect(camera="cam1")]})[0]["zone"] == "cam1"
    nondict, _ = _store(tmp_path / "nondict", dedupe_seconds=0, camera_zones='["gate-cam"]')
    assert nondict.events_from_tool_result("object_detect", {"camera": "gate-cam"},
                                           {"ok": True, "detections": [_detect(camera="gate-cam")]})[0]["zone"] == "gate-cam"


def test_event_args_payload_shaping(tmp_path):
    store, _ = _store(tmp_path, dedupe_seconds=0)
    row = {"source": "vision", "kind": "vision.cup.seen", "summary": "cup", "severity": "info",
           "details": '{"a": 1}', "zone": None, "at": None, "dedupe_key": None}
    payload = store.event_args(row)
    assert payload == {"source": "vision", "kind": "vision.cup.seen", "summary": "cup",
                       "severity": "info", "details": {"a": 1}}
    row.update({"zone": "gate", "at": "2027-01-02T00:00:00Z", "dedupe_key": "k1"})
    payload = store.event_args(row)
    assert payload["zone"] == "gate" and payload["at"] == "2027-01-02T00:00:00Z"
    assert payload["dedupe_key"] == "k1"


def test_tools_layer_scan_drain_poll_with_fake_emitter(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools = submodule("tools")
    src = Path(tmp_path) / "data"
    _make_source_dbs(src)
    con = sqlite3.connect(str(src / "objects.db"))
    con.execute("INSERT INTO detections VALUES (1,100,100,'cam',1,'cup',0.9,'[]','{}','m')")
    con.commit(); con.close()
    services = _services(tmp_path, dedupe_seconds=0, min_confidence=0.0)
    sent = []
    monkeypatch.setattr(tools, "BridgeStore",
                        lambda svc: store_mod.BridgeStore(svc, emitter=lambda p: sent.append(p) or {"ok": True, "id": 88}))
    status = tools.status(services)
    assert status["pending"] == 0 and status["ok"] is True
    scanned = tools.scan(services, tools.ScanParams(max_pages=9999))  # clamped to 200 in the handler
    assert scanned["scanned"] == 1 and scanned["pending"] == 1
    events = tools.events(services, tools.EventsParams(status="pending"))
    assert events["count"] == 1 and events["events"][0]["kind"] == "vision.cup.seen"
    polled = tools.poll(services, tools.PollParams(max_pages=5, drain_limit=10))
    assert polled == {"ok": True, "scanned": 0, "pending_after_scan": 1, "delivered": 1, "failed": 0}
    assert tools.events(services, tools.EventsParams(status="delivered"))["count"] == 1
    drained = tools.drain(services, tools.DrainParams(limit=10))
    assert drained["delivered"] == 0 and drained["results"] == []


def test_testhost_tools_and_cli(tmp_path):
    module = load_package()
    fake = FakeServices(profile_home=tmp_path, settings={
        "cli_fallback": False, "sources_dir": str(Path(tmp_path) / "data"), "dedupe_seconds": 0})
    host = TestHost(module.plugin, services=fake, plugin_id="sentinel-bridge")
    with host:
        status = host.call_tool("sentinel_bridge_status", {})
        assert status["ok"] is True and status["pending"] == 0
        scanned = host.call_tool("sentinel_bridge_scan", {"max_pages": 5})
        assert scanned["scanned"] == 0
        cli = host.run_command("bridge status", ["--json"])
        assert cli.status == 0 and json.loads(cli.text)["ok"] is True
        outbox = host.run_command("bridge outbox", ["--json"])
        assert json.loads(outbox.text)["count"] == 0
        root = host.run_command("bridge")
        assert root.status == 0 and "eva bridge" in root.text


def test_manifest_version_bumped():
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert "version: 0.1.2" in text
