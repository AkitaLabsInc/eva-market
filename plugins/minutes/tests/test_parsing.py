"""Offline tests for transcript parsing, the YAML subset and structured inputs."""

from __future__ import annotations

import json

import pytest
from conftest import fixture_text, submodule

from hermes_sdk import ToolError
from hermes_sdk.tools import ArgumentError


# ── transcript / chat / notes parsing ────────────────────────────────────────


def test_parse_bracketed_and_leading_timestamps():
    textparse = submodule("textparse")
    parsed = textparse.parse_discussion_text(
        "[00:01:23] Alice: Welcome.\n00:01:45 - Bob: Thanks.\nAlice (00:02:10): Let us begin.\n",
        "transcript",
    )
    turns = parsed["turns"]
    assert [t["speaker"] for t in turns] == ["Alice", "Bob", "Alice"]
    assert [t["timestamp"] for t in turns] == ["00:01:23", "00:01:45", "00:02:10"]
    assert [t["seconds"] for t in turns] == [83, 105, 130]
    assert [t["index"] for t in turns] == [1, 2, 3]
    assert parsed["has_timestamps"] is True and parsed["notes"] is None


def test_parse_speaker_lines_with_continuations():
    textparse = submodule("textparse")
    parsed = textparse.parse_discussion_text(
        "Alice: First point\nthat continues here.\nBob: Second point.\nNote: this is not a speaker.\n",
        "transcript",
    )
    turns = parsed["turns"]
    assert len(turns) == 2
    assert turns[0]["speaker"] == "Alice"
    assert turns[0]["text"] == "First point that continues here."
    assert turns[0]["timestamp"] is None
    assert turns[1]["speaker"] == "Bob" and turns[1]["text"].startswith("Second point.")
    # "Note:" is reserved, so it continues the current speaker turn.
    assert "Note: this is not a speaker." in turns[1]["text"]
    assert parsed["has_timestamps"] is False


def test_parse_chat_log_clock_timestamps_and_ampm_blocks():
    textparse = submodule("textparse")
    parsed = textparse.parse_discussion_text(fixture_text("sample_chat_log.txt"), "chat_log")
    assert [t["speaker"] for t in parsed["turns"]] == ["Alice Smith", "Bob Jones", "Priya Nair"]
    assert parsed["turns"][0]["timestamp"] == "10:00"
    assert parsed["turns"][0]["seconds"] == 10 * 3600  # chat log two-part timestamps are HH:MM
    assert parsed["turns"][2]["text"] == "Docs are still blocked on screenshots."

    blocks = textparse.parse_discussion_text(
        "Alice  2:03 PM\nHello there\n\nBob  2:04 PM\nHi back\n", "chat_log"
    )
    assert [(t["speaker"], t["text"]) for t in blocks["turns"]] == [
        ("Alice", "Hello there"),
        ("Bob", "Hi back"),
    ]
    assert blocks["turns"][0]["timestamp"] == "2:03 PM"
    assert blocks["turns"][0]["seconds"] == 14 * 3600 + 3 * 60


def test_parse_timestamp_only_lines_like_youtube():
    textparse = submodule("textparse")
    parsed = textparse.parse_discussion_text("0:12\nWelcome to the meeting\n1:05\nSecond point\n", "transcript")
    assert [(t["timestamp"], t["seconds"], t["speaker"], t["text"]) for t in parsed["turns"]] == [
        ("0:12", 12, None, "Welcome to the meeting"),
        ("1:05", 65, None, "Second point"),
    ]


def test_parse_srt_vtt_cues_and_voice_tags():
    textparse = submodule("textparse")
    srt = (
        "1\n00:00:01,000 --> 00:00:04,000\n<v Alice>Hello there\n\n"
        "2\n00:00:05,000 --> 00:00:08,000\nGeneral chat continues.\n"
    )
    parsed = textparse.parse_discussion_text(srt, "transcript")
    turns = parsed["turns"]
    assert len(turns) == 2
    assert turns[0]["timestamp"] == "00:00:01,000"
    assert turns[0]["speaker"] == "Alice" and turns[0]["text"] == "Hello there"
    assert turns[1]["speaker"] is None and turns[1]["text"] == "General chat continues."


