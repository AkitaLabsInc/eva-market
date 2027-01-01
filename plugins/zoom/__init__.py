"""Zoom for Eva — meetings manager, cloud recordings, transcripts and reports.

Tools (toolset ``zoom``):
- ``zoom_meetings``         list upcoming/scheduled/live/previous meetings, timezone-aware
- ``zoom_meeting_create``   create a scheduled meeting (topic, ISO start time, duration, timezone, agenda, settings)
- ``zoom_meeting_update``   update selected fields of a meeting by meeting ID/UUID
- ``zoom_meeting_delete``   delete a meeting by meeting ID/UUID
- ``zoom_recordings``       list cloud recordings for a date range with files and transcript status
- ``zoom_transcript``       fetch a recording's WebVTT transcript, parse speaker turns + plain text, optional save
- ``zoom_participants``     past-meeting participants report where Zoom makes it available

CLI: ``eva zoom meetings | recordings | transcript | status``.

Authentication is Zoom Server-to-Server OAuth (declared secrets ``EVA_ZOOM_ACCOUNT_ID``,
``EVA_ZOOM_CLIENT_ID``, ``EVA_ZOOM_CLIENT_SECRET``). All network calls go through
``services.http.request``; responses are cached as JSON in ``cache.json`` under
``services.data_dir``. Access tokens live in memory only (refreshed before expiry and on
401) and are never logged or returned. Not a backup service and not legal/compliance
advice.
"""

from __future__ import annotations

from hermes_sdk import (
    CliArgument,
    CliContext,
    CliResult,
    Plugin,
    ToolCall,
    ToolError,
    ToolParams,
)

from . import cli as _cli
from . import tools as _tools
from .tools import (
    MeetingCreateParams,
    MeetingDeleteParams,
    MeetingUpdateParams,
    MeetingsParams,
    ParticipantsParams,
    RecordingsParams,
    TranscriptParams,
)

plugin = Plugin()

TOOLSET = "zoom"


