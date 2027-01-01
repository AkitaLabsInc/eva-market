"""Offline parser tests: Android + iOS fixtures, edge cases, errors."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from conftest import fixture_text, submodule


def _parser():
    return submodule("parser")


def _error():
    return submodule("errors").WhatsAppError


def test_android_fixture_parses_all_messages():
    parser = _parser()
    parsed = parser.parse_export_text(fixture_text("android_chat.txt"))

    assert parsed["format"] == "android"
    assert parsed["date_order"] == "mdy"
    assert parsed["timezone"] == "UTC"
    assert parsed["message_count"] == 16
    assert parsed["total_messages"] == 16
    assert parsed["truncated"] is False
    assert parsed["warnings"] == []
    assert parsed["counts"] == {
        "total": 16, "text": 9, "media": 3, "system": 3, "deleted": 1, "edited": 1,
    }
    assert parsed["participants"] == ["Alice", "Bob", "Carol"]
    assert parsed["participant_counts"] == {"Alice": 6, "Bob": 5, "Carol": 2}
    assert parsed["date_range"]["first"] == "2026-12-31T21:15:00+00:00"
    assert parsed["date_range"]["last"] == "2027-01-01T08:07:00+00:00"
    assert parsed["date_range"]["first_date"] == "2026-12-31"
    assert parsed["date_range"]["last_date"] == "2027-01-01"

    messages = parsed["messages"]
    assert [m["index"] for m in messages] == list(range(1, 17))
    assert [m["type"] for m in messages] == [
        "system", "system", "text", "text", "text", "media", "media", "media",
        "text", "deleted", "text", "text", "text", "text", "text", "system",
    ]
    first = messages[0]
    assert first["sender"] is None
    assert first["text"].startswith("Messages and calls are end-to-end encrypted.")
    assert first["iso"] == "2026-12-31T21:15:00+00:00"
    assert first["ts"] == int(datetime(2026, 12, 31, 21, 15, tzinfo=timezone.utc).timestamp())
    assert messages[1]["text"] == 'Alice created group "Launch Team"'
    assert messages[-1]["text"] == 'Alice changed the subject to "Launch Team — Q1"'
    alice = messages[2]
    assert alice["sender"] == "Alice"
    assert alice["text"] == "Hey team, quick sync on the launch plan."
    assert alice["date"] == "2026-12-31"
    assert alice["time"] == "21:16"
    assert alice["iso"] == "2026-12-31T21:16:00+00:00"


def test_android_message_details_multiline_media_deleted_edited():
    parsed = _parser().parse_export_text(fixture_text("android_chat.txt"))
    by_index = {m["index"]: m for m in parsed["messages"]}

    multiline = by_index[4]
    assert multiline["type"] == "text"
    assert multiline["sender"] == "Alice"
    assert multiline["text"] == "Agenda:\n1. Pricing page\n2. Partner emails\n3. Launch date"

    colon_text = by_index[9]
    assert colon_text["sender"] == "Bob"
    assert colon_text["text"] == "Here is the draft: https://example.com/draft: v2"

    omitted = by_index[6]
    assert omitted["type"] == "media"
    assert omitted["media"] == "media"
    assert omitted["text"] == ""
    assert omitted["attachments"] == []

    file_attached = by_index[7]
    assert file_attached["type"] == "media"
    assert file_attached["media"] == "image"
    assert file_attached["text"] == ""
    assert file_attached["attachments"] == ["IMG-20261231-WA0001.jpg"]

    image_omitted = by_index[8]
    assert image_omitted["type"] == "media"
    assert image_omitted["media"] == "image"

    deleted = by_index[10]
    assert deleted["type"] == "deleted"
    assert deleted["sender"] == "Carol"
    assert deleted["text"] == ""

    edited = by_index[11]
    assert edited["type"] == "text"
    assert edited["edited"] is True
    assert edited["text"] == "Launch is set for 1/15/27."
    assert "<This message was edited>" not in edited["text"]

    assert by_index[3]["edited"] is False
    assert by_index[12]["edited"] is False


def test_ios_fixture_parses_all_messages():
    parsed = _parser().parse_export_text(fixture_text("ios_chat.txt"))

    assert parsed["format"] == "ios"
    assert parsed["date_order"] == "mdy"
    assert parsed["message_count"] == 15
    assert parsed["total_messages"] == 15
    assert parsed["truncated"] is False
    assert parsed["warnings"] == []
    assert parsed["counts"] == {
        "total": 15, "text": 6, "media": 6, "system": 2, "deleted": 1, "edited": 1,
    }
    assert parsed["participants"] == ["Alice", "Bob", "Carol"]
    assert parsed["participant_counts"] == {"Alice": 5, "Bob": 5, "Carol": 3}
    assert parsed["date_range"]["first"] == "2026-12-31T21:15:30+00:00"
    assert parsed["date_range"]["last"] == "2027-01-01T09:05:00+00:00"

    for message in parsed["messages"]:
        assert "\u200e" not in (message["text"] or "")
        assert message["sender"] is None or "\u200e" not in message["sender"]
        assert "\u202f" not in (message["text"] or "")

    by_index = {m["index"]: m for m in parsed["messages"]}
    assert by_index[1]["type"] == "system"
    assert by_index[1]["text"].startswith("Messages and calls are end-to-end encrypted.")
    assert by_index[2]["type"] == "system"
    assert by_index[2]["text"] == 'Alice created group "Design Review"'

    caption_media = by_index[5]
    assert caption_media["type"] == "media"
    assert caption_media["media"] == "image"
    assert caption_media["text"] == "First pass attached."
    assert caption_media["attachments"] == ["00000012-PHOTO-2026-12-31-21-16-50.jpg"]

    video = by_index[6]
    assert video["type"] == "media"
    assert video["media"] == "video"
    assert video["text"] == ""
    assert video["attachments"] == ["00000013-VID-2026-12-31-21-17-10.mp4"]

    assert by_index[8]["type"] == "deleted"
    assert by_index[8]["sender"] == "Carol"

    edited = by_index[9]
    assert edited["edited"] is True
    assert edited["text"] == "Fixed the spacing, updated the draft."

    sticker = by_index[10]
    assert sticker["type"] == "media"
    assert sticker["media"] == "sticker"

    recap = by_index[11]
    assert recap["text"] == "Quick recap:\n- header now aligns\n- CTA is green"

    photo = by_index[12]
    assert photo["type"] == "media"
    assert photo["media"] == "image"
    assert photo["attachments"] == []

    assert by_index[13]["attachments"] == ["00000014-PHOTO-2026-12-31-21-20-00.jpg"]
    assert by_index[14]["attachments"] == ["00000015-PHOTO-2026-12-31-21-20-05.jpg"]

    last = by_index[15]
    assert last["sender"] == "Alice"
    assert last["iso"] == "2027-01-01T09:05:00+00:00"
    assert last["time"] == "09:05"
    assert last["date"] == "2027-01-01"


def test_ios_eu_fixture_day_first_24h():
    parsed = _parser().parse_export_text(fixture_text("ios_eu_24h.txt"))

    assert parsed["format"] == "ios"
    assert parsed["date_order"] == "dmy"
    assert parsed["message_count"] == 4
    assert parsed["warnings"] == []
    assert parsed["counts"] == {
        "total": 4, "text": 3, "media": 0, "system": 1, "deleted": 0, "edited": 0,
    }
    assert parsed["participants"] == ["Luca", "Marta"]
    assert parsed["participant_counts"] == {"Luca": 2, "Marta": 1}
    first = parsed["messages"][0]
    assert first["iso"] == "2026-12-31T21:15:05+00:00"
    assert first["sender"] == "Marta"
    assert first["text"] == "¿Confirmamos la reserva?"
    system = parsed["messages"][2]
    assert system["type"] == "system"
    assert system["sender"] is None
    assert system["text"] == "Marta añadió a Luca"
    assert "\u200e" not in system["text"]


def test_ambiguous_dates_default_month_first_with_warning():
    parser = _parser()
    text = "1/2/27, 10:00 AM - Alice: A\n1/3/27, 10:00 AM - Alice: B\n"
    parsed = parser.parse_export_text(text)
    assert parsed["date_order"] == "mdy"
    assert [m["date"] for m in parsed["messages"]] == ["2027-01-02", "2027-01-03"]
    assert any("ambiguous" in warning.lower() for warning in parsed["warnings"])

    forced = parser.parse_export_text(text, date_order="dmy")
    assert forced["date_order"] == "dmy"
    assert [m["date"] for m in forced["messages"]] == ["2027-02-01", "2027-03-01"]
    assert not any("ambiguous" in warning.lower() for warning in forced["warnings"])


def test_conflicting_date_order_warns_and_uses_month_first():
    text = "25/12/26, 10:00 - Alice: A\n12/25/26, 10:00 - Bob: B\n"
    parsed = _parser().parse_export_text(text)
    assert parsed["date_order"] == "mdy"
    assert any("conflicting" in warning.lower() for warning in parsed["warnings"])
    # 25/12 cannot be month-first, so both lines fail validation and are reported.
    assert parsed["message_count"] == 1
    assert any("invalid date" in warning.lower() for warning in parsed["warnings"])


def test_timezone_attaches_configured_offset_and_rejects_unknown():
    parser = _parser()
    parsed = parser.parse_export_text(fixture_text("android_chat.txt"), timezone_name="America/New_York")
    first = parsed["messages"][0]
    assert first["iso"] == "2026-12-31T21:15:00-05:00"
    assert first["date"] == "2026-12-31"
    assert first["ts"] == int(datetime(2027, 1, 1, 2, 15, tzinfo=timezone.utc).timestamp())
    assert parsed["timezone"] == "America/New_York"

    with pytest.raises(_error()) as excinfo:
        parser.parse_export_text(fixture_text("android_chat.txt"), timezone_name="Mars/Olympus")
    assert excinfo.value.reason == "invalid_timezone"


def test_24h_ampm_variants_and_date_separators():
    parser = _parser()
    text = (
        "14/3/26, 9:41 a. m. - Alice: Spanish-style morning\n"
        "14/3/26, 12:00 AM - Alice: midnight\n"
        "14/3/26, 12:30 PM - Alice: noon\n"
        "14/3/26, 00:05 - Alice: late\n"
        "14.03.2026 à 23:59 - Alice: dotted\n"
    )
    parsed = parser.parse_export_text(text)
    assert parsed["date_order"] == "dmy"
    assert [m["date"] for m in parsed["messages"]] == ["2026-03-14"] * 5
    assert [m["time"] for m in parsed["messages"]] == ["09:41", "00:00", "12:30", "00:05", "23:59"]
    assert parsed["messages"][0]["text"] == "Spanish-style morning"

    narrow = "12/31/26, 9:15\u202fPM - Alice: narrow no-break space\n"
    parsed_narrow = parser.parse_export_text(narrow)
    assert parsed_narrow["messages"][0]["time"] == "21:15"
    assert parsed_narrow["messages"][0]["text"] == "narrow no-break space"

    iso_date = "2026-12-31, 09:15 - Alice: iso date\n"
    parsed_iso = parser.parse_export_text(iso_date)
    assert parsed_iso["messages"][0]["date"] == "2026-12-31"
    assert parsed_iso["messages"][0]["time"] == "09:15"

    german = (
        "14.03.26, 9:41 vorm. - Alice: früh\n"
        "14.03.26, 9:42 nachm. - Alice: spät\n"
    )
    parsed_german = parser.parse_export_text(german)
    assert [m["time"] for m in parsed_german["messages"]] == ["09:41", "21:42"]


def test_deleted_edited_and_system_variants():
    parser = _parser()
    text = (
        "1/2/27, 10:00 AM - Alice: You deleted this message\n"
        "1/2/27, 10:01 AM - Alice: text (edited)\n"
        "1/2/27, 10:02 AM - Bob: Hello? No. <This message was edited>\n"
        '1/2/27, 10:03 AM - Alice changed the subject to "Q3: launch"\n'
        "1/2/27, 10:04 AM - Bob: bye\n"
    )
    parsed = parser.parse_export_text(text)
    messages = parsed["messages"]
    assert messages[0]["type"] == "deleted"
    assert messages[0]["sender"] == "Alice"
    assert messages[0]["text"] == ""
    assert messages[1]["type"] == "text"
    assert messages[1]["edited"] is True
    assert messages[1]["text"] == "text"
    assert messages[2]["edited"] is True
    assert messages[2]["text"] == "Hello? No."
    assert messages[3]["type"] == "system"
    assert messages[3]["sender"] is None
    assert messages[3]["text"] == 'Alice changed the subject to "Q3: launch"'
    assert messages[4]["type"] == "text"
    assert messages[4]["sender"] == "Bob"


def test_media_placeholders_and_captions():
    parser = _parser()
    text = (
        "1/2/27, 10:00 AM - Alice: <Media omitted>\n"
        "1/2/27, 10:01 AM - Alice: video omitted\n"
        "1/2/27, 10:02 AM - Alice: document omitted\n"
        "1/2/27, 10:03 AM - Alice: See attached\nimage omitted\n"
        "1/2/27, 10:04 AM - Alice: <attached: 00000001-PHOTO-2026-01-02-10-04-00.jpg>\n"
        "1/2/27, 10:05 AM - Alice: 2 photos <attached: 00000002-PHOTO-2026-01-02-10-05-01.jpg> "
        "<attached: 00000003-PHOTO-2026-01-02-10-05-02.jpg>\n"
        "1/2/27, 10:06 AM - Alice: Look at this\nIMG-20260102-WA0001.jpg (file attached)\n"
        "1/2/27, 10:07 AM - Alice: [Location]\n"
    )
    parsed = parser.parse_export_text(text)
    messages = parsed["messages"]
    assert [(m["type"], m["media"], m["text"]) for m in messages] == [
        ("media", "media", ""),
        ("media", "video", ""),
        ("media", "document", ""),
        ("media", "image", "See attached"),
        ("media", "image", ""),
        ("media", "image", "2 photos"),
        ("media", "image", "Look at this"),
        ("media", "location", ""),
    ]
    assert messages[4]["attachments"] == ["00000001-PHOTO-2026-01-02-10-04-00.jpg"]
    assert messages[5]["attachments"] == [
        "00000002-PHOTO-2026-01-02-10-05-01.jpg",
        "00000003-PHOTO-2026-01-02-10-05-02.jpg",
    ]
    assert messages[6]["attachments"] == ["IMG-20260102-WA0001.jpg"]


def test_empty_text_sender_is_a_text_message():
    parsed = _parser().parse_export_text(
        "1/2/27, 10:00 AM - Alice: \n1/2/27, 10:01 AM - Bob: hi\n"
    )
    first = parsed["messages"][0]
    assert first["type"] == "text"
    assert first["sender"] == "Alice"
    assert first["text"] == ""


def test_preamble_and_invalid_timestamp_are_reported():
    parser = _parser()
    parsed = parser.parse_export_text(
        "Some preamble\nmore preamble\n1/2/27, 10:00 AM - Alice: hi\n"
    )
    assert parsed["preamble"] == "Some preamble\nmore preamble"
    assert parsed["message_count"] == 1
    assert any("Skipped 2 line(s)" in warning for warning in parsed["warnings"])

    invalid = parser.parse_export_text(
        "31/02/2026, 10:00 - Alice: bad\n1/3/27, 10:00 - Alice: good\n", date_order="dmy"
    )
    assert invalid["message_count"] == 1
    assert invalid["messages"][0]["text"] == "good"
    assert any("invalid date" in warning.lower() for warning in invalid["warnings"])
    assert "31/02/2026" in (invalid["preamble"] or "")


def test_empty_unparseable_forced_format_and_argument_errors():
    parser = _parser()
    error = _error()

    with pytest.raises(error) as excinfo:
        parser.parse_export_text("   \n\n")
    assert excinfo.value.reason == "empty_file"

    with pytest.raises(error) as excinfo:
        parser.parse_export_text("just some text\nno headers here\n")
    assert excinfo.value.reason == "unparseable"

    with pytest.raises(error) as excinfo:
        parser.parse_export_text(fixture_text("android_chat.txt"), format="ios")
    assert excinfo.value.reason == "unparseable"

    with pytest.raises(error) as excinfo:
        parser.parse_export_text(fixture_text("android_chat.txt"), date_order="ymd")
    assert excinfo.value.reason == "invalid_arguments"

    with pytest.raises(error) as excinfo:
        parser.parse_export_text(None)  # type: ignore[arg-type]
    assert excinfo.value.reason == "invalid_arguments"


def test_max_messages_truncates_and_recomputes_summary():
    parser = _parser()
    text = fixture_text("android_chat.txt")
    parsed = parser.parse_export_text(text, max_messages=5)
    assert parsed["message_count"] == 5
    assert parsed["total_messages"] == 16
    assert parsed["truncated"] is True
    assert parsed["counts"] == {
        "total": 5, "text": 3, "media": 0, "system": 2, "deleted": 0, "edited": 0,
    }
    assert parsed["participants"] == ["Alice", "Bob"]
    assert parsed["participant_counts"] == {"Alice": 2, "Bob": 1}
    assert parsed["date_range"]["first"] == "2026-12-31T21:15:00+00:00"
    assert parsed["date_range"]["last"] == "2026-12-31T21:17:00+00:00"
    assert any("Truncated to the first 5" in warning for warning in parsed["warnings"])

    untouched = parser.parse_export_text(text, max_messages=100)
    assert untouched["message_count"] == 16
    assert untouched["truncated"] is False
    assert untouched["warnings"] == []

    with pytest.raises(_error()) as excinfo:
        parser.parse_export_text(text, max_messages=0)
    assert excinfo.value.reason == "invalid_arguments"


def test_bom_crlf_and_ios_bidi_marks():
    parser = _parser()
    text = "\ufeff1/2/27, 10:00 AM - Alice: hi\r\n1/2/27, 10:01 AM - Bob: yo\r\n"
    parsed = parser.parse_export_text(text)
    assert [m["text"] for m in parsed["messages"]] == ["hi", "yo"]
    assert "\r" not in parsed["messages"][0]["text"]

    ios = (
        "[12/31/26, 9:15:30\u202fPM]\u200e Messages and calls are end-to-end encrypted.\n"
        "[12/31/26, 9:16:00\u202fPM] Alice: hi\n"
    )
    parsed_ios = parser.parse_export_text(ios)
    assert parsed_ios["format"] == "ios"
    assert parsed_ios["messages"][0]["type"] == "system"
    assert parsed_ios["messages"][0]["text"] == "Messages and calls are end-to-end encrypted."
    assert parsed_ios["messages"][1]["sender"] == "Alice"
    assert parsed_ios["messages"][1]["time"] == "21:16"


def test_format_auto_prefers_the_layout_with_more_headers():
    parser = _parser()
    # A stray Android-shaped line inside an iOS export does not flip detection.
    text = (
        "[12/31/26, 9:15:00 PM] Alice: one\n"
        "[12/31/26, 9:16:00 PM] Bob: two\n"
    )
    parsed = parser.parse_export_text(text)
    assert parsed["format"] == "ios"
    assert parsed["warnings"] == []