"""FreeBSD jail and ZFS primitives shared by Eva's jail plugins.

Standard library only, no shell: every command is an argv list passed to
:func:`run`, which returns a ``subprocess.CompletedProcess`` in text mode and
turns a timeout into exit code 124 instead of raising.  Everything here is
read-only except the explicit action helpers (create/destroy/snapshot/...),
so a mistyped query cannot change the system.
"""

from __future__ import annotations

import glob
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field

DEFAULT_JAIL_CONF = "/etc/jail.conf"
DEFAULT_JAIL_CONF_D = "/etc/jail.conf.d"

# Markers used in "<jail>" and "<dataset>" values, e.g. jail/lvm.
_JAIL_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_DATASET_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/-]*$")
_SNAP_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_TEMPLATE_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,32}$")


class JailError(Exception):
    """A configuration, permission or FreeBSD command problem (user-facing message)."""


# ── process plumbing ────────────────────────────────────────────────────────


def platform_name() -> str:
    try:
        return os.uname().sysname
    except Exception:  # pragma: no cover - exotic platforms
        return sys.platform


def is_freebsd() -> bool:
    return platform_name() == "FreeBSD"


def require_freebsd() -> None:
    if not is_freebsd():
        raise JailError(f"this needs FreeBSD (jail(8) + ZFS); this host is {platform_name()}")


# Standard FreeBSD locations probed when PATH is bare (services often run with a
# minimal PATH that omits /usr/sbin or /usr/local/sbin, e.g. Adamantium's desktopctl).
_FALLBACK_BIN_DIRS = ("/usr/sbin", "/sbin", "/usr/local/sbin", "/usr/bin", "/bin", "/usr/local/bin")


def which(binary: str) -> str | None:
    """Locate a command on PATH or in the standard system directories."""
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


def desktopctl_path() -> str | None:
    """Adamantium's privileged host control tool (desktopctl), when installed."""
    return which("desktopctl")


def run(argv, *, timeout: float = 60.0, input_text: str | None = None, cwd: str | None = None):
    """Run *argv* without a shell; non-zero exit and timeouts come back as a result."""
    if isinstance(argv, str):
        argv = shlex.split(argv)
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
            cwd=cwd,
            errors="replace",
        )
    except FileNotFoundError as exc:
        raise JailError(f"{argv[0]}: command not found") from exc
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout if isinstance(exc.stdout, str) else (exc.stdout or b"").decode("utf-8", "replace")
        err = exc.stderr if isinstance(exc.stderr, str) else (exc.stderr or b"").decode("utf-8", "replace")
        return subprocess.CompletedProcess(argv, 124, out or "", (err or "") + f"\n[timed out after {timeout:g}s]")


def out_text(proc) -> str:
    return (proc.stdout or "").strip()


def err_text(proc) -> str:
    return (proc.stderr or "").strip()


def fail_text(proc) -> str:
    """One compact description of a failed command."""
    text = err_text(proc) or out_text(proc) or f"exit status {proc.returncode}"
    return " ".join(text.split())[:500]


def must(proc, what: str):
    if proc.returncode != 0:
        raise JailError(f"{what} failed: {fail_text(proc)}")
    return proc


# ── names ───────────────────────────────────────────────────────────────────


def valid_jail_name(name: str) -> str:
    text = str(name or "").strip()
    if not _JAIL_NAME_RE.match(text):
        raise JailError(f"invalid jail name {name!r} (letters, digits, _ . - only)")
    return text


def valid_dataset(dataset: str) -> str:
    text = str(dataset or "").strip().strip("/")
    if not text or " " in text or not _DATASET_RE.match(text):
        raise JailError(f"invalid ZFS dataset name {dataset!r} (looks like pool/path)")
    return text


def valid_template_name(name: str) -> str:
    text = str(name or "").strip().lower()
    if not _TEMPLATE_NAME_RE.match(text):
        raise JailError(f"invalid template name {name!r} (lowercase letters, digits, _ . - only)")
    return text


