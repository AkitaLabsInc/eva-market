# osint-desk

Eva plugin `osint-desk` — multi-source open-source evidence lookup: web/news
search, Wikipedia/Wikidata, government datasets, web archives and GitHub,
plus a combined evidence dossier. See `plugin.yaml` for the manifest and the
header graphic in `assets/banner.png` (1200×600).

## Tools (toolset `osint-desk`)

| Tool | What it does |
|---|---|
| `osint_status` | Configured sources, key presence (never values), limits, per-source verification notes. No network. |
| `osint_search` | DuckDuckGo Lite HTML keyless parse; Brave/Tavily added when configured. Merged, deduplicated by URL. |
| `osint_news` | GDELT DOC 2.0 artlist + Google News RSS, deduplicated by URL, partial-error reporting. |
| `osint_wiki` | Wikipedia search + intro summaries (+`wikibase_item`), Wikidata `wbsearchentities`/`Special:EntityData` relations, cycle-safe rabbit-hole expansion capped at depth 2 / 12 entities. |
| `osint_govdata` | Canada CKAN `package_search`/`package_show`; catalog.data.gov replacement JSON search (detail by exact slug/id). |
| `osint_archive` | Wayback CDX captures (`cdx`), nearest snapshot (`availability`), Internet Archive `advancedsearch` (`ia`). |
| `osint_github` | GitHub repository search (optional sort/language) and code search (token required). |
| `osint_deep` | Evidence bundle combining wiki + news + web + govdata sections, each with `fetched_at`, counts, sources and per-section errors. |

CLI: `eva osint status|search|news|wiki|govdata|archive|github|deep`, and
every subcommand accepts `--json`. Errors print `✗ …` and exit 1.

## Configuration

Settings (see `plugin.yaml`): `brave_api_key`, `tavily_api_key`,
`github_token` (all optional, default empty) and
`request_timeout_seconds` (default 20, clamped 1–120). Keys may instead come
from the profile environment as `BRAVE_API_KEY`, `TAVILY_API_KEY` or
`GITHUB_TOKEN`. Keys are sent only as provider headers
(`X-Subscription-Token` for Brave, `Authorization: Bearer …` for Tavily and
GitHub), are never echoed in results — `osint_status` reports only presence
and source — and are redacted from error messages. DuckDuckGo Lite, GDELT,
Google News RSS, Wikipedia/Wikidata, both govdata portals, the Wayback
APIs, Internet Archive advancedsearch and (rate-limited) GitHub repository
search are keyless.

## Endpoints and live verification (2027-01-02)

All requests are read-only HTTPS GETs (Tavily search is a POST) to fixed
hosts with stdlib `urllib` or, when available, Eva's `HttpService`
(`services.http`), after an allow-list check (`ALLOWED_HOSTS` in
`store.py`). Tool arguments never carry URLs. No cache, database,
telemetry, subprocesses or background polling; stdlib only, no new
dependencies. `osint_status` carries the full per-source verification text;
summary:

- **Verified live (HTTP 200):** DuckDuckGo Lite HTML structure, Wikipedia
  search/extracts/pageprops, Wikidata search + `Special:EntityData`,
  Canada CKAN `package_search`/`package_show`, catalog.data.gov replacement
  search, Wayback availability, Internet Archive advancedsearch, GitHub
  repository search, Google News RSS item shape.
- **GDELT DOC 2.0:** shape verified by gdelt-desk earlier on 2027-01-02;
  this plugin's own probes that day repeatedly received HTTP 429 (shared
  egress; GDELT asks for ≤1 request/5s), surfaced as `rate_limited`.
- **catalog.data.gov CKAN is retired:** `…/api/3/action/package_search`
  returned HTTP 404 on 2027-01-02. The US govdata portal therefore uses
  `GET https://catalog.data.gov/search?_format=json&q=…&per_page=…`
  (verified 200). US `start` offsets are not exposed (cursor pagination).
- **Not verified live:** Brave and Tavily 200 response shapes (no keys
  available; unauthenticated probes returned 422/401 as documented) —
  normalizers follow provider docs and are tested offline. Wayback CDX
  timed out twice — implemented from the documented `output=json`
  header-row shape, tested offline only. GitHub code search without a
  token returned 401 “Requires authentication” (verified); the
  authenticated 200 shape is tested offline only.

## Caveats

OSINT results are leads from public, ranked or user-edited indexes, not
fact-checked evidence. Coverage is incomplete, rankings are opaque, and an
empty result is not evidence that nothing exists. Verify claims against
primary sources. Queries are sent to the provider hosts above — avoid
sensitive personal details in queries. Google News links are Google
redirect URLs. Wikipedia/Wikidata content can be wrong or stale. Wayback
captures can be incomplete or replay-shifted. GitHub unauthenticated
search is tightly rate-limited.

## Tests

Offline only (injected fetcher / fake `services.http`; no network):

```
cd /srv/eva-market/plugins/osint-desk && HERMES_HOME=/srv/eva-home/cache/scratch/skillcheck/home PYTHONPATH=/srv/eva-agent uv run --no-project --with pytest --with pydantic --python /usr/pkg/bin/python3.14 pytest -q tests
```
