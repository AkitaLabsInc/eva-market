# local-iot

Eva plugin `local-iot` — direct, registry-only control of **Tasmota**, **Shelly** and
**WLED** devices on the local network. Six tools (`local-iot` toolset) plus
`eva iot …` CLI. Python standard library only (`urllib`, `json`), no cloud keys, no
telemetry, no subprocesses and no file writes. See `plugin.yaml` for the manifest.

## Tools

| Tool | Arguments | State-changing? | What it does |
| --- | --- | --- | --- |
| `iot_status` | — | no | Device count/ids/kinds/names, settings (`request_timeout_seconds`, `use_https`, `dry_run`), invalid-entry count and safety policy. Never includes hosts or credentials. |
| `iot_devices` | `probe` (bool, default false) | no | Lists registry entries (`device_id`, `kind`, `name`, `host`, `port`, `scheme`, `has_credentials`). `probe=true` reads each device's state with per-device errors isolated. |
| `iot_state` | `device_id` | no | Normalized state for one device; unreachable devices return `reachable: false` with an `error` instead of a ToolError. |
| `iot_power` | `device_id`, `on` (bool) | **yes** | Turns one device on or off. |
| `iot_brightness` | `device_id`, `brightness` (0-100) | **yes** | Sets brightness (Tasmota `Dimmer`, Shelly `Light.Set`, WLED `bri`). |
| `iot_color` | `device_id`, `rgb` `[r,g,b]` (0-255 each), `effect` (optional 0-255) | **yes** | Sets WLED segment 0 primary colour and optional effect id. ToolError for non-WLED devices. |

CLI (all support `--json`, errors print `✗ …` and exit 1):

```
eva iot status [--json]
eva iot devices [--probe] [--json]
eva iot state DEVICE_ID [--json]
eva iot power DEVICE_ID on|off [--json]
eva iot brightness DEVICE_ID 0-100 [--json]
eva iot color DEVICE_ID R G B [--effect ID] [--json]
```

The command name `iot` was checked statically against Eva's built-in subcommands and
the eva-market plugin CLI names; no conflict exists.

## Configuration

Settings live under `plugins.entries.local-iot.settings`:

| Setting | Type | Default | Notes |
| --- | --- | --- | --- |
| `devices` | str (JSON) | `"[]"` | JSON array of device registry entries (see below). |
| `request_timeout_seconds` | int | `5` | Per-request timeout, clamped to 1-30. |
| `use_https` | bool | `false` | Use `https://` for device requests; port defaults to 443. Certificate verification stays enabled. |
| `dry_run` | bool | `false` | When true, `iot_power`, `iot_brightness` and `iot_color` validate and plan the action without sending anything. Read-only tools still contact devices. |

### Device registry example

```json
[
  {
    "id": "desk-lamp",
    "kind": "tasmota",
    "host": "192.168.1.50",
    "port": 80,
    "name": "Desk Lamp",
    "username": "",
    "password": ""
  },
  {
    "id": "den-relay",
    "kind": "shelly",
    "host": "192.168.1.70",
    "name": "Den Relay"
  },
  {
    "id": "desk-strip",
    "kind": "wled",
    "host": "led-strip.local",
    "name": "Desk Strip"
  }
]
```

Entry fields:

- `id` (required): 1-64 characters of letters, digits, `_`, `.`, `-`, starting with a
  letter or digit. Tools accept only this id — never a host, URL or path.
- `kind` (required): `tasmota`, `shelly` or `wled`.
- `host` (required): a private/local IPv4 literal or a local hostname (see guard).
- `port` (optional): 1-65535; defaults to 80 (or 443 with `use_https`).
- `name` (optional): friendly label; defaults to the id.
- `username`, `password` (optional): device credentials. Never echoed in results,
  errors or status output; `iot_devices` only reports `has_credentials`.

Invalid entries (bad kind/host/port/id, duplicates) are skipped and listed in
`config_errors` (visible through `iot_status`); a malformed `devices` value makes
device operations return a `config` ToolError while `iot_status` still works.

### Host guard (SSRF / safety)

A host is accepted **only** if it is:

- an IPv4 literal in `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`,
  `127.0.0.0/8` or `169.254.0.0/16`; or
- `localhost`, `*.localhost` or `*.local` with plain DNS labels.

Everything else is rejected at registry parse time: public IPv4, IPv6 (including
`::1`), decimal/hex/octal IP encodings, arbitrary hostnames (`evil.com`,
`desk.local.evil.com`), URL-shaped hosts (`http://…`, `host/path`, `host:port`,
`user@host`) and `host?query`. There is no override setting; the registry is the
only allowlist and the private/local rule always applies.

## Supported devices and normalization

Normalized state (returned by `iot_state`, probe entries and action results):

```json
{
  "device_id": "desk-lamp",
  "kind": "tasmota",
  "name": "Desk Lamp",
  "reachable": true,
  "power": true,
  "brightness": 80,
  "color": [255, 128, 0],
  "effect": {"id": 0, "name": "Solid"},
  "raw_summary": {"device": "Desk Lamp", "firmware": "14.1.0(tasmota)", "energy": {"power_w": 7}}
}
```

