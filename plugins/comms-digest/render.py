"""Deterministic Markdown, print-ready HTML and plain-text renderers for a digest.

All three renderers take the digest document produced by ``digest.build_digest``
(``schema: eva.comms-digest/1``) and never touch files or services. The HTML
output is one self-contained page with inline CSS and print rules — no scripts,
fonts, images or network requests.
"""

from __future__ import annotations

import html
from typing import Any, Mapping


def _one_line(value: object, limit: int | None = None) -> str:
    text = " ".join(str(value if value is not None else "").split())
    if limit and len(text) > limit:
        return text[: max(1, limit - 1)].rstrip() + "…"
    return text


def _md_cell(value: object) -> str:
    text = _one_line(value)
    if not text:
        return "—"
    return text.replace("|", "\\|")


def _esc(value: object) -> str:
    return html.escape(str(value if value is not None else ""), quote=True)


def _html_text(value: object) -> str:
    return _esc(value).replace("\n", "<br>")


def _event_meta(event: Mapping[str, Any]) -> list[str]:
    parts: list[str] = []
    conversation = str(event.get("conversation") or "").strip()
    if conversation:
        parts.append(conversation)
    source = str(event.get("source") or "").strip()
    if source:
        parts.append(source)
    if event.get("system"):
        parts.append("system")
    if event.get("thread_reply"):
        parts.append("thread reply")
    return parts


def _meeting_ref(item: Mapping[str, Any]) -> str:
    meeting = str(item.get("meeting") or "").strip()
    when = str(item.get("meeting_date") or "").strip()
    if meeting and when:
        return f"{meeting} ({when})"
    return meeting or when or "—"


def _status_label(action: Mapping[str, Any]) -> str:
    status = _one_line(action.get("status") or "open")
    if action.get("overdue"):
        return f"{status} · overdue"
    return status


def _source_note(source: Mapping[str, Any]) -> str:
    bits: list[str] = []
    if source.get("error"):
        bits.append(f"error: {source['error']}")
    if source.get("truncated"):
        omitted = source.get("omitted")
        bits.append(f"truncated ({omitted} omitted)" if omitted else "truncated")
    if not source.get("detected") and not source.get("error"):
        bits.append("not recognized")
    if not bits:
        bits.append("ok")
    return "; ".join(bits)


def _window_sentence(window: Mapping[str, Any]) -> str:
    return str(window.get("label") or "—")


# ── Markdown ─────────────────────────────────────────────────────────────────


