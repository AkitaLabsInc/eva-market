"""Slack Tools for Eva — a Slack workspace app for meetings & comms.

Seven tools (toolset ``slack``):

- ``slack_channels``  conversations the token can see (id, name, is_private, topic,
                      purpose, member_count) with Slack cursor pagination
- ``slack_users``     member directory (id, name, real_name, email where visible)
- ``slack_history``   channel messages by channel name/id over an oldest/latest window,
                      with ts, user name, text and thread info, cursor paginated
- ``slack_thread``    a thread's parent message and replies for a thread ts
- ``slack_search``    ``search.messages`` via the optional user token (search:read)
- ``slack_post``      ``chat.postMessage`` to a channel, optionally in a thread
- ``slack_export``    a channel's messages over a window as clean day-grouped Markdown +
                      JSON (user names resolved, mrkdwn converted) — ready to hand to the
                      minutes plugin for summaries and action items; inline or written to
                      policy-checked paths

CLI: ``eva slack channels | users | history | thread | search | post | export``.

Every network call goes through ``services.http.request`` to ``https://slack.com/api/<method>``
with a ``Bearer`` token header; tokens live in Eva secrets (``EVA_SLACK_BOT_TOKEN`` and the
optional ``EVA_SLACK_USER_TOKEN``). The channel and user directories are cached in one
SQLite file under ``services.data_dir``. Slack ``ok:false`` envelopes and 429 ``Retry-After``
rate limits are reported honestly. Stdlib only; no subprocesses, no telemetry.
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
    ChannelsParams,
    ExportParams,
    HistoryParams,
    PostParams,
    SearchParams,
    ThreadParams,
    UsersParams,
)

plugin = Plugin()

TOOLSET = "slack"


@plugin.tool(
    toolset=TOOLSET,
    emoji="💬",
    summary="List Slack conversations the token can see (id, name, privacy, topic, members)",
)
def slack_channels(ctx: ToolCall, args: ChannelsParams) -> object:
    """List Slack conversations the bot token can see — public channels and, when
    `include_private` is true (default), private channels the app is a member of.

    Each channel has `id`, `name`, `is_private`, `is_archived`, `is_member`, `topic`,
    `purpose` and `member_count` (null when Slack did not include it). Results are one
    Slack page: pass `next_cursor` back as `cursor` for the next page; `has_more` says
    whether another page exists. `limit` is 1-200 (default from the default_limit
    setting, 50). Archived channels are excluded unless `include_archived=true`.

    Requires EVA_SLACK_BOT_TOKEN with channels:read (and groups:read for private
    channels). Use a channel's `name` or `id` with slack_history, slack_thread,
    slack_post and slack_export — those resolve names through this same cached
    conversations.list directory."""
    return _tools.handle_channels(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="👥",
    summary="List the Slack workspace member directory (id, username, real name, email)",
)
def slack_users(ctx: ToolCall, args: UsersParams) -> object:
    """List the workspace member directory from Slack `users.list`.

    Each user has `id`, `name` (Slack username), `real_name`, `display_name`, `email`
    (null unless the token can see it — Slack only returns emails with users:read.email),
    `is_bot`, `deleted`, `title` and `timezone`. Includes invited and deactivated users
    as Slack returns them. One page per call: pass `next_cursor` back as `cursor`;
    `has_more` says whether another page exists. `limit` is 1-200 (default 50).

    User names in slack_history, slack_thread, slack_search and slack_export resolve
    through this same cached directory; the tool degrades to user ids (with a warning)
    when users.list is not permitted."""
    return _tools.handle_users(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📜",
    summary="Read Slack channel messages over a window, with user names and thread info",
)
def slack_history(ctx: ToolCall, args: HistoryParams) -> object:
    """Read messages from one Slack channel with `conversations.history`.

    `channel` accepts a channel name ('general' or '#general', resolved to its id
    through the cached conversations.list directory) or a channel id ('C012AB3CD').
    `oldest` and `latest` bound the window and accept a Slack ts ('1764547200.000100')
    or an ISO date/datetime ('2026-12-01' or '2026-12-01T09:00'); date-only values use
    the configured timezone and a date-only `latest` covers the whole day. Boundaries
    are inclusive. `limit` is 1-200 (default 50) and `cursor` continues from a previous
    `next_cursor`.

    Messages come back newest first (Slack's order): `ts`, `datetime` (ISO UTC),
    `user`, `user_name` (resolved display name, falling back to the user id with a
    `warnings` entry when users:read is missing), `text` (Slack mrkdwn as posted),
    `thread_ts`, `reply_count`, `is_thread_parent`, `is_thread_reply`, and optional
    `subtype`/`bot_id`. Use `thread_ts` (or a thread parent's `ts`) with slack_thread
    to read its replies. Result: `channel`, `messages`, `count`, `has_more`,
    `next_cursor`, `oldest`, `latest`. Requires EVA_SLACK_BOT_TOKEN with
    channels:history (groups:history for private channels); the bot must be a member
    of the channel (not_in_channel error otherwise)."""
    return _tools.handle_history(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🧵",
    summary="Read a Slack thread's parent message and replies",
)
def slack_thread(ctx: ToolCall, args: ThreadParams) -> object:
    """Read a thread with Slack `conversations.replies`.

    Give `channel` (name or id) and `ts` — the thread parent's ts from slack_history
    (its `ts` or `thread_ts`). Optional `oldest`/`latest` bound the replies (Slack ts
    or ISO date/datetime), `limit` is 1-200 (default 50) and `cursor` continues from a
    previous `next_cursor`.

    Returns `channel`, `thread_ts`, `parent` (the root message, same shape as
    slack_history messages), `replies` (oldest first, each with `is_thread_reply`
    true), `count` (number of replies), `has_more` and `next_cursor`. If the ts has no
    replies, `replies` is empty and `parent` is the message itself. Requires
    EVA_SLACK_BOT_TOKEN with channels:history (groups:history for private channels)."""
    return _tools.handle_thread(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🔍",
    summary="Search Slack messages (needs the optional user token with search:read)",
)
def slack_search(ctx: ToolCall, args: SearchParams) -> object:
    """Search Slack messages with `search.messages`. Requires the optional Slack user
    token `EVA_SLACK_USER_TOKEN` (xoxp-...) with the search:read scope — Slack does not
    allow bot tokens to call search.messages. With only the bot token configured this
    returns a clear ToolError (reason missing_user_token) naming that secret; it never
    substitutes another API.

    `query` uses Slack search syntax ('launch checklist', 'vendor in:project-falcon',
    'from:@alice has:link'). `limit` is results per page, 1-100 (default from
    default_limit, capped at 100). Use `page` (1-100) for page-based pagination or
    `cursor` from a previous `next_cursor` for cursor pagination; optional `sort` is
    'score' or 'timestamp' and `sort_dir` is 'asc' or 'desc'.

    Each match has `ts`, `datetime`, `text`, `user`, `user_name`, `channel` {id, name,
    is_private}, `permalink`, `team` and `type`. Result also carries `query`, `count`,
    `total`, `page`, `page_count`, `next_cursor` and `has_more`. Search results follow
    the user's Slack search filters and only cover what that user can see."""
    return _tools.handle_search(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📤",
    summary="Post a Slack message to a channel, optionally in a thread",
)
def slack_post(ctx: ToolCall, args: PostParams) -> object:
    """Post a message with Slack `chat.postMessage` as the app's bot user.

    `channel` is a channel name (resolved through the cached conversations.list
    directory) or a channel id. `text` is Slack mrkdwn (e.g. *bold*, _italic_,
    <https://example.com|link>, <@U123>); it must not be blank and is limited to 40,000
    characters. Pass `thread_ts` (a parent message's ts) to reply in a thread instead of
    posting to the channel.

    Returns `ok`, `channel` (the Slack channel id, as Slack returns it), `channel_name`
    when known, `ts` (the new message's timestamp), `thread_ts` when it was a reply,
    `text` and `message_text`. Requires EVA_SLACK_BOT_TOKEN with chat:write; the app
    must be a member of the channel (invite it with /invite — otherwise Slack returns
    not_in_channel, reported as a ToolError). Posting is a real external action: only
    call it when the user asked for a message to be sent."""
    return _tools.handle_post(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🗂️",
    summary="Export a Slack channel's messages as day-grouped Markdown + JSON (minutes-ready)",
)
def slack_export(ctx: ToolCall, args: ExportParams) -> object:
    """Export a channel's messages over a time window as clean Markdown and JSON,
    ready to hand to the minutes plugin for summaries and action items.

    `channel` is a channel name or id. `oldest`/`latest` bound the window (Slack ts or
    ISO date/datetime; date-only values use the configured timezone and a date-only
    `latest` covers the whole day). With no window, the newest messages up to the
    message budget are exported. `max_messages` caps the export (1 to the
    max_export_messages setting, default 2000). `include_replies=true` also fetches
    thread replies for parents (up to 50 threads and the message budget) and nests them
    under their parent.

    The JSON document (schema `eva.slack-export/1`) has `generated_at`, `channel`
    {id, name, is_private, topic, purpose, member_count}, `window`, `timezone`,
    `message_count`, `top_level_count`, `reply_count`, `truncated`, `warnings`, and
    `days`: [{date, weekday, message_count, messages}]. Each message has `ts`,
    `datetime` (ISO UTC), `date`/`time` in the configured timezone, `user`,
    `user_name`, `text` (Slack mrkdwn), `markdown` (clean Markdown: links, mentions,
    **bold**, ~~strike~~, bullets), `thread_ts`, `reply_count`, `is_thread_parent`,
    `is_thread_reply`, optional `subtype`/`bot_id`, and nested `replies` when fetched.

    The Markdown has a header, day sections (`## 2026-12-01 (Monday)`) and one
    `**Name** (HH:MM): text` line per message (thread replies as blockquotes) — the
    shape minutes' chat-log parser reads, so it can be handed to minutes_build as a
    chat log or transcript.

    With `path` omitted, the result contains `markdown` and `json` inline plus counts —
    handy for short windows; for large exports pass `path` so the full content is
    written to files instead of filling the tool result. With `path` given, Markdown is
    written there (`.md`) and JSON beside it (`.json`; a `.json` path or no suffix works
    too) after `services.policy.check_write` allows both paths, and the result lists
    `path`, `json_path`, `written` and byte sizes instead of the full content.
    Write-policy denials return ToolError reason write_denied. Requires
    EVA_SLACK_BOT_TOKEN with channels:history (and groups:history for private
    channels)."""
    return _tools.handle_export(ctx.services, args)


# ── CLI: eva slack channels | users | history | thread | search | post | export ──


@plugin.cli_command(
    "slack",
    "Slack workspace tools: channels, users, history, thread, search, post, export",
)
def slack_cli(ctx: CliContext, args) -> CliResult:
    return _cli.root(ctx, args)


@plugin.cli_command(
    "slack channels",
    "List Slack conversations the token can see",
    arguments=(
        CliArgument("--limit", kind=int, help="Page size 1-200 (default 50)"),
        CliArgument("--cursor", help="Pagination cursor from a previous call"),
        CliArgument("--public-only", flag=True, help="Only public channels"),
        CliArgument("--include-archived", flag=True, help="Include archived channels"),
        CliArgument("--json", flag=True, help="Print the full result as JSON"),
    ),
)
def slack_channels_cli(ctx: CliContext, args) -> CliResult:
    return _cli.channels(ctx, args)


@plugin.cli_command(
    "slack users",
    "List the Slack workspace member directory",
    arguments=(
        CliArgument("--limit", kind=int, help="Page size 1-200 (default 50)"),
        CliArgument("--cursor", help="Pagination cursor from a previous call"),
        CliArgument("--json", flag=True, help="Print the full result as JSON"),
    ),
)
def slack_users_cli(ctx: CliContext, args) -> CliResult:
    return _cli.users(ctx, args)


@plugin.cli_command(
    "slack history",
    "Read a Slack channel's messages (channel name or id, oldest/latest window, cursor)",
    arguments=(
        CliArgument("channel", help="Channel name (e.g. general) or channel id (e.g. C012AB3CD)"),
        CliArgument("--oldest", help="Window start: Slack ts or ISO date/datetime"),
        CliArgument("--latest", help="Window end: Slack ts or ISO date/datetime"),
        CliArgument("--limit", kind=int, help="Page size 1-200 (default 50)"),
        CliArgument("--cursor", help="Pagination cursor from a previous call"),
        CliArgument("--json", flag=True, help="Print the full result as JSON"),
    ),
)
def slack_history_cli(ctx: CliContext, args) -> CliResult:
    return _cli.history(ctx, args)


@plugin.cli_command(
    "slack thread",
    "Read a Slack thread's parent message and replies",
    arguments=(
        CliArgument("channel", help="Channel name or channel id"),
        CliArgument("ts", help="Thread parent message ts (e.g. 1764547200.000100)"),
        CliArgument("--oldest", help="Window start: Slack ts or ISO date/datetime"),
        CliArgument("--latest", help="Window end: Slack ts or ISO date/datetime"),
        CliArgument("--limit", kind=int, help="Page size 1-200 (default 50)"),
        CliArgument("--cursor", help="Pagination cursor from a previous call"),
        CliArgument("--json", flag=True, help="Print the full result as JSON"),
    ),
)
def slack_thread_cli(ctx: CliContext, args) -> CliResult:
    return _cli.thread(ctx, args)


@plugin.cli_command(
    "slack search",
    "Search Slack messages (needs EVA_SLACK_USER_TOKEN with search:read)",
    arguments=(
        CliArgument("query", help="Slack search query (supports in:, from:, has: modifiers)"),
        CliArgument("--limit", kind=int, help="Results per page 1-100 (default 50)"),
        CliArgument("--page", kind=int, help="Page number 1-100"),
        CliArgument("--cursor", help="Cursor from a previous next_cursor"),
        CliArgument("--sort", choices=("score", "timestamp"), help="Sort by score or timestamp"),
        CliArgument("--sort-dir", choices=("asc", "desc"), help="Sort direction"),
        CliArgument("--json", flag=True, help="Print the full result as JSON"),
    ),
)
def slack_search_cli(ctx: CliContext, args) -> CliResult:
    return _cli.search(ctx, args)


@plugin.cli_command(
    "slack post",
    "Post a Slack message to a channel, optionally in a thread",
    arguments=(
        CliArgument("channel", help="Channel name or channel id"),
        CliArgument("text", help="Message text in Slack mrkdwn"),
        CliArgument("--thread-ts", help="Reply in this thread (parent message ts)"),
        CliArgument("--json", flag=True, help="Print the full result as JSON"),
    ),
)
def slack_post_cli(ctx: CliContext, args) -> CliResult:
    return _cli.post(ctx, args)


@plugin.cli_command(
    "slack export",
    "Export a Slack channel's messages as day-grouped Markdown + JSON",
    arguments=(
        CliArgument("channel", help="Channel name or channel id"),
        CliArgument("--oldest", help="Window start: Slack ts or ISO date/datetime"),
        CliArgument("--latest", help="Window end: Slack ts or ISO date/datetime"),
        CliArgument("--out", help="Write Markdown here (JSON beside it, .json); policy-checked"),
        CliArgument("--include-replies", flag=True, help="Fetch and include thread replies"),
        CliArgument("--max-messages", kind=int, help="Message budget (default max_export_messages setting)"),
        CliArgument("--json", flag=True, help="Print the full result as JSON"),
    ),
)
def slack_export_cli(ctx: CliContext, args) -> CliResult:
    return _cli.export(ctx, args)


__all__ = [
    "ChannelsParams",
    "ExportParams",
    "HistoryParams",
    "PostParams",
    "SearchParams",
    "TOOLSET",
    "ThreadParams",
    "UsersParams",
    "plugin",
    "slack_channels",
    "slack_channels_cli",
    "slack_cli",
    "slack_export",
    "slack_export_cli",
    "slack_history",
    "slack_history_cli",
    "slack_post",
    "slack_post_cli",
    "slack_search",
    "slack_search_cli",
    "slack_thread",
    "slack_thread_cli",
    "slack_users",
    "slack_users_cli",
    "ToolError",
    "ToolParams",
]
