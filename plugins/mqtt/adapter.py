"""MQTT platform adapter for Eva — the event bus as a first-class platform.

Adapted from Jason Swindle's MIT community plugin ``hermes-mqtt`` for the Eva SDK.
Inbound: one MQTT session subscribes to ``events/#`` and routes each message by the
per-topic policy in the plugin settings (``plugins.entries.mqtt.settings``) or
``platforms.mqtt.extra``. Four modes exist because an event bus at sensor volume must
not turn into an agent turn per message:

===========  ==================================================================  =========
mode         what happens                                                        cost
===========  ==================================================================  =========
``deliver``  render the envelope into text and publish it as a reply envelope     $0
``agent``    start a real agent turn with the envelope as the prompt              a turn
``job``      fire an existing cron job through ``eva cron run``                  $0
``drop``     count it, log once per topic                                         $0
===========  ==================================================================  =========

Anything unmatched is **dropped**, never escalated to a turn: silence is the safe
failure for an unattended bus.

Outbound: ``send()`` publishes a JSON envelope to ``publish_topic`` (default
``eva/out``), deliberately outside ``events/#`` so a reply can never be re-consumed by
this adapter's own subscription.

Identity and trust: the broker authenticates the *connection*, so the publisher is the
bus, not a person. The Eva plugin SDK has no ``trusted_inbound`` flag, so the gateway's
own sender allowlist gates inbound turns: ``EVA_MQTT_ALLOWED_USERS`` must include the
synthetic sender id ``mqtt`` (the gateway refuses every sender while the allowlist is
empty), and ``allowlist_suppresses_pairing`` keeps unknown senders from pairing.
Nothing in the payload is trusted for authorization.

SDK boundaries (documented behaviour changes from the Hermes community plugin):

- Cross-platform ``deliver`` is not available to plugins: the SDK exposes no
  adapter-to-adapter send or home-channel lookup. ``deliver: mqtt`` (the default target
  name) publishes the rendered text on ``publish_topic``; any other ``deliver:`` target
  is reported as an unsupported configuration error, never silently re-routed.
- ``job`` fires the cron job through the Eva CLI (``[eva|hermes] cron run <job_id>`` or
  ``python -m hermes_cli.main``) with ``HERMES_HOME`` set to this profile. The SDK has
  no cron-trigger seam and cannot see jobs the plugin did not create, so the rendered
  event context is not forwarded as transient run context; the job's own prompt, skills
  and delivery settings apply.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import os
import random
import shutil
import socket
import sys
import time
import uuid
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from inspect import isawaitable
from typing import Any, Optional
from urllib.parse import urlparse

from hermes_sdk import Services
from hermes_sdk.platform import ChatInfo, Inbound, Outbound, PlatformSettings, Receipt

from .mqtt_client import (
    MqttAuthError,
    MqttError,
    MqttFatal,
    MqttSession,
    MqttTlsError,
    MqttTlsLost,
    ProtocolUnsupported,
    SubscriptionRefused,
    build_tls_context,
)
from .mqtt_codec import normalize_protocol

logger = logging.getLogger(__name__)


def _parse_send_target(ref: str):
    """Chat-id parser for delivery targets: strip the ref, or None when it is blank."""
    stripped = ref.strip()
    return (stripped, None) if stripped else None


PLATFORM_NAME = "mqtt"
MAX_MESSAGE_LENGTH = 262_144  # MQTT has no practical payload cap; keep replies in one message
DEFAULT_SUBSCRIBE = "events/#"
DEFAULT_PUBLISH = "eva/out"
DEFAULT_USERNAME = "eva"
DEFAULT_DELIVER_TEMPLATE = "{topic}: {summary}"
DEFAULT_AGENT_TEMPLATE = "MQTT event on {mqtt_topic} from {source} at {occurred_at}:\n{json}"
DEFAULT_JOB_TEMPLATE = "{topic}: {summary}"
MODES = ("deliver", "agent", "job", "drop")
DEDUP_TTL_SECONDS = 3600
DEDUP_MAX_ENTRIES = 4096
RECONNECT_BACKOFF = (2, 5, 15, 30, 60)
#: Inbound packets larger than this are refused before a byte of body is buffered. MQTT
#: itself allows up to 256 MiB, but a house event bus never needs that and a broken
#: broker's remaining length must not turn into an allocation request.
DEFAULT_MAX_PACKET_BYTES = 16 * 1024 * 1024
#: Rendered prompts/deliveries are capped: a bus payload is data, not a licence to spend
#: a 16 MiB prompt (or trip a platform's message limit) on one event.
DEFAULT_MAX_RENDER_CHARS = 65_536
#: Burst coalescing is opt-in per topic policy. A bucket is one pending burst for one
#: matched prefix; the map is bounded so a wide/fast topic space cannot grow it forever
#: (on overflow the oldest bucket is flushed early, never dropped).
MAX_COALESCE_BUCKETS = 256
DEFAULT_COALESCE_MAX = 25
MAX_COALESCE_WINDOW = 3600.0
MAX_COALESCE_BATCH = 1000
COALESCE_MODES = ("agent", "job")
MAX_LOGGED_DROPS = 1024
MAX_DEDUPE_KEY_CHARS = 256
TLS_SCHEMES = ("mqtts", "ssl", "tls")
PLAINTEXT_SCHEMES = ("tcp", "mqtt")
DEFAULT_PORT = 1883
DEFAULT_TLS_PORT = 8883

#: How long a CLI-invoked cron job may run before it is killed and counted as failed.
JOB_TIMEOUT_SECONDS = 900.0

PLATFORM_HINT = (
    "This conversation is fed by the house MQTT event bus, not by a person typing. "
    "Each inbound message is a JSON event envelope; `summary` is the human-readable line "
    "and `json` is the producer payload. Nobody is watching the topic you reply to — a "
    "reply is published to the bus's outbound topic, so keep it self-contained."
)

DASHBOARD_DESCRIPTION = (
    "Consume the house MQTT event bus as a platform, with per-topic deliver / agent / "
    "job / drop modes. Reply JSON is published outside the consumed namespace."
)

# ── environment names ─────────────────────────────────────────────────────────
#: Eva-branded names are primary; the neutral upstream names stay as they were and the
#: branded upstream ``MQTT_HERMES_*`` names remain declared as deprecated aliases.
ENV_URL = "EVA_MQTT_URL"
ENV_USER = "EVA_MQTT_USER"
ENV_PASSWORD = "EVA_MQTT_PASSWORD"
ENV_PROTOCOL = "EVA_MQTT_PROTOCOL"
ENV_SUBSCRIBE = "MQTT_SUBSCRIBE"
ENV_PUBLISH_TOPIC = "MQTT_PUBLISH_TOPIC"
ENV_TLS_CA_FILE = "EVA_MQTT_TLS_CA_FILE"
ENV_TLS_CERT_FILE = "EVA_MQTT_TLS_CERT_FILE"
ENV_TLS_KEY_FILE = "EVA_MQTT_TLS_KEY_FILE"
ENV_TLS_KEY_PASSWORD = "EVA_MQTT_TLS_KEY_PASSWORD"
ENV_TLS_SERVER_NAME = "EVA_MQTT_TLS_SERVER_NAME"
ENV_TLS_INSECURE = "EVA_MQTT_TLS_INSECURE"
ENV_ALLOWED_USERS = "EVA_MQTT_ALLOWED_USERS"
ENV_HOME_CHANNEL = "EVA_MQTT_HOME_CHANNEL"

LEGACY_ENV_URL = "MQTT_HERMES_URL"
LEGACY_ENV_USER = "MQTT_HERMES_USER"
LEGACY_ENV_PASSWORD = "MQTT_HERMES_PASSWORD"
LEGACY_ENV_PROTOCOL = "MQTT_HERMES_PROTOCOL"
LEGACY_ENV_TLS_CA_FILE = "MQTT_HERMES_TLS_CA_FILE"
LEGACY_ENV_TLS_CERT_FILE = "MQTT_HERMES_TLS_CERT_FILE"
LEGACY_ENV_TLS_KEY_FILE = "MQTT_HERMES_TLS_KEY_FILE"
LEGACY_ENV_TLS_KEY_PASSWORD = "MQTT_HERMES_TLS_KEY_PASSWORD"
LEGACY_ENV_TLS_SERVER_NAME = "MQTT_HERMES_TLS_SERVER_NAME"
LEGACY_ENV_TLS_INSECURE = "MQTT_HERMES_TLS_INSECURE"


@dataclass(frozen=True)
class BrokerUrl:
    """A parsed broker endpoint; ``tls`` is decided by the URL scheme alone."""

    host: str
    port: int
    tls: bool = False


def _bounded_event_id(event_id: str) -> str:
    """Hash an oversized ``event_id`` so the dedupe cache never stores payload-sized keys."""
    if len(event_id) <= MAX_DEDUPE_KEY_CHARS:
        return event_id
    return "id:" + hashlib.blake2b(event_id.encode("utf-8"), digest_size=16).hexdigest()


_TRUE_FLAGS = frozenset({"1", "true", "yes", "on"})
_FALSE_FLAGS = frozenset({"", "0", "false", "no", "off"})


def _parse_flag(value: Any, *, name: str) -> bool:
    """Strict boolean for security-relevant flags: bool or a well-known string only.

    ``_as_bool`` is deliberately permissive for display-style switches, but a value like
    YAML ``2`` or a mapping must fail closed instead of silently becoming True — especially
    for ``tls_insecure``.
    """
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    if isinstance(value, str):
        text = value.strip().lower()
        if text in _TRUE_FLAGS:
            return True
        if text in _FALSE_FLAGS:
            return False
    raise ValueError(f"{name} must be a boolean (got {value!r})")


def _as_bool(value: Any, default: bool = False) -> bool:
    """Parse a config flag the way YAML/env can hand it over (``"false"`` is False)."""
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def is_valid_topic_filter(topic_filter: str) -> bool:
    """True for a syntactically valid MQTT subscribe filter.

    Wildcards are filter-only and must occupy a whole level; ``#`` must be the final
    level. A malformed filter makes a broker drop the connection, which would
    otherwise look like a transient failure and retry forever.
    """
    if not topic_filter or "\x00" in topic_filter or len(topic_filter) > 65535:
        return False
    levels = topic_filter.split("/")
    for index, level in enumerate(levels):
        if "#" in level and (level != "#" or index != len(levels) - 1):
            return False
        if "+" in level and level != "+":
            return False
    return True


# --- pure helpers (unit-tested without a broker) ---------------------------------


def parse_url(url: str) -> BrokerUrl:
    """``mqtts://host[:8883]`` / ``tcp://host[:1883]`` → :class:`BrokerUrl`.

    The scheme is the only TLS switch (``tls://`` and ``ssl://`` are aliases for
    ``mqtts://``). There is deliberately no way to enable TLS on a ``tcp://`` URL, and
    the client never downgrades a failed TLS handshake to plaintext. Credentials are
    never accepted in the URL — use the plugin settings or environment.
    """
    raw = (url or "").strip()
    if not raw:
        raise ValueError("empty MQTT url")
    if "://" not in raw:
        raw = f"tcp://{raw}"
    parsed = urlparse(raw)
    if parsed.username or parsed.password:
        raise ValueError(
            "credentials in the MQTT url are not supported; set username and "
            "EVA_MQTT_PASSWORD instead")
    if parsed.scheme in TLS_SCHEMES:
        tls, default_port = True, DEFAULT_TLS_PORT
    elif parsed.scheme in PLAINTEXT_SCHEMES:
        tls, default_port = False, DEFAULT_PORT
    else:
        raise ValueError(
            f"unsupported MQTT scheme {parsed.scheme!r} "
            "(expected mqtts://, tcp://, mqtt://, tls:// or ssl://)")
    if not parsed.hostname:
        raise ValueError(f"no host in MQTT url {url!r}")
    return BrokerUrl(host=parsed.hostname, port=parsed.port or default_port, tls=tls)


def coerce_policy(value: Any) -> dict:
    """Accept ``"agent"``, ``{mode: agent}`` or ``{mode: deliver, ...}``; unknown modes drop."""
    if isinstance(value, str):
        value = {"mode": value}
    if not isinstance(value, Mapping):
        return {"mode": "drop"}
    policy = dict(value)
    mode = str(policy.get("mode") or "drop").strip().lower()
    if mode not in MODES:
        logger.warning("[mqtt] unknown mode %r in topic policy — dropping instead", mode)
        mode = "drop"
    policy["mode"] = mode
    return policy


def resolve_policy(topic: str, table: Mapping, default: Any) -> tuple[dict, str]:
    """Longest matching prefix wins; returns ``(policy, matched_prefix)``."""
    best, best_prefix = None, ""
    for prefix, value in (table or {}).items():
        name = str(prefix)
        if topic == name or topic.startswith(name):
            if len(name) >= len(best_prefix):
                best, best_prefix = coerce_policy(value), name
    if best is None:
        return coerce_policy(default), ""
    return best, best_prefix


class _TemplateValues(dict):
    """Unknown placeholders render as empty text instead of raising mid-event."""

    def __missing__(self, key: str) -> str:  # noqa: D105
        return ""


def render(template: str, values: dict) -> str:
    try:
        return str(template).format_map(_TemplateValues(values)).strip()
    except Exception:  # malformed template (stray brace) — never lose the event over it
        return str(values.get("summary") or values.get("json") or "").strip()


# --- burst coalescing config (parsed once at construction; never raises) -----------


def _coalesce_seconds(value: Any) -> tuple[float, str]:
    """Parse a ``coalesce`` window. Returns ``(seconds, warning)``; 0 = coalescing off.

    Config is data: a typo must clamp and warn, never take the adapter down at startup.
    """
    if value is None or (isinstance(value, str) and not value.strip()):
        return 0.0, ""
    if isinstance(value, bool):
        return 0.0, f"coalesce must be a number of seconds, got {value!r}; coalescing disabled"
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return 0.0, f"coalesce must be a number of seconds, got {value!r}; coalescing disabled"
    if not math.isfinite(seconds):
        return 0.0, f"coalesce must be a finite number of seconds, got {value!r}; coalescing disabled"
    if seconds <= 0:
        # 0 is the documented "off" value; a negative is a config mistake but the safe
        # reading is the same, so clamp it and say so once.
        if seconds < 0:
            return 0.0, f"coalesce {value!r} is below 0; using 0 (coalescing disabled)"
        return 0.0, ""
    if seconds > MAX_COALESCE_WINDOW:
        return MAX_COALESCE_WINDOW, f"coalesce {value!r} exceeds {MAX_COALESCE_WINDOW:g}s; clamped"
    return seconds, ""


def _coalesce_batch_limit(value: Any) -> tuple[int, str]:
    """Parse ``coalesce_max``: default 25, clamped to 2..1000. Returns ``(limit, warning)``."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return DEFAULT_COALESCE_MAX, ""
    if isinstance(value, bool):
        return DEFAULT_COALESCE_MAX, (
            f"coalesce_max must be an integer >= 2, got {value!r}; "
            f"using {DEFAULT_COALESCE_MAX}")
    try:
        limit = int(value)
    except (TypeError, ValueError):
        return DEFAULT_COALESCE_MAX, (
            f"coalesce_max must be an integer >= 2, got {value!r}; "
            f"using {DEFAULT_COALESCE_MAX}")
    if limit < 2:
        return 2, f"coalesce_max {value!r} is below 2; clamped to 2"
    if limit > MAX_COALESCE_BATCH:
        return MAX_COALESCE_BATCH, f"coalesce_max {value!r} exceeds {MAX_COALESCE_BATCH}; clamped"
    return limit, ""


def _coalesce_table(topics: Any, default: Any) -> dict[str, tuple[float, int]]:
    """Build ``prefix -> (window, max_events)`` for policies that opted into coalescing.

    Built once at construction so an invalid value logs exactly one warning when the
    adapter is created (and never on the hot path). A default policy has no prefix and is
    keyed under ``""`` — it still batches every topic that falls through to it, because
    they all share that one policy.
    """
    table: dict[str, tuple[float, int]] = {}
    entries: list[tuple[str, Any]] = []
    if isinstance(topics, Mapping):
        entries.extend((str(prefix), value) for prefix, value in topics.items())
    if default is not None:
        entries.append(("", default))
    for prefix, raw in entries:
        if isinstance(raw, str):
            policy: dict = {"mode": raw}
        elif isinstance(raw, Mapping):
            policy = dict(raw)
        else:
            continue
        mode = str(policy.get("mode") or "drop").strip().lower()
        if mode not in COALESCE_MODES:  # deliver/drop keep their per-message shape
            continue
        window, window_warning = _coalesce_seconds(policy.get("coalesce"))
        if window <= 0:
            # coalesce_max is ignored when coalescing is off: do not validate or warn on it.
            if window_warning:
                logger.warning("[mqtt] topic policy %r: %s", prefix or "default", window_warning)
            continue
        max_events, max_warning = _coalesce_batch_limit(policy.get("coalesce_max"))
        for warning in (window_warning, max_warning):
            if warning:
                logger.warning("[mqtt] topic policy %r: %s", prefix or "default", warning)
        table[prefix] = (window, max_events)
    return table


def envelope(*, mqtt_topic: str, payload: bytes) -> dict:
    """Normalise a bus payload into the fields the router and templates use.

    The bus guarantees ``source``/``event_id``/``occurred_at``/``topic`` and passes the
    producer's body through untouched; everything else is best-effort. A non-JSON body
    is still routable — it becomes ``text``.
    """
    data: dict = {}
    try:
        decoded = json.loads(payload.decode("utf-8"))
        if isinstance(decoded, dict):
            data = decoded
        else:
            data = {"body": decoded}
    except (UnicodeDecodeError, json.JSONDecodeError):
        data = {"text": payload.decode("utf-8", "replace")}
    body = {k: v for k, v in data.items() if k not in ("event_id", "occurred_at", "source", "topic")}
    try:
        compact = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError):
        compact = repr(body)
    summary = data.get("summary")
    if summary is None:
        text = data.get("text") or data.get("message")
        if not (isinstance(text, str) and text.strip()):
            # A JSON scalar payload (e.g. ``"hello"``) is wrapped in ``body``; use it
            # directly rather than making the caller read ``{"body":"hello"}``.
            text = data.get("body") if isinstance(data.get("body"), str) else None
        summary = text if isinstance(text, str) and text.strip() else compact[:500]
    return {
        "mqtt_topic": mqtt_topic,
        "topic": str(data.get("topic") or mqtt_topic),
        "source": str(data.get("source") or "unknown"),
        "event_id": str(data.get("event_id") or ""),
        "occurred_at": str(data.get("occurred_at") or ""),
        "summary": str(summary).strip(),
        "json": compact,
        "data": body,
    }