def render_markdown(doc: Mapping[str, Any]) -> str:
    """Render the digest document as Markdown."""
    title = str(doc.get("title") or "Comms digest")
    window = doc.get("window") or {}
    counts = doc.get("counts") or {}
    highlights = doc.get("highlights") or {}
    actions = doc.get("actions") or {}
    open_actions = actions.get("open") or []
    carry_over = actions.get("carry_over") or []
    decisions = actions.get("decisions") or []
    meetings = doc.get("meetings") or []
    timeline = doc.get("timeline") or []
    notes = doc.get("notes") or []
    sources = doc.get("sources") or []
    warnings = doc.get("warnings") or []

    lines: list[str] = [f"# {title}", ""]
    lines.append(f"**Window:** {_window_sentence(window)}  ")
    lines.append(
        f"**Timezone:** {doc.get('timezone') or 'UTC'} · **Generated:** {doc.get('generated_at') or '—'}  "
    )
    lines.append(
        f"**Sources:** {counts.get('parsed', 0)} of {counts.get('files', 0)} files · "
        f"**Events:** {counts.get('events', 0)} ({counts.get('messages', 0)} messages, "
        f"{counts.get('system_messages', 0)} system) · **Participants:** {counts.get('participants', 0)}  "
    )
    lines.append(
        f"**Open actions:** {counts.get('actions_open', 0)} · "
        f"**Carry-over:** {counts.get('actions_carry_over', 0)} · "
        f"**Decisions:** {counts.get('decisions', 0)}"
    )
    lines.append("")

    # Highlights
    lines += ["## Highlights", "", "### Top senders", ""]
    top_senders = highlights.get("top_senders") or []
    if top_senders:
        for index, sender in enumerate(top_senders, 1):
            lines.append(f"{index}. **{sender.get('name')}** — {sender.get('count', 0)} event(s)")
    else:
        lines.append("No non-system messages in this window.")
    lines += ["", "### Busiest hours (UTC)", ""]
    busiest_hours = highlights.get("busiest_hours") or []
    if busiest_hours:
        for hour in busiest_hours:
            lines.append(f"- **{hour.get('hour')}** — {hour.get('count', 0)} event(s)")
    else:
        lines.append("No timed messages in this window.")
    lines += ["", "### Recent messages", ""]
    recent = highlights.get("recent_messages") or []
    if recent:
        for message in recent:
            stamp = f"{message.get('date', '')} {message.get('time', '')}".strip()
            where = " · ".join(
                part for part in (message.get("conversation"), message.get("source")) if part
            )
            suffix = f" ({where})" if where else ""
            lines.append(
                f"- **{stamp}** **{message.get('author')}**{suffix}: {_one_line(message.get('text'), 240)}"
            )
    else:
        lines.append("No recent non-system messages in this window.")
    lines.append("")

    # Action items
    lines += ["## Action items", "", "### Open", ""]
    if open_actions:
        lines.append("| Action | Owner | Due | Status | Meeting |")
        lines.append("| --- | --- | --- | --- | --- |")
        for action in open_actions:
            lines.append(
                "| {action} | {owner} | {due} | {status} | {meeting} |".format(
                    action=_md_cell(action.get("action")),
                    owner=_md_cell(action.get("owner")),
                    due=_md_cell(action.get("due")),
                    status=_md_cell(_status_label(action)),
                    meeting=_md_cell(_meeting_ref(action)),
                )
            )
    else:
        lines.append("No open action items in this window.")
    lines += ["", "### Carry-over", ""]
    if carry_over:
        lines.append("| Action | Owner | Due | Status | Meeting |")
        lines.append("| --- | --- | --- | --- | --- |")
        for action in carry_over:
            meeting = _meeting_ref(action)
            age = action.get("age_days")
            if age:
                meeting += f" · {age}d old"
            lines.append(
                "| {action} | {owner} | {due} | {status} | {meeting} |".format(
                    action=_md_cell(action.get("action")),
                    owner=_md_cell(action.get("owner")),
                    due=_md_cell(action.get("due")),
                    status=_md_cell(_status_label(action)),
                    meeting=_md_cell(meeting),
                )
            )
    else:
        lines.append("No carry-over action items from earlier meetings.")
    if actions.get("closed_count"):
        lines.append("")
        lines.append(f"*{actions.get('closed_count')} closed action item(s) were left out.*")
    lines.append("")

    # Decisions
    lines += ["## Decisions", ""]
    if decisions:
        for decision in decisions:
            extras = []
            if decision.get("owner"):
                extras.append(f"Owner: {decision.get('owner')}")
            extras.append(f"Meeting: {_meeting_ref(decision)}")
            suffix = f" — {' · '.join(extras)}" if extras else ""
            lines.append(f"- **{_one_line(decision.get('decision'))}**{suffix}")
    else:
        lines.append("No decisions recorded in the minutes files.")
    lines.append("")

    # Meetings
    lines += ["## Meetings", ""]
    if meetings:
        for meeting in meetings:
            when = " ".join(part for part in (str(meeting.get("date") or ""), str(meeting.get("time") or "")) if part)
            actions_total = int(meeting.get("actions") or 0)
            open_count = meeting.get("open_actions")
            action_detail = (
                f"{open_count} open of {actions_total} action(s)"
                if isinstance(open_count, int) and open_count != actions_total
                else f"{actions_total} action(s)"
            )
            details = [
                f"{len(meeting.get('attendees') or [])} attendee(s)",
                f"{meeting.get('decisions', 0)} decision(s)",
                action_detail,
            ]
            head = f"- **{meeting.get('title')}**"
            if when:
                head += f" — {when}"
            head += f" · {', '.join(details)}"
            if meeting.get("source"):
                head += f" · {meeting.get('source')}"
            lines.append(head)
            attendees = meeting.get("attendees") or []
            if attendees:
                lines.append(f"  - Attendees: {', '.join(str(name) for name in attendees)}")
            if meeting.get("summary"):
                lines.append(f"  - Summary: {_one_line(meeting.get('summary'), 300)}")
    else:
        lines.append("No minutes files in this window.")
    lines.append("")

    # Timeline
    lines += ["## Timeline", ""]
    if timeline:
        for day in timeline:
            lines.append(f"### {day.get('date')} ({day.get('weekday')}) — {day.get('count', 0)} event(s)")
            lines.append("")
            for event in day.get("events") or []:
                meta = _event_meta(event)
                head = f"- `{event.get('time') or '--:--'}` **{event.get('author') or 'unknown'}**"
                if meta:
                    head += f" ({' · '.join(meta)})"
                text = str(event.get("text") or "").replace("\n", "\n  ")
                lines.append(f"{head}: {text}".rstrip() if text else head)
            lines.append("")
    else:
        lines += ["No events in this window.", ""]

    # Notes
    lines += ["## Notes", ""]
    if notes:
        for note in notes:
            date_part = str(note.get("date") or "undated")
            origin = str(note.get("title") or note.get("source") or "notes")
            lines.append(f"- **{origin}** ({date_part}): {_one_line(note.get('text'))}")
    else:
        lines.append("No notes supplied.")
    lines.append("")

    # Sources
    lines += ["## Sources", ""]
    if sources:
        lines.append("| File | Source | Parser | Events | Status |")
        lines.append("| --- | --- | --- | --- | --- |")
        for source in sources:
            lines.append(
                "| {file} | {source} | {parser} | {events} | {note} |".format(
                    file=_md_cell(source.get("file")),
                    source=_md_cell(source.get("source")),
                    parser=_md_cell(source.get("parser")),
                    events=source.get("events", 0),
                    note=_md_cell(_source_note(source)),
                )
            )
    else:
        lines.append("No source files.")
    lines.append("")

    if warnings:
        lines += ["## Warnings", ""]
        for warning in warnings:
            lines.append(f"- {_one_line(warning)}")
        lines.append("")

    disclosure = doc.get("disclosure")
    if disclosure:
        lines += ["---", "", f"*{disclosure}*", ""]
    return "\n".join(lines).rstrip() + "\n"


