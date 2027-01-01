"""WhatsApp chat-export tools for Eva — wave 4 of the meetings & comms studio.

Tools (toolset ``whatsapp``):
- ``whatsapp_parse``   parse a WhatsApp "Export chat" .txt (Android + iOS layouts)
                        into structured messages, participants, date range, counts
- ``whatsapp_stats``   per-participant/day counts, busiest hours, media counts
- ``whatsapp_export``  day-grouped Markdown + JSON events for the minutes plugin,
                        optional since/until dates, inline or policy-checked files

CLI: ``eva whatsapp parse|stats|export PATH ...``.

This plugin works on export files only. Eva's native WhatsApp bridge keeps no
persistent message store (its 512-entry cache is in memory and its session folder
holds Baileys auth files only), so no live chat-digest tool is offered.
"""

from __future__ import annotations

import json as _json
from typing import Literal

from hermes_sdk import CliArgument, CliContext, CliResult, Plugin, ToolCall, ToolError, ToolParams
from pydantic import Field

from . import report, service
from .errors import WhatsAppError

plugin = Plugin()
TOOLSET = "whatsapp"

_Format = Literal["auto", "android", "ios"]
_DateOrder = Literal["auto", "mdy", "dmy"]


class ParseParams(ToolParams):
    path: str = Field(
        description=(
            "Path to the WhatsApp 'Export chat' .txt file (absolute, ~, or relative to the "
            "working directory). Read only after Eva's read policy allows it."
        )
    )
    format: _Format = Field(
        default="auto",
        description="Export layout: 'auto' detects bracket (iOS) vs dash (Android) headers, or force one.",
    )
    max_messages: int | None = Field(
        default=None,
        ge=1,
        le=100000,
        description="Maximum messages to return, 1-100000 (default: the max_messages setting, 5000).",
    )
    date_order: _DateOrder | None = Field(
        default=None,
        description=(
            "Numeric date order: 'auto' (day/month when a date proves it, else month/day), "
            "'mdy' or 'dmy'. Default: the date_order setting."
        ),
    )


class StatsParams(ToolParams):
    path: str = Field(
        description="Path to the WhatsApp 'Export chat' .txt file (absolute, ~, or relative to the working directory)."
    )
    format: _Format = Field(
        default="auto",
        description="Export layout: 'auto' detects bracket (iOS) vs dash (Android) headers, or force one.",
    )
    max_messages: int | None = Field(
        default=None,
        ge=1,
        le=100000,
        description="Maximum messages to process, 1-100000 (default: the max_messages setting, 5000).",
    )
    date_order: _DateOrder | None = Field(
        default=None,
        description="Numeric date order: 'auto', 'mdy' or 'dmy'. Default: the date_order setting.",
    )


class ExportParams(ToolParams):
    path: str = Field(
        description="Path to the WhatsApp 'Export chat' .txt file (absolute, ~, or relative to the working directory)."
    )
    out: str | None = Field(
        default=None,
        description=(
            "Optional output path for the Markdown export; JSON is written beside it with .json "
            "(or give a .json path to write JSON there and Markdown beside it). Relative paths are "
            "written under the plugin data directory. Both paths are checked with Eva's write "
            "policy. Omit for inline `markdown` and `json`."
        ),
    )
    since: str | None = Field(
        default=None,
        description="Only include messages dated on or after this day (YYYY-MM-DD, in the configured timezone).",
    )
    until: str | None = Field(
        default=None,
        description="Only include messages dated on or before this day (YYYY-MM-DD, inclusive).",
    )
    format: _Format = Field(
        default="auto",
        description="Export layout: 'auto' detects bracket (iOS) vs dash (Android) headers, or force one.",
    )
    max_messages: int | None = Field(
        default=None,
        ge=1,
        le=100000,
        description=(
            "Maximum messages to export, 1-100000 (default: the max_messages setting, 5000). "
            "Applied after the since/until window is filtered."
        ),
    )
    date_order: _DateOrder | None = Field(
        default=None,
        description="Numeric date order: 'auto', 'mdy' or 'dmy'. Default: the date_order setting.",
    )


# ── tools ────────────────────────────────────────────────────────────────────


