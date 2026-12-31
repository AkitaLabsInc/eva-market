"""Jailbox service: throwaway FreeBSD jails cloned from ZFS template snapshots.

A template is a ZFS dataset ``<dataset>/templates/<name>`` holding an extracted
FreeBSD userland, snapshotted as ``@base``.  Every run clones that snapshot to
``<dataset>/runs/<id>``, starts a persistent jail on it (VNET with no
interfaces unless network is on), optionally nullfs-mounts host directories,
runs the command through ``jexec``, then removes the jail and destroys the
clone.
"""

from __future__ import annotations

import os
import secrets
import shlex
import shutil
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from . import jail_core as jc
from .jail_core import JailError

TEMPLATE_SNAPSHOT = "base"
SANDBOX_PREFIX = "jb-"
FREEBSD_RELEASE_URLS = (
    "https://download.freebsd.org/releases/amd64/{release}/base.txz",
    "https://download.freebsd.org/releases/amd64/amd64/{release}/base.txz",
)
FREEBSD_SNAPSHOT_URLS = (
    "https://download.freebsd.org/snapshots/amd64/{release}/base.txz",
    "https://download.freebsd.org/snapshots/amd64/amd64/{release}/base.txz",
)


def base_urls(release: str) -> list[str]:
    """Candidate base.txz URLs for a FreeBSD release name (RELEASE under releases/, STABLE/CURRENT under snapshots/)."""
    name = str(release or "").strip()
    upper = name.upper()
    templates = FREEBSD_SNAPSHOT_URLS if ("CURRENT" in upper or "STABLE" in upper) else FREEBSD_RELEASE_URLS
    return [template.format(release=name) for template in templates]


@dataclass
class JailboxConfig:
    dataset: str = ""
    template: str = "base"
    timeout: int = 120
    max_output: int = 20000
    network: bool = False
    keep_on_failure: bool = False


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


def read_config(services) -> JailboxConfig:
    settings = services.settings

    def get(key: str, default=None):
        try:
            value = settings.get(key, default)
        except Exception:
            value = None
        return default if value is None else value

    try:
        timeout = int(get("timeout", 120))
    except (TypeError, ValueError):
        timeout = 120
    try:
        max_output = int(get("max_output", 20000))
    except (TypeError, ValueError):
        max_output = 20000
    return JailboxConfig(
        dataset=str(get("dataset", "") or "").strip().strip("/"),
        template=str(get("template", "base") or "base").strip().lower() or "base",
        timeout=max(5, min(3600, timeout)),
        max_output=max(1000, min(200000, max_output)),
        network=_as_bool(get("network", False), False),
        keep_on_failure=_as_bool(get("keep_on_failure", False), False),
    )


def _root(cfg: JailboxConfig) -> str:
    if not cfg.dataset:
        raise JailError(
            "the jailbox dataset is not set — run: eva config set --force "
            "plugins.entries.jailbox.settings.dataset zroot/jailbox "
            "(then: eva jailbox init)"
        )
    return jc.valid_dataset(cfg.dataset)


def _templates_root(cfg: JailboxConfig) -> str:
    return f"{_root(cfg)}/templates"


def _runs_root(cfg: JailboxConfig) -> str:
    return f"{_root(cfg)}/runs"


# ── templates ───────────────────────────────────────────────────────────────


def _template_rows(cfg: JailboxConfig) -> list[dict[str, Any]]:
    base = _templates_root(cfg)
    proc = jc.run(["zfs", "list", "-H", "-t", "filesystem", "-o", "name,used,creation", "-d", "1", base], timeout=25)
    if proc.returncode != 0:
        return []
    rows: list[dict[str, Any]] = []
    prefix = base + "/"
    for line in proc.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        dataset = parts[0].strip()
        if not dataset.startswith(prefix) or "/" in dataset[len(prefix) :]:
            continue
        name = dataset[len(prefix) :]
        snaps = [s["snapshot"] for s in jc.zfs_snapshots(dataset)]
        rows.append(
            {
                "name": name,
                "dataset": dataset,
                "ready": TEMPLATE_SNAPSHOT in snaps,
                "snapshots": snaps,
                "used": parts[1].strip(),
                "creation": parts[2].strip() if len(parts) > 2 else "",
            }
        )
    rows.sort(key=lambda row: row["name"])
    return rows


