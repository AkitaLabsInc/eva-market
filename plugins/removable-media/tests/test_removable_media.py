"""Removable-media plugin: parsers, denylist/confirm gates, inventory, analyze (offline).

Nothing here runs a real mount/umount/sysctl/ffprobe: every host command goes through
FakeRunner, and inventory/analyze operate on tmp_path fixtures only.
"""
from __future__ import annotations

import hashlib
import json
import os
import plistlib
import subprocess
from pathlib import Path

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost

from removable_media_test_support import ROOT, load_package, submodule

MOUNT_BSD = """/dev/dk0 on / type ffs (log, local)
/dev/dk1 on /srv type ffs (log, local)
tmpfs on /tmp type tmpfs (local)
/dev/sd0d on /mnt/usb type msdos (read-only, local)
"""
MOUNT_PROC = """/dev/sda1 / ext4 rw,relatime 0 0
tmpfs /run tmpfs rw,nosuid 0 0
/dev/sdb1 /media/usb vfat rw,fmask=0022 0 0
"""
LSBLK_JSON = json.dumps({"blockdevices": [
    {"name": "sda", "type": "disk", "size": "20G", "fstype": None, "label": None,
     "mountpoint": None, "mountpoints": [], "ro": False, "rm": False, "tran": "virtio",
     "children": [{"name": "sda1", "type": "part", "size": "19G", "fstype": "ext4",
                   "label": "rootfs", "mountpoint": "/", "mountpoints": ["/"],
                   "ro": False, "rm": False, "tran": None}]},
    {"name": "sdb", "type": "disk", "size": "7.5G", "fstype": None, "label": None,
     "mountpoint": None, "mountpoints": [], "ro": False, "rm": True, "tran": "usb",
     "children": [{"name": "sdb1", "type": "part", "size": "7.4G", "fstype": "vfat",
                   "label": "USBSTICK", "mountpoint": "/media/usb",
                   "mountpoints": ["/media/usb"], "ro": True, "rm": True, "tran": None}]},
]})
DISKUTIL_TEXT = """/dev/disk0 (internal, physical):
   #:  TYPE              NAME                    SIZE       IDENTIFIER
   0:  GUID_partition_scheme                        500.3 GB   disk0
   1:  EFI                 EFI                     209.7 MB   disk0s1
   2:  Apple_APFS          Container disk1         500.0 GB   disk0s2

/dev/disk4 (external, physical):
   #:  TYPE              NAME                    SIZE       IDENTIFIER
   0:  FDisk_partition_scheme                       15.9 GB   disk4
   1:  Windows_FAT_32      NO NAME                 15.9 GB   disk4s1
"""
DISKLABEL = """#               /dev/rsd0:
type: SCSI
disk: SCSI disk
label: USBSTICK
flags:
bytes/sector: 512
sectors/track: 63
tracks/cylinder: 255
sectors/cylinder: 16065
cylinders: 100
total sectors: 1606500
512-sector units:
rpm: 3600
       16 sectors/cylinder

#          partition            offset        size          fstype [fsize bsize cpg]
  a:          2048     1600000       MSDOS
  c:       1602048        4460       unused        0        0
"""
DF_K = """Filesystem 1K-blocks Used Available Capacity Mounted on
/dev/dk0        18293230 8510326 8868244 49% /
/dev/sd0d        15622144 2048000 13574144 13% /mnt/usb
"""


def _cp(argv, rc=0, out="", err=""):
    return subprocess.CompletedProcess(list(argv), rc, out, err)


