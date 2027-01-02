# Hue Local

Private-network control of Philips Hue lights through a Hue bridge's legacy v1
LAN API — no cloud account, no API key, no telemetry, no subprocesses, Python
standard library only (`urllib` + `json`).

- **Plugin name:** `hue-local`
- **Tools (toolset `hue-local`):** `hue_status`, `hue_lights`, `hue_control`, `hue_groups`
- **CLI:** `eva hue status | lights | control | groups`
- **Platforms:** any OS with Python 3.10+ (NetBSD, FreeBSD, Linux, macOS, Windows)

## Install

```bash
eva plugins install hue-local --enable     # once published in the Eva Market catalog
# or from a checkout of eva-market:
eva plugins validate /srv/eva-market/plugins/hue-local --require-sdk
```

## Settings

Set under `plugins.entries.hue-local.settings` (or via `eva plugins config hue-local`):

| Setting | Type | Default | Notes |
|---|---|---|---|
| `hue_bridge_ip` | `str` | `""` | **Required for bridge calls.** Private/local IPv4 literal (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, `127.0.0.0/8`, `169.254.0.0/16`) or `localhost` / `*.localhost` / `*.local`. Public IPs, IPv6, URLs, `host:port` and other hostnames are rejected; there is no override. |
| `hue_username` | `secret` | `""` | Legacy v1 API username created by link-button pairing. Stored in the profile `.env` as `HUE_LOCAL_HUE_USERNAME` (declared in `optional_env`); a non-empty `hue_username` plugin setting takes precedence. Never echoed in status, results, errors or CLI output. |
| `request_timeout_seconds` | `int` | `10` | Per-request timeout, clamped to 1–30 s. |
| `dry_run` | `bool` | `false` | When true, `hue_control` validates and previews the state change without sending anything to the bridge. Read-only tools still contact the bridge. |

`hue_control` also accepts a per-call `dry_run` argument that overrides the
setting (`true` previews, `false` sends, omit to use the setting).

### Pairing (link button)

The v1 API username is obtained once from the bridge, using Python and a
private-network address:

1. Find the bridge's LAN IPv4 address (router lease list, the Hue app's bridge
   info, or mDNS — e.g. `dns-sd -B _hue._tcp` on macOS/Linux Avahi).
2. Press the physical link button on top of the bridge, then within ~30 s run:

   ```bash
   python3 - <<'PY'
   import json, urllib.request
   req = urllib.request.Request(
       "http://192.168.1.23/api",
       data=json.dumps({"devicetype": "eva#host"}).encode(),
       headers={"Content-Type": "application/json"},
       method="POST",
   )
   print(urllib.request.urlopen(req, timeout=10).read().decode())
   PY
   ```

   Success returns `[{"success":{"username":"<40-hex>"}}]`; if the button was
   not pressed in time the bridge returns `[{"error":{"type":101,
   "description":"link button not pressed"}}]`.
3. Save the username as `HUE_LOCAL_HUE_USERNAME` in the profile `.env` (or as
   the `hue_username` setting). Treat it like a password: it grants full bridge
   control. To revoke, delete it from the bridge's whitelist (Hue app / `DELETE
   /api/<username>/config/whitelist/<username>`).

Use a neutral RFC1918 example address such as `192.168.1.23`; never commit a
real bridge IP or username.

## Tools

All handlers return a JSON-serializable dict or a `ToolError` with
`{"reason": ...}` (they never raise). Errors never include the API username or
the request URL.

### `hue_status`

No network. Returns bridge configured state, guard policy, timeout, dry-run
and the discovery note. Never reveals the username value.

```json
{
  "bridge_configured": true,
  "host_configured": true,
  "bridge_ip": "192.168.1.23",
  "username_configured": true,
  "username_source": "env",
  "request_timeout_seconds": 10,
  "dry_run": false,
  "guard": {"policy": "private-network-only", "scheme": "http", "redirects": "refused", "override_setting": null, "...": "..."},
  "api": {"version": "v1 (legacy LAN API)", "paths": ["/api/<username>/lights", "..."]},
  "discovery": {"url": "https://discovery.meethue.com/", "auto_trusted": false, "used": false, "note": "..."},
  "config_error": null,
  "note": null
}
```

### `hue_lights`

`GET /api/<username>/lights` → `{bridge, count, lights}` where each light is
normalized to:

| Field | Meaning |
|---|---|
| `id` | Bridge light id (string) |
| `name` | Light name |
| `on` | `true` / `false` (or `null` if missing) |
| `brightness_pct` | `bri` 0–254 converted to 0–100 (`round(bri * 100 / 254)`); omitted if `bri` is absent |
| `reachable` | Bridge reachability flag |
| `type` | e.g. `Extended color light` (when present) |
| `model` | `modelid` (when present) |

### `hue_control`

| Argument | Type | Notes |
|---|---|---|
| `light_id` | `str` | Numeric Hue light id (`1`–`65535`), e.g. `"1"` |
| `on` | `bool?` | Turn on/off |
| `brightness` | `int?` | 0–100 → `bri = round(pct * 254 / 100)` (0–254) |
| `rgb` | `[int, int, int]?` | Each 0–255 → CIE `xy` (sRGB → linear → XYZ D65 → xy, rounded to 4 decimals). Black falls back to D65 white `(0.3127, 0.3290)` |
| `color_temp_kelvin` | `int?` | 2000–6535 K → `ct = round(1_000_000 / K)` mireds, clamped to 153–500 |
| `dry_run` | `bool?` | Overrides the setting for this call |

At least one of `on`, `brightness`, `rgb` or `color_temp_kelvin` is required;
`rgb` and `color_temp_kelvin` are mutually exclusive (pick one colour mode).
The tool `PUT`s `/api/<username>/lights/<id>/state` with only the fields you
set, accepts `[{"success": {...}}]` responses, maps `[{"error": {...}}]` to a
`ToolError`, then re-reads the light.

Result: `{ok, dry_run, sent, bridge, light_id, requested, applied, light,
warning?}`. If the state change succeeds but the re-read fails, `ok` stays
`true`, `light` is `null` and `warning` explains why. In dry-run mode nothing
is sent and the result contains `payload` and a `note` instead of `light`.

Note on colour scales: Hue's v1 `hue` field is 0–65535 (not 0–254; `sat` is
0–254). This plugin sends `xy` for RGB colours per Philips' recommendation, so
it never needs the `hue` field.

### `hue_groups`

`GET /api/<username>/groups` → `{bridge, count, groups}` where each group is
normalized to `{id, name, lights?, on?, brightness_pct?}`. `on` comes from
`state.any_on` (falling back to `action.on`); `brightness_pct` comes from
`state.bri` or `action.bri` converted 0–100.

## CLI

```bash
eva hue status [--json]
eva hue lights [--json]
eva hue control LIGHT_ID [--on on|off] [--brightness 0-100] \
    [--rgb R,G,B] [--color-temp-kelvin K] [--dry-run] [--json]
