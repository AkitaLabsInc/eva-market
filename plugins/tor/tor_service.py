"""Tor service: status, start/stop and managed configuration for the system Tor client.

The plugin never runs its own Tor daemon.  It drives the installed service
(NetBSD ``/etc/rc.d/tor``, FreeBSD ``service tor``, Linux systemd where
present) and manages a fragment (``eva-tor.conf``) that the main torrc
includes with ``%include``.  Configuration is rendered from settings, verified
with ``tor --verify-config`` before it is installed, and only restarted when
asked.
"""

from __future__ import annotations

import os
import re
import shutil
import socket
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

TORRC_INCLUDE_NAME = "eva-tor.conf"
_FALLBACK_BIN_DIRS = ("/usr/sbin", "/sbin", "/usr/local/sbin", "/usr/bin", "/bin", "/usr/local/bin")
_CONFIG_DIR_CANDIDATES = ("/usr/pkg/etc/tor", "/usr/local/etc/tor", "/etc/tor")
_COOKIE_CANDIDATES = (
    "/var/run/tor/control_auth_cookie",
    "/run/tor/control_auth_cookie",
    "/var/lib/tor/control_auth_cookie",
    "/var/tor/control_auth_cookie",
    "/var/chroot/tor/control_auth_cookie",  # NetBSD pkgsrc chroot layout
)
_COUNTRY_RE = re.compile(r"^[A-Za-z]{2}$")


class TorError(Exception):
    """A configuration, permission or Tor command problem (user-facing message)."""


# ── process plumbing ────────────────────────────────────────────────────────


def which(binary: str) -> str | None:
    found = shutil.which(binary)
    if found:
        return found
    for directory in _FALLBACK_BIN_DIRS:
        candidate = os.path.join(directory, binary)
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def have(binary: str) -> bool:
    return which(binary) is not None


def run(argv, *, timeout: float = 60.0, input_text: str | None = None):
    if isinstance(argv, str):
        argv = [str(a) for a in argv.split()]
    argv = [str(part) for part in argv]
    resolved = which(argv[0])
    if resolved:
        argv = [resolved, *argv[1:]]
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                              input=input_text, errors="replace")
    except FileNotFoundError as exc:
        raise TorError(f"{argv[0]}: command not found") from exc
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout if isinstance(exc.stdout, str) else (exc.stdout or b"").decode("utf-8", "replace")
        err = exc.stderr if isinstance(exc.stderr, str) else (exc.stderr or b"").decode("utf-8", "replace")
        return subprocess.CompletedProcess(argv, 124, out or "", (err or "") + f"\n[timed out after {timeout:g}s]")


def fail_text(proc) -> str:
    text = (proc.stderr or "").strip() or (proc.stdout or "").strip() or f"exit status {proc.returncode}"
    return " ".join(text.split())[:500]


def must(proc, what: str):
    if proc.returncode != 0:
        raise TorError(f"{what} failed: {fail_text(proc)}")
    return proc


# ── configuration ───────────────────────────────────────────────────────────


@dataclass
class TorConfig:
    socks_port: int = 9050
    control_port: int = 9051
    exit_country: str = ""
    bridges: tuple[str, ...] = field(default_factory=tuple)
    config_dir: str = ""


def _as_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _norm_bridges(raw: Any) -> tuple[str, ...]:
    if isinstance(raw, str):
        items = [line.strip() for line in raw.splitlines()]
    elif isinstance(raw, (list, tuple)):
        items = [str(x).strip() for x in raw]
    else:
        items = []
    out: list[str] = []
    for line in items:
        if not line or line.startswith("#"):
            continue
        if line.lower().startswith("bridge "):
            line = line[7:].strip()
        if line:
            out.append(line)
    return tuple(out)


