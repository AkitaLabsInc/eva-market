"""Comms Digest for Eva — one cross-service briefing from your team's exports.

Tools (toolset ``digest``):

- ``digest_build``    read export files (or an inbox directory), auto-detect each
                      file's source (slack-tools export JSON/Markdown, teams-tools
                      and telegram-tools events JSON/Markdown, minutes JSON/Markdown,
                      WhatsApp-style chat export JSON, IRC export JSON, plain notes),
                      merge events by UTC day into one timeline, count per source
                      and participant, extract highlights and open action items
                      (with a carry-over list), and return {markdown, json, sources,
                      counts, window}
- ``digest_write``    render a digest to Markdown, print-ready HTML or plain text at
                      a policy-checked path or under services.data_dir, and save the
                      record for digest_latest
- ``digest_latest``   read back the most recently saved digest
- ``digest_sources``  list what an inbox directory contains and which parser matched

CLI: ``eva digest build|show|sources``.

Everything is local and offline: input files only after ``services.policy.check_read``,
output files under ``services.data_dir`` or a path that passes
``services.policy.check_write``; no network, no subprocesses, no model calls.
"""

from __future__ import annotations

import json
from typing import Any, Literal

from hermes_sdk import CliArgument, CliContext, CliResult, Plugin, ToolCall, ToolError, ToolParams
from pydantic import Field

from . import digest as digest_mod
from . import render
from .parsers import DigestError

plugin = Plugin()
TOOLSET = "digest"


