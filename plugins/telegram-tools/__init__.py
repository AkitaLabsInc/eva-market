"""Telegram Bot API tools for Eva — wave 4 of the meetings & comms studio.

Tools (toolset ``telegram``):
- ``telegram_chat_info``  getChat + member count
- ``telegram_members``    chat administrators + member count
- ``telegram_send``       sendMessage (split under 4096 chars), optional parse_mode/reply
- ``telegram_poll``       sendPoll
- ``telegram_manage``     invite links, pin/unpin, title/description, ban/unban
- ``telegram_digest``     drain getUpdates into the local SQLite digest
- ``telegram_export``     day-grouped Markdown + JSON of the digest (ready for the minutes plugin)

CLI: ``eva telegram send CHAT TEXT``, ``eva telegram chat CHAT``.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any, Literal

from hermes_sdk import CliArgument, CliContext, CliResult, Plugin, ToolCall, ToolError, ToolParams
from pydantic import Field

from . import store
from .bot import TelegramClient, TelegramError, split_message

plugin = Plugin()
TOOLSET = "telegram"


def _client(services: Any) -> TelegramClient:
    return TelegramClient(services)


def _fail(exc: TelegramError) -> ToolError:
    details: dict[str, Any] = {"reason": exc.reason}
    if exc.code is not None:
        details["status"] = int(exc.code)
    if exc.retry_after is not None:
        details["retry_after"] = int(exc.retry_after)
    return ToolError(str(exc), details)


def _max_pages(services: Any) -> int:
    try:
        value = int(services.settings.get("digest_max_pages", 5))
    except Exception:
        value = 5
    return max(1, min(value, 50))


class ChatArgs(ToolParams):
    chat: str = Field(description="Chat id (e.g. -1001234567890) or @channelusername.")


class SendArgs(ToolParams):
    chat: str = Field(description="Chat id or @channelusername.")
    text: str = Field(description="Message text (long text is split under 4096 chars).")
    parse_mode: Literal["MarkdownV2", "HTML", "Markdown"] | None = Field(
        default=None, description="Optional Telegram parse mode; plain text when omitted."
    )
    reply_to: int | None = Field(default=None, description="Optional message id to reply to.")
    disable_notification: bool = Field(default=False, description="Send silently.")


class PollArgs(ToolParams):
    chat: str = Field(description="Chat id or @channelusername.")
    question: str = Field(description="Poll question (1-300 chars).")
    options: list[str] = Field(description="Two to ten answer options.")
    anonymous: bool = Field(default=True, description="Anonymous poll (default true).")


ManageAction = Literal[
    "create_invite_link", "revoke_invite_link", "pin", "unpin",
    "set_title", "set_description", "ban", "unban",
]


class ManageArgs(ToolParams):
    action: ManageAction = Field(description="Admin action to run.")
    chat: str = Field(description="Chat id or @channelusername.")
    title: str | None = Field(default=None, description="New title (set_title).")
    description: str | None = Field(default=None, description="New description (set_description).")
    message_id: int | None = Field(default=None, description="Target message (pin/unpin).")
    user_id: int | None = Field(default=None, description="Target user (ban/unban).")
    link_name: str | None = Field(default=None, description="Invite link name (create_invite_link).")


class DigestArgs(ToolParams):
    pass


class ExportArgs(ToolParams):
    chat: str | None = Field(default=None, description="Chat id/title filter; all chats when omitted.")
    since_days: int = Field(default=7, ge=1, le=365, description="Only messages from the last N days.")


# ── tools ────────────────────────────────────────────────────────────────────


@plugin.tool(toolset=TOOLSET, emoji="💬", summary="Telegram chat info and member count")
def telegram_chat_info(ctx: ToolCall, args: ChatArgs) -> object:
    """Look up a Telegram chat via the Bot API (getChat): id, type, title, username, description,
    invite link and permissions where visible, plus the member count (getChatMemberCount).
    Needs EVA_TELEGRAM_BOT_TOKEN; the bot must already be in the chat."""
    try:
        client = _client(ctx.services)
        chat = client.call("getChat", {"chat_id": args.chat}) or {}
        count = client.call("getChatMemberCount", {"chat_id": args.chat})
    except TelegramError as exc:
        return _fail(exc)
    return {
        "id": chat.get("id"), "type": chat.get("type"), "title": chat.get("title"),
        "username": chat.get("username"), "description": chat.get("description"),
        "invite_link": chat.get("invite_link"),
        "member_count": count,
        "permissions": chat.get("permissions"),
        "linked_chat_id": chat.get("linked_chat_id"),
    }


@plugin.tool(toolset=TOOLSET, emoji="👥", summary="Telegram chat administrators and member count")
def telegram_members(ctx: ToolCall, args: ChatArgs) -> object:
    """List the administrators of a Telegram chat (getChatAdministrators) with their user ids,
    usernames/names, status and custom titles, plus the total member count."""
    try:
        client = _client(ctx.services)
        admins = client.call("getChatAdministrators", {"chat_id": args.chat}) or []
        count = client.call("getChatMemberCount", {"chat_id": args.chat})
    except TelegramError as exc:
        return _fail(exc)
    rows = []
    for member in admins:
        user = member.get("user") or {}
        rows.append({
            "user_id": user.get("id"),
            "username": user.get("username"),
            "name": " ".join(p for p in (user.get("first_name"), user.get("last_name")) if p) or None,
            "status": member.get("status"),
            "title": member.get("custom_title"),
            "is_bot": bool(user.get("is_bot")),
        })
    return {"chat": args.chat, "member_count": count, "administrators": rows, "count": len(rows)}


@plugin.tool(toolset=TOOLSET, emoji="✉️", summary="Send a Telegram message (auto-split under 4096 chars)")
def telegram_send(ctx: ToolCall, args: SendArgs) -> object:
    """Send a message with the Bot API sendMessage. Long text is split into several messages
    under Telegram's 4096-character limit (on newline/space boundaries). Optional parse_mode
    ('HTML', 'Markdown' or 'MarkdownV2' — Telegram requires escaping for those), reply_to and
    disable_notification. Returns the sent message ids."""
    chunks = split_message(args.text)
    if not chunks:
        return ToolError("text must not be empty.", {"reason": "invalid_input"})
    try:
        client = _client(ctx.services)
        sent = []
        for index, chunk in enumerate(chunks):
            params: dict[str, Any] = {"chat_id": args.chat, "text": chunk}
            if args.parse_mode:
                params["parse_mode"] = args.parse_mode
            if args.reply_to is not None and index == 0:
                params["reply_to_message_id"] = args.reply_to
            if args.disable_notification:
                params["disable_notification"] = True
            result = client.call("sendMessage", params) or {}
            sent.append({"message_id": result.get("message_id"), "chat_id": (result.get("chat") or {}).get("id")})
    except TelegramError as exc:
        return _fail(exc)
    return {"chat": args.chat, "chunks": len(chunks), "sent": sent}


@plugin.tool(toolset=TOOLSET, emoji="📊", summary="Send a Telegram poll")
def telegram_poll(ctx: ToolCall, args: PollArgs) -> object:
    """Create a poll with sendPoll (2-10 options, question up to 300 characters). Returns the
    message id and poll id."""
    options = [str(o) for o in args.options]
    if not 2 <= len(options) <= 10:
        return ToolError("options must be 2 to 10 items.", {"reason": "invalid_input"})
    try:
        client = _client(ctx.services)
        result = client.call("sendPoll", {
            "chat_id": args.chat, "question": args.question, "options": options,
            "is_anonymous": args.anonymous,
        }) or {}
    except TelegramError as exc:
        return _fail(exc)
    return {"chat": args.chat, "message_id": result.get("message_id"), "poll_id": (result.get("poll") or {}).get("id")}


@plugin.tool(toolset=TOOLSET, emoji="🛠️", summary="Telegram chat admin actions (invite links, pin, title, ban)")
def telegram_manage(ctx: ToolCall, args: ManageArgs) -> object:
    """Run a Telegram admin action: create_invite_link (optional link_name), revoke_invite_link,
    pin / unpin (message_id), set_title (title), set_description (description), ban / unban
    (user_id). The bot needs admin rights in the chat; Telegram's refusal is reported honestly."""
    needs: dict[str, tuple[str, ...]] = {
        "pin": ("message_id",), "unpin": ("message_id",),
        "set_title": ("title",), "set_description": ("description",),
        "ban": ("user_id",), "unban": ("user_id",),
    }
    for field in needs.get(args.action, ()):
        if getattr(args, field) is None:
            return ToolError(f"{args.action} requires {field}.", {"reason": "invalid_input"})
    try:
        client = _client(ctx.services)
        if args.action == "create_invite_link":
            params: dict[str, Any] = {"chat_id": args.chat}
            if args.link_name:
                params["name"] = args.link_name
            result = client.call("createChatInviteLink", params) or {}
            return {"chat": args.chat, "invite_link": result.get("invite_link"), "name": result.get("name")}
        if args.action == "revoke_invite_link":
            return ToolError("revoke_invite_link requires an invite link; use create_invite_link.",
                             {"reason": "unsupported"})
        if args.action in ("pin", "unpin"):
            method = "pinChatMessage" if args.action == "pin" else "unpinChatMessage"
            client.call(method, {"chat_id": args.chat, "message_id": args.message_id})
            return {"chat": args.chat, "action": args.action, "message_id": args.message_id, "ok": True}
        if args.action == "set_title":
            client.call("setChatTitle", {"chat_id": args.chat, "title": args.title})
            return {"chat": args.chat, "action": args.action, "title": args.title, "ok": True}
        if args.action == "set_description":
            client.call("setChatDescription", {"chat_id": args.chat, "description": args.description})
            return {"chat": args.chat, "action": args.action, "ok": True}
        if args.action in ("ban", "unban"):
            if args.action == "ban":
                client.call("banChatMember", {"chat_id": args.chat, "user_id": args.user_id})
            else:
                client.call("unbanChatMember", {"chat_id": args.chat, "user_id": args.user_id, "only_if_banned": True})
            return {"chat": args.chat, "action": args.action, "user_id": args.user_id, "ok": True}
    except TelegramError as exc:
        return _fail(exc)
    return ToolError(f"unknown action {args.action}", {"reason": "invalid_input"})