@plugin.tool(
    toolset=TOOLSET,
    emoji="📅",
    summary="List Zoom meetings with timezone-aware start times",
)
def zoom_meetings(ctx: ToolCall, args: MeetingsParams) -> object:
    """List the authenticated Zoom user's meetings, with UTC and local start times.

    Requires a configured Zoom Server-to-Server OAuth app (EVA_ZOOM_ACCOUNT_ID,
    EVA_ZOOM_CLIENT_ID, EVA_ZOOM_CLIENT_SECRET); when any is missing the tool returns a
    clear error naming the variables and how to create the app.

    `type` selects Zoom's list filter: 'upcoming' (default, Zoom's upcoming meetings),
    'scheduled', 'live', 'previous' (past meetings) or 'upcoming_meetings' (upcoming
    scheduled meetings only). `limit` (1-300, default 25) auto-paginates Zoom pages via
    next_page_token until that many meetings are collected. `timezone` is an IANA name
    (for example 'America/New_York') used for `start_time_local`; it defaults to the
    plugin's `default_timezone` setting (UTC, never the host clock's zone).

    Returns: type, timezone, count (returned), total_records (Zoom's total for the
    filter), has_more, next_page_token (when more pages exist), fetched_at, cached
    (true when every page came from the on-disk JSON cache), source, and `meetings`:
    each with id, uuid, topic, type (Zoom's numeric code), type_name ('scheduled',
    'recurring_fixed_time', 'recurring_no_fixed_time', 'instant', ...), start_time (UTC
    ISO-8601 with Z), start_time_local (ISO-8601 with offset in `timezone`), timezone
    (the meeting's own Zoom timezone), duration_minutes, agenda, created_at, join_url.

    Results are cached in cache.json under services.data_dir for the
    `meetings_cache_ttl_seconds` setting (default 60s); create/update/delete clear that
    cache. Read-only: this tool never changes meetings.
    """
    return _tools.handle_meetings(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="➕",
    summary="Create a scheduled Zoom meeting with timezone-aware start time",
)
def zoom_meeting_create(ctx: ToolCall, args: MeetingCreateParams) -> object:
    """Create a scheduled Zoom meeting (type 2) for the authenticated user.

    Requires EVA_ZOOM_ACCOUNT_ID, EVA_ZOOM_CLIENT_ID and EVA_ZOOM_CLIENT_SECRET.
    `topic` is required (1-300 chars). `start_time` is required as ISO 8601:
    '2027-01-05T15:00:00Z' or an offset form like '2027-01-05T10:00:00-05:00' is sent as
    the equivalent UTC instant; a value without an offset (for example
    '2027-01-05T10:00:00') is interpreted in `timezone`, or in the plugin's
    `default_timezone` setting when `timezone` is omitted. `timezone` is an IANA name
    (default from the setting, 'UTC') sent to Zoom as the meeting's display timezone.
    `duration` is minutes (1-1440, default 60). `agenda` is optional.

    Meeting settings are sent only when supplied: `waiting_room`, `join_before_host`
    (Zoom disables join-before-host when waiting_room is true), `mute_upon_entry`,
    `auto_recording` ('none' | 'local' | 'cloud'), `host_video`, `participant_video`.
    Omitted settings keep the account's defaults.

    Returns: created (true), id, uuid, topic, type, start_time (UTC), start_time_local
    (ISO-8601 with offset in the meeting timezone), timezone, duration_minutes, agenda,
    join_url (share with participants), password (meeting passcode when Zoom returns
    one), host_email, created_at, settings (the six settings above when returned),
    fetched_at, and a note. Zoom's `start_url` is intentionally omitted because it
    embeds a host launch token. The meetings cache is cleared after a successful create.
    """
    return _tools.handle_meeting_create(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="✏️",
    summary="Update a Zoom meeting's topic, time, duration, agenda or settings",
)
def zoom_meeting_update(ctx: ToolCall, args: MeetingUpdateParams) -> object:
    """Update selected fields of a scheduled Zoom meeting (Zoom PATCH /meetings/{id}).

    Requires EVA_ZOOM_ACCOUNT_ID, EVA_ZOOM_CLIENT_ID and EVA_ZOOM_CLIENT_SECRET.
    `meeting_id` is the numeric meeting ID or a meeting UUID. Supply at least one of
    `topic`, `start_time`, `duration`, `timezone`, `agenda`, `waiting_room`,
    `join_before_host`, `mute_upon_entry`, `auto_recording` ('none' | 'local' | 'cloud'),
    `host_video`, `participant_video`; only supplied fields are sent. An empty `agenda`
    string clears the agenda. `start_time` follows the same ISO-8601 rules as
    zoom_meeting_create (naive values use `timezone` or default_timezone; Zoom requires
    the new start time to be in the future). Zoom limits updates to 100 per meeting per
    day.

    Returns: updated (true), meeting_id, changes (list of changed field names such as
    'topic' or 'settings.waiting_room'), fetched_at, and a note. Zoom answers HTTP 204
    No Content, so the API does not echo the new values; call zoom_meetings to read them
    back. The meetings cache is cleared after a successful update. Errors name Zoom's
    HTTP status and message (for example 400 for an invalid parameter or 404 for a
    missing meeting).
    """
    return _tools.handle_meeting_update(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🗑️",
    summary="Delete a Zoom meeting by meeting ID or UUID",
)
def zoom_meeting_delete(ctx: ToolCall, args: MeetingDeleteParams) -> object:
    """Delete a scheduled Zoom meeting (Zoom DELETE /meetings/{id}).

    Requires EVA_ZOOM_ACCOUNT_ID, EVA_ZOOM_CLIENT_ID and EVA_ZOOM_CLIENT_SECRET.
    `meeting_id` is the numeric meeting ID or meeting UUID. Deleting a recurring series
    by its meeting ID removes the whole series (individual occurrences are not supported
    by this tool). This is a destructive external action — call it only when the user
    asked to delete or cancel the meeting.

    Returns: deleted (true), meeting_id, fetched_at, and a note (Zoom answers HTTP 204
    No Content). A missing meeting returns an error with reason 'not_found' (Zoom code
    3001). The meetings cache is cleared after a successful delete.
    """
    return _tools.handle_meeting_delete(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="☁️",
    summary="List Zoom cloud recordings with files, sizes and transcript status",
)
def zoom_recordings(ctx: ToolCall, args: RecordingsParams) -> object:
    """List the authenticated user's Zoom cloud recordings for a date range.

    Requires EVA_ZOOM_ACCOUNT_ID, EVA_ZOOM_CLIENT_ID and EVA_ZOOM_CLIENT_SECRET.
    `from_date` and `to_date` are YYYY-MM-DD dates (UTC, inclusive). Defaults: `to_date`
    is today (UTC); `from_date` is `to_date` minus the `recording_lookback_days` setting
    (default 30, clamped 1-31). Zoom's cloud recording list covers at most a one-month
    window (31 days here); a wider range returns a clear error asking you to narrow it.
    `limit` (1-300, default 25) auto-paginates Zoom pages. `timezone` (IANA name)
    controls `start_time_local`; default from the `default_timezone` setting (UTC).

    Returns: from, to, timezone, count, total_records, has_more, next_page_token,
    fetched_at, cached, source, and `meetings`: each with id, uuid, topic, type,
    start_time (UTC), start_time_local, duration_minutes, total_size_bytes,
    recording_count, share_url, transcript_status ('available' when a completed
    TRANSCRIPT file exists, 'processing' when a transcript file exists but is not
    completed, 'unavailable' when none) and `files`: each with id, file_type ('MP4',
    'M4A', 'TRANSCRIPT', 'TIMELINE', 'CHAT', ...), file_extension, recording_type
    ('audio_transcript', 'audio_only', 'active_speaker', ...), status,
    recording_start, recording_end, file_size_bytes, size_mb, download_url, play_url,
    is_transcript. Only metadata is fetched here — no recording or transcript bytes are
    downloaded.

    Results are cached in cache.json under services.data_dir for
    `recordings_cache_ttl_seconds` (default 900). Use zoom_transcript with a meeting's
    uuid (specific past instance) or id (latest instance) to read a transcript.
    """
    return _tools.handle_recordings(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📝",
    summary="Fetch a Zoom recording's VTT transcript as speaker turns and plain text",
)
def zoom_transcript(ctx: ToolCall, args: TranscriptParams) -> object:
    """Fetch a Zoom cloud recording's WebVTT transcript, clean it and optionally save it.

    Requires EVA_ZOOM_ACCOUNT_ID, EVA_ZOOM_CLIENT_ID and EVA_ZOOM_CLIENT_SECRET.
    `meeting_id` is the recorded meeting's ID or UUID. Prefer the meeting `uuid` from
    zoom_recordings when a recurring meeting has multiple recorded instances (it
    addresses one instance; a numeric ID addresses the latest). `recording_id` selects
    a specific transcript file id when the meeting has several. **Requires the
    account's cloud recording audio transcription to be enabled**; when no transcript
    file exists the tool returns reason 'no_transcript', and while Zoom is still
    processing one it returns reason 'transcript_not_ready' rather than fabricated text.

    The plugin lists the meeting's recordings, downloads the TRANSCRIPT file's
    `download_url` through services.http.request (following Zoom's redirects with a
    policy check per hop and the Authorization header only for zoom.us hosts), and
    parses the WebVTT into speaker turns: consecutive cues from the same named speaker
    merge, `<v Name>` voice tags and leading 'Name: ' prefixes become the speaker,
    markup tags are stripped and HTML entities decoded.

    Returns: meeting_id, meeting_uuid, topic, recording_file_id, file_type,
    file_extension, recording_type, recording_start, recording_end, cue_count,
    turn_count, speaker_count, speakers (in order of first appearance),
    duration_seconds (last cue end minus first cue start), `turns` (each with index,
    speaker or null, start/end 'HH:MM:SS.mmm', start_seconds/end_seconds, timestamp
    'HH:MM:SS', text, cue_count), `text` (speaker-labelled plain text, one turn per
    line), `plain_text` (turn text without speaker labels), char_count, fetched_at,
    cached (true when the transcript text came from the on-disk cache), saved_to
    (null unless save_path was given), and when saved also saved_format, saved_chars,
    saved_bytes.

    `save_path` writes the transcript after `services.policy.check_write` approves the
    target (a relative path resolves inside services.data_dir and may not escape it; an
    absolute path is checked by host policy). `save_format` chooses the saved content:
    'text' (speaker-labelled lines, default), 'turns' (timestamped '[HH:MM:SS] Speaker:
    text' lines) or 'vtt' (raw WebVTT). Downloads are cached as text in cache.json for
    `transcript_cache_ttl_seconds` (default 24h). Only transcript text is downloaded —
    never MP4/M4A recordings.
    """
    return _tools.handle_transcript(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="👥",
    summary="Fetch a past Zoom meeting's participants report where available",
)
def zoom_participants(ctx: ToolCall, args: ParticipantsParams) -> object:
    """Fetch Zoom's past-meeting participants report for a meeting ID or UUID.

    Requires EVA_ZOOM_ACCOUNT_ID, EVA_ZOOM_CLIENT_ID and EVA_ZOOM_CLIENT_SECRET, plus a
    paid Zoom account with the report scope. `meeting_id` is the past meeting's numeric
    ID (Zoom uses its latest instance) or meeting UUID (a specific instance).
    `limit` (1-300, default 100) auto-paginates Zoom pages.

    Zoom's report endpoint covers **past** meetings that had at least two participants
    (including the host); meetings that have not ended, single-participant meetings,
    very old/expired reports or accounts without report access return an error with
    reason 'not_found' explaining those limits. When Zoom hides guest details for
    privacy, `email`, `user_id` and `participant_id` may be null.

    Returns: meeting_id, count, total_records, has_more, next_page_token, participants
    (each with name, email, user_id, participant_id, registrant_id, join_time,
    leave_time, duration_seconds, status), fetched_at, cached, source, and a note.
    Reports are cached in cache.json under services.data_dir for
    `recordings_cache_ttl_seconds` (default 900).
    """
    return _tools.handle_participants(ctx.services, args)


