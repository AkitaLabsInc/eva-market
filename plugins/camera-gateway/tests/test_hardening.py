"""Camera Gateway hardening: kind validation, frame queries, retention (offline)."""
from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices

from camera_gateway_test_support import submodule


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _err(result, reason=None):
    assert isinstance(result, ToolError), result
    if reason is not None:
        assert result.details.get("reason") == reason, result
    return result


def _store(tmp_path, clock=None, **settings):
    store = submodule("store")
    services = _services(tmp_path, **settings)
    if clock is not None:
        return store.CameraStore(services, clock=lambda: clock[0]), services
    return store.CameraStore(services), services


def test_add_validation_for_every_kind(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)
    # sim needs no uri; explicit id is lower-cased before the slug check
    cam = tools.add(services, tools.AddCameraParams(name="Sim One", kind="sim", id="MyCam.1"))
    assert cam["id"] == "mycam.1" and cam["kind"] == "sim" and cam["uri"] == ""
    # file: uri required and must point at an existing file
    _err(tools.add(services, tools.AddCameraParams(name="F1", kind="file")), "bad_camera")
    _err(tools.add(services, tools.AddCameraParams(
        name="F2", kind="file", uri=str(tmp_path / "nope.ppm"))), "bad_camera")
    src = tmp_path / "src.ppm"
    src.write_bytes(b"P6\n4 4\n255\n" + bytes(range(48)))
    fcam = tools.add(services, tools.AddCameraParams(name="File Cam", kind="file", uri=str(src)))
    assert fcam["kind"] == "file" and fcam["uri"] == str(src)
    # rtsp: only rtsp:// / rtsps:// accepted
    _err(tools.add(services, tools.AddCameraParams(
        name="R1", kind="rtsp", uri="http://example.invalid/s")), "bad_camera")
    _err(tools.add(services, tools.AddCameraParams(name="R2", kind="rtsp", uri="")), "bad_camera")
    assert tools.add(services, tools.AddCameraParams(
        name="Rtsp Cam", kind="rtsp", uri="rtsp://127.0.0.1:8554/stream"))["kind"] == "rtsp"
    store = submodule("store")
    svc = store.CameraStore(services)
    assert svc.camera_add(name="Secure RTSP", kind="rtsp", uri="rtsps://127.0.0.1:8554/s")["kind"] == "rtsp"
    # device: uri required, existence not checked at registration time
    _err(tools.add(services, tools.AddCameraParams(name="D1", kind="device", uri="")), "bad_camera")
    dev = tools.add(services, tools.AddCameraParams(name="Dev Cam", kind="device", uri="/dev/video99"))
    assert dev["kind"] == "device" and dev["uri"] == "/dev/video99"
    # invalid kind is a schema rejection at the tool layer, a CameraError at the store layer
    with pytest.raises(Exception):
        tools.AddCameraParams(name="X", kind="webcam")  # type: ignore[arg-type]
    with pytest.raises(store.CameraError):
        svc.camera_add(name="X2", kind="webcam")
    # bad names / ids
    _err(tools.add(services, tools.AddCameraParams(name="   ", kind="sim")), "bad_camera")
    _err(tools.add(services, tools.AddCameraParams(name="!!!", kind="sim")), "bad_name")
    _err(tools.add(services, tools.AddCameraParams(name="Ok", kind="sim", id="bad id!")), "bad_camera")


def test_list_order_meta_zone_and_duplicate(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)
    tools.add(services, tools.AddCameraParams(name="Beta Cam", kind="sim", zone="z2",
                                              meta={"floor": 2}))
    tools.add(services, tools.AddCameraParams(name="Alpha Cam", kind="sim"))
    listed = tools.cameras(services)
    assert listed["count"] == 2
    assert [c["id"] for c in listed["cameras"]] == ["alpha-cam", "beta-cam"]
    beta = listed["cameras"][1]
    assert beta["zone"] == "z2" and beta["meta"] == {"floor": 2}
    assert beta["enabled"] is True and beta["last_frame_at"] is None and beta["last_frame_iso"] is None
    _err(tools.add(services, tools.AddCameraParams(name="Alpha Cam", kind="sim")), "camera_exists")
    _err(tools.add(services, tools.AddCameraParams(name="Other", kind="sim", id="alpha-cam")), "camera_exists")


