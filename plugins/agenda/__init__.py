"""Agenda for Eva — the agent's own running todo list, brought up when items are due.

Adapted from zzzubair/hermes-agenda (MIT) for the Eva Python plugin SDK.

Open items live in ``open.json`` under the profile's plugin data directory
(``services.data_dir``). Ticked or dropped items move to ``archive.jsonl``
(append-only, searchable). Settings (user_name, timezone, max_tokens, reminders,
cron_deliver) come from ``plugins.entries.agenda.settings`` through
``services.settings``.

A ``turn.before_start`` (pre_llm_call) hook adds open items due within 24h to the
turn as ``AddContext`` (at most 5, capped by ``max_tokens``). One ``agenda`` tool
lets the model add, tick, drop, snooze, edit, list and search items. Hard-deadline
reminders (``remind_at``) schedule one-shot jobs through Eva's cron service
(``services.cron.create``) — no subprocesses and no network.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from hermes_sdk import HookContext, Plugin, ToolCall, ToolParams, turn
from hermes_sdk.hooks import AddContext, TurnInput
from pydantic import Field

logger = logging.getLogger(__name__)
plugin = Plugin()

SOFT_CAP = 15
TEXT_MAX, CONTEXT_MAX = 120, 300  # chars per item; enforced on add/edit
DETAIL_HOURS = 48  # `agenda list`: items due this soon show their context line
INJECT_HOURS = 24  # per-turn injection: only items due within this window (or overdue)
INJECT_MAX = 5     # and at most this many; the rest are a count
FULL_EVERY = 3600  # re-show the full list at least hourly per chat, else only when it changes
DEFAULT_BUDGET = 300  # settings.max_tokens default
REMINDER_NAME = "agenda-reminder"


# ── settings ──────────────────────────────────────────────────────────────────


def _setting(services, key, default):
    try:
        value = services.settings.get(key, default)
    except Exception:
        value = None
    return default if value in (None, "") else value


def _user(services) -> str:
    return str(_setting(services, "user_name", "the user"))


def _tz_name(services) -> str:
    return str(_setting(services, "timezone", "") or "").strip()


def _tz(services):
    """The configured IANA zone (stdlib zoneinfo), else the machine's local zone."""
    name = _tz_name(services)
    if name:
        try:
            return ZoneInfo(name)
        except Exception:
            pass
    return datetime.now().astimezone().tzinfo


def _now(services) -> datetime:
    return datetime.now(_tz(services))


def _budget(services) -> int:
    try:
        return max(0, int(_setting(services, "max_tokens", DEFAULT_BUDGET)))
    except (TypeError, ValueError):
        return DEFAULT_BUDGET


def _parse_when(services, s):
    """'+30m' '+2h' '+3d', 'HH:MM' (next), 'YYYY-MM-DD', 'YYYY-MM-DD HH:MM' -> aware datetime."""
    s, now = (s or "").strip(), _now(services)
    low = s.lower()
    if low == "today":
        return now.replace(hour=23, minute=59, second=0, microsecond=0)
    if low == "tomorrow":
        return (now + timedelta(days=1)).replace(hour=10, minute=0, second=0, microsecond=0)
    if low == "this week":
        return (now + timedelta(days=6 - now.weekday())).replace(hour=18, minute=0, second=0, microsecond=0)
    if low == "next week":
        return (now + timedelta(days=7 - now.weekday())).replace(hour=10, minute=0, second=0, microsecond=0)
    m = re.fullmatch(r"\+(\d+)([mhd])", s)
    if m:
        unit = {"m": "minutes", "h": "hours", "d": "days"}[m[2]]
        return now + timedelta(**{unit: int(m[1])})
    if re.fullmatch(r"\d{1,2}:\d{2}", s):
        h, mi = map(int, s.split(":"))
        t = now.replace(hour=h, minute=mi, second=0, microsecond=0)
        return t if t > now else t + timedelta(days=1)
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            t = datetime.strptime(s, fmt).replace(tzinfo=_tz(services))
            return t.replace(hour=10) if fmt == "%Y-%m-%d" else t
        except ValueError:
            pass
    raise ValueError(f"can't read time {s!r}; use today, tomorrow, this week, next week, +2h, 14:30, 2026-11-20 or 2026-11-20 14:30")


