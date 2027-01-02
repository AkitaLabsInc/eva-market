"""Core logic for the removable-media plugin: enumeration, mount gating, inventory, analysis.

Everything external goes through ``run_command(argv, timeout=...)`` with an argv list and
``shell=False``. Tests monkeypatch that one function (looked up in this module's globals at
call time) with a fake runner, so no real mount/umount/sysctl/ffprobe runs in the suite.
Pure text parsers (mount table, lsblk JSON, diskutil, disklabel, df, ffprobe JSON) are
separated from the runners that feed them.
"""
from __future__ import annotations

import hashlib
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

# ---------------------------------------------------------------- errors / runner

class MediaError(Exception):
    def __init__(self, message: str, reason: str = "error"):
        super().__init__(message)
        self.reason = reason


def run_command(argv: list[str], timeout: float = 30.0) -> subprocess.CompletedProcess:
    """Run one external command as an argv list (never a shell string)."""
    try:
        return subprocess.run(list(argv), capture_output=True, text=True,
                              timeout=timeout, shell=False)
    except FileNotFoundError as exc:
        raise MediaError(f"command not found: {argv[0]}", reason="tool_missing") from exc
    except subprocess.TimeoutExpired as exc:
        raise MediaError(f"timed out after {timeout}s: {argv[0]}", reason="timeout") from exc
    except OSError as exc:
        raise MediaError(f"could not run {argv[0]}: {exc.strerror or exc}", reason="run_failed") from exc


def platform_name(sys_platform: str | None = None) -> str:
    name = sys_platform or sys.platform
    if name.startswith("netbsd"):
        return "netbsd"
    if name.startswith("freebsd"):
        return "freebsd"
    if name == "darwin":
        return "macos"
    if name.startswith("linux"):
        return "linux"
    return name


def _runner(runner: Callable | None) -> Callable:
    return runner or run_command


def _norm(path: str) -> str:
    return os.path.normpath(str(path))


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


# ---------------------------------------------------------------- device names

def device_base(device: str) -> str:
    """Strip /dev/, raw-device prefix and partition suffix: /dev/sd0a->sd0, sda1->sda,
    nvme0n1p2->nvme0n1, disk0s2->disk0, /dev/rdk0->dk0, dk1->dk1."""
    name = str(device).strip()
    if "/" in name:
        name = name.rstrip("/").rsplit("/", 1)[-1]
    if name.startswith("r") and len(name) > 2 and name[1].isalpha():
        # BSD raw device: rdk0 / rsd0
        name = name[1:]
    patterns = [
        r"^(nvme\d+n\d+)(?:p\d+)?$",
        r"^(mmcblk\d+)(?:p\d+)?$",
        r"^(disk\d+)(?:s\d+)?$",
        r"^((?:sd|hd|vd|xvd)[a-z]+)(?:\d+)?$",  # Linux: sdb1 -> sdb
        r"^((?:sd|hd|vd|xvd|ld|cd)\d+)(?:[a-p]\d*|\d+)?$",  # BSD: sd0a -> sd0
        r"^(dk\d+)(?:[a-p]\d*)?$",
    ]
    for pat in patterns:
        m = re.match(pat, name)
        if m:
            return m.group(1)
    return name


def boot_devices(mounts: list[dict[str, Any]]) -> list[str]:
    out: list[str] = []
    for m in mounts:
        if _norm(m.get("mountpoint", "")) == "/" and m.get("device"):
            base = device_base(str(m["device"]))
            if base not in out:
                out.append(base)
    return out


# ---------------------------------------------------------------- pure parsers

def parse_kern_disks(text: str) -> list[str]:
    """`sysctl -n kern.disks` / `hw.disknames` output: space-separated bare names."""
    return [tok for tok in re.split(r"\s+", (text or "").strip()) if tok]


_BSD_MOUNT_RE = re.compile(r"^(?P<dev>\S+)\s+on\s+(?P<mp>.+?)\s+type\s+(?P<fstype>\S+)\s+\((?P<opts>[^)]*)\)\s*$")


