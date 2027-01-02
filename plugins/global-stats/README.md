# global-stats

Eva plugin `global-stats` — keyless development and health statistics from the World Bank Indicators API v2 and the WHO Global Health Observatory (GHO) OData API. Four tools on the `global-stats` toolset (`global_status`, `global_countries`, `global_indicators`, `global_data`) and `eva global status|countries|indicators|data`. Tests: `uv run --with pytest --no-project python -m pytest /path/to/eva-market/plugins/global-stats/tests -q`.

## Endpoints

- World Bank: `https://api.worldbank.org/v2` — `/country?format=json&per_page=300`, `/indicator?format=json&per_page=&page=`, `/indicator/{code}?format=json`, `/country/{iso3}/indicator/{code}?format=json&per_page=&date=`.
- WHO GHO: `https://ghoapi.azureedge.net/api` — `/Indicator?$select=IndicatorCode,IndicatorName`, `/Indicator?$filter=IndicatorCode eq '<code>'`, `/{IndicatorCode}?$filter=SpatialDim eq '<ISO3>'&$orderby=TimeDim desc&$top=`.
- User-Agent `Eva Global Stats/0.1`; HTTPS only; per-request timeout default 45 s (setting `request_timeout_seconds`); 8 MiB response cap; keyless; no telemetry, subprocesses or local files.

## Live probe 2027-01-02

- World Bank `/country?format=json&per_page=300`: HTTP 200, 296 entries in one page (`[meta, rows]`).
- World Bank `/indicator?format=json&per_page=100`: 29,544 indicators across 296 pages. `q=` and `search=` are ignored; there is no server-side indicator text search. Exact `/indicator/{code}` lookups work; invalid codes return HTTP 200 with `[{message: [...]}]`. `global_indicators(source="wb")` therefore uses live exact-code lookup plus a curated snapshot of common indicators for text queries.
- World Bank `/country/CAN/indicator/NY.GDP.MKTP.CD?format=json`: `[meta, data]`, meta has `lastupdated`; values newest-first. One live request took ~22.6 s, so the default timeout is 45 s.
- WHO GHO `/api/Indicator?$select=IndicatorCode,IndicatorName`: 3,099 indicators (~366 KB). `$filter`, `$select`, `$orderby`, `$top` and `contains()` work; `substringof` returns HTTP 400; field names are case-sensitive (`SpatialDim`, `TimeDim`, `NumericValue`, `Dim1`, `Low`, `High`, `Date`). Unknown indicator codes return HTTP 404 with an empty body. WHO rows can be disaggregated (e.g. `Dim1` = `SEX_BTSX`/`SEX_FMLE`/`SEX_MLE`).

## Codespaces and limits

World Bank codes look like `NY.GDP.MKTP.CD`; WHO GHO codes look like `WHOSIS_000001`. They are not interchangeable — cross-source codes return a `ToolError` that points to the other source. Countries limit 1–100 (default 20); indicators 1–50 (default 20); data 1–20 most-recent observations (default 20); years 1900–2100. Country must be a 3-letter ISO3 code (aggregates are not accepted by `global_data`).

## Attribution and caveats

World Bank open data is generally CC BY 4.0 (unless metadata says otherwise): attribute The World Bank and its data providers, do not imply endorsement — https://data.worldbank.org/summary-terms-of-use. WHO GHO data is © WHO; the GHO API page states no licence and WHO terms restrict commercial redistribution (WHO publications are typically CC BY-NC-SA 3.0 IGO) — verify WHO terms before reuse: https://www.who.int/data/gho/info/gho-odata-api. Both sources publish annual/periodic statistics with publication lags; the latest year varies and data are not real-time. Definitions differ across sources; check before comparing. Code is MIT licensed.
