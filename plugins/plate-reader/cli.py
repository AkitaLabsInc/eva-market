"""CLI for ``eva plates status|record|detect|reads|summary|watchlist``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import PlateError, PlateStore, iso

ROOT_HELP = (
    "Usage: eva plates status [--json]\n"
    "       eva plates record PLATE [--camera C] [--frame-id N] [--confidence F] [--json]\n"
    "       eva plates detect [--frame PATH] [--plates P1,P2] [--camera C] [--json]\n"
    "       eva plates reads [--camera C] [--plate P] [--watchlist-hit] [--limit N] [--json]\n"
    "       eva plates summary [--since T] [--json]\n"
    "       eva plates watchlist [list|add|remove] [--plate P] [--list-type watch|allow|block] [--label L] [--json]"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def register(plugin) -> None:
    @plugin.cli_command("plates", "Plate Reader — hashed plate reads and local watchlists")
    def plates_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command("plates status", "Store mode, OCR and counts",
                        arguments=(CliArgument("--json", "Machine-readable output", flag=True),))
    def plates_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        result = PlateStore(ctx.services).status()
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(f"Plates: mode {result['store_mode']} · reads {result['reads']} · "
                         f"watchlist {result['watchlist']} · tesseract "
                         f"{'found' if result['tesseract_found'] else 'missing'}")

    @plugin.cli_command(
        "plates record", "Record a plate read",
        arguments=(
            CliArgument("plate", "Plate text"),
            CliArgument("--camera", "Camera id", default=""),
            CliArgument("--frame-id", "Frame id", kind=int),
            CliArgument("--confidence", "Confidence 0-1", kind=float, default=1.0),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def plates_record_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = PlateStore(ctx.services).record_read(
                plate=str(args.get("plate") or ""), camera=str(args.get("camera") or ""),
                frame_id=int(args["frame_id"]) if args.get("frame_id") is not None else None,
                confidence=float(args.get("confidence") or 1.0))
        except PlateError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        read = result["read"]
        flag = " · WATCHLIST HIT" if result.get("watchlist_hit") else ""
        return CliResult(f"✓ read #{read['id']} {read['plate_display']} [{read['plate_hash'][:10]}]{flag}")

    @plugin.cli_command(
        "plates detect", "OCR an image or record manual plates",
        arguments=(
            CliArgument("--frame", "Image path"),
            CliArgument("--plates", "Comma-separated manual plates (skip OCR)"),
            CliArgument("--camera", "Camera id", default=""),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def plates_detect_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        plates = [p.strip() for p in str(args.get("plates") or "").split(",") if p.strip()] or None
        try:
            result = PlateStore(ctx.services).detect(
                frame_path=str(args.get("frame") or ""), camera=str(args.get("camera") or ""),
                plates=plates)
        except PlateError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(f"✓ stored {result['stored']} plate read(s)")

    @plugin.cli_command(
        "plates reads", "List plate reads",
        arguments=(
            CliArgument("--camera", "Camera filter"),
            CliArgument("--plate", "Plate filter"),
            CliArgument("--watchlist-hit", "Only watchlist hits", flag=True),
            CliArgument("--limit", "Max reads", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def plates_reads_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            rows = PlateStore(ctx.services).reads(
                camera=args.get("camera"), plate=args.get("plate"),
                watchlist_hit=True if args.get("watchlist_hit") else None,
                limit=int(args["limit"]) if args.get("limit") is not None else 50)
        except PlateError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json({"count": len(rows), "reads": rows}))
        if not rows:
            return CliResult("No plate reads.")
        return CliResult("\n".join(
            f"  #{r['id']} {iso(r['at'])} {r['camera'] or '—'} {r['plate_display']} "
            f"{'HIT' if r['watchlist_hit'] else ''}" for r in rows))

    @plugin.cli_command("plates summary", "Plate stats",
                        arguments=(CliArgument("--since", "Lower time bound"),
                                   CliArgument("--json", "Machine-readable output", flag=True)))
    def plates_summary_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = PlateStore(ctx.services).summary(since=args.get("since"))
        except PlateError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(f"Reads {result['total']} · unique {result['unique_plates']} · "
                         f"hits {result['watchlist_hits']} · repeats {len(result['repeats'])}")

    @plugin.cli_command(
        "plates watchlist", "Manage the local watchlist",
        arguments=(
            CliArgument("action", "list|add|remove", default="list"),
            CliArgument("--plate", "Plate"),
            CliArgument("--list-type", "watch|allow|block", default="watch"),
            CliArgument("--label", "Label"),
            CliArgument("--notes", "Notes"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def plates_watchlist_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = PlateStore(ctx.services).watchlist(
                action=str(args.get("action") or "list"), plate=args.get("plate"),
                list_type=args.get("list_type"), label=args.get("label"), notes=args.get("notes"))
        except PlateError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        if args.get("action") == "list":
            return CliResult(f"{result['count']} watchlist item(s)" + ("" if not result["count"] else "\n" +
                                                                       "\n".join(f"  {i['plate_norm']} [{i['list_type']}] {i['label']}" for i in result["items"])))
        return CliResult("✓ watchlist updated")