eva hue groups [--json]
```

Errors print `✗ …` and exit 1. No CLI output contains the username.

## Safety and privacy

- **Private-network-only guard.** The bridge host comes only from
  `hue_bridge_ip`; private/local IPv4 literals or `.local`/`.localhost` names
  only. Tools never accept a host, URL or path argument. No override setting.
- **No cloud discovery.** `https://discovery.meethue.com/` is never called,
  trusted or used; the bridge IP must be configured explicitly.
- **HTTP only, redirects refused.** Requests go to `http://<bridge>/api/...`
  with a 256 KiB response cap and the configured timeout. There is no HTTPS
  setting because Hue bridges serve the local API over HTTP on the LAN.
- **Secret handling.** `hue_username` is read from settings > `.env`
  (`HUE_LOCAL_HUE_USERNAME`) > process env, validated as a safe path token
  (`[A-Za-z0-9_-]{1,128}`), never echoed in results/errors/CLI, and redacted
  from any bridge-supplied error description. Error messages never contain the
  request URL.
- **Explicit state changes.** Only `hue_control` changes state and only sends
  the fields you set — brightness alone does not turn a light on. There are no
  hooks, pollers, schedules or automatic actions. Confirm with the user before
  changing lights that affect other people, and use `dry_run` to preview.

## Verification and limitations (checked 2027-01-02)

- `https://developers.meethue.com/` answered HTTP 200; the v1 API shapes above
  follow the published developer documentation (lights, groups, state PUT,
  success/error envelopes).
- `https://discovery.meethue.com/` was reachable from this host and answered
  HTTP 200 with `[]` (no bridges discovered). The plugin does not use it.
- **No Hue bridge was available on this host.** Live bridge requests were not
  exercised; all request/response handling is covered by offline tests with a
  fake bridge. Run `eva hue lights` against a real bridge to confirm on your
  LAN; if the bridge returns an unexpected shape, report the raw `protocol`
  error rather than retrying blindly.
- The legacy v1 API is still supported on current bridges, but Philips has
  shifted new development to the CLIP API v2 (HTTPS with an application key
  and mTLS/application-key header). This plugin intentionally implements v1
  (username + link button) as requested.

## Tests

```bash
cd /srv/eva-agent && timeout 300 uv run --with pytest --no-project python -m pytest \
  /srv/eva-market/plugins/hue-local/tests -q
```

Offline only: a fake bridge (`FakeFetcher` / `HueSim`) replaces transport, plus
a monkeypatched opener for the default transport path. Coverage includes the
host guard (accepted/rejected hosts), secret redaction (status, errors, CLI),
v1 light/group shapes, brightness/xy/Kelvin conversions, control validation,
error envelopes, transport errors and CLI exit codes.

## Files

- `plugin.yaml` — manifest (`manifest_version: 2`)
- `__init__.py` — tool registration (`hue_status`, `hue_lights`, `hue_control`, `hue_groups`)
- `store.py` — settings, host guard, v1 client, conversions, normalization
- `tools.py` — `ToolParams` and handlers returning dicts / `ToolError`
- `cli.py` — `eva hue …` commands
- `tests/` — offline test suite

MIT © Akita Labs. See `LICENSE`.
