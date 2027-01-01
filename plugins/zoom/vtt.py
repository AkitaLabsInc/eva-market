"""WebVTT transcript cleaner for Zoom cloud recording transcripts.

Zoom cloud recordings expose a WebVTT file (``file_type: TRANSCRIPT``,
``file_extension: VTT``, ``recording_type: audio_transcript``). This module turns
the raw cue stream into speaker turns and plain text with stdlib only:

- accepts ``WEBVTT`` headers, ``NOTE`` / ``STYLE`` / ``REGION`` blocks, optional
  cue identifiers, cue settings after the timestamps and CRLF/BOM input;
- reads speaker names from ``<v Name>...`` voice tags or a leading ``Name: ``
  prefix on a cue (Zoom's usual shape), joining multi-line cue text;
- merges consecutive cues from the same named speaker into one turn;
- strips markup tags and decodes HTML entities.
"""

from __future__ import annotations

import html
import re
from typing import Any

_TIMING_RE = re.compile(
    r"^\s*(?P<start>\d{1,2}:\d{2}(?::\d{2})?(?:\.\d{1,3})?)"
    r"\s*-->\s*"
    r"(?P<end>\d{1,2}:\d{2}(?::\d{2})?(?:\.\d{1,3})?)"
    r"(?:\s+.*)?$"
)
_VOICE_RE = re.compile(r"<v(?:\.[^\s>]+)*\s+([^>]+)>(.*?)(?:</v>)?", re.IGNORECASE | re.DOTALL)
_TAG_RE = re.compile(r"<[^>]+>")
_SPEAKER_RE = re.compile(r"^(?P<speaker>[^:\n]{1,80}?):\s+(?P<text>.+)$", re.DOTALL)
_CLOCK_RE = re.compile(r"^(?:\d{1,2}:)?\d{2}:\d{2}(?:\.\d+)?$")
_DIGITS_RE = re.compile(r"^\d+$")


def _to_seconds(value: str) -> float:
    parts = value.strip().split(":")
    try:
        numbers = [float(part) for part in parts]
    except ValueError:
        return 0.0
    if len(numbers) == 3:
        return numbers[0] * 3600 + numbers[1] * 60 + numbers[2]
    if len(numbers) == 2:
        return numbers[0] * 60 + numbers[1]
    if len(numbers) == 1:
        return numbers[0]
    return 0.0


