# SEC EDGAR (Eva plugin)

Keyless, official US SEC data for Eva: company profiles, filings, full-text search (EFTS),
XBRL financial statements and concepts, filing document text/indexes, Form 4 insider trades
and new-filing watches.

Part of the Eva finance suite — original MIT code by Akita Labs (no upstream project).

## Install

```bash
eva plugins install sec-edgar
```

## Configuration

Set a descriptive **User-Agent** — the SEC requires automated clients to identify themselves
with an organisation and a contact email, and answers HTTP 403 otherwise.

```bash
eva config set sec-edgar.user_agent "Your Name you@example.com"
# or via the declared env var in the profile .env:
# EVA_SEC_USER_AGENT="Your Name you@example.com"
```

Settings (`plugins.entries.sec-edgar.settings`):

| Setting | Default | Meaning |
|---|---|---|
| `user_agent` | — | SEC User-Agent (env `EVA_SEC_USER_AGENT` wins) |
| `min_request_interval_ms` | 220 | minimum gap between request starts (stays under SEC's 10 req/s fair-access limit) |
| `submissions_ttl_minutes` | 10 | cache TTL for submissions JSON (profile, filings, Form 4 list) |
| `companyfacts_ttl_minutes` | 720 | cache TTL for XBRL company facts and concepts |
| `tickers_ttl_minutes` | 1440 | cache TTL for the `company_tickers.json` index |
| `search_ttl_minutes` | 5 | cache TTL for EFTS full-text searches |
| `documents_ttl_minutes` | 60 | cache TTL for filing documents and index JSON |

Set a TTL to `0` to disable caching for that kind.

## Tools (`sec_edgar` toolset)

| Tool | What it does |
|---|---|
| `edgar_company` | Profile: name, tickers/exchanges, CIK, SIC, address, websites, former names, 12-month filing count |
| `edgar_filings` | Recent filings by form type (`forms="10-K,8-K"`, default 10-K/10-Q/8-K), links included |
| `edgar_search` | EDGAR full-text search with form, date and company filters |
| `edgar_financials` | Statement metrics from XBRL companyfacts: `income`, `balance`, `cashflow`; `annual` or `quarterly` |
| `edgar_concept` | One raw XBRL concept, e.g. `us-gaap:Revenues` |
| `edgar_document` | Filing index listing or cleaned document text, paged with `offset`/`max_chars` |
| `edgar_insider_trades` | Recent Form 4 ownership filings parsed into trade rows |
| `edgar_filing_changes` | Filings in the last N days — pair with an Eva cron job for a filing watch |

CLI: `eva edgar company|filings|search|financials|insider|document|changes …`
(`eva edgar --help` shows usage; every command prints the same data as the tool).

## Data sources

- `https://www.sec.gov/files/company_tickers.json` — ticker/CIK index
- `https://data.sec.gov/submissions/CIK##########.json` — filings history
- `https://data.sec.gov/api/xbrl/companyfacts/…` and `companyconcept/…` — XBRL
- `https://efts.sec.gov/LATEST/search-index` — full-text search (undocumented SEC endpoint; failures are reported honestly)
- `https://www.sec.gov/Archives/edgar/data/…` — filing indexes (`index.json`) and documents

No API key, no account. Requests are serialised through one rate limiter and retried with
`Retry-After` / exponential backoff on 403/408/425/429/5xx. Redirects are not followed.
Only data.sec.gov, www.sec.gov and efts.sec.gov are contacted.

## Disclosure

- **Network:** the five SEC hosts above only, with the URLs derived from your query
  (tickers, CIK, accessions, search terms).
- **Files:** JSON/text cache entries under `<plugin data dir>/cache/` and an accession
  lookup index in `<plugin data dir>/accession_index.json`; nothing else is written.
- **No subprocesses, no telemetry, no background work.**
- SEC data is public record, may be amended, and is not investment advice.

## Tests

Offline suite (fixtures are trimmed real SEC responses):

```bash
cd /srv/eva-agent && UV_CACHE_DIR=/srv/eva-home/cache/uv \
  uv run --no-project --with pytest \
  --python "$(ls /srv/eva-home/installs/c4b83665aad36203/environments/*/venv/bin/python3.14 | head -1)" \
  python -m pytest /srv/eva-market/plugins/sec-edgar/tests -q
```

## Platform notes

Pure Python stdlib (plus the Eva SDK). Works on NetBSD, FreeBSD, Linux and Adamantium.
