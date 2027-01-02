"""CLI for ``eva camera status|list|add|remove|snapshot|frames|prune``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import CameraError, CameraStore, iso

ROOT_HELP = (
    "Usage: eva camera status [--json]\n"
    "       eva camera list [--json]\n"
    "       eva camera add NAME [--kind sim|file|rtsp|device] [--uri URI] [--zone Z] [--json]\n"
    "       eva camera remove CAMERA_ID\n"
    "       eva camera snapshot CAMERA_ID [--json]\n"
    "       eva camera frames [--camera ID] [--limit N] [--json]\n"
    "       eva camera prune [--hours N] [--json]"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def register(plugin) -> None:
    @plugin.cli_command("camera", "Camera Gateway — registry, snapshots and health")
    def camera_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command("camera status", "Camera health summary",
                        arguments=(CliArgument("--json", "Machine-readable output", flag=True),))
    def camera_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        result = CameraStore(ctx.services).health()
        if args.get("json"):
            return CliResult(_json(result))
        lines = [f"Cameras: {len(result['cameras'])} · stale {len(result['stale'])}"]
        for cam in result["cameras"]:
            state = "STALE" if cam["stale"] else "ok"
            lines.append(f"  {cam['id']} [{cam['kind']}] {state} "
                         f"last {cam.get('last_frame_iso') or '—'}"
                         + (f" · error: {cam['last_error']}" if cam.get("last_error") else ""))
        return CliResult("\n".join(lines))

    @plugin.cli_command("camera list", "List cameras",
                        arguments=(CliArgument("--json", "Machine-readable output", flag=True),))
    def camera_list_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        rows = CameraStore(ctx.services).camera_list()
        if args.get("json"):
            return CliResult(_json({"count": len(rows), "cameras": rows}))
        if not rows:
            return CliResult("No cameras.")
        return CliResult("\n".join(f"  {c['id']} [{c['kind']}] {c['name']}" for c in rows))

    @plugin.cli_command(
        "camera add", "Register a camera",
        arguments=(
            CliArgument("name", "Camera name"),
            CliArgument("--kind", "sim|file|rtsp|device", default="sim"),
            CliArgument("--uri", "File path, rtsp URL or device path", default=""),
            CliArgument("--zone", "Zone id", default=""),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def camera_add_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            row = CameraStore(ctx.services).camera_add(
                name=str(args.get("name") or ""), kind=str(args.get("kind") or "sim"),
                uri=str(args.get("uri") or ""), zone=str(args.get("zone") or ""))
        except CameraError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(row))
        return CliResult(f"✓ camera {row['id']} ({row['kind']}) added")

    @plugin.cli_command("camera remove", "Remove a camera",
                        arguments=(CliArgument("camera_id", "Camera id"),))
    def camera_remove_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = CameraStore(ctx.services).camera_remove(str(args.get("camera_id") or ""))
        except CameraError as exc:
            return _fail(exc)
        return CliResult(f"✓ removed {result['removed']} ({result['frames_removed']} frames)")

    @plugin.cli_command("camera snapshot", "Capture a frame",
                        arguments=(CliArgument("camera_id", "Camera id"),
                                   CliArgument("--json", "Machine-readable output", flag=True)))
    def camera_snapshot_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            frame = CameraStore(ctx.services).snapshot(str(args.get("camera_id") or ""))
        except CameraError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(frame))
        return CliResult(f"✓ frame #{frame['id']} from {frame['camera_id']} at {iso(frame['at'])} "
                         f"({frame['size']} bytes → {frame['path']})")

    @plugin.cli_command(
        "camera frames", "List frames",
        arguments=(CliArgument("--camera", "Camera id filter"),
                   CliArgument("--limit", "Max frames", kind=int),
                   CliArgument("--json", "Machine-readable output", flag=True)),
    )
    def camera_frames_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            rows = CameraStore(ctx.services).frames(
                camera_id=args.get("camera"), limit=int(args["limit"]) if args.get("limit") is not None else 50)
        except CameraError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json({"count": len(rows), "frames": rows}))
        return CliResult(f"{len(rows)} frame(s)" + ("" if not rows else "\n" + "\n".join(
            f"  #{f['id']} {iso(f['at'])} {f['camera_id']} {f['size']}B" for f in rows)))

    @plugin.cli_command("camera prune", "Prune expired frames",
                        arguments=(CliArgument("--hours", "Retention hours override", kind=float),
                                   CliArgument("--json", "Machine-readable output", flag=True)))
    def camera_prune_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        result = CameraStore(ctx.services).prune(args.get("hours"))
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(f"✓ pruned {result['frames_removed']} frame(s) ({result['files_removed']} file(s))")
