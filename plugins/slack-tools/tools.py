"""Model-facing parameter models and tool handlers for the slack-tools plugin.

The SDK declarations live in ``__init__.py``. Handlers validate arguments and map
expected failures to ``ToolError`` with a stable ``reason`` detail; tokens never appear
in results or messages.
"""

from __future__ import annotations

import logging
import os
from typing import Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .service import BOT_TOKEN_ENV, USER_TOKEN_ENV, SlackService
from .slack_client import SlackError

logger = logging.getLogger(__name__)


class ChannelsParams(ToolParams):
    limit: int | None = Field(
        default=None,
        description=(
            "Conversations per page, 1-200 (default: the default_limit setting, 50). "
            "Pass Slack's next_cursor back as cursor for the next page."
        ),
    )
    cursor: str | None = Field(
        default=None, description="Pagination cursor (next_cursor from a previous slack_channels result)."
    )
    include_private: bool = Field(
        default=True,
        description="Include private channels the token can see (default true); requires groups:read.",
    )
    include_archived: bool = Field(
        default=False, description="Include archived channels (default false)."
    )


class UsersParams(ToolParams):
    limit: int | None = Field(
        default=None,
        description="Members per page, 1-200 (default: the default_limit setting, 50).",
    )
    cursor: str | None = Field(
        default=None, description="Pagination cursor (next_cursor from a previous slack_users result)."
    )


class HistoryParams(ToolParams):
    channel: str = Field(description="Channel name (e.g. 'general' or '#general') or channel id (e.g. 'C012AB3CD').")
    oldest: str | None = Field(
        default=None,
        description=(
            "Window start: a Slack ts (e.g. 1764547200.000100) or ISO date/datetime "
            "(YYYY-MM-DD or YYYY-MM-DDTHH:MM; date-only means 00:00 in the configured timezone)."
        ),
    )
    latest: str | None = Field(
        default=None,
        description=(
            "Window end: a Slack ts or ISO date/datetime (a date-only value covers the whole day "
            "through 23:59:59 in the configured timezone)."
        ),
    )
    limit: int | None = Field(
        default=None, description="Messages per page, 1-200 (default: the default_limit setting, 50)."
    )
    cursor: str | None = Field(
        default=None, description="Pagination cursor (next_cursor from a previous slack_history result)."
    )


class ThreadParams(ToolParams):
    channel: str = Field(description="Channel name or channel id containing the thread.")
    ts: str = Field(description="The thread parent message's ts (from slack_history's ts or thread_ts).")
    oldest: str | None = Field(default=None, description="Optional window start (Slack ts or ISO date/datetime).")
    latest: str | None = Field(default=None, description="Optional window end (Slack ts or ISO date/datetime).")
    limit: int | None = Field(
        default=None, description="Messages per page, 1-200 (default: the default_limit setting, 50)."
    )
    cursor: str | None = Field(
        default=None, description="Pagination cursor (next_cursor from a previous slack_thread result)."
    )


class SearchParams(ToolParams):
    query: str = Field(
        description=(
            "Slack search query, e.g. 'launch checklist', 'vendor in:project-falcon', "
            "'from:@alice has:link'. Uses Slack's search modifiers."
        )
    )
    limit: int | None = Field(
        default=None, description="Results per page, 1-100 (default: the default_limit setting, 50)."
    )
    sort: Literal["score", "timestamp"] | None = Field(
        default=None, description="Sort by 'score' (relevance) or 'timestamp'."
    )
    sort_dir: Literal["asc", "desc"] | None = Field(
        default=None, description="Sort direction: 'asc' or 'desc'."
    )
    page: int | None = Field(
        default=None, description="Result page number (1-100) for page-based pagination; ignored when cursor is given."
    )
    cursor: str | None = Field(
        default=None, description="Cursor from a previous slack_search next_cursor (Slack cursor pagination)."
    )


class PostParams(ToolParams):
    channel: str = Field(description="Channel name (e.g. 'general') or channel id (e.g. 'C012AB3CD').")
    text: str = Field(
        description=(
            "Message text in Slack mrkdwn (e.g. *bold*, _italic_, <https://example.com|link>, "
            "<@U123> mention). Maximum 40,000 characters; must not be blank."
        )
    )
    thread_ts: str | None = Field(
        default=None,
        description="Post as a reply in this thread: the parent message's ts (e.g. 1764547200.000100).",
    )


