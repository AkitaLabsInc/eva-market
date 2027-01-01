"""Offline parser/detector tests for comms-digest (fixtures match sibling export shapes)."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest
from conftest import fixture_path, inbox_file, submodule


def _parsers():
    return submodule("parsers")


# ── slack-tools export JSON + Markdown ──────────────────────────────────────


def test_slack_export_json_shape(plugin_module):
    parsers = _parsers()
    parsed = parsers.parse_file(inbox_file("slack-general-export.json"))
    assert parsed["detected"] is True
    assert parsed["source"] == "slack" and parsed["parser"] == "slack-export-json"
    assert parsed["kind"] == "chat"
    assert parsed["title"] == "#general — Slack export"
    assert parsed["conversation"] == "#general"
    assert len(parsed["events"]) == 7
    assert sum(1 for event in parsed["events"] if event["system"]) == 1
    first = parsed["events"][0]
    assert parsers.iso_z(first["ts"]) == "2026-12-30T09:00:00Z"
    assert first["author"] == "Alice Chen"
    assert first["text"] == "Morning team! Quick sync on the **launch** checklist."
    assert first["thread_reply"] is False
    reply = parsed["events"][1]
    assert reply["author"] == "Bob Smith" and reply["thread_reply"] is True
    assert parsers.iso_z(reply["ts"]) == "2026-12-30T09:02:00Z"
    system = [event for event in parsed["events"] if event["system"]][0]
    assert system["author"] == "U0NEW00001"
    assert "has joined the channel" in system["text"]
    assert parsed["events"][-1]["author"] == "Bob Smith"
    assert parsers.iso_z(parsed["events"][-1]["ts"]) == "2026-12-31T11:45:00Z"
    assert parsed["actions"] == [] and parsed["meetings"] == []


def test_slack_export_markdown_shape(plugin_module):
    parsers = _parsers()
    parsed = parsers.parse_file(inbox_file("slack-general-export.md"))
    assert parsed["source"] == "slack" and parsed["parser"] == "slack-export-markdown"
    assert parsed["conversation"] == "#general"
    assert len(parsed["events"]) == 7
    assert sum(1 for event in parsed["events"] if event["system"]) == 1
    assert parsed["events"][0]["author"] == "Alice Chen"
    assert parsed["events"][0]["text"] == "Morning team! Quick sync on the **launch** checklist."
    reply = parsed["events"][1]
    assert reply["author"] == "Bob Smith" and reply["thread_reply"] is True
    assert reply["text"] == "Checklist is in the shared drive; I added owners."
    code_event = parsed["events"][3]
    assert 'print("ready")' in code_event["text"]


# ── teams-tools events JSON + Markdown ──────────────────────────────────────


def test_teams_events_json_shape(plugin_module):
    parsers = _parsers()
    parsed = parsers.parse_file(inbox_file("teams-general-events.json"))
    assert parsed["source"] == "teams" and parsed["parser"] == "teams-events-json"
    assert parsed["conversation"] == "Engineering / General"
    assert len(parsed["events"]) == 2
    assert parsed["events"][0]["author"] == "Bob Smith"
    assert parsed["events"][0]["text"] == "Kickoff notes for the migration."
    assert parsers.iso_z(parsed["events"][0]["ts"]) == "2026-12-31T08:30:00Z"
    assert parsed["events"][1]["author"] == "Alice Chen"
    assert parsed["events"][1]["text"] == "Deploy done & verified"


def test_teams_export_markdown_shape(plugin_module):
    parsers = _parsers()
    parsed = parsers.parse_file(inbox_file("teams-general-export.md"))
    assert parsed["source"] == "teams" and parsed["parser"] == "teams-export-markdown"
    assert parsed["conversation"] == "Engineering / General"
    assert len(parsed["events"]) == 2
    assert parsed["events"][0]["author"] == "Bob Smith"
    assert parsed["events"][1]["author"] == "Alice Chen"
    assert parsers.iso_z(parsed["events"][1]["ts"]) == "2026-12-31T15:04:00Z"


# ── telegram-tools events JSON ──────────────────────────────────────────────


def test_telegram_events_json_shape(plugin_module):
    parsers = _parsers()
    parsed = parsers.parse_file(inbox_file("telegram-export.json"))
    assert parsed["source"] == "telegram" and parsed["parser"] == "telegram-events-json"
    assert parsed["conversation"] == "Ops"
    assert len(parsed["events"]) == 2
    assert parsed["events"][0]["author"] == "alice"
    assert parsed["events"][0]["text"] == "On-call handoff: all quiet."
    assert parsers.iso_z(parsed["events"][0]["ts"]) == "2026-12-30T18:20:00Z"
    assert parsed["events"][1]["author"] == "bob"


# ── minutes JSON / Markdown ─────────────────────────────────────────────────


def test_minutes_json_raw_spec_shape(plugin_module):
    parsers = _parsers()
    parsed = parsers.parse_file(inbox_file("minutes-design-review-2026-12-31.json"))
    assert parsed["source"] == "minutes" and parsed["parser"] == "minutes-json"
    assert parsed["kind"] == "minutes"
    assert parsed["title"] == "Design Review"
    assert parsed["attendees"] == ["Dana Lee", "Sam Park"]
    assert len(parsed["actions"]) == 2
    action = parsed["actions"][0]
    assert action["action"] == "Update welcome screen copy"
    assert action["owner"] == "Sam Park" and action["due"] == "2027-01-05"
    assert action["status"] == "open" and action["meeting"] == "Design Review"
    assert action["meeting_date"] == "2026-12-31"
    assert parsed["actions"][1]["action"] == "Prototype the two-step signup"
    assert len(parsed["decisions"]) == 1
    decision = parsed["decisions"][0]
    assert decision["decision"] == "Simplify the welcome screen"
    assert decision["rationale"] == "Fewer choices up front" and decision["owner"] == "Dana Lee"
    assert len(parsed["events"]) == 2
    assert parsers.iso_z(parsed["events"][0]["ts"]) == "2026-12-31T09:30:00Z"
    assert parsed["events"][0]["author"] == "Dana Lee"
    assert parsed["events"][1]["author"] == "Sam Park"
    assert parsed["meetings"][0]["date"] == "2026-12-31"
    assert parsed["meetings"][0]["time"] == "09:30"


def test_minutes_json_build_result_wrapper_and_canonical_timeline(plugin_module):
    parsers = _parsers()
    data = {
        "minutes": {
            "schema": "eva.minutes/1",
            "title": "Client Sync",
            "event": {"date": "2026-12-31", "time": "14:00"},
            "attendees": [{"name": "Carol Danvers", "email": "carol@example.com"}],
            "actions": [
                {"id": "A1", "action": "Send the deck", "owner": "Carol Danvers", "due": "2027-01-03", "status": "open"},
                {"id": "A2", "action": "Book the room", "owner": "Carol Danvers", "due": "2026-12-29", "status": "done"},
            ],
            "decisions": [{"id": "D1", "decision": "Use the new pricing", "owner": "Carol Danvers"}],
            "timeline": [
                {"index": 1, "timestamp": "14:00", "speaker": "Carol Danvers", "text": "Welcome everyone."},
                {"index": 2, "timestamp": "14:05:30", "speaker": "Dan", "text": "Sounds good."},
            ],
        },
        "markdown": "# Client Sync\n",
        "counts": {"actions": 2},
    }
    parsed = parsers.parse_text(json.dumps(data), filename="client-sync.json", suffix=".json")
    assert parsed["source"] == "minutes" and parsed["parser"] == "minutes-json"
    assert parsed["title"] == "Client Sync"
    assert parsed["attendees"] == ["Carol Danvers"]
    assert len(parsed["actions"]) == 2 and len(parsed["decisions"]) == 1
    assert len(parsed["events"]) == 2
    assert parsers.iso_z(parsed["events"][0]["ts"]) == "2026-12-31T14:00:00Z"
    assert parsers.iso_z(parsed["events"][1]["ts"]) == "2026-12-31T14:05:30Z"
    assert parsed["meetings"][0]["time"] == "14:00"


def test_minutes_markdown_shape(plugin_module):
    parsers = _parsers()
    parsed = parsers.parse_file(inbox_file("minutes-design-review-2026-12-31.md"))
    assert parsed["source"] == "minutes" and parsed["parser"] == "minutes-markdown"
    assert parsed["title"] == "Design Review"
    assert parsed["attendees"] == ["Dana Lee", "Sam Park"]
    assert len(parsed["actions"]) == 2
    actions = {item["action"]: item for item in parsed["actions"]}
    assert actions["Update welcome screen copy"]["owner"] == "Sam Park"
    assert actions["Update welcome screen copy"]["due"] == "2027-01-05"
    assert actions["Prototype the two-step signup"]["owner"] == "Dana Lee"
    assert actions["Prototype the two-step signup"]["id"] == "A2"
    assert len(parsed["decisions"]) == 1
    decision = parsed["decisions"][0]
    assert decision["decision"] == "Simplify the welcome screen"
    assert decision["owner"] == "Dana Lee" and decision["rationale"] == "Fewer choices up front"
    assert len(parsed["events"]) == 2
    assert parsers.iso_z(parsed["events"][0]["ts"]) == "2026-12-31T09:30:00Z"
    assert parsed["events"][0]["author"] == "Dana Lee"
    assert parsed["events"][1]["text"] == "Agreed, two steps is enough."


# ── whatsapp-tools / irc / notes / generic ──────────────────────────────────


def test_whatsapp_tools_export_preserves_speakers_and_counts_each_event_once(plugin_module):
    # whatsapp-tools emits both a flat list and a day-grouped view of the same messages.
    events = [
        {"ts": 1798751100, "iso": "2026-12-31T21:05:00Z", "sender": "Pat", "text": "Ready?"},
        {"ts": 1798751280, "iso": "2026-12-31T21:08:00Z", "sender": "Maya", "text": "Yes"},
    ]
    data = {"schema": "eva.whatsapp-export/1", "events": events,
            "days": [{"date": "2026-12-31", "messages": events}]}
    parsed = _parsers().parse_text(json.dumps(data))
    assert (parsed["source"], parsed["parser"]) == ("whatsapp", "whatsapp-export-json")
    assert [event["author"] for event in parsed["events"]] == ["Pat", "Maya"]


def test_whatsapp_export_json_shape(plugin_module):
    parsers = _parsers()
    parsed = parsers.parse_file(inbox_file("whatsapp-launch-export.json"))
    assert parsed["source"] == "whatsapp" and parsed["parser"] == "whatsapp-export-json"
    assert parsed["conversation"] == "Launch War Room"
    assert len(parsed["events"]) == 3
    assert sum(1 for event in parsed["events"] if event["system"]) == 1
    assert parsed["events"][0]["author"] == "Priya Nair"
    assert parsers.iso_z(parsed["events"][0]["ts"]) == "2026-12-31T08:10:00Z"


def test_irc_export_json_shape(plugin_module):
    parsers = _parsers()
    parsed = parsers.parse_file(inbox_file("irc-ops-export.json"))
    assert parsed["source"] == "irc" and parsed["parser"] == "irc-export-json"
    assert parsed["conversation"] == "#ops"
    assert len(parsed["events"]) == 2
    assert parsed["events"][0]["author"] == "alice" and parsed["events"][0]["system"] is False
    assert parsed["events"][1]["system"] is True


def test_markdown_notes_with_dated_speaker_lines(plugin_module):
    parsers = _parsers()
    parsed = parsers.parse_file(inbox_file("notes-standup-2026-12-31.md"))
    assert parsed["source"] == "notes" and parsed["parser"] == "markdown-notes"
    assert parsed["kind"] == "notes" and parsed["title"] == "Standup notes"
    assert len(parsed["events"]) == 2
    assert parsed["events"][0]["author"] == "Alice Chen"
    assert parsed["events"][0]["text"] == "Blocked on vendor contract signature."
    assert parsers.iso_z(parsed["events"][0]["ts"]) == "2026-12-31T09:05:00Z"
    assert len(parsed["notes"]) == 1
    assert parsed["notes"][0]["text"] == "Reminder: ship the digest before noon."
    assert parsed["notes"][0]["date"] == "2026-12-31"


def test_markdown_notes_undated(plugin_module):
    parsers = _parsers()
    parsed = parsers.parse_file(inbox_file("notes-undated.md"))
    assert parsed["detected"] is True and parsed["kind"] == "notes"
    assert parsed["events"] == []
    assert [note["text"] for note in parsed["notes"]] == [
        "Call the accountant this week.",
        "Review pricing page copy.",
    ]
    assert all(note["date"] is None for note in parsed["notes"])


def test_generic_events_list_and_single_event_fields(plugin_module):
    parsers = _parsers()
    text = json.dumps(
        [
            {"timestamp": "2026-12-31T10:00:00Z", "sender": "Ada", "body": "hello"},
            {"timestamp": "2026-12-31T10:05:00Z", "sender": "Grace", "body": "hi"},
        ]
    )
    parsed = parsers.parse_text(text, filename="events.json", suffix=".json")
    assert parsed["detected"] is True
    assert parsed["parser"] == "events-json"
    assert len(parsed["events"]) == 2
    assert parsed["events"][0]["author"] == "Ada"
    assert parsed["events"][1]["text"] == "hi"


def test_unknown_and_broken_json_do_not_raise(plugin_module):
    parsers = _parsers()
    unknown = parsers.parse_file(inbox_file("unknown.json"))
    assert unknown["detected"] is False and unknown["error"] == "unrecognized_input"
    assert unknown["warnings"] and "Unrecognized JSON shape" in unknown["warnings"][0]
    broken = parsers.parse_file(inbox_file("broken.json"))
    assert broken["detected"] is False and broken["error"] == "invalid_json"
    assert broken["warnings"]


def test_missing_binary_and_too_large_files(plugin_module, tmp_path):
    parsers = _parsers()
    missing = parsers.parse_file(tmp_path / "nope.json")
    assert missing["detected"] is False and missing["error"] == "unreadable"
    binary = tmp_path / "blob.bin"
    binary.write_bytes(b"abc\x00def")
    parsed_binary = parsers.parse_file(binary)
    assert parsed_binary["error"] == "binary" and parsed_binary["events"] == []
    big = tmp_path / "big.md"
    big.write_text("x" * 50, encoding="utf-8")
    parsed_big = parsers.parse_file(big, max_bytes=10)
    assert parsed_big["error"] == "too_large"


# ── timestamp helpers and max_items cap ─────────────────────────────────────


def test_parse_ts_variants(plugin_module):
    parsers = _parsers()
    assert parsers.iso_z(parsers.parse_ts("1796115600.000100")) == "2026-12-01T09:00:00Z"
    assert parsers.iso_z(parsers.parse_ts(1798750800)) == "2026-12-31T21:00:00Z"
    assert parsers.iso_z(parsers.parse_ts(1798750800000)) == "2026-12-31T21:00:00Z"
    assert parsers.iso_z(parsers.parse_ts("2026-12-31T15:04:05Z")) == "2026-12-31T15:04:05Z"
    assert parsers.iso_z(parsers.parse_ts("2026-12-31 15:04")) == "2026-12-31T15:04:00Z"
    assert parsers.iso_z(parsers.parse_ts("2026-12-31")) == "2026-12-31T00:00:00Z"
    assert parsers.parse_ts("not a date") is None
    assert parsers.parse_ts(None) is None
    assert parsers.parse_ts(True) is None
    naive = datetime(2026, 12, 31, 9, 0)
    assert parsers.iso_z(parsers.parse_ts(naive)) == "2026-12-31T09:00:00Z"
    aware = datetime(2026, 12, 31, 10, 0, tzinfo=timezone.utc)
    assert parsers.iso_z(parsers.parse_ts(aware)) == "2026-12-31T10:00:00Z"


def test_max_items_keeps_most_recent_events_per_file(plugin_module):
    parsers = _parsers()
    parsed = parsers.parse_file(inbox_file("slack-general-export.json"), max_items=2)
    assert len(parsed["events"]) == 2
    assert parsers.iso_z(parsed["events"][0]["ts"]) == "2026-12-31T09:15:00Z"
    assert parsers.iso_z(parsed["events"][1]["ts"]) == "2026-12-31T11:45:00Z"
    assert parsed["truncated"] is True and parsed["omitted"] == 5
    assert any("max_items=2" in warning for warning in parsed["warnings"])


def test_parse_source_metadata(plugin_module):
    parsers = _parsers()
    meta = parsers.parse_source_metadata(inbox_file("minutes-design-review-2026-12-31.json"))
    assert meta["detected"] is True
    assert meta["parser"] == "minutes-json" and meta["events"] == 2
    assert meta["actions"] == 2 and meta["error"] is None