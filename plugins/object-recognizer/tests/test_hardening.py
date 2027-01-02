"""Object Recognizer hardening: validation, filters, aggregation, backend degradation (offline)."""
from __future__ import annotations

import json

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices

from object_recognizer_test_support import submodule


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _err(result, reason=None):
    assert isinstance(result, ToolError), result
    if reason is not None:
        assert result.details.get("reason") == reason, result
    return result


def _det(label="person", confidence=0.9, bbox=(0.1, 0.1, 0.2, 0.4), **kw):
    d = {"label": label, "confidence": confidence, "bbox": list(bbox)}
    d.update(kw)
    return d


class _FakeResponse:
    def __init__(self, payload: bytes):
        self._payload = payload

    def read(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _patch_urlopen(monkeypatch, payload: bytes, captured: dict):
    store = submodule("store")

    def fake_urlopen(request, timeout=None):
        captured["timeout"] = timeout
        captured["body"] = json.loads(request.data.decode("utf-8"))
        captured["url"] = request.full_url
        return _FakeResponse(payload)

    monkeypatch.setattr(store.urllib.request, "urlopen", fake_urlopen)


def test_ingestion_defaults_and_roundtrip(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)
    result = tools.detect(services, tools.DetectParams(
        camera="gate", frame_id=42, at="1798839000",
        detections=[{"label": "person"}]))
    assert result["stored"] == 1 and result["skipped"] == 0
    stored = result["detections"][0]
    assert stored["confidence"] == 0.5 and stored["bbox"] == [] and stored["attributes"] == {}
    assert stored["camera"] == "gate" and stored["frame_id"] == 42
    assert stored["at"] == 1798839000 and stored["at_iso"] == "2027-01-01T21:30:00Z"
    assert stored["source"] == "manual"
    # an empty manual list is a valid no-op, unlike None
    assert tools.detect(services, tools.DetectParams(detections=[]))["stored"] == 0
    # labels are truncated to 64 chars
    long_label = "x" * 80
    out = tools.detect(services, tools.DetectParams(detections=[_det(label=long_label)]))
    assert out["detections"][0]["label"] == "x" * 64


def test_ingestion_validation_errors_store_nothing(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)
    bad = [
        [{"label": "person", "confidence": 1.5}],
        [{"label": "person", "confidence": -0.1}],
        [{"label": "person", "confidence": "high"}],
        [{"label": "person", "bbox": [0.1, 0.2]}],
        [{"label": "person", "bbox": [0.1, 0.1, 0.2, 0.3, 0.4]}],
        [{"label": "person", "bbox": ["x", 0.1, 0.2, 0.3]}],
        [{"label": "person", "attributes": ["red"]}],
        [{"confidence": 0.9}],
        [{"label": "   ", "confidence": 0.9}],
    ]
    for detections in bad:
        _err(tools.detect(services, tools.DetectParams(detections=detections)), "bad_detection")
    assert tools.events(services, tools.EventsParams())["count"] == 0
    store = submodule("store")
    svc = store.ObjectStore(services)
    with pytest.raises(store.ObjectError):
        svc.detect(detections="person")
    with pytest.raises(store.ObjectError):
        svc.detect(detections=["not-a-dict"])
    with pytest.raises(store.ObjectError):
        svc.detection_get(999)


def test_batch_with_invalid_item_is_atomic(tmp_path):
    """A rejected batch must not leave earlier items stored behind the error."""
    tools = submodule("tools")
    services = _services(tmp_path)
    _err(tools.detect(services, tools.DetectParams(detections=[
        _det(label="person"),
        {"label": "car", "confidence": 2.0},
    ])), "bad_detection")
    assert tools.events(services, tools.EventsParams())["count"] == 0


def test_confidence_setting_boundary_and_per_call_override(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path, min_confidence=0.5)
    result = tools.detect(services, tools.DetectParams(detections=[
        _det(label="a", confidence=0.49),
        _det(label="b", confidence=0.5),    # boundary: < threshold skips, == keeps
        _det(label="c", confidence=0.51),
    ]))
    assert result["stored"] == 2 and result["skipped"] == 1
    assert [d["label"] for d in result["detections"]] == ["b", "c"]
    strict = tools.detect(services, tools.DetectParams(
        min_confidence=0.9, detections=[_det(label="d", confidence=0.7)]))
    assert strict["stored"] == 0 and strict["skipped"] == 1
    lax = tools.detect(services, tools.DetectParams(
        min_confidence=0.0, detections=[_det(label="e", confidence=0.01)]))
    assert lax["stored"] == 1


def test_allowed_labels_case_insensitive(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path, allowed_labels="Person, CAR")
    result = tools.detect(services, tools.DetectParams(detections=[
        _det(label="person"), _det(label="Car"), _det(label="PERSON"),
        _det(label="bicycle"),
    ]))
    assert result["stored"] == 3 and result["skipped"] == 1
    assert [d["label"] for d in result["detections"]] == ["person", "Car", "PERSON"]
    # empty allow-list accepts every label
    open_services = _services(tmp_path / "open", allowed_labels="")
    out = tools.detect(open_services, tools.DetectParams(detections=[_det(label="bicycle")]))
    assert out["stored"] == 1


def test_events_filters_ordering_and_limit(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path, min_confidence=0.0)
    tools.detect(services, tools.DetectParams(camera="gate", at="1798839000", detections=[
        _det(label="person", confidence=0.9)]))
    tools.detect(services, tools.DetectParams(camera="yard", at="1798839100", detections=[
        _det(label="car", confidence=0.6), _det(label="person", confidence=0.4)]))
    tools.detect(services, tools.DetectParams(camera="gate", at="1798839100", detections=[
        _det(label="car", confidence=0.95)]))

    def labels(params):
        return [d["label"] for d in tools.events(services, params)["detections"]]

    # newest first; same-timestamp rows come back latest-inserted first
    assert labels(tools.EventsParams()) == ["car", "person", "car", "person"]
    assert labels(tools.EventsParams(camera="gate")) == ["car", "person"]
    assert labels(tools.EventsParams(label="person")) == ["person", "person"]
    assert labels(tools.EventsParams(min_confidence=0.9)) == ["car", "person"]
    assert labels(tools.EventsParams(since="1798839100")) == ["car", "person", "car"]
    assert labels(tools.EventsParams(until="1798839000")) == ["person"]
    assert labels(tools.EventsParams(camera="gate", label="car")) == ["car"]
    assert tools.events(services, tools.EventsParams(limit=2))["count"] == 2
    assert tools.events(services, tools.EventsParams(camera="nowhere"))["count"] == 0
    _err(tools.events(services, tools.EventsParams(since="yesterday-ish")), "bad_time")


def test_summary_aggregation_and_status(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path, min_confidence=0.0)
    tools.detect(services, tools.DetectParams(camera="gate", at="1798839000", detections=[
        _det(label="person", confidence=0.9), _det(label="person", confidence=0.7),
        _det(label="car", confidence=0.5)]))
    tools.detect(services, tools.DetectParams(camera="yard", at="1798839600", detections=[
        _det(label="car", confidence=0.8)]))
    tools.detect(services, tools.DetectParams(at="1798839700",
                                              detections=[_det(label="dog", confidence=0.9)]))

    summary = tools.summary(services, tools.SummaryParams())
    assert summary["total"] == 5
    assert summary["labels"]["person"] == {"count": 2, "last_at": "2027-01-01T21:30:00Z",
                                           "avg_confidence": 0.8}
    assert summary["labels"]["car"]["count"] == 2 and summary["labels"]["car"]["avg_confidence"] == 0.65
    assert summary["labels"]["car"]["last_at"] == "2027-01-01T21:40:00Z"
    since = tools.summary(services, tools.SummaryParams(since="1798839600"))
    assert since["total"] == 2 and set(since["labels"]) == {"car", "dog"}

    status = tools.status(services)
    assert status["backend"] == "manual" and status["http_url_set"] is False
    assert status["min_confidence"] == 0.0 and status["detections"] == 5
    assert status["labels"] == ["car", "dog", "person"]
    assert status["cameras"] == ["gate", "yard"]  # empty camera excluded

    empty = _services(tmp_path / "empty")
    empty_summary = tools.summary(empty, tools.SummaryParams())
    assert empty_summary["total"] == 0 and empty_summary["labels"] == {}
    assert empty_summary["last_at"] is None


def test_http_backend_missing_url_and_unreachable(tmp_path):
    tools = submodule("tools")
    no_url = _services(tmp_path / "a", backend="http", http_url="")
    _err(tools.detect(no_url, tools.DetectParams(camera="cam")), "bad_backend")
    dead = _services(tmp_path / "b", backend="http",
                     http_url="http://127.0.0.1:59999/detect", http_timeout=2)
    _err(tools.detect(dead, tools.DetectParams(camera="cam")), "backend_failed")
    assert tools.events(dead, tools.EventsParams())["count"] == 0
    assert tools.status(dead)["http_url_set"] is True
    # per-call backend override in the other direction still works manually
    manual = tools.detect(dead, tools.DetectParams(
        backend="manual", detections=[_det()]))
    assert manual["stored"] == 1 and manual["detections"][0]["source"] == "manual"


def test_http_backend_success_shapes(monkeypatch, tmp_path):
    tools = submodule("tools")
    captured: dict = {}
    services = _services(tmp_path, backend="http", http_url="http://detector.invalid/detect",
                         min_confidence=0.5, allowed_labels="person")
    payload = json.dumps({"detections": [
        {"label": "person", "confidence": 0.9, "bbox": [0.1, 0.1, 0.2, 0.2]},
        {"label": "person", "confidence": 0.2},
        {"label": "car", "confidence": 0.99},
    ]}).encode()
    _patch_urlopen(monkeypatch, payload, captured)
    result = tools.detect(services, tools.DetectParams(
        camera="gate", frame_id=7, frame_path="/frames/f1.ppm"))
    assert captured["url"] == "http://detector.invalid/detect"
    assert captured["body"] == {"camera": "gate", "frame_id": 7, "frame_path": "/frames/f1.ppm"}
    assert result["stored"] == 1 and result["skipped"] == 2
    assert result["detections"][0]["source"] == "http"

    bare = _services(tmp_path / "bare", backend="http", http_url="http://detector.invalid/detect",
                     min_confidence=0.0)
    _patch_urlopen(monkeypatch, json.dumps([{"label": "dog", "confidence": 0.8}]).encode(), {})
    out = tools.detect(bare, tools.DetectParams(camera="yard"))
    assert out["stored"] == 1 and out["detections"][0]["label"] == "dog"


def test_http_backend_bad_payload_shapes(monkeypatch, tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path, backend="http", http_url="http://detector.invalid/detect")
    for payload in (b'{"detections": "nope"}', b"not json", b"42", b'{"other": []}'):
        _patch_urlopen(monkeypatch, payload, {})
        _err(tools.detect(services, tools.DetectParams(camera="cam")), "backend_failed")
    assert tools.events(services, tools.EventsParams())["count"] == 0


def test_store_level_backend_and_time_errors(tmp_path):
    store = submodule("store")
    services = _services(tmp_path)
    svc = store.ObjectStore(services)
    with pytest.raises(store.ObjectError):
        svc.detect(detections=[_det()], backend="smoke-signals")
    with pytest.raises(store.ObjectError):
        svc.detect(detections=[_det()], at="last tuesday")
    with pytest.raises(store.ObjectError):
        svc.events(since="???")
    assert svc.events() == []