class ExportParams(ToolParams):
    channel: str = Field(description="Channel name or channel id to export.")
    oldest: str | None = Field(
        default=None,
        description=(
            "Window start: a Slack ts or ISO date/datetime (date-only means 00:00 in the "
            "configured timezone). Omit to start from the newest available messages."
        ),
    )
    latest: str | None = Field(
        default=None,
        description=(
            "Window end: a Slack ts or ISO date/datetime (date-only includes the whole day "
            "through 23:59:59 in the configured timezone)."
        ),
    )
    path: str | None = Field(
        default=None,
        description=(
            "Optional file path for the export. Markdown is written to this path (or its .md "
            "sibling) and JSON beside it with a .json suffix; both are checked with Eva's write "
            "policy first. Omit to get `markdown` and `json` inline instead."
        ),
    )
    include_replies: bool = Field(
        default=False,
        description=(
            "Fetch thread replies for parent messages (up to 50 threads and the message budget; "
            "default false). Replies are nested under their parent in JSON and quoted in Markdown."
        ),
    )
    max_messages: int | None = Field(
        default=None,
        description=(
            "Message budget (1 to the max_export_messages setting, default 2000). Applies to the "
            "exported messages including fetched thread replies."
        ),
    )


def _redacted(services: Services, text: object) -> str:
    out = str(text)
    for name in (BOT_TOKEN_ENV, USER_TOKEN_ENV):
        values = []
        try:
            values.append(str(services.secrets.get(name) or "").strip())
        except Exception:
            pass
        values.append(str(os.environ.get(name) or "").strip())
        for value in values:
            if value:
                out = out.replace(value, "[REDACTED]")
    redaction = getattr(services, "redaction", None)
    if redaction is not None:
        try:
            out = redaction.redact(out)
        except Exception:
            pass
    return out


def _fail(services: Services, exc: BaseException, tool: str) -> ToolError:
    if isinstance(exc, ValueError):
        return ToolError(
            _redacted(services, str(exc) or "Invalid arguments."),
            {"reason": "invalid_arguments"},
        )
    if isinstance(exc, SlackError):
        return ToolError(_redacted(services, str(exc)), exc.details())
    logger.error("%s failed (%s)", tool, type(exc).__name__)
    return ToolError(f"{tool} failed ({type(exc).__name__}).", {"reason": "internal_error"})


def handle_channels(services: Services, args: ChannelsParams) -> object:
    try:
        return SlackService(services).list_channels(
            limit=args.limit,
            cursor=args.cursor,
            include_private=args.include_private,
            include_archived=args.include_archived,
        )
    except (ValueError, SlackError) as exc:
        return _fail(services, exc, "slack_channels")
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _fail(services, exc, "slack_channels")


def handle_users(services: Services, args: UsersParams) -> object:
    try:
        return SlackService(services).list_users(limit=args.limit, cursor=args.cursor)
    except (ValueError, SlackError) as exc:
        return _fail(services, exc, "slack_users")
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _fail(services, exc, "slack_users")


def handle_history(services: Services, args: HistoryParams) -> object:
    try:
        return SlackService(services).history(
            args.channel,
            oldest=args.oldest,
            latest=args.latest,
            limit=args.limit,
            cursor=args.cursor,
        )
    except (ValueError, SlackError) as exc:
        return _fail(services, exc, "slack_history")
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _fail(services, exc, "slack_history")


def handle_thread(services: Services, args: ThreadParams) -> object:
    try:
        return SlackService(services).thread(
            args.channel,
            args.ts,
            oldest=args.oldest,
            latest=args.latest,
            limit=args.limit,
            cursor=args.cursor,
        )
    except (ValueError, SlackError) as exc:
        return _fail(services, exc, "slack_thread")
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _fail(services, exc, "slack_thread")


def handle_search(services: Services, args: SearchParams) -> object:
    try:
        return SlackService(services).search(
            args.query,
            limit=args.limit,
            sort=args.sort,
            sort_dir=args.sort_dir,
            page=args.page,
            cursor=args.cursor,
        )
    except (ValueError, SlackError) as exc:
        return _fail(services, exc, "slack_search")
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _fail(services, exc, "slack_search")


def handle_post(services: Services, args: PostParams) -> object:
    try:
        return SlackService(services).post(args.channel, args.text, thread_ts=args.thread_ts)
    except (ValueError, SlackError) as exc:
        return _fail(services, exc, "slack_post")
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _fail(services, exc, "slack_post")


def handle_export(services: Services, args: ExportParams) -> object:
    try:
        return SlackService(services).export(
            args.channel,
            oldest=args.oldest,
            latest=args.latest,
            path=args.path,
            include_replies=args.include_replies,
            max_messages=args.max_messages,
        )
    except (ValueError, SlackError) as exc:
        return _fail(services, exc, "slack_export")
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _fail(services, exc, "slack_export")
