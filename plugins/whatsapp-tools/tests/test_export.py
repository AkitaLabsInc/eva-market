"""Offline export tests: day grouping, windows, Markdown/JSON shape, minutes compatibility."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from conftest import fixture_path, fixture_text, submodule

GENERATED_AT = "2027-01-01T00:00:00Z"


def _parser():
    return submodule("parser")


def _exporter():
    return submodule("exporter")


def _error():
    return submodule("errors").WhatsAppError


def _parsed(name: str) -> dict:
    parsed = _parser().parse_export_text(fixture_text(name))
    path = fixture_path(name)
    return {"path": str(path), "file_name": path.name, **parsed}


def test_android_export_document_shape():
    exporter = _exporter()
    doc = exporter.build_export_document(parsed=_parsed("android_chat.txt"), generated_at=GENERATED_AT)

    assert doc["schema"] == "eva.whatsapp-export/1"
    assert doc["generated_at"] == GENERATED_AT
    assert doc["source"]["file_name"] == "android_chat.txt"
    assert doc["source"]["format"] == "android"
    assert doc["source"]["date_order"] == "mdy"
    assert doc["source"]["participants"] == ["Alice", "Bob", "Carol"]
    assert doc["source"]["participant_counts"] == {"Alice": 6, "Bob": 5, "Carol": 2}
    assert doc["window"] == {
        "since": None,
        "until": None,
        "first": "2026-12-31T21:15:00+00:00",
        "last": "2027-01-01T08:07:00+00:00",
    }
    assert doc["timezone"] == "UTC"
    assert doc["message_count"] == 16
    assert doc["authored_count"] == 13
    assert doc["system_count"] == 3
    assert doc["matched_count"] == 16
    assert doc["total_in_file"] == 16
    assert doc["truncated"] is False
    assert doc["warnings"] == []

    assert len(doc["events"]) == 16
    assert set(doc["events"][0]) == {
        "index", "ts", "iso", "date", "time", "sender", "text", "type",
        "media", "attachments", "edited",
    }
    first = doc["events"][0]
    assert first["index"] == 1
    assert first["type"] == "system"
    assert first["sender"] is None
    assert first["media"] is None
    assert first["attachments"] == []
    media_event = doc["events"][5]
    assert media_event["index"] == 6
    assert media_event["type"] == "media"
    assert media_event["media"] == "media"
    assert media_event["text"] == ""
    edited_event = doc["events"][10]
    assert edited_event["edited"] is True
    assert edited_event["type"] == "text"

    assert [(day["date"], day["weekday"], day["message_count"], day["authored_count"]) for day in doc["days"]] == [
        ("2026-12-31", "Thursday", 13, 11),
        ("2027-01-01", "Friday", 3, 2),
    ]
    assert [event["index"] for event in doc["days"][0]["messages"]] == list(range(1, 14))
    assert [event["index"] for event in doc["days"][1]["messages"]] == [14, 15, 16]


def test_android_markdown_shape_and_system_notices_omitted():
    exporter = _exporter()
    doc = exporter.build_export_document(parsed=_parsed("android_chat.txt"), generated_at=GENERATED_AT)
    markdown = exporter.render_markdown(doc)

    assert markdown.startswith("# WhatsApp export — android_chat.txt\n")
    assert "- **Source** — `android_chat.txt` (Android export)" in markdown
    assert "- **Participants** — Alice (6), Bob (5), Carol (2)" in markdown
    assert "- **Messages** — 13 authored, 3 system notice(s) (system notices are in the JSON only)" in markdown
    assert "- **Window** — 2026-12-31 → 2027-01-01" in markdown
    assert "- **Timezone** — UTC" in markdown
    assert "- **Exported** — 2027-01-01" in markdown
    assert "## 2026-12-31 (Thursday)" in markdown
    assert "## 2027-01-01 (Friday)" in markdown
    assert "**Alice** (21:16): Hey team, quick sync on the launch plan." in markdown
    assert "**Alice** (21:16): Agenda:\n1. Pricing page\n2. Partner emails\n3. Launch date" in markdown
    assert "**Bob** (21:17): Sounds good. I'll take the pricing page." in markdown
    assert "**Bob** (21:18): [media omitted]" in markdown
    assert "**Alice** (21:19): [image omitted]" in markdown
    assert "**Carol** (21:20): [image omitted]" in markdown
    assert "**Bob** (21:21): Here is the draft: https://example.com/draft: v2" in markdown
    assert "**Carol** (21:22): [deleted message]" in markdown
    assert "**Alice** (21:23): Launch is set for 1/15/27." in markdown
    assert "**Alice** (21:24): Keep this between us please." in markdown
    assert "**Bob** (23:59): Late night check-in" in markdown
    assert "**Alice** (08:05): Happy new year! Let's regroup Monday." in markdown
    assert "**Bob** (08:06): Works for me." in markdown

    # System notices live in the JSON only; edited tags are stripped.
    assert "Messages and calls are end-to-end encrypted" not in markdown
    assert "Alice created group" not in markdown
    assert "changed the subject" not in markdown
    assert "<This message was edited>" not in markdown
    assert "**System**" not in markdown
    assert markdown.endswith("\n")


def test_ios_markdown_media_captions_and_deleted():
    exporter = _exporter()
    doc = exporter.build_export_document(parsed=_parsed("ios_chat.txt"), generated_at=GENERATED_AT)
    markdown = exporter.render_markdown(doc)

    assert "# WhatsApp export — ios_chat.txt" in markdown
    assert "(iOS export)" in markdown
    assert "**Bob** (21:16): First pass attached.\n[image omitted]" in markdown
    assert "**Carol** (21:17): [video omitted]" in markdown
    assert "**Alice** (21:18): Fixed the spacing, updated the draft." in markdown
    assert "**Bob** (21:18): [sticker omitted]" in markdown
    assert "**Alice** (21:19): Quick recap:\n- header now aligns\n- CTA is green" in markdown
    assert "**Carol** (21:19): [image omitted]" in markdown
    assert "**Bob** (21:20): [image omitted]" in markdown
    assert "**Carol** (21:18): [deleted message]" in markdown
    assert "## 2026-12-31 (Thursday)" in markdown
    assert "## 2027-01-01 (Friday)" in markdown
    assert "**Alice** (09:05): Happy new year, team." in markdown
    assert "\u200e" not in markdown
    assert "Messages and calls are end-to-end encrypted" not in markdown


def test_since_until_filters_inclusively():
    exporter = _exporter()
    parsed = _parsed("android_chat.txt")

    last_day = exporter.build_export_document(
        parsed=parsed, since="2027-01-01", until="2027-01-01", generated_at=GENERATED_AT
    )
    assert last_day["message_count"] == 3
    assert last_day["authored_count"] == 2
    assert last_day["system_count"] == 1
    assert last_day["matched_count"] == 3
    assert last_day["window"]["since"] == "2027-01-01"
    assert last_day["window"]["until"] == "2027-01-01"
    assert last_day["window"]["first"] == "2027-01-01T08:05:00+00:00"
    assert last_day["window"]["last"] == "2027-01-01T08:07:00+00:00"
    assert [day["date"] for day in last_day["days"]] == ["2027-01-01"]
    markdown = exporter.render_markdown(last_day)
    assert "## 2027-01-01 (Friday)" in markdown
    assert "## 2026-12-31" not in markdown
    assert "since 2027-01-01; until 2027-01-01" in markdown

    first_day = exporter.build_export_document(
        parsed=parsed, since="2026-12-31", until="2026-12-31", generated_at=GENERATED_AT
    )
    assert first_day["message_count"] == 13
    assert first_day["authored_count"] == 11
    assert first_day["system_count"] == 2
    assert [day["date"] for day in first_day["days"]] == ["2026-12-31"]
    markdown_first = exporter.render_markdown(first_day)
    assert "## 2026-12-31 (Thursday)" in markdown_first
    assert "## 2027-01-01" not in markdown_first

    empty = exporter.build_export_document(parsed=parsed, since="2027-01-02", generated_at=GENERATED_AT)
    assert empty["message_count"] == 0
    assert empty["authored_count"] == 0
    assert empty["days"] == []
    assert empty["window"]["since"] == "2027-01-02"
    assert empty["window"]["first"] is None
    assert "No messages in this window." in exporter.render_markdown(empty)


def test_invalid_dates_and_reversed_window_raise():
    exporter = _exporter()
    error = _error()
    parsed = _parsed("android_chat.txt")

    with pytest.raises(error) as excinfo:
        exporter.build_export_document(parsed=parsed, since="2027-1-1")
    assert excinfo.value.reason == "invalid_date"
    with pytest.raises(error) as excinfo:
        exporter.build_export_document(parsed=parsed, until="2027-02-30")
    assert excinfo.value.reason == "invalid_date"
    with pytest.raises(error) as excinfo:
        exporter.build_export_document(parsed=parsed, since="2027-01-02", until="2027-01-01")
    assert excinfo.value.reason == "invalid_arguments"


def test_export_max_messages_caps_after_window_filter():
    exporter = _exporter()
    parsed = _parsed("android_chat.txt")

    capped = exporter.build_export_document(
        parsed=parsed, max_messages=5, generated_at=GENERATED_AT
    )
    assert capped["message_count"] == 5
    assert capped["authored_count"] == 3
    assert capped["matched_count"] == 16
    assert capped["truncated"] is True
    assert len(capped["events"]) == 5
    assert [day["date"] for day in capped["days"]] == ["2026-12-31"]
    assert capped["days"][0]["message_count"] == 5
    assert any("Export truncated at 5 of 16" in warning for warning in capped["warnings"])
    markdown = exporter.render_markdown(capped)
    assert "- **Truncated** — yes" in markdown
    assert "- **Warning** — Export truncated at 5 of 16" in markdown

    # Filtering happens before the cap: the last day has 3 events, so max 2 keeps 2 of them.
    windowed = exporter.build_export_document(
        parsed=parsed, since="2027-01-01", max_messages=2, generated_at=GENERATED_AT
    )
    assert windowed["matched_count"] == 3
    assert windowed["message_count"] == 2
    assert windowed["truncated"] is True
    assert [event["index"] for event in windowed["events"]] == [1, 2]
    assert windowed["window"]["first"] == "2027-01-01T08:05:00+00:00"
    assert windowed["window"]["last"] == "2027-01-01T08:06:00+00:00"


def _load_minutes_textparse():
    path = Path(__file__).resolve().parents[2] / "minutes" / "textparse.py"
    if not path.exists():
        pytest.skip("minutes plugin textparse.py is not present beside this plugin")
    spec = importlib.util.spec_from_file_location("whatsapp_tools_test_minutes_textparse", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_markdown_feeds_minutes_chat_log_parser():
    exporter = _exporter()
    textparse = _load_minutes_textparse()
    doc = exporter.build_export_document(parsed=_parsed("android_chat.txt"), generated_at=GENERATED_AT)
    parsed_turns = textparse.parse_discussion_text(exporter.render_markdown(doc), "chat_log")

    speaker_turns = [turn for turn in parsed_turns["turns"] if turn["speaker"]]
    assert len(speaker_turns) == 13
    assert {turn["speaker"] for turn in speaker_turns} == {"Alice", "Bob", "Carol"}
    assert all("**" not in turn["speaker"] for turn in speaker_turns)
    assert speaker_turns[0]["speaker"] == "Alice"
    assert speaker_turns[0]["timestamp"] == "21:16"
    assert speaker_turns[0]["text"] == "Hey team, quick sync on the launch plan."
    agenda = next(turn for turn in speaker_turns if turn["text"].startswith("Agenda:"))
    assert agenda["speaker"] == "Alice"
    assert "3. Launch date" in agenda["text"]
    assert parsed_turns["has_timestamps"] is True
    assert all(turn["timestamp"] for turn in speaker_turns)


def test_markdown_for_ios_feeds_minutes_chat_log_parser():
    exporter = _exporter()
    textparse = _load_minutes_textparse()
    doc = exporter.build_export_document(parsed=_parsed("ios_chat.txt"), generated_at=GENERATED_AT)
    parsed_turns = textparse.parse_discussion_text(exporter.render_markdown(doc), "chat_log")
    speaker_turns = [turn for turn in parsed_turns["turns"] if turn["speaker"]]
    assert len(speaker_turns) == 13
    assert {turn["speaker"] for turn in speaker_turns} == {"Alice", "Bob", "Carol"}
    bob_media = next(turn for turn in speaker_turns if turn["text"].startswith("First pass attached."))
    assert bob_media["speaker"] == "Bob"
    assert "[image omitted]" in bob_media["text"]