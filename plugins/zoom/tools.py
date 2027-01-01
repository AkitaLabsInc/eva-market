"""Model-facing parameter models and tool handlers for the Zoom plugin.

The SDK declarations live in ``__init__.py``. Handlers turn profile services into
JSON values or ``ToolError`` and never include credentials, access tokens or
request headers in messages.
"""

from __future__ import annotations

import logging
from typing import Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .errors import ZoomError
from .service import ZoomService

logger = logging.getLogger(__name__)

MeetingFilter = Literal["upcoming", "scheduled", "live", "previous", "upcoming_meetings"]
AutoRecording = Literal["none", "local", "cloud"]
SaveFormat = Literal["text", "turns", "vtt"]


class MeetingsParams(ToolParams):
    type: MeetingFilter = Field(
        default="upcoming",
        description=(
            "Which meetings to list: 'upcoming' (Zoom's upcoming meetings), 'scheduled', "
            "'live', 'previous' (past meetings) or 'upcoming_meetings' (upcoming scheduled "
            "meetings only). Default 'upcoming'."
        ),
    )
    limit: int = Field(
        default=25, ge=1, le=300,
        description="Maximum meetings to return (1-300, default 25); Zoom pages are fetched until this many are collected.",
    )
    timezone: str | None = Field(
        default=None,
        description=(
            "IANA timezone for start_time_local (for example 'America/New_York' or "
            "'Europe/London'). Defaults to the plugin's default_timezone setting (UTC)."
        ),
    )


class MeetingCreateParams(ToolParams):
    topic: str = Field(
        min_length=1, max_length=300,
        description="Meeting topic/title (required, 1-300 characters).",
    )
    start_time: str = Field(
        description=(
            "Meeting start time as ISO 8601, e.g. '2027-01-05T15:00:00Z' or "
            "'2027-01-05T10:00:00' (a value without an offset is interpreted in `timezone`, "
            "or the plugin's default_timezone when timezone is omitted). Sent to Zoom as UTC."
        ),
    )
    duration: int = Field(
        default=60, ge=1, le=1440,
        description="Scheduled duration in minutes (1-1440, default 60).",
    )
    timezone: str | None = Field(
        default=None,
        description=(
            "IANA timezone for the meeting (for example 'America/New_York'); used for Zoom's "
            "display timezone and to interpret a naive start_time. Defaults to default_timezone."
        ),
    )
    agenda: str | None = Field(
        default=None,
        description="Optional meeting description/agenda.",
    )
    waiting_room: bool | None = Field(
        default=None,
        description="Enable Zoom's Waiting Room. When true it disables join_before_host. Omit to use the account default.",
    )
    join_before_host: bool | None = Field(
        default=None,
        description="Allow participants to join before the host (only used for scheduled/recurring meetings; disabled when waiting_room is true). Omit for the account default.",
    )
    mute_upon_entry: bool | None = Field(
        default=None, description="Mute participants when they enter the meeting.",
    )
    auto_recording: AutoRecording | None = Field(
        default=None,
        description="Automatic cloud/local recording: 'none', 'local' or 'cloud'.",
    )
    host_video: bool | None = Field(
        default=None, description="Start the meeting with the host's video on.",
    )
    participant_video: bool | None = Field(
        default=None, description="Start the meeting with participants' video on.",
    )


class MeetingUpdateParams(ToolParams):
    meeting_id: int | str = Field(
        description="Meeting ID (number) or meeting UUID of the meeting to update.",
    )
    topic: str | None = Field(
        default=None, min_length=1, max_length=300,
        description="New meeting topic.",
    )
    start_time: str | None = Field(
        default=None,
        description=(
            "New start time as ISO 8601. Naive values use `timezone` (or default_timezone); "
            "Zoom requires start_time to be in the future."
        ),
    )
    duration: int | None = Field(
        default=None, ge=1, le=1440, description="New scheduled duration in minutes (1-1440).",
    )
    timezone: str | None = Field(
        default=None, description="New IANA timezone for the meeting.",
    )
    agenda: str | None = Field(
        default=None, description="New agenda; an empty string clears it.",
    )
    waiting_room: bool | None = Field(default=None, description="Enable or disable the Waiting Room.")
    join_before_host: bool | None = Field(
        default=None, description="Allow or disallow joining before the host.",
    )
    mute_upon_entry: bool | None = Field(default=None, description="Mute participants on entry.")
    auto_recording: AutoRecording | None = Field(
        default=None, description="'none', 'local' or 'cloud'.",
    )
    host_video: bool | None = Field(default=None, description="Host video on/off.")
    participant_video: bool | None = Field(default=None, description="Participant video on/off.")


class MeetingDeleteParams(ToolParams):
    meeting_id: int | str = Field(
        description="Meeting ID (number) or meeting UUID of the meeting to delete. For a recurring meeting without an occurrence ID, Zoom deletes the whole series.",
    )


class RecordingsParams(ToolParams):
    from_date: str | None = Field(
        default=None,
        description=(
            "Start date YYYY-MM-DD (UTC, inclusive). Defaults to today (UTC) minus the "
            "recording_lookback_days setting (default 30 days)."
        ),
    )
    to_date: str | None = Field(
        default=None,
        description="End date YYYY-MM-DD (UTC, inclusive). Defaults to today (UTC).",
    )
    limit: int = Field(
        default=25, ge=1, le=300,
        description="Maximum recorded meetings to return (1-300, default 25).",
    )
    timezone: str | None = Field(
        default=None,
        description="IANA timezone for start_time_local; defaults to the default_timezone setting (UTC).",
    )


