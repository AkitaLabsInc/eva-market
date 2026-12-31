"""Soul Courier — export Eva's sealed soul archive and courier it to other devices.

``eva soul-courier`` commands:

    status                       archive folder, last export, targets and their last push
    export                       write a sealed soul archive now
    send [TARGET] [--fresh]      push the newest archive (--fresh exports first); no TARGET = all
    target list|add|remove       manage destinations: local, rsync, scp, taildrop, rclone
    pull TARGET                  fetch the newest archive from a target into the archive folder

The archive itself is made by the host's own Eva CLI (``eva profile export --seal``), so the
format, the naming (``eva-<host>-<date>-soul.tar.gz``) and the restore path
(``eva setup --import``) stay core's. Sealing uses a per-host key file; keep a copy somewhere
safe, because an archive cannot be restored without it.
"""

from __future__ import annotations

import os
import secrets
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult, Plugin

plugin = Plugin()

KINDS = ("local", "rsync", "scp", "taildrop", "rclone")
DEFAULT_KEY = "~/.config/eva-soul.key"
SOUL_SUFFIXES = ("-soul.tar.gz", "-soul.tgz")


# ── helpers ──────────────────────────────────────────────────────────────────


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _archives(ctx: CliContext) -> Path:
    folder = Path(ctx.services.data_dir) / "archives"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _is_soul_archive(name: str) -> bool:
    return name.endswith(SOUL_SUFFIXES) or name.endswith(".eva")


def _latest(ctx: CliContext) -> Path | None:
    files = [p for p in _archives(ctx).iterdir() if p.is_file() and _is_soul_archive(p.name)]
    return max(files, key=lambda p: p.stat().st_mtime) if files else None


def _targets(ctx: CliContext) -> list[dict[str, Any]]:
    raw = ctx.services.state.get("targets", [])
    out: list[dict[str, Any]] = []
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict) and item.get("name") and item.get("kind") and item.get("dest"):
                out.append(dict(item))
    return out


def _save_targets(ctx: CliContext, targets: list[dict[str, Any]]) -> None:
    ctx.services.state.set("targets", targets)


def _key_path(ctx: CliContext) -> Path:
    """The seal key file: the ``key_file`` plugin setting, else the path remembered in plugin
    state, else ``~/.config/eva-soul.key``. A setting value is remembered in plugin state too, so
    it survives ``eva plugins remove`` (which clears the plugin's settings entry)."""
    override = ctx.services.settings.get("key_file")
    if override:
        resolved = str(Path(str(override)).expanduser())
        if ctx.services.state.get("key_file") != resolved:
            ctx.services.state.set("key_file", resolved)
        return Path(resolved)
    stored = ctx.services.state.get("key_file")
    if isinstance(stored, str) and stored.strip():
        return Path(stored).expanduser()
    return Path(DEFAULT_KEY).expanduser()


def _passphrase(ctx: CliContext) -> str:
    path = _key_path(ctx)
    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(secrets.token_urlsafe(32) + "\n")
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    return path.read_text().strip()


def _cli() -> list[str]:
    for name in ("eva", "hermes"):
        exe = shutil.which(name)
        if exe:
            return [exe]
    return [sys.executable, "-m", "hermes_cli.main"]


def _env(ctx: CliContext) -> dict[str, str]:
    env = dict(os.environ)
    try:
        env["HERMES_HOME"] = str(ctx.services.profile_home)
    except Exception:  # profile_home is best effort; the CLI falls back to its own default
        pass
    return env


def _tail(text: str) -> str:
    lines = [line for line in (text or "").strip().splitlines() if line.strip()]
    return lines[-1] if lines else "no output"


