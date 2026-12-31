"""Jail Warden service: list, inspect, start, stop, restart and exec into FreeBSD jails.

Reads live state from ``jls`` and configured-but-stopped jails from
``/etc/jail.conf`` + ``/etc/jail.conf.d/*.conf``.  Start and stop use the
system's ``service jail`` script first (it knows jail.conf.d and jail_list
rules) and fall back to ``jail -c NAME`` / ``jail -r NAME``.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

from . import jail_core as jc
from .jail_core import JailError


@dataclass
class WardenConfig:
    jail_conf: str = jc.DEFAULT_JAIL_CONF
    jail_conf_d: str = jc.DEFAULT_JAIL_CONF_D
    snapshot_before_stop: bool = False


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


def read_config(services) -> WardenConfig:
    settings = services.settings

    def get(key: str, default=None):
        try:
            value = settings.get(key, default)
        except Exception:
            value = None
        return default if value is None else value

    return WardenConfig(
        jail_conf=str(get("jail_conf", jc.DEFAULT_JAIL_CONF) or jc.DEFAULT_JAIL_CONF).strip(),
        jail_conf_d=str(get("jail_conf_d", jc.DEFAULT_JAIL_CONF_D) or jc.DEFAULT_JAIL_CONF_D).strip(),
        snapshot_before_stop=_as_bool(get("snapshot_before_stop", False), False),
    )


def _conf(cfg: WardenConfig) -> jc.JailConf:
    return jc.load_jail_conf(cfg.jail_conf, cfg.jail_conf_d)


def _addrs(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [part for part in (p.strip() for p in str(raw).replace(",", " ").split()) if part and part != "-"]


def list_all(services) -> list[dict[str, Any]]:
    """Running and configured jails, one row per name, sorted."""
    cfg = read_config(services)
    conf = _conf(cfg)
    running = jc.list_jails()
    rows: dict[str, dict[str, Any]] = {}
    for jail in running:
        key = jail.name or jail.jid
        rows[key] = {
            "name": key,
            "running": True,
            "jid": jail.jid,
            "hostname": jail.hostname,
            "path": jail.path,
            "ip4": jail.ip4,
            "ip6": jail.ip6,
            "configured": bool(jail.name and jail.name in conf.jails),
        }
    for name in conf.names():
        if name in rows:
            continue
        params = conf.params_for(name)
        rows[name] = {
            "name": name,
            "running": False,
            "jid": "",
            "hostname": params.get("host.hostname", name),
            "path": params.get("path", ""),
            "ip4": _addrs(params.get("ip4.addr")),
            "ip6": _addrs(params.get("ip6.addr")),
            "configured": True,
        }
    return sorted(rows.values(), key=lambda row: row["name"].lower())


def status(services, name: str) -> dict[str, Any]:
    cfg = read_config(services)
    wanted = str(name or "").strip()
    if not wanted:
        raise JailError("name a jail (running name/jid, or a jail.conf entry)")
    row = next((r for r in list_all(services) if r["name"] == wanted or r.get("jid") == wanted), None)
    if row is None:
        raise JailError(f"no jail named {wanted!r} (not running and not in {cfg.jail_conf})")
    out = dict(row)
    if out.get("path"):
        dataset = jc.dataset_for_path(out["path"])
        out["dataset"] = dataset or ""
        if dataset:
            proc = jc.run(["zfs", "list", "-H", "-o", "used,avail", "-t", "filesystem", dataset], timeout=20)
            if proc.returncode == 0:
                parts = proc.stdout.strip().split("\t")
                if parts:
                    out["used"] = parts[0]
                if len(parts) > 1:
                    out["avail"] = parts[1]
    return out


def _wait_present(name: str, present: bool, timeout: float = 8.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if (jc.find_jail(name) is not None) == present:
            return True
        time.sleep(0.2)
    return (jc.find_jail(name) is not None) == present


def _snapshot_before_stop(path: str) -> str | None:
    """ZFS snapshot of the jail's dataset (used when snapshot_before_stop is on)."""
    if not path or not jc.have("zfs"):
        return None
    dataset = jc.dataset_for_path(path)
    if not dataset:
        return None
    stamp = time.strftime("%Y%m%d-%H%M%S")
    try:
        return jc.zfs_snapshot(dataset, f"rewind-{stamp}")
    except JailError:
        return None


