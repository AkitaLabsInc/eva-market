# Traffic (Ontario 511)

Ontario 511 traffic, roadwork, road conditions and alerts for Eva — keyless, read-only.

- **Toolset:** `traffic`
- **Tools:** `traffic_events`, `traffic_construction`, `traffic_conditions`, `traffic_alerts`
- **CLI:** `eva traffic events|construction|conditions|alerts`

## What it covers

| Tool | What it returns | Filters |
|---|---|---|
| `traffic_events` | Active incidents and incident closures from the 511on.ca `traffic` layer | `highway`, `region`, `kind` (`all`/`incidents`/`closures`), `query`, `limit` (1–200, default 25), `offset`, `refresh` |
| `traffic_construction` | Current/future roadwork notices and capital construction projects | `kind` (`all`/`roadwork`/`projects`), `highway`, `region`, `query`, `limit`, `offset`, `refresh` |
| `traffic_conditions` | Winter road conditions: condition, visibility, drifting, by highway segment | `highway`, `region`, `condition`, `query`, `limit`, `offset`, `refresh` |
| `traffic_alerts` | Ontario 511 ticker alerts plus the site-wide emergency banner | `region`, `high_importance_only`, `query`, `limit`, `offset`, `refresh` |

Regions: `Central`, `Eastern`, `Northeastern`, `Northwestern`, `Southwestern`.

Every result carries `attribution` (`Ontario 511 (https://511on.ca) — Open Government Licence - Ontario`), a `feed` block (source layer, fetched time, `stale`, `cache_error`) and `total`/`count`/`offset`/`limit`.

## Data sources

- Keyless public list layers: `POST https://511on.ca/List/GetData/traffic|Roadwork|ConstructionProjects|RoadConditions` with `{"draw":1,"start":N,"length":100}` (100 rows per response, paged automatically).
- Keyless alerts: `GET https://511on.ca/Alert/GetUpdatedAlerts?lang=en`, `GET https://511on.ca/Alert/GetEmergencyAlert?lang=en`.
- Optional developer API: when `ONTARIO_511_API_KEY` is set in the profile `.env`, the plugin tries the documented `/api/v2/get/event`, `/api/v2/get/constructionprojects`, `/api/v3/get/roadconditions`, `/api/v2/get/alerts` first and falls back to the public feeds (recording a notice) if the key fails.

## Settings

| Setting | Default | Notes |
|---|---|---|
| `cache_ttl_seconds` | 120 | Each dataset (events, construction, conditions, alerts) is cached in profile plugin state; 0 disables caching. A failed refresh serves the last cached reading with `stale=true` and `cache_error`. |
| `request_timeout_seconds` | 15 | Per-request HTTP timeout (1–120). |

## Disclosure

Read-only HTTPS requests to 511on.ca only, through Eva's HTTP service (or a public-address-guarded urllib fallback when no services object is present). No other hosts, no personal data sent, no files written, no subprocesses, no telemetry. The optional API key lives in the profile `.env` via Eva secrets and is never logged or echoed. Ontario 511 data is published under the **Open Government Licence - Ontario**; no Ontario 511 logo is used or bundled. Feeds may lag, omit updates or be unavailable (the feed's own `is_full_closure` can contradict its description) — results are informational, not for safety-critical, operational or legal use.

## Development

```sh
uv run --no-project --with pytest --with pydantic python -m pytest tests -q
eva plugins validate plugins/traffic --require-sdk
eva plugins doctor plugins/traffic
```

Tests are offline: paged fixtures captured from the live 511on.ca layers and alert endpoints plus the developer API shapes.