class _Dedup:
    """Bounded TTL set keyed by ``event_id``; MQTT is at-least-once and the bus retries.

    A small self-contained cache: the gateway's dedupe helper is core-private and not
    part of the plugin SDK, so the adapter owns its own bounded LRU of handled ids.
    """

    def __init__(self, ttl: int = DEDUP_TTL_SECONDS, max_entries: int = DEDUP_MAX_ENTRIES) -> None:
        self._ttl = ttl
        self._max = max(1, max_entries)
        self._seen: "OrderedDict[str, float]" = OrderedDict()

    def _prune(self, now: float) -> None:
        while self._seen and (
            now - next(iter(self._seen.values())) > self._ttl or len(self._seen) > self._max
        ):
            self._seen.popitem(last=False)

    def seen(self, key: str) -> bool:
        """True if already handled; records the key otherwise."""
        if not key:
            return False
        now = time.monotonic()
        self._prune(now)
        if key in self._seen:
            return True
        self._seen[key] = now
        while len(self._seen) > self._max:
            self._seen.popitem(last=False)
        return False


@dataclass
class _CoalesceBucket:
    """One pending burst: every buffered event for a single matched policy prefix."""

    prefix: str
    mode: str
    policy: dict
    window: float
    max_events: int
    values: list[dict] = field(default_factory=list)
    timer: Optional[asyncio.TimerHandle] = None