def _error(exc: DigestError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


# ── tool params ──────────────────────────────────────────────────────────────


class BuildParams(ToolParams):
    inputs: list[str] | None = Field(
        default=None,
        description="Export files or directories (a directory scans its .json/.md/.txt files). Omit with inbox for the default inbox folder.",
    )
    inbox: str | None = Field(
        default=None,
        description="A single inbox directory to scan for export files (alternative to inputs; defaults to the plugin's inbox folder when neither is given).",
    )
    since: str | None = Field(
        default=None,
        description="UTC window start: YYYY-MM-DD (whole day, inclusive) or ISO-8601 datetime. Defaults to the lookback_days UTC calendar days ending today.",
    )
    until: str | None = Field(
        default=None,
        description="UTC window end: YYYY-MM-DD (end of day, inclusive) or ISO-8601 datetime. Defaults to today (UTC).",
    )
    max_items: int | None = Field(
        default=None,
        ge=1,
        le=5000,
        description="Most recent events kept from each export file (defaults to the max_items setting, 200).",
    )
    title: str | None = Field(default=None, description="Digest title (defaults to the title setting).")


class WriteParams(ToolParams):
    format: Literal["markdown", "html", "text"] = Field(
        default="markdown",
        description="Output format: markdown, html (self-contained print-ready page) or text.",
    )
    path: str | None = Field(
        default=None,
        description="File path to write (checked with services.policy.check_write). Omit to write under the plugin's data directory.",
    )
    digest: dict[str, Any] | None = Field(
        default=None,
        description="A digest document: the `json` from digest_build (or its full result).",
    )
    digest_json: str | None = Field(
        default=None,
        description="The digest JSON as a string, alternative to digest.",
    )
    inputs: list[str] | None = Field(
        default=None,
        description="Build fresh from these export files/directories before writing.",
    )
    inbox: str | None = Field(
        default=None,
        description="Build fresh from this inbox directory before writing.",
    )
    since: str | None = Field(default=None, description="UTC window start for a fresh build (YYYY-MM-DD or ISO datetime).")
    until: str | None = Field(default=None, description="UTC window end for a fresh build (YYYY-MM-DD or ISO datetime).")
    max_items: int | None = Field(default=None, ge=1, le=5000, description="Event cap per export file for a fresh build.")
    title: str | None = Field(default=None, description="Digest title (overrides the digest's own title).")


class LatestParams(ToolParams):
    pass


class SourcesParams(ToolParams):
    inbox: str | None = Field(
        default=None,
        description="Inbox directory to list (defaults to the plugin's inbox folder).",
    )
    inputs: list[str] | None = Field(
        default=None,
        description="Specific export files/directories to inspect instead of the inbox directory.",
    )


# ── tools ────────────────────────────────────────────────────────────────────


@plugin.tool(toolset=TOOLSET, emoji="🗞️", summary="Build a cross-service comms digest from export files")
def digest_build(ctx: ToolCall, args: BuildParams) -> object:
    """Build ONE daily/weekly briefing from export files produced by the other comms plugins.

    Give `inputs` (a list of export file or directory paths) or `inbox` (one directory);
    with neither, the plugin's inbox folder under its data directory is scanned. Each file
    is auto-detected by its JSON shape/headers:

    - slack-tools export JSON (eva.slack-export/1: days[].messages[]) or Slack export Markdown
    - teams-tools events JSON (events[] with created/from/text) or Teams export Markdown
    - telegram-tools events JSON (events[] with ts/iso/chat/user/text) or Telegram export Markdown
    - minutes JSON (raw spec, canonical eva.minutes/1 or a build result) and minutes Markdown
    - whatsapp-tools-style chat export JSON (messages[]/events[] with ts/from/text)
    - IRC export JSON (messages[] with ts/nick/kind/text) and generic events JSON
    - plain Markdown notes (optional dated sections and timed speaker lines)

    Events are filtered to the UTC window (`since`/`until`, inclusive; date-only bounds
    cover whole UTC days; default is the `lookback_days` setting ending today), merged and
    deduplicated across files, and grouped by UTC day into one chronological timeline.
    Counts cover per-source and per-participant totals, days and hours. Highlights list
    non-system messages only (top senders, busiest hours, recent messages). Open action
    items and decisions come from every minutes file; actions from meetings dated before
    the window start are listed as `carry_over` with `age_days`, and overdue items are
    flagged against the window end. Plain notes are listed separately (undated notes stay
    in the Notes section).

    Returns {markdown, json, sources, counts, window}. The JSON document
    (schema eva.comms-digest/1) holds title, generated_at, timezone (UTC), window,
    sources, counts, highlights, timeline, actions {open, carry_over, decisions,
    closed_count}, meetings, notes, warnings and disclosure. Deterministic; nothing is
    fetched or summarised. Invalid window bounds return a ToolError with reason invalid_input.
    """
    try:
        return digest_mod.build_digest(
            ctx.services,
            inputs=args.inputs,
            inbox=args.inbox,
            since=args.since,
            until=args.until,
            max_items=args.max_items,
            title=args.title,
        )
    except DigestError as exc:
        return _error(exc)


@plugin.tool(toolset=TOOLSET, emoji="📄", summary="Write a comms digest as Markdown, print-ready HTML or plain text")
def digest_write(ctx: ToolCall, args: WriteParams) -> object:
    """Render a digest to a file: Markdown, print-ready HTML (self-contained, inline CSS,
    @media print rules) or plain text.

    Provide either `digest` (the `json` from digest_build, or its full result) or
    `digest_json` (JSON text); or let it build fresh from `inputs`/`inbox` (and optional
    `since`/`until`/`max_items`); with none of those it builds from the default inbox
    folder. `path` is checked with services.policy.check_write — omit it to write under
    the plugin's data directory (services.data_dir/digests/<id>/digest.<ext>). A path
    without a suffix gets the format's extension (.md/.html/.txt); an existing directory
    gets a digest file inside it.

    Every call also saves the digest record (id, saved_at, title, format, path, content,
    markdown, counts, window) plus the digest JSON under services.data_dir/digests, keeps
    a latest.json pointer, and retains the newest 50 saved digests.

    Returns {written, format, path, bytes, title, generated_at, id, saved, saved_path,
    latest_path, saved_at, events, sources}.
    """
    try:
        return digest_mod.write_digest(
            ctx.services,
            digest=args.digest,
            digest_json=args.digest_json,
            inputs=args.inputs,
            inbox=args.inbox,
            since=args.since,
            until=args.until,
            max_items=args.max_items,
            title=args.title,
            fmt=args.format,
            path=args.path,
        )
    except DigestError as exc:
        return _error(exc)


@plugin.tool(toolset=TOOLSET, emoji="🕘", summary="Read back the most recently saved comms digest")
def digest_latest(ctx: ToolCall, args: LatestParams) -> object:
    """Read the most recently saved digest from the plugin's data directory.

    Returns {found: True, id, saved_at, title, format, path, content, markdown, digest,
    counts, window, digest_path, saved_path, latest_path} for the newest saved digest, or
    {found: False, message} when nothing has been written yet.
    """
    record = digest_mod.latest_digest(ctx.services)
    if not record.get("found"):
        return {"found": False, "message": record.get("message") or "No saved digest yet."}
    return record


@plugin.tool(toolset=TOOLSET, emoji="🔎", summary="List what an inbox directory contains and which parser matched each file")
def digest_sources(ctx: ToolCall, args: SourcesParams) -> object:
    """Inspect an inbox directory (or explicit `inputs`) without building a digest.

    Lists each .json/.md/.txt file (sorted, hidden files skipped), which source and
    parser matched it (slack-export-json, slack-export-markdown, teams-events-json,
    teams-export-markdown, telegram-events-json, telegram-export-markdown,
    whatsapp-export-json, irc-export-json, minutes-json, minutes-markdown,
    markdown-notes, chat-transcript-markdown, events-json), how many events/actions/notes
    it holds, and any warning or read denial. Returns {inputs, inbox, exists, files,
    count, detected, warnings}.
    """
    try:
        return digest_mod.inspect_sources(ctx.services, inputs=args.inputs, inbox=args.inbox)
    except DigestError as exc:
        return _error(exc)


# ── CLI ──────────────────────────────────────────────────────────────────────

ROOT_HELP = (
    "Usage: eva digest build [PATH] [--inbox DIR] [--input PATH ...] [--since DATE] [--until DATE]\n"
    "                        [--max-items N] [--title TEXT] [--json]\n"
    "       eva digest show [--json]\n"
    "       eva digest sources [--inbox DIR] [--input PATH ...]\n"
    "Builds one offline briefing from Slack/Teams/Telegram/minutes/WhatsApp/IRC exports and notes."
)


@plugin.cli_command("digest", "Cross-service comms digest: build, show, sources")
def digest_cli(ctx: CliContext, args) -> CliResult:
    return CliResult(ROOT_HELP, 0)


def _cli_inputs(args) -> list[str]:
    raw: list[str] = []
    positional = args.get("inputs")
    if positional:
        for part in str(positional).split(","):
            if part.strip():
                raw.append(part.strip())
    extra = args.get("input")
    if isinstance(extra, tuple):
        raw.extend(str(item) for item in extra if str(item).strip())
    elif extra:
        raw.append(str(extra))
    return raw


@plugin.cli_command(
    "digest build",
    "Build a comms digest from export files or an inbox directory (prints Markdown)",
    arguments=(
        CliArgument("inputs", optional=True, help="An export file or inbox directory (comma-separated paths allowed)"),
        CliArgument("--inbox", help="Inbox directory to scan"),
        CliArgument("--input", repeat=True, help="Another export file or directory (repeatable)"),
        CliArgument("--since", help="UTC window start YYYY-MM-DD or ISO-8601 datetime"),
        CliArgument("--until", help="UTC window end YYYY-MM-DD or ISO-8601 datetime"),
        CliArgument("--max-items", kind=int, help="Most recent events kept per export file"),
        CliArgument("--title", help="Digest title"),
        CliArgument("--json", flag=True, help="Print the digest JSON instead of Markdown"),
    ),
)
def digest_build_cli(ctx: CliContext, args) -> CliResult:
    raw_inputs = _cli_inputs(args)
    try:
        result = digest_mod.build_digest(
            ctx.services,
            inputs=raw_inputs or None,
            inbox=str(args.get("inbox")) if args.get("inbox") else None,
            since=str(args.get("since")) if args.get("since") else None,
            until=str(args.get("until")) if args.get("until") else None,
            max_items=args.get("max_items"),
            title=str(args.get("title")) if args.get("title") else None,
        )
    except DigestError as exc:
        return CliResult(str(exc), 1)
    if args.get("json"):
        return CliResult(json.dumps(result["json"], indent=2, ensure_ascii=False), 0)
    return CliResult(str(result["markdown"]).rstrip(), 0)


@plugin.cli_command(
    "digest show",
    "Read back the most recently saved digest",
    arguments=(CliArgument("--json", flag=True, help="Print the digest JSON instead of Markdown"),),
)
def digest_show_cli(ctx: CliContext, args) -> CliResult:
    record = digest_mod.latest_digest(ctx.services)
    if not record.get("found"):
        return CliResult("No saved digest yet. Run digest_write or `eva digest build` first.", 1)
    if args.get("json"):
        document = record.get("digest") or record
        return CliResult(json.dumps(document, indent=2, ensure_ascii=False), 0)
    markdown = record.get("markdown")
    if not markdown and isinstance(record.get("digest"), dict):
        markdown = render.render_markdown(record["digest"])
    return CliResult(str(markdown or record.get("content") or "").rstrip(), 0)


@plugin.cli_command(
    "digest sources",
    "List what an inbox directory contains and which parser matched each file",
    arguments=(
        CliArgument("--inbox", help="Inbox directory to scan"),
        CliArgument("--input", repeat=True, help="Export file or directory to inspect (repeatable)"),
    ),
)
def digest_sources_cli(ctx: CliContext, args) -> CliResult:
    raw_inputs = _cli_inputs(args)
    try:
        result = digest_mod.inspect_sources(
            ctx.services,
            inputs=raw_inputs or None,
            inbox=str(args.get("inbox")) if args.get("inbox") else None,
        )
    except DigestError as exc:
        return CliResult(str(exc), 1)
    lines: list[str] = []
    if result.get("inbox"):
        head = f"Inbox: {result['inbox']}"
    else:
        head = f"Inputs: {', '.join(result.get('inputs') or [])}"
    lines.append(f"{head} — {result['count']} file(s), {result['detected']} detected")
    for entry in result["files"]:
        if entry.get("detected"):
            lines.append(
                f"  {entry['parser']}  source={entry['source']}  kind={entry['kind']}  "
                f"events={entry['events']}  actions={entry['actions']}  {entry['file']}"
            )
        else:
            detail = entry.get("error") or "unrecognized"
            warnings = entry.get("warnings") or []
            if warnings:
                detail = warnings[0]
            lines.append(f"  UNRECOGNIZED  {entry['file']}  ({detail})")
    if not result["files"]:
        lines.append("  No files found.")
    for warning in result.get("warnings") or []:
        lines.append(f"Warning: {warning}")
    return CliResult("\n".join(lines), 0)


__all__ = [
    "BuildParams",
    "LatestParams",
    "SourcesParams",
    "TOOLSET",
    "WriteParams",
    "digest_build",
    "digest_latest",
    "digest_sources",
    "digest_write",
    "plugin",
]