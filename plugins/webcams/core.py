"""UVC/USB webcam discovery, probing and capture for the webcams plugin.

Everything external goes through the module-level ``run(argv, timeout=...)``
helper (argv lists only, never ``shell=True``) so tests can substitute a fake
runner and never touch a real camera. Parsers are pure functions of captured
text. Capture happens only when a tool is called explicitly; frames/clips are
written under the plugin data directory and recorded in ``captures.json``.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

DEFAULTS = {"ffmpeg_path": "ffmpeg", "capture_timeout_seconds": 20, "sources": []}
MAX_CLIP_SECONDS = 60


class WebcamError(RuntimeError):
    def __init__(self, message: str, *, reason: str = "error") -> None:
        super().__init__(message)
        self.reason = reason


def run(argv: list[str], timeout: float = 15) -> subprocess.CompletedProcess:
    """Run one external command as an argv list (no shell). Tests replace this."""
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout)


def _which(name: str) -> str | None:
    return shutil.which(name)


def _video_nodes() -> list[str]:
    nodes: list[str] = []
    for pattern in ("/dev/video*", "/dev/uvideo*"):
        nodes.extend(sorted(str(p) for p in Path("/dev").glob(Path(pattern).name)))
    return sorted(set(nodes))


def iso(ts: float | int | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(float(ts), UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# --------------------------------------------------------------------------
# Pure parsers (fixture-tested)
# --------------------------------------------------------------------------


def parse_ffmpeg_version(text: str) -> str:
    for line in (text or "").splitlines():
        line = line.strip()
        if line.startswith("ffmpeg version"):
            return line.split()[2] if len(line.split()) > 2 else "unknown"
    return "unknown"


def parse_ffmpeg_devices(text: str) -> list[dict[str, Any]]:
    """Parse ``ffmpeg -devices`` output into [{name, demuxing, muxing, description}]."""
    out: list[dict[str, Any]] = []
    for line in (text or "").splitlines():
        # Real layout: " D  name  desc" / " DE name  desc" — flag column is two
        # chars wide and the unused slot is a space, not a '.'.
        m = re.match(r"^\s*([DE.][DE.\s])\s+(\S+)\s+(.*\S)\s*$", line)
        if not m:
            continue
        flags, name, desc = m.group(1).replace(" ", "."), m.group(2), m.group(3)
        if flags == ".." or name in ("---", "="):
            continue
        primary = name.split(",")[0]
        out.append({"name": primary, "aliases": name.split(","), "demuxing": "D" in flags,
                    "muxing": "E" in flags, "description": desc.strip()})
    return out


_AVF_LINE = re.compile(r"\[(\d+)\]\s+(.+?)\s*$")


def _indev_section(line: str) -> str | None:
    low = line.lower()
    if "video devices" in low:
        return "video"
    if "audio devices" in low:
        return "audio"
    return None


def parse_avfoundation_list(text: str) -> list[dict[str, Any]]:
    """Parse ``ffmpeg -f avfoundation -list_devices true -i ""`` stderr."""
    out: list[dict[str, Any]] = []
    section = "video"
    for raw in (text or "").splitlines():
        # Strip the [AVFoundation indev @ 0x...] prefix when present.
        line = re.sub(r"^\[[^\]]*\]\s*", "", raw.strip())
        found = _indev_section(line)
        if found:
            section = found
            continue
        m = _AVF_LINE.match(line)
        if m:
            out.append({"index": int(m.group(1)), "name": m.group(2).strip(),
                        "kind": section, "device": m.group(1)})
    return out


def parse_dshow_list(text: str) -> list[dict[str, Any]]:
    """Parse ``ffmpeg -f dshow -list_devices true -i dummy`` stderr."""
    out: list[dict[str, Any]] = []
    section = "video"
    for raw in (text or "").splitlines():
        line = re.sub(r"^\[[^\]]*\]\s*", "", raw.strip())
        found = _indev_section(line)
        if found:
            section = found
            continue
        m = re.match(r'^"([^"]+)"\s*$', line)
        if m:
            name = m.group(1).strip()
            out.append({"index": None, "name": name, "kind": section,
                        "device": f"video={name}" if section == "video" else name})
    return out


_VIDEO_NODE = re.compile(r"^(/dev/(?:video|uvideo)\d+)\b:?\s*(.*)$")


def parse_v4l2_list_devices(text: str) -> list[dict[str, Any]]:
    """Parse ``v4l2-ctl --list-devices`` (newer header format and older per-node format)."""
    out: list[dict[str, Any]] = []
    seen: dict[str, dict[str, Any]] = {}
    header = ""
    for raw in (text or "").splitlines():
        if not raw.strip():
            continue
        stripped = raw.strip()
        m = _VIDEO_NODE.match(stripped)
        if m:
            if m.group(1) in seen:
                continue
            entry = {"device": m.group(1), "name": (m.group(2).strip(" :") or header),
                     "kind": "video"}
            seen[m.group(1)] = entry
            out.append(entry)
            continue
        if raw[:1] not in (" ", "\t") and not stripped.startswith("/dev/"):
            # Header line such as "Logitech Webcam C920 (usb-...):"
            header = stripped.rstrip(":").strip()
            # Drop a parenthesised bus suffix for a cleaner display name.
            header = re.sub(r"\s*\([^)]*\)\s*$", "", header).strip()
    return out


def parse_v4l2_all(text: str) -> dict[str, Any]:
    """Parse ``v4l2-ctl --all -d /dev/videoN`` into the fields a human needs."""
    info: dict[str, Any] = {}
    patterns = {
        "driver": r"Driver name\s*:\s*(.+?)\s*$",
        "card_type": r"Card type\s*:\s*(.+?)\s*$",
        "bus_info": r"Bus info\s*:\s*(.+?)\s*$",
        "driver_version": r"Driver version\s*:\s*(.+?)\s*$",
        "video_input": r"Video input\s*:\s*(.+?)\s*$",
    }
    for key, pat in patterns.items():
        m = re.search(pat, text or "", re.M)
        if m:
            info[key] = m.group(1).strip()
    m = re.search(r"Width/Height\s*:\s*(\d+)\s*/\s*(\d+)", text or "")
    if m:
        info["width"], info["height"] = int(m.group(1)), int(m.group(2))
    m = re.search(r"Pixel Format\s*:\s*'([^']+)'", text or "")
    if m:
        info["pixel_format"] = m.group(1)
    return info


def parse_ffmpeg_probe(text: str) -> dict[str, Any]:
    """Parse the stderr of ``ffmpeg -i <device>`` (probe-only, exits non-zero)."""
    info: dict[str, Any] = {"streams": []}
    m = re.search(r"Input #\d+,\s*([^,\n]+(?:,[^,\n]+)*?),\s*from '([^']+)'", text or "")
    if m:
        info["input_format"] = m.group(1).strip()
        info["source"] = m.group(2).strip()
    m = re.search(r"Stream #\d+:\d+:\s*(\w+):\s*([^\s(,]+)", text or "")
    streams: list[dict[str, Any]] = []
    for sm in re.finditer(r"Stream #(\d+:\d+):\s*(\w+):\s*([^\s(,]+)([^\n]*)", text or ""):
        entry: dict[str, Any] = {"index": sm.group(1), "codec_type": sm.group(2),
                                 "codec_name": sm.group(3)}
        if sm.group(2) == "Video":
            dim = re.search(r"(\d{2,5})x(\d{2,5})", sm.group(4))
            if dim:
                entry["width"], entry["height"] = int(dim.group(1)), int(dim.group(2))
            fps = re.search(r"(\d+(?:\.\d+)?)\s*fps", sm.group(4))
            if fps:
                entry["fps"] = float(fps.group(1))
        streams.append(entry)
    info["streams"] = streams
    if streams:
        info.setdefault("input_format", info.get("input_format", ""))
    return info


# --------------------------------------------------------------------------
# Validation (device strings are allowlisted; options injection is rejected)
# --------------------------------------------------------------------------

_DEVICE_PATH = re.compile(r"^/dev/(?:video|uvideo)\d{1,3}$")
_DEVICE_INDEX = re.compile(r"^\d{1,4}$")
_DEVICE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.\-()]{0,79}$")
_DSHOW_PREFIX = re.compile(r"^video=([A-Za-z0-9][A-Za-z0-9 _.\-()]{0,79})$")
_SIZE = re.compile(r"^(\d{3,5})x(\d{3,5})$")


_DEVICE_URL = re.compile(
    r"^url:https?://[A-Za-z0-9.\-]+(?::\d{1,5})?(?:/[A-Za-z0-9._~%\-]*)?(?:\?[A-Za-z0-9._~%&=+\-]*)?$"
)


def validate_device(device: str) -> str:
    dev = str(device or "").strip()
    if not dev:
        raise WebcamError("device is required", reason="bad_device")
    if dev.startswith("url:"):
        # Explicit network-stream source (opt-in form, e.g. a host-side MJPEG
        # stream like ustreamer's http://10.0.2.2:8080/stream over QEMU NAT).
        # Raw scheme URLs stay rejected below; only this prefixed form passes.
        if len(dev) > 320 or not _DEVICE_URL.match(dev):
            raise WebcamError(f"unsafe network device string: {device!r}", reason="bad_device")
        parsed = urllib.parse.urlsplit(dev[4:])
        try:
            port = parsed.port
        except ValueError:
            raise WebcamError(f"unsafe network device string: {device!r}", reason="bad_device") from None
        if parsed.username or parsed.password or not parsed.hostname or (port is not None and not (1 <= port <= 65535)):
            raise WebcamError(f"unsafe network device string: {device!r}", reason="bad_device")
        return dev
    if dev.startswith("-") or any(c in dev for c in "\n\r\t;|&$`\"'<>*?~") or "://" in dev:
        raise WebcamError(f"unsafe device string: {device!r}", reason="bad_device")
    if _DEVICE_PATH.match(dev) or _DEVICE_INDEX.match(dev):
        return dev
    m = _DSHOW_PREFIX.match(dev)
    if m:
        return dev
    if "/" in dev or "\\" in dev or "=" in dev or ":" in dev:
        raise WebcamError(f"unsafe device string: {device!r}", reason="bad_device")
    if _DEVICE_NAME.match(dev):
        return dev
    raise WebcamError(f"unsupported device string: {device!r}", reason="bad_device")


def validate_size(size: str | None) -> str | None:
    if size is None or str(size).strip() == "":
        return None
    text = str(size).strip()
    m = _SIZE.match(text)
    if not m:
        raise WebcamError(f"size must look like 1280x720, got {size!r}", reason="bad_size")
    w, h = int(m.group(1)), int(m.group(2))
    if not (16 <= w <= 7680 and 16 <= h <= 7680):
        raise WebcamError(f"size out of range: {size!r}", reason="bad_size")
    return f"{w}x{h}"


def validate_seconds(seconds: Any) -> int:
    try:
        value = int(seconds)
    except (TypeError, ValueError) as exc:
        raise WebcamError("seconds must be an integer", reason="bad_duration") from exc
    if not (1 <= value <= MAX_CLIP_SECONDS):
        raise WebcamError(f"clip length must be 1-{MAX_CLIP_SECONDS} seconds, got {value}",
                          reason="bad_duration")
    return value


def validate_ffmpeg_path(value: Any) -> str:
    text = str(value or "ffmpeg").strip()
    if not text or text.startswith("-") or any(c in text for c in " \t\n;|&$`\"'"):
        raise WebcamError(f"unsafe ffmpeg_path setting: {value!r}", reason="bad_setting")
    return text


def slugify_device(device: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", str(device).lower()).strip("-")
    return slug or "cam"


# --------------------------------------------------------------------------
# Platform / ffmpeg argv construction (pure)
# --------------------------------------------------------------------------


def platform_family(platform_str: str | None = None) -> dict[str, str]:
    plat = (platform_str if platform_str is not None else sys.platform).lower()
    if plat.startswith("darwin"):
        return {"os": "macos", "backend": "avfoundation"}
    if plat.startswith("win"):
        return {"os": "windows", "backend": "dshow"}
    if plat.startswith("linux"):
        return {"os": "linux", "backend": "video4linux2"}
    if plat.startswith(("netbsd", "freebsd", "openbsd", "dragonfly")):
        return {"os": plat.rstrip("0123456789."), "backend": "video4linux2"}
    return {"os": plat or "unknown", "backend": "video4linux2"}


def input_args(device: str, size: str | None = None, *,
               platform_str: str | None = None) -> list[str]:
    """ffmpeg input argv for one device on this platform family."""
    dev = validate_device(device)
    if dev.startswith("url:"):
        # Network stream (e.g. ustreamer MJPEG over QEMU NAT): ffmpeg probes
        # the container itself; size is the stream's native resolution.
        return ["-i", dev[4:]]
    fam = platform_family(platform_str)
    backend = fam["backend"]
    opts: list[str] = []
    if validate_size(size):
        opts += ["-video_size", validate_size(size)]
    if backend == "avfoundation":
        return ["-f", "avfoundation", *opts, "-i", dev]
    if backend == "dshow":
        name = dev if dev.startswith("video=") else f"video={dev}"
        return ["-f", "dshow", *opts, "-i", name]
    # video4linux2 (Linux and the BSDs with an ffmpeg v4l2 build)
    return ["-f", "video4linux2", *opts, "-i", dev]


def build_snapshot_command(ffmpeg: str, device: str, out_path: Any,
                           size: str | None = None, *,
                           platform_str: str | None = None) -> list[str]:
    return [ffmpeg, "-y", "-loglevel", "error",
            *input_args(device, size, platform_str=platform_str),
            "-frames:v", "1", "-update", "1", str(out_path)]


def build_clip_command(ffmpeg: str, device: str, out_path: Any, seconds: Any,
                       size: str | None = None, *,
                       platform_str: str | None = None) -> list[str]:
    secs = validate_seconds(seconds)
    return [ffmpeg, "-y", "-loglevel", "error",
            *input_args(device, size, platform_str=platform_str),
            "-t", str(secs), "-c:v", "libx264", "-pix_fmt", "yuv420p", str(out_path)]


# --------------------------------------------------------------------------
# Service
# --------------------------------------------------------------------------


class WebcamService:
    def __init__(self, services: Any, *, runner=None, clock=None,
                 platform_str: str | None = None) -> None:
        self._services = services
        self._runner = runner if runner is not None else run
        self._clock = clock or time.time
        self._platform_str = platform_str
        data_dir = getattr(services, "data_dir", None)
        if not data_dir:
            home = getattr(services, "profile_home", None) or (Path.home() / ".hermes")
            data_dir = Path(home) / "plugin-data" / "webcams"
        self.data_dir = Path(data_dir)
        self.captures_dir = self.data_dir / "captures"
        self.clips_dir = self.data_dir / "clips"
        self.captures_dir.mkdir(parents=True, exist_ok=True)
        self.clips_dir.mkdir(parents=True, exist_ok=True)
        self._captures_path = self.data_dir / "captures.json"
        self.family = platform_family(platform_str)

    # -- plumbing ----------------------------------------------------------

    def _setting(self, key: str) -> Any:
        settings = getattr(self._services, "settings", None)
        if settings is None:
            return DEFAULTS.get(key)
        try:
            value = settings.get(key, DEFAULTS.get(key))
        except Exception:
            return DEFAULTS.get(key)
        return DEFAULTS.get(key) if value is None else value

    def ffmpeg_path(self) -> str:
        return validate_ffmpeg_path(self._setting("ffmpeg_path"))

    def _exec(self, argv: list[str], timeout: float) -> subprocess.CompletedProcess:
        try:
            return self._runner(argv, timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            raise WebcamError(f"command timed out: {argv[0]}", reason="timeout") from exc
        except OSError as exc:
            raise WebcamError(f"command failed to start: {argv[0]}: {exc.strerror or exc}",
                              reason="runner_failed") from exc

    def _capture_timeout(self) -> int:
        try:
            return max(1, min(int(self._setting("capture_timeout_seconds") or 20), 300))
        except (TypeError, ValueError):
            return 20

    def _record(self, entry: dict[str, Any]) -> None:
        rows = self._last_captures(limit=200)
        rows.append(entry)
        rows = rows[-50:]
        try:
            self._captures_path.write_text(json.dumps(rows, indent=2), encoding="utf-8")
        except OSError:
            pass  # recording is bookkeeping; the capture itself already succeeded

    def _last_captures(self, limit: int = 10) -> list[dict[str, Any]]:
        try:
            rows = json.loads(self._captures_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        if not isinstance(rows, list):
            return []
        return rows[-limit:]

    def _unique_path(self, directory: Path, stem: str, suffix: str) -> Path:
        candidate = directory / f"{stem}{suffix}"
        n = 2
        while candidate.exists():
            candidate = directory / f"{stem}-{n}{suffix}"
            n += 1
        return candidate

    def _stamp(self) -> str:
        return datetime.fromtimestamp(float(self._clock()), UTC).strftime("%Y%m%dT%H%M%SZ")

    # -- discovery ---------------------------------------------------------

    def list_devices(self) -> dict[str, Any]:
        ffmpeg = self.ffmpeg_path()
        ffmpeg_bin = _which(ffmpeg)
        fam = self.family
        devices: list[dict[str, Any]] = []
        backends: list[dict[str, Any]] = []
        notes: list[str] = []
        if ffmpeg_bin:
            proc = self._exec([ffmpeg, "-hide_banner", "-devices"], timeout=10)
            backends = parse_ffmpeg_devices((proc.stdout or "") + (proc.stderr or ""))
            backend_name = fam["backend"]
            if backend_name == "avfoundation":
                proc = self._exec([ffmpeg, "-hide_banner", "-f", "avfoundation",
                                   "-list_devices", "true", "-i", ""], timeout=10)
                for entry in parse_avfoundation_list((proc.stderr or "") + (proc.stdout or "")):
                    entry = dict(entry, backend="avfoundation")
                    devices.append(entry)
            elif backend_name == "dshow":
                proc = self._exec([ffmpeg, "-hide_banner", "-f", "dshow",
                                   "-list_devices", "true", "-i", "dummy"], timeout=10)
                for entry in parse_dshow_list((proc.stderr or "") + (proc.stdout or "")):
                    entry = dict(entry, backend="dshow")
                    devices.append(entry)
        else:
            notes.append(f"ffmpeg not found ({ffmpeg!r}); listing local video nodes only")

        if fam["backend"] == "video4linux2":
            v4l2 = _which("v4l2-ctl")
            named: dict[str, dict[str, Any]] = {}
            if v4l2:
                try:
                    proc = self._exec([v4l2, "--list-devices"], timeout=10)
                    for entry in parse_v4l2_list_devices(proc.stdout or ""):
                        named[entry["device"]] = dict(entry, backend="video4linux2")
                except WebcamError:
                    notes.append("v4l2-ctl --list-devices failed; showing raw /dev nodes")
            for node in _video_nodes():
                if node in named:
                    devices.append(named[node])
                else:
                    devices.append({"device": node, "name": "", "kind": "video",
                                    "backend": "video4linux2"})
            # Media controllers reported by v4l2-ctl but without a video node.
            for node, entry in named.items():
                if entry not in devices:
                    devices.append(entry)
        # Configured network streams (e.g. ustreamer on the QEMU host at
        # 10.0.2.2:8080) appear alongside local nodes; each entry is a full
        # `url:` device string usable directly with info/snapshot/clip.
        configured = self._setting("sources") or []
        if isinstance(configured, list):
            for source in configured:
                try:
                    validated = validate_device(str(source))
                except WebcamError:
                    notes.append(f"ignored invalid sources setting entry: {source!r}")
                    continue
                if validated.startswith("url:"):
                    devices.append({"device": validated, "name": "network stream",
                                    "kind": "video", "backend": "network"})
        return {"ok": True, "ffmpeg_present": bool(ffmpeg_bin), "ffmpeg_path": ffmpeg,
                "platform": fam["os"], "backend": fam["backend"],
                "backend_available": any(b["name"] == fam["backend"] and b["demuxing"]
                                         for b in backends),
                "backends": backends, "devices": devices, "count": len(devices),
                "notes": notes}

    # -- info --------------------------------------------------------------

    def info(self, device: str) -> dict[str, Any]:
        dev = validate_device(device)
        ffmpeg = self.ffmpeg_path()
        if not _which(ffmpeg):
            raise WebcamError(f"ffmpeg not found: {ffmpeg!r}", reason="ffmpeg_missing")
        result: dict[str, Any] = {"ok": True, "device": dev, "platform": self.family["os"],
                                  "backend": "network" if dev.startswith("url:") else self.family["backend"]}
        v4l2 = _which("v4l2-ctl")
        if v4l2 and _DEVICE_PATH.match(dev):
            proc = self._exec([v4l2, "--all", "-d", dev], timeout=10)
            parsed = parse_v4l2_all(proc.stdout or "")
            if parsed:
                result.update(parsed)
                result["source_tool"] = "v4l2-ctl --all"
                return result
        argv = [ffmpeg, "-hide_banner", *input_args(dev, platform_str=self._platform_str)]
        proc = self._exec(argv, timeout=15)
        parsed = parse_ffmpeg_probe((proc.stderr or "") + (proc.stdout or ""))
        result.update({k: v for k, v in parsed.items() if v})
        result["source_tool"] = "ffmpeg -i probe"
        if not result.get("streams"):
            tail = ((proc.stderr or "").strip().splitlines() or ["no stream information"])[-1]
            result["notes"] = [f"probe found no streams: {tail.strip()[:200]}"]
        return result

    # -- capture -----------------------------------------------------------

    def snapshot(self, device: str, size: str | None = None) -> dict[str, Any]:
        dev = validate_device(device)
        size = validate_size(size)
        ffmpeg = self.ffmpeg_path()
        if not _which(ffmpeg):
            raise WebcamError(f"ffmpeg not found: {ffmpeg!r}", reason="ffmpeg_missing")
        out = self._unique_path(self.captures_dir,
                                f"{slugify_device(dev)}-{self._stamp()}", ".png")
        argv = build_snapshot_command(ffmpeg, dev, out, size, platform_str=self._platform_str)
        proc = self._exec(argv, timeout=self._capture_timeout())
        if proc.returncode != 0 or not out.is_file() or not out.stat().st_size:
            detail = ((proc.stderr or "").strip().splitlines() or ["ffmpeg error"])[-1]
            out.unlink(missing_ok=True)
            raise WebcamError(f"snapshot failed: {detail.strip()[:300]}", reason="capture_failed")
        entry = {"kind": "snapshot", "device": dev, "path": str(out),
                 "at": iso(self._clock()), "size_bytes": out.stat().st_size,
                 "requested_size": size}
        self._record(entry)
        return {"ok": True, **entry}

    def clip(self, device: str, seconds: Any = 5, size: str | None = None) -> dict[str, Any]:
        dev = validate_device(device)
        secs = validate_seconds(seconds)
        size = validate_size(size)
        ffmpeg = self.ffmpeg_path()
        if not _which(ffmpeg):
            raise WebcamError(f"ffmpeg not found: {ffmpeg!r}", reason="ffmpeg_missing")
        out = self._unique_path(self.clips_dir,
                                f"{slugify_device(dev)}-{self._stamp()}", ".mp4")
        argv = build_clip_command(ffmpeg, dev, out, secs, size, platform_str=self._platform_str)
        proc = self._exec(argv, timeout=secs + self._capture_timeout() + 30)
        if proc.returncode != 0 or not out.is_file() or not out.stat().st_size:
            detail = ((proc.stderr or "").strip().splitlines() or ["ffmpeg error"])[-1]
            out.unlink(missing_ok=True)
            raise WebcamError(f"clip failed: {detail.strip()[:300]}", reason="capture_failed")
        entry = {"kind": "clip", "device": dev, "path": str(out),
                 "at": iso(self._clock()), "size_bytes": out.stat().st_size,
                 "seconds": secs, "requested_size": size}
        self._record(entry)
        return {"ok": True, **entry}

    # -- status ------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        ffmpeg = self.ffmpeg_path()
        ffmpeg_bin = _which(ffmpeg)
        version = None
        backends: list[dict[str, Any]] = []
        if ffmpeg_bin:
            proc = self._exec([ffmpeg, "-hide_banner", "-version"], timeout=10)
            version = parse_ffmpeg_version(proc.stdout or "")
            proc = self._exec([ffmpeg, "-hide_banner", "-devices"], timeout=10)
            backends = parse_ffmpeg_devices((proc.stdout or "") + (proc.stderr or ""))
        nodes = _video_nodes() if self.family["backend"] == "video4linux2" else []
        backend_present = any(b["name"] == self.family["backend"] and b["demuxing"]
                              for b in backends)
        return {"ok": True, "ffmpeg_present": bool(ffmpeg_bin), "ffmpeg_path": ffmpeg,
                "ffmpeg_version": version, "platform": self.family["os"],
                "backend": self.family["backend"], "backend_available": backend_present,
                "devices_found": len(nodes) if nodes else None,
                "video_nodes": nodes,
                "v4l2_ctl_present": bool(_which("v4l2-ctl")),
                "last_captures": list(reversed(self._last_captures(limit=10))),
                "data_dir": str(self.data_dir), "captures_dir": str(self.captures_dir),
                "clips_dir": str(self.clips_dir)}
