"""Microsoft Teams workspace tools for Eva — wave 4 of the meetings & comms studio.

Tools (toolset ``teams``):
- ``teams_list``      joined teams (id, name, description)
- ``teams_channels``  channels of a team (standard/private/shared)
- ``teams_messages``  channel messages (sender, time, plain-text body, attachments summary)
- ``teams_send``      post a channel message or a reply to a message thread
- ``teams_export``    day-grouped Markdown + JSON of a channel slice (for the minutes plugin)

Auth: app-only Microsoft Graph client credentials (MSGRAPH_TENANT_ID / MSGRAPH_CLIENT_ID /
MSGRAPH_CLIENT_SECRET), the same app registration the teams-pipeline plugin uses. Needs the
application permissions Team.ReadBasic.All, Channel.ReadBasic.All, ChannelMessage.Read.All
(and ChannelMessage.Send where the tenant allows application sending; 403s are reported).
CLI: ``eva teams list``, ``eva teams channels TEAM``.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from hermes_sdk import CliArgument, CliContext, CliResult, Plugin, ToolCall, ToolError, ToolParams
from pydantic import Field

from . import teams_service as svc
from .graph import GraphClient, GraphError

plugin = Plugin()
TOOLSET = "teams"


def _error(exc: GraphError) -> ToolError:
    details: dict[str, Any] = {"reason": exc.reason}
    if exc.status is not None:
        details["status"] = int(exc.status)
    if exc.retry_after is not None:
        details["retry_after"] = int(exc.retry_after)
    return ToolError(str(exc), details)


def _client(services: Any) -> GraphClient:
    return GraphClient(services)


class ListArgs(ToolParams):
    pass


class ChannelsArgs(ToolParams):
    team: str = Field(description="Team id or display name (see teams_list).")


class MessagesArgs(ToolParams):
    team: str = Field(description="Team id or display name.")
    channel: str = Field(description="Channel id or display name.")
    top: int = Field(default=25, ge=1, le=200, description="How many recent messages (1-200).")
    since_days: int | None = Field(default=None, ge=1, le=365, description="Only messages from the last N days.")


class SendArgs(ToolParams):
    team: str = Field(description="Team id or display name.")
    channel: str = Field(description="Channel id or display name.")
    text: str = Field(description="Message text (sent as plain text).")
    reply_to: str | None = Field(default=None, description="Optional message id to reply to its thread.")


class ExportArgs(ToolParams):
    team: str = Field(description="Team id or display name.")
    channel: str = Field(description="Channel id or display name.")
    top: int = Field(default=100, ge=1, le=200, description="Maximum messages to include (1-200).")
    since_days: int = Field(default=7, ge=1, le=365, description="Only messages from the last N days.")


@plugin.tool(toolset=TOOLSET, emoji="👥", summary="List Microsoft Teams the app can read")
def teams_list(ctx: ToolCall, args: ListArgs) -> object:
    """List Microsoft Teams (id, display name, description) via Graph GET /teams.
    Requires app-only application permissions (Team.ReadBasic.All) with admin consent."""
    try:
        teams = svc.list_teams(_client(ctx.services))
    except GraphError as exc:
        return _error(exc)
    return {"teams": teams, "count": len(teams)}


@plugin.tool(toolset=TOOLSET, emoji="📁", summary="Channels of a Microsoft Team")
def teams_channels(ctx: ToolCall, args: ChannelsArgs) -> object:
    """List a team's channels (id, name, description, type: standard/private/shared)."""
    try:
        client = _client(ctx.services)
        team = svc.resolve_team(client, args.team)
        channels = svc.list_channels(client, team["id"])
    except GraphError as exc:
        return _error(exc)
    return {"team": team, "channels": channels, "count": len(channels)}


