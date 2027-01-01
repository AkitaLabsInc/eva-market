"""CLI handlers for ``eva slack channels|users|history|thread|search|post|export``."""

from __future__ import annotations

import json
import os
from datetime import datetime
from typing import Any, Mapping
from zoneinfo import ZoneInfo

from hermes_sdk import CliContext, CliResult

from .service import (
    BOT_TOKEN_ENV,
    USER_TOKEN_ENV,
    SlackService,
    load_config,
    resolve_timezone,
)
from .slack_client import SlackError

ROOT_HELP = """Usage: eva slack channels|users|history|thread|search|post|export ...
  channels   List conversations the Slack token can see (id, name, privacy, topic, members)
  users      List the workspace member directory (id, username, real name, email where visible)
  history    Read a channel's messages by channel name or id (oldest/latest window, cursor)
  thread     Read a thread's parent and replies
  search     Search messages (needs EVA_SLACK_USER_TOKEN with search:read)
  post       Post a message to a channel, optionally in a thread (chat.postMessage)
  export     Export a channel's messages over a window as day-grouped Markdown + JSON
Slack access is always via https://slack.com/api/<method> through Eva's HTTP service; tokens are
read from Eva secrets (EVA_SLACK_BOT_TOKEN, optional EVA_SLACK_USER_TOKEN). Run
`eva slack <cmd> --help` for options."""


def _redacted(ctx: CliContext, text: object) -> str:
    out = str(text)
    for name in (BOT_TOKEN_ENV, USER_TOKEN_ENV):
        values = []
        try:
            values.append(str(ctx.services.secrets.get(name) or "").strip())
        except Exception:
            pass
        values.append(str(os.environ.get(name) or "").strip())
        for value in values:
            if value:
                out = out.replace(value, "[REDACTED]")
    redaction = getattr(ctx.services, "redaction", None)
    if redaction is not None:
        try:
            out = redaction.redact(out)
        except Exception:
            pass
    return out


def _fail(ctx: CliContext, exc: BaseException, label: str) -> CliResult:
    if isinstance(exc, (ValueError, SlackError)):
        return CliResult(_redacted(ctx, str(exc) or "Invalid arguments."), 1)
    return CliResult(f"{label} failed ({type(exc).__name__}).", 1)


def _json(value: Any) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False, default=str)


def _tz(ctx: CliContext) -> ZoneInfo:
    config = load_config(ctx.services)
    zone, _name = resolve_timezone(config.get("timezone"))
    return zone


def _display_time(iso: object, tz: ZoneInfo) -> str:
    try:
        moment = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
        return moment.astimezone(tz).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return str(iso or "")


def _message_lines(message: Mapping[str, Any], tz: ZoneInfo) -> list[str]:
    stamp = _display_time(message.get("datetime"), tz)
    speaker = message.get("user_name") or message.get("user") or "unknown"
    text = str(message.get("text") or "")
    lines = text.split("\n") if text else [""]
    first = lines[0]
    line = f"[{stamp}] {speaker}: {first}".rstrip()
    if message.get("reply_count"):
        line += f"  (thread: {message['reply_count']} replies, ts {message['ts']})"
    out = [line]
    for extra in lines[1:]:
        out.append("    " + extra)
    return out


def root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    return CliResult(ROOT_HELP, 0)


