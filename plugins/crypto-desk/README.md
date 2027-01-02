# crypto-desk

Eva plugin `crypto-desk` — keyless crypto market data from the CoinGecko public API v3 (toolset `crypto`): `crypto_status`, `crypto_price`, `crypto_markets`, `crypto_detail`, plus the `eva crypto status|price|markets|detail` CLI. See `plugin.yaml`.

## Source (verified 2027-01-02)

CoinGecko public API v3 at `https://api.coingecko.com/api/v3`, no API key required; optional free Demo key (`coingecko_api_key` setting or `COINGECKO_API_KEY` env) sent as header `x-cg-demo-api-key` only when set.

- `GET /ping` → `{"gecko_says":"(V3) To the Moon!"}` (HTTP 200).
- `GET /simple/price?ids=bitcoin,ethereum&vs_currencies=usd,cad&include_24hr_change=true&include_market_cap=true` → per-coin map `{bitcoin: {usd, usd_market_cap, usd_24h_change, cad, cad_market_cap, cad_24h_change}, ...}`. Unknown ids are silently omitted (HTTP 200 `{}`).
- `GET /coins/markets?vs_currency=cad&order=market_cap_desc&per_page=3&page=1&price_change_percentage=24h` → list of rows with `id, symbol, name, image, current_price, market_cap, market_cap_rank, price_change_percentage_24h, total_volume, last_updated` (and more).
- `GET /search?query=bitcoin` → `{coins, rwas, exchanges, icos, categories, nfts}`; `coins[]` entries carry `id, name, api_symbol, symbol, market_cap_rank, thumb, large`. Unknown query returns `coins: []`.
- `GET /coins/bitcoin?localization=false&tickers=false&market_data=true&community_data=false&developer_data=false` → `id, symbol, name, description.en` (HTML), `categories[]`, `market_data.current_price` / `market_cap` / `ath` / `atl` maps keyed by currency, `market_cap_rank`, `circulating_supply`, `links.homepage[]`, `links.whitepaper`, `market_data.last_updated`. Unknown coin id → HTTP 404 `{"error":"coin not found"}`.

### What live checks showed

- `/simple/price`, `/coins/markets` and `/coins/bitcoin` were all reachable keyless on 2027-01-02. The same BTC snapshot read 47329 USD / 63196 CAD on `/simple/price`, 63196 CAD on `/coins/markets`, and 47246 USD / 63085 CAD on `/coins/bitcoin` — endpoints disagree slightly because of caching/aggregation, so values are indicative snapshots.
- **Keyless rate limit hit almost immediately:** after about four rapid requests, CoinGecko returned **HTTP 429** with `retry-after: 60` and body `{"status":{"error_code":429,"error_message":"You've exceeded the Rate Limit. Please visit https://www.coingecko.com/en/api/pricing to subscribe to our API plans for higher rate limits."}}`. After the window cleared, the probes above answered normally. CoinGecko's keyless docs state ~5 calls/min per IP from a shared dynamic pool and recommend exponential backoff; keyless access is not for production or scheduled polling.
- CoinGecko's docs require attribution when displaying its data (`https://brand.coingecko.com/resources/attribution-guide`); every network response includes `attribution`.
- Demo key auth docs: header `x-cg-demo-api-key` (recommended) or query `x_cg_demo_api_key` against the same `api.coingecko.com/api/v3` base. Keyless docs warn against sending the demo header on the keyless pool, so this plugin only adds the header when a key is configured.

## Tools

| Tool | Arguments | Returns |
| --- | --- | --- |
| `crypto_status` | none | `{ok, plugin, keyless, keyless_supported, api_key_configured, api_key_source, mode, source, api_base, docs_url, attribution, attribution_url, disclaimer, default_vs_currency, supported_vs_currencies, timeout_seconds, rate_limits, limits, endpoints, caveats, verified, verified_notes, notes}`. No network. |
| `crypto_price` | `coins` (csv string or list, ≤10 ids/symbols/names), `vs_currency?` (`cad|usd|eur|gbp`, default config `cad`) | `{ok, service, currency, count, prices:[{id, symbol?, name?, price, currency, change_24h_pct?, market_cap?}], source, attribution, disclaimer, request_urls, unresolved?, note?}`. |
| `crypto_markets` | `vs_currency?`, `limit?` (1-25, default 10), `page?` (1-10, default 1) | `{ok, service, currency, count, markets:[{id, symbol, name, price, market_cap?, rank?, change_24h_pct?, volume_24h?, image?}], source, attribution, disclaimer, request_url}`. |
| `crypto_detail` | `coin` (lowercase CoinGecko id), `vs_currency?` | `{ok, service, id, symbol, name, description_short?, categories?, current_price?, currency, market_cap?, rank?, circulating_supply?, ath?, atl?, homepage?, whitepaper?, last_updated?, source, attribution, disclaimer, request_url}`. |

