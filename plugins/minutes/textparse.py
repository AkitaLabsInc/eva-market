"""Deterministic transcript, chat-log and raw-notes parsing for Minutes.

The parser recognises the line shapes people actually paste in: Zoom/Teams/Meet
transcripts (``00:01:23 Alice: ...``, ``[00:01:23] Alice: ...``, ``Alice
(00:01:23): ...``), chat exports (``[14:02] Alice: ...``, ``Alice  2:03 PM``
blocks, ``Alice: ...`` lines) and SubRip/WebVTT cues. It extracts speaker turns
and timestamps, keeps unparsed text as a speakerless turn or raw notes, and
never invents speakers.
"""

from __future__ import annotations

import re
from typing import Any

__all__ = ["parse_discussion_text", "parse_timestamp"]

_TS = r"(?:\d{1,2}:)?\d{1,2}:\d{2}(?:[.,]\d{1,3})?"
_TS_CLOCK = r"\d{1,2}:\d{2}(?::\d{2})?(?:[.,]\d{1,3})?(?:\s*[AaPp][Mm])?"

_CUE_RE = re.compile(
    rf"^\s*(?P<start>{_TS})\s*-->\s*(?P<end>{_TS}).*$"
)
_BRACKET_TS_RE = re.compile(
    rf"^\s*\[(?P<ts>{_TS_CLOCK})\]\s*(?P<speaker>[^:\n]{{1,80}}?)\s*:\s*(?P<text>.*)$"
)
_LEAD_TS_RE = re.compile(
    rf"^\s*(?P<ts>{_TS_CLOCK})\s*(?:[-–—|]\s*)?(?P<speaker>[^:\n]{{1,80}}?)\s*:\s*(?P<text>.*)$"
)
_SPEAKER_TS_RE = re.compile(
    rf"^\s*(?P<speaker>[^:\n\[\]()]{{1,80}}?)\s*[\[(](?P<ts>{_TS_CLOCK})[\])]\s*[:\-–—]?\s*(?P<text>.*)$"
)
_SPEAKER_TS_ALONE_RE = re.compile(
    rf"^\s*(?P<speaker>[^:\n]{{1,60}}?)\s+(?P<ts>{_TS_CLOCK})\s*$"
)
_SPEAKER_RE = re.compile(r"^\s*(?P<speaker>[^:\n]{1,60}?)\s*:\s*(?P<text>.*)$")
_TS_ONLY_RE = re.compile(rf"^\s*(?P<ts>{_TS_CLOCK})\s*(?:[-–—|]\s*)?(?P<text>.*)$")
_VOICE_TAG_RE = re.compile(r"^\s*<v(?:\.[^\s>]+)?\s+(?P<speaker>[^>]+)>(?P<text>.*)$", re.I)
_HTML_TAG_RE = re.compile(r"<[^>]+>")

_RESERVED_SPEAKERS = {
    "note", "notes", "nb", "action", "actions", "decision", "decisions",
    "summary", "agenda", "todo", "to do", "tl;dr", "tldr", "http", "https",
    "www", "re", "fwd", "fw", "risk", "risks", "question", "questions",
    "next", "next steps", "attendee", "attendees", "date", "time", "location",
    "subject", "from", "to", "cc", "bcc", "meeting", "minutes", "transcript",
    "chat", "chat log", "speaker notes", "raw notes", "attachment", "attachments",
}


def _parse_clock_parts(text: str) -> tuple[int, int, int, str | None] | None:
    match = re.fullmatch(
        r"(?:(\d{1,2}):)?(\d{1,2}):(\d{2})(?:[.,](\d{1,3}))?\s*([AaPp][Mm])?", text.strip()
    )
    if match is None:
        return None
    hour, minute, second = match.group(1), match.group(2), match.group(3)
    ampm = match.group(5).upper() if match.group(5) else None
    return (
        int(hour) if hour is not None else -1,
        int(minute),
        int(second),
        ampm,
    )


def parse_timestamp(text: str, *, clock: bool = False) -> int | None:
    """Return seconds for a timestamp string.

    ``HH:MM:SS`` / ``MM:SS`` are read as elapsed time in transcripts; with an
    AM/PM marker, or with ``clock=True`` (chat logs), a two-part ``HH:MM`` is
    read as a time of day.
    """
    parts = _parse_clock_parts(text)
    if parts is None:
        return None
    hour, minute, second, ampm = parts
    if ampm is not None:
        if hour >= 0:
            h, m, s = hour, minute, second
        else:
            h, m, s = minute, second, 0
        if not 1 <= h <= 12 or m > 59 or s > 59:
            return None
        h = h % 12 + (12 if ampm == "PM" else 0)
        return h * 3600 + m * 60 + s
    if hour >= 0:
        if hour > 99 or minute > 59 or second > 59:
            return None
        return hour * 3600 + minute * 60 + second
    if minute > 59 or second > 59:
        return None
    if clock:
        if minute > 23:
            return None
        return minute * 3600 + second * 60
    return minute * 60 + second


def _valid_speaker(raw: str) -> str | None:
    speaker = raw.strip().strip("*_`").strip()
    if not speaker or len(speaker) > 60:
        return None
    lowered = speaker.lower().rstrip(".")
    if lowered in _RESERVED_SPEAKERS:
        return None
    if re.match(r"^(https?://|www\.)", lowered):
        return None
    if speaker[0].isdigit():
        return None
    if any(ch in speaker for ch in "?!") or speaker.count(" ") > 6:
        return None
    if speaker.endswith(",") or speaker.endswith(";"):
        return None
    return speaker


def _clean_timestamp(raw: str) -> str:
    return raw.strip().rstrip(".,")


