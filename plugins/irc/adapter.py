"""IRC platform adapter for Eva — channels and private chats on any IRC network.

Inbound: an allowlisted nick's PRIVMSG (or CTCP ACTION) becomes an ``Inbound`` record and
starts an Eva turn. Channel messages must mention the bot's nick unless
``mention_required`` is switched off; private messages always reach the agent. The trust
gate is the nick allowlist in ``EVA_IRC_ALLOWED_USERS`` (empty refuses everyone), checked
here as well as by the gateway's own allowlist.

Outbound: replies go to the channel or nick named by ``chat_id``, split to the 512-byte
IRC line limit. Anything that does not fit is sent as several PRIVMSGs; a Receipt carries
every message id that was accepted.

Everything the CLI and the tools show lives in :class:`~.irc_store.IrcStore` (SQLite under
``services.data_dir``) so it survives across processes; a process-local registry of live
adapters lets ``irc_join``/``irc_part``/``irc_send`` reach the running gateway connection
when they run in-process.
"""

from __future__ import annotations

import asyncio
import logging
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass, field
from inspect import isawaitable
from pathlib import Path
from typing import Any, Optional

from hermes_sdk import Services
from hermes_sdk.platform import ChatInfo, Inbound, Outbound, PlatformSettings, Receipt

from .irc_client import (
    IrcClient,
    IrcClientConfig,
    IrcError,
    IrcEvent,
    IrcNotConnected,
)
from .irc_codec import (
    CTCP_DELIMITER,
    DEFAULT_MESSAGE_LIMIT,
    is_channel,
    is_valid_nick,
    irc_casefold,
    strip_mention,
    valid_target,
)
from .irc_store import IrcStore, utc_now

logger = logging.getLogger(__name__)

PLATFORM_NAME = "irc"
MAX_MESSAGE_LENGTH = DEFAULT_MESSAGE_LIMIT
DEFAULT_NICK = "eva"
DEFAULT_USERNAME = "eva"
DEFAULT_REALNAME = "Eva"
DEFAULT_PORT = 6667
DEFAULT_TLS_PORT = 6697
DEFAULT_CONNECT_TIMEOUT = 15.0
DEFAULT_PING_INTERVAL = 120.0
DEFAULT_RECONNECT_SECONDS = 2.0
DEFAULT_RECONNECT_MAX_SECONDS = 60.0
DEFAULT_HISTORY_LIMIT = 200
DEFAULT_DEDUPE_SECONDS = 1.0
MAX_DEDUPE_ENTRIES = 2048

PLATFORM_HINT = (
    "This conversation is an IRC chat. Reply in plain text: IRC clients show Markdown "
    "literally, so avoid tables, headings and heavy formatting. Long replies are split "
    "into several IRC messages automatically. In channels you only hear messages that "
    "mention your nick; private messages always reach you."
)

DASHBOARD_DESCRIPTION = (
    "Connect Eva to an IRC server as its own nick: channel and private chat, history, "
    "tools and an `eva irc` CLI. Standard library only; plain TCP or TLS."
)

# ── environment names ─────────────────────────────────────────────────────────
ENV_SERVER = "EVA_IRC_SERVER"
ENV_PORT = "EVA_IRC_PORT"
ENV_TLS = "EVA_IRC_TLS"
ENV_NICK = "EVA_IRC_NICK"
ENV_CHANNELS = "EVA_IRC_CHANNELS"
ENV_DEFAULT_CHANNEL = "EVA_IRC_DEFAULT_CHANNEL"
ENV_SASL_USERNAME = "EVA_IRC_SASL_USERNAME"
ENV_SASL_PASSWORD = "EVA_IRC_SASL_PASSWORD"
ENV_SERVER_PASSWORD = "EVA_IRC_SERVER_PASSWORD"
ENV_ALLOWED_USERS = "EVA_IRC_ALLOWED_USERS"
ENV_HOME_CHANNEL = "EVA_IRC_HOME_CHANNEL"

_TRUE_FLAGS = frozenset({"1", "true", "yes", "on"})
_FALSE_FLAGS = frozenset({"", "0", "false", "no", "off"})


# ── small helpers ─────────────────────────────────────────────────────────────


def _read_secret(services: Services, *names: str) -> str:
    """First non-empty declared secret among *names*; tolerant of an undeclared name."""
    for name in names:
        try:
            value = services.secrets.get(name)
        except Exception:  # health: allow BLE001 -- an undeclared name is just absent
            value = None
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


def _read_setting(services: Services, key: str) -> Any:
    try:
        return services.settings.get(key, None)
    except Exception:  # health: allow BLE001 -- a missing settings store reads as unset
        return None


def _as_bool(value: Any, default: bool = False) -> bool:
    """Parse a config flag the way YAML/env can hand it over (``"false"`` is False)."""
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in _TRUE_FLAGS:
            return True
        if text in _FALSE_FLAGS:
            return False
    return default


def _parse_flag(value: Any, *, name: str, default: bool = True) -> tuple[bool, str]:
    """Strict boolean for ``use_tls_verify``: a typo must never silently disable checks."""
    if value is None:
        return default, ""
    if isinstance(value, bool):
        return value, ""
    if isinstance(value, str):
        text = value.strip().lower()
        if text in _TRUE_FLAGS:
            return True, ""
        if text in _FALSE_FLAGS:
            return False, ""
    return default, f"{name} must be a boolean (got {value!r}); using {default}"


