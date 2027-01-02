# recall-watch

Recall Watch for Eva — food and drug recall search (openFDA), VIN decoding and vehicle
recall campaigns (NHTSA), plus a local watchlist that re-checks saved searches and vehicles.

- **Tools** (toolset `recall`): `recall_status`, `recall_fda`, `recall_vin`, `recall_vehicle`, `recall_watchlist`
- **CLI**: `eva recall status | fda | vin | vehicle | watchlist`
- **Sources**: openFDA enforcement (public), NHTSA vPIC (public), NHTSA recalls (public)
- **Requires**: Eva `>=1.1.0`; standard library only

## Sources

| Source | Endpoint | Auth |
|---|---|---|
| openFDA food enforcement | `GET https://api.fda.gov/food/enforcement.json?search=&limit=` | none (optional `api_key` setting) |
| openFDA drug enforcement | `GET https://api.fda.gov/drug/enforcement.json?search=&limit=` | none (optional `api_key` setting) |
| NHTSA vPIC VIN decode | `GET https://vpic.nhtsa.dot.gov/api/vehicles/DecodeVinValues/{vin}?format=json` | none |
| NHTSA recalls by vehicle | `GET https://api.nhtsa.gov/recalls/recallsByVehicle?make=&model=&modelYear=` | none |

All four endpoints were checked live on 2027-01-02. Note for the NHTSA recalls endpoint:
the documented query parameter is **`modelYear`** — sending `year=` returns `Count: 0` with HTTP 200.

## Tools

### `recall_status`

Settings, limits, sources and watchlist size. No network request.

### `recall_fda`

| Argument | Type | Default | Meaning |
|---|---|---|---|
| `category` | `food` \| `drug` | `food` | openFDA enforcement dataset |
| `search` | string | `""` | openFDA search expression (empty = recent recalls) |
| `limit` | int 1–100 | `10` | Maximum recalls (clamped) |

`search` is passed to openFDA as-is after URL encoding. Examples:
`product_description:"water"`, `recalling_firm:"Acme"`, `classification:"Class I"`,
`status:"Ongoing"`. An openFDA `NOT_FOUND` (HTTP 404) response is a normal empty result
(`count: 0`, `total: 0`); malformed search syntax (HTTP 400) returns `invalid_query`.

Each recall: `recall_number, status, classification, product_type, product_description,
reason_for_recall, recalling_firm, report_date, recall_initiation_date,
center_classification_date, voluntary_mandated, distribution_pattern, state, country,
event_id, brands, generic_names`. Dates are normalised from `YYYYMMDD` to `YYYY-MM-DD`.
Returns `{source, category, search, limit, total, count, recalls}` where `total` is
`meta.results.total`.

### `recall_vin`

`vin` (required): 17 characters, letters/digits, no I, O or Q (validated before any
request, case-insensitive). Returns `{source, vin, vehicle, clean_decode, error_code,
error_text, additional_error_text}`. `vehicle` = `{vin, make, model, model_year, series,
trim, body_class, vehicle_type, fuel_type_primary, engine_hp, displacement_l,
plant_country, manufacturer}` (null when NHTSA has no value). `clean_decode` is true only
when NHTSA's `ErrorCode` is `0`; otherwise read `error_text`.

### `recall_vehicle`

| Argument | Type | Default | Meaning |
|---|---|---|---|
| `make` | string | required | Make as NHTSA spells it (e.g. `Toyota`) |
| `model` | string | required | Model as NHTSA spells it (e.g. `Camry`) |
| `year` | int | required | Model year, 1900–2100 |
| `limit` | int 1–100 | `20` | Maximum campaign rows (clamped) |

Matching is exact on make/model names, not fuzzy. Each recall: `campaign_number,
component, summary, consequence, remedy, notes, report_received_date, make, model,
model_year, manufacturer, park_it, park_outside, over_the_air_update`. `report_received_date`
is normalised from `MM/DD/YYYY` to `YYYY-MM-DD`. Empty results are a normal answer for an
unknown or misspelled make/model. Returns `{source, query, limit, total, count, recalls}`.

### `recall_watchlist`

Local SQLite watchlist (`recall.db` in the plugin data directory).

