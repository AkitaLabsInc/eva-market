"""Zoom service layer: meetings, cloud recordings, transcripts and reports.

The SDK-facing tools and CLI in ``tools.py`` / ``cli.py`` are thin wrappers over
:class:`ZoomService`. Every network call goes through :class:`ZoomClient`
(``services.http.request``) and every cached response is JSON in ``cache.json``
under ``services.data_dir``; the only other file written is a transcript the
caller explicitly asks to save, after ``services.policy.check_write`` approves.
"""

from __future__ import annotations

import hashlib
import logging
import os
import threading
import time
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .auth import (
    REQUIRED_ENV,
    ZoomCredentials,
    ZoomTokenProvider,
    credentials_digest,
    missing_env,
)
from .cache import JsonCache, iso_utc
from .client import ZoomClient, encode_meeting_id
from .errors import ZoomError
from .vtt import format_turns, parse_vtt

logger = logging.getLogger(__name__)

DEFAULT_SETTINGS: dict[str, Any] = {
    "default_timezone": "UTC",
    "meetings_cache_ttl_seconds": 60,
    "recordings_cache_ttl_seconds": 900,
    "transcript_cache_ttl_seconds": 86400,
    "recording_lookback_days": 30,
    "max_retries": 2,
}

MEETING_QUERY_TYPES: dict[str, str] = {
    "scheduled": "scheduled",
    "live": "live",
    "upcoming": "upcoming",
    "upcoming_meetings": "upcoming_meetings",
    "previous": "previous_meetings",
}

MEETING_TYPE_NAMES: dict[int, str] = {
    1: "instant",
    2: "scheduled",
    3: "recurring_no_fixed_time",
    4: "personal_meeting_id",
    8: "recurring_fixed_time",
}

_MEETING_SETTING_KEYS = (
    "waiting_room",
    "join_before_host",
    "mute_upon_entry",
    "auto_recording",
    "host_video",
    "participant_video",
)
_AUTO_RECORDING_VALUES = ("none", "local", "cloud")
_MAX_PAGES = 20
_MAX_RANGE_DAYS = 31
_MAX_TTL_SECONDS = 604800  # 7 days

_TOKEN_PROVIDERS: dict[tuple[str, str], ZoomTokenProvider] = {}
_TOKEN_LOCK = threading.Lock()


def clear_token_cache() -> None:
    """Forget every cached in-memory token provider (used by tests)."""
    with _TOKEN_LOCK:
        _TOKEN_PROVIDERS.clear()


def _provider_for(services: Any, credentials: ZoomCredentials) -> ZoomTokenProvider:
    """Return a shared, in-memory token provider for this profile and credential set."""
    home = str(getattr(services, "profile_home", "") or "")
    key = (home, credentials_digest(credentials))
    with _TOKEN_LOCK:
        provider = _TOKEN_PROVIDERS.get(key)
        if provider is None:
            provider = ZoomTokenProvider(credentials, http=services.http)
            if len(_TOKEN_PROVIDERS) >= 16:
                _TOKEN_PROVIDERS.clear()
            _TOKEN_PROVIDERS[key] = provider
        return provider


def resolve_timezone(name: str) -> ZoneInfo:
    """Parse an IANA timezone name, raising a clear ``invalid_arguments`` error."""
    cleaned = str(name or "").strip()
    if not cleaned:
        raise ZoomError(
            "timezone must be an IANA timezone name such as 'UTC' or 'Europe/London'.",
            reason="invalid_arguments",
        )
    try:
        return ZoneInfo(cleaned)
    except (ZoneInfoNotFoundError, ValueError, KeyError) as exc:
        raise ZoomError(
            f"Unknown timezone '{cleaned}'. Use an IANA name such as 'UTC', "
            "'Europe/London' or 'America/New_York'.",
            reason="invalid_arguments",
        ) from exc


def _is_transcript_file(file_obj: Any) -> bool:
    if not isinstance(file_obj, dict):
        return False
    file_type = str(file_obj.get("file_type") or "").strip().upper()
    recording_type = str(file_obj.get("recording_type") or "").strip().lower()
    return file_type == "TRANSCRIPT" or recording_type == "audio_transcript"


def transcript_status(recording_files: Any) -> str:
    """Derive ``available`` / ``processing`` / ``unavailable`` for a recording's files."""
    files = recording_files if isinstance(recording_files, list) else []
    transcripts = [item for item in files if _is_transcript_file(item)]
    if not transcripts:
        return "unavailable"
    if any(str(item.get("status") or "").strip().lower() == "completed" for item in transcripts):
        return "available"
    return "processing"


