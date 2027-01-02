# roku-remote

Eva plugin `roku-remote` — registry-only control of Roku devices on the local network
over the **Roku External Control Protocol (ECP)**. Six tools (`roku-remote` toolset)
plus `eva roku …` CLI. Python standard library only (`urllib`, `xml.etree.ElementTree`,
`json`), plain HTTP on the LAN, no API key, no telemetry, no subprocesses and no file
writes. See `plugin.yaml` for the manifest.

## Tools

| Tool | Arguments | State-changing? | What it does |
| --- | --- | --- | --- |
| `roku_status` | — | no | Device count/ids/names, settings (`request_timeout_seconds`, default ECP port), invalid-entry count, guard policy and ECP notes (Control by mobile apps, search sunset, allowed keys/types). Never includes hosts. No network. |
| `roku_devices` | `probe` (bool, default false) | no | Lists registry entries (`device_id`, `name`, `host`, `port`, `url`). `probe=true` fetches `GET /query/device-info` for each Roku with per-device errors isolated (`info.reachable: false` + `error`). |
| `roku_apps` | `device_id` | no | Lists installed apps: `{id, name, version, type}` (plus `skipped` malformed-entry count). |
| `roku_launch` | `device_id`, `app_id` OR `app_name` | **yes** | Launches an installed app. `app_id` is used as given (`POST /launch/{appId}`); `app_name` is matched case-insensitively against `GET /query/apps`. Unknown names return a ToolError with similar-app suggestions. |
| `roku_key` | `device_id`, `key` | **yes** | Sends an allowlisted key press (`POST /keypress/{key}`). Invalid keys return a ToolError listing the allowed keys. |
| `roku_search` | `device_id`, `query`, `search_type` (default `movie`) | **yes** | Legacy ECP search (`POST /search?title=…&type=…`). **Roku OS 12.0 removed the `search` command**; newer devices may reject it (HTTP 404/410 → `unsupported` ToolError). |

CLI (all support `--json`, errors print `✗ …` and exit 1):

```
eva roku status [--json]
eva roku devices [--probe] [--json]
eva roku apps DEVICE_ID [--json]
eva roku launch DEVICE_ID APP [--json]
eva roku key DEVICE_ID KEY [--json]
eva roku search DEVICE_ID QUERY [--type movie|tv-show|person|channel|game] [--json]
```

`eva roku launch` treats `APP` as an app id when it is digits or `dev`, otherwise as
an app name (case-insensitive). The command name `roku` was checked statically against
Eva's built-in subcommands (`hermes_cli/subcommands/_registry.py`) and the eva-market
plugin CLI names; no conflict exists.

## Configuration

Settings live under `plugins.entries.roku-remote.settings`:

| Setting | Type | Default | Notes |
| --- | --- | --- | --- |
| `devices` | str (JSON) | `"[]"` | JSON array of Roku registry entries (see below). |
| `request_timeout_seconds` | int | `10` | Per-request timeout, clamped to 1–30. |

### Registry example

```json
[
  {
    "id": "living-room",
    "name": "Living Room TV",
    "host": "192.168.1.60",
    "port": 8060
  },
  {
    "id": "bedroom",
    "name": "Bedroom TV",
    "host": "192.168.1.61"
  }
]
```

Entry fields:

- `id` (required): 1–64 characters of letters, digits, `_`, `.`, `-`, starting with a
  letter or digit. Tools accept only this id — never a host, URL or path.
