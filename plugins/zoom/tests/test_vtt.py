"""Offline tests for the WebVTT transcript cleaner."""

from __future__ import annotations

from conftest import fixture_text


def test_fixture_transcript_parses_into_speaker_turns(submodule):
    vtt = submodule("vtt")
    parsed = vtt.parse_vtt(fixture_text("transcript.vtt"))
    assert parsed["cue_count"] == 5
    assert parsed["turn_count"] == 4
    assert parsed["speakers"] == ["John Doe", "Jane Smith", "Guest Speaker"]
    assert parsed["speaker_count"] == 3
    assert parsed["duration_seconds"] == 27.0

    first = parsed["turns"][0]
    assert first["speaker"] == "John Doe"
    assert first["start"] == "00:00:05.000" and first["end"] == "00:00:14.500"
    assert first["start_seconds"] == 5.0 and first["end_seconds"] == 14.5
    assert first["text"] == (
        "Good morning everyone, thanks for joining. "
        "Let's start with the weekly priorities."
    )
    assert first["cue_count"] == 2
    assert first["index"] == 1 and first["timestamp"] == "00:00:05"

    second = parsed["turns"][1]
    assert second["speaker"] == "Jane Smith"
    assert second["text"] == "Happy to. The launch checklist is nearly complete."
    assert second["cue_count"] == 1

    third = parsed["turns"][2]
    assert third["speaker"] == "Guest Speaker"
    assert third["text"] == "One quick note: the demo is at 10:30 sharp."

    fourth = parsed["turns"][3]
    assert fourth["speaker"] == "Jane Smith"
    assert fourth["text"] == "Great & thanks, John."
    assert fourth["cue_count"] == 1


def test_text_and_plain_text_outputs(submodule):
    vtt = submodule("vtt")
    parsed = vtt.parse_vtt(fixture_text("transcript.vtt"))
    labelled = parsed["text"].split("\n")
    assert labelled[0].startswith("John Doe: Good morning everyone")
    assert labelled[2] == "Guest Speaker: One quick note: the demo is at 10:30 sharp."
    assert labelled[3] == "Jane Smith: Great & thanks, John."
    assert parsed["plain_text"].split("\n") == [
        "Good morning everyone, thanks for joining. Let's start with the weekly priorities.",
        "Happy to. The launch checklist is nearly complete.",
        "One quick note: the demo is at 10:30 sharp.",
        "Great & thanks, John.",
    ]


def test_bom_crlf_and_cue_settings(submodule):
    vtt = submodule("vtt")
    raw = (
        "\ufeffWEBVTT - zoom\r\n"
        "\r\n"
        "NOTE generated transcript\r\n"
        "more note text\r\n"
        "\r\n"
        "cue-identifier-1\r\n"
        "00:00:01.000 --> 00:00:03.500 align:start position:10%\r\n"
        "Alice: Hello\r\n"
        "there.\r\n"
        "\r\n"
        "STYLE\r\n"
        "::cue { color: white }\r\n"
        "\r\n"
        "00:04.000 --> 00:06.000\r\n"
        "Bob: Done.\r\n"
    )
    parsed = vtt.parse_vtt(raw)
    assert parsed["cue_count"] == 2
    assert parsed["turns"][0]["speaker"] == "Alice"
    assert parsed["turns"][0]["text"] == "Hello there."
    assert parsed["turns"][0]["start"] == "00:00:01.000"
    assert parsed["turns"][1]["speaker"] == "Bob"
    assert parsed["turns"][1]["start"] == "00:00:04.000"
    assert parsed["turns"][1]["start_seconds"] == 4.0


def test_voice_tags_and_markup_are_cleaned(submodule):
    vtt = submodule("vtt")
    raw = (
        "WEBVTT\n\n"
        "1\n00:00:01.000 --> 00:00:02.000\n"
        "<v Jane Smith>Hello <c.highlight>there</c> &amp; welcome.</v>\n\n"
        "2\n00:00:03.000 --> 00:00:04.000\n"
        "<v.loud John Doe><i>Quick</i> update: all systems go.</v>\n"
    )
    parsed = vtt.parse_vtt(raw)
    assert [turn["speaker"] for turn in parsed["turns"]] == ["Jane Smith", "John Doe"]
    assert parsed["turns"][0]["text"] == "Hello there & welcome."
    assert parsed["turns"][1]["text"] == "Quick update: all systems go."


