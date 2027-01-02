"""Webcams: fixture parsers, device validation, fake-runner capture (offline, no real camera)."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost

from webcams_test_support import ROOT, load_package, submodule

AVFOUNDATION = """\
[AVFoundation indev @ 0x7f9c1a00] AVFoundation video devices:
[AVFoundation indev @ 0x7f9c1a00] [0] FaceTime HD Camera
[AVFoundation indev @ 0x7f9c1a00] [1] USB Video Device
[AVFoundation indev @ 0x7f9c1a00] AVFoundation audio devices:
[AVFoundation indev @ 0x7f9c1a00] [0] Built-in Microphone
[AVFoundation indev @ 0x7f9c1a00] [1] USB Audio
"""

DSHOW = """\
[dshow @ 0x1234abcd] DirectShow video devices (some may be damaged)
[dshow @ 0x1234abcd]  "Integrated Webcam"
[dshow @ 0x1234abcd]  "USB Camera (HD)"
[dshow @ 0x1234abcd] DirectShow audio devices
[dshow @ 0x1234abcd]  "Microphone (Realtek Audio)"
"""

DEVICES = """\
Devices:
 D. = Demuxing supported
 .E = Muxing supported
 --
  D  lavfi           Libavfilter virtual input device
  DE oss             OSS (Open Sound System) playback
  D  video4linux2,v4l2 Video4Linux2 output device
  D  avfoundation    AVFoundation input device
  D  dshow           DirectShow input device
  E  xv              XV (XVideo) output device
"""

VERSION = "ffmpeg version 8.1.4 Copyright (c) 2000-2026 the FFmpeg developers\n"

V4L2_LIST = """\
Logitech Webcam C920 (usb-0000:00:14.0-2):
\t/dev/video0
\t/dev/video1
\t/dev/media0

HD Webcam (usb-0000:00:14.0-3):
\t/dev/video2
\t/dev/media1
"""

V4L2_LIST_OLD = """\
/dev/video0: HD Webcam (usb-0000:00:14.0-3): ok
/dev/video1: HD Webcam (usb-0000:00:14.0-3): ok
"""

V4L2_ALL = """\
Driver Info:
\tDriver name      : uvcvideo
\tCard type        : Logitech Webcam C920
\tBus info         : usb-0000:00:14.0-2
\tDriver version   : 6.5.0
\tCapabilities     : 0x84200001

Video input : 0 (Camera 1: ok)
Format Video Capture:
\tWidth/Height      : 1920/1080
\tPixel Format      : 'MJPG' (Motion-JPEG)
\tField             : None
\tSize Image        : 4147200
"""

PROBE = """\
Input #0, video4linux2,v4l2, from '/dev/video0':
  Duration: N/A, start: 0.000000, bitrate: N/A
  Stream #0:0: Video: mjpeg (MJPG / 0x47504A4D), yuyv422p(pc), 1920x1080, 30 fps, 30 tbr, 30 tbn