def valid_snapshot_name(name: str) -> str:
    text = str(name or "").strip()
    if not _SNAP_NAME_RE.match(text):
        raise JailError(f"invalid snapshot name {name!r}")
    return text


# ── jls ─────────────────────────────────────────────────────────────────────


@dataclass
class JailInfo:
    name: str = ""
    jid: str = ""
    hostname: str = ""
    path: str = ""
    ip4: list[str] = field(default_factory=list)
    ip6: list[str] = field(default_factory=list)

    @property
    def label(self) -> str:
        return self.name or self.jid


JLS_FIELDS = ["name", "jid", "host.hostname", "path", "ip4.addr", "ip6.addr"]


def _split_addrs(raw: str) -> list[str]:
    text = (raw or "").strip().strip('"')
    if not text or text == "-":
        return []
    return [part for part in (p.strip() for p in text.split(",")) if part and part != "-"]


def parse_jls(output: str) -> list[JailInfo]:
    """Parse ``jls -nq name jid host.hostname path ip4.addr ip6.addr`` output."""
    jails: list[JailInfo] = []
    for line in (output or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            tokens = shlex.split(line)
        except ValueError:
            tokens = line.split()
        values: dict[str, str] = {}
        for token in tokens:
            if "=" in token:
                key, value = token.split("=", 1)
                values[key] = value
        name = values.get("name", "")
        jid = values.get("jid", "")
        if name == "-":
            name = ""
        if jid == "-":
            jid = ""
        if not name and not jid:
            continue
        jails.append(
            JailInfo(
                name=name,
                jid=jid,
                hostname=values.get("host.hostname", ""),
                path=values.get("path", ""),
                ip4=_split_addrs(values.get("ip4.addr", "")),
                ip6=_split_addrs(values.get("ip6.addr", "")),
            )
        )
    return jails


def list_jails() -> list[JailInfo]:
    """Active jails, from ``jls``. Raises JailError when jls is missing or fails."""
    proc = run(["jls", "-nq", *JLS_FIELDS], timeout=20)
    if proc.returncode != 0:
        raise JailError(f"jls failed: {fail_text(proc)}")
    return parse_jls(proc.stdout)


def find_jail(name: str) -> JailInfo | None:
    """The active jail whose name or jid equals *name* (None when not running)."""
    want = str(name or "").strip()
    if not want:
        return None
    for jail in list_jails():
        if jail.name == want or jail.jid == want:
            return jail
    return None


def jail_exists(name: str) -> bool:
    return find_jail(name) is not None


# ── jail.conf ───────────────────────────────────────────────────────────────


@dataclass
class JailConf:
    """Parsed jail.conf: top-level defaults, wildcard blocks, named jails."""

    defaults: dict[str, str] = field(default_factory=dict)
    jails: dict[str, dict[str, str]] = field(default_factory=dict)

    def names(self) -> list[str]:
        return sorted(name for name in self.jails if "*" not in name and not name.startswith("$"))

    def _wildcards_for(self, name: str) -> list[dict[str, str]]:
        blocks = []
        for key, params in self.jails.items():
            if key == "*":
                blocks.append(params)
            elif key.endswith(".*") and (name == key[:-2] or name.startswith(key[:-1])):
                blocks.append(params)
        return blocks

    def params_for(self, name: str) -> dict[str, str]:
        """Effective parameters for *name*: defaults, matching wildcards, its block."""
        merged: dict[str, str] = dict(self.defaults)
        for block in self._wildcards_for(name):
            merged.update(block)
        merged.update(self.jails.get(name, {}))
        variables = {key.lstrip("$"): value for key, value in merged.items() if key.startswith("$")}
        variables["name"] = str(name)
        hostname = merged.get("host.hostname", name)
        variables["host.hostname"] = _expand(hostname, {**variables, "name": name})
        return {key: _expand(value, variables) for key, value in merged.items() if not key.startswith("$")}


_VAR_RE = re.compile(r"\$\{([A-Za-z0-9_.]+)\}|\$([A-Za-z0-9_.]+)")


def _expand(value: str, variables: dict[str, str]) -> str:
    def replace(match: re.Match) -> str:
        key = match.group(1) or match.group(2)
        return variables.get(key, match.group(0))

    return _VAR_RE.sub(replace, value)


def parse_jail_conf(text: str) -> JailConf:
    """Parse jail.conf(5) syntax: ``name { key = value; flag; }`` plus top-level defaults.

    Quoted values, ``#`` comments, line continuations and ``;``-separated statements
    are handled.  ``.include`` lines and anything else outside a block are skipped
    (we read the include directory ourselves).
    """
    conf = JailConf()
    current: dict[str, str] | None = None
    buffer: list[str] = []
    quote: str | None = None
    i = 0
    length = len(text)

    def flush(block: dict[str, str] | None) -> None:
        nonlocal buffer
        stmt = " ".join("".join(buffer).split())
        buffer = []
        if not stmt:
            return
        if block is None:
            if stmt.startswith(".include") or "{" in stmt or "}" in stmt:
                return
            block = conf.defaults
        if "=" in stmt:
            key, value = stmt.split("=", 1)
            key = key.strip()
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                value = value[1:-1]
            if key:
                block[key] = value
        else:
            block[stmt] = "1"

    while i < length:
        ch = text[i]
        if quote is not None:
            buffer.append(ch)
            if ch == quote:
                quote = None
        elif ch in ("'", '"'):
            quote = ch
            buffer.append(ch)
        elif ch == "#":
            while i < length and text[i] != "\n":
                i += 1
            continue
        elif ch == "\\" and i + 1 < length and text[i + 1] == "\n":
            i += 2
            continue
        elif ch == "{":
            name = " ".join("".join(buffer).split())
            buffer = []
            if not name:
                current = None
            else:
                current = conf.jails.setdefault(name, {})
        elif ch == "}":
            flush(current)
            current = None
        elif ch in (";", "\n"):
            flush(current)
        else:
            buffer.append(ch)
        i += 1
    flush(current)
    return conf


def load_jail_conf(conf: str = DEFAULT_JAIL_CONF, conf_d: str = DEFAULT_JAIL_CONF_D) -> JailConf:
    """Parse jail.conf and jail.conf.d/*.conf into one merged JailConf."""
    files: list[str] = []
    if conf and os.path.isfile(conf):
        files.append(conf)
    if conf_d and os.path.isdir(conf_d):
        files.extend(sorted(glob.glob(os.path.join(conf_d, "*.conf"))))
    merged = JailConf()
    for path in files:
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as handle:
                parsed = parse_jail_conf(handle.read())
        except OSError:
            continue
        for key, value in parsed.defaults.items():
            merged.defaults.setdefault(key, value)
        for name, params in parsed.jails.items():
            merged.jails.setdefault(name, {}).update(params)
    return merged


def jail_path_from_conf(name: str, conf: JailConf | None = None) -> str:
    """The configured path of a jail from jail.conf (empty when unknown)."""
    tables = conf or load_jail_conf()
    return tables.params_for(name).get("path", "")


# ── mounts ──────────────────────────────────────────────────────────────────


def mounts_under(prefix: str) -> list[str]:
    """Mount targets at or below *prefix*, deepest first (from ``mount`` output)."""
    proc = run(["mount"], timeout=20)
    if proc.returncode != 0:
        return []
    bare = prefix.rstrip("/")
    below = bare + "/"
    targets: list[str] = []
    for line in proc.stdout.splitlines():
        if " on " not in line:
            continue
        target = line.split(" on ", 1)[1].split(" (", 1)[0].strip()
        if target == bare or target.startswith(below):
            targets.append(target)
    return sorted(set(targets), key=len, reverse=True)


def umount_under(prefix: str) -> list[str]:
    """Force-unmount everything at or below *prefix*; returns remaining targets."""
    remaining: list[str] = []
    for target in mounts_under(prefix):
        proc = run(["umount", "-f", target], timeout=30)
        if proc.returncode != 0:
            text = (proc.stderr or "") + (proc.stdout or "")
            if "not mounted" not in text and "not a file system" not in text:
                remaining.append(target)
    return remaining


# ── ZFS ─────────────────────────────────────────────────────────────────────


def zfs_available() -> bool:
    return have("zfs")


def zfs_exists(dataset: str) -> bool:
    return run(["zfs", "list", "-H", "-o", "name", "-t", "filesystem", dataset], timeout=20).returncode == 0


def zfs_mountpoint(dataset: str) -> str:
    proc = run(["zfs", "list", "-H", "-o", "mountpoint", "-t", "filesystem", dataset], timeout=20)
    must(proc, f"zfs list {dataset}")
    value = out_text(proc)
    if not value or value in ("none", "legacy", "-"):
        raise JailError(f"ZFS dataset {dataset} has no automatic mountpoint")
    return value


def zfs_create(dataset: str) -> None:
    dataset = valid_dataset(dataset)
    if zfs_exists(dataset):
        return
    must(run(["zfs", "create", "-p", dataset], timeout=120), f"zfs create {dataset}")


def zfs_mounted(dataset: str) -> bool:
    state = out_text(run(["zfs", "list", "-H", "-o", "mounted", "-t", "filesystem", dataset], timeout=20))
    return state == "yes"


def zfs_ensure_mounted(dataset: str) -> str:
    """Make sure *dataset* is mounted; returns its mountpoint."""
    mountpoint = zfs_mountpoint(dataset)
    if not zfs_mounted(dataset):
        must(run(["zfs", "mount", dataset], timeout=60), f"zfs mount {dataset}")
    return mountpoint


def zfs_destroy(dataset: str, *, recursive: bool = True) -> None:
    dataset = valid_dataset(dataset)
    argv = ["zfs", "destroy"]
    if recursive:
        argv.append("-r")
    argv.extend(["-f", dataset])
    proc = run(argv, timeout=120)
    if proc.returncode != 0 and "does not exist" not in (proc.stderr or ""):
        raise JailError(f"zfs destroy {dataset} failed: {fail_text(proc)}")


def zfs_snapshot(dataset: str, snapshot: str) -> str:
    snapshot = valid_snapshot_name(snapshot)
    name = f"{dataset}@{snapshot}"
    must(run(["zfs", "snapshot", name], timeout=60), f"zfs snapshot {name}")
    return name


def zfs_snapshots(dataset: str) -> list[dict[str, str]]:
    """Direct snapshots of *dataset*, oldest first (``zfs list -s creation``)."""
    proc = run(
        ["zfs", "list", "-H", "-t", "snapshot", "-o", "name,creation,used", "-s", "creation", "-d", "1", dataset],
        timeout=30,
    )
    if proc.returncode != 0:
        return []
    out: list[dict[str, str]] = []
    for line in proc.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        full = parts[0].strip()
        if "@" not in full:
            continue
        owner, snap = full.split("@", 1)
        if owner != dataset:
            continue
        out.append(
            {
                "name": full,
                "dataset": owner,
                "snapshot": snap,
                "creation": parts[1].strip(),
                "used": parts[2].strip() if len(parts) > 2 else "",
            }
        )
    return out


def dataset_for_path(path: str) -> str | None:
    """The ZFS dataset whose mountpoint is *path* (None for UFS paths)."""
    if not path:
        return None
    proc = run(["zfs", "list", "-H", "-o", "name", "-t", "filesystem", path], timeout=20)
    if proc.returncode != 0:
        return None
    value = out_text(proc)
    return value or None


# ── starting and stopping configured jails ──────────────────────────────────


def conf_d_entry(name: str, conf_d: str = DEFAULT_JAIL_CONF_D) -> str | None:
    """Path of /etc/jail.conf.d/NAME.conf when present (Adamantium standalone jail style)."""
    if not conf_d:
        return None
    path = os.path.join(conf_d, f"{name}.conf")
    return path if os.path.isfile(path) else None


def wait_for_jail(name: str, present: bool, timeout: float = 8.0, interval: float = 0.2) -> bool:
    """Poll jls until jail *name* is present (or absent); False on timeout."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            found = find_jail(name) is not None
        except JailError:
            found = False
        if found == present:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(interval)


def start_jail(name: str, *, conf_d: str = DEFAULT_JAIL_CONF_D, timeout: float = 180.0) -> dict:
    """Start a configured jail by name; returns {"name", "method"}.

    Tries, in order: Adamantium's ``desktopctl jail start NAME`` (when desktopctl
    exists and the jail has a jail.conf.d entry — it applies the host workload and
    CPU-binding policy), then ``service jail start NAME``, then
    ``service jail onestart NAME`` (works when jail_enable is NO — Adamantium's
    desktop starts jails this way), then ``jail -c NAME``.  Every attempt is
    verified against jls; the rc.d script exits 0 even when a jail fails to start.
    """
    jail_name = valid_jail_name(name)
    if find_jail(jail_name) is not None:
        return {"name": jail_name, "method": "already-running"}
    attempts: list[tuple[str, list[str]]] = []
    desktopctl = desktopctl_path()
    if desktopctl and conf_d_entry(jail_name, conf_d):
        attempts.append(("desktopctl", [desktopctl, "jail", "start", jail_name]))
    attempts.extend(
        [
            ("service", ["service", "jail", "start", jail_name]),
            ("onestart", ["service", "jail", "onestart", jail_name]),
            ("jail", ["jail", "-c", jail_name]),
        ]
    )
    failures: list[str] = []
    for method, argv in attempts:
        proc = run(argv, timeout=timeout)
        if proc.returncode == 0 and wait_for_jail(jail_name, True):
            return {"name": jail_name, "method": method}
        detail = fail_text(proc) if proc.returncode != 0 else "jail did not appear in jls"
        failures.append(f"{method}: {detail}")
    raise JailError(f"could not start {jail_name} — " + "; ".join(failures))


def stop_jail(name: str, *, conf_d: str = DEFAULT_JAIL_CONF_D, timeout: float = 180.0) -> dict:
    """Stop a running jail by name; returns {"name", "method"}.

    Tries Adamantium's ``desktopctl jail stop NAME JID`` (when desktopctl exists,
    the jail has a jail.conf.d entry and jls reports its jid), then
    ``service jail stop NAME``, ``service jail onestop NAME`` and ``jail -r NAME``.
    """
    jail_name = valid_jail_name(name)
    jail = find_jail(jail_name)
    if jail is None:
        return {"name": jail_name, "method": "not-running"}
    attempts: list[tuple[str, list[str]]] = []
    desktopctl = desktopctl_path()
    if desktopctl and conf_d_entry(jail_name, conf_d) and jail.jid:
        attempts.append(("desktopctl", [desktopctl, "jail", "stop", jail_name, jail.jid]))
    attempts.extend(
        [
            ("service", ["service", "jail", "stop", jail_name]),
            ("onestop", ["service", "jail", "onestop", jail_name]),
            ("jail", ["jail", "-r", jail_name]),
        ]
    )
    failures: list[str] = []
    for method, argv in attempts:
        proc = run(argv, timeout=timeout)
        if wait_for_jail(jail_name, False):
            return {"name": jail_name, "method": method}
        detail = fail_text(proc) if proc.returncode != 0 else "jail still listed by jls"
        failures.append(f"{method}: {detail}")
    raise JailError(f"could not stop {jail_name} — " + "; ".join(failures))
