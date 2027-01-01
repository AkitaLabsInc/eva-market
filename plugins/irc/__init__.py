"""IRC for Eva — an IRC platform adapter, tools and CLI (standard library only).

- One IRC connection per gateway (``.irc_client``: socket/ssl/select/threading; plain
  TCP or TLS, PASS and SASL PLAIN, NICK/USER registration, keepalive, reconnect).
- Inbound PRIVMSGs and CTCP ACTIONs from nicks on ``EVA_IRC_ALLOWED_USERS`` become Eva
  turns (channel messages only when they mention the bot's nick unless
  ``mention_required`` is off; private messages always). Replies go back to the channel
  or nick, split to the 512-byte IRC line limit.
- Local ring-buffer history and connection state in SQLite under ``services.data_dir``
  (``.irc_store``), powering the ``irc`` toolset and ``eva irc status|channels|send|history``.

The plugin SDK has no ``trusted_inbound`` flag, so inbound turns are gated by the nick
allowlist ``EVA_IRC_ALLOWED_USERS`` — empty refuses every sender. See the README for the
full disclosure.
"""

from __future__ import annotations

from hermes_sdk import Plugin, Services, ToolCall
from hermes_sdk.platform import Platform, PlatformDashboard, PlatformSettings, PlatformTraits

from . import adapter as _adapter
from . import irc_tools as _tools
from .adapter import IrcAdapter, standalone_send
from .irc_cli import register as _register_cli

plugin = Plugin()
_register_cli(plugin)

PLATFORM_NAME = "irc"
TOOLSET = "irc"


def _available(services: Services) -> bool:
    """The IRC client is standard library only — always available."""
    return True


def _configured(services: Services, settings: PlatformSettings) -> bool:
    """Set up once a valid server and nick are configured."""
    return _adapter.is_configured(services, settings)


def _seed(services: Services) -> dict[str, object]:
    """Seed ``platforms.irc.extra`` from environment variables for env-only setups."""
    return _adapter.seed_env(services) or {}


def _create(services: Services, settings: PlatformSettings) -> IrcAdapter:
    """Build one transport for one gateway connection."""
    return IrcAdapter(services, settings)


def _parse_target(target_ref: str) -> tuple[str, str | None] | None:
    """A typed delivery target is the channel or nick carried in ``chat_id``."""
    return _adapter._parse_send_target(target_ref)


plugin.platform(
    Platform(
        name=PLATFORM_NAME,
        label="IRC",
        available=_available,
        create=_create,
        configured=_configured,
        seed=_seed,
        home_channel_env=_adapter.ENV_HOME_CHANNEL,
        allowed_users_env=_adapter.ENV_ALLOWED_USERS,
        allowlist_suppresses_pairing=True,
        standalone_send=standalone_send,
        parse_target=_parse_target,
        required_env=(),
        shared_env_prefixes=("EVA_IRC_",),
        traits=PlatformTraits(
            max_message_length=_adapter.MAX_MESSAGE_LENGTH,
            splits_long_messages=True,
            supports_message_editing=False,
            supports_code_blocks=False,
            emoji="💬",
            platform_hint=_adapter.PLATFORM_HINT,
        ),
        dashboard=PlatformDashboard(
            label="IRC",
            description=_adapter.DASHBOARD_DESCRIPTION,
            docs_url="https://github.com/AkitaLabsInc/eva-market/tree/main/plugins/irc#readme",
            env_vars=(
                "EVA_IRC_SERVER",
                "EVA_IRC_PORT",
                "EVA_IRC_TLS",
                "EVA_IRC_NICK",
                "EVA_IRC_CHANNELS",
                "EVA_IRC_SERVER_PASSWORD",
                "EVA_IRC_SASL_USERNAME",
                "EVA_IRC_SASL_PASSWORD",
                "EVA_IRC_ALLOWED_USERS",
                "EVA_IRC_HOME_CHANNEL",
            ),
        ),
    )
)


# ── tools (toolset: irc) ─────────────────────────────────────────────────────


@plugin.tool(toolset=TOOLSET, emoji="📡", summary="IRC connection status")
def irc_status(ctx: ToolCall) -> object:
    """Show the IRC connection state: nick, server/port/TLS, joined and configured
    channels, the nick allowlist, and counters for messages seen, dispatched, sent and
    dropped. Works even when the gateway has never connected (shows the saved state)."""
    return _tools.status(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="💬", summary="List IRC channels")
def irc_channels(ctx: ToolCall) -> object:
    """List the IRC channels Eva knows: configured auto-join channels and channels joined
    or seen, each with its topic, members and joined/configured flags."""
    return _tools.channels(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="📨", summary="Send an IRC message")
def irc_send(ctx: ToolCall, args: _tools.SendParams) -> object:
    """Send a message to an IRC channel (e.g. #general) or nick. The text is split into
    several IRC messages when needed; set action=true to send a CTCP ACTION (/me).
    Uses the live gateway connection when present, otherwise a short-lived connection."""
    return _tools.send(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, emoji="📝", summary="Read IRC history")
def irc_history(ctx: ToolCall, args: _tools.HistoryParams) -> object:
    """Read recent messages from the local IRC ring buffer: newest last, up to `limit`
    entries. Give a channel or nick, or omit it for the home/default channel (all
    channels when neither is set). Entries carry ts, channel, nick, kind and text."""
    return _tools.history(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, emoji="🚪", summary="Join an IRC channel")
def irc_join(ctx: ToolCall, args: _tools.ChannelParams) -> object:
    """Join an IRC channel on the running gateway connection (needs the gateway to own a
    connected IRC adapter in this process)."""
    return _tools.join(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, emoji="🚪", summary="Leave an IRC channel")
def irc_part(ctx: ToolCall, args: _tools.ChannelParams) -> object:
    """Leave an IRC channel on the running gateway connection, optionally with a reason."""
    return _tools.part(ctx.services, args.model_dump(exclude_none=True))


__all__ = [
    "IrcAdapter",
    "PLATFORM_NAME",
    "plugin",
    "standalone_send",
]
