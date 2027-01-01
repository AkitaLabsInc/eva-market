# Printers for Eva

First-party [Eva](https://github.com/AkitaLabsInc/eva) plugin for controlling 3D printers over
the network with two dialects behind one interface:

- **OctoPrint REST** — OctoPi, a direct LAN URL, or an [OctoEverywhere](https://octoeverywhere.com/)
  **shared-connection URL** used as the base URL (`https://<unique_id>.octoeverywhere.com`).
  Requests carry `X-Api-Key`.
- **Moonraker / Klipper** — Moonraker's HTTP API (`http://<host>:7125`). Requests carry
  `X-Api-Key` when the printer has an `api_key` (leave it empty for a `trusted_clients` LAN
  Moonraker).

It provides nine model tools in the `printers` toolset and an `eva printers` CLI. It is pure
Python standard library, with no subprocesses, no dependencies and no background work.

| Tool | What it does |
|---|---|
| `printers_list` | List configured printers (no network; API keys never returned) |
| `printer_status` | Normalised state, job file/progress/elapsed time and temperatures |
| `printer_files` | List stored files (OctoPrint recursive listing; Moonraker gcodes root) |
| `printer_start` | Select and print a stored file |
| `printer_pause` / `printer_resume` / `printer_cancel` | Control the current print |
| `printer_preheat` | Set hotend and/or bed target temperatures (non-blocking) |
| `printer_gcode` | Send raw G-code lines (up to 100 lines / 8192 characters) |

## Install

```bash
eva plugins install printers --enable
```

Tools in the `printers` toolset start enabled once the plugin is enabled. Everything is
available on Linux, FreeBSD, NetBSD (including Akita Labs Adamantium), macOS and Windows.

## Setup

### 1. Configure printers

Printers are a JSON list of objects, stored in one of two places:

1. **`printers.json`** in the plugin data directory (preferred — it can be mode `0600`).
   `eva printers add` writes this file atomically with mode `0600`.
2. **The `printers` plugin setting**, a JSON list string. When non-empty it overrides
   `printers.json`:

   ```bash
   eva config set --force plugins.entries.printers.settings.printers \
     '[{"name":"voron","kind":"moonraker","url":"http://voron.local:7125","api_key":"","verify_tls":true}]'
   ```

   `config.yaml` is not a secret store, so prefer `printers.json` for anything with an API key.

`printers.json` (example with both dialects):

```json
[
  {
    "name": "mk3",
    "kind": "octoprint",
    "url": "https://abc123.octoeverywhere.com",
    "api_key": "OCTOPRINT_API_KEY",
    "verify_tls": true
  },
  {
    "name": "voron",
    "kind": "moonraker",
    "url": "http://192.168.1.50:7125",
    "api_key": "",
    "verify_tls": true
  }
]
```

| Field | Required | Meaning |
|---|---|---|
| `name` | yes | Unique label used by the tools and CLI (case-insensitive match) |
| `kind` | yes | `octoprint` or `moonraker` |
| `url` | yes | Base URL: `http://` or `https://`; may include a path prefix (e.g. `http://host/octoprint`) and/or query string. Credentials in the URL are rejected. |
| `api_key` | no | Sent as `X-Api-Key`. Required by OctoPrint; optional for Moonraker. Default `""`. |
| `verify_tls` | no | Verify the HTTPS certificate (default `true`). See [TLS verification](#tls-verification) below. |

Printers are easiest to add with the CLI:

```bash
printf '%s' "$OCTOPRINT_KEY" | eva printers add mk3 \
  --kind octoprint \
  --url https://abc123.octoeverywhere.com \
  --api-key-stdin

eva printers add voron --kind moonraker --url http://192.168.1.50:7125
```

`add` replaces an existing printer with the same name (case-insensitive) and refuses to
write when the `printers` plugin setting is overriding the file. `--api-key` also exists, but
puts the key in shell history; use `--api-key-stdin`.

### 2. Allow LAN URLs

Eva's network policy refuses private addresses by default. A printer at `http://192.168.1.50`
or `http://octopi.local` needs:

```bash
eva config set security.allow_private_urls true
```

Without it, requests fail with a message that includes this instruction (and suggests an
OctoEverywhere shared-connection URL as the public alternative). A public OctoEverywhere
shared-connection URL does not need the setting.

### 3. OctoEverywhere shared connections

Create a Shared Connection for the printer in OctoEverywhere and use the generated
`https://<unique_id>.octoeverywhere.com` URL as `url`, with the printer's OctoPrint API key
in `api_key`. The plugin talks to the same native OctoPrint REST paths (`/api/job`,
`/api/files/...`, etc.) through that base URL; a query token on the base URL, if present, is
preserved on every request and hidden from tool/CLI output.

## CLI

```bash
eva printers list [--json]
eva printers status [--printer NAME] [--json]
eva printers files [--printer NAME] [--location local] [--json]
eva printers start FILE [--printer NAME] [--location local] [--json]
eva printers pause [--printer NAME] [--json]
eva printers resume [--printer NAME] [--json]
eva printers cancel [--printer NAME] [--json]
eva printers preheat [--printer NAME] [--hotend C] [--bed C] [--json]
eva printers gcode CODE [--printer NAME] [--json]
eva printers add NAME --kind octoprint|moonraker --url URL [--api-key KEY | --api-key-stdin] [--no-verify-tls] [--json]
eva printers remove NAME [--json]
```

`--printer` may be omitted when exactly one printer is configured; with several configured,
omitting it is an error that lists the names. `FILE` is the path shown by `eva printers
files` (quote paths containing spaces). `CODE` may contain embedded newlines for several
G-code lines. `--location` selects the OctoPrint storage location (`local` by default, or
e.g. `sdcard`) and is ignored for Moonraker, which always uses the `gcodes` root.

## Tools (toolset `printers`)

All tools accept an optional `printer` argument (required only when more than one printer is
configured unless stated otherwise). Failures return a `ToolError` with a `reason` of
`config`, `not_found`, `invalid_arguments`, `auth`, `http`, `network` or `refused`.

| Tool | Arguments | Returns |
|---|---|---|
| `printers_list` | none | `{printers, count, source}`. Each printer: `name`, `kind`, `url` (query string hidden), `api_key_set`, `verify_tls`. `source` is `file`, `setting` or `none`. |
| `printer_status` | `printer?` | `{printer, kind, url, state, raw_state, state_detail, job, temperatures, notes}`. `state` is `idle`, `printing`, `paused`, `cancelling`, `complete`, `cancelled`, `error`, `offline`, `starting` or `unknown`. `job`: `file`, `name`, `progress_pct` (0–100), `elapsed_seconds`, `remaining_seconds`, `estimated_seconds` (null when the dialect does not report it). `temperatures`: `hotend`, `bed`, `chamber`, each `{actual, target}` in °C or null. `notes` holds non-fatal details such as OctoPrint's 409 "not operational" answer. |
| `printer_files` | `printer?`, `location?` (default `local`) | `{printer, kind, files, count, ...}`; OctoPrint adds `location`, `free`, `total`; Moonraker adds `root: "gcodes"`. Each row: `name`, `path`, `size`, `modified` (UTC ISO or null), `type`; OctoPrint rows also have `display` and `origin`. Sorted by `path`. |
| `printer_start` | `printer?`, `file`, `location?` (default `local`) | `{ok, printer, kind, action: "start", file, location}` (OctoPrint) or `{..., root: "gcodes"}` (Moonraker). `file` is a relative path; absolute paths, `..`, `.`, empty segments and backslashes are refused. |
| `printer_pause` | `printer?` | `{ok, printer, kind, action: "pause"}` |
| `printer_resume` | `printer?` | `{ok, printer, kind, action: "resume"}` |
| `printer_cancel` | `printer?` | `{ok, printer, kind, action: "cancel"}` |
| `printer_preheat` | `printer?`, `hotend?` (0–350), `bed?` (0–150) | `{ok, printer, kind, action: "preheat", targets: {hotend?, bed?}}`. At least one target is required; `0` turns a heater off. Non-blocking. |
| `printer_gcode` | `printer?`, `gcode` | `{ok, printer, kind, action: "gcode", lines}` with the exact lines sent. Max 100 lines / 8192 characters. |

## Dialect endpoints

| Operation | OctoPrint | Moonraker |
|---|---|---|
| Status | `GET /api/job` + `GET /api/printer` (409 handled as "temperatures unavailable") | `GET /printer/info` + `GET /printer/objects/query?webhooks&print_stats&virtual_sdcard&display_status&extruder&heater_bed` |
| Files | `GET /api/files/{location}?recursive=true` | `GET /server/files/list?root=gcodes` |
| Start | `POST /api/files/{location}/{path}` with `{"command":"select","print":true}` | `POST /printer/print/start?filename={path}` |
| Pause | `POST /api/job` with `{"command":"pause","action":"pause"}` | `POST /printer/print/pause` |
| Resume | `POST /api/job` with `{"command":"pause","action":"resume"}` | `POST /printer/print/resume` |
| Cancel | `POST /api/job` with `{"command":"cancel"}` | `POST /printer/print/cancel` |
| Preheat | `POST /api/printer/tool` `{"command":"target","targets":{"tool0":T}}` and/or `POST /api/printer/bed` `{"command":"target","target":T}` | `POST /printer/gcode/script` `{"script":"M104 S…\nM140 S…"}` |
| G-code | `POST /api/printer/command` `{"commands":[...]}` | `POST /printer/gcode/script` `{"script":"..."}` |

All requests add `Accept: application/json`, `User-Agent: EvaPrinters/0.1 …` and, when an
API key is configured, `X-Api-Key`. Redirects are not followed when the direct TLS path is
used; the SDK path also returns redirects unfollowed.

## Settings

| Setting | Default | What it does |
|---|---|---|
| `printers` | `""` | Optional JSON list of printer objects. When non-empty, overrides `printers.json`. |
| `timeout_seconds` | `15` | Per-request timeout in seconds (1–120; invalid values fall back to 15). |

## TLS verification

`verify_tls` defaults to `true`, and requests go through Eva's policy-checked
`services.http.request`.

Eva's SDK HTTP service cannot disable certificate verification per request. When an `https`
printer explicitly sets `"verify_tls": false`, the plugin checks Eva's fetch policy
(`policy.check_fetch`) and then makes the request with Python's standard library using an
unverified TLS context. This path skips certificate and hostname verification (and, unlike the
SDK client, does not re-check DNS at connect time), so use it only for a printer on your own
network whose self-signed certificate you accept. Plain `http://` printers ignore
`verify_tls`.

## Behaviour and safety

- `printer_start`, `printer_pause`, `printer_resume`, `printer_cancel`, `printer_preheat` and
  `printer_gcode` change the physical printer. The tool descriptions instruct the model to
  use them only when the user asked; nothing here adds a confirmation prompt of its own.
- "Success" means the printer accepted the HTTP request, not that a print is running or a
  temperature was reached. Use `printer_status` to confirm.
- Preheats and G-code are sent without waiting; OctoPrint's `/api/printer` can answer 409
  while the printer is not operational, and that is surfaced as a `notes` entry on status
  rather than a failed status call.
- Moonraker reports no remaining-time estimate through the objects queried here, so
  `remaining_seconds` and `estimated_seconds` are null for that dialect.

## Disclosure

- **Credentials:** printer API keys live in `printers.json` under the plugin data directory
  (written mode `0600`) or in Eva's `config.yaml` if you use the `printers` setting. They are
  sent only as the `X-Api-Key` header to that printer's configured URL, are never included in
  tool/CLI output, and are redacted from error details.
- **Network:** the plugin contacts only each configured printer base URL (OctoPrint or
  Moonraker endpoints listed above, plus the direct TLS connection when `verify_tls` is
  false). No telemetry, no other hosts, no cloud service.
- **Files:** the only files written are `printers.json` and a temporary sibling in the plugin
  data directory during `add`/`remove`.
- **Processes:** none spawned; no background work; no self-updating.

## Tests

102 offline tests use hand-rolled `FakeHttp` responses loaded from documented OctoPrint and
Moonraker payloads in `tests/fixtures/` (see `tests/fixtures/README.md`). No printer or network
is contacted. From an environment that can import `hermes_sdk` and pytest (for example the Eva
checkout with a populated runtime venv):

```bash
cd /srv/eva-agent && UV_CACHE_DIR=/srv/eva-home/cache/uv uv run --no-project --with pytest \
  --python "$VPY" python -m pytest /srv/eva-market/plugins/printers/tests -q
```

where `VPY` is the populated runtime venv's `python3.14` (the one that imports `pydantic`).
The suite covers configuration precedence and validation, `printers.json` permissions, URL
joining with prefixes/query tokens, both dialects' status/files/start/pause/resume/cancel/
preheat/gcode request shapes, error and policy mapping, the `verify_tls: false` direct path,
tool schemas and the `eva printers` CLI through `TestHost`.

## Platform notes

- Pure Python standard library (3.11+); no compiled packages, no OS-specific commands.
- Uses the plugin SDK's HTTP service, so profile network policy and secret redaction apply.
  On NetBSD/FreeBSD/Linux/macOS/Windows the behaviour is identical; LAN access needs
  `security.allow_private_urls true` on every platform.
- `.local` mDNS names depend on the host's resolver; an IP address or a DNS name is more
  reliable.