[video4linux2,v4l2 @ 0x55] Failed to open video device
"""


class FakeRunner:
    """Answers the real ffmpeg/v4l2-ctl output shapes; writes fake capture files.

    Strict: an unknown argv raises AssertionError so an unimplemented call fails loudly.
    """

    def __init__(self, *, avfoundation=False, write_png=True):
        self.calls: list[list[str]] = []
        self.avfoundation = avfoundation
        self.write_png = write_png

    def __call__(self, argv, timeout=15):
        argv = list(argv)
        self.calls.append(argv)
        out = lambda rc=0, stdout="", stderr="": subprocess.CompletedProcess(argv, rc, stdout, stderr)
        if argv[1:] == ["-hide_banner", "-version"] or "-version" in argv:
            return out(stdout=VERSION)
        if "-devices" in argv:
            return out(stdout=DEVICES)
        if "-list_devices" in argv:
            if "avfoundation" in argv:
                return out(stderr=AVFOUNDATION)
            if "dshow" in argv:
                return out(stderr=DSHOW)
            raise AssertionError(f"unexpected -list_devices argv: {argv}")
        if argv[0].endswith("v4l2-ctl") and "--list-devices" in argv:
            return out(stdout=V4L2_LIST)
        if argv[0].endswith("v4l2-ctl") and "--all" in argv:
            return out(stdout=V4L2_ALL)
        if argv[-1].endswith(".png"):
            if self.write_png:
                Path(argv[-1]).write_bytes(b"\x89PNG\r\n\x1a\nFAKEFRAME")
            return out()
        if argv[-1].endswith(".mp4"):
            Path(argv[-1]).write_bytes(b"\x00\x00\x00\x18ftypFAKECLIP")
            return out()
        if "-i" in argv:  # probe-only: ffmpeg prints to stderr and exits 1
            return out(rc=1, stderr=PROBE)
        raise AssertionError(f"unexpected argv: {argv}")


def _fake_env(monkeypatch, tmp_path, runner=None):
    core = submodule("core")
    runner = runner or FakeRunner()
    monkeypatch.setattr(core, "run", runner)
    monkeypatch.setattr(core, "_which",
                        lambda name: f"/usr/bin/{name}" if name in ("ffmpeg", "v4l2-ctl") else None)
    monkeypatch.setattr(core, "_video_nodes", lambda: ["/dev/video0", "/dev/video1", "/dev/video2"])
    services = FakeServices(profile_home=tmp_path).to_services()
    return core, runner, services


def _services(tmp_path):
    return FakeServices(profile_home=tmp_path).to_services()


# ---------------------------------------------------------------- parsers


def test_manifest_and_tool_declarations():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == ["webcam_clip", "webcam_info", "webcam_list", "webcam_snapshot", "webcam_status"]
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: webcams" in text and "manifest_version: 2" in text


def test_parse_ffmpeg_version_and_devices():
    core = submodule("core")
    assert core.parse_ffmpeg_version(VERSION) == "8.1.4"
    assert core.parse_ffmpeg_version("garbage\n") == "unknown"
    devices = core.parse_ffmpeg_devices(DEVICES)
    by_name = {d["name"]: d for d in devices}
    assert by_name["video4linux2"]["demuxing"] is True
    assert by_name["video4linux2"]["aliases"] == ["video4linux2", "v4l2"]
    assert by_name["avfoundation"]["demuxing"] is True
    assert by_name["dshow"]["demuxing"] is True
    assert by_name["xv"]["muxing"] is True and by_name["xv"]["demuxing"] is False


def test_parse_avfoundation_list():
    core = submodule("core")
    entries = core.parse_avfoundation_list(AVFOUNDATION)
    video = [e for e in entries if e["kind"] == "video"]
    audio = [e for e in entries if e["kind"] == "audio"]
    assert [(e["index"], e["name"]) for e in video] == [(0, "FaceTime HD Camera"), (1, "USB Video Device")]
    assert video[0]["device"] == "0"
    assert audio[0]["name"] == "Built-in Microphone"


def test_parse_dshow_list():
    core = submodule("core")
    entries = core.parse_dshow_list(DSHOW)
    video = [e for e in entries if e["kind"] == "video"]
    assert [e["name"] for e in video] == ["Integrated Webcam", "USB Camera (HD)"]
    assert video[0]["device"] == "video=Integrated Webcam"
    assert [e["name"] for e in entries if e["kind"] == "audio"] == ["Microphone (Realtek Audio)"]


def test_parse_v4l2_list_devices_both_formats():
    core = submodule("core")
    entries = core.parse_v4l2_list_devices(V4L2_LIST)
    assert [e["device"] for e in entries] == ["/dev/video0", "/dev/video1", "/dev/video2"]
    assert entries[0]["name"] == "Logitech Webcam C920"
    assert entries[2]["name"] == "HD Webcam"
    old = core.parse_v4l2_list_devices(V4L2_LIST_OLD)
    assert [e["device"] for e in old] == ["/dev/video0", "/dev/video1"]
    assert old[0]["name"].startswith("HD Webcam")


def test_parse_v4l2_all_and_probe():
    core = submodule("core")
    info = core.parse_v4l2_all(V4L2_ALL)
    assert info["driver"] == "uvcvideo"
    assert info["card_type"] == "Logitech Webcam C920"
    assert (info["width"], info["height"]) == (1920, 1080)
    assert info["pixel_format"] == "MJPG"
    probe = core.parse_ffmpeg_probe(PROBE)
    assert probe["input_format"] == "video4linux2,v4l2"
    assert probe["source"] == "/dev/video0"
    stream = probe["streams"][0]
    assert stream["codec_type"] == "Video" and stream["codec_name"] == "mjpeg"
    assert (stream["width"], stream["height"], stream["fps"]) == (1920, 1080, 30.0)


# ---------------------------------------------------------------- validation


@pytest.mark.parametrize("bad", ["", "-i", "--list-devices", "-extra", "/dev/video0;rm -rf /",
                                 "a && b", "rtsp://127.0.0.1/stream", "../../etc/passwd",
                                 "/dev/video0|cat", "video=", "x=y", "dev/video0", "a:b",
                                 "cam`id`", "$(id)", "/dev/video", "/dev/videoABC"])
def test_validate_device_rejections(bad):
    core = submodule("core")
    with pytest.raises(core.WebcamError):
        core.validate_device(bad)


@pytest.mark.parametrize("good", ["/dev/video0", "/dev/video12", "/dev/uvideo0", "0", "1",
                                  "FaceTime HD Camera", "USB Camera (HD)", "video=Integrated Webcam"])
def test_validate_device_accepts(good):
    core = submodule("core")
    assert core.validate_device(good) == good


def test_validate_size_and_seconds():
    core = submodule("core")
    assert core.validate_size("1280x720") == "1280x720"
    assert core.validate_size(None) is None
    for bad_size in ("720p", "0x0", "99999x10", "-1x10", "1280X720", "a|b"):
        with pytest.raises(core.WebcamError):
            core.validate_size(bad_size)
    assert core.validate_seconds(60) == 60
    for bad_secs in (0, 61, -5, "soon", None):
        with pytest.raises(core.WebcamError):
            core.validate_seconds(bad_secs)
    with pytest.raises(Exception):
        submodule("tools").WebcamClipParams(device="/dev/video0", seconds=61)


# ---------------------------------------------------------------- argv construction


def test_input_args_per_platform():
    core = submodule("core")
    assert core.input_args("/dev/video0", platform_str="linux") == \
        ["-f", "video4linux2", "-i", "/dev/video0"]
    assert core.input_args("/dev/video0", "1280x720", platform_str="netbsd11") == \
        ["-f", "video4linux2", "-video_size", "1280x720", "-i", "/dev/video0"]
    assert core.input_args("1", platform_str="darwin") == ["-f", "avfoundation", "-i", "1"]
    assert core.input_args("Integrated Webcam", platform_str="win32") == \
        ["-f", "dshow", "-i", "video=Integrated Webcam"]
    assert core.input_args("video=Integrated Webcam", platform_str="win32") == \
        ["-f", "dshow", "-i", "video=Integrated Webcam"]


def test_snapshot_and_clip_command_shapes():
    core = submodule("core")
    snap = core.build_snapshot_command("ffmpeg", "/dev/video0", "/tmp/x/video0-a.png", "640x480",
                                       platform_str="linux")
    assert snap[:4] == ["ffmpeg", "-y", "-loglevel", "error"]
    assert snap[-5:] == ["-frames:v", "1", "-update", "1", "/tmp/x/video0-a.png"]
    assert "-video_size" in snap
    clip = core.build_clip_command("ffmpeg", "/dev/video0", "/tmp/x/c.mp4", 12, platform_str="linux")
    assert "-t" in clip and clip[clip.index("-t") + 1] == "12"
    assert "libx264" in clip and clip[-1] == "/tmp/x/c.mp4"
    with pytest.raises(core.WebcamError):
        core.build_clip_command("ffmpeg", "/dev/video0", "/tmp/x/c.mp4", 61)


# ---------------------------------------------------------------- service / tools (fake runner)


def test_list_devices_linux_with_v4l2(monkeypatch, tmp_path):
    core, runner, services = _fake_env(monkeypatch, tmp_path)
    result = submodule("tools").list_devices(services)
    assert result["ffmpeg_present"] is True
    assert result["backend_available"] is True
    names = {d["device"]: d["name"] for d in result["devices"]}
    assert names["/dev/video0"] == "Logitech Webcam C920"
    assert names["/dev/video2"] == "HD Webcam"
    assert result["count"] == 3
    assert any("--list-devices" in call for call in runner.calls)
    assert any("-devices" in call for call in runner.calls)


def test_list_devices_macos_and_windows_parsing(tmp_path):
    core = submodule("core")
    runner = FakeRunner()
    svc = core.WebcamService(_services(tmp_path), runner=runner, platform_str="darwin")
    monkey_which = lambda name: "/usr/bin/ffmpeg"  # noqa: E731
    orig = core._which
    core._which = monkey_which
    try:
        result = svc.list_devices()
    finally:
        core._which = orig
    video = [d for d in result["devices"] if d["kind"] == "video"]
    assert [d["name"] for d in video] == ["FaceTime HD Camera", "USB Video Device"]
    assert any("avfoundation" in call and "-list_devices" in call for call in runner.calls)

    svc_win = core.WebcamService(_services(tmp_path), runner=FakeRunner(), platform_str="win32")
    core._which = monkey_which
    try:
        result_win = svc_win.list_devices()
    finally:
        core._which = orig
    wvideo = [d for d in result_win["devices"] if d["kind"] == "video"]
    assert [d["name"] for d in wvideo] == ["Integrated Webcam", "USB Camera (HD)"]
    assert wvideo[0]["device"] == "video=Integrated Webcam"


def test_missing_ffmpeg_degrades_list_and_status_but_rejects_capture(monkeypatch, tmp_path):
    core = submodule("core")
    monkeypatch.setattr(core, "_which", lambda name: None)
    monkeypatch.setattr(core, "_video_nodes", lambda: ["/dev/video0"])
    monkeypatch.setattr(core, "run", FakeRunner())
    tools = submodule("tools")
    services = _services(tmp_path)
    listed = tools.list_devices(services)
    assert listed["ffmpeg_present"] is False and listed["count"] == 1
    assert listed["devices"][0]["device"] == "/dev/video0"
    status = tools.status(services)
    assert status["ffmpeg_present"] is False and status["ffmpeg_version"] is None
    for result in (tools.info(services, tools.WebcamInfoParams(device="/dev/video0")),
                   tools.snapshot(services, tools.WebcamSnapshotParams(device="/dev/video0")),
                   tools.clip(services, tools.WebcamClipParams(device="/dev/video0", seconds=5))):
        assert isinstance(result, ToolError) and result.details["reason"] == "ffmpeg_missing"


def test_info_v4l2_then_probe_fallback(monkeypatch, tmp_path):
    core, runner, services = _fake_env(monkeypatch, tmp_path)
    tools = submodule("tools")
    info = tools.info(services, tools.WebcamInfoParams(device="/dev/video0"))
    assert info["driver"] == "uvcvideo" and info["width"] == 1920
    assert info["source_tool"] == "v4l2-ctl --all"
    # Without v4l2-ctl the ffmpeg probe summary is used.
    monkeypatch.setattr(core, "_which", lambda name: "/usr/bin/ffmpeg" if name == "ffmpeg" else None)
    probed = tools.info(services, tools.WebcamInfoParams(device="/dev/video0"))
    assert probed["source_tool"] == "ffmpeg -i probe"
    assert probed["streams"][0]["codec_name"] == "mjpeg"


def test_snapshot_with_fake_runner_records_capture(monkeypatch, tmp_path):
    core, runner, services = _fake_env(monkeypatch, tmp_path)
    tools = submodule("tools")
    result = tools.snapshot(services, tools.WebcamSnapshotParams(device="/dev/video0", size="1280x720"))
    assert result["kind"] == "snapshot" and result["device"] == "/dev/video0"
    path = Path(result["path"])
    assert path.suffix == ".png" and path.is_file()
    assert path.read_bytes().startswith(b"\x89PNG")
    assert str(path.parent).endswith("captures")
    argv = runner.calls[-1]
    assert argv[0] == "ffmpeg" and "-frames:v" in argv and "-video_size" in argv
    assert "shell" not in argv
    status = tools.status(services)
    assert status["last_captures"][0]["path"] == str(path)
    assert status["ffmpeg_version"] == "8.1.4" and status["devices_found"] == 3


def test_snapshot_failure_cleans_up_and_clip_records(monkeypatch, tmp_path):
    core, runner, services = _fake_env(monkeypatch, tmp_path, FakeRunner(write_png=False))
    tools = submodule("tools")
    failed = tools.snapshot(services, tools.WebcamSnapshotParams(device="/dev/video0"))
    assert isinstance(failed, ToolError) and failed.details["reason"] == "capture_failed"
    assert not list((tmp_path).rglob("*.png"))
    clip = tools.clip(services, tools.WebcamClipParams(device="/dev/video0", seconds=3))
    assert clip["kind"] == "clip" and clip["seconds"] == 3
    assert Path(clip["path"]).suffix == ".mp4" and Path(clip["path"]).is_file()
    assert "-t" in runner.calls[-1]


def test_bad_device_via_tool_returns_toolerror_not_raises(monkeypatch, tmp_path):
    core, runner, services = _fake_env(monkeypatch, tmp_path)
    tools = submodule("tools")
    for bad in ("-i", "/dev/video0;evil", "rtsp://x/y"):
        result = tools.snapshot(services, tools.WebcamSnapshotParams(device=bad))
        assert isinstance(result, ToolError) and result.details["reason"] == "bad_device", bad


def test_captures_json_is_valid_and_capped(monkeypatch, tmp_path):
    core, runner, services = _fake_env(monkeypatch, tmp_path)
    tools = submodule("tools")
    for _ in range(3):
        tools.snapshot(services, tools.WebcamSnapshotParams(device="/dev/video0"))
    tools.clip(services, tools.WebcamClipParams(device="/dev/video1", seconds=2))
    data_dir = Path(services.data_dir)
    rows = json.loads((data_dir / "captures.json").read_text(encoding="utf-8"))
    assert len(rows) == 4 and rows[-1]["kind"] == "clip"
    assert len({r["path"] for r in rows}) == 4  # timestamp collisions get unique suffixes


# ---------------------------------------------------------------- CLI via TestHost


def test_cli_list_status_and_snapshot(monkeypatch, tmp_path):
    core, runner, services = _fake_env(monkeypatch, tmp_path)
    module = load_package()
    fake = FakeServices(profile_home=tmp_path)
    host = TestHost(module.plugin, services=fake, plugin_id="webcams")
    with host:
        listed = host.run_command("webcam list", {"json": True})
        assert listed.status == 0
        payload = json.loads(listed.text)
        assert payload["count"] == 3
        status = host.run_command("webcam status", {"json": True})
        assert status.status == 0
        assert json.loads(status.text)["ffmpeg_version"] == "8.1.4"
        snap = host.run_command("webcam snapshot", {"device": "/dev/video0", "json": True})
        assert snap.status == 0
        assert json.loads(snap.text)["kind"] == "snapshot"
        bad = host.run_command("webcam snapshot", {"device": "-i"})
        assert bad.status == 1
        root = host.run_command("webcam", {})
        assert "eva webcam clip" in root.text


@pytest.mark.parametrize("good", [
    "url:http://192.168.1.50:8080/stream",
    "url:https://camera.example.com/feed",
    "url:http://10.0.2.2:8080/stream?width=1280",
])
def test_validate_device_accepts_network_url(good):
    core = submodule("core")
    assert core.validate_device(good) == good


@pytest.mark.parametrize("bad", [
    "url:http://user:pass@192.168.1.50/stream",
    "url:ftp://192.168.1.50/stream",
    "url:http://192.168.1.50:99999/stream",
    "url:http://192.168.1.50/stream;rm",
    "url:",
    "http://192.168.1.50/stream",
])
def test_validate_device_rejects_bad_network_url(bad):
    core = submodule("core")
    with pytest.raises(core.WebcamError):
        core.validate_device(bad)


def test_input_args_network_url():
    core = submodule("core")
    assert core.input_args("url:http://192.168.1.50:8080/stream", platform_str="linux") == \
        ["-i", "http://192.168.1.50:8080/stream"]
    # size is ignored for network streams (native resolution)
    assert core.input_args("url:http://192.168.1.50:8080/stream", "1280x720",
                           platform_str="netbsd11") == ["-i", "http://192.168.1.50:8080/stream"]


def test_snapshot_from_network_url(monkeypatch, tmp_path):
    core, runner, services = _fake_env(monkeypatch, tmp_path)
    result = submodule("tools").snapshot(
        services, submodule("tools").WebcamSnapshotParams(
            device="url:http://192.168.1.50:8080/stream"))
    assert result["kind"] == "snapshot"
    assert result["device"] == "url:http://192.168.1.50:8080/stream"
    joined = [" ".join(call) for call in runner.calls]
    assert any("http://192.168.1.50:8080/stream" in call for call in joined)
    assert not any("-video_size" in call for call in joined)


def test_list_includes_configured_network_sources(monkeypatch, tmp_path):
    from hermes_sdk.testing import FakeServices
    core = submodule("core")
    runner = FakeRunner()
    monkeypatch.setattr(core, "run", runner)
    monkeypatch.setattr(core, "_which",
                        lambda name: f"/usr/bin/{name}" if name in ("ffmpeg", "v4l2-ctl") else None)
    monkeypatch.setattr(core, "_video_nodes", lambda: ["/dev/video0"])
    services = FakeServices(
        profile_home=tmp_path,
        settings={"sources": ["url:http://192.168.1.50:8080/stream", "bogus device!!"]},
    ).to_services()
    result = submodule("tools").list_devices(services)
    devices = {d["device"]: d for d in result["devices"]}
    entry = devices.get("url:http://192.168.1.50:8080/stream")
    assert entry is not None and entry["backend"] == "network" and entry["name"] == "network stream"
    assert any("invalid sources setting" in note for note in result["notes"])
