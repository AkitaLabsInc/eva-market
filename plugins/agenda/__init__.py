"""Agenda for Eva — the agent's own running todo list, surfaced when due.

One model tool (``agenda``) manages the list: add, list, tick off, drop,
snooze, edit and search the archive of closed entries.  A ``pre_llm_call``
hook puts entries due within the next day into each turn as context (at
most five, capped by the ``max_tokens`` setting), so follow-ups surface in
conversation instead of needing alarms.  Hard deadlines can additionally
arm a one-shot Eva cron reminder via ``remind_at``.

The same actions are available to people directly as ``eva agenda ...``
CLI commands.  State lives in the profile's plugin data directory
(``open.json``, ``archive.jsonl``, ``seen.json``); settings come from
``plugins.entries.agenda.settings``.
"""

from __future__ import annotations

import hashlib
import logging
import time
from typing import Literal

from hermes_sdk import (
    CliArgument,
    CliContext,
    CliResult,
    HookContext,
    Plugin,
    ToolCall,
    ToolParams,
    turn,
)
from hermes_sdk.hooks import AddContext, TurnInput
from pydantic import Field

from .entries import AgendaSettings
from .ledger import Ledger
from .operations import execute
from .present import due_digest

logger = logging.getLogger(__name__)
plugin = Plugin()

# How often (seconds) the hook re-shows the full digest in a chat even when
# nothing changed; between re-shows it sends a one-line "unchanged" note.
RESHOW_AFTER_SECONDS = 3600
SEEN_CACHE_LIMIT = 200


# ── per-turn hook ─────────────────────────────────────────────────────────────


@plugin.on(turn.before_start)
def surface_due_entries(ctx: HookContext, event: TurnInput) -> AddContext | None:
    """Add entries due within 24h to the turn; nothing due adds nothing.

    Subagent turns and sessions without an ID get nothing.  Per chat, the
    full digest is shown on the first turn, whenever it changes, and at
    most hourly; otherwise a short "unchanged since last shown" line is
    sent instead of repeating the whole digest.
    """
    try:
        session_id = str(event.session_id or "")
        if not session_id or event.parent_session_id:
            return None

        services = ctx.services
        settings = AgendaSettings.load(services)
        ledger = Ledger(services)
        entries = ledger.load_open()
        if not entries:
            return None

        digest = due_digest(
            entries,
            settings=settings,
            now=settings.now(),
            budget_tokens=settings.budget_tokens,
        )
        if not digest:
            return None

        fingerprint = hashlib.sha1(digest.encode()).hexdigest()[:10]
        seen = ledger.load_seen()
        previous = seen.get(session_id, {})
        moment = time.time()
        needs_full = (
            event.is_first_turn
            or previous.get("h") != fingerprint
            or moment - previous.get("t", 0) > RESHOW_AFTER_SECONDS
        )
        if not needs_full:
            short = digest.split(" (tool", 1)[0]
            return AddContext(f"{short}, unchanged since last shown.")

        seen[session_id] = {"h": fingerprint, "t": moment}
        trimmed = dict(
            sorted(seen.items(), key=lambda item: item[1]["t"])[-SEEN_CACHE_LIMIT:]
        )
        ledger.save_seen(trimmed)
        return AddContext(digest)
    except Exception as exc:  # a broken agenda must never break a turn
        logger.debug("agenda turn hook failed: %s", exc)
        return None


# ── model tool ────────────────────────────────────────────────────────────────


class AgendaActionParams(ToolParams, extra="ignore"):
    """Parameters for the single ``agenda`` tool."""

    action: Literal["list", "add", "done", "drop", "snooze", "edit", "search"]
    id: str | None = Field(default=None, description="item id for done/drop/snooze/edit")
    text: str | None = Field(default=None, description="one line: what, and the next step")
    owner: Literal["me", "user"] | None = Field(
        default=None, description="who has the next move (default me)"
    )
    when: str | None = Field(
        default=None, description="required on add: when it must happen or be looked at"
    )
    context: str | None = Field(
        default=None,
        description="required on add: why it matters, source, next step (1-2 lines)",
    )
    remind_at: str | None = Field(
        default=None,
        description="hard deadlines only: schedules a one-shot reminder that fires even if the user is silent",
    )
    until: str | None = Field(
        default=None, description="snooze: hide until this time (default +2h); no alarm"
    )
    note: str | None = Field(default=None, description="done/drop: outcome, kept in the archive")
    query: str | None = Field(default=None, description="search: text to find in the archive")


