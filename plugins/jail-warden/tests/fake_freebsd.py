"""A tiny in-memory FreeBSD (jls / jail / zfs / jexec / mount) simulator.

The plugin code calls ``jail_core.run(argv, ...)`` for every external command;
``FakeFreeBSD.install(monkeypatch)`` swaps that for this dispatcher so tests can
exercise the real code paths without FreeBSD.  It understands just the commands
and flags the plugins use and answers like the real tools do (207-style output
shapes, tabs between zfs columns, non-zero exits with stderr).
"""

from __future__ import annotations

import os
import shlex
import subprocess
from pathlib import Path



def _proc(argv, code=0, out="", err=""):
    return subprocess.CompletedProcess(argv, code, out, err)


class FakeFreeBSD:
    def __init__(self, root):
        self.root = Path(root)
        self.datasets = {}   # name -> {"mountpoint", "mounted", "used", "creation"}
        self.snapshots = []  # [{"dataset","snapshot","creation","used"}]
        self.jails = {}      # name -> {"name","jid","hostname","path"}
        self.mounts = []     # [{"source","target","mode"}]
        self.conf_jails = {} # name -> {"path": ...} — entries a "service jail start" can start
        self.calls = []
        self._next_jid = 2
        self._clock = 0
        self.jexec_reply = lambda command: (0, "FreeBSD jailbox\n", "")
        self._seq = 0
        # Optional jls overrides: set jls_output to a literal string (with
        # jls_rc/jls_stderr) to exercise parse_jls variants / jls failures.
        self.jls_output = None
        self.jls_rc = 0
        self.jls_stderr = ""

    # ── install ─────────────────────────────────────────────────────────

    def install(self, monkeypatch, jc):
        monkeypatch.setattr(jc, "run", self.run)
        monkeypatch.setattr(jc, "is_freebsd", lambda: True)
        monkeypatch.setattr(jc, "platform_name", lambda: "FreeBSD")
        monkeypatch.setattr(jc, "have", lambda binary: True)
        monkeypatch.setattr(jc, "which", lambda binary: binary)
        monkeypatch.setattr(os, "geteuid", lambda: 0)
        return self

    # ── helpers ─────────────────────────────────────────────────────────

    def _stamp(self) -> str:
        self._clock += 1
        return f"Thu Dec 31 19:{self._clock:02d}:00 2026"

    def _dataset_row(self, name: str, columns: list[str]) -> str:
        data = self.datasets[name]
        values = {
            "name": name,
            "used": data.get("used", "128K"),
            "avail": data.get("avail", "10G"),
            "creation": data.get("creation", "Thu Dec 31 12:00:00 2026"),
            "mountpoint": data.get("mountpoint", ""),
            "mounted": "yes" if data.get("mounted") else "no",
        }
        return "\t".join(values.get(col, "") for col in columns)

    def _children(self, target: str) -> list[str]:
        prefix = target + "/"
        return sorted(d for d in self.datasets if d.startswith(prefix) and "/" not in d[len(prefix):])

    # ── dispatcher ──────────────────────────────────────────────────────

    def run(self, argv, *, timeout=60.0, input_text=None, cwd=None):
        if isinstance(argv, str):
            argv = shlex.split(argv)
        argv = [str(a) for a in argv]
        self.calls.append(argv)
        handler = getattr(self, "_cmd_" + argv[0].replace("-", "_"), None)
        if handler is None:
            # Strict simulator: an unimplemented command must fail loudly
            # here, never silently succeed (or fail) like a real binary.
            raise AssertionError(
                f"FakeFreeBSD: unknown command {argv[0]!r} in {argv!r} — extend the simulator"
            )
        try:
            return handler(argv)
        except Exception as exc:  # surface simulator bugs loudly
            raise AssertionError(f"FakeFreeBSD cannot handle {argv}: {exc}") from exc

    # ── jls ─────────────────────────────────────────────────────────────

    def _cmd_jls(self, argv):
        args = argv[1:]
        if "-c" in args:
            name = args[args.index("-j") + 1]
            if name in self.jails:
                return _proc(argv, 0)
            return _proc(argv, 1, "", f"jls: jail not found\n")
        if self.jls_output is not None:
            return _proc(argv, self.jls_rc, self.jls_output, self.jls_stderr)
        def _addrs(value):
            if not value:
                return "-"
            if isinstance(value, (list, tuple)):
                return ",".join(str(v) for v in value) or "-"
            return str(value)
        lines = []
        for name, jail in sorted(self.jails.items()):
            lines.append(
                f"name={name} jid={jail['jid']} "
                f"host.hostname={shlex.quote(str(jail.get('hostname', name)))} "
                f"path={shlex.quote(str(jail['path']))} "
                f"ip4.addr={_addrs(jail.get('ip4'))} ip6.addr={_addrs(jail.get('ip6'))}"
            )
        return _proc(argv, 0, "\n".join(lines) + ("\n" if lines else ""))

    # ── jail ────────────────────────────────────────────────────────────

    def _cmd_jail(self, argv):
        args = argv[1:]
        if not args:
            return _proc(argv, 1, "", "usage: jail ...\n")
        if args[0] == "-c":
            params = {}
            for token in args[1:]:
                if "=" in token:
                    key, value = token.split("=", 1)
                    params[key] = value
            name = params.get("name")
            if not name and len(args) == 2 and "=" not in args[1]:
                name = args[1]
                spec = self.conf_jails.get(name)
                if spec is None:
                    return _proc(argv, 1, "", f"jail: {name}: not found in jail.conf\n")
                params = {
                    "name": name,
                    "path": spec.get("path", ""),
                    "host.hostname": spec.get("hostname", name),
                }
            if not name:
                return _proc(argv, 1, "", "jail: -c needs a name= parameter in this simulator\n")
            if name in self.jails:
                return _proc(argv, 1, "", f"jail: {name}: already exists\n")
            path = params.get("path", "")
            self.jails[name] = {
                "name": name,
                "jid": str(self._next_jid),
                "hostname": params.get("host.hostname", name),
                "path": path,
            }
            self._next_jid += 1
            return _proc(argv, 0)
        if args[0] == "-r":
            name = args[1] if len(args) > 1 else ""
            if name in self.jails:
                del self.jails[name]
                return _proc(argv, 0)
            return _proc(argv, 1, "", f"jail: {name!r}: not found\n")
        return _proc(argv, 1, "", "jail: unsupported in simulator\n")

    # ── jexec ───────────────────────────────────────────────────────────

    def _cmd_jexec(self, argv):
        if len(argv) < 4:
            return _proc(argv, 1, "", "usage: jexec jail command\n")
        name = argv[1]
        if name not in self.jails:
            return _proc(argv, 1, "", f"jexec: jail {name!r} not found\n")
        command = argv[-1]
        code, out, err = self.jexec_reply(command)
        return _proc(argv, code, out, err)

    # ── zfs ─────────────────────────────────────────────────────────────

    def _cmd_zfs(self, argv):
        sub = argv[1] if len(argv) > 1 else ""
        if sub == "list":
            return self._zfs_list(argv)
        if sub == "create":
            target = argv[-1]
            parts = target.split("/")
            for i in range(1, len(parts) + 1):
                name = "/".join(parts[:i])
                if name not in self.datasets:
                    self.datasets[name] = {
                        "mountpoint": str(self.root / name),
                        "mounted": False,
                        "used": "24K",
                        "creation": "Thu Dec 31 12:00:00 2026",
                    }
            return _proc(argv, 0)
        if sub == "mount":
            target = argv[-1]
            if target not in self.datasets:
                return _proc(argv, 1, "", f"cannot open '{target}': dataset does not exist\n")
            self.datasets[target]["mounted"] = True
            Path(self.datasets[target]["mountpoint"]).mkdir(parents=True, exist_ok=True)
            return _proc(argv, 0)
        if sub == "snapshot":
            full = argv[-1]
            dataset, _, snap = full.partition("@")
            if dataset not in self.datasets or not snap:
                return _proc(argv, 1, "", f"cannot open '{full}': dataset does not exist\n")
            if any(s["dataset"] == dataset and s["snapshot"] == snap for s in self.snapshots):
                return _proc(argv, 1, "", f"cannot create snapshot '{full}': dataset already exists\n")
            self.snapshots.append(
                {"dataset": dataset, "snapshot": snap, "creation": self._stamp(), "used": "0B"}
            )
            return _proc(argv, 0)
        if sub == "clone":
            args = argv[2:]
            mountpoint = ""
            plain = []
            i = 0
            while i < len(args):
                if args[i] == "-o":
                    option = args[i + 1]
                    if option.startswith("mountpoint="):
                        mountpoint = option.split("=", 1)[1]
                    i += 2
                    continue
                if args[i].startswith("-"):
                    i += 1
                    continue
                plain.append(args[i])
                i += 1
            snap_ref, clone = plain[0], plain[1]
            dataset, _, snap = snap_ref.partition("@")
            if not any(s["dataset"] == dataset and s["snapshot"] == snap for s in self.snapshots):
                return _proc(argv, 1, "", f"cannot open '{snap_ref}': dataset does not exist\n")
            self.datasets[clone] = {
                "mountpoint": mountpoint or str(self.root / clone),
                "mounted": False,
                "used": "128K",
                "creation": "Thu Dec 31 12:00:00 2026",
            }
            return _proc(argv, 0)
        if sub == "rollback":
            args = [a for a in argv[2:] if not a.startswith("-")]
            target = args[-1]
            dataset, _, snap = target.partition("@")
            order = [s["snapshot"] for s in self.snapshots if s["dataset"] == dataset]
            if dataset not in self.datasets or snap not in order:
                return _proc(argv, 1, "", f"cannot open '{target}': dataset does not exist\n")
            newer = set(order[order.index(snap) + 1 :])
            self.snapshots = [
                s for s in self.snapshots if not (s["dataset"] == dataset and s["snapshot"] in newer)
            ]
            return _proc(argv, 0)
        if sub == "destroy":
            args = [a for a in argv[2:] if not a.startswith("-")]
            target = args[-1]
            if "@" in target:
                dataset, _, snap = target.partition("@")
                before = len(self.snapshots)
                self.snapshots = [
                    s for s in self.snapshots if not (s["dataset"] == dataset and s["snapshot"] == snap)
                ]
                if len(self.snapshots) == before:
                    return _proc(argv, 1, "", f"cannot open '{target}': dataset does not exist\n")
                return _proc(argv, 0)
            if target not in self.datasets:
                return _proc(argv, 1, "", f"cannot open '{target}': dataset does not exist\n")
            if "-r" in argv:
                prefix = target + "/"
                doomed = [target] + sorted(d for d in self.datasets if d.startswith(prefix))
            else:
                doomed = [target]
            for name in doomed:
                self.datasets.pop(name, None)
                self.snapshots = [s for s in self.snapshots if s["dataset"] != name]
            return _proc(argv, 0)
        return _proc(argv, 1, "", f"zfs: unsupported subcommand {sub}\n")

    def _zfs_list(self, argv):
        args = argv[2:]
        options = {}
        plain = []
        i = 0
        while i < len(args):
            token = args[i]
            if token in ("-o", "-t", "-d", "-s"):
                options[token] = args[i + 1]
                i += 2
                continue
            if token.startswith("-") and token != "-":
                options[token] = "1"
                i += 1
                continue
            plain.append(token)
            i += 1
        target = plain[-1] if plain else None
        kind = options.get("-t", "filesystem")
        columns = options.get("-o", "name").split(",")
        if kind == "snapshot":
            if target not in self.datasets:
                return _proc(argv, 1, "", f"cannot open '{target}': dataset does not exist\n")
            rows = [s for s in self.snapshots if s["dataset"] == target]
            lines = []
            for s in rows:
                values = {
                    "name": f"{s['dataset']}@{s['snapshot']}",
                    "creation": s.get("creation", ""),
                    "used": s.get("used", ""),
                }
                lines.append("\t".join(values.get(c, "") for c in columns))
            return _proc(argv, 0, "\n".join(lines) + ("\n" if lines else ""))
        if target not in self.datasets:
            by_mount = [name for name, d in self.datasets.items() if d.get("mountpoint") == target]
            if by_mount:
                target = by_mount[0]
            else:
                return _proc(argv, 1, "", f"cannot open '{target}': dataset does not exist\n")
        names = [target]
        if "-d" in options:
            names += self._children(target)
        return _proc(argv, 0, "\n".join(self._dataset_row(n, columns) for n in names) + "\n")

    # ── mount / umount ──────────────────────────────────────────────────

    def _cmd_mount(self, argv):
        if len(argv) == 1:
            lines = [
                f"{m['source']} on {m['target']} (nullfs, local)"
                for m in self.mounts
            ]
            return _proc(argv, 0, "\n".join(lines) + ("\n" if lines else ""))
        if "-t" in argv and "nullfs" in argv:
            rest = argv[argv.index("nullfs") + 3 :]
            source, target = rest[-2], rest[-1]
            mode = "rw"
            if "-o" in argv:
                mode = argv[argv.index("-o") + 1]
            self.mounts.append({"source": source, "target": target, "mode": mode})
            return _proc(argv, 0)
        return _proc(argv, 1, "", "mount: unsupported in simulator\n")

    def _cmd_umount(self, argv):
        target = argv[-1]
        before = len(self.mounts)
        self.mounts = [m for m in self.mounts if m["target"] != target]
        if len(self.mounts) == before:
            return _proc(argv, 1, "", f"umount: {target}: not mounted\n")
        return _proc(argv, 0)

    # ── tar / service ───────────────────────────────────────────────────

    def _cmd_tar(self, argv):
        if "-C" in argv:
            destination = Path(argv[argv.index("-C") + 1])
            (destination / "etc").mkdir(parents=True, exist_ok=True)
            (destination / "etc" / "rc").write_text("# fake rc\n")
            (destination / "bin").mkdir(exist_ok=True)
            (destination / "bin" / "sh").write_text("# fake sh\n")
        return _proc(argv, 0)

    def _cmd_service(self, argv):
        # service jail start|stop|restart NAME
        if len(argv) >= 4 and argv[1] == "jail":
            action, name = argv[2], argv[3]
            if action in ("start", "onestart", "restart"):
                if action == "restart" and name in self.jails:
                    del self.jails[name]
                spec = self.conf_jails.get(name)
                if spec is None:
                    return _proc(argv, 1, "", f"jail: unknown jail {name}\n")
                self.jails[name] = {
                    "name": name,
                    "jid": str(self._next_jid),
                    "hostname": spec.get("hostname", name),
                    "path": spec.get("path", ""),
                }
                self._next_jid += 1
                return _proc(argv, 0, f"Starting jails: {name}.\n")
            if action in ("stop", "onestop"):
                if name in self.jails:
                    del self.jails[name]
                    return _proc(argv, 0, f"Stopping jails: {name}.\n")
                return _proc(argv, 1, "", f"jail: {name}: not running\n")
        return _proc(argv, 1, "", "service: unsupported in simulator\n")

    def _cmd_desktopctl(self, argv):
        # Adamantium: desktopctl jail start NAME | desktopctl jail stop NAME JID
        args = argv[1:]
        if len(args) == 3 and args[0] == "jail" and args[1] == "start":
            name = args[2]
            if name in self.jails:
                return _proc(argv, 0, self.jails[name]["jid"] + "\n")
            spec = self.conf_jails.get(name)
            if spec is None:
                return _proc(argv, 1, "", "desktopctl: expected a standalone jail configuration\n")
            self.jails[name] = {
                "name": name,
                "jid": str(self._next_jid),
                "hostname": spec.get("hostname", name),
                "path": spec.get("path", ""),
            }
            self._next_jid += 1
            return _proc(argv, 0, self.jails[name]["jid"] + "\n")
        if len(args) == 4 and args[0] == "jail" and args[1] == "stop":
            name, jid = args[2], args[3]
            if name in self.jails and self.jails[name]["jid"] == jid:
                del self.jails[name]
                return _proc(argv, 0)
            return _proc(argv, 1, "", "desktopctl: the selected jail changed\n")
        return _proc(argv, 1, "", "desktopctl: unsupported in simulator\n")
