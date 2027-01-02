# nature-desk

Eva plugin `nature-desk` — keyless biodiversity observations, taxa and
observation details from the
[iNaturalist public API v1](https://api.inaturalist.org/v1/docs/), with **no API
key**.

## Install

```bash
eva plugins install nature-desk --enable
# or from a checkout:
eva plugins validate /srv/eva-market/plugins/nature-desk --require-sdk
```

Requires Eva `>=1.1.0`. No Python dependencies beyond the standard library and
`hermes_sdk`; no API key, account or settings are required.

## Tools (toolset `nature-desk`)

| Tool | Arguments | Returns |
|---|---|---|
| `nature_status` | none | `{ok, plugin, version, keyless, verified_on, sources, coverage, limits, settings, timeout_seconds, user_agent, attribution, licence, caveats, notes}` — endpoints, limits, licence notes, no network |
| `nature_nearby` | `lat`, `lon`, optional `radius_km` (0.1–50, default 5), `taxon_name`, `quality` (`research` default, `casual`, `needs_id`, `all`), `limit` (1–25, default 15) | `{ok, plugin, lat, lon, radius_km, taxon_name, quality, limit, count, total_results, results, source, verified_on, attribution, caveats}`; each result below |
| `nature_taxon` | `query` (name or numeric taxon id), optional `limit` (1–20, default 10) | `{ok, plugin, query, limit, count, total_results, results, source, verified_on, attribution, notes}`; each result below |
| `nature_observation` | `id` (positive integer) | Normalized detail dict below; `ToolError` `reason: "not_found"` for unknown ids |

### `nature_nearby` result shape

```json
{
  "id": 423097529,
  "observed_on": "2027-01-01",
  "common_name": "Mallard",
  "scientific_name": "Anas platyrhynchos",
  "iconic_taxon": "Aves",
  "place_guess": "South Riverdale, Toronto, ON, Canada",
  "lat": 43.6338623072,
  "lon": -79.3281924651,
  "user": "stef_osteoglossidae",
  "url": "https://www.inaturalist.org/observations/423097529",
  "photo_url": "https://static.inaturalist.org/photos/780419964/medium.jpg",
  "quality_grade": "research",
  "licence": null,
  "obscured": false
}
```

- `lat`/`lon` are parsed from iNaturalist's `location` string (falling back to
  `geojson` coordinates) and may be obscured for sensitive taxa.
- `photo_url` is the first photo upgraded from `square` to `medium` (max
  500 px) by replacing only the size qualifier; missing/non-HTTPS photos become
  `null`.
- `licence` is the observation's upstream `license_code` verbatim (`cc-by`,
  `cc-by-nc`, `cc0`, …) or `null` when the observer set none (all rights
  reserved). Photo licences can differ from the observation licence.
- `quality` `all` omits `quality_grade` from the request; upstream rejects
  `quality_grade=all` (returns zero results), so the plugin never sends it.

### `nature_taxon` result shape

```json
{
  "id": 9083,
  "name": "Cardinalis cardinalis",
  "common_name": "Northern Cardinal",
  "rank": "species",
  "observations_count": 406109,
  "iconic_taxon": "Aves",
  "url": "https://www.inaturalist.org/taxa/9083"
}
```

### `nature_observation` detail shape

```json
{
  "id": 423202590,
  "species_guess": "Spotted at Bronte Creek",
  "taxon": {
    "id": 9083,
    "name": "Cardinalis cardinalis",
    "common_name": "Northern Cardinal",
    "rank": "species",
    "iconic_taxon": "Aves"
  },
  "observed_on": "2026-12-31",
  "place_guess": "…",
  "description_short": "Spotted at Bronte Creek",
  "description_truncated": false,
  "photos": [
    {
      "url": "https://static.inaturalist.org/photos/…/medium.jpg",
      "licence": null,
      "attribution": "(c) …, all rights reserved"
    }
  ],
  "url": "https://www.inaturalist.org/observations/423202590",
  "licence": null,
  "quality_grade": "research",
  "lat": 43.0,
  "lon": -79.0,
  "user": "…",
  "obscured": false,
  "source": "iNaturalist",
  "verified_on": "2027-01-02"
}
```

- `description_short` strips HTML, collapses whitespace and is capped at 1000
  characters (`description_truncated: true` when shortened). Missing
  descriptions are `null`.
- `photos` uses medium-size HTTPS URLs; each entry keeps the photo's own
  `licence` (upstream `license_code`, may be `null`) and `attribution`.
- Unknown ids return HTTP 200 with `results: []` upstream; the plugin maps that
  to `ToolError` `reason: "not_found"`.

## CLI

```text
eva nature status [--json]
eva nature nearby LAT LON [--radius-km N] [--taxon NAME] [--quality research|casual|needs_id|all] [--limit N] [--json]
eva nature taxon QUERY [--limit N] [--json]
eva nature observation ID [--json]
```

CLI failures exit `1` with an `✗ …` message; success exits `0`. `eva nature`
prints usage. No built-in or other plugin CLI command named `nature` was found
in the static CLI inventory when built; if one ever appears, the root can fall
back to `nature-desk`.

## API notes (verified live 2027-01-02)