def read_config(services) -> TorConfig:
    settings = services.settings

    def get(key: str, default=None):
        try:
            value = settings.get(key, default)
        except Exception:
            value = None
        return default if value is None else value

    socks = max(0, min(65535, _as_int(get("socks_port", 9050), 9050)))
    control = max(0, min(65535, _as_int(get("control_port", 9051), 9051)))
    country = str(get("exit_country", "") or "").strip().upper()
    if country and not _COUNTRY_RE.match(country):
        raise TorError(f"exit_country must be a two-letter country code (got {country!r})")
    return TorConfig(
        socks_port=socks,
        control_port=control,
        exit_country=country,
        bridges=_norm_bridges(get("bridges", [])),
        config_dir=str(get("config_dir", "") or "").strip(),
    )


def tor_binary() -> str | None:
    return which("tor")


def config_dir(cfg: TorConfig) -> str:
    if cfg.config_dir:
        return cfg.config_dir.rstrip("/") or cfg.config_dir
    for candidate in _CONFIG_DIR_CANDIDATES:
        if os.path.isfile(os.path.join(candidate, "torrc")):
            return candidate
    for candidate in _CONFIG_DIR_CANDIDATES:
        if os.path.isdir(candidate):
            return candidate
    return _CONFIG_DIR_CANDIDATES[1]


def fragment_path(cfg: TorConfig) -> Path:
    return Path(config_dir(cfg)) / TORRC_INCLUDE_NAME


def torrc_path(cfg: TorConfig) -> Path:
    return Path(config_dir(cfg)) / "torrc"


def render_fragment(cfg: TorConfig) -> str:
    lines = [
        "# Managed by Eva's Tor plugin — regenerated on apply; edit settings instead.",
        f"SocksPort 127.0.0.1:{cfg.socks_port}" if cfg.socks_port else "SocksPort 0",
        "SocksListenAddress 127.0.0.1",
    ]
    if cfg.control_port:
        lines.append(f"ControlPort 127.0.0.1:{cfg.control_port}")
        lines.append("CookieAuthentication 1")
    if cfg.exit_country:
        lines.append(f"ExitNodes {{{cfg.exit_country}}}")
        lines.append("StrictNodes 1")
    for bridge in cfg.bridges:
        lines.append(f"Bridge {bridge}")
    if cfg.bridges:
        lines.append("UseBridges 1")
    return "\n".join(lines) + "\n"


