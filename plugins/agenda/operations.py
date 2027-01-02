"""The seven agenda actions, shared by the model tool and the CLI.

One :class:`AgendaBook` is built per call: it loads the settings, the open
entries and the current time once, then each action method does its piece
and persists.  Every action returns the plain-text result the model (or
the CLI user) sees; input problems are reported as ``error: ...`` strings
rather than raised, matching the surface callers expect.
"""

from __future__ import annotations

import json
import secrets
from datetime import datetime
from typing import Mapping

from .entries import (
    BACKGROUND_LIMIT,
    HEADLINE_LIMIT,
    AgendaSettings,
    Entry,
    minute_iso,
    parse_due,
)
from .ledger import Ledger
from .present import full_listing, stamp
from .reminders import ReminderBook

ARCHIVE_SEARCH_HITS = 20


class AgendaBook:
    def __init__(self, services):
        self.settings = AgendaSettings.load(services)
        self.ledger = Ledger(services)
        self.reminders = ReminderBook(services, self.settings)
        self.now = self.settings.now()
        self.entries = self.ledger.load_open()

    # -- helpers --------------------------------------------------------------

    def _due(self, spelling) -> datetime:
        return parse_due(spelling, now=self.now, zone=self.settings.zone)

    def _find(self, entry_id) -> Entry | None:
        return next(
            (entry for entry in self.entries if entry.entry_id == entry_id), None
        )

    @staticmethod
    def _not_found(entry_id) -> str:
        return f"no open item {entry_id!r}"

    @staticmethod
    def _length_problem(params: Mapping):
        if len(params.get("text") or "") > HEADLINE_LIMIT:
            return (
                f"error: text over {HEADLINE_LIMIT} chars; "
                "shorten it (detail goes in context)"
            )
        if len(params.get("context") or "") > BACKGROUND_LIMIT:
            return (
                f"error: context over {BACKGROUND_LIMIT} chars; "
                "keep why/source/next step only"
            )
        return None

    def _fresh_id(self) -> str:
        taken = {entry.entry_id for entry in self.entries}
        candidate = secrets.token_hex(2)
        while candidate in taken:
            candidate = secrets.token_hex(2)
        return candidate

    def _save(self) -> None:
        self.ledger.save_open(self.entries)

    # -- actions --------------------------------------------------------------

    def list_open(self) -> str:
        if not self.entries:
            return "agenda empty"
        text = full_listing(self.entries, settings=self.settings, now=self.now)
        snoozed = [
            entry
            for entry in self.entries
            if entry.is_snoozed(self.now)
        ]
        if snoozed:
            lines = "\n".join(
                f"- [{entry.entry_id}] snoozed until "
                f"{stamp(entry.snoozed_until, self.settings.zone)}"
                f" | {entry.headline}"
                for entry in snoozed
            )
            text += f"\nSnoozed:\n{lines}"
        return text

    def add(self, params: Mapping) -> str:
        problem = self._length_problem(params)
        if problem:
            return problem
        if not (params.get("text") and params.get("when") and params.get("context")):
            return (
                "error: add needs `text` (one line: what, and the next step), "
                "`when` (today/tomorrow/this week/date/time) and `context` "
                "(why it matters, where it came from, next step)"
            )
        entry = Entry.fresh(
            entry_id=self._fresh_id(),
            headline=params["text"].strip(),
            owner=params.get("owner") or "me",
            when_iso=minute_iso(self._due(params["when"])),
            created_iso=minute_iso(self.now),
            background=params["context"].strip(),
        )
        entry.stamp(
            "added", f"when {stamp(entry.due, self.settings.zone)}", self.now
        )
        note = ""
        if params.get("remind_at"):
            note = self.reminders.arm(entry, self._due(params["remind_at"]))
        self.entries.append(entry)
        self._save()

        reply = f"added [{entry.entry_id}]"
        if entry.reminder_ref:
            reply += f", reminder {entry.reminder_ref}"
        if note:
            reply += f"; {note}"
        return reply

    def close(self, params: Mapping, *, status: str) -> str:
        entry = self._find(params.get("id"))
        if entry is None:
            return self._not_found(params.get("id"))
        verb = "done" if status == "done" else "drop"
        entry.close(status, params.get("note"), self.now)
        self.entries.remove(entry)
        # Archive first (the row keeps its reminder reference as history),
        # then cancel the live job.
        self.ledger.append_closed(entry)
        self.reminders.clear(entry)
        self._save()
        return f"{verb} [{entry.entry_id}] archived"

    def snooze(self, params: Mapping) -> str:
        entry = self._find(params.get("id"))
        if entry is None:
            return self._not_found(params.get("id"))
        until = self._due(params.get("until") or "+2h")
        entry.snoozed_until = minute_iso(until)
        entry.stamp(
            "snoozed",
            f"until {stamp(entry.snoozed_until, self.settings.zone)}",
            self.now,
        )
        self.reminders.clear(entry)
        self._save()
        return (
            f"snoozed [{entry.entry_id}] until "
            f"{stamp(entry.snoozed_until, self.settings.zone)}"
        )

    def edit(self, params: Mapping) -> str:
        problem = self._length_problem(params)
        if problem:
            return problem
        entry = self._find(params.get("id"))
        if entry is None:
            return self._not_found(params.get("id"))
        if params.get("text"):
            entry.headline = params["text"]
        if params.get("owner"):
            entry.owner = params["owner"]
        if params.get("context"):
            entry.background = params["context"]
        if params.get("when"):
            entry.due = minute_iso(self._due(params["when"]))
        note = ""
        if params.get("remind_at"):
            note = self.reminders.arm(entry, self._due(params["remind_at"]))
        changed = ", ".join(
            key
            for key in ("text", "owner", "context", "when", "remind_at")
            if params.get(key)
        )
        entry.stamp("edited", changed, self.now)
        self._save()
        reply = f"edited [{entry.entry_id}]"
        if note:
            reply += f"; {note}"
        return reply

    def search_archive(self, params: Mapping) -> str:
        needle = (params.get("query") or "").lower()
        hits: list[str] = []
        for raw_line in self.ledger.archive_lines():
            if needle not in raw_line.lower():
                continue
            row = json.loads(raw_line)
            trail = "; ".join(
                f"{stamp(when, self.settings.zone)} {action}"
                + (f" {detail}" if detail else "")
                for when, action, detail in row.get("history", [])
            )
            if not trail:
                trail = f"added {stamp(row['created'], self.settings.zone)}"
            hit = f"[{row['id']}] {row['status']}: {row['text']}\n    {trail}"
            if row.get("note"):
                hit += f"\n    outcome: {row['note']}"
            hits.append(hit)
        return "\n".join(hits[-ARCHIVE_SEARCH_HITS:]) or "no archived match"


def execute(services, params: Mapping) -> str:
    """Run one action by name; bad input comes back as an ``error:`` string."""
    book = AgendaBook(services)
    action = params.get("action")
    handlers = {
        "list": lambda: book.list_open(),
        "add": lambda: book.add(params),
        "done": lambda: book.close(params, status="done"),
        "drop": lambda: book.close(params, status="dropped"),
        "snooze": lambda: book.snooze(params),
        "edit": lambda: book.edit(params),
        "search": lambda: book.search_archive(params),
    }
    handler = handlers.get(action)
    if handler is None:
        return "unknown action"
    try:
        return handler()
    except (KeyError, ValueError) as exc:
        return f"error: {exc}"