def test_snapshot_missing_sources_degrades_and_records_error(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path, ffmpeg_path="/nonexistent/ffmpeg-nope-xyz")
    tools.add(services, tools.AddCameraParams(name="Rtsp Cam", kind="rtsp",
                                               uri="rtsp://127.0.0.1:8554/stream"))
    tools.add(services, tools.AddCameraParams(name="Dev Cam", kind="device", uri="/dev/video99"))
    _err(tools.snapshot(services, tools.CameraIdParams(camera_id="rtsp-cam")), "capture_failed")
    _err(tools.snapshot(services, tools.CameraIdParams(camera_id="dev-cam")), "capture_failed")
    rows = {c["id"]: c for c in tools.cameras(services)["cameras"]}
    assert "ffmpeg" in rows["rtsp-cam"]["last_error"]
    assert tools.frames(services, tools.FramesParams(camera_id="rtsp-cam"))["count"] == 0

    src = tmp_path / "gone.ppm"
    src.write_bytes(b"P6\n2 2\n255\n" + bytes(12))
    tools.add(services, tools.AddCameraParams(name="File Cam", kind="file", uri=str(src)))
    assert tools.snapshot(services, tools.CameraIdParams(camera_id="file-cam"))["width"] == 2
    src.unlink()
    _err(tools.snapshot(services, tools.CameraIdParams(camera_id="file-cam")), "capture_failed")
    row = [c for c in tools.cameras(services)["cameras"] if c["id"] == "file-cam"][0]
    assert "missing" in row["last_error"]
    # restoring the source clears last_error on the next good capture
    src.write_bytes(b"P6\n2 2\n255\n" + bytes(12))
    tools.snapshot(services, tools.CameraIdParams(camera_id="file-cam"))
    row = [c for c in tools.cameras(services)["cameras"] if c["id"] == "file-cam"][0]
    assert row["last_error"] == ""


def test_unknown_camera_operations(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)
    _err(tools.snapshot(services, tools.CameraIdParams(camera_id="nope")), "not_found")
    _err(tools.remove(services, tools.CameraIdParams(camera_id="nope")), "not_found")
    # filtering frames by an unknown camera is an empty result, not an error
    assert tools.frames(services, tools.FramesParams(camera_id="nope")) == {"count": 0, "frames": []}
    assert tools.cameras(services)["count"] == 0
    health = tools.health(services)
    assert health["healthy"] is True and health["stale"] == [] and health["cameras"] == []


def test_frames_filters_since_limit_and_ordering(tmp_path):
    store = submodule("store")
    tools = submodule("tools")
    clock = [1_800_000_000]
    svc, services = _store(tmp_path, clock, stale_seconds=10_000)
    svc.camera_add(name="Gate", kind="sim")
    svc.camera_add(name="Yard", kind="sim")
    svc.snapshot("gate")                       # t0
    clock[0] += 10
    svc.snapshot("gate")                       # t0+10
    svc.snapshot("yard")                       # t0+10
    clock[0] += 10
    svc.snapshot("gate")                       # t0+20

    all_frames = tools.frames(services, tools.FramesParams(limit=50))
    assert all_frames["count"] == 4
    assert [f["camera_id"] for f in all_frames["frames"]] == ["gate", "yard", "gate", "gate"]
    assert [f["at"] for f in all_frames["frames"]] == [1_800_000_020, 1_800_000_010,
                                                       1_800_000_010, 1_800_000_000]
    gate_only = tools.frames(services, tools.FramesParams(camera_id="gate"))
    assert gate_only["count"] == 3 and all(f["camera_id"] == "gate" for f in gate_only["frames"])
    since_epoch = tools.frames(services, tools.FramesParams(since=str(1_800_000_010)))
    assert since_epoch["count"] == 3  # >= boundary inclusive
    since_iso = tools.frames(services, tools.FramesParams(since=store.iso(1_800_000_020)))
    assert since_iso["count"] == 1 and since_iso["frames"][0]["at"] == 1_800_000_020
    limited = tools.frames(services, tools.FramesParams(limit=2))
    assert limited["count"] == 2 and limited["frames"][0]["at"] == 1_800_000_020
    clamped = tools.frames(services, tools.FramesParams(limit=99_999))
    assert clamped["count"] == 4  # clamped to 500, still just the 4 rows
    _err(tools.frames(services, tools.FramesParams(since="not-a-time")), "bad_query")


