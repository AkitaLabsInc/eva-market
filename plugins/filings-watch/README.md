# filings-watch

Filings Watch for Eva — resolve US tickers to SEC CIKs, list recent EDGAR filings and
read XBRL company facts. No API key; SEC requires a descriptive User-Agent.

- **Tools** (toolset `filings`): `filings_status`, `filings_recent`, `filings_facts`
- **CLI**: `eva filings status | recent | facts`
- **Sources**: `www.sec.gov/files/company_tickers.json`, `data.sec.gov/submissions/CIK##########.json`,
  `data.sec.gov/api/xbrl/companyfacts/CIK##########.json`
- **Requires**: Eva `>=1.1.0`; standard library only

## Sources (verified live 2027-01-02)

| Request | Purpose | Notes |
|---|---|---|
| `GET https://www.sec.gov/files/company_tickers.json` | ticker → CIK + title map | ~700 KB; cached in plugin data dir for `ticker_cache_ttl_hours` (default 168) |
| `GET https://data.sec.gov/submissions/CIK##########.json` | company profile + `filings.recent` | about the latest 1000 filings as parallel arrays |
| `GET https://data.sec.gov/api/xbrl/companyfacts/CIK##########.json` | XBRL facts by taxonomy/concept/unit | several MB for large filers; fetched only by `filings_facts` |

Both hosts require a `User-Agent` with contact information; requests without one can be
blocked (HTTP 403). The plugin sends the `sec_user_agent` setting with every SEC request.
The default is a privacy-safe placeholder, `Eva Research contact@example.invalid` — replace
it with a real contact before heavy use. CIKs are zero-padded to 10 digits in URLs.

## Tools

### `filings_status`

Source URLs, limits, `sec_user_agent` state (configured / is_default — value itself is
never echoed), and ticker cache state (`cached`, `count`, `fetched_at`, `ttl_hours`).
No network request.

### `filings_recent`

| Argument | Type | Default | Meaning |
|---|---|---|---|
| `ticker` | string | required | Ticker as listed in `company_tickers.json` (case-insensitive; `.`/`-` share-class variants tried) |
| `forms` | string | `""` | CSV of form types, e.g. `10-K,10-Q,8-K`; a token matches amendments like `10-K/A` |
| `limit` | int 1–100 | `10` | Maximum filings to return (clamped) |

Returns `{source: "sec_edgar", ticker, cik, company, tickers, forms_filter, limit,
total_recent, matched, count, truncated, ticker_cache, filings}` where `ticker_cache` is
`hit` or `fetched`.

Each filing: `{accession_number, form, filing_date, report_date, acceptance_datetime,
primary_document, primary_doc_description, items, is_xbrl, url}`; `url` is the Archives
document link (`https://www.sec.gov/Archives/edgar/data/<cik>/<accession>/<primary>`) when
a primary document exists, else null. Only the `filings.recent` block is searched; older
filings stored in separate `filings.files` pages are not fetched (documented limitation).

### `filings_facts`

| Argument | Type | Default | Meaning |
|---|---|---|---|
| `ticker` | string | required | Ticker as above |
| `concept` | string | `""` | XBRL concept name (case-insensitive exact match; searched in `us-gaap`, `ifrs-full`, `dei`, then other taxonomies) |
| `limit` | int 1–100 | `12` | Maximum fact rows to return (clamped) |

With `concept`: returns `{source, ticker, cik, company, ticker_cache, found: true, concept,
taxonomy, label, description, units, limit, total, count, truncated, facts}`. Fact rows
are `{unit, start, end, val, accn, fy, fp, form, filed, frame}`, sorted by newest `end`
date first (then filed date/accession). `total` is all facts for the concept across units;
`count` is the returned slice. Values are as filed (mixed units possible, e.g. `USD` or
`shares`) — check `unit`.

Without `concept`: returns `found: null`, `taxonomies` counts, `concept_count` and up to
200 `concepts` names (us-gaap first, then ifrs-full/dei/others) with `concepts_truncated`.
If a concept is not found: returns `found: false` with `suggestions` (substring/close
matches) — not an error.

## Errors

Tools return `ToolError` with `details.reason`: `invalid_arguments` (bad ticker shape,
bad form filter, bad concept), `ticker_not_found` (not in SEC's map; suggestions are not
made — check the symbol), `not_found` (HTTP 404), `auth` (401/403 — often User-Agent
blocked), `rate_limited` (429), `http`, `network`, `parse`, `blocked_url`. CLI failures
print `✗ <message>` and exit 1.

## CLI

```bash
eva filings status [--json]
eva filings recent AAPL [--forms 10-K,10-Q] [--limit 10] [--json]
eva filings facts AAPL [--concept Revenues] [--limit 12] [--json]
```

## Settings

| Key | Default | Meaning |
|---|---|---|
| `sec_user_agent` | `Eva Research contact@example.invalid` | User-Agent sent to SEC (required by SEC; replace with a real contact). Newlines collapse to spaces |
| `request_timeout_seconds` | `20` | Per-request timeout, 1–120 s (companyfacts can be multi-MB) |
| `ticker_cache_ttl_hours` | `168` | Hours the ticker map stays cached (0–8760; 0 = fetch every time) |

```bash
eva config set --force plugins.entries.filings-watch.settings.sec_user_agent "Your Name you@your-domain"
```

## Disclosure and limits

- **Fixed hosts only**: `www.sec.gov` (ticker map, Archives links are output only and
  never fetched by this plugin) and `data.sec.gov` (submissions, companyfacts) over HTTPS
  with stdlib `urllib` and a timeout. URLs are built from fixed prefixes plus validated
  tickers, integer CIKs zero-padded to 10 digits, and accession/document names from SEC's
  own JSON (quoted). No URL is accepted from tool arguments.
- **Local storage**: the ticker map cache (`company_tickers.json`, public data only) in
  the plugin data directory. No other files. No telemetry, no subprocesses, no background
  jobs.
- **Limits**: `limit` is clamped to 1–100 for filings and facts. `filings_recent` reads
  only the recent block; `filings_facts` fetches the whole companyfacts document (capped at
  32 MB) and returns at most `limit` rows.
- **Caveats**: filing metadata and XBRL values are as filed with the SEC and may be
  amended (look for `/A` forms) or restated. `ticker_cache: fetched` means the ticker map
  was refreshed; `sec_user_agent` default is a placeholder and may be throttled or refused
  by SEC under heavy use. Not investment advice.

## Tests

Fully offline: an injected `FakeFetcher` returns canned JSON; the ticker cache is a
temporary file; no network is used.

```bash
cd /path/to/eva-agent
timeout 300 uv run --with pytest --no-project python -m pytest \
  /path/to/eva-market/plugins/filings-watch/tests -q
```

Coverage: manifest/tool/CLI declarations, submissions/forms/URL parsing, ticker dot/dash
fallback, ticker cache hit/expiry/zero-TTL, facts sorting/concept lookup/dei/not-found
suggestions, error mapping, User-Agent handling, status, tool `ToolError` returns and CLI
exit codes.

## Files

| File | Role |
|---|---|
| `__init__.py` | `Plugin()`, tool declarations, `TOOLSET = "filings"` |
| `tools.py` | `ToolParams` models and handlers returning `ToolError` |
| `store.py` | Settings, ticker cache, SEC fetcher/parsers, `FilingsError` |
| `cli.py` | `eva filings …` command registration and formatting |
| `plugin.yaml` | Manifest and config schema |
| `tests/` | Offline pytest suite |