def _normalize_timestamp(value: str) -> str:
    """Return ``HH:MM:SS.mmm`` for a WebVTT timestamp."""
    seconds = _to_seconds(value)
    total_ms = int(round(seconds * 1000))
    hours, remainder = divmod(total_ms, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    secs, millis = divmod(remainder, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}.{millis:03d}"


def format_timestamp(seconds: float) -> str:
    """Return ``HH:MM:SS`` (whole seconds) for display in saved speaker turns."""
    total = max(0, int(seconds))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def _clean_text(text: str) -> str:
    without_tags = _TAG_RE.sub("", text or "")
    return " ".join(html.unescape(without_tags).split())


def _looks_like_speaker(name: str) -> bool:
    if not name or len(name) > 60:
        return False
    lowered = name.lower()
    if "://" in name or lowered in {"http", "https", "note", "notes"}:
        return False
    if _CLOCK_RE.match(name) or _DIGITS_RE.match(name):
        return False
    if name.endswith((".", "!", "?")):
        return False
    return True


def _split_speaker(body: str) -> tuple[str | None, str]:
    """Split a cue body into ``(speaker, text)`` using voice tags or a ``Name:`` prefix."""
    voice = _VOICE_RE.search(body)
    if voice:
        speaker = _clean_text(voice.group(1)).strip() or None
        content = _VOICE_RE.sub(lambda match: match.group(2), body)
        return speaker, _clean_text(content)
    match = _SPEAKER_RE.match(body)
    if match:
        speaker = match.group("speaker").strip()
        if _looks_like_speaker(speaker):
            return speaker, _clean_text(match.group("text"))
    return None, _clean_text(body)


def parse_vtt(text: str) -> dict[str, Any]:
    """Parse a WebVTT transcript into cues, speaker turns and plain text."""
    raw = str(text or "")
    if raw.startswith("\ufeff"):
        raw = raw[1:]
    lines = raw.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    cues: list[dict[str, Any]] = []
    index = 0
    total = len(lines)
    while index < total:
        line = lines[index].strip()
        if not line:
            index += 1
            continue
        if line.upper().startswith("WEBVTT"):
            index += 1
            continue
        if line.upper().startswith(("NOTE", "STYLE", "REGION")):
            index += 1
            while index < total and lines[index].strip():
                index += 1
            continue
        timing = _TIMING_RE.match(lines[index])
        if timing is None and index + 1 < total and "-->" not in lines[index]:
            candidate = _TIMING_RE.match(lines[index + 1])
            if candidate is not None:
                index += 1
                timing = candidate
        if timing is None:
            index += 1
            continue
        start_raw = timing.group("start")
        end_raw = timing.group("end")
        index += 1
        body_lines: list[str] = []
        while index < total and lines[index].strip():
            if "-->" in lines[index] and _TIMING_RE.match(lines[index]):
                break
            body_lines.append(lines[index].strip())
            index += 1
        body = " ".join(part for part in body_lines if part).strip()
        if not body:
            continue
        speaker, content = _split_speaker(body)
        if not content:
            continue
        start_seconds = _to_seconds(start_raw)
        end_seconds = _to_seconds(end_raw)
        cues.append(
            {
                "index": len(cues) + 1,
                "start": _normalize_timestamp(start_raw),
                "end": _normalize_timestamp(end_raw),
                "start_seconds": round(start_seconds, 3),
                "end_seconds": round(end_seconds, 3),
                "speaker": speaker,
                "text": content,
            }
        )

    turns: list[dict[str, Any]] = []
    for cue in cues:
        speaker = cue["speaker"]
        if turns and speaker is not None and turns[-1]["speaker"] == speaker:
            current = turns[-1]
            current["end"] = cue["end"]
            current["end_seconds"] = cue["end_seconds"]
            current["text"] = f"{current['text']} {cue['text']}".strip()
            current["cue_count"] += 1
        else:
            turns.append(
                {
                    "index": len(turns) + 1,
                    "speaker": speaker,
                    "start": cue["start"],
                    "end": cue["end"],
                    "start_seconds": cue["start_seconds"],
                    "end_seconds": cue["end_seconds"],
                    "timestamp": format_timestamp(cue["start_seconds"]),
                    "text": cue["text"],
                    "cue_count": 1,
                }
            )

    speakers: list[str] = []
    for turn in turns:
        name = turn["speaker"]
        if name and name not in speakers:
            speakers.append(name)

    labelled_lines = [
        f"{turn['speaker']}: {turn['text']}" if turn["speaker"] else turn["text"]
        for turn in turns
    ]
    plain_lines = [turn["text"] for turn in turns]
    duration = 0.0
    if cues:
        duration = max(0.0, cues[-1]["end_seconds"] - cues[0]["start_seconds"])
    return {
        "cue_count": len(cues),
        "turn_count": len(turns),
        "speaker_count": len(speakers),
        "speakers": speakers,
        "duration_seconds": round(duration, 3),
        "cues": cues,
        "turns": turns,
        "text": "\n".join(labelled_lines),
        "plain_text": "\n".join(plain_lines),
    }


def format_turns(turns: list[dict[str, Any]]) -> str:
    """Render speaker turns with ``[HH:MM:SS]`` timestamps."""
    lines: list[str] = []
    for turn in turns:
        stamp = turn.get("timestamp") or format_timestamp(float(turn.get("start_seconds") or 0))
        speaker = turn.get("speaker")
        text = str(turn.get("text") or "")
        lines.append(f"[{stamp}] {speaker}: {text}" if speaker else f"[{stamp}] {text}")
    return "\n".join(lines)