def _export(ctx: CliContext) -> tuple[Path | None, str]:
    """Run ``eva profile export <profile> -o … --seal`` with the key file; returns (path, error)."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    host = (socket.gethostname().split(".")[0] or "host").replace(" ", "-")
    out = _archives(ctx) / f"eva-{host}-{stamp}-soul.tar.gz"
    argv = [*_cli(), "profile", "export", ctx.services.profile, "-o", str(out), "--seal",
            "--passphrase-stdin"]
    try:
        proc = subprocess.run(argv, input=_passphrase(ctx) + "\n", text=True,
                              capture_output=True, timeout=900, env=_env(ctx))
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, f"export failed: {exc}"
    if proc.returncode != 0 or not out.is_file():
        return None, f"export failed: {_tail(proc.stderr or proc.stdout)}"
    ctx.services.state.set("last_export", {
        "at": _now(), "path": str(out), "size": out.stat().st_size})
    return out, ""


def _ssh_e(target: Mapping[str, Any]) -> list[str]:
    spec = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20"]
    if target.get("port"):
        spec += ["-p", str(target["port"])]
    return ["-e", " ".join(spec)]


def _push(archive: Path, target: Mapping[str, Any]) -> tuple[bool, str]:
    kind, dest = str(target["kind"]), str(target["dest"])
    if kind == "local":
        try:
            folder = Path(dest).expanduser()
            folder.mkdir(parents=True, exist_ok=True)
            shutil.copy2(archive, folder / archive.name)
        except OSError as exc:
            return False, str(exc)
        return True, f"copied to {folder / archive.name}"
    if kind == "rsync":
        argv = ["rsync", "-a", "--partial", *_ssh_e(target), str(archive), dest.rstrip("/") + "/"]
    elif kind == "scp":
        argv = ["scp", "-q", *(["-P", str(target["port"])] if target.get("port") else []),
                str(archive), dest]
    elif kind == "taildrop":
        argv = ["tailscale", "file", "cp", str(archive), dest if dest.endswith(":") else dest + ":"]
    elif kind == "rclone":
        argv = ["rclone", "copy", str(archive), dest]
    else:
        return False, f"unknown target kind {kind!r}"
    try:
        proc = subprocess.run(argv, text=True, capture_output=True, timeout=1800)
    except FileNotFoundError:
        return False, f"{argv[0]} is not installed"
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)
    if proc.returncode != 0:
        return False, _tail(proc.stderr or proc.stdout)
    return True, "sent"


# ── commands ─────────────────────────────────────────────────────────────────


@plugin.cli_command("soul-courier", "Courier Eva's sealed soul archive to other devices")
def soul_courier(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    return CliResult("Use: eva soul-courier status | export | send | target | pull")


@plugin.cli_command("soul-courier status",
                    "Show the archive folder, last export, targets and their last push")
def soul_courier_status(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    last = ctx.services.state.get("last_export") or {}
    pushes = ctx.services.state.get("last_push") or {}
    lines = [f"Archive folder: {_archives(ctx)}"]
    if isinstance(last, dict) and last.get("at"):
        lines.append(f"Last export: {last.get('at')}  {last.get('path')}  ({last.get('size')} bytes)")
    else:
        lines.append("Last export: none yet — run: eva soul-courier export")
    lines.append(f"Key file: {_key_path(ctx)} — keep a copy off this machine; "
                 "an archive cannot be restored without it")
    targets = _targets(ctx)
    if not targets:
        lines.append("Targets: none — add one: eva soul-courier target add NAME KIND DEST")
    for t in targets:
        pushed = pushes.get(t["name"]) if isinstance(pushes, dict) else None
        state = (f"last push {pushed.get('at')} ({'ok' if pushed.get('ok') else 'FAILED'}: "
                 f"{pushed.get('detail')})" if isinstance(pushed, dict) else "never pushed")
        lines.append(f"  {t['name']}: {t['kind']} {t['dest']}  — {state}")
    return CliResult("\n".join(lines))


@plugin.cli_command(
    "soul-courier key",
    "Show or set the seal key file (remembered in plugin state, so remove/reinstall keeps it)",
    arguments=(CliArgument("path", "Key file path to remember (omit to show the current one)",
                           optional=True),))
def soul_courier_key(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    path = args.get("path")
    if path:
        resolved = str(Path(str(path)).expanduser())
        ctx.services.state.set("key_file", resolved)
        try:
            ctx.services.settings.set("key_file", resolved)
        except Exception:  # the state copy already survives a remove/reinstall
            pass
        return CliResult(f"Key file set to {resolved}")
    return CliResult(f"Key file: {_key_path(ctx)}")


@plugin.cli_command("soul-courier export", "Write a sealed soul archive into the archive folder now")
def soul_courier_export(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    out, err = _export(ctx)
    if out is None:
        return CliResult(err, 1)
    return CliResult(f"Exported {out.name} ({out.stat().st_size} bytes) -> {out}")


@plugin.cli_command(
    "soul-courier send", "Push the newest archive to one target or all (--fresh exports first)",
    arguments=(CliArgument("target", "Target name (default: all)", optional=True),
               CliArgument("--fresh", "Export a new archive before sending", flag=True)))
def soul_courier_send(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    name = args.get("target")
    archive = _latest(ctx)
    if args.get("fresh") or archive is None:
        archive, err = _export(ctx)
        if archive is None:
            return CliResult(err, 1)
    targets = _targets(ctx)
    picked = [t for t in targets if not name or t["name"] == name]
    if name and not picked:
        return CliResult(f"No target named {name!r}", 1)
    if not picked:
        return CliResult("No targets configured — add one: eva soul-courier target add NAME KIND DEST", 1)
    pushes = ctx.services.state.get("last_push")
    if not isinstance(pushes, dict):
        pushes = {}
    lines: list[str] = []
    failed = 0
    for target in picked:
        ok, detail = _push(archive, target)
        pushes[target["name"]] = {"at": _now(), "archive": archive.name, "ok": ok, "detail": detail}
        lines.append(f"{'✓' if ok else '✗'} {target['name']} ({target['kind']}): {detail}")
        failed += 0 if ok else 1
    ctx.services.state.set("last_push", pushes)
    return CliResult("\n".join(lines), 1 if failed else 0)


@plugin.cli_command("soul-courier target", "Manage courier targets (list, add, remove)")
def soul_courier_target(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    return CliResult("Use: eva soul-courier target list | add NAME KIND DEST | remove NAME")


@plugin.cli_command("soul-courier target list", "List configured targets")
def soul_courier_target_list(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    targets = _targets(ctx)
    if not targets:
        return CliResult("No targets yet — add one: eva soul-courier target add NAME KIND DEST")
    lines = [f"{t['name']}\t{t['kind']}\t{t['dest']}"
             + (f"\tport {t['port']}" if t.get("port") else "") for t in targets]
    return CliResult("\n".join(lines))


@plugin.cli_command(
    "soul-courier target add", "Add a target: NAME KIND DEST [--port N]",
    arguments=(CliArgument("name", "Short name for the target"),
               CliArgument("kind", "local | rsync | scp | taildrop | rclone", choices=KINDS),
               CliArgument("dest", "local: a folder; rsync/scp: user@host:/path; taildrop: device; "
                                   "rclone: remote:path"),
               CliArgument("--port", "SSH port for rsync/scp", kind=int)))
def soul_courier_target_add(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    name = str(args["name"])
    targets = _targets(ctx)
    if any(t["name"] == name for t in targets):
        return CliResult(f"Target {name!r} already exists — remove it first", 1)
    entry: dict[str, Any] = {"name": name, "kind": str(args["kind"]), "dest": str(args["dest"])}
    if args.get("port"):
        entry["port"] = int(args["port"])
    targets.append(entry)
    _save_targets(ctx, targets)
    return CliResult(f"Added target {name}: {entry['kind']} {entry['dest']}")


@plugin.cli_command("soul-courier target remove", "Remove a target by name",
                    arguments=(CliArgument("name"),))
def soul_courier_target_remove(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    name = str(args["name"])
    targets = _targets(ctx)
    kept = [t for t in targets if t["name"] != name]
    if len(kept) == len(targets):
        return CliResult(f"No target named {name!r}", 1)
    _save_targets(ctx, kept)
    return CliResult(f"Removed target {name}")


@plugin.cli_command(
    "soul-courier pull", "Fetch the newest soul archive from a target into the archive folder",
    arguments=(CliArgument("target", "Target name"),))
def soul_courier_pull(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    name = str(args["target"])
    target = next((t for t in _targets(ctx) if t["name"] == name), None)
    if target is None:
        return CliResult(f"No target named {name!r}", 1)
    kind, dest = target["kind"], str(target["dest"])
    folder = _archives(ctx)
    try:
        if kind == "local":
            src = Path(dest).expanduser()
            picks = [p for p in src.iterdir() if p.is_file() and _is_soul_archive(p.name)]
            if not picks:
                return CliResult(f"No soul archives in {src}", 1)
            newest = max(picks, key=lambda p: (p.name, p.stat().st_mtime))
            shutil.copy2(newest, folder / newest.name)
            path = folder / newest.name
        elif kind == "rsync":
            listing = subprocess.run(["rsync", "--list-only", *_ssh_e(target), dest.rstrip("/") + "/"],
                                     text=True, capture_output=True, timeout=120)
            if listing.returncode != 0:
                return CliResult(f"rsync list failed: {_tail(listing.stderr or listing.stdout)}", 1)
            names = [line.split()[-1] for line in listing.stdout.splitlines()
                     if line.strip() and _is_soul_archive(line.split()[-1])]
            if not names:
                return CliResult(f"No soul archives at {dest}", 1)
            newest_name = max(names)
            proc = subprocess.run(["rsync", "-a", *_ssh_e(target),
                                   f"{dest.rstrip('/')}/{newest_name}", str(folder) + "/"],
                                  text=True, capture_output=True, timeout=900)
            if proc.returncode != 0:
                return CliResult(f"rsync pull failed: {_tail(proc.stderr or proc.stdout)}", 1)
            path = folder / newest_name
        elif kind == "rclone":
            listing = subprocess.run(["rclone", "lsf", dest, "--files-only"], text=True,
                                     capture_output=True, timeout=120)
            if listing.returncode != 0:
                return CliResult(f"rclone list failed: {_tail(listing.stderr or listing.stdout)}", 1)
            names = [line.strip() for line in listing.stdout.splitlines() if _is_soul_archive(line.strip())]
            if not names:
                return CliResult(f"No soul archives at {dest}", 1)
            newest_name = max(names)
            proc = subprocess.run(["rclone", "copyto", f"{dest.rstrip('/')}/{newest_name}",
                                   str(folder / newest_name)], text=True, capture_output=True, timeout=900)
            if proc.returncode != 0:
                return CliResult(f"rclone pull failed: {_tail(proc.stderr or proc.stdout)}", 1)
            path = folder / newest_name
        else:
            return CliResult(f"{kind} targets cannot be pulled (send-only); "
                             f"copy the archive across and run: eva setup --import <file>", 1)
    except FileNotFoundError as exc:
        return CliResult(f"missing tool: {exc}", 1)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return CliResult(str(exc), 1)
    return CliResult(f"Pulled {path.name} -> {path}\nRestore it with: eva setup --import {path}\n"
                     f"or, as a named profile: eva profile import {path} --name <name>")
