"""Slack workspace operations for the slack-tools plugin.

:class:`SlackService` wraps the Web API transport (:mod:`slack_client`), the SQLite cache
(:mod:`cache`) and the export renderer (:mod:`export`):

- channel names resolve to ids through a cached, fully paginated ``conversations.list``
- user ids resolve to display names through a cached, fully paginated ``users.list``
- history / thread / search / post call the matching Web API method and map Slack's
  response shapes into compact dictionaries
- :meth:`SlackService.export` pages through history over a time window and produces a
  day-grouped Markdown + JSON transcript, inline or written to policy-checked paths
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from datetime import date, datetime, timezone
from typing import Any, Iterable, Mapping
from zoneinfo import ZoneInfo

from . import export as export_mod
from .cache import SqliteCache
from .slack_client import SlackClient, SlackError, scrub_tokens

BOT_TOKEN_ENV = "EVA_SLACK_BOT_TOKEN"
USER_TOKEN_ENV = "EVA_SLACK_USER_TOKEN"
PLUGIN_VERSION = "0.1.0"

DEFAULT_LIMIT = 50
MAX_PAGE_LIMIT = 200
DEFAULT_CACHE_TTL = 900
DEFAULT_MAX_EXPORT_MESSAGES = 2000
MIN_EXPORT_MESSAGES = 1
MAX_EXPORT_MESSAGES_LIMIT = 20000
DEFAULT_TIMEZONE = "UTC"
DEFAULT_RATE_LIMIT_MAX_WAIT = 15
MAX_RATE_LIMIT_MAX_WAIT = 120
MAX_CHANNEL_PAGES = 50
MAX_USER_PAGES = 50
MAX_EXPORT_PAGES = 200
MAX_EXPORT_THREADS = 50
MAX_MESSAGE_CHARS = 40000
MAX_SEARCH_QUERY_CHARS = 1000

CHANNEL_ID_RE = re.compile(r"^[CGD][A-Z0-9]{6,}$")
TS_RE = re.compile(r"^\d{1,12}(?:\.\d{1,9})?$")
DATE_ONLY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


# ── settings ───────────────────────────────────────────────────────────────────


def _raw_setting(services: Any, key: str, default: object) -> object:
    try:
        value = services.settings.get(key, default)
    except Exception:
        return default
    return default if value is None else value


def _int_setting(services: Any, key: str, default: int, low: int, high: int) -> int:
    value = _raw_setting(services, key, default)
    try:
        number = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        number = default
    return max(low, min(high, number))


def load_config(services: Any) -> dict[str, Any]:
    """Read the plugin's settings with safe defaults and bounds."""
    tz_name = str(_raw_setting(services, "timezone", DEFAULT_TIMEZONE) or "").strip()
    if not tz_name:
        tz_name = DEFAULT_TIMEZONE
    return {
        "channels_cache_ttl_seconds": _int_setting(
            services, "channels_cache_ttl_seconds", DEFAULT_CACHE_TTL, 0, 86400
        ),
        "users_cache_ttl_seconds": _int_setting(
            services, "users_cache_ttl_seconds", DEFAULT_CACHE_TTL, 0, 86400
        ),
        "default_limit": _int_setting(services, "default_limit", DEFAULT_LIMIT, 1, MAX_PAGE_LIMIT),
        "max_export_messages": _int_setting(
            services,
            "max_export_messages",
            DEFAULT_MAX_EXPORT_MESSAGES,
            MIN_EXPORT_MESSAGES,
            MAX_EXPORT_MESSAGES_LIMIT,
        ),
        "timezone": tz_name,
        "rate_limit_max_wait_seconds": _int_setting(
            services,
            "rate_limit_max_wait_seconds",
            DEFAULT_RATE_LIMIT_MAX_WAIT,
            0,
            MAX_RATE_LIMIT_MAX_WAIT,
        ),
    }


def resolve_timezone(name: object) -> tuple[ZoneInfo, str]:
    """Return ``(ZoneInfo, name)``; an unknown name falls back to UTC."""
    text = str(name or "").strip()
    try:
        return ZoneInfo(text), text
    except Exception:
        return ZoneInfo("UTC"), DEFAULT_TIMEZONE


def clamp(value: object, *, default: int, low: int, high: int) -> int:
    try:
        number = int(value) if value is not None else default
    except (TypeError, ValueError):
        number = default
    return max(low, min(high, number))