@plugin.tool(toolset=TOOLSET, emoji="📥", summary="Drain Telegram bot updates into the local digest store")
def telegram_digest(ctx: ToolCall, args: DigestArgs) -> object:
    """Call getUpdates (short poll, offset-tracked) and store every message update in the local
    SQLite digest (chat, sender, time, text). Only works when no webhook is set on the bot.
    Safe to run repeatedly and from cron; returns how many new messages were stored."""
    try:
        client = _client(ctx.services)
    except TelegramError as exc:
        return _fail(exc)
    with store.open_db(ctx.services.data_dir) as conn:
        stored = 0
        pages = 0
        offset = store.get_offset(conn)
        limit = _max_pages(ctx.services)
        try:
            while pages < limit:
                params: dict[str, Any] = {"timeout": 0, "limit": 100, "allowed_updates": ["message"]}
                if offset is not None:
                    params["offset"] = offset
                updates = client.call("getUpdates", params) or []
                if not updates:
                    break
                for update in updates:
                    update_id = int(update.get("update_id", 0))
                    offset = max(offset or 0, update_id + 1)
                    message = update.get("message") or update.get("edited_message") or {}
                    if message and store.store_message(conn, update, message):
                        stored += 1
                pages += 1
                if len(updates) < 100:
                    break
        except TelegramError as exc:
            return _fail(exc)
        if offset is not None:
            store.set_offset(conn, offset)
        conn.commit()
        total = store.count(conn)
    return {"stored": stored, "total": total, "next_offset": offset, "pages": pages}