@plugin.tool(toolset="agenda", emoji="📋", summary="Your running todo list")
def agenda(ctx: ToolCall, args: AgendaActionParams) -> str:
    """Your running todo list. Items due within 24h are shown to you each turn; `list` shows the rest. Add anything you owe the user or are waiting on them for. Every item needs `when` (today, tomorrow, this week, a date or a time: when it must happen or be looked at) and `context` (why it matters, where it came from, the next step). Items are raised in conversation when due, not by alarms. Security alerts (sign-ins, password or recovery changes) and money at risk are never agenda items: tell the user right away. Use remind_at ONLY for hard deadlines that must fire even if the user is silent (flight check-in, a renewal cutoff, a timed job of yours); it schedules a one-shot Eva cron job. Snooze hides an item until a time; it comes back into this list then, with no alarm. If the user defers: 'later' = +2h, 'tomorrow' only if they say it, else the time they name. Tick (done) or drop items the moment they resolve, with a short note; they move to a searchable archive. Keep it under 15 open: merge or drop stale items. Times: today, tomorrow, this week, next week, +2h, 14:30, 2026-11-20, 2026-11-20 14:30."""
    return execute(ctx.services, args.model_dump(exclude_none=True))


# ── CLI surface (`eva agenda ...`) ────────────────────────────────────────────


def _cli_result(services, params: dict) -> CliResult:
    text = execute(services, params)
    failed = (
        text.startswith("error:")
        or text.startswith("no open item")
        or text == "no archived match"
        or text == "unknown action"
    )
    return CliResult(text, 1 if failed else 0)


def _given(args, *keys):
    """Only the arguments the user actually supplied, keyed for execute()."""
    return {key: args.get(key) for key in keys if args.get(key) is not None}


@plugin.cli_command("agenda", "Your running todo list (eva agenda list|add|done|drop|snooze|edit|search)")
def agenda_root(ctx: CliContext, args) -> CliResult:
    return CliResult(
        "Use: eva agenda list | add TEXT WHEN --context ... | done ID | "
        "drop ID | snooze ID [--until ...] | edit ID [...] | search QUERY"
    )


@plugin.cli_command("agenda list", "Show open agenda items, soonest first")
def agenda_list(ctx: CliContext, args) -> CliResult:
    return _cli_result(ctx.services, {"action": "list"})


@plugin.cli_command(
    "agenda add",
    "Add an item: eva agenda add TEXT WHEN --context WHY/SOURCE/NEXT-STEP",
    arguments=(
        CliArgument("text", "One line: what, and the next step"),
        CliArgument("when", "today, tomorrow, this week, +2h, 14:30, 2026-11-20 ..."),
        CliArgument("--context", "Why it matters, where it came from, the next step"),
        CliArgument("--owner", "Who has the next move", choices=("me", "user")),
        CliArgument("--remind-at", "Hard deadline only: one-shot reminder time"),
    ),
)
def agenda_add(ctx: CliContext, args) -> CliResult:
    params = {"action": "add", **_given(args, "text", "when", "context", "owner", "remind_at")}
    return _cli_result(ctx.services, params)


@plugin.cli_command(
    "agenda done",
    "Tick an item off and archive it",
    arguments=(
        CliArgument("id", "Item id from `eva agenda list`"),
        CliArgument("--note", "Short outcome, kept in the archive"),
    ),
)
def agenda_done(ctx: CliContext, args) -> CliResult:
    return _cli_result(ctx.services, {"action": "done", **_given(args, "id", "note")})


@plugin.cli_command(
    "agenda drop",
    "Drop an item and archive it",
    arguments=(
        CliArgument("id", "Item id from `eva agenda list`"),
        CliArgument("--note", "Short outcome, kept in the archive"),
    ),
)
def agenda_drop(ctx: CliContext, args) -> CliResult:
    return _cli_result(ctx.services, {"action": "drop", **_given(args, "id", "note")})


@plugin.cli_command(
    "agenda snooze",
    "Hide an item until a time (default +2h)",
    arguments=(
        CliArgument("id", "Item id from `eva agenda list`"),
        CliArgument("--until", "Show it again from this time"),
    ),
)
def agenda_snooze(ctx: CliContext, args) -> CliResult:
    return _cli_result(ctx.services, {"action": "snooze", **_given(args, "id", "until")})


@plugin.cli_command(
    "agenda edit",
    "Edit an item's text, when, context, owner or reminder",
    arguments=(
        CliArgument("id", "Item id from `eva agenda list`"),
        CliArgument("--text", "New one-line text"),
        CliArgument("--when", "New due time"),
        CliArgument("--context", "New why/source/next-step line"),
        CliArgument("--owner", "Who has the next move", choices=("me", "user")),
        CliArgument("--remind-at", "Hard deadline only: one-shot reminder time"),
    ),
)
def agenda_edit(ctx: CliContext, args) -> CliResult:
    params = {
        "action": "edit",
        **_given(args, "id", "text", "when", "context", "owner", "remind_at"),
    }
    return _cli_result(ctx.services, params)


@plugin.cli_command(
    "agenda search",
    "Search the archive of done/dropped items",
    arguments=(CliArgument("query", "Text to find in the archive"),),
)
def agenda_search(ctx: CliContext, args) -> CliResult:
    return _cli_result(ctx.services, {"action": "search", **_given(args, "query")})


__all__ = ["AgendaActionParams", "plugin"]
