"""Tracker hardening: IoU vs centroid association, lifecycle, filters (offline)."""
from __future__ import annotations

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices

from tracker_test_support import submodule


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _err(result, reason=None):
    assert isinstance(result, ToolError), result
    if reason is not None:
        assert result.details.get("reason") == reason, result
    return result


def _det(label="person", bbox=(0.1, 0.1, 0.2, 0.4), **kw):
    d = {"label": label, "bbox": list(bbox)}
    d.update(kw)
    return d


def test_bbox_iou_and_centroid_helpers():
    store = submodule("store")
    assert store.bbox_iou([0.1, 0.1, 0.2, 0.4], [0.1, 0.1, 0.2, 0.4]) == pytest.approx(1.0)
    assert store.bbox_iou([0.0, 0.0, 0.1, 0.1], [0.5, 0.5, 0.1, 0.1]) == 0.0
    # half-overlap in x: inter 0.05*0.2=0.01, union 0.04+0.04-0.01=0.07
    assert store.bbox_iou([0.0, 0.0, 0.2, 0.2], [0.15, 0.0, 0.2, 0.2]) == pytest.approx(0.01 / 0.07)
    assert store.bbox_iou([0.0, 0.0, 0.0, 0.2], [0.0, 0.0, 0.2, 0.2]) == 0.0  # degenerate area
    assert store.centroid([0.1, 0.2, 0.2, 0.4]) == [0.2, 0.4]
    assert store.centroid_distance([0.0, 0.0, 0.2, 0.2], [0.3, 0.4, 0.2, 0.2]) == pytest.approx(0.5)


def test_iou_match_updates_hits_path_bbox_confidence(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)
    first = tools.update(services, tools.UpdateParams(camera="gate", detections=[
        _det(confidence=0.9, attributes={"color": "red"})]))
    tid = first["created"][0]
    second = tools.update(services, tools.UpdateParams(camera="gate", detections=[
        _det(bbox=(0.12, 0.11, 0.2, 0.4), confidence=0.7, attributes={"color": "blue"})]))
    assert second["created"] == [] and second["matched"][0]["track_id"] == tid
    assert second["matched"][0]["iou"] > 0.3
    track = tools.track(services, tools.TrackIdParams(track_id=tid))
    assert track["hits"] == 2 and track["missed"] == 0
    assert track["bbox"] == [0.12, 0.11, 0.2, 0.4]
    assert track["confidence"] == 0.7 and track["attributes"] == {"color": "blue"}
    assert track["path"] == [[0.2, 0.3], [0.22, 0.31]]
    assert len(track["path"]) == track["hits"]


def test_centroid_fallback_matches_when_iou_low(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path, iou_threshold=0.3, max_distance=0.15)
    tools.update(services, tools.UpdateParams(camera="cam", detections=[
        _det(bbox=(0.10, 0.10, 0.05, 0.05))]))
    # disjoint (IoU 0) but centroid moved only 0.06 <= 0.15
    result = tools.update(services, tools.UpdateParams(camera="cam", detections=[
        _det(bbox=(0.16, 0.10, 0.05, 0.05))]))
    assert result["created"] == [] and len(result["matched"]) == 1
    assert result["matched"][0]["iou"] == 0.0
    assert result["matched"][0]["distance"] == pytest.approx(0.06)
    # beyond max_distance -> brand-new track, old one missed
    far = tools.update(services, tools.UpdateParams(camera="cam", detections=[
        _det(bbox=(0.60, 0.60, 0.05, 0.05))]))
    assert len(far["created"]) == 1 and far["matched"] == [] and len(far["missed"]) == 1


def test_max_distance_zero_disables_centroid_fallback(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path, max_distance=0)
    tools.update(services, tools.UpdateParams(camera="cam", detections=[
        _det(bbox=(0.10, 0.10, 0.05, 0.05))]))
    result = tools.update(services, tools.UpdateParams(camera="cam", detections=[
        _det(bbox=(0.16, 0.10, 0.05, 0.05))]))
    assert len(result["created"]) == 1 and result["matched"] == []


def test_strict_iou_threshold_without_fallback_creates_new(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path, iou_threshold=0.95, max_distance=0)
    tools.update(services, tools.UpdateParams(camera="cam", detections=[_det()]))
    moved = tools.update(services, tools.UpdateParams(camera="cam", detections=[
        _det(bbox=(0.12, 0.11, 0.2, 0.4))]))
    assert len(moved["created"]) == 1 and moved["matched"] == []


def test_label_mismatch_never_matches_and_is_case_sensitive(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)
    tools.update(services, tools.UpdateParams(camera="cam", detections=[_det(label="person")]))
    car = tools.update(services, tools.UpdateParams(camera="cam", detections=[_det(label="car")]))
    assert len(car["created"]) == 1 and car["matched"] == [] and len(car["missed"]) == 1
    upper = tools.update(services, tools.UpdateParams(camera="cam", detections=[_det(label="Person")]))
    assert len(upper["created"]) == 1 and upper["matched"] == []


