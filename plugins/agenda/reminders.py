"""Hard-deadline reminders through Eva's cron service.

A reminder is a single one-shot job (``repeat=1``) named
``agenda-reminder``.  Where it is delivered depends on the ``reminders``
setting:

* ``wake`` (default) – no explicit target, so Eva delivers it to the chat
  the entry was created in when that chat can receive it;
* ``cron`` – delivered to the ``cron_deliver`` setting;
* ``off`` – nothing is scheduled.

Cancelling (done / drop / snooze / a replacement time on edit) removes the
job this plugin created.  No subprocess is ever started: everything goes
through ``services.cron``.
"""

from __future__ import annotations

from datetime import datetime

from .entries import AgendaSettings, Entry

JOB_NAME = "agenda-reminder"
REF_PREFIX = "cron:"


class ReminderBook:
    """Arms and clears the one-shot cron reminder attached to an entry."""

    def __init__(self, services, settings: AgendaSettings):
        self._services = services
        self._settings = settings

    def clear(self, entry: Entry) -> None:
        """Remove the entry's live reminder job, if it has one."""
        if not entry.reminder_ref:
            return
        job_id = entry.reminder_ref.removeprefix(REF_PREFIX)
        entry.reminder_ref = None
        try:
            self._services.cron.remove(job_id)
        except Exception:
            pass  # already gone, or never ours to remove

    def arm(self, entry: Entry, at: datetime) -> str:
        """(Re)schedule ``entry``'s reminder for ``at``.

        Returns ``""`` when a job was created (or reminders are off) and a
        human-readable note explaining the failure otherwise.  The entry
        itself is still saved by the caller either way.
        """
        self.clear(entry)
        if self._settings.reminder_mode == "off":
            return ""

        deliver = (
            None
            if self._settings.reminder_mode == "wake"
            else self._settings.cron_target
        )
        prompt = (
            f"Agenda [{entry.entry_id}] reminder: {entry.headline}. "
            f"Check it, then act or message {self._settings.who}; "
            "update the agenda."
        )
        try:
            job = self._services.cron.create(
                at.isoformat(timespec="seconds"),
                prompt,
                name=JOB_NAME,
                deliver=deliver,
                repeat=1,
                timezone=self._settings.tz_name or None,
            )
        except PermissionError:
            return (
                "reminder not set: this is a cron run and "
                "cron.allow_agent_scheduling is off"
            )
        except ValueError as exc:
            return f"reminder not set: {exc}"
        except Exception:
            return "reminder not set: Eva's cron service did not confirm it"

        entry.reminder_ref = f"{REF_PREFIX}{job.id}"
        return ""
