"""One-shot Eva cron reminders for FOMC meetings, earnings and custom dates.

Reminders are created through the SDK cron service (``services.cron``): a naive ISO
timestamp plus the reminder's IANA timezone is a one-shot run, so each reminder fires
exactly once with the prompt text as the cron message. Metadata (kind, title, symbol,
event date/time) is kept in ``market-calendar.sqlite3`` under ``services.data_dir`` and
joined with ``services.cron.list()`` when listing.
"""

from __future__ import annotations

import logging
import re
from datetime import date, datetime, time as dt_time, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .calendar_service import (
    CalendarError,
    MarketCalendarService,
    _parse_hhmm,
    parse_iso_date,
)
logger = logging.getLogger(__name__)

REMINDER_PREFIX = "mkt-calendar:"
MAX_TITLE_CHARS = 160
MAX_MINUTES_BEFORE = 720
FOMC_STATEMENT_TIME = dt_time(14, 0)
EARNINGS_REMINDER_LOOKAHEAD_DAYS = 30
_WHITESPACE_RE = re.compile(r"\s+")


def _clean_title(value: Any) -> str:
    return _WHITESPACE_RE.sub(" ", str(value or "").strip())


def _job_name(title: str) -> str:
    clean = _clean_title(title) or "reminder"
    name = f"{REMINDER_PREFIX} {clean}"
    if len(name) > 100:
        name = name[:97].rstrip() + "..."
    return name


def _zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise CalendarError(f"Unknown reminder timezone: {name!r}", reason="invalid_arguments") from exc


def _weekday(day: date) -> str:
    return day.strftime("%A")