def parse_allowlist(value: Any) -> tuple[str, ...]:
    """Parse ``EVA_IRC_ALLOWED_USERS``: comma/space separated nicks, ``*`` allows everyone."""
    if value is None:
        return ()
    items: list[str] = []
    if isinstance(value, str):
        items = [part for part in re.split(r"[,\s]+", value) if part]
    elif isinstance(value, (list, tuple, set, frozenset)):
        for entry in value:
            if isinstance(entry, str):
                items.extend(part for part in re.split(r"[,\s]+", entry) if part)
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        clean = item.strip()
        if not clean:
            continue
        folded = clean if clean == "*" else irc_casefold(clean)
        if folded in seen:
            continue
        seen.add(folded)
        out.append(clean)
    return tuple(out)


def parse_channels(value: Any) -> tuple[str, ...]:
    """Parse the ``channels`` setting: a YAML list or a comma/space separated string."""
    if value is None:
        return ()
    items: list[str] = []
    if isinstance(value, str):
        items = [part for part in re.split(r"[,\s]+", value) if part]
    elif isinstance(value, (list, tuple, set, frozenset)):
        for entry in value:
            if isinstance(entry, str):
                items.extend(part for part in re.split(r"[,\s]+", entry) if part)
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        clean = item.strip()
        if not clean:
            continue
        if not is_channel(clean):
            logger.warning("[irc] ignoring invalid channel name %r in channels setting", clean)
            continue
        folded = irc_casefold(clean)
        if folded in seen:
            continue
        seen.add(folded)
        out.append(clean)
    return tuple(out)


def _parse_send_target(ref: str) -> tuple[str, str | None] | None:
    """Chat-id parser for delivery targets: strip blanks and an optional ``irc:`` prefix."""
    text = str(ref or "").strip()
    if text.lower().startswith("irc:"):
        text = text[4:].strip()
    return (text, None) if text else None


# ── configuration ─────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class IrcConfig:
    """The resolved plugin configuration (extra > settings > env secrets > defaults)."""

    server: str = ""
    port: int = 0
    tls: bool = False
    tls_verify: bool = True
    tls_ca_file: str = ""
    nick: str = DEFAULT_NICK
    username: str = DEFAULT_USERNAME
    realname: str = DEFAULT_REALNAME
    channels: tuple[str, ...] = ()
    default_channel: str = ""
    sasl_username: str = ""
    sasl_password: str = field(default="", repr=False)
    server_password: str = field(default="", repr=False)
    mention_required: bool = True
    reconnect_seconds: float = DEFAULT_RECONNECT_SECONDS
    reconnect_max_seconds: float = DEFAULT_RECONNECT_MAX_SECONDS
    message_limit: int = DEFAULT_MESSAGE_LIMIT
    history_limit: int = DEFAULT_HISTORY_LIMIT
    ping_interval: float = DEFAULT_PING_INTERVAL
    connect_timeout: float = DEFAULT_CONNECT_TIMEOUT
    dedupe_seconds: float = DEFAULT_DEDUPE_SECONDS
    allowlist: tuple[str, ...] = ()
    config_error: str = ""

    @property
    def effective_port(self) -> int:
        return self.port or (DEFAULT_TLS_PORT if self.tls else DEFAULT_PORT)

    @property
    def home_channel(self) -> str:
        return self.default_channel


