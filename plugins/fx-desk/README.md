# fx-desk

Eva plugin `fx-desk` — keyless reference exchange rates and conversion (toolset `fx`): `fx_status`, `fx_rates`, `fx_convert`, `fx_history`, plus the `eva fx status|rates|convert|history` CLI. See `plugin.yaml`.

## Source (verified 2027-01-02)

Frankfurter API v2 at `https://api.frankfurter.dev/v2`, no API key:

- `GET /v2/rates?base=USD&quotes=CAD&providers=ecb` → `[{date, base, quote, rate}]` (latest ECB working day; on 2027-01-02 the ECB date was 2026-12-31).
- `GET /v2/rate/{base}/{quote}?providers=ecb` → single `{date, base, quote, rate}` object (same-currency returns the identity rate 1).
- `GET /v2/rates?base=USD&quotes=CAD&from=YYYY-MM-DD&to=YYYY-MM-DD&providers=ecb` → per-day records on ECB publication days only.
- `GET /v2/currencies`, `GET /v2/providers`, `GET /v2/providers/ecb` for coverage.

The plugin pins `providers=ecb` by default so results are **ECB reference rates** (30 active currencies in the latest USD-based feed, working days only). Config `provider=blend` opts into Frankfurter's blended rates across 138 providers (219 currencies + 39 other assets); blended rates are Frankfurter's own calculation and can carry forward onto weekends.

### What live checks showed

- `https://api.frankfurter.app/v1/*` returns **HTTP 301** to `https://api.frankfurter.dev/v1/*`; v1 is deprecated in favour of v2 but still served.
- `/v1/latest?base=USD&symbols=CAD` and `/v1/currencies` answered 200 (the latter with 30 codes), but **`/v1/rates` and `/v1/convert` returned 404** — v1 exposes `/v1/latest`, `/v1/currencies`, `/v1/{date}` and `/v1/{start}..{end}`, and docs say conversion is done client-side. v2 is used throughout instead.
- Without `providers=ecb`, `/v2/rates` returned the blended latest dated 2027-01-02 (rate 1.4419); with `providers=ecb` it returned the ECB rate dated 2026-12-31 (rate 1.4434). That is why ECB is pinned by default.
- Invalid currency returns HTTP 422 `{"status":422,"message":"invalid currency: ZZZ"}`; an ECB-uncovered quote returns HTTP 200 `[]` (e.g. USD→AED); an unquoted base returns HTTP 422 `"ECB doesn't quote AED; try base=EUR"`.

## Tools

| Tool | Arguments | Returns |
| --- | --- | --- |
| `fx_status` | none | `{ok, plugin, keyless, provider, source, api_base, docs_url, default_base, timeout_seconds, coverage, limits, sources, caveats, verified, verified_notes, notes}`. No network. |
| `fx_rates` | `base?` (default `default_base`, USD), `symbols?` (csv string or list, ≤30) | `{ok, service, base, date, rates:{CODE: number}, count, provider, source, request_url}`. |
| `fx_convert` | `amount` (>0), `from`, `to` | `{ok, service, amount, from, to, result, rate, date, provider, source, request_url, note}`; result rounded to 2 decimals. |
| `fx_history` | `from`, `to`, `start_date`, `end_date` | `{ok, service, base, target, start, end, count, points:[{date, rate}], provider, source, request_url, note?}`; range ≤ 90 calendar days, points filtered to the range. |

Currency codes must match `^[A-Za-z]{3}$` and are upper-cased. Errors are returned as `hermes_sdk.ToolError` (never raised) with `details.reason`: `invalid_currency`, `invalid_amount`, `invalid_symbols`, `invalid_pair`, `invalid_date`, `invalid_date_range`, `invalid_provider`, `not_found`, `rate_limited`, `invalid_request`, `http_error`, `network_error`, `response_too_large`, `invalid_response`, `invalid_url`, `internal_error`, plus `details.status` when upstream answered.

## Caveats

- **Reference rates only** — ECB daily reference rates (mid rates), not transaction rates. Banks, card networks and bureaux add spreads and fees; verify material payments.
- **No weekend/holiday updates** — ECB publishes on working days around 16:00 CET; on 2027-01-02 the latest rate was dated 2026-12-31. History has sparse points on publication days only (no interpolation).
- **Blended mode** — `provider=blend` uses Frankfurter's blend of 138 providers and 219 currencies + 39 assets; rates can shift as data arrives and differ from any single central bank.
- **No SLA** — no key and no quota, but requests are rate-limited; cache for high volume.
- **Network** — stdlib `urllib` only, HTTPS GETs to `api.frankfurter.dev/v2` with `User-Agent: EvaFxDesk/0.1 (contact@example.invalid)`, per-request timeout, 4 MiB cap. No keys, telemetry, subprocesses or disk writes.

## CLI

`eva fx status [--json]`
`eva fx rates [--base CODE] [--symbols CAD,EUR] [--json]`
`eva fx convert <amount> <from> <to> [--json]`
`eva fx history <from> <to> <start_date> <end_date> [--json]`

Failures exit 1 with `✗ …`; `--json` prints the full payload.

## Tests

```sh
cd /srv/eva-agent && timeout 300 env UV_CACHE_DIR=/srv/eva-home/cache/uv \
  uv run --no-project --with pytest \
  --python /srv/eva-home/installs/c4b83665aad36203/environments/287b8834ab3840bbada057fcf608c3c9/venv/bin/python3.14 \
  python -m pytest /srv/eva-market/plugins/fx-desk/tests -q
```

Offline only: tests monkeypatch `store.fetch_json` and `urllib.request.urlopen`; no network in tests.