def test_parse_raw_notes_keeps_text_and_does_not_invent_speakers():
    textparse = submodule("textparse")
    parsed = textparse.parse_discussion_text(fixture_text("sample_notes.txt"), "notes")
    assert parsed["turns"] == []
    assert parsed["notes"] == fixture_text("sample_notes.txt").strip()
    assert parsed["has_timestamps"] is False
    assert textparse.parse_timestamp("01:23") == 83
    assert textparse.parse_timestamp("01:02:03") == 3723
    assert textparse.parse_timestamp("14:02", clock=True) == 14 * 3600 + 2 * 60
    assert textparse.parse_timestamp("2:03 PM") == 14 * 3600 + 3 * 60


# ── YAML subset ──────────────────────────────────────────────────────────────


def test_yamlmini_mappings_sequences_flow_and_block_scalars():
    yamlmini = submodule("yamlmini")
    parsed = yamlmini.parse_yaml(
        "title: Test\n"
        "items:\n  - one\n  - two\n"
        "nested:\n  key: value\n  flow: [a, b]\n  map: {x: 1, y: true}\n"
        "summary: |\n  line one\n  line two\n"
        "folded: >-\n  folded one\n  folded two\n"
        "after: done\n"
    )
    assert parsed["title"] == "Test"
    assert parsed["items"] == ["one", "two"]
    assert parsed["nested"] == {"key": "value", "flow": ["a", "b"], "map": {"x": 1, "y": True}}
    assert parsed["summary"] == "line one\nline two\n"
    assert parsed["folded"] == "folded one folded two"
    assert parsed["after"] == "done"


def test_yamlmini_sample_spec_and_rejections():
    yamlmini = submodule("yamlmini")
    spec = yamlmini.parse_yaml(fixture_text("sample_spec.yaml"))
    assert spec["title"] == "Q1 Launch Sync"
    assert spec["attendees"][0] == "Alice Smith <alice@example.com>"
    assert spec["agenda"][1] == "Launch checklist and owners"
    assert "Q1 launch sync" in spec["transcript"]
    with pytest.raises(yamlmini.YamlDslError):
        yamlmini.parse_yaml("a:\n\t- tabbed\n")
    with pytest.raises(yamlmini.YamlDslError):
        yamlmini.parse_yaml("a: &anchor value\n")


def test_parse_document_json_then_yaml_and_errors():
    model = submodule("model")
    assert model.parse_document('{"a": 1}') == {"a": 1}
    assert model.parse_document("a: 1\n") == {"a": 1}
    with pytest.raises(model.MinutesError) as excinfo:
        model.parse_document("key: [unterminated\n")
    assert excinfo.value.reason == "invalid_input"
    with pytest.raises(model.MinutesError):
        model.parse_document("   ")


# ── structured fields and attendees ──────────────────────────────────────────


def test_structured_fields_from_yaml_lists_and_wrapped_mappings():
    model = submodule("model")
    decisions = model.normalize_decisions(
        "decisions:\n  - decision: Launch on May 1\n    rationale: Window\n    owner: Alice\n"
    )
    assert decisions == [
        {"id": "D1", "decision": "Launch on May 1", "rationale": "Window", "owner": "Alice"}
    ]
    actions = model.normalize_actions(
        [
            {"task": "Prepare plan", "assignee": "Alice", "deadline": "2027-02-01"},
            "Bob Jones: Brief sales by 2027-02-20",
            "Send the deck",
        ]
    )
    assert actions[0] == {
        "id": "A1", "action": "Prepare plan", "owner": "Alice", "due": "2027-02-01", "status": "open"
    }
    assert actions[1] == {
        "id": "A2", "action": "Brief sales", "owner": "Bob Jones", "due": "2027-02-20", "status": "open"
    }
    assert actions[2]["owner"] is None and actions[2]["due"] is None
    assert actions[2]["id"] == "A3"


def test_structured_risks_questions_next_steps_and_ids():
    model = submodule("model")
    risks = model.normalize_risks(
        [{"description": "Slip risk", "severity": "high", "probability": "low", "mitigation": "Buffer"}]
    )
    assert risks == [
        {
            "id": "R1", "risk": "Slip risk", "impact": "high", "likelihood": "low",
            "mitigation": "Buffer", "owner": None,
        }
    ]
    questions = model.normalize_questions([{"question": "Who signs?", "asked_by": "Bob"}])
    assert questions[0]["id"] == "Q1" and questions[0]["owner"] == "Bob"
    assert questions[0]["status"] == "open" and questions[0]["answer"] is None
    steps = model.normalize_next_steps(["Do the thing", {"text": "Follow up", "owner": "Ann", "deadline": "2027-03-01"}])
    assert steps == [
        {"step": "Do the thing", "owner": None, "due": None},
        {"step": "Follow up", "owner": "Ann", "due": "2027-03-01"},
    ]
    # Explicit ids are kept; duplicates get fresh auto ids.
    dup = model.normalize_actions([{"id": "A7", "action": "One"}, {"id": "A7", "action": "Two"}])
    assert [item["id"] for item in dup] == ["A7", "A1"]