# ── HTML (print-ready) ───────────────────────────────────────────────────────

_HTML_CSS = """
:root { --ink:#1a2233; --muted:#5c667c; --line:#d8dde7; --accent:#1d4ed8; --soft:#f4f6fb; --warn:#8a5a00; }
* { box-sizing: border-box; }
html { font-size: 15px; }
body { margin:0; padding: 40px 26px 56px; color: var(--ink); background:#fff;
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
  line-height: 1.55; }
main { max-width: 940px; margin: 0 auto; }
h1 { font-size: 2rem; line-height: 1.15; margin: 0 0 6px; letter-spacing: -0.02em; color: #0f172a; }
.sub { color: var(--muted); margin: 0 0 14px; font-size: 0.9rem; letter-spacing: 0.04em; text-transform: uppercase; }
h2 { font-size: 1.2rem; margin: 30px 0 10px; padding-bottom: 5px; border-bottom: 1px solid var(--line); color: #111827; }
h3 { font-size: 1rem; margin: 16px 0 6px; color: #1f2937; }
p { margin: 8px 0; }
ul, ol { margin: 6px 0; padding-left: 24px; }
li { margin: 3px 0; }
.meta { display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 8px 16px;
  margin: 0 0 6px; background: var(--soft); border: 1px solid var(--line); border-radius: 10px; padding: 12px 16px; }
.meta dt { color: var(--muted); font-size: 0.78rem; text-transform: uppercase; letter-spacing: 0.05em; }
.meta dd { margin: 2px 0 0; font-weight: 600; }
table { width: 100%; border-collapse: collapse; margin: 8px 0 14px; font-size: 0.93rem; }
th, td { text-align: left; border: 1px solid var(--line); padding: 7px 9px; vertical-align: top; }
th { background: var(--soft); font-weight: 650; }
.timeline { list-style: none; padding-left: 0; margin: 0 0 12px; }
.timeline > li { display: flex; gap: 12px; padding: 7px 0; border-bottom: 1px dashed var(--line); }
.timeline > li:last-child { border-bottom: 0; }
.timeline time { flex: 0 0 4.6em; color: var(--muted); font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 0.85rem; padding-top: 2px; }
.timeline .who { font-weight: 650; margin-right: 5px; }
.timeline .where { color: var(--muted); font-size: 0.84rem; }
.timeline .body { margin-top: 2px; overflow-wrap: anywhere; }
.timeline .system .who { font-weight: 500; color: var(--muted); }
.empty { color: var(--muted); font-style: italic; }
.notes li { margin: 4px 0; }
.badge { display: inline-block; padding: 1px 7px; border-radius: 999px; background: var(--soft);
  border: 1px solid var(--line); font-size: 0.78rem; color: var(--muted); }
.warn { color: var(--warn); }
.site { margin: 0 0 14px; padding-left: 20px; }
footer { margin-top: 36px; padding-top: 12px; border-top: 1px solid var(--line); color: var(--muted); font-size: 0.82rem; }
a { color: var(--accent); }
@page { size: A4; margin: 14mm; }
@media print {
  html { font-size: 10pt; }
  body { padding: 0; }
  main { max-width: none; }
  h2, h3 { break-after: avoid; page-break-after: avoid; }
  li, tr, .timeline > li { break-inside: avoid; page-break-inside: avoid; }
  .meta, th { background: #fff; }
  a { color: inherit; text-decoration: none; }
}
""".strip()