class ReminderManager:
    def __init__(self, service: MarketCalendarService) -> None:
        self.service = service

    # ── cron plumbing ───────────────────────────────────────────────────────

    def _cron(self):
        services = self.service.services
        cron = getattr(services, "cron", None) if services is not None else None
        if cron is None:
            raise CalendarError(
                "Eva's cron service is not available in this context; reminders need an "
                "Eva profile with cron enabled.",
                reason="cron_unavailable",
            )
        return cron

    def _cron_jobs(self) -> tuple[Any, ...]:
        cron = self._cron()
        try:
            return tuple(cron.list())
        except PermissionError as exc:
            raise CalendarError(
                "Eva's cron service refused the request (permission denied)",
                reason="cron_denied",
            ) from exc
        except Exception as exc:  # noqa: BLE001 - cron boundary
            raise CalendarError(
                f"Eva's cron service did not answer ({type(exc).__name__}); reminders are unavailable.",
                reason="cron_unavailable",
            ) from exc

    # ── planning ────────────────────────────────────────────────────────────

    def _lead_minutes(self, minutes_before: int | None) -> int:
        if minutes_before is None:
            return self.service.default_reminder_minutes_before
        value = int(minutes_before)
        if not 0 <= value <= MAX_MINUTES_BEFORE:
            raise ValueError(
                f"minutes_before must be between 0 and {MAX_MINUTES_BEFORE}"
            )
        return value

    def _plan_fomc(
        self,
        *,
        date_text: str | None,
        time_text: str | None,
        minutes_before: int | None,
        zone_name: str,
        zone: ZoneInfo,
        now_local: datetime,
    ) -> dict[str, Any]:
        lead = self._lead_minutes(minutes_before)
        today_local = now_local.date()
        meetings, _ = self.service._fomc_window(
            today_local, today_local + timedelta(days=730)
        )
        target: date | None = None
        if date_text:
            target = parse_iso_date(date_text, field="date")
            candidates = [
                meeting
                for meeting in meetings
                if date.fromisoformat(meeting["start_date"])
                <= target
                <= date.fromisoformat(meeting["end_date"])
            ]
            if not candidates:
                raise CalendarError(
                    f"No FOMC meeting covers {target.isoformat()} in the Federal Reserve "
                    "calendar; use calendar_fomc to list scheduled meetings.",
                    reason="not_found",
                )
        else:
            candidates = sorted(meetings, key=lambda m: m["end_date"])

        passed: list[str] = []
        chosen: dict[str, Any] | None = None
        reminder_dt: datetime | None = None
        for meeting in candidates:
            decision = date.fromisoformat(meeting["end_date"])
            if decision < today_local:
                continue
            if time_text:
                clock_time = _parse_hhmm(time_text, field="time")
                candidate_dt = datetime.combine(decision, clock_time, tzinfo=zone)
            else:
                anchor = datetime.combine(decision, FOMC_STATEMENT_TIME, tzinfo=zone)
                candidate_dt = anchor - timedelta(minutes=lead)
            if candidate_dt <= now_local:
                passed.append(candidate_dt.strftime("%Y-%m-%d %H:%M"))
                continue
            chosen = meeting
            reminder_dt = candidate_dt
            break
        if chosen is None:
            if passed:
                raise CalendarError(
                    f"The reminder time for the next FOMC meeting ({passed[-1]} {zone_name}) "
                    "has already passed; pass a later meeting date or a different time.",
                    reason="time_in_past",
                )
            raise CalendarError(
                "No upcoming FOMC meeting was found in the Federal Reserve calendar.",
                reason="not_found",
            )
        assert reminder_dt is not None
        decision = date.fromisoformat(chosen["end_date"])
        label = chosen["label"]
        title = f"FOMC meeting {label}"
        detail = (
            f"FOMC meeting {label}. The Federal Reserve is expected to publish its "
            f"policy statement on {_weekday(decision)} {decision.isoformat()} at 14:00 ET."
        )
        return {
            "kind": "fomc",
            "title": title,
            "symbol": None,
            "event_date": decision.isoformat(),
            "event_time": reminder_dt.strftime("%H:%M"),
            "prompt": _build_prompt(detail),
            "detail": detail,
            "minutes_before": lead,
        }

    def _earnings_reminder_dt(
        self,
        *,
        event_date: date,
        time_of_day: str | None,
        time_text: str | None,
        lead: int,
        zone: ZoneInfo,
    ) -> datetime:
        if time_text:
            clock_time = _parse_hhmm(time_text, field="time")
            return datetime.combine(event_date, clock_time, tzinfo=zone)
        if time_of_day == "pre-market":
            anchor = dt_time(9, 30)
        elif time_of_day == "after-hours":
            anchor = dt_time(16, 0)
        else:
            anchor = dt_time(9, 30)
        return datetime.combine(event_date, anchor, tzinfo=zone) - timedelta(minutes=lead)

    def _plan_earnings(
        self,
        *,
        symbol: str | None,
        date_text: str | None,
        time_text: str | None,
        minutes_before: int | None,
        days_ahead: int | None,
        zone_name: str,
        zone: ZoneInfo,
        now_local: datetime,
    ) -> dict[str, Any]:
        if not symbol or not str(symbol).strip():
            raise ValueError("symbol is required for kind=earnings")
        sym = self.service._normalize_symbol(symbol)
        assert sym is not None
        lead = self._lead_minutes(minutes_before)
        today_local = now_local.date()
        if days_ahead is not None and not 0 <= int(days_ahead) <= 31:
            raise ValueError("days_ahead must be between 0 and 31")
        passed_match: str | None = None

        if date_text:
            target = parse_iso_date(date_text, field="date")
            if target < today_local:
                raise CalendarError(
                    f"date {target.isoformat()} is in the past", reason="time_in_past"
                )
            data, _ = self.service._nasdaq_day("earnings", target)
            matches = [row for row in data.get("rows", []) if row.get("symbol") == sym]
            if not matches:
                raise CalendarError(
                    f"Nasdaq does not list {sym} earnings on {target.isoformat()}; "
                    "use calendar_earnings to find its next date.",
                    reason="not_found",
                )
            row = matches[0]
            reminder_dt = self._earnings_reminder_dt(
                event_date=target,
                time_of_day=row.get("time_of_day"),
                time_text=time_text,
                lead=lead,
                zone=zone,
            )
            if reminder_dt <= now_local:
                raise CalendarError(
                    f"The reminder time {reminder_dt.strftime('%Y-%m-%d %H:%M')} {zone_name} "
                    "for this earnings date has already passed; pass a later date or time.",
                    reason="time_in_past",
                )
            return self._earnings_plan(row, target, reminder_dt, lead)

        ahead = EARNINGS_REMINDER_LOOKAHEAD_DAYS if days_ahead is None else int(days_ahead)
        errors: list[str] = []
        searched = 0
        for offset in range(ahead + 1):
            day = today_local + timedelta(days=offset)
            searched += 1
            try:
                data, _ = self.service._nasdaq_day("earnings", day)
            except CalendarError as exc:
                errors.append(f"{day.isoformat()}: {exc}")
                continue
            matches = [row for row in data.get("rows", []) if row.get("symbol") == sym]
            if not matches:
                continue
            row = matches[0]
            reminder_dt = self._earnings_reminder_dt(
                event_date=day,
                time_of_day=row.get("time_of_day"),
                time_text=time_text,
                lead=lead,
                zone=zone,
            )
            if reminder_dt <= now_local:
                passed_match = reminder_dt.strftime("%Y-%m-%d %H:%M")
                continue
            return self._earnings_plan(row, day, reminder_dt, lead)

        if errors and len(errors) >= searched:
            raise CalendarError(
                f"Nasdaq earnings calendar unavailable for {sym}: {errors[0]}",
                reason="unavailable",
            )
        if passed_match:
            raise CalendarError(
                f"{sym} reports earnings on {today_local.isoformat()}, but the reminder time "
                f"{passed_match} {zone_name} has already passed.",
                reason="time_in_past",
            )
        raise CalendarError(
            f"No Nasdaq earnings listing for {sym} in the next {ahead + 1} days "
            f"({today_local.isoformat()} to {(today_local + timedelta(days=ahead)).isoformat()}); "
            "pass days_ahead (max 31) or a specific date.",
            reason="not_found",
        )

    def _earnings_plan(
        self,
        row: dict[str, Any],
        event_date: date,
        reminder_dt: datetime,
        lead: int,
    ) -> dict[str, Any]:
        symbol = str(row.get("symbol") or "")
        name = str(row.get("name") or "")
        when = row.get("time_of_day")
        title = f"{symbol} earnings ({event_date.isoformat()})"
        when_phrase = ""
        if when == "pre-market":
            when_phrase = " before market open"
        elif when == "after-hours":
            when_phrase = " after market close"
        eps_phrase = ""
        eps = row.get("eps_forecast")
        if eps is not None:
            try:
                eps_phrase = f" Consensus EPS forecast: ${float(eps):.2f}."
            except (TypeError, ValueError):
                eps_phrase = ""
        detail = (
            f"{name + ' ' if name else ''}({symbol}) reports earnings on "
            f"{event_date.isoformat()}{when_phrase}.{eps_phrase}"
        )
        return {
            "kind": "earnings",
            "title": title,
            "symbol": symbol,
            "event_date": event_date.isoformat(),
            "event_time": reminder_dt.strftime("%H:%M"),
            "prompt": _build_prompt(detail),
            "detail": detail,
            "minutes_before": lead,
        }

    def _plan_custom(
        self,
        *,
        date_text: str | None,
        time_text: str | None,
        title: str | None,
        minutes_before: int | None,
        zone_name: str,
        zone: ZoneInfo,
        now_local: datetime,
    ) -> dict[str, Any]:
        if not date_text:
            raise ValueError("date is required for kind=custom (YYYY-MM-DD)")
        clean_title = _clean_title(title)
        if not clean_title:
            raise ValueError("title is required for kind=custom")
        if len(clean_title) > MAX_TITLE_CHARS:
            raise ValueError(f"title must be at most {MAX_TITLE_CHARS} characters")
        target = parse_iso_date(date_text, field="date")
        if minutes_before is not None and not 0 <= int(minutes_before) <= MAX_MINUTES_BEFORE:
            raise ValueError(
                f"minutes_before must be between 0 and {MAX_MINUTES_BEFORE}"
            )
        if time_text:
            clock_time = _parse_hhmm(time_text, field="time")
        else:
            clock_time = _parse_hhmm(self.service.default_reminder_time, field="time")
        reminder_dt = datetime.combine(target, clock_time, tzinfo=zone)
        if reminder_dt <= now_local:
            raise CalendarError(
                f"The reminder time {reminder_dt.strftime('%Y-%m-%d %H:%M')} {zone_name} "
                "has already passed; choose a future date or time.",
                reason="time_in_past",
            )
        detail = (
            f"{clean_title} — {target.isoformat()} at "
            f"{reminder_dt.strftime('%H:%M')} ({zone_name})."
        )
        return {
            "kind": "custom",
            "title": clean_title,
            "symbol": None,
            "event_date": target.isoformat(),
            "event_time": reminder_dt.strftime("%H:%M"),
            "prompt": _build_prompt(detail),
            "detail": detail,
            "minutes_before": minutes_before,
        }

    # ── actions ─────────────────────────────────────────────────────────────

    def create(
        self,
        *,
        kind: str,
        symbol: str | None = None,
        date_text: str | None = None,
        time_text: str | None = None,
        title: str | None = None,
        minutes_before: int | None = None,
        deliver: str | None = None,
        days_ahead: int | None = None,
    ) -> dict[str, Any]:
        zone_name = self.service.reminder_timezone
        zone = _zone(zone_name)
        now_local = datetime.fromtimestamp(float(self.service._clock()), tz=zone)
        kind = str(kind or "").strip().lower()
        if kind == "fomc":
            plan = self._plan_fomc(
                date_text=date_text,
                time_text=time_text,
                minutes_before=minutes_before,
                zone_name=zone_name,
                zone=zone,
                now_local=now_local,
            )
        elif kind == "earnings":
            plan = self._plan_earnings(
                symbol=symbol,
                date_text=date_text,
                time_text=time_text,
                minutes_before=minutes_before,
                days_ahead=days_ahead,
                zone_name=zone_name,
                zone=zone,
                now_local=now_local,
            )
        elif kind == "custom":
            plan = self._plan_custom(
                date_text=date_text,
                time_text=time_text,
                title=title,
                minutes_before=minutes_before,
                zone_name=zone_name,
                zone=zone,
                now_local=now_local,
            )
        else:
            raise ValueError("kind must be one of: fomc, earnings, custom")

        schedule = f"{plan['event_date']}T{plan['event_time']}:00"
        cron = self._cron()
        try:
            preview = cron.preview_next_run(schedule, timezone=zone_name)
        except PermissionError as exc:
            raise CalendarError(
                "Eva's cron service refused the request (permission denied)",
                reason="cron_denied",
            ) from exc
        except Exception as exc:  # noqa: BLE001 - cron boundary
            raise CalendarError(
                f"Eva's cron service did not answer ({type(exc).__name__}); reminder not created.",
                reason="cron_unavailable",
            ) from exc
        if preview is None:
            raise CalendarError(
                f"The reminder time {plan['event_date']} {plan['event_time']} {zone_name} "
                "has already passed; reminder not created.",
                reason="time_in_past",
            )

        name = _job_name(plan["title"])
        deliver_value = (str(deliver or "").strip() or self.service.reminder_deliver or None)
        try:
            job = cron.create(
                schedule,
                plan["prompt"],
                name=name,
                deliver=deliver_value,
                repeat=1,
                timezone=zone_name,
            )
        except PermissionError as exc:
            raise CalendarError(
                "Eva's cron service refused job creation: this is a scheduled run and "
                "cron.allow_agent_scheduling is off.",
                reason="cron_denied",
            ) from exc
        except ValueError as exc:
            raise CalendarError(
                f"Eva's cron service refused the reminder: {exc}", reason="invalid_arguments"
            ) from exc
        except Exception as exc:  # noqa: BLE001 - cron boundary
            raise CalendarError(
                f"Eva's cron service did not confirm the reminder "
                f"({type(exc).__name__}: {exc}).",
                reason="cron_failed",
            ) from exc

        job_id = str(getattr(job, "id", "") or "")
        if not job_id:
            raise CalendarError(
                "Eva's cron service returned no job id; reminder not confirmed.",
                reason="cron_failed",
            )
        created_at = self.service._now_iso()
        if self.service.storage is not None:
            self.service.storage.add_reminder(
                job_id=job_id,
                kind=plan["kind"],
                title=plan["title"],
                symbol=plan.get("symbol"),
                event_date=plan["event_date"],
                event_time=plan["event_time"],
                timezone_name=zone_name,
                prompt=plan["prompt"],
                deliver=deliver_value,
                created_at=created_at,
            )
        reminder = {
            "job_id": job_id,
            "name": str(getattr(job, "name", name) or name),
            "kind": plan["kind"],
            "title": plan["title"],
            "symbol": plan.get("symbol"),
            "event_date": plan["event_date"],
            "event_time": plan["event_time"],
            "timezone": str(getattr(job, "timezone", None) or zone_name),
            "schedule": str(getattr(job, "schedule", None) or schedule),
            "state": str(getattr(job, "state", None) or "scheduled"),
            "next_run_at": getattr(job, "next_run_at", None) or preview,
            "deliver": str(getattr(job, "deliver", None) or deliver_value or "local"),
            "created_at": created_at,
            "prompt": plan["prompt"],
            "detail": plan["detail"],
        }
        return {
            "status": "ok",
            "action": "create",
            "reminder": reminder,
            "now": self.service._now_iso(),
            "notes": [
                "One-shot Eva cron job created through services.cron; it fires once at "
                f"{plan['event_date']} {plan['event_time']} ({zone_name}) and delivers its "
                "prompt text as the reminder.",
            ],
        }

    def list(self) -> dict[str, Any]:
        jobs = self._cron_jobs()
        stored: dict[str, dict[str, Any]] = {}
        if self.service.storage is not None:
            for row in self.service.storage.list_reminders():
                stored[str(row.get("job_id"))] = row
        reminders: list[dict[str, Any]] = []
        for job in jobs:
            job_id = str(getattr(job, "id", "") or "")
            name = str(getattr(job, "name", "") or "")
            meta = stored.get(job_id)
            if meta is None and not name.startswith(REMINDER_PREFIX):
                continue
            record = {
                "job_id": job_id,
                "name": name,
                "kind": meta.get("kind") if meta else "unknown",
                "title": meta.get("title") if meta else name[len(REMINDER_PREFIX):].strip(),
                "symbol": meta.get("symbol") if meta else None,
                "event_date": meta.get("event_date") if meta else None,
                "event_time": meta.get("event_time") if meta else None,
                "timezone": str(getattr(job, "timezone", None) or (meta or {}).get("timezone") or ""),
                "state": str(getattr(job, "state", "") or ""),
                "schedule": str(getattr(job, "schedule", "") or ""),
                "next_run_at": getattr(job, "next_run_at", None),
                "last_run_at": getattr(job, "last_run_at", None),
                "last_status": getattr(job, "last_status", None),
                "deliver": str(getattr(job, "deliver", "") or ""),
                "created_at": meta.get("created_at") if meta else None,
                "prompt": str(getattr(job, "prompt", "") or (meta or {}).get("prompt") or ""),
                "managed": meta is not None,
            }
            reminders.append(record)
        reminders.sort(
            key=lambda item: (
                item.get("next_run_at") is None,
                str(item.get("next_run_at") or ""),
                item["job_id"],
            )
        )
        return {
            "status": "ok",
            "action": "list",
            "count": len(reminders),
            "reminders": reminders,
            "now": self.service._now_iso(),
            "timezone": self.service.reminder_timezone,
            "notes": [
                "Lists this plugin's Eva cron jobs that look like market-calendar reminders; "
                "`managed` is true when the plugin's SQLite metadata was found for the job."
            ],
        }

    def delete(self, reminder_id: str | None) -> dict[str, Any]:
        ident = str(reminder_id or "").strip()
        if not ident:
            raise ValueError("reminder_id is required for action=delete")
        jobs = self._cron_jobs()
        stored: dict[str, dict[str, Any]] = {}
        if self.service.storage is not None:
            for row in self.service.storage.list_reminders():
                stored[str(row.get("job_id"))] = row
        ours = [
            job
            for job in jobs
            if str(getattr(job, "name", "") or "").startswith(REMINDER_PREFIX)
            or str(getattr(job, "id", "")) in stored
        ]
        matches = [job for job in ours if str(getattr(job, "id", "")) == ident]
        if not matches:
            matches = [
                job
                for job in ours
                if str(getattr(job, "id", "")).startswith(ident)
            ]
        if not matches:
            raise CalendarError(
                f"No market-calendar reminder matches job id {ident!r}. Use action=list "
                "to see reminder ids.",
                reason="not_found",
            )
        if len(matches) > 1:
            raise CalendarError(
                f"Reminder id prefix {ident!r} is ambiguous ({len(matches)} jobs); pass "
                "the full job id.",
                reason="invalid_arguments",
            )
        job = matches[0]
        job_id = str(getattr(job, "id", ""))
        name = str(getattr(job, "name", "") or "")
        meta = stored.get(job_id)
        cron = self._cron()
        try:
            cron.remove(job_id)
        except LookupError as exc:
            raise CalendarError(
                f"Reminder job {job_id!r} is no longer in Eva's cron store.", reason="not_found"
            ) from exc
        except PermissionError as exc:
            raise CalendarError(
                "Eva's cron service refused to remove the reminder (permission denied).",
                reason="cron_denied",
            ) from exc
        except Exception as exc:  # noqa: BLE001 - cron boundary
            raise CalendarError(
                f"Eva's cron service did not confirm removing {job_id!r} ({type(exc).__name__}).",
                reason="cron_failed",
            ) from exc
        if self.service.storage is not None:
            self.service.storage.delete_reminder(job_id)
        return {
            "status": "ok",
            "action": "delete",
            "deleted": True,
            "reminder": {
                "job_id": job_id,
                "name": name,
                "kind": meta.get("kind") if meta else "unknown",
                "title": meta.get("title") if meta else name[len(REMINDER_PREFIX):].strip(),
                "event_date": meta.get("event_date") if meta else None,
                "event_time": meta.get("event_time") if meta else None,
            },
            "notes": [f"Removed Eva cron job {job_id}."],
        }


def _build_prompt(detail: str) -> str:
    return (
        "Calendar reminder from market-calendar (one-shot): "
        f"{detail} Reply to the user with this reminder in one or two short sentences. "
        "Do not call tools."
    )