class FakeRunner:
    """Answers mount/sysctl/disklabel/df/ffprobe/sync/umount; records every argv."""

    def __init__(self, mounts: str = MOUNT_BSD):
        self.calls: list[list[str]] = []
        self.mounts = mounts

    def __call__(self, argv, timeout=30):
        argv = list(argv)
        self.calls.append(argv)
        prog = Path(argv[0]).name
        if prog == "mount" and len(argv) == 1:
            return _cp(argv, 0, self.mounts)
        if prog == "mount":
            return _cp(argv, 0, "")
        if prog in ("umount", "sync"):
            return _cp(argv, 0, "")
        if prog == "sysctl":
            if argv[-1] == "kern.disks":
                return _cp(argv, 1, "", "sysctl: second level name 'disks' is invalid\n")
            return _cp(argv, 0, "ld0 ld1 sd0 dk1 dk0 dk2 cd0\n")
        if prog == "disklabel":
            return _cp(argv, 0, DISKLABEL)
        if prog == "df":
            return _cp(argv, 0, DF_K)
        if prog == "ffprobe":
            target = argv[-1]
            if target.endswith(".mp4"):
                payload = {"streams": [{"codec_type": "video", "codec_name": "h264",
                                        "width": 1920, "height": 1080},
                                       {"codec_type": "audio", "codec_name": "aac"}],
                           "format": {"duration": "3.0"}}
            else:
                payload = {"streams": [{"codec_type": "audio", "codec_name": "mp3"}],
                           "format": {"duration": "12.5"}}
            return _cp(argv, 0, json.dumps(payload))
        raise AssertionError(f"unexpected command in test: {argv}")


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


# ---------------------------------------------------------------- parsers

def test_parse_mount_table_bsd_and_proc():
    bsd = submodule("media").parse_mount_table(MOUNT_BSD)
    assert bsd[0] == {"device": "/dev/dk0", "mountpoint": "/", "fstype": "ffs",
                      "options": ["log", "local"], "read_only": False}
    assert bsd[-1]["mountpoint"] == "/mnt/usb" and bsd[-1]["read_only"] is True
    proc = submodule("media").parse_mount_table(MOUNT_PROC)
    assert proc[0]["device"] == "/dev/sda1" and proc[0]["fstype"] == "ext4"
    assert proc[-1]["fstype"] == "vfat" and proc[-1]["read_only"] is False


def test_parse_lsblk_flattens_children():
    media = submodule("media")
    rows = media.parse_lsblk_json(LSBLK_JSON)
    assert [r["name"] for r in rows] == ["sda", "sda1", "sdb", "sdb1"]
    stick = rows[-1]
    assert stick["parent"] == "sdb" and stick["label"] == "USBSTICK"
    assert stick["fstype"] == "vfat" and stick["mountpoint"] == "/media/usb"
    assert stick["removable"] is True and stick["readonly"] is True
    assert media.parse_lsblk_json("not json") == []


def test_parse_diskutil_text_and_plist():
    media = submodule("media")
    disks = media.parse_diskutil_list(DISKUTIL_TEXT)
    assert len(disks) == 2
    assert disks[1]["device"] == "/dev/disk4"
    assert disks[1]["partitions"][0]["device"] == "/dev/disk4s1"
    plist = plistlib.dumps({"AllDisksAndPartitions": [
        {"DeviceIdentifier": "disk4", "Content": "FDisk_partition_scheme", "Size": 15900000000,
         "Partitions": [{"DeviceIdentifier": "disk4s1", "Content": "Windows_FAT_32",
                         "Size": 15800000000, "VolumeName": "NO NAME"}]}]})
    parsed = media.parse_diskutil_plist(plist)
    assert parsed[0]["partitions"][0]["size_bytes"] == 15800000000
    assert parsed[0]["partitions"][0]["volume_name"] == "NO NAME"


def test_parse_disklabel_df_ffprobe_and_device_base():
    media = submodule("media")
    parts = media.parse_disklabel(DISKLABEL)
    assert parts[0]["partition"] == "a" and parts[0]["fstype"] == "MSDOS"
    assert parts[0]["size_sectors"] == 1600000
    df = media.parse_df_k(DF_K)
    assert df[1]["mountpoint"] == "/mnt/usb" and df[1]["free_bytes"] == 13574144 * 1024
    probe = media.parse_ffprobe_json(json.dumps(
        {"streams": [{"codec_type": "video", "codec_name": "h264", "width": 640, "height": 360}],
         "format": {"duration": "9.25"}}))
    assert probe["duration_seconds"] == 9.25 and probe["width"] == 640
    assert media.device_base("/dev/sd0a") == "sd0"
    assert media.device_base("/dev/rdk0") == "dk0"
    assert media.device_base("nvme0n1p2") == "nvme0n1"
    assert media.device_base("/dev/disk4s1") == "disk4"
    assert media.device_base("sdb1") == "sdb"
    assert media.parse_kern_disks("ld0 sd0 dk0\n") == ["ld0", "sd0", "dk0"]


