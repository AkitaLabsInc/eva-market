"""Mindmap generation for Minutes: Mermaid source, Markdown outline, offline HTML.

The HTML page is fully self-contained (inline CSS and JS, no CDN or network
requests) and renders the mindmap as a collapsible tree using native
``<details>`` elements plus Expand all / Collapse all buttons.
"""

from __future__ import annotations

import html
import re
from collections.abc import Mapping
from typing import Any

from .errors import MinutesError
from .model import load_minutes

__all__ = [
    "build_mindmap",
    "html_from_tree",
    "mermaid_from_tree",
    "outline_from_tree",
    "outline_to_tree",
    "tree_from_minutes",
]

_MERMAID_BAD_RE = re.compile(r'[()\[\]{}<>"`|]')


def _node(text: str, children: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {"text": str(text).strip(), "children": list(children or [])}


def _short(text: str, limit: int = 130) -> str:
    cleaned = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: limit - 1].rstrip() + "…"


def _summary_sentences(summary: str) -> list[str]:
    cleaned = re.sub(r"\s+", " ", str(summary or "")).strip()
    if not cleaned:
        return []
    parts = [part.strip() for part in re.split(r"(?<=[.!?])\s+", cleaned) if part.strip()]
    return [_short(part, 140) for part in parts[:6]]


def tree_from_minutes(minutes: Mapping[str, Any], *, max_nodes: int = 200) -> tuple[dict[str, Any], bool]:
    """Build a mindmap tree from canonical minutes and trim it to ``max_nodes``."""
    root = _node(minutes.get("title") or "Untitled minutes")
    children = root["children"]

    attendees = minutes.get("attendees") or []
    if attendees:
        nodes = []
        for attendee in attendees:
            label = str(attendee.get("name") or "").strip()
            role = attendee.get("role")
            if role:
                label += f" ({role})"
            if label:
                nodes.append(_node(label))
        if nodes:
            children.append(_node("Attendees", nodes))

    summary_nodes = [_node(sentence) for sentence in _summary_sentences(minutes.get("summary") or "")]
    if summary_nodes:
        children.append(_node("Summary", summary_nodes))

    agenda = minutes.get("agenda") or []
    if agenda:
        nodes = []
        for item in agenda:
            text = _short(item.get("item") or "")
            if item.get("presenter"):
                text += f" — {item.get('presenter')}"
            if item.get("duration_minutes") is not None:
                text += f" ({item.get('duration_minutes')} min)"
            if text:
                nodes.append(_node(text))
        if nodes:
            children.append(_node("Agenda", nodes))

    decisions = minutes.get("decisions") or []
    if decisions:
        nodes = [
            _node(f"{item.get('id')} — {_short(item.get('decision') or '')}".strip(" —"))
            for item in decisions
            if item.get("decision")
        ]
        if nodes:
            children.append(_node("Decisions", nodes))

    actions = minutes.get("actions") or []
    if actions:
        nodes = []
        for item in actions:
            text = f"{item.get('id')} — {_short(item.get('action') or '')}".strip(" —")
            extra = []
            if item.get("owner"):
                extra.append(str(item["owner"]))
            if item.get("due"):
                extra.append(f"due {item['due']}")
            if extra:
                text += f" ({', '.join(extra)})"
            if item.get("action"):
                nodes.append(_node(text))
        if nodes:
            children.append(_node("Action items", nodes))

    risks = minutes.get("risks") or []
    if risks:
        nodes = [
            _node(f"{item.get('id')} — {_short(item.get('risk') or '')}".strip(" —"))
            for item in risks
            if item.get("risk")
        ]
        if nodes:
            children.append(_node("Risks", nodes))

    questions = minutes.get("questions") or []
    if questions:
        nodes = [
            _node(f"{item.get('id')} — {_short(item.get('question') or '')}".strip(" —"))
            for item in questions
            if item.get("question")
        ]
        if nodes:
            children.append(_node("Open questions", nodes))

    next_steps = minutes.get("next_steps") or []
    if next_steps:
        nodes = []
        for item in next_steps:
            text = _short(item.get("step") or "")
            if item.get("owner"):
                text += f" — {item.get('owner')}"
            if item.get("due"):
                text += f" (due {item.get('due')})"
            if text.strip(" —"):
                nodes.append(_node(text))
        if nodes:
            children.append(_node("Next steps", nodes))

    timeline = minutes.get("timeline") or []
    discussion = minutes.get("discussion") or {}
    has_timestamps = bool(discussion.get("has_timestamps")) and any(
        turn.get("timestamp") for turn in timeline
    )
    if timeline:
        nodes = []
        for turn in timeline[:25]:
            prefix = f"{turn.get('timestamp')} " if has_timestamps and turn.get("timestamp") else ""
            speaker = f"{turn.get('speaker')}: " if turn.get("speaker") else ""
            nodes.append(_node(_short(prefix + speaker + str(turn.get("text") or ""), 120)))
        children.append(_node("Timeline" if has_timestamps else "Discussion", nodes))
        if len(timeline) > 25:
            children[-1]["children"].append(_node(f"… {len(timeline) - 25} more turns"))
    elif discussion.get("notes"):
        paragraphs = [p.strip() for p in str(discussion["notes"]).split("\n\n") if p.strip()]
        if paragraphs:
            children.append(_node("Notes", [_node(_short(p, 120)) for p in paragraphs[:12]]))

    kept, truncated = _trim_node(root, max_nodes)
    return kept, truncated


