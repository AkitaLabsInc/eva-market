"""Home Assistant for Eva — gateway platform + smart-home tools.

Formerly built into Hermes Agent core and then the retired Hermes official plugin. Everything a
migrated install relies on keeps its name: platform name ``homeassistant``, toolset ``homeassistant``,
tools ``ha_list_entities`` / ``ha_get_state`` / ``ha_list_services`` / ``ha_call_service``, env vars
``HASS_TOKEN`` / ``HASS_URL`` / ``HASS_HOME_CHANNEL`` (and the opt-in entity filters) and the
``platforms.homeassistant`` config section.

- The platform transport (``.adapter``) subscribes to Home Assistant's WebSocket event bus and
  forwards ``state_changed`` events (with per-entity cooldowns and domain/entity filtering) into the
  gateway; replies are posted as Home Assistant persistent notifications, and cron
  ``deliver=homeassistant`` goes through the target's ``notify.<target>`` service.
- The toolset (``.tools``) reads and controls entities over the REST API through
  ``services.http.request``.
"""

from __future__ import annotations

from typing import Any

from hermes_sdk import Plugin, Services, ToolCall, ToolParams
from hermes_sdk.platform import Platform, PlatformDashboard, PlatformSettings, PlatformTraits
from pydantic import Field

from . import adapter as _adapter
from . import tools as _tools
from .adapter import HomeAssistantAdapter, standalone_send

plugin = Plugin()

PLATFORM_NAME = "homeassistant"
TOOLSET = _tools.TOOLSET


# ── model inputs (the retired tool JSON schemas as strict grouped parameters) ──


class ListEntitiesParams(ToolParams, extra="ignore"):
    domain: str | None = Field(
        default=None,
        description=(
            "Entity domain to filter by (e.g. 'light', 'switch', 'climate', 'sensor', "
            "'binary_sensor', 'cover', 'fan', 'media_player'). The cheapest filter; combine "
            "with area or name for a targeted query. Omit to list all entities."
        ),
    )
    area: str | None = Field(
        default=None,
        description=(
            "Area/room name to filter by (e.g. 'living room', 'kitchen'). Use this, not name, for "
            "any request about a room. Resolved against the Home Assistant area registry, so an "
            "entity is matched even when its name does not mention the room; falls back to "
            "matching friendly names when the registry is unreachable. Omit to list all."
        ),
    )
    name: str | None = Field(
        default=None,
        description=(
            "Substring to match against entity friendly names and entity_ids (e.g. 'thermostat', "
            "'temperature'). Useful when you don't know the domain. Not for rooms: use area, "
            "because names rarely mention the room."
        ),
    )
    entity_ids: list[str] | str | None = Field(
        default=None,
        description=(
            "Exact list of entity_ids to fetch (e.g. ['climate.office', 'sensor.office_temp']). "
            "Returns just these entities, ignoring the domain/area/name filters."
        ),
    )
    max: int | str | None = Field(
        default=None,
        description=(
            "Maximum number of entities to return for this call. Overrides any operator-configured "
            "cap (HASS_MAX_ENTITIES) for this one call; set higher if you genuinely need a larger "
            "batch and the query is already well filtered."
        ),
    )


class GetStateParams(ToolParams, extra="ignore"):
    entity_id: str = Field(
        description=(
            "The entity ID to query (e.g. 'light.living_room', 'climate.thermostat', "
            "'sensor.temperature')."
        ),
    )


class ListServicesParams(ToolParams, extra="ignore"):
    domain: str | None = Field(
        default=None,
        description="Filter by domain (e.g. 'light', 'climate', 'switch'). Omit to list services for all domains.",
    )


class CallServiceParams(ToolParams, extra="ignore"):
    domain: str = Field(
        description=(
            "Service domain (e.g. 'light', 'switch', 'climate', 'cover', 'media_player', 'fan', "
            "'scene', 'script')."
        ),
    )
    service: str = Field(
        description=(
            "Service name (e.g. 'turn_on', 'turn_off', 'toggle', 'set_temperature', "
            "'set_hvac_mode', 'open_cover', 'close_cover', 'set_volume_level')."
        ),
    )
    entity_id: str | None = Field(
        default=None,
        description="Target entity ID (e.g. 'light.living_room'). Some services (like scene.turn_on) may not need this.",
    )
    data: dict[str, Any] | str | None = Field(
        default=None,
        description=(
            "Additional service data. Prefer a plain object: "
            '{"brightness": 255, "color_name": "blue"} for lights, '
            '{"temperature": 22, "hvac_mode": "heat"} for climate, '
            '{"volume_level": 0.5} for media players, '
            '{"media_content_id": "radar weekly", "media_content_type": "playlist"} '
            "for media_player.play_media. A JSON-encoded string of the same object is also accepted."
        ),
    )


# ── tools (toolset name kept: `homeassistant`, tool names unchanged) ──────────


