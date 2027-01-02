# court-desk

Eva plugin `court-desk` — U.S. court records through the
[CourtListener REST API v4](https://www.courtlistener.com/api/rest/v4/) (Free Law
Project). Toolset `court-desk`; CLI `eva court status|search|detail|courts`. See
`plugin.yaml` for the manifest.

## Tools

| Tool | Arguments | Returns |
| --- | --- | --- |
| `court_status` | none | `{ok, plugin, version, toolset, tools, verified_on, keyless, key_required, auth_required, auth_configured, auth_source, auth, source, endpoints, coverage, limits, rate_limits, timeout_seconds, attribution, caveats, notes}`. No network. |
| `court_search` | `query` (required, 1-300 chars); `type` `opinions` (default) \| `dockets`; optional `court` id; `filed_after` / `filed_before` (`YYYY-MM-DD`); `order_by` `newest` (default) \| `oldest` \| `relevance`; `limit` (1-20, default 10) | `{ok, query, type, court, filed_after, filed_before, order_by, limit, count, total_results, has_more, results, notes, attribution, fetched_at}`. Each result: `{id, kind, case_name, court, court_id, date_filed, citations, citation, summary_short, docket_number, url, source}`; opinion rows add `docket_id`; docket rows add `date_terminated`, `suit_nature`. |
| `court_detail` | `id` (positive int); `kind` `opinion` (default; opinion-cluster id) \| `docket` (docket id) | Opinion: `{ok, id, kind, case_name, court, court_id, court_homepage, date_filed, citations, citation, judges, precedential_status, citation_count, syllabus, text_excerpt, text_truncated, text_chars, text_source, opinion_id, docket_id, docket_number, url, notes, attribution, fetched_at}`. Docket: `{ok, id, kind, case_name, court, court_id, court_homepage, date_filed, date_terminated, docket_number, judges, nature_of_suit, cause, pacer_case_id, cluster_ids, text_excerpt: null, url, notes, attribution, fetched_at}`. |
| `court_courts` | optional `query` (name prefix); optional `jurisdiction` code; `limit` (1-20, default 10); `page` (1-200, default 1) | `{ok, query, jurisdiction, page, limit, count, total_results, api_counts, results, notes, attribution, fetched_at}`. Each court: `{id, short_name, full_name, jurisdiction, jurisdiction_label, citation_string, in_use, url, homepage}`. No token needed. |

### Behavior notes

- **Auth.** Live 2027-01-02, the API root and `/api/rest/v4/courts/` answered
  HTTP 200 keyless; `/search/`, `/opinions/{id}/`, `/dockets/{id}/` and
  `/clusters/{id}/` answered **HTTP 401** `{"detail":"Authentication credentials
  were not provided."}`. `court_search` and `court_detail` therefore require a
  CourtListener API token from the `courtlistener_api_key` secret setting or the
  `COURTLISTENER_API_KEY` environment variable (settings wins). It is sent only
  to `www.courtlistener.com` as `Authorization: Token <token>` and is never
  echoed; `court_status` reports only `auth_configured` and `auth_source`
  (`settings`, `env` or `none`). Missing token → `ToolError` reason
  `auth_required` with instructions; an upstream 401/403 (bad token) also maps
  to `auth_required` and names the setting/env var. Get a token at
  <https://www.courtlistener.com/profile/api-token/>.
- **Search types.** `type=opinions` sends API `type=o` (case-law opinion
  clusters); `type=dockets` sends API `type=r` (PACER/RECAP dockets plus
  Supreme Court, with up to three nested `recap_documents`). `o`/`r` are
  accepted as aliases locally. For opinions, `id` is `cluster_id` (the id used
  in CourtListener `/opinion/<id>/` URLs and by `court_detail kind=opinion`);
  for dockets, `id` is `docket_id`. `summary_short` is the search snippet with
  HTML tags stripped and clipped to 300 chars (`opinions[].snippet` for case
  law; `recap_documents[].snippet` → `short_description` → `description` for
  dockets), not the court's holding.
- **Ordering.** The API's default is relevance (`score desc`); this plugin
  defaults to `order_by=newest` → `dateFiled desc` (`oldest` → `dateFiled asc`,
  `relevance` → `score desc`).
