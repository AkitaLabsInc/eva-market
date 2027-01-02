# wec-desk

Eva plugin `wec-desk` — FIA World Endurance Championship (WEC / Le Mans) free info from official `fiawec.com` pages.

Read-only, keyless, stdlib-only (`urllib` + `html.parser`). No telemetry, files, subprocesses, API keys or extra dependencies. Low-volume single-page lookups (news may fetch page 2 only when `limit` needs it).

## Tools (`wec-desk` toolset)

| Tool | Arguments | Returns |
|---|---|---|
| `wec_status` | none | Sources verified 2027-01-02, endpoints, availability, limits, limitations, attribution (no network). |
| `wec_news` | `limit` 1-15 (default 10) | `{title, url}` items parsed in page order from `https://www.fiawec.com/en/news/`. No dates/summaries exist in the index HTML. |
| `wec_races` | `query?`, `limit` 1-30 (default 20) | `{name, url, date, country_code, slug}` from the current-season race links in the official site navigation (9 races for 2027 at verification). |
| `wec_race` | `race` slug, `/en/race/<slug>` or full official URL | `{name, url, date, end_date, date_text, circuit, address, description_short, schedule, ...}` parsed from the race page (h1, title, meta description, schema.org `SportsEvent` JSON-LD). |
| `wec_standings` | none | `{season, tables}`: server-rendered standings HTML tables for the default season (4 championships: Hypercar manufacturers/drivers, LMGT3 teams/drivers). |
| `wec_results` | none | `{season, event, session, category, table_title, results}` from the default results table (Hypercar - Final at verification). |

Handlers return `hermes_sdk.ToolError` (never raise) with `details.reason` in `invalid_arguments`, `http`, `network`, `too_large`, `bad_upstream_response`, `error`.

## CLI

```
eva wec status [--json]
eva wec news [--limit N] [--json]
eva wec races [query] [--limit N] [--json]
eva wec race <slug|url> [--json]
eva wec standings [--json]
eva wec results [--json]
```

CLI failures exit 1 with a leading `✗ …`.

## Data sources (verified live 2027-01-02)

- News: `https://www.fiawec.com/en/news/` (`?page=2` next) — HTTP 200, article headline links; no dates/summaries on the index.
- Race pages: `https://www.fiawec.com/en/race/<slug>` — HTTP 200 (e.g. `qatar-1812km-2027`); `<title>`, `<h1>`, meta description, schema.org `SportsEvent` JSON-LD (dates, circuit, address, session sub-events).
- Calendar: `/en/calendar`, `/en/standings`, `/en/results` all return **HTTP 404**. The season race list is parsed from the official season race links (`day`, `month`, country code) in `fiawec.com` navigation; `/en/calendar/5043` is a calendar-download link, not a calendar page.
- Standings: `https://www.fiawec.com/en/page/manufacturers-classification` — HTTP 200, server-rendered HTML tables for the default season (2026): Hypercar manufacturers, Hypercar drivers, LMGT3 teams, LMGT3 drivers. Round columns link to race pages; `round_points` keeps raw cell text such as `36 +1`.
- Results: `https://www.fiawec.com/en/page/resultats-1` — HTTP 200, one server-rendered table for the page's default selection (2026 / event selector ITALY / RACE / HYPERCAR, `Hypercar - Final` at verification).
- `robots.txt`: `User-agent: *` / `Allow: /` — full public site allowed (verified 2027-01-02).

### Not used (disclosure)

- **OpenWEC API** (`https://api.openwec.com`) is **not called**: it carries a proprietary "all rights reserved, no use without agreement" license.
- **Live timing** is a paid FIAWEC+ / official app service and is not bypassed.
- No free official WEC timing/results JSON API was verified. If one becomes available, prefer it over HTML parsing.
- The standings and results page selectors (season/event/session/category) are JavaScript live components: the plugin parses only the server-rendered default view and cannot switch selections. Results `event` is the selector's country label (e.g. `ITALY`) because the HTML lacks the full event name. `wec_races` names are slug-derived and only cover the season shown in navigation.
- No affiliation with or endorsement by the FIA, ACO or WEC. Official HTML can change and break parsers — errors report `bad_upstream_response` when expected structure is missing. Verify tickets, schedules and results on fiawec.com.

## Settings

| Key | Type | Default | Meaning |
|---|---|---|---|
| `request_timeout_seconds` | int | `15` | Per-request HTTP timeout (clamped 1-120). |

Set with `eva config set --force plugins.entries.wec-desk.settings.request_timeout_seconds 20`.

## Install / test

```
eva plugins install wec-desk --enable
```

Offline tests (from the Eva checkout):

```
cd /srv/eva-agent && timeout 300 env UV_CACHE_DIR=/srv/eva-home/cache/uv \
  uv run --no-project --with pytest --with pydantic --python /usr/pkg/bin/python3.14 \
  python -m pytest /srv/eva-market/plugins/wec-desk/tests -q
```

Tests inject a fake fetcher and monkeypatch `urllib.request.urlopen`; no network is used.

## Platform notes

Pure Python standard library (`urllib.request`, `html.parser`, `json`, `re`, `datetime`) — runs unchanged on NetBSD, FreeBSD, Linux, macOS and Windows. HTTPS only, descriptive User-Agent, 4 MiB response cap.
