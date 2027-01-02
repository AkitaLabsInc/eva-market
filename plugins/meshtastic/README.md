# Meshtastic

Meshtastic messaging, node tracking and swarm envelopes for Eva. Works in a local simulator
by default (`transport: sim`); with the optional `meshtastic` Python package it can talk to a
real radio over serial or TCP. Messages, nodes, channels and swarm envelopes live in one local
SQLite database.

## Install

```sh
eva plugins install meshtastic
eva plugins enable meshtastic
```

Requires Eva 1.1+. The simulator needs only the Python standard library; real radios need the
optional `meshtastic` package and valid transport settings.

## Tools (toolset `meshtastic`)

| Tool | Purpose |
|---|---|
| `mesh_send` | Send text/alert/status/cmd/telemetry/position to a node id, known name or `^all`; optional channel, priority, want_ack, payload |
| `mesh_messages` | List recent messages filtered by direction, kind, status, channel, since, limit |
| `mesh_nodes` | Nodes heard with names, hardware model, role, SNR, battery, position |
| `mesh_channels` | Configured channel names and default |
| `mesh_swarm` | `send` / `ack` / `inbox` / `outbox` / `status` for typed swarm envelopes |
| `mesh_status` | Transport availability, message/node counts, queue, DB path |

CLI: `eva meshtastic status | send | messages | nodes | channels | swarm | sim inject | listen`.

## Transports (settings under `plugins.entries.meshtastic.settings`)

| Key | Default | Notes |
|---|---|---|
| `transport` | `sim` | `sim`, `serial` or `tcp` |
| `serial_port` | `""` | Serial device for `transport: serial` (requires `meshtastic` package) |
| `tcp_host` / `tcp_port` | `127.0.0.1` / `4403` | meshtasticd TCP target |
| `default_channel` | `primary` | Channel used when none is specified |
| `channels` | `primary` | Comma list of channel names |
| `node_name` | `eva-node` | Local node name for stored messages |
| `listen_channel_index` | `0` | Channel index used by `listen` |

- **sim**: nothing leaves the host. Feed inbound packets with
  `eva meshtastic sim inject --from "!a1b2" --text "Ping" --long-name "Field One" --lat 45.0 --lon -75.0`.
- **serial / tcp**: `eva meshtastic listen --seconds N` stores packets heard during the window;
  schedule it or run during diagnostics. A failed send stays `status: failed` with the error
  attached — report it rather than claiming delivery.

## Swarm Envelopes

Compact JSON in the message body: `{id, type, from, to, ttl, t, data}` with types `msg`, `task`,
`ack`, `status`, `alert`, `pos`, `telemetry`, `cmd`, `file`. Incoming bodies that parse as
envelopes are auto-detected into the swarm inbox; ack by envelope uid.

## Safety and Etiquette

- LoRa airtime is shared: prefer `priority: normal`, keep payloads small, and never auto-reply
  to auto-replies (uid dedupe is built in, loops are still possible).
- Never put secrets, keys or personal data in messages — broadcasts are public over the air.
- Reserve `emergency`/`high` priority for real events. Confirm channel/PSK changes and keep a
  copy of the old config.

## Storage and Tests

`meshtastic.db` (SQLite) under Eva's plugin data directory. Offline tests cover simulator
send/receive, nodes/channels, swarm send/ack/inbox and failed transport recording:

```sh
uv run --with pytest --no-project python -m pytest /path/to/eva-market/plugins/meshtastic/tests -q
```

## Related

Skills: `meshtastic-ops`, `sentinel-ops`, `swarm-ops`. Apps: `sentinel`, `reticulum`.