- **Dates.** `filed_after`/`filed_before` are validated as real `YYYY-MM-DD`
  calendar dates and sent as given; `filed_after > filed_before` is rejected
  (`invalid_date_range`). The public search front end accepted `YYYY-MM-DD`
  (rendering it as `MM/DD/YYYY`) but `/search/` itself could not be called
  keyless — see the live notes.
- **`court_detail kind=opinion`** treats `id` as a **cluster id** and makes up
  to **4 requests**:
  1. `GET /api/rest/v4/clusters/{id}/` — case name, citations (`{volume,
     reporter, page}` → `"410 U.S. 113"`), judges, date, syllabus, `docket_id`,
     `sub_opinions` URLs.
  2. `GET` the first `sub_opinions` URL (`/api/rest/v4/opinions/{opinion_id}/`)
     — text from `html_with_citations` (preferred), else `plain_text`, `html`,
     `html_lawbox`, `html_columbia`, `html_anon_2020`, `xml_harvard`, `xml_scan`;
     HTML is stripped, whitespace collapsed and the result capped at **3000
     chars** (`text_excerpt`, `text_truncated`, `text_chars`, `text_source`,
     `opinion_id`).
  3. `GET /api/rest/v4/dockets/{docket_id}/` — `court_id`, `docket_number` (and
     case-name/date fallbacks).
  4. `GET /api/rest/v4/courts/{court_id}/` — court name and homepage (keyless
     endpoint, no token sent).
  Steps 2–4 are best-effort: a 429/5xx/404 on a later step adds a `note` and
  leaves the corresponding field `null` instead of failing the whole call. A
  404 on step 1 is `not_found` with a hint that `kind=opinion` wants a cluster
  id, not an individual opinion id. Only URLs under the CourtListener v4
  `opinions/`/`dockets/` paths are followed.
- **`court_detail kind=docket`** makes up to 2 requests (`/dockets/{id}/` then
  `/courts/{court_id}/`). A docket record carries no opinion text;
  `cluster_ids` lists the linked opinion clusters (parsed from the `clusters`
  URL list) so `kind=opinion` can be called next. Dockets with no cluster get an
  explanatory note.
- **`court_courts`** is keyless. The courts endpoint has **no free-text
  filter**: it only supports `exact`/`iexact`/`startswith`/`istartswith` on
  `short_name`, `full_name` and `citation_string` plus `id`, `jurisdiction`,
  `parent_court`, `in_use`, dates and ordering. A `query` therefore runs **two**
  prefix requests (`short_name__istartswith`, `full_name__istartswith`, each
  combined with `jurisdiction` if given) and merges by court id; `total_results`
  is then `null` and `api_counts` reports each query's API total. Without a
  query one request is made and `total_results` is the API `count`. The API
  serves 20 courts per page (`page_size` is ignored — verified live), so
  `limit` is capped at 20; `page` is 1-based. Invalid jurisdiction codes,
  unknown lookup params and comma-separated jurisdictions are rejected by the
  API with HTTP 400, so jurisdiction codes are validated locally against the 23
  API choices. `url` is the CourtListener API resource URL; `homepage` is the
  court's own website (`/court/<id>/` on courtlistener.com is a 404).
- **Errors.** `ToolError.details.reason` is one of `invalid_query`,
  `invalid_type`, `invalid_court`, `invalid_date`, `invalid_date_range`,
  `invalid_order_by`, `invalid_limit`, `invalid_kind`, `invalid_id`,
  `invalid_jurisdiction`, `invalid_page`, `auth_required`, `rate_limited`,
  `not_found`, `http_error`, `network_error`, `invalid_response`,
  `response_too_large`, `invalid_url`, `internal_error`. `status` is included
  when the upstream returned an HTTP status; `retry_after` (seconds) on 429 when
  the header is present.

## CLI

```
eva court status [--json]
eva court search <query> [--type opinions|dockets] [--court ID]
                       [--filed-after YYYY-MM-DD] [--filed-before YYYY-MM-DD]
                       [--order-by newest|oldest|relevance] [--limit N] [--json]
eva court detail <id> [--kind opinion|docket] [--json]
eva court courts [query] [--jurisdiction CODE] [--limit N] [--page N] [--json]
```

