"""Rendering agenda entries as text.

Two views exist:

* the full listing (the ``list`` action) – every visible entry, soonest
  first, each followed by its background line;
* the due digest (the per-turn hook) – only entries due within the next
  day, one line each, background only for items already due, capped by
  the token budget.
"""

from __future__ import annotations

from datetime import datetime

from .entries import AgendaSettings, Entry

SOFT_LIMIT = 15  # past this many open entries, nudge the agent to tidy up
DIGEST_WINDOW_HOURS = 24
DIGEST_MAX = 5
CHARS_PER_TOKEN = 4


def stamp(iso: str, zone) -> str:
    """``Mon 02 Jan 09:30`` for an ISO timestamp, in the configured zone."""
    return datetime.fromisoformat(iso).astimezone(zone).strftime("%a %d %b %H:%M")


def describe(moment: datetime, now: datetime) -> str:
    """Short relative label: OVERDUE / today / tomorrow / in Nd."""
    if moment < now:
        return "OVERDUE"
    delta_days = (moment.date() - now.date()).days
    if delta_days == 0:
        return "today"
    if delta_days == 1:
        return "tomorrow"
    return f"in {delta_days}d"


def _visible(entries: list[Entry], now: datetime) -> list[Entry]:
    return [entry for entry in entries if not entry.is_snoozed(now)]


def _speaker(entry: Entry, settings: AgendaSettings) -> str:
    return "you" if entry.owner == "me" else settings.who


def _when_label(entry: Entry, settings: AgendaSettings, now: datetime) -> str:
    if not entry.due:
        return "NO DATE: set one"
    return f"{describe(entry.due_dt(), now)}, {stamp(entry.due, settings.zone)}"


def full_listing(
    entries: list[Entry], *, settings: AgendaSettings, now: datetime
) -> str:
    """The ``list`` view: all visible entries with their background lines."""
    visible = _visible(entries, now)
    hidden_count = len(entries) - len(visible)
    far_future = datetime.max.replace(tzinfo=settings.zone)
    ordered = sorted(
        visible,
        key=lambda entry: (entry.due_dt() or far_future, entry.created),
    )
    due_now = sum(
        1 for entry in visible if entry.due_dt() is not None and entry.due_dt() <= now
    )

    header_parts = [f"[agenda] {len(visible)} open"]
    if hidden_count:
        header_parts.append(f", {hidden_count} snoozed")
    if len(visible) > SOFT_LIMIT:
        header_parts.append(". Over 15: tick, drop or merge stale items")
    header_parts.append(
        " (tool `agenda`: add/done/drop/snooze/edit/list/search; keep it true)"
    )
    if due_now:
        header_parts.append(
            f". {due_now} due: raise ONE at a natural break (task just finished, "
            "or a casual message), never mid-task; if they defer, snooze it: "
            "'later' = +2h, 'tomorrow' = tomorrow, or the time they name"
        )
    header_parts.append(":")
    lines = ["".join(header_parts)]

    for entry in ordered:
        background = entry.background or "no context: add why/source/next step"
        lines.append(
            f"- [{entry.entry_id}] {_when_label(entry, settings, now)}"
            f" | {_speaker(entry, settings)}: {entry.headline}\n"
            f"    {background} (added {stamp(entry.created, settings.zone)})"
        )
    return "\n".join(lines)


def due_digest(
    entries: list[Entry],
    *,
    settings: AgendaSettings,
    now: datetime,
    budget_tokens: int,
) -> str | None:
    """The hook view, or ``None`` when nothing is due within the window."""
    visible = _visible(entries, now)
    soon = [
        entry
        for entry in visible
        if entry.due_dt() is not None
        and (entry.due_dt() - now).total_seconds() < DIGEST_WINDOW_HOURS * 3600
    ]
    if not soon:
        return None
    soon.sort(key=lambda entry: entry.due_dt())

    header = (
        f"[agenda] {len(soon)} due within {DIGEST_WINDOW_HOURS}h of "
        f"{len(visible)} open (tool `agenda`; `list` for the rest). "
        "Raise ONE at a natural break, never mid-task; 'later' = snooze +2h:"
    )
    char_budget = budget_tokens * CHARS_PER_TOKEN
    lines = [header]
    shown = 0
    for entry in soon[:DIGEST_MAX]:
        line = (
            f"- [{entry.entry_id}] {_when_label(entry, settings, now)}"
            f" | {_speaker(entry, settings)}: {entry.headline}"
        )
        if entry.due_dt() <= now:
            line += f"\n    {entry.background}"
        used = sum(len(part) + 1 for part in lines)
        if used + len(line) > char_budget:
            break
        lines.append(line)
        shown += 1

    remaining = len(soon) - shown
    if remaining > 0:
        lines.append(f"+{remaining} more due: `agenda list`")
    return "\n".join(lines)
