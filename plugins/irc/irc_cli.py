"""``eva irc …`` — command-line interface for the IRC plugin."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult, ToolError

from . import irc_tools as _tools


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=1, ensure_ascii=False, default=str)


def _fail(text: str) -> CliResult:
    return CliResult(f"✗ {text}", status=1)


def _dropped_total(counts: Mapping[str, Any]) -> int:
    total = 0
    for key in ("dropped_allowlist", "dropped_unmentioned", "dropped_own", "dropped_duplicate"):
        try:
            total += int(counts.get(key) or 0)
        except (TypeError, ValueError):
            continue
    return total


def register(plugin) -> None:
    """Attach every ``eva irc`` command to the plugin object."""

    @plugin.cli_command("irc", "IRC platform — status, channels, send, history")
    def irc_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(
            "Use: eva irc status | channels | send <target> <message> | history [channel]"
        )

    @plugin.cli_command(
        "irc status",
        "Connection state, channels, allowlist and counters",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def irc_status(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        info = _tools.status(ctx.services)
        if args.get("json"):
            return CliResult(_json(info))
        lines = ["IRC status"]
        if info["server"]:
            transport = "TLS" if info["tls"] else "plain"
            lines.append(f"  Server:     {info['server']}:{info['port']} ({transport})")
        else:
            lines.append("  Server:     (not configured)")
        lines.append(f"  Nick:       {info['nick']}")
        if info["connected"]:
            since = info.get("connected_since") or ""
            lines.append(f"  State:      connected{' since ' + since if since else ''}")
        else:
            lines.append("  State:      disconnected")
        joined = info.get("joined_channels") or []
        configured = info.get("configured_channels") or []
        lines.append(f"  Joined:     {', '.join(joined) if joined else 'none'}")
        lines.append(f"  Configured: {', '.join(configured) if configured else 'none'}")
        lines.append(f"  Home:       {info.get('home_channel') or '(not set)'}")
        allow = info.get("allowlist") or {}
        nicks = allow.get("nicks") or []
        lines.append(
            "  Allowlist:  "
            + (", ".join(nicks) if nicks else "empty — every inbound sender is refused")
        )
        lines.append(
            "  Mention:    "
            + ("required in channels" if info.get("mention_required") else "not required")
        )
        counts = info.get("counts") or {}
        lines.append(
            "  Messages:   seen {seen}, dispatched {dispatched}, sent {sent}, "
            "dropped {dropped} (allowlist {allow}, unmentioned {unmentioned})".format(
                seen=counts.get("seen", 0),
                dispatched=counts.get("dispatched", 0),
                sent=counts.get("sent", 0),
                dropped=_dropped_total(counts),
                allow=counts.get("dropped_allowlist", 0),
                unmentioned=counts.get("dropped_unmentioned", 0),
            )
        )
        if counts.get("reconnects"):
            lines.append(f"  Reconnects: {counts['reconnects']}")
        error = info.get("last_error") or ""
        if error:
            lines.append(f"  Last error: {error}")
        if not info.get("configured"):
            lines.append("  ✗ not configured — set the server plugin setting or EVA_IRC_SERVER")
            return CliResult("\n".join(lines), status=1)
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "irc channels",
        "Joined and configured channels with topics",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def irc_channels_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        info = _tools.channels(ctx.services)
        if args.get("json"):
            return CliResult(_json(info))
        rows = info["channels"]
        if not rows:
            return CliResult("No IRC channels configured or joined yet.")
        lines = ["IRC channels"]
        for row in rows:
            flags = []
            if row["joined"]:
                flags.append("joined")
            if row["configured"]:
                flags.append("configured")
            if not flags:
                flags.append("seen")
            line = f"  {row['name']}  [{', '.join(flags)}]"
            if row.get("members"):
                line += f"  {len(row['members'])} members"
            if row.get("topic"):
                line += f"  — {row['topic']}"
            lines.append(line)
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "irc send",
        "Send a message to an IRC channel or nick",
        arguments=(
            CliArgument("target", "Channel (e.g. #general) or nick"),
            CliArgument("message", "Message text (quote it if it has spaces)"),
            CliArgument("--action", "Send as a CTCP ACTION (/me)", flag=True),
        ),
    )
    def irc_send_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        target = str(args.get("target") or "").strip()
        message = str(args.get("message") or "")
        action = bool(args.get("action"))
        try:
            result = _tools.send(
                ctx.services, {"target": target, "message": message, "action": action}
            )
        except Exception as exc:  # noqa: BLE001 - CLI reports failures as text
            return _fail(str(exc))
        if isinstance(result, ToolError):
            return _fail(result.message)
        ids = ", ".join(result.get("message_ids") or [])
        verb = "action" if action else "message"
        parts = result.get("parts", 1)
        return CliResult(
            f"✓ sent {parts} {verb} part(s) to {result.get('target')} ({ids})"
        )

    @plugin.cli_command(
        "irc history",
        "Recent messages from the local ring buffer",
        arguments=(
            CliArgument("channel", "Channel or nick (default: home/default channel)", optional=True),
            CliArgument("--limit", "Number of messages (1-200)", kind=int, default=20),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def irc_history_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        info = _tools.history(
            ctx.services,
            {"channel": args.get("channel"), "limit": args.get("limit") or 20},
        )
        if args.get("json"):
            return CliResult(_json(info))
        messages = info["messages"]
        if not messages:
            where = info.get("channel") or "any channel"
            return CliResult(f"No IRC messages recorded for {where} yet.")
        lines = [
            f"IRC history — {info.get('channel') or 'all channels'} (last {len(messages)})"
        ]
        for message in messages:
            stamp = str(message.get("ts") or "")
            clock = stamp[11:19] if len(stamp) >= 19 else (stamp or "??:??:??")
            nick = message.get("nick") or "?"
            kind = message.get("kind") or "message"
            text = message.get("text") or ""
            if kind == "action":
                lines.append(f"  {clock} * {nick} {text}")
            elif kind in ("join", "part", "kick", "topic"):
                lines.append(f"  {clock} — {nick} {kind}{': ' + text if text else ''}")
            elif kind == "notice":
                lines.append(f"  {clock} -{nick}- {text}")
            else:
                lines.append(f"  {clock} <{nick}> {text}")
        return CliResult("\n".join(lines))
