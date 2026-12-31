"""``eva caldav ...`` — command-line interface for the CalDAV plugin."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .caldav_client import DavError, discover as dav_discover
from .caldav_discover import discover_candidates
from .caldav_service import CalDav, CalDavError, read_config


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=1, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", status=1)


def _local_time(iso: str | None, tz) -> str:
    if not iso:
        return ""
    try:
        moment = datetime.fromisoformat(iso)
    except ValueError:
        return iso
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=tz)
    return moment.astimezone(tz).strftime("%a %b %d %H:%M")


def _event_line(row: Mapping[str, Any], tz) -> str:
    start = _local_time(row.get("start"), tz)
    end = _local_time(row.get("end"), tz)
    if row.get("all_day"):
        when = f"{start[:10]} (all day)"
    elif end and end.split(" ")[:3] == start.split(" ")[:3]:
        when = f"{start}–{end.split(' ')[-1]}"
    else:
        when = f"{start} → {end}"
    extras = [f"[{row.get('calendar', '?')}]"]
    if row.get("location"):
        extras.append(f"@ {row['location']}")
    if row.get("recurring"):
        extras.append("↻")
    if row.get("cached"):
        extras.append("(cached)")
    return f"  {when}  {row.get('summary', '(no title)')}  {' '.join(extras)}"


def _task_line(row: Mapping[str, Any], tz) -> str:
    due = _local_time(row.get("due"), tz) if row.get("due") else "no due date"
    bits = [f"  {due}  {row.get('summary', '(no title)')}"]
    if row.get("priority"):
        bits.append(f"priority {row['priority']}")
    if row.get("status"):
        bits.append(str(row["status"]))
    bits.append(f"[{row.get('calendar', '?')}]")
    if row.get("cached"):
        bits.append("(cached)")
    bits.append(f"— uid {row.get('uid', '')}")
    return "  ".join(bits)


def _contact_line(row: Mapping[str, Any]) -> str:
    bits = [row.get("name") or "(no name)"]
    if row.get("emails"):
        bits.append(", ".join(row["emails"]))
    if row.get("phones"):
        bits.append(", ".join(row["phones"]))
    if row.get("org"):
        bits.append(row["org"])
    return "  " + " — ".join(bits)


# ── commands ────────────────────────────────────────────────────────────────
def register(plugin) -> None:
    """Attach every CLI command to the plugin object."""

    @plugin.cli_command("caldav", "CalDAV connector — calendars, tasks and contacts")
    def caldav_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(
            "Use: eva caldav status | calendars | events | add-event | tasks | add-task | "
            "complete-task | contacts | sync | discover | delete"
        )

    @plugin.cli_command("caldav status", "Connection, calendars, modules and last sync", arguments=(CliArgument("--json", "Machine-readable output", flag=True),))
    def caldav_status(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            svc = CalDav(ctx.services)
            info = svc.status()
        except (CalDavError, DavError) as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(info))
        lines = ["CalDAV status"]
        lines.append(f"  Server:     {info.get('server') or info.get('url') or '(auto-discover)'}")
        lines.append(f"  Account:    {info.get('username') or '(not set)'}")
        if info.get("timezone"):
            lines.append(f"  Timezone:   {info['timezone']}")
        if info.get("reachable"):
            lines.append(f"  Reachable:  yes — principal {info.get('principal', '')}")
            cals = info.get("calendars") or []
            books = info.get("addressbooks") or []
            lines.append(f"  Calendars:  {', '.join(cals) if cals else 'none'}")
            lines.append(f"  Address books: {', '.join(books) if books else 'none'}")
        else:
            lines.append(f"  Reachable:  no — {info.get('error', 'not checked')}")
        mods = info.get("modules") or {}
        lines.append(
            "  Modules:    "
            + ", ".join(
                f"{name} {'on' if mods.get(name) else 'off'}" for name in ("calendar", "tasks", "contacts")
            )
        )
        sync = info.get("last_sync")
        if isinstance(sync, dict):
            counts = sync.get("counts") or {}
            summary = ", ".join(f"{k} {v}" for k, v in counts.items()) or "nothing"
            lines.append(f"  Last sync:  {sync.get('at', '')} — {summary}")
        else:
            lines.append("  Last sync:  never — run: eva caldav sync")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "caldav calendars",
        "List calendars (events) with per-calendar counts",
        arguments=(
            CliArgument("--counts", "Count resources in each calendar", flag=True),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def caldav_calendars(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            svc = CalDav(ctx.services)
            rows = svc.calendars(counts=bool(args.get("counts")))
        except (CalDavError, DavError) as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(rows))
        if not rows:
            return CliResult("No calendars found for this account.")
        lines: list[str] = []
        for row in rows:
            tags = []
            if row.get("shared"):
                tags.append("shared")
            if row.get("writable") is False:
                tags.append("read-only")
            if row.get("writable") is True:
                tags.append("writable")
            if "count" in row:
                tags.append(f"{row['count']} items")
            lines.append(f"{row['name']}" + (f"  [{', '.join(tags)}]" if tags else ""))
            lines.append(f"  {row['href']}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "caldav events",
        "List upcoming events from the enabled calendars",
        arguments=(
            CliArgument("--days", "Days ahead (default: lookahead_days setting)", kind=int),
            CliArgument("--start", "Range start (ISO date/time; default now)"),
            CliArgument("--end", "Range end (ISO date/time)"),
            CliArgument("--calendar", "Calendar name (substring match)"),
            CliArgument("--limit", "Maximum events to show", kind=int, default=50),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def caldav_events(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            svc = CalDav(ctx.services)
            rows = svc.events(
                days=args.get("days"),
                start=args.get("start"),
                end=args.get("end"),
                calendar=args.get("calendar"),
                limit=int(args.get("limit") or 50),
            )
        except (CalDavError, DavError) as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(rows))
        if not rows:
            return CliResult("No events in this range.")
        tz = svc.tz()
        lines = [f"Events ({len(rows)})"]
        lines.extend(_event_line(row, tz) for row in rows)
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "caldav add-event",
        "Add an event to a calendar",
        arguments=(
            CliArgument("summary", "Event title"),
            CliArgument("--start", "Start (ISO date/time, e.g. \"2026-12-31 16:00\")"),
            CliArgument("--end", "End (default: start + 1 hour, or +1 day for all-day)"),
            CliArgument("--calendar", "Calendar name (default: default_calendar setting or first writable)"),
            CliArgument("--location", "Location"),
            CliArgument("--description", "Description / notes"),
            CliArgument("--all-day", "All-day event", flag=True),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def caldav_add_event(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        if not args.get("start"):
            return CliResult("✗ --start is required, e.g. --start \"2026-12-31 16:00\"", status=1)
        try:
            svc = CalDav(ctx.services)
            row = svc.add_event(
                args.get("summary") or "",
                args.get("start"),
                end=args.get("end"),
                calendar=args.get("calendar"),
                location=args.get("location") or "",
                description=args.get("description") or "",
                all_day=bool(args.get("all_day")),
            )
        except (CalDavError, DavError) as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(row))
        return CliResult(
            f"✓ Added “{row['summary']}” — {row['start']} → {row['end']}  [{row['calendar']}]\n"
            f"  uid: {row['uid']}"
        )

    @plugin.cli_command(
        "caldav tasks",
        "List open tasks (VTODO)",
        arguments=(
            CliArgument("--all", "Include completed tasks", flag=True),
            CliArgument("--calendar", "Calendar/list name (substring match)"),
            CliArgument("--limit", "Maximum tasks to show", kind=int, default=100),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def caldav_tasks(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            svc = CalDav(ctx.services)
            rows = svc.tasks(
                include_completed=bool(args.get("all")),
                calendar=args.get("calendar"),
                limit=int(args.get("limit") or 100),
            )
        except (CalDavError, DavError) as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(rows))
        if not rows:
            return CliResult("No tasks found.")
        tz = svc.tz()
        lines = [f"Tasks ({len(rows)})"]
        lines.extend(_task_line(row, tz) for row in rows)
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "caldav add-task",
        "Add a task (VTODO)",
        arguments=(
            CliArgument("summary", "Task title"),
            CliArgument("--due", "Due date/time (ISO)"),
            CliArgument("--calendar", "Calendar/list name"),
            CliArgument("--notes", "Notes/description"),
            CliArgument("--priority", "Priority 1 (highest) to 9 (lowest)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def caldav_add_task(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            svc = CalDav(ctx.services)
            row = svc.add_task(
                args.get("summary") or "",
                due=args.get("due"),
                calendar=args.get("calendar"),
                notes=args.get("notes") or "",
                priority=args.get("priority"),
            )
        except (CalDavError, DavError) as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(row))
        due = f" — due {row['due']}" if row.get("due") else ""
        return CliResult(f"✓ Added task “{row['summary']}”{due}  [{row['calendar']}]\n  uid: {row['uid']}")

    @plugin.cli_command(
        "caldav complete-task",
        "Mark a task completed (by UID or --match text)",
        arguments=(
            CliArgument("uid", "Task UID", optional=True),
            CliArgument("--match", "Match the task summary (substring)"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def caldav_complete_task(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            svc = CalDav(ctx.services)
            row = svc.complete_task(uid=args.get("uid"), match=args.get("match"))
        except (CalDavError, DavError) as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(row))
        if row.get("already_completed"):
            return CliResult(f"Task “{row['summary']}” was already completed.")
        return CliResult(f"✓ Completed “{row['summary']}”  [{row['calendar']}]")

    @plugin.cli_command(
        "caldav contacts",
        "Search the address books (CardDAV)",
        arguments=(
            CliArgument("query", "Name, email, phone or organisation (optional)", optional=True),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def caldav_contacts(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            svc = CalDav(ctx.services)
            rows = svc.contacts(args.get("query") or "")
        except (CalDavError, DavError) as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(rows))
        if not rows:
            return CliResult("No contacts found.")
        lines = [f"Contacts ({len(rows)})"]
        lines.extend(_contact_line(row) for row in rows)
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "caldav sync",
        "Pull the enabled modules into the local snapshot cache",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def caldav_sync(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            svc = CalDav(ctx.services)
            row = svc.sync()
        except (CalDavError, DavError) as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(row))
        counts = row.get("counts") or {}
        summary = ", ".join(f"{k}: {v}" for k, v in counts.items()) or "nothing"
        return CliResult(f"✓ Synced at {row['at']} — {summary}\n  snapshot: {row['path']}")

    @plugin.cli_command(
        "caldav discover",
        "Show CalDAV server candidates (DNS SRV, well-known) and whether they answer",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def caldav_discover(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            cfg = read_config(ctx.services)
        except Exception as exc:
            return _fail(exc)
        if not cfg.username:
            return CliResult("✗ set the CalDAV username first: eva config set plugins.entries.caldav.settings.username you@example.com", status=1)
        urls = [cfg.url] if cfg.url else discover_candidates(cfg.username)
        rows = []
        for url in urls:
            entry: dict[str, Any] = {"url": url, "ok": False}
            if cfg.password:
                try:
                    conn = dav_discover(url, cfg.username, cfg.password, timeout=12)
                    entry.update(
                        ok=True,
                        principal=conn.principal,
                        calendars=[c.name for c in conn.calendars],
                        addressbooks=[a.name for a in conn.addressbooks],
                    )
                except DavError as exc:
                    entry["error"] = str(exc)
            else:
                entry["error"] = "CALDAV_PASSWORD is not set"
            rows.append(entry)
        if args.get("json"):
            return CliResult(_json(rows))
        lines = ["CalDAV discovery"]
        for row in rows:
            if row.get("ok"):
                lines.append(
                    f"  ✓ {row['url']} — {len(row.get('calendars', []))} calendar(s), "
                    f"{len(row.get('addressbooks', []))} address book(s)"
                )
            else:
                lines.append(f"  ✗ {row['url']} — {row.get('error', '')}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "caldav delete",
        "Delete an event or task by UID",
        arguments=(
            CliArgument("uid", "UID of the event or task"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def caldav_delete(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            svc = CalDav(ctx.services)
            row = svc.delete_uid(args.get("uid") or "")
        except (CalDavError, DavError) as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(row))
        return CliResult(f"✓ Deleted {row['kind'].lower()} “{row['summary']}”  [{row['calendar']}]")