@plugin.tool(toolset=TOOLSET, emoji="📤", summary="Export the Telegram digest as day-grouped Markdown + JSON")
def telegram_export(ctx: ToolCall, args: ExportArgs) -> object:
    """Export stored digest messages (optionally one chat and/or the last N days) as
    day-grouped Markdown (UTC days, 'HH:MM Name: text') plus a JSON event list — shaped to
    feed the minutes plugin's transcript/chat-log parser."""
    since_ts = int(time.time()) - args.since_days * 86400
    with store.open_db(ctx.services.data_dir) as conn:
        rows = store.query(conn, chat=args.chat, since_ts=since_ts)
    if not rows:
        return {"markdown": "", "count": 0, "events": []}
    lines = [f"# Telegram export ({len(rows)} messages)", ""]
    current_day = None
    events = []
    for row in rows:
        moment = datetime.fromtimestamp(int(row["ts"] or 0), tz=timezone.utc)
        day = moment.strftime("%Y-%m-%d")
        if day != current_day:
            if current_day is not None:
                lines.append("")
            lines.append(f"## {day}")
            lines.append("")
            current_day = day
        who = row["username"] or row["user_id"] or "unknown"
        lines.append(f"- {moment.strftime('%H:%M')} {who}: {row['text']}")
        events.append({"ts": row["ts"], "iso": moment.isoformat(), "chat": row["chat_title"],
                       "chat_id": row["chat_id"], "user": who, "text": row["text"]})
    return {"markdown": "\n".join(lines), "count": len(rows), "events": events}