# ── CLI: eva zoom meetings | recordings | transcript | status ────────────────────


@plugin.cli_command("zoom", "Zoom meetings, cloud recordings, transcripts and status")
def zoom(ctx: CliContext, args) -> CliResult:
    return _cli.root(ctx, args)


@plugin.cli_command(
    "zoom meetings",
    "List Zoom meetings with timezone-aware start times",
    arguments=(
        CliArgument(
            "--type",
            choices=("upcoming", "scheduled", "live", "previous", "upcoming_meetings"),
            default="upcoming",
            help="Meeting filter (default upcoming)",
        ),
        CliArgument("--limit", kind=int, default=25, help="Maximum meetings (1-300, default 25)"),
        CliArgument("--timezone", help="IANA timezone for local start times (default setting: UTC)"),
        CliArgument("--json", flag=True, help="Print the full JSON result"),
    ),
)
def zoom_meetings_cli(ctx: CliContext, args) -> CliResult:
    return _cli.meetings(ctx, args)


@plugin.cli_command(
    "zoom recordings",
    "List Zoom cloud recordings for a date range with transcript status",
    arguments=(
        CliArgument("--from-date", help="Start date YYYY-MM-DD (UTC); default today minus lookback setting"),
        CliArgument("--to-date", help="End date YYYY-MM-DD (UTC); default today"),
        CliArgument("--limit", kind=int, default=25, help="Maximum recorded meetings (1-300, default 25)"),
        CliArgument("--timezone", help="IANA timezone for local start times (default setting: UTC)"),
        CliArgument("--json", flag=True, help="Print the full JSON result"),
    ),
)
def zoom_recordings_cli(ctx: CliContext, args) -> CliResult:
    return _cli.recordings(ctx, args)


