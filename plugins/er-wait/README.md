# er-wait

Eva plugin `er-wait` — Canadian emergency-room wait times and closures (toolset `er-wait`: `er_status`, `er_hospitals`, `er_now`, `er_closures`) plus the `eva er status|hospitals|now|closures` CLI.

## Sources (verified live 2027-01-02)

| Source | Role | Auth | Coverage |
|---|---|---|---|
| **Alberta Health Services (AHS)** `https://www.albertahealthservices.ca/Webapps/WaitTimes/api/waittimes` | Official Alberta ED wait times | None (keyless) | Alberta: 7 city zones (`Calgary`, `Edmonton`, `RedDeer`, `Lethbridge`, `MedicineHat`, `GrandePrairie`, `FortMcMurray`), `Emergency` and `Urgent` categories |
| **ERstat API v1** `https://erstat.ca/api/v1` | Third-party closures, disruptions, coverage and per-hospital waits | `X-API-Key`; free key for `/closures` and `/coverage`, research/commercial key for `/waits` | Canada-wide per ERstat; coverage varies |
| **Ontario Health** `https://ontariohealth.ca/system/reporting/performance/time-spent-in-emergency-departments` | Link/notes only | — | Not scraped; no clean public JSON API found |

Live probe notes (2027-01-02):

- AHS returned HTTP 200 JSON: 7 zones, 29 rows; `WaitTime` is `"X hr Y min"` or `"Wait times unavailable"`; `SiteOpen` was `false` for every row and is ignored. The feed publishes no per-row timestamp.
- ERstat OpenAPI (`https://erstat.ca/api/v1/openapi.json`) documents `GET /closures`, `/coverage`, `/waits` and `/history`; there is **no** separate facility-directory endpoint (waits rows carry `name`, `city`, `province`, `lat`, `lng`). Keyless probes returned HTTP 401 `api_key_required` for `/closures` and `/coverage`, and HTTP 403 `commercial_license_required` for `/waits`.
- ERstat's free tier is non-commercial and requires a visible link to erstat.ca (surface the returned `attribution`). A keyless embeddable widget exists at `https://erstat.ca/embed` but is not used here.

## Tools

| Tool | Arguments | Returns |
|---|---|---|
| `er_status` | none (no network) | Sources, verified notes, coverage provinces, key state, limits, timeout, cache TTL, disclaimers |
| `er_hospitals` | `province?`, `lat?`, `lon?`, `radius_km?`, `limit?` (1–25) | Normalized facilities; distance sort/filter when coordinates are given |
| `er_now` | `lat`, `lon` (required), `radius_km?` (1–100, default 50), `province?`, `limit?` (1–25) | Open ERs sorted by distance then wait, with `closures` listed separately |
| `er_closures` | `province?`, `limit?` (1–50) | Current ER closures and service disruptions (ERstat key required) |

Normalized facility rows:

`{province, facility_name, city, lat, lon, distance_km, wait_minutes, status, category, basis, notes, updated, source, source_url}`

- `wait_minutes` is `null` with a note when the source has no wait — the plugin never invents a number.
- `status` is `open`, `closed`, `disruption` or `unknown`; AHS rows with an unavailable wait become `status: "unknown"`.
- `category` is `Emergency` or `Urgent Care` for AHS (the feed's top-level keys
  are `Emergency` and `Urgent`), `null` for ERstat. `er_now` excludes AHS
  urgent-care rows from `results` and says so in `notes`; `er_hospitals` lists
  them with the category label.
- `basis` is `published` for AHS; ERstat rows carry `live`, `predicted`, `typical`, `closed` or `none` so modelled numbers are never presented as live readings.
- When an ERstat key is configured, AHS and ERstat rows are de-duplicated by province + normalized name: AHS stays authoritative for Alberta waits, while ERstat fills gaps (closure status, coordinates, non-Alberta rows, closure-only rows without coordinates).

Normalized closure rows (`er_closures`):

`{facility_name, province, city, status, details, updated, expected_reopen, source, source_url}`

## CLI

```
eva er status [--json]
eva er hospitals [--province XX] [--lat LAT --lon LON] [--radius KM] [--limit N] [--json]
eva er now --lat LAT --lon LON [--radius KM] [--province XX] [--limit N] [--json]
eva er closures [--province XX] [--limit N] [--json]
```

Errors exit 1 with `✗ …`.

## Configuration

| Setting | Default | Notes |
|---|---|---|
| `request_timeout_seconds` | `15` | Per-request timeout (1–120) |
| `cache_ttl_seconds` | `60` | In-process cache lifetime; `0` disables. Respects ERstat's ~60s closures / ~5 min coverage / ~30s waits edge caches |
| `erstat_api_key` | `""` | Optional ERstat key; falls back to `ERSTAT_API_KEY`. Sent only as `X-API-Key` to erstat.ca and never returned in status, results or errors |

Without an ERstat key, only Alberta (AHS) is available and responses are `partial: true` with an explanatory error. Requests for provinces outside Alberta raise `erstat_key_missing`.

## Data model and failure handling

- Partial failures set `partial: true` and collect human-readable `errors`; successful sources still return rows.
- If AHS fails and an ERstat key is present, ERstat rows are returned with `partial: true`. If ERstat has a free key only (`/waits` returns 403), closure rows are still returned when present; with no rows at all the tool returns a `ToolError` (`erstat_key_insufficient`).
- `er_now` / `er_hospitals` return `ToolError` when no source can answer (`source_unavailable`, `erstat_key_missing`), and `er_now` returns `invalid_location` when `lat`/`lon` are missing or invalid.
- Production transport is stdlib `urllib` only: HTTPS GET, per-request timeout, `User-Agent: Eva ER Wait/0.1 (contact@example.invalid)`, `urlencode`, gzip handling and a 4 MiB response cap. No telemetry, subprocesses, extra dependencies or local files.

## Safety and caveats

- **Not medical advice.** In an emergency call **911**; for health advice in Canada call **811**.
- AHS wait times are estimates from triage assessment to being seen by a physician — not total time in the ED — and do not apply to critically ill or injured patients.
- Wait times may lag, be unavailable or change quickly; triage decides priority.
- ERstat is a **third-party** public API, not an official health authority; closure reports may lag and modelled waits are flagged by `basis`.
- Ontario Health's page is link-only in this plugin and is not scraped.

## Tests

Offline only (fake fetcher / monkeypatched `urlopen`):

```
cd /srv/eva-agent && uv run --with pytest --no-project python -m pytest /srv/eva-market/plugins/er-wait/tests -q
```