# --- configuration ---------------------------------------------------------------


@dataclass(frozen=True)
class MqttConfig:
    """The resolved plugin configuration (settings > platform extra > env > defaults)."""

    url: str = ""
    host: str = ""
    port: int = DEFAULT_PORT
    tls: bool = False
    url_error: str = ""
    username: str = DEFAULT_USERNAME
    password: str = field(default="", repr=False)
    client_id: str = ""
    subscribe: str = DEFAULT_SUBSCRIBE
    protocol: str = "auto"
    publish_topic: str = DEFAULT_PUBLISH
    accept_retained: bool = False
    topics: Mapping[str, Any] = field(default_factory=dict)
    default: Any = field(default_factory=lambda: {"mode": "drop"})
    max_concurrent: int = 4
    max_packet_bytes: int = DEFAULT_MAX_PACKET_BYTES
    max_render_chars: int = DEFAULT_MAX_RENDER_CHARS
    tls_ca_file: str = ""
    tls_cert_file: str = ""
    tls_key_file: str = ""
    tls_key_password: str = field(default="", repr=False)
    tls_server_name: str = ""
    tls_insecure: bool = False
    tls_config_error: str = ""
    max_packet_error: str = ""
    max_render_error: str = ""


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


def resolve_config(services: Services, settings: Optional[PlatformSettings] = None) -> MqttConfig:
    """Resolve one adapter's configuration without side effects.

    Precedence for each key: ``platforms.mqtt.extra`` (including environment values seeded
    by ``seed_env``) → plugin settings (``plugins.entries.mqtt.settings`` /
    ``config_schema``) → declared environment variables via ``services.secrets`` →
    default. The broker password is a secret: ``PlatformSettings.token`` (the platform's
    own ``token`` field) → ``EVA_MQTT_PASSWORD`` → legacy ``MQTT_HERMES_PASSWORD``.
    """
    extra: Mapping[str, Any] = (
        (getattr(settings, "extra", None) or {}) if settings is not None else {}
    )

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

    url = pick_str("url", ENV_URL, LEGACY_ENV_URL)
    host, port, tls, url_error = "", DEFAULT_PORT, False, ""
    if url:
        try:
            broker = parse_url(url)
        except ValueError as exc:
            url_error = str(exc)
            logger.error("[mqtt] bad url: %s", exc)
        else:
            host, port, tls = broker.host, broker.port, broker.tls

    token = str(getattr(settings, "token", None) or "").strip() if settings is not None else ""
    password = token or _read_secret(services, ENV_PASSWORD, LEGACY_ENV_PASSWORD)
    username = pick_str("username", ENV_USER, LEGACY_ENV_USER, default=DEFAULT_USERNAME)
    client_id = pick_str("client_id", default=f"eva-{socket.gethostname()[:23]}")
    subscribe = pick_str("subscribe", ENV_SUBSCRIBE, default=DEFAULT_SUBSCRIBE)

    raw_protocol = pick("protocol")
    if raw_protocol is None:
        raw_protocol = _read_secret(services, ENV_PROTOCOL, LEGACY_ENV_PROTOCOL) or None
    protocol = normalize_protocol(raw_protocol)

    publish_topic = pick_str("publish_topic", ENV_PUBLISH_TOPIC, default=DEFAULT_PUBLISH)
    accept_retained = _as_bool(pick("accept_retained"), False)

    raw_topics = pick("topics")
    topics: Mapping[str, Any] = raw_topics if isinstance(raw_topics, Mapping) else {}
    raw_default = pick("default")
    default: Any = raw_default if raw_default is not None else {"mode": "drop"}

    try:
        max_concurrent = max(1, int(pick("max_concurrent") or 4))
    except (TypeError, ValueError):
        max_concurrent = 4

    max_packet_error = ""
    raw_packet = pick("max_packet_bytes")
    try:
        max_packet = int(raw_packet if raw_packet is not None else DEFAULT_MAX_PACKET_BYTES)
    except (TypeError, ValueError):
        max_packet = DEFAULT_MAX_PACKET_BYTES
        max_packet_error = "max_packet_bytes must be an integer"

    max_render_error = ""
    raw_render = pick("max_render_chars")
    try:
        max_render = int(raw_render if raw_render is not None else DEFAULT_MAX_RENDER_CHARS)
    except (TypeError, ValueError):
        max_render = DEFAULT_MAX_RENDER_CHARS
        max_render_error = "max_render_chars must be an integer"

    def tls_setting(key: str, *env_names: str) -> str:
        value = pick(key)
        if value is not None:
            return str(value).strip()
        return _read_secret(services, *env_names)

    tls_ca_file = tls_setting("tls_ca_file", ENV_TLS_CA_FILE, LEGACY_ENV_TLS_CA_FILE)
    tls_cert_file = tls_setting("tls_cert_file", ENV_TLS_CERT_FILE, LEGACY_ENV_TLS_CERT_FILE)
    tls_key_file = tls_setting("tls_key_file", ENV_TLS_KEY_FILE, LEGACY_ENV_TLS_KEY_FILE)
    tls_server_name = tls_setting("tls_server_name", ENV_TLS_SERVER_NAME, LEGACY_ENV_TLS_SERVER_NAME)
    tls_key_password = _read_secret(services, ENV_TLS_KEY_PASSWORD, LEGACY_ENV_TLS_KEY_PASSWORD)

    raw_insecure = pick("tls_insecure")
    if raw_insecure is None:
        raw_insecure = _read_secret(services, ENV_TLS_INSECURE, LEGACY_ENV_TLS_INSECURE) or None
    tls_insecure = False
    tls_config_error = ""
    try:
        tls_insecure = _parse_flag(raw_insecure, name="tls_insecure")
    except ValueError as exc:
        tls_config_error = str(exc)

    return MqttConfig(
        url=url,
        host=host,
        port=port,
        tls=tls,
        url_error=url_error,
        username=username,
        password=password,
        client_id=client_id,
        subscribe=subscribe,
        protocol=protocol,
        publish_topic=publish_topic,
        accept_retained=accept_retained,
        topics=topics,
        default=default,
        max_concurrent=max_concurrent,
        max_packet_bytes=max_packet,
        max_render_chars=max_render,
        tls_ca_file=tls_ca_file,
        tls_cert_file=tls_cert_file,
        tls_key_file=tls_key_file,
        tls_key_password=tls_key_password,
        tls_server_name=tls_server_name,
        tls_insecure=tls_insecure,
        tls_config_error=tls_config_error,
        max_packet_error=max_packet_error,
        max_render_error=max_render_error,
    )


