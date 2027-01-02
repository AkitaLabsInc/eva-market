# boxing-desk

Eva plugin `boxing-desk` — professional boxing schedule, recent results and boxer profiles via the Boxerbook API (https://boxerbook.com/v1). See `plugin.yaml` for the full manifest. Tests: `uv run --no-project --with pytest --with pydantic --python /usr/pkg/bin/python3.14 python -m pytest /srv/eva-market/plugins/boxing-desk/tests -q` (run from `/srv/eva-agent`).

## Tools (toolset `boxing-desk`)

- `boxing_status` — Boxerbook source, key readiness, rate limits, verified endpoints, coverage, division-code mapping and caveats. **No network.**
- `boxing_schedule` — `when` (`today|tonight|weekend|30d`, default `30d`), optional `country` (ISO 3166-1 alpha-2), `division` (Boxerbook code e.g. `hea`, `wel`, `w_fea`), `limit` 1–25 (default 10). Returns normalized bouts `{date, start_utc, fighters: [{name, record, country}], title, division, weight_class, scheduled_rounds, main_event, status, venue, city, country, promoter, broadcaster, broadcasts, url, event_id, event_url}` plus `truncated`, `total_bouts`, attribution.
- `boxing_results` — `days` 1–14 (default 2), optional `country`/`division`, `limit` 1–25 (default 10). Returns normalized bouts `{date, fighters, winner, outcome (a|b|draw|nc), result, method, round, time, title, division, weight_class, confirmation, sources (first 5), sources_total, url, event_id}`.
- `boxing_boxer` — `query` (name, 2–80 chars) or `id` (numeric id or slug), `limit` 1–25 (default 10). Keyless `query` returns basic search fields (`detail_limited: true`: name, record, division, country, profile_url); `query` with a configured key or `id` with a key returns the full card `{name, nickname, record, division, weight_class, country, sex, stance, height, reach, birth_date, profile_url, next_fight, last_result, rating}`. Without a key, `id` returns `ToolError` reason `key_required`.

No `boxing_news` tool: Boxerbook has no news endpoint and no keyless boxing news feed was verified.

## CLI

```
eva boxing status [--json]
eva boxing schedule [--when today|tonight|weekend|30d] [--country US] [--division hea] [--limit 10] [--json]
eva boxing results [--days 2] [--country US] [--division hea] [--limit 10] [--json]
eva boxing boxer [--query TEXT | --id ID] [--limit 10] [--json]
```

CLI errors print `✗ …` and exit 1 (missing options, invalid filters, unknown boxer, missing key for `--id`, HTTP errors).

## Source (live-verified 2027-01-02)

- `GET https://boxerbook.com/v1/openapi.json` → OpenAPI 3.1.0.
- Keyless: `/v1/status` (200), `/v1/schedule?when=weekend` (200) and `?when=30d` (200, 15 events), `/v1/results?days=2` (200, 0 bouts) and `?days=14` (200, 69 bouts), `/v1/boxers/search?q=inoue` (200, 7 results), `/v1/rankings/hea` (200).
- Key-required: `/v1/boxers/1218` without a key returned HTTP 401 `application/problem+json` (`title: "API key required"`, `limit: "nokey"`). The OpenAPI marks `/v1/boxers/{id}`, `/v1/boxers/{id}/bouts`, `/v1/bouts/{id}`, `/v1/events/{id}`, `/v1/bouts/{id}/model-data` as needing a key; their success shapes come from the OpenAPI schema and were **not** live-tested with a valid key.
- Docs: https://boxerbook.com/developers and https://boxerbook.ai/developers/boxing-api.

## Key and limits

Set `boxerbook_api_key` (plugin settings, secret) or `BOXERBOOK_API_KEY` in the profile `.env` to unlock boxer lookup by id/slug. The key is sent only as `Authorization: Bearer <key>` to `boxerbook.com` and is redacted from every error message. Keyless access is limited by Boxerbook to **60 requests per minute and 50 per day (UTC) per IP** for schedule, results, rankings and search; lists hold at most 50 rows and the schedule/results window is capped at 400 bouts (`truncated: true` flags possible drops). A free key is for personal, non-commercial and testing use; apps/websites need a paid plan (the live 401 body quoted an App plan at $19/month, 10,000 requests/day, 3-day trial — see https://boxerbook.com/developers/pricing). HTTP 429 becomes `ToolError` reason `rate_limited`; the plugin never retries.

## Caveats

Sanctioning bodies (WBC, WBA, IBF, WBO, The Ring, regional) vary, so a `title` string is source wording, not an independent confirmation. Records can lag or omit bouts without known results. Results carry a `confirmation` status (e.g. `single_source` vs `reciprocal`) and sources; treat single-source results as provisional. Schedule `start_utc` is UTC and `date` is the local card date; `start_utc` or `broadcaster` can be `null` when Boxerbook does not list a time or broadcaster, and unclassified bouts use `division: "other"` with `weight_class: null`. Broadcasters can change and `partner: true` broadcast links are affiliate links. Boxerbook only supports `when`/`days` windows — no arbitrary date range. `weight_class` is a convenience mapping of division codes (the code is authoritative; Boxerbook does not publish the full list). Boxerbook forecasts/market consensus are not returned; nothing here is betting advice. Data is used under the Boxerbook data terms with attribution in every response.

## Settings (`plugins.entries.boxing-desk.settings`)

- `boxerbook_api_key` (secret, default empty; env `BOXERBOOK_API_KEY`) — optional Boxerbook API key. Setting takes precedence over the env/secret store.
- `request_timeout_seconds` (int, default 20, range 1–120) — per-request timeout.

## Disclosure

Read-only HTTPS GET with stdlib `urllib`, timeout, `urlencode` and a descriptive User-Agent to `boxerbook.com` only. No cache, database, telemetry, subprocesses, retries or background polling; tool arguments never carry URLs. The optional key is sent only as an Authorization header and redacted from errors.

## Platforms

Pure Python stdlib; works on NetBSD, FreeBSD/Adamantium, Linux, macOS and Windows.