# ── CLI ──────────────────────────────────────────────────────────────────────

ROOT_HELP = ("Usage: eva telegram chat CHAT | send CHAT TEXT [--parse-mode M] | export [--chat C] [--since-days N]\n"
             "Needs EVA_TELEGRAM_BOT_TOKEN (BotFather token). Tools: telegram_chat_info, telegram_members,\n"
             "telegram_send, telegram_poll, telegram_manage, telegram_digest, telegram_export.")


@plugin.cli_command("telegram", "Telegram Bot API tools")
def telegram_cli(ctx: CliContext, args) -> CliResult:
    return CliResult(ROOT_HELP, 0)


@plugin.cli_command("telegram chat", "Chat info from the Telegram Bot API",
                    arguments=(CliArgument("chat", help="Chat id or @username"),))
def telegram_chat_cli(ctx: CliContext, args) -> CliResult:
    try:
        client = TelegramClient(ctx.services)
        chat = client.call("getChat", {"chat_id": str(args.get("chat") or "")}) or {}
        count = client.call("getChatMemberCount", {"chat_id": str(args.get("chat") or "")})
    except TelegramError as exc:
        return CliResult(str(exc), 1)
    return CliResult(f"{chat.get('title') or chat.get('username') or chat.get('id')} ({chat.get('type')}) — "
                     f"{count} members", 0)


@plugin.cli_command("telegram send", "Send a Telegram message",
                    arguments=(CliArgument("chat", help="Chat id or @username"),
                               CliArgument("text", help="Message text"),
                               CliArgument("--parse-mode", help="HTML, Markdown or MarkdownV2")))
def telegram_send_cli(ctx: CliContext, args) -> CliResult:
    try:
        client = TelegramClient(ctx.services)
        chunks = split_message(str(args.get("text") or ""))
        for index, chunk in enumerate(chunks):
            params: dict[str, Any] = {"chat_id": str(args.get("chat") or ""), "text": chunk}
            if args.get("parse_mode"):
                params["parse_mode"] = str(args.get("parse_mode"))
            client.call("sendMessage", params)
    except TelegramError as exc:
        return CliResult(str(exc), 1)
    return CliResult(f"sent {len(chunks)} message(s)", 0)


__all__ = [
    "ChatArgs", "DigestArgs", "ExportArgs", "ManageArgs", "PollArgs", "SendArgs", "TOOLSET",
    "plugin", "telegram_chat_info", "telegram_digest", "telegram_export", "telegram_manage",
    "telegram_members", "telegram_poll", "telegram_send",
]
