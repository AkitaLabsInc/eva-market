"""CLI for ``eva tracker summary|update|list|get|reset``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import TrackError, TrackStore, iso

ROOT_HELP = (
    "Usage: eva tracker summary [--camera C] [--json]\n"
    "       eva tracker update --camera C --detections JSON [--json]\n"
    "       eva tracker list [--camera C] [--label L] [--state active|lost|all] [--json]\n"
    "       eva tracker get TRACK_ID [--json]\n"
    "       eva tracker reset [--camera C] [--state active|lost] [--json]"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def register(plugin) -> None:
    @plugin.cli_command("tracker", "Object Tracker — frame-by-frame track association")
    def tracker_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command("tracker summary", "Track counts and dwell",
                        arguments=(CliArgument("--camera", "Camera filter"),
                                   CliArgument("--json", "Machine-readable output", flag=True)))
    def tracker_summary_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        result = TrackStore(ctx.services).track_summary(camera=args.get("camera"))
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(f"Tracks: active {result['active']} · lost {result['lost']} · "
                         f"labels {result['labels'] or '{}'} · avg dwell {result['avg_dwell_seconds']}s")

    @plugin.cli_command(
        "tracker update", "Feed frame detections",
        arguments=(
            CliArgument("--camera", "Camera id", default="default"),
            CliArgument("--detections", "JSON list of detections"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def tracker_update_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            detections = json.loads(str(args.get("detections") or "[]"))
        except ValueError:
            return CliResult("✗ --detections must be valid JSON", 1)
        try:
            result = TrackStore(ctx.services).track_update(
                camera=str(args.get("camera") or "default"), detections=detections)
        except TrackError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(f"✓ {result['detections']} detection(s) · matched {len(result['matched'])} · "
                         f"created {len(result['created'])} · missed {len(result['missed'])} · "
                         f"lost {len(result['lost'])} · active {result['active']}")

    @plugin.cli_command(
        "tracker list", "List tracks",
        arguments=(
            CliArgument("--camera", "Camera filter"),
            CliArgument("--label", "Label filter"),
            CliArgument("--state", "active|lost|all"),
            CliArgument("--limit", "Max tracks", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def tracker_list_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            rows = TrackStore(ctx.services).track_list(
                camera=args.get("camera"), label=args.get("label"), state=args.get("state"),
                limit=int(args["limit"]) if args.get("limit") is not None else 50)
        except TrackError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json({"count": len(rows), "tracks": rows}))
        if not rows:
            return CliResult("No tracks.")
        return CliResult("\n".join(
            f"  #{t['id']} [{t['state']}] {t['camera']} {t['label']} hits {t['hits']} "
            f"last {iso(t['last_seen'])} dwell {t['dwell_seconds']}s" for t in rows))

    @plugin.cli_command("tracker get", "Show one track",
                        arguments=(CliArgument("track_id", "Track id", kind=int),
                                   CliArgument("--json", "Machine-readable output", flag=True)))
    def tracker_get_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            row = TrackStore(ctx.services).track_get(int(args.get("track_id") or 0))
        except TrackError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(row))
        return CliResult(f"#{row['id']} {row['label']} [{row['state']}] hits {row['hits']} "
                         f"path {len(row['path'])} point(s) dwell {row['dwell_seconds']}s")

    @plugin.cli_command("tracker reset", "Delete tracks",
                        arguments=(CliArgument("--camera", "Camera filter"),
                                   CliArgument("--state", "active|lost"),
                                   CliArgument("--json", "Machine-readable output", flag=True)))
    def tracker_reset_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = TrackStore(ctx.services).track_reset(camera=args.get("camera"), state=args.get("state"))
        except TrackError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(f"✓ removed {result['removed']} track(s)")