@plugin.tool(toolset=TOOLSET, emoji="💬", summary="Read Microsoft Teams channel messages")
def teams_messages(ctx: ToolCall, args: MessagesArgs) -> object:
    """Read recent messages from a Teams channel: id, created time (UTC), sender display name,
    plain-text body, content type, importance, web link. Optional since_days filters locally.
    Requires ChannelMessage.Read.All (application)."""
    try:
        client = _client(ctx.services)
        team = svc.resolve_team(client, args.team)
        channel = svc.resolve_channel(client, team["id"], args.channel)
        since = None
        if args.since_days:
            since = (datetime.now(timezone.utc) - timedelta(days=args.since_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        rows = svc.list_messages(client, team["id"], channel["id"], top=args.top, since=since)
    except GraphError as exc:
        return _error(exc)
    return {"team": team, "channel": channel, "messages": rows, "count": len(rows)}


@plugin.tool(toolset=TOOLSET, emoji="✉️", summary="Post a message to a Microsoft Teams channel")
def teams_send(ctx: ToolCall, args: SendArgs) -> object:
    """Post a plain-text message to a channel, or reply in a message's thread with reply_to.
    Application sending may be refused by the tenant (403) — the Graph error is reported."""
    if not args.text.strip():
        return ToolError("text must not be empty.", {"reason": "invalid_input"})
    try:
        client = _client(ctx.services)
        team = svc.resolve_team(client, args.team)
        channel = svc.resolve_channel(client, team["id"], args.channel)
        sent = svc.send_message(client, team["id"], channel["id"], args.text, reply_to=args.reply_to)
    except GraphError as exc:
        return _error(exc)
    return {"team": team, "channel": channel, "sent": sent}


@plugin.tool(toolset=TOOLSET, emoji="📤", summary="Export Teams channel messages as Markdown + JSON for minutes")
def teams_export(ctx: ToolCall, args: ExportArgs) -> object:
    """Export a channel's messages over the last N days as day-grouped Markdown (UTC, ready for
    the minutes plugin's chat-log parser) plus a JSON event list."""
    since = (datetime.now(timezone.utc) - timedelta(days=args.since_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        client = _client(ctx.services)
        team = svc.resolve_team(client, args.team)
        channel = svc.resolve_channel(client, team["id"], args.channel)
        rows = svc.list_messages(client, team["id"], channel["id"], top=args.top, since=since)
    except GraphError as exc:
        return _error(exc)
    title = f"{team['name']} / {channel['name']}"
    markdown = svc.export_markdown(rows, f"Teams export — {title}")
    events = [{"created": r["created"], "from": r["from"], "text": r["text"], "id": r["id"]} for r in rows]
    return {"team": team, "channel": channel, "markdown": markdown, "events": events, "count": len(rows)}


# ── CLI ──────────────────────────────────────────────────────────────────────

ROOT_HELP = ("Usage: eva teams list | channels TEAM | messages TEAM CHANNEL | export TEAM CHANNEL\n"
             "Auth: MSGRAPH_TENANT_ID, MSGRAPH_CLIENT_ID, MSGRAPH_CLIENT_SECRET (app-only Graph).")


@plugin.cli_command("teams", "Microsoft Teams workspace tools")
def teams_cli(ctx: CliContext, args) -> CliResult:
    return CliResult(ROOT_HELP, 0)


@plugin.cli_command("teams list", "List Microsoft Teams")
def teams_list_cli(ctx: CliContext, args) -> CliResult:
    try:
        teams = svc.list_teams(GraphClient(ctx.services))
    except GraphError as exc:
        return CliResult(str(exc), 1)
    lines = [f"{t['id']}  {t['name'] or ''}" for t in teams]
    return CliResult("\n".join(lines) or "No teams found.", 0)


@plugin.cli_command("teams channels", "List channels of a team",
                    arguments=(CliArgument("team", help="Team id or name"),))
def teams_channels_cli(ctx: CliContext, args) -> CliResult:
    try:
        client = GraphClient(ctx.services)
        team = svc.resolve_team(client, str(args.get("team") or ""))
        channels = svc.list_channels(client, team["id"])
    except GraphError as exc:
        return CliResult(str(exc), 1)
    lines = [f"{c['id']}  {c['name'] or ''}  ({c.get('type') or 'standard'})" for c in channels]
    return CliResult("\n".join(lines) or "No channels found.", 0)


__all__ = [
    "ChannelsArgs", "ExportArgs", "ListArgs", "MessagesArgs", "SendArgs", "TOOLSET",
    "plugin", "teams_channels", "teams_export", "teams_list", "teams_messages", "teams_send",
]