def _atomic_write(path: Path, text: str, mode: int = 0o644) -> None:
    tmp = path.with_name(path.name + ".tmp-eva")
    try:
        with open(tmp, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except OSError as exc:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise TorError(f"could not write {path}: {exc}") from exc


def _ensure_include(torrc: Path, fragment: Path) -> bool:
    """Make sure torrc %includes the fragment; returns True when changed."""
    line = f"%include {fragment}"
    if torrc.is_file():
        try:
            text = torrc.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            raise TorError(f"could not read {torrc}: {exc}") from exc
        if line in text:
            return False
        if not text.endswith("\n"):
            text += "\n"
        _atomic_write(torrc, text + line + "\n", 0o644)
        return True
    parent = torrc.parent
    if not parent.is_dir():
        raise TorError(
            f"Tor config directory does not exist: {parent} — install the tor package first "
            "(its torrc lives there)"
        )
    _atomic_write(torrc, line + "\n", 0o644)
    return True


def verify_fragment(tor_bin: str | None, fragment: Path) -> str | None:
    """Run tor's own config verification; returns a warning string or None."""
    if not tor_bin:
        return "tor binary not found — fragment not verified"
    proc = run([tor_bin, "--defaults-torrc", "/dev/null", "-f", str(fragment), "--verify-config"], timeout=30)
    if proc.returncode != 0:
        raise TorError(f"tor --verify-config rejected the fragment: {fail_text(proc)}")
    return None


def apply_config(services, *, restart: bool = False) -> dict[str, Any]:
    """Render, verify and install the managed fragment; optionally restart Tor."""
    cfg = read_config(services)
    if not tor_binary():
        raise TorError("tor is not installed — install the tor package first (see: eva tor status)")
    directory = Path(config_dir(cfg))
    if not directory.is_dir():
        raise TorError(f"Tor config directory does not exist: {directory} — install the tor package first")
    fragment = fragment_path(cfg)
    torrc = torrc_path(cfg)
    rendered = render_fragment(cfg)
    # Verify a staged copy first: a rejected render must leave the installed
    # fragment (and torrc) exactly as they were.
    staging = fragment.with_name(fragment.name + ".verify-tmp")
    try:
        _atomic_write(staging, rendered)
        warning = verify_fragment(tor_binary(), staging)
        _atomic_write(fragment, rendered)
    finally:
        try:
            staging.unlink(missing_ok=True)
        except OSError:
            pass
    included = _ensure_include(torrc, fragment)
    result: dict[str, Any] = {
        "fragment": str(fragment),
        "torrc": str(torrc),
        "include_added": included,
        "verified": warning is None,
        "exit_country": cfg.exit_country,
        "bridges": len(cfg.bridges),
        "restarted": False,
    }
    if warning:
        result["warning"] = warning
    if restart:
        stop(services)
        start(services)
        result["restarted"] = True
    return result


# ── service control ─────────────────────────────────────────────────────────


def service_argv(action: str) -> list[str] | None:
    """Argv to start/stop/status the system tor service, or None when there is none."""
    verb = {"start": "onestart", "stop": "onestop", "status": "onestatus"}[action]
    if os.path.isfile("/etc/rc.d/tor") and os.access("/etc/rc.d/tor", os.X_OK):
        return ["/etc/rc.d/tor", verb]
    service = which("service")
    if service:
        return [service, "tor", verb]
    systemctl = which("systemctl")
    if systemctl:
        mapped = {"start": "start", "stop": "stop", "status": "is-active"}[action]
        return [systemctl, mapped, "tor"]
    return None


def socks_listening(cfg: TorConfig) -> bool:
    if not cfg.socks_port:
        return False
    try:
        with socket.create_connection(("127.0.0.1", cfg.socks_port), timeout=1.0):
            return True
    except OSError:
        return False


def _wait_listener(cfg: TorConfig, want: bool, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if socks_listening(cfg) == want:
            return True
        time.sleep(0.2)
    return socks_listening(cfg) == want


def start(services) -> dict[str, Any]:
    cfg = read_config(services)
    if socks_listening(cfg):
        return {"started": False, "already_running": True}
    argv = service_argv("start")
    if argv is None:
        raise TorError(
            "no tor service found (no /etc/rc.d/tor, service(8) or systemd unit) — "
            "install the tor package so its rc script exists, then retry"
        )
    proc = run(argv, timeout=60)
    must(proc, "starting tor")
    if not _wait_listener(cfg, True):
        raise TorError("tor service started but nothing is listening on the SOCKS port yet")
    return {"started": True, "already_running": False}


def stop(services) -> dict[str, Any]:
    cfg = read_config(services)
    if not socks_listening(cfg):
        return {"stopped": False, "was_running": False}
    argv = service_argv("stop")
    if argv is None:
        raise TorError("no tor service found to stop (no rc script, service(8) or systemd unit)")
    must(run(argv, timeout=60), "stopping tor")
    if not _wait_listener(cfg, False):
        raise TorError("tor is still listening on the SOCKS port after stop")
    return {"stopped": True, "was_running": True}


# ── control port ────────────────────────────────────────────────────────────


def _cookie_hex(cfg: TorConfig) -> str | None:
    candidates = [Path(config_dir(cfg)) / "control_auth_cookie", *[Path(p) for p in _COOKIE_CANDIDATES]]
    for path in candidates:
        try:
            data = path.read_bytes()
        except OSError:
            continue
        if data:
            return data.hex()
    return None


def _open_control(cfg: TorConfig):
    return socket.create_connection(("127.0.0.1", cfg.control_port), timeout=5.0)


def _control_roundtrip(cfg: TorConfig, commands: list[str]) -> dict[str, str]:
    """Run GETINFO commands over the control port; returns key → value."""
    cookie = _cookie_hex(cfg)
    if not cookie:
        raise TorError(
            "control cookie not found — enable CookieAuthentication (the plugin's apply "
            "setting control_port does this) or set control_port to 0"
        )
    sock = _open_control(cfg)
    try:
        stream = sock.makefile("rwb", buffering=0)
        stream.write(f"AUTHENTICATE {cookie}\r\n".encode())
        reply = stream.readline().decode("utf-8", "replace")
        if not reply.startswith("250"):
            raise TorError(f"control AUTHENTICATE rejected: {reply.strip()[:200]}")
        values: dict[str, str] = {}
        for command in commands:
            stream.write(f"GETINFO {command}\r\n".encode())
            pending_key = ""
            while True:
                line = stream.readline().decode("utf-8", "replace").rstrip("\r\n")
                if not line:
                    raise TorError("control connection closed early")
                if line.startswith("552") or line.startswith("510"):
                    raise TorError(f"control GETINFO {command} failed: {line[:200]}")
                if line.startswith("250-"):
                    payload = line[4:]
                    if "=" in payload:
                        key, value = payload.split("=", 1)
                        values[key] = value
                        pending_key = ""
                    else:
                        pending_key = payload
                    continue
                if line.startswith("250 "):
                    payload = line[4:]
                    if "=" in payload:
                        key, value = payload.split("=", 1)
                        values[key] = value
                    elif pending_key and pending_key not in values:
                        values[pending_key] = payload
                    break
                if line.startswith("250"):
                    break
                raise TorError(f"unexpected control reply: {line[:200]}")
        return values
    finally:
        try:
            sock.close()
        except OSError:
            pass


def _parse_bootstrap(value: str) -> int | None:
    match = re.search(r"PROGRESS=(\d+)", value or "")
    return int(match.group(1)) if match else None


def control_info(cfg: TorConfig) -> dict[str, Any] | None:
    """Bootstrap progress and version from the control port (None when unreachable)."""
    if not cfg.control_port:
        return None
    try:
        values = _control_roundtrip(cfg, ["status/bootstrap-phase", "version"])
    except (OSError, TorError):
        return None
    return {
        "bootstrap_progress": _parse_bootstrap(values.get("status/bootstrap-phase", "")),
        "bootstrap_phase": values.get("status/bootstrap-phase", ""),
        "version": values.get("version", ""),
    }


def wait_bootstrap(services, *, timeout: float = 120.0) -> dict[str, Any]:
    cfg = read_config(services)
    deadline = time.monotonic() + timeout
    last: dict[str, Any] | None = None
    while True:
        last = control_info(cfg)
        if last and last.get("bootstrap_progress") == 100:
            return {"ready": True, "progress": 100, "phase": last.get("bootstrap_phase", "")}
        if time.monotonic() >= deadline:
            progress = (last or {}).get("bootstrap_progress")
            return {"ready": progress == 100, "progress": progress,
                    "phase": (last or {}).get("bootstrap_phase", "")}
        time.sleep(1.0)


def tor_version() -> str:
    tor_bin = tor_binary()
    if not tor_bin:
        return ""
    proc = run([tor_bin, "--version"], timeout=10)
    first = (proc.stdout or "").splitlines()
    return first[0].strip() if first else ""


def status(services) -> dict[str, Any]:
    cfg = read_config(services)
    tor_bin = tor_binary()
    info: dict[str, Any] = {
        "installed": tor_bin is not None,
        "version": tor_version() if tor_bin else "",
        "socks_port": cfg.socks_port,
        "listening": socks_listening(cfg) if tor_bin else False,
        "control_port": cfg.control_port,
        "control": None,
        "service": "rc.d" if os.path.isfile("/etc/rc.d/tor") else ("service" if which("service") else None),
        "config_dir": config_dir(cfg),
        "fragment": str(fragment_path(cfg)),
        "fragment_exists": fragment_path(cfg).is_file(),
        "exit_country": cfg.exit_country,
        "bridges": len(cfg.bridges),
    }
    if info["listening"]:
        info["control"] = control_info(cfg)
    return info