def validate_config(config: MqttConfig) -> bool:
    """Whether the resolved configuration can connect and route safely."""
    if not config.url or config.url_error:
        return False
    if config.tls:
        if bool(config.tls_cert_file) != bool(config.tls_key_file):
            return False  # mutual TLS needs both halves of the identity
        if config.tls_config_error:
            return False  # fail closed: a typo must never silently disable verification
    if not config.publish_topic or any(mark in config.publish_topic for mark in "+#"):
        # A publish topic is a concrete topic; wildcards are filter-only and would make
        # every send() fail at runtime.
        return False
    if config.max_packet_error or config.max_render_error:
        return False
    if not is_valid_topic_filter(config.subscribe):
        return False
    return True


def _validate_config(services: Services, settings: Optional[PlatformSettings] = None) -> bool:
    """``validate_config`` over freshly resolved services/settings (test + status helper)."""
    return validate_config(resolve_config(services, settings))


def is_configured(services: Services, settings: Optional[PlatformSettings] = None) -> bool:
    """Configured = valid broker config with a password available."""
    config = resolve_config(services, settings)
    return validate_config(config) and bool(config.password)


def _is_connected(services: Services, settings: Optional[PlatformSettings] = None) -> bool:
    return is_configured(services, settings)


def seed_env(services: Services) -> Optional[dict]:
    """Seed ``platforms.mqtt.extra`` from the environment so env-only setups show up."""
    url = _read_secret(services, ENV_URL, LEGACY_ENV_URL)
    if not url:
        return None
    seed: dict = {"url": url}
    if value := _read_secret(services, ENV_USER, LEGACY_ENV_USER):
        seed["username"] = value
    if value := _read_secret(services, ENV_SUBSCRIBE):
        seed["subscribe"] = value
    if value := _read_secret(services, ENV_PROTOCOL, LEGACY_ENV_PROTOCOL):
        seed["protocol"] = value
    if value := _read_secret(services, ENV_PUBLISH_TOPIC):
        seed["publish_topic"] = value
    # The key password is deliberately not seeded into extra: it is not needed for the
    # status display and stays a runtime scoped secret.
    for key, env_names in (
        ("tls_ca_file", (ENV_TLS_CA_FILE, LEGACY_ENV_TLS_CA_FILE)),
        ("tls_cert_file", (ENV_TLS_CERT_FILE, LEGACY_ENV_TLS_CERT_FILE)),
        ("tls_key_file", (ENV_TLS_KEY_FILE, LEGACY_ENV_TLS_KEY_FILE)),
        ("tls_server_name", (ENV_TLS_SERVER_NAME, LEGACY_ENV_TLS_SERVER_NAME)),
        ("tls_insecure", (ENV_TLS_INSECURE, LEGACY_ENV_TLS_INSECURE)),
    ):
        if value := _read_secret(services, *env_names):
            seed[key] = value
    return seed


#: Backwards-compatible alias for the old gateway helper name.
_env_enablement = seed_env


# --- adapter ---------------------------------------------------------------------