- **Price resolution.** `crypto_price` first sends all tokens (lower-cased) to `/simple/price` as ids. Tokens CoinGecko does not recognize are resolved through `/search` only on an exact case-insensitive match for id, symbol or name (lowest `market_cap_rank` wins among exact matches); resolved ids are quoted with a second `/simple/price` call. `symbol`/`name` are present only for tokens resolved via `/search`. Unknown tokens are omitted and listed in `unresolved` with a `note`; if none resolve, the tool returns `ToolError` `not_found` (with `candidates` when `/search` had close matches). Prefer ids to minimize calls under the keyless limit.
- **Validation.** Coin tokens must be 1-80 chars of letters/digits/space/`._'-`, max 10 per call; coin ids for `crypto_detail` are lowercase slugs (`^[a-z0-9][a-z0-9._-]{0,99}$`, upper input is lower-cased). Currencies are lower-cased and must be one of `cad, usd, eur, gbp`.
- **Normalization.** `price_change_percentage_24h` → `change_24h_pct` (percentage number), `total_volume` → `volume_24h`, `market_cap_rank` → `rank`, symbols upper-cased. Non-numeric/missing optional fields are omitted, never fabricated. Detail descriptions are HTML-stripped and clipped to 400 chars; categories capped at 20.
- **Errors.** All handlers return `hermes_sdk.ToolError` (never raise) with `details.reason`: `invalid_coins`, `invalid_coin_id`, `invalid_currency`, `invalid_limit`, `invalid_page`, `not_found`, `rate_limited` (with `details.status` and `details.retry_after` when sent), `unauthorized` (bad/rejected Demo key), `invalid_request`, `http_error`, `network_error`, `response_too_large`, `invalid_response`, `invalid_url`, `internal_error`.

## Caveats

- **Not financial advice.** Crypto markets are volatile and this data is informational only; prices differ across exchanges and CoinGecko aggregates third-party sources that may be delayed or incomplete. Do not trade, invest, or make tax/accounting decisions on it alone.
- **Data may lag / endpoints disagree.** `/simple/price` has no `last_updated`; `/coins/markets` and `/coins/<id>` do. On 2027-01-02 the same BTC snapshot differed by ~0.2% between endpoints. Treat values as indicative.
- **Keyless rate limit.** ~5 calls/min per IP shared across all keyless users, dynamic; 429s carry `Retry-After` (60 s observed). Back off or configure a free Demo API key (higher plan quota; see `https://www.coingecko.com/en/api/pricing`). Symbols/names cost extra `/search` calls.
- **Attribution & terms.** CoinGecko attribution is required when displaying data; CoinGecko API Terms of Service apply. No SLA.
- **Ambiguity.** Symbols/names are not unique; only exact matches resolve and the best-ranked exact match wins. Ambiguous or misspelled terms return `not_found` instead of guessing.
- **Network.** Production transport is stdlib `urllib` only: read-only HTTPS GETs to `api.coingecko.com/api/v3` with `User-Agent: EvaCryptoDesk/0.1 (contact@example.invalid)`, per-request timeout (5-120 s, default 20), 6 MiB response cap. No telemetry, subprocesses, extra dependencies or disk writes. The Demo key is never echoed or logged.

## CLI

`eva crypto status [--json]`
`eva crypto price <coins> [--currency cad|usd|eur|gbp] [--json]`
`eva crypto markets [--currency cad|usd|eur|gbp] [--limit N] [--page N] [--json]`
`eva crypto detail <coin_id> [--currency cad|usd|eur|gbp] [--json]`

Failures exit 1 with `✗ …`; `--json` prints the full payload. The CLI `crypto` command was checked statically against existing plugin CLI names and built-in `hermes_cli` command names; no conflict was found.

## Tests

```sh
cd /srv/eva-agent && timeout 300 env UV_CACHE_DIR=/srv/eva-home/cache/uv \
  uv run --no-project --with pytest --with pydantic --python /usr/pkg/bin/python3.14 \
  python -m pytest /srv/eva-market/plugins/crypto-desk/tests -q
```

Offline only: tests monkeypatch `store.fetch_json` for endpoint behavior and `urllib.request.urlopen` for transport behavior (headers, 429/Retry-After, 404, size cap, invalid JSON, blocked URLs); no network in tests.
