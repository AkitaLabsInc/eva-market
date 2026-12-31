"""``eva jail-warden ...`` — command-line interface for the FreeBSD jail fleet."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from . import jail_warden_service as svc
from .jail_core import JailError


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=1, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", status=1)


def _jail_line(row: Mapping[str, Any]) -> str:
    state = "running" if row.get("running") else "stopped"
    bits = [f"  {row['name']:<24} {state:<8}"]
    if row.get("jid"):
        bits.append(f"jid {row['jid']}")
    if row.get("hostname"):
        bits.append(f"host {row['hostname']}")
    if row.get("ip4"):
        bits.append("ip4 " + ",".join(row["ip4"]))
    if row.get("path"):
        bits.append(row["path"])
    if not row.get("configured") and row.get("running"):
        bits.append("(not in jail.conf)")
    return "  ".join(bits)


def register(plugin) -> None:
    @plugin.cli_command("jail-warden", "Jail Warden — manage FreeBSD jails")
    def warden_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult("Use: eva jail-warden list | status NAME | start NAME | stop NAME | restart NAME | exec NAME CMD | doctor")

    @plugin.cli_command(
        "jail-warden list",
        "List running and configured jails",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def warden_list(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            rows = svc.list_all(ctx.services)
        except JailError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(rows))
        if not rows:
            return CliResult("No jails running or configured.")
        lines = [f"Jails ({len(rows)})"]
        lines.extend(_jail_line(row) for row in rows)
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "jail-warden status",
        "Show one jail in detail",
        arguments=(
            CliArgument("jail", "Jail name or jid"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def warden_status(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            row = svc.status(ctx.services, args.get("jail") or "")
        except JailError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(row))
        lines = [
            f"{row['name']} — {'running' if row.get('running') else 'stopped'}",
            f"  jid:        {row.get('jid') or '-'}",
            f"  hostname:   {row.get('hostname') or '-'}",
            f"  path:       {row.get('path') or '-'}",
            f"  ip4:        {', '.join(row.get('ip4') or []) or '-'}",
            f"  ip6:        {', '.join(row.get('ip6') or []) or '-'}",
        ]
        if row.get("dataset"):
            extra = f"  dataset:    {row['dataset']}"
            if row.get("used"):
                extra += f" ({row['used']} used"
                extra += f", {row['avail']} avail)" if row.get("avail") else ")"
            lines.append(extra)
        lines.append(f"  configured: {'yes' if row.get('configured') else 'no'}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "jail-warden start",
        "Start a jail (service jail start NAME, falling back to jail -c NAME)",
        arguments=(CliArgument("jail", "Jail name"), CliArgument("--json", "Machine-readable output", flag=True)),
    )
    def warden_start(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            row = svc.start(ctx.services, args.get("jail") or "")
        except JailError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(row))
        if row.get("already_running"):
            return CliResult(f"{row['name']} is already running.")
        return CliResult(f"✓ Started {row['name']}")

    @plugin.cli_command(
        "jail-warden stop",
        "Stop a jail (service jail stop NAME, falling back to jail -r NAME)",
        arguments=(CliArgument("jail", "Jail name"), CliArgument("--json", "Machine-readable output", flag=True)),
    )
    def warden_stop(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            row = svc.stop(ctx.services, args.get("jail") or "")
        except JailError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(row))
        if not row.get("was_running"):
            return CliResult(f"{row['name']} is not running.")
        extra = f" (snapshot {row['snapshot']})" if row.get("snapshot") else ""
        return CliResult(f"✓ Stopped {row['name']}{extra}")

    @plugin.cli_command(
        "jail-warden restart",
        "Restart a jail",
        arguments=(CliArgument("jail", "Jail name"), CliArgument("--json", "Machine-readable output", flag=True)),
    )
    def warden_restart(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            row = svc.restart(ctx.services, args.get("jail") or "")
        except JailError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(row))
        return CliResult(f"✓ Restarted {row['name']}")

    @plugin.cli_command(
        "jail-warden exec",
        "Run a command inside a running jail",
        arguments=(
            CliArgument("jail", "Jail name"),
            CliArgument("cmd", "Command to run inside the jail — quote it"),
            CliArgument("--timeout", "Seconds before aborting", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def warden_exec(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            row = svc.exec_in(
                ctx.services,
                args.get("jail") or "",
                args.get("cmd") or "",
                timeout=float(args.get("timeout") or 60),
            )
        except JailError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(row))
        lines = [f"exit {row['exit_code']} — {row['jail']}"]
        if row.get("stdout"):
            lines.append(row["stdout"].rstrip())
        if row.get("stderr"):
            lines.append(row["stderr"].rstrip())
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "jail-warden doctor",
        "Check the host, jail tools and jail.conf parsing",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def warden_doctor(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            report = svc.doctor(ctx.services)
        except JailError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(report))
        lines = ["Jail Warden doctor — " + ("OK" if report["ok"] else "problems found")]
        for check in report["checks"]:
            mark = "✓" if check["ok"] else ("-" if check.get("optional") else "✗")
            detail = f": {check['detail']}" if check.get("detail") else ""
            lines.append(f"  {mark} {check['name']}{detail}")
        return CliResult("\n".join(lines))