def resolve_config(services: Services, settings: Optional[PlatformSettings] = None) -> IrcConfig:
    """Resolve one adapter's configuration without side effects.

    Precedence per key: ``platforms.irc.extra`` (including environment values seeded by
    ``seed_env``) → plugin settings (``plugins.entries.irc.settings``) → declared
    environment variables via ``services.secrets`` → default. Secrets: server password
    from ``PlatformSettings.token`` or ``EVA_IRC_SERVER_PASSWORD``; SASL password from
    ``EVA_IRC_SASL_PASSWORD``; the nick allowlist from ``EVA_IRC_ALLOWED_USERS``.
    """
    extra: Mapping[str, Any] = (
        (getattr(settings, "extra", None) or {}) if settings is not None else {}
    )
    errors: list[str] = []

    def pick(key: str) -> Any:
        if key in extra:
            value = extra[key]
            if value is not None and not (isinstance(value, str) and not value.strip()):
                return value
        value = _read_setting(services, key)
        if value is not None and not (isinstance(value, str) and not value.strip()):
            return value
        return None

    def pick_str(key: str, *env_names: str, default: str = "") -> str:
        value = pick(key)
        if value is not None:
            return str(value).strip()
        return _read_secret(services, *env_names) or default

    def pick_float(key: str, *env_names: str, default: float) -> float:
        raw = pick(key)
        if raw is None:
            raw = _read_secret(services, *env_names) or None
        if raw is None or raw == "":
            return default
        try:
            return float(raw)
        except (TypeError, ValueError):
            errors.append(f"{key} must be a number (got {raw!r})")
            return default

    def pick_int(key: str, *env_names: str, default: int) -> int:
        raw = pick(key)
        if raw is None:
            raw = _read_secret(services, *env_names) or None
        if raw is None or raw == "":
            return default
        try:
            return int(float(raw))
        except (TypeError, ValueError):
            errors.append(f"{key} must be an integer (got {raw!r})")
            return default

    server = pick_str("server", ENV_SERVER)
    raw_tls = pick("tls")
    if raw_tls is None:
        raw_tls = _read_secret(services, ENV_TLS) or None
    tls = _as_bool(raw_tls, False)
    port = pick_int("port", ENV_PORT, default=0)
    if port and not (1 <= port <= 65535):
        errors.append(f"port must be between 1 and 65535 (got {port})")
        port = 0

    raw_verify = pick("use_tls_verify")
    tls_verify, verify_error = _parse_flag(raw_verify, name="use_tls_verify", default=True)
    if verify_error:
        errors.append(verify_error)

    tls_ca_file = pick_str("tls_ca_file")
    nick = pick_str("nick", ENV_NICK, default=DEFAULT_NICK) or DEFAULT_NICK
    if not is_valid_nick(nick):
        errors.append(f"nick {nick!r} is not a valid IRC nick")
    username = pick_str("username", default=DEFAULT_USERNAME) or DEFAULT_USERNAME
    if any(ch.isspace() for ch in username) or len(username) > 32:
        errors.append(f"username {username!r} must be one word of at most 32 characters")
        username = DEFAULT_USERNAME
    realname = pick_str("realname", default=DEFAULT_REALNAME) or DEFAULT_REALNAME
    realname = realname.replace("\r", " ").replace("\n", " ")[:128]

    raw_channels = pick("channels")
    if raw_channels is None:
        raw_channels = _read_secret(services, ENV_CHANNELS) or None
    channels = parse_channels(raw_channels)

    default_channel = pick_str("default_channel", ENV_DEFAULT_CHANNEL)
    if default_channel and not is_channel(default_channel):
        errors.append(f"default_channel {default_channel!r} is not an IRC channel")
        default_channel = ""

    sasl_username = pick_str("sasl_username", ENV_SASL_USERNAME)
    sasl_password = _read_secret(services, ENV_SASL_PASSWORD)
    if sasl_username and not sasl_password:
        errors.append("sasl_username is set but EVA_IRC_SASL_PASSWORD is empty")
    if sasl_password and not sasl_username:
        errors.append("EVA_IRC_SASL_PASSWORD is set but sasl_username is empty")

    token = str(getattr(settings, "token", None) or "").strip() if settings is not None else ""
    server_password = token or _read_secret(services, ENV_SERVER_PASSWORD)
    if "\n" in server_password or "\r" in server_password:
        errors.append("server password must not contain a newline")

    mention_required = _as_bool(pick("mention_required"), True)
    reconnect_seconds = pick_float("reconnect_seconds", default=DEFAULT_RECONNECT_SECONDS)
    reconnect_max_seconds = pick_float(
        "reconnect_max_seconds", default=DEFAULT_RECONNECT_MAX_SECONDS
    )
    if reconnect_seconds < 0.05:
        reconnect_seconds = 0.05
    if reconnect_max_seconds < reconnect_seconds:
        reconnect_max_seconds = reconnect_seconds

    message_limit = pick_int("message_limit", default=DEFAULT_MESSAGE_LIMIT)
    if message_limit <= 0:
        message_limit = 0  # automatic: whatever the 512-byte line budget leaves
    elif message_limit < 8:
        message_limit = 8
    elif message_limit > 512:
        message_limit = 512

    history_limit = pick_int("history_limit", default=DEFAULT_HISTORY_LIMIT)
    history_limit = max(1, min(2000, history_limit))

    ping_interval = pick_float("ping_interval", default=DEFAULT_PING_INTERVAL)
    if ping_interval < 0:
        ping_interval = 0.0
    connect_timeout = pick_float("connect_timeout", default=DEFAULT_CONNECT_TIMEOUT)
    connect_timeout = max(1.0, min(120.0, connect_timeout))
    dedupe_seconds = pick_float("dedupe_seconds", default=DEFAULT_DEDUPE_SECONDS)
    dedupe_seconds = max(0.0, min(60.0, dedupe_seconds))

    allowlist = parse_allowlist(_read_secret(services, ENV_ALLOWED_USERS))

    return IrcConfig(
        server=server,
        port=port,
        tls=tls,
        tls_verify=tls_verify,
        tls_ca_file=tls_ca_file,
        nick=nick,
        username=username,
        realname=realname,
        channels=channels,
        default_channel=default_channel,
        sasl_username=sasl_username,
        sasl_password=sasl_password,
        server_password=server_password,
        mention_required=mention_required,
        reconnect_seconds=reconnect_seconds,
        reconnect_max_seconds=reconnect_max_seconds,
        message_limit=message_limit,
        history_limit=history_limit,
        ping_interval=ping_interval,
        connect_timeout=connect_timeout,
        dedupe_seconds=dedupe_seconds,
        allowlist=allowlist,
        config_error="; ".join(errors),
    )


def validate_config(config: IrcConfig) -> bool:
    """Whether the resolved configuration can connect safely."""
    if config.config_error:
        return False
    if not config.server or any(ch.isspace() for ch in config.server) or "/" in config.server:
        return False
    if not (1 <= config.effective_port <= 65535):
        return False
    if not is_valid_nick(config.nick):
        return False
    if bool(config.sasl_username) != bool(config.sasl_password):
        return False
    return True


def is_configured(services: Services, settings: Optional[PlatformSettings] = None) -> bool:
    """Configured = valid server/nick/SASL configuration (IRC needs no mandatory password)."""
    return validate_config(resolve_config(services, settings))


def seed_env(services: Services) -> Optional[dict[str, object]]:
    """Seed ``platforms.irc.extra`` from the environment so env-only setups show up.

    Secrets (server/SASL passwords, the allowlist) are never seeded; they stay runtime
    scoped via ``services.secrets``.
    """
    seed: dict[str, object] = {}
    for key, env_name in (
        ("server", ENV_SERVER),
        ("port", ENV_PORT),
        ("tls", ENV_TLS),
        ("nick", ENV_NICK),
        ("channels", ENV_CHANNELS),
        ("default_channel", ENV_DEFAULT_CHANNEL),
        ("sasl_username", ENV_SASL_USERNAME),
    ):
        value = _read_secret(services, env_name)
        if value:
            seed[key] = value
    return seed or None


# ── local dedupe ──────────────────────────────────────────────────────────────