@plugin.tool(
    toolset=TOOLSET, available=_tools.ha_available, requires_env=("HASS_TOKEN",), emoji="🏠",
    summary="List Home Assistant entities",
)
def ha_list_entities(ctx: ToolCall, args: ListEntitiesParams) -> object:
    """List Home Assistant entities. On a large install a bare call can return
    thousands of entities, so use the filters (domain, area, name,
    entity_ids) to keep the response small and targeted. Each entity
    includes its area and device when known (always after an area query).

    For a request about a room ("the kitchen lights"), filter by `area`,
    not `name`: a device belongs to a room by its Home Assistant area, and
    its name often does not mention the room. Take everything the area
    filter returns as part of that room, and judge what an entity is by
    the domain prefix of its entity_id (every light.* is a light), not by
    its name.

    An operator may configure a global cap (HASS_MAX_ENTITIES); when that
    or a 'max' parameter limits a result, the response is marked
    'truncated' with a note on how to narrow the query or get more.
    """
    return _tools.handle_list_entities(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(
    toolset=TOOLSET, available=_tools.ha_available, requires_env=("HASS_TOKEN",), emoji="🏠",
    summary="Read one Home Assistant entity's state",
)
def ha_get_state(ctx: ToolCall, args: GetStateParams) -> object:
    """Get the detailed state of a single Home Assistant entity, including all
    attributes (brightness, color, temperature setpoint, sensor readings, etc.).
    Home Assistant answers timestamps in UTC; the response also carries them in the
    instance's local timezone (last_changed_local, last_updated_local, and
    last_triggered_local for automations) - present those to the user instead of
    converting the UTC values by hand.
    """
    return _tools.handle_get_state(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(
    toolset=TOOLSET, available=_tools.ha_available, requires_env=("HASS_TOKEN",), emoji="🏠",
    summary="List Home Assistant services",
)
def ha_list_services(ctx: ToolCall, args: ListServicesParams) -> object:
    """List available Home Assistant services (actions) for device control.
    Shows what actions can be performed on each device type and what
    parameters they accept. Use this to discover how to control devices
    found via ha_list_entities.
    """
    return _tools.handle_list_services(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(
    toolset=TOOLSET, available=_tools.ha_available, requires_env=("HASS_TOKEN",), emoji="🏠",
    summary="Call a Home Assistant service to control a device",
)
def ha_call_service(ctx: ToolCall, args: CallServiceParams) -> object:
    """Call a Home Assistant service to control a device. Use ha_list_services
    to discover available services and their parameters for each domain.
    Never guess an entity_id: call ha_list_entities first (optionally with a
    domain filter) and use the exact ids it returns. The service domain MUST
    match the entity's own domain: a light.* entity needs light.turn_on, a
    switch.* entity needs switch.turn_on, an input_boolean.* toggle needs
    input_boolean.turn_on — calling the wrong domain affects nothing. The
    error field explains exactly what went wrong (missing entity, wrong
    domain, or a device that has not confirmed the change) — follow its suggestion.
    If the operator restricts entities, target explicit entity_ids: calls
    on restricted entities, or by area/device/label or with no target, are refused.
    """
    return _tools.handle_call_service(ctx.services, args.model_dump(exclude_none=True))


# ── platform declaration ──────────────────────────────────────────────────────


def _available(services: Services) -> bool:
    """The WebSocket transport needs aiohttp; ``install_hint`` says how to add it."""
    return _adapter.aiohttp_available()


def _configured(services: Services, settings: PlatformSettings) -> bool:
    """Home Assistant is set up once a token is saved (platform setting or HASS_TOKEN)."""
    return bool(str(settings.token or services.secrets.get("HASS_TOKEN") or "").strip())


def _seed(services: Services) -> dict[str, object]:
    """Seed ``platforms.homeassistant.extra`` and the home channel from the environment.

    ``HASS_URL`` -> ``extra["url"]``; ``HASS_HOME_CHANNEL`` -> the home channel used by cron
    ``deliver=homeassistant`` (the notify service name).
    """
    seeded: dict[str, object] = {}
    url = str(services.secrets.get("HASS_URL") or "").strip()
    if url:
        seeded["url"] = url
    home = str(services.secrets.get("HASS_HOME_CHANNEL") or "").strip()
    if home:
        seeded["home_channel"] = {"chat_id": home, "name": "Home", "thread_id": None}
    return seeded


def _create(services: Services, settings: PlatformSettings) -> HomeAssistantAdapter:
    """Build one transport for one gateway connection."""
    return HomeAssistantAdapter(services, settings)


def _parse_target(target_ref: str) -> tuple[str, str | None] | None:
    """A typed delivery target is the notify service name (``notify.<name>`` without the prefix)."""
    target = target_ref.strip()
    return (target, None) if target else None


plugin.platform(
    Platform(
        name=PLATFORM_NAME,
        label="Home Assistant",
        available=_available,
        create=_create,
        configured=_configured,
        seed=_seed,
        home_channel_env="HASS_HOME_CHANNEL",
        allowed_users_env="HASS_ALLOWED_USERS",
        allowlist_suppresses_pairing=True,
        standalone_send=standalone_send,
        parse_target=_parse_target,
        required_env=("HASS_TOKEN",),
        shared_env_prefixes=("HASS_",),
        install_hint="pip install aiohttp",
        traits=PlatformTraits(max_message_length=4096, emoji="🏠", display_tier="minimal"),
        dashboard=PlatformDashboard(
            label="Home Assistant",
            description=(
                "Forward Home Assistant state changes into Eva and post replies as "
                "persistent notifications. Also adds the ha_* smart-home tools."
            ),
            docs_url="https://github.com/AkitaLabsInc/eva-market/tree/main/plugins/homeassistant#readme",
            env_vars=("HASS_TOKEN", "HASS_URL", "HASS_HOME_CHANNEL"),
        ),
    )
)

__all__ = [
    "HomeAssistantAdapter",
    "PLATFORM_NAME",
    "TOOLSET",
    "ha_call_service",
    "ha_get_state",
    "ha_list_entities",
    "ha_list_services",
    "plugin",
]