def _rel(t: datetime, now: datetime) -> str:
    days = (t.date() - now.date()).days
    if t < now:
        return "OVERDUE"
    return {0: "today", 1: "tomorrow"}.get(days, f"in {days}d")


def _fmt(services, iso: str) -> str:
    t = datetime.fromisoformat(iso).astimezone(_tz(services))
    return t.strftime("%a %d %b %H:%M")


# ── storage under services.data_dir ──────────────────────────────────────────


def _dir(services) -> Path:
    return Path(services.data_dir)


def _open_f(services) -> Path:
    return _dir(services) / "open.json"


def _archive_f(services) -> Path:
    return _dir(services) / "archive.jsonl"


def _seen_f(services) -> Path:
    return _dir(services) / "seen.json"


def _load(services):
    try:
        return json.loads(_open_f(services).read_text(encoding="utf-8"))
    except Exception:
        return []


def _save(services, items) -> None:
    f = _open_f(services)
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(items, indent=1, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, f)


def _load_seen(services) -> dict:
    try:
        seen = json.loads(_seen_f(services).read_text(encoding="utf-8"))
        return seen if isinstance(seen, dict) else {}
    except Exception:
        return {}


def _save_seen(services, seen: dict) -> None:
    f = _seen_f(services)
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(seen), encoding="utf-8")
    os.replace(tmp, f)


# ── hard-deadline reminders through Eva's cron service ────────────────────────


def _backend(services) -> str:
    """'wake' (default: one-shot cron job delivered to the chat where the item was set),
    'cron' (one-shot cron job delivered to settings.cron_deliver), or 'off'."""
    value = str(_setting(services, "reminders", "wake")).strip().lower()
    return value if value in ("wake", "cron", "off") else "wake"


def _cancel_reminder(services, wake_id) -> None:
    """Remove a reminder job this plugin created. Old wake-plugin ids are ignored."""
    if not wake_id:
        return
    job_id = str(wake_id)
    if job_id.startswith("cron:"):
        job_id = job_id[5:]
    try:
        services.cron.remove(job_id)
    except Exception:
        pass


def _schedule_reminder(services, item, when: datetime, why: str) -> str:
    """Set the item's one-shot reminder; returns a note for the model when none was set."""
    if item.get("wake_id"):
        _cancel_reminder(services, item.pop("wake_id"))
    backend = _backend(services)
    if backend == "off":
        return ""
    deliver = None if backend == "wake" else str(_setting(services, "cron_deliver", "local"))
    prompt = (f"Agenda [{item['id']}] {why}: {item['text']}. Check it, then act or message "
              f"{_user(services)}; update the agenda.")
    try:
        job = services.cron.create(
            when.isoformat(timespec="seconds"),
            prompt,
            name=REMINDER_NAME,
            deliver=deliver,
            repeat=1,
            timezone=_tz_name(services) or None,
        )
    except PermissionError:
        return "reminder not set: this is a cron run and cron.allow_agent_scheduling is off"
    except ValueError as exc:
        return f"reminder not set: {exc}"
    except Exception:
        return "reminder not set: Eva's cron service did not confirm it"
    item["wake_id"] = f"cron:{job.id}"
    return ""


# ── rendering ─────────────────────────────────────────────────────────────────