def _trim_node(node: dict[str, Any], budget: int) -> tuple[dict[str, Any], bool]:
    """Keep at most ``budget`` nodes (root included); report whether anything dropped."""
    if budget <= 0:
        return _node(node["text"]), bool(node["children"])
    remaining = budget - 1
    kept_children: list[dict[str, Any]] = []
    truncated = False
    for child in node["children"]:
        if remaining <= 0:
            truncated = True
            break
        trimmed, child_truncated = _trim_node(child, remaining)
        kept_children.append(trimmed)
        truncated = truncated or child_truncated
        remaining -= _count_nodes(trimmed)
    return {"text": node["text"], "children": kept_children}, truncated


def _count_nodes(node: Mapping[str, Any]) -> int:
    return 1 + sum(_count_nodes(child) for child in node.get("children") or [])


def _mermaid_label(text: str) -> str:
    cleaned = _MERMAID_BAD_RE.sub(" ", str(text or ""))
    cleaned = cleaned.replace("::", " - ")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if len(cleaned) > 90:
        cleaned = cleaned[:89].rstrip() + "…"
    return cleaned or "-"


def mermaid_from_tree(root: Mapping[str, Any]) -> str:
    """Mermaid ``mindmap`` source for a tree."""
    lines = ["mindmap", f"  root(({_mermaid_label(root.get('text') or 'Mindmap')}))"]

    def walk(node: Mapping[str, Any], depth: int) -> None:
        for child in node.get("children") or []:
            lines.append("  " * depth + _mermaid_label(child.get("text") or ""))
            walk(child, depth + 1)

    walk(root, 2)
    return "\n".join(lines) + "\n"


def outline_from_tree(root: Mapping[str, Any]) -> str:
    """Indented Markdown outline for a tree."""
    lines = [f"# {root.get('text') or 'Mindmap'}"]

    def walk(node: Mapping[str, Any], depth: int) -> None:
        for child in node.get("children") or []:
            lines.append("  " * depth + f"- {child.get('text') or ''}".rstrip())
            walk(child, depth + 1)

    walk(root, 0)
    return "\n".join(lines) + "\n"


def outline_to_tree(outline: str, title: str | None = None) -> dict[str, Any]:
    """Parse a heading/bullet outline into a tree.

    Accepts ``# Title`` + ``## Section`` headings, or indented ``-`` bullets (with
    an optional first plain line as the title), or a mix of headings and bullets.
    """
    if not isinstance(outline, str) or not outline.strip():
        raise MinutesError("outline is empty.", "invalid_input")
    raw_lines = outline.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    items: list[tuple[str, int, str]] = []
    heading_style = False
    for raw in raw_lines:
        stripped = raw.strip()
        if not stripped:
            continue
        heading = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if heading:
            heading_style = True
            items.append(("heading", len(heading.group(1)), heading.group(2).strip()))
            continue
        bullet = re.match(r"^(\s*)([-*+]|\d+[.)])\s+(.*)$", raw)
        if bullet:
            indent_text = bullet.group(1).replace("\t", "    ")
            items.append(("bullet", len(indent_text), bullet.group(3).strip()))
            continue
        items.append(("line", 0, stripped))
    if not items:
        raise MinutesError("outline is empty.", "invalid_input")

    root_text = (title or "").strip()
    if heading_style:
        remaining_items = list(items)
        if not root_text:
            first_heading = next((item for item in remaining_items if item[0] == "heading" and item[1] == 1), None)
            first_line = next((item for item in remaining_items if item[0] == "line"), None)
            if first_heading is not None:
                root_text = first_heading[2]
                remaining_items.remove(first_heading)
            elif first_line is not None and remaining_items[0] is first_line:
                root_text = first_line[2]
                remaining_items.remove(first_line)
        root_text = root_text or "Mindmap"
        root = _node(root_text)
        stack: list[tuple[int, dict[str, Any]]] = [(-1, root)]
        bullet_offset = 0
        for kind, level, text in remaining_items:
            if kind == "heading":
                indent = max(0, (level - 2) * 2)
                if level == 1:
                    indent = 0
                bullet_offset = indent + 2
            elif kind == "bullet":
                indent = bullet_offset + level
            else:
                indent = bullet_offset
            while len(stack) > 1 and stack[-1][0] >= indent:
                stack.pop()
            node = _node(text)
            stack[-1][1]["children"].append(node)
            stack.append((indent, node))
        return root

    remaining_items = list(items)
    if not root_text:
        if remaining_items and remaining_items[0][0] == "line":
            root_text = remaining_items.pop(0)[2]
        else:
            root_text = "Mindmap"
    root = _node(root_text)
    stack = [(-1, root)]
    for kind, indent, text in remaining_items:
        level = indent if kind == "bullet" else 0
        while len(stack) > 1 and stack[-1][0] >= level:
            stack.pop()
        node = _node(text)
        stack[-1][1]["children"].append(node)
        stack.append((level, node))
    return root