def start(services, name: str) -> dict[str, Any]:
    cfg = read_config(services)
    jail_name = jc.valid_jail_name(name)
    if jc.find_jail(jail_name) is not None:
        return {"name": jail_name, "running": True, "started": False, "already_running": True}
    proc = jc.run(["service", "jail", "start", jail_name], timeout=180)
    if proc.returncode != 0:
        fallback = jc.run(["jail", "-c", jail_name], timeout=180)
        if fallback.returncode != 0:
            raise JailError(
                f"starting {jail_name} failed — service jail start: {jc.fail_text(proc)}; "
                f"jail -c: {jc.fail_text(fallback)}"
            )
    if not _wait_present(jail_name, True):
        raise JailError(f"{jail_name} did not appear in jls after starting")
    return {"name": jail_name, "running": True, "started": True, "configured": bool(_conf(cfg).jails.get(jail_name))}


def stop(services, name: str) -> dict[str, Any]:
    cfg = read_config(services)
    jail_name = jc.valid_jail_name(name)
    jail = jc.find_jail(jail_name)
    if jail is None:
        return {"name": jail_name, "running": False, "stopped": False, "was_running": False}
    snapshot = _snapshot_before_stop(jail.path) if cfg.snapshot_before_stop else None
    proc = jc.run(["service", "jail", "stop", jail_name], timeout=180)
    if proc.returncode != 0:
        fallback = jc.run(["jail", "-r", jail_name], timeout=120)
        if fallback.returncode != 0 and jc.find_jail(jail_name) is not None:
            raise JailError(
                f"stopping {jail_name} failed — service jail stop: {jc.fail_text(proc)}; "
                f"jail -r: {jc.fail_text(fallback)}"
            )
    if not _wait_present(jail_name, False):
        raise JailError(f"{jail_name} is still listed by jls after stopping")
    result: dict[str, Any] = {"name": jail_name, "running": False, "stopped": True, "was_running": True}
    if snapshot:
        result["snapshot"] = snapshot
    return result


def restart(services, name: str) -> dict[str, Any]:
    stopped = stop(services, name)
    started = start(services, name)
    return {"name": started["name"], "restarted": True, "was_running": stopped.get("was_running", False), "snapshot": stopped.get("snapshot")}


def exec_in(services, name: str, command: str, *, timeout: float = 60.0, max_output: int = 20000) -> dict[str, Any]:
    jail_name = jc.valid_jail_name(name)
    text = str(command or "").strip()
    if not text:
        raise JailError("a command is required, e.g. eva jail-warden exec myjail \"uname -a\"")
    if jc.find_jail(jail_name) is None:
        raise JailError(f"jail {jail_name!r} is not running")
    limit = max(1, min(3600, float(timeout)))
    proc = jc.run(["jexec", jail_name, "/bin/sh", "-c", text], timeout=limit)
    return {
        "jail": jail_name,
        "exit_code": proc.returncode,
        "stdout": (proc.stdout or "")[:max_output],
        "stderr": (proc.stderr or "")[:max_output],
        "timed_out": proc.returncode == 124,
    }


def doctor(services) -> dict[str, Any]:
    cfg = read_config(services)
    checks: list[dict[str, Any]] = []

    def add(name: str, ok: bool, detail: str = "", *, optional: bool = False) -> None:
        checks.append({"name": name, "ok": bool(ok), "detail": detail, "optional": optional})

    add("FreeBSD host", jc.is_freebsd(), f"this host is {jc.platform_name()}")
    for binary in ("jail", "jls", "jexec", "service"):
        add(f"{binary} available", jc.have(binary), "" if jc.have(binary) else "not on PATH")
    add("zfs available", jc.have("zfs"), "snapshots and dataset lookup are skipped without it", optional=True)
    conf = _conf(cfg)
    names = conf.names()
    add(f"jail config parsed ({cfg.jail_conf} + {cfg.jail_conf_d})", True, ", ".join(names) if names else "no jails configured")
    try:
        running = jc.list_jails()
        add("jls", True, f"{len(running)} running")
    except JailError as exc:
        add("jls", False, str(exc))
    ok = all(check["ok"] for check in checks if not check["optional"])
    return {"ok": ok, "checks": checks}
