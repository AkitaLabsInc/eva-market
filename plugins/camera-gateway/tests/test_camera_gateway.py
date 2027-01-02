"""Camera Gateway: registry, sim/file snapshots, health staleness and pruning (offline)."""
from __future__ import annotations

import hashlib

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices

from camera_gateway_test_support import ROOT, load_package, submodule


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def test_manifest_and_tool_declarations():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == sorted(["camera_add", "camera_list", "camera_remove", "camera_snapshot",
                            "camera_frames", "camera_health", "camera_prune"])
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: camera-gateway" in text and "manifest_version: 2" in text


def test_sim_camera_snapshot_and_frames(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)
    camera = tools.add(services, tools.AddCameraParams(name="North Gate", kind="sim", zone="north-gate"))
    assert camera["id"] == "north-gate" and camera["kind"] == "sim"
    frame = tools.snapshot(services, tools.CameraIdParams(camera_id="north-gate"))
    assert frame["camera_id"] == "north-gate" and frame["width"] == 160 and frame["height"] == 90
    assert frame["size"] > 100 and len(frame["sha"]) == 64
    data = __import__("pathlib").Path(frame["path"]).read_bytes()
    assert data.startswith(b"P6") and hashlib.sha256(data).hexdigest() == frame["sha"]
    frames = tools.frames(services, tools.FramesParams(camera_id="north-gate"))
    assert frames["count"] == 1
    health = tools.health(services)
    assert health["healthy"] is True and health["stale"] == []
    assert isinstance(tools.add(services, tools.AddCameraParams(name="North Gate", kind="sim")), ToolError)
    assert isinstance(tools.add(services, tools.AddCameraParams(name="Bad RTSP", kind="rtsp", uri="http://example.com")), ToolError)


def test_file_camera_snapshot_remove_and_prune(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)
    source = tmp_path / "frame.ppm"
    payload = b"P6\n4 4\n255\n" + bytes(range(48))
    source.write_bytes(payload)
    camera = tools.add(services, tools.AddCameraParams(name="Desk Cam", kind="file", uri=str(source)))
    frame = tools.snapshot(services, tools.CameraIdParams(camera_id=camera["id"]))
    assert frame["width"] == 4 and frame["height"] == 4
    assert frame["sha"] == hashlib.sha256(payload).hexdigest()
    removed = tools.remove(services, tools.CameraIdParams(camera_id=camera["id"]))
    assert removed["removed"] == "desk-cam" and removed["frames_removed"] == 1
    assert not __import__("pathlib").Path(frame["path"]).exists()


def test_health_staleness_and_prune_with_clock(tmp_path):
    store = submodule("store")
    clock = [1_800_000_000]
    services = _services(tmp_path, stale_seconds=60, retention_hours=1)
    svc = store.CameraStore(services, clock=lambda: clock[0])
    svc.camera_add(name="Gate", kind="sim")
    frame = svc.snapshot("gate")
    assert svc.health()["stale"] == []
    clock[0] += 120
    assert svc.health()["stale"] == ["gate"]
    clock[0] += 7200
    pruned = svc.prune()
    assert pruned["frames_removed"] == 1 and pruned["files_removed"] == 1
    assert not __import__("pathlib").Path(frame["path"]).exists()
