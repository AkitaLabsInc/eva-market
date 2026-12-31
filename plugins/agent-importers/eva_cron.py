"""Cron jobs for routines an import creates, through Eva's plugin SDK (``services.cron``).

Eva's ``CronService`` owns the scheduler: this module only translates a routine (name, prompt,
schedule, time zone, skills) into ``CronService.create`` and reads jobs back by id for the
before-you-resume check.  Jobs belong to the serving profile and to this plugin, which is exactly
what an import into the profile running the command needs.
"""

from __future__ import annotations

from typing import Any, Optional, Sequence

from hermes_sdk import CronJob, CronService


class RoutineCron:
    """The serving profile's cron store as the routine importers need it."""

    def __init__(self, cron: CronService, connected_platforms: Sequence[str] = ()) -> None:
        self._cron = cron
        self._connected = tuple(str(p).strip().lower() for p in connected_platforms if str(p).strip())

    @property
    def deliver(self) -> Optional[str]:
        """Where a job's output goes: the first platform this profile has connected, else local."""
        return self._connected[0] if self._connected else None

    def names(self) -> set[str]:
        """Names of this plugin's existing jobs (paused and finished ones included)."""
        try:
            return {str(job.name) for job in self._cron.list()}
        except Exception:
            return set()

    def parse_schedule(self, expression: str) -> str:
        """``expression`` when Eva's scheduler accepts it; raises ValueError when it does not."""
        self._cron.preview_next_run(str(expression))
        return str(expression)

    def create(self, *, prompt: str, schedule: str, name: str, skills: Sequence[str] = (),
               paused: bool = False, paused_reason: Optional[str] = None,
               timezone: Optional[str] = None, deliver: Optional[str] = None) -> CronJob:
        kwargs: dict[str, Any] = {"name": name, "skills": tuple(skills)}
        if paused:
            kwargs["paused"] = True
            if paused_reason:
                kwargs["paused_reason"] = paused_reason
        if timezone:
            kwargs["timezone"] = timezone
        target = deliver or self.deliver
        if target:
            kwargs["deliver"] = target
        return self._cron.create(schedule, prompt, **kwargs)

    def get(self, job_id: str) -> Optional[CronJob]:
        try:
            return self._cron.get(str(job_id))
        except Exception:
            return None

    def next_run(self, job: CronJob) -> Optional[str]:
        """When ``job`` would first fire if it were resumed now (ISO 8601), or None."""
        try:
            return self._cron.preview_next_run(job.schedule, timezone=job.timezone)
        except Exception:
            return None