def parse_mount_table(text: str) -> list[dict[str, Any]]:
    """Parse both BSD/macOS `mount` output and Linux /proc/mounts-style lines.

    BSD:  /dev/dk0 on / type ffs (log, local)
    Linux /proc: /dev/sda1 / ext4 rw,relatime 0 0   (also BSD-style from `mount` on Linux)
    """
    mounts: list[dict[str, Any]] = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        m = _BSD_MOUNT_RE.match(line)
        if m:
            opts = [o.strip() for o in m.group("opts").split(",") if o.strip()]
            mounts.append({"device": m.group("dev"), "mountpoint": _norm(m.group("mp")),
                           "fstype": m.group("fstype"), "options": opts,
                           "read_only": "ro" in opts or "read-only" in opts})
            continue
        parts = line.split()
        if len(parts) >= 3 and parts[1].startswith("/"):
            # /proc/mounts escapes spaces as \040; decode the common ones.
            mp = parts[1].replace("\\040", " ")
            opts = parts[3].split(",") if len(parts) >= 4 else []
            mounts.append({"device": parts[0], "mountpoint": _norm(mp),
                           "fstype": parts[2], "options": opts,
                           "read_only": "ro" in opts})
    return mounts


def parse_df_k(text: str) -> list[dict[str, Any]]:
    """Parse `df -k` output (Filesystem 1K-blocks Used Available Capacity Mounted-on)."""
    rows: list[dict[str, Any]] = []
    pending_fs: str | None = None
    for line in (text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("Filesystem"):
            continue
        parts = line.split()
        # Long filesystem names wrap onto their own line in BSD df.
        if pending_fs is not None:
            parts = [pending_fs] + parts
            pending_fs = None
        if len(parts) < 6:
            pending_fs = parts[0] if parts else None
            continue
        try:
            blocks_k, used_k, avail_k = int(parts[1]), int(parts[2]), int(parts[3])
        except ValueError:
            continue
        rows.append({"device": parts[0], "size_bytes": blocks_k * 1024,
                     "used_bytes": used_k * 1024, "free_bytes": avail_k * 1024,
                     "capacity_percent": parts[4], "mountpoint": _norm(" ".join(parts[5:]))})
    return rows


def _flatten_lsblk(nodes: Iterable[dict[str, Any]], parent: str | None = None,
                   out: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    if out is None:
        out = []
    for node in nodes or []:
        if not isinstance(node, dict) or not node.get("name"):
            continue
        mp = node.get("mountpoint") or None
        mps = node.get("mountpoints") or ([mp] if mp else [])
        out.append({"name": str(node["name"]), "type": node.get("type"),
                    "size": node.get("size"), "fstype": node.get("fstype"),
                    "label": node.get("label"), "mountpoint": mp,
                    "mountpoints": [m for m in mps if m],
                    "readonly": bool(node.get("ro")), "removable": bool(node.get("rm")),
                    "tran": node.get("tran"), "parent": parent})
        _flatten_lsblk(node.get("children") or [], str(node["name"]), out)
    return out


def parse_lsblk_json(text: str) -> list[dict[str, Any]]:
    """Parse `lsblk -J` JSON into a flat device/partition list."""
    try:
        data = json.loads(text or "{}")
    except ValueError:
        return []
    return _flatten_lsblk(data.get("blockdevices") or [])


_DISKUTIL_LINE_DISK = re.compile(r"^/dev/(disk\d+)\s+\((?:external|internal)[^)]*\):\s*$")
_DISKUTIL_LINE_PART = re.compile(
    r"^\s*\d+:\s+(?P<content>.+?)\s+(?P<size>[\d.]+\s*(?:KB|MB|GB|TB))\s+(?P<device>disk\d+(?:s\d+)?)\s*$")


def parse_diskutil_list(text: str) -> list[dict[str, Any]]:
    """Parse human `diskutil list` text (fallback when -plist is unavailable)."""
    disks: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for line in (text or "").splitlines():
        m = _DISKUTIL_LINE_DISK.match(line)
        if m:
            current = {"device": f"/dev/{m.group(1)}", "name": m.group(1), "partitions": []}
            disks.append(current)
            continue
        m = _DISKUTIL_LINE_PART.match(line)
        if m and current is not None and "partition_scheme" not in m.group("content"):
            current["partitions"].append(
                {"device": f"/dev/{m.group('device')}", "content": m.group("content").strip(),
                 "size": m.group("size").strip()})
    return disks


def parse_diskutil_plist(data: bytes | str) -> list[dict[str, Any]]:
    """Parse `diskutil list -plist` output (plistlib)."""
    raw = data.encode() if isinstance(data, str) else data
    try:
        parsed = plistlib.loads(raw or b"")
    except Exception:
        return []
    disks: list[dict[str, Any]] = []
    if not isinstance(parsed, dict):
        return disks
    for entry in parsed.get("AllDisksAndPartitions") or []:
        if not isinstance(entry, dict):
            continue
        parts = []
        for p in entry.get("Partitions") or []:
            if isinstance(p, dict):
                parts.append({"device": f"/dev/{p.get('DeviceIdentifier', '')}".rstrip("/"),
                              "content": p.get("Content"), "size_bytes": p.get("Size"),
                              "volume_name": p.get("VolumeName")})
        disks.append({"device": f"/dev/{entry.get('DeviceIdentifier', '')}".rstrip("/"),
                      "name": entry.get("DeviceIdentifier"), "content": entry.get("Content"),
                      "size_bytes": entry.get("Size"), "partitions": parts})
    return disks


def parse_disklabel(text: str) -> list[dict[str, Any]]:
    """Parse NetBSD `disklabel` partition lines: `  a: 123 456 4.2BSD ...` (offsets in sectors)."""
    parts: list[dict[str, Any]] = []
    for line in (text or "").splitlines():
        m = re.match(r"^\s*([a-p]):\s+(\d+)\s+(\d+)\s+(\S+)(?:\s+(.*))?$", line)
        if not m:
            continue
        parts.append({"partition": m.group(1), "offset_sectors": int(m.group(2)),
                      "size_sectors": int(m.group(3)), "fstype": m.group(4),
                      "note": (m.group(5) or "").strip() or None})
    return parts


def parse_ffprobe_json(text: str) -> dict[str, Any]:
    """Parse ffprobe -of json: {format:{duration}, streams:[...]}."""
    try:
        data = json.loads(text or "{}")
    except ValueError:
        data = {}
    fmt = data.get("format") if isinstance(data, dict) else {}
    duration = None
    if isinstance(fmt, dict) and fmt.get("duration") is not None:
        try:
            duration = float(fmt["duration"])
        except (TypeError, ValueError):
            duration = None
    streams: list[dict[str, Any]] = []
    width = height = None
    for s in (data.get("streams") or []) if isinstance(data, dict) else []:
        if not isinstance(s, dict):
            continue
        entry = {"codec_type": s.get("codec_type"), "codec_name": s.get("codec_name"),
                 "width": s.get("width"), "height": s.get("height")}
        streams.append(entry)
        if width is None and entry["codec_type"] == "video" and entry["width"]:
            width, height = entry["width"], entry["height"]
    return {"duration_seconds": duration, "streams": streams,
            "width": width, "height": height}


# ---------------------------------------------------------------- gathering mounts/disks

def get_mounts(runner: Callable | None = None) -> list[dict[str, Any]]:
    run = _runner(runner)
    proc = run(["mount"], timeout=15)
    if proc.returncode != 0:
        raise MediaError(f"mount failed ({proc.returncode}): {(proc.stderr or '').strip()}",
                         reason="mount_table_failed")
    return parse_mount_table(proc.stdout)


def _bsd_disks(run: Callable) -> tuple[list[dict[str, Any]], list[str]]:
    names: list[str] = []
    notes: list[str] = []
    for key in ("kern.disks", "hw.disknames"):
        try:
            proc = run(["sysctl", "-n", key], timeout=10)
        except MediaError:
            continue
        if proc.returncode == 0 and proc.stdout.strip():
            names = parse_kern_disks(proc.stdout.split("=", 1)[-1])
            if names:
                break
    if not names:
        notes.append("sysctl kern.disks/hw.disknames unavailable or empty")
    disks: list[dict[str, Any]] = []
    label_bin = shutil.which("disklabel") or "disklabel"
    for name in names:
        entry: dict[str, Any] = {"device": f"/dev/{name}", "name": name, "partitions": []}
        try:
            proc = run([label_bin, name], timeout=10)
            if proc.returncode == 0:
                entry["partitions"] = parse_disklabel(proc.stdout)
        except MediaError:
            pass
        disks.append(entry)
    return disks, notes


def list_media(runner: Callable | None = None, platform: str | None = None) -> dict[str, Any]:
    run = _runner(runner)
    plat = platform or platform_name()
    notes: list[str] = []
    disks: list[dict[str, Any]] = []
    source = "none"
    if plat in ("netbsd", "freebsd"):
        disks, bsd_notes = _bsd_disks(run)
        notes.extend(bsd_notes)
        source = "sysctl+disklabel" if disks else "sysctl"
    elif plat == "linux":
        lsblk = shutil.which("lsblk")
        if lsblk:
            proc = run([lsblk, "-J", "-o",
                        "NAME,TYPE,SIZE,FSTYPE,LABEL,MOUNTPOINT,MOUNTPOINTS,RO,RM,TRAN"],
                       timeout=20)
            if proc.returncode == 0:
                disks = parse_lsblk_json(proc.stdout)
                source = "lsblk"
            else:
                notes.append(f"lsblk failed ({proc.returncode})")
        else:
            notes.append("lsblk not found; disk enumeration unavailable on this host")
    elif plat == "macos":
        diskutil = shutil.which("diskutil")
        if diskutil:
            proc = run([diskutil, "list", "-plist"], timeout=20)
            if proc.returncode == 0 and proc.stdout.strip():
                disks = parse_diskutil_plist(proc.stdout)
                source = "diskutil-plist" if disks else "diskutil"
            else:
                proc2 = run([diskutil, "list"], timeout=20)
                if proc2.returncode == 0:
                    disks = parse_diskutil_list(proc2.stdout)
                    source = "diskutil"
        else:
            notes.append("diskutil not found")
    else:
        notes.append(f"no disk enumeration for platform {plat}")
    try:
        mounts = get_mounts(run)
    except MediaError as exc:
        mounts = []
        notes.append(str(exc))
    boots = boot_devices(mounts)
    return {"platform": plat, "disks": disks, "disk_count": len(disks),
            "mounts": mounts, "mount_count": len(mounts),
            "boot_devices": boots, "source": source, "notes": notes}


# ---------------------------------------------------------------- info

def info_media(target: str, runner: Callable | None = None,
               mounts: list[dict[str, Any]] | None = None,
               statvfs_fn: Callable = os.statvfs,
               platform: str | None = None) -> dict[str, Any]:
    if not str(target or "").strip():
        raise MediaError("target is required", reason="bad_request")
    run = _runner(runner)
    plat = platform or platform_name()
    if mounts is None:
        try:
            mounts = get_mounts(run)
        except MediaError:
            mounts = []
    tnorm = _norm(target)
    match = next((m for m in mounts if _norm(m["mountpoint"]) == tnorm), None)
    if match is None:
        match = next((m for m in mounts if m["device"] == str(target)
                      or f"/dev/{device_base(str(target))}" == m["device"]), None)
        # Exact-device match preferred; base match only counts when unambiguous above fails
        # on the exact string, which the first next() already tried.
    device = match["device"] if match else None
    mountpoint = match["mountpoint"] if match else None
    fstype = match.get("fstype") if match else None
    label: Any = None
    df_row: dict[str, Any] | None = None
    if match is None:
        # Unmounted target: df/statvfs may still describe the containing filesystem.
        try:
            proc = run(["df", "-k", str(target)], timeout=15)
            if proc.returncode == 0:
                rows = parse_df_k(proc.stdout)
                df_row = rows[0] if rows else None
        except MediaError:
            df_row = None
        if df_row is None and not Path(str(target)).exists():
            raise MediaError(f"target not found and not in the mount table: {target}",
                             reason="not_found")
        if df_row is not None:
            device = device or df_row.get("device")
            mountpoint = mountpoint or df_row.get("mountpoint")
    size_bytes = used_bytes = free_bytes = None
    if mountpoint:
        try:
            st = statvfs_fn(mountpoint)
            size_bytes = int(st.f_blocks) * int(st.f_frsize)
            used_bytes = size_bytes - int(st.f_bfree) * int(st.f_frsize)
            free_bytes = int(st.f_bavail) * int(st.f_frsize)
        except OSError:
            pass
    if size_bytes is None and df_row is not None:
        size_bytes, used_bytes, free_bytes = (df_row.get("size_bytes"),
                                              df_row.get("used_bytes"), df_row.get("free_bytes"))
    if plat == "linux" and device:
        try:
            lsblk = shutil.which("lsblk")
            if lsblk:
                proc = run([lsblk, "-J", "-o", "NAME,FSTYPE,LABEL,MOUNTPOINT,MOUNTPOINTS",
                            device], timeout=15)
                if proc.returncode == 0:
                    for node in parse_lsblk_json(proc.stdout):
                        if node.get("label"):
                            label = node["label"]
                        if not fstype and node.get("fstype"):
                            fstype = node["fstype"]
        except MediaError:
            pass
    return {"target": str(target), "device": device, "mountpoint": mountpoint,
            "mounted": match is not None, "filesystem_type": fstype, "fstype": fstype,
            "label": label, "size_bytes": size_bytes, "total_bytes": size_bytes,
            "used_bytes": used_bytes, "free_bytes": free_bytes,
            "read_only_mount": bool(match and match.get("read_only"))}


# ---------------------------------------------------------------- denylist / mount / unmount

DENIED_MOUNTPOINTS = frozenset({"/", "/srv", "/etc", "/boot", "/usr", "/var",
                                "/root", "/home", "/System", "/Volumes"})


def denied_mountpoints(home: str | Path | None = None) -> set[str]:
    denied = set(DENIED_MOUNTPOINTS)
    h = _norm(str(home)) if home else _norm(str(Path.home()))
    if h:
        denied.add(h)
    return denied


def check_not_denied(mountpoint: str, *, mounts: list[dict[str, Any]] | None = None,
                     home: str | Path | None = None, for_mount: bool = True) -> None:
    mp = _norm(mountpoint)
    if mp in denied_mountpoints(home):
        raise MediaError(f"refusing to {'mount over' if for_mount else 'unmount'} system mountpoint {mp}",
                         reason="denied_system_mount")
    if for_mount and mounts and mp in {_norm(m["mountpoint"]) for m in mounts}:
        raise MediaError(f"refusing to mount over already-mounted path {mp}",
                         reason="denied_system_mount")


def check_boot_disk(device: str, mounts: list[dict[str, Any]]) -> None:
    boots = boot_devices(mounts)
    if device_base(str(device)) in boots or str(device) in boots:
        raise MediaError(f"refusing to touch boot disk {device} (boot devices: {', '.join(boots)})",
                         reason="denied_boot_disk")


_FSTYPE_MAP_BSD = {"vfat": "msdos", "fat": "msdos", "msdos": "msdos", "msdosfs": "msdos",
                   "exfat": "exfatfs", "ntfs": "ntfs", "ext2": "ext2fs", "ext2fs": "ext2fs",
                   "udf": "udf", "cd9660": "cd9660", "iso9660": "cd9660", "hfs": "hfs",
                   "ffs": "ffs", "ufs": "ufs"}
_FSTYPE_MAP_MACOS = {"vfat": "msdos", "fat": "msdos", "msdos": "msdos", "exfat": "exfat",
                     "ntfs": "ntfs", "hfs": "hfs", "apfs": "apfs"}
_FSTYPE_MAP_LINUX = {"msdos": "vfat", "msdosfs": "vfat", "fat": "vfat", "exfat": "exfat"}


def map_fstype(fstype: str | None, platform: str) -> str | None:
    if not fstype:
        return None
    table = (_FSTYPE_MAP_LINUX if platform == "linux"
             else _FSTYPE_MAP_MACOS if platform == "macos" else _FSTYPE_MAP_BSD)
    return table.get(fstype.lower(), fstype.lower())


def build_mount_argv(platform: str, device: str, mountpoint: str,
                     fstype: str | None = None, read_only: bool = True) -> list[str]:
    argv = ["mount"]
    mapped = map_fstype(fstype, platform)
    if mapped:
        argv += ["-t", mapped]
    if read_only:
        argv += ["-o", "ro"]
    argv += [str(device), str(mountpoint)]
    return argv


def mount_media(device: str, mountpoint: str, fstype: str | None = None,
                read_only: bool = True, confirm: bool = False,
                runner: Callable | None = None, platform: str | None = None,
                mounts: list[dict[str, Any]] | None = None,
                home: str | Path | None = None,
                auto_analyze: bool = False,
                data_dir: str | Path | None = None) -> dict[str, Any]:
    if not confirm:
        raise MediaError("mount requires confirm=true", reason="confirm_required")
    if not str(device or "").strip() or not str(mountpoint or "").strip():
        raise MediaError("device and mountpoint are required", reason="bad_request")
    if not str(device).startswith("/dev/"):
        raise MediaError("device must be an absolute /dev/... path", reason="bad_request")
    run = _runner(runner)
    plat = platform or platform_name()
    if mounts is None:
        try:
            mounts = get_mounts(run)
        except MediaError:
            mounts = []
    check_not_denied(mountpoint, mounts=mounts, home=home, for_mount=True)
    check_boot_disk(device, mounts)
    # A device currently mounted on a system path is also a boot/system disk.
    for m in mounts:
        if m.get("device") == str(device) and _norm(m.get("mountpoint", "")) in denied_mountpoints(home):
            raise MediaError(f"device {device} is mounted at system path {m['mountpoint']}",
                             reason="denied_boot_disk")
    if not Path(str(mountpoint)).is_dir():
        raise MediaError(f"mountpoint is not an existing directory: {mountpoint}",
                         reason="bad_request")
    argv = build_mount_argv(plat, str(device), str(mountpoint), fstype, read_only)
    proc = run(argv, timeout=30)
    if proc.returncode != 0:
        raise MediaError(f"mount failed ({proc.returncode}): {(proc.stderr or proc.stdout or '').strip()}",
                         reason="mount_failed")
    result: dict[str, Any] = {"device": str(device), "mountpoint": _norm(str(mountpoint)),
                              "fstype": map_fstype(fstype, plat), "read_only": bool(read_only),
                              "argv": argv, "mounted": True}
    if auto_analyze:
        try:
            result["auto_analysis"] = analyze_media(str(mountpoint), data_dir=data_dir, runner=run)
        except MediaError as exc:
            result["auto_analysis_error"] = str(exc)
    return result


def unmount_media(target: str, confirm: bool = False,
                  runner: Callable | None = None, platform: str | None = None,
                  mounts: list[dict[str, Any]] | None = None,
                  home: str | Path | None = None) -> dict[str, Any]:
    if not confirm:
        raise MediaError("unmount requires confirm=true", reason="confirm_required")
    if not str(target or "").strip():
        raise MediaError("target (mountpoint or device) is required", reason="bad_request")
    run = _runner(runner)
    plat = platform or platform_name()
    if mounts is None:
        try:
            mounts = get_mounts(run)
        except MediaError:
            mounts = []
    tnorm = _norm(str(target))
    check_not_denied(tnorm if tnorm.startswith("/") else tnorm, mounts=mounts,
                     home=home, for_mount=False)
    if str(target).startswith("/dev/"):
        check_boot_disk(str(target), mounts)
    for m in mounts:
        if _norm(m.get("mountpoint", "")) == tnorm and tnorm in denied_mountpoints(home):
            raise MediaError(f"refusing to unmount system mount {tnorm}",
                             reason="denied_system_mount")
        if m.get("device") == str(target) and _norm(m.get("mountpoint", "")) in denied_mountpoints(home):
            raise MediaError(f"refusing to unmount system mount {m['mountpoint']}",
                             reason="denied_system_mount")
    warnings: list[str] = []
    sync_proc = run(["sync"], timeout=30)
    if sync_proc.returncode != 0:
        warnings.append("sync before unmount returned non-zero; continuing with umount")
    argv = ["diskutil", "unmount", str(target)] if plat == "macos" else ["umount", str(target)]
    proc = run(argv, timeout=30)
    if proc.returncode != 0:
        raise MediaError(f"unmount failed ({proc.returncode}): {(proc.stderr or proc.stdout or '').strip()}",
                         reason="unmount_failed")
    return {"target": str(target), "unmounted": True, "synced_first": True,
            "argv": argv, "warnings": warnings}


# ---------------------------------------------------------------- walk / inventory

DEFAULT_MAX_ENTRIES = 10000
DEFAULT_MAX_SECONDS = 30


def _check_caps(max_entries: int, max_seconds: float) -> None:
    if max_entries is not None and int(max_entries) < 1:
        raise MediaError("max_entries must be >= 1", reason="bad_request")
    if max_seconds is not None and float(max_seconds) < 0:
        raise MediaError("max_seconds must be >= 0", reason="bad_request")


def _walk(path: str, max_entries: int, max_seconds: float):
    """Yield (kind, Path, stat) with caps; collect errors. kind in {'file','dir'}."""
    root = Path(str(path))
    deadline = time.monotonic() + float(max_seconds)
    seen = 0
    truncated = False
    errors: list[str] = []
    stack: list[Path] = [root]
    # Iterative walk keeps ordering deterministic enough and avoids recursion limits.
    while stack:
        if seen >= int(max_entries):
            truncated = True
            break
        if seen % 256 == 0 and time.monotonic() > deadline:
            truncated = True
            break
        current = stack.pop()
        try:
            entries = sorted(os.scandir(current), key=lambda e: e.name)
        except OSError as exc:
            errors.append(f"{current}: {exc.strerror or exc}")
            continue
        subdirs: list[Path] = []
        for entry in entries:
            if seen >= int(max_entries):
                truncated = True
                break
            seen += 1
            try:
                if entry.is_dir(follow_symlinks=False):
                    st = entry.stat(follow_symlinks=False)
                    yield ("dir", Path(entry.path), st, seen)
                    subdirs.append(Path(entry.path))
                elif entry.is_file(follow_symlinks=False) or entry.is_symlink():
                    st = entry.stat(follow_symlinks=False)
                    yield ("file", Path(entry.path), st, seen)
                else:
                    st = entry.stat(follow_symlinks=False)
                    yield ("file", Path(entry.path), st, seen)
            except OSError as exc:
                errors.append(f"{entry.path}: {exc.strerror or exc}")
                continue
        stack.extend(reversed(subdirs))
        if truncated:
            break
    return truncated, errors


def inventory_media(path: str, max_entries: int = DEFAULT_MAX_ENTRIES,
                    max_seconds: float = DEFAULT_MAX_SECONDS) -> dict[str, Any]:
    if not str(path or "").strip():
        raise MediaError("path is required", reason="bad_request")
    root = Path(str(path))
    if not root.is_dir():
        raise MediaError(f"path is not a directory: {path}", reason="not_found")
    _check_caps(max_entries, max_seconds)
    total_files = total_dirs = total_bytes = 0
    by_ext: dict[str, dict[str, int]] = {}
    newest: dict[str, Any] | None = None
    oldest: dict[str, Any] | None = None
    gen = _walk(str(path), int(max_entries), float(max_seconds))
    truncated = False
    errors: list[str] = []
    try:
        while True:
            try:
                kind, p, st, _seen = next(gen)
            except StopIteration as stop:
                if stop.value:
                    truncated, errors = stop.value  # type: ignore[misc]
                break
            if kind == "dir":
                total_dirs += 1
                continue
            total_files += 1
            total_bytes += int(st.st_size)
            ext = p.suffix.lower() or "(none)"
            slot = by_ext.setdefault(ext, {"count": 0, "bytes": 0})
            slot["count"] += 1
            slot["bytes"] += int(st.st_size)
            cand = {"path": str(p), "size_bytes": int(st.st_size), "mtime": _iso(st.st_mtime)}
            if newest is None or st.st_mtime > newest["_ts"]:
                newest = dict(cand, _ts=st.st_mtime)
            if oldest is None or st.st_mtime < oldest["_ts"]:
                oldest = dict(cand, _ts=st.st_mtime)
    finally:
        gen.close()
    for cand in (newest, oldest):
        if cand is not None:
            cand.pop("_ts", None)
    return {"path": str(path), "total_files": total_files, "total_dirs": total_dirs,
            "total_entries": total_files + total_dirs, "total_bytes": total_bytes,
            "bytes_by_extension": {k: v["bytes"] for k, v in sorted(by_ext.items())},
            "files_by_extension": {k: v["count"] for k, v in sorted(by_ext.items())},
            "by_extension": by_ext, "newest": newest, "oldest": oldest,
            "truncated": truncated, "errors": errors[:20], "error_count": len(errors)}


# ---------------------------------------------------------------- analyze

AUDIO_VIDEO_EXTS = frozenset({
    ".mp3", ".wav", ".flac", ".ogg", ".m4a", ".aac", ".opus", ".aif", ".aiff", ".wma",
    ".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4v", ".mpg", ".mpeg", ".wmv", ".3gp",
    ".ts", ".mts", ".m2ts",
})
SUSPICIOUS_EXTS = frozenset({
    ".exe", ".scr", ".com", ".bat", ".cmd", ".ps1", ".msi", ".dmg", ".pkg", ".apk",
    ".jar", ".dll", ".so", ".dylib", ".elf", ".sh", ".run", ".appimage", ".deb", ".rpm",
})


def sha256_file(path: str | Path, _chunk: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(_chunk), b""):
            h.update(chunk)
    return h.hexdigest()


def analyze_media(path: str, max_media: int = 50, max_seconds: float = 120,
                  max_entries: int = DEFAULT_MAX_ENTRIES, hash_manifest: bool = False,
                  data_dir: str | Path | None = None,
                  runner: Callable | None = None) -> dict[str, Any]:
    """Probe audio/video files with ffprobe (capped), optionally hash them into a manifest.

    Report-only for anything suspicious: this function never executes, deletes or
    quarantines a file it flags.
    """
    if not str(path or "").strip():
        raise MediaError("path is required", reason="bad_request")
    root = Path(str(path))
    if not root.is_dir():
        raise MediaError(f"path is not a directory: {path}", reason="not_found")
    if int(max_media) < 0:
        raise MediaError("max_media must be >= 0", reason="bad_request")
    _check_caps(max_entries, max_seconds)
    if hash_manifest and not data_dir:
        raise MediaError("hash_manifest requires the plugin data dir",
                         reason="bad_request")
    run = _runner(runner)
    deadline = time.monotonic() + float(max_seconds)
    media_paths: list[Path] = []
    media_total_seen = 0
    suspicious: list[dict[str, Any]] = []
    errors: list[str] = []
    scanned_files = 0
    gen = _walk(str(path), int(max_entries), float(max_seconds))
    truncated = False
    try:
        while True:
            try:
                kind, p, st, _seen = next(gen)
            except StopIteration as stop:
                if stop.value:
                    truncated, walk_errors = stop.value  # type: ignore[misc]
                    errors.extend(walk_errors[:20])
                break
            if kind != "file":
                continue
            scanned_files += 1
            ext = p.suffix.lower()
            executable = bool(getattr(st, "st_mode", 0) & 0o111)
            if ext in SUSPICIOUS_EXTS or executable:
                reasons = []
                if ext in SUSPICIOUS_EXTS:
                    reasons.append("suspicious_extension")
                if executable:
                    reasons.append("executable_bit")
                suspicious.append({"path": str(p), "extension": ext or "(none)",
                                   "executable_bit": executable, "reasons": reasons,
                                   "action": "report_only"})
            if ext in AUDIO_VIDEO_EXTS:
                media_total_seen += 1
                if len(media_paths) < int(max_media):
                    media_paths.append(p)
    finally:
        gen.close()
    media_truncated = media_total_seen > len(media_paths)
    ffprobe_bin = shutil.which("ffprobe") or "ffprobe"
    probed: list[dict[str, Any]] = []
    manifest: list[dict[str, Any]] = []
    total_duration = 0.0
    for p in media_paths:
        if time.monotonic() > deadline:
            truncated = True
            break
        rel = str(p.relative_to(root)) if p.is_relative_to(root) else str(p)
        entry: dict[str, Any] = {"path": str(p), "relative_path": rel,
                                 "size_bytes": p.stat().st_size if p.exists() else None}
        try:
            proc = run([ffprobe_bin, "-v", "error", "-show_entries",
                        "format=duration:stream=codec_type,codec_name,width,height",
                        "-of", "json", str(p)], timeout=30)
            if proc.returncode != 0:
                entry["error"] = f"ffprobe failed ({proc.returncode}): {(proc.stderr or '').strip()}"
            else:
                parsed = parse_ffprobe_json(proc.stdout)
                entry.update(parsed)
                if parsed.get("duration_seconds") is not None:
                    total_duration += float(parsed["duration_seconds"])
        except MediaError as exc:
            entry["error"] = str(exc)
        probed.append(entry)
        if hash_manifest:
            try:
                digest = sha256_file(p)
                entry["sha256"] = digest
                manifest.append({"path": str(p), "relative_path": rel,
                                 "size_bytes": entry.get("size_bytes"), "sha256": digest,
                                 "duration_seconds": entry.get("duration_seconds")})
            except OSError as exc:
                entry["hash_error"] = str(exc)
    manifest_path: str | None = None
    duplicates: list[dict[str, Any]] = []
    if hash_manifest:
        groups: dict[str, list[str]] = {}
        for m in manifest:
            groups.setdefault(m["sha256"], []).append(m["relative_path"])
        duplicates = [{"sha256": sha, "count": len(paths), "paths": paths}
                      for sha, paths in sorted(groups.items()) if len(paths) > 1]
        mdir = Path(str(data_dir)) / "manifests"
        mdir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        mpath = mdir / f"manifest-{stamp}.json"
        payload = {"created_at": datetime.now(timezone.utc).isoformat(),
                   "root": str(path), "count": len(manifest), "files": manifest,
                   "duplicates": duplicates}
        mpath.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        manifest_path = str(mpath)
    return {"path": str(path), "scanned_files": scanned_files,
            "media_count": len(probed), "media_total_seen": media_total_seen,
            "media_truncated": media_truncated, "media": probed,
            "total_duration_seconds": total_duration if probed else None,
            "suspicious": suspicious, "suspicious_count": len(suspicious),
            "hashed_count": len(manifest), "duplicates": duplicates,
            "duplicate_group_count": len(duplicates),
            "manifest_path": manifest_path, "manifest_count": len(manifest) if hash_manifest else 0,
            "truncated": truncated, "errors": errors}


# ---------------------------------------------------------------- status

def tool_status(settings: dict[str, Any] | None = None,
                which: Callable[[str], str | None] | None = None,
                platform: str | None = None) -> dict[str, Any]:
    find = which or shutil.which
    plat = platform or platform_name()
    names = ["lsblk", "diskutil", "udisksctl", "mount", "umount", "sync", "sysctl",
             "disklabel", "dkctl", "ffprobe", "ffmpeg"]
    tools = {n: find(n) for n in names}
    helpers: dict[str, Any] = {}
    for fstype in ("msdos", "msdosfs", "exfatfs", "exfat", "ntfs", "ext2fs", "udf", "cd9660"):
        candidates = [f"/sbin/mount_{fstype}", f"/usr/sbin/mount_{fstype}"]
        helpers[fstype] = (find(f"mount_{fstype}")
                           or next((c for c in candidates if Path(c).exists()), None))
    auto = False
    if settings is not None:
        try:
            auto = bool(settings.get("auto_analyze_on_mount", False))
        except AttributeError:
            auto = False
    return {"platform": plat, "sys_platform": sys.platform, "tools": tools,
            "mount_helpers": helpers, "auto_analyze_on_mount": auto,
            "denied_mountpoints": sorted(denied_mountpoints()),
            "data_dir_hint": "manifests are written under the plugin data dir only"}
