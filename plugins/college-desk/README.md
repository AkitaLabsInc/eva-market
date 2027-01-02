# college-desk

Eva plugin `college-desk` — US college data via the College Scorecard API. See `plugin.yaml` for the full manifest. Tests: `uv run --with pytest --no-project python -m pytest /path/to/eva-market/plugins/college-desk/tests -q`.

## Tools (toolset `college-desk`)

- `college_status` — endpoint, key readiness (personal key vs DEMO_KEY fallback), limits, fields and data caveats. No network.
- `college_search` — search `/v1/schools` by name (`query`), `state`, `ownership` (`public|private_nonprofit|private_forprofit`), zero-indexed `page` and `limit` (≤20).
- `college_detail` — one school by numeric Scorecard `id`, using the verified `?id=` filter endpoint (the path-style `/v1/schools/{id}` returned HTTP 404 on 2027-01-02).

## CLI

```
eva college status [--json]
eva college search [--query Harvard] [--state MA] [--ownership private_nonprofit] [--limit 10] [--page 0] [--json]
eva college detail --id 166027 [--json]
```

## Key and limits

Set `scorecard_api_key` (plugin settings) or `SCORECARD_API_KEY` / `COLLEGE_SCORECARD_API_KEY` in the profile `.env`. With no key, `allow_demo_key` (default true) falls back to `DEMO_KEY`; api.data.gov limits DEMO_KEY to 30 requests per IP per hour and 50 per day (personal keys default to 1,000/hour). 429 becomes a ToolError/CLI error with reason `rate_limited`.

Scorecard outcomes describe historical cohorts and are institution-reported; `latest.*` metrics can come from different data years, missing values are null (not zero), and the data are not a ranking. Verify decisions with the school and College Navigator.
