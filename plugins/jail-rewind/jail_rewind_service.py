"""Jail Time Machine: ZFS snapshots, timeline, rollback and pruning for FreeBSD jails.

Resolves a jail to its ZFS dataset (running path from jls, or the configured
path in jail.conf), then works with snapshots on that dataset.  Snapshots this
plugin creates are named ``rewind-YYYYMMDD-HHMMSS``; notes are kept in plugin
state.  A restore stops the jail when it is running, runs
``zfs rollback -r dataset@snapshot`` (which destroys newer snapshots) and
starts the jail again.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

from . import jail_core as jc
from .jail_core import JailError

SNAP_PREFIX = "rewind-"


@dataclass
class RewindConfig:
    jail_conf: str = jc.DEFAULT_JAIL_CONF
    jail_conf_d: str = jc.DEFAULT_JAIL_CONF_D
    keep: int = 10


def read_config(services) -> RewindConfig:
    settings = services.settings

    def get(key: str, default=None):
        try:
            value = settings.get(key, default)
        except Exception:
            value = None
        return default if value is None else value

    try:
        keep = int(get("keep", 10))
    except (TypeError, ValueError):
        keep = 10
    return RewindConfig(
        jail_conf=str(get("jail_conf", jc.DEFAULT_JAIL_CONF) or jc.DEFAULT_JAIL_CONF).strip(),
        jail_conf_d=str(get("jail_conf_d", jc.DEFAULT_JAIL_CONF_D) or jc.DEFAULT_JAIL_CONF_D).strip(),
        keep=max(1, min(200, keep)),
    )


def _conf(cfg: RewindConfig) -> jc.JailConf:
    return jc.load_jail_conf(cfg.jail_conf, cfg.jail_conf_d)


def _running_path(name: str) -> str:
    try:
        jail = jc.find_jail(name)
    except JailError:
        return ""
    return jail.path if jail is not None else ""


def jail_dataset(services, name: str) -> str:
    """The ZFS dataset for jail *name* (from its running path or jail.conf path)."""
    cfg = read_config(services)
    jail_name = jc.valid_jail_name(name)
    path = _running_path(jail_name) or _conf(cfg).params_for(jail_name).get("path", "")
    if not path:
        raise JailError(f"jail {jail_name!r} not found — it is not running and has no path in {cfg.jail_conf}")
    dataset = jc.dataset_for_path(path)
    if not dataset:
        raise JailError(f"jail path {path} is not on a ZFS filesystem (Jail Time Machine needs ZFS)")
    return dataset


def _notes(services) -> dict[str, str]:
    raw = services.state.get("notes")
    if isinstance(raw, dict):
        return {str(k): str(v) for k, v in raw.items()}
    return {}


def _remember_note(services, full_name: str, note: str) -> None:
    if not note:
        return
    notes = _notes(services)
    notes[full_name] = note
    if len(notes) > 200:
        for key in list(notes)[: len(notes) - 200]:
            notes.pop(key, None)
    try:
        services.state.set("notes", notes)
    except Exception:
        pass


def snapshots(services, name: str) -> list[dict[str, Any]]:
    """All snapshots of the jail's dataset, oldest first, with ours flagged and notes."""
    dataset = jail_dataset(services, name)
    notes = _notes(services)
    rows = []
    for row in jc.zfs_snapshots(dataset):
        rows.append(
            {
                "name": row["name"],
                "dataset": row["dataset"],
                "snapshot": row["snapshot"],
                "creation": row.get("creation", ""),
                "used": row.get("used", ""),
                "ours": row["snapshot"].startswith(SNAP_PREFIX),
                "note": notes.get(row["name"], ""),
            }
        )
    return rows


def snapshot(services, name: str, note: str = "") -> dict[str, Any]:
    """Take a ``rewind-<timestamp>`` snapshot of the jail's dataset."""
    jc.require_freebsd()
    dataset = jail_dataset(services, name)
    existing = {s["snapshot"] for s in jc.zfs_snapshots(dataset)}
    stamp = time.strftime("%Y%m%d-%H%M%S")
    snap_name = f"{SNAP_PREFIX}{stamp}"
    suffix = 2
    while snap_name in existing:
        snap_name = f"{SNAP_PREFIX}{stamp}-{suffix}"
        suffix += 1
    full = jc.zfs_snapshot(dataset, snap_name)
    _remember_note(services, full, note)
    return {
        "name": full,
        "dataset": dataset,
        "snapshot": snap_name,
        "created": True,
        "note": note or "",
    }


