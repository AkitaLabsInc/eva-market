# parliament-desk

Eva plugin `parliament-desk` — Canadian federal politics through OpenParliament.ca, UK Parliament debates/divisions/members through the Hansard API, and optional US state bills through OpenStates v3. Toolset `parliament-desk`, CLI `eva parliament status|members|bills|debates|votes`.

No API key is needed for Canada or the UK. US state bills need a free OpenStates API key (setting `openstates_api_key` or env `OPENSTATES_API_KEY`); without it the US path returns a clear `missing_key` tool error and everything else keeps working.

## Tools

| Tool | Arguments | Returns |
|---|---|---|
| `parliament_status` | — | `{ok, plugin, version, sources, coverage, tools, settings, limits, notes}`. No network. |
| `parliament_members` | `country` (`ca` default, `uk`, `us` unsupported), `query?`, `riding?` (CA), `house?` (`Commons`/`Lords`), `limit` 1–25 (10) | `{country, source, query, count, matched, truncated, members, fetched_at, notes}`; member `{name, party, riding, province, email, url, source, ...}` |
| `parliament_bills` | `country` (`ca` default, `us`, `uk` unsupported), `query?`, `session?` (CA e.g. `45-1`), `jurisdiction?` (US state code), `limit` 1–25 (10) | `{country, source, query, session, count, matched, truncated, bills, fetched_at, notes}`; bill `{id, number, title, short_title, status, sponsor, introduced, session, url, source, ...}` |
| `parliament_debates` | `country` (`ca` default, `uk`, `us` unsupported), `query?`, `house?` (UK), `limit` 1–25 (10) | `{country, source, query, count, matched, truncated, debates, fetched_at, notes}`; row `{date, speaker, topic, excerpt_short, url, source, ...}` |
| `parliament_votes` | `country` (`ca` default, `uk`, `us` unsupported), `query?`, `house?` (UK), `limit` 1–20 (10) | `{country, source, query, count, matched, truncated, votes, fetched_at, notes}`; row `{date, subject, result, votes_for, votes_against, url, source, ...}` |

CLI:

```
eva parliament status [--json]
eva parliament members [ca|uk] [--query TEXT] [--riding TEXT] [--house Commons|Lords] [--limit N] [--json]
eva parliament bills [ca|us|uk] [--query TEXT] [--session SESSION] [--jurisdiction CODE] [--limit N] [--json]
eva parliament debates [ca|uk] [--query TEXT] [--house Commons|Lords] [--limit N] [--json]
eva parliament votes [ca|uk] [--query TEXT] [--house Commons|Lords] [--limit N] [--json]
```

## Data sources (verified live 2027-01-02)

| Source | Base | Auth | What was verified live |
|---|---|---|---|
| OpenParliament.ca | `https://api.openparliament.ca` | none | `/politicians/`, `/bills/`, `/bills/{session}/{number}/`, `/debates/`, `/speeches/`, `/votes/` all returned JSON with `format=json`; `API-Version: v1` header accepted. Docs warn bursts get HTTP 429. |
| UK Hansard API | `https://hansard-api.parliament.uk` | none | `/search/debates.json`, `/search/divisions.json`, `/search/members.json`, `/debates/debate/{id}.json` returned JSON (`.json` suffix required; responses use PascalCase `Results`). |
| OpenStates v3 | `https://v3.openstates.org` | free API key | Keyless request returned HTTP 403 "Must provide API Key as ?apikey or X-API-KEY". Parameters and response fields come from the live `https://v3.openstates.org/openapi.json`; authenticated searches were **not** exercised from this host. |

Coverage and honest limits:

- **Canada** (`ca`): current House of Commons MPs, federal bills, House sitting-day speeches, and House votes. OpenParliament's list endpoints have **no keyword filter** for bills or speeches, so `query` is matched locally over a bounded recent window (bills: introduced in the last 730 days or the given `session`, up to 500 rows; speeches: up to 5 recent sitting days; votes: latest 200). Bill `status`/`sponsor` come from each selected bill's detail endpoint; `sponsor` is derived from the `sponsor_politician_url` slug.
- **CA members**: `/politicians/` lists current MPs; `query`/`riding` filter locally across the current list (former MPs are not included). `email` is null.
- **CA debates**: House sitting days from `/debates/` → non-procedural speeches from `/speeches/?document=<sitting>`. Committee speeches are not included. Procedural remarks and interjections under 20 characters are skipped. The API does not supply a speech topic; `topic` is null and the sitting's `most_frequent_word` is included.
- **UK** (`uk`): debates, divisions (votes) and members for the Commons (default) or Lords. **UK bills are not covered** by the Hansard API; `bills.parliament.uk` is link-only, and `parliament_bills(country='uk')` returns an `unsupported_country` tool error.
- **UK members**: current members are searched first (`includeCurrent=true`); if a query matches nobody current, the search is repeated with former members (`includeFormer=true`), and rows carry `current` and `house_end_date`.
- **UK debates/votes**: Hansard search results carry title/date/house/section only; speaker and excerpt are null for debates (follow `url` for the debate detail JSON). For divisions, `result` is the plain-text `TextAfterVote` when supplied, otherwise derived from `AyesCount`/`NoesCount` (`result_derived: true`); `passed` is a derived boolean.
- **US** (`us`): OpenStates state bills only (`parliament_bills`), with `jurisdiction` required (two-letter code, e.g. `ca`, `ny`, `tx`). The key is read from the `openstates_api_key` plugin setting, then `OPENSTATES_API_KEY`; it is sent in the `X-API-Key` header, never in a URL or status/error text.

## Settings

| Setting | Type | Default | Notes |
|---|---|---|---|
| `timeout_seconds` | int | 20 | Per-request timeout, 1–60. |
| `openstates_api_key` | str | `""` | Optional free key from <https://openstates.org/account/profile/> for US state bills. `OPENSTATES_API_KEY` env is also read; the key is redacted from status and errors. |

Set with `eva config set --force plugins.entries.parliament-desk.settings.openstates_api_key "<key>"`.

## Disclosure and safety

- Network targets are fixed HTTPS bases only: `api.openparliament.ca`, `hansard-api.parliament.uk`, `v3.openstates.org` (US with key). No user-supplied URLs are fetched.
- Production HTTP is stdlib `urllib` only: HTTPS enforced, no credentials in URLs, no redirects, 20 s default timeout (setting), 4 MB body cap, `urlencode` for every parameter, descriptive User-Agent.
- Requests are sequential and bounded (≤ 25 results; bills enrich at most 25 detail records; CA speech search up to 5 sitting days × 100 speeches; CA vote search up to 200 rows).
- No cache, telemetry, subprocesses or extra dependencies. No data is written to disk.
- OpenParliament content is Parliament of Canada material (© His Majesty the King); OpenParliament asks for a link back to openparliament.ca. Hansard content is UK Parliamentary material (Open Parliament Licence). OpenStates data comes from state legislatures under their own terms. Cite the source and date; do not present results as legal advice.

## Tests

Offline (fake fetcher; no network):

```
cd /srv/eva-agent && timeout 300 uv run --with pytest --no-project python -m pytest /srv/eva-market/plugins/parliament-desk/tests /srv/eva-market/plugins/bundes-desk/tests -q
```

## Platform

Pure Python stdlib + the Eva SDK; works on NetBSD, FreeBSD, Linux, macOS and Windows.
