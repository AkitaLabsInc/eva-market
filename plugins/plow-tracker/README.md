# Plow Tracker (Niagara-on-the-Lake)

Eva tools for the Town of Niagara-on-the-Lake (Ontario) Snow Plow Tracker — a public
Telus FOCUS citizen portal at <https://notl.focus511.com>.

- **Toolset:** `plows`
- **Tools:** `plows_status`, `plows_roads`, `plows_summary`

## Tools

| Tool | What it returns | Parameters |
|---|---|---|
| `plows_status` | Current plow/equipment positions (may be empty), the portal's own generation time and age, city/portal info and honest notes | `refresh` |
| `plows_roads` | Street-level service records: street name, segment count and per-operation states (`Plowing`, `Salt/ Sanding`, `Snow Clearing`, `Sidewalks`) translated from the portal's layer/operation/state codes, with a derived `state_category` (`serviced`, `no_recent_service`, `not_maintained`, `unknown`) | `street` (substring, accent/case-insensitive), `status` (category or state-label substring), `layer` (e.g. `Streets`, `Sidewalks`), `limit` (1–200), `refresh` |
| `plows_summary` | Portal overview: plow count, operation/layer breakdown, state totals and generation times | `refresh` |

## Data source

Each refresh discovers the portal through `POST https://notl.focus511.com/ajax/pfp_handler`
(cie 2235, portal 135) and then GETs:

- `/2235/portal-config-135.json` — label maps (`text_hash`) and layer/operation/state definitions
- `/2235/portal-geojson-135.json` — street and sidewalk segments with service-state codes
- `/2235/portal-equipment-135.json` — plow positions (empty when no plows are reporting)

No API key, account or cookie is used. The parsed snapshot (no geometry) is cached in
profile plugin state for `cache_ttl_seconds` (default 120 s); a failed refresh serves the
last snapshot with `stale=true` and the error attached.

## Settings

| Setting | Default | Notes |
|---|---|---|
| `cache_ttl_seconds` | 120 | Snapshot cache TTL; 0 disables. |
| `request_timeout_seconds` | 20 | Per-request timeout (1–120). |

## Honest limits

The Town calls this a **pilot service**: its disclaimer says the data is provided "as is"
and "as available" with a delayed display of serviced sections. The Town's snow-procedures
page says the tracker updates roughly every 15 minutes and covers servicing within the
past 48 hours. The plow positions feed is empty when no plows report. States such as
"No Recent Servicing" and "Not Town Maintained" are the Town's own labels; `state_category`
is derived by this plugin. Informational only — not a confirmation that a road is cleared
or safe.

## Disclosure

Read-only HTTPS requests to notl.focus511.com only, through Eva's HTTP service (or a
public-address-guarded urllib fallback). Nothing written outside plugin state; no
subprocesses, no telemetry, no background jobs.

## Development

```sh
uv run --no-project --with pytest --with pydantic python -m pytest tests -q
eva plugins validate plugins/plow-tracker --require-sdk
eva plugins doctor plugins/plow-tracker
```

121 offline tests with saved fixtures (config, geojson, equipment, discovery reply).