def test_map_fstype_per_platform():
    media = submodule("media")
    assert media.map_fstype("vfat", "netbsd") == "msdos"
    assert media.map_fstype("exfat", "netbsd") == "exfatfs"
    assert media.map_fstype("msdos", "linux") == "vfat"
    assert media.map_fstype("vfat", "macos") == "msdos"
    assert media.build_mount_argv("netbsd", "/dev/sd0d", "/mnt/usb", "vfat", True) == [
        "mount", "-t", "msdos", "-o", "ro", "/dev/sd0d", "/mnt/usb"]


# ---------------------------------------------------------------- list / info

def test_list_media_bsd_with_fake_runner():
    media = submodule("media")
    result = media.list_media(runner=FakeRunner(), platform="netbsd")
    assert result["boot_devices"] == ["dk0"]
    assert result["mount_count"] == 4
    names = [d["name"] for d in result["disks"]]
    assert "sd0" in names and "dk0" in names  # from hw.disknames (kern.disks refused)
    sd0 = next(d for d in result["disks"] if d["name"] == "sd0")
    assert sd0["partitions"][0]["fstype"] == "MSDOS"


def test_info_media_by_mountpoint_and_device(tmp_path):
    media = submodule("media")
    mounts = [{"device": "/dev/sd0d", "mountpoint": str(tmp_path), "fstype": "msdos",
               "options": ["ro"], "read_only": True}]
    by_mp = media.info_media(str(tmp_path), mounts=mounts, platform="netbsd")
    assert by_mp["mounted"] is True and by_mp["filesystem_type"] == "msdos"
    assert by_mp["size_bytes"] and by_mp["size_bytes"] > 0
    assert by_mp["free_bytes"] is not None and by_mp["read_only_mount"] is True
    by_dev = media.info_media("/dev/sd0d", mounts=mounts, platform="netbsd")
    assert by_dev["mountpoint"] == str(tmp_path)
    with pytest.raises(Exception) as excinfo:
        media.info_media("/nonexistent/at/all", mounts=[],
                         runner=lambda argv, timeout=30: _cp(argv, 1, "", "no such file"))
    assert "not found" in str(excinfo.value)


# ---------------------------------------------------------------- mount gates

def test_mount_confirm_gate_and_denylist(tmp_path):
    media = submodule("media")
    runner = FakeRunner()
    usb = tmp_path / "usb"
    usb.mkdir()
    # confirm gate: nothing runs
    with pytest.raises(media.MediaError) as e:
        media.mount_media("/dev/sd0d", str(usb), confirm=False, runner=runner, platform="netbsd")
    assert e.value.reason == "confirm_required"
    assert not any(c[0] == "mount" and len(c) > 1 for c in runner.calls)
    # denylist mountpoints: /, /srv, home (/root), already-mounted
    for bad_mp, in [( "/",), ("/srv",), ("/root",), ("/mnt/usb",)]:
        with pytest.raises(media.MediaError) as e:
            media.mount_media("/dev/sd0d", bad_mp, confirm=True, runner=runner,
                              platform="netbsd", home="/root")
        assert e.value.reason == "denied_system_mount", bad_mp
    # boot disk: / is on /dev/dk0 in the fixture mount table
    with pytest.raises(media.MediaError) as e:
        media.mount_media("/dev/dk0", str(usb), confirm=True, runner=runner, platform="netbsd")
    assert e.value.reason == "denied_boot_disk"
    # bad device shape
    with pytest.raises(media.MediaError):
        media.mount_media("sd0d", str(usb), confirm=True, runner=runner, platform="netbsd")