def test_attendees_parsing_and_deduplication():
    model = submodule("model")
    attendees = model.normalize_attendees(
        "Alice Smith <alice@example.com>, Bob Jones (Product); Carol <carol@example.com>"
    )
    assert attendees[0] == {
        "name": "Alice Smith", "email": "alice@example.com", "role": None,
        "present": True, "source": "listed", "turns": 0,
    }
    assert attendees[1]["name"] == "Bob Jones" and attendees[1]["role"] == "Product"
    assert attendees[2]["email"] == "carol@example.com"
    mapping = model.normalize_attendees({"Dana": "dana@example.com", "Eve": {"role": "Legal"}})
    assert [(a["name"], a["email"], a["role"]) for a in mapping] == [
        ("Dana", "dana@example.com", None),
        ("Eve", None, "Legal"),
    ]
    deduped = model.normalize_attendees(
        [{"name": "Alice", "email": "alice@example.com"}, "Alice <alice@example.com>"]
    )
    assert len(deduped) == 1


def test_event_normalisation_and_errors():
    model = submodule("model")
    minutes = model.build_minutes(
        {"title": "T", "date": "2027-01-15", "time": "2:30 PM", "end_time": "15:45", "timezone": "UTC"}
    )
    assert minutes["event"]["date"] == "2027-01-15"
    assert minutes["event"]["time"] == "14:30"
    assert minutes["event"]["when"] == "2027-01-15 14:30–15:45 UTC"
    embedded = model.build_minutes({"title": "T", "date": "2027-01-15T09:05"})
    assert embedded["event"]["date"] == "2027-01-15" and embedded["event"]["time"] == "09:05"
    with pytest.raises(ValueError):
        model.build_minutes({"title": "T", "date": "15/01/2027"})
    with pytest.raises(ValueError):
        model.build_minutes({"title": "T", "date": "2027-02-30"})
    with pytest.raises(ValueError):
        model.build_minutes({"title": "T", "time": "25:99"})
    with pytest.raises(model.MinutesError) as excinfo:
        model.build_minutes({"title": "   "})
    assert excinfo.value.reason == "invalid_input"


def test_build_sample_spec_end_to_end(sample_spec, built_minutes):
    assert built_minutes["schema"] == "eva.minutes/1"
    assert built_minutes["title"] == "Q1 Launch Sync"
    assert built_minutes["event"]["when"] == "2027-01-15 14:00–15:00 UTC"
    assert built_minutes["event"]["location"] == "Room 4" and built_minutes["event"]["service"] == "Zoom"
    assert built_minutes["summary_source"] == "provided"
    assert "launch checklist" in built_minutes["summary"]
    assert built_minutes["counts"] == {
        "attendees": 3, "agenda": 2, "decisions": 1, "actions": 2, "risks": 1,
        "questions": 1, "next_steps": 1, "timeline": 3,
    }
    assert [a["name"] for a in built_minutes["attendees"]] == ["Alice Smith", "Bob Jones", "Priya Nair"]
    assert built_minutes["attendees"][0]["email"] == "alice@example.com"
    assert built_minutes["attendees"][0]["source"] == "both" and built_minutes["attendees"][0]["turns"] == 2
    assert built_minutes["attendees"][2]["role"] is None
    assert built_minutes["decisions"][0]["id"] == "D1"
    assert built_minutes["actions"][0]["id"] == "A1"
    assert built_minutes["actions"][1] == {
        "id": "A2", "action": "Brief the sales team", "owner": "Bob Jones",
        "due": "2027-02-20", "status": "open",
    }
    assert built_minutes["risks"][0]["id"] == "R1"
    assert built_minutes["questions"][0]["id"] == "Q1"
    assert built_minutes["next_steps_source"] == "provided"
    assert built_minutes["timeline"][0]["timestamp"] == "00:00:05"
    assert built_minutes["timeline"][0]["seconds"] == 5
    assert built_minutes["discussion"]["has_timestamps"] is True
    assert built_minutes["generated_at"] == "2027-01-01T03:00:00Z"
    assert built_minutes["warnings"] == []