@plugin.cli_command(
    "zoom transcript",
    "Fetch a Zoom recording's VTT transcript as speaker turns and plain text",
    arguments=(
        CliArgument("meeting_id", help="Meeting ID or meeting UUID of the recorded meeting"),
        CliArgument("--recording-id", help="Optional transcript recording file id"),
        CliArgument("--save", help="Optional path to save the cleaned transcript (policy-checked)"),
        CliArgument(
            "--format",
            choices=("text", "turns", "vtt"),
            default="text",
            help="Saved format when --save is used (default text)",
        ),
        CliArgument("--json", flag=True, help="Print the full JSON result"),
    ),
)
def zoom_transcript_cli(ctx: CliContext, args) -> CliResult:
    return _cli.transcript(ctx, args)


@plugin.cli_command("zoom status", "Show Zoom configuration, token-cache and cache-file status")
def zoom_status_cli(ctx: CliContext, args) -> CliResult:
    return _cli.status(ctx, args)


__all__ = [
    "MeetingCreateParams",
    "MeetingDeleteParams",
    "MeetingUpdateParams",
    "MeetingsParams",
    "ParticipantsParams",
    "RecordingsParams",
    "TOOLSET",
    "ToolError",
    "ToolParams",
    "TranscriptParams",
    "plugin",
    "zoom",
    "zoom_meeting_create",
    "zoom_meeting_delete",
    "zoom_meeting_update",
    "zoom_meetings",
    "zoom_meetings_cli",
    "zoom_participants",
    "zoom_recordings",
    "zoom_recordings_cli",
    "zoom_status_cli",
    "zoom_transcript",
    "zoom_transcript_cli",
]
