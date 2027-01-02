# ipsc-desk

Eva plugin `ipsc-desk` — IPSC practical shooting info: official news, page search, official match-result links and the IPSC Calendar.

Read-only, keyless, stdlib-only (`urllib` + `html.parser`). No telemetry, files, subprocesses, credentials or extra dependencies. Low-volume GET lookups only (1-2 requests per call).

## Tools (`ipsc-desk` toolset)

| Tool | Arguments | Returns |
|---|---|---|
| `ipsc_status` | none | Sources verified 2027-01-02, endpoints, coverage, limits, caveats, attribution (no network). |
| `ipsc_news` | `limit` 1-15 (default 10) | `{id, title, date, excerpt_short, url}` from the ipsc.org WordPress REST API (`/wp-json/wp/v2/posts`), newest first; `date` is UTC. |
| `ipsc_page` | `query` required (1-100 chars), `limit` 1-10 (default 5) | `{title, url, excerpt_short}` from WordPress page search (`/wp-json/wp/v2/pages?search=`) — rules/divisions/FAQ style editorial pages. |
| `ipsc_results` | `year?` (2003 onward), `limit` 1-15 (default 10) | `{title, url, date, level}` rows from the official match-results listing (legacy.ipscadmin.org) embedded on `ipsc.org/ipsc-match-results`; current year by default, falls back one year with a note when nothing is posted yet. |
| `ipsc_calendar` | `query?`, `country?` (ISO alpha-2 or `all`), `limit` 1-25 (default 10) | `{name, date, date_text, location, url, level, disciplines, status, deadline, meta, country_code}` match cards from `ipsc-calendar.com` (independent aggregator). Dates are `YYYY-MM-DD` or `YYYY-MM-DD..YYYY-MM-DD` ranges. |

Handlers return `hermes_sdk.ToolError` (never raise) with `details.reason` in `invalid_arguments`, `http`, `network`, `too_large`, `bad_upstream_response`, `error`.

## CLI

```
eva ipsc status [--json]
eva ipsc news [--limit N] [--json]
eva ipsc pages <query> [--limit N] [--json]
eva ipsc results [--year N] [--limit N] [--json]
eva ipsc calendar [query] [--country CC] [--limit N] [--json]
```

CLI failures exit 1 with a leading `✗ …`.

## Data sources (verified live 2027-01-02)

- **ipsc.org WordPress REST API** — `https://ipsc.org/wp-json/wp/v2/posts?per_page=&_fields=id,date_gmt,date,link,title,excerpt&orderby=date&order=desc` and `.../pages?search=&per_page=&_fields=id,date,link,title,excerpt`. HTTP 200; `_fields` keeps payloads small. Posts include `title.rendered`, `excerpt.rendered`, `date_gmt`; pages search matches content as well as titles. `robots.txt` disallows only `/wp-admin/`.
- **Official match results** — `https://www.ipsc.org/ipsc-match-results/` embeds `https://legacy.ipscadmin.org/results/indexnew.php` in an `<iframe>`. Its `?year=YYYY` view is a server-rendered table: date, level (e.g. `III`), match name/country, and `matchResult.php?ref=…` links. On 2027-01-02 the 2027 listing said "No results have been posted yet." while 2026 listed 715 rows; results are Level III+ matches submitted by organizers (within two weeks, via WinMSS or the official form). `legacy.ipscadmin.org` robots.txt allows `/` for reference use (`Content-Signal: search=yes, ai-train=no, use=reference`).
- **IPSC Calendar** — `https://ipsc-calendar.com/matches` is a server-rendered HTML listing (24 cards per page, `?page=2` next) with filters `q`, `country` (ISO alpha-2 or `all`), `discipline`, `level`, `when`, `sort`. Cards carry day/month (plus range spans), level, disciplines, registration chip, title, location, price/round meta and registration deadline. `robots.txt` allows `/` except `/admin`, `/preferences/`, `/unsubscribe/`, `/subscribe/confirm/`, `/go/`, `/export/`, `/language`. The tool passes `country=all` by default because the site otherwise geo-guesses a country from the request IP.
- **scoring.services** (`https://scoring.services/llms.txt`) was checked for reference only: its own index describes an independent results/analysis platform, *not* the IPSC federation or official scoring system.

### Not used (disclosure)

- **PractiScore** has no documented public API and is **not scraped**.
- **scoring.services** is **not called**: independent analysis/import platform, not an official federation API (link-out only).
- No federation login, registration, payment, member lookup or scoring writes are performed; the plugin is read-only.
- IPSC results are published by match organizers and may lag or be incomplete; `ipsc-calendar.com` is an independent aggregator, not ipsc.org — verify dates, level and registration on the organizer's page before travelling or paying. WordPress content is editorial; rulebooks are PDFs linked from ipsc.org, not structured data here. HTML/API shapes can change — missing expected structure yields `bad_upstream_response`.
- No affiliation with or endorsement by the International Practical Shooting Confederation.

## Settings

| Key | Type | Default | Meaning |
|---|---|---|---|
| `request_timeout_seconds` | int | `15` | Per-request HTTP timeout (clamped 1-120). |

Set with `eva config set --force plugins.entries.ipsc-desk.settings.request_timeout_seconds 20`.

## Install / test

```
eva plugins install ipsc-desk --enable
```

Offline tests (from the Eva checkout):

```
cd /srv/eva-agent && timeout 300 env UV_CACHE_DIR=/srv/eva-home/cache/uv \
  uv run --no-project --with pytest --with pydantic --python /usr/pkg/bin/python3.14 \
  python -m pytest /srv/eva-market/plugins/ipsc-desk/tests -q
```

Tests inject a fake fetcher and monkeypatch `urllib.request.urlopen`; no network is used.

## Platform notes

Pure Python standard library (`urllib.request`, `html.parser`, `json`, `re`, `datetime`) — runs unchanged on NetBSD, FreeBSD, Linux, macOS and Windows. HTTPS only, descriptive User-Agent, 4 MiB response cap.