def _fail(exc: WhatsAppError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def _internal(tool: str, exc: BaseException) -> ToolError:
    return ToolError(f"{tool} failed ({type(exc).__name__}).", {"reason": "internal_error"})


@plugin.tool(toolset=TOOLSET, emoji="💬", summary="Parse a WhatsApp chat export (.txt) into structured messages")
def whatsapp_parse(ctx: ToolCall, args: ParseParams) -> object:
    """Parse a WhatsApp 'Export chat' .txt file (Android or iOS layout) into structured messages.

    Handles Android 'date, time - Name: text' and iOS '[date, time] Name: text' headers, 12/24-hour
    clocks, / . - date separators, system notices, media placeholders (<Media omitted>, image/video/
    audio/sticker/document omitted, <attached: …>, '… (file attached)'), deleted messages, edited
    notes ('<This message was edited>' / ' (edited)') and multiline messages. Returns {path,
    file_name, format, date_order, timezone, message_count, total_messages, truncated, participants,
    participant_counts, date_range, counts, messages, preamble, warnings}. Each message has {index,
    ts, iso, date, time, sender, text, type, media, attachments, edited}; type is text, media,
    system or deleted. Reads only the file you name after Eva's read policy allows it. No network,
    no WhatsApp servers: timestamps are local wall-clock times interpreted in the configured
    timezone, and numeric dates default to month/day when the file has no day-first evidence
    (flagged in warnings)."""
    try:
        return service.parse_file(
            ctx.services,
            args.path,
            format=args.format,
            max_messages=args.max_messages,
            date_order=args.date_order,
        )
    except WhatsAppError as exc:
        return _fail(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _internal("whatsapp_parse", exc)


@plugin.tool(toolset=TOOLSET, emoji="📊", summary="WhatsApp export statistics: participants, days, hours, media")
def whatsapp_stats(ctx: ToolCall, args: StatsParams) -> object:
    """Compute statistics from a WhatsApp 'Export chat' .txt file.

    Returns {path, file_name, format, date_order, timezone, message_count, total_messages,
    truncated, participants, participant_counts, date_range, counts, authored_count, day_count,
    per_participant, per_day, by_hour, busiest_hours, busiest_day, media, warnings}.
    per_participant lists authored messages per sender (messages, share, text, media, deleted,
    edited, chars, first, last); per_day has authored messages, text/media/deleted/system/edited
    counts and by_participant; by_hour has 24 entries; busiest_hours is the top three hours with
    messages; media is {total, by_kind, by_participant}. System notices (no sender) are counted
    separately and excluded from participant and hour counts. Reads only the file you name after
    Eva's read policy allows it; no network. max_messages caps the messages processed."""
    try:
        return service.stats_file(
            ctx.services,
            args.path,
            format=args.format,
            max_messages=args.max_messages,
            date_order=args.date_order,
        )
    except WhatsAppError as exc:
        return _fail(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _internal("whatsapp_stats", exc)


@plugin.tool(toolset=TOOLSET, emoji="📤", summary="Export a WhatsApp chat as day-grouped Markdown + JSON for minutes")
def whatsapp_export(ctx: ToolCall, args: ExportParams) -> object:
    """Export a WhatsApp 'Export chat' .txt file as day-grouped Markdown plus JSON events for the
    minutes plugin.

    Markdown groups messages under '## YYYY-MM-DD (Weekday)' headings and writes each message as
    '**Name** (HH:MM): text' (the chat-log shape minutes' parser understands; multiline messages
    continue on following lines). Media renders as '[media: image]' (or '[media omitted]'),
    deleted messages as '[deleted message]', and system notices are kept in JSON only. The JSON
    document (schema eva.whatsapp-export/1) has a flat events list ({index, ts, iso, date, time,
    sender, text, type, media, attachments, edited}), the same events under days ({date, weekday,
    message_count, authored_count, messages}), window, source, counts and warnings. since/until
    (YYYY-MM-DD, inclusive, in the configured timezone) filter the window; max_messages caps the
    exported events after filtering. Pass out to write Markdown and JSON beside it (relative paths
    under the plugin data directory) after Eva's write policy allows both paths; omit out to get
    markdown and json inline. Reads only the input file you name after Eva's read policy allows
    it; no network, no WhatsApp servers."""
    try:
        return service.export_file(
            ctx.services,
            args.path,
            out=args.out,
            since=args.since,
            until=args.until,
            format=args.format,
            max_messages=args.max_messages,
            date_order=args.date_order,
        )
    except WhatsAppError as exc:
        return _fail(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _internal("whatsapp_export", exc)


# ── CLI ──────────────────────────────────────────────────────────────────────

ROOT_HELP = (
    "Usage: eva whatsapp parse PATH [--format auto|android|ios] [--max-messages N] "
    "[--date-order auto|mdy|dmy] [--json]\n"
    "       eva whatsapp stats PATH [--format ...] [--max-messages N] [--date-order ...] [--json]\n"
    "       eva whatsapp export PATH [--out OUT] [--since YYYY-MM-DD] [--until YYYY-MM-DD] "
    "[--format ...] [--max-messages N] [--date-order ...] [--json]\n"
    "Reads WhatsApp 'Export chat' .txt files (Android and iOS layouts) after Eva's read policy allows\n"
    "them; export files are written only after Eva's write policy allows them (a relative OUT goes\n"
    "under the plugin data directory). No network. Tools: whatsapp_parse, whatsapp_stats, whatsapp_export."
)

_FILE_OPTIONS = (
    CliArgument("--format", choices=("auto", "android", "ios"), help="Export layout (default auto)"),
    CliArgument("--max-messages", kind=int, help="Maximum messages to process (default: setting, 5000)"),
    CliArgument("--date-order", choices=("auto", "mdy", "dmy"), help="Numeric date order (default auto)"),
)


@plugin.cli_command("whatsapp", "WhatsApp chat-export tools")
def whatsapp_cli(ctx: CliContext, args) -> CliResult:
    del ctx, args
    return CliResult(ROOT_HELP, 0)


@plugin.cli_command(
    "whatsapp parse",
    "Parse a WhatsApp chat export into structured messages",
    arguments=(
        CliArgument("path", help="WhatsApp 'Export chat' .txt file"),
        *_FILE_OPTIONS,
        CliArgument("--json", flag=True, help="Print the full JSON result instead of a summary"),
    ),
)
def whatsapp_parse_cli(ctx: CliContext, args) -> CliResult:
    try:
        result = service.parse_file(
            ctx.services,
            str(args.get("path") or ""),
            format=str(args.get("format") or "auto"),
            max_messages=args.get("max_messages"),
            date_order=args.get("date_order"),
        )
    except WhatsAppError as exc:
        return CliResult(str(exc), 1)
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        return CliResult(f"whatsapp parse failed ({type(exc).__name__}).", 1)
    if args.get("json"):
        return CliResult(_json.dumps(result, indent=2, ensure_ascii=False), 0)
    return CliResult(report.parse_summary(result), 0)


@plugin.cli_command(
    "whatsapp stats",
    "WhatsApp export statistics: participants, days, hours, media",
    arguments=(
        CliArgument("path", help="WhatsApp 'Export chat' .txt file"),
        *_FILE_OPTIONS,
        CliArgument("--json", flag=True, help="Print the full JSON result instead of a summary"),
    ),
)
def whatsapp_stats_cli(ctx: CliContext, args) -> CliResult:
    try:
        result = service.stats_file(
            ctx.services,
            str(args.get("path") or ""),
            format=str(args.get("format") or "auto"),
            max_messages=args.get("max_messages"),
            date_order=args.get("date_order"),
        )
    except WhatsAppError as exc:
        return CliResult(str(exc), 1)
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        return CliResult(f"whatsapp stats failed ({type(exc).__name__}).", 1)
    if args.get("json"):
        return CliResult(_json.dumps(result, indent=2, ensure_ascii=False), 0)
    return CliResult(report.stats_summary(result), 0)


@plugin.cli_command(
    "whatsapp export",
    "Export a WhatsApp chat as day-grouped Markdown + JSON for minutes",
    arguments=(
        CliArgument("path", help="WhatsApp 'Export chat' .txt file"),
        CliArgument("--out", help="Write Markdown here (JSON beside it); relative paths go under the plugin data dir"),
        CliArgument("--since", help="Only messages on or after YYYY-MM-DD"),
        CliArgument("--until", help="Only messages on or before YYYY-MM-DD"),
        *_FILE_OPTIONS,
        CliArgument("--json", flag=True, help="Print the JSON document instead of Markdown when --out is omitted"),
    ),
)
def whatsapp_export_cli(ctx: CliContext, args) -> CliResult:
    try:
        result = service.export_file(
            ctx.services,
            str(args.get("path") or ""),
            out=args.get("out"),
            since=args.get("since"),
            until=args.get("until"),
            format=str(args.get("format") or "auto"),
            max_messages=args.get("max_messages"),
            date_order=args.get("date_order"),
        )
    except WhatsAppError as exc:
        return CliResult(str(exc), 1)
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        return CliResult(f"whatsapp export failed ({type(exc).__name__}).", 1)
    if result.get("written"):
        return CliResult(report.export_written_summary(result), 0)
    if args.get("json"):
        return CliResult(_json.dumps(result["json"], indent=2, ensure_ascii=False), 0)
    return CliResult(result["markdown"], 0)


__all__ = [
    "ExportParams",
    "ParseParams",
    "StatsParams",
    "TOOLSET",
    "plugin",
    "whatsapp_cli",
    "whatsapp_export",
    "whatsapp_export_cli",
    "whatsapp_parse",
    "whatsapp_parse_cli",
    "whatsapp_stats",
    "whatsapp_stats_cli",
]