def _html_action_table(items: list[Mapping[str, Any]]) -> str:
    if not items:
        return '<p class="empty">None.</p>'
    out = ["<table>", "<thead><tr><th>Action</th><th>Owner</th><th>Due</th><th>Status</th><th>Meeting</th></tr></thead><tbody>"]
    for action in items:
        meeting = _esc(_meeting_ref(action))
        if action.get("age_days"):
            meeting += f" · {int(action['age_days'])}d old"
        status = _esc(_status_label(action))
        css = ' class="warn"' if action.get("overdue") else ""
        out.append(
            "<tr>"
            f"<td>{_html_text(action.get('action'))}</td>"
            f"<td>{_html_text(action.get('owner') or '—')}</td>"
            f"<td>{_html_text(action.get('due') or '—')}</td>"
            f"<td{css}>{status}</td>"
            f"<td>{meeting}</td>"
            "</tr>"
        )
    out.append("</tbody></table>")
    return "\n".join(out)


def render_html(doc: Mapping[str, Any]) -> str:
    """Render the digest document as one self-contained print-ready HTML page."""
    title = str(doc.get("title") or "Comms digest")
    window = doc.get("window") or {}
    counts = doc.get("counts") or {}
    highlights = doc.get("highlights") or {}
    actions = doc.get("actions") or {}
    open_actions = actions.get("open") or []
    carry_over = actions.get("carry_over") or []
    decisions = actions.get("decisions") or []
    meetings = doc.get("meetings") or []
    timeline = doc.get("timeline") or []
    notes = doc.get("notes") or []
    sources = doc.get("sources") or []
    warnings = doc.get("warnings") or []

    parts: list[str] = []
    parts.append(f"<h1>{_esc(title)}</h1>")
    parts.append('<p class="sub">Comms digest · UTC</p>')
    parts.append('<dl class="meta">')
    parts.append(f"<div><dt>Window</dt><dd>{_esc(_window_sentence(window))}</dd></div>")
    parts.append(f"<div><dt>Generated</dt><dd>{_esc(doc.get('generated_at') or '—')}</dd></div>")
    parts.append(
        f"<div><dt>Sources</dt><dd>{counts.get('parsed', 0)} of {counts.get('files', 0)} files</dd></div>"
    )
    parts.append(
        f"<div><dt>Events</dt><dd>{counts.get('events', 0)} "
        f"({counts.get('messages', 0)} messages, {counts.get('system_messages', 0)} system)</dd></div>"
    )
    parts.append(
        f"<div><dt>Participants</dt><dd>{counts.get('participants', 0)}</dd></div>"
    )
    parts.append(
        f"<div><dt>Actions</dt><dd>{counts.get('actions_open', 0)} open · "
        f"{counts.get('actions_carry_over', 0)} carry-over</dd></div>"
    )
    parts.append("</dl>")

    # Highlights
    parts.append('<section id="highlights"><h2>Highlights</h2><h3>Top senders</h3>')
    top_senders = highlights.get("top_senders") or []
    if top_senders:
        parts.append("<ol>")
        for sender in top_senders:
            parts.append(
                f"<li><strong>{_esc(sender.get('name'))}</strong> — {sender.get('count', 0)} event(s)</li>"
            )
        parts.append("</ol>")
    else:
        parts.append('<p class="empty">No non-system messages in this window.</p>')
    parts.append("<h3>Busiest hours (UTC)</h3>")
    busiest_hours = highlights.get("busiest_hours") or []
    if busiest_hours:
        parts.append("<ul>")
        for hour in busiest_hours:
            parts.append(f"<li><strong>{_esc(hour.get('hour'))}</strong> — {hour.get('count', 0)} event(s)</li>")
        parts.append("</ul>")
    else:
        parts.append('<p class="empty">No timed messages in this window.</p>')
    parts.append("<h3>Recent messages</h3>")
    recent = highlights.get("recent_messages") or []
    if recent:
        parts.append('<ul class="recent">')
        for message in recent:
            stamp = f"{message.get('date', '')} {message.get('time', '')}".strip()
            where = " · ".join(part for part in (message.get("conversation"), message.get("source")) if part)
            parts.append(
                f"<li><span class=\"badge\">{_esc(stamp)}</span> "
                f"<strong>{_esc(message.get('author'))}</strong>"
                + (f" <span class=\"where\">{_esc(where)}</span>" if where else "")
                + f": {_esc(_one_line(message.get('text'), 240))}</li>"
            )
        parts.append("</ul>")
    else:
        parts.append('<p class="empty">No recent non-system messages in this window.</p>')
    parts.append("</section>")

    # Action items
    parts.append('<section id="actions"><h2>Action items</h2><h3>Open</h3>')
    parts.append(_html_action_table(open_actions))
    parts.append("<h3>Carry-over</h3>")
    parts.append(_html_action_table(carry_over))
    if actions.get("closed_count"):
        parts.append(f'<p class="empty">{int(actions["closed_count"])} closed action item(s) were left out.</p>')
    parts.append("</section>")

    # Decisions
    parts.append('<section id="decisions"><h2>Decisions</h2>')
    if decisions:
        parts.append("<ul>")
        for decision in decisions:
            extras = []
            if decision.get("owner"):
                extras.append(f"Owner: {decision.get('owner')}")
            extras.append(f"Meeting: {_meeting_ref(decision)}")
            parts.append(
                f"<li><strong>{_esc(_one_line(decision.get('decision')))}</strong> — "
                f"{_esc(' · '.join(extras))}</li>"
            )
        parts.append("</ul>")
    else:
        parts.append('<p class="empty">No decisions recorded in the minutes files.</p>')
    parts.append("</section>")

    # Meetings
    parts.append('<section id="meetings"><h2>Meetings</h2>')
    if meetings:
        parts.append("<ul>")
        for meeting in meetings:
            when = " ".join(
                part for part in (str(meeting.get("date") or ""), str(meeting.get("time") or "")) if part
            )
            head = f"<strong>{_esc(meeting.get('title'))}</strong>"
            if when:
                head += f" — {_esc(when)}"
            actions_total = int(meeting.get("actions") or 0)
            open_count = meeting.get("open_actions")
            action_detail = (
                f"{open_count} open of {actions_total} action(s)"
                if isinstance(open_count, int) and open_count != actions_total
                else f"{actions_total} action(s)"
            )
            head += (
                f" · {len(meeting.get('attendees') or [])} attendee(s) · "
                f"{meeting.get('decisions', 0)} decision(s) · {action_detail}"
            )
            if meeting.get("source"):
                head += f" · {_esc(meeting.get('source'))}"
            parts.append(f"<li>{head}")
            attendees = meeting.get("attendees") or []
            if attendees:
                parts.append(
                    f'<div class="where">Attendees: {_esc(", ".join(str(name) for name in attendees))}</div>'
                )
            if meeting.get("summary"):
                parts.append(f'<div class="where">Summary: {_esc(_one_line(meeting.get("summary"), 300))}</div>')
            parts.append("</li>")
        parts.append("</ul>")
    else:
        parts.append('<p class="empty">No minutes files in this window.</p>')
    parts.append("</section>")

    # Timeline
    parts.append('<section id="timeline"><h2>Timeline</h2>')
    if timeline:
        for day in timeline:
            parts.append(
                f"<h3>{_esc(day.get('date'))} ({_esc(day.get('weekday'))}) — "
                f"{day.get('count', 0)} event(s)</h3>"
            )
            parts.append('<ol class="timeline">')
            for event in day.get("events") or []:
                meta = _event_meta(event)
                where = " · ".join(meta)
                css = ' class="system"' if event.get("system") else ""
                parts.append(
                    f"<li{css}><time>{_esc(event.get('time') or '--:--')}</time><div>"
                    f"<span class=\"who\">{_esc(event.get('author') or 'unknown')}</span>"
                    + (f"<span class=\"where\">{_esc(where)}</span>" if where else "")
                    + f"<div class=\"body\">{_html_text(event.get('text'))}</div></div></li>"
                )
            parts.append("</ol>")
    else:
        parts.append('<p class="empty">No events in this window.</p>')
    parts.append("</section>")

    # Notes
    parts.append('<section id="notes"><h2>Notes</h2>')
    if notes:
        parts.append('<ul class="notes">')
        for note in notes:
            date_part = str(note.get("date") or "undated")
            origin = str(note.get("title") or note.get("source") or "notes")
            parts.append(
                f"<li><strong>{_esc(origin)}</strong> <span class=\"badge\">{_esc(date_part)}</span> "
                f"{_esc(_one_line(note.get('text')))}</li>"
            )
        parts.append("</ul>")
    else:
        parts.append('<p class="empty">No notes supplied.</p>')
    parts.append("</section>")

    # Sources
    parts.append('<section id="sources"><h2>Sources</h2>')
    if sources:
        parts.append(
            "<table><thead><tr><th>File</th><th>Source</th><th>Parser</th>"
            "<th>Events</th><th>Status</th></tr></thead><tbody>"
        )
        for source in sources:
            parts.append(
                "<tr>"
                f"<td>{_esc(source.get('file'))}</td>"
                f"<td>{_esc(source.get('source') or '—')}</td>"
                f"<td>{_esc(source.get('parser') or '—')}</td>"
                f"<td>{int(source.get('events', 0))}</td>"
                f"<td>{_esc(_source_note(source))}</td>"
                "</tr>"
            )
        parts.append("</tbody></table>")
    else:
        parts.append('<p class="empty">No source files.</p>')
    parts.append("</section>")

    if warnings:
        parts.append('<section id="warnings"><h2>Warnings</h2><ul class="warn">')
        for warning in warnings:
            parts.append(f"<li>{_esc(_one_line(warning))}</li>")
        parts.append("</ul></section>")

    disclosure = str(doc.get("disclosure") or "Built from the supplied export files only; nothing was fetched.")
    parts.append(f"<footer>{_esc(disclosure)}</footer>")

    body = "\n".join(parts)
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{_esc(title)} — Comms Digest</title>\n"
        f"<style>\n{_HTML_CSS}\n</style>\n</head>\n<body>\n<main>\n{body}\n</main>\n</body>\n</html>\n"
    )