def test_mount_success_is_read_only_argv(tmp_path):
    media = submodule("media")
    runner = FakeRunner()
    usb = tmp_path / "usb"
    usb.mkdir()
    result = media.mount_media("/dev/sd0d", str(usb), fstype="vfat", confirm=True,
                               runner=runner, platform="netbsd")
    assert result["mounted"] is True and result["read_only"] is True
    assert result["argv"] == ["mount", "-t", "msdos", "-o", "ro", "/dev/sd0d", str(usb)]
    assert runner.calls[0] == ["mount"]
    assert runner.calls[-1] == result["argv"]


def test_unmount_syncs_first_and_denies_system(tmp_path):
    media = submodule("media")
    runner = FakeRunner()
    with pytest.raises(media.MediaError) as e:
        media.unmount_media("/mnt/usb", confirm=False, runner=runner, platform="netbsd")
    assert e.value.reason == "confirm_required"
    for bad in ("/", "/srv", "/dev/dk0"):
        with pytest.raises(media.MediaError) as e:
            media.unmount_media(bad, confirm=True, runner=runner, platform="netbsd", home="/root")
        assert e.value.reason in ("denied_system_mount", "denied_boot_disk"), bad
    result = media.unmount_media("/mnt/usb", confirm=True, runner=runner, platform="netbsd")
    assert result["unmounted"] is True and result["synced_first"] is True
    assert runner.calls[-2:] == [["sync"], ["umount", "/mnt/usb"]]


# ---------------------------------------------------------------- inventory / analyze

def _tree(tmp_path: Path) -> Path:
    root = tmp_path / "card"
    (root / "sub").mkdir(parents=True)
    (root / "a.txt").write_text("hello")          # 5 bytes, oldest
    (root / "b.txt").write_text("hey")            # 3 bytes
    (root / "sub" / "c.md").write_text("# card\n")  # newest
    (root / "photo.JPG").write_bytes(b"\xff\xd8fake")
    os.utime(root / "photo.JPG", (1650000000, 1650000000))  # between a.txt and c.md
    os.utime(root / "a.txt", (1600000000, 1600000000))
    os.utime(root / "b.txt", (1610000000, 1610000000))
    os.utime(root / "sub" / "c.md", (1700000000, 1700000000))
    return root


def test_inventory_counts_extensions_and_ages(tmp_path):
    media = submodule("media")
    root = _tree(tmp_path)
    inv = media.inventory_media(str(root))
    assert inv["total_files"] == 4 and inv["total_dirs"] == 1
    assert inv["bytes_by_extension"][".txt"] == 8
    assert inv["files_by_extension"][".txt"] == 2
    assert inv["bytes_by_extension"][".jpg"] == 6  # extension lower-cased
    assert inv["oldest"]["path"].endswith("a.txt")
    assert inv["newest"]["path"].endswith("c.md")
    assert inv["truncated"] is False and inv["error_count"] == 0


def test_inventory_caps_and_missing_path(tmp_path):
    media = submodule("media")
    root = _tree(tmp_path)
    capped = media.inventory_media(str(root), max_entries=2)
    assert capped["truncated"] is True and capped["total_entries"] <= 2
    with pytest.raises(media.MediaError):
        media.inventory_media(str(tmp_path / "nope"))


def test_analyze_manifest_duplicates_and_suspicious(tmp_path):
    media = submodule("media")
    root = tmp_path / "card"
    root.mkdir()
    (root / "a.mp3").write_bytes(b"same-song")
    (root / "b.mp3").write_bytes(b"same-song")
    (root / "clip.mp4").write_bytes(b"video-bytes")
    (root / "evil.exe").write_bytes(b"MZ")
    (root / "notes.txt").write_text("hi")
    data_dir = tmp_path / "data"
    result = media.analyze_media(str(root), hash_manifest=True, data_dir=data_dir,
                                 runner=FakeRunner())
    assert result["media_count"] == 3 and result["media_truncated"] is False
    assert result["total_duration_seconds"] == 28.0  # 12.5 + 12.5 + 3.0 from FakeRunner
    clip = next(m for m in result["media"] if m["relative_path"] == "clip.mp4")
    assert clip["width"] == 1920 and clip["height"] == 1080
    assert result["hashed_count"] == 3
    assert len(result["duplicates"]) == 1
    assert sorted(result["duplicates"][0]["paths"]) == ["a.mp3", "b.mp3"]
    assert result["duplicates"][0]["sha256"] == hashlib.sha256(b"same-song").hexdigest()
    # manifest landed only under the plugin data dir
    mp = Path(result["manifest_path"])
    assert mp.is_file() and str(data_dir) in str(mp)
    manifest = json.loads(mp.read_text())
    assert manifest["count"] == 3
    # suspicious: reported only, never an action
    assert result["suspicious_count"] == 1
    bad = result["suspicious"][0]
    assert bad["path"].endswith("evil.exe") and bad["action"] == "report_only"
    assert "suspicious_extension" in bad["reasons"]
    assert (root / "evil.exe").exists()  # untouched