def _render(services, items, now, budget=None):
    """Open items, soonest first. Context lines only for items due within DETAIL_HOURS.
    With a token budget (~4 chars/token), stop early and count what's left."""
    far = datetime.max.replace(tzinfo=_tz(services))
    key = lambda i: (datetime.fromisoformat(i["when"]) if i.get("when") else far, i["created"])
    live = [i for i in sorted(items, key=key)
            if not (i.get("snooze_until") and datetime.fromisoformat(i["snooze_until"]) > now)]
    hidden = len(items) - len(live)
    head = f"[agenda] {len(live)} open"
    head += f", {hidden} snoozed" if hidden else ""
    if len(live) > SOFT_CAP:
        head += f". Over {SOFT_CAP}: tick, drop or merge stale items"
    due = sum(1 for i in live if i.get("when") and datetime.fromisoformat(i["when"]) <= now)
    head += " (tool `agenda`: add/done/drop/snooze/edit/list/search; keep it true)"
    if due:
        head += (f". {due} due: raise ONE at a natural break (task just finished, or a casual message), never mid-task;"
                 " if they defer, snooze it: 'later' = +2h, 'tomorrow' = tomorrow, or the time they name")
    head += ":"
    lines, used, left = [head], len(head), 0
    limit = budget * 4 if budget else None
    for n, it in enumerate(live):
        tag = "you" if it["owner"] == "me" else _user(services)
        w = it.get("when")
        wt = datetime.fromisoformat(w) if w else None
        when = f"{_rel(wt, now)}, {_fmt(services, w)}" if w else "NO DATE: set one"
        line = f"- [{it['id']}] {when} | {tag}: {it['text']}"
        if not budget or (wt and (wt - now).total_seconds() < DETAIL_HOURS * 3600):
            ctx = it.get("context") or "no context: add why/source/next step"
            line += f"\n    {ctx} (added {_fmt(services, it['created'])})"
        if limit and used + len(line) > limit:
            left = len(live) - n
            break
        lines.append(line)
        used += len(line) + 1
    if left:
        lines.append(f"+{left} later item(s) not shown: `agenda list` for all")
    return "\n".join(lines)


def _render_due(services, items, now, budget):
    """Per-turn view: only what's due within INJECT_HOURS (max INJECT_MAX), one line each,
    context only for overdue/due-now items. Nothing due -> inject nothing."""
    live = [i for i in items if not (i.get("snooze_until") and datetime.fromisoformat(i["snooze_until"]) > now)]
    due = sorted((i for i in live if i.get("when") and
                  (datetime.fromisoformat(i["when"]) - now).total_seconds() < INJECT_HOURS * 3600),
                 key=lambda i: i["when"])
    if not due:
        return None
    head = (f"[agenda] {len(due)} due within {INJECT_HOURS}h of {len(live)} open "
            "(tool `agenda`; `list` for the rest). Raise ONE at a natural break, never mid-task; "
            "'later' = snooze +2h:")
    lines, limit = [head], budget * 4
    for n, it in enumerate(due[:INJECT_MAX]):
        wt = datetime.fromisoformat(it["when"])
        tag = "you" if it["owner"] == "me" else _user(services)
        line = f"- [{it['id']}] {_rel(wt, now)}, {_fmt(services, it['when'])} | {tag}: {it['text']}"
        if wt <= now:
            line += f"\n    {it.get('context', '')}"
        if sum(len(l) + 1 for l in lines) + len(line) > limit:
            break
        lines.append(line)
    more = len(due) - (len(lines) - 1)
    if more > 0:
        lines.append(f"+{more} more due: `agenda list`")
    return "\n".join(lines)


# ── hook: inject due items into each turn ─────────────────────────────────────


@plugin.on(turn.before_start)
def inject_due_items(ctx: HookContext, event: TurnInput) -> AddContext | None:
    """Add open items due within 24h (at most 5, capped by max_tokens) to the turn.

    Subagent turns (a parent_session_id is set) and sessions without an ID get nothing,
    and nothing is injected when nothing is due. The full list is re-shown on the first
    turn of a chat, when it changes, or at most hourly; between those it sends a short
    'unchanged since last shown' line instead of repeating everything.
    """
    try:
        sid = str(event.session_id or "")
        if not sid or event.parent_session_id:
            return None
        services = ctx.services
        items = _load(services)
        if not items:
            return None
        now = _now(services)
        body = _render_due(services, items, now, budget=_budget(services))
        if not body:
            return None
        h = hashlib.sha1(body.encode()).hexdigest()[:10]
        seen = _load_seen(services)
        prev = seen.get(sid, {})
        full = event.is_first_turn or prev.get("h") != h or time.time() - prev.get("t", 0) > FULL_EVERY
        if full:
            seen[sid] = {"h": h, "t": time.time()}
            seen = dict(sorted(seen.items(), key=lambda kv: kv[1]["t"])[-200:])
            _save_seen(services, seen)
            return AddContext(body)
        return AddContext(body.split(" (tool", 1)[0] + ", unchanged since last shown.")
    except Exception as exc:  # never break a turn for a missing/corrupt agenda file
        logger.debug("agenda turn.before_start hook failed: %s", exc)
        return None