# ── Plain text ───────────────────────────────────────────────────────────────


def render_text(doc: Mapping[str, Any]) -> str:
    """Render the digest document as plain text (no Markdown syntax)."""
    title = str(doc.get("title") or "Comms digest")
    window = doc.get("window") or {}
    counts = doc.get("counts") or {}
    highlights = doc.get("highlights") or {}
    actions = doc.get("actions") or {}
    open_actions = actions.get("open") or []
    carry_over = actions.get("carry_over") or []
    decisions = actions.get("decisions") or []
    meetings = doc.get("meetings") or []
    timeline = doc.get("timeline") or []
    notes = doc.get("notes") or []
    sources = doc.get("sources") or []
    warnings = doc.get("warnings") or []

    lines: list[str] = [title.upper(), "=" * max(8, len(title)), ""]
    lines.append(f"Window:     {_window_sentence(window)}")
    lines.append(f"Timezone:   {doc.get('timezone') or 'UTC'}")
    lines.append(f"Generated:  {doc.get('generated_at') or '-'}")
    lines.append(
        f"Sources:    {counts.get('parsed', 0)} of {counts.get('files', 0)} files; "
        f"events: {counts.get('events', 0)} ({counts.get('messages', 0)} messages, "
        f"{counts.get('system_messages', 0)} system); participants: {counts.get('participants', 0)}"
    )
    lines.append(
        f"Actions:    {counts.get('actions_open', 0)} open, {counts.get('actions_carry_over', 0)} carry-over; "
        f"decisions: {counts.get('decisions', 0)}"
    )
    lines.append("")

    lines += ["HIGHLIGHTS", "----------", "Top senders:"]
    top_senders = highlights.get("top_senders") or []
    if top_senders:
        for index, sender in enumerate(top_senders, 1):
            lines.append(f"  {index}. {sender.get('name')}: {sender.get('count', 0)} event(s)")
    else:
        lines.append("  No non-system messages in this window.")
    lines.append("Busiest hours (UTC):")
    busiest_hours = highlights.get("busiest_hours") or []
    if busiest_hours:
        for hour in busiest_hours:
            lines.append(f"  - {hour.get('hour')}: {hour.get('count', 0)} event(s)")
    else:
        lines.append("  No timed messages in this window.")
    lines.append("Recent messages:")
    recent = highlights.get("recent_messages") or []
    if recent:
        for message in recent:
            stamp = f"{message.get('date', '')} {message.get('time', '')}".strip()
            where = " / ".join(part for part in (message.get("conversation"), message.get("source")) if part)
            lines.append(
                f"  - [{stamp}] {message.get('author')}"
                + (f" ({where})" if where else "")
                + f": {_one_line(message.get('text'), 240)}"
            )
    else:
        lines.append("  No recent non-system messages in this window.")
    lines.append("")

    def action_lines(items: list[Mapping[str, Any]]) -> None:
        for action in items:
            bits = [f"owner: {action.get('owner') or 'unassigned'}", f"due: {action.get('due') or 'none'}"]
            bits.append(f"status: {_status_label(action)}")
            bits.append(f"meeting: {_meeting_ref(action)}")
            lines.append(
                f"  - {_one_line(action.get('action'))} ({'; '.join(bits)}) [{action.get('source') or 'minutes'}]"
            )

    lines += ["ACTION ITEMS", "------------", "Open:"]
    if open_actions:
        action_lines(open_actions)
    else:
        lines.append("  No open action items in this window.")
    lines.append("Carry-over:")
    if carry_over:
        action_lines(carry_over)
    else:
        lines.append("  No carry-over action items from earlier meetings.")
    if actions.get("closed_count"):
        lines.append(f"  ({actions.get('closed_count')} closed action item(s) left out.)")
    lines.append("")

    lines += ["DECISIONS", "---------"]
    if decisions:
        for decision in decisions:
            extras = []
            if decision.get("owner"):
                extras.append(f"owner: {decision.get('owner')}")
            extras.append(f"meeting: {_meeting_ref(decision)}")
            lines.append(f"  - {_one_line(decision.get('decision'))} ({'; '.join(extras)})")
    else:
        lines.append("  No decisions recorded in the minutes files.")
    lines.append("")

    lines += ["MEETINGS", "--------"]
    if meetings:
        for meeting in meetings:
            when = " ".join(
                part for part in (str(meeting.get("date") or ""), str(meeting.get("time") or "")) if part
            )
            actions_total = int(meeting.get("actions") or 0)
            open_count = meeting.get("open_actions")
            action_detail = (
                f"{open_count} open of {actions_total} action(s)"
                if isinstance(open_count, int) and open_count != actions_total
                else f"{actions_total} action(s)"
            )
            lines.append(
                f"  - {meeting.get('title')}{' — ' + when if when else ''} "
                f"({len(meeting.get('attendees') or [])} attendee(s), "
                f"{meeting.get('decisions', 0)} decision(s), {action_detail})"
            )
            if meeting.get("attendees"):
                lines.append(f"      Attendees: {', '.join(str(name) for name in meeting['attendees'])}")
            if meeting.get("summary"):
                lines.append(f"      Summary: {_one_line(meeting.get('summary'), 300)}")
    else:
        lines.append("  No minutes files in this window.")
    lines.append("")

    lines += ["TIMELINE", "--------"]
    if timeline:
        for day in timeline:
            lines.append(f"{day.get('date')} ({day.get('weekday')}) — {day.get('count', 0)} event(s)")
            for event in day.get("events") or []:
                meta = _event_meta(event)
                where = f" ({' / '.join(meta)})" if meta else ""
                text = str(event.get("text") or "").replace("\n", " ")
                lines.append(f"  {event.get('time') or '--:--'}  {event.get('author') or 'unknown'}{where}: {text}")
            lines.append("")
    else:
        lines += ["  No events in this window.", ""]

    lines += ["NOTES", "-----"]
    if notes:
        for note in notes:
            lines.append(
                f"  - [{note.get('date') or 'undated'}] {note.get('title') or note.get('source') or 'notes'}: "
                f"{_one_line(note.get('text'))}"
            )
    else:
        lines.append("  No notes supplied.")
    lines.append("")

    lines += ["SOURCES", "-------"]
    if sources:
        for source in sources:
            lines.append(
                f"  - {source.get('file')}: {source.get('source') or 'unknown'} / "
                f"{source.get('parser') or 'unrecognized'} — {source.get('events', 0)} event(s); "
                f"{_source_note(source)}"
            )
    else:
        lines.append("  No source files.")
    lines.append("")

    if warnings:
        lines += ["WARNINGS", "--------"]
        for warning in warnings:
            lines.append(f"  - {_one_line(warning)}")
        lines.append("")

    disclosure = doc.get("disclosure")
    if disclosure:
        lines += ["", str(disclosure)]
    return "\n".join(lines).rstrip() + "\n"


__all__ = ["render_html", "render_markdown", "render_text"]