- **Observation search**: `GET https://api.inaturalist.org/v1/observations`
  with `lat`, `lng`, `radius` (**kilometres**, confirmed in the API's Swagger
  spec), `per_page`, `order_by=observed_on`, optional `taxon_name` and
  `quality_grade=research|casual|needs_id`. Omitting `quality_grade` returns all
  grades; `quality_grade=all` is not a valid value and returns zero results.
  Response: `{total_results, page, per_page, results}`; each result carries
  `id`, `observed_on`, `species_guess`, `place_guess`, `location` (`"lat,lon"`),
  `geojson`, `quality_grade`, `obscured`, `license_code`, `photos[]` (with
  `url`, `license_code`, `attribution`) and `taxon{id, name,
  preferred_common_name, iconic_taxon_name, rank}`. Live per-page payloads are
  sizeable (~120 KB for 3 results); the plugin caps responses at 8 MiB.
- **Observation detail**: `GET https://api.inaturalist.org/v1/observations/{id}`
  returns the same `{total_results, page, per_page, results}` wrapper; a
  missing id returns HTTP 200 with `results: []`. Non-numeric ids return HTTP
  422 upstream and are rejected locally as `invalid_id`.
- **Taxon search**: `GET https://api.inaturalist.org/v1/taxa?q=&per_page=`
  searches names starting with the query (or an exact numeric id) and returns
  `{total_results, page, per_page, results}` with `id`, `name`,
  `preferred_common_name`, `rank`, `observations_count`, `iconic_taxon_name`.
  Taxon detail `GET https://api.inaturalist.org/v1/taxa/{id}` also works (not
  exposed as a tool).
- **Places**: `/v1/places?q=` is **not** a route (HTTP 404, `Cannot GET
  /v1/places`). `GET https://api.inaturalist.org/v1/places/autocomplete?q=`
  works keyless (`{total_results, page, per_page, results}` with `id`, `name`,
  `display_name`, `place_type`) and is listed in `nature_status`, but these
  four tools do not need places.
- **Photo sizes**: iNaturalist serves `square`, `thumb`, `small`, `medium`
  (max 500 px), `large` (max 1024 px) and `original` (max 2048 px) by replacing
  only the size qualifier in the URL. The hosting domain reflects licensing:
  `inaturalist-open-data` photos are open-licensed; `static.inaturalist.org`
  photos are not.
- **Throttling**: iNaturalist throttles at 100 requests/minute and asks callers
  to keep to ≤60/minute and under 10,000/day. Each tool call makes one request;
  HTTP 429 maps to `rate_limit`.

## Attribution, licence and caveats

- **Citizen science, not authoritative.** Observations are contributed by the
  public and identifications are community consensus. IDs can be wrong or
  tentative, especially `needs_id` records and species-level guesses. Research
  grade is a community quality signal, not a guarantee; `species_guess` is the
  observer's guess, not an identification.
- **Licences vary per record.** Each observer chooses an observation licence
  (e.g. CC0, CC BY, CC BY-NC) or none; `license_code: null` means no open
  licence (all rights reserved). Each photo has its own `license_code` and
  attribution; photos on `inaturalist-open-data` are open-licensed, photos on
  `static.inaturalist.org` are not. **Do not claim all iNaturalist data is
  openly licensed** — check each observation and photo before reuse.
- **Locations can be obscured.** Sensitive taxa may have obscured coordinates
  (`obscured: true`); `place_guess` is free text, not an administrative
  boundary.
- **Common names vary** by locale and place preference; use the scientific name
  for clarity.
- **Not for safety-critical use.** Do not use for emergency, navigation, legal,
  medical or biosecurity decisions; consult local experts or official
  authorities.
- **This plugin's code is MIT.** Attribution: iNaturalist —
  https://www.inaturalist.org.

## Privacy and disclosure

- Explicit calls perform HTTPS GET requests to `api.inaturalist.org` only, with
  User-Agent `Eva Nature Desk/0.1 (contact@example.invalid)` and a request
  timeout (`request_timeout_seconds`, 1–120 s, default 15).
- No API keys, accounts, cookies, telemetry, subprocesses or local file writes.
  Nothing is cached or logged by the plugin.
- No requests are made by `nature_status`.

## Settings (`plugins.entries.nature-desk.settings`)

| Key | Default | Meaning |
|---|---|---|
| `request_timeout_seconds` | `15` | Per-request timeout, clamped 1–120 |
| `default_nearby_limit` | `15` | `nature_nearby` limit when omitted, clamped 1–25 |
| `default_taxon_limit` | `10` | `nature_taxon` limit when omitted, clamped 1–20 |

Set with e.g. `eva config set --force plugins.entries.nature-desk.settings.default_nearby_limit 10`.

## Tests

Offline only — fixtures under `tests/fixtures/` plus a fake fetcher or
monkeypatched `urllib.request.urlopen`; no test touches the network.

```bash
cd /srv/eva-agent && timeout 300 env UV_CACHE_DIR=/srv/eva-home/cache/uv \
  uv run --no-project --with pytest --with pydantic --python /usr/pkg/bin/python3.14 \
  python -m pytest /srv/eva-market/plugins/nature-desk/tests -q
```

## Platform notes

Pure Python standard library (`urllib`, `json`, `gzip`, `html.parser`,
`re`, `urllib.parse`) on Linux, macOS, Windows, FreeBSD, NetBSD and Adamantium;
no compiled dependencies, no platform-specific code.
