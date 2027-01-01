"""Agent-facing tool handlers for the IRC plugin (wrapped by ``@plugin.tool`` in __init__)."""

from __future__ import annotations

from typing import Any

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .adapter import (
    live_adapter,
    one_shot_send,
    resolve_config,
    resolve_home_channel,
    validate_config,
)
from .irc_client import IrcError
from .irc_codec import is_channel, irc_casefold, valid_target
from .irc_store import IrcStore


class SendParams(ToolParams, extra="ignore"):
    target: str = Field(description="IRC channel (e.g. #general) or nick to send to")
    message: str = Field(description="Message text; long text is split to IRC line limits")
    action: bool = Field(default=False, description="Send as a CTCP ACTION (/me style)")


class HistoryParams(ToolParams, extra="ignore"):
    channel: str | None = Field(
        default=None,
        description="Channel or nick to read; omit for the home/default channel (or all channels when none is set)",
    )
    limit: int = Field(default=20, description="Number of recent messages to return (1-200)")


class ChannelParams(ToolParams, extra="ignore"):
    channel: str = Field(description="IRC channel name, e.g. #general")
    reason: str | None = Field(default=None, description="Optional PART reason (ignored by irc_join)")


class EmptyParams(ToolParams, extra="ignore"):
    """No arguments (kept as a model so future options can be added without a schema break)."""


def _store(services: Services, config) -> IrcStore:
    return IrcStore(services.data_dir, history_limit=config.history_limit)


def status(services: Services) -> dict[str, Any]:
    """Connection state, channels, allowlist and counters (live when the gateway is here)."""
    config = resolve_config(services)
    store = _store(services, config)
    saved = store.status()
    live = live_adapter(services)
    if live is not None:
        connected = live.is_connected
    else:
        connected = bool(saved.get("connected"))
    if connected and live is not None and live._client is not None:
        nick = live._client.nick
        joined = list(live._client.joined_channels)
        server = live.config.server or config.server
        port = live.config.effective_port
        tls = live.config.tls
    else:
        nick = str(saved.get("nick") or config.nick)
        joined = [str(name) for name in (saved.get("joined_channels") or [])]
        server = config.server or str(saved.get("server") or "")
        port = config.effective_port if config.server else int(saved.get("port") or 0)
        tls = config.tls
    allowlist = list(config.allowlist)
    return {
        "connected": connected,
        "configured": validate_config(config),
        "nick": nick,
        "server": server,
        "port": port,
        "tls": bool(tls),
        "joined_channels": joined,
        "configured_channels": list(config.channels),
        "default_channel": config.default_channel,
        "home_channel": resolve_home_channel(services, None, config),
        "allowlist": {"nicks": allowlist, "enabled": bool(allowlist)},
        "mention_required": config.mention_required,
        "counts": dict(saved.get("counts") or {}),
        "connected_since": saved.get("connected_since"),
        "last_error": str(saved.get("last_error") or config.config_error or ""),
        "database": str(store.path),
    }


def channels(services: Services) -> dict[str, Any]:
    """Joined and configured channels with topic, members and flags."""
    config = resolve_config(services)
    store = _store(services, config)
    rows: dict[str, dict[str, Any]] = {row["name"]: row for row in store.channels()}
    live = live_adapter(services)
    live_joined: list[str] = []
    if live is not None and live.is_connected and live._client is not None:
        live_joined = list(live._client.joined_channels)

    def ensure(name: str) -> dict[str, Any]:
        return rows.setdefault(
            name,
            {
                "name": name,
                "topic": "",
                "joined": False,
                "configured": False,
                "members": [],
                "updated_at": "",
            },
        )

    for name in config.channels:
        ensure(name)["configured"] = True
    for name in live_joined:
        ensure(name)["joined"] = True
    if live is not None and live.is_connected:
        folded_joined = {irc_casefold(name) for name in live_joined}
        for name, row in rows.items():
            row["joined"] = irc_casefold(name) in folded_joined
    ordered = [rows[name] for name in sorted(rows, key=irc_casefold)]
    out: list[dict[str, Any]] = []
    for row in ordered:
        data = dict(row)
        data["joined"] = bool(data.get("joined"))
        data["configured"] = bool(data.get("configured"))
        data["members"] = list(data.get("members") or [])
        data["member_count"] = len(data["members"])
        data["topic"] = str(data.get("topic") or "")
        out.append(data)
    return {"count": len(out), "channels": out}


def history(services: Services, args: dict[str, Any]) -> dict[str, Any]:
    """Recent messages from the local ring buffer (per channel, or the home channel)."""
    config = resolve_config(services)
    store = _store(services, config)
    raw_limit = args.get("limit")
    if raw_limit is None:
        limit = 20
    else:
        try:
            limit = int(raw_limit)
        except (TypeError, ValueError):
            limit = 20
    limit = max(1, min(200, limit))
    channel = str(args.get("channel") or "").strip()
    if not channel:
        channel = resolve_home_channel(services, None, config)
    messages = store.recent(channel or None, limit)
    return {"channel": channel or None, "count": len(messages), "messages": messages}


def send(services: Services, args: dict[str, Any]) -> Any:
    """Send to a channel or nick: over the live gateway connection when present, else one-shot."""
    target = str(args.get("target") or "").strip()
    message = str(args.get("message") or "")
    if not target:
        return ToolError("irc_send needs a target channel or nick", {"reason": "target_required"})
    if not message.strip():
        return ToolError("irc_send needs a non-empty message", {"reason": "message_required"})
    if not valid_target(target):
        return ToolError(f"invalid IRC target {target!r}", {"reason": "bad_target"})
    action = bool(args.get("action"))
    live = live_adapter(services)
    try:
        if live is not None:
            result = live.send_text_sync(target, message, action=action)
        else:
            result = one_shot_send(services, target, message, action=action)
    except IrcError as exc:
        return ToolError(f"irc_send failed: {exc}", {"reason": "send_failed"})
    except Exception as exc:  # noqa: BLE001 - surfaced to the model as a tool error
        return ToolError(
            f"irc_send failed: {type(exc).__name__}: {exc}", {"reason": "send_failed"}
        )
    return {"sent": True, **result}


def join(services: Services, args: dict[str, Any]) -> Any:
    """Join a channel on the running gateway connection."""
    channel = str(args.get("channel") or "").strip()
    if not is_channel(channel):
        return ToolError(f"not an IRC channel: {channel!r}", {"reason": "bad_channel"})
    live = live_adapter(services)
    if live is None:
        return ToolError(
            "IRC is not connected in this process; irc_join needs the running gateway connection",
            {"reason": "not_connected"},
        )
    try:
        result = live.join_channel(channel)
    except IrcError as exc:
        return ToolError(f"irc_join failed: {exc}", {"reason": "join_failed"})
    return {"sent": True, **result}


def part(services: Services, args: dict[str, Any]) -> Any:
    """Leave a channel on the running gateway connection."""
    channel = str(args.get("channel") or "").strip()
    if not is_channel(channel):
        return ToolError(f"not an IRC channel: {channel!r}", {"reason": "bad_channel"})
    live = live_adapter(services)
    if live is None:
        return ToolError(
            "IRC is not connected in this process; irc_part needs the running gateway connection",
            {"reason": "not_connected"},
        )
    reason = str(args.get("reason") or "").strip()
    try:
        result = live.part_channel(channel, reason)
    except IrcError as exc:
        return ToolError(f"irc_part failed: {exc}", {"reason": "part_failed"})
    return {"sent": True, **result}