- Optional keys: `brightness` (where the device reports a dimmer), `color` (where
  reported), `effect` (WLED only), `raw_summary` (when useful extra fields exist).
- Unreachable devices return `{"device_id", "kind", "name", "reachable": false,
  "power": null, "error": "…"}`.
- Control tools return `{"ok": true, "dry_run": false, "device_id", "kind",
  "action", "requested", "state", "warning"?}`; the state is re-read after the
  change. If the re-read fails the action still reports `ok: true` with
  `state: null` and a `warning`. With `dry_run` enabled they return
  `{"ok": true, "dry_run": true, "sent": false, "device_id", "kind", "action",
  "requested", "note"}` and send nothing.

### Tasmota (HTTP API)

- State: `GET /cm?cmnd=Status%200` (all status, including `StatusSTS` / `StatusSNS`).
  If no usable `POWER` / `Dimmer` field is present, falls back to
  `GET /cm?cmnd=State`, then `GET /cm?cmnd=Power` and (for brightness)
  `GET /cm?cmnd=Dimmer`.
- Power: `GET /cm?cmnd=Power%20On` / `Power%20Off`.
- Brightness: `GET /cm?cmnd=Dimmer%20<0-100>`.
- Normalization: `power` from `POWER` (or `POWER1..n`; the first channel is the
  primary value and extra channels appear in `raw_summary.power_channels`),
  `brightness` from `Dimmer` (0-100), `color` from `Color` (`"r,g,b"`, hex
  `RRGGBB` / `RRGGBBWW` / `RRGGBBCWWW` or `#RRGGBB`) with `HSBColor` fallback.
  Effect is not reported. `raw_summary` carries device name, firmware, hardware,
  Wi-Fi RSSI/signal, uptime and `ENERGY` (`power_w`, `voltage_v`, `current_a`,
  `total_kwh`).
- Credentials: documented `&user=…&password=…` query parameters (`user=admin` is
  sent when a password is set without a username).
- A same-host `Referer: http://<host>/` header is sent because Tasmota v15.5.0+
  fresh installs reject HTTP API commands without a matching Referer unless
  `SetOption128 1` is set. If the registry host is an alias that matches neither
  the device's hostname nor its IP, the referer check may still reject it.
- Command errors: `{"Command":"Unknown"}` is mapped to an `unsupported` ToolError
  (for example `Dimmer` on a power-only relay).

### Shelly (Gen2+ RPC, Gen1 fallback)

- Gen2+ state: `GET /rpc/Shelly.GetStatus` plus best-effort
  `GET /rpc/Shelly.GetDeviceInfo` for `raw_summary`.
- Gen2+ control: `GET /rpc/Switch.Set?id=<n>&on=true|false`,
  `GET /rpc/Light.Set?id=<n>&on=true|false` and
  `GET /rpc/Light.Set?id=<n>&brightness=<0-100>`.
- Component choice: the lowest-id `light:<n>` when present (dimmable output),
  otherwise the lowest-id `switch:<n>`. Only that output is controlled.
- Gen1 fallback is attempted only when `/rpc/Shelly.GetStatus` answers HTTP 404:
  `GET /status`, `GET /relay/0?turn=on|off`, `GET /light/0?turn=on|off`,
  `GET /light/0?brightness=<0-100>`.
- Brightness against a relay/switch output returns an `unsupported` ToolError
  without sending a set call.
- `Light.Set` has no colour parameter in the Gen2 API, so Shelly colour is not
  exposed; `rgbw:<n>` devices are reported unsupported (use WLED for colour).
- Credentials: HTTP Basic/Digest through urllib handlers (CPython's digest handler
  supports the SHA-256 algorithm Shelly Gen2 uses). Not verified against a
  password-protected device.

### WLED (JSON API)

- State: `GET /json` (state + info + effect names in one request); if that returns
  HTTP 404, falls back to `GET /json/state`.
- Control: `POST /json/state` with a partial state object:
  `{"on": true|false}`, `{"bri": 0-255}`, and for colour/effect
  `{"seg":[{"id":0,"col":[[r,g,b]],"fx":<id>}]}`.
- Brightness mapping: 0-100 % → `bri = round(pct * 255 / 100)`; state `bri` →
  `round(bri * 100 / 255)`. `bri: 0` is accepted (per WLED docs it is supported,
  though `on: false` is preferred for switching off).
- Normalization: `power` from `on`, `brightness` from `bri`, `color` from the
  primary colour of segment id 0 (or the first segment; RGB arrays or hex strings),
  `effect` as `{id, name}` using the effect names from `/json`.
- Colour sets segment 0's primary colour. If a non-zero effect is active it stays
  active and uses the new primary colour; pass `effect: 0` (Solid) to get a flat
  colour. `effect` alone only changes the segment's effect id.
- The WLED JSON API is unauthenticated; keep WLED devices on a trusted LAN.

## Safety and privacy

