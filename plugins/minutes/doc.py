"""Markdown, HTML and PDF-block rendering of canonical Minutes documents.

Markdown and HTML are generated from the canonical structure; a small markdown
reader covers the ``markdown`` input accepted by ``minutes_export`` and the PDF
renderer's block list.
"""

from __future__ import annotations

import html
import re
from collections.abc import Mapping
from typing import Any

from .model import DISCLOSURE, GENERATOR

__all__ = [
    "PRINT_CSS",
    "minutes_to_blocks",
    "markdown_to_blocks",
    "markdown_to_html",
    "render_html",
    "render_markdown",
]

_DASH = "—"
_DOT = "·"


def _one_line(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _md_cell(value: Any) -> str:
    return _one_line(value).replace("|", "\\|") or _DASH


def _md_bullet(prefix: str, text: str) -> list[str]:
    """A markdown list item that keeps embedded newlines inside the item."""
    lines = str(text).splitlines() or [""]
    out = [f"- {prefix}{lines[0]}".rstrip()]
    out.extend(f"  {line}".rstrip() for line in lines[1:])
    return out


def _meta_lines(minutes: Mapping[str, Any]) -> list[tuple[str, str]]:
    event = minutes.get("event") or {}
    rows: list[tuple[str, str]] = []
    if event.get("date"):
        rows.append(("Date", str(event["date"])))
    if event.get("time"):
        time_text = str(event["time"])
        if event.get("end_time"):
            time_text += f"–{event['end_time']}"
        if event.get("timezone"):
            time_text += f" ({event['timezone']})"
        rows.append(("Time", time_text))
    elif event.get("timezone"):
        rows.append(("Timezone", str(event["timezone"])))
    if event.get("location"):
        rows.append(("Location", str(event["location"])))
    if event.get("service"):
        rows.append(("Service", str(event["service"])))
    if event.get("organizer"):
        rows.append(("Organizer", str(event["organizer"])))
    return rows


def _attendee_line(attendee: Mapping[str, Any]) -> str:
    name = str(attendee.get("name") or "").strip()
    extra = [str(part) for part in (attendee.get("email"), attendee.get("role")) if part]
    if extra:
        return f"**{name}** {_DASH} {' · '.join(extra)}"
    return f"**{name}**"


def _detail(parts: list[tuple[str, Any]]) -> str:
    return " · ".join(f"{label}: {value}" for label, value in parts if value)


def render_markdown(minutes: Mapping[str, Any]) -> str:
    """Render canonical minutes as Markdown with every standard section."""
    title = _one_line(minutes.get("title")) or "Untitled minutes"
    lines: list[str] = [f"# {title}", ""]
    meta = _meta_lines(minutes)
    if meta:
        for label, value in meta:
            lines.append(f"**{label}:** {value}  ")
        lines.append("")

    lines += ["## Attendees", ""]
    attendees = minutes.get("attendees") or []
    if attendees:
        for attendee in attendees:
            lines.append(f"- {_attendee_line(attendee)}")
    else:
        lines.append("No attendees recorded.")
    lines.append("")

    lines += ["## Summary", ""]
    summary = str(minutes.get("summary") or "").strip()
    lines += [summary or "No summary recorded.", ""]

    lines += ["## Agenda", ""]
    agenda = minutes.get("agenda") or []
    if agenda:
        for number, item in enumerate(agenda, 1):
            text = str(item.get("item") or "")
            extra = []
            if item.get("presenter"):
                extra.append(str(item["presenter"]))
            if item.get("duration_minutes") is not None:
                extra.append(f"{item['duration_minutes']} min")
            suffix = f" {_DASH} {', '.join(extra)}" if extra else ""
            lines.append(f"{number}. {text}{suffix}")
    else:
        lines.append("No agenda recorded.")
    lines.append("")

    lines += ["## Decisions", ""]
    decisions = minutes.get("decisions") or []
    if decisions:
        for item in decisions:
            lines.append(f"- **{item.get('id')} {_DASH} {_one_line(item.get('decision'))}**")
            detail = _detail(
                [("Rationale", _one_line(item.get("rationale"))), ("Owner", _one_line(item.get("owner")))]
            )
            if detail:
                lines.append(f"  - {detail}")
    else:
        lines.append("No decisions recorded.")
    lines.append("")

    lines += ["## Action items", ""]
    actions = minutes.get("actions") or []
    if actions:
        lines.append("| ID | Action | Owner | Due | Status |")
        lines.append("| --- | --- | --- | --- | --- |")
        for item in actions:
            lines.append(
                "| {id} | {action} | {owner} | {due} | {status} |".format(
                    id=_md_cell(item.get("id")),
                    action=_md_cell(item.get("action")),
                    owner=_md_cell(item.get("owner")),
                    due=_md_cell(item.get("due")),
                    status=_md_cell(item.get("status")),
                )
            )
    else:
        lines.append("No action items recorded.")
    lines.append("")

    lines += ["## Risks", ""]
    risks = minutes.get("risks") or []
    if risks:
        for item in risks:
            lines.append(f"- **{item.get('id')} {_DASH} {_one_line(item.get('risk'))}**")
            detail = _detail(
                [
                    ("Impact", _one_line(item.get("impact"))),
                    ("Likelihood", _one_line(item.get("likelihood"))),
                    ("Mitigation", _one_line(item.get("mitigation"))),
                    ("Owner", _one_line(item.get("owner"))),
                ]
            )
            if detail:
                lines.append(f"  - {detail}")
    else:
        lines.append("No risks recorded.")
    lines.append("")

    lines += ["## Open questions", ""]
    questions = minutes.get("questions") or []
    if questions:
        for item in questions:
            lines.append(f"- **{item.get('id')} {_DASH} {_one_line(item.get('question'))}**")
            detail = _detail(
                [
                    ("Status", _one_line(item.get("status"))),
                    ("Owner", _one_line(item.get("owner"))),
                    ("Answer", _one_line(item.get("answer"))),
                ]
            )
            if detail:
                lines.append(f"  - {detail}")
    else:
        lines.append("No open questions recorded.")
    lines.append("")

    lines += ["## Next steps", ""]
    next_steps = minutes.get("next_steps") or []
    if next_steps:
        for item in next_steps:
            text = _one_line(item.get("step"))
            extra = []
            if item.get("owner"):
                extra.append(f"**{_one_line(item['owner'])}**")
            if item.get("due"):
                extra.append(f"due {_one_line(item['due'])}")
            suffix = f" {_DASH} {', '.join(extra)}" if extra else ""
            lines.append(f"- {text}{suffix}")
    else:
        lines.append("No next steps recorded.")
    lines.append("")

    timeline = minutes.get("timeline") or []
    discussion = minutes.get("discussion") or {}
    has_timestamps = bool(discussion.get("has_timestamps")) and any(
        turn.get("timestamp") for turn in timeline
    )
    if timeline:
        lines += ["## Timeline" if has_timestamps else "## Discussion", ""]
        for turn in timeline:
            speaker = turn.get("speaker")
            prefix_parts = []
            if has_timestamps and turn.get("timestamp"):
                prefix_parts.append(f"`{turn['timestamp']}`")
            if speaker:
                prefix_parts.append(f"**{speaker}:**")
            prefix = (" ".join(prefix_parts) + " ") if prefix_parts else ""
            lines.extend(_md_bullet(prefix, str(turn.get("text") or "")))
        lines.append("")
    if discussion.get("notes"):
        lines += ["## Notes", "", str(discussion["notes"]).strip(), ""]

    lines += [
        "---",
        "",
        f"*Generated by {GENERATOR} on {minutes.get('generated_at') or 'unknown date'}. "
        f"{DISCLOSURE}*",
        "",
    ]
    return "\n".join(lines)


# ── HTML ─────────────────────────────────────────────────────────────────────

PRINT_CSS = """
:root { --ink:#182033; --muted:#5b6478; --line:#d7dce5; --accent:#1d4ed8; --soft:#f4f6fa; }
* { box-sizing: border-box; }
html { font-size: 15px; }
body { margin:0; padding: 42px 28px 56px; color:var(--ink); background:#fff;
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
  line-height:1.55; }
main { max-width: 860px; margin: 0 auto; }
h1 { font-size: 2rem; line-height:1.15; margin:0 0 18px; letter-spacing:-0.02em; color:#0f172a; }
h2 { font-size: 1.2rem; margin: 30px 0 10px; padding-bottom:5px; border-bottom:1px solid var(--line);
  color:#111827; letter-spacing:-0.01em; }
p { margin: 8px 0; }
a { color: var(--accent); }
.meta { display:grid; grid-template-columns: max-content 1fr; gap: 4px 14px; margin: 0 0 8px;
  background: var(--soft); border:1px solid var(--line); border-radius:10px; padding: 14px 18px; }
.meta dt { color: var(--muted); font-weight:600; }
.meta dd { margin:0; }
ul, ol { margin: 8px 0; padding-left: 26px; }
li { margin: 3px 0; }
li > ul { margin-top: 3px; }
table { width:100%; border-collapse: collapse; margin: 10px 0; font-size: 0.94rem; }
th, td { text-align:left; border:1px solid var(--line); padding: 7px 9px; vertical-align: top; }
th { background: var(--soft); font-weight:650; }
.entries { list-style:none; padding-left:0; }
.entries > li { padding: 8px 0; border-bottom:1px dashed var(--line); }
.entries > li:last-child { border-bottom:0; }
.badge { display:inline-block; min-width:2.2em; font-weight:700; color:var(--accent);
  font-variant-numeric: tabular-nums; }
.detail { color: var(--muted); font-size: 0.92rem; margin: 3px 0 0 2.7em; }
.timeline { list-style:none; padding-left:0; }
.timeline > li { display:flex; gap:12px; padding: 6px 0; border-bottom:1px dashed var(--line); }
.timeline time { flex: 0 0 5.4em; color:var(--muted); font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 0.85rem; padding-top:2px; }
.timeline .who { font-weight:650; margin-right:5px; }
.empty { color: var(--muted); font-style: italic; }
.muted { color: var(--muted); }
footer { margin-top: 38px; padding-top: 12px; border-top:1px solid var(--line); color:var(--muted);
  font-size: 0.82rem; }
@page { size: __PAGE_SIZE__; margin: 16mm; }
@media print {
  html { font-size: 10.5pt; }
  body { padding:0; }
  main { max-width:none; }
  h2 { break-after: avoid; page-break-after: avoid; }
  li, tr { break-inside: avoid; page-break-inside: avoid; }
  .meta, th { background: #fff; }
  a { color: inherit; text-decoration:none; }
}
""".strip()


def _esc(value: Any) -> str:
    return html.escape(str(value if value is not None else ""), quote=True)


def _html_text(value: Any) -> str:
    text = _esc(value)
    paragraphs = [p for p in text.split("\n\n")]
    return "</p><p>".join(p.replace("\n", "<br>") for p in paragraphs)


def _html_meta(minutes: Mapping[str, Any]) -> str:
    rows = _meta_lines(minutes)
    if not rows:
        return ""
    body = "".join(f"<div><dt>{_esc(label)}</dt><dd>{_esc(value)}</dd></div>" for label, value in rows)
    return f'<dl class="meta">{body}</dl>'


def _html_entry_list(items: list[dict[str, Any]], kind: str) -> str:
    out = ['<ul class="entries">']
    for item in items:
        identifier = item.get("id") or ""
        if kind == "decision":
            text = item.get("decision")
            detail = _detail(
                [("Rationale", item.get("rationale")), ("Owner", item.get("owner"))]
            )
        elif kind == "risk":
            text = item.get("risk")
            detail = _detail(
                [
                    ("Impact", item.get("impact")),
                    ("Likelihood", item.get("likelihood")),
                    ("Mitigation", item.get("mitigation")),
                    ("Owner", item.get("owner")),
                ]
            )
        else:
            text = item.get("question")
            detail = _detail(
                [
                    ("Status", item.get("status")),
                    ("Owner", item.get("owner")),
                    ("Answer", item.get("answer")),
                ]
            )
        detail_html = f'<p class="detail">{_esc(detail)}</p>' if detail else ""
        out.append(
            f'<li><span class="badge">{_esc(identifier)}</span><strong>{_esc(text)}</strong>{detail_html}</li>'
        )
    out.append("</ul>")
    return "".join(out)


def _html_timeline(timeline: list[dict[str, Any]], has_timestamps: bool) -> str:
    out = ['<ul class="timeline">']
    for turn in timeline:
        time_html = (
            f"<time>{_esc(turn['timestamp'])}</time>"
            if has_timestamps and turn.get("timestamp")
            else "<time></time>"
        )
        speaker = (
            f'<span class="who">{_esc(turn["speaker"])}:</span>' if turn.get("speaker") else ""
        )
        out.append(
            f"<li>{time_html}<div>{speaker}<span>{_html_text(turn.get('text') or '')}</span></div></li>"
        )
    out.append("</ul>")
    return "".join(out)


def render_html(minutes: Mapping[str, Any], page_size: str = "A4") -> str:
    """Render canonical minutes as a self-contained, print-ready HTML page."""
    title = _one_line(minutes.get("title")) or "Untitled minutes"
    css = PRINT_CSS.replace("__PAGE_SIZE__", _esc(page_size))
    parts: list[str] = [
        "<!doctype html>",
        '<html lang="en">',
        "<head>",
        '<meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        f"<title>{_esc(title)}</title>",
        f"<style>{css}</style>",
        "</head>",
        "<body>",
        "<main>",
        f"<h1>{_esc(title)}</h1>",
        _html_meta(minutes),
    ]

    attendees = minutes.get("attendees") or []
    parts.append("<section><h2>Attendees</h2>")
    if attendees:
        parts.append("<ul>")
        for attendee in attendees:
            extra = " · ".join(_esc(part) for part in (attendee.get("email"), attendee.get("role")) if part)
            extra_html = f' <span class="muted">{extra}</span>' if extra else ""
            parts.append(f"<li><strong>{_esc(attendee.get('name'))}</strong>{extra_html}</li>")
        parts.append("</ul>")
    else:
        parts.append('<p class="empty">No attendees recorded.</p>')
    parts.append("</section>")

    summary = str(minutes.get("summary") or "").strip()
    parts.append("<section><h2>Summary</h2>")
    parts.append(f"<p>{_html_text(summary)}</p>" if summary else '<p class="empty">No summary recorded.</p>')
    parts.append("</section>")

    agenda = minutes.get("agenda") or []
    parts.append("<section><h2>Agenda</h2>")
    if agenda:
        parts.append("<ol>")
        for item in agenda:
            extra = [str(item["presenter"])] if item.get("presenter") else []
            if item.get("duration_minutes") is not None:
                extra.append(f"{item['duration_minutes']} min")
            suffix = f" {_DASH} {_esc(', '.join(extra))}" if extra else ""
            parts.append(f"<li>{_esc(item.get('item'))}{suffix}</li>")
        parts.append("</ol>")
    else:
        parts.append('<p class="empty">No agenda recorded.</p>')
    parts.append("</section>")

    parts.append("<section><h2>Decisions</h2>")
    parts.append(
        _html_entry_list(minutes.get("decisions") or [], "decision")
        if minutes.get("decisions")
        else '<p class="empty">No decisions recorded.</p>'
    )
    parts.append("</section>")

    actions = minutes.get("actions") or []
    parts.append("<section><h2>Action items</h2>")
    if actions:
        parts.append(
            "<table><thead><tr><th>ID</th><th>Action</th><th>Owner</th><th>Due</th><th>Status</th></tr></thead><tbody>"
        )
        for item in actions:
            parts.append(
                "<tr>" + "".join(
                    f"<td>{_esc(value)}</td>"
                    for value in (
                        item.get("id"),
                        item.get("action"),
                        item.get("owner") or _DASH,
                        item.get("due") or _DASH,
                        item.get("status") or "open",
                    )
                ) + "</tr>"
            )
        parts.append("</tbody></table>")
    else:
        parts.append('<p class="empty">No action items recorded.</p>')
    parts.append("</section>")

    parts.append("<section><h2>Risks</h2>")
    parts.append(
        _html_entry_list(minutes.get("risks") or [], "risk")
        if minutes.get("risks")
        else '<p class="empty">No risks recorded.</p>'
    )
    parts.append("</section>")

    parts.append("<section><h2>Open questions</h2>")
    parts.append(
        _html_entry_list(minutes.get("questions") or [], "question")
        if minutes.get("questions")
        else '<p class="empty">No open questions recorded.</p>'
    )
    parts.append("</section>")

    next_steps = minutes.get("next_steps") or []
    parts.append("<section><h2>Next steps</h2>")
    if next_steps:
        parts.append("<ul>")
        for item in next_steps:
            extra = []
            if item.get("owner"):
                extra.append(f"<strong>{_esc(item['owner'])}</strong>")
            if item.get("due"):
                extra.append(f"due {_esc(item['due'])}")
            suffix = f" {_DASH} {', '.join(extra)}" if extra else ""
            parts.append(f"<li>{_esc(item.get('step'))}{suffix}</li>")
        parts.append("</ul>")
    else:
        parts.append('<p class="empty">No next steps recorded.</p>')
    parts.append("</section>")

    timeline = minutes.get("timeline") or []
    discussion = minutes.get("discussion") or {}
    has_timestamps = bool(discussion.get("has_timestamps")) and any(
        turn.get("timestamp") for turn in timeline
    )
    if timeline:
        parts.append(f"<section><h2>{'Timeline' if has_timestamps else 'Discussion'}</h2>")
        parts.append(_html_timeline(timeline, has_timestamps))
        parts.append("</section>")
    if discussion.get("notes"):
        parts.append("<section><h2>Notes</h2>")
        parts.append(f"<p>{_html_text(discussion['notes'])}</p>")
        parts.append("</section>")

    parts.append(
        f"<footer>Generated by {_esc(GENERATOR)} on {_esc(minutes.get('generated_at') or 'unknown date')}. "
        f"{_esc(DISCLOSURE)}</footer>"
    )
    parts += ["</main>", "</body>", "</html>", ""]
    return "\n".join(parts)


# ── Markdown → HTML (for minutes_export's markdown input) ────────────────────


def _inline_md(text: str) -> str:
    escaped = html.escape(text, quote=True)
    escaped = re.sub(r"`([^`]+)`", r"<code>\1</code>", escaped)
    escaped = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", escaped)
    escaped = re.sub(r"(?<![*\w])\*([^*\n]+)\*(?!\*)", r"<em>\1</em>", escaped)
    escaped = re.sub(
        r"\[([^\]]+)\]\((https?://[^)\s]+|mailto:[^)\s]+)\)",
        lambda m: f'<a href="{m.group(2)}">{m.group(1)}</a>',
        escaped,
    )
    return escaped


_LIST_RE = re.compile(r"^(\s*)([-*+]|\d+[.)])\s+(.*)$")
_SEP_CELL_RE = re.compile(r"^:?-{3,}:?$")


def _markdown_tokens(text: str) -> list[tuple[str, Any]]:
    """Split markdown into coarse blocks: heading, para, list, table, code, rule."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    tokens: list[tuple[str, Any]] = []
    index = 0
    while index < len(lines):
        raw = lines[index]
        stripped = raw.strip()
        if not stripped:
            index += 1
            continue
        if stripped.startswith("```") or stripped.startswith("~~~"):
            fence = stripped[:3]
            index += 1
            code_lines: list[str] = []
            while index < len(lines) and not lines[index].strip().startswith(fence):
                code_lines.append(lines[index])
                index += 1
            index += 1
            tokens.append(("code", "\n".join(code_lines)))
            continue
        heading = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if heading:
            tokens.append(("heading", (len(heading.group(1)), heading.group(2).strip())))
            index += 1
            continue
        if re.match(r"^([-*_]\s*){3,}$", stripped):
            tokens.append(("rule", None))
            index += 1
            continue
        list_match = _LIST_RE.match(raw)
        if list_match:
            items: list[tuple[int, bool, str]] = []
            while index < len(lines):
                candidate = lines[index]
                match = _LIST_RE.match(candidate)
                if not match:
                    break
                indent = len(match.group(1).replace("\t", "    "))
                ordered = match.group(2)[0].isdigit()
                items.append((indent, ordered, match.group(3)))
                index += 1
            tokens.append(("list", items))
            continue
        if stripped.startswith("|") and index + 1 < len(lines):
            header_cells = [cell.strip() for cell in stripped.strip("|").split("|")]
            separator = lines[index + 1].strip()
            sep_cells = [cell.strip() for cell in separator.strip("|").split("|")]
            if separator.startswith("|") and sep_cells and all(_SEP_CELL_RE.match(cell) for cell in sep_cells):
                rows: list[list[str]] = []
                index += 2
                while index < len(lines) and lines[index].strip().startswith("|"):
                    rows.append([cell.strip() for cell in lines[index].strip().strip("|").split("|")])
                    index += 1
                tokens.append(("table", (header_cells, rows)))
                continue
        if stripped.startswith(">"):
            quote: list[str] = []
            while index < len(lines) and lines[index].strip().startswith(">"):
                quote.append(lines[index].strip().lstrip(">").strip())
                index += 1
            tokens.append(("para", " ".join(part for part in quote if part)))
            continue
        para_lines: list[str] = []
        para_start = index
        while index < len(lines):
            candidate = lines[index]
            if not candidate.strip():
                break
            if index > para_start and (
                _LIST_RE.match(candidate)
                or candidate.strip().startswith(("```", "~~~", "|", ">"))
                or re.match(r"^#{1,6}\s+", candidate.strip())
                or re.match(r"^([-*_]\s*){3,}$", candidate.strip())
            ):
                break
            para_lines.append(candidate.rstrip())
            index += 1
        if para_lines:
            text_parts = []
            hard_break = False
            for line in para_lines:
                if line.endswith("  "):
                    text_parts.append(line.strip() + "\x00")
                else:
                    text_parts.append(line.strip() + " ")
            joined = "".join(text_parts).strip()
            tokens.append(("para", joined))
        continue
    return tokens


def _render_list_items(items: list[tuple[int, bool, str]]) -> str:
    def render_from(start: int, indent: int) -> tuple[str, int]:
        if start >= len(items):
            return "", start
        ordered = items[start][1]
        tag = "ol" if ordered else "ul"
        out = [f"<{tag}>"]
        index = start
        while index < len(items):
            item_indent, item_ordered, text = items[index]
            if item_indent < indent:
                break
            if item_indent > indent:
                # Orphan deeper item: treat as child of previous li, handled below.
                break
            if item_ordered != ordered:
                break
            index += 1
            children: list[str] = []
            while index < len(items) and items[index][0] > indent:
                child_html, index = render_from(index, items[index][0])
                children.append(child_html)
            out.append(f"<li>{_inline_md(text)}{''.join(children)}</li>")
        out.append(f"</{tag}>")
        return "".join(out), index

    html_parts: list[str] = []
    index = 0
    while index < len(items):
        chunk, index = render_from(index, items[index][0])
        html_parts.append(chunk)
    return "".join(html_parts)


def _markdown_body_html(text: str) -> str:
    out: list[str] = []
    for kind, payload in _markdown_tokens(text):
        if kind == "heading":
            level, heading_text = payload
            level = min(max(level, 1), 6)
            out.append(f"<h{level}>{_inline_md(heading_text)}</h{level}>")
        elif kind == "para":
            rendered = _inline_md(payload).replace("\x00", "<br>")
            out.append(f"<p>{rendered}</p>")
        elif kind == "code":
            out.append(f"<pre><code>{html.escape(payload)}</code></pre>")
        elif kind == "rule":
            out.append("<hr>")
        elif kind == "list":
            out.append(_render_list_items(payload))
        elif kind == "table":
            header, rows = payload
            head_html = "".join(f"<th>{_inline_md(cell)}</th>" for cell in header)
            body_html = "".join(
                "<tr>" + "".join(f"<td>{_inline_md(cell)}</td>" for cell in row) + "</tr>"
                for row in rows
            )
            out.append(f"<table><thead><tr>{head_html}</tr></thead><tbody>{body_html}</tbody></table>")
    return "\n".join(out)


def markdown_to_html(markdown_text: str, *, title: str | None = None, page_size: str = "A4") -> str:
    """Wrap markdown-derived HTML in the same self-contained print-ready page."""
    body = _markdown_body_html(markdown_text)
    page_title = title or "Minutes"
    css = PRINT_CSS.replace("__PAGE_SIZE__", _esc(page_size))
    return "\n".join(
        [
            "<!doctype html>",
            '<html lang="en">',
            "<head>",
            '<meta charset="utf-8">',
            '<meta name="viewport" content="width=device-width, initial-scale=1">',
            f"<title>{_esc(page_title)}</title>",
            f"<style>{css}</style>",
            "</head>",
            "<body>",
            "<main>",
            body,
            "</main>",
            "</body>",
            "</html>",
            "",
        ]
    )


# ── PDF blocks ───────────────────────────────────────────────────────────────


def minutes_to_blocks(minutes: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten canonical minutes into layout blocks for the PDF writer."""
    blocks: list[dict[str, Any]] = [{"kind": "title", "text": _one_line(minutes.get("title")) or "Untitled minutes"}]
    for label, value in _meta_lines(minutes):
        blocks.append({"kind": "meta", "label": label, "value": value})

    def heading(text: str) -> None:
        blocks.append({"kind": "heading", "text": text})

    def empty(text: str) -> None:
        blocks.append({"kind": "paragraph", "text": text, "muted": True})

    heading("Attendees")
    attendees = minutes.get("attendees") or []
    if attendees:
        for attendee in attendees:
            extra = " · ".join(str(part) for part in (attendee.get("email"), attendee.get("role")) if part)
            text = str(attendee.get("name") or "")
            if extra:
                text += f" — {extra}"
            blocks.append({"kind": "bullet", "text": text, "level": 0})
    else:
        empty("No attendees recorded.")

    heading("Summary")
    summary = str(minutes.get("summary") or "").strip()
    if summary:
        blocks.append({"kind": "paragraph", "text": summary})
    else:
        empty("No summary recorded.")

    heading("Agenda")
    agenda = minutes.get("agenda") or []
    if agenda:
        for number, item in enumerate(agenda, 1):
            extra = []
            if item.get("presenter"):
                extra.append(str(item["presenter"]))
            if item.get("duration_minutes") is not None:
                extra.append(f"{item['duration_minutes']} min")
            suffix = f" — {', '.join(extra)}" if extra else ""
            blocks.append({"kind": "numbered", "number": str(number), "text": f"{item.get('item')}{suffix}"})
    else:
        empty("No agenda recorded.")

    heading("Decisions")
    decisions = minutes.get("decisions") or []
    if decisions:
        for item in decisions:
            detail = _detail(
                [("Rationale", _one_line(item.get("rationale"))), ("Owner", _one_line(item.get("owner")))]
            )
            blocks.append(
                {
                    "kind": "item",
                    "title": f"{item.get('id')} — {_one_line(item.get('decision'))}",
                    "detail": detail,
                }
            )
    else:
        empty("No decisions recorded.")

    heading("Action items")
    actions = minutes.get("actions") or []
    if actions:
        for item in actions:
            detail = _detail(
                [
                    ("Owner", _one_line(item.get("owner")) or "—"),
                    ("Due", _one_line(item.get("due")) or "—"),
                    ("Status", _one_line(item.get("status")) or "open"),
                ]
            )
            blocks.append(
                {
                    "kind": "item",
                    "title": f"{item.get('id')} — {_one_line(item.get('action'))}",
                    "detail": detail,
                }
            )
    else:
        empty("No action items recorded.")

    heading("Risks")
    risks = minutes.get("risks") or []
    if risks:
        for item in risks:
            detail = _detail(
                [
                    ("Impact", _one_line(item.get("impact"))),
                    ("Likelihood", _one_line(item.get("likelihood"))),
                    ("Mitigation", _one_line(item.get("mitigation"))),
                    ("Owner", _one_line(item.get("owner"))),
                ]
            )
            blocks.append(
                {"kind": "item", "title": f"{item.get('id')} — {_one_line(item.get('risk'))}", "detail": detail}
            )
    else:
        empty("No risks recorded.")

    heading("Open questions")
    questions = minutes.get("questions") or []
    if questions:
        for item in questions:
            detail = _detail(
                [
                    ("Status", _one_line(item.get("status"))),
                    ("Owner", _one_line(item.get("owner"))),
                    ("Answer", _one_line(item.get("answer"))),
                ]
            )
            blocks.append(
                {"kind": "item", "title": f"{item.get('id')} — {_one_line(item.get('question'))}", "detail": detail}
            )
    else:
        empty("No open questions recorded.")

    heading("Next steps")
    next_steps = minutes.get("next_steps") or []
    if next_steps:
        for item in next_steps:
            extra = []
            if item.get("owner"):
                extra.append(f"**{_one_line(item['owner'])}**")
            if item.get("due"):
                extra.append(f"due {_one_line(item['due'])}")
            suffix = f" — {', '.join(extra)}" if extra else ""
            blocks.append({"kind": "bullet", "text": f"{_one_line(item.get('step'))}{suffix}", "level": 0})
    else:
        empty("No next steps recorded.")

    timeline = minutes.get("timeline") or []
    discussion = minutes.get("discussion") or {}
    has_timestamps = bool(discussion.get("has_timestamps")) and any(
        turn.get("timestamp") for turn in timeline
    )
    if timeline:
        heading("Timeline" if has_timestamps else "Discussion")
        for turn in timeline:
            blocks.append(
                {
                    "kind": "timeline",
                    "timestamp": turn.get("timestamp") if has_timestamps else None,
                    "speaker": turn.get("speaker"),
                    "text": str(turn.get("text") or ""),
                }
            )
    if discussion.get("notes"):
        heading("Notes")
        for paragraph in str(discussion["notes"]).split("\n\n"):
            blocks.append({"kind": "paragraph", "text": paragraph.strip()})

    blocks.append({"kind": "rule"})
    blocks.append(
        {
            "kind": "footer",
            "text": f"Generated by {GENERATOR} on {minutes.get('generated_at') or 'unknown date'}. {DISCLOSURE}",
        }
    )
    return blocks


def markdown_to_blocks(markdown_text: str) -> list[dict[str, Any]]:
    """Convert markdown input into PDF layout blocks (headings, lists, text, tables)."""
    blocks: list[dict[str, Any]] = []
    for kind, payload in _markdown_tokens(markdown_text):
        if kind == "heading":
            level, heading_text = payload
            if level == 1:
                blocks.append({"kind": "title", "text": heading_text})
            else:
                blocks.append({"kind": "heading", "text": heading_text})
        elif kind == "para":
            for line in payload.split("\x00"):
                cleaned = line.strip()
                if cleaned:
                    blocks.append({"kind": "paragraph", "text": cleaned})
        elif kind == "code":
            for line in payload.split("\n"):
                blocks.append({"kind": "paragraph", "text": line, "muted": True})
        elif kind == "rule":
            blocks.append({"kind": "rule"})
        elif kind == "list":
            counters: dict[int, int] = {}
            for indent, ordered, text in payload:
                if ordered:
                    counters[indent] = counters.get(indent, 0) + 1
                    blocks.append(
                        {
                            "kind": "numbered",
                            "number": str(counters[indent]),
                            "text": text,
                            "level": min(indent // 2, 3),
                        }
                    )
                else:
                    counters.pop(indent, None)
                    blocks.append(
                        {
                            "kind": "bullet",
                            "text": text,
                            "level": min(indent // 2, 3),
                        }
                    )
        elif kind == "table":
            header, rows = payload
            blocks.append({"kind": "paragraph", "text": " | ".join(f"**{cell}**" for cell in header)})
            for row in rows:
                blocks.append({"kind": "paragraph", "text": " | ".join(row)})
    return blocks