def test_sim_ppm_determinism_and_file_dims(tmp_path):
    store = submodule("store")
    assert store.sim_ppm("gate", 1_800_000_000) == store.sim_ppm("gate", 1_800_000_000)
    assert store.sim_ppm("gate", 1_800_000_000) != store.sim_ppm("gate", 1_800_000_001)
    tiny = store.sim_ppm("x", 7, width=4, height=3)
    assert tiny.startswith(b"P6\n4 3\n255\n") and len(tiny) == len(b"P6\n4 3\n255\n") + 4 * 3 * 3

    tools = submodule("tools")
    services = _services(tmp_path)
    src = tmp_path / "blob.dat"
    payload = b"\x00\x01\x02not-a-ppm"
    src.write_bytes(payload)
    tools.add(services, tools.AddCameraParams(name="Blob", kind="file", uri=str(src)))
    frame = tools.snapshot(services, tools.CameraIdParams(camera_id="blob"))
    assert frame["width"] == 0 and frame["height"] == 0
    assert frame["path"].endswith(".dat")
    assert frame["sha"] == hashlib.sha256(payload).hexdigest() and frame["size"] == len(payload)
    assert Path(frame["path"]).read_bytes() == payload


def test_prune_retention_boundary_override_and_clamp(tmp_path):
    clock = [1_800_000_000]
    svc, _ = _store(tmp_path, clock, retention_hours=1, stale_seconds=10_000)
    svc.camera_add(name="Gate", kind="sim")
    old = svc.snapshot("gate")                 # t0
    clock[0] += 3600
    edge = svc.snapshot("gate")                # t0+3600 == future cutoff
    clock[0] += 3600                           # now t0+7200, cutoff t0+3600
    result = svc.prune()
    assert result["frames_removed"] == 1 and result["files_removed"] == 1
    assert not Path(old["path"]).exists() and Path(edge["path"]).exists()
    assert [f["id"] for f in svc.frames(camera_id="gate")] == [edge["id"]]
    assert svc.prune()["frames_removed"] == 0  # idempotent
    # huge override keeps everything; negative clamps to the 0.01h floor
    assert svc.prune(retention_hours=87600)["frames_removed"] == 0
    clamped = svc.prune(retention_hours=-5)
    assert clamped["retention_hours"] == 0.01 and clamped["frames_removed"] == 1


def test_health_staleness_boundary(tmp_path):
    clock = [1_800_000_000]
    svc, _ = _store(tmp_path, clock, stale_seconds=60)
    svc.camera_add(name="Never", kind="sim")
    svc.camera_add(name="Gate", kind="sim")
    health = svc.health()
    assert health["stale"] == ["gate", "never"] or sorted(health["stale"]) == ["gate", "never"]
    assert health["healthy"] is False
    svc.snapshot("gate")
    assert svc.health()["stale"] == ["never"]
    clock[0] += 60
    assert svc.health()["stale"] == ["never"]          # age == threshold is not stale
    clock[0] += 1
    assert sorted(svc.health()["stale"]) == ["gate", "never"]
    items = {c["id"]: c for c in svc.health()["cameras"]}
    assert items["gate"]["age_seconds"] == 61 and items["gate"]["stale"] is True
    assert items["never"]["age_seconds"] is None


