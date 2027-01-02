"""USB phone support for Eva — fixed-template adb / libimobiledevice wrappers.

Safety model (the whole point of this module):

* Every external command is built from a fixed argv template in this file.
  Callers supply only validated data (a device serial, a device path, a local
  destination). There is deliberately NO parameter anywhere that accepts an
  arbitrary shell string or an arbitrary adb subcommand.
* ``run()`` is the single subprocess entry point and always uses ``shell=False``
  with an argv list (never a shell). Tests replace ``run`` (and ``which``) on this module with a
  simulator, so the full plugin logic runs offline against fake devices.
* Device content only moves on explicit calls: ``pull`` requires
  ``confirm=true`` and ``screenshot`` goes to the plugin data directory.
* Missing host tools degrade to a clear ``PhoneError`` carrying a per-OS
  install hint — never a traceback.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from hermes_sdk import Services

# The single runner. Tests monkeypatch ``run`` (and ``which``) on this module
# object, so keep every subprocess call going through these two names.
which = shutil.which


def run(argv: list[str], timeout: float = 30.0) -> subprocess.CompletedProcess:
    """Run one fixed-template command. Never a shell string, never via a shell."""
    return subprocess.run(list(argv), shell=False, capture_output=True,
                          timeout=timeout, check=False)


class PhoneError(RuntimeError):
    """An expected failure reported to the model or CLI."""

    def __init__(self, message: str, *, reason: str = "error") -> None:
        super().__init__(message)
        self.reason = reason


BINARIES = ("adb", "idevice_id", "ideviceinfo", "ifuse", "scrcpy", "gphoto2", "mtp-detect")

GETPROP_FIELDS = (
    ("manufacturer", "ro.product.manufacturer"),
    ("model", "ro.product.model"),
    ("device", "ro.product.device"),
    ("android_version", "ro.build.version.release"),
    ("sdk", "ro.build.version.sdk"),
    ("build_id", "ro.build.id"),
)

MAX_ENTRIES_HARD_CAP = 500
DEFAULT_MAX_ENTRIES = 200
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"

_SERIAL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:\-]{0,127}$")
_DEVICE_PATH_RE = re.compile(r"^/[A-Za-z0-9._+\-/]*$")


def install_hint(tool: str) -> str:
    """Per-OS install hint for a missing host tool (short, no commands run)."""
    plat = sys.platform
    if tool == "adb":
        if plat.startswith("netbsd"):
            return "NetBSD (pkgsrc): pkgin install android-tools-adb"
        if plat.startswith("freebsd"):
            return "FreeBSD: pkg install android-tools (Adamantium: use the app catalog if listed)"
        if plat == "darwin":
            return "macOS: brew install android-platform-tools"
        if plat.startswith("win"):
            return "Windows: download the Android SDK Platform-Tools and add adb to PATH"
        return "Linux: install Android SDK Platform-Tools (e.g. apt install android-tools-adb)"
    if tool in ("idevice_id", "ideviceinfo", "ifuse"):
        if plat.startswith("netbsd"):
            return "NetBSD (pkgsrc): pkgin install libimobiledevice"
        if plat.startswith("freebsd"):
            return "FreeBSD: pkg install libimobiledevice"
        if plat == "darwin":
            return "macOS: brew install libimobiledevice"
        if plat.startswith("win"):
            return "Windows: install libimobiledevice (e.g. via MSYS2: pacman -S mingw-w64-x86_64-libimobiledevice)"
        return "Linux: install libimobiledevice (e.g. apt install libimobiledevice-utils)"
    if tool == "scrcpy":
        return "Install scrcpy from your OS package manager or https://github.com/Genymobile/scrcpy releases"
    if tool == "gphoto2":
        if plat.startswith("netbsd"):
            return "NetBSD (pkgsrc): pkgin install gphoto2"
        return "Install gphoto2 from your OS package manager"
    if tool == "mtp-detect":
        return "Install libmtp (provides mtp-detect) from your OS package manager"
    return f"Install {tool} from your OS package manager"


def _setting(services: Services, key: str, default: Any) -> Any:
    try:
        return services.settings.get(key, default)
    except Exception:
        return default


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def _text(cp: subprocess.CompletedProcess) -> str:
    out = cp.stdout or b""
    return out.decode("utf-8", "replace") if isinstance(out, (bytes, bytearray)) else str(out)


def _stderr_line(cp: subprocess.CompletedProcess) -> str:
    err = cp.stderr or b""
    text = err.decode("utf-8", "replace") if isinstance(err, (bytes, bytearray)) else str(err)
    for line in text.splitlines():
        if line.strip():
            return line.strip()[:300]
    return _text(cp).strip().splitlines()[0][:300] if _text(cp).strip() else "no output"


def _exec(argv: list[str], timeout: float = 30.0) -> subprocess.CompletedProcess:
    try:
        return run([str(a) for a in argv], timeout=timeout)
    except FileNotFoundError as exc:
        tool = Path(str(argv[0])).name
        raise PhoneError(
            f"{tool} is not installed or not on PATH. Install hint: {install_hint(tool)}",
            reason="tool_missing") from exc
    except subprocess.TimeoutExpired as exc:
        raise PhoneError(
            f"command timed out after {timeout:.0f}s: {argv[0]} (is the phone connected and unlocked?)",
            reason="timeout") from exc


def _require_tool(name: str) -> str:
    path = which(name)
    if not path:
        raise PhoneError(
            f"{name} is not installed on this host. Install hint: {install_hint(name)}",
            reason="tool_missing")
    return path


# --------------------------------------------------------------------------- #
# Validation
# --------------------------------------------------------------------------- #

def validate_serial(serial: Any) -> str | None:
    if serial is None or serial == "":
        return None
    text = str(serial).strip()
    if not _SERIAL_RE.match(text):
        raise PhoneError(
            f"invalid device serial {serial!r}: use only letters, digits and . _ : - "
            f"(no spaces, shell metacharacters, or a leading '-')",
            reason="bad_serial")
    return text


def validate_device_path(path: Any, *, field: str = "device path") -> str:
    """Validate (and lightly normalise) an on-device path.

    Device paths are passed to the device shell inside a fixed argv template,
    but we still reject anything that could be reinterpreted there: absolute
    paths only, a strict character whitelist, and no ``..`` segments.
    """
    if path is None:
        raise PhoneError(f"{field} is required", reason="bad_path")
    text = str(path)
    if not text or len(text) > 1024:
        raise PhoneError(f"{field} {path!r} is empty or too long", reason="bad_path")
    if any(ord(ch) < 32 for ch in text):
        raise PhoneError(f"{field} {path!r} contains control characters", reason="bad_path")
    if not _DEVICE_PATH_RE.match(text):
        raise PhoneError(
            f"{field} {path!r} is not allowed: absolute paths with letters, digits and "
            f"._+-/ only (no spaces or shell metacharacters)",
            reason="bad_path")
    parts = [seg for seg in text.split("/") if seg]
    if ".." in parts:
        raise PhoneError(f"{field} {path!r} must not contain '..' segments", reason="bad_path")
    if not parts:
        return "/"
    return "/" + "/".join(parts)


def _is_within(candidate: Path, root: Path) -> bool:
    return candidate == root or root in candidate.parents


def _data_dir(services: Services) -> Path:
    return Path(services.data_dir)


def _profile_home(services: Services) -> Path | None:
    try:
        home = services.profile_home
    except Exception:
        return None
    return Path(home) if home else None


def resolve_local_dest(services: Services, local_path: Any, *, default_name: str) -> Path:
    """Resolve a local pull destination inside allowed roots.

    Allowed roots are the plugin data dir and the profile home ($HERMES_HOME),
    unless the ``allow_external_destinations`` setting is explicitly enabled.
    Relative paths land under ``<data_dir>/pulls/``.
    """
    data_dir = _data_dir(services)
    if local_path:
        raw = Path(str(local_path)).expanduser()
        candidate = raw if raw.is_absolute() else data_dir / "pulls" / raw
    else:
        candidate = data_dir / "pulls" / default_name
    candidate = candidate.resolve()
    roots = [data_dir.resolve()]
    home = _profile_home(services)
    if home is not None:
        roots.append(home.resolve())
    if not _truthy(_setting(services, "allow_external_destinations", False)):
        if not any(_is_within(candidate, root) for root in roots):
            raise PhoneError(
                f"local destination {candidate} is outside the plugin data dir and the "
                f"profile home; refusing. Set the allow_external_destinations setting to "
                f"true to allow arbitrary local destinations.",
                reason="dest_outside_allowed_roots")
    return candidate


# --------------------------------------------------------------------------- #
# Parsers (pure functions over captured tool output)
# --------------------------------------------------------------------------- #

def parse_adb_devices(text: str) -> list[dict[str, Any]]:
    """Parse ``adb devices -l`` output into phone dicts."""
    out: list[dict[str, Any]] = []
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("List of devices") or line.startswith("*"):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        serial, state = parts[0], parts[1]
        extra: dict[str, str] = {}
        for tok in parts[2:]:
            if ":" in tok:
                key, value = tok.split(":", 1)
                extra[key] = value
        entry: dict[str, Any] = {"serial": serial, "platform": "android", "state": state}
        for key in ("model", "product", "device"):
            if extra.get(key):
                entry[key] = extra[key]
        if extra.get("transport_id"):
            entry["transport_id"] = extra["transport_id"]
        out.append(entry)
    return out


def parse_idevice_id(text: str) -> list[str]:
    """Parse ``idevice_id -l`` output (one UDID per line)."""
    return [line.strip() for line in (text or "").splitlines() if line.strip()]


def parse_ideviceinfo(text: str) -> dict[str, str]:
    """Parse ``ideviceinfo`` output (``Key: Value`` lines)."""
    out: dict[str, str] = {}
    for raw in (text or "").splitlines():
        if ":" not in raw:
            continue
        key, _, value = raw.partition(":")
        key = key.strip()
        if key:
            out[key] = value.strip()
    return out


def parse_getprop(text: str) -> str | None:
    """First line of a ``getprop`` reply, or None when empty."""
    for line in (text or "").splitlines():
        if line.strip():
            return line.strip()
    return None


def parse_ls_output(text: str, limit: int) -> tuple[list[str], bool]:
    """Parse ``ls -1`` output into (entries, truncated) under a hard cap."""
    lines = [line for line in (text or "").splitlines() if line != ""]
    truncated = len(lines) > limit
    return lines[:limit], truncated


# --------------------------------------------------------------------------- #
# Device discovery / resolution
# --------------------------------------------------------------------------- #

def _adb_argv(adb_path: str, serial: str | None, *rest: str) -> list[str]:
    argv = [adb_path]
    if serial:
        argv += ["-s", serial]
    argv += list(rest)
    return argv


def _collect_adb_phones(services: Services) -> list[dict[str, Any]]:
    adb_path = _require_tool("adb")
    cp = _exec(_adb_argv(adb_path, None, "devices", "-l"), timeout=15)
    if cp.returncode != 0:
        raise PhoneError(f"adb devices -l failed: {_stderr_line(cp)}", reason="adb_error")
    return parse_adb_devices(_text(cp))


def _collect_ios_phones(services: Services) -> list[dict[str, Any]]:
    tool = _require_tool("idevice_id")
    cp = _exec([tool, "-l"], timeout=15)
    if cp.returncode != 0:
        raise PhoneError(f"idevice_id -l failed: {_stderr_line(cp)}", reason="idevice_error")
    return [{"serial": udid, "platform": "ios", "state": "listed"}
            for udid in parse_idevice_id(_text(cp))]


def list_phones(services: Services) -> dict[str, Any]:
    """List USB phones via adb and/or libimobiledevice; degrade gracefully."""
    phones: list[dict[str, Any]] = []
    notes: list[str] = []
    has_adb = bool(which("adb"))
    has_ios = bool(which("idevice_id"))
    if has_adb:
        try:
            phones += _collect_adb_phones(services)
        except PhoneError as exc:
            notes.append(str(exc))
    if has_ios:
        try:
            phones += _collect_ios_phones(services)
        except PhoneError as exc:
            notes.append(str(exc))
    if not has_adb and not has_ios:
        raise PhoneError(
            "No phone tools are installed on this host (both adb and idevice_id are missing). "
            f"adb — {install_hint('adb')}; idevice_id — {install_hint('idevice_id')}.",
            reason="tool_missing")
    for phone in phones:
        if phone.get("platform") == "android" and phone.get("state") == "unauthorized":
            notes.append(
                f"phone {phone.get('serial')} is unauthorized: unlock the phone and tap "
                f"'Allow USB debugging' on its screen, then list again.")
        elif phone.get("platform") == "android" and phone.get("state") == "offline":
            notes.append(
                f"phone {phone.get('serial')} is offline: replug the USB cable / reconnect adb.")
    return {"count": len(phones), "phones": phones,
            "tools": {"adb": has_adb, "idevice_id": has_ios}, "notes": notes}


def _resolve_device(services: Services, serial: str | None,
                    platform: str) -> tuple[str, str | None]:
    """Resolve (platform, serial); platform is 'android' or 'ios' on return."""
    if platform in ("android", "ios"):
        return platform, serial
    phones: list[dict[str, Any]] = []
    errors: list[str] = []
    if which("adb"):
        try:
            phones += _collect_adb_phones(services)
        except PhoneError as exc:
            errors.append(str(exc))
    if which("idevice_id"):
        try:
            phones += _collect_ios_phones(services)
        except PhoneError as exc:
            errors.append(str(exc))
    if not phones:
        detail = ("; ".join(errors) + " ") if errors else ""
        raise PhoneError(
            f"{detail}no USB phone found (unlock the phone, connect USB, and check "
            f"`eva phone status` for tool availability)",
            reason="no_device")
    if serial:
        for phone in phones:
            if phone.get("serial") == serial:
                return str(phone["platform"]), serial
        visible = ", ".join(f"{p.get('serial')} ({p.get('platform')})" for p in phones)
        raise PhoneError(
            f"device {serial!r} not found; visible devices: {visible}",
            reason="device_not_found")
    if len(phones) > 1:
        visible = ", ".join(f"{p.get('serial')} ({p.get('platform')})" for p in phones)
        raise PhoneError(
            f"multiple phones are connected ({visible}); pass the serial of the one you mean",
            reason="ambiguous_device")
    return str(phones[0]["platform"]), str(phones[0]["serial"])


def _effective_limit(services: Services, limit: Any) -> int:
    try:
        setting_cap = int(_setting(services, "max_file_entries", DEFAULT_MAX_ENTRIES))
    except (TypeError, ValueError):
        setting_cap = DEFAULT_MAX_ENTRIES
    setting_cap = max(1, min(setting_cap, MAX_ENTRIES_HARD_CAP))
    requested = setting_cap if limit is None else int(limit)
    return max(1, min(requested, setting_cap, MAX_ENTRIES_HARD_CAP))


# --------------------------------------------------------------------------- #
# Operations
# --------------------------------------------------------------------------- #

def phone_info(services: Services, serial: Any = None, platform: str = "auto") -> dict[str, Any]:
    serial = validate_serial(serial)
    plat, resolved = _resolve_device(services, serial, platform or "auto")
    if plat == "ios":
        tool = _require_tool("ideviceinfo")
        argv = [tool] + (["-u", resolved] if resolved else [])
        cp = _exec(argv, timeout=15)
        if cp.returncode != 0:
            raise PhoneError(f"ideviceinfo failed: {_stderr_line(cp)}", reason="idevice_error")
        info = parse_ideviceinfo(_text(cp))
        return {"platform": "ios", "serial": resolved,
                "device_name": info.get("DeviceName"),
                "product_type": info.get("ProductType"),
                "ios_version": info.get("ProductVersion"),
                "build": info.get("BuildVersion")}
    adb_path = _require_tool("adb")
    result: dict[str, Any] = {"platform": "android", "serial": resolved}
    for field, prop in GETPROP_FIELDS:
        cp = _exec(_adb_argv(adb_path, resolved, "shell", "getprop", prop), timeout=15)
        if cp.returncode != 0:
            raise PhoneError(
                f"adb shell getprop {prop} failed: {_stderr_line(cp)}", reason="adb_error")
        result[field] = parse_getprop(_text(cp))
    return result


def phone_files(services: Services, path: Any = "/sdcard", serial: Any = None,
                limit: Any = None, platform: str = "auto") -> dict[str, Any]:
    cleaned = validate_device_path(path)
    effective = _effective_limit(services, limit)
    serial = validate_serial(serial)
    plat, resolved = _resolve_device(services, serial, platform or "auto")
    if plat == "ios":
        raise PhoneError(
            "phone_files supports Android only (adb shell ls); an iOS device exposes no "
            "shell listing over usbmuxd. Use the MTP/PTP fallback manually (see the plugin "
            "README) — this plugin never mounts or pairs an iOS device itself.",
            reason="unsupported_platform")
    adb_path = _require_tool("adb")
    cp = _exec(_adb_argv(adb_path, resolved, "shell", "ls", "-1", "--", cleaned), timeout=30)
    if cp.returncode != 0:
        raise PhoneError(f"adb shell ls {cleaned} failed: {_stderr_line(cp)}", reason="adb_error")
    entries, truncated = parse_ls_output(_text(cp), effective)
    return {"platform": "android", "serial": resolved, "path": cleaned,
            "count": len(entries), "entries": entries, "truncated": truncated,
            "limit": effective}


def phone_pull(services: Services, device_path: Any, local_path: Any = None,
               serial: Any = None, confirm: bool = False,
               platform: str = "auto") -> dict[str, Any]:
    cleaned = validate_device_path(device_path, field="device path")
    serial = validate_serial(serial)
    if not confirm:
        raise PhoneError(
            "phone_pull requires confirm=true: pulling copies device content to this "
            "host, so it only runs on an explicit, confirmed call.",
            reason="confirmation_required")
    base = Path(cleaned).name or "phone-file"
    dest = resolve_local_dest(services, local_path, default_name=base)
    plat, resolved = _resolve_device(services, serial, platform or "auto")
    if plat == "ios":
        raise PhoneError(
            "phone_pull supports Android only (adb pull); pulling from iOS over usbmuxd "
            "would need an AFC mount (ifuse), which this plugin deliberately does not do. "
            "Use the MTP/PTP fallback manually (see the plugin README).",
            reason="unsupported_platform")
    adb_path = _require_tool("adb")
    final = dest / base if dest.is_dir() else dest
    final.parent.mkdir(parents=True, exist_ok=True)
    cp = _exec(_adb_argv(adb_path, resolved, "pull", cleaned, str(final)), timeout=180)
    if cp.returncode != 0:
        raise PhoneError(f"adb pull {cleaned} failed: {_stderr_line(cp)}", reason="adb_error")
    if not final.exists():
        raise PhoneError(
            f"adb pull reported success but {final} does not exist on this host",
            reason="adb_error")
    size = final.stat().st_size if final.is_file() else None
    return {"platform": "android", "serial": resolved, "device_path": cleaned,
            "local_path": str(final), "size_bytes": size}


def phone_screenshot(services: Services, serial: Any = None,
                     platform: str = "auto") -> dict[str, Any]:
    serial = validate_serial(serial)
    if platform == "ios":
        raise PhoneError(
            "screenshots are not supported for iOS devices by this plugin (libimobiledevice "
            "has no screencap equivalent over usbmuxd without a jailbreak / extra services).",
            reason="unsupported_platform")
    plat, resolved = _resolve_device(services, serial, platform or "auto")
    if plat == "ios":
        raise PhoneError(
            "screenshots are not supported for iOS devices by this plugin (libimobiledevice "
            "has no screencap equivalent over usbmuxd without a jailbreak / extra services).",
            reason="unsupported_platform")
    adb_path = _require_tool("adb")
    cp = _exec(_adb_argv(adb_path, resolved, "exec-out", "screencap", "-p"), timeout=30)
    if cp.returncode != 0:
        raise PhoneError(f"adb exec-out screencap failed: {_stderr_line(cp)}",
                         reason="adb_error")
    data = cp.stdout or b""
    if not isinstance(data, (bytes, bytearray)) or not bytes(data).startswith(PNG_MAGIC):
        raise PhoneError(
            "screencap did not return a PNG (the device may be locked, asleep, or the "
            "screen may be off — unlock it and try again)",
            reason="screenshot_failed")
    out_dir = _data_dir(services) / "screenshots"
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    target = out_dir / f"screenshot-{stamp}.png"
    counter = 1
    while target.exists():
        target = out_dir / f"screenshot-{stamp}-{counter}.png"
        counter += 1
    target.write_bytes(bytes(data))
    return {"platform": "android", "serial": resolved, "path": str(target),
            "size_bytes": len(data)}


def phone_status(services: Services) -> dict[str, Any]:
    """Availability/versions of the host tools this plugin can use. Never raises."""
    tools: dict[str, Any] = {}
    for name in BINARIES:
        path = which(name)
        version = None
        if path:
            try:
                cp = run([path, "--version"], timeout=5)
                if cp.returncode == 0:
                    for line in _text(cp).splitlines():
                        if line.strip():
                            version = line.strip()[:200]
                            break
            except Exception:
                version = None
        tools[name] = {"available": bool(path), "path": path, "version": version,
                       "install_hint": None if path else install_hint(name)}
    android_ready = bool(which("adb"))
    ios_ready = bool(which("idevice_id") and which("ideviceinfo"))
    return {"platform": sys.platform, "tools": tools,
            "android_ready": android_ready, "ios_ready": ios_ready,
            "ready": android_ready or bool(which("idevice_id"))}
