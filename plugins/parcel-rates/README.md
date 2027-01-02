# parcel-rates

Eva plugin **parcel-rates** — compare EasyPost shipping rate quotes and verify US/CA addresses.
Quotes only: it never creates or buys labels, postage or insurance.

- **Toolset:** `parcel-rates` (`parcel_status`, `parcel_rate_quote`, `parcel_verify_address`)
- **CLI:** `eva parcel-rates status`, `eva parcel-rates quote`, `eva parcel-rates verify`
- **API:** EasyPost v2 at `https://api.easypost.com/v2` (HTTP Basic auth; API key as username, blank password)
- **Version:** 0.1.0 · MIT · Akita Labs · requires Eva `>=1.1.0`

## Install and enable

```bash
eva plugins install parcel-rates --enable
# or, for a local checkout:
#   copy plugins/parcel-rates into $HERMES_HOME/plugins/parcel-rates
#   eva plugins enable parcel-rates
```

## Configuration

| Key | Where | Default | Purpose |
|---|---|---|---|
| `EASYPOST_API_KEY` | profile `.env` (`eva config set EASYPOST_API_KEY <key>` writes `UPPER_SNAKE` names to `.env`) | unset | EasyPost API key. Test keys start with `EZTK`; production keys start with `EZAK`. |
| `easypost_api_key` | `plugins.entries.parcel-rates.settings.easypost_api_key` | `""` | Optional plugin setting; if non-empty it takes precedence over `EASYPOST_API_KEY`. Declared as a secret field in `plugin.yaml` with `env: EASYPOST_API_KEY`, so the settings UI stores it in `.env` too. |
| `request_timeout_seconds` | `plugins.entries.parcel-rates.settings.request_timeout_seconds` | `20` | Per-request HTTPS timeout, clamped to 5–120 s. |
| `default_rate_limit` | `plugins.entries.parcel-rates.settings.default_rate_limit` | `25` | Rates returned when `limit` is omitted, clamped to 1–50. |

Without a key, `parcel_status` reports `configured: false` and both quote/verify tools return a
`ToolError` with `details.reason = "missing_api_key"`. The key is sent only as the HTTP Basic
username to `api.easypost.com`, scrubbed from any upstream message, and never returned by status,
results or errors.

Set the key without echoing it into chat:

```bash
eva config set EASYPOST_API_KEY EZTK...        # writes .env
# or keep it in plugins.entries.parcel-rates.settings.easypost_api_key (config.yaml)
```

## Tools

### `parcel_status()`

No network request. Returns:

```json
{
  "ok": true,
  "plugin": "parcel-rates",
  "version": "0.1.0",
  "toolset": "parcel-rates",
  "tools": ["parcel_status", "parcel_rate_quote", "parcel_verify_address"],
  "configured": true,
  "key_source": "settings",
  "api_base": "https://api.easypost.com/v2",
  "auth": "HTTP Basic (API key as username, blank password)",
  "endpoints": {
    "rate_quote": "POST https://api.easypost.com/v2/shipments",
    "verify_address": "POST https://api.easypost.com/v2/addresses"
  },
  "limits": {
    "max_weight_oz": 8000.0, "max_weight_lb": 500.0, "max_dimension_in": 108.0,
    "max_predefined_package_chars": 40, "default_rate_limit": 25, "max_rate_limit": 50,
    "max_carriers_filter": 10, "request_timeout_seconds": 20.0,
    "address_field_max_chars": {"name": 100, "company": 100, "street1": 120, "street2": 120,
                                 "city": 60, "state": 40, "zip": 20, "phone": 30},
    "countries": ["US", "CA"]
  },
  "key_setting": "easypost_api_key (or EASYPOST_API_KEY in the profile .env)",
  "test_mode_note": "EasyPost test keys start with EZTK and return simulated rates; production keys start with EZAK. This plugin never buys labels, postage or insurance.",
  "notes": ["..."]
}
```