def test_remove_multiple_frames_and_missing_file(tmp_path):
    clock = [1_800_000_000]
    svc, _ = _store(tmp_path, clock)
    tools = submodule("tools")
    svc.camera_add(name="Gate", kind="sim")
    svc.snapshot("gate")
    clock[0] += 5
    frame2 = svc.snapshot("gate")
    Path(frame2["path"]).unlink()  # already gone before removal
    removed = svc.camera_remove("gate")
    assert removed["removed"] == "gate" and removed["frames_removed"] == 2
    assert removed["files_removed"] == 1  # only the file still on disk
    assert svc.frames() == [] and svc.camera_list() == []
    with pytest.raises(submodule("store").CameraError):
        svc.camera_remove("gate")
    # tools layer maps the same failure to a returned ToolError
    services = _services(tmp_path / "fresh")
    _err(tools.remove(services, tools.CameraIdParams(camera_id="gate")), "not_found")


def test_frame_get_iso_and_snapshot_fields(tmp_path):
    store = submodule("store")
    assert store.iso(None) is None
    assert store.iso(1_800_000_000) == "2027-01-15T08:00:00Z"
    clock = [1_800_000_000]
    svc, _ = _store(tmp_path, clock)
    svc.camera_add(name="Gate", kind="sim", zone="north")
    frame = svc.snapshot("gate")
    assert frame["at"] == 1_800_000_000 and frame["at_iso"] == "2027-01-15T08:00:00Z"
    assert frame["meta"] == {} and frame["camera_id"] == "gate"
    assert svc.frame_get(frame["id"]) == frame
    with pytest.raises(store.CameraError):
        svc.frame_get(9999)
    got = svc.camera_get("gate")
    assert got["last_frame_at"] == 1_800_000_000 and got["last_error"] == ""


def _seed_frames(svc, camera_id: str, paths: list[Path], at0: int = 1_800_000_000) -> None:
    rows = [(camera_id, at0 + i, str(p), "0" * 64, 1, 1, 1) for i, p in enumerate(paths)]
    with sqlite3.connect(str(svc.path)) as con:
        con.executemany(
            "INSERT INTO frames (camera_id, at, path, sha, width, height, size) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
        con.commit()


def test_remove_camera_with_more_than_500_frames_unlinks_every_file(tmp_path):
    clock = [1_800_000_000]
    svc, _ = _store(tmp_path, clock)
    svc.camera_add(name="Busy", kind="sim")
    svc.camera_add(name="Sibling", kind="sim")
    busy_paths = [svc.frames_dir / f"busy-{i:04d}.ppm" for i in range(650)]
    for path in busy_paths:
        path.write_bytes(b"x")
    sibling_paths = [svc.frames_dir / f"sibling-{i}.ppm" for i in range(3)]
    for path in sibling_paths:
        path.write_bytes(b"y")
    _seed_frames(svc, "busy", busy_paths)
    _seed_frames(svc, "sibling", sibling_paths)

    removed = svc.camera_remove("busy")

    assert removed == {"ok": True, "removed": "busy",
                       "frames_removed": 650, "files_removed": 650}
    assert [p for p in busy_paths if p.exists()] == []
    assert svc.frames(camera_id="busy") == []
    assert [c["id"] for c in svc.camera_list()] == ["sibling"]
    assert all(p.exists() for p in sibling_paths)
    assert len(svc.frames(camera_id="sibling")) == 3


def test_remove_camera_does_not_unlink_paths_outside_frames_dir(tmp_path):
    clock = [1_800_000_000]
    svc, _ = _store(tmp_path, clock)
    svc.camera_add(name="Busy", kind="sim")
    inside = svc.frames_dir / "busy-inside.ppm"
    inside.write_bytes(b"x")
    outside = tmp_path / "keep-me.txt"
    outside.write_bytes(b"keep")
    _seed_frames(svc, "busy", [inside, outside])

    removed = svc.camera_remove("busy")

    assert removed["frames_removed"] == 2 and removed["files_removed"] == 1
    assert not inside.exists()
    assert outside.exists()
    assert svc.frames(camera_id="busy") == []
