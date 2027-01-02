# fight-desk

Eva plugin `fight-desk` — UFC and pro-wrestling (WWE / AEW / TNA) events, cards, news and wrestler profiles. See `plugin.yaml` for the full manifest. Tests: `uv run --no-project --with pytest --with pydantic --python /usr/pkg/bin/python3.14 python -m pytest /srv/eva-market/plugins/fight-desk/tests -q` (run from `/srv/eva-agent`).

## Tools (toolset `fight-desk`)

- `fight_status` — sources, host note, coverage, limits and caveats. **No network.**
- `fight_events` — `promotion` (`ufc|wwe|aew|tna|all`, default `all`), optional `from_date`/`to_date` (YYYY-MM-DD), `days` 1–90 (default 30), `limit` 1–25 (default 10). Returns normalized events `{promotion, name, date, start_utc?, venue?, city?, country?, url?, status?, ...}` sorted by date; wrestling rows add `slug`, `time_label`, `official_url`, `ticket_url`, `stale`.
- `fight_card` — `promotion` (`ufc|wwe|aew|tna`) + `event` (UFC ESPN event id or name substring; wrestling slug or title/slug-token substring — multiple matches return the earliest upcoming with `candidates`/`match_note`). UFC returns `bouts: [{order, main_event, weight_class, fighters: [{name, record, country, winner}], status, state, completed, result, broadcast}]`. Wrestling returns the dated event listing with `bouts: []` and `matches_available: false` (the API has no match card).
- `fight_news` — `promotion` (`ufc|wwe|aew|tna|all`) + `limit` 1–15 (default 8). Normalized `{promotion, title, date?, summary_short?, url?, source?}`; ESPN UFC headlines plus smackdownonyou editorial posts by category.
- `fight_wrestler` — `promotion` (`wwe|aew|tna`, default `wwe`) + `query` (name) or `slug`, `limit` 1–25 (default 10). Normalized `wrestler: {name, promotion, legacy_promotion, nickname, profile_url, facts, current_promotions, stats, matches_total, recent_matches: [{date, event, promotion, opponents, result, url}], official_url, ...}`.
- `fight_promotions` — covered promotions with sources and official links; notes boxing is not covered. **No network.**

## CLI

```
eva fight status [--json]
eva fight events [--promotion ufc|wwe|aew|tna|all] [--from-date YYYY-MM-DD]
                 [--to-date YYYY-MM-DD] [--days 30] [--limit 10] [--json]
eva fight card --promotion ufc|wwe|aew|tna --event TEXT [--json]
eva fight news [--promotion ufc|wwe|aew|tna|all] [--limit 8] [--json]
eva fight wrestler --promotion wwe|aew|tna [--query TEXT | --slug SLUG] [--limit 10] [--json]
eva fight promotions [--json]
```

CLI errors print `✗ …` and exit 1 (missing options, bad dates, unknown/ambiguous events, HTTP errors).

## Sources (live-verified 2027-01-02)

- **ESPN UFC (keyless)**: `https://site.web.api.espn.com/apis/site/v2/sports/mma/ufc/scoreboard?dates=20270101-20271231&limit=1000` (HTTP 200, 10 events for 2027; `?dates=YYYYMMDD` and default scoreboard also 200) and `/news?limit=10` (HTTP 200). **Host note:** the documented `site.api.espn.com` returned HTTP 403 (Akamai "Access Denied") from this host on 2027-01-02, while the identical path on `site.web.api.espn.com` returned HTTP 200 (the site.api JSON was confirmed separately), so the plugin targets `site.web.api.espn.com`.
- **smackdownonyou.com (keyless, unofficial third-party)**: OpenAPI 3.1 at `https://smackdownonyou.com/api/openapi.json`; `/api/v1/events?promotion=wwe|aew|tna&from=&to=&per_page=100` (WWE 32 events for 2027, AEW 2, TNA 2), `/api/v1/events/{slug}`, `/api/v1/wrestlers?promotion=WWE&q=`, `/api/v1/wrestlers/{slug}` (stats + indexed matches), `/api/v1/posts?category=`, `/api/v1/schedule`. No official WWE/AEW/TNA public API was verified; `official_url` is link-only.

## Caveats

Cards change; results may be provisional until confirmed by the promotion/commission. smackdownonyou is an unofficial API that may change, lag or rate-limit; wrestling dates are organizer calendar dates and `time_label` is local as listed (not a confirmed broadcast time or UTC instant). Wrestling event detail has no match card. Wrestler promotion matching includes historic promotions (check `current_promotions`), and stats cover only the indexed match sample (`scope: indexed_matches`). Missing values are `null`, never invented.

## Settings (`plugins.entries.fight-desk.settings`)

- `request_timeout_seconds` (int, default 20, range 1–120) — per-request timeout.

## Disclosure

Read-only HTTPS GET with stdlib `urllib`, timeout, `urlencode` and a descriptive User-Agent to `site.web.api.espn.com` and `smackdownonyou.com` only. No API keys, cache, database, telemetry, subprocesses, retries or background polling; tool arguments never carry URLs. Boxing is covered separately by `boxing-desk`.

## Platforms

Pure Python stdlib; works on NetBSD, FreeBSD/Adamantium, Linux, macOS and Windows.