class _Dedupe:
    """Bounded TTL set: IRC carries no message ids, so identical lines in a short window count once.

    A server replay after reconnect (or an echo-message capable bouncer) can deliver the
    same line twice; a message from the same nick with the same text in the same chat
    within ``dedupe_seconds`` is treated as that duplicate (``dedupe_seconds: 0`` disables).
    """

    def __init__(self, window: float = DEFAULT_DEDUPE_SECONDS, max_entries: int = MAX_DEDUPE_ENTRIES):
        self._window = max(0.0, float(window))
        self._max = max(1, int(max_entries))
        self._seen: "OrderedDict[tuple[Any, ...], float]" = OrderedDict()
        self._lock = threading.Lock()

    def seen(self, key: tuple[Any, ...]) -> bool:
        """True if *key* was already handled inside the window; records it otherwise."""
        if self._window <= 0:
            return False
        now = time.monotonic()
        with self._lock:
            while self._seen and now - next(iter(self._seen.values())) > self._window:
                self._seen.popitem(last=False)
            if key in self._seen:
                return True
            self._seen[key] = now
            while len(self._seen) > self._max:
                self._seen.popitem(last=False)
            return False


def _payload_text(payload: str) -> tuple[str, str]:
    """``(body, kind)`` for a PRIVMSG payload, unwrapping ``\\x01ACTION …\\x01``."""
    if payload.startswith(f"{CTCP_DELIMITER}ACTION ") and payload.endswith(CTCP_DELIMITER):
        return payload[len(f"{CTCP_DELIMITER}ACTION "):-1], "action"
    return payload, "message"


# ── live adapter registry (in-process gateway tools) ────────────────────────────

_LIVE: "dict[str, IrcAdapter]" = {}
_LIVE_LOCK = threading.Lock()


def _data_key(services: Services) -> str:
    try:
        return str(Path(services.data_dir).resolve())
    except Exception:  # health: allow BLE001 -- no data dir means no registry key
        return ""


def live_adapter(services: Services) -> Optional["IrcAdapter"]:
    """The connected adapter for this profile's data dir, when this process owns one."""
    key = _data_key(services)
    if not key:
        return None
    with _LIVE_LOCK:
        adapter = _LIVE.get(key)
    if adapter is None:
        return None
    client = adapter._client
    if client is None or not client.is_connected:
        return None
    return adapter


def _register_live(services: Services, adapter: "IrcAdapter") -> None:
    key = _data_key(services)
    if not key:
        return
    with _LIVE_LOCK:
        _LIVE[key] = adapter


def _unregister_live(services: Services, adapter: "IrcAdapter") -> None:
    key = _data_key(services)
    if not key:
        return
    with _LIVE_LOCK:
        if _LIVE.get(key) is adapter:
            del _LIVE[key]


# ── home channel and client config ───────────────────────────────────────────


def resolve_home_channel(
    services: Services,
    settings: Optional[PlatformSettings] = None,
    config: Optional[IrcConfig] = None,
) -> str:
    """The proactive-send target: ``PlatformSettings.home_channel`` → env → default_channel."""
    if settings is not None:
        home = getattr(settings, "home_channel", None)
        if home is not None:
            chat = str(getattr(home, "chat_id", "") or "").strip()
            if chat:
                return chat
    env = _read_secret(services, ENV_HOME_CHANNEL)
    if env:
        return env
    if config is None:
        config = resolve_config(services, settings)
    return config.default_channel


def client_config_for(config: IrcConfig, *, join_channels: bool = True) -> IrcClientConfig:
    """Translate the resolved plugin config into the socket client's config."""
    ping_timeout = max(3.0 * config.ping_interval, 60.0) if config.ping_interval > 0 else 0.0
    return IrcClientConfig(
        host=config.server,
        port=config.effective_port,
        tls=config.tls,
        tls_verify=config.tls_verify,
        tls_ca_file=config.tls_ca_file,
        nick=config.nick,
        username=config.username,
        realname=config.realname,
        server_password=config.server_password,
        sasl_username=config.sasl_username,
        sasl_password=config.sasl_password,
        channels=config.channels if join_channels else (),
        connect_timeout=config.connect_timeout,
        ping_interval=config.ping_interval,
        ping_timeout=ping_timeout,
        reconnect_base=config.reconnect_seconds,
        reconnect_max=config.reconnect_max_seconds,
        message_limit=config.message_limit,
    )


# ── the adapter ───────────────────────────────────────────────────────────────


