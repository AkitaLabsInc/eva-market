# statcan-desk

Eva plugin `statcan-desk` — Statistics Canada WDS and Bank of Canada Valet data with
normalized JSON. Toolset `statcan-desk`: `statcan_status`, `statcan_cube`,
`statcan_vectors`, `boc_series`, `boc_lists`. CLI:
`eva statcan status|cube|vectors|boc|boc-lists`. No API key.

## Sources — verified vs documented (probed 2027-01-02)

| Source | Endpoint | Status |
|---|---|---|
| Bank of Canada Valet | `GET https://www.bankofcanada.ca/valet/observations/{series}/json?start_date=&end_date=` and `GET .../valet/lists/{series,groups}/json` | **Verified live.** HTTP 200 for `FXUSDCAD` observations and the 3.7 MB series list. The format is a **path segment** (`/json`), not a `.json` suffix — `/observations/FXUSDCAD.json` returns 404. Multiple series are comma-separated. |
| Statistics Canada WDS | `POST https://www150.statcan.gc.ca/t1/wds/rest/getCubeMetadata` body `[{"productId": N}]`; `POST .../getDataFromVectorsAndLatestNPeriods` body `[{"vectorId": N, "latestN": n}]`; `GET .../getAllCubesListLite` | **Documented, not live-verified from this host.** Paths and bodies match the official WDS User Guide (v1.6, January 2025); live requests returned HTTP 403 "Security Check" on 2027-01-02. `statcan_status(probe=true)` reports current reachability. |

## Tools

- `statcan_status(probe=false)` — sources, verified notes and settings; `probe=true`
  makes one light request to each source and reports reachability without raising.
- `statcan_cube(product_id)` — cube metadata from WDS `getCubeMetadata`: titles, date
  range, frequency, series/datapoint counts, subjects, surveys, dimensions (member names
  capped at 40), footnotes and table URL.
- `statcan_vectors(vector_ids, latest_n?)` — latest points from WDS
  `getDataFromVectorsAndLatestNPeriods` for up to 20 comma-separated vector ids. Each
  point keeps the published `value`, plus `value_scaled` applying `decimals` and
  `scalarFactorCode` (0 units … 9 billions) when numeric.
- `boc_series(series, start?, end?, limit?)` — Valet observations for up to 10 series,
  normalized to `{series: [{label, unit, frequency}], observations: [{date, values}]}`.
  `limit` (default 60, max 500) keeps the most recent observations when truncated.
- `boc_lists(kind=series|groups, query?, limit?)` — search the Valet series/group list;
  the full series list is several MB, so filter and keep `limit` small.

## Settings

- `timeout_seconds` — per-request timeout, default 20 (1–60).
- `default_latest_n` — default periods per vector for `statcan_vectors`, 1–25 (5).
- `default_boc_limit` — default observation cap for `boc_series`, 1–500 (60).

## CLI

```
eva statcan status [--probe] [--json]
eva statcan cube <product_id> [--json]
eva statcan vectors <vector_ids> [--latest-n N] [--json]
eva statcan boc <series> [--start YYYY-MM-DD] [--end YYYY-MM-DD] [--limit N] [--json]
eva statcan boc-lists [--kind series|groups] [--query TEXT] [--limit N] [--json]
```

## Behaviour and safety

- HTTPS only, fixed base URLs, timeout and an 8 MB response cap, redirects refused.
- No credentials, telemetry, cache or subprocesses.
- WDS is rate limited (about 50 requests/s server-wide, 25/s per IP); Valet lists are
  large — batch vector ids modestly and use `query`/`limit` on lists.
- Statistics Canada values can be suppressed symbols (`..`, `x`, `F`, …); those are
  returned as published and no `value_scaled` is produced.
- Terms: Statistics Canada Open Licence applies to WDS data; Bank of Canada Valet data
  is subject to the Bank's terms (`terms_url` returned with observations). Cite the
  source and table/series id.

## Tests

Offline only (fake fetcher injected into the store / monkeypatched `urllib_fetch`):

```
cd /srv/eva-agent && uv run --with pytest --no-project python -m pytest /path/to/eva-market/plugins/statcan-desk/tests -q
```