Errors exit 1 with `✗ ...`. The CLI roots `court` / `court status` / `court
search` / `court detail` / `court courts` were checked statically on 2027-01-02
against Eva's built-in commands (`hermes_cli`, `cli.py`) and all eva-market
plugin CLI roots (via AST scan of `cli_command(...)` calls): no `court` root
exists, so no `court-desk` fallback alias is needed.

## Endpoints (live-verified 2027-01-02 UTC)

Base: `https://www.courtlistener.com/api/rest/v4` — HTTPS GET only. Docs:
<https://www.courtlistener.com/help/api/rest/search> (redirects to
`https://wiki.free.law/c/courtlistener/help/api/rest/v4/search`).

- **API root** — `GET /api/rest/v4/`
  - Live HTTP 200 JSON listing `search`, `dockets`, `courts`, `clusters`,
    `opinions`, `people`, ... (keyless).
- **Search** — `GET /api/rest/v4/search/?q=&type=o|r&court=&filed_after=&filed_before=&order_by=dateFiled+desc`
  - Live keyless `q=copyright&type=o` → **HTTP 401** `{"detail":"Authentication
    credentials were not provided."}`; `WWW-Authenticate: Bearer realm="api"`.
    Authenticated response shape verified from the docs (below), not from a
    live authenticated call.
  - Docs: `type=o` (default) returns opinion clusters with `caseName`,
    `caseNameFull`, `court`, `court_id`, `court_citation_string`, `dateFiled`,
    `citation[]`, `cluster_id`, `docket_id`, `docketNumber`, `judge`, `status`,
    `opinions[].snippet`, `absolute_url`, `syllabus`, ... ; `type=r` returns
    dockets with `caseName`, `court`, `court_id`, `dateFiled`, `dateTerminated`,
    `docketNumber`, `docket_id`, `suitNature`, `recap_documents[]`,
    `docket_absolute_url` (verified in the official serializer: docket search
    results expose `docket_absolute_url`, not `absolute_url`), `meta.more_docs`.
  - Docs: `order_by` for opinions is `score desc` (default), `dateFiled desc`,
    `dateFiled asc`, `citeCount desc`, `citeCount asc`; for `type=r`:
    `score desc`, `dateFiled desc`, `dateFiled asc`, `entry_date_filed desc/asc`.
    `court` accepts a space-separated list and parent ids include child courts.
  - Live front end: `GET /?q=copyright&type=o&order_by=dateFiled+desc&filed_after=2024-01-01`
    returned 1,483 results dated 2024–2026 and echoed the date as 01/01/2024.
- **Courts** — `GET /api/rest/v4/courts/` and `/courts/{id}/`
  - Live `?id=scotus` → HTTP 200 `{count:1, next:null, previous:null,
    results:[{resource_uri:"https://www.courtlistener.com/api/rest/v4/courts/scotus/",
    id:"scotus", short_name:"Supreme Court", full_name:"Supreme Court of the
    United States", citation_string:"SCOTUS", jurisdiction:"F", in_use:true,
    url:"http://supremecourt.gov/", start_date:"1789-09-24", ...}]}`.
  - Live `?jurisdiction=F` → count 127 (20 rows, `next` link); `?jurisdiction=F&jurisdiction=FD`
    → count 252; `?parent_court=calctapp` → count 6; `?id=nosuchcourt` → count 0
    `results:[]`; unfiltered → count 3,365; `/courts/scotus/` → HTTP 200 single
    object.
  - Live `?short_name__istartswith=supreme` → 28 rows; `?short_name__iexact=Supreme%20Court`
    → 1 row; `?full_name__icontains=supreme` → **HTTP 400** `{"detail":"Unknown
    filter parameters are not allowed.","unknown_params":["full_name__icontains"]}`;
    `?jurisdiction=ZZ` → HTTP 400 choice error; `?jurisdiction=F,FD` → HTTP 400;
    `?page_size=25` was ignored (20 rows).
  - Live anonymous burst → **HTTP 429** `{"detail":"Request was throttled. Rate
    limit exceeded: 5/min. Expected available in N seconds."}` after five calls
    in a minute.
  - `https://www.courtlistener.com/court/scotus/` → HTTP 404 (no public court
    page); court rows use the API resource URL and the court homepage.