class IrcAdapter:
    """An IRC connection as an Eva gateway transport.

    Implements the SDK ``PlatformAdapter`` interface: Eva builds one adapter per gateway
    connection with ``create(services, settings)`` and calls ``connect(dispatch,
    report_failure=..., report_status=...)``.
    """

    MAX_MESSAGE_LENGTH = MAX_MESSAGE_LENGTH
    supports_code_blocks = False
    splits_long_messages = True
    SUPPORTS_MESSAGE_EDITING = False

    def __init__(self, services: Services, settings: Optional[PlatformSettings] = None) -> None:
        self.services = services
        self.settings = settings or PlatformSettings()
        self.name = PLATFORM_NAME
        self._config = resolve_config(services, self.settings)
        self._store = IrcStore(services.data_dir, history_limit=self._config.history_limit)
        self._client: Optional[IrcClient] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._dispatch = None
        self._report_failure_cb = None
        self._report_status_cb = None
        self._connected = False
        self._ever_connected = False
        self._fatal = False
        self._fatal_error_code = ""
        self._fatal_error_message = ""
        self._fatal_error_retryable = True
        self._dedupe = _Dedupe(self._config.dedupe_seconds)
        self._futures: set[Any] = set()
        self._futures_lock = threading.Lock()

    # -- status --------------------------------------------------------------

    @property
    def config(self) -> IrcConfig:
        return self._config

    @property
    def is_connected(self) -> bool:
        return self._connected

    @property
    def fatal_error_retryable(self) -> bool:
        return self._fatal_error_retryable

    def _nick(self) -> str:
        client = self._client
        if client is not None and client.nick:
            return client.nick
        return self._config.nick

    def _store_quiet(self, action) -> None:
        try:
            action()
        except Exception:  # noqa: BLE001 - storage trouble must never kill the listener
            logger.debug("[irc] local store update failed", exc_info=True)

    def _bump(self, **increments: int) -> None:
        self._store_quiet(lambda: self._store.bump(**increments))

    def _call_status(self, status: str, reason: Optional[str] = None) -> None:
        """Call the gateway's ``report_status`` from any thread (best effort)."""
        callback = self._report_status_cb
        loop = self._loop
        if callback is None or loop is None or loop.is_closed():
            return

        def invoke() -> None:
            try:
                outcome = callback(status, reason)
            except Exception as exc:  # noqa: BLE001 - status is informational
                logger.debug("[irc] report_status failed: %s", exc)
                return
            if isawaitable(outcome):
                try:
                    asyncio.ensure_future(outcome)
                except Exception as exc:  # noqa: BLE001 - status is informational
                    logger.debug("[irc] report_status await failed: %s", exc)

        try:
            loop.call_soon_threadsafe(invoke)
        except RuntimeError:
            pass

    async def _notify_failure(self, message: str, *, retryable: bool, callback=None) -> None:
        callback = callback or self._report_failure_cb
        if callback is None:
            return
        try:
            outcome = callback(message, retryable=retryable)
        except Exception as exc:  # noqa: BLE001 - status is informational
            logger.debug("[irc] report_failure failed: %s", exc)
            return
        if isawaitable(outcome):
            try:
                await outcome
            except Exception as exc:  # noqa: BLE001 - status is informational
                logger.debug("[irc] report_failure failed: %s", exc)

    async def _fail_fatal(self, code: str, message: str, *, retryable: bool) -> None:
        self._fatal = True
        self._connected = False
        self._fatal_error_code = code
        self._fatal_error_message = message
        self._fatal_error_retryable = bool(retryable)
        self._store_quiet(
            lambda: self._store.update_status(connected=False, joined_channels=[], last_error=message)
        )
        logger.error("[irc] %s", message)
        await self._notify_failure(message, retryable=retryable)

    # -- lifecycle -----------------------------------------------------------

    async def connect(
        self, dispatch, *, report_failure, is_reconnect: bool = False, report_status=None,
    ) -> bool:
        """Open the IRC connection, join configured channels, and start dispatching."""
        self._dispatch = dispatch
        self._report_failure_cb = report_failure
        self._report_status_cb = report_status
        if self._connected and self._client is not None and self._client.is_connected:
            logger.warning("[irc] connect() called while already connected — ignoring")
            return True
        await self._teardown_client()
        self._fatal = False
        self._fatal_error_code = ""
        self._fatal_error_message = ""
        self._fatal_error_retryable = True
        self._loop = asyncio.get_running_loop()

        config = self._config
        if not validate_config(config):
            reason = (
                f"IRC configuration is invalid: {config.config_error}"
                if config.config_error
                else (
                    "IRC has no server configured; set the server plugin setting or "
                    "EVA_IRC_SERVER, with a valid nick and port."
                )
            )
            await self._fail_fatal("irc_bad_config", reason, retryable=False)
            return False

        if not config.tls_verify and config.tls:
            logger.warning(
                "[irc] TLS certificate verification is DISABLED (use_tls_verify=false) — "
                "only use this on a server you already trust"
            )
        client = IrcClient(
            client_config_for(config),
            on_event=self._on_event,
            on_connected=self._on_connected,
            on_disconnected=self._on_disconnected,
            on_retrying=self._on_retrying,
            on_fatal=self._on_fatal,
        )
        self._client = client
        client.start()
        timeout = config.connect_timeout + 5.0
        ok = await asyncio.to_thread(client.wait_ready, timeout)
        if not ok:
            fatal = client.fatal_error
            if fatal:
                code, message = fatal
                await self._fail_fatal(
                    code, message, retryable=is_reconnect and code == "irc_auth_failed"
                )
                await asyncio.to_thread(client.stop)
                self._client = None
                return False
            logger.warning(
                "[irc] initial connect to %s:%s failed", config.server, config.effective_port
            )
            await asyncio.to_thread(client.stop)
            self._client = None
            return False
        self._connected = True
        _register_live(self.services, self)
        return True

    async def _teardown_client(self) -> None:
        client = self._client
        self._client = None
        self._connected = False
        if client is not None:
            try:
                await asyncio.to_thread(client.stop)
            except Exception:  # noqa: BLE001 - teardown is best effort
                logger.debug("[irc] stopping previous client failed", exc_info=True)

    async def disconnect(self) -> None:
        """Stop the supervisor, send QUIT, and mark the platform disconnected."""
        self._connected = False
        _unregister_live(self.services, self)
        client = self._client
        self._client = None
        if client is not None:
            try:
                await asyncio.to_thread(client.stop)
            except Exception:  # noqa: BLE001 - teardown is best effort
                logger.debug("[irc] stopping client failed", exc_info=True)
        with self._futures_lock:
            futures = list(self._futures)
            self._futures.clear()
        for future in futures:
            try:
                future.cancel()
            except Exception:  # noqa: BLE001
                pass
        self._store_quiet(lambda: self._store.update_status(connected=False, joined_channels=[]))
        for row in self._channels_quiet():
            if row.get("joined"):
                self._store_quiet(lambda name=row["name"]: self._store.set_channel(name, joined=False))
        self._dispatch = None
        self._report_failure_cb = None
        self._report_status_cb = None
        self._loop = None
        logger.info("[irc] disconnected from %s", self._config.server)

    def _channels_quiet(self) -> list[dict[str, Any]]:
        try:
            return self._store.channels()
        except Exception:  # noqa: BLE001
            return []

    # -- client callbacks (client thread) --------------------------------------

    def _on_connected(self, nick: str) -> None:
        self._connected = True
        self._fatal = False
        self._fatal_error_code = ""
        self._fatal_error_message = ""
        first_connect = not self._ever_connected
        self._ever_connected = True

        def update() -> None:
            self._store.update_status(
                connected=True, nick=nick, server=self._config.server,
                port=self._config.effective_port, tls=self._config.tls,
                connected_since=utc_now(), last_error="",
            )
            if not first_connect:
                self._store.bump(reconnects=1)
            for channel in self._config.channels:
                self._store.set_channel(channel, configured=True)

        self._store_quiet(update)
        _register_live(self.services, self)
        self._call_status("connected")

    def _on_disconnected(self, reason: str, will_retry: bool) -> None:
        self._connected = False

        def update() -> None:
            self._store.update_status(connected=False, joined_channels=[], last_error=reason)
            for row in self._store.channels():
                if row.get("joined"):
                    self._store.set_channel(row["name"], joined=False)

        self._store_quiet(update)

    def _on_retrying(self, reason: str) -> None:
        self._call_status(
            "retrying",
            f"IRC connection to {self._config.server} dropped; reconnecting ({reason}).",
        )

    def _on_fatal(self, code: str, message: str, retryable: bool) -> None:
        self._connected = False
        self._fatal = True
        self._fatal_error_code = code
        self._fatal_error_message = message
        self._fatal_error_retryable = bool(retryable)
        _unregister_live(self.services, self)
        self._store_quiet(
            lambda: self._store.update_status(connected=False, joined_channels=[], last_error=message)
        )
        loop = self._loop
        callback = self._report_failure_cb
        # A fatal failure during the first connect is reported by connect() itself; only a
        # fatal drop of an already-established connection (reconnect auth failure) reports here.
        if self._ever_connected and loop is not None and callback is not None and not loop.is_closed():
            async def report() -> None:
                await self._notify_failure(message, retryable=retryable, callback=callback)

            try:
                asyncio.run_coroutine_threadsafe(report(), loop)
            except RuntimeError:
                pass
        logger.error("[irc] connection stopped: %s", message)

    # -- inbound ---------------------------------------------------------------

    def _on_event(self, event: IrcEvent) -> None:
        try:
            self._handle_event(event)
        except Exception:  # noqa: BLE001 - one bad event must not kill the reader
            logger.exception("[irc] handling %s event failed", event.kind)
            self._bump(errors=1)

    def _handle_event(self, event: IrcEvent) -> None:
        kind = event.kind
        if kind in ("privmsg", "action"):
            self._handle_chat(event)
            return
        if kind == "notice":
            key = event.target if is_channel(event.target) else (event.nick or "server")
            self._store_quiet(
                lambda: self._store.add_message(
                    key, event.nick or "server", "notice", event.text, increments={"notices": 1}
                )
            )
            return
        if kind == "join":
            channel = event.target
            own = irc_casefold(event.nick) == irc_casefold(self._nick())
            if own:
                self._store_quiet(lambda: self._store.set_channel(channel, joined=True))
                self._store_quiet(lambda: self._store.add_member(channel, event.nick))
                self._update_joined_status()
            else:
                self._store_quiet(lambda: self._store.add_member(channel, event.nick))
            self._store_quiet(lambda: self._store.add_message(channel, event.nick, "join", ""))
            return
        if kind == "part":
            channel = event.target
            own = irc_casefold(event.nick) == irc_casefold(self._nick())
            if own:
                self._store_quiet(lambda: self._store.set_channel(channel, joined=False))
                self._update_joined_status()
            self._store_quiet(lambda: self._store.remove_member(channel, event.nick))
            self._store_quiet(lambda: self._store.add_message(channel, event.nick, "part", event.text))
            return
        if kind == "kick":
            channel = event.target
            victim = event.victim
            if irc_casefold(victim) == irc_casefold(self._nick()):
                self._store_quiet(lambda: self._store.set_channel(channel, joined=False))
                self._update_joined_status()
            self._store_quiet(lambda: self._store.remove_member(channel, victim))
            note = f"{victim} {event.text}".strip()
            self._store_quiet(
                lambda: self._store.add_message(channel, event.nick or "server", "kick", note)
            )
            return
        if kind == "nick":
            old, new = event.nick, event.text
            self._store_quiet(lambda: self._store.rename_member(old, new))
            if irc_casefold(old) == irc_casefold(self._nick()):
                self._store_quiet(lambda: self._store.update_status(nick=new))
            return
        if kind == "quit":
            self._store_quiet(lambda: self._store.remove_member_everywhere(event.nick))
            return
        if kind == "topic":
            channel = event.target
            self._store_quiet(lambda: self._store.set_channel(channel, topic=event.text))
            self._store_quiet(
                lambda: self._store.add_message(channel, event.nick or "server", "topic", event.text)
            )
            return
        if kind == "names":
            channel = event.target
            self._store_quiet(
                lambda: self._store.set_channel(channel, members=list(event.members))
            )
            return
        if kind == "error":
            logger.warning("[irc] server error for %s: %s", event.target or "-", event.text)
            self._store_quiet(lambda: self._store.update_status(last_error=event.text))
            self._bump(errors=1)
            return

    def _update_joined_status(self) -> None:
        client = self._client
        joined = list(client.joined_channels) if client is not None else []
        self._store_quiet(lambda: self._store.update_status(joined_channels=joined))

    def _allowed(self, nick: str) -> bool:
        """Allowlist check against ``EVA_IRC_ALLOWED_USERS`` (empty refuses everyone)."""
        allowlist = parse_allowlist(_read_secret(self.services, ENV_ALLOWED_USERS))
        if not allowlist:
            return False
        folded = irc_casefold(nick)
        return any(entry == "*" or irc_casefold(entry) == folded for entry in allowlist)

    def _handle_chat(self, event: IrcEvent) -> None:
        own = self._nick()
        nick = event.nick
        target = event.target
        text = event.text
        kind = "action" if event.kind == "action" else "message"
        if not nick or irc_casefold(nick) == irc_casefold(own):
            self._bump(dropped_own=1)
            return
        channel = is_channel(target)
        chat_key = target if channel else nick
        if self._dedupe.seen((irc_casefold(chat_key), irc_casefold(nick), kind, text)):
            self._bump(dropped_duplicate=1)
            return
        allowed = self._allowed(nick)
        if channel or allowed:
            # Channel traffic is logged even when it does not reach the agent; DMs are
            # only logged when the sender is on the allowlist (no drive-by logging).
            self._store_quiet(
                lambda: self._store.add_message(chat_key, nick, kind, text, increments={"seen": 1})
            )
        if not allowed:
            self._bump(dropped_allowlist=1)
            return
        if channel:
            if self._config.mention_required:
                mentioned, stripped = strip_mention(text, (own, self._config.nick))
                if not mentioned or not stripped.strip():
                    self._bump(dropped_unmentioned=1)
                    return
                text = stripped
            chat_type = "channel"
            chat_name = target
        else:
            chat_type = "dm"
            chat_name = nick
        inbound = Inbound(
            chat_id=chat_key,
            user_id=nick,
            text=text,
            message_id=f"irc-{int(time.time() * 1000)}-{_next_message_id()}",
            chat_type=chat_type,
            chat_name=chat_name,
            user_name=nick,
            is_bot=False,
        )
        if self._submit(inbound):
            self._bump(dispatched=1)
        else:
            self._bump(errors=1)

    def _submit(self, inbound: Inbound) -> bool:
        """Hand one Inbound to the gateway loop from the client thread."""
        loop = self._loop
        dispatch = self._dispatch
        if dispatch is None or loop is None or loop.is_closed() or not self._connected:
            return False

        async def run() -> None:
            try:
                await dispatch(inbound)
            except RuntimeError as exc:
                logger.debug("[irc] inbound for %s dropped: %s", inbound.chat_id, exc)
            except Exception:  # noqa: BLE001 - a poison message must not kill the listener
                logger.exception("[irc] dispatch failed for %s", inbound.chat_id)
                self._bump(errors=1)

        try:
            future = asyncio.run_coroutine_threadsafe(run(), loop)
        except RuntimeError:
            return False
        with self._futures_lock:
            self._futures.add(future)

        def discard(done) -> None:
            with self._futures_lock:
                self._futures.discard(done)

        future.add_done_callback(discard)
        return True

    # -- outbound ---------------------------------------------------------------

    def _record_sent(self, target: str, payloads: list[str]) -> None:
        nick = self._nick()
        for payload in payloads:
            body, kind = _payload_text(payload)
            self._store_quiet(
                lambda body=body, kind=kind: self._store.add_message(
                    target, nick, kind, body, increments={"sent": 1}
                )
            )

    def _send_blocking(self, client: IrcClient, target: str, text: str, action: bool) -> Receipt:
        try:
            payloads = client.payloads_for(target, text, action=action)
        except IrcError as exc:
            return Receipt(False, error=f"IRC send failed: {exc}", permanent=True)
        if not payloads:
            return Receipt(False, error="IRC message text is empty", permanent=True)
        ids: list[str] = []
        try:
            for payload in payloads:
                ids.append(client.send_payload(target, payload))
        except IrcError as exc:
            if ids:
                return Receipt(
                    False,
                    error=f"IRC send failed after {len(ids)} of {len(payloads)} parts: {exc}",
                    delivered_ids=tuple(ids),
                )
            return Receipt(False, error=f"IRC send failed: {exc}", never_sent=True)
        self._record_sent(target, payloads)
        return Receipt(True, message_id=ids[-1], delivered_ids=tuple(ids))

    async def send(self, message: Outbound) -> Receipt:
        """Send a reply to the channel or nick in ``chat_id`` (split at the IRC line limit)."""
        if message.payload is not None:
            logger.warning(
                "[irc] IRC replies carry text only; %s was not sent",
                type(message.payload).__name__,
            )
            return Receipt(False, error="IRC replies carry text only", permanent=True)
        target = str(message.chat_id or "").strip()
        if not target:
            return Receipt(False, error="IRC send: no target channel or nick", permanent=True)
        if not valid_target(target):
            return Receipt(False, error=f"IRC send: invalid target {target!r}", permanent=True)
        text = message.text or ""
        if not text.strip():
            return Receipt(False, error="IRC message text is empty", permanent=True)
        client = self._client
        if client is None or not client.is_connected:
            return Receipt(False, error="IRC is not connected", never_sent=True)
        return await asyncio.to_thread(self._send_blocking, client, target, text, False)

    async def get_chat_info(self, chat_id: str) -> ChatInfo:
        name = str(chat_id or "").strip()
        return ChatInfo(name=name, kind="channel" if is_channel(name) else "dm")

    # -- in-process helpers for tools -------------------------------------------

    def send_text_sync(self, target: str, text: str, *, action: bool = False) -> dict[str, Any]:
        """Send over the live connection from a sync tool handler; raises IrcError."""
        target = str(target or "").strip()
        if not valid_target(target):
            raise IrcError(f"invalid IRC target {target!r}")
        client = self._client
        if client is None or not client.is_connected:
            raise IrcNotConnected("IRC is not connected")
        payloads = client.payloads_for(target, text, action=action)
        if not payloads:
            raise IrcError("message text is empty")
        ids: list[str] = []
        try:
            for payload in payloads:
                ids.append(client.send_payload(target, payload))
        except IrcError as exc:
            raise IrcError(
                f"send failed after {len(ids)} of {len(payloads)} parts: {exc}"
            ) from exc
        self._record_sent(target, payloads)
        return {"target": target, "parts": len(payloads), "message_ids": ids}

    def join_channel(self, channel: str) -> dict[str, Any]:
        channel = str(channel or "").strip()
        if not is_channel(channel):
            raise IrcError(f"not an IRC channel: {channel!r}")
        client = self._client
        if client is None or not client.is_connected:
            raise IrcNotConnected("IRC is not connected (joining needs the running gateway connection)")
        client.join_channel(channel)
        return {"channel": channel, "joined": client.is_joined(channel)}

    def part_channel(self, channel: str, reason: str = "") -> dict[str, Any]:
        channel = str(channel or "").strip()
        if not is_channel(channel):
            raise IrcError(f"not an IRC channel: {channel!r}")
        client = self._client
        if client is None or not client.is_connected:
            raise IrcNotConnected("IRC is not connected (parting needs the running gateway connection)")
        client.part_channel(channel, reason or "")
        return {"channel": channel, "joined": client.is_joined(channel)}


