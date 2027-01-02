# campaign-desk

Eva plugin `campaign-desk` — US campaign finance data via the OpenFEC API. See `plugin.yaml` for the full manifest. Tests: `uv run --with pytest --no-project python -m pytest /path/to/eva-market/plugins/campaign-desk/tests -q`.

## Tools (toolset `campaign-desk`)

- `campaign_status` — endpoint, key readiness (personal key vs DEMO_KEY fallback), rate limits, limits and campaign-finance caveats. No network.
- `campaign_candidates` — search `/v1/candidates/` by name (`query`), `state`, `office` (`house|senate|president`), `cycle` and `limit` (≤20).
- `campaign_committee` — list committees for a `candidate_id`, or return `committee_id` detail plus cycle totals from `/v1/committee/{id}/totals/`.
- `campaign_contributions` — itemized Schedule A receipts for a `committee_id` and two-year `cycle` (default 2026), `limit` ≤25.

## CLI

```
eva campaign status [--json]
eva campaign candidates [--query Biden] [--state NY] [--office senate] [--cycle 2026] [--limit 10] [--json]
eva campaign committees --candidate-id P80000722 [--json]
eva campaign committees --committee-id C00703975 [--cycle 2024] [--no-totals] [--json]
eva campaign contributions --committee-id C00703975 [--cycle 2024] [--limit 10] [--json]
```

## Key and limits

Set `openfec_api_key` (plugin settings) or `OPENFEC_API_KEY` / `FEC_API_KEY` in the profile `.env`. With no key, `allow_demo_key` (default true) falls back to `DEMO_KEY`; OpenFEC's live HTTP 429 message says DEMO_KEY is limited to 40 calls per hour (1,000/hour personal key). 429 becomes a ToolError/CLI error with reason `rate_limited`.

FEC filings are self-reported and can be amended; Schedule A rows are itemized receipts only and counts may be inexact; results are capped slices, not rankings or voting advice.