_MINDMAP_CSS = """
:root { --ink:#172033; --muted:#5a647a; --line:#c7d0de; --accent:#1d4ed8; --bg:#f3f5f9; --card:#ffffff; }
* { box-sizing: border-box; }
body { margin:0; padding:28px 18px 48px; background:var(--bg); color:var(--ink);
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
  line-height:1.45; }
.sheet { max-width: 1040px; margin:0 auto; background:var(--card); border:1px solid #dbe1eb;
  border-radius:16px; box-shadow: 0 12px 34px rgba(15,23,42,.08); overflow:hidden; }
.top { display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:12px;
  padding:18px 22px; background:linear-gradient(135deg,#0f1b3d,#1d3f8f); color:#fff; }
.top h1 { font-size:1.22rem; margin:0; letter-spacing:-0.01em; }
.top p { margin:2px 0 0; font-size:.82rem; color:#c8d6f5; }
.controls { display:flex; gap:8px; }
.controls button { font:inherit; font-size:.82rem; padding:6px 11px; border-radius:8px; border:1px solid rgba(255,255,255,.35);
  background:rgba(255,255,255,.12); color:#fff; cursor:pointer; }
.controls button:hover { background:rgba(255,255,255,.22); }
.tree { padding:22px 26px 30px; }
ul { list-style:none; margin:0; padding-left:24px; }
.tree > ul { padding-left:0; }
li { position:relative; padding:4px 0; }
li > ul { border-left:1px solid var(--line); margin-left:2px; padding-left:22px; }
li::before { content:""; position:absolute; left:-22px; top:17px; width:16px; border-top:1px solid var(--line); }
.tree > ul > li::before { display:none; }
details { margin:0; }
summary { list-style:none; cursor:pointer; display:inline-flex; align-items:center; gap:7px; padding:4px 10px;
  border-radius:8px; background:#eef2fb; border:1px solid #d7e0f2; font-weight:650; }
summary::-webkit-details-marker { display:none; }
summary::before { content:"▸"; font-size:.85em; color:var(--accent); transition:transform .15s ease; }
details[open] > summary::before { transform:rotate(90deg); }
summary:hover { background:#e3eafb; }
.leaf { display:inline-block; padding:3px 9px; border-radius:7px; background:#f8fafc; border:1px solid #e2e7f0; }
details.root > summary { font-size:1.05rem; background:#dfe8ff; border-color:#b9c9f5; }
footer { padding:12px 22px; border-top:1px solid #e2e7f0; color:var(--muted); font-size:.78rem; background:#fafbfd; }
@media print { body { background:#fff; padding:0; } .sheet { box-shadow:none; border:0; } .controls { display:none; } }
""".strip()

_MINDMAP_JS = """
(function () {
  var all = Array.prototype.slice.call(document.querySelectorAll('details'));
  var root = document.querySelector('details.root');
  var expand = document.getElementById('mm-expand');
  var collapse = document.getElementById('mm-collapse');
  if (expand) {
    expand.addEventListener('click', function () {
      all.forEach(function (node) { node.open = true; });
    });
  }
  if (collapse) {
    collapse.addEventListener('click', function () {
      all.forEach(function (node) { node.open = false; });
      if (root) { root.open = true; }
    });
  }
})();
""".strip()


