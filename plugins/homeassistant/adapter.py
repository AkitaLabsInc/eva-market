"""Home Assistant transport for Eva: WebSocket ``state_changed`` events in, persistent notifications out.

Implements the SDK ``PlatformAdapter`` interface. Eva builds one adapter per gateway connection with
``create(services, settings)`` and calls ``connect(dispatch, report_failure=..., ...)``:

- ``connect`` opens Home Assistant's WebSocket API (aiohttp; the SDK HTTP service is request/response
  only), authenticates with ``HASS_TOKEN``, subscribes to ``state_changed`` and forwards matching
  events into the gateway through ``dispatch(Inbound(...))``. It reconnects on its own with backoff
  and reports ``retrying`` / ``connected`` while it does.
- ``send`` posts the reply as a Home Assistant persistent notification over the REST API.
- ``standalone_send`` (for cron ``deliver=homeassistant`` and other out-of-process sends) calls the
  notify service the target names (``notify.<target>``, falling back to ``notify.notify``).

Event filtering, per-entity cooldowns, transient-state handling and message wording are unchanged
from the retired Hermes plugin. The old plugin's cross-platform ``deliver`` / ``deliver_mode:
session`` routing used private gateway internals (another platform's adapter, session store and
``admit_internal_event``) that the SDK does not expose, so those keys are ignored with a warning.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import uuid
from collections.abc import Mapping
from inspect import isawaitable
from typing import Any, Optional

from hermes_sdk import HttpError, Services
from hermes_sdk.platform import ChatInfo, Inbound, Outbound, PlatformSettings, Receipt

from .api import (
    DEFAULT_HA_URL,
    api_request,
    auth_headers,
    refusal_message,
    trust_env,
    url_scheme_problem,
)

try:
    import aiohttp
except ImportError:  # pragma: no cover - install_hint tells the user to install the dependency
    aiohttp = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

# Title of the persistent notification outbound replies are posted as.
NOTIFICATION_TITLE = "Eva"
# A notify service name (``notify.<name>``): the form cron delivery targets take.
_NOTIFY_SERVICE = re.compile(r"[a-z0-9_]+")

# Bound the HA handshake and teardown waits so a wedged socket cannot stall a gateway shutdown.
_HANDSHAKE_TIMEOUT = 30.0
_DRAIN_TIMEOUT = 5.0

# ``platforms.homeassistant.*`` keys that selected the retired plugin's cross-platform delivery.
# The SDK has no seam for another platform's adapter or another chat's session, so they are
# reported once instead of silently ignored.
_DELIVERY_KEYS = ("deliver", "default_deliver", "deliver_mode", "deliver_chat_id", "deliver_thread_id")

# domain -> description template; see ``_format_state_change`` for the fields.
_TURNED = "[Home Assistant] {name}: turned {on_off}"
_DOMAIN_TEMPLATES = {
    "climate": (
        "[Home Assistant] {name}: HVAC mode changed from "
        "'{old}' to '{new}' (current: {temp}, target: {target})"
    ),
    "sensor": "[Home Assistant] {name}: changed from {old}{old_unit} to {new}{unit}",
    "binary_sensor": "[Home Assistant] {name}: {new_trig} (was {old_trig})",
    "light": _TURNED,
    "switch": _TURNED,
    "fan": _TURNED,
    "alarm_control_panel": "[Home Assistant] {name}: alarm state changed from '{old}' to '{new}'",
}
_DEFAULT_TEMPLATE = "[Home Assistant] {name} ({entity_id}): changed from '{old}' to '{new}'"
_TRIGGERED = ("cleared", "triggered")  # binary_sensor wording, indexed by ``state == "on"``

_TRANSIENT_STATES = ("unknown", "unavailable")  # no reading, rather than a state of the device

_NOT_A_CHANGE: dict[str, Any] = {}


def aiohttp_available() -> bool:
    """Whether the WebSocket dependency is importable (the platform's ``available`` check)."""
    return aiohttp is not None


def _is_reading(state: Optional[dict[str, Any]]) -> bool:
    return bool(state) and state.get("state") not in _TRANSIENT_STATES


def _domain_of(entity_id: str) -> str:
    return entity_id.split(".")[0] if "." in entity_id else ""


class HomeAssistantAdapter:
    """``state_changed`` -> inbound messages, with domain/entity filtering and per-entity cooldowns."""

    MAX_MESSAGE_LENGTH = 4096
    _BACKOFF_STEPS = [5, 10, 30, 60]  # reconnect backoff (seconds)
    # WebSocket ping interval, in seconds. Home Assistant does not answer a ping
    # within half the interval on every install, so aiohttp closes the socket and
    # the adapter reconnects in a loop. Configurable per install:
    # ``platforms.homeassistant.extra.ws_heartbeat_seconds``; 0 turns it off.
    DEFAULT_WS_HEARTBEAT = 30

    def __init__(self, services: Services, settings: PlatformSettings) -> None:
        self.services = services
        self.name = "homeassistant"
        self._session: Optional["aiohttp.ClientSession"] = None
        self._ws: Optional["aiohttp.ClientWebSocketResponse"] = None
        self._listen_task: Optional[asyncio.Task] = None
        self._teardown_tasks: set[asyncio.Task] = set()
        self._msg_id: int = 0
        self._connected = False
        self._dispatch = None
        self._report_status_cb = None
        extra: Mapping[str, Any] = settings.extra or {}

        # URL and token: the platform's own settings first, then HASS_URL / HASS_TOKEN.
        self._hass_url: str = str(
            extra.get("url") or services.secrets.get("HASS_URL") or DEFAULT_HA_URL
        ).strip().rstrip("/")
        self._hass_token: str = str(
            settings.token or services.secrets.get("HASS_TOKEN") or ""
        ).strip()

        # Event filtering
        self._watch_domains: set[str] = set()
        self._watch_entities: set[str] = set()
        self._ignore_entities: set[str] = set(extra.get("ignore_entities") or [])
        self._watch_all: bool = self._read_watch_all(extra.get("watch_all", False))
        self._cooldown_seconds: int = self._read_cooldown(extra.get("cooldown_seconds"))
        self._ws_heartbeat: Optional[float] = self._read_heartbeat(extra.get("ws_heartbeat_seconds"))
        # A stable ID updates one HA notification instead of accumulating routine replies.
        # An explicit empty value preserves HA's default create-a-new behavior.
        self._notification_id: str = str(extra.get("notification_id", "eva_agent"))
        self._last_event_time: dict[str, float] = {}  # entity_id -> last event ts
        self._last_reading: dict[str, dict[str, Any]] = {}  # entity_id -> last state that was a reading
        # Going offline / coming back alerts unless turned off; per entity_id or domain, else top level.
        self._default_report_unavailable: bool = extra.get("report_unavailable") is not False
        self._unavailable_overrides: dict[str, bool] = {}
        self._ignored_delivery_keys = self._find_delivery_keys(extra)

        for entry in (extra.get("watch_entities") or []):
            self._add_watch_entry(entry, self._watch_entities, "watch_entities")
        for entry in (extra.get("watch_domains") or []):
            self._add_watch_entry(entry, self._watch_domains, "watch_domains")

    # -- Settings parsing ---------------------------------------------------

    def _add_watch_entry(self, entry: Any, target: set[str], label: str) -> None:
        """Add one ``watch_entities`` / ``watch_domains`` entry (a name or ``{name: {...}}``).

        ``PlatformSettings.extra`` hands nested mappings over as read-only ``Mapping`` objects and
        lists as tuples, so every check here is on ``Mapping``/``str``, never ``dict``/``list``.
        """
        if isinstance(entry, str):
            target.add(entry)
            return
        if not isinstance(entry, Mapping) or len(entry) != 1:
            logger.warning("[%s] Malformed %s entry: %s, skipping", self.name, label, entry)
            return
        name, cfg = next(iter(entry.items()))
        if not isinstance(name, str):
            logger.warning("[%s] Malformed %s entry (non-string key): %s, skipping", self.name, label, entry)
            return
        target.add(name)
        if not isinstance(cfg, Mapping):
            logger.warning(
                "[%s] Malformed %s entry (config not a mapping): %s, ignoring it",
                self.name, label, entry)
            return
        if isinstance(cfg.get("report_unavailable"), bool):
            self._unavailable_overrides[name] = cfg["report_unavailable"]

    @staticmethod
    def _find_delivery_keys(extra: Mapping[str, Any]) -> list[str]:
        """Cross-platform delivery keys present in the settings (ignored by this SDK transport)."""
        found = [key for key in _DELIVERY_KEYS if key in extra]
        for group in ("watch_entities", "watch_domains"):
            for entry in extra.get(group) or []:
                if isinstance(entry, Mapping):
                    for cfg in entry.values():
                        if isinstance(cfg, Mapping):
                            found.extend(key for key in _DELIVERY_KEYS if key in cfg)
        return sorted(set(found))

    @staticmethod
    def _read_watch_all(raw: Any) -> bool:
        """Parse watch_all safely so quoted false values fail closed."""
        if isinstance(raw, bool):
            return raw
        if isinstance(raw, int):
            return raw != 0
        if isinstance(raw, str):
            return raw.strip().lower() in ("1", "true", "yes", "on")
        return False

    @staticmethod
    def _read_cooldown(raw: Any) -> int:
        """The per-entity cooldown window in seconds.

        A non-numeric setting falls back to the 30s default for the same reason the
        heartbeat does: a bad config value must not stop the platform from starting.
        A negative window would defeat the filter, so it clamps to no delay.
        """
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            return 30
        try:
            return max(0, int(float(raw)))
        except (TypeError, ValueError, OverflowError):  # OverflowError: YAML .inf
            return 30

    @classmethod
    def _read_heartbeat(cls, raw: Any) -> Optional[float]:
        """The configured ping interval, or None when the heartbeat is off.

        0 (or an empty setting) disables the ping. A non-numeric setting falls
        back to the default rather than failing the connection.
        """
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            return float(cls.DEFAULT_WS_HEARTBEAT)
        try:
            value = float(raw)
        except (TypeError, ValueError):
            return float(cls.DEFAULT_WS_HEARTBEAT)
        return value if value > 0 else None

    def _next_id(self) -> int:
        self._msg_id += 1
        return self._msg_id

    @staticmethod
    def _new_session(use_proxy_env: bool = False) -> "aiohttp.ClientSession":
        return aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=30), trust_env=use_proxy_env)

    def _report_status(self, status: str, reason: Optional[str] = None) -> None:
        """Tell the gateway the connection is retrying or connected again (best effort)."""
        callback = self._report_status_cb
        if callback is None:
            return
        try:
            outcome = callback(status, reason)
        except Exception as e:  # health: allow BLE001 -- status is informational
            logger.debug("[%s] report_status failed: %s", self.name, e)
            return
        if isawaitable(outcome):
            try:
                asyncio.get_running_loop().create_task(self._await_status(outcome))
            except RuntimeError:
                pass

    async def _await_status(self, outcome: Any) -> None:
        try:
            await outcome
        except Exception as e:  # health: allow BLE001 -- status is informational
            logger.debug("[%s] report_status failed: %s", self.name, e)

    # -- Connection lifecycle -----------------------------------------------

    async def connect(
        self, dispatch, *, report_failure, is_reconnect: bool = False, report_status=None,
    ) -> bool:
        """Connect to the HA WebSocket API, subscribe to ``state_changed`` and start listening."""
        self._dispatch = dispatch
        self._report_status_cb = report_status
        if aiohttp is None:
            logger.warning("[%s] aiohttp is not installed. Run: pip install aiohttp", self.name)
            return False
        if not self._hass_token:
            logger.warning("[%s] No HASS_TOKEN configured", self.name)
            return False
        if problem := url_scheme_problem(self._hass_url):
            logger.error("[%s] %s", self.name, problem)
            # Not retryable: only a config edit fixes it, so reconnecting would fail the same way forever.
            await report_failure(problem, retryable=False)
            return False
        refusal = self.services.policy.check_fetch(self._hass_url)
        if refusal is not None:
            message = refusal_message(refusal)
            logger.error("[%s] %s", self.name, message)
            # Retryable: a DNS failure at boot or a policy toggle should not need a gateway restart.
            await report_failure(message, retryable=True)
            return False
        if self._ignored_delivery_keys:
            logger.warning(
                "[%s] %s is not supported by this Eva plugin: cross-platform delivery and session "
                "injection are not part of the plugin SDK. State changes are delivered as Home "
                "Assistant notifications instead.",
                self.name, ", ".join(self._ignored_delivery_keys),
            )
        try:
            if not await self._ws_connect():
                return False
            if not (self._watch_domains or self._watch_entities or self._watch_all):
                logger.warning(
                    "[%s] No watch_domains, watch_entities, or watch_all configured. "
                    "All state_changed events will be dropped. Configure filters in "
                    "platforms.homeassistant.extra to receive events.",
                    self.name)
            else:
                self._remember_current_states()
            self._connected = True
            self._listen_task = asyncio.create_task(self._listen_loop())
            logger.info("[%s] Connected to %s", self.name, self._hass_url)
            return True
        except Exception as e:  # health: allow BLE001 -- a failed connect is reported as False
            logger.error("[%s] Failed to connect: %s", self.name, e)
            return False

    async def _ws_connect(self) -> bool:
        """Open the WebSocket, authenticate, and subscribe to ``state_changed``."""
        ws_url = self._hass_url.replace("https://", "wss://").replace("http://", "ws://")
        session = self._new_session(trust_env(self.services))
        ws = None

        async def _handshake(socket):
            msg = await asyncio.wait_for(socket.receive_json(), timeout=_HANDSHAKE_TIMEOUT)
            if msg.get("type") != "auth_required":
                return "Expected auth_required, got: %s", msg.get("type")
            await asyncio.wait_for(
                socket.send_json({"type": "auth", "access_token": self._hass_token}),
                timeout=_HANDSHAKE_TIMEOUT)
            msg = await asyncio.wait_for(socket.receive_json(), timeout=_HANDSHAKE_TIMEOUT)
            if msg.get("type") != "auth_ok":
                return "Auth failed: %s", msg.get("message") or msg.get("type")
            await asyncio.wait_for(
                socket.send_json({
                    "id": self._next_id(),
                    "type": "subscribe_events",
                    "event_type": "state_changed",
                }),
                timeout=_HANDSHAKE_TIMEOUT)
            msg = await asyncio.wait_for(socket.receive_json(), timeout=_HANDSHAKE_TIMEOUT)
            if not msg.get("success"):
                return "Failed to subscribe to events: %s", msg.get("error")
            return None

        try:
            ws = await asyncio.wait_for(
                session.ws_connect(
                    f"{ws_url}/api/websocket", heartbeat=self._ws_heartbeat, timeout=30),
                timeout=_HANDSHAKE_TIMEOUT)
        except BaseException:
            # Connect failures keep propagating; only the local session is closed
            # first so it cannot leak.
            await self._close_connection(None, session)
            raise
        try:
            failure = await _handshake(ws)
        except asyncio.CancelledError:
            await self._close_connection(ws, session)
            raise
        except asyncio.TimeoutError:
            logger.error(
                "[%s] HA WebSocket handshake timed out after %.0fs", self.name, _HANDSHAKE_TIMEOUT)
            await self._close_connection(ws, session)
            return False
        except Exception as e:  # health: allow BLE001 -- a failed handshake tears the connection down
            logger.error("[%s] HA WebSocket handshake failed: %s", self.name, e)
            await self._close_connection(ws, session)
            return False

        if failure is not None:
            logger.error(failure[0], failure[1])
            await self._close_connection(ws, session)
            return False

        self._session = session
        self._ws = ws
        return True

    @staticmethod
    async def _close(obj) -> None:
        if obj is None or getattr(obj, "closed", False):
            return
        try:
            await asyncio.wait_for(obj.close(), timeout=_DRAIN_TIMEOUT)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # health: allow BLE001 -- closing a dead socket must not raise
            logger.debug("Home Assistant close failed (non-fatal): %s", e)

    def _track_teardown(self, coro: Any) -> "asyncio.Task":
        task = asyncio.create_task(coro)
        self._teardown_tasks.add(task)
        task.add_done_callback(self._teardown_tasks.discard)
        return task

    async def _close_connection(self, ws, session) -> None:
        if ws is None and session is None:
            return

        async def _close_both() -> None:
            await self._close(ws)
            await self._close(session)

        await asyncio.shield(self._track_teardown(_close_both()))

    async def _cancel_task_bounded(self, task: Optional["asyncio.Task"], label: str) -> None:
        if task is None:
            return
        task.cancel()
        done, pending = await asyncio.wait({task}, timeout=_DRAIN_TIMEOUT)
        if pending:
            logger.error(
                "[%s] %s did not exit within %.0fs of cancellation; abandoning it",
                self.name, label, _DRAIN_TIMEOUT)
            return
        for finished in done:
            try:
                finished.result()
            except asyncio.CancelledError:
                pass
            except Exception as e:  # health: allow BLE001 -- a cancelled listener's error is logged
                logger.debug("[%s] %s raised on cancel (non-fatal): %s", self.name, label, e)

    async def _cleanup_ws(self) -> None:
        ws, self._ws = self._ws, None
        session, self._session = self._session, None
        await self._close_connection(ws, session)

    async def disconnect(self) -> None:
        self._connected = False
        listen_task, self._listen_task = self._listen_task, None
        await self._cancel_task_bounded(listen_task, "listen task")
        await self._cleanup_ws()
        for task in list(self._teardown_tasks):
            await self._cancel_task_bounded(task, "teardown task")
        logger.info("[%s] Disconnected", self.name)

    # -- Event listener -----------------------------------------------------

    async def _listen_loop(self) -> None:
        """Main event loop with automatic reconnection."""
        backoff_idx = 0
        while self._connected:
            try:
                await self._read_events()
            except asyncio.CancelledError:
                return
            except Exception as e:  # health: allow BLE001 -- the loop reconnects after any socket error
                logger.warning("[%s] WebSocket error: %s", self.name, e)
            if not self._connected:
                return
            self._report_status(
                "retrying", f"Home Assistant WebSocket disconnected; reconnecting ({self._close_reason()}).")
            delay = self._BACKOFF_STEPS[min(backoff_idx, len(self._BACKOFF_STEPS) - 1)]
            logger.info("[%s] Reconnecting in %ds...", self.name, delay)
            await asyncio.sleep(delay)
            if not self._connected:
                return
            backoff_idx += 1
            try:
                await self._cleanup_ws()
                if not self._connected:
                    return
                if await self._ws_connect():
                    if not self._connected:
                        await self._cleanup_ws()
                        return
                    self._report_status("connected")
                    backoff_idx = 0
                    logger.info("[%s] Reconnected", self.name)
            except Exception as e:  # health: allow BLE001 -- the next pass retries with a longer backoff
                logger.warning("[%s] Reconnection failed: %s", self.name, e)

    async def _read_events(self) -> None:
        """Read events from WebSocket until disconnected."""
        ws = self._ws
        if ws is None or ws.closed:
            return
        async for ws_msg in ws:
            if ws_msg.type in {aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR}:
                # Name the reason before reconnecting: the close code and the
                # exception explain a dropped socket, while a bare "Reconnecting
                # in 5s..." leaves the gateway log silent about the cause.
                logger.warning("[%s] WebSocket closed: %s", self.name, self._close_reason())
                break
            if ws_msg.type != aiohttp.WSMsgType.TEXT:
                continue
            try:
                data = json.loads(ws_msg.data)
            except json.JSONDecodeError:
                logger.debug("Invalid JSON from HA WS: %s", str(ws_msg.data)[:200])
                continue
            if data.get("type") == "event":
                await self._handle_ha_event(data.get("event", {}))

    def _close_reason(self) -> str:
        """A one-line description of why the WebSocket ended."""
        ws = self._ws
        if ws is None:
            return "no socket"
        parts = []
        close_code = getattr(ws, "close_code", None)
        if close_code:
            parts.append(f"code {close_code}")
        exception = None
        try:
            exception = ws.exception()
        except Exception as exc:  # pragma: no cover - defensive: a broken socket must not raise here
            exception = exc
        if exception is not None:
            parts.append(f"{type(exception).__name__}: {exception}")
        return ", ".join(parts) if parts else "no reason reported"

    def _passes_filters(self, entity_id: str) -> bool:
        """Closed by default: requires watch_domains, watch_entities, or watch_all."""
        if entity_id in self._ignore_entities:
            return False
        if self._watch_all:
            return True
        if self._watch_domains or self._watch_entities:
            return _domain_of(entity_id) in self._watch_domains or entity_id in self._watch_entities
        return False

    def _reports_unavailable(self, entity_id: str) -> bool:
        """Whether going offline and coming back are events for this entity (entry, domain, top level)."""
        for key in (entity_id, _domain_of(entity_id)):
            if key in self._unavailable_overrides:
                return self._unavailable_overrides[key]
        return self._default_report_unavailable

    def _remember_current_states(self) -> None:
        """Read the watched entities once, so a Home Assistant restart that announces them all again
        has something to compare with. Without it they are compared from their first event on."""
        try:
            states = api_request(
                self.services, "GET", "/api/states", url=self._hass_url,
                token=self._hass_token, timeout=10)
            for state in states or []:
                if isinstance(state, dict) and self._passes_filters(state.get("entity_id", "")) and _is_reading(state):
                    self._last_reading.setdefault(state["entity_id"], state)
        except Exception as e:  # health: allow BLE001 -- a missing baseline degrades, never blocks connect
            logger.debug("[%s] Could not read the current states (non-fatal): %s", self.name, e)

    def _previous_state(
        self, entity_id: str, old: Optional[dict[str, Any]], new: Optional[dict[str, Any]],
    ) -> Any:
        """The state *new* has to be compared with, or ``_NOT_A_CHANGE``.

        An integration reload or a Home Assistant restart takes entities through ``unavailable`` /
        ``unknown``, or announces them again with no old state. The device did not change then, so
        the reading from before the gap is what counts: the same value afterwards is no event, and a
        different one is reported against it.
        """
        before = self._last_reading.get(entity_id)
        if _is_reading(old):
            before = self._last_reading[entity_id] = old
        if _is_reading(new):
            self._last_reading[entity_id] = new
        if self._reports_unavailable(entity_id):
            return old or before
        if new and not _is_reading(new):
            return _NOT_A_CHANGE
        if before is None and (old or {}).get("state") == "unavailable":
            return _NOT_A_CHANGE  # offline since before Eva started: nothing to compare with
        return before or old

    async def _handle_ha_event(self, event: dict[str, Any]) -> None:
        """Process a state_changed event from Home Assistant."""
        event_data = event.get("data", {})
        entity_id: str = event_data.get("entity_id", "")
        if not entity_id or not self._passes_filters(entity_id):
            return
        if (entity_id.startswith("zone.") and not event_data.get("old_state")
                and (event_data.get("new_state") or {}).get("state") == "0"):
            return  # HA creating the zone (every zone, on each HA start), not someone leaving it
        old_state = self._previous_state(entity_id, event_data.get("old_state"), event_data.get("new_state"))
        if old_state is _NOT_A_CHANGE:
            return
        now = time.time()
        if (now - self._last_event_time.get(entity_id, 0)) < self._cooldown_seconds:
            return
        message = self._format_state_change(entity_id, old_state, event_data.get("new_state", {}))
        if not message:
            return
        self._last_event_time[entity_id] = now
        dispatch = self._dispatch
        if dispatch is None:
            logger.debug("[%s] Event for %s dropped: no gateway connection", self.name, entity_id)
            return
        try:
            await dispatch(self.event_message(entity_id, message, event, now))
        except RuntimeError as e:
            # The gateway closed this connection; the listener task ends on its next check.
            logger.debug("[%s] Event for %s dropped: %s", self.name, entity_id, e)

    @staticmethod
    def event_message(entity_id: str, message: str, event: dict[str, Any], now: float) -> Inbound:
        """The inbound message one state change becomes."""
        return Inbound(
            chat_id="ha_events",
            user_id="homeassistant",
            text=message,
            # time_fired (microsecond ISO) keeps two changes within one second distinct;
            # an event without it falls back to the receive time rather than crashing the listener.
            message_id=f"ha_{entity_id}_{event.get('time_fired') or f'{now:.6f}'}",
            chat_type="channel",
            chat_name="Home Assistant Events",
            user_name="Home Assistant",
        )

    @staticmethod
    def _format_state_change(
        entity_id: str, old_state: dict[str, Any], new_state: dict[str, Any],
    ) -> Optional[str]:
        """Convert a state_changed event into a human-readable description."""
        if not new_state:
            return None
        old_val = old_state.get("state", "unknown") if old_state else "unknown"
        new_val = new_state.get("state", "unknown")
        attrs = new_state.get("attributes", {})
        domain = _domain_of(entity_id)
        if old_val == new_val:
            # Only setpoint changes are actionable attribute-only climate events; the measured
            # current_temperature drifts constantly and would wake the agent on every reading.
            # Ignore unrelated attribute changes.
            if domain == "climate" and new_val not in {"unknown", "unavailable"}:
                old_attrs = (old_state or {}).get("attributes", {})
                changes = [
                    f"{key}: {old_attrs.get(key, '?')} -> {attrs.get(key, '?')}"
                    for key in ("temperature", "target_temp_low", "target_temp_high")
                    if old_attrs.get(key) != attrs.get(key)
                ]
                if changes:
                    return (f"[Home Assistant] {attrs.get('friendly_name', entity_id)}: "
                            f"temperature changed ({'; '.join(changes)}; HVAC mode: '{new_val}')")
            return None
        template = _DOMAIN_TEMPLATES.get(domain, _DEFAULT_TEMPLATE)
        if domain in {"switch", "light", "fan", "binary_sensor"} and (
                old_val not in {"on", "off"} or new_val not in {"on", "off"}):
            template = _DEFAULT_TEMPLATE
        unit = attrs.get("unit_of_measurement", "")
        old_unit = ((old_state or {}).get("attributes") or {}).get("unit_of_measurement", unit)
        return template.format(
            name=attrs.get("friendly_name", entity_id), entity_id=entity_id, old=old_val, new=new_val,
            temp=attrs.get("current_temperature", "?"), target=attrs.get("temperature", "?"),
            old_unit=old_unit, unit=unit, on_off="on" if new_val == "on" else "off",
            new_trig=_TRIGGERED[new_val == "on"], old_trig=_TRIGGERED[old_val == "on"])

    # -- Outbound messaging -------------------------------------------------

    async def send(self, message: Outbound) -> Receipt:
        """Post the reply as a Home Assistant persistent notification."""
        if message.payload is not None:
            logger.warning(
                "[%s] Home Assistant notifications carry text only; %s was not sent",
                self.name, type(message.payload).__name__)
            return Receipt(
                False, error="Home Assistant notifications carry text only", permanent=True)
        return self._send_notification(message.text or "")

    def _send_notification(self, content: str) -> Receipt:
        """Send a notification via HA REST API (persistent_notification.create).

        REST rather than the WebSocket, to avoid racing the listener loop that
        reads from the same WS connection.
        """
        url = f"{self._hass_url}/api/services/persistent_notification/create"
        payload: dict[str, Any] = {
            "title": NOTIFICATION_TITLE,
            "message": content[:self.MAX_MESSAGE_LENGTH],
        }
        if self._notification_id:
            payload["notification_id"] = self._notification_id
        try:
            response = self.services.http.request(
                "POST", url, headers=auth_headers(self._hass_token), json=payload, timeout=10)
        except HttpError as e:
            return Receipt(False, error=refusal_message(str(e)))
        except Exception as e:  # health: allow BLE001 -- a send failure is a receipt, not a raise
            return Receipt(False, error=str(e))
        if response.status < 300:
            return Receipt(True, message_id=uuid.uuid4().hex[:12])
        try:
            detail = response.text.strip()[:200]
        except Exception:  # health: allow BLE001 -- an undecodable error body must not hide the status
            detail = ""
        return Receipt(False, error=f"HTTP {response.status}: {detail}" if detail else f"HTTP {response.status}")

    async def get_chat_info(self, chat_id: str) -> ChatInfo:
        return ChatInfo(name="Home Assistant Events", kind="channel")