`key_source` is `"settings"`, `"env"` or `null`; the key value is never included.

### `parcel_rate_quote(from, to, parcel, carriers?, limit?)`

Parameters (strict object; extra keys rejected):

- `from`, `to` — address objects: required `street1`, `city`, `state`, `zip`; optional `name`,
  `company`, `street2`, `phone`; `country` is `"US"` or `"CA"` (default `"US"`, case-insensitive).
  Field caps: name/company 100, street1/street2 120, city 60, state 40, zip 20, phone 30 chars.
- `parcel` — required `weight_oz` (ounces, `> 0`, `<= 8000` = 500 lb); optional `length_in`,
  `width_in`, `height_in` (inches, all three or none, each `> 0` and `<= 108`); optional
  `predefined_package` (up to 40 chars, e.g. `FlatRateEnvelope`, `SmallFlatRateBox`, `Parcel`).
  EasyPost requires `weight_oz`; dimensions or a predefined package are optional, though some
  carriers require dimensions for certain services.
- `carriers` — optional carrier filter: name, comma-separated string, or list; case-insensitive,
  max 10 names, 40 chars each.
- `limit` — optional max rates returned after sorting cheapest first; clamped to 1–50 (default
  from `default_rate_limit`).

Request sent to EasyPost:

```http
POST https://api.easypost.com/v2/shipments
Authorization: Basic base64("<api_key>:")
Content-Type: application/json

{"shipment": {"to_address": {...}, "from_address": {...}, "parcel": {"weight": 16.0, "length": 9.0, "width": 6.0, "height": 2.0}}}
```

The tool reads the `rates` array from the response. It never calls `/v2/shipments/{id}/buy` or
any label, postage or insurance endpoint.

Returns:

```json
{
  "ok": true,
  "shipment_id": "shp_...",
  "mode": "test",
  "rates": [
    {"carrier": "USPS", "service": "First", "rate": 4.75, "currency": "USD",
     "est_delivery_days": 3, "shipment_id": "shp_..."}
  ],
  "rate_count": 1, "matched_rate_count": 1, "total_rate_count": 4, "skipped_rate_count": 1,
  "limit": 25, "carrier_filter": [],
  "parcel": {"weight_oz": 16.0, "weight_lb": 1.0, "length": 9.0, "width": 6.0, "height": 2.0},
  "messages": [],
  "note": "Rate quotes only — no label, postage or insurance was purchased and nothing was charged by this plugin."
}
```

- `rates` is sorted by numeric `rate` ascending, then carrier and service name.
- Each rate is normalized to `{carrier, service, rate (float), currency, est_delivery_days,
  shipment_id}`; `est_delivery_days` comes from `est_delivery_days` or `delivery_days` and may
  be `null`; `shipment_id` falls back to the shipment `id` when a rate omits it.
- `matched_rate_count` counts rates matching `carriers` before `limit`; `total_rate_count` is
  the raw `rates` array length; `skipped_rate_count` counts entries missing carrier/service or
  with an unparseable rate.
- `messages` normalizes EasyPost's shipment `messages` (`{carrier, type, message}`).
- `hint` appears when no rates match (either the account returned none or the carrier filter
  excluded them).

### `parcel_verify_address(address)`

`address` uses the same address object as above (required `street1`, `city`, `state`, `zip`;
country `US` or `CA`, default `US`). The request is:

```http
POST https://api.easypost.com/v2/addresses
Authorization: Basic base64("<api_key>:")
Content-Type: application/json

{"address": {...}, "verify": true}
```

Returns:

```json
{
  "ok": true,
  "deliverability": "deliverable",
  "deliverable": true,
  "mode": "test",
  "address": {"id": "adr_...", "name": "...", "company": null, "street1": "417 MONTGOMERY ST",
              "street2": "FLOOR 5", "city": "SAN FRANCISCO", "state": "CA",
              "zip": "94104-1234", "country": "US", "residential": false},
  "corrected": true,
  "corrected_fields": ["zip"],
  "checks": {
    "delivery": {"success": true, "errors": [], "details": {"latitude": 37.79342, "longitude": -122.40288, "time_zone": "America/Los_Angeles"}},
    "zip4": {"success": true, "errors": [], "details": {}}
  },
  "errors": [],
  "messages": [],
  "note": "Verification is performed by EasyPost (USPS address data by default). ..."
}
```

- `deliverability` is `"deliverable"` / `"undeliverable"` from `verifications.delivery.success`,
  or `"unknown"` when EasyPost returned no delivery verification.
- `corrected_fields` lists submitted fields whose returned value differs after whitespace
  normalization and case-insensitive comparison (phone formatting is ignored).
- `errors` flattens failed check errors with a `check` field (`"delivery"` or `"zip4"`), each
  `{code, field, message, suggestion, check}`.
- An undeliverable address is a successful result (`ok: true`, `deliverable: false`) with the
  verification errors, not a `ToolError`.

## Validation and limits

| Rule | Behavior |
|---|---|
| Address required fields | `street1`, `city`, `state`, `zip` must be non-blank after stripping whitespace |
| Country | `US` or `CA` only, case-insensitive, default `US` |
| Address field caps | 100/100/120/120/60/40/20/30 chars (name/company/street1/street2/city/state/zip/phone) |
| Weight | `weight_oz` required, finite, `> 0`, `<= 8000` oz (500 lb) |
| Dimensions | Optional, but either all of `length_in`/`width_in`/`height_in` or none; each `> 0`, `<= 108` in |
| Predefined package | Optional, up to 40 chars; may be sent alone with `weight_oz` |
| Carrier filter | Up to 10 names, each up to 40 chars, case-insensitive |
| Rate limit | 1–50 after sorting; invalid values fall back/clamp |
| Timeout | 5–120 s; default 20 s |

All validation failures return `ToolError` with `details.reason` and, where relevant,
`details.field` (e.g. `from.street1`, `parcel.weight_oz`).

## CLI

```bash
eva parcel-rates status [--json]
eva parcel-rates quote \
  --from '417 Montgomery St, San Francisco, CA, 94104' \
  --to '179 N Harbor Dr, Redondo Beach, CA, 90277' \
  --weight-oz 16 --length-in 9 --width-in 6 --height-in 2 \
  [--predefined-package FlatRateEnvelope] [--carrier USPS] [--limit 25] [--json]
eva parcel-rates verify '417 Montgomery St, San Francisco, CA, 94104' [--name NAME] [--json]
```

Address arguments are `street1, city, state, zip[, country]` (country defaults to `US`). Quote
output lists rates cheapest first and ends with "no label purchased". Verify output prints
`✓ Deliverable` / `Undeliverable` / `Deliverability unknown` with checks, corrections and
errors. Every CLI failure returns exit status 1 with a `✗ …` line.

## Error reasons

`ToolError.details.reason` (and `details.status`, `details.upstream_code`, `details.field`
when available):

| Reason | Meaning |
|---|---|
| `missing_api_key` | No `easypost_api_key` setting or `EASYPOST_API_KEY`; message names both |
| `invalid_address` | Missing/blank required address field, unsupported country, or over-long field |
| `invalid_weight` | `weight_oz` missing, non-finite, `<= 0`, or above 8000 oz (500 lb) |
| `invalid_parcel` | Partial/invalid dimensions, or over-long `predefined_package` |
| `invalid_carrier` | Carrier filter too long or too many carriers |
| `auth_failed` | HTTP 401/403 — key rejected or missing permission |
| `payment_required` | HTTP 402 — EasyPost account billing issue |
| `not_found` | HTTP 404 |
| `rejected` | HTTP 400/422 — upstream validation error; message includes EasyPost code/message/field |
| `rate_limited` | HTTP 429 — retry later |
| `upstream_unavailable` | HTTP 5xx — retry later |
| `http_error` | Other non-2xx HTTP status |
| `network_error` | DNS/TLS/timeout/connection failure |
| `invalid_response` | Body too large (> 4 MiB), not JSON, or not a JSON object |
| `error` | Unexpected handler exception (`<Type>Error` named, message hidden) |