def list_templates(services_or_cfg) -> list[dict[str, Any]]:
    cfg = services_or_cfg if isinstance(services_or_cfg, JailboxConfig) else read_config(services_or_cfg)
    jc.require_freebsd()
    return _template_rows(cfg)


def _download(url: str, destination: str, timeout: float = 900.0) -> int:
    """Fetch *url* to *destination*; returns the byte count."""
    import urllib.request

    total = 0
    try:
        with urllib.request.urlopen(url, timeout=60) as response, open(destination, "wb") as handle:
            while True:
                chunk = response.read(1 << 20)
                if not chunk:
                    break
                handle.write(chunk)
                total += len(chunk)
    except Exception as exc:  # URLError, HTTPError, OSError, timeout
        raise JailError(f"download failed ({url}): {exc}") from exc
    if total == 0:
        raise JailError(f"download returned no data: {url}")
    return total


def init_template(
    services,
    *,
    name: str | None = None,
    release: str | None = None,
    base_txz: str | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Build a template dataset from a FreeBSD base.txz and snapshot it."""
    cfg = read_config(services)
    jc.require_freebsd()
    if os.geteuid() != 0:
        raise JailError("jailbox init must run as root (jail(8) and ZFS need it)")
    for binary in ("zfs", "tar"):
        if not jc.have(binary):
            raise JailError(f"{binary} not found — Jailbox needs FreeBSD with ZFS")

    root = _root(cfg)
    template_name = jc.valid_template_name(name or cfg.template)
    dataset = f"{root}/templates/{template_name}"

    if jc.zfs_exists(dataset):
        if not force:
            raise JailError(f"template {template_name!r} already exists ({dataset}); use --force to rebuild it")
        jc.zfs_destroy(dataset)
    jc.zfs_create(dataset)
    mountpoint = jc.zfs_ensure_mounted(dataset)

    temporary_dir: str | None = None
    try:
        if base_txz:
            archive = os.path.abspath(os.path.expanduser(base_txz))
            if not os.path.isfile(archive):
                raise JailError(f"base archive not found: {archive}")
            source = archive
            used_release = "local archive"
        else:
            used_release = (release or os.uname().release).strip()
            temporary_dir = tempfile.mkdtemp(prefix="jailbox-")
            archive = os.path.join(temporary_dir, "base.txz")
            errors: list[str] = []
            for url in base_urls(used_release):
                try:
                    _download(url, archive)
                    source = url
                    break
                except JailError as exc:
                    errors.append(str(exc))
            else:
                raise JailError(
                    f"could not download base.txz for {used_release!r} ({errors[-1] if errors else 'no URL'}) — "
                    "pass --release X.Y-RELEASE (e.g. 15.2-RELEASE) or --base-txz /path/to/base.txz"
                )
        proc = jc.run(["tar", "-xpf", archive, "-C", mountpoint], timeout=1800)
        if proc.returncode != 0:
            raise JailError(f"extracting base.txz failed: {jc.fail_text(proc)}")
    except JailError:
        try:
            jc.zfs_destroy(dataset)
        except JailError:
            pass
        raise
    finally:
        if temporary_dir:
            shutil.rmtree(temporary_dir, ignore_errors=True)

    # DNS inside the sandbox: copy the host's resolver configuration.
    host_resolv = "/etc/resolv.conf"
    if os.path.isfile(host_resolv):
        try:
            os.makedirs(os.path.join(mountpoint, "etc"), exist_ok=True)
            shutil.copyfile(host_resolv, os.path.join(mountpoint, "etc", "resolv.conf"))
        except OSError:
            pass

    snapshot = jc.zfs_snapshot(dataset, TEMPLATE_SNAPSHOT)
    return {
        "name": template_name,
        "dataset": dataset,
        "snapshot": snapshot,
        "mountpoint": mountpoint,
        "release": used_release,
        "source": source,
    }


def destroy_template(services, name: str) -> dict[str, Any]:
    cfg = read_config(services)
    jc.require_freebsd()
    template_name = jc.valid_template_name(name)
    dataset = f"{_root(cfg)}/templates/{template_name}"
    if not jc.zfs_exists(dataset):
        raise JailError(f"no template named {template_name!r}")
    jc.zfs_destroy(dataset)
    return {"name": template_name, "dataset": dataset, "destroyed": True}


# ── mounts ──────────────────────────────────────────────────────────────────


def normalize_mounts(specs: Iterable[str] | None) -> list[dict[str, str]]:
    """Turn CLI specs like ``/path`` or ``/path:ro`` / ``/path:rw`` into mount rows."""
    out: list[dict[str, str]] = []
    seen_sources: set[str] = set()
    used_targets: set[str] = set()
    for spec in specs or []:
        text = str(spec).strip()
        if not text:
            continue
        mode = "ro"
        if ":" in text:
            head, tail = text.rsplit(":", 1)
            if tail in ("ro", "rw"):
                text, mode = head, tail
        source = os.path.abspath(os.path.expanduser(text))
        if not os.path.exists(source):
            raise JailError(f"mount source does not exist: {source}")
        if source in seen_sources:
            continue
        seen_sources.add(source)
        base = os.path.basename(source.rstrip("/")) or "work"
        target = "/mnt/" + base
        suffix = 2
        while target in used_targets:
            target = f"/mnt/{base}-{suffix}"
            suffix += 1
        used_targets.add(target)
        out.append({"source": source, "mode": mode, "target": target})
    return out


# ── ephemeral runs ──────────────────────────────────────────────────────────


def _teardown(jail_name: str, dataset: str, run_path: str) -> list[str]:
    """Remove mounts, the jail and its clone; returns leftover problems."""
    problems: list[str] = []
    for target in jc.umount_under(run_path):
        problems.append(f"could not unmount {target}")

    removed = False
    for _ in range(4):
        proc = jc.run(["jail", "-r", jail_name], timeout=60)
        if proc.returncode == 0:
            removed = True
            break
        text = (proc.stderr or "") + (proc.stdout or "")
        if "not found" in text or "does not exist" in text:
            removed = True
            break
        time.sleep(0.3)
    if not removed:
        problems.append(f"jail -r {jail_name} failed")

    for attempt in range(3):
        proc = jc.run(["zfs", "destroy", "-r", "-f", dataset], timeout=120)
        if proc.returncode == 0:
            break
        if "does not exist" in (proc.stderr or ""):
            break
        if attempt == 2:
            problems.append(f"zfs destroy {dataset}: {jc.fail_text(proc)}")
        else:
            time.sleep(0.5)
    return problems


def run_sandbox(
    services,
    command: str,
    *,
    template: str | None = None,
    network: bool | None = None,
    timeout: int | None = None,
    mounts: Iterable[str] | None = None,
    keep: bool = False,
    cwd: str | None = None,
) -> dict[str, Any]:
    """Run *command* inside a fresh jail clone and return its output."""
    cfg = read_config(services)
    jc.require_freebsd()
    if os.geteuid() != 0:
        raise JailError("jailbox run must run as root (jail(8) and ZFS need it)")
    for binary in ("jail", "jexec", "zfs"):
        if not jc.have(binary):
            raise JailError(f"{binary} not found — Jailbox needs FreeBSD with jails and ZFS")
    if not str(command or "").strip():
        raise JailError("a command is required, e.g. eva jailbox run \"uname -a\"")

    template_name = jc.valid_template_name(template or cfg.template)
    root = _root(cfg)
    template_dataset = f"{root}/templates/{template_name}"
    snapshot = f"{template_dataset}@{TEMPLATE_SNAPSHOT}"
    ready = any(row["name"] == template_name and row["ready"] for row in _template_rows(cfg))
    if not ready:
        raise JailError(
            f"template {template_name!r} is not ready — build it with: eva jailbox init --name {template_name}"
        )
    mount_list = normalize_mounts(mounts)
    use_network = cfg.network if network is None else bool(network)
    limit = max(5, min(3600, int(timeout if timeout is not None else cfg.timeout)))

    run_id = time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2)
    jail_name = SANDBOX_PREFIX + run_id
    runs_root = _runs_root(cfg)
    jc.zfs_create(runs_root)
    root_mountpoint = jc.zfs_mountpoint(root)
    run_path = f"{root_mountpoint.rstrip('/')}/runs/{run_id}"
    clone_dataset = f"{runs_root}/{run_id}"

    clone = jc.run(
        ["zfs", "clone", "-o", f"mountpoint={run_path}", snapshot, clone_dataset],
        timeout=120,
    )
    if clone.returncode != 0:
        raise JailError(f"zfs clone failed: {jc.fail_text(clone)}")
    try:
        jc.zfs_ensure_mounted(clone_dataset)
    except JailError:
        jc.zfs_destroy(clone_dataset)
        raise

    jail_args = [
        "jail", "-c",
        f"name={jail_name}",
        f"path={run_path}",
        f"host.hostname={jail_name}",
        "persist",
        "mount.devfs",
    ]
    if not use_network:
        jail_args.append("vnet")

    started = False
    exit_code: int | None = None
    stdout = ""
    stderr = ""
    error: str | None = None
    elapsed = 0.0
    kept = False
    problems: list[str] = []

    try:
        proc = jc.run(jail_args, timeout=60)
        if proc.returncode != 0:
            raise JailError(f"jail -c failed: {jc.fail_text(proc)}")
        started = True
        for _ in range(50):
            if jc.jail_exists(jail_name):
                break
            time.sleep(0.1)
        else:
            raise JailError(f"jail {jail_name} did not appear after jail -c")

        for mount in mount_list:
            target_abs = os.path.join(run_path, mount["target"].lstrip("/"))
            os.makedirs(target_abs, exist_ok=True)
            mount_proc = jc.run(
                ["mount", "-t", "nullfs", "-o", mount["mode"], mount["source"], target_abs], timeout=30
            )
            if mount_proc.returncode != 0:
                raise JailError(f"nullfs mount {mount['source']} failed: {jc.fail_text(mount_proc)}")

        workdir = cwd or (mount_list[0]["target"] if mount_list else None)
        shell_command = f"cd {shlex.quote(workdir)} && {command}" if workdir else command
        started_at = time.monotonic()
        proc = jc.run(["jexec", jail_name, "/bin/sh", "-c", shell_command], timeout=limit)
        elapsed = round(time.monotonic() - started_at, 2)
        exit_code = proc.returncode
        stdout = (proc.stdout or "")[: cfg.max_output]
        stderr = (proc.stderr or "")[: cfg.max_output]
    except JailError as exc:
        error = str(exc)
    finally:
        failed = error is not None or exit_code not in (0, None)
        kept = keep or (cfg.keep_on_failure and failed)
        if not kept:
            problems = _teardown(jail_name, clone_dataset, run_path)
        elif started:
            # leave the jail and clone in place for inspection
            pass

    result: dict[str, Any] = {
        "ok": error is None and exit_code == 0,
        "exit_code": exit_code,
        "stdout": stdout,
        "stderr": stderr,
        "timed_out": exit_code == 124,
        "seconds": elapsed,
        "jail": jail_name,
        "template": template_name,
        "network": use_network,
        "kept": kept,
        "path": run_path if kept else None,
        "dataset": clone_dataset if kept else None,
        "mounts": mount_list,
        "warnings": problems,
    }
    if error:
        result["error"] = error
    return result


def destroy_sandbox(services, target: str) -> dict[str, Any]:
    """Tear down a kept sandbox by jail name (``jb-...``) or run id."""
    cfg = read_config(services)
    jc.require_freebsd()
    text = str(target or "").strip()
    if not text:
        raise JailError("give a sandbox jail name or id")
    jail_name = text if text.startswith(SANDBOX_PREFIX) else SANDBOX_PREFIX + text
    run_id = jail_name[len(SANDBOX_PREFIX) :]
    jc.valid_jail_name(jail_name)
    dataset = f"{_runs_root(cfg)}/{run_id}"
    root_mountpoint = jc.zfs_mountpoint(_root(cfg))
    run_path = f"{root_mountpoint.rstrip('/')}/runs/{run_id}"
    problems = _teardown(jail_name, dataset, run_path)
    return {"jail": jail_name, "dataset": dataset, "destroyed": True, "problems": problems}


def gc(services) -> dict[str, Any]:
    """Remove every leftover sandbox jail (jb-*) and run clone under the dataset."""
    cfg = read_config(services)
    jc.require_freebsd()
    root = _root(cfg)
    removed_jails: list[str] = []
    removed_datasets: list[str] = []
    try:
        for jail in jc.list_jails():
            if jail.name.startswith(SANDBOX_PREFIX):
                proc = jc.run(["jail", "-r", jail.name], timeout=60)
                if proc.returncode == 0:
                    removed_jails.append(jail.name)
    except JailError:
        pass
    runs_root = _runs_root(cfg)
    proc = jc.run(["zfs", "list", "-H", "-t", "filesystem", "-o", "name", "-d", "1", runs_root], timeout=25)
    if proc.returncode == 0:
        for line in proc.stdout.splitlines():
            dataset = line.strip()
            if not dataset or dataset == runs_root:
                continue
            try:
                jc.zfs_destroy(dataset)
                removed_datasets.append(dataset)
            except JailError:
                pass
    return {"root": root, "jails": removed_jails, "datasets": removed_datasets}


def status(services) -> dict[str, Any]:
    cfg = read_config(services)
    info: dict[str, Any] = {
        "freebsd": jc.is_freebsd(),
        "dataset": cfg.dataset,
        "template": cfg.template,
        "network": cfg.network,
        "timeout": cfg.timeout,
        "templates": [],
        "running": [],
        "runs": [],
        "error": None,
    }
    if not jc.is_freebsd():
        info["error"] = f"this host is {jc.platform_name()}, not FreeBSD"
        return info
    if not cfg.dataset:
        info["error"] = "dataset is not configured (set plugins.entries.jailbox.settings.dataset)"
        return info
    try:
        info["templates"] = _template_rows(cfg)
    except JailError as exc:
        info["error"] = str(exc)
    try:
        info["running"] = [
            {"name": jail.name, "jid": jail.jid, "path": jail.path}
            for jail in jc.list_jails()
            if jail.name.startswith(SANDBOX_PREFIX)
        ]
    except JailError:
        pass
    proc = jc.run(["zfs", "list", "-H", "-t", "filesystem", "-o", "name,used,creation", "-d", "1", _runs_root(cfg)], timeout=25)
    if proc.returncode == 0:
        prefix = _runs_root(cfg) + "/"
        for line in proc.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) < 2:
                continue
            dataset = parts[0].strip()
            if dataset.startswith(prefix) and "/" not in dataset[len(prefix) :]:
                info["runs"].append(
                    {"dataset": dataset, "id": dataset[len(prefix) :], "used": parts[1].strip()}
                )
    return info
