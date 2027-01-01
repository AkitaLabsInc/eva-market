"""``eva tor ...`` — command-line interface for the system Tor client."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from . import tor_service as svc
from .tor_service import TorError


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=1, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", status=1)


def register(plugin) -> None:
    @plugin.cli_command("tor", "Tor — system Tor client status, config and service control")
    def tor_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(
            "Use: eva tor status | start | stop | apply [--restart] | bootstrap\n"
            "Settings: plugins.entries.tor.settings (socks_port, control_port, exit_country, bridges)"
        )

    @plugin.cli_command(
        "tor status",
        "Show whether tor is installed, listening and bootstrapped",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def tor_status(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            info = svc.status(ctx.services)
        except TorError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(info))
        if not info["installed"]:
            return CliResult("Tor is not installed — install the tor package (e.g. pkgin install tor on NetBSD, pkg install tor on FreeBSD), then: eva tor apply")
        lines = [
            f"Tor {info['version'] or '(version unknown)'}",
            f"  SOCKS:     127.0.0.1:{info['socks_port']} — {'listening' if info['listening'] else 'not listening'}",
            f"  fragment:  {info['fragment']} ({'present' if info['fragment_exists'] else 'not applied yet'})",
        ]
        control = info.get("control")
        if control:
            lines.append(
                f"  bootstrap: {control.get('bootstrap_progress') if control.get('bootstrap_progress') is not None else '?'}% — {control.get('bootstrap_phase', '')}"
            )
        if info.get("exit_country"):
            lines.append(f"  exit:      {info['exit_country']} (StrictNodes)")
        if info.get("bridges"):
            lines.append(f"  bridges:   {info['bridges']} configured")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "tor start",
        "Start the tor service (onestart)",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def tor_start(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            row = svc.start(ctx.services)
        except TorError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(row))
        return CliResult("Tor is already running." if row.get("already_running") else "✓ Tor started")

    @plugin.cli_command(
        "tor stop",
        "Stop the tor service (onestop)",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def tor_stop(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            row = svc.stop(ctx.services)
        except TorError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(row))
        return CliResult("Tor was not running." if not row.get("was_running") else "✓ Tor stopped")

    @plugin.cli_command(
        "tor apply",
        "Render settings into the managed torrc fragment, verify it, and ensure torrc includes it",
        arguments=(
            CliArgument("--restart", "Restart tor after applying", flag=True),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def tor_apply(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            row = svc.apply_config(ctx.services, restart=bool(args.get("restart")))
        except TorError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(row))
        lines = [f"✓ Fragment installed: {row['fragment']}", f"  torrc: {row['torrc']}" + (" (+%include added)" if row["include_added"] else "")]
        lines.append(f"  verified: {'yes' if row['verified'] else 'no'} — bridges: {row['bridges']}" + (f", exit {row['exit_country']}" if row["exit_country"] else ""))
        if row.get("warning"):
            lines.append(f"  warning: {row['warning']}")
        if row.get("restarted"):
            lines.append("  tor restarted")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "tor bootstrap",
        "Wait until Tor circuits are ready (bootstrap 100%)",
        arguments=(
            CliArgument("--timeout", "Seconds to wait", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def tor_bootstrap(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            row = svc.wait_bootstrap(ctx.services, timeout=float(args.get("timeout") or 120))
        except TorError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(row))
        if row["ready"]:
            return CliResult("✓ Tor is ready (bootstrap 100%)")
        return CliResult(f"Tor not ready after timeout — progress: {row.get('progress')}% ({row.get('phase', '')})", status=1)