def test_analyze_caps_media_and_detects_executable_bit(tmp_path):
    media = submodule("media")
    root = tmp_path / "card"
    root.mkdir()
    (root / "a.mp3").write_bytes(b"one")
    (root / "b.mp3").write_bytes(b"two")
    (root / "runme").write_bytes(b"#!/bin/sh\ntrue\n")
    os.chmod(root / "runme", 0o755)
    capped = media.analyze_media(str(root), max_media=1, runner=FakeRunner())
    assert capped["media_count"] == 1 and capped["media_truncated"] is True
    flagged = [s for s in capped["suspicious"] if s["path"].endswith("runme")]
    assert flagged and "executable_bit" in flagged[0]["reasons"]


def test_tool_status_with_fake_which():
    media = submodule("media")
    result = media.tool_status(
        settings={"auto_analyze_on_mount": True},
        which=lambda name: f"/usr/bin/{name}" if name in ("ffprobe", "mount") else None,
        platform="netbsd")
    assert result["tools"]["ffprobe"] == "/usr/bin/ffprobe"
    assert result["tools"]["lsblk"] is None
    assert result["auto_analyze_on_mount"] is True
    assert "/" in result["denied_mountpoints"] and "/srv" in result["denied_mountpoints"]


# ---------------------------------------------------------------- tool / CLI wiring

def test_tools_return_toolerror_not_raise(tmp_path, monkeypatch):
    media = submodule("media")
    tools = submodule("tools")
    monkeypatch.setattr(media, "run_command", FakeRunner())
    services = _services(tmp_path)
    usb = tmp_path / "usb"
    usb.mkdir()
    refused = tools.media_mount(services, tools.MountParams(
        device="/dev/sd0d", mountpoint=str(usb)))  # confirm defaults False
    assert isinstance(refused, ToolError) and "confirm" in refused.message
    denied = tools.media_mount(services, tools.MountParams(
        device="/dev/sd0d", mountpoint="/srv", confirm=True))
    assert isinstance(denied, ToolError) and "system" in denied.message
    ok = tools.media_mount(services, tools.MountParams(
        device="/dev/sd0d", mountpoint=str(usb), fstype="vfat", confirm=True))
    assert ok["mounted"] is True and ok["read_only"] is True


def test_manifest_and_host_wiring(tmp_path, monkeypatch):
    module = load_package()
    names = sorted(t.name for t in module.plugin.tools)
    assert names == ["media_analyze", "media_info", "media_inventory", "media_list",
                     "media_mount", "media_status", "media_unmount"]
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: removable-media" in text and "manifest_version: 2" in text
    assert "auto_analyze_on_mount" in text
    for name in names:
        assert f"  - {name}" in text
    media = submodule("media")
    monkeypatch.setattr(media, "run_command", FakeRunner())
    host = TestHost(module.plugin, services=FakeServices(profile_home=tmp_path),
                    plugin_id="removable-media")
    with host:
        status = host.run_command("media status", {"json": True})
        assert status.status == 0 and '"platform"' in (status.text or "")
        refused = host.run_command("media unmount", {"target": "/mnt/usb"})
        assert refused.status == 1
        listed = host.call_tool("media_status", {})
        assert listed["platform"] in ("netbsd", "linux", "freebsd", "macos")
