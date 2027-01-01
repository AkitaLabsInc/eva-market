"""CLI handlers for ``eva zoom meetings | recordings | transcript | status``."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliContext, CliResult

from .errors import ZoomError
from .service import ZoomService

ROOT_HELP = (
    "Usage: eva zoom meetings [--type TYPE] [--limit N] [--timezone TZ] [--json]\n"
    "       eva zoom recordings [--from-date YYYY-MM-DD] [--to-date YYYY-MM-DD] [--limit N] [--timezone TZ] [--json]\n"
    "       eva zoom transcript MEETING_ID [--recording-id ID] [--save PATH] [--format text|turns|vtt] [--json]\n"
    "       eva zoom status\n"
    "  meetings    List upcoming/scheduled/live/previous meetings with local start times\n"
    "  recordings  List cloud recordings for a date range with transcript status\n"
    "  transcript  Fetch a recording's WebVTT transcript as speaker turns and plain text\n"
    "  status      Show configuration, token-cache and cache-file status (no network call)\n"
    "Zoom Server-to-Server OAuth credentials: EVA_ZOOM_ACCOUNT_ID, EVA_ZOOM_CLIENT_ID, EVA_ZOOM_CLIENT_SECRET."
)


def _redacted(ctx: CliContext, text: str) -> str:
    redaction = getattr(ctx.services, "redaction", None)
    if redaction is not None:
        try:
            return redaction.redact(str(text))
        except Exception:  # noqa: BLE001
            return str(text)
    return str(text)


def _fail(ctx: CliContext, exc: BaseException, label: str) -> CliResult:
    if isinstance(exc, (ValueError, ZoomError)):
        return CliResult(_redacted(ctx, str(exc)), 1)
    return CliResult(f"{label} ({type(exc).__name__}).", 1)


def _json(data: Any) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False)


def _table(headers: list[str], rows: list[list[str]]) -> str:
    widths = [len(header) for header in headers]
    for row in rows:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))
    lines = ["  ".join(header.ljust(widths[i]) for i, header in enumerate(headers))]
    lines.append("  ".join("-" * width for width in widths))
    for row in rows:
        lines.append("  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)))
    return "\n".join(lines)


def root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    return CliResult(ROOT_HELP, 0)


def status(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    try:
        data = ZoomService(ctx.services).status()
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return _fail(ctx, exc, "Zoom status failed")
    lines = [
        "Zoom plugin status",
        f"  Configured: {'yes' if data.get('configured') else 'no'}",
    ]
    if data.get("missing_env"):
        lines.append(f"  Missing secrets: {', '.join(data['missing_env'])}")
        lines.append(
            "  Add EVA_ZOOM_ACCOUNT_ID, EVA_ZOOM_CLIENT_ID and EVA_ZOOM_CLIENT_SECRET to the "
            "profile's .env (Server-to-Server OAuth app from https://marketplace.zoom.us/)."
        )
    else:
        lines.append(
            f"  Token cached in memory: {'yes' if data.get('token_cached') else 'no'}"
            + (
                f" (expires in {data['token_expires_in_seconds']}s)"
                if data.get("token_expires_in_seconds") is not None
                else ""
            )
        )
        if data.get("scope"):
            lines.append(f"  Token scope: {data['scope']}")
    lines.append(f"  Default timezone: {data.get('default_timezone')}")
    lines.append(f"  Cache file: {data.get('cache_file')}")
    settings = data.get("settings") or {}
    lines.append(
        "  Settings: meetings_ttl={}s recordings_ttl={}s transcript_ttl={}s lookback={}d max_retries={}".format(
            settings.get("meetings_cache_ttl_seconds"),
            settings.get("recordings_cache_ttl_seconds"),
            settings.get("transcript_cache_ttl_seconds"),
            settings.get("recording_lookback_days"),
            settings.get("max_retries"),
        )
    )
    return CliResult("\n".join(lines), 0)


def meetings(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    raw_limit = args.get("limit")
    try:
        result = ZoomService(ctx.services).meetings(
            type=str(args.get("type") or "upcoming"),
            limit=25 if raw_limit is None else int(raw_limit),
            timezone=args.get("timezone"),
        )
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return _fail(ctx, exc, "Zoom meetings request failed")
    if args.get("json"):
        return CliResult(_json(result), 0)
    rows = [
        [
            str(item.get("id") or ""),
            str(item.get("start_time_local") or item.get("start_time") or "—"),
            f"{item.get('duration_minutes') if item.get('duration_minutes') is not None else '—'}m",
            str(item.get("type_name") or ""),
            str(item.get("topic") or ""),
        ]
        for item in result.get("meetings") or []
    ]
    lines = [
        f"Zoom meetings ({result.get('type')}) — {result.get('count')} shown of "
        f"{result.get('total_records')} total, times in {result.get('timezone')}",
        "",
    ]
    if rows:
        lines.append(_table(["ID", "START (local)", "DUR", "TYPE", "TOPIC"], rows))
    else:
        lines.append("No meetings found.")
    fetched = f"Source: {result.get('source')} | fetched {result.get('fetched_at')}"
    if result.get("cached"):
        fetched += " (cached)"
    lines.extend(["", fetched])
    if result.get("has_more"):
        lines.append(
            "More results are available; raise --limit or use --json to read next_page_token."
        )
    return CliResult("\n".join(lines), 0)


def recordings(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    raw_limit = args.get("limit")
    try:
        result = ZoomService(ctx.services).recordings(
            from_date=args.get("from_date"),
            to_date=args.get("to_date"),
            limit=25 if raw_limit is None else int(raw_limit),
            timezone=args.get("timezone"),
        )
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return _fail(ctx, exc, "Zoom recordings request failed")
    if args.get("json"):
        return CliResult(_json(result), 0)
    rows = []
    for item in result.get("meetings") or []:
        files = item.get("files") or []
        rows.append(
            [
                str(item.get("id") or ""),
                str(item.get("start_time_local") or item.get("start_time") or "—"),
                f"{item.get('duration_minutes') if item.get('duration_minutes') is not None else '—'}m",
                str(item.get("transcript_status") or "unavailable"),
                str(len(files)),
                str(item.get("topic") or ""),
            ]
        )
    lines = [
        f"Zoom cloud recordings {result.get('from')}..{result.get('to')} — "
        f"{result.get('count')} shown of {result.get('total_records')} total, times in {result.get('timezone')}",
        "",
    ]
    if rows:
        lines.append(
            _table(["ID", "START (local)", "DUR", "TRANSCRIPT", "FILES", "TOPIC"], rows)
        )
        lines.append("")
        lines.append("Use `eva zoom transcript <meeting uuid or id>` to read a transcript.")
    else:
        lines.append("No cloud recordings found for this range.")
    fetched = f"Source: {result.get('source')} | fetched {result.get('fetched_at')}"
    if result.get("cached"):
        fetched += " (cached)"
    lines.extend(["", fetched])
    if result.get("has_more"):
        lines.append(
            "More results are available; raise --limit or use --json to read next_page_token."
        )
    return CliResult("\n".join(lines), 0)


def transcript(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    meeting_id = args.get("meeting_id")
    try:
        result = ZoomService(ctx.services).transcript(
            meeting_id,
            recording_id=args.get("recording_id"),
            save_path=args.get("save"),
            save_format=str(args.get("format") or "text"),
        )
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return _fail(ctx, exc, "Zoom transcript request failed")
    if args.get("json"):
        return CliResult(_json(result), 0)
    speakers = ", ".join(result.get("speakers") or [])
    lines = [
        f"Transcript: {result.get('topic') or '(untitled)'} (meeting {result.get('meeting_id')})",
        f"  {result.get('turn_count')} speaker turns, {result.get('cue_count')} cues, "
        f"{result.get('speaker_count')} speakers" + (f": {speakers}" if speakers else ""),
        f"  Recording file: {result.get('recording_file_id')} ({result.get('file_extension')}), "
        f"fetched {result.get('fetched_at')}" + (" (cached)" if result.get("cached") else ""),
    ]
    if result.get("saved_to"):
        lines.append(
            f"  Saved {result.get('saved_format')} transcript to {result.get('saved_to')} "
            f"({result.get('saved_chars')} chars)"
        )
    lines.append("")
    lines.append(str(result.get("text") or "(empty transcript)"))
    return CliResult("\n".join(lines), 0)
