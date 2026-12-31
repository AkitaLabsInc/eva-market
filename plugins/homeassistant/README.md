# Home Assistant for Eva

First-party [Eva](https://github.com/AkitaLabsInc/eva) plugin for [Home Assistant](https://www.home-assistant.io/).
It gives Eva a gateway transport that forwards Home Assistant state changes to the agent, plus four
smart-home tools for reading and controlling devices over the Home Assistant REST API.

Converted from the retired Hermes official plugin (`homeassistant` 2.1.0) to Eva's plugin SDK: the
platform is an SDK `PlatformAdapter`, the tools are `@plugin.tool` declarations (same toolset and
tool names), and every REST call goes through Eva's `services.http` — the plugin never reads or
writes a token itself.

| Tool | What it does |
|---|---|
| `ha_list_entities` | List entities with `domain` / `area` / `name` / `entity_ids` / `max` filters |
| `ha_get_state` | Full state and attributes of one entity, with local-time timestamp twins |
| `ha_list_services` | Available services per domain, with their field descriptions |
| `ha_call_service` | Call a service on an entity (`light.turn_on`, `climate.set_temperature`, ...) and verify the result |

## Install

```bash
eva plugins install homeassistant --enable
```

The plugin is installed per profile: use `eva -p <profile> plugins install homeassistant --enable`
for another profile. Python dependency: `aiohttp` (the WebSocket client for the event bus), installed
with the plugin. The `homeassistant` toolset is on by default once the plugin is enabled.

## Setting up Home Assistant

1. Create a **Long-Lived Access Token** in Home Assistant (Profile → Security → Long-Lived Access
   Tokens) and save it in the profile's `.env`:

   ```bash
   HASS_TOKEN=eyJhbGciOi...
   HASS_URL=http://192.168.1.10:8123
   ```

   `HASS_URL` defaults to `http://homeassistant.local:8123`.

2. Allow private addresses. Eva's network policy refuses requests to private and local addresses by
   default, and Home Assistant almost always lives on the LAN:

   ```bash
   eva config set security.allow_private_urls true
   ```

   The plugin asks the same policy check before opening its WebSocket, so a refused address is
   reported with that instruction instead of failing quietly. Use an address this machine resolves —
   an IP such as `http://192.168.1.10:8123` or a DNS name; `.local` mDNS names are not resolvable
   everywhere.

3. Admit the event bus. Inbound state changes arrive as a synthetic sender (`homeassistant`, chat
   `ha_events`, type `channel`), and Eva's gateway allowlists apply to every inbound message. Add the
   sender to the platform's allowlist:

   ```bash
   HASS_ALLOWED_USERS=homeassistant
   ```

   (or `GATEWAY_ALLOW_ALL_USERS=true` to open the gateway globally). Without this the gateway drops
   the events and the agent never hears about them.

4. Configure what to watch (below). With nothing configured, **all** state changes are dropped.

```bash
eva gateway restart
```

## Configuration

Environment variables (all declared in `plugin.yaml`):

| Variable | Purpose |
|---|---|
| `HASS_TOKEN` | Long-Lived Access Token (required) |
| `HASS_URL` | Home Assistant base URL (default `http://homeassistant.local:8123`) |
| `HASS_HOME_CHANNEL` | Default notify target for cron `deliver=homeassistant`, e.g. `mobile_app_my_phone` |
| `HASS_ALLOWED_USERS` | Gateway allowlist for inbound events — set to `homeassistant` |
| `HASS_ENTITY_ALLOWLIST` | Comma-separated entity ids/globs the tools may list, read and control |
| `HASS_ENTITY_DENYLIST` | Comma-separated entity ids/globs always excluded (final veto) |
| `HASS_MAX_ENTITIES` | Optional cap on `ha_list_entities` results (unset = no cap) |

Event filters and transport settings go in the platform's own config section, which is where the
retired plugin kept them:

```yaml
platforms:
  homeassistant:
    enabled: true
    extra:
      watch_domains:
        - climate
        - binary_sensor
        - light:
            report_unavailable: true
      watch_entities:
        - sensor.front_door
        - lock.front_door:
            report_unavailable: false
      ignore_entities: [sensor.noisy_power_meter]
      watch_all: false
      cooldown_seconds: 30
      ws_heartbeat_seconds: 30
      notification_id: eva_agent
      report_unavailable: true
      timezone: Europe/Berlin
```

| Key | Meaning |
|---|---|
| `watch_domains` / `watch_entities` | What may produce an event. Plain strings or `{name: {...}}` entries with per-entry `report_unavailable` |
| `ignore_entities` | Entity ids never forwarded |
| `watch_all` | Forward every entity (filters not needed) |
| `cooldown_seconds` | Per-entity minimum gap between events (default 30; `0` disables) |
| `ws_heartbeat_seconds` | WebSocket ping interval (default 30; `0` turns pings off) |
| `notification_id` | Persistent notification id to update in place (default `eva_agent`; empty creates a new one each time) |
| `report_unavailable` | Whether `unavailable` / `unknown` transitions are events (default `true`) |
| `timezone` | Zone for the tools' `*_local` timestamp twins (default: the instance's `/api/config` zone) |