- **No automatic actions.** The plugin registers no hooks, timers or polling.
  Device state changes happen only through explicit `iot_power`, `iot_brightness`
  or `iot_color` tool calls (or the matching CLI commands).
- **Confirm physical actions.** Before switching anything with real-world
  consequences — heaters, space heaters, doors, locks, garage doors, appliances,
  anything that could affect people, pets or property — confirm with the user and
  prefer a `dry_run` preview. There is no undo beyond issuing the opposite call.
- **Private-network-only guard** as described above; no host, URL or path is ever
  accepted from tool arguments.
- **Redirects are refused** (custom no-redirect urllib handler plus a 3xx status
  check) so a device cannot bounce a request to another host.
- **Bounded I/O**: 256 KiB response cap, 1-30 s timeout, fixed methods/paths,
  JSON-only parsing.
- **Secrets**: usernames/passwords live only in plugin settings; they are never
  included in results, error messages, CLI output or `repr()`. Errors report only
  device ids and fixed reason phrases — never request URLs or query strings.
- **TLS**: `use_https: true` keeps certificate verification enabled, so
  self-signed device certificates fail. There is intentionally no "insecure"
  switch.

## Endpoint documentation verification (2027-01-02)

Verified against public documentation:

- **Tasmota**: https://tasmota.github.io/docs/Commands/ and
  https://tasmota.github.io/docs/JSON-Status-Responses/ — confirmed
  `/cm?cmnd=Power%20On|Off|Toggle`, `Dimmer 0..100`, `Status 0` (all status),
  `Status 10` = connected-sensor information, `State` (flat teleperiod state),
  `user`/`password` query auth, and the `StatusSTS` / `StatusSNS` / `Status` /
  `StatusFWR` shapes. The task brief suggested `Status 10` for state; the docs
  define it as sensor data, so full state uses `Status 0` with `State` / `Power`
  fallbacks. `Status 0` output shape and `Dimmer`/`Power` result shapes
  (`{"POWER":"ON","Dimmer":20}`) were cross-checked against Tasmota docs and
  community examples, not a live device. The v15.5.0 Referer/SetOption128 default
  change was confirmed from the Tasmota source (`HttpCheckPriviledgedAccess`) and
  release notes.
- **Shelly**: https://shelly-api-docs.shelly.cloud/gen2/ (Shelly, Switch, Light,
  RGBW, RPCChannels) — confirmed `/rpc/Shelly.GetStatus`,
  `/rpc/Shelly.GetDeviceInfo` (and `/shelly`), `Switch.Set?id=..&on=..`,
  `Light.Set?id=..&on=..&brightness=0-100`, GET-with-query RPC semantics, and
  `Light.Set` returning `null`. The brief listed `Light.Set …&color=0-65535`;
  the Gen2 docs have **no colour parameter on `Light.Set`** — colour belongs to
  the separate `RGBW.Set` (`rgb` as `[r,g,b]`, 0-255 per channel), which this
  plugin does not expose (`iot_color` is WLED-only). Gen1 endpoints (`/status`,
  `/relay/<id>?turn=on|off`, `/light/<id>?turn=on|off`,
  `/light/<id>?brightness=…`) come from Shelly Gen1 docs/community references;
  the Gen1 fallback is only triggered by an HTTP 404 on the Gen2 status call.
- **WLED**: https://kno.wled.ge/interfaces/json-api/ — confirmed `GET /json`
  returns `state`, `info`, `effects`, `palettes`; `POST /json/state` accepts
  partial state with `on`, `bri` (0-255), `seg[].col` (`[[r,g,b]]`),
  `seg[].fx`; the default POST response is `{"success":true}` (full state comes
  back with `"v":true`, which this plugin does not use — it re-reads `/json`).
  `bri` is 0-255 and the state response never contains 0.

Verification was documentation-based plus offline tests with a fake transport.
**No physical Tasmota, Shelly or WLED hardware was contacted** during development;
firmware variations that return unexpected shapes produce a `protocol` error
rather than a crash, but should be reported if seen.

## Not handled here

- **Matter, Zigbee, Hue and Tuya** devices: reachable through the existing Home
  Assistant and MQTT plugins.
- Shelly RGBW colour, Tasmota colour setting (`Color`), Shelly covers/rollers and
  multi-channel outputs beyond the first output, sensors, presets/scenes.
- Device discovery (mDNS/SSDP scanning); devices must be registered in `devices`.
- Authentication for WLED (its JSON API has none).

## Tests

Offline tests use a fake transport (no network, no hardware):

```
cd /srv/eva-agent && timeout 300 uv run --with pytest --no-project python -m pytest /srv/eva-market/plugins/local-iot/tests -q
```

Coverage includes manifest/tool/CLI declarations, the host guard (private ranges
and rejected forms), registry parsing and credential redaction, Tasmota / Shelly
Gen2 / Shelly Gen1 / WLED normalization and control paths, fallback chains,
protocol/network/HTTP error mapping, redirect refusal, response size caps,
timeout/opener construction, dry-run behaviour, argument validation, tool
boundary behaviour and CLI formatting/exit codes.