class _Collector:
    def __init__(self, *, clock: bool) -> None:
        self.clock = clock
        self.turns: list[dict[str, Any]] = []
        self.current: dict[str, Any] | None = None
        self.plain: list[str] = []

    def flush(self) -> None:
        if self.current is None:
            return
        text = " ".join(part for part in self.current["parts"] if part).strip()
        speaker = self.current["speaker"]
        timestamp = self.current["timestamp"]
        if not text and speaker is None and timestamp is None:
            self.current = None
            return
        entry: dict[str, Any] = {
            "timestamp": timestamp,
            "seconds": self.current["seconds"],
            "speaker": speaker,
            "text": text,
        }
        self.turns.append(entry)
        self.current = None

    def start(self, timestamp: str | None, speaker: str | None, text: str = "") -> None:
        if self.current is not None:
            self.flush()
        if self.plain:
            preamble = " ".join(self.plain).strip()
            self.plain = []
            if preamble:
                self.turns.append(
                    {"timestamp": None, "seconds": None, "speaker": None, "text": preamble}
                )
        clean_ts = _clean_timestamp(timestamp) if timestamp else None
        self.current = {
            "timestamp": clean_ts,
            "seconds": parse_timestamp(clean_ts, clock=self.clock) if clean_ts else None,
            "speaker": speaker,
            "parts": [text.strip()] if text.strip() else [],
        }

    def append(self, text: str) -> None:
        cleaned = text.strip()
        if not cleaned:
            return
        if self.current is None:
            self.plain.append(cleaned)
        else:
            self.current["parts"].append(cleaned)

    def finish(self) -> tuple[list[dict[str, Any]], str | None]:
        self.flush()
        if self.plain:
            if self.turns:
                self.turns.append(
                    {
                        "timestamp": None,
                        "seconds": None,
                        "speaker": None,
                        "text": " ".join(self.plain).strip(),
                    }
                )
            else:
                notes = "\n".join(self.plain).strip()
                return [], notes or None
        return self.turns, None


def parse_discussion_text(text: str, kind: str = "transcript") -> dict[str, Any]:
    """Parse a transcript, chat log or raw notes into speaker turns + timestamps.

    Returns ``{"kind", "turns": [{timestamp, seconds, speaker, text}], "notes":
    str|None, "has_timestamps": bool}``. ``notes`` holds the raw text only when
    no speaker or timestamp structure was found at all.
    """
    if not isinstance(text, str):
        text = str(text or "")
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")
    clock = kind == "chat_log"
    collector = _Collector(clock=clock)
    in_cue = False
    index = 0

    while index < len(lines):
        raw = lines[index]
        line = raw.strip()
        if not line:
            if in_cue and collector.current is not None and collector.current["parts"]:
                collector.flush()
                in_cue = False
            index += 1
            continue

        # SubRip numeric index right before a cue line.
        if line.isdigit() and index + 1 < len(lines) and "-->" in lines[index + 1]:
            index += 1
            continue
        cue = _CUE_RE.match(raw)
        if cue:
            if collector.current is not None:
                collector.flush()
            collector.start(cue.group("start"), None, "")
            in_cue = True
            index += 1
            continue
        voice = _VOICE_TAG_RE.match(raw)
        if voice:
            speaker = _valid_speaker(voice.group("speaker")) or voice.group("speaker").strip()
            text_part = _HTML_TAG_RE.sub("", voice.group("text")).strip()
            if collector.current is not None and collector.current["speaker"] is None and in_cue:
                collector.current["speaker"] = speaker
                collector.append(text_part)
            else:
                collector.start(None, speaker, text_part)
                in_cue = False
            index += 1
            continue

        match = _BRACKET_TS_RE.match(raw)
        if match:
            speaker = _valid_speaker(match.group("speaker"))
            if speaker is not None:
                collector.start(match.group("ts"), speaker, match.group("text"))
                in_cue = False
                index += 1
                continue

        match = _LEAD_TS_RE.match(raw)
        if match:
            speaker = _valid_speaker(match.group("speaker"))
            if speaker is not None:
                collector.start(match.group("ts"), speaker, match.group("text"))
                in_cue = False
                index += 1
                continue

        match = _SPEAKER_TS_RE.match(raw)
        if match:
            speaker = _valid_speaker(match.group("speaker"))
            if speaker is not None:
                collector.start(match.group("ts"), speaker, match.group("text"))
                in_cue = False
                index += 1
                continue

        match = _SPEAKER_TS_ALONE_RE.match(raw)
        if match:
            speaker = _valid_speaker(match.group("speaker"))
            if speaker is not None:
                collector.start(match.group("ts"), speaker, "")
                in_cue = False
                index += 1
                continue

        match = _SPEAKER_RE.match(raw)
        if match:
            speaker = _valid_speaker(match.group("speaker"))
            if speaker is not None:
                collector.start(None, speaker, match.group("text"))
                in_cue = False
                index += 1
                continue

        match = _TS_ONLY_RE.match(raw)
        if match:
            timestamp = match.group("ts")
            text_part = match.group("text").strip()
            # A bare clock line like "10:05" in a chat log names the next message.
            collector.start(timestamp, None, text_part)
            in_cue = False
            index += 1
            continue

        # Continuation of the current turn, or raw notes before any turn.
        collector.append(line)
        index += 1

    turns, notes = collector.finish()
    for number, turn in enumerate(turns, 1):
        turn["index"] = number
    has_timestamps = any(turn["timestamp"] for turn in turns)
    return {
        "kind": kind,
        "turns": turns,
        "notes": notes,
        "has_timestamps": has_timestamps,
    }