def channels(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    try:
        result = SlackService(ctx.services).list_channels(
            limit=args.get("limit"),
            cursor=args.get("cursor"),
            include_private=not bool(args.get("public_only")),
            include_archived=bool(args.get("include_archived")),
        )
    except (ValueError, SlackError) as exc:
        return _fail(ctx, exc, "slack channels")
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return _fail(ctx, exc, "slack channels")
    if args.get("json"):
        return CliResult(_json(result))
    items = result["channels"]
    if not items:
        return CliResult("No channels returned.")
    width = max(len(str(item["id"])) for item in items)
    lines = [f"{result['count']} channel(s):"]
    for item in items:
        visibility = "private" if item["is_private"] else "public"
        members = (
            f"{item['member_count']} members"
            if item.get("member_count") is not None
            else "members ?"
        )
        line = f"{str(item['id']):<{width}}  #{item['name']:<22} {visibility:<7} {members}"
        if item.get("is_archived"):
            line += "  archived"
        topic = " ".join(str(item.get("topic") or "").split())
        if topic:
            line += f"  — {topic[:90]}"
        lines.append(line.rstrip())
    if result.get("next_cursor"):
        lines.append(f"Next cursor: {result['next_cursor']}")
    return CliResult("\n".join(lines))


def users(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    try:
        result = SlackService(ctx.services).list_users(
            limit=args.get("limit"), cursor=args.get("cursor")
        )
    except (ValueError, SlackError) as exc:
        return _fail(ctx, exc, "slack users")
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return _fail(ctx, exc, "slack users")
    if args.get("json"):
        return CliResult(_json(result))
    items = result["users"]
    if not items:
        return CliResult("No users returned.")
    lines = [f"{result['count']} user(s):"]
    for item in items:
        handle = item.get("name") or item["id"]
        name = item.get("real_name") or item.get("display_name") or ""
        parts = [f"{str(item['id']):<12}", f"{str(handle):<18}"]
        if name and name != handle:
            parts.append(f"({name})")
        if item.get("email"):
            parts.append(f"<{item['email']}>")
        flags = []
        if item.get("is_bot"):
            flags.append("bot")
        if item.get("deleted"):
            flags.append("deleted")
        if flags:
            parts.append("[" + ",".join(flags) + "]")
        lines.append(" ".join(part for part in parts if part))
    if result.get("next_cursor"):
        lines.append(f"Next cursor: {result['next_cursor']}")
    return CliResult("\n".join(lines))


def history(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    try:
        result = SlackService(ctx.services).history(
            args.get("channel"),
            oldest=args.get("oldest"),
            latest=args.get("latest"),
            limit=args.get("limit"),
            cursor=args.get("cursor"),
        )
    except (ValueError, SlackError) as exc:
        return _fail(ctx, exc, "slack history")
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return _fail(ctx, exc, "slack history")
    if args.get("json"):
        return CliResult(_json(result))
    channel = result["channel"]
    label = f"#{channel['name']}" if channel.get("name") else str(channel.get("id"))
    tz = _tz(ctx)
    lines = [f"{label} — {result['count']} message(s)"]
    if not result["messages"]:
        lines.append("No messages returned for this window.")
    else:
        for message in result["messages"]:
            lines.extend(_message_lines(message, tz))
    if result.get("next_cursor"):
        lines.append(f"Next cursor: {result['next_cursor']}")
    return CliResult("\n".join(lines))


def thread(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    try:
        result = SlackService(ctx.services).thread(
            args.get("channel"),
            args.get("ts"),
            oldest=args.get("oldest"),
            latest=args.get("latest"),
            limit=args.get("limit"),
            cursor=args.get("cursor"),
        )
    except (ValueError, SlackError) as exc:
        return _fail(ctx, exc, "slack thread")
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return _fail(ctx, exc, "slack thread")
    if args.get("json"):
        return CliResult(_json(result))
    channel = result["channel"]
    label = f"#{channel['name']}" if channel.get("name") else str(channel.get("id"))
    tz = _tz(ctx)
    lines = [f"{label} — thread {result['thread_ts']}: {result['count']} repl(ies)"]
    if result.get("parent"):
        lines.extend(_message_lines(result["parent"], tz))
    for reply in result.get("replies") or []:
        lines.extend(_message_lines(reply, tz))
    if result.get("next_cursor"):
        lines.append(f"Next cursor: {result['next_cursor']}")
    return CliResult("\n".join(lines))


def search(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    try:
        result = SlackService(ctx.services).search(
            args.get("query"),
            limit=args.get("limit"),
            sort=args.get("sort"),
            sort_dir=args.get("sort_dir"),
            page=args.get("page"),
            cursor=args.get("cursor"),
        )
    except (ValueError, SlackError) as exc:
        return _fail(ctx, exc, "slack search")
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return _fail(ctx, exc, "slack search")
    if args.get("json"):
        return CliResult(_json(result))
    tz = _tz(ctx)
    total = result.get("total")
    total_text = f" of {total}" if total is not None else ""
    lines = [f"Search '{result['query']}': {result['count']}{total_text} match(es)"]
    if not result["messages"]:
        lines.append("No messages matched the query.")
    for match in result["messages"]:
        channel = match.get("channel") or {}
        chan_label = f"#{channel.get('name')}" if channel.get("name") else str(channel.get("id") or "?")
        speaker = match.get("user_name") or match.get("user") or "unknown"
        stamp = _display_time(match.get("datetime"), tz)
        text = " ".join(str(match.get("text") or "").split())
        lines.append(f"[{stamp}] {chan_label} — {speaker}: {text}")
        if match.get("permalink"):
            lines.append(f"    {match['permalink']}")
    if result.get("next_cursor"):
        lines.append(f"Next cursor: {result['next_cursor']}")
    return CliResult("\n".join(lines))


def post(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    try:
        result = SlackService(ctx.services).post(
            args.get("channel"), args.get("text"), thread_ts=args.get("thread_ts")
        )
    except (ValueError, SlackError) as exc:
        return _fail(ctx, exc, "slack post")
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return _fail(ctx, exc, "slack post")
    if args.get("json"):
        return CliResult(_json(result))
    label = f"#{result['channel_name']}" if result.get("channel_name") else result["channel"]
    line = f"Posted to {label} ({result['channel']}): ts {result['ts']}"
    if result.get("thread_ts"):
        line += f" in thread {result['thread_ts']}"
    return CliResult(line)


def export(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    try:
        result = SlackService(ctx.services).export(
            args.get("channel"),
            oldest=args.get("oldest"),
            latest=args.get("latest"),
            path=args.get("out"),
            include_replies=bool(args.get("include_replies")),
            max_messages=args.get("max_messages"),
        )
    except (ValueError, SlackError) as exc:
        return _fail(ctx, exc, "slack export")
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return _fail(ctx, exc, "slack export")
    if args.get("json"):
        return CliResult(_json(result))
    if result.get("written"):
        return CliResult(
            f"Wrote {result['path']} ({result['markdown_bytes']} bytes) and "
            f"{result['json_path']} ({result['json_bytes']} bytes) — "
            f"{result['message_count']} message(s), {result['day_count']} day(s)."
        )
    return CliResult(result["markdown"])