class MqttAdapter:
    """Consumes a house MQTT bus; publishes replies to its own outbound topic.

    Implements the Eva SDK ``PlatformAdapter`` interface: Eva builds one adapter per
    gateway connection with ``create(services, settings)`` and calls
    ``connect(dispatch, report_failure=..., report_status=...)``.
    """

    MAX_MESSAGE_LENGTH = MAX_MESSAGE_LENGTH
    supports_code_blocks = False
    #: ``send()`` takes the full payload: MQTT bounds a packet by the broker/client caps,
    #: not by a chat window, so the gateway's truncation must not apply.
    splits_long_messages = True
    SUPPORTS_MESSAGE_EDITING = False

    def __init__(self, services: Services, settings: Optional[PlatformSettings] = None) -> None:
        self.services = services
        self.settings = settings or PlatformSettings()
        self.name = PLATFORM_NAME
        config = resolve_config(services, self.settings)
        self._config = config
        self._url = config.url
        self._host, self._port, self._tls = config.host, config.port, config.tls
        self._url_error = config.url_error
        self._username = config.username
        self._password = config.password
        self._client_id = config.client_id
        self._subscribe = config.subscribe
        self._protocol = config.protocol
        self._tls_ca_file = config.tls_ca_file
        self._tls_cert_file = config.tls_cert_file
        self._tls_key_file = config.tls_key_file
        self._tls_key_password = config.tls_key_password
        self._tls_server_name = config.tls_server_name
        self._tls_insecure = config.tls_insecure
        self._tls_config_error = config.tls_config_error
        self._warned_insecure = False
        if not self._tls and any((
            self._tls_ca_file, self._tls_cert_file, self._tls_key_file,
            self._tls_server_name, self._tls_insecure, self._tls_config_error,
        )):
            logger.warning(
                "[mqtt] TLS settings are configured but the url is not mqtts:// — ignoring them")
        self._accept_retained = config.accept_retained
        self._publish_topic = config.publish_topic
        self._topics = config.topics
        self._default = config.default
        # Parsed once here so a bad value clamps + warns at construction, never on an event.
        self._coalesce_table = _coalesce_table(self._topics, self._default)
        self._coalesce_buckets: "OrderedDict[str, _CoalesceBucket]" = OrderedDict()
        self._concurrency = config.max_concurrent
        self._max_packet_bytes = (
            config.max_packet_bytes if config.max_packet_bytes > 0 else DEFAULT_MAX_PACKET_BYTES)
        self._max_render_chars = (
            config.max_render_chars if config.max_render_chars > 0 else DEFAULT_MAX_RENDER_CHARS)
        self._dedup = _Dedup()
        self._session: Optional[MqttSession] = None
        self._supervisor: Optional[asyncio.Task] = None
        self._dispatcher: Optional[asyncio.Task] = None
        self._inbox: asyncio.Queue = asyncio.Queue(maxsize=1000)
        self._background_tasks: set[asyncio.Task] = set()
        self._dispatch = None
        self._report_failure_cb = None
        self._report_status_cb = None
        self._fatal = False
        self._fatal_error_code: Optional[str] = None
        self._fatal_error_message: Optional[str] = None
        self._fatal_error_retryable = True
        self._running = False
        self._connected = False
        self._logged_drops: set[str] = set()
        self._counts = {mode: 0 for mode in MODES}
        self._counts["errors"] = 0
        self._counts["retained_skipped"] = 0
        self._counts["coalesced_messages"] = 0
        self._warned_job_context: set[str] = set()

    # -- status / error reporting -------------------------------------------

    @property
    def fatal_error_retryable(self) -> bool:
        return self._fatal_error_retryable

    @property
    def is_connected(self) -> bool:
        return self._connected

    def _mark_connected(self) -> None:
        self._running = True
        self._connected = True
        self._fatal_error_code = self._fatal_error_message = None
        self._fatal_error_retryable = True

    def _mark_disconnected(self) -> None:
        self._running = False
        self._connected = False

    def _set_fatal_error(self, code: str, message: str, *, retryable: bool) -> None:
        self._running = False
        self._fatal = True
        self._fatal_error_code, self._fatal_error_message = code, message
        self._fatal_error_retryable = bool(retryable)

    async def _notify_fatal_error(self) -> None:
        """Report the stored fatal error to the gateway (best effort)."""
        callback = self._report_failure_cb
        if callback is None:
            return
        message = self._fatal_error_message or "MQTT listener stopped"
        try:
            outcome = callback(message, retryable=bool(self._fatal_error_retryable))
        except Exception as exc:  # health: allow BLE001 -- status is informational
            logger.debug("[mqtt] report_failure failed: %s", exc)
            return
        if isawaitable(outcome):
            try:
                await outcome
            except Exception as exc:  # health: allow BLE001 -- status is informational
                logger.debug("[mqtt] report_failure failed: %s", exc)

    def _report_status(self, status: str, reason: Optional[str] = None) -> None:
        """Tell the gateway the connection is retrying or connected again (best effort)."""
        callback = self._report_status_cb
        if callback is None:
            return
        try:
            outcome = callback(status, reason)
        except Exception as exc:  # health: allow BLE001 -- status is informational
            logger.debug("[mqtt] report_status failed: %s", exc)
            return
        if isawaitable(outcome):
            try:
                asyncio.get_running_loop().create_task(self._await_status(outcome))
            except RuntimeError:
                pass

    @staticmethod
    async def _await_status(outcome: Any) -> None:
        try:
            await outcome
        except Exception as exc:  # health: allow BLE001 -- status is informational
            logger.debug("[mqtt] report_status failed: %s", exc)

    # -- config helpers -----------------------------------------------------

    def _subscription_prefix(self) -> str:
        """The literal, wildcard-free head of the configured filter (``events/#`` → ``events``)."""
        cut = len(self._subscribe)
        for mark in ("+", "#"):
            index = self._subscribe.find(mark)
            if index != -1:
                cut = min(cut, index)
        return self._subscribe[:cut].rstrip("/")

    def _is_own_topic(self, topic: str) -> bool:
        """Guard against consuming our own replies if someone widens the subscription.

        Only the publish topic and its *descendants* are ours. A sibling such as
        ``eva/state`` is not, even though it shares a parent segment: dropping it
        would silently swallow unrelated bus traffic.
        """
        own = self._publish_topic.rstrip("/")
        return topic == own or topic.startswith(f"{own}/")

    def _policy_for(self, values: dict) -> tuple[dict, str]:
        """Match on the envelope topic and on the wire topic; longest prefix wins."""
        candidates = [values["topic"]]
        wire = values["mqtt_topic"]
        if wire not in candidates:
            candidates.append(wire)
            prefix = self._subscription_prefix()
            if prefix and wire.startswith(f"{prefix}/"):
                trimmed = wire[len(prefix) + 1:]
                if trimmed not in candidates:
                    candidates.append(trimmed)
        best, best_prefix = {"mode": "drop"}, ""
        for candidate in candidates:
            policy, prefix = resolve_policy(candidate, self._topics, self._default)
            if prefix and len(prefix) > len(best_prefix):
                best, best_prefix = policy, prefix
        if not best_prefix:  # no topic matched → the configured default, not a guess
            best = coerce_policy(self._default)
        return best, best_prefix

    # -- lifecycle ----------------------------------------------------------

    async def connect(
        self, dispatch, *, report_failure, is_reconnect: bool = False, report_status=None,
    ) -> bool:
        """Open the broker session, subscribe, and start the consumer + supervisor."""
        self._dispatch = dispatch
        self._report_failure_cb = report_failure
        self._report_status_cb = report_status
        # A second connect must not spawn a second consumer pair: both loops would drain the
        # same inbox and one inbound event could be routed twice.
        if self._running and self._supervisor is not None and not self._supervisor.done():
            logger.warning("[mqtt] connect() called while already connected — ignoring")
            return True
        await self._stop_tasks()
        self._fatal = False  # a new attempt gets a fresh verdict
        self._fatal_error_code = self._fatal_error_message = None
        self._fatal_error_retryable = True
        if not self._url:
            reason = (
                "MQTT has no broker url configured; set the plugin setting url or "
                "EVA_MQTT_URL."
            )
            logger.error("[mqtt] %s", reason)
            self._set_fatal_error("mqtt_no_url", reason, retryable=False)
            await self._notify_fatal_error()
            return False
        if not self._host:
            reason = self._url_error or "MQTT broker url is invalid."
            logger.error("[mqtt] %s", reason)
            self._set_fatal_error("mqtt_no_url", reason, retryable=False)
            await self._notify_fatal_error()
            return False
        if not self._password:
            reason = (
                "EVA_MQTT_PASSWORD is empty; set the broker password for the MQTT user "
                "(legacy MQTT_HERMES_PASSWORD is still accepted)."
            )
            logger.error("[mqtt] %s", reason)
            self._set_fatal_error("mqtt_no_password", reason, retryable=False)
            await self._notify_fatal_error()
            return False
        # The host passes is_reconnect=True when re-granting a platform that failed
        # before; TLS/auth failures in that path must stay retryable so a renewed cert
        # or fixed credential can recover, while a first connect reports them as fatal.
        session = await self._open(retrying=is_reconnect)
        if session is None:
            if self._fatal_error_code:
                await self._notify_fatal_error()
            return False
        self._dispatcher = asyncio.create_task(self._dispatch_loop(), name="mqtt-dispatch")
        self._supervisor = asyncio.create_task(self._supervise(session), name="mqtt-supervise")
        return True

    async def _stop_tasks(self) -> None:
        """Cancel the consumer pair and close the session, without touching connection flags."""
        for task in (self._supervisor, self._dispatcher):
            if task and not task.done():
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass
        self._supervisor = self._dispatcher = None
        while True:  # drop anything the previous consumer had not routed yet
            try:
                self._inbox.get_nowait()
            except asyncio.QueueEmpty:
                break
        if self._session is not None:
            await self._session.aclose()
            self._session = None

    async def _open(self, *, retrying: bool = False) -> Optional[MqttSession]:
        if not is_valid_topic_filter(self._subscribe):
            self._fatal = True
            logger.error(
                "[mqtt] invalid subscribe filter %r — fix the subscribe setting", self._subscribe)
            self._set_fatal_error(
                "mqtt_bad_subscribe_filter",
                f"invalid MQTT topic filter {self._subscribe!r}",
                retryable=False,
            )
            return None
        ssl_context = None
        server_hostname = None
        if self._tls:
            if self._tls_config_error:
                self._fatal = True
                logger.error("[mqtt] TLS configuration rejected: %s", self._tls_config_error)
                self._set_fatal_error(
                    "mqtt_tls_failed", f"TLS configuration: {self._tls_config_error}",
                    retryable=retrying)
                return None
            try:
                ssl_context = build_tls_context(
                    insecure=self._tls_insecure,
                    ca_file=self._tls_ca_file,
                    cert_file=self._tls_cert_file,
                    key_file=self._tls_key_file,
                    key_password=self._tls_key_password or None,
                )
            except ValueError as exc:
                # Deterministic config problem: report it, never retry a broken chain.
                self._fatal = True
                logger.error("[mqtt] TLS configuration rejected: %s", exc)
                self._set_fatal_error(
                    "mqtt_tls_failed", f"TLS configuration: {exc}", retryable=retrying)
                return None
            server_hostname = self._tls_server_name or self._host
            if self._tls_insecure and not self._warned_insecure:
                self._warned_insecure = True
                logger.warning(
                    "[mqtt] TLS certificate verification is DISABLED (tls_insecure) — "
                    "only use this on a transport you already trust")
        try:
            session = await MqttSession.open(
                self._host, self._port,
                client_id=self._client_id, username=self._username, password=self._password,
                protocol=self._protocol, max_inbound_packet=self._max_packet_bytes,
                ssl_context=ssl_context, server_hostname=server_hostname,
            )
        except MqttTlsError as exc:
            self._fatal = True
            logger.error("[mqtt] TLS connection to %s:%s failed: %s", self._host, self._port, exc)
            # Initial connect: report and stop. Reconnect: keep it retryable so a renewed
            # certificate / late-mounted secret can recover without a gateway restart.
            # A lost CONNACK over TLS is ambiguous (rejected identity vs a flaky peer), so
            # it stays retryable even on the first connect; record-level TLS errors don't.
            ambiguous = isinstance(exc, MqttTlsLost)
            self._set_fatal_error(
                "mqtt_tls_failed", str(exc), retryable=retrying or ambiguous)
            return None
        except MqttAuthError as exc:
            self._fatal = True
            logger.error("[mqtt] authentication refused: %s", exc)
            # Initial connect: report and stop. Reconnect: keep it retryable so the
            # gateway watches for the credential being fixed instead of giving up.
            self._set_fatal_error("mqtt_auth_failed", str(exc), retryable=retrying)
            return None
        except (MqttFatal, ProtocolUnsupported) as exc:
            self._fatal = True
            logger.error("[mqtt] broker refused the connection: %s", exc)
            self._set_fatal_error("mqtt_connect_refused", str(exc), retryable=False)
            return None
        except (OSError, MqttError, asyncio.TimeoutError) as exc:
            logger.warning("[mqtt] connect to %s:%s failed: %s", self._host, self._port, exc)
            return None
        try:
            granted = await session.subscribe(self._subscribe, qos=1)
        except asyncio.CancelledError:
            await session.aclose()
            raise
        except SubscriptionRefused as exc:
            # A bad filter or an ACL refusal is deterministic — reconnecting cannot fix it.
            self._fatal = True
            logger.error("[mqtt] broker refused subscription %r: %s", self._subscribe, exc)
            self._set_fatal_error("mqtt_subscribe_refused", str(exc), retryable=False)
            await session.aclose()
            return None
        except (MqttError, OSError, asyncio.TimeoutError) as exc:
            # A missing/slow SUBACK or a socket drop is transient: retry instead of going deaf.
            logger.warning(
                "[mqtt] subscribe %r failed transiently: %s — will retry", self._subscribe, exc)
            await session.aclose()
            return None
        except Exception as exc:  # noqa: BLE001 - a malformed configured filter cannot be retried
            self._fatal = True
            logger.error("[mqtt] subscribe %r failed (config): %s", self._subscribe, exc)
            self._set_fatal_error("mqtt_subscribe_failed", str(exc), retryable=False)
            await session.aclose()
            return None
        self._session = session
        self._mark_connected()
        transport = "TCP"
        if self._tls:
            transport = "TLS (verification disabled)" if self._tls_insecure else "TLS"
        logger.info(
            "[mqtt] connected to %s:%s as %s over %s, subscribed %s (qos %s), publishing to %s (mqtt %s)",
            self._host, self._port, self._username, transport, self._subscribe, granted,
            self._publish_topic, "5.0" if session.protocol == 5 else "3.1.1",
        )
        return session

    async def _supervise(self, session: MqttSession) -> None:
        """Own the connection for the adapter's lifetime: consume, then reconnect with backoff."""
        attempt = 0
        while self._running and not self._fatal:
            started = time.monotonic()
            last_error = "session closed"
            try:
                async for topic, payload, retained in session.messages():
                    if not self._running:
                        break
                    try:
                        self._inbox.put_nowait((topic, payload, retained))
                    except asyncio.QueueFull:
                        self._counts["errors"] += 1
                        logger.warning(
                            "[mqtt] inbound queue full — dropped one message on %s", topic)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - any read failure means reconnect
                last_error = str(exc) or type(exc).__name__
                if self._running:
                    logger.warning("[mqtt] session dropped: %s", exc)
            finally:
                await session.aclose()
                if self._session is session:
                    self._session = None
            if not self._running or self._fatal:
                break
            # Deliberately NOT self._mark_disconnected(): that clears the same _running flag this
            # supervisor loops on, which would end the reconnect loop after the first drop.
            self._report_status(
                "retrying", f"MQTT broker connection dropped; reconnecting ({last_error}).")
            if time.monotonic() - started >= 60:
                attempt = 0
            session = await self._await_retry(attempt)
            attempt += 1  # next drop in this streak starts one step further along
            if session is None:
                break
            self._report_status("connected")
        if self._fatal:
            # A fatal reconnect would otherwise end the consumer silently while the gateway
            # still believes the platform is up. Flush pending bursts first (one action per
            # burst is the point of coalescing), then report the verdict.
            await self._flush_all(reason="fatal")
            logger.error("[mqtt] consumer stopped after a fatal reconnect error")
            await self._notify_fatal_error()

    async def _await_retry(self, attempt: int) -> Optional[MqttSession]:
        """Backoff between failed reconnect attempts, looped by the supervisor."""
        while self._running and not self._fatal:
            delay = RECONNECT_BACKOFF[min(attempt, len(RECONNECT_BACKOFF) - 1)]
            delay *= 1 + random.random() * 0.25
            attempt += 1
            logger.info("[mqtt] reconnecting in %.1fs", delay)
            await asyncio.sleep(delay)
            if (session := await self._open(retrying=True)) is not None:
                return session
        return None

    async def disconnect(self) -> None:
        self._running = False
        # Flush before anything reports the platform down: an operator reading
        # "disconnected" must already have the burst that was pending when we stopped.
        await self._flush_all(reason="disconnect")
        self._mark_disconnected()
        await self._stop_tasks()
        # A handler already in flight when the dispatcher was stopped can still append a
        # bucket after the first drain; drain once more so shutdown never strands a batch.
        await self._flush_all(reason="shutdown")
        for task in list(self._background_tasks):
            if task.done():  # timer/flush tasks that finished; never report them as live
                self._background_tasks.discard(task)
        logger.info("[mqtt] disconnected (modes seen: %s)", self._counts)

    # -- inbound ------------------------------------------------------------

    async def _dispatch_loop(self) -> None:
        """Drain the inbox with bounded concurrency so one slow turn cannot stall the socket."""
        slots = asyncio.Semaphore(self._concurrency)
        while True:
            topic, payload, retained = await self._inbox.get()
            await slots.acquire()

            async def run(topic=topic, payload=payload, retained=retained) -> None:
                try:
                    await self._handle(topic, payload, retained)
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001 - a poison message must not kill the consumer
                    self._counts["errors"] += 1
                    logger.exception("[mqtt] handling %s failed", topic)
                finally:
                    slots.release()

            task = asyncio.create_task(run())
            self._background_tasks.add(task)
            task.add_done_callback(self._background_tasks.discard)

    async def _handle(self, mqtt_topic: str, payload: bytes, retained: bool = False) -> None:
        if self._is_own_topic(mqtt_topic):
            logger.debug("[mqtt] ignoring own outbound topic %s", mqtt_topic)
            return
        if retained and not self._accept_retained:
            self._counts["retained_skipped"] += 1
            logger.info("[mqtt] ignoring retained message on %s (accept_retained=false)", mqtt_topic)
            return
        values = envelope(mqtt_topic=mqtt_topic, payload=payload)
        policy, prefix = self._policy_for(values)
        mode = policy["mode"]

        event_id = values["event_id"]
        if event_id and self._dedup.seen(_bounded_event_id(event_id)):
            # Content fingerprints would drop legitimate repeats (a periodic sensor
            # publishing the same body); only a producer-supplied id is a safe key.
            logger.debug("[mqtt] duplicate event %s on %s — skipped", event_id, mqtt_topic)
            return

        # Coalescing is opt-in per policy and only for the two expensive modes. A duplicate
        # was already filtered above, so it can never inflate a batch or its counter.
        settings = self._coalesce_table.get(prefix) if mode in COALESCE_MODES else None
        if settings is not None:
            window, max_events = settings
            self._counts["coalesced_messages"] += 1
            await self._buffer_event(
                prefix=prefix, mode=mode, policy=policy,
                window=window, max_events=max_events, values=values,
            )
            return

        self._counts[mode] = self._counts.get(mode, 0) + 1
        if mode == "drop":
            key = prefix or mqtt_topic
            if key not in self._logged_drops:  # once per topic, not once per message
                if len(self._logged_drops) >= MAX_LOGGED_DROPS:
                    # A wide topic space must not grow this set forever; clearing re-logs
                    # the first occurrences after the cap is hit.
                    self._logged_drops.clear()
                self._logged_drops.add(key)
                logger.info(
                    "[mqtt] dropping %s (matched %s, mode=drop) — configure topics in the "
                    "plugin settings to act on it",
                    mqtt_topic, prefix or "no prefix",
                )
            return
        if mode == "deliver":
            await self._deliver_mode(values, policy)
        elif mode == "agent":
            await self._agent_mode(values, mqtt_topic, policy, prefix)
        elif mode == "job":
            await self._job_mode(values, mqtt_topic, policy)

    def _truncate(self, text: str) -> str:
        """Cap rendered text so one oversized payload cannot blow up a turn or a send."""
        limit = self._max_render_chars
        if len(text) <= limit:
            return text
        return text[:limit] + f"\n…[truncated {len(text) - limit} chars]"

    def _template_for(self, policy: dict, mode: str) -> str:
        """The existing per-mode default template, or the policy's own ``template``."""
        return policy.get("template") or (
            DEFAULT_AGENT_TEMPLATE if mode == "agent"
            else DEFAULT_JOB_TEMPLATE if mode == "job"
            else DEFAULT_DELIVER_TEMPLATE
        )

    def _render(self, values: dict, policy: dict, mode: str) -> str:
        return self._truncate(render(self._template_for(policy, mode), values))

    # -- coalescing ---------------------------------------------------------

    @staticmethod
    def _window_label(window: float) -> str:
        return f"{window:g}"

    def _render_event(self, values: dict, policy: dict, mode: str) -> str:
        """One event's existing template render (the same text single-event mode sends)."""
        return render(self._template_for(policy, mode), values)

    def _render_batch(
        self, prefix: str, window: float, policy: dict, mode: str, values_list: list[dict],
    ) -> str:
        """Render one action's text for a burst, capped at ``max_render_chars``.

        The header is literal and every event keeps its existing per-mode rendering. When
        the whole batch does not fit, complete event blocks are kept in arrival order and
        the remaining count is named — a truncated batch still acts instead of losing it.
        """
        label = prefix or "default"
        header = f"{len(values_list)} events on {label} in {self._window_label(window)}s"
        blocks = [self._render_event(values, policy, mode) for values in values_list]
        limit = self._max_render_chars
        full = header + "\n" + "\n\n".join(blocks)
        if len(full) <= limit:
            return full
        shown = 0
        body = header[:limit]
        for block in blocks:
            candidate = body + ("\n" if shown == 0 else "\n\n") + block
            if len(candidate) > limit:
                break
            body = candidate
            shown += 1
        return body + f"\n… truncated: {len(blocks) - shown} more events not shown"

    async def _buffer_event(
        self, *, prefix: str, mode: str, policy: dict,
        window: float, max_events: int, values: dict,
    ) -> None:
        """Append to the prefix's bucket; flush now on bucket overflow or a full batch."""
        bucket = self._coalesce_buckets.get(prefix)
        if bucket is None:
            if len(self._coalesce_buckets) >= MAX_COALESCE_BUCKETS:
                # Bounded buffer: never drop silently — flush the oldest burst early.
                _, oldest = next(iter(self._coalesce_buckets.items()))
                logger.warning(
                    "[mqtt] coalesce bucket limit (%d) reached — flushing oldest bucket on %s early",
                    MAX_COALESCE_BUCKETS, oldest.prefix or "default")
                await self._flush_bucket(oldest, reason="overflow")
            bucket = _CoalesceBucket(
                prefix=prefix, mode=mode, policy=policy,
                window=window, max_events=max_events)
            self._coalesce_buckets[prefix] = bucket
            loop = asyncio.get_running_loop()
            bucket.timer = loop.call_later(
                window, self._schedule_coalesce_flush, prefix)
        bucket.values.append(values)
        if len(bucket.values) >= bucket.max_events:
            await self._flush_bucket(bucket, reason="full")

    def _schedule_coalesce_flush(self, prefix: str) -> None:
        """Window timer fired: dispatch the bucket in a tracked task (never inline)."""
        bucket = self._coalesce_buckets.get(prefix)
        if bucket is None or not bucket.values:
            return
        task = asyncio.create_task(
            self._flush_bucket(bucket, reason="window"),
            name=f"mqtt-coalesce-{prefix or 'default'}")
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    async def _flush_bucket(
        self, bucket: _CoalesceBucket, *, reason: str = "window",
    ) -> None:
        """Dispatch one burst as one action; failures count once per batch, never per event."""
        if bucket.timer is not None:
            bucket.timer.cancel()
            bucket.timer = None
        if self._coalesce_buckets.get(bucket.prefix) is bucket:
            del self._coalesce_buckets[bucket.prefix]
        values = bucket.values
        bucket.values = []
        if not values:  # already flushed (timer raced a full/overflow flush)
            return
        count, mode, prefix = len(values), bucket.mode, bucket.prefix
        self._counts[mode] = self._counts.get(mode, 0) + 1
        logger.info(
            "[mqtt] coalesced %d messages on %s → %s", count, prefix or "default", mode)
        text = self._render_batch(prefix, bucket.window, bucket.policy, mode, values)
        batch_values = dict(values[0])
        batch_values["_coalesced_text"] = text
        try:
            if mode == "agent":
                await self._agent_mode(
                    batch_values, values[0]["mqtt_topic"], bucket.policy, prefix)
            else:
                dispatched = await self._job_mode(
                    batch_values, values[0]["mqtt_topic"], bucket.policy)
                if dispatched is False:
                    # The sink already counted the error; name the batch size in the log.
                    logger.warning(
                        "[mqtt] coalesced batch of %d messages on %s was refused by the sink",
                        count, prefix or "default")
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - one bad batch must not kill the pump
            self._counts["errors"] += 1
            logger.exception(
                "[mqtt] coalesced batch of %d messages on %s failed",
                count, prefix or "default")

    async def _flush_all(self, *, reason: str) -> None:
        """Flush every pending bucket once, bounded by min(2 s, the longest configured window)."""
        buckets = list(self._coalesce_buckets.values())
        self._coalesce_buckets.clear()
        if not buckets:
            return
        for bucket in buckets:
            if bucket.timer is not None:
                bucket.timer.cancel()
                bucket.timer = None
        cap = min(2.0, max(bucket.window for bucket in buckets))
        tasks: dict[asyncio.Task, int] = {}
        for bucket in buckets:
            if not bucket.values:
                continue
            task = asyncio.create_task(
                self._flush_bucket(bucket, reason=reason),
                name=f"mqtt-coalesce-flush-{bucket.prefix or 'default'}")
            tasks[task] = len(bucket.values)
        if not tasks:
            return
        _, pending = await asyncio.wait(set(tasks), timeout=cap)
        if pending:
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            for task in pending:
                self._counts["errors"] += 1
                logger.warning(
                    "[mqtt] coalesced batch of %d messages did not dispatch within %.1fs "
                    "on %s — batch dropped",
                    tasks[task], cap, reason)

    # -- modes --------------------------------------------------------------

    async def _deliver_mode(self, values: dict, policy: dict) -> None:
        text = self._render(values, policy, "deliver")
        if not text:
            self._counts["errors"] += 1
            logger.warning("[mqtt] deliver policy for %s rendered empty text", values["topic"])
            return
        platform_name = str(policy.get("deliver") or policy.get("platform") or "").strip()
        if not platform_name:
            self._counts["errors"] += 1
            logger.error(
                "[mqtt] deliver policy for %s has no deliver: target — use 'mqtt' to publish "
                "the rendered text to the reply topic, or another mode",
                values["topic"],
            )
            return
        target = {
            "platform": platform_name,
            "chat_id": policy.get("chat_id") or policy.get("deliver_chat_id") or "",
            "thread_id": policy.get("thread_id") or policy.get("message_thread_id"),
        }
        result = await self._deliver(text, target)
        if result.success:
            logger.info(
                "[mqtt] delivered %s → %s:%s",
                values["topic"], target["platform"], target["chat_id"] or "deliver")
        else:
            self._counts["errors"] += 1
            logger.warning("[mqtt] delivery of %s failed: %s", values["topic"], result.error)

    async def _agent_mode(
        self, values: dict, mqtt_topic: str, policy: dict, prefix: str = "",
    ) -> None:
        # A coalesced flush pre-renders the whole burst; a single event renders as before.
        text = values.get("_coalesced_text") or self._render(values, policy, "agent")
        if not text:
            return
        # Session identity is configuration, never payload: otherwise a single wildcard
        # policy lets a producer create unbounded sessions by varying the topic.
        chat_id = str(policy.get("chat_id") or prefix or "mqtt")
        inbound = Inbound(
            chat_id=chat_id,
            user_id="mqtt",
            text=text,
            message_id=values["event_id"] or uuid.uuid4().hex,
            chat_type="dm",
            chat_name=chat_id,
            user_name="event bus",
            # Bus payload text is data, never a gateway command: even when a custom template
            # renders it at position 0, "/update" and friends must stay conversational.
            allow_gateway_control=False,
        )
        logger.info("[mqtt] agent turn for %s (chat %s)", values["topic"], chat_id)
        dispatch = self._dispatch
        if dispatch is None:
            logger.debug("[mqtt] event for %s dropped: no gateway connection", values["topic"])
            return
        try:
            await dispatch(inbound)
        except RuntimeError as exc:
            # The gateway closed this connection; the listener task ends on its next check.
            logger.debug("[mqtt] event for %s dropped: %s", values["topic"], exc)

    async def _job_mode(self, values: dict, mqtt_topic: str, policy: dict) -> bool:
        job_id = str(policy.get("job_id") or policy.get("job") or "").strip()
        if not job_id:
            self._counts["errors"] += 1
            logger.error("[mqtt] job policy for %s has no job_id", values["topic"])
            return False
        # A coalesced flush passes the pre-rendered batch as the transient run context.
        context = (
            values.get("_coalesced_text")
            or self._render(values, policy, "job")
            or self._truncate(values["json"])
        )
        if job_id not in self._warned_job_context:
            self._warned_job_context.add(job_id)
            logger.warning(
                "[mqtt] job mode runs cron job %r through `eva cron run`; the rendered event "
                "context is not forwarded (the Eva plugin SDK exposes no cron-trigger seam)",
                job_id,
            )
        try:
            result = await self._run_job(job_id, context)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a failed trigger must not kill the pump
            self._counts["errors"] += 1
            logger.warning("[mqtt] cron job %s for %s failed: %s", job_id, values["topic"], exc)
            return False
        if result.get("success"):
            logger.info("[mqtt] fired cron job %s for %s", job_id, values["topic"])
            return True
        self._counts["errors"] += 1
        logger.warning(
            "[mqtt] cron job %s for %s did not run (claimed=%s): %s",
            job_id, values["topic"], result.get("claimed"), result.get("error") or "see cron log",
        )
        return False

    async def _run_job(self, job_id: str, context: str) -> dict:
        """Fire an existing cron job of this profile via the Eva CLI.

        The plugin SDK's CronService can only list/create/update jobs a plugin itself
        created and has no trigger; the CLI's ``cron run`` reaches every job of the
        profile (and delivers its output the usual way). ``context`` is accepted for the
        call shape and log correlation but cannot be forwarded — ``eva cron run`` has no
        transient-prompt option.
        """
        argv = _cli_argv() + ["cron", "run", job_id]
        env = os.environ.copy()
        env["HERMES_HOME"] = str(self.services.profile_home)
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
            )
        except OSError as exc:
            return {"claimed": False, "success": False, "error": f"cannot start Eva CLI: {exc}"}
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=JOB_TIMEOUT_SECONDS)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            return {
                "claimed": True,
                "success": False,
                "error": f"`eva cron run {job_id}` timed out after {JOB_TIMEOUT_SECONDS:g}s",
            }
        if proc.returncode == 0:
            return {"claimed": True, "success": True, "error": None}
        detail = (err or out).decode("utf-8", "replace").strip()[-300:]
        return {
            "claimed": True,
            "success": False,
            "error": detail or f"eva cron run exited with status {proc.returncode}",
        }

    async def _deliver(self, text: str, target: dict) -> Receipt:
        """Deliver rendered text to the only target this SDK transport can reach: the bus.

        The Eva plugin SDK exposes no adapter-to-adapter send or home-channel lookup, so
        cross-platform delivery is gone. ``deliver: mqtt`` publishes the rendered text on
        ``publish_topic`` as a normal reply envelope; any other platform name is a clear
        configuration error rather than a silent re-route.
        """
        platform_name = str(target.get("platform") or "").strip()
        if not platform_name:
            return Receipt(False, error="no deliver platform configured")
        if platform_name == "local":
            return Receipt(
                False,
                error=(
                    "platform 'local' is not a gateway adapter; deliver: must be 'mqtt' "
                    "or use another mode"
                ),
            )
        if platform_name != PLATFORM_NAME:
            return Receipt(
                False,
                error=(
                    f"cross-platform delivery to {platform_name!r} is not available in the "
                    "Eva plugin SDK; use deliver: mqtt (publish to the reply topic), agent, "
                    "or job"
                ),
            )
        chat_id = str(target.get("chat_id") or "deliver")
        return await self._publish_text(chat_id, text)

    # -- outbound -----------------------------------------------------------

    async def _publish_text(
        self, chat_id: str, content: str, *, reply_to: Optional[str] = None,
        topic: Optional[str] = None,
    ) -> Receipt:
        """Publish one reply envelope to ``publish_topic`` (or the metadata override)."""
        session = self._session
        if session is None:
            return Receipt(False, error="MQTT session is not connected", never_sent=True)
        target_topic = str(topic or self._publish_topic)
        body = json.dumps(
            outbound_envelope(target_topic, content, chat_id, reply_to),
            ensure_ascii=False,
        ).encode("utf-8")
        try:
            packet_id = await session.publish(target_topic, body, qos=1)
        except Exception as exc:  # noqa: BLE001 - surfaced to the caller as a Receipt
            return Receipt(False, error=f"MQTT publish failed: {exc}", never_sent=True)
        return Receipt(True, message_id=f"{target_topic}:{packet_id}")

    async def send(self, message: Outbound) -> Receipt:
        """Publish the reply as a JSON envelope; ``chat_id`` rides along as ``reply_to``."""
        if message.payload is not None:
            logger.warning(
                "[%s] MQTT replies carry text only; %s was not sent",
                self.name, type(message.payload).__name__)
            return Receipt(False, error="MQTT replies carry text only", permanent=True)
        metadata = message.metadata or {}
        topic = str(metadata.get("publish_topic") or self._publish_topic)
        return await self._publish_text(
            message.chat_id, message.text or "", reply_to=message.reply_to, topic=topic)

    async def get_chat_info(self, chat_id: str) -> ChatInfo:
        return ChatInfo(name=chat_id, kind="dm")