The API key is scrubbed (`[REDACTED]`) from any upstream code or message before an error is
returned.

## Data sources and disclosure

- **Network:** HTTPS requests only to `https://api.easypost.com/v2/shipments` and
  `https://api.easypost.com/v2/addresses`, using Python's standard-library `urllib.request`
  with a 20 s default timeout, a 4 MiB response cap and an `EvaParcelRates/0.1` User-Agent.
  No other hosts are contacted; no telemetry; no subprocesses; no extra dependencies.
- **Auth:** HTTP Basic with the API key as username and a blank password. The key is read from
  the plugin setting or the profile `.env` (`EASYPOST_API_KEY`), sent only to EasyPost, and
  never logged or echoed.
- **Data sent:** the addresses you supply (name/company/street/phone included) and parcel
  weight/dimensions/predefined package. For verification, the address is sent with
  `verify: true`.
- **Storage:** nothing is stored by the plugin — no files, cache, state or database writes;
  addresses, quotes and verification results exist only in the request/response.
- **Costs:** rate quotes only. EasyPost creates a `Shipment` object for rating (it appears in
  the account's shipment history) but this plugin never buys a label, postage or insurance and
  never charges the account. EasyPost account terms and any per-shipment/API pricing apply.
  Test keys (`EZTK…`) return simulated rates; production keys (`EZAK…`) return live rates.
- **No customs/insurance:** `declared_value`, insurance, customs forms and line items are not
  supported. Only `US` and `CA` addresses are accepted; cross-border US↔CA rating is sent
  without customs information, so EasyPost may reject it or omit some rates (the upstream
  message is returned). Quotes are estimates and can expire; `est_delivery_days` may be null.
- **Verification caveats:** EasyPost verifies US addresses against USPS data by default; CA
  and other non-US addresses may have limited verification. A deliverable result does not
  guarantee delivery.

## Endpoint verification

Probed live on 2027-01-02 UTC from this host (no API key configured):

- `GET/POST https://api.easypost.com/v2/shipments` → HTTP 401 with
  `{"error":{"code":"UNAUTHORIZED",...}}`
- `GET/POST https://api.easypost.com/v2/addresses` → HTTP 401
- Request/response shapes were checked against the current EasyPost docs
  (`docs.easypost.com/docs/shipments`, `/docs/parcels`, `/docs/addresses`):
  wrapped `{"shipment": {...}}` body, `parcel.weight` in ounces, rates array fields
  (`carrier`, `service`, `rate`, `currency`, `est_delivery_days`/`delivery_days`), and
  `POST /v2/addresses` with top-level `"verify": true` plus `verifications.{delivery,zip4}`.
  Authenticated responses were not exercised (no key); offline tests use fixtures matching the
  documented shapes.

## Tests

```bash
cd /srv/eva-agent && timeout 300 uv run --with pytest --no-project python -m pytest \
  /srv/eva-market/plugins/parcel-rates/tests -q
```

34 offline tests cover manifest/tool registration, key resolution and secrecy, request
shapes, rate normalization/sorting/filtering/limits, validation, address verification
(deliverable/undeliverable/unknown), HTTP/network error mapping, stdlib `urlopen` transport
(monkeypatched), tool schema strictness, handler error boundaries, and the CLI via `TestHost`.

## Platform notes

Pure Python 3.12+ standard library (`urllib`, `json`, `base64`) plus the Eva SDK (`hermes_sdk`,
pydantic via the runtime). No platform-specific code: works on Linux, macOS, Windows, FreeBSD,
NetBSD and Adamantium. `requires_hermes: ">=1.1.0"`.
