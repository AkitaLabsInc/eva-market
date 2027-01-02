# avalanche-watch

Eva plugin `avalanche-watch` — backcountry avalanche safety: Avalanche Canada forecast regions, current avalanche forecasts and 3-day mountain weather context. See `plugin.yaml`.

Tools (`avalanche-watch` toolset): `avalanche_status`, `avalanche_regions`, `avalanche_forecast`, `avalanche_weather`.
CLI: `eva avalanche status|regions|forecast|weather`.

## Sources (verified live 2027-01-02)

| Source | Endpoint | Keyless | Observed |
| --- | --- | --- | --- |
| Avalanche Canada areas | `https://api.avalanche.ca/forecasts/en/areas` | yes | HTTP 200, GeoJSON FeatureCollection, 25 features (~173 KB) |
| Avalanche Canada metadata | `https://api.avalanche.ca/forecasts/en/metadata` | yes | HTTP 200, 25 region objects (~38 KB): product {slug, type, title, id}, area {id, name, bbox}, icons[].ratings {alp, tln, btl}, centroid, url, owner, highestDanger |
| Avalanche Canada products | `https://api.avalanche.ca/forecasts/en/products` | yes | HTTP 200, 25 full forecasts (~205 KB) |
| Avalanche Canada single product | `https://api.avalanche.ca/forecasts/en/products/{slug}` | yes | HTTP 200 (~7 KB); 404 for unknown slugs |
| Avalanche Canada point product | `https://api.avalanche.ca/forecasts/en/products/point?lat=&long=` | yes | HTTP 200 (note the `long` parameter name) |
| Open-Meteo forecast | `https://api.open-meteo.com/v1/forecast` | yes | HTTP 200; `daily=temperature_2m_max,temperature_2m_min,snowfall_sum,wind_speed_10m_max&hourly=freezing_level_height&timezone=auto&forecast_days=3` |

Caveats from the live probe:

- `docs.avalanche.ca` did **not resolve** from the Eva host on 2027-01-02 (DNS), so the endpoint contracts in this plugin were verified against the live API responses themselves. The Avalanche Canada developer page (`https://avalanche.ca/developers/docs`) and data-sharing policy (`https://avalanche.ca/data-sharing-policy`) mention account/API-key terms; the public forecast endpoints above answered without a key when probed. Review the terms and credit the issuing agency before heavy use.
- Product payloads carry UUIDs in `area.name` (e.g. `afe9ffd1…`); display names come from `/metadata`. The plugin resolves names from metadata and falls back to `report.title` only if needed.
- `/metadata` has no province field. Regions therefore expose `province: null`, `agency` and `owner` (e.g. `Parks Canada`, `Avalanche Québec`, `Kananaskis`, `Avalanche Canada`). Region names are hyphen-joined subregion names (e.g. `Banff-East Side 93N-Field-Kootenay-Lake Louise-Little Yoho-LLSA-Sunshine-West Side 93N`), so exact matching is best done by `slug` or `id`.

## Configuration

| Setting | Default | Purpose |
| --- | --- | --- |
| `request_timeout_seconds` | 15 | Per-request timeout (1-120 s). |

No API key, account, or secret is used.

## Behaviour notes

- `avalanche_regions(query?)`: reads `/metadata`, normalizes each entry to `{id, slug, name, province, agency, owner, url, highest_danger, highest_danger_display, ratings, centroid, bbox, source}` and sorts by name. `query` matches name, agency, owner as a case-insensitive substring, and id/slug exactly. No match → `not_found`; overlong query → `invalid_query`.
- `avalanche_forecast(region)`: resolves `region` against `/metadata` in this order — (1) exact `slug`, `id` or `name` (case-insensitive), (2) name substring, (3) agency/owner substring. One match fetches `/products/{slug}`. Several matches return `{ok: true, ambiguous: true, query, count, choices: [{id, slug, name, agency, url}], note, safety}` (up to 12 choices) without fetching a product. No match → `not_found`; metadata region without a slug → `bad_upstream_response`; product 404 (out of season/withdrawn) → `not_found`.
  Normalized forecast: `{ok, region: {id, slug, name, agency, url}, issued, valid_until, timezone, forecaster, danger: {alpine, treeline, below_treeline}, danger_days: [{date, day, alpine, treeline, below_treeline}], problems: [{type, type_value, likelihood, size, aspects, elevation, description}], confidence: {rating, display, statements}, highlights, summaries: [{type, title, content}], terrain_advice, url, source, attribution, safety}`.
  - `danger` is the first entry of `danger_days` (the current day). Rating values come straight from the API (`low`, `moderate`, `considerable`, `high`, `extreme`, `norating`, `earlyseason`).
  - Problems: `type` is the display name; `likelihood` and `size` are the `graphic.alt` text for the `likelihood`/`size` factors; `aspects` and `elevation` split the `aspect`/`elevation` `graphic.alt` strings on commas into lists; `description` is the HTML-stripped comment.
  - HTML is stripped and entities decoded from `highlights`, problem comments, summary content and terrain advice. Highlights cap at 1,200 chars, summaries at 800, problem descriptions at 800, terrain advice items at 600.
- `avalanche_weather(lat, lon)`: validates coordinates (lat -90..90, lon -180..180; non-numeric/NaN/booleans → `invalid_coordinates`) and calls Open-Meteo with the fixed 3-day request above. Returns `{ok, requested: {latitude, longitude}, latitude, longitude, elevation_m, timezone, daily: [{date, tmax_c, tmin_c, snowfall_cm, wind_max_kmh, freezing_level_max_m}], freezing_level_max_m, freezing_level_by_day, source, url, attribution, note, safety}`. `freezing_level_max_m` per day is the maximum non-null hourly `freezing_level_height` for that date; `freezing_level_max_m` at top level is the maximum across the response. Missing hourly data → null. Attribution is `Weather data by Open-Meteo.com (CC BY 4.0)`.

## Safety

**Forecasts are guidance only and can change quickly.** Always check the current official forecast at avalanche.ca before heading out; carry a transceiver, probe and shovel; travel with trained partners; get avalanche training. This plugin is not a substitute for training, local observation, or professional advice.

- `avalanche_weather` is mountain weather context (model data at a coordinate/elevation), **not** an avalanche forecast. Pair it with `avalanche_forecast` for the region.
- Check `issued`/`valid_until`: an old forecast may no longer describe conditions.
- Credit Avalanche Canada and the issuing agency (e.g. Parks Canada, Avalanche Québec, Kananaskis) and link avalanche.ca when sharing forecast content.

## Transport and privacy

- Stdlib `urllib` only: HTTPS, descriptive User-Agent `Eva Avalanche Watch/0.1 (contact@example.invalid)`, per-request timeout, 4 MiB JSON cap, gzip bodies accepted.
- No telemetry, subprocesses, extra dependencies or local files; requests go only to `api.avalanche.ca` and `api.open-meteo.com`.

## Tests

Offline tests use an injected fake fetcher or a monkeypatched `urllib.request.urlopen`; no test touches the network. From the Eva checkout:

```
cd /srv/eva-agent
timeout 300 uv run --with pytest --no-project python -m pytest \
  /srv/eva-market/plugins/avalanche-watch/tests -q
```
