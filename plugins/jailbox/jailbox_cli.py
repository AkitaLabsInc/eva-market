"""``eva jailbox ...`` — command-line interface for throwaway FreeBSD jail sandboxes."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from . import jailbox_service as svc
from .jail_core import JailError


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=1, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", status=1)


def register(plugin) -> None:
    @plugin.cli_command("jailbox", "Jailbox — throwaway FreeBSD jail sandboxes")
    def jailbox_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(
            "Use: eva jailbox init | templates | run | status | gc | destroy\n"
            "  init      build a template filesystem from FreeBSD base.txz (once)\n"
            "  run CMD   run a command in a fresh jail cloned from the template"
        )

    @plugin.cli_command(
        "jailbox init",
        "Build a template jail filesystem from FreeBSD base.txz and snapshot it",
        arguments=(
            CliArgument("--name", "Template name (default: the template setting, base)"),
            CliArgument("--release", "FreeBSD release to download, e.g. 14.2-RELEASE (default: host uname -r)"),
            CliArgument("--base-txz", "Use a local base.txz file instead of downloading"),
            CliArgument("--force", "Rebuild the template if it already exists", flag=True),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def jailbox_init(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            row = svc.init_template(
                ctx.services,
                name=args.get("name"),
                release=args.get("release"),
                base_txz=args.get("base_txz"),
                force=bool(args.get("force")),
            )
        except JailError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(row))
        return CliResult(
            f"✓ Template {row['name']} ready — {row['snapshot']}\n"
            f"  mountpoint: {row['mountpoint']}\n"
            f"  release:    {row['release']}"
        )

    @plugin.cli_command(
        "jailbox templates",
        "List available sandbox templates",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def jailbox_templates(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            rows = svc.list_templates(ctx.services)
        except JailError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(rows))
        if not rows:
            return CliResult("No templates yet — build one with: eva jailbox init")
        lines = [f"Templates ({len(rows)})"]
        for row in rows:
            state = "ready" if row["ready"] else "no @base snapshot — re-run init"
            lines.append(f"  {row['name']}  ({row['used']}, {row['creation']})  {state}")
            lines.append(f"    {row['dataset']}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "jailbox run",
        "Run a command in a fresh jail cloned from a template",
        arguments=(
            CliArgument("cmd", "Command to run inside the sandbox — quote it, e.g. 'uname -a'"),
            CliArgument("--template", "Template name (default: template setting)"),
            CliArgument("--network", "Share the host network stack (default: isolated VNET, no interfaces)", flag=True, negatable=True),
            CliArgument("--timeout", "Seconds before aborting the command", kind=int),
            CliArgument("--mount", "Host path to nullfs-mount: PATH[:ro|rw] (repeatable)", repeat=True),
            CliArgument("--keep", "Keep the jail and its ZFS clone after the run", flag=True),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def jailbox_run(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        mounts = args.get("mount")
        try:
            row = svc.run_sandbox(
                ctx.services,
                args.get("cmd") or "",
                template=args.get("template"),
                network=args.get("network"),
                timeout=args.get("timeout"),
                mounts=mounts if mounts else None,
                keep=bool(args.get("keep")),
            )
        except JailError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(row))
        lines: list[str] = []
        if row.get("error"):
            lines.append(f"✗ {row['error']}")
        else:
            mark = "✓" if row.get("ok") else "✗"
            lines.append(
                f"{mark} exit {row.get('exit_code')} in {row.get('seconds')}s — template {row.get('template')}, "
                f"network {'on' if row.get('network') else 'off'}"
            )
        if row.get("stdout"):
            lines.append(row["stdout"].rstrip())
        if row.get("stderr"):
            lines.append(row["stderr"].rstrip())
        if row.get("kept"):
            lines.append(f"kept: jail {row['jail']} at {row['path']} — destroy: eva jailbox destroy {row['jail']}")
        for warning in row.get("warnings") or []:
            lines.append(f"warning: {warning}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "jailbox status",
        "Show the dataset, templates and sandbox leftovers",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def jailbox_status(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            info = svc.status(ctx.services)
        except JailError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(info))
        lines = ["Jailbox status", f"  dataset:   {info.get('dataset') or '(not set)'}", f"  template:  {info.get('template')}"]
        if info.get("error"):
            lines.append(f"  problem:   {info['error']}")
        tpl = info.get("templates") or []
        lines.append(f"  templates: {len(tpl)} — " + (", ".join(t['name'] for t in tpl) if tpl else "none (run: eva jailbox init)"))
        running = info.get("running") or []
        lines.append(f"  running:   {len(running)}" + (" — " + ", ".join(r["name"] for r in running) if running else ""))
        runs = info.get("runs") or []
        lines.append(f"  clones:    {len(runs)}" + (" — " + ", ".join(r["id"] for r in runs) if runs else ""))
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "jailbox gc",
        "Remove leftover sandbox jails (jb-*) and their ZFS clones",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def jailbox_gc(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            row = svc.gc(ctx.services)
        except JailError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(row))
        lines = [
            f"✓ Removed {len(row['jails'])} sandbox jail(s) and {len(row['datasets'])} clone dataset(s) under {row['root']}"
        ]
        for name in row["jails"]:
            lines.append(f"  jail {name}")
        for dataset in row["datasets"]:
            lines.append(f"  {dataset}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "jailbox destroy",
        "Destroy one kept sandbox by jail name (jb-...) or run id",
        arguments=(
            CliArgument("jail", "Sandbox jail name (jb-20261231-...) or run id"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def jailbox_destroy(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            row = svc.destroy_sandbox(ctx.services, args.get("jail") or "")
        except JailError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(row))
        lines = [f"✓ Destroyed {row['jail']} ({row['dataset']})"]
        for problem in row.get("problems") or []:
            lines.append(f"warning: {problem}")
        return CliResult("\n".join(lines))
