# NASA Sky

NASA Open API helpers for Eva — a first-party plugin in the `AkitaLabsInc/eva-market`
monorepo.

- **Tools** (toolset `nasa-sky`): `nasa_status`, `nasa_apod`, `nasa_neos`, `nasa_mars`
- **CLI**: `eva nasa status | apod | neos | mars`
- **APIs**: NASA APOD, NeoWs (near-Earth objects), Mars Rover Photos
- **Requires**: Eva `>=1.1.0`; Python standard library only

## Install

```bash
eva plugins install nasa-sky --enable
```

The plugin works out of the box with NASA's public `DEMO_KEY`, which is shared and
heavily rate-limited. For regular use, get a free key at <https://api.nasa.gov> and set
it as `NASA_API_KEY` (or the `api_key` setting):

```bash
export NASA_API_KEY="..."
# or
eva config set --force plugins.entries.nasa-sky.settings.api_key "..."
```

## Tools

### `nasa_status`

No arguments. Reports the key source without revealing the key:

```json
{
  "ok": true,
  "configured": true,
  "api_key_source": "default:DEMO_KEY",
  "demo_key": true,
  "services": {
    "apod": "https://api.nasa.gov/planetary/apod",
    "neos": "https://api.nasa.gov/neo/rest/v1/feed",
    "mars": "https://api.nasa.gov/mars-photos/api/v1/rovers/{rover}/photos"
  },
  "rovers": ["curiosity", "opportunity", "spirit", "perseverance"],
  "default_rover": "curiosity",
  "request_timeout_seconds": 20,
  "notes": "…"
}
```

`api_key_source` is `settings.api_key`, `env:NASA_API_KEY`, `secrets:NASA_API_KEY` or
`default:DEMO_KEY`. Key resolution: a non-`DEMO_KEY` `api_key` setting wins; when the
setting is left at `DEMO_KEY`, `NASA_API_KEY` from the environment or profile secrets is
used; otherwise `DEMO_KEY`.

### `nasa_apod`

| Argument | Type | Default | Meaning |
|---|---|---|---|
| `date` | string \| null | `null` | Optional `YYYY-MM-DD` between 1995-06-16 and today (UTC); omit for today |

Calls `GET https://api.nasa.gov/planetary/apod?api_key=<key>&date=<date>` (date omitted
when not given). Returns:

```json
{
  "ok": true,
  "service": "apod",
  "date": "2026-12-25",
  "title": "…",
  "media_type": "image",
  "url": "https://…",
  "hdurl": "https://…",
  "thumbnail_url": null,
  "copyright": "…",
  "explanation": "…",
  "explanation_truncated": false,
  "service_version": "v1",
  "provider": "NASA APOD"
}
```

`explanation` is clipped to 4000 characters (`explanation_truncated` says whether it was
cut). Video entries may omit `hdurl` and include `thumbnail_url`. Invalid dates and NASA
errors return a `ToolError` with a reason.

### `nasa_neos`

| Argument | Type | Default | Meaning |
|---|---|---|---|
| `start_date` | string \| null | `null` | Optional range start `YYYY-MM-DD` |
| `end_date` | string \| null | `null` | Optional range end `YYYY-MM-DD` |

Defaults: both omitted → today (UTC) for both; only `start_date` → end equals start;
only `end_date` → start equals end. The window may span at most **7 days**; longer or
reversed windows are rejected. Calls
`GET https://api.nasa.gov/neo/rest/v1/feed?start_date=&end_date=&api_key=`.

Returns `{ok, service, start_date, end_date, element_count, returned, truncated, dates,
objects, provider}`. `objects` is capped at 50 (sorted by close-approach epoch) and each
object is normalized to:

```json
{
  "id": "2460002",
  "name": "(2026 CD2)",
  "hazardous": true,
  "diameter_min_km": 0.2,
  "diameter_max_km": 0.5,
  "close_approach_date": "2026-12-30",
  "close_approach_epoch": 1798641600000,
  "miss_distance_km": 5000000.0,
  "miss_distance_lunar": 13.0,
  "relative_velocity_kph": 72000.0,
  "orbiting_body": "Earth",
  "nasa_url": "https://ssd.jpl.nasa.gov/…"
}
```

