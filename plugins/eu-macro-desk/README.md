# eu-macro-desk

Eva plugin `eu-macro-desk` — Eurostat and ECB macro data with validated filters and
bounded summaries. Toolset `eu-macro-desk`: `macro_status`, `eurostat_dataset`,
`ecb_series`. CLI: `eva eu-macro status|eurostat|ecb`. No API key.

## Sources — verified live 2027-01-02

| Source | Endpoint | Verified result |
|---|---|---|
| Eurostat dissemination API | `GET https://ec.europa.eu/eurostat/api/dissemination/statistics/1.0/data/{dataset}?format=JSON&lang=EN&geo=...&coicop=...&lastTimePeriod=...` | HTTP 200, JSON-stat 2.0. `geo`, `coicop`, `sinceTimePeriod`, `lastTimePeriod` filters returned values (e.g. `prc_hicp_manr?geo=DE&coicop=CP00`). |
| ECB Data Portal (SDMX 2.1) | `GET https://data-api.ecb.europa.eu/service/data/{flowRef}/{key}?format=jsondata&startPeriod=&endPeriod=` | HTTP 200, SDMX-JSON 2.1 (`application/vnd.sdmx.data+json`). `EXR/D.USD.EUR.SP00.A` with `startPeriod`/`endPeriod` and `lastNObservations` worked. `dataflow/ECB?format=jsondata` returned SDMX-ML instead, so dataflow listing is not exposed. |

## Tools

- `macro_status` — endpoints, verified notes, settings and limits (no network).
- `eurostat_dataset(dataset, filters?, limit?)` — queries a Eurostat dataset. `filters`
  must use the allowlist: `geo`, `time`, `sinceTimePeriod`, `untilTimePeriod`,
  `lastTimePeriod`, `unit`, `freq`, `sex`, `age`, `coicop`, `na_item`, `s_adj`,
  `indic_bt`, `nace_r2`, `currency`, `bop_item`, `geoLevel`. Values are validated codes
  (comma-separated for several). When no time filter is given, `lastTimePeriod` defaults
  to `default_latest_periods` (8). JSON-stat is decoded to
  `{period, value, codes, labels}` observations (latest `limit`, default 24, max 100);
  dimension categories are capped at 40 labels with `category_count`.
- `ecb_series(flow_ref, key, start?, end?, limit?, max_series?)` — queries the ECB Data
  Portal SDMX-JSON 2.1 API. `key` is the dotted dimension key (`D.USD.EUR.SP00.A`).
  Returns at most `max_series` series (default 5, max 20) with the latest `limit`
  non-null observations each (default 24, max 100).

## Settings

- `timeout_seconds` — per-request timeout, default 20 (1–60).
- `default_latest_periods` — Eurostat `lastTimePeriod` when no time filter is given,
  1–120 (8).
- `default_observations` — default observation cap, 1–100 (24).
- `default_max_series` — default ECB series cap, 1–20 (5).

## CLI

```
eva eu-macro status [--json]
eva eu-macro eurostat <dataset> [--geo CODES] [--time PERIODS] [--since PERIOD]
       [--until PERIOD] [--last-periods N] [--filters JSON] [--limit N] [--json]
eva eu-macro ecb <flow_ref> <key> [--start PERIOD] [--end PERIOD]
       [--limit N] [--max-series N] [--json]
```

## Behaviour and safety

- HTTPS only, fixed base URLs, query parameters validated against allowlists and
  URL-encoded, per-request timeout, 4 MB body cap, redirects refused.
- No credentials, telemetry, cache or subprocesses.
- Summaries only: latest observations, bounded series count, capped category labels.
  If the response is too large, the tool returns a `too_large` error and suggests
  narrowing filters or the time range.
- A valid query that matches no values returns `total`/`series_total` 0 with a note;
  unknown flows/datasets surface the upstream HTTP status as a `ToolError`.
- Eurostat data: © European Union, source Eurostat (reuse under Eurostat's copyright
  policy, typically CC BY 4.0). ECB data: source ECB Data Portal; check the ECB's terms
  and cite the flow reference, key and period.

## Tests

Offline only (fake fetcher injected into the store / monkeypatched `urllib_fetch`):

```
cd /srv/eva-agent && uv run --with pytest --no-project python -m pytest /path/to/eva-market/plugins/eu-macro-desk/tests -q
```
