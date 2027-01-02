"""CLI for ``eva objects status|detect|events|summary``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import ObjectError, ObjectStore, iso

ROOT_HELP = (
    "Usage: eva objects status [--json]\n"
    "       eva objects detect --detections JSON [--camera C] [--frame-id N] [--json]\n"
    "       eva objects events [--camera C] [--label L] [--min-confidence F] [--limit N] [--json]\n"
    "       eva objects summary [--since T] [--json]"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def register(plugin) -> None:
    @plugin.cli_command("objects", "Object Recognizer — detections store and summary")
    def objects_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command("objects status", "Backend and stored labels",
                        arguments=(CliArgument("--json", "Machine-readable output", flag=True),))
    def objects_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        result = ObjectStore(ctx.services).status()
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(
            f"Objects: backend {result['backend']} · detections {result['detections']} · "
            f"labels {', '.join(result['labels']) or '—'} · min_conf {result['min_confidence']}")

    @plugin.cli_command(
        "objects detect", "Record detections (manual JSON or http backend)",
        arguments=(
            CliArgument("--detections", "JSON list of detections"),
            CliArgument("--camera", "Camera id", default=""),
            CliArgument("--frame-id", "Frame id", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def objects_detect_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        detections = None
        if args.get("detections"):
            try:
                detections = json.loads(str(args["detections"]))
            except ValueError:
                return CliResult("✗ --detections must be valid JSON", 1)
            if not isinstance(detections, list):
                return CliResult("✗ --detections must be a JSON list", 1)
        try:
            result = ObjectStore(ctx.services).detect(
                detections=detections, camera=str(args.get("camera") or ""),
                frame_id=int(args["frame_id"]) if args.get("frame_id") is not None else None)
        except ObjectError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(f"✓ stored {result['stored']} detection(s), skipped {result['skipped']}")

    @plugin.cli_command(
        "objects events", "List detections",
        arguments=(
            CliArgument("--camera", "Camera filter"),
            CliArgument("--label", "Label filter"),
            CliArgument("--min-confidence", "Minimum confidence", kind=float),
            CliArgument("--since", "Lower time bound"),
            CliArgument("--limit", "Max rows", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def objects_events_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            rows = ObjectStore(ctx.services).events(
                camera=args.get("camera"), label=args.get("label"),
                min_confidence=args.get("min_confidence"), since=args.get("since"),
                limit=int(args["limit"]) if args.get("limit") is not None else 50)
        except ObjectError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json({"count": len(rows), "detections": rows}))
        if not rows:
            return CliResult("No detections.")
        return CliResult("\n".join(
            f"  #{d['id']} {iso(d['at'])} {d['camera'] or '—'} {d['label']} "
            f"({d['confidence']:.2f}) bbox {d['bbox']}" for d in rows))

    @plugin.cli_command("objects summary", "Detection counts per label",
                        arguments=(CliArgument("--since", "Lower time bound"),
                                   CliArgument("--json", "Machine-readable output", flag=True)))
    def objects_summary_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = ObjectStore(ctx.services).summary(since=args.get("since"))
        except ObjectError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [f"Detections total {result['total']} · last {result.get('last_at') or '—'}"]
        for label, info in (result.get("labels") or {}).items():
            lines.append(f"  {label}: {info['count']} (avg conf {info['avg_confidence']})")
        return CliResult("\n".join(lines))