- **Opinion clusters / opinions / dockets** — `/clusters/{id}/`, `/opinions/{id}/`,
  `/dockets/{id}/`
  - Live keyless `clusters/1/`, `opinions/1/`, `dockets/1/` → all **HTTP 401**.
  - Shapes from the official docs and serializers: cluster carries `case_name`,
    `case_name_full`, `date_filed`, `judges`, `citations` (`{volume, reporter,
    page, type}`), `syllabus`, `precedential_status`, `citation_count`,
    `docket_id`, `docket` (URL), `sub_opinions` (URLs), `absolute_url`; opinion
    carries `id`, `cluster_id`, `html_with_citations`, `plain_text`, `html`,
    `xml_harvard`, `extracted_by_ocr`, `type`, `author_str`, `per_curiam`;
    docket carries `case_name`, `court` (URL), `court_id`, `date_filed`,
    `date_terminated`, `docket_number`, `assigned_to_str`, `clusters` (URLs),
    `absolute_url`, `pacer_case_id`, `nature_of_suit`, `cause`.
  - Docs: opinion URLs use cluster ids, so `court_detail kind=opinion` takes a
    cluster id and reads the first sub-opinion for text.

Production code uses only the Python standard library (`urllib`) — HTTPS GETs
with a descriptive `User-Agent` (`Eva Court Desk/0.1 ... contact@example.invalid`),
per-request timeout (default 15 s, 5–60) and a 4 MiB response cap. The token is
redacted from error messages. No telemetry, subprocesses, extra dependencies or
disk writes.

## Caveats

- **Not legal advice.** No attorney-client relationship. Verify every citation,
  docket and holding against official court records and check subsequent
  history before relying on it.
- **Incomplete coverage.** CourtListener aggregates U.S. federal and state
  opinions and PACER/RECAP dockets, but state trial coverage varies and RECAP
  dockets only exist where someone fetched or donated them; many dockets have no
  documents. A missing case is not proof it does not exist.
- **Published-only default.** `type=opinions` searches published precedential
  statuses only; unpublished/errata/separate/in-chambers/relating-to/unknown
  need extra `stat_*` parameters the plugin does not send.
- **Approximate docket totals.** `type=r` counts use cardinality aggregation
  (±6% above 2,000 results); `type=r` nests at most three documents per docket.
- **Snippets and excerpts.** `summary_short` is a search snippet (≤500 chars,
  tags stripped, clipped to 300), not a holding. `text_excerpt` is capped at
  3,000 chars and comes from the first sub-opinion on a cluster; concurrences
  and dissents may be omitted.
- **Rate limits.** Documented authenticated default: 5 requests/minute, 50/hour,
  125/day (expandable via Free Law Project membership). Live keyless `/courts/`
  probes hit the same 5/min throttle. `court_detail kind=opinion` can spend 4
  requests; budget accordingly and do not retry in a loop.
- **Privacy.** Search queries are logged by CourtListener per its privacy
  policy (can be disabled in the account profile) and results are cached for
  ten minutes. Do not put confidential information in queries.
- **API evolution.** Docs moved to wiki.free.law; CourtListener documents future
  v5 identifier changes (`uid`, removal of `id` for documents). Shapes are
  verified against v4 as of 2027-01-02.

## Tests

Offline only (fake fetcher / monkeypatched `urlopen`); the shared
`sentinel-bridge/tests/conftest.py` is copied verbatim and
`tests/court_desk_test_support.py` maps `court-desk` → `eva_court_desk_plugin`:

```
cd /srv/eva-agent && PY=/srv/eva-home/installs/c4b83665aad36203/environments/287b8834ab3840bbada057fcf608c3c9/venv/bin/python3.14; timeout 300 env UV_CACHE_DIR=/srv/eva-home/cache/uv uv run --no-project --with pytest --python "$PY" python -m pytest /srv/eva-market/plugins/court-desk/tests -q
```