def _tree_html(node: Mapping[str, Any], *, is_root: bool = False, depth: int = 0) -> str:
    raw_text = str(node.get("text") or "")
    children = node.get("children") or []
    label = html.escape(_short(raw_text, 400), quote=True)
    if children:
        inner = "".join(_tree_html(child, depth=depth + 1) for child in children)
        cls = ' class="root"' if is_root else ""
        return (
            f"<li><details{cls} open><summary>{label}</summary>"
            f"<ul>{inner}</ul></details></li>"
        )
    return f'<li><span class="leaf">{label}</span></li>'


def html_from_tree(root: Mapping[str, Any], *, title: str | None = None) -> str:
    """Self-contained offline HTML mindmap page (inline CSS + JS, no CDN)."""
    page_title = html.escape(title or str(root.get("text") or "Mindmap"), quote=True)
    nodes = _count_nodes(root)
    children = root.get("children") or []
    if children:
        inner = "".join(_tree_html(child, depth=1) for child in children)
        first_level = f"<ul>{inner}</ul>"
    else:
        first_level = '<ul><li><span class="leaf">No topics</span></li></ul>'
    return "\n".join(
        [
            "<!doctype html>",
            '<html lang="en">',
            "<head>",
            '<meta charset="utf-8">',
            '<meta name="viewport" content="width=device-width, initial-scale=1">',
            f"<title>{page_title} — Mindmap</title>",
            f"<style>{_MINDMAP_CSS}</style>",
            "</head>",
            "<body>",
            '<div class="sheet">',
            '<div class="top"><div>',
            f"<h1>{page_title}</h1>",
            f"<p>Mindmap · {nodes} node{'s' if nodes != 1 else ''} · offline page, no network requests</p>",
            '</div><div class="controls">',
            '<button type="button" id="mm-expand">Expand all</button>',
            '<button type="button" id="mm-collapse">Collapse all</button>',
            "</div></div>",
            '<div class="tree">',
            f'<details class="root" open><summary>{page_title}</summary>{first_level}</details>',
            "</div>",
            '<footer>Generated by Eva Minutes · self-contained HTML mindmap</footer>',
            "</div>",
            f"<script>{_MINDMAP_JS}</script>",
            "</body>",
            "</html>",
            "",
        ]
    )


def _max_nodes_value(value: Any, default: int = 200) -> int:
    if value is None:
        return default
    if isinstance(value, bool):
        raise ValueError("max_nodes must be an integer between 2 and 5000")
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("max_nodes must be an integer between 2 and 5000") from exc
    if not 2 <= number <= 5000:
        raise ValueError("max_nodes must be an integer between 2 and 5000")
    return number


def build_mindmap(
    *,
    minutes: Any = None,
    outline: str | None = None,
    title: str | None = None,
    max_nodes: int | None = None,
) -> dict[str, Any]:
    """Build Mermaid, Markdown outline and offline HTML from minutes or an outline."""
    if minutes is not None and outline is not None:
        raise MinutesError("Give either minutes or outline, not both.", "invalid_arguments")
    if minutes is None and (outline is None or not str(outline).strip()):
        raise MinutesError("Give minutes (JSON/YAML) or an outline.", "invalid_arguments")
    limit = _max_nodes_value(max_nodes) if max_nodes is not None else 200
    warnings: list[str] = []
    if minutes is not None:
        resolved = load_minutes(minutes)
        tree, truncated = tree_from_minutes(resolved, max_nodes=limit)
        source = "minutes"
    else:
        tree = outline_to_tree(str(outline), title)
        tree, truncated = _trim_node(tree, limit)
        source = "outline"
    if truncated:
        warnings.append(f"Mindmap was trimmed to max_nodes={limit}; later nodes were left out.")
    node_count = _count_nodes(tree)
    return {
        "title": tree.get("text") or "Mindmap",
        "source": source,
        "format": "mindmap",
        "mermaid": mermaid_from_tree(tree),
        "outline": outline_from_tree(tree),
        "html": html_from_tree(tree, title=tree.get("text")),
        "node_count": node_count,
        "max_nodes": limit,
        "truncated": truncated,
        "warnings": warnings,
        "disclosure": (
            "Mindmap generated deterministically from the supplied minutes or outline. "
            "The HTML page embeds its CSS and JavaScript inline and makes no network requests. "
            "Not legal advice."
        ),
    }