def test_speaker_prefix_heuristics(submodule):
    vtt = submodule("vtt")
    raw = (
        "WEBVTT\n\n"
        "1\n00:00:01.000 --> 00:00:02.000\n"
        "Dr. Smith: Hello there.\n\n"
        "2\n00:00:03.000 --> 00:00:04.000\n"
        "Agenda: review the roadmap\n\n"
        "3\n00:00:05.000 --> 00:00:06.000\n"
        "10:30 is the deadline\n\n"
        "4\n00:00:07.000 --> 00:00:08.000\n"
        "https://example.com: see the notes\n"
    )
    parsed = vtt.parse_vtt(raw)
    turns = parsed["turns"]
    assert turns[0]["speaker"] == "Dr. Smith" and turns[0]["text"] == "Hello there."
    # "Agenda" is a normal word prefix, accepted as a speaker label; timestamps and URLs are not.
    assert turns[1]["speaker"] == "Agenda" and turns[1]["text"] == "review the roadmap"
    assert turns[2]["speaker"] is None and turns[2]["text"] == "10:30 is the deadline"
    assert turns[3]["speaker"] is None and turns[3]["text"] == "https://example.com: see the notes"


def test_speaker_text_can_contain_colons(submodule):
    vtt = submodule("vtt")
    raw = (
        "WEBVTT\n\n"
        "1\n00:00:01.000 --> 00:00:02.000\n"
        "John Doe: Agenda: review Q1; time: 10:30.\n"
    )
    parsed = vtt.parse_vtt(raw)
    assert parsed["turns"][0]["speaker"] == "John Doe"
    assert parsed["turns"][0]["text"] == "Agenda: review Q1; time: 10:30."


def test_unnamed_consecutive_cues_stay_separate_turns(submodule):
    vtt = submodule("vtt")
    raw = (
        "WEBVTT\n\n"
        "1\n00:00:01.000 --> 00:00:02.000\nFirst line\n\n"
        "2\n00:00:02.500 --> 00:00:03.500\nSecond line\n"
    )
    parsed = vtt.parse_vtt(raw)
    assert parsed["turn_count"] == 2
    assert [turn["speaker"] for turn in parsed["turns"]] == [None, None]
    assert parsed["speakers"] == []
    assert parsed["text"] == "First line\nSecond line"
    assert parsed["plain_text"] == "First line\nSecond line"


def test_empty_and_malformed_inputs_yield_no_cues(submodule):
    vtt = submodule("vtt")
    for raw in ("", "WEBVTT\n\n", "just some text\nwithout timings\n", "00:00:01.000 --> \nbroken\n"):
        parsed = vtt.parse_vtt(raw)
        assert parsed["cue_count"] == 0
        assert parsed["turn_count"] == 0
        assert parsed["text"] == "" and parsed["plain_text"] == ""
        assert parsed["duration_seconds"] == 0.0


def test_cue_with_empty_body_is_skipped(submodule):
    vtt = submodule("vtt")
    raw = "WEBVTT\n\n1\n00:00:01.000 --> 00:00:02.000\n\n2\n00:00:03.000 --> 00:00:04.000\nSpeaker: Hi\n"
    parsed = vtt.parse_vtt(raw)
    assert parsed["cue_count"] == 1
    assert parsed["turns"][0]["speaker"] == "Speaker"


def test_format_turns_uses_timestamps_and_handles_unnamed(submodule):
    vtt = submodule("vtt")
    turns = [
        {"timestamp": "00:00:05", "speaker": "John Doe", "text": "Hello."},
        {"timestamp": "00:01:02", "speaker": None, "text": "Aside."},
    ]
    assert vtt.format_turns(turns) == "[00:00:05] John Doe: Hello.\n[00:01:02] Aside."
    assert vtt.format_timestamp(3725.9) == "01:02:05"
