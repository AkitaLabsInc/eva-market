"""Agent-facing tools for the CalDAV plugin (called by the @plugin.tool wrappers)."""

from __future__ import annotations

from typing import Any

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .caldav_client import DavError
from .caldav_service import CalDav, CalDavError


class EventsParams(ToolParams, extra="ignore"):
    days: int | None = Field(default=None, description="Days ahead to look (defaults to the plugin's lookahead setting, normally 14)")
    start: str | None = Field(default=None, description="Range start as ISO date/time, e.g. \"2026-12-31 16:00\" (default: now)")
    end: str | None = Field(default=None, description="Range end as ISO date/time (default: start + days)")
    calendar: str | None = Field(default=None, description="Calendar name (substring match); omit for every calendar")
    limit: int = Field(default=30, description="Maximum number of events to return")


class AddEventParams(ToolParams, extra="ignore"):
    summary: str = Field(description="Event title")
    start: str = Field(description="Start date/time — ISO like \"2026-12-31 16:00\", or \"today\"/\"tomorrow\" with an optional time")
    end: str | None = Field(default=None, description="End date/time (default: start + 1 hour, or +1 day for all-day events)")
    calendar: str | None = Field(default=None, description="Calendar name (substring); omit for the default calendar")
    location: str | None = Field(default=None, description="Location")
    description: str | None = Field(default=None, description="Description / notes")
    all_day: bool = Field(default=False, description="Make this an all-day event (dates only)")


class TasksParams(ToolParams, extra="ignore"):
    include_completed: bool = Field(default=False, description="Also list completed tasks")
    calendar: str | None = Field(default=None, description="Calendar/list name (substring match)")
    limit: int = Field(default=50, description="Maximum number of tasks to return")


class AddTaskParams(ToolParams, extra="ignore"):
    summary: str = Field(description="Task title")
    due: str | None = Field(default=None, description="Due date/time (ISO, e.g. \"2027-01-05 17:00\")")
    calendar: str | None = Field(default=None, description="Calendar/list name (substring); omit for the default calendar")
    notes: str | None = Field(default=None, description="Notes / description")
    priority: int | None = Field(default=None, description="Priority 1 (highest) to 9 (lowest)")


class CompleteTaskParams(ToolParams, extra="ignore"):
    uid: str | None = Field(default=None, description="Task UID (from caldav_list_tasks)")
    match: str | None = Field(default=None, description="Substring of the task summary to complete")


class ContactsParams(ToolParams, extra="ignore"):
    query: str = Field(default="", description="Name, email, phone or organisation to search for (blank lists all)")


def _guard(fn) -> Any:
    try:
        return fn()
    except (CalDavError, DavError) as exc:
        return ToolError(str(exc))
    except Exception as exc:  # pragma: no cover - defensive
        return ToolError(f"caldav failed: {type(exc).__name__}: {exc}")


# ── handlers ────────────────────────────────────────────────────────────────


def status(services: Services) -> Any:
    return _guard(lambda: CalDav(services).status())


def list_events(services: Services, args: dict) -> Any:
    def run():
        svc = CalDav(services)
        rows = svc.events(
            days=args.get("days"),
            start=args.get("start"),
            end=args.get("end"),
            calendar=args.get("calendar"),
            limit=int(args.get("limit") or 30),
        )
        return {"count": len(rows), "events": rows}

    return _guard(run)


def add_event(services: Services, args: dict) -> Any:
    def run():
        svc = CalDav(services)
        return svc.add_event(
            args.get("summary") or "",
            args.get("start") or "",
            end=args.get("end"),
            calendar=args.get("calendar"),
            location=args.get("location") or "",
            description=args.get("description") or "",
            all_day=bool(args.get("all_day")),
        )

    return _guard(run)


def list_tasks(services: Services, args: dict) -> Any:
    def run():
        svc = CalDav(services)
        rows = svc.tasks(
            include_completed=bool(args.get("include_completed")),
            calendar=args.get("calendar"),
            limit=int(args.get("limit") or 50),
        )
        return {"count": len(rows), "tasks": rows}

    return _guard(run)


def add_task(services: Services, args: dict) -> Any:
    def run():
        svc = CalDav(services)
        return svc.add_task(
            args.get("summary") or "",
            due=args.get("due"),
            calendar=args.get("calendar"),
            notes=args.get("notes") or "",
            priority=args.get("priority"),
        )

    return _guard(run)


def complete_task(services: Services, args: dict) -> Any:
    def run():
        svc = CalDav(services)
        return svc.complete_task(uid=args.get("uid"), match=args.get("match"))

    return _guard(run)


def search_contacts(services: Services, args: dict) -> Any:
    def run():
        svc = CalDav(services)
        rows = svc.contacts(args.get("query") or "")
        return {"count": len(rows), "contacts": rows}

    return _guard(run)


def sync(services: Services) -> Any:
    return _guard(lambda: CalDav(services).sync())
