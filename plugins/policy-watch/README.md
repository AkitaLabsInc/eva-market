# policy-watch

Policy Watch for Eva — search US federal documents (Federal Register), US bills
(Congress.gov) and UK guidance/news (GOV.UK) in one call.

- **Tools** (toolset `policy`): `policy_status`, `policy_search`
- **CLI**: `eva policy status | search`
- **Sources**: Federal Register (keyless), Congress.gov (free API key required), GOV.UK (keyless)
- **Requires**: Eva `>=1.1.0`; standard library only

## Sources (verified live 2027-01-02)

| Source | Request | Auth |
|---|---|---|
| Federal Register documents | `GET https://www.federalregister.gov/api/v1/documents.json?conditions[term]=&per_page=&order=newest` | none |
| Congress.gov bills | `GET https://api.congress.gov/v3/bill?format=json&limit=250` | **free API key required** (`congress_api_key`, sent as `X-Api-Key` header) |
| GOV.UK search | `GET https://www.gov.uk/api/search.json?q=&count=` | none |

Important Congress.gov finding: the v3 `/bill` list endpoint **has no keyword/full-text
search** (its documented parameters are `format`, `offset`, `limit`, `fromDateTime`,
`toDateTime`, dates and `policyArea`; the API returns `API_KEY_MISSING` without a key).
Sending a `query` parameter is ignored by the API, so this plugin does not pretend
otherwise: for the `congress` source it fetches the latest bills page (up to the API
maximum of 250) and keeps bills whose title contains **every** query word, case-insensitive.
That is a recent-bills title filter, not a full-text search of all legislation — the result
`notes.congress` says how many bills were fetched and matched. The official API key is free
from api.congress.gov and is sent in the `X-Api-Key` header (never in the URL) and never
echoed.

Federal Register and GOV.UK were checked keyless. Federal Register terms go in
`conditions[term]`; GOV.UK uses `q` and `count`. Both accept `limit` up to 100.

## Tools

### `policy_status`

Sources, URLs, whether `congress_api_key` is configured, limits and settings. No network
request, no key echoed.

### `policy_search`

| Argument | Type | Default | Meaning |
|---|---|---|---|
| `query` | string | required | Keyword or phrase (max 200 characters) |
| `sources` | string | `federal_register,congress,govuk` | CSV of sources; aliases `fr`, `uk`, `all`; empty = all |
| `limit` | int 1–100 | `10` | Maximum results **per source** (clamped) |

Returns:

```
{
  query, sources_requested, sources_ok, limit_per_source,
  count, results, totals, errors, partial, notes
}
```

Common result shape: `{source, id, title, date, type, url, summary, meta}`.

- `federal_register`: `id` = document number, `date` = publication date, `type` = Rule /
  Proposed Rule / Notice, `url` = html_url, `summary` = abstract, `meta.agencies` = agency
  names.
- `congress`: `id` = e.g. `HR 123`, `type` = `bill`, `date` = latest action date (else
  introduced/update date), `url` = congress.gov bill page, `summary` = latest action text,
  `meta` = `{congress, number, bill_type, origin_chamber, latest_action, latest_action_date,
  introduced_date, update_date}`. Only bills whose title matches all query words are kept.
- `govuk`: `id` = link path, `date` = public timestamp date, `type` = format, `url` =
  `https://www.gov.uk<path>`, `summary` = description, `meta.organisations` = organisation
  titles.

Behaviour details:

- **Missing Congress.gov key**: if other sources are selected, `congress` is skipped,
  recorded in `errors.congress` with reason `missing_api_key`, and `partial` is true. If
  `sources` selects only `congress` (or every selected source fails), the tool returns a
  `ToolError` with reason `missing_api_key`.
- **Per-source failures**: an upstream error for one source does not stop the others; it
  is recorded in `errors[source] = {reason, message}` and `partial` is true. If nothing
  succeeded, the tool returns a `ToolError` (single source: that source's reason/message;
  multiple: `all sources failed — …`).
- `totals` holds each source's reported total where available (FR `count`, GOV.UK `total`,
  Congress `pagination.count`) or `null`; `notes.congress` explains Congress coverage.
- `limit` applies per source, so a default all-source search returns up to `3 × limit`
  results.

Errors: `invalid_arguments` (empty/overlong query, unknown source), `missing_api_key`,
`auth`, `invalid_query`, `rate_limited`, `http`, `network`, `parse`, `blocked_url`.

## CLI

```bash
eva policy status [--json]
eva policy search "water infrastructure" [--sources federal_register,congress,govuk] [--limit 10] [--json]
eva policy search "data protection" --sources uk --limit 5
```

CLI failures print `✗ <message>` and exit 1.

## Settings

| Key | Default | Meaning |
|---|---|---|
| `congress_api_key` | `""` | **Required for the congress source**; free key from api.congress.gov. Sent as `X-Api-Key`; never in URLs or errors. Federal Register and GOV.UK work without it. |
| `request_timeout_seconds` | `15` | Per-request timeout, 1–120 s |

```bash
eva config set --force plugins.entries.policy-watch.settings.congress_api_key <key>
```

## Disclosure and limits

- **Fixed hosts only**: `www.federalregister.gov`, `api.congress.gov`, `www.gov.uk` over
  HTTPS with stdlib `urllib`, a 15 s default timeout and a plugin User-Agent
  (`Eva Policy Watch/0.1`). Query parameters are built with `urllib.parse.urlencode`; no
  URL is accepted from tool arguments.
- **No local storage, no telemetry, no subprocesses, no background jobs.**
- **Limits**: `limit` is clamped to 1–100 per source. Congress fetches a single page of at
  most 250 recent bills and never paginates beyond it; its title filter is intentionally
  narrow. Federal Register and GOV.UK return relevance/newest-ordered matches for the
  query; only the first page per source is read.
- **Data caveats**: results are as published by each source and may be corrected or
  superseded. GOV.UK search covers guidance, news, consultations and more — check `type`.
  Congress.gov bill `title` matching means a relevant bill whose title lacks a query word
  will be missed; broaden the query or use fewer words. Nothing here is legal advice.

## Tests

Fully offline: an injected `FakeFetcher` returns canned JSON; no network is used.

```bash
cd /path/to/eva-agent
timeout 300 uv run --with pytest --no-project python -m pytest \
  /path/to/eva-market/plugins/policy-watch/tests -q
```

Coverage: manifest/tool/CLI declarations, Federal Register query/parse, GOV.UK
query/parse, Congress header key/coverage filter, missing-key skip vs error, key rejection
mapping, partial and all-failed searches, alias/limit validation, status, tool `ToolError`
returns and CLI exit codes.

## Files

| File | Role |
|---|---|
| `__init__.py` | `Plugin()`, tool declarations, `TOOLSET = "policy"` |
| `tools.py` | `ToolParams` models and handlers returning `ToolError` |
| `store.py` | Settings, urllib fetcher, three source searches, combined search, `PolicyError` |
| `cli.py` | `eva policy …` command registration and formatting |
| `plugin.yaml` | Manifest and config schema |
| `tests/` | Offline pytest suite |