# ── out-of-process (one-shot) sending ───────────────────────────────────────


def _send_with_new_client(
    services: Services, config: IrcConfig, target: str, text: str, *, action: bool = False,
) -> list[str]:
    """Connect, register, send, QUIT: the standalone path for cron/tools/CLI."""
    client = IrcClient(client_config_for(config, join_channels=False))
    client.start()
    try:
        if not client.wait_ready(config.connect_timeout + 5.0):
            fatal = client.fatal_error
            if fatal:
                raise IrcError(fatal[1])
            raise IrcError(f"could not connect to {config.server}:{config.effective_port}")
        payloads = client.payloads_for(target, text, action=action)
        if not payloads:
            raise IrcError("message text is empty")
        ids = [client.send_payload(target, payload) for payload in payloads]
        store = IrcStore(services.data_dir, history_limit=config.history_limit)
        for payload in payloads:
            body, kind = _payload_text(payload)
            try:
                store.add_message(target, config.nick, kind, body, increments={"sent": 1})
            except Exception:  # noqa: BLE001 - history is best effort
                logger.debug("[irc] recording a sent message failed", exc_info=True)
        return ids
    finally:
        client.stop()


def one_shot_send(
    services: Services, target: str, text: str, *, action: bool = False,
    settings: Optional[PlatformSettings] = None,
) -> dict[str, Any]:
    """Send one message through a short-lived connection (sync; raises IrcError)."""
    config = resolve_config(services, settings)
    if not validate_config(config):
        raise IrcError(
            f"IRC configuration is invalid: {config.config_error}"
            if config.config_error
            else "IRC is not configured (set the server setting or EVA_IRC_SERVER)"
        )
    target = str(target or "").strip()
    if not valid_target(target):
        raise IrcError(f"invalid IRC target {target!r}")
    if not str(text or "").strip():
        raise IrcError("message text is empty")
    ids = _send_with_new_client(services, config, target, text, action=action)
    return {"target": target, "parts": len(ids), "message_ids": ids}