def test_greedy_best_match_wins_competing_detections(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)
    first = tools.update(services, tools.UpdateParams(camera="cam", detections=[_det()]))
    tid = first["created"][0]
    # two detections both overlap the track; the closer (higher IoU) must win
    result = tools.update(services, tools.UpdateParams(camera="cam", detections=[
        _det(bbox=(0.18, 0.10, 0.2, 0.4)),
        _det(bbox=(0.101, 0.10, 0.2, 0.4)),
    ]))
    assert len(result["matched"]) == 1 and result["matched"][0]["track_id"] == tid
    assert result["matched"][0]["detection_index"] == 1
    assert len(result["created"]) == 1


def test_missed_counter_resets_on_rematch(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path, max_age=5)
    tid = tools.update(services, tools.UpdateParams(
        camera="cam", detections=[_det()]))["created"][0]
    tools.update(services, tools.UpdateParams(camera="cam", detections=[]))
    tools.update(services, tools.UpdateParams(camera="cam", detections=[]))
    mid = tools.track(services, tools.TrackIdParams(track_id=tid))
    assert mid["missed"] == 2 and mid["state"] == "active" and mid["hits"] == 1
    again = tools.update(services, tools.UpdateParams(camera="cam", detections=[
        _det(bbox=(0.11, 0.10, 0.2, 0.4))]))
    assert again["matched"][0]["track_id"] == tid
    after = tools.track(services, tools.TrackIdParams(track_id=tid))
    assert after["missed"] == 0 and after["hits"] == 2 and after["state"] == "active"


def test_lost_transition_boundary_and_no_resurrection(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path, max_age=2)
    tid = tools.update(services, tools.UpdateParams(
        camera="cam", at="1798839000", detections=[_det()]))["created"][0]
    for step in (1, 2):
        out = tools.update(services, tools.UpdateParams(
            camera="cam", at=f"179883900{step}", detections=[]))
        assert out["lost"] == [] and out["missed"] == [tid]
        assert tools.track(services, tools.TrackIdParams(track_id=tid))["state"] == "active"
    out = tools.update(services, tools.UpdateParams(
        camera="cam", at="1798839003", detections=[]))
    assert out["lost"] == [tid] and out["missed"] == []
    lost = tools.track(services, tools.TrackIdParams(track_id=tid))
    assert lost["state"] == "lost" and lost["ended_at"] == 1798839003 and lost["missed"] == 3
    # a lost track is never re-matched: same place creates a new id
    fresh = tools.update(services, tools.UpdateParams(
        camera="cam", at="1798839004", detections=[_det()]))
    assert fresh["matched"] == [] and fresh["created"] != [tid] and len(fresh["created"]) == 1
    assert tools.track(services, tools.TrackIdParams(track_id=tid))["state"] == "lost"


def test_per_camera_isolation(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path, max_age=1)
    a = tools.update(services, tools.UpdateParams(camera="gate", detections=[_det()]))["created"][0]
    b = tools.update(services, tools.UpdateParams(camera="yard", detections=[_det()]))["created"][0]
    assert a != b
    tools.update(services, tools.UpdateParams(camera="gate", detections=[]))
    tools.update(services, tools.UpdateParams(camera="gate", detections=[]))
    tools.update(services, tools.UpdateParams(camera="gate", detections=[]))
    assert tools.track(services, tools.TrackIdParams(track_id=a))["state"] == "lost"
    assert tools.track(services, tools.TrackIdParams(track_id=b))["state"] == "active"
    assert tools.track(services, tools.TrackIdParams(track_id=b))["missed"] == 0
    summary = tools.summary(services, tools.SummaryParams(camera="yard"))
    assert summary["active"] == 1 and summary["lost"] == 0


def test_detection_validation(tmp_path):
    tools = submodule("tools")
    store = submodule("store")
    services = _services(tmp_path)
    bad_tool_calls = [
        [{"label": "person"}],                                        # no bbox
        [{"label": "person", "bbox": [0.1, 0.1, 0.2]}],               # short bbox
        [{"label": "person", "bbox": [0.1, 0.1, 0, 0.4]}],            # zero width
        [{"label": "person", "bbox": [0.1, 0.1, 0.2, -0.4]}],         # negative height
        [{"label": "person", "bbox": ["x", 0.1, 0.2, 0.4]}],          # non-numeric
        [{"label": "", "bbox": [0.1, 0.1, 0.2, 0.4]}],                # blank label
        [{"label": "  ", "bbox": [0.1, 0.1, 0.2, 0.4]}],
    ]
    for dets in bad_tool_calls:
        _err(tools.update(services, tools.UpdateParams(camera="cam", detections=dets)), "bad_detection")
    assert tools.tracks(services, tools.ListParams())["count"] == 0  # nothing leaked in
    # store-level shape checks the typed tool params cannot express
    svc = store.TrackStore(services)
    with pytest.raises(store.TrackError):
        svc.track_update(camera="cam", detections="nope")
    with pytest.raises(store.TrackError):
        svc.track_update(camera="cam", detections=["not-a-dict"])
    with pytest.raises(store.TrackError):
        svc.track_update(camera="cam", detections=[_det()], at="whenever")
    # tolerant coercions: bad confidence -> 0.5, non-dict attributes -> {}
    ok = tools.update(services, tools.UpdateParams(camera="cam", detections=[
        _det(confidence="high", attributes=["x"])]))
    track = tools.track(services, tools.TrackIdParams(track_id=ok["created"][0]))
    assert track["confidence"] == 0.5 and track["attributes"] == {}