`platforms.homeassistant.token` also works instead of `HASS_TOKEN`, and `extra.url` instead of
`HASS_URL`; the environment wins over `config.yaml` when both are set.

## How it behaves

- The transport subscribes to Home Assistant's WebSocket API (`subscribe_events` /
  `state_changed`), authenticates with `HASS_TOKEN`, and reconnects on its own with backoff (5, 10,
  30, 60 s), reporting `retrying` / `connected` while it does. A restart or integration reload that
  takes entities through `unavailable` is compared against the last real reading rather than reported
  as a change.
- Replies to a Home Assistant event are posted as **persistent notifications**
  (`persistent_notification.create`, title `Eva`), not chat messages. Attachments and cards are not
  supported by that channel; `send` refuses them with a clear error.
- Cron and other out-of-process sends (`deliver=homeassistant`, or the home channel from
  `HASS_HOME_CHANNEL`) go to the target's notify service — `notify.<target>` — and fall back to the
  grouped `notify.notify` call when Home Assistant has no such service (HTTP 400).
- `ha_call_service` checks its target: blocked domains (`shell_command`, `command_line`,
  `python_script`, `pyscript`, `hassio`, `rest_command`) are refused, domain/service/entity ids are
  validated before any request, and the response is verified (a device that confirms slightly after
  the call returns is re-read for up to 1.5 s; a wrong-domain target or a missing entity is reported
  with the fix in the error text).
- With `HASS_ENTITY_ALLOWLIST` / `HASS_ENTITY_DENYLIST` set, `ha_call_service` only accepts explicit
  entity ids that pass the lists: `entity_id: all`, area/device/floor/label targets, broadcast flags
  and calls that name no entity (other than `notify.*` / `persistent_notification.*`) are refused.
- `area` filtering resolves rooms through the WebSocket registries (`config/area_registry/list`,
  `config/device_registry/list`, `config/entity_registry/list`), cached for five minutes and falling
  back to friendly-name matching when the registry cannot be read.

## Differences from the retired Hermes plugin

- **Cross-platform delivery is gone.** The old adapter's `deliver:` / `deliver_mode: session` options
  routed an event to another platform's home channel or injected it into that chat's session; that
  required private gateway internals (the gateway runner, another platform's adapter, the session
  store and `admit_internal_event`) which Eva's plugin SDK does not expose. Those keys are ignored
  with a warning at connect, and events are always delivered as Home Assistant notifications.
- **Inbound events go through the gateway allowlist.** The old plugin registered the platform as
  `trusted_inbound`, which bypasses allowlists and pairing. The SDK has no such flag, so set
  `HASS_ALLOWED_USERS=homeassistant` (see step 3).
- **REST calls follow Eva's network policy** (`services.http`), so a LAN instance needs
  `security.allow_private_urls: true` — the old plugin used aiohttp directly and skipped any policy.
- The WebSocket subscription is still an aiohttp connection (no SDK seam exists for a long-lived
  socket); the plugin checks `services.policy.check_fetch` on the URL before connecting so both paths
  agree.

## Plugin disclosure

- Network: one WebSocket to `<HASS_URL>/api/websocket` (event subscription and registry reads) and
  REST requests to `<HASS_URL>/api/states`, `/api/config`, `/api/services/...` — all sent with the
  `HASS_TOKEN` bearer header to the Home Assistant instance you configure. No other host is
  contacted.
- Stores: nothing of its own. `HASS_*` values live in the profile's `.env` (as declared in
  `plugin.yaml`); event filters live in `platforms.homeassistant.extra` in `config.yaml`.
- Runs no subprocesses and writes no files.
- Python dependency: `aiohttp` (the WebSocket client), declared in `pyproject.toml` and installed
  with the plugin.

## Development

Offline tests use the SDK `TestHost` with a fake HTTP service (no network, no subprocesses) — run
them from an Eva checkout so `hermes_sdk` imports:

```bash
uv run --with pytest --no-project python -m pytest /srv/eva-market/plugins/homeassistant/tests -q
eva plugins manifest /srv/eva-market/plugins/homeassistant --check
eva plugins validate /srv/eva-market/plugins/homeassistant --require-sdk
eva plugins doctor /srv/eva-market/plugins/homeassistant
```

## License

MIT. Converted to the Eva SDK from NousResearch's `hermes-homeassistant` /
`hermes-official-plugins` (MIT; the code started in Hermes Agent core).