# ── tool actions ──────────────────────────────────────────────────────────────


def _log(services, it, action, detail=""):
    it.setdefault("history", []).append([_now(services).isoformat(timespec="minutes"), action, detail])


def _archive(services, it, status, note):
    it.update(status=status, closed=_now(services).isoformat(timespec="minutes"), note=note or "")
    _log(services, it, status, note or "")
    if it.get("wake_id"):
        _cancel_reminder(services, it["wake_id"])
    _dir(services).mkdir(parents=True, exist_ok=True)
    with _archive_f(services).open("a", encoding="utf-8") as f:
        f.write(json.dumps(it, ensure_ascii=False) + "\n")


def _too_long(args):
    if len(args.get("text") or "") > TEXT_MAX:
        return f"error: text over {TEXT_MAX} chars; shorten it (detail goes in context)"
    if len(args.get("context") or "") > CONTEXT_MAX:
        return f"error: context over {CONTEXT_MAX} chars; keep why/source/next step only"


def _handle(services, args):
    a = args.get("action")
    items, now = _load(services), _now(services)
    find = lambda i: next((x for x in items if x["id"] == i), None)
    try:
        if a == "list":
            if not items:
                return "agenda empty"
            sn = [f"- [{i['id']}] snoozed until {_fmt(services, i['snooze_until'])} | {i['text']}"
                  for i in items if i.get("snooze_until") and datetime.fromisoformat(i["snooze_until"]) > now]
            return _render(services, items, now) + ("\nSnoozed:\n" + "\n".join(sn) if sn else "")
        if a in ("add", "edit") and _too_long(args):
            return _too_long(args)
        if a == "add":
            if not (args.get("text") and args.get("when") and args.get("context")):
                return ("error: add needs `text` (one line: what, and the next step), `when` "
                        "(today/tomorrow/this week/date/time) and `context` (why it matters, "
                        "where it came from, next step)")
            when = _parse_when(services, args["when"])
            remind = _parse_when(services, args["remind_at"]) if args.get("remind_at") else None
            it = {"id": secrets.token_hex(2), "text": args["text"].strip(), "owner": args.get("owner", "me"),
                  "created": now.isoformat(timespec="minutes"),
                  "when": when.isoformat(timespec="minutes"),
                  "context": args["context"].strip()}
            _log(services, it, "added", f"when {_fmt(services, it['when'])}")
            note = _schedule_reminder(services, it, remind, "reminder") if remind else ""
            items.append(it)
            _save(services, items)
            return (f"added [{it['id']}]" + (f", reminder {it.get('wake_id')}" if it.get("wake_id") else "")
                    + (f"; {note}" if note else ""))
        if a in ("done", "drop"):
            it = find(args.get("id"))
            if not it:
                return f"no open item {args.get('id')!r}"
            items.remove(it)
            _archive(services, it, "done" if a == "done" else "dropped", args.get("note"))
            _save(services, items)
            return f"{a} [{it['id']}] archived"
        if a == "snooze":
            it = find(args.get("id"))
            if not it:
                return f"no open item {args.get('id')!r}"
            t = _parse_when(services, args.get("until") or "+2h")
            it["snooze_until"] = t.isoformat(timespec="minutes")
            _log(services, it, "snoozed", f"until {_fmt(services, it['snooze_until'])}")
            if it.get("wake_id"):
                _cancel_reminder(services, it.pop("wake_id"))
            _save(services, items)
            return f"snoozed [{it['id']}] until {_fmt(services, it['snooze_until'])}"
        if a == "edit":
            it = find(args.get("id"))
            if not it:
                return f"no open item {args.get('id')!r}"
            for k in ("text", "owner", "context"):
                if args.get(k):
                    it[k] = args[k]
            if args.get("when"):
                it["when"] = _parse_when(services, args["when"]).isoformat(timespec="minutes")
            remind = _parse_when(services, args["remind_at"]) if args.get("remind_at") else None
            note = _schedule_reminder(services, it, remind, "reminder") if remind else ""
            _log(services, it, "edited", ", ".join(k for k in ("text", "owner", "context", "when", "remind_at") if args.get(k)))
            _save(services, items)
            return f"edited [{it['id']}]" + (f"; {note}" if note else "")
        if a == "search":
            q, out = (args.get("query") or "").lower(), []
            if _archive_f(services).exists():
                for line in _archive_f(services).read_text(encoding="utf-8").splitlines():
                    if q in line.lower():
                        r = json.loads(line)
                        hist = "; ".join(f"{_fmt(services, t)} {act}{' ' + d if d else ''}"
                                         for t, act, d in r.get("history", []))
                        out.append(f"[{r['id']}] {r['status']}: {r['text']}\n    {hist or 'added ' + _fmt(services, r['created'])}"
                                   + (f"\n    outcome: {r['note']}" if r.get("note") else ""))
            return "\n".join(out[-20:]) or "no archived match"
        return "unknown action"
    except (KeyError, ValueError) as e:
        return f"error: {e}"


