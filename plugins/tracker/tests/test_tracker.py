"""Object Tracker: association, paths, lost lifecycle, summary and reset (offline)."""
from __future__ import annotations

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices

from tracker_test_support import ROOT, load_package, submodule


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def test_manifest_and_tool_declarations():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == sorted(["track_update", "track_list", "track_get", "track_summary", "track_reset"])
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: tracker" in text and "manifest_version: 2" in text


def test_track_lifecycle_paths_dwell_and_lost(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path, max_age=2)
    first = tools.update(services, tools.UpdateParams(camera="gate", at="1798839000", detections=[
        {"label": "person", "bbox": [0.10, 0.10, 0.20, 0.40], "confidence": 0.9},
        {"label": "car", "bbox": [0.60, 0.60, 0.20, 0.20]},
    ]))
    assert len(first["created"]) == 2 and first["matched"] == []
    person_id, car_id = first["created"]
    second = tools.update(services, tools.UpdateParams(camera="gate", at="1798839010", detections=[
        {"label": "person", "bbox": [0.12, 0.11, 0.20, 0.40]},
    ]))
    assert second["created"] == [] and second["matched"][0]["track_id"] == person_id
    assert second["missed"] == [car_id] and second["lost"] == []
    for step in range(2):
        third = tools.update(services, tools.UpdateParams(camera="gate", at=f"17988390{20 + step}", detections=[]))
    assert car_id in third["lost"] or car_id in second["missed"]
    track = tools.track(services, tools.TrackIdParams(track_id=person_id))
    assert track["state"] == "active" and len(track["path"]) == 2
    assert track["dwell_seconds"] == 10 and track["hits"] == 2
    care = tools.track(services, tools.TrackIdParams(track_id=car_id))
    assert care["state"] == "lost" and care["ended_at"]
    summary = tools.summary(services, tools.SummaryParams(camera="gate"))
    assert summary["active"] == 1 and summary["lost"] == 1
    assert summary["labels"]["person"] == 1
    listed = tools.tracks(services, tools.ListParams(state="lost"))
    assert [t["id"] for t in listed["tracks"]] == [car_id]
    cleared = tools.reset(services, tools.ResetParams(camera="gate"))
    assert cleared["removed"] == 2


def test_new_objects_same_frame_and_bad_input(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)
    result = tools.update(services, tools.UpdateParams(camera="gate", detections=[
        {"label": "person", "bbox": [0.1, 0.1, 0.2, 0.4]},
        {"label": "person", "bbox": [0.7, 0.1, 0.2, 0.4]},
    ]))
    assert len(result["created"]) == 2 and len(set(result["created"])) == 2
    assert isinstance(tools.update(services, tools.UpdateParams(camera="gate", detections=[{"label": "person"}])), ToolError)
    assert isinstance(tools.track(services, tools.TrackIdParams(track_id=999)), ToolError)