async def standalone_send(
    services: Services, message: Outbound, settings: PlatformSettings,
) -> Receipt:
    """Deliver one reply without a connected gateway transport (cron ``deliver=irc``).

    Connects with the resolved settings/secrets, registers (PASS/SASL as configured),
    sends the text to ``message.chat_id`` — or the home channel / ``default_channel`` when
    ``chat_id`` is blank — and disconnects. Long text is split like any other send.
    """
    if message.payload is not None:
        return Receipt(False, error="IRC replies carry text only", permanent=True)
    config = resolve_config(services, settings)
    if not validate_config(config):
        detail = config.config_error or "IRC is not configured (set the server setting or EVA_IRC_SERVER)"
        return Receipt(False, error=f"IRC standalone send: {detail}")
    target = str(message.chat_id or "").strip()
    if not target:
        target = resolve_home_channel(services, settings, config)
    if not target:
        return Receipt(
            False,
            error=(
                "IRC standalone send: no target channel or nick "
                "(set EVA_IRC_HOME_CHANNEL or the default_channel setting)"
            ),
        )
    if not valid_target(target):
        return Receipt(False, error=f"IRC standalone send: invalid target {target!r}", permanent=True)
    text = message.text or ""
    if not text.strip():
        return Receipt(False, error="IRC message text is empty", permanent=True)
    try:
        ids = await asyncio.to_thread(
            _send_with_new_client, services, config, target, text, action=False
        )
    except IrcError as exc:
        return Receipt(False, error=f"IRC standalone send: {exc}", never_sent=True)
    except Exception as exc:  # noqa: BLE001 - surfaced as a Receipt
        return Receipt(False, error=f"IRC standalone send failed: {exc}", never_sent=True)
    return Receipt(True, message_id=ids[-1] if ids else None, delivered_ids=tuple(ids))


_message_counter = 0
_message_counter_lock = threading.Lock()


def _next_message_id() -> int:
    global _message_counter
    with _message_counter_lock:
        _message_counter += 1
        return _message_counter
