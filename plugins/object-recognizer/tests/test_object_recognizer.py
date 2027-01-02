"""Object Recognizer: manual detections, confidence/label filters, queries and summary (offline)."""
from __future__ import annotations

import pytest
from hermes_sdk.testing import FakeServices

from object_recognizer_test_support import ROOT, load_package, submodule


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def test_manifest_and_tool_declarations():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == sorted(["object_detect", "object_events", "object_summary", "object_status"])
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: object-recognizer" in text and "manifest_version: 2" in text


def test_manual_detections_filters_and_summary(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path, min_confidence=0.5, allowed_labels="person,car")
    result = tools.detect(services, tools.DetectParams(camera="north-gate", frame_id=7, detections=[
        {"label": "person", "confidence": 0.9, "bbox": [0.1, 0.1, 0.2, 0.4], "attributes": {"color": "blue"}},
        {"label": "car", "confidence": 0.3, "bbox": [0.5, 0.5, 0.3, 0.3]},
        {"label": "bicycle", "confidence": 0.95, "bbox": [0.2, 0.2, 0.1, 0.1]},
    ]))
    assert result["stored"] == 1 and result["skipped"] == 2
    stored = result["detections"][0]
    assert stored["label"] == "person" and stored["bbox"] == [0.1, 0.1, 0.2, 0.4]
    assert stored["attributes"] == {"color": "blue"} and stored["camera"] == "north-gate"
    events = tools.events(services, tools.EventsParams(label="person", min_confidence=0.8))
    assert events["count"] == 1
    status = tools.status(services)
    assert status["detections"] == 1 and status["labels"] == ["person"]
    summary = tools.summary(services, tools.SummaryParams())
    assert summary["total"] == 1 and summary["labels"]["person"]["count"] == 1


def test_invalid_detections_and_backend_errors(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)
    with pytest.raises(Exception):
        tools.detect(services, tools.DetectParams(detections=[{"label": "person", "bbox": [1, 2]}]))
    with pytest.raises(Exception):
        tools.detect(services, tools.DetectParams(detections=[{"label": "", "confidence": 0.9}]))
    with pytest.raises(Exception):
        tools.detect(services, tools.DetectParams(detections=None))
    http_services = _services(tmp_path / "http", backend="http", http_url="")
    with pytest.raises(Exception):
        tools.detect(http_services, tools.DetectParams(camera="cam"))
