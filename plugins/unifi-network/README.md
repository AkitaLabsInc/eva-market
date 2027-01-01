# UniFi Network (Eva plugin)

Read-only insight from a local **UniFi Network** console through the official local
**Integration API**: `https://<console>/proxy/network/integration/v1`, authenticated with an
`X-API-KEY` header. Five tools (toolset `unifi`) and the `eva unifi` CLI cover sites, adopted
devices, currently connected clients, networks, and a client lookup by name / IP / MAC / id.

Original MIT code by Akita Labs (no upstream project). Unofficial; not affiliated with
Ubiquiti Inc. UniFi is a trademark of Ubiquiti Inc.

## Install

```bash
eva plugins install unifi-network
```

## Configure

1. Create a **local API key** in the UniFi console (Integrations → API Keys; on recent
   UniFi OS: Settings → Control Plane → Integrations). The key needs to exist on the console
   running the Network application.
2. Point the plugin at the console:

   ```bash
   eva config set --force plugins.entries.unifi-network.settings.unifi_host 192.168.1.1
   ```

   `unifi_host` accepts a bare IP/hostname, `host:port`, or a full `https://...` URL. `https://`
   is assumed when missing, and a pasted `/proxy/network/integration/v1` suffix is trimmed.
   Plain `http://` is refused so the API key is never sent in cleartext.
3. Save the key as the declared `optional_env` secret `UNIFI_API_KEY` in the profile's
   `.env` (path: `eva config env-path`):

   ```bash
   # .env: UNIFI_API_KEY=<local API key from the UniFi console>
   ```

   The plugin reads it with `services.secrets.get("UNIFI_API_KEY")`. It is never written to
   `config.yaml`, never logged, and never included in results or error messages.
4. If the console is on your LAN (almost always), allow private addresses in Eva once:

   ```bash
   eva config set security.allow_private_urls true
   ```

   Without it, Eva's network policy refuses the private console address; the error message
   says so and names this setting.

### Self-signed TLS certificates

`verify_tls` defaults to **true**, and requests go through Eva's `services.http.request` with
normal certificate and hostname verification. UniFi OS consoles commonly ship a self-signed
certificate, which then fails verification — the plugin reports this as a TLS error rather
than silently ignoring it; the message points here.

Your options:

- **Trust the console certificate on this host** (recommended when practical), or
- **Set `verify_tls` false** to accept that console only:

  ```bash
  eva config set --force plugins.entries.unifi-network.settings.unifi_host 192.168.1.1
  eva config set --force plugins.entries.unifi-network.settings.verify_tls false
  ```

  With `verify_tls` false the plugin uses a direct stdlib HTTPS request with certificate and
  hostname verification disabled (the profile's `policy.check_fetch` still applies) and
  adds a warning to every result: `TLS certificate verification is disabled (verify_tls=false)
  ...`. Use this only for a console on a network you control.

## Tools (toolset `unifi`)

All tools return a JSON-serialisable dict on success and a `ToolError` with a `reason` on
expected failure. Every successful result includes `warnings` (empty, except for the TLS
notice when `verify_tls` is false). The API key is never included.

| Tool | Arguments | Returns |
|---|---|---|
| `unifi_sites` | — | `{sites: [{id, internalReference, name}], count, totalCount, warnings}` |
| `unifi_devices` | `site?` — site name, internalReference, or UUID (optional when the console has one site) | `{site, devices, count, totalCount, warnings}`. Each device: `id, name, model, macAddress, ipAddress, state, online, supported, firmwareVersion, firmwareUpdatable, features, interfaces, siteId, siteName` |
| `unifi_clients` | `site?` | `{site, clients, count, totalCount, warnings}`. Each client: `id, name, type, ipAddress, macAddress, connectedAt, uplinkDeviceId, access, siteId, siteName` |
| `unifi_networks` | `site?` | `{site, networks, count, totalCount, warnings}`. Each network: `id, name, enabled, management, vlanId, metadata, origin, siteId, siteName`, plus `deviceId` for switch-managed networks |
| `unifi_client_lookup` | `query` — name substring, IP, MAC (any case/separator), or client UUID; `site?` | `{query, matches, count, truncated, warnings}`. Each match is a client row plus `matchedBy` (`id` / `macAddress` / `ipAddress` / `name`) and detail fields |

Field notes:

- `state` is the Integration API enum: `ONLINE`, `OFFLINE`, `PENDING_ADOPTION`,
  `UPDATING`, `GETTING_READY`, `ADOPTING`, `DELETING`, `CONNECTION_INTERRUPTED`,
  `ISOLATED`, `U5G_INCORRECT_TOPOLOGY`. `online` is derived (`state == "ONLINE"`).
- `type` on clients: `WIRED`, `WIRELESS`, `VPN`, `TELEPORT`. `access` is the API's access
  object (`{"type": "DEFAULT"}` or `{"type": "GUEST", "authorized": ...}`). Clients are the
  currently connected list — not historical or offline clients.
- `management` on networks: `GATEWAY`, `SWITCH`, or `UNMANAGED`. `unifi_networks` reads the
  overview list endpoint only (one request per page, no per-network detail fan-out).
- `site` accepts a site `id` (UUID), `internalReference` (e.g. `default`), or the display
  `name`. With no `site` and several sites on the console, the tool returns a clear error
  listing the sites instead of guessing.
- `unifi_client_lookup` searches every site when `site` is omitted, fetches the client
  details endpoint for each match, and returns at most 10 matches per call (`truncated: true`
  and a warning when more matched). A client that disconnects between the list and detail
  request comes back from the list fields with `detailUnavailable: true` and a warning. No
  match is an empty result, not an error.

## CLI

```bash
eva unifi sites [--json]
eva unifi devices [--site default] [--json]
eva unifi clients [--site default] [--json]
eva unifi networks [--site default] [--json]
eva unifi lookup "living room tv" [--site default] [--json]
eva unifi lookup aa:bb:cc:dd:ee:01 [--site default] [--json]
```

`eva unifi lookup` exits 1 when nothing matches (the message says so); every command exits 1
on configuration, auth, TLS, policy, or API errors and prints `✗ <message>`.

## Settings

| Setting | Default | Meaning |
|---|---|---|
| `unifi_host` | `""` | Console address: `192.168.1.1`, `host:port`, or `https://unifi.example.com` (no path; scheme defaults to https) |
| `verify_tls` | `true` | Verify the console's TLS certificate and hostname. `false` disables verification via a direct HTTPS request and adds a warning to every result |

Secret (declared `optional_env`):

| Name | Meaning |
|---|---|
| `UNIFI_API_KEY` | Local UniFi Network Integration API key, sent as `X-API-KEY` to the configured console only |

## Data sources & disclosure

- **Hosts contacted:** only the console named by `unifi_host`, over HTTPS, at
  `/proxy/network/integration/v1/...`. No other network target, no telemetry, no cloud API.
- **Requests:** `GET` only, with headers `X-API-KEY`, `Accept: application/json`, and a
  User-Agent. Endpoints used:
  - `GET /sites`
  - `GET /sites/{siteId}/devices`
  - `GET /sites/{siteId}/clients`
  - `GET /sites/{siteId}/clients/{clientId}` (lookup details only)
  - `GET /sites/{siteId}/networks`
- **Transport:** with `verify_tls` true and `services.http` available, requests go through
  `services.http.request` (Eva's network policy, redirect refusal and size limits). With
  `verify_tls` false (or if no http service exists), the plugin opens a direct stdlib HTTPS
  connection after `services.policy.check_fetch(url)`; that path disables certificate and
  hostname checks and warns in every result, as described above.
- **Pagination:** list endpoints are followed with `offset` / `limit` (200 max) until
  `offset >= totalCount`; a repeated identical page or more than 100 pages raises an honest
  `bad_response` error instead of looping. Counts (`count`, `totalCount`) report what the
  console returned.
- **No writes:** the plugin never calls `POST`, `PUT`, `PATCH`, or `DELETE`, never runs device
  or client actions, and never changes networks, clients, or vouchers. **The classic cookie
  API is out of scope:** no `/api/login`, no `/api/s/<site>/...` or CSRF token handling —
  those endpoints are not used or supported.
- **Storage:** nothing is written or cached (no files, no SQLite, no plugin state). The API
  key stays in the profile `.env` through Eva secrets and is scrubbed from any server-supplied
  error text before it reaches a model or terminal.
- **No subprocesses, no background work, no self-updating.**
- This plugin is read-only monitoring; it is not a firewall or security control and its output
  reflects what the console's Integration API reports at request time.

## Error reasons

| `reason` | Meaning |
|---|---|
| `config` | `unifi_host` or `UNIFI_API_KEY` missing/invalid (e.g. plain `http://`, path, credentials in host) |
| `invalid_arguments` | empty lookup query, unknown/missing site when several exist, or a site name that matched nothing |
| `refused` | Eva network policy refused the URL (private LAN address — set `security.allow_private_urls true` — or blocklisted host) |
| `tls` | TLS certificate verification failed (self-signed console, see above); `status` may be present |
| `network` | connection/DNS/timeout failure reaching the console; hints at self-signed certs when verification was on |
| `auth` / `forbidden` | HTTP 401 / 403 — bad or insufficiently permissioned API key |
| `not_found` | HTTP 404 — unknown site/client or wrong console path |
| `rate_limited` | HTTP 429 (message includes `Retry-After` when the console sent one) |
| `bad_request` | HTTP 400/422 from the API (e.g. an invalid filter) |
| `server` / `http_error` | HTTP 5xx or other unexpected HTTP status (server message and requestId included when sent) |
| `bad_response` | invalid JSON, missing `data` list, pagination loop/cap, or oversized body |

## Tests

Fully offline suite (documented Integration API response shapes, stub HTTP client):

```bash
cd /srv/eva-agent
VPY=$(for v in /srv/eva-home/installs/*/environments/*/venv; do
  "$v/bin/python3.14" -c 'import pydantic' 2>/dev/null && { echo "$v/bin/python3.14"; break; }
done)
UV_CACHE_DIR=/srv/eva-home/cache/uv uv run --no-project --with pytest \
  --python "$VPY" python -m pytest /srv/eva-market/plugins/unifi-network/tests -q
```

## Platform notes

Pure Python stdlib plus the Eva SDK (`hermes_sdk`) — no third-party dependencies, no
platform-specific code. Works on NetBSD, FreeBSD, Linux and Akita Labs Adamantium.
