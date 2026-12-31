"""MQTT for Eva — the event bus as a first-class gateway platform.

Adapted from Jason Swindle's MIT community plugin ``hermes-mqtt`` for the Eva plugin SDK.

- One authenticated broker connection with the bundled standard-library MQTT 3.1.1/5.0
  client (``.mqtt_client`` + ``.mqtt_codec``; TCP or TLS, optional private CA and mTLS,
  QoS 0–1, keepalive, reconnect).
- Per-topic routing (``deliver``, ``agent``, ``job``, ``drop``) from the plugin settings
  with burst coalescing for ``agent``/``job``.
- JSON replies published to ``publish_topic`` (default ``eva/out``), deliberately
  outside the consumed namespace.

Eva's plugin SDK has no ``trusted_inbound`` flag, so inbound turns are gated by the
gateway sender allowlist ``EVA_MQTT_ALLOWED_USERS`` (set it to ``mqtt``) — the broker
ACL remains the real trust boundary, and any publisher the broker admits can start a
turn for topics routed to ``agent``. See the README for the full disclosure.
"""

from __future__ import annotations

from hermes_sdk import Plugin, Services
from hermes_sdk.platform import Platform, PlatformDashboard, PlatformSettings, PlatformTraits

from . import adapter as _adapter
from .adapter import MqttAdapter, standalone_send

plugin = Plugin()

PLATFORM_NAME = "mqtt"


def _available(services: Services) -> bool:
    """The MQTT client is standard library only — always available."""
    return True


def _configured(services: Services, settings: PlatformSettings) -> bool:
    """Set up once a valid broker url is configured and a password is available."""
    return _adapter.is_configured(services, settings)


def _seed(services: Services) -> dict[str, object]:
    """Seed ``platforms.mqtt.extra`` from environment variables for env-only setups."""
    return _adapter.seed_env(services) or {}


def _create(services: Services, settings: PlatformSettings) -> MqttAdapter:
    """Build one transport for one gateway connection."""
    return MqttAdapter(services, settings)


def _parse_target(target_ref: str) -> tuple[str, str | None] | None:
    """A typed delivery target is the chat id carried in the reply's ``reply_to``."""
    return _adapter._parse_send_target(target_ref)


plugin.platform(
    Platform(
        name=PLATFORM_NAME,
        label="MQTT",
        available=_available,
        create=_create,
        configured=_configured,
        seed=_seed,
        home_channel_env=_adapter.ENV_HOME_CHANNEL,
        allowed_users_env=_adapter.ENV_ALLOWED_USERS,
        allowlist_suppresses_pairing=True,
        standalone_send=standalone_send,
        parse_target=_parse_target,
        required_env=("EVA_MQTT_URL", "EVA_MQTT_PASSWORD"),
        shared_env_prefixes=("EVA_MQTT_", "MQTT_"),
        traits=PlatformTraits(
            max_message_length=_adapter.MAX_MESSAGE_LENGTH,
            splits_long_messages=True,
            supports_message_editing=False,
            supports_code_blocks=False,
            emoji="📡",
            pii_safe=True,
            platform_hint=_adapter.PLATFORM_HINT,
        ),
        dashboard=PlatformDashboard(
            label="MQTT",
            description=_adapter.DASHBOARD_DESCRIPTION,
            docs_url="https://github.com/AkitaLabsInc/eva-market/tree/main/plugins/mqtt#readme",
            env_vars=(
                "EVA_MQTT_URL",
                "EVA_MQTT_USER",
                "EVA_MQTT_PASSWORD",
                "MQTT_SUBSCRIBE",
                "MQTT_PUBLISH_TOPIC",
                "EVA_MQTT_ALLOWED_USERS",
            ),
        ),
    )
)

__all__ = [
    "MqttAdapter",
    "PLATFORM_NAME",
    "plugin",
    "standalone_send",
]