- `host` (required): a private/local IPv4 literal or a local hostname (see guard).
- `port` (optional): 1–65535; defaults to `8060` (Roku ECP's port).
- `name` (optional): friendly label; defaults to the id (max 80 chars).

Invalid entries (bad id/host/port/name, duplicates) are skipped and listed in
`config_errors` (visible through `roku_status`); a malformed `devices` value makes
device operations return a `config` ToolError while `roku_status` still works.

### Host guard (SSRF / safety)

A host is accepted **only** if it is:

- an IPv4 literal in `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`,
  `127.0.0.0/8` or `169.254.0.0/16`; or
- `localhost`, `*.localhost` or `*.local` with plain DNS labels.

Everything else is rejected at registry parse time: public IPv4, IPv6 (including
`::1`), decimal/hex/octal IP encodings, arbitrary hostnames (`evil.com`,
`roku.local.evil.com`), URL-shaped hosts (`http://…`, `host/path`, `host:port`,
`user@host`) and `host?query`. There is no override setting; the registry is the
only allowlist and the private/local rule always applies. Hosts are never accepted
from tool arguments.

> **Hostname caveat:** some Roku firmware validates the HTTP `Host` header and answers
> **HTTP 403** when it contains a hostname instead of the device's IP address
> (DNS-rebinding protection). Register the Roku's **IPv4 address** for reliable
> control; `.local` names are accepted by the guard but may be rejected by the device.

## ECP endpoints and normalization

ECP is a RESTful HTTP API on port 8060 of the Roku, with no authentication and no TLS.

### `GET /query/device-info` → `<device-info>` XML

Normalized result (`roku_devices` probe `info`, or `store.device_info`):

```json
{
  "device_id": "living-room",
  "name": "Living Room TV",
  "reachable": true,
  "friendly_name": "Living Room Roku",
  "model_name": "Roku Streaming Stick+",
  "model_number": "3810X",
  "serial_number": "X00000LIVING",
  "software_version": "14.1.0",
  "software_build": "1410",
  "power_mode": "PowerOn",
  "is_tv": false,
  "network_type": "wifi",
  "vendor_name": "Roku",
  "supports_tv_power_control": false,
  "supports_audio_volume_control": false
}
```

- `friendly_name` prefers `<friendly-device-name>` (reported by modern firmware) and
  falls back to `<user-device-name>` (the field shown in the older official docs
  sample).
- `is_tv` and the `supports_*` flags are parsed booleans (`true/yes/1` → true,
  `false/no/0` → false, anything else or missing → null).
- Missing fields are `null`; values are whitespace-collapsed and length-capped.
- XML is parsed defensively with `xml.etree.ElementTree`; empty bodies, malformed
  XML, unexpected root elements, DOCTYPE/ENTITY declarations and bodies over 256 KiB
  produce a `protocol` ToolError/error.

### `GET /query/apps` → `<apps>` XML

```
<apps>
  <app id="12" type="appl" version="3.1.6040">Netflix</app>
  <app id="dev" type="appl" version="1.0">Preview</app>
</apps>
```

Normalized apps: `[{"id": "12", "name": "Netflix", "version": "3.1.6040", "type": "appl"}]`.
`type`/`version` default to `""` when absent; entries with a missing/unsafe id or
missing name are skipped and counted in `skipped`.

### `POST /launch/{appId}`

Empty-body POST; a `200` (any 2xx) with empty or short body means accepted. `GET`
returns 404, so the method matters. Launching by `app_name` first fetches
`/query/apps`, matches case-insensitively (exact name), and returns a suggestions
list for near misses. Response: `{ok, device_id, name, action: "launch", sent: true,
state_changing: true, app_id, app_name}` (`app_name` is null when launched by id).
A 404 for an app id is reported as "app may not be installed — check roku_apps".

### `POST /keypress/{key}`

Allowlisted keys only (case-insensitive input, canonicalized):

`Home`, `Rev`, `Fwd`, `Play`, `Select`, `Left`, `Right`, `Down`, `Up`, `Back`,
`InstantReplay`, `Info`, `Backspace`, `Search`, `Enter`, `VolumeDown`, `VolumeUp`,
`VolumeMute`, `PowerOff`, `ChannelUp`, `ChannelDown`.

Volume, mute, power and channel keys are Roku-TV-only. `PowerOff` is disruptive —
confirm with the user first; the result carries a `note` saying so. Text input
(`Lit_*`), `keydown/keyup`, `FindRemote` and TV input keys are intentionally not
exposed. As of Roku OS 14.1, keypress requires **Settings > System > Advanced system
settings > Control by mobile apps** to be **Enabled**; blocked commands are rejected
with an HTTP error (often 403) and are reported as `blocked` with that hint.

### `POST /search?title=<urlencoded>&type=<...>`

`type` is one of `movie` (default), `tv-show`, `person`, `channel`, `game`. Response:
`{ok, device_id, name, action: "search", sent: true, state_changing: true, query,
search_type, note}`. The official docs state that as of **Roku OS 12.0 the "search"
command is no longer available**; the tool is best-effort and 404/410 is mapped to an
`unsupported` ToolError explaining the sunset. Even a 200 only means the request was
accepted (bodies are empty), not that results appeared.

## Safety and privacy

- **No automatic actions.** The plugin registers no hooks, timers or polling. State
  changes happen only through explicit `roku_launch`, `roku_key` or `roku_search`
  tool calls (or the matching CLI commands).
- **Confirm disruptive actions.** Launching an app changes what the TV is showing;
  `PowerOff` turns the TV/display off; volume/channel keys affect what people are
  watching. Confirm with the user and name the device before sending them.
- **Private-network-only guard** as described above; no host, URL or path is ever
  accepted from tool arguments.
- **LAN only, no public exposure.** ECP has no authentication — anyone on the LAN can
  control the Roku. Never port-forward or otherwise expose port 8060 to the internet.
  Keep the Roku on a trusted network and use the Roku's own "Control by mobile apps"
  setting to restrict network access.
- **Redirects are refused** (custom no-redirect urllib handler plus a 3xx status
  check) so a device cannot bounce a request to another host.
- **Bounded I/O**: 256 KiB response cap, 1–30 s timeout (default 10), fixed
  methods/paths, XML parsed defensively and only for the two query endpoints.
- **No credentials.** The plugin stores none and echoes none. Errors report only
  device ids and fixed phrases — never request URLs or raw exception text; tool
  boundary failures report just the exception type.

## Endpoint documentation verification (2027-01-02)

Verified against public documentation and public device captures — **no physical
Roku device was contacted** (there is none on this host):

- **Roku ECP docs**: https://developer.roku.com/docs/developer-program/dev-tools/external-control-api.md
  (current canonical page https://developer.roku.com/dev/docs/external-control-api,
  page updated 2026-12-09, fetched 2027-01-02). Confirmed:
  - ECP is HTTP on port 8060.
  - `GET /query/device-info` returns `<device-info>` XML; the docs' sample includes
    `user-device-name`, `model-name`, `serial-number`, `software-version`,
    `software-build`, `power-mode`, `is-tv` (newer captures). `friendly-device-name`
    and `is-tv` are not in the docs' sample but appear in modern device captures.
  - `POST /keypress/<KEY>` (empty body) and the key-name list; Roku TV keys
    `VolumeDown`, `VolumeMute`, `VolumeUp`, `PowerOff`, `ChannelUp`, `ChannelDown`.
  - Deep-linking section: `POST /launch/[dev|channelID]` (empty body); GET launch is
    not supported.
  - **As of Roku OS 14.1**, `keypress`/`keydown`/`keyup` (plus `query/icon`,
    `query/tv-*`, `query/audio-device`) require **Settings > System > Advanced system
    settings > Control by mobile apps** to be "Enabled"; blocked commands answer with
    an HTTP error whose status can vary by device.
  - **As of Roku OS 12.0**, the ECP `search` command is no longer available.
- **`query/apps`**: not listed in the current official ECP command table (Roku forum
  users note its absence), but confirmed by public Roku forum captures
  (`<apps><app id="12" type="appl" version="3.1.0">Netflix</app>…</apps>`) and widely
  used implementations. The plugin uses that XML shape; missing/malformed entries are
  skipped defensively.
- **`POST /search?title=…&type=…`**: legacy ECP command removed in Roku OS 12.0. The
  shape (`title`, `type` in movie/tv-show/person/channel/game) follows historical ECP
  documentation/the task brief; it is implemented best-effort and reports the sunset.
- **Host header caveat**: public reports (Roku forums, community drivers) say some
  Roku firmware returns 403 when the `Host` header is a hostname rather than the
  device's IP address. Registering the IPv4 address avoids this; the `.local` host
  support in the guard is best-effort only.
- **Response bodies**: ECP action endpoints (`launch`, `keypress`, `search`) normally
  return an empty body (a public capture shows `keypress` answering `202 Accepted`);
  the plugin accepts any 2xx and ignores the action body.

Firmware variations that return unexpected shapes produce a `protocol` error rather
than a crash, but should be reported if seen.

## Not handled here

- Discovery (SSDP/mDNS scanning): Rokus must be registered in `devices`.
- Deep-linking parameters (`contentID`/`MediaType`), `input`, `keydown`/`keyup`,
  text entry (`Lit_*`), `FindRemote`, TV input keys, `query/active-app`,
  `query/media-player`, `query/tv-channels`, audio-device, power-on/WOL.
- Power-on: ECP has no universal power-on key; Roku TVs accept `PowerOff` only.
- HTTPS/TLS, authentication, cloud Roku accounts, firmware updates.

## Tests

Offline tests use a fake transport (no network, no hardware):

```
cd /srv/eva-agent && timeout 300 uv run --with pytest --no-project python -m pytest /srv/eva-market/plugins/roku-remote/tests -q
```

Coverage includes manifest/tool/CLI declarations, stdlib-only imports, the host guard
(private ranges and rejected forms), registry parsing, timeout clamping, device-info
and apps XML normalization, malformed/oversized/DOCTYPE XML rejection, launch by id
and name with suggestions, key allowlist canonicalization, search encoding and
sunset mapping, HTTP/network error mapping, redirect refusal, tool boundary
behaviour, CLI formatting/exit codes and probe error isolation.