class TranscriptParams(ToolParams):
    meeting_id: int | str = Field(
        description=(
            "Meeting ID (number) or meeting UUID whose cloud recording transcript to fetch. "
            "A meeting UUID from zoom_recordings addresses one specific past instance; a "
            "numeric meeting ID addresses the latest instance."
        ),
    )
    recording_id: str | None = Field(
        default=None,
        description=(
            "Optional transcript recording file id from zoom_recordings (recording_files[].id) "
            "when a meeting has more than one transcript file."
        ),
    )
    save_path: str | None = Field(
        default=None,
        description=(
            "Optional path to save the transcript. A relative path is resolved inside the "
            "plugin data directory (services.data_dir); an absolute path is allowed only "
            "after services.policy.check_write approves it. Default saves the cleaned "
            "speaker-labelled text (see save_format)."
        ),
    )
    save_format: SaveFormat = Field(
        default="text",
        description="What to write when save_path is given: 'text' (speaker-labelled), 'turns' (timestamped speaker turns) or 'vtt' (raw WebVTT).",
    )


class ParticipantsParams(ToolParams):
    meeting_id: int | str = Field(
        description="Past meeting ID (number) or meeting UUID. Numeric IDs use the latest instance; UUIDs address one specific instance.",
    )
    limit: int = Field(
        default=100, ge=1, le=300,
        description="Maximum participants to return (1-300, default 100).",
    )


def _service(services: Services) -> ZoomService:
    return ZoomService(services)


def _error_text(services: Services, exc: BaseException) -> str:
    text = str(exc) or type(exc).__name__
    redaction = getattr(services, "redaction", None)
    if redaction is not None:
        try:
            return redaction.redact(text)
        except Exception:  # noqa: BLE001
            return text
    return text


def _fail(services: Services, exc: BaseException, tool: str) -> ToolError:
    if isinstance(exc, ValueError):
        return ToolError(_error_text(services, exc), {"reason": "invalid_arguments"})
    if isinstance(exc, ZoomError):
        return ToolError(_error_text(services, exc), {"reason": exc.reason})
    logger.error("%s failed (%s)", tool, type(exc).__name__)
    return ToolError(f"{tool} request failed ({type(exc).__name__}).")


def handle_meetings(services: Services, args: MeetingsParams) -> object:
    try:
        return _service(services).meetings(
            type=args.type, limit=args.limit, timezone=args.timezone
        )
    except (ValueError, ZoomError) as exc:
        return _fail(services, exc, "zoom_meetings")
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _fail(services, exc, "zoom_meetings")


def handle_meeting_create(services: Services, args: MeetingCreateParams) -> object:
    try:
        return _service(services).create_meeting(
            topic=args.topic,
            start_time=args.start_time,
            duration=args.duration,
            timezone=args.timezone,
            agenda=args.agenda,
            waiting_room=args.waiting_room,
            join_before_host=args.join_before_host,
            mute_upon_entry=args.mute_upon_entry,
            auto_recording=args.auto_recording,
            host_video=args.host_video,
            participant_video=args.participant_video,
        )
    except (ValueError, ZoomError) as exc:
        return _fail(services, exc, "zoom_meeting_create")
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _fail(services, exc, "zoom_meeting_create")


def handle_meeting_update(services: Services, args: MeetingUpdateParams) -> object:
    try:
        return _service(services).update_meeting(
            meeting_id=args.meeting_id,
            topic=args.topic,
            start_time=args.start_time,
            duration=args.duration,
            timezone=args.timezone,
            agenda=args.agenda,
            waiting_room=args.waiting_room,
            join_before_host=args.join_before_host,
            mute_upon_entry=args.mute_upon_entry,
            auto_recording=args.auto_recording,
            host_video=args.host_video,
            participant_video=args.participant_video,
        )
    except (ValueError, ZoomError) as exc:
        return _fail(services, exc, "zoom_meeting_update")
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _fail(services, exc, "zoom_meeting_update")


def handle_meeting_delete(services: Services, args: MeetingDeleteParams) -> object:
    try:
        return _service(services).delete_meeting(meeting_id=args.meeting_id)
    except (ValueError, ZoomError) as exc:
        return _fail(services, exc, "zoom_meeting_delete")
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _fail(services, exc, "zoom_meeting_delete")


def handle_recordings(services: Services, args: RecordingsParams) -> object:
    try:
        return _service(services).recordings(
            from_date=args.from_date,
            to_date=args.to_date,
            limit=args.limit,
            timezone=args.timezone,
        )
    except (ValueError, ZoomError) as exc:
        return _fail(services, exc, "zoom_recordings")
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _fail(services, exc, "zoom_recordings")


def handle_transcript(services: Services, args: TranscriptParams) -> object:
    try:
        return _service(services).transcript(
            args.meeting_id,
            recording_id=args.recording_id,
            save_path=args.save_path,
            save_format=args.save_format,
        )
    except (ValueError, ZoomError) as exc:
        return _fail(services, exc, "zoom_transcript")
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _fail(services, exc, "zoom_transcript")


def handle_participants(services: Services, args: ParticipantsParams) -> object:
    try:
        return _service(services).participants(args.meeting_id, limit=args.limit)
    except (ValueError, ZoomError) as exc:
        return _fail(services, exc, "zoom_participants")
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _fail(services, exc, "zoom_participants")
