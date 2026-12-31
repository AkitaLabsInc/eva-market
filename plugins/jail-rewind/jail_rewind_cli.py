"""``eva jail-rewind ...`` — command-line interface for Jail Time Machine."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from . import jail_rewind_service as svc
from .jail_core import JailError


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=1, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", status=1)


def _snap_line(row: Mapping[str, Any]) -> str:
    mark = "●" if row.get("ours") else "○"
    note = f"  — {row['note']}" if row.get("note") else ""
    return f"  {mark} {row['snapshot']}  {row.get('creation', '')}  {row.get('used', '')}{note}"


def register(plugin) -> None:
    @plugin.cli_command("jail-rewind", "Jail Time Machine — ZFS snapshots and rollback for jails")
    def rewind_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(
            "Use: eva jail-rewind snapshots JAIL | snapshot JAIL [--note TEXT] | "
            "timeline JAIL | restore JAIL SNAPSHOT --yes | prune JAIL [--keep N]"
        )

    @plugin.cli_command(
        "jail-rewind snapshots",
        "List snapshots of a jail's ZFS dataset",
        arguments=(
            CliArgument("jail", "Jail name"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def rewind_snapshots(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            rows = svc.snapshots(ctx.services, args.get("jail") or "")
        except JailError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(rows))
        if not rows:
            return CliResult("No snapshots — take one with: eva jail-rewind snapshot <jail>")
        lines = [f"Snapshots ({len(rows)}) — ● = rewind snapshot, ○ = other"]
        lines.extend(_snap_line(row) for row in rows)
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "jail-rewind snapshot",
        "Take a rewind-<timestamp> snapshot of a jail's dataset",
        arguments=(
            CliArgument("jail", "Jail name"),
            CliArgument("--note", "Note stored with the snapshot"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def rewind_snapshot(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            row = svc.snapshot(ctx.services, args.get("jail") or "", args.get("note") or "")
        except JailError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(row))
        return CliResult(f"✓ Snapshot {row['name']}" + (f"  ({row['note']})" if row.get("note") else ""))

    @plugin.cli_command(
        "jail-rewind timeline",
        "Show the snapshot timeline for a jail",
        arguments=(
            CliArgument("jail", "Jail name"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def rewind_timeline(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            rows = svc.snapshots(ctx.services, args.get("jail") or "")
        except JailError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(rows))
        if not rows:
            return CliResult("No snapshots yet for this jail.")
        lines = [f"Timeline — {len(rows)} snapshot(s)"]
        lines.extend(_snap_line(row) for row in rows)
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "jail-rewind restore",
        "Roll a jail's dataset back to a snapshot (destroys newer snapshots)",
        arguments=(
            CliArgument("jail", "Jail name"),
            CliArgument("snapshot", "Snapshot name (or unique prefix)"),
            CliArgument("--yes", "Confirm the rollback", flag=True),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def rewind_restore(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        if not args.get("yes"):
            return CliResult(
                "This rolls the dataset back and destroys newer snapshots (and stops/restarts the jail if "
                "it is running). Re-run with --yes to confirm.",
                status=1,
            )
        try:
            row = svc.restore(ctx.services, args.get("jail") or "", args.get("snapshot") or "")
        except JailError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(row))
        lines = [f"✓ Rolled {row['jail']} back to {row['snapshot']}"]
        if row.get("was_running"):
            lines.append("  jail restarted" if row.get("restarted") else f"  warning: {row.get('warning', 'jail did not restart')}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "jail-rewind prune",
        "Delete the oldest rewind-* snapshots, keeping the newest N",
        arguments=(
            CliArgument("jail", "Jail name"),
            CliArgument("--keep", "How many rewind snapshots to keep (default: keep setting)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def rewind_prune(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            row = svc.prune(ctx.services, args.get("jail") or "", args.get("keep"))
        except JailError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(row))
        return CliResult(
            f"✓ Removed {len(row['removed'])} snapshot(s) — kept {len(row['kept'])}\n"
            + "\n".join(f"  kept {name}" for name in row["kept"])
        )