def test_build_derives_summary_next_steps_and_warnings():
    model = submodule("model")
    minutes = model.build_minutes(
        {
            "title": "Ad hoc",
            "actions": [{"action": "Do a thing", "status": "open"}, {"action": "Done thing", "status": "done"}],
        }
    )
    assert minutes["summary_source"] == "derived"
    assert minutes["summary"].startswith("Ad hoc: 0 attendee(s), 0 decision(s), 2 action item(s)")
    assert minutes["next_steps_source"] == "derived_from_actions"
    assert [step["step"] for step in minutes["next_steps"]] == ["Do a thing"]
    assert any("Summary was derived" in w for w in minutes["warnings"])
    assert any("2 action item(s) have no due date" in w for w in minutes["warnings"])
    assert any("2 action item(s) have no owner" in w for w in minutes["warnings"])


def test_build_raw_notes_and_no_content_warnings():
    model = submodule("model")
    notes = model.build_minutes({"title": "Notes only", "notes": fixture_text("sample_notes.txt")})
    assert notes["timeline"] == []
    assert notes["discussion"]["kind"] == "notes"
    assert "budget was approved" in notes["discussion"]["notes"]
    assert notes["summary_source"] == "derived"
    empty = model.build_minutes({"title": "Empty"})
    assert empty["summary"] == "Empty: 0 attendee(s), 0 decision(s), 0 action item(s), 0 risk(s), 0 open question(s). No source text was supplied."
    assert any("No transcript" in w for w in empty["warnings"])


# ── through the tool boundary ────────────────────────────────────────────────


def test_tool_minutes_build_returns_minutes_and_markdown(make_host, sample_spec):
    host = make_host()
    with host:
        result = host.call_tool("minutes_build", sample_spec)
    assert isinstance(result, dict)
    assert result["title"] == "Q1 Launch Sync"
    assert result["minutes"]["schema"] == "eva.minutes/1"
    markdown = result["markdown"]
    for heading in (
        "# Q1 Launch Sync", "## Attendees", "## Summary", "## Agenda", "## Decisions",
        "## Action items", "## Risks", "## Open questions", "## Next steps", "## Timeline",
    ):
        assert heading in markdown
    assert "| A1 | Finalise launch checklist | Priya Nair | 2027-02-14 | open |" in markdown
    assert "- `00:00:05` **Alice Smith:**" in markdown
    assert "Not legal advice" in result["disclosure"]


def test_tool_minutes_build_accepts_json_and_yaml_string_fields(make_host):
    host = make_host()
    with host:
        result = host.call_tool(
            "minutes_build",
            {
                "title": "Wrapped YAML",
                "agenda": "agenda:\n  - item: One\n",
                "decisions": '{"decisions": [{"decision": "Go"}]}',
                "actions": "actions:\n  - action: Do it\n    owner: Ann\n    due: 2027-02-02\n",
                "transcript": "Ann: We should go.\nBob: Agreed.",
            },
        )
    assert isinstance(result, dict)
    assert result["counts"]["agenda"] == 1
    assert result["counts"]["decisions"] == 1
    assert result["counts"]["actions"] == 1
    assert result["minutes"]["discussion"]["has_timestamps"] is False
    assert "## Discussion" in result["markdown"]
    assert "- **Ann:** We should go." in result["markdown"]


def test_tool_minutes_build_errors_and_schema_enforcement(make_host):
    host = make_host()
    with host:
        bad_date = host.call_tool("minutes_build", {"title": "T", "date": "not-a-date"})
        bad_json = host.call_tool("minutes_build", {"title": "T", "decisions": "[unclosed"})
        missing_title = None
        with pytest.raises(ArgumentError):
            host.call_tool("minutes_build", {"date": "2027-01-01"})
        with pytest.raises(ArgumentError):
            host.call_tool("minutes_build", {"title": "T", "surprise": 1})
    assert isinstance(bad_date, ToolError) and bad_date.details["reason"] == "invalid_arguments"
    assert isinstance(bad_json, ToolError) and bad_json.details["reason"] == "invalid_input"
    assert missing_title is None
