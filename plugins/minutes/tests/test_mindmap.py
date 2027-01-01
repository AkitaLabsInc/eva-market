"""Offline tests for the minutes mindmap (Mermaid, outline, offline HTML)."""

from __future__ import annotations

import pytest
from conftest import fixture_text, submodule

from hermes_sdk import ToolError
from hermes_sdk.tools import ArgumentError


def test_tree_from_minutes_includes_all_sections(built_minutes):
    mindmap = submodule("mindmap")
    tree, truncated = mindmap.tree_from_minutes(built_minutes)
    assert truncated is False
    assert tree["text"] == "Q1 Launch Sync"
    sections = {child["text"]: child for child in tree["children"]}
    assert set(sections) == {
        "Attendees", "Summary", "Agenda", "Decisions", "Action items", "Risks",
        "Open questions", "Next steps", "Timeline",
    }
    action_texts = [node["text"] for node in sections["Action items"]["children"]]
    assert "A1 — Finalise launch checklist (Priya Nair, due 2027-02-14)" in action_texts
    assert any("Alice Smith" in node["text"] for node in sections["Attendees"]["children"])
    assert sections["Attendees"]["children"][0]["text"] == "Alice Smith"
    assert sections["Summary"]["children"][0]["text"].startswith("The team confirmed")


def test_mermaid_outline_and_html_from_minutes(built_minutes):
    mindmap = submodule("mindmap")
    result = mindmap.build_mindmap(minutes=built_minutes)
    assert result["source"] == "minutes" and result["title"] == "Q1 Launch Sync"
    assert result["truncated"] is False and result["node_count"] > 10
    mermaid = result["mermaid"]
    assert mermaid.startswith("mindmap\n  root((Q1 Launch Sync))\n")
    assert "    Attendees\n      Alice Smith\n" in mermaid
    assert "    Decisions\n      D1 — Launch on May 1\n" in mermaid
    outline = result["outline"]
    assert outline.startswith("# Q1 Launch Sync\n- Attendees\n  - Alice Smith\n")
    assert "- Action items\n  - A1 — Finalise launch checklist" in outline
    page = result["html"]
    assert page.startswith("<!doctype html>")
    assert page.endswith("</html>\n")
    assert "<style>" in page and "<script>" in page
    assert "<details" in page and "<summary>" in page
    assert "Expand all" in page and "Collapse all" in page
    assert "http://" not in page and "https://" not in page
    assert "cdn" not in page.lower()
    assert "self-contained" in page


def test_html_escapes_content_and_has_no_raw_script(built_minutes):
    mindmap = submodule("mindmap")
    evil = dict(built_minutes)
    evil["title"] = '<script>alert("x")</script> & Co'
    result = mindmap.build_mindmap(minutes=evil)
    page = result["html"]
    assert "<script>alert" not in page
    assert "&lt;script&gt;alert" in page
    assert "&amp; Co" in page
    # Mermaid labels must not carry parentheses/brackets that break syntax.
    mermaid_labels = result["mermaid"].splitlines()[1]
    assert mermaid_labels.count("(") == 2 and mermaid_labels.count(")") == 2


def test_outline_to_tree_and_build_from_outline():
    mindmap = submodule("mindmap")
    outline = fixture_text("sample_outline.md")
    tree = mindmap.outline_to_tree(outline)
    assert tree["text"] == "Project Atlas Kickoff"
    top = {child["text"]: child for child in tree["children"]}
    assert set(top) == {"Purpose and scope", "Decisions", "Action items", "Open questions"}
    assert [c["text"] for c in top["Purpose and scope"]["children"]] == ["Ship the pilot by March", "Keep the team small"]
    dana = top["Action items"]["children"][0]
    assert dana["text"] == "Dana: draft the pilot plan"
    assert dana["children"][0]["text"] == "Due 2027-02-20"

    result = mindmap.build_mindmap(outline=outline)
    assert result["source"] == "outline"
    assert result["title"] == "Project Atlas Kickoff"
    assert result["mermaid"].startswith("mindmap\n  root((Project Atlas Kickoff))\n")
    assert "    Action items\n      Dana: draft the pilot plan\n        Due 2027-02-20\n      Sam: confirm vendors\n" in result["mermaid"]
    assert result["outline"].startswith("# Project Atlas Kickoff\n- Purpose and scope\n")
    assert "<details" in result["html"]


def test_outline_heading_style_and_title_override():
    mindmap = submodule("mindmap")
    tree = mindmap.outline_to_tree(
        "## Attendees\n- Alice\n  - Product\n- Bob\n## Decisions\n- Launch\n", title="Sync"
    )
    assert tree["text"] == "Sync"
    assert [c["text"] for c in tree["children"]] == ["Attendees", "Decisions"]
    assert [c["text"] for c in tree["children"][0]["children"]] == ["Alice", "Bob"]
    assert tree["children"][0]["children"][0]["children"][0]["text"] == "Product"

    full = mindmap.outline_to_tree("# Root\n## Section\n- Item\n### Sub\n- Leaf\n")
    assert full["text"] == "Root"
    assert full["children"][0]["text"] == "Section"
    assert full["children"][0]["children"][0]["text"] == "Item"
    assert full["children"][0]["children"][1]["text"] == "Sub"
    assert full["children"][0]["children"][1]["children"][0]["text"] == "Leaf"


def test_mindmap_trimming_max_nodes_and_empty_sections():
    mindmap = submodule("mindmap")
    model = submodule("model")
    big = model.build_minutes(
        {
            "title": "Big",
            "actions": [{"action": f"Task {number}"} for number in range(1, 21)],
        }
    )
    trimmed = mindmap.build_mindmap(minutes=big, max_nodes=6)
    assert trimmed["truncated"] is True
    assert trimmed["node_count"] <= 6
    assert any("trimmed" in warning for warning in trimmed["warnings"])
    minimal = mindmap.build_mindmap(minutes={"title": "Solo", "summary": "One line."})
    assert minimal["mermaid"] == "mindmap\n  root((Solo))\n    Summary\n      One line.\n"
    empty = mindmap.build_mindmap(
        minutes={"schema": "eva.minutes/1", "title": "Empty", "summary": "", "event": {}, "counts": {}}
    )
    assert "No topics" in empty["html"]
    assert empty["outline"] == "# Empty\n"
    with pytest.raises(ValueError):
        mindmap.build_mindmap(minutes={"title": "X"}, max_nodes=1)


def test_tool_minutes_mindmap_from_minutes_and_outline(make_host, built_minutes):
    host = make_host()
    with host:
        from_built = host.call_tool("minutes_mindmap", {"minutes": {"minutes": built_minutes, "markdown": "# x"}})
        from_outline = host.call_tool(
            "minutes_mindmap", {"outline": fixture_text("sample_outline.md"), "max_nodes": 100}
        )
        bad_both = host.call_tool("minutes_mindmap", {"minutes": built_minutes, "outline": "- x"})
        bad_none = host.call_tool("minutes_mindmap", {})
        with pytest.raises(ArgumentError):
            host.call_tool("minutes_mindmap", {"outline": "- x", "max_nodes": 1})
    assert isinstance(from_built, dict) and from_built["source"] == "minutes"
    assert from_built["mermaid"].startswith("mindmap")
    assert isinstance(from_outline, dict) and from_outline["source"] == "outline"
    assert from_outline["title"] == "Project Atlas Kickoff"
    assert isinstance(bad_both, ToolError) and bad_both.details["reason"] == "invalid_arguments"
    assert isinstance(bad_none, ToolError) and bad_none.details["reason"] == "invalid_arguments"