# -- Standalone (out-of-process) sender — cron deliver=homeassistant ---------


def standalone_send(services: Services, message: Outbound, settings: PlatformSettings) -> Receipt:
    """Send through the HA notify service the target names, without a connected transport.

    The target (``HASS_HOME_CHANNEL`` or ``deliver=homeassistant:<target>``) is a notify service name such
    as ``mobile_app_my_phone``, so the call is ``notify.<target>``. Home Assistant documents ``notify.notify``
    as "the first notify action it can find" and answers it with a 500 when given a ``target`` it does not
    own; that grouped call is kept only for a target HA has no service for (400) and for an empty target.

    Token: ``settings.token`` then ``HASS_TOKEN``; URL: ``settings.extra["url"]`` then ``HASS_URL``.
    ``thread_id``, ``media_files`` and ``force_document`` have no Home Assistant equivalent and are ignored.
    """
    extra = settings.extra or {}
    hass_url = str(extra.get("url") or services.secrets.get("HASS_URL") or "").strip().rstrip("/")
    token = str(settings.token or services.secrets.get("HASS_TOKEN") or "").strip()
    if not hass_url or not token:
        return Receipt(False, error="Home Assistant standalone send: HASS_URL and HASS_TOKEN must both be set")
    if problem := url_scheme_problem(hass_url):
        return Receipt(False, error=f"Home Assistant standalone send: {problem}")
    chat_id = (message.chat_id or "").strip()
    text = message.text or ""
    calls = [(f"{hass_url}/api/services/notify/notify", {"message": text, "target": chat_id})]
    service = chat_id.removeprefix("notify.")
    if _NOTIFY_SERVICE.fullmatch(service):
        calls.insert(0, (f"{hass_url}/api/services/notify/{service}", {"message": text}))
    for index, (url, payload) in enumerate(calls):
        try:
            response = services.http.request(
                "POST", url, headers=auth_headers(token), json=payload, timeout=30)
        except HttpError as e:
            return Receipt(False, error=f"Home Assistant send failed: {refusal_message(str(e))}")
        if response.status in (200, 201):
            return Receipt(True, message_id=f"notify:{service or 'notify'}")
        try:
            detail = response.text.strip()[:200]
        except Exception:  # health: allow BLE001 -- an undecodable error body must not hide the status
            detail = ""
        error = f"Home Assistant API error ({response.status}) from {url.removeprefix(hass_url)}: {detail}"
        # Only "no such service" falls through to the grouped call; any other failure is final.
        if response.status != 400 or index == len(calls) - 1:
            return Receipt(False, error=error)
    return Receipt(False, error="Home Assistant send failed")
