"""Tailscale service for Eva — tailnet status, devices, ping, serve, up/down, exit node, send.

Every operation is a validated wrapper around the official ``tailscale`` CLI.  The
plugin keeps no state of its own: tailscaled owns the tailnet configuration, the CLI
is the single source of truth, and state-changing operations read the result back
from ``tailscale status --json``.

Commands run as root, or through passwordless ``sudo -n`` when Eva is not root.
When ``tailscale up`` runs with an auth key, the key is written to a 0600 temporary
file and handed to the CLI as ``--auth-key=file:<path>`` so it never appears in the
process arguments, the returned data or error messages; the file is deleted as soon
as the command returns.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

AUTH_ENV = "EVA_TAILSCALE_AUTHKEY"
LEGACY_AUTH_ENVS = ("TAILSCALE_AUTHKEY", "TS_AUTHKEY")
_FALLBACK_BIN_DIRS = (
    "/usr/pkg/bin",
    "/usr/pkg/sbin",
    "/usr/local/bin",
    "/usr/local/sbin",
    "/usr/sbin",
    "/sbin",
    "/usr/bin",
    "/bin",
)
_HOSTNAME_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
# Tailscale hostname, MagicDNS name, IPv4/IPv6 address, or auto:any.
_TARGET_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,252}$")
_TAG_RE = re.compile(r"^(?:tag:)?[A-Za-z0-9][A-Za-z0-9-]{0,62}$")
_SET_PATH_RE = re.compile(r"^/[A-Za-z0-9._~!$&'()*+,;=:@%/-]{0,254}$")
_PONG_RE = re.compile(
    r"^pong from (?P<node>\S+) \((?P<ip>[^)]+)\) via (?P<via>.+?) "
    r"in (?P<dur>[0-9.]+(?:ns|us|µs|μs|ms|s|m|h))\s*$"
)
_DURATION_UNITS = {
    "ns": 1e-6,
    "us": 1e-3,
    "µs": 1e-3,
    "μs": 1e-3,
    "ms": 1.0,
    "s": 1000.0,
    "m": 60000.0,
    "h": 3600000.0,
}


class TailscaleError(Exception):
    """A configuration, permission or command problem (user-facing message)."""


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
    """Run one argv list (never a shell). Returns a CompletedProcess."""
    if isinstance(argv, str):
        argv = [str(part) for part in argv.split()]
    argv = [str(part) for part in argv]
    resolved = which(argv[0])
    if resolved:
        argv = [resolved, *argv[1:]]
    try:
        return subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=timeout,
            input=input_text,
            stdin=None if input_text is not None else subprocess.DEVNULL,
            errors="replace",
        )
    except FileNotFoundError as exc:
        raise TailscaleError(f"{argv[0]}: command not found") from exc
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout if isinstance(exc.stdout, str) else (exc.stdout or b"").decode("utf-8", "replace")
        err = exc.stderr if isinstance(exc.stderr, str) else (exc.stderr or b"").decode("utf-8", "replace")
        return subprocess.CompletedProcess(argv, 124, out or "", (err or "") + f"\n[timed out after {timeout:g}s]")


def fail_text(proc) -> str:
    text = (proc.stderr or "").strip() or (proc.stdout or "").strip() or f"exit status {proc.returncode}"
    return " ".join(text.split())[:500]


def _clean_output(text: str, limit: int = 800) -> str:
    text = "".join(ch for ch in str(text or "") if ch >= " " or ch in "\n\t")
    lines = [line.rstrip() for line in text.strip().splitlines()]
    cleaned = "\n".join(line for line in lines if line)
    return cleaned[:limit]


def _parse_json_object(text: str, what: str) -> dict[str, Any]:
    raw = (text or "").strip()
    if not raw:
        raise TailscaleError(f"{what} returned no output")
    value: Any = None
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        decoder = json.JSONDecoder()
        for match in re.finditer(r"\{", raw):
            try:
                value, _ = decoder.raw_decode(raw[match.start():])
                break
            except json.JSONDecodeError:
                continue
    if not isinstance(value, dict):
        raise TailscaleError(f"could not parse the JSON output of {what}")
    return value


# ── configuration ───────────────────────────────────────────────────────────


@dataclass
class TailscaleConfig:
    hostname: str = ""
    accept_routes: bool = False
    exit_node: str = ""
    exit_node_allow_lan_access: bool = False
    advertise_exit_node: bool = False
    advertise_routes: str = ""
    advertise_tags: str = ""
    ssh: bool = False
    shields_up: bool = False
    up_timeout_seconds: float = 30.0
    ping_count: int = 4
    ping_timeout_seconds: float = 5.0
    socket_path: str = ""


def _as_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("1", "true", "yes", "on"):
            return True
        if text in ("0", "false", "no", "off"):
            return False
    return default


def _as_int(value: Any, default: int, low: int, high: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    if isinstance(value, bool) or not low <= number <= high:
        return default
    return number


def _as_float(value: Any, default: float, low: float, high: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if isinstance(value, bool) or not low <= number <= high:
        return default
    return number


def read_config(services) -> TailscaleConfig:
    settings = getattr(services, "settings", None)

    def get(key: str, default=None):
        try:
            value = settings.get(key, default)
        except Exception:
            value = None
        return default if value is None else value

    return TailscaleConfig(
        hostname=str(get("hostname", "") or "").strip(),
        accept_routes=_as_bool(get("accept_routes", False), False),
        exit_node=str(get("exit_node", "") or "").strip(),
        exit_node_allow_lan_access=_as_bool(get("exit_node_allow_lan_access", False), False),
        advertise_exit_node=_as_bool(get("advertise_exit_node", False), False),
        advertise_routes=str(get("advertise_routes", "") or "").strip(),
        advertise_tags=str(get("advertise_tags", "") or "").strip(),
        ssh=_as_bool(get("ssh", False), False),
        shields_up=_as_bool(get("shields_up", False), False),
        up_timeout_seconds=_as_float(get("up_timeout_seconds", 30), 30.0, 1.0, 300.0),
        ping_count=_as_int(get("ping_count", 4), 4, 1, 100),
        ping_timeout_seconds=_as_float(get("ping_timeout_seconds", 5.0), 5.0, 0.5, 60.0),
        socket_path=str(get("socket_path", "") or "").strip(),
    )


# ── command construction ────────────────────────────────────────────────────


def _priv_prefix() -> tuple[str, ...] | None:
    """Return the escalation prefix for tailscale, or None when unavailable."""
    if os.name == "nt":
        return ()
    euid = os.geteuid() if hasattr(os, "geteuid") else 1
    if euid == 0:
        return ()
    sudo = which("sudo")
    if not sudo:
        return None
    probe = run([sudo, "-n", "true"], timeout=5)
    return (sudo, "-n") if probe.returncode == 0 else None


def _socket_flag(cfg: TailscaleConfig) -> list[str]:
    path = cfg.socket_path
    if not path:
        return []
    if len(path) > 256 or path.startswith("-") or any(ch.isspace() or ord(ch) < 32 for ch in path):
        raise TailscaleError("invalid socket_path setting: use an absolute path without spaces")
    return [f"--socket={path}"]


def _argv(cfg: TailscaleConfig, *args: str, privilege: bool = True) -> list[str]:
    prefix: tuple[str, ...] = ()
    if privilege:
        priv = _priv_prefix()
        if priv is None:
            raise TailscaleError("tailscale needs root or passwordless sudo for this operation")
        prefix = priv
    argv = [*prefix, "tailscale", *_socket_flag(cfg)]
    argv.extend(str(arg) for arg in args)
    return argv


# ── status / devices ────────────────────────────────────────────────────────


def _version(cfg: TailscaleConfig) -> str:
    try:
        proc = run(_argv(cfg, "version", privilege=False), timeout=10)
    except TailscaleError:
        return ""
    if proc.returncode != 0:
        return ""
    lines = (proc.stdout or "").strip().splitlines()
    return lines[0].strip()[:80] if lines else ""


def _raw_status(cfg: TailscaleConfig) -> dict[str, Any]:
    proc = run(_argv(cfg, "status", "--json"), timeout=20)
    if proc.returncode == 124:
        raise TailscaleError("tailscale status timed out")
    if proc.returncode != 0:
        raise TailscaleError(f"tailscale status failed: {fail_text(proc)}")
    return _parse_json_object(proc.stdout, "tailscale status")


def _string_list(value: Any) -> list[str]:
    if isinstance(value, dict):
        for key in ("Value", "values"):
            if isinstance(value.get(key), list):
                value = value[key]
                break
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if isinstance(item, (str, int, float))]


def _exit_node_current(raw: dict[str, Any]) -> dict[str, Any] | None:
    status = raw.get("ExitNodeStatus")
    if not isinstance(status, dict):
        return None
    hostname = ""
    peers = raw.get("Peer")
    if isinstance(peers, dict):
        for peer in peers.values():
            if isinstance(peer, dict) and peer.get("ExitNode"):
                hostname = str(peer.get("HostName") or "")
                break
    ips = [str(ip).split("/")[0] for ip in _string_list(status.get("TailscaleIPs"))]
    return {
        "id": str(status.get("ID") or ""),
        "hostname": hostname,
        "online": bool(status.get("Online")),
        "ips": ips,
    }


def _summarize(raw: dict[str, Any]) -> dict[str, Any]:
    self_node = raw.get("Self") if isinstance(raw.get("Self"), dict) else {}
    raw_health = raw.get("Health")
    health = [str(item) for item in raw_health if isinstance(item, str)] if isinstance(raw_health, list) else []
    tailnet = raw.get("CurrentTailnet") if isinstance(raw.get("CurrentTailnet"), dict) else {}
    peers = raw.get("Peer") if isinstance(raw.get("Peer"), dict) else {}
    peer_list = [peer for peer in peers.values() if isinstance(peer, dict)]
    return {
        "backend_state": str(raw.get("BackendState") or "unknown"),
        "auth_url": str(raw.get("AuthURL") or ""),
        "online": bool(self_node.get("Online")),
        "hostname": str(self_node.get("HostName") or ""),
        "dns_name": str(self_node.get("DNSName") or "").rstrip("."),
        "ips": [str(ip) for ip in self_node.get("TailscaleIPs") or [] if isinstance(ip, str)],
        "os": str(self_node.get("OS") or ""),
        "relay": str(self_node.get("Relay") or ""),
        "tags": sorted(_string_list(self_node.get("Tags"))),
        "tailnet": str(tailnet.get("MagicDNSSuffix") or raw.get("MagicDNSSuffix") or ""),
        "healthy": not health,
        "health": health,
        "exit_node": _exit_node_current(raw),
        "peer_count": len(peer_list),
        "peers_online": sum(1 for peer in peer_list if peer.get("Online")),
    }


def status(services) -> dict[str, Any]:
    """Summarize tailnet state; never raises for a missing binary or stopped daemon."""
    cfg = read_config(services)
    installed = have("tailscale")
    info: dict[str, Any] = {
        "installed": installed,
        "version": "",
        "backend_state": "unavailable",
        "online": False,
        "hostname": "",
        "dns_name": "",
        "ips": [],
        "os": "",
        "relay": "",
        "tags": [],
        "tailnet": "",
        "healthy": True,
        "health": [],
        "exit_node": None,
        "peer_count": 0,
        "peers_online": 0,
        "auth_url": "",
        "error": "",
    }
    if not installed:
        info["error"] = "tailscale is not installed"
        return info
    info["version"] = _version(cfg)
    try:
        raw = _raw_status(cfg)
    except TailscaleError as exc:
        info["backend_state"] = "stopped"
        info["error"] = str(exc)
        return info
    info.update(_summarize(raw))
    return info


def _peer_row(peer: dict[str, Any], *, is_self: bool) -> dict[str, Any]:
    ips = [str(ip) for ip in peer.get("TailscaleIPs") or [] if isinstance(ip, str)]
    online = bool(peer.get("Online"))
    return {
        "id": str(peer.get("ID") or ""),
        "hostname": str(peer.get("HostName") or ""),
        "dns_name": str(peer.get("DNSName") or "").rstrip("."),
        "os": str(peer.get("OS") or ""),
        "ips": ips,
        "ipv4": next((ip for ip in ips if ":" not in ip), ""),
        "ipv6": next((ip for ip in ips if ":" in ip), ""),
        "online": online,
        "active": bool(peer.get("Active")),
        "is_self": is_self,
        "relay": str(peer.get("Relay") or ""),
        "cur_addr": str(peer.get("CurAddr") or ""),
        "tags": sorted(_string_list(peer.get("Tags"))),
        "exit_node": bool(peer.get("ExitNode")),
        "exit_node_option": bool(peer.get("ExitNodeOption")),
        "last_seen": "" if online else str(peer.get("LastSeen") or ""),
    }


def devices(services, *, online_only: bool = False, tag: str = "", include_self: bool = True,
            query: str = "") -> dict[str, Any]:
    """List this device and tailnet peers from ``tailscale status --json``."""
    cfg = read_config(services)
    if not have("tailscale"):
        raise TailscaleError("tailscale is not installed")
    raw = _raw_status(cfg)
    rows: list[dict[str, Any]] = []
    self_node = raw.get("Self")
    if isinstance(self_node, dict):
        rows.append(_peer_row(self_node, is_self=True))
    peers = raw.get("Peer")
    if isinstance(peers, dict):
        for peer in peers.values():
            if isinstance(peer, dict):
                rows.append(_peer_row(peer, is_self=False))
    total = len(rows)
    if not include_self:
        rows = [row for row in rows if not row["is_self"]]
    if online_only:
        rows = [row for row in rows if row["online"]]
    wanted_tag = str(tag or "").strip().lower()
    if wanted_tag:
        if not wanted_tag.startswith("tag:"):
            wanted_tag = f"tag:{wanted_tag}"
        rows = [row for row in rows if wanted_tag in {item.lower() for item in row["tags"]}]
    needle = str(query or "").strip().lower()
    if needle:
        rows = [
            row for row in rows
            if needle in row["hostname"].lower()
            or needle in row["dns_name"].lower()
            or any(needle in ip.lower() for ip in row["ips"])
        ]
    rows.sort(key=lambda row: (not row["is_self"], row["hostname"].lower()))
    return {"count": len(rows), "total": total, "devices": rows}


# ── ping ────────────────────────────────────────────────────────────────────


def _duration_ms(text: str) -> float:
    match = re.fullmatch(r"([0-9.]+)(ns|us|µs|μs|ms|s|m|h)", text)
    if not match:
        return 0.0
    return round(float(match.group(1)) * _DURATION_UNITS[match.group(2)], 3)


def ping(services, target: str, *, count: int | None = None, timeout_seconds: float | None = None,
         until_direct: bool = True) -> dict[str, Any]:
    """Ping a peer at the Tailscale layer and parse the pong lines."""
    cfg = read_config(services)
    if not have("tailscale"):
        raise TailscaleError("tailscale is not installed")
    host = _validate_target(target, "ping target")
    tries = cfg.ping_count if count is None else _validate_count(count)
    per_ping = cfg.ping_timeout_seconds if timeout_seconds is None else _validate_seconds(
        timeout_seconds, low=0.5, high=60.0, what="timeout_seconds"
    )
    args = ["ping", "--c", str(tries), f"--timeout={per_ping:g}s"]
    if not until_direct:
        args.append("--until-direct=false")
    args.append(host)
    proc_timeout = min(180.0, max(15.0, tries * per_ping + 10.0))
    proc = run(_argv(cfg, *args), timeout=proc_timeout)
    pongs: list[dict[str, Any]] = []
    for line in (proc.stdout or "").splitlines():
        match = _PONG_RE.match(line.strip())
        if not match:
            continue
        via = match.group("via").strip()
        pongs.append({
            "node": match.group("node"),
            "ip": match.group("ip").split(",")[0].strip(),
            "via": via,
            "direct": not via.startswith(("DERP(", "peer-relay(")),
            "latency_ms": _duration_ms(match.group("dur")),
        })
    output = _clean_output((proc.stdout or "") + "\n" + (proc.stderr or ""))
    error = ""
    if not pongs:
        lines = [line.strip() for line in output.splitlines() if line.strip()]
        error = lines[-1] if lines else "no reply"
        if proc.returncode == 124:
            error = f"timed out after {proc_timeout:g}s"
    best = min(pongs, key=lambda pong: pong["latency_ms"]) if pongs else None
    return {
        "target": host,
        "ok": bool(pongs),
        "pongs": len(pongs),
        "direct": any(pong["direct"] for pong in pongs),
        "via": pongs[-1]["via"] if pongs else "",
        "latency_ms": pongs[-1]["latency_ms"] if pongs else None,
        "best_latency_ms": best["latency_ms"] if best else None,
        "results": pongs,
        "error": error,
        "output": output,
    }


# ── serve ───────────────────────────────────────────────────────────────────


def _serve_entries(sc: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    entries: list[dict[str, Any]] = []
    web = sc.get("Web")
    if isinstance(web, dict):
        for hostport in sorted(web, key=str):
            server = web[hostport]
            handlers = server.get("Handlers") if isinstance(server, dict) else None
            if not isinstance(handlers, dict):
                continue
            for mount in sorted(handlers, key=str):
                handler = handlers[mount]
                if not isinstance(handler, dict):
                    continue
                entries.append({
                    "host": str(hostport),
                    "mount": str(mount),
                    "proxy": str(handler.get("Proxy") or ""),
                    "path": str(handler.get("Path") or ""),
                    "text": bool(handler.get("Text")),
                    "redirect": str(handler.get("Redirect") or ""),
                })
    tcp_rows: list[dict[str, Any]] = []
    tcp = sc.get("TCP")
    if isinstance(tcp, dict):
        for port in sorted(tcp, key=str):
            handler = tcp[port]
            if not isinstance(handler, dict):
                continue
            tcp_rows.append({
                "port": str(port),
                "https": bool(handler.get("HTTPS")),
                "http": bool(handler.get("HTTP")),
                "tcp_forward": str(handler.get("TCPForward") or ""),
            })
    return entries, tcp_rows


def serve(services, *, action: str = "status", target: str = "", mode: str | None = None,
          port: int | str | None = None, set_path: str = "") -> dict[str, Any]:
    """Inspect, add (background, tailnet-only) or reset Tailscale Serve handlers."""
    cfg = read_config(services)
    if not have("tailscale"):
        raise TailscaleError("tailscale is not installed")
    act = str(action or "status").strip().lower()
    if act not in ("status", "serve", "reset"):
        raise TailscaleError(f"unknown serve action {action!r}: use status, serve or reset")
    if act == "status":
        proc = run(_argv(cfg, "serve", "status", "--json"), timeout=20)
        if proc.returncode != 0:
            raise TailscaleError(f"tailscale serve status failed: {fail_text(proc)}")
        raw_text = (proc.stdout or "").strip()
        config = _parse_json_object(proc.stdout, "tailscale serve status") if raw_text else {}
        entries, tcp_rows = _serve_entries(config)
        return {
            "action": "status",
            "configured": bool(entries or tcp_rows),
            "entries": entries,
            "tcp": tcp_rows,
            "config": config,
        }
    if act == "reset":
        proc = run(_argv(cfg, "serve", "reset"), timeout=30)
        if proc.returncode != 0:
            raise TailscaleError(f"tailscale serve reset failed: {fail_text(proc)}")
        return {"action": "reset", "reset": True, "output": _clean_output(proc.stdout)}

    resolved_target = _validate_serve_target(target)
    args = ["serve", "--bg", "--yes"]
    effective_mode: str | None = None
    effective_port: int | None = None
    if mode is not None:
        wanted = str(mode).strip().lower()
        if wanted not in ("https", "http"):
            raise TailscaleError("serve mode must be 'https' or 'http'")
        effective_mode = wanted
        default_port = 443 if wanted == "https" else 80
        effective_port = default_port if port is None else _validate_port(port)
        args.append(f"--{wanted}={effective_port}")
    elif port is not None:
        effective_mode = "https"
        effective_port = _validate_port(port)
        args.append(f"--https={effective_port}")
    if set_path:
        args.append(f"--set-path={_validate_set_path(set_path)}")
    args.append(resolved_target)
    proc = run(_argv(cfg, *args), timeout=60)
    if proc.returncode != 0:
        raise TailscaleError(f"tailscale serve failed: {fail_text(proc)}")
    return {
        "action": "serve",
        "served": True,
        "target": resolved_target,
        "mode": effective_mode or "default",
        "port": effective_port,
        "set_path": set_path or "",
        "output": _clean_output(proc.stdout),
    }


# ── up / down ───────────────────────────────────────────────────────────────


def _auth_key(services) -> str:
    getter = getattr(getattr(services, "secrets", None), "get", None)
    if callable(getter):
        try:
            key = str(getter(AUTH_ENV) or "").strip()
        except Exception:
            key = ""
        if key:
            return key
    for name in LEGACY_AUTH_ENVS:
        key = str(os.environ.get(name) or "").strip()
        if key:
            return key
    return ""


def _scrub(text: str, secret: str) -> str:
    if secret and secret in text:
        return text.replace(secret, "[redacted]")
    return text


def _daemon_unreachable(proc) -> bool:
    text = fail_text(proc).lower()
    return any(
        token in text
        for token in ("failed to connect to local tailscale daemon", "dial unix", "connection refused")
    )


def _service_start_argv() -> list[str] | None:
    plat = sys.platform
    if plat.startswith("linux") and which("systemctl"):
        return ["systemctl", "start", "tailscaled"]
    if plat.startswith(("netbsd", "freebsd", "openbsd", "dragonfly")):
        if which("service"):
            return ["service", "tailscaled", "start"]
        if os.path.exists("/etc/rc.d/tailscaled"):
            return ["/etc/rc.d/tailscaled", "start"]
    return None


def _start_daemon(cfg: TailscaleConfig) -> dict[str, Any]:
    command = _service_start_argv()
    if command is None:
        raise TailscaleError(
            "tailscaled is not running — start the Tailscale service on this host "
            "(systemctl start tailscaled, or service tailscaled start) and retry"
        )
    priv = _priv_prefix()
    if priv is None:
        raise TailscaleError("tailscaled is not running and root or passwordless sudo is required to start it")
    proc = run([*priv, *command], timeout=60)
    if proc.returncode != 0:
        raise TailscaleError(f"starting tailscaled failed: {fail_text(proc)}")
    # Wait briefly for the socket to accept status requests before running `up`.
    for _ in range(10):
        try:
            _raw_status(cfg)
            return {"command": " ".join(command), "started": True}
        except TailscaleError:
            time.sleep(0.25)
    raise TailscaleError(f"started tailscaled ({' '.join(command)}) but it is not reachable yet")


def up(services, *, hostname: str | None = None, accept_routes: bool | None = None,
       exit_node: str | None = None, advertise_exit_node: bool | None = None,
       advertise_routes: str | None = None, advertise_tags: str | None = None,
       ssh: bool | None = None, shields_up: bool | None = None,
       exit_node_allow_lan_access: bool | None = None, reset: bool = False,
       timeout_seconds: float | None = None) -> dict[str, Any]:
    """Connect the tailnet: ``tailscale up`` with flags from arguments and settings."""
    cfg = read_config(services)
    if not have("tailscale"):
        raise TailscaleError("tailscale is not installed")
    flags: list[str] = []

    wanted_hostname = cfg.hostname if hostname is None else str(hostname).strip()
    if wanted_hostname:
        flags.append(f"--hostname={_validate_hostname(wanted_hostname)}")

    def bool_flag(value, configured, flag):
        if value is None:
            if configured:
                flags.append(flag)
        elif value:
            flags.append(flag)
        else:
            flags.append(f"{flag}=false")

    bool_flag(accept_routes, cfg.accept_routes, "--accept-routes")
    bool_flag(advertise_exit_node, cfg.advertise_exit_node, "--advertise-exit-node")
    bool_flag(ssh, cfg.ssh, "--ssh")
    bool_flag(shields_up, cfg.shields_up, "--shields-up")

    chosen_exit = cfg.exit_node if exit_node is None else str(exit_node).strip()
    if chosen_exit:
        flags.append(f"--exit-node={_validate_target(chosen_exit, 'exit node')}")
    lan = cfg.exit_node_allow_lan_access if exit_node_allow_lan_access is None else exit_node_allow_lan_access
    if lan:
        flags.append("--exit-node-allow-lan-access")

    if advertise_routes is not None:
        routes = str(advertise_routes).strip()
        flags.append(f"--advertise-routes={_validate_routes(routes)}" if routes else "--advertise-routes=")
    elif cfg.advertise_routes:
        flags.append(f"--advertise-routes={_validate_routes(cfg.advertise_routes)}")

    if advertise_tags is not None:
        tags = str(advertise_tags).strip()
        flags.append(f"--advertise-tags={_validate_tags(tags)}" if tags else "--advertise-tags=")
    elif cfg.advertise_tags:
        flags.append(f"--advertise-tags={_validate_tags(cfg.advertise_tags)}")

    if reset:
        flags.append("--reset")

    secs = cfg.up_timeout_seconds if timeout_seconds is None else _validate_seconds(
        timeout_seconds, low=1.0, high=300.0, what="timeout_seconds"
    )
    flags.append(f"--timeout={secs:g}s")

    probe = run(_argv(cfg, "status", "--json"), timeout=15)
    daemon_started = False
    if probe.returncode != 0 and _daemon_unreachable(probe):
        _start_daemon(cfg)
        daemon_started = True

    secret = _auth_key(services)
    temp_path = ""
    try:
        if secret:
            fd, temp_path = tempfile.mkstemp(prefix="eva-tailscale-auth-", suffix=".key")
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(secret)
            os.chmod(temp_path, 0o600)
            flags.append(f"--auth-key=file:{temp_path}")
        proc = run(_argv(cfg, "up", *flags), timeout=float(secs) + 15.0)
    finally:
        if temp_path:
            try:
                os.unlink(temp_path)
            except OSError:
                pass
    if proc.returncode != 0:
        raise TailscaleError(f"tailscale up failed: {_scrub(fail_text(proc), secret)}")
    safe_flags = [flag for flag in flags if not flag.startswith("--auth-key=")]
    result: dict[str, Any] = {
        "up": True,
        "daemon_started": daemon_started,
        "hostname": wanted_hostname,
        "flags": safe_flags,
        "auth_key_used": bool(secret),
    }
    try:
        raw = _raw_status(cfg)
    except TailscaleError as exc:
        result["status_error"] = str(exc)
        return result
    summary = _summarize(raw)
    result.update({
        "backend_state": summary["backend_state"],
        "online": summary["online"],
        "hostname": summary["hostname"] or wanted_hostname,
        "dns_name": summary["dns_name"],
        "ips": summary["ips"],
        "exit_node": summary["exit_node"],
        "auth_url": summary["auth_url"],
    })
    return result


def down(services) -> dict[str, Any]:
    """Disconnect: ``tailscale down``."""
    cfg = read_config(services)
    if not have("tailscale"):
        raise TailscaleError("tailscale is not installed")
    proc = run(_argv(cfg, "down"), timeout=30)
    if proc.returncode != 0:
        raise TailscaleError(f"tailscale down failed: {fail_text(proc)}")
    result: dict[str, Any] = {"down": True, "output": _clean_output(proc.stdout)}
    try:
        summary = _summarize(_raw_status(cfg))
    except TailscaleError as exc:
        result["status_error"] = str(exc)
        return result
    result.update({"backend_state": summary["backend_state"], "online": summary["online"]})
    return result


# ── exit node ───────────────────────────────────────────────────────────────


def exit_node(services, *, action: str = "list", target: str = "",
              allow_lan_access: bool | None = None) -> dict[str, Any]:
    """List exit-node candidates or select/clear the exit node via ``tailscale set``."""
    cfg = read_config(services)
    if not have("tailscale"):
        raise TailscaleError("tailscale is not installed")
    act = str(action or "list").strip().lower()
    if act not in ("list", "use", "clear"):
        raise TailscaleError(f"unknown exit-node action {action!r}: use list, use or clear")
    if act == "list":
        raw = _raw_status(cfg)
        current = _exit_node_current(raw)
        nodes: list[dict[str, Any]] = []
        peers = raw.get("Peer")
        if isinstance(peers, dict):
            for peer in peers.values():
                if not isinstance(peer, dict):
                    continue
                if not (peer.get("ExitNodeOption") or peer.get("ExitNode")):
                    continue
                nodes.append({
                    "id": str(peer.get("ID") or ""),
                    "hostname": str(peer.get("HostName") or ""),
                    "dns_name": str(peer.get("DNSName") or "").rstrip("."),
                    "os": str(peer.get("OS") or ""),
                    "ips": [str(ip) for ip in peer.get("TailscaleIPs") or [] if isinstance(ip, str)],
                    "online": bool(peer.get("Online")),
                    "selected": bool(peer.get("ExitNode")),
                })
        nodes.sort(key=lambda row: row["hostname"].lower())
        return {"action": "list", "current": current, "exit_nodes": nodes, "count": len(nodes)}

    args = ["set"]
    if act == "use":
        node = _validate_target(target, "exit node")
        args.append(f"--exit-node={node}")
        if allow_lan_access is True:
            args.append("--exit-node-allow-lan-access")
        elif allow_lan_access is False:
            args.append("--exit-node-allow-lan-access=false")
    else:
        node = ""
        args.append("--exit-node=")
    proc = run(_argv(cfg, *args), timeout=30)
    if proc.returncode != 0:
        raise TailscaleError(f"tailscale set failed: {fail_text(proc)}")
    result: dict[str, Any] = {"action": act, "changed": True, "exit_node": node}
    if act == "use":
        result["allow_lan_access"] = allow_lan_access
    try:
        current = _exit_node_current(_raw_status(cfg))
    except TailscaleError as exc:
        result["current"] = None
        result["verified"] = None
        result["verification_error"] = str(exc)
        return result
    result["current"] = current
    result["verified"] = (current is not None) if act == "use" else (current is None)
    return result


# ── file send ───────────────────────────────────────────────────────────────


def send(services, path: str, device: str) -> dict[str, Any]:
    """Send one local file to a tailnet device with ``tailscale file cp`` (Taildrop)."""
    cfg = read_config(services)
    if not have("tailscale"):
        raise TailscaleError("tailscale is not installed")
    target = _validate_target(device, "device")
    if not str(path or "").strip():
        raise TailscaleError("path is required")
    source = Path(str(path)).expanduser()
    if not source.exists():
        raise TailscaleError(f"file not found: {path}")
    if not source.is_file():
        raise TailscaleError(f"not a regular file: {path}")
    resolved = source.resolve()
    try:
        size = resolved.stat().st_size
    except OSError as exc:
        raise TailscaleError(f"cannot read {resolved}: {exc}") from exc
    proc = run(_argv(cfg, "file", "cp", str(resolved), f"{target}:"), timeout=300)
    if proc.returncode != 0:
        raise TailscaleError(f"tailscale file cp failed: {fail_text(proc)}")
    return {
        "sent": True,
        "path": str(resolved),
        "device": target,
        "size_bytes": size,
        "output": _clean_output(proc.stdout),
    }


# ── validation ──────────────────────────────────────────────────────────────


def _validate_hostname(value: Any) -> str:
    text = str(value or "").strip()
    if not _HOSTNAME_RE.fullmatch(text):
        raise TailscaleError(
            "invalid hostname: use letters, digits and inner hyphens, 1-63 characters (e.g. eva-node)"
        )
    return text


def _validate_target(value: Any, what: str = "target") -> str:
    text = str(value or "").strip()
    if not _TARGET_RE.fullmatch(text):
        raise TailscaleError(
            f"invalid {what} {value!r}: use a Tailscale hostname, MagicDNS name or IP address"
        )
    return text


def _validate_port(value: Any) -> int:
    if isinstance(value, bool):
        raise TailscaleError(f"invalid port {value!r}: use a number between 1 and 65535")
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise TailscaleError(f"invalid port {value!r}: use a number between 1 and 65535") from None
    if not 1 <= number <= 65535:
        raise TailscaleError(f"invalid port {value!r}: use a number between 1 and 65535")
    return number


def _validate_routes(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    networks: list[str] = []
    for part in text.split(","):
        item = part.strip()
        if not item:
            raise TailscaleError(f"invalid routes {value!r}: empty entry in comma-separated list")
        try:
            network = ipaddress.ip_network(item, strict=False)
        except ValueError:
            raise TailscaleError(
                f"invalid route {item!r}: use CIDR notation such as 10.0.0.0/8"
            ) from None
        networks.append(str(network))
    return ",".join(networks)


def _validate_tags(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    tags: list[str] = []
    for part in text.split(","):
        tag = part.strip()
        if not _TAG_RE.fullmatch(tag):
            raise TailscaleError(f"invalid tag {tag!r}: use tag:name with letters, digits and hyphens")
        tags.append(tag)
    return ",".join(tags)


def _validate_serve_target(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        raise TailscaleError("serve target is required: a port, localhost:port, http://... or unix:/path")
    if len(text) > 512:
        raise TailscaleError("serve target is too long (max 512 characters)")
    if text.startswith("-"):
        raise TailscaleError("invalid serve target: must not start with '-'")
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in text):
        raise TailscaleError("invalid serve target: whitespace and control characters are not allowed")
    return text


def _validate_set_path(value: Any) -> str:
    text = str(value or "").strip()
    if not _SET_PATH_RE.fullmatch(text):
        raise TailscaleError("invalid set_path: use an absolute mount path such as /app")
    return text


def _validate_seconds(value: Any, *, low: float, high: float, what: str) -> float:
    if isinstance(value, bool):
        raise TailscaleError(f"invalid {what} {value!r}: use a number between {low:g} and {high:g} seconds")
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        raise TailscaleError(
            f"invalid {what} {value!r}: use a number between {low:g} and {high:g} seconds"
        ) from None
    if not low <= seconds <= high:
        raise TailscaleError(f"invalid {what} {value!r}: use a number between {low:g} and {high:g} seconds")
    return seconds


def _validate_count(value: Any) -> int:
    if isinstance(value, bool):
        raise TailscaleError(f"invalid count {value!r}: use 1-100")
    try:
        count = int(value)
    except (TypeError, ValueError):
        raise TailscaleError(f"invalid count {value!r}: use 1-100") from None
    if not 1 <= count <= 100:
        raise TailscaleError(f"invalid count {value!r}: use 1-100")
    return count