`dates` maps each day to its object count (from the full response); `element_count` is
NASA's total; `truncated` is true when NASA returned more objects than the 50-object cap.

### `nasa_mars`

| Argument | Type | Default | Meaning |
|---|---|---|---|
| `rover` | `curiosity` \| `opportunity` \| `spirit` \| `perseverance` | `curiosity` | Rover |
| `sol` | int \| null | `null` | Optional Martian solar day (0–100000) |
| `limit` | int 1–25 | `10` | Maximum photos |

Calls
`GET https://api.nasa.gov/mars-photos/api/v1/rovers/{rover}/photos?sol=<n>&api_key=<key>`
(`sol` omitted when not supplied). Returns `{ok, service, rover, sol, limit, count,
photos, provider}`; each photo is normalized to `{id, sol, earth_date, camera,
camera_full_name, img_src, rover}`. Invalid rover/sol/limit and NASA errors return a
`ToolError` with a reason (including `rate_limited` for HTTP 429).

## CLI

```bash
eva nasa                                                    # usage
eva nasa status [--json]
eva nasa apod [--date YYYY-MM-DD] [--json]
eva nasa neos [--start-date YYYY-MM-DD] [--end-date YYYY-MM-DD] [--json]
eva nasa mars [--rover curiosity|opportunity|spirit|perseverance] [--sol N] [--limit N] [--json]
```

Errors exit `1` with an `✗ …` line.

## Settings and keys

| Setting | Default | Meaning |
|---|---|---|
| `api_key` | `DEMO_KEY` | NASA Open API key; `DEMO_KEY` is rate-limited and shared |
| `request_timeout_seconds` | `20` | Per-request timeout (5–120) |

Key resolution: non-`DEMO_KEY` setting → `NASA_API_KEY` env / declared secret (when the
setting is `DEMO_KEY`) → `DEMO_KEY`. Keys are never logged, returned by status or
included in error messages; provider messages are redacted. HTTP 429 is reported as
`rate_limited`. Plugin settings live in `config.yaml` in plain text — prefer
`NASA_API_KEY` in the environment or profile `.env` for a real key.

## Data sources, terms and disclosure

- **Network**: read-only HTTPS GETs to `api.nasa.gov` only, via stdlib `urllib` with
  explicit timeout and body cap. No telemetry, no subprocesses, no background jobs, no
  self-updating, nothing written to disk.
- **Data sent**: the query parameters and API key are sent to NASA only when a tool is
  called.
- **DEMO_KEY**: NASA's public demo key is shared and strictly rate-limited; HTTP 429
  responses are surfaced honestly rather than hidden or retried in a loop.
- **Accuracy**: APOD, NeoWs and Mars photo metadata are as published by NASA and may
  lag, omit entries or change; NeoWs close-approach data is not a safety or impact
  prediction. Mars photos are limited to the first page the endpoint returns (up to
  `limit`, max 25).
- **Media and attribution**: NASA imagery and media may be subject to NASA media usage
  guidelines; APOD `copyright` credits a third-party owner when present — honour it.
  NeoWs `nasa_url` links to JPL's Small-Body Database.

## Tests

Fully offline (fake fetcher replaces `store.fetch_json`, `urllib.request.urlopen` is
monkeypatched for transport tests; no network, no subprocesses):

```bash
cd /srv/eva-agent
timeout 300 uv run --with pytest --no-project python -m pytest \
  /srv/eva-market/plugins/nasa-sky/tests -q
```

Coverage: manifest/CLI registration, key-source precedence and no-leak checks, APOD
dated/undated requests, clipping and date validation, NeoWs normalization/sorting,
date defaults, 7-day range validation, 50-object cap, Mars slicing/sol handling and
validation, 429 redaction, `ToolError` returns, TestHost tool calls and CLI output/exit
codes.

## Platform notes

Pure Python standard library; no OS-specific code. Works on Linux, macOS, Windows,
FreeBSD, NetBSD and Adamantium. Tested on NetBSD with Python 3.14.

## Files

| File | Role |
|---|---|
| `__init__.py` | `Plugin()` object and tool declarations |
| `tools.py` | `ToolParams` models and handlers returning `ToolError` |
| `store.py` | Key resolution, NASA API calls, date validation, normalization and caps |
| `cli.py` | `eva nasa …` formatting |
| `tests/` | Offline tests and test support module |