| Argument | Type | Default | Meaning |
|---|---|---|---|
| `action` | `list` \| `add` \| `remove` \| `check` | `list` | Operation |
| `kind` | `fda` \| `vehicle` | `null` | Item kind for `add` |
| `category` | `food` \| `drug` | `food` | openFDA category for `fda` items |
| `search` | string | `""` | openFDA search expression for `fda` items |
| `make`, `model` | string | `""` | Vehicle fields for `vehicle` items |
| `year` | int | `null` | Model year for `vehicle` items |
| `label` | string | `""` | Optional label (auto-filled when empty) |
| `id` | int | `null` | Item id for `remove` |
| `limit` | int 1–25 | `5` | Matches per item for `check` |

`add` deduplicates identical items (same kind and query/vehicle) and returns the existing
item with `created: false`. `check` runs every saved item against openFDA or NHTSA; an
upstream failure for one item is recorded under that item (`error`, `reason`) instead of
failing the whole call. Errors: `invalid_arguments`, `not_found`, `watchlist_full`,
`invalid_vin`, `invalid_query`, `rate_limited`, `network`, `http`.

## CLI

```bash
eva recall status [--json]
eva recall fda [SEARCH] [--category food|drug] [--limit N] [--json]
eva recall vin VIN [--json]
eva recall vehicle MAKE MODEL YEAR [--limit N] [--json]
eva recall watchlist --action add --kind fda --category food --search 'product_description:"soup"'
eva recall watchlist --action add --kind vehicle --make Toyota --model Camry --year 2020 --label "Family car"
eva recall watchlist --action list
eva recall watchlist --action check [--limit 5] [--json]
eva recall watchlist --action remove --id 1
```

CLI failures print `✗ <message>` and exit with status 1.

## Settings

| Key | Default | Meaning |
|---|---|---|
| `request_timeout_seconds` | `15` | Per-request timeout, 1–120 s |
| `fda_api_key` | `""` | Optional openFDA API key (higher rate limits); sent only to `api.fda.gov` as the `api_key` query parameter and never echoed |
| `max_watch_items` | `50` | Watchlist cap, 1–500 |

```bash
eva config set --force plugins.entries.recall-watch.settings.request_timeout_seconds 20
```

No API key is required for any tool. The openFDA key is optional and only lifts openFDA's
anonymous rate limit.

## Disclosure and limits

- **Fixed hosts only**: requests go to `api.fda.gov`, `vpic.nhtsa.dot.gov` and
  `api.nhtsa.gov` over HTTPS with stdlib `urllib`, a 15 s default timeout and a plugin
  User-Agent (`Eva Recall Watch/0.1`). Query parameters are built with
  `urllib.parse.urlencode`; no tool argument is ever treated as a URL. VINs are validated
  against `[A-HJ-NPR-Z0-9]{17}` before entering the path.
- **No telemetry, no subprocesses, no background jobs**, nothing written outside the
  plugin data directory (`recall.db` holds only watchlist rows the user saved).
- **Limits**: `limit` is clamped to 1–100 for FDA and NHTSA queries and 1–25 per item for
  watchlist checks. The NHTSA recalls endpoint can return more rows than requested; the
  result is sliced to `limit` and `total` reports NHTSA's `Count`.
- **Data caveats**: recalls are published by FDA and NHTSA on their own schedules and may
  be incomplete, lag, or be corrected. openFDA search syntax is its own query language —
  malformed expressions return `invalid_query` with the upstream message. Vehicle matches
  require NHTSA's exact make/model spelling. This is informational, not medical, legal,
  safety or repair advice. For a specific vehicle, also check NHTSA's VIN lookup at
  nhtsa.gov/recalls.

## Tests

Fully offline: an injected `FakeFetcher` returns canned JSON; no network is used.

```bash
cd /path/to/eva-agent
timeout 300 uv run --with pytest --no-project python -m pytest \
  /path/to/eva-market/plugins/recall-watch/tests -q
```

Coverage: manifest/tool/CLI declarations, openFDA query building and normalisation,
empty/404/400/429 handling, VIN validation and decode, NHTSA `modelYear` query and limit,
watchlist CRUD/duplicate/full/check isolation, tool `ToolError` returns and CLI exit codes.

## Files

| File | Role |
|---|---|
| `__init__.py` | `Plugin()`, tool declarations, `TOOLSET = "recall"` |
| `tools.py` | `ToolParams` models and handlers returning `ToolError` |
| `store.py` | Settings, urllib fetcher, endpoint calls, parsing, SQLite watchlist, `RecallError` |
| `cli.py` | `eva recall …` command registration and formatting |
| `plugin.yaml` | Manifest and config schema |
| `tests/` | Offline pytest suite |