def iso_now(clock) -> str:
    return datetime.fromtimestamp(float(clock), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ── time helpers ───────────────────────────────────────────────────────────────


def parse_ts(
    value: object,
    *,
    tz: ZoneInfo,
    end_of_day: bool = False,
    label: str = "timestamp",
) -> str | None:
    """Normalise a Slack ts or ISO date/datetime into Slack's ``seconds.microseconds`` form.

    A numeric string is already a Slack ts and passes through. ``YYYY-MM-DD`` is the start
    of that day in *tz* (or 23:59:59.999999 for ``end_of_day=True``); ISO datetimes without
    an offset are interpreted in *tz*.
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if TS_RE.fullmatch(text):
        return text
    candidate = text.replace("Z", "+00:00").replace("z", "+00:00")
    try:
        if DATE_ONLY_RE.fullmatch(candidate):
            day = date.fromisoformat(candidate)
            if end_of_day:
                moment = datetime(
                    day.year, day.month, day.day, 23, 59, 59, 999999, tzinfo=tz
                )
            else:
                moment = datetime(day.year, day.month, day.day, 0, 0, 0, 0, tzinfo=tz)
        else:
            moment = datetime.fromisoformat(candidate)
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=tz)
    except ValueError as exc:
        raise ValueError(
            f"{label} must be a Slack timestamp like 1764547200.000100 or an ISO date/datetime "
            f"(YYYY-MM-DD or YYYY-MM-DDTHH:MM[:SS]); got {value!r}."
        ) from exc
    utc = moment.astimezone(timezone.utc)
    seconds = int(utc.timestamp())
    return f"{seconds}.{utc.microsecond:06d}"


def ts_to_datetime(ts: object) -> datetime | None:
    try:
        return datetime.fromtimestamp(float(str(ts)), tz=timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def ts_to_iso(ts: object) -> str | None:
    moment = ts_to_datetime(ts)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ") if moment is not None else None


def _ts_key(ts: object) -> float:
    try:
        return float(str(ts))
    except (TypeError, ValueError):
        return 0.0


def _int_or_none(value: object) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


# ── Slack object normalisation ─────────────────────────────────────────────────


def normalize_channel(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Map Slack's conversation object to the compact channel shape used everywhere."""
    topic = raw.get("topic")
    purpose = raw.get("purpose")
    if isinstance(topic, Mapping):
        topic_text = str(topic.get("value") or "")
    else:
        topic_text = str(topic or "")
    if isinstance(purpose, Mapping):
        purpose_text = str(purpose.get("value") or "")
    else:
        purpose_text = str(purpose or "")
    channel_id = str(raw.get("id") or "")
    name = str(raw.get("name") or raw.get("name_normalized") or "").strip() or channel_id
    return {
        "id": channel_id,
        "name": name,
        "is_private": bool(raw.get("is_private", False)),
        "is_archived": bool(raw.get("is_archived", False)),
        "is_member": bool(raw.get("is_member", False)),
        "topic": topic_text,
        "purpose": purpose_text,
        "member_count": _int_or_none(raw.get("num_members")),
    }


def normalize_member(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Map Slack's user object to the compact user shape (email only where visible)."""
    profile = raw.get("profile")
    profile = profile if isinstance(profile, Mapping) else {}
    email = profile.get("email")
    email_text = str(email).strip() if email else None
    real_name = profile.get("real_name") or raw.get("real_name")
    display_name = profile.get("display_name")
    title = profile.get("title")
    return {
        "id": str(raw.get("id") or ""),
        "name": raw.get("name"),
        "real_name": str(real_name) if real_name else None,
        "display_name": str(display_name) if display_name else None,
        "email": email_text or None,
        "is_bot": bool(raw.get("is_bot") or raw.get("is_app_user")),
        "deleted": bool(raw.get("deleted")),
        "title": str(title) if title else None,
        "timezone": raw.get("tz") or None,
    }


def member_display_name(member: Mapping[str, Any] | None) -> str:
    """Human-readable name for a normalised member: display name, real name, username, id."""
    if not isinstance(member, Mapping):
        return ""
    for key in ("display_name", "real_name", "name", "id"):
        value = str(member.get(key) or "").strip()
        if value:
            return value
    return ""


def channel_ref(channel: Mapping[str, Any]) -> dict[str, Any]:
    """Short channel reference included in tool results."""
    return {
        "id": channel.get("id"),
        "name": channel.get("name"),
        "is_private": bool(channel.get("is_private", False)),
    }


def _next_cursor(payload: Mapping[str, Any], *, nested: str | None = None) -> str | None:
    meta = payload.get("response_metadata")
    cursor = meta.get("next_cursor") if isinstance(meta, Mapping) else None
    if not cursor and nested:
        node = payload.get(nested)
        if isinstance(node, Mapping):
            pagination = node.get("pagination")
            if isinstance(pagination, Mapping):
                cursor = pagination.get("next_cursor")
    return str(cursor) if cursor else None


# ── service ────────────────────────────────────────────────────────────────────


class SlackService:
    """Slack workspace operations bound to one profile's services."""

    def __init__(
        self,
        services: Any,
        *,
        clock=time.time,
        sleep=time.sleep,
        client: SlackClient | None = None,
    ) -> None:
        self.services = services
        self._clock = clock if callable(clock) else (lambda: clock)
        self._sleep = sleep
        self.config = load_config(services)
        self._tz, self.timezone_name = resolve_timezone(self.config["timezone"])
        self.cache = SqliteCache(
            services.data_dir,
            services,
            clock=self._clock,
            filename="slack-cache.sqlite3",
        )
        self._client = client or SlackClient(
            services,
            sleep=sleep,
            rate_limit_max_wait=self.config["rate_limit_max_wait_seconds"],
        )

    # -- secrets & redaction ---------------------------------------------------

    def _secret(self, name: str) -> str:
        value = ""
        try:
            value = str(self.services.secrets.get(name) or "").strip()
        except Exception:
            value = ""
        if not value:
            try:
                value = str(os.environ.get(name) or "").strip()
            except Exception:
                value = ""
        return value

    def bot_token(self) -> str:
        return self._secret(BOT_TOKEN_ENV)

    def user_token(self) -> str:
        return self._secret(USER_TOKEN_ENV)

    def scrub(self, text: object) -> str:
        out = scrub_tokens(text, (self.bot_token(), self.user_token()))
        redaction = getattr(self.services, "redaction", None)
        if redaction is not None:
            try:
                out = redaction.redact(out)
            except Exception:
                pass
        return out

    def _require_bot(self) -> str:
        token = self.bot_token()
        if not token:
            raise SlackError(
                "Slack bot token is not configured. Add EVA_SLACK_BOT_TOKEN (xoxb-...) to the "
                "profile's .env through Eva secrets; the Slack app needs channels:read, "
                "groups:read, channels:history, groups:history, chat:write and users:read.",
                "not_configured",
            )
        return token

    def _require_user(self) -> str:
        token = self.user_token()
        if not token:
            raise SlackError(
                "slack_search needs a Slack user token: set EVA_SLACK_USER_TOKEN (xoxp-...) with "
                "the search:read scope in the profile's .env through Eva secrets. The bot token "
                "(EVA_SLACK_BOT_TOKEN) cannot call search.messages.",
                "missing_user_token",
            )
        return token

    # -- cache helpers ----------------------------------------------------------

    @staticmethod
    def _fingerprint(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]

    def _cache_get(self, key: str, ttl: int) -> object | None:
        if ttl <= 0:
            return None
        hit = self.cache.get(key, ttl)
        if hit is None:
            return None
        value, fresh = hit
        return value if fresh else None

    def _cached_channels(self) -> list[dict[str, Any]]:
        token = self.bot_token()
        if not token:
            return []
        ttl = self.config["channels_cache_ttl_seconds"]
        cached = self._cache_get(f"channels:{self._fingerprint(token)}", ttl)
        if isinstance(cached, Mapping) and isinstance(cached.get("channels"), list):
            return [item for item in cached["channels"] if isinstance(item, dict)]
        return []

    # -- channels ---------------------------------------------------------------

    def list_channels(
        self,
        *,
        limit: object = None,
        cursor: str | None = None,
        include_private: bool = True,
        include_archived: bool = False,
    ) -> dict[str, Any]:
        """One page of conversations the token can see (Slack cursor pagination)."""
        token = self._require_bot()
        page_size = clamp(
            limit, default=self.config["default_limit"], low=1, high=MAX_PAGE_LIMIT
        )
        types = "public_channel,private_channel" if include_private else "public_channel"
        params: dict[str, Any] = {
            "types": types,
            "limit": page_size,
            "exclude_archived": not include_archived,
        }
        if cursor:
            params["cursor"] = str(cursor)
        payload = self._client.get("conversations.list", params, token=token)
        raw = payload.get("channels")
        if not isinstance(raw, list):
            raise SlackError(
                "Slack conversations.list returned an unexpected response shape (no channels list).",
                "parse",
                method="conversations.list",
            )
        channels = [normalize_channel(item) for item in raw if isinstance(item, Mapping)]
        next_cursor = _next_cursor(payload)
        return {
            "channels": channels,
            "count": len(channels),
            "next_cursor": next_cursor,
            "has_more": bool(next_cursor),
            "limit": page_size,
            "types": types,
        }

    def _fetch_all_channels(self, token: str, *, include_private: bool = True) -> list[dict[str, Any]]:
        types = "public_channel,private_channel" if include_private else "public_channel"
        channels: list[dict[str, Any]] = []
        seen: set[str] = set()
        cursor: str | None = None
        for _ in range(MAX_CHANNEL_PAGES):
            params: dict[str, Any] = {
                "types": types,
                "limit": MAX_PAGE_LIMIT,
                "exclude_archived": False,
            }
            if cursor:
                params["cursor"] = cursor
            try:
                payload = self._client.get("conversations.list", params, token=token)
            except SlackError as exc:
                if include_private and exc.reason in ("missing_scope", "invalid_types"):
                    # The bot token may lack groups:read; retry with public channels only.
                    return self._fetch_all_channels(token, include_private=False)
                raise
            raw = payload.get("channels")
            if not isinstance(raw, list):
                raise SlackError(
                    "Slack conversations.list returned an unexpected response shape (no channels list).",
                    "parse",
                    method="conversations.list",
                )
            for item in raw:
                if not isinstance(item, Mapping):
                    continue
                channel = normalize_channel(item)
                if channel["id"] and channel["id"] not in seen:
                    seen.add(channel["id"])
                    channels.append(channel)
            cursor = _next_cursor(payload)
            if not cursor:
                break
        return channels

    def _all_channels(self, *, refresh: bool = False) -> list[dict[str, Any]]:
        token = self._require_bot()
        ttl = self.config["channels_cache_ttl_seconds"]
        key = f"channels:{self._fingerprint(token)}"
        if not refresh and ttl > 0:
            cached = self._cache_get(key, ttl)
            if isinstance(cached, Mapping) and isinstance(cached.get("channels"), list):
                return [item for item in cached["channels"] if isinstance(item, dict)]
        channels = self._fetch_all_channels(token, include_private=True)
        self.cache.set(key, {"channels": channels, "fetched_at": iso_now(self._clock())}, ttl)
        return channels

    def resolve_channel(self, value: object, *, refresh: bool = False) -> dict[str, Any]:
        """Resolve a channel name (``general``, ``#general``) or id to a channel dict.

        Names are matched case-insensitively against the cached ``conversations.list``
        directory; channel ids (``C...``/``G...``/``D...``) pass through, enriched from the
        cached directory when it is warm.
        """
        text = str(value or "").strip()
        if not text:
            raise ValueError(
                "channel is required: a channel name like 'general' or a channel id like 'C012AB3CD'."
            )
        if CHANNEL_ID_RE.fullmatch(text):
            for item in self._cached_channels():
                if item.get("id") == text:
                    return dict(item)
            return {
                "id": text,
                "name": None,
                "is_private": False,
                "is_archived": False,
                "is_member": False,
                "topic": "",
                "purpose": "",
                "member_count": None,
            }
        wanted = text.lstrip("#").strip().lower()
        if not wanted:
            raise ValueError("channel name cannot be empty.")
        for item in self._all_channels(refresh=refresh):
            if str(item.get("name") or "").lower() == wanted:
                return dict(item)
        raise SlackError(
            f"No Slack channel named '#{text.lstrip('#')}' was found among the channels this "
            "token can see. Use slack_channels to list the channel names and ids.",
            "channel_not_found",
        )

    # -- users ------------------------------------------------------------------

    def list_users(self, *, limit: object = None, cursor: str | None = None) -> dict[str, Any]:
        """One page of the workspace member directory."""
        token = self._require_bot()
        page_size = clamp(
            limit, default=self.config["default_limit"], low=1, high=MAX_PAGE_LIMIT
        )
        params: dict[str, Any] = {"limit": page_size}
        if cursor:
            params["cursor"] = str(cursor)
        payload = self._client.get("users.list", params, token=token)
        raw = payload.get("members")
        if not isinstance(raw, list):
            raise SlackError(
                "Slack users.list returned an unexpected response shape (no members list).",
                "parse",
                method="users.list",
            )
        users = [normalize_member(item) for item in raw if isinstance(item, Mapping)]
        next_cursor = _next_cursor(payload)
        return {
            "users": users,
            "count": len(users),
            "next_cursor": next_cursor,
            "has_more": bool(next_cursor),
            "limit": page_size,
        }

    def _fetch_all_users(self, token: str) -> list[dict[str, Any]]:
        members: list[dict[str, Any]] = []
        seen: set[str] = set()
        cursor: str | None = None
        for _ in range(MAX_USER_PAGES):
            params: dict[str, Any] = {"limit": MAX_PAGE_LIMIT}
            if cursor:
                params["cursor"] = cursor
            payload = self._client.get("users.list", params, token=token)
            raw = payload.get("members")
            if not isinstance(raw, list):
                raise SlackError(
                    "Slack users.list returned an unexpected response shape (no members list).",
                    "parse",
                    method="users.list",
                )
            for item in raw:
                if not isinstance(item, Mapping):
                    continue
                member = normalize_member(item)
                if member["id"] and member["id"] not in seen:
                    seen.add(member["id"])
                    members.append(member)
            cursor = _next_cursor(payload)
            if not cursor:
                break
        return members

    def _all_users(self, *, refresh: bool = False) -> list[dict[str, Any]]:
        token = self._require_bot()
        ttl = self.config["users_cache_ttl_seconds"]
        key = f"users:{self._fingerprint(token)}"
        if not refresh and ttl > 0:
            cached = self._cache_get(key, ttl)
            if isinstance(cached, Mapping) and isinstance(cached.get("members"), list):
                return [item for item in cached["members"] if isinstance(item, dict)]
        members = self._fetch_all_users(token)
        self.cache.set(key, {"members": members, "fetched_at": iso_now(self._clock())}, ttl)
        return members

    def _display_name_map(self, user_ids: Iterable[object]) -> tuple[dict[str, str], list[str]]:
        """Resolve user ids to display names; degrade to ids when ``users.list`` lacks scope."""
        ids = sorted({str(uid) for uid in user_ids if uid})
        warnings: list[str] = []
        if not ids:
            return {}, warnings
        try:
            members = self._all_users()
        except SlackError as exc:
            if exc.reason == "missing_scope":
                warnings.append(
                    "users.list was unavailable (missing scope); user names fall back to user ids. "
                    "Grant users:read (and users:read.email for emails) to the Slack app."
                )
                return {uid: uid for uid in ids}, warnings
            raise
        by_id = {str(member.get("id")): member for member in members if member.get("id")}
        names: dict[str, str] = {}
        for uid in ids:
            member = by_id.get(uid)
            names[uid] = (member_display_name(member) or uid) if member else uid
        return names, warnings

    # -- messages ---------------------------------------------------------------

    def _message_dict(
        self,
        raw: Mapping[str, Any],
        users: Mapping[str, str],
        *,
        markdown: bool = False,
    ) -> dict[str, Any]:
        ts = str(raw.get("ts") or "")
        user_id = raw.get("user")
        bot_profile = raw.get("bot_profile")
        bot_profile = bot_profile if isinstance(bot_profile, Mapping) else {}
        fallback_name = raw.get("username") or bot_profile.get("name") or None
        if user_id:
            user_name = users.get(str(user_id)) or fallback_name or str(user_id)
        else:
            user_name = str(fallback_name) if fallback_name else None
        reply_count = _int_or_none(raw.get("reply_count")) or 0
        thread_ts = raw.get("thread_ts")
        thread_ts = str(thread_ts) if thread_ts else None
        message: dict[str, Any] = {
            "ts": ts,
            "datetime": ts_to_iso(ts),
            "user": str(user_id) if user_id else None,
            "user_name": user_name,
            "text": str(raw.get("text") or ""),
            "thread_ts": thread_ts,
            "reply_count": reply_count,
            "is_thread_parent": reply_count > 0,
            "is_thread_reply": bool(thread_ts and ts and thread_ts != ts),
        }
        if raw.get("subtype"):
            message["subtype"] = str(raw["subtype"])
        if raw.get("bot_id"):
            message["bot_id"] = str(raw["bot_id"])
        if markdown:
            moment = ts_to_datetime(ts)
            if moment is not None:
                local = moment.astimezone(self._tz)
                message["date"] = local.strftime("%Y-%m-%d")
                message["time"] = local.strftime("%H:%M")
            else:
                message["date"] = None
                message["time"] = ""
            message["markdown"] = export_mod.slack_to_markdown(message["text"], users=users)
        return message

    def history(
        self,
        channel: object,
        *,
        oldest: object = None,
        latest: object = None,
        limit: object = None,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        """One page of channel messages (newest first, Slack's native order)."""
        token = self._require_bot()
        page_size = clamp(
            limit, default=self.config["default_limit"], low=1, high=MAX_PAGE_LIMIT
        )
        oldest_ts = parse_ts(oldest, tz=self._tz, label="oldest") if oldest not in (None, "") else None
        latest_ts = (
            parse_ts(latest, tz=self._tz, end_of_day=True, label="latest")
            if latest not in (None, "")
            else None
        )
        if oldest_ts and latest_ts and float(oldest_ts) > float(latest_ts):
            raise ValueError("oldest must be on or before latest.")
        resolved = self.resolve_channel(channel)
        params: dict[str, Any] = {"channel": resolved["id"], "limit": page_size}
        if oldest_ts:
            params["oldest"] = oldest_ts
        if latest_ts:
            params["latest"] = latest_ts
        if oldest_ts or latest_ts:
            params["inclusive"] = True
        if cursor:
            params["cursor"] = str(cursor)
        payload = self._client.get("conversations.history", params, token=token)
        raw_messages = payload.get("messages")
        if not isinstance(raw_messages, list):
            raise SlackError(
                "Slack conversations.history returned an unexpected response shape (no messages list).",
                "parse",
                method="conversations.history",
            )
        raw_messages = [item for item in raw_messages if isinstance(item, Mapping)]
        users, warnings = self._display_name_map(item.get("user") for item in raw_messages)
        messages = [self._message_dict(item, users) for item in raw_messages]
        next_cursor = _next_cursor(payload)
        result: dict[str, Any] = {
            "channel": channel_ref(resolved),
            "messages": messages,
            "count": len(messages),
            "has_more": bool(payload.get("has_more")) or bool(next_cursor),
            "next_cursor": next_cursor,
            "oldest": oldest_ts,
            "latest": latest_ts,
        }
        if warnings:
            result["warnings"] = warnings
        return result

    def thread(
        self,
        channel: object,
        ts: object,
        *,
        oldest: object = None,
        latest: object = None,
        limit: object = None,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        """A thread's parent message and replies (oldest first, Slack's native order)."""
        token = self._require_bot()
        raw_ts = str(ts or "").strip()
        if not TS_RE.fullmatch(raw_ts):
            raise ValueError(
                "ts must be a Slack message timestamp like 1764547200.000100 (the ts value from slack_history)."
            )
        page_size = clamp(
            limit, default=self.config["default_limit"], low=1, high=MAX_PAGE_LIMIT
        )
        oldest_ts = parse_ts(oldest, tz=self._tz, label="oldest") if oldest not in (None, "") else None
        latest_ts = (
            parse_ts(latest, tz=self._tz, end_of_day=True, label="latest")
            if latest not in (None, "")
            else None
        )
        if oldest_ts and latest_ts and float(oldest_ts) > float(latest_ts):
            raise ValueError("oldest must be on or before latest.")
        resolved = self.resolve_channel(channel)
        params: dict[str, Any] = {"channel": resolved["id"], "ts": raw_ts, "limit": page_size}
        if oldest_ts:
            params["oldest"] = oldest_ts
        if latest_ts:
            params["latest"] = latest_ts
        if oldest_ts or latest_ts:
            params["inclusive"] = True
        if cursor:
            params["cursor"] = str(cursor)
        payload = self._client.get("conversations.replies", params, token=token)
        raw = payload.get("messages")
        if not isinstance(raw, list):
            raise SlackError(
                "Slack conversations.replies returned an unexpected response shape (no messages list).",
                "parse",
                method="conversations.replies",
            )
        raw = [item for item in raw if isinstance(item, Mapping)]
        parent_raw: Mapping[str, Any] | None = None
        reply_raw: list[Mapping[str, Any]] = []
        for item in raw:
            item_ts = str(item.get("ts") or "")
            item_thread = item.get("thread_ts")
            is_parent = item_ts == raw_ts or (bool(item_thread) and str(item_thread) == item_ts)
            if parent_raw is None and is_parent:
                parent_raw = item
            else:
                reply_raw.append(item)
        users, warnings = self._display_name_map(item.get("user") for item in raw)
        next_cursor = _next_cursor(payload)
        result: dict[str, Any] = {
            "channel": channel_ref(resolved),
            "thread_ts": raw_ts,
            "parent": self._message_dict(parent_raw, users) if parent_raw is not None else None,
            "replies": [self._message_dict(item, users) for item in reply_raw],
            "count": len(reply_raw),
            "has_more": bool(payload.get("has_more")) or bool(next_cursor),
            "next_cursor": next_cursor,
        }
        if warnings:
            result["warnings"] = warnings
        return result

    # -- search -----------------------------------------------------------------

    def search(
        self,
        query: object,
        *,
        limit: object = None,
        sort: str | None = None,
        sort_dir: str | None = None,
        page: object = None,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        """``search.messages`` — requires the user token with ``search:read``."""
        token = self._require_user()
        text = " ".join(str(query or "").split())
        if not text:
            raise ValueError(
                "query is required (Slack search syntax such as 'launch in:general from:@alice' works)."
            )
        if len(text) > MAX_SEARCH_QUERY_CHARS:
            raise ValueError(
                f"query is too long ({len(text)} characters; limit {MAX_SEARCH_QUERY_CHARS})."
            )
        page_size = clamp(
            limit, default=min(self.config["default_limit"], 100), low=1, high=100
        )
        params: dict[str, Any] = {"query": text, "count": page_size}
        if sort:
            if sort not in ("score", "timestamp"):
                raise ValueError("sort must be 'score' or 'timestamp'.")
            params["sort"] = sort
        if sort_dir:
            if sort_dir not in ("asc", "desc"):
                raise ValueError("sort_dir must be 'asc' or 'desc'.")
            params["sort_dir"] = sort_dir
        if cursor:
            params["cursor"] = str(cursor)
        elif page is not None:
            try:
                page_number = int(page)
            except (TypeError, ValueError) as exc:
                raise ValueError("page must be a whole number between 1 and 100.") from exc
            if not 1 <= page_number <= 100:
                raise ValueError("page must be between 1 and 100.")
            params["page"] = page_number
        payload = self._client.get("search.messages", params, token=token)
        block = payload.get("messages")
        if not isinstance(block, Mapping):
            raise SlackError(
                "Slack search.messages returned an unexpected response shape (no messages object).",
                "parse",
                method="search.messages",
            )
        raw_matches = block.get("matches")
        if raw_matches is None:
            raw_matches = []
        if not isinstance(raw_matches, list):
            raise SlackError(
                "Slack search.messages returned an unexpected response shape (matches is not a list).",
                "parse",
                method="search.messages",
            )
        raw_matches = [item for item in raw_matches if isinstance(item, Mapping)]
        users, warnings = self._display_name_map(item.get("user") for item in raw_matches)
        results: list[dict[str, Any]] = []
        for match in raw_matches:
            user_id = str(match.get("user") or "") or None
            username = match.get("username") or None
            name = (users.get(user_id) if user_id else None) or username or user_id
            channel_obj = match.get("channel")
            channel_obj = channel_obj if isinstance(channel_obj, Mapping) else {}
            ts = str(match.get("ts") or "")
            results.append(
                {
                    "ts": ts,
                    "datetime": ts_to_iso(ts),
                    "text": str(match.get("text") or ""),
                    "user": user_id,
                    "user_name": str(name) if name else None,
                    "channel": {
                        "id": channel_obj.get("id"),
                        "name": channel_obj.get("name"),
                        "is_private": bool(channel_obj.get("is_private", False)),
                    },
                    "permalink": match.get("permalink") or None,
                    "team": match.get("team") or None,
                    "type": match.get("type") or None,
                }
            )
        pagination = block.get("pagination")
        pagination = pagination if isinstance(pagination, Mapping) else {}
        paging = block.get("paging")
        paging = paging if isinstance(paging, Mapping) else {}
        total = block.get("total")
        if total is None:
            total = pagination.get("total_count")
        if total is None:
            total = paging.get("total")
        page_number = pagination.get("page") or paging.get("page")
        page_count = pagination.get("page_count") or paging.get("pages")
        next_cursor = _next_cursor(payload, nested="messages")
        result: dict[str, Any] = {
            "query": str(payload.get("query") or text),
            "messages": results,
            "count": len(results),
            "total": _int_or_none(total),
            "page": _int_or_none(page_number),
            "page_count": _int_or_none(page_count),
            "next_cursor": next_cursor,
            "has_more": bool(next_cursor),
        }
        if warnings:
            result["warnings"] = warnings
        return result

    # -- post -------------------------------------------------------------------

    def post(self, channel: object, text: object, *, thread_ts: object = None) -> dict[str, Any]:
        """Post a message with ``chat.postMessage``; returns the new message's ts/channel."""
        token = self._require_bot()
        body = str(text) if text is not None else ""
        if not body.strip():
            raise ValueError("text is required and cannot be blank.")
        if len(body) > MAX_MESSAGE_CHARS:
            raise ValueError(
                f"text is too long ({len(body)} characters; Slack's limit is {MAX_MESSAGE_CHARS})."
            )
        parent_ts: str | None = None
        if thread_ts not in (None, ""):
            parent_ts = str(thread_ts).strip()
            if not TS_RE.fullmatch(parent_ts):
                raise ValueError(
                    "thread_ts must be a Slack timestamp like 1764547200.000100 (the parent message's ts)."
                )
        resolved = self.resolve_channel(channel)
        payload: dict[str, Any] = {"channel": resolved["id"], "text": body}
        if parent_ts:
            payload["thread_ts"] = parent_ts
        response = self._client.post_json("chat.postMessage", payload, token=token)
        ts = str(response.get("ts") or "")
        channel_id = str(response.get("channel") or resolved["id"])
        result: dict[str, Any] = {
            "ok": True,
            "channel": channel_id,
            "channel_name": resolved.get("name") or None,
            "ts": ts,
            "thread_ts": parent_ts,
            "text": body,
        }
        message = response.get("message")
        if isinstance(message, Mapping) and message.get("text") is not None:
            result["message_text"] = str(message.get("text"))
        return result

    # -- export -----------------------------------------------------------------

    def _fetch_thread_replies(
        self, token: str, channel_id: str, thread_ts: str, *, budget: int
    ) -> tuple[list[dict[str, Any]], bool, str | None]:
        replies: list[dict[str, Any]] = []
        truncated = False
        warning: str | None = None
        cursor: str | None = None
        for _ in range(MAX_EXPORT_PAGES):
            if len(replies) >= budget:
                break
            page_limit = min(MAX_PAGE_LIMIT, budget - len(replies) + 1)
            params: dict[str, Any] = {
                "channel": channel_id,
                "ts": thread_ts,
                "limit": page_limit,
            }
            if cursor:
                params["cursor"] = cursor
            try:
                payload = self._client.get("conversations.replies", params, token=token)
            except SlackError as exc:
                if exc.reason == "thread_not_found":
                    warning = "A thread could not be fetched (thread_not_found); its replies are missing."
                    return replies, truncated, warning
                raise
            batch = payload.get("messages")
            if not isinstance(batch, list):
                raise SlackError(
                    "Slack conversations.replies returned an unexpected response shape (no messages list).",
                    "parse",
                    method="conversations.replies",
                )
            items = [
                item
                for item in batch
                if isinstance(item, Mapping) and str(item.get("ts") or "") != thread_ts
            ]
            remaining_slots = budget - len(replies)
            if len(items) > remaining_slots:
                truncated = True
                if warning is None:
                    warning = "Thread replies were cut off at the max_messages budget; some replies are missing."
            replies.extend(dict(item) for item in items[:remaining_slots])
            next_cursor = _next_cursor(payload)
            has_more = bool(payload.get("has_more")) or bool(next_cursor)
            if len(replies) >= budget:
                truncated = truncated or has_more
                break
            if not has_more or not next_cursor:
                break
            cursor = next_cursor
        else:
            truncated = True
        return replies, truncated, warning

    def export(
        self,
        channel: object,
        *,
        oldest: object = None,
        latest: object = None,
        path: str | None = None,
        include_replies: bool = False,
        max_messages: object = None,
    ) -> dict[str, Any]:
        """Export a channel's messages over a window as day-grouped Markdown + JSON."""
        token = self._require_bot()
        cap = self.config["max_export_messages"]
        budget = clamp(max_messages, default=cap, low=1, high=cap)
        oldest_ts = parse_ts(oldest, tz=self._tz, label="oldest") if oldest not in (None, "") else None
        latest_ts = (
            parse_ts(latest, tz=self._tz, end_of_day=True, label="latest")
            if latest not in (None, "")
            else None
        )
        if oldest_ts and latest_ts and float(oldest_ts) > float(latest_ts):
            raise ValueError("oldest must be on or before latest.")
        resolved = self.resolve_channel(channel)

        base_params: dict[str, Any] = {"channel": resolved["id"]}
        if oldest_ts:
            base_params["oldest"] = oldest_ts
        if latest_ts:
            base_params["latest"] = latest_ts
        if oldest_ts or latest_ts:
            base_params["inclusive"] = True

        raw_messages: list[dict[str, Any]] = []
        cursor: str | None = None
        truncated = False
        for _ in range(MAX_EXPORT_PAGES):
            if len(raw_messages) >= budget:
                break
            page_limit = min(MAX_PAGE_LIMIT, budget - len(raw_messages))
            params = dict(base_params)
            params["limit"] = page_limit
            if cursor:
                params["cursor"] = cursor
            payload = self._client.get("conversations.history", params, token=token)
            batch = payload.get("messages")
            if not isinstance(batch, list):
                raise SlackError(
                    "Slack conversations.history returned an unexpected response shape (no messages list).",
                    "parse",
                    method="conversations.history",
                )
            remaining = budget - len(raw_messages)
            filtered = [item for item in batch if isinstance(item, Mapping)]
            raw_messages.extend(dict(item) for item in filtered[:remaining])
            next_cursor = _next_cursor(payload)
            has_more = bool(payload.get("has_more")) or bool(next_cursor)
            if len(raw_messages) >= budget:
                truncated = truncated or has_more or len(filtered) > remaining
                break
            if not has_more or not next_cursor:
                break
            cursor = next_cursor
        else:
            truncated = True

        raw_messages.sort(key=lambda item: _ts_key(item.get("ts")))
        warnings: list[str] = []
        reply_total = 0
        if include_replies:
            remaining_budget = budget - len(raw_messages)
            threads = 0
            for parent in raw_messages:
                reply_count = _int_or_none(parent.get("reply_count")) or 0
                parent_ts = str(parent.get("ts") or "")
                if reply_count <= 0 or not parent_ts:
                    continue
                if threads >= MAX_EXPORT_THREADS:
                    warnings.append(
                        f"reply expansion stopped after {MAX_EXPORT_THREADS} threads to limit Slack API calls."
                    )
                    break
                if remaining_budget <= 0:
                    truncated = True
                    warnings.append(
                        "max_messages was reached before every thread reply could be fetched; some replies are missing."
                    )
                    break
                threads += 1
                replies_raw, thread_truncated, thread_warning = self._fetch_thread_replies(
                    token, resolved["id"], parent_ts, budget=remaining_budget
                )
                if thread_truncated:
                    truncated = True
                if thread_warning:
                    warnings.append(thread_warning)
                if replies_raw:
                    parent["replies"] = replies_raw
                    remaining_budget -= len(replies_raw)
                    reply_total += len(replies_raw)

        all_ids: list[object] = []
        for message in raw_messages:
            all_ids.append(message.get("user"))
            replies = message.get("replies")
            if isinstance(replies, list):
                for reply in replies:
                    if isinstance(reply, Mapping):
                        all_ids.append(reply.get("user"))
        users, user_warnings = self._display_name_map(all_ids)
        warnings.extend(user_warnings)

        top_messages: list[dict[str, Any]] = []
        for message in raw_messages:
            item = self._message_dict(message, users, markdown=True)
            replies = message.get("replies")
            if isinstance(replies, list) and replies:
                item["replies"] = [
                    self._message_dict(reply, users, markdown=True)
                    for reply in replies
                    if isinstance(reply, Mapping)
                ]
            top_messages.append(item)

        window = {
            "oldest": ts_to_iso(oldest_ts),
            "latest": ts_to_iso(latest_ts),
            "oldest_ts": oldest_ts,
            "latest_ts": latest_ts,
        }
        export_channel = {
            "id": resolved.get("id"),
            "name": resolved.get("name"),
            "is_private": bool(resolved.get("is_private", False)),
            "topic": resolved.get("topic") or "",
            "purpose": resolved.get("purpose") or "",
            "member_count": resolved.get("member_count"),
        }
        doc = export_mod.build_export_document(
            channel=export_channel,
            messages=top_messages,
            window=window,
            timezone_name=self.timezone_name,
            generated_at=iso_now(self._clock()),
            truncated=truncated,
            warnings=warnings,
        )
        markdown = export_mod.render_markdown(doc)
        summary: dict[str, Any] = {
            "channel": channel_ref(resolved),
            "window": window,
            "timezone": self.timezone_name,
            "message_count": doc["message_count"],
            "top_level_count": doc["top_level_count"],
            "reply_count": doc["reply_count"],
            "day_count": len(doc["days"]),
            "days": [
                {
                    "date": day["date"],
                    "weekday": day["weekday"],
                    "message_count": day["message_count"],
                }
                for day in doc["days"]
            ],
            "truncated": bool(truncated),
            "warnings": list(warnings),
        }
        if path is None:
            result = dict(summary)
            result["markdown"] = markdown
            result["json"] = doc
            return result

        md_path, json_path = export_mod.output_paths(path)
        for target in (md_path, json_path):
            denial = self.services.policy.check_write(str(target))
            if denial:
                raise SlackError(f"Write denied for {target}: {denial}", "write_denied")
        md_bytes = markdown.encode("utf-8")
        json_bytes = (json.dumps(doc, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        try:
            for target, data in ((md_path, md_bytes), (json_path, json_bytes)):
                target.parent.mkdir(parents=True, exist_ok=True)
                with open(target, "wb") as handle:
                    handle.write(data)
        except OSError as exc:
            raise SlackError(
                f"Could not write export files: {exc.strerror or type(exc).__name__}",
                "write_failed",
            ) from exc
        result = dict(summary)
        result.update(
            {
                "written": True,
                "path": str(md_path),
                "json_path": str(json_path),
                "markdown_bytes": len(md_bytes),
                "json_bytes": len(json_bytes),
                "files": [
                    {"format": "markdown", "path": str(md_path), "bytes": len(md_bytes)},
                    {"format": "json", "path": str(json_path), "bytes": len(json_bytes)},
                ],
            }
        )
        return result
