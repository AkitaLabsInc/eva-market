"""Offline tests for the Markdown, print-ready HTML and plain-text renderers."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from conftest import copy_inbox, submodule
from hermes_sdk.testing import FakeServices

CLOCK = datetime(2027, 1, 1, 12, 0, 0, tzinfo=timezone.utc)


def _rendered(tmp_path):
    digest = submodule("digest")
    render = submodule("render")
    fake = FakeServices(profile_home=tmp_path)
    copy_inbox(Path(fake.data_dir) / "inbox")
    try:
        result = digest.build_digest(
            fake.to_services(), since="2026-12-30", until="2026-12-31", clock=CLOCK
        )
    finally:
        fake.dispose()
    return result, render


def test_markdown_renderer_matches_build_output(tmp_path):
    result, render = _rendered(tmp_path)
    doc = result["json"]
    assert render.render_markdown(doc) == result["markdown"]
    markdown = render.render_markdown(doc)
    assert markdown == render.render_markdown(doc)  # deterministic
    for needle in (
        "# Comms digest",
        "## Highlights",
        "### Top senders",
        "### Busiest hours (UTC)",
        "### Recent messages",
        "## Action items",
        "### Open",
        "### Carry-over",
        "## Decisions",
        "## Meetings",
        "## Timeline",
        "### 2026-12-31 (Thursday) — 12 event(s)",
        "## Notes",
        "## Sources",
        "## Warnings",
        "**Window:** 2026-12-30 00:00 UTC → 2026-12-31 23:59 UTC",
    ):
        assert needle in markdown
    # system messages stay on the timeline but are marked and never top senders
    assert "**U0NEW00001** (#general · slack · system)" in markdown
    assert "1. **U0NEW00001**" not in markdown
    # markdown table cells escape pipes and collapse newlines
    doc2 = dict(doc)
    actions = {
        "open": [{
            "action": "Ship | verify\nall lanes",
            "owner": "Pat",
            "due": "2027-01-02",
            "status": "open",
            "overdue": False,
            "meeting": "Sync",
            "meeting_date": "2026-12-31",
        }],
        "carry_over": [],
        "decisions": [],
        "closed_count": 0,
    }
    doc2["actions"] = actions
    markdown2 = render.render_markdown(doc2)
    assert "| Ship \\| verify all lanes | Pat | 2027-01-02 | open | Sync (2026-12-31) |" in markdown2


def test_html_renderer_is_self_contained_and_print_ready(tmp_path):
    result, render = _rendered(tmp_path)
    html = render.render_html(result["json"])
    assert html.startswith("<!DOCTYPE html>")
    assert '<meta name="viewport"' in html
    assert '<html lang="en">' in html and "</html>" in html
    assert "<title>Comms digest — Comms Digest</title>" in html
    assert "<style>" in html and "@page" in html and "@media print" in html
    assert "break-inside: avoid" in html
    assert "<script" not in html.lower() and "<link" not in html.lower()
    assert "http://" not in html and "https://" not in html
    assert "<h1>Comms digest</h1>" in html
    assert "2026-12-30 00:00 UTC → 2026-12-31 23:59 UTC" in html
    assert "Top senders" in html and "Busiest hours (UTC)" in html
    assert "Deploy done &amp; verified" in html  # escaped ampersand
    assert "Deploy done & verified" not in html
    assert 'class="warn"' in html  # overdue action rows
    assert "Design Review" in html and "Weekly Ops Sync" in html
    assert "7d old" in html
    assert "<ol class=\"timeline\">" in html
    assert "@media print" in html
    assert result["json"]["disclosure"] in html
    assert html.count("<section") >= 8


def test_text_renderer_has_no_markdown_markers(tmp_path):
    result, render = _rendered(tmp_path)
    text = render.render_text(result["json"])
    assert text.startswith("COMMS DIGEST\n============")
    assert "Window:     2026-12-30 00:00 UTC → 2026-12-31 23:59 UTC" in text
    assert "HIGHLIGHTS" in text and "ACTION ITEMS" in text and "TIMELINE" in text
    assert "  09:00  Alice Chen (#general / slack):" in text
    assert "  - Update the on-call rota" in text
    assert "\n## " not in text and "\n**Window:**" not in text
    assert "Deploy done & verified" in text
    assert text.rstrip().endswith(result["json"]["disclosure"])


def test_renderers_handle_an_empty_document():
    render = submodule("render")
    doc = {
        "schema": "eva.comms-digest/1",
        "title": "Empty digest",
        "generated_at": "2027-01-01T12:00:00Z",
        "timezone": "UTC",
        "window": {"label": "2027-01-01 00:00 UTC → 2027-01-01 23:59 UTC"},
        "counts": {},
        "highlights": {},
        "timeline": [],
        "actions": {"open": [], "carry_over": [], "decisions": [], "closed_count": 0},
        "meetings": [],
        "notes": [],
        "sources": [],
        "warnings": [],
        "disclosure": "Nothing was fetched.",
    }
    markdown = render.render_markdown(doc)
    assert markdown.startswith("# Empty digest")
    assert "No non-system messages in this window." in markdown
    assert "No open action items in this window." in markdown
    assert "No carry-over action items from earlier meetings." in markdown
    assert "No events in this window." in markdown
    assert "No source files." in markdown
    html = render.render_html(doc)
    assert "<h1>Empty digest</h1>" in html
    assert "No events in this window." in html
    assert "<footer>Nothing was fetched.</footer>" in html
    text = render.render_text(doc)
    assert text.startswith("EMPTY DIGEST")
    assert "No events in this window." in text


def test_renderers_escape_html_in_titles_and_text(tmp_path):
    result, render = _rendered(tmp_path)
    doc = dict(result["json"])
    doc["title"] = "Q&A <script>alert(1)</script>"
    html = render.render_html(doc)
    assert "<title>Q&amp;A &lt;script&gt;alert(1)&lt;/script&gt; — Comms Digest</title>" in html
    assert "<h1>Q&amp;A &lt;script&gt;alert(1)&lt;/script&gt;</h1>" in html
    assert "<script>alert(1)</script>" not in html
    markdown = render.render_markdown(doc)
    assert markdown.startswith("# Q&A <script>alert(1)</script>")