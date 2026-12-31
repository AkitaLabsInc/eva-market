"""CalDAV Connector for Eva — calendars, tasks and address books over CalDAV/CardDAV.

One connector for the three CalDAV-family services:

* **calendar** — VEVENT lists, creation and deletion (enabled by default)
* **tasks** — VTODO lists, creation and completion (enabled by default)
* **contacts** — CardDAV address-book search (off by default)

Turn any module on or off in the plugin settings (``plugins.entries.caldav.settings``);
only the enabled modules are queried, synced and offered to the model as tools.

``eva caldav status | calendars | events | add-event | tasks | add-task | complete-task |
contacts | sync | discover | delete`` is the terminal surface; the ``caldav`` toolset
(``caldav_status``, ``caldav_list_events``, ``caldav_add_event``, ``caldav_list_tasks``,
``caldav_add_task``, ``caldav_complete_task``, ``caldav_search_contacts``,
``caldav_sync``) is what Eva calls in chat.

The implementation is standard-library only (urllib + ElementTree + zoneinfo), so it
runs the same on NetBSD, Linux and FreeBSD.
"""

from __future__ import annotations

from hermes_sdk import Plugin, Services, ToolCall

from . import caldav_tools as _t
from .caldav_cli import register as _register_cli
from .caldav_service import read_config

plugin = Plugin()
_register_cli(plugin)

TOOLSET = "caldav"


def _module_available(module: str):
    def check(services: Services) -> bool:
        try:
            cfg = read_config(services)
        except Exception:
            return False
        return bool(cfg.username and cfg.password and getattr(cfg, module, False))

    return check


def _configured(services: Services) -> bool:
    try:
        cfg = read_config(services)
    except Exception:
        return False
    return bool(cfg.username and cfg.password)


# ── tools ───────────────────────────────────────────────────────────────────


@plugin.tool(toolset=TOOLSET, available=_configured, emoji="📅", summary="CalDAV connector status")
def caldav_status(ctx: ToolCall) -> object:
    """Show the CalDAV connection status, discovered calendars, enabled modules and last sync."""
    return _t.status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    available=_module_available("calendar"),
    emoji="📅",
    summary="List upcoming calendar events",
)
def caldav_list_events(ctx: ToolCall, args: _t.EventsParams) -> object:
    """List upcoming events from the CalDAV calendars, soonest first.

    Look ahead with days (default: the plugin's lookahead setting), or give an explicit
    ISO start/end range. calendar limits the search to a calendar whose name contains that
    text (e.g. \"Main\"). Each event carries summary, start, end, calendar, location,
    description, uid, all_day and recurring; repeating events are expanded for the window.
    """
    return _t.list_events(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(
    toolset=TOOLSET,
    available=_module_available("calendar"),
    emoji="➕",
    summary="Add a calendar event",
)
def caldav_add_event(ctx: ToolCall, args: _t.AddEventParams) -> object:
    """Create an event in a CalDAV calendar and return its UID.

    start is required: an ISO date/time such as \"2026-12-31 16:00\" (interpreted in the
    plugin's timezone setting when it has no offset), or \"today\"/\"tomorrow\" with an
    optional time. end defaults to start + 1 hour; all_day makes a date-only event.
    calendar picks the target by name substring; otherwise the default_calendar setting
    or the first writable calendar is used.
    """
    return _t.add_event(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(
    toolset=TOOLSET,
    available=_module_available("tasks"),
    emoji="✅",
    summary="List CalDAV tasks",
)
def caldav_list_tasks(ctx: ToolCall, args: _t.TasksParams) -> object:
    """List VTODO tasks from the CalDAV calendars, soonest due first.

    Completed tasks are hidden unless include_completed is true. Each task carries summary,
    due, status, priority, uid and calendar; use the uid (or a distinctive substring of the
    summary) with caldav_complete_task.
    """
    return _t.list_tasks(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(
    toolset=TOOLSET,
    available=_module_available("tasks"),
    emoji="📝",
    summary="Add a CalDAV task",
)
def caldav_add_task(ctx: ToolCall, args: _t.AddTaskParams) -> object:
    """Create a VTODO task and return its UID. due takes an ISO date/time; priority is 1-9."""
    return _t.add_task(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(
    toolset=TOOLSET,
    available=_module_available("tasks"),
    emoji="☑️",
    summary="Complete a CalDAV task",
)
def caldav_complete_task(ctx: ToolCall, args: _t.CompleteTaskParams) -> object:
    """Mark a task completed by its uid or by a substring of its summary (match)."""
    return _t.complete_task(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(
    toolset=TOOLSET,
    available=_module_available("contacts"),
    emoji="👤",
    summary="Search CardDAV contacts",
)
def caldav_search_contacts(ctx: ToolCall, args: _t.ContactsParams) -> object:
    """Search the CardDAV address books by name, email, phone or organisation (blank lists all)."""
    return _t.search_contacts(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(
    toolset=TOOLSET,
    available=_configured,
    emoji="🔄",
    summary="Refresh the CalDAV snapshot",
)
def caldav_sync(ctx: ToolCall) -> object:
    """Pull the enabled modules (calendar/tasks/contacts) into the local snapshot cache."""
    return _t.sync(ctx.services)