def outbound_envelope(
    topic: str, text: str, chat_id: str, reply_to: Optional[str] = None,
) -> dict[str, Any]:
    """The JSON envelope every outbound reply carries."""
    payload: dict[str, Any] = {
        "event_id": uuid.uuid4().hex,
        "occurred_at": datetime.now(UTC).isoformat(),
        "source": "eva",
        "topic": topic,
        "reply_to": chat_id,
        "text": text,
    }
    if reply_to:
        payload["in_reply_to"] = str(reply_to)
    return payload


def _cli_argv() -> list[str]:
    """How to invoke the Eva CLI from a plugin subprocess."""
    exe = shutil.which("eva") or shutil.which("hermes")
    if exe:
        return [exe]
    return [sys.executable, "-m", "hermes_cli.main"]


# --- standalone (out-of-process) sender — cron deliver=mqtt ----------------------


async def standalone_send(
    services: Services, message: Outbound, settings: PlatformSettings,
) -> Receipt:
    """Publish one reply envelope without a connected gateway transport.

    Used for cron ``deliver=mqtt`` and other out-of-process sends: connects briefly to
    the configured broker with the resolved settings/password, publishes the text to
    ``publish_topic`` (or ``message.metadata['publish_topic']``), and disconnects.
    """
    if message.payload is not None:
        return Receipt(False, error="MQTT replies carry text only", permanent=True)
    config = resolve_config(services, settings)
    if not config.url or config.url_error:
        return Receipt(
            False,
            error=f"MQTT standalone send: broker url is not configured ({config.url_error or 'empty'})",
        )
    if not validate_config(config):
        return Receipt(False, error="MQTT standalone send: invalid MQTT configuration")
    if not config.password:
        return Receipt(
            False, error="MQTT standalone send: EVA_MQTT_PASSWORD is not set")
    ssl_context = None
    server_hostname = None
    if config.tls:
        try:
            ssl_context = build_tls_context(
                insecure=config.tls_insecure,
                ca_file=config.tls_ca_file,
                cert_file=config.tls_cert_file,
                key_file=config.tls_key_file,
                key_password=config.tls_key_password or None,
            )
        except ValueError as exc:
            return Receipt(
                False, error=f"MQTT standalone send: TLS configuration: {exc}", permanent=True)
        server_hostname = config.tls_server_name or config.host
    try:
        session = await MqttSession.open(
            config.host, config.port,
            client_id=config.client_id, username=config.username, password=config.password,
            protocol=config.protocol, max_inbound_packet=config.max_packet_bytes,
            ssl_context=ssl_context, server_hostname=server_hostname,
        )
    except Exception as exc:  # noqa: BLE001 - surfaced as a Receipt
        return Receipt(
            False, error=f"MQTT standalone send: connect failed: {exc}", never_sent=True)
    try:
        topic = str((message.metadata or {}).get("publish_topic") or config.publish_topic)
        body = json.dumps(
            outbound_envelope(topic, message.text or "", message.chat_id, message.reply_to),
            ensure_ascii=False,
        ).encode("utf-8")
        packet_id = await session.publish(topic, body, qos=1)
        return Receipt(True, message_id=f"{topic}:{packet_id}")
    except Exception as exc:  # noqa: BLE001 - surfaced as a Receipt
        return Receipt(False, error=f"MQTT standalone send: publish failed: {exc}", never_sent=True)
    finally:
        await session.aclose()