# ── model inputs (the original tool JSON schema as typed parameters) ──────────


class AgendaArgs(ToolParams, extra="ignore"):
    action: Literal["list", "add", "done", "drop", "snooze", "edit", "search"]
    id: str | None = Field(default=None, description="item id for done/drop/snooze/edit")
    text: str | None = Field(default=None, description="one line: what, and the next step")
    owner: Literal["me", "user"] | None = Field(default=None, description="who has the next move (default me)")
    when: str | None = Field(default=None, description="required on add: when it must happen or be looked at")
    context: str | None = Field(default=None, description="required on add: why it matters, source, next step (1-2 lines)")
    remind_at: str | None = Field(default=None, description="hard deadlines only: schedules a one-shot reminder that fires even if the user is silent")
    until: str | None = Field(default=None, description="snooze: hide until this time (default +2h); no alarm")
    note: str | None = Field(default=None, description="done/drop: outcome, kept in the archive")
    query: str | None = Field(default=None, description="search: text to find in the archive")


@plugin.tool(toolset="agenda", emoji="📋", summary="Your running todo list")
def agenda(ctx: ToolCall, args: AgendaArgs) -> str:
    """Your running todo list. Items due within 24h are shown to you each turn; `list` shows the rest. Add anything you owe the user or are waiting on them for. Every item needs `when` (today, tomorrow, this week, a date or a time: when it must happen or be looked at) and `context` (why it matters, where it came from, the next step). Items are raised in conversation when due, not by alarms. Security alerts (sign-ins, password or recovery changes) and money at risk are never agenda items: tell the user right away. Use remind_at ONLY for hard deadlines that must fire even if the user is silent (flight check-in, a renewal cutoff, a timed job of yours); it schedules a one-shot Eva cron job. Snooze hides an item until a time; it comes back into this list then, with no alarm. If the user defers: 'later' = +2h, 'tomorrow' only if they say it, else the time they name. Tick (done) or drop items the moment they resolve, with a short note; they move to a searchable archive. Keep it under 15 open: merge or drop stale items. Times: today, tomorrow, this week, next week, +2h, 14:30, 2026-11-20, 2026-11-20 14:30."""
    return _handle(ctx.services, args.model_dump(exclude_none=True))


__all__ = ["AgendaArgs", "plugin"]