def _resolve_snapshot(dataset: str, snapshot_ref: str) -> str:
    ref = str(snapshot_ref or "").strip()
    if "@" in ref:
        ref = ref.split("@", 1)[1]
    if not ref:
        raise JailError("name a snapshot (see: eva jail-rewind snapshots JAIL)")
    available = [s["snapshot"] for s in jc.zfs_snapshots(dataset)]
    if ref in available:
        return ref
    matches = [snap for snap in available if snap.startswith(ref)]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise JailError(f"snapshot {ref!r} is ambiguous: " + ", ".join(matches[:6]))
    raise JailError(f"no snapshot {ref!r} on {dataset} — see: eva jail-rewind snapshots <jail>")


def _wait_gone(name: str, seconds: float = 8.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if jc.find_jail(name) is None:
            return True
        time.sleep(0.2)
    return jc.find_jail(name) is None


def _start_jail(name: str) -> bool:
    proc = jc.run(["service", "jail", "start", name], timeout=180)
    if proc.returncode != 0:
        fallback = jc.run(["jail", "-c", name], timeout=180)
        if fallback.returncode != 0:
            return False
    for _ in range(40):
        if jc.find_jail(name) is not None:
            return True
        time.sleep(0.2)
    return jc.find_jail(name) is not None


def restore(services, name: str, snapshot_ref: str) -> dict[str, Any]:
    """Roll the jail's dataset back to a snapshot (destroys newer snapshots)."""
    jc.require_freebsd()
    jail_name = jc.valid_jail_name(name)
    dataset = jail_dataset(services, jail_name)
    target = _resolve_snapshot(dataset, snapshot_ref)

    was_running = bool(_running_path(jail_name))
    stopped = False
    if was_running:
        proc = jc.run(["service", "jail", "stop", jail_name], timeout=180)
        if proc.returncode != 0:
            fallback = jc.run(["jail", "-r", jail_name], timeout=120)
            if fallback.returncode != 0 and jc.find_jail(jail_name) is not None:
                raise JailError(
                    f"could not stop {jail_name} before rollback — service jail stop: {jc.fail_text(proc)}; "
                    f"jail -r: {jc.fail_text(fallback)}"
                )
        if not _wait_gone(jail_name):
            raise JailError(f"{jail_name} did not stop; not rolling back")
        stopped = True

    proc = jc.run(["zfs", "rollback", "-r", f"{dataset}@{target}"], timeout=180)
    if proc.returncode != 0:
        message = jc.fail_text(proc)
        if stopped:
            _start_jail(jail_name)
        raise JailError(f"zfs rollback failed: {message}")

    restarted = _start_jail(jail_name) if stopped else False
    result: dict[str, Any] = {
        "jail": jail_name,
        "dataset": dataset,
        "snapshot": target,
        "rolled_back": True,
        "was_running": was_running,
        "restarted": restarted,
    }
    if stopped and not restarted:
        result["warning"] = f"rolled back, but {jail_name} did not restart"
    return result


def prune(services, name: str, keep: int | None = None) -> dict[str, Any]:
    """Delete the oldest ``rewind-*`` snapshots, keeping the newest *keep*."""
    cfg = read_config(services)
    dataset = jail_dataset(services, name)
    limit = cfg.keep if keep is None else max(1, int(keep))
    ours = [s for s in jc.zfs_snapshots(dataset) if s["snapshot"].startswith(SNAP_PREFIX)]
    doomed = ours[:-limit] if len(ours) > limit else []
    removed: list[str] = []
    for row in doomed:
        proc = jc.run(["zfs", "destroy", row["name"]], timeout=60)
        if proc.returncode == 0:
            removed.append(row["snapshot"])
    kept = [s["snapshot"] for s in ours if s["snapshot"] not in removed]
    return {"dataset": dataset, "removed": removed, "kept": kept}