def test_list_and_summary_filters(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path, max_age=1)
    tools.update(services, tools.UpdateParams(camera="gate", at="1798839000", detections=[
        _det(label="person"), _det(label="car", bbox=(0.6, 0.6, 0.2, 0.2))]))
    tools.update(services, tools.UpdateParams(camera="yard", at="1798839000", detections=[
        _det(label="person")]))
    tools.update(services, tools.UpdateParams(camera="gate", at="1798839010", detections=[
        _det(label="person", bbox=(0.11, 0.1, 0.2, 0.4))]))
    # gate car: missed at t+10 (1), again at t+20 (2 > max_age 1) -> lost
    tools.update(services, tools.UpdateParams(camera="gate", at="1798839020", detections=[
        _det(label="person", bbox=(0.12, 0.1, 0.2, 0.4))]))

    assert tools.tracks(services, tools.ListParams())["count"] == 3
    assert tools.tracks(services, tools.ListParams(state="all"))["count"] == 3
    assert tools.tracks(services, tools.ListParams(camera="gate"))["count"] == 2
    assert tools.tracks(services, tools.ListParams(label="person"))["count"] == 2
    assert tools.tracks(services, tools.ListParams(state="lost"))["count"] == 1
    assert tools.tracks(services, tools.ListParams(camera="gate", label="car", state="lost"))["count"] == 1
    assert tools.tracks(services, tools.ListParams(limit=1))["count"] == 1
    _err(tools.tracks(services, tools.ListParams(state="gone")), "bad_query")

    summary = tools.summary(services, tools.SummaryParams())
    assert summary["active"] == 2 and summary["lost"] == 1
    assert summary["labels"] == {"person": 2, "car": 1}
    assert summary["states"] == {"active": 2, "lost": 1}
    assert summary["avg_dwell_seconds"] > 0
    gate = tools.summary(services, tools.SummaryParams(camera="gate"))
    assert gate["active"] == 1 and gate["lost"] == 1 and gate["labels"] == {"person": 1, "car": 1}
    empty = tools.summary(services, tools.SummaryParams(camera="nowhere"))
    assert empty["active"] == 0 and empty["lost"] == 0 and empty["labels"] == {}
    assert empty["avg_dwell_seconds"] == 0


def test_reset_filters_and_errors(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path, max_age=1)
    tools.update(services, tools.UpdateParams(camera="gate", detections=[
        _det(label="person"), _det(label="car", bbox=(0.6, 0.6, 0.2, 0.2))]))
    tools.update(services, tools.UpdateParams(camera="yard", detections=[_det()]))
    tools.update(services, tools.UpdateParams(camera="gate", detections=[]))
    tools.update(services, tools.UpdateParams(camera="gate", detections=[]))
    tools.update(services, tools.UpdateParams(camera="gate", detections=[]))
    # gate car lost; gate person still active (missed 3 > 1 -> also lost, actually)
    before = tools.summary(services, tools.SummaryParams())
    lost_ids = [t["id"] for t in tools.tracks(services, tools.ListParams(state="lost"))["tracks"]]

    _err(tools.reset(services, tools.ResetParams(state="gone")), "bad_query")
    yard_only = tools.reset(services, tools.ResetParams(camera="yard"))
    assert yard_only["removed"] == 1
    assert tools.tracks(services, tools.ListParams(camera="yard"))["count"] == 0
    assert tools.tracks(services, tools.ListParams(camera="gate"))["count"] == 2
    lost_only = tools.reset(services, tools.ResetParams(state="lost"))
    assert lost_only["removed"] == len(lost_ids) == 2
    assert tools.tracks(services, tools.ListParams())["count"] == 0
    assert tools.reset(services, tools.ResetParams())["removed"] == 0
    assert before["lost"] == 2


def test_track_get_unknown_and_dwell(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)
    _err(tools.track(services, tools.TrackIdParams(track_id=4242)), "not_found")
    tid = tools.update(services, tools.UpdateParams(
        camera="cam", at="2027-01-01T00:00:00Z", detections=[_det()]))["created"][0]
    track = tools.track(services, tools.TrackIdParams(track_id=tid))
    assert track["first_seen_iso"] == "2027-01-01T00:00:00Z" and track["dwell_seconds"] == 0
    tools.update(services, tools.UpdateParams(
        camera="cam", at="2027-01-01T00:01:30Z", detections=[_det(bbox=(0.11, 0.1, 0.2, 0.4))]))
    assert tools.track(services, tools.TrackIdParams(track_id=tid))["dwell_seconds"] == 90