class ZoomService:
    """High-level Zoom operations with caching, timezone formatting and policy checks."""

    def __init__(
        self,
        services: Any,
        *,
        clock: Callable[[], float] | None = None,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self.services = services
        self._clock = clock or time.time
        self._sleep = sleep or time.sleep
        self.cache = JsonCache(services.data_dir, services, clock=self._clock)

    # -- settings ----------------------------------------------------------------

    def _raw_setting(self, key: str) -> Any:
        default = DEFAULT_SETTINGS[key]
        try:
            value = self.services.settings.get(key, default)
        except Exception:  # noqa: BLE001 - a broken settings read falls back to defaults
            return default
        return default if value is None else value

    def _int_setting(self, key: str, *, minimum: int = 0, maximum: int = 1_000_000) -> int:
        default = int(DEFAULT_SETTINGS[key])
        value = self._raw_setting(key)
        if isinstance(value, bool):
            return default
        try:
            number = int(value)
        except (TypeError, ValueError):
            return default
        return max(minimum, min(maximum, number))

    def _timezone(self, timezone: str | None) -> tuple[str, ZoneInfo]:
        name = (timezone or "").strip() if timezone is not None else ""
        name = name or str(self._raw_setting("default_timezone") or "").strip() or "UTC"
        return name, resolve_timezone(name)

    def _meetings_ttl(self) -> int:
        return self._int_setting("meetings_cache_ttl_seconds", minimum=0, maximum=_MAX_TTL_SECONDS)

    def _recordings_ttl(self) -> int:
        return self._int_setting("recordings_cache_ttl_seconds", minimum=0, maximum=_MAX_TTL_SECONDS)

    def _transcript_ttl(self) -> int:
        return self._int_setting("transcript_cache_ttl_seconds", minimum=0, maximum=_MAX_TTL_SECONDS)

    # -- client and cache helpers ------------------------------------------------

    def _client(self) -> ZoomClient:
        credentials = ZoomCredentials.from_services(self.services)
        provider = _provider_for(self.services, credentials)
        return ZoomClient(
            provider,
            http=self.services.http,
            policy=getattr(self.services, "policy", None),
            max_retries=self._int_setting("max_retries", minimum=0, maximum=5),
            sleep=self._sleep,
        )

    def _cached(self, key: str, ttl: int, fetch: Callable[[], Any]) -> tuple[Any, str, bool]:
        entry = self.cache.get(key, ttl)
        if entry is not None and entry.get("fresh"):
            return entry.get("value"), str(entry.get("fetched_at") or iso_utc(self._clock())), True
        value = fetch()
        fetched_at = iso_utc(self._clock())
        self.cache.set(key, value, ttl=ttl, fetched_at=fetched_at)
        return value, fetched_at, False

    # -- time helpers ------------------------------------------------------------

    @staticmethod
    def _display_times(value: Any, timezone: ZoneInfo) -> tuple[Any, str | None]:
        if not isinstance(value, str) or not value.strip():
            return value, None
        text = value.strip()
        candidate = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
        try:
            parsed = datetime.fromisoformat(candidate)
        except ValueError:
            return text, None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        utc_text = parsed.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        local_text = parsed.astimezone(timezone).isoformat(timespec="seconds")
        return utc_text, local_text

    @staticmethod
    def _parse_start_time(value: str, timezone: ZoneInfo) -> tuple[str, bool]:
        raw = str(value or "").strip()
        if not raw:
            raise ZoomError(
                "start_time is required as an ISO 8601 date-time, for example "
                "'2027-01-05T15:00:00Z' or '2027-01-05T10:00:00' with a timezone.",
                reason="invalid_arguments",
            )
        candidate = raw[:-1] + "+00:00" if raw.endswith(("Z", "z")) else raw
        try:
            parsed = datetime.fromisoformat(candidate)
        except ValueError as exc:
            raise ZoomError(
                f"start_time '{raw}' is not a valid ISO 8601 date-time. Use a form like "
                "'2027-01-05T15:00:00Z' or '2027-01-05T10:00:00'.",
                reason="invalid_arguments",
            ) from exc
        was_naive = parsed.tzinfo is None
        if was_naive:
            parsed = parsed.replace(tzinfo=timezone)
        utc_value = parsed.astimezone(UTC)
        if not 1970 <= utc_value.year <= 2100:
            raise ZoomError(
                "start_time must be between 1970 and 2100.", reason="invalid_arguments"
            )
        return utc_value.strftime("%Y-%m-%dT%H:%M:%SZ"), was_naive

    @staticmethod
    def _parse_date(value: Any, field: str) -> date:
        raw = str(value or "").strip()
        try:
            if len(raw) != 10:
                raise ValueError("not a YYYY-MM-DD date")
            return date.fromisoformat(raw)
        except ValueError as exc:
            raise ZoomError(
                f"{field} must be a date in YYYY-MM-DD format (got '{raw}').",
                reason="invalid_arguments",
            ) from exc

    @staticmethod
    def _validate_duration(duration: Any) -> int:
        if isinstance(duration, bool) or not isinstance(duration, int):
            raise ZoomError(
                "duration must be an integer number of minutes between 1 and 1440.",
                reason="invalid_arguments",
            )
        if not 1 <= duration <= 1440:
            raise ZoomError(
                "duration must be between 1 and 1440 minutes (24 hours).",
                reason="invalid_arguments",
            )
        return duration

    @staticmethod
    def _meeting_settings(
        *,
        waiting_room: bool | None,
        join_before_host: bool | None,
        mute_upon_entry: bool | None,
        auto_recording: str | None,
        host_video: bool | None,
        participant_video: bool | None,
    ) -> dict[str, Any]:
        settings: dict[str, Any] = {}
        for key, value in (
            ("waiting_room", waiting_room),
            ("join_before_host", join_before_host),
            ("mute_upon_entry", mute_upon_entry),
            ("auto_recording", auto_recording),
            ("host_video", host_video),
            ("participant_video", participant_video),
        ):
            if value is None:
                continue
            if key in ("waiting_room", "join_before_host", "mute_upon_entry", "host_video", "participant_video"):
                if not isinstance(value, bool):
                    raise ZoomError(f"{key} must be true or false.", reason="invalid_arguments")
            if key == "auto_recording":
                text = str(value).strip().lower()
                if text not in _AUTO_RECORDING_VALUES:
                    raise ZoomError(
                        "auto_recording must be 'none', 'local' or 'cloud'.",
                        reason="invalid_arguments",
                    )
                value = text
            settings[key] = value
        return settings

    # -- meetings ----------------------------------------------------------------

    def _meeting_summary(self, meeting: dict[str, Any], timezone: ZoneInfo) -> dict[str, Any]:
        start_utc, start_local = self._display_times(meeting.get("start_time"), timezone)
        raw_type = meeting.get("type")
        type_name = MEETING_TYPE_NAMES.get(raw_type, "unknown") if isinstance(raw_type, int) else "unknown"
        return {
            "id": meeting.get("id"),
            "uuid": meeting.get("uuid"),
            "topic": meeting.get("topic"),
            "type": raw_type,
            "type_name": type_name,
            "start_time": start_utc,
            "start_time_local": start_local,
            "timezone": meeting.get("timezone"),
            "duration_minutes": meeting.get("duration"),
            "agenda": meeting.get("agenda"),
            "created_at": meeting.get("created_at"),
            "join_url": meeting.get("join_url"),
        }

    def meetings(
        self,
        *,
        type: str = "upcoming",
        limit: int = 25,
        timezone: str | None = None,
    ) -> dict[str, Any]:
        """List the user's meetings (``upcoming``, ``scheduled``, ``live``, ``previous`` ...)."""
        filter_key = str(type or "upcoming").strip().lower()
        if filter_key not in MEETING_QUERY_TYPES:
            raise ZoomError(
                "type must be one of: " + ", ".join(MEETING_QUERY_TYPES) + ".",
                reason="invalid_arguments",
            )
        zoom_type = MEETING_QUERY_TYPES[filter_key]
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 300:
            raise ZoomError("limit must be an integer between 1 and 300.", reason="invalid_arguments")
        tz_name, tz = self._timezone(timezone)
        page_size = min(300, limit)
        client = self._client()
        collected: list[dict[str, Any]] = []
        fetched_ats: list[str] = []
        cached_flags: list[bool] = []
        next_token = ""
        total_records: Any = None
        pages = 0
        while True:
            params: dict[str, Any] = {"type": zoom_type, "page_size": page_size}
            if next_token:
                params["next_page_token"] = next_token
            cache_key = f"meetings:{zoom_type}:{page_size}:{next_token}"

            def fetch(current_params: dict[str, Any] = params) -> Any:
                return client.request_json("GET", "/users/me/meetings", params=current_params)

            try:
                payload, fetched_at, cached = self._cached(
                    cache_key, self._meetings_ttl(), fetch
                )
            except ZoomError:
                raise
            if not isinstance(payload, dict):
                raise ZoomError(
                    "Zoom returned an unexpected meetings response.", reason="invalid_response"
                )
            if total_records is None:
                total_records = payload.get("total_records")
            page_items = payload.get("meetings")
            if isinstance(page_items, list):
                collected.extend(item for item in page_items if isinstance(item, dict))
            fetched_ats.append(fetched_at)
            cached_flags.append(cached)
            next_token = str(payload.get("next_page_token") or "")
            pages += 1
            if not next_token or len(collected) >= limit or pages >= _MAX_PAGES:
                break
        items = collected[:limit]
        has_more = bool(next_token) or len(collected) > limit
        return {
            "type": filter_key,
            "timezone": tz_name,
            "count": len(items),
            "total_records": total_records if isinstance(total_records, int) else len(collected),
            "has_more": has_more,
            "next_page_token": next_token or None,
            "meetings": [self._meeting_summary(item, tz) for item in items],
            "fetched_at": fetched_ats[0] if fetched_ats else iso_utc(self._clock()),
            "cached": bool(cached_flags) and all(cached_flags),
            "source": "Zoom API v2 (/users/me/meetings)",
        }

    def create_meeting(
        self,
        *,
        topic: str,
        start_time: str,
        duration: int = 60,
        timezone: str | None = None,
        agenda: str | None = None,
        waiting_room: bool | None = None,
        join_before_host: bool | None = None,
        mute_upon_entry: bool | None = None,
        auto_recording: str | None = None,
        host_video: bool | None = None,
        participant_video: bool | None = None,
    ) -> dict[str, Any]:
        """Create a scheduled Zoom meeting (type 2)."""
        clean_topic = str(topic or "").strip()
        if not clean_topic:
            raise ZoomError("topic is required and cannot be blank.", reason="invalid_arguments")
        if len(clean_topic) > 300:
            raise ZoomError("topic must be 300 characters or fewer.", reason="invalid_arguments")
        minutes = self._validate_duration(duration)
        tz_name, tz = self._timezone(timezone)
        utc_start, _ = self._parse_start_time(start_time, tz)
        settings = self._meeting_settings(
            waiting_room=waiting_room,
            join_before_host=join_before_host,
            mute_upon_entry=mute_upon_entry,
            auto_recording=auto_recording,
            host_video=host_video,
            participant_video=participant_video,
        )
        body: dict[str, Any] = {
            "topic": clean_topic,
            "type": 2,
            "start_time": utc_start,
            "duration": minutes,
            "timezone": tz_name,
        }
        if agenda is not None:
            body["agenda"] = str(agenda)
        if settings:
            body["settings"] = settings
        payload = self._client().request_json("POST", "/users/me/meetings", json_body=body)
        self.cache.delete_prefix("meetings:")
        if not isinstance(payload, dict):
            raise ZoomError(
                "Zoom returned an unexpected create-meeting response.", reason="invalid_response"
            )
        start_utc, start_local = self._display_times(payload.get("start_time"), tz)
        response_settings = payload.get("settings")
        picked_settings = (
            {key: response_settings.get(key) for key in _MEETING_SETTING_KEYS if key in response_settings}
            if isinstance(response_settings, dict)
            else {}
        )
        return {
            "created": True,
            "id": payload.get("id"),
            "uuid": payload.get("uuid"),
            "topic": payload.get("topic"),
            "type": payload.get("type"),
            "start_time": start_utc,
            "start_time_local": start_local,
            "timezone": payload.get("timezone") or tz_name,
            "duration_minutes": payload.get("duration"),
            "agenda": payload.get("agenda"),
            "join_url": payload.get("join_url"),
            "password": payload.get("password"),
            "host_email": payload.get("host_email"),
            "created_at": payload.get("created_at"),
            "settings": picked_settings,
            "fetched_at": iso_utc(self._clock()),
            "note": "Zoom's host start_url is intentionally not returned because it embeds a host launch token.",
        }

    def update_meeting(
        self,
        *,
        meeting_id: int | str,
        topic: str | None = None,
        start_time: str | None = None,
        duration: int | None = None,
        timezone: str | None = None,
        agenda: str | None = None,
        waiting_room: bool | None = None,
        join_before_host: bool | None = None,
        mute_upon_entry: bool | None = None,
        auto_recording: str | None = None,
        host_video: bool | None = None,
        participant_video: bool | None = None,
    ) -> dict[str, Any]:
        """Update selected fields of a scheduled meeting (PATCH, HTTP 204)."""
        raw_id = str(meeting_id).strip() if meeting_id is not None else ""
        if not raw_id:
            raise ZoomError("meeting_id is required.", reason="invalid_arguments")
        body: dict[str, Any] = {}
        changes: list[str] = []
        if topic is not None:
            clean_topic = str(topic).strip()
            if not clean_topic:
                raise ZoomError("topic cannot be blank.", reason="invalid_arguments")
            if len(clean_topic) > 300:
                raise ZoomError("topic must be 300 characters or fewer.", reason="invalid_arguments")
            body["topic"] = clean_topic
            changes.append("topic")
        if duration is not None:
            body["duration"] = self._validate_duration(duration)
            changes.append("duration")
        if timezone is not None or start_time is not None:
            tz_name, tz = self._timezone(timezone)
            if start_time is not None:
                utc_start, was_naive = self._parse_start_time(start_time, tz)
                body["start_time"] = utc_start
                changes.append("start_time")
                if timezone is not None or was_naive:
                    body["timezone"] = tz_name
                    if timezone is not None:
                        changes.append("timezone")
            elif timezone is not None:
                body["timezone"] = tz_name
                changes.append("timezone")
        if agenda is not None:
            body["agenda"] = str(agenda)
            changes.append("agenda")
        settings = self._meeting_settings(
            waiting_room=waiting_room,
            join_before_host=join_before_host,
            mute_upon_entry=mute_upon_entry,
            auto_recording=auto_recording,
            host_video=host_video,
            participant_video=participant_video,
        )
        if settings:
            body["settings"] = settings
            changes.extend(f"settings.{key}" for key in settings)
        if not body:
            raise ZoomError(
                "No changes were supplied. Provide at least one of topic, start_time, "
                "duration, timezone, agenda or a meeting setting.",
                reason="invalid_arguments",
            )
        self._client().request_json(
            "PATCH", f"/meetings/{encode_meeting_id(raw_id)}", json_body=body
        )
        self.cache.delete_prefix("meetings:")
        return {
            "updated": True,
            "meeting_id": meeting_id,
            "changes": changes,
            "fetched_at": iso_utc(self._clock()),
            "note": "Zoom returns HTTP 204 No Content for a successful update; the changed values are not echoed back by the API.",
        }

    def delete_meeting(self, *, meeting_id: int | str) -> dict[str, Any]:
        """Delete a scheduled meeting (DELETE, HTTP 204)."""
        raw_id = str(meeting_id).strip() if meeting_id is not None else ""
        if not raw_id:
            raise ZoomError("meeting_id is required.", reason="invalid_arguments")
        self._client().request_json("DELETE", f"/meetings/{encode_meeting_id(raw_id)}")
        self.cache.delete_prefix("meetings:")
        return {
            "deleted": True,
            "meeting_id": meeting_id,
            "fetched_at": iso_utc(self._clock()),
            "note": "Zoom returns HTTP 204 No Content for a successful delete.",
        }

    # -- recordings --------------------------------------------------------------

    def _recording_summary(self, meeting: dict[str, Any], timezone: ZoneInfo) -> dict[str, Any]:
        raw_files = meeting.get("recording_files")
        raw_files = raw_files if isinstance(raw_files, list) else []
        files: list[dict[str, Any]] = []
        for item in raw_files:
            if not isinstance(item, dict):
                continue
            size = item.get("file_size")
            size_value = size if isinstance(size, (int, float)) and not isinstance(size, bool) else None
            files.append(
                {
                    "id": item.get("id"),
                    "file_type": item.get("file_type"),
                    "file_extension": item.get("file_extension"),
                    "recording_type": item.get("recording_type"),
                    "status": item.get("status"),
                    "recording_start": item.get("recording_start"),
                    "recording_end": item.get("recording_end"),
                    "file_size_bytes": size_value,
                    "size_mb": round(size_value / 1_048_576, 2) if size_value is not None else None,
                    "download_url": item.get("download_url"),
                    "play_url": item.get("play_url"),
                    "is_transcript": _is_transcript_file(item),
                }
            )
        start_utc, start_local = self._display_times(meeting.get("start_time"), timezone)
        return {
            "id": meeting.get("id"),
            "uuid": meeting.get("uuid"),
            "topic": meeting.get("topic"),
            "type": meeting.get("type"),
            "start_time": start_utc,
            "start_time_local": start_local,
            "duration_minutes": meeting.get("duration"),
            "total_size_bytes": meeting.get("total_size"),
            "recording_count": meeting.get("recording_count"),
            "share_url": meeting.get("share_url"),
            "transcript_status": transcript_status(raw_files),
            "files": files,
        }

    def recordings(
        self,
        *,
        from_date: str | None = None,
        to_date: str | None = None,
        limit: int = 25,
        timezone: str | None = None,
    ) -> dict[str, Any]:
        """List cloud recordings in a date range (at most 31 days, Zoom's one-month window)."""
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 300:
            raise ZoomError("limit must be an integer between 1 and 300.", reason="invalid_arguments")
        tz_name, tz = self._timezone(timezone)
        today = datetime.fromtimestamp(self._clock(), tz=UTC).date()
        end = self._parse_date(to_date, "to_date") if to_date not in (None, "") else today
        if from_date not in (None, ""):
            start = self._parse_date(from_date, "from_date")
        else:
            lookback = self._int_setting("recording_lookback_days", minimum=1, maximum=_MAX_RANGE_DAYS)
            start = date.fromordinal(end.toordinal() - lookback)
        if start > end:
            raise ZoomError(
                f"from_date ({start.isoformat()}) must not be after to_date ({end.isoformat()}).",
                reason="invalid_arguments",
            )
        span_days = (end - start).days
        if span_days > _MAX_RANGE_DAYS:
            raise ZoomError(
                f"Zoom's cloud recording list covers at most a one-month window ({_MAX_RANGE_DAYS} days); "
                f"the requested range {start.isoformat()}..{end.isoformat()} spans {span_days} days. "
                "Narrow the date range or make separate calls.",
                reason="invalid_arguments",
            )
        page_size = min(300, limit)
        client = self._client()
        collected: list[dict[str, Any]] = []
        fetched_ats: list[str] = []
        cached_flags: list[bool] = []
        next_token = ""
        total_records: Any = None
        pages = 0
        while True:
            params: dict[str, Any] = {
                "from": start.isoformat(),
                "to": end.isoformat(),
                "page_size": page_size,
            }
            if next_token:
                params["next_page_token"] = next_token
            cache_key = f"recordings:list:{start.isoformat()}:{end.isoformat()}:{page_size}:{next_token}"

            def fetch(current_params: dict[str, Any] = params) -> Any:
                return client.request_json("GET", "/users/me/recordings", params=current_params)

            payload, fetched_at, cached = self._cached(cache_key, self._recordings_ttl(), fetch)
            if not isinstance(payload, dict):
                raise ZoomError(
                    "Zoom returned an unexpected recordings response.", reason="invalid_response"
                )
            if total_records is None:
                total_records = payload.get("total_records")
            page_items = payload.get("meetings")
            if isinstance(page_items, list):
                collected.extend(item for item in page_items if isinstance(item, dict))
            fetched_ats.append(fetched_at)
            cached_flags.append(cached)
            next_token = str(payload.get("next_page_token") or "")
            pages += 1
            if not next_token or len(collected) >= limit or pages >= _MAX_PAGES:
                break
        items = collected[:limit]
        has_more = bool(next_token) or len(collected) > limit
        return {
            "from": start.isoformat(),
            "to": end.isoformat(),
            "timezone": tz_name,
            "count": len(items),
            "total_records": total_records if isinstance(total_records, int) else len(collected),
            "has_more": has_more,
            "next_page_token": next_token or None,
            "meetings": [self._recording_summary(item, tz) for item in items],
            "fetched_at": fetched_ats[0] if fetched_ats else iso_utc(self._clock()),
            "cached": bool(cached_flags) and all(cached_flags),
            "source": "Zoom API v2 (/users/me/recordings)",
        }

    def _recording_detail(self, meeting_id: int | str) -> tuple[dict[str, Any], str, bool]:
        raw_id = str(meeting_id).strip() if meeting_id is not None else ""
        if not raw_id:
            raise ZoomError("meeting_id is required.", reason="invalid_arguments")
        client = self._client()
        cache_key = f"recordings:meeting:{raw_id}"

        def fetch() -> Any:
            return client.request_json("GET", f"/meetings/{encode_meeting_id(raw_id)}/recordings")

        payload, fetched_at, cached = self._cached(cache_key, self._recordings_ttl(), fetch)
        if not isinstance(payload, dict):
            raise ZoomError(
                "Zoom returned an unexpected recording response.", reason="invalid_response"
            )
        return payload, fetched_at, cached

    # -- transcripts -------------------------------------------------------------

    def transcript(
        self,
        meeting_id: int | str,
        *,
        recording_id: str | None = None,
        save_path: str | None = None,
        save_format: str = "text",
    ) -> dict[str, Any]:
        """Fetch, download, parse and optionally save a recording's WebVTT transcript."""
        detail, recording_fetched_at, recording_cached = self._recording_detail(meeting_id)
        raw_files = detail.get("recording_files")
        files = [item for item in raw_files if isinstance(item, dict)] if isinstance(raw_files, list) else []
        candidates = [item for item in files if _is_transcript_file(item)]
        if recording_id not in (None, ""):
            wanted = str(recording_id).strip()
            matching = [item for item in candidates if str(item.get("id") or "") == wanted]
            if not matching:
                other = next((item for item in files if str(item.get("id") or "") == wanted), None)
                if other is not None:
                    raise ZoomError(
                        f"Recording file {wanted} is not a transcript file "
                        f"(file_type={other.get('file_type')!r}, recording_type={other.get('recording_type')!r}). "
                        "Pass the id of a transcript file listed by zoom_recordings.",
                        reason="invalid_arguments",
                    )
                raise ZoomError(
                    f"No transcript file with recording_id '{wanted}' was found for meeting {meeting_id}.",
                    reason="invalid_arguments",
                )
            candidates = matching
        if not candidates:
            topic = detail.get("topic") or "recording"
            raise ZoomError(
                f"Meeting {meeting_id} ({topic}) has no transcript file in its cloud recordings "
                f"({len(files)} file(s) found). Cloud recording transcription may be disabled or "
                "the transcript may not have been generated.",
                reason="no_transcript",
            )
        completed = [item for item in candidates if str(item.get("status") or "").strip().lower() == "completed"]
        selected = completed[0] if completed else candidates[0]
        status_text = str(selected.get("status") or "").strip().lower()
        if status_text and status_text != "completed":
            raise ZoomError(
                f"The transcript for meeting {meeting_id} is not ready yet (status: {status_text}). "
                "Zoom is still processing the recording; try again later.",
                reason="transcript_not_ready",
            )
        download_url = str(selected.get("download_url") or "").strip()
        if not download_url:
            raise ZoomError(
                f"The transcript file for meeting {meeting_id} has no download_url. Zoom on-premise "
                "recordings return file_path instead of download_url; this plugin downloads only "
                "Zoom cloud transcripts that expose a download_url.",
                reason="no_download_url",
            )
        file_id = str(selected.get("id") or f"url-{hashlib.sha256(download_url.encode()).hexdigest()[:16]}")
        cache_key = f"transcript:{file_id}"
        client = self._client()

        def fetch_vtt() -> dict[str, Any]:
            downloaded = client.download(download_url)
            raw_bytes = downloaded.get("body") or b""
            try:
                vtt_text = bytes(raw_bytes).decode("utf-8-sig")
            except UnicodeDecodeError:
                vtt_text = bytes(raw_bytes).decode("utf-8", "replace")
            return {
                "vtt": vtt_text,
                "content_type": downloaded.get("content_type") or "",
                "bytes": len(raw_bytes),
            }

        cached_vtt, transcript_fetched_at, transcript_cached = self._cached(
            cache_key, self._transcript_ttl(), fetch_vtt
        )
        if not isinstance(cached_vtt, dict):
            raise ZoomError("Cached transcript data was unreadable.", reason="invalid_response")
        raw_vtt = str(cached_vtt.get("vtt") or "")
        content_type = str(cached_vtt.get("content_type") or "")
        looks_like_vtt = "-->" in raw_vtt or raw_vtt.lstrip("\ufeff \t\r\n").upper().startswith("WEBVTT")
        if not looks_like_vtt:
            raise ZoomError(
                "Zoom returned content that is not a WebVTT transcript "
                f"(content-type: {content_type or 'unknown'}; {len(raw_vtt)} characters).",
                reason="invalid_transcript",
            )
        parsed = parse_vtt(raw_vtt)
        if parsed["cue_count"] == 0:
            raise ZoomError(
                "The Zoom transcript file contained no WebVTT cues to parse.",
                reason="invalid_transcript",
            )
        result: dict[str, Any] = {
            "meeting_id": meeting_id,
            "meeting_uuid": detail.get("uuid"),
            "topic": detail.get("topic"),
            "recording_file_id": selected.get("id"),
            "file_type": selected.get("file_type"),
            "file_extension": selected.get("file_extension"),
            "recording_type": selected.get("recording_type"),
            "recording_start": selected.get("recording_start"),
            "recording_end": selected.get("recording_end"),
            "cue_count": parsed["cue_count"],
            "turn_count": parsed["turn_count"],
            "speaker_count": parsed["speaker_count"],
            "speakers": parsed["speakers"],
            "duration_seconds": parsed["duration_seconds"],
            "turns": parsed["turns"],
            "text": parsed["text"],
            "plain_text": parsed["plain_text"],
            "char_count": len(parsed["text"]),
            "fetched_at": transcript_fetched_at,
            "cached": bool(transcript_cached),
            "recording_cached": bool(recording_cached),
            "recording_fetched_at": recording_fetched_at,
            "saved_to": None,
            "source": "Zoom API v2 (/meetings/{meetingId}/recordings) + WebVTT download",
        }
        if save_path not in (None, ""):
            content = self._transcript_content(parsed, raw_vtt, save_format)
            saved = self._save_text(save_path, content)
            result["saved_to"] = saved["path"]
            result["saved_format"] = str(save_format or "text").strip().lower()
            result["saved_chars"] = saved["chars"]
            result["saved_bytes"] = saved["bytes"]
        return result

    @staticmethod
    def _transcript_content(parsed: dict[str, Any], raw_vtt: str, save_format: str) -> str:
        fmt = str(save_format or "text").strip().lower()
        if fmt == "text":
            return str(parsed["text"])
        if fmt == "turns":
            return format_turns(parsed["turns"])
        if fmt == "vtt":
            return raw_vtt
        raise ZoomError(
            "save_format must be 'text', 'turns' or 'vtt'.", reason="invalid_arguments"
        )

    def _save_text(self, save_path: str, content: str) -> dict[str, Any]:
        raw = str(save_path or "").strip()
        if not raw:
            raise ZoomError("save_path cannot be blank.", reason="invalid_arguments")
        given = Path(raw).expanduser()
        try:
            if given.is_absolute():
                target = given.resolve()
            else:
                base = Path(self.services.data_dir).resolve()
                target = (base / given).resolve()
                try:
                    target.relative_to(base)
                except ValueError as exc:
                    raise ZoomError(
                        "A relative save_path must stay inside the plugin data directory "
                        f"({base}); use an absolute path to save elsewhere.",
                        reason="invalid_arguments",
                    ) from exc
        except OSError as exc:
            raise ZoomError(
                f"save_path '{raw}' could not be resolved ({type(exc).__name__}).",
                reason="invalid_arguments",
            ) from exc
        if target == self.cache.path.resolve():
            raise ZoomError(
                "save_path cannot be the plugin's own cache file.", reason="invalid_arguments"
            )
        if target.exists() and target.is_dir():
            raise ZoomError(f"save_path is a directory: {target}", reason="invalid_arguments")
        policy = getattr(self.services, "policy", None)
        if policy is not None:
            try:
                refusal = policy.check_write(str(target))
            except Exception as exc:  # noqa: BLE001 - policy failure denies by default
                raise ZoomError(
                    f"Host policy could not approve writing the transcript to {target} "
                    f"({type(exc).__name__}).",
                    reason="policy_denied",
                ) from exc
            if refusal:
                raise ZoomError(
                    f"Host policy denied writing the transcript to {target}: {refusal}",
                    reason="policy_denied",
                )
            part = target.with_name(target.name + ".part")
            try:
                part_refusal = policy.check_write(str(part))
            except Exception as exc:  # noqa: BLE001
                raise ZoomError(
                    f"Host policy could not approve writing the transcript to {target} "
                    f"({type(exc).__name__}).",
                    reason="policy_denied",
                ) from exc
            if part_refusal:
                raise ZoomError(
                    f"Host policy denied writing the transcript to {target}: {part_refusal}",
                    reason="policy_denied",
                )
        else:
            part = target.with_name(target.name + ".part")
        encoded = content.encode("utf-8")
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            part.write_bytes(encoded)
            os.replace(part, target)
        except OSError as exc:
            try:
                part.unlink(missing_ok=True)
            except OSError:
                pass
            raise ZoomError(
                f"Could not write transcript to {target} ({type(exc).__name__}: {exc}).",
                reason="write_failed",
            ) from exc
        return {"path": str(target), "chars": len(content), "bytes": len(encoded)}

    # -- participants ------------------------------------------------------------

    def participants(self, meeting_id: int | str, *, limit: int = 100) -> dict[str, Any]:
        """Fetch Zoom's past-meeting participants report for a meeting ID or UUID."""
        raw_id = str(meeting_id).strip() if meeting_id is not None else ""
        if not raw_id:
            raise ZoomError("meeting_id is required.", reason="invalid_arguments")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 300:
            raise ZoomError("limit must be an integer between 1 and 300.", reason="invalid_arguments")
        page_size = min(300, limit)
        client = self._client()
        collected: list[dict[str, Any]] = []
        fetched_ats: list[str] = []
        cached_flags: list[bool] = []
        next_token = ""
        total_records: Any = None
        pages = 0
        path = f"/report/meetings/{encode_meeting_id(raw_id)}/participants"
        while True:
            params: dict[str, Any] = {"page_size": page_size}
            if next_token:
                params["next_page_token"] = next_token
            cache_key = f"participants:{raw_id}:{page_size}:{next_token}"

            def fetch(current_params: dict[str, Any] = params, api_path: str = path) -> Any:
                return client.request_json("GET", api_path, params=current_params)

            try:
                payload, fetched_at, cached = self._cached(
                    cache_key, self._recordings_ttl(), fetch
                )
            except ZoomError as exc:
                if exc.reason == "not_found":
                    raise ZoomError(
                        f"Zoom has no participant report for meeting {raw_id}: the meeting may not "
                        "have ended, may have had fewer than two participants (including the host), "
                        f"or the report may be unavailable or expired. ({exc})",
                        reason="not_found",
                        status=exc.status,
                    ) from exc
                raise
            if not isinstance(payload, dict):
                raise ZoomError(
                    "Zoom returned an unexpected participants response.", reason="invalid_response"
                )
            if total_records is None:
                total_records = payload.get("total_records")
            page_items = payload.get("participants")
            if isinstance(page_items, list):
                collected.extend(item for item in page_items if isinstance(item, dict))
            fetched_ats.append(fetched_at)
            cached_flags.append(cached)
            next_token = str(payload.get("next_page_token") or "")
            pages += 1
            if not next_token or len(collected) >= limit or pages >= _MAX_PAGES:
                break
        items = collected[:limit]
        participants = [
            {
                "name": item.get("name"),
                "email": item.get("user_email") or item.get("email") or None,
                "user_id": item.get("user_id") or None,
                "participant_id": item.get("participant_user_id") or item.get("id") or None,
                "registrant_id": item.get("registrant_id") or None,
                "join_time": item.get("join_time"),
                "leave_time": item.get("leave_time"),
                "duration_seconds": item.get("duration"),
                "status": item.get("status"),
            }
            for item in items
        ]
        return {
            "meeting_id": meeting_id,
            "count": len(participants),
            "total_records": total_records if isinstance(total_records, int) else len(collected),
            "has_more": bool(next_token) or len(collected) > limit,
            "next_page_token": next_token or None,
            "participants": participants,
            "fetched_at": fetched_ats[0] if fetched_ats else iso_utc(self._clock()),
            "cached": bool(cached_flags) and all(cached_flags),
            "source": "Zoom API v2 (/report/meetings/{meetingId}/participants)",
            "note": (
                "Zoom's participants report covers past meetings with at least two participants. "
                "Names and emails for external guests may be limited by account privacy settings, "
                "and reports can be unavailable for very old, expired or single-participant meetings."
            ),
        }

    # -- status ------------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        """Local configuration/token/cache status; makes no network request."""
        missing = missing_env(self.services)
        out: dict[str, Any] = {
            "configured": not missing,
            "missing_env": missing,
            "required_env": list(REQUIRED_ENV),
            "token_cached": False,
            "token_expires_in_seconds": None,
            "scope": None,
            "default_timezone": str(self._raw_setting("default_timezone") or "UTC"),
            "cache_file": str(self.cache.path),
            "settings": {
                key: self._raw_setting(key) for key in DEFAULT_SETTINGS
            },
        }
        if not missing:
            try:
                credentials = ZoomCredentials.from_services(self.services)
            except ZoomError:
                credentials = None
            if credentials is not None:
                cached = _provider_for(self.services, credentials).cached_status()
                out["token_cached"] = cached["token_cached"]
                out["token_expires_in_seconds"] = cached["expires_in_seconds"]
                out["scope"] = cached["scope"]
        return